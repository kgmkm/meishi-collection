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
    ("linktr.ee", "Linktree"), ("lit.link", "lit.link"), ("potofu.me", "POTOFU"),
    ("threads.net", "Threads"), ("threads.com", "Threads"),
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



AGGREGATOR_HOSTS = {"linktr.ee": "Linktree", "lit.link": "lit.link", "potofu.me": "POTOFU"}
MANUAL_ONLY_HOSTS = {"potofu.me"}  # ボット判定で直接取得できないため手動確認に回す


def _fetch_page(url):
    import subprocess
    p = subprocess.run(
        ["curl", "-sL", "--max-time", "20", "--max-filesize", "3000000",
         "-A", "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Mobile Safari/537.36",
         "-H", "Accept-Language: ja", "-w", "\n%{http_code} %{url_effective}", url],
        capture_output=True, text=True, timeout=30)
    body, _, tail = p.stdout.rpartition("\n")
    code, _, effective = tail.partition(" ")
    return int(code or 0), effective.strip(), body


def expand_aggregator(url):
    """リンク集ページを取得し、SNSリンク候補 [(service, value), ...] を返す。失敗時は例外。"""
    host = urllib.parse.urlparse(url).hostname or ""
    if host in MANUAL_ONLY_HOSTS:
        raise ValueError("ボット判定のため直接取得できない")
    code, effective, html = _fetch_page(url)
    eff_host = urllib.parse.urlparse(effective).hostname or ""
    if code != 200 or eff_host not in AGGREGATOR_HOSTS:
        raise ValueError(f"取得失敗（HTTP {code}）")
    found, seen = [], set()
    for raw in re.findall(r'https?://[^\s"\'<>\\]+', html):
        u = raw.replace("&amp;", "&").rstrip(").,")
        h = urllib.parse.urlparse(u).hostname or ""
        if h in AGGREGATOR_HOSTS or h.endswith(".linktr.ee") or h.endswith(".lit.link") or h.endswith(".potofu.me"):
            continue
        if any(x in h for x in ("googletagmanager", "googleapis", "gstatic")):
            continue
        if h in ("schema.org", "www.w3.org", "w3.org"):
            continue
        if re.search(r"\.(css|js|png|jpe?g|svg|ico|woff2?|gif|webp)(\?|$)", u):
            continue
        svc, val = normalize_sns("", u)
        if svc and val:
            key = (svc, val)
        elif not svc:
            if urllib.parse.urlparse(u).path in ("", "/"):
                continue
            key = ("Web", u)
        else:
            continue
        if key in seen:
            continue
        seen.add(key)
        found.append(key)
        if len(found) >= 20:
            break
    return found


def aggregator_targets(sns_items, qr_urls):
    targets = []
    label_map = {"linktree": ("Linktree", "linktr.ee"), "lit.link": ("lit.link", "lit.link"),
                 "potofu": ("POTOFU", "potofu.me")}
    for it in sns_items:
        label = label_map.get((it.get("service") or "").strip().lower())
        if label:
            ident = str(it.get("value") or "").strip().strip("/").split("/")[-1]
            if ident:
                targets.append((label[0], f"https://{label[1]}/{ident}"))
    for qr_url in qr_urls or []:
        host = urllib.parse.urlparse(qr_url).hostname or ""
        if host in AGGREGATOR_HOSTS:
            targets.append((AGGREGATOR_HOSTS[host], qr_url))
    uniq, seen = [], set()
    for label, url in targets:
        if url not in seen:
            seen.add(url)
            uniq.append((label, url))
    return uniq



def _norm_value(v):
    return "".join(str(v or "").split()).lower()


def merge_items(items):
    """同じ項目（ロゴと文字で重複した会社名など）を1つにまとめ、フラグの重複を除く。"""
    merged = []
    for it in items:
        role = it.get("role")
        value = str(it.get("value") or "")
        target = None
        for m in merged:
            if m.get("role") != role:
                continue
            if role == "sns" and (m.get("service") or "") != (it.get("service") or ""):
                continue
            a, b = _norm_value(m.get("value")), _norm_value(value)
            if a == b:
                target = m
                break
            # 株式会社の有無など、片方がもう片方を含む所属先・肩書き・ハンドルは同一項目とみなす
            if role in ("organization", "title", "handle") and a and b and (a in b or b in a):
                target = m
                break
        if target is None:
            merged.append({**it, "flags": list(it.get("flags") or [])})
        else:
            if len(value) > len(str(target.get("value") or "")):
                target["value"] = value
            target["flags"].extend(it.get("flags") or [])
    priority = {"glyph_confusion": 0, "mismatch": 1, "reading_ambiguous": 2,
                "format_check": 3, "label_missing": 4, "low_confidence": 5}
    for m in merged:
        seen, flags = {}, []
        for fl in m.get("flags") or []:
            key = tuple(fl.get("candidates") or [])
            if key in seen:
                # 同じ候補のフラグは、理由が具体的な方だけ残す
                prev = seen[key]
                if priority.get(fl.get("type"), 9) < priority.get(prev.get("type"), 9):
                    flags[flags.index(prev)] = fl
                    seen[key] = fl
                continue
            seen[key] = fl
            flags.append(fl)
        m["flags"] = flags
    return merged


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
1. 画像とOCR結果を見比べ、各テキストの役割（handle=ハンドル名 / sns=SNSアカウント / title=肩書き / organization=所属先（会社名・団体名・サークル名） / other）を判定する。SNSはラベル（X, youtube等）とIDを対応づけ、**ラベル単体のitemは作らない**（対応するsns itemのserviceに入れる）。
2. 自動で書き換えはしない。疑わしい箇所には「要確認フラグ」と候補を返す。
3. フラグ種別は次のみ: glyph_confusion（字形の混同。画像と見比べて判定）/ reading_ambiguous（読みが複数考えられる）/ low_confidence（信頼度が低い）/ format_check（ID等の形式が怪しい）/ label_missing（SNSラベルの対応が取れない）/ mismatch（画像とOCRの不一致）
4. 画像内にQRコードがあれば、summaryでその個数に触れる（デコードは別工程で行う）。
5. 同じ会社名・肩書き・ハンドル名がロゴと文字など複数箇所にあっても、itemは1つにまとめる。同じ懸念のフラグを重複させない。

出力は次のJSONのみ。前置き・説明・コードフェンス禁止:
{"items":[{"role":"handle|sns|title|organization|other","service":"X等またはnull","value":"確定値またはOCR値","flags":[{"type":"種別","detail":"理由","candidates":["候補"]}]}],"summary":"全体所見を1文で"}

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
    ap.add_argument("--qr-file")
    ap.add_argument("--retake-card")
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

    items = merge_items(check.get("items", []))
    check["items"] = items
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
    qr_urls = []
    if a.qr_file and os.path.exists(a.qr_file):
        qr_urls = json.load(open(a.qr_file))
    elif a.qr:
        qr_urls = [a.qr]
    # リンク集（Linktree等）を展開してSNS候補を足す。結果はフラグとして確認画面に出す
    for label, url in aggregator_targets(sns_items, qr_urls):
        try:
            found = expand_aggregator(url)
        except Exception as e:
            items.append({"role": "other", "service": None,
                          "value": f"リンク集を展開できなかった（{label}）",
                          "flags": [{"type": "link_expand_failed",
                                     "detail": f"{url} : {e}。手動で確認してください",
                                     "candidates": []}]})
            continue
        added = []
        have = {(i.get("service"), i.get("value")) for i in sns_items}
        for svc, val in found:
            if (svc, val) in have:
                continue
            sns_items.append({"role": "sns", "service": svc, "value": val, "flags": []})
            added.append(f"{svc} {val}")
        items.append({"role": "other", "service": None,
                      "value": f"リンク集を展開（{label}）",
                      "flags": [{"type": "link_expanded",
                                 "detail": "追加: " + (" / ".join(added) if added else "（新規なし）"),
                                 "candidates": []}]})
    # QRコードのURLをSNSリンクとして足す（リンク集は展開側で処理済み）
    qr_added = []
    have = {(i.get("service"), i.get("value")) for i in sns_items}
    for u in qr_urls:
        host = urllib.parse.urlparse(u).hostname or ""
        if host in AGGREGATOR_HOSTS:
            continue
        svc, val = normalize_sns("", u)
        if svc and val:
            key = (svc, val)
        elif u.startswith("http"):
            key = ("Web", u)
        else:
            qr_added.append(f"（URLでないQR: {u[:60]}）")
            continue
        if key not in have:
            sns_items.append({"role": "sns", "service": key[0], "value": key[1], "flags": []})
            have.add(key)
            qr_added.append(f"{key[0]} {key[1]}")
    if qr_added:
        items.append({"role": "other", "service": None,
                      "value": "QRコードから追加",
                      "flags": [{"type": "qr_expanded",
                                 "detail": "追加: " + " / ".join(qr_added),
                                 "candidates": []}]})
    handle_item = next((i for i in items if i.get("role") == "handle"), None)
    title_item = next((i for i in items if i.get("role") == "title" and i.get("value")), None)
    org_item = next((i for i in items if i.get("role") == "organization" and i.get("value")), None)

    person_id, person_created = None, False
    if a.retake_card:
        # 撮り直し: 同じカードレコードを更新する。人も同じレコードを使い、
        # SNSリンクは撮り直し結果で置き換える（メモ・タグは保持）
        s, retake = pb_call("GET", f"/api/collections/cards/records/{a.retake_card}", None, tok)
        if s != 200:
            print(json.dumps({"error": "retake card not found", "status": s}, ensure_ascii=False))
            return
        person_id = retake["person"]
        if handle_item:
            pb_call("PATCH", f"/api/collections/persons/records/{person_id}",
                    {"handle": handle_item["value"]}, tok)
        f = urllib.parse.urlencode({"filter": f"person='{person_id}'", "perPage": 200})
        s, r = pb_call("GET", f"/api/collections/sns_links/records?{f}", None, tok)
        for l in r.get("items", []):
            pb_call("DELETE", f"/api/collections/sns_links/records/{l['id']}", None, tok)
    for it in ([] if person_id else sns_items):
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

    extra = {}
    if title_item:
        extra["title"] = title_item["value"]
    if org_item:
        extra["organization"] = org_item["value"]
    if extra:
        if a.retake_card or person_created:
            pb_call("PATCH", f"/api/collections/persons/records/{person_id}", extra, tok)
        else:
            s, cur = pb_call("GET", f"/api/collections/persons/records/{person_id}", None, tok)
            fill = {k: v for k, v in extra.items() if not (cur.get(k) or "").strip()}
            if fill:
                pb_call("PATCH", f"/api/collections/persons/records/{person_id}", fill, tok)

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
    if a.retake_card:
        fields.pop("person", None)
        fields["qr_url"] = a.qr or ""
    data, ctype = multipart_form(fields, files)
    if a.retake_card:
        s, card = pb_call("PATCH", f"/api/collections/cards/records/{a.retake_card}", None, tok, (data, ctype))
    else:
        s, card = pb_call("POST", "/api/collections/cards/records", None, tok, (data, ctype))
    if s != 200:
        print(json.dumps({"error": "card save failed", "status": s, "detail": card}, ensure_ascii=False))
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
