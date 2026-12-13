"""名刺取り込みパイプライン：登録段（LLMチェック→重複判定→下書き登録）。

設定は環境変数で渡す（PB_URL / LLM_BASE_URL / LLM_MODEL / LLM_API_KEY /
WORKER_CRED_FILE）。APIキーは環境変数か同フォルダの .llm-api-key から読む。
引数: --front-webp F --front-photo F --front-ocr F [--qr URL]
      [--back-webp F --back-photo F --back-ocr F] [--event S] [--place S]
結果はJSONで標準出力に1行返す。
"""
import argparse, base64, json, os, re, time, urllib.request, urllib.error, urllib.parse, uuid

BASE = os.path.dirname(os.path.abspath(__file__))
PB = os.environ.get("PB_URL", "http://127.0.0.1:8090")


def pb_call(method, path, body=None, token=None, multipart=None):
    if multipart is not None:
        data, ctype = multipart
        headers = {"Content-Type": ctype}
    elif body is not None:
        data = json.dumps(body).encode()
        headers = {"Content-Type": "application/json"}
    else:
        data, headers = None, {}
    if token:
        headers["Authorization"] = token
    req = urllib.request.Request(PB + path, method=method, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def multipart_form(fields, files):
    boundary = "----meishi" + uuid.uuid4().hex
    parts = []
    for name, value in fields.items():
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode())
    for name, (filename, content, ctype) in files.items():
        head = f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; filename=\"{filename}\"\r\nContent-Type: {ctype}\r\n\r\n".encode()
        parts.append(head + content + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


DOMAIN_SERVICE = [
    ("x.com", "X"), ("twitter.com", "X"),
    ("youtube.com", "YouTube"), ("youtu.be", "YouTube"),
    ("instagram.com", "Instagram"), ("note.com", "note"),
    ("tiktok.com", "TikTok"), ("github.com", "GitHub"),
    ("bsky.app", "Bluesky"), ("pixiv.net", "pixiv"),
    ("discord.gg", "Discord"), ("discord.com", "Discord"),
]


def normalize_sns(service, value):
    """SNS値を (サービス名, 素のID) に正規化する。
    URL・ドメイン混じりの値はドメインからサービスを推定し、ID部分だけを残す。
    ロゴの文字がドメインにくっついた形（例: Xx.com/...）も x.com として扱う。"""
    v = (value or "").strip()
    svc = (service or "").strip()
    m = re.match(r"^(?:https?://)?(?:www\.)?([a-z0-9.-]+\.[a-z]{2,})/(.*)$", v, re.I)
    if m:
        domain, rest = m.group(1).lower(), m.group(2).strip().strip("/")
        hit = None
        for d, sname in DOMAIN_SERVICE:
            if domain == d or domain.endswith("." + d) or domain[1:] == d:
                hit = sname
                break
        if hit:
            svc = hit
            parts = [p for p in rest.split("/") if p]
            if parts:
                v = parts[-1] if hit == "pixiv" else parts[0]
    return svc, v


def llm_check(front_webp_path, front_ocr, back_ocr, back_webp_path=None):
    key = os.environ.get("LLM_API_KEY") or open(f"{BASE}/.llm-api-key").read().strip()
    llm_base = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    llm_model = os.environ.get("LLM_MODEL", "gpt-4o-mini")
    img_b64 = base64.b64encode(open(front_webp_path, "rb").read()).decode()
    ocr_text = "【表面】\n" + json.dumps(front_ocr, ensure_ascii=False)
    if back_ocr:
        ocr_text += "\n【裏面】\n" + json.dumps(back_ocr, ensure_ascii=False)
    prompt = """あなたは名刺管理アプリの「OCR校正チェッカー」です。名刺画像（表面、裏面がある場合は2枚目）と、そのOCR結果（テキストと信頼度）が与えられます。

仕事:
1. 画像とOCR結果を見比べ、各テキストの役割（handle=ハンドル名 / sns=SNSアカウント / other）を判定する。SNSはラベル（X, youtube等）とIDを対応づけ、**ラベル単体のitemは作らない**（対応するsns itemのserviceに入れる）。
2. 自動で書き換えはしない。疑わしい箇所には「要確認フラグ」と候補を返す。
3. フラグ種別は次のみ: glyph_confusion（字形の混同。画像と見比べて判定）/ reading_ambiguous（読みが複数考えられる）/ low_confidence（信頼度が低い）/ format_check（ID等の形式が怪しい）/ label_missing（SNSラベルの対応が取れない）/ mismatch（画像とOCRの不一致）

出力は次のJSONのみ。前置き・説明・コードフェンス禁止:
{"items":[{"role":"handle|sns|other","service":"X等またはnull","value":"確定値またはOCR値","flags":[{"type":"種別","detail":"理由","candidates":["候補"]}]}],"summary":"全体所見を1文で"}

OCR結果:
""" + ocr_text
    content_parts = [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": "data:image/webp;base64," + img_b64}},
    ]
    if back_webp_path:
        back_b64 = base64.b64encode(open(back_webp_path, "rb").read()).decode()
        content_parts.append({"type": "image_url", "image_url": {"url": "data:image/webp;base64," + back_b64}})
    body = {
        "model": llm_model,
        "messages": [{"role": "user", "content": content_parts}],
        "max_tokens": 12000,
        "temperature": 0.1,
    }
    req = urllib.request.Request(llm_base + "/chat/completions",
        data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key,
                 "User-Agent": "meishi-collection/0.1"})
    with urllib.request.urlopen(req, timeout=280) as r:
        resp = json.loads(r.read())
    content = (resp["choices"][0]["message"].get("content") or "").strip()
    candidates = [content]
    stripped = content.strip("`")
    if stripped.startswith("json"):
        stripped = stripped[4:]
    candidates.append(stripped)
    i, j = content.find("{"), content.rfind("}")
    if i >= 0 and j > i:
        candidates.append(content[i:j + 1])
    for cand in candidates:
        try:
            return json.loads(cand)
        except Exception:
            continue
    # 途中まで書けたJSONの救済：完結しているitemオブジェクトだけを拾う
    salvaged = salvage_items(content)
    if salvaged:
        m = re.search(r'"summary"\s*:\s*"([^"]*)"', content)
        return {"items": salvaged, "summary": (m.group(1) if m else "（出力が途中で切れたため一部のみ復元）")}
    with open("/tmp/llm_raw_failed.txt", "w") as f:
        f.write(content)
    raise ValueError("LLM JSON parse failed, head: " + content[:300])


def salvage_items(content):
    items, idx = [], 0
    while True:
        m = content.find('"role"', idx)
        if m < 0:
            break
        start = content.rfind("{", 0, m)
        if start < 0:
            break
        depth, end, in_str, esc = 0, None, False, False
        for k in range(start, len(content)):
            ch = content[k]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        end = k + 1
                        break
        if end is None:
            break
        try:
            items.append(json.loads(content[start:end]))
        except Exception:
            pass
        idx = end
    return items


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--front-webp", required=True)
    ap.add_argument("--front-photo", required=True)
    ap.add_argument("--front-ocr", required=True)
    ap.add_argument("--qr", default="")
    ap.add_argument("--back-webp")
    ap.add_argument("--back-photo")
    ap.add_argument("--back-ocr")
    ap.add_argument("--front-overlay")
    ap.add_argument("--front-corners")
    ap.add_argument("--back-overlay")
    ap.add_argument("--back-corners")
    ap.add_argument("--event", default="")
    ap.add_argument("--place", default="")
    a = ap.parse_args()

    front_ocr = json.load(open(a.front_ocr))
    back_ocr = json.load(open(a.back_ocr)) if a.back_ocr else None
    front_corners = json.load(open(a.front_corners)) if a.front_corners else None
    back_corners = json.load(open(a.back_corners)) if a.back_corners else None
    slim = lambda lines: [{"text": l["text"], "score": l["score"]} for l in lines]

    t0 = time.time()
    try:
        check = llm_check(a.front_webp, slim(front_ocr), slim(back_ocr) if back_ocr else None, a.back_webp)
    except Exception:
        time.sleep(3)
        check = llm_check(a.front_webp, slim(front_ocr), slim(back_ocr) if back_ocr else None, a.back_webp)
    llm_sec = round(time.time() - t0, 1)

    cred_path = os.environ.get("WORKER_CRED_FILE", f"{BASE}/worker-cred")
    cred = dict(l.split("=", 1) for l in open(cred_path).read().strip().splitlines())
    s, r = pb_call("POST", "/api/collections/users/auth-with-password", {"identity": cred["email"], "password": cred["password"]})
    tok = r["token"]

    items = check.get("items", [])
    SERVICE_CANON = {"x": "X", "twitter": "X", "youtube": "YouTube", "instagram": "Instagram",
                     "github": "GitHub", "bluesky": "Bluesky", "discord": "Discord", "line": "LINE",
                     "facebook": "Facebook", "tiktok": "TikTok", "twitch": "Twitch", "note": "note",
                     "pixiv": "pixiv", "mixi": "mixi", "mixi2": "mixi2"}
    for i in items:
        if i.get("service"):
            i["service"] = SERVICE_CANON.get(str(i["service"]).strip().lower(), str(i["service"]).strip())
    sns_items = [i for i in items if i.get("role") == "sns" and i.get("value")]
    for i in sns_items:
        i["service"], i["value"] = normalize_sns(i.get("service"), i["value"])
    handle_item = next((i for i in items if i.get("role") == "handle"), None)

    person_id, person_created = None, False
    for it in sns_items:
        f = urllib.parse.urlencode({"filter": f"service='{it.get('service')}' && account_id='{it['value']}'"})
        s, r = pb_call("GET", f"/api/collections/sns_links/records?{f}", token=tok)
        if r.get("items"):
            person_id = r["items"][0]["person"]
            break
    if not person_id:
        handle = handle_item["value"] if handle_item else "不明"
        s, r = pb_call("POST", "/api/collections/persons/records", {"handle": handle}, tok)
        person_id = r["id"]
        person_created = True

    f = urllib.parse.urlencode({"filter": f"person='{person_id}'"})
    s, r = pb_call("GET", f"/api/collections/sns_links/records?{f}", token=tok)
    existing = {(l.get("service"), normalize_sns(l.get("service"), l.get("account_id"))[1]) for l in r.get("items", [])}
    links_added = 0
    for it in sns_items:
        key2 = (it.get("service"), it["value"])
        if key2 in existing:
            continue
        url = ""
        v = it["value"]
        if it.get("service") == "X" and v.startswith("@"):
            url = "https://x.com/" + v[1:]
        elif it.get("service") == "YouTube" and v.startswith("@"):
            url = "https://www.youtube.com/" + v
        s, r = pb_call("POST", "/api/collections/sns_links/records",
                       {"person": person_id, "service": it.get("service") or "", "account_id": v, "url": url}, tok)
        if s == 200:
            links_added += 1

    fields = {"person": person_id, "review_status": "draft",
              "review_flags": json.dumps(check, ensure_ascii=False),
              "ocr_raw": json.dumps({"front": front_ocr, **({"back": back_ocr} if back_ocr else {})}, ensure_ascii=False)}
    if front_corners or back_corners:
        fields["corners"] = json.dumps({"front": front_corners, **({"back": back_corners} if back_corners else {})}, ensure_ascii=False)
    if a.qr:
        fields["qr_url"] = a.qr
    if a.event:
        fields["event_name"] = a.event
    if a.place:
        fields["place"] = a.place
    files = {
        "image_front": ("front.webp", open(a.front_webp, "rb").read(), "image/webp"),
        "photo_front": (os.path.basename(a.front_photo), open(a.front_photo, "rb").read(), "image/jpeg"),
    }
    if a.back_webp and a.back_photo:
        files["image_back"] = ("back.webp", open(a.back_webp, "rb").read(), "image/webp")
        files["photo_back"] = (os.path.basename(a.back_photo), open(a.back_photo, "rb").read(), "image/jpeg")
    if a.front_overlay:
        files["overlay_front"] = ("overlay_front.webp", open(a.front_overlay, "rb").read(), "image/webp")
    if a.back_overlay:
        files["overlay_back"] = ("overlay_back.webp", open(a.back_overlay, "rb").read(), "image/webp")
    data, ctype = multipart_form(fields, files)
    s, card = pb_call("POST", "/api/collections/cards/records", token=tok, multipart=(data, ctype))
    if s != 200:
        print(json.dumps({"error": "card create failed", "status": s, "detail": card}, ensure_ascii=False))
        return

    flags_count = sum(len(i.get("flags", [])) for i in items)
    print(json.dumps({
        "person_id": person_id, "person_created": person_created,
        "handle": handle_item["value"] if handle_item else None,
        "card_id": card["id"], "links_added": links_added,
        "flags_count": flags_count, "summary": check.get("summary", ""), "llm_sec": llm_sec,
        "corner_methods": {"front": (front_corners or {}).get("method"), "back": (back_corners or {}).get("method")},
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
