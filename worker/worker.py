#!/usr/bin/env python3
"""名刺取り込みワーカー（常駐プロセス）。
intake_jobs の pending を拾い、四隅検出→OCR→LLMチェック→下書き登録までを回す。"""
import json, os, subprocess, sys, tempfile, time, urllib.parse, urllib.request
BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import pipeline_register as pr
from PIL import Image, ImageOps

VENV_PY = sys.executable
RECTIFY = os.path.join(BASE, "rectify_ocr.py")
REGISTER = os.path.join(BASE, "pipeline_register.py")
POLL_SEC = 8


def auth():
    cred_path = os.environ.get("WORKER_CRED_FILE", f"{BASE}/worker-cred")
    cred = dict(l.split("=", 1) for l in open(cred_path).read().strip().splitlines())
    s, r = pr.pb_call("POST", "/api/collections/users/auth-with-password", {"identity": cred["email"], "password": cred["password"]})
    return r["token"]


def patch_record(tok, collection, rec_id, fields):
    data, ctype = pr.multipart_form(fields, {})
    return pr.pb_call("PATCH", f"/api/collections/{collection}/records/{rec_id}", None, tok, (data, ctype))


def download(tok, job, field, dest):
    filename = job.get(field)
    if not filename:
        return None
    url = f"{pr.PB}/api/files/intake_jobs/{job['id']}/{filename}"
    req = urllib.request.Request(url, headers={"Authorization": tok})
    with urllib.request.urlopen(req, timeout=120) as r:
        open(dest, "wb").write(r.read())
    img = ImageOps.exif_transpose(Image.open(dest)).convert("RGB")
    img.save(dest, "JPEG", quality=92)
    return dest


def run(cmd, timeout):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError(((p.stderr or "") + (p.stdout or ""))[-400:])
    return p.stdout


def process(tok, job):
    tmp = tempfile.mkdtemp(prefix="meishi_job_")
    sides = {}
    for side in ("front", "back"):
        photo = download(tok, job, f"photo_{side}", os.path.join(tmp, f"{side}_photo.jpg"))
        if not photo:
            continue
        outdir = os.path.join(tmp, side)
        run([VENV_PY, RECTIFY, photo, outdir], 900)
        sides[side] = outdir
    args = [VENV_PY, REGISTER]
    for side, outdir in sides.items():
        args += [f"--{side}-webp", os.path.join(outdir, "rectified_q60.webp"),
                 f"--{side}-photo", os.path.join(tmp, f"{side}_photo.jpg"),
                 f"--{side}-ocr", os.path.join(outdir, "ocr.json"),
                 f"--{side}-overlay", os.path.join(outdir, "overlay_q60.webp"),
                 f"--{side}-corners", os.path.join(outdir, "corners.json")]
    qr_urls = []
    for outdir in sides.values():
        qf = os.path.join(outdir, "qr_all.json")
        if os.path.exists(qf):
            for u in json.load(open(qf)):
                if u not in qr_urls:
                    qr_urls.append(u)
    if qr_urls:
        qr_file = os.path.join(tmp, "qr_urls.json")
        json.dump(qr_urls, open(qr_file, "w"), ensure_ascii=False)
        args += ["--qr", qr_urls[0], "--qr-file", qr_file]
    if job.get("event_name"):
        args += ["--event", job["event_name"]]
    if job.get("place"):
        args += ["--place", job["place"]]
    if job.get("retake_card"):
        args += ["--retake-card", job["retake_card"]]
    out = run(args, 900)
    result = json.loads(out[out.index("{"):])
    card_id = result["card_id"]
    if job.get("event_date"):
        patch_record(tok, "cards", card_id, {"event_date": job["event_date"][:10]})
    return card_id


def list_jobs(tok, status):
    q = urllib.parse.urlencode({"perPage": 50, "filter": f"status='{status}'"})
    s, r = pr.pb_call("GET", f"/api/collections/intake_jobs/records?{q}", None, tok)
    return r.get("items", [])


def main():
    tok = auth()
    for j in list_jobs(tok, "processing"):
        patch_record(tok, "intake_jobs", j["id"], {"status": "pending"})
    print("worker started", flush=True)
    while True:
        try:
            tok = auth()
            jobs = sorted(list_jobs(tok, "pending"), key=lambda j: j.get("created", ""))
            for job in jobs:
                print("processing job", job["id"], flush=True)
                patch_record(tok, "intake_jobs", job["id"], {"status": "processing"})
                try:
                    card_id = process(tok, job)
                    patch_record(tok, "intake_jobs", job["id"], {"status": "done", "result_card": card_id, "error_msg": ""})
                    print("done job", job["id"], "card", card_id, flush=True)
                except Exception as e:
                    patch_record(tok, "intake_jobs", job["id"], {"status": "error", "error_msg": str(e)[:400]})
                    print("error job", job["id"], str(e)[:200], flush=True)
        except Exception as e:
            print("loop error:", str(e)[:200], flush=True)
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    main()
