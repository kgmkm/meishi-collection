"""名刺取り込みパイプライン：画像段（四隅検出→透視補正→OCR→QR）。

使い方: python rectify_ocr.py <入力画像> <出力ディレクトリ>
出力: rectified.png（OCR用）/ rectified_q60.webp（保存用）/ overlay_q60.webp（枠付き写真）
      ocr.json / qr.txt / corners.json
四隅検出は DocAligner (LCNet100) を主役に、信頼度が低いときだけ古典手法
（Canny＋凸包＋approxPolyDP、彩度マスク）に落とす。モデルは models/ に置く。
"""
import sys, os, json, time
import cv2, numpy as np



def detect_qrs(img, original=None):
    """QRコードを複数検出してデコード文字列のリストを返す。
    検出器ごとに得意不得意が違うため、zxing-cpp（補正後＋元写真）と
    WeChatQRCode（補正後）を併用する。"""
    found = []
    def add(items):
        for s in items or ():
            s = (s or "").strip()
            if s and s not in found:
                found.append(s)
    try:
        import zxingcpp
        for im in (img, original):
            if im is None:
                continue
            for r in zxingcpp.read_barcodes(im, formats=zxingcpp.BarcodeFormat.QRCode, try_denoise=True):
                add([r.text])
    except Exception:
        pass
    try:
        w = cv2.wechat_qrcode.WeChatQRCode()
        for scale in (1, 2):
            im = img if scale == 1 else cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
            res, _ = w.detectAndDecode(im)
            add(res)
    except Exception:
        pass
    try:
        det = cv2.QRCodeDetector()
        ok, infos, _, _ = det.detectAndDecodeMulti(img)
        if ok:
            add(infos)
    except Exception:
        pass
    return found


def _quad_from_binary(binary):
    contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    c = max(contours, key=cv2.contourArea)
    hull = cv2.convexHull(c)
    peri = cv2.arcLength(hull, True)
    for eps in [0.005, 0.01, 0.015, 0.02, 0.03, 0.04, 0.05]:
        approx = cv2.approxPolyDP(hull, eps * peri, True)
        if len(approx) == 4:
            return approx.reshape(4, 2).astype(np.float32)
    return None


def _quad_valid(quad, img_area):
    if quad is None:
        return False
    pts = [tuple(p) for p in quad]
    if len(set(pts)) < 4:
        return False
    area = cv2.contourArea(quad.reshape(-1, 1, 2))
    return 0.15 * img_area < area < 0.995 * img_area


def _warp(img, quad):
    s = quad.sum(axis=1); d = np.diff(quad, axis=1).ravel()
    ordered = np.array([quad[np.argmin(s)], quad[np.argmin(d)], quad[np.argmax(s)], quad[np.argmax(d)]], dtype=np.float32)
    (tl, tr, br, bl) = ordered
    W = int(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl)))
    H = int(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr)))
    dst = np.array([[0, 0], [W - 1, 0], [W - 1, H - 1], [0, H - 1]], dtype=np.float32)
    M = cv2.getPerspectiveTransform(ordered, dst)
    return cv2.warpPerspective(img, M, (W, H)), ordered.tolist()


_LCNET_SESSION = None
_LCNET_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "docaligner-lcnet100.onnx")
LCNET_CONF_MIN = 0.5


def _lcnet_session():
    global _LCNET_SESSION
    if _LCNET_SESSION is None:
        import onnxruntime as ort
        _LCNET_SESSION = ort.InferenceSession(_LCNET_PATH, providers=["CPUExecutionProvider"])
    return _LCNET_SESSION


def _lcnet_corners(img):
    """DocAligner LCNet100 で四隅を推定し (quad, confidences) を返す。
    後処理は公式方式（0.3閾値→最大ブロブ重心、取れない隅はヒートマップのピーク位置）。"""
    h, w = img.shape[:2]
    rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    inp = cv2.resize(rgb, (256, 256)).transpose(2, 0, 1)[None].astype(np.float32) / 255.0
    sess = _lcnet_session()
    heat = sess.run(None, {sess.get_inputs()[0].name: inp})[0][0]
    corners, confs = [], []
    for ch in range(4):
        hm = heat[ch]
        idx = int(np.argmax(hm))
        py, px = divmod(idx, hm.shape[1])
        confs.append(float(hm[py, px]))
        big = cv2.resize(hm, (w, h), interpolation=cv2.INTER_LINEAR)
        big = np.where(big < 0.3, 0.0, big)
        mask = np.uint8(big * 255)
        _, mask = cv2.threshold(mask, 0, 255, cv2.THRESH_BINARY)
        n, labels, stats, centroids = cv2.connectedComponentsWithStats(mask, connectivity=8)
        if n > 1:
            largest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
            corners.append([float(centroids[largest][0]), float(centroids[largest][1])])
        else:
            corners.append([(px + 0.5) / hm.shape[1] * w, (py + 0.5) / hm.shape[0] * h])
    return np.array(corners, dtype=np.float32), confs


def detect_and_rectify(img):
    """四隅検出→透視補正。(warped, corners, info) を返す。
    第一選択は DocAligner LCNet100。信頼度不足・失敗時は古典チェーン（Canny→彩度）。"""
    h, w = img.shape[:2]
    img_area = h * w
    try:
        quad, confs = _lcnet_corners(img)
        if _quad_valid(quad, img_area) and min(confs) >= LCNET_CONF_MIN:
            print("corner path: lcnet100, min conf:", round(min(confs), 3))
            warped, ordered = _warp(img, quad)
            return warped, ordered, {"method": "lcnet100", "confidences": [round(c, 3) for c in confs]}
        print("corner path: lcnet100 rejected (valid:", _quad_valid(quad, img_area),
              ", min conf:", round(min(confs), 3) if confs else None, ")")
    except Exception as e:
        print("corner path: lcnet100 unavailable:", type(e).__name__, str(e)[:120])
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (9, 9), 0)
    edges = cv2.Canny(blur, 30, 100)
    edges = cv2.dilate(edges, np.ones((5, 5), np.uint8), iterations=2)
    edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8), iterations=2)
    quad = _quad_from_binary(edges)
    if _quad_valid(quad, img_area):
        print("corner path: canny")
        warped, ordered = _warp(img, quad)
        return warped, ordered, {"method": "canny", "confidences": None}
    # フォールバック：全面イラスト等で輪郭が取れない場合、彩度マスクでカード領域を拾う
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    for th in (70, 50, 90, 35):
        mask = (hsv[:, :, 1] > th).astype(np.uint8) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8), iterations=2)
        quad_s = _quad_from_binary(mask)
        if _quad_valid(quad_s, img_area):
            print("corner path: saturation th=" + str(th))
            warped, ordered = _warp(img, quad_s)
            return warped, ordered, {"method": "saturation", "confidences": None}
    if quad is not None:
        print("corner path: canny (unvalidated)")
        warped, ordered = _warp(img, quad)
        return warped, ordered, {"method": "canny-unvalidated", "confidences": None}
    raise SystemExit("no quad found")


def rectify(img):
    warped, corners, _info = detect_and_rectify(img)
    return warped, corners


def main():
    src, outdir = sys.argv[1], sys.argv[2]
    rectified_mode = len(sys.argv) > 3 and sys.argv[3] == "--rectified"
    os.makedirs(outdir, exist_ok=True)
    img = cv2.imread(src)
    if img is None:
        raise SystemExit(f"cannot read {src}")
    if rectified_mode:
        warped = img
        ih, iw = img.shape[:2]
        corners = [[0, 0], [iw - 1, 0], [iw - 1, ih - 1], [0, ih - 1]]
        info = {"method": "rectified", "confidences": None}
        print("rectified mode: skip corner detection, size:", warped.shape[1], "x", warped.shape[0])
    else:
        warped, corners, info = detect_and_rectify(img)
        print("corners:", corners, "warped:", warped.shape[1], "x", warped.shape[0])
    cv2.imwrite(os.path.join(outdir, "rectified.png"), warped)
    cv2.imwrite(os.path.join(outdir, "rectified_q60.webp"), warped, [cv2.IMWRITE_WEBP_QUALITY, 60])
    ov = img.copy()
    pts = np.array(corners, dtype=np.int32).reshape(-1, 1, 2)
    cv2.polylines(ov, [pts], True, (255, 0, 255), max(3, img.shape[1] // 350))
    for p in corners:
        cv2.circle(ov, (int(p[0]), int(p[1])), max(8, img.shape[1] // 130), (255, 0, 255), -1)
    cv2.imwrite(os.path.join(outdir, "overlay.png"), ov)
    cv2.imwrite(os.path.join(outdir, "overlay_q60.webp"), ov, [cv2.IMWRITE_WEBP_QUALITY, 60])
    json.dump({"method": info["method"], "confidences": info["confidences"],
               "corners": [[float(x), float(y)] for x, y in corners],
               "warped_size": [warped.shape[1], warped.shape[0]]},
              open(os.path.join(outdir, "corners.json"), "w"), ensure_ascii=False)

    qr_urls = detect_qrs(warped, img)
    open(os.path.join(outdir, "qr.txt"), "w").write(qr_urls[0] if qr_urls else "")
    json.dump(qr_urls, open(os.path.join(outdir, "qr_all.json"), "w"), ensure_ascii=False)
    print("QR:", qr_urls)

    t0 = time.time()
    from paddleocr import PaddleOCR
    ocr = PaddleOCR(lang="japan", enable_mkldnn=False, use_angle_cls=True)
    res = ocr.predict(os.path.join(outdir, "rectified.png"))
    out = []
    for r in res:
        d = r.json if hasattr(r, "json") else {}
        if isinstance(d, str):
            d = json.loads(d)
        inner = d.get("res", d)
        for t, s, p in zip(inner.get("rec_texts", []), inner.get("rec_scores", []), inner.get("rec_polys", [])):
            out.append({"text": t, "score": round(float(s), 3), "box": [[int(x), int(y)] for x, y in p]})
    json.dump(out, open(os.path.join(outdir, "ocr.json"), "w"), ensure_ascii=False, indent=1)
    print(f"OCR: {len(out)} lines, {round(time.time() - t0, 1)}s")


if __name__ == "__main__":
    main()
