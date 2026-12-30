"""画面ショット → コート座標の射影変換（numpy + Pillow）。

世界座標 (u,v) [m]: u=コート長さ方向（画面左→右, ネット=0, 左エンド=-9, 右エンド=+9）,
                    v=幅方向（画面上=奥サイドライン=0 → 画面下=手前サイドライン=9）
基準点はラインの「外縁」で統一（エンド/サイドライン=コート外側の縁、アタックライン=後方側の縁）。

レンズ歪み: 放送映像は画面の端ほど直線が外側へ伸びる（実測 k≈+0.028）。除算モデル
  p_補正後 = c + (p_画像 - c) / (1 + k·|(p_画像 - c)/640|²)   （c=映像領域の中心）
で補正してから射影変換する。k は会場プロファイルの lens_k（未設定なら、両エンドラインが見えるフレームから自動推定）。
"""
import base64, io, math
import numpy as np
from PIL import Image
from court_geom import COURT_M

FS = 640.0  # 歪み補正の正規化スケール(px)


def lens_center(a):
    rows = np.where(a.sum(axis=(1, 2)) > 20000)[0]
    return (a.shape[1] / 2.0, (int(rows.min()) + int(rows.max())) / 2.0)


def undistort(P, k, c):
    P = np.atleast_2d(np.asarray(P, float)); c = np.asarray(c, float)
    d = P - c
    r2 = ((d / FS) ** 2).sum(axis=1, keepdims=True)
    return c + d / (1 + k * r2)


def distort(P, k, c):
    """undistort の逆変換（補正後座標 → 画像上の座標）"""
    P = np.atleast_2d(np.asarray(P, float)); c = np.asarray(c, float)
    if abs(k) < 1e-12:
        return P.copy()
    d = P - c
    ru = np.linalg.norm(d, axis=1, keepdims=True) / FS
    ru_s = np.maximum(ru, 1e-9)
    rd = (1 - np.sqrt(np.maximum(1 - 4 * k * ru_s ** 2, 0))) / (2 * k * ru_s)
    return c + d * np.where(ru > 1e-9, rd / ru_s, 1.0)


U = {"EL_left": -9.0, "AL_left": -3.0, "CL": 0.0, "AL_right": 3.0, "EL_right": 9.0}
V = {"far": 0.0, "near": 9.0}
LABEL_U = {"EL_left": "左エンドライン", "AL_left": "左アタックライン", "CL": "センターライン",
           "AL_right": "右アタックライン", "EL_right": "右エンドライン"}
LABEL_V = {"far": "奥サイドライン(画面上)", "near": "手前サイドライン(画面下)"}
POINTS = {f"{a}×{b}": (U[a], V[b]) for a in U for b in V}


def meta():
    return [{"name": k, "label": f"{LABEL_U[k.split('×')[0]]}×{LABEL_V[k.split('×')[1]]}", "u": w[0], "v": w[1]}
            for k, w in POINTS.items()]


# ---------- 幾何 ----------
def _norm_T(P):
    c = P.mean(0)
    s = math.sqrt(2) / max(1e-9, np.mean(np.linalg.norm(P - c, axis=1)))
    return np.array([[s, 0, -s * c[0]], [0, s, -s * c[1]], [0, 0, 1]])


def dlt(Wd, Im):
    Wd = np.asarray(Wd, float); Im = np.asarray(Im, float)
    Tw, Ti = _norm_T(Wd), _norm_T(Im)
    Wn = (Tw @ np.c_[Wd, np.ones(len(Wd))].T).T
    In = (Ti @ np.c_[Im, np.ones(len(Im))].T).T
    A = []
    for (x, y, _), (u, v, _) in zip(Wn, In):
        A.append([-x, -y, -1, 0, 0, 0, u * x, u * y, u])
        A.append([0, 0, 0, -x, -y, -1, v * x, v * y, v])
    _, _, vt = np.linalg.svd(np.array(A))
    H = np.linalg.inv(Ti) @ vt[-1].reshape(3, 3) @ Tw
    return H / H[2, 2]


def proj(H, w):
    w = np.atleast_2d(np.asarray(w, float))
    p = (H @ np.c_[w, np.ones(len(w))].T).T
    return p[:, :2] / p[:, 2:3]


def unproj(H, p):
    p = np.atleast_2d(np.asarray(p, float))
    w = (np.linalg.inv(H) @ np.c_[p, np.ones(len(p))].T).T
    return w[:, :2] / w[:, 2:3]


def uv_to_xy(u, v, side):
    """世界(u,v) → 守備コート座標(x,y)。side='left'=守備コートが画面左, 'right'=画面右"""
    return (v / COURT_M, -u / COURT_M) if side == "left" else ((COURT_M - v) / COURT_M, u / COURT_M)


def xy_to_uv(x, y, side):
    return (-y * COURT_M, x * COURT_M) if side == "left" else (y * COURT_M, COURT_M - x * COURT_M)


def pix_to_court(H, side, px, py, k=0.0, c=(0.0, 0.0)):
    u, v = unproj(H, undistort([px, py], k, c))[0]
    x, y = uv_to_xy(u, v, side)
    # 1px あたりの床上距離（cm）
    sens = []
    for d in ((1, 0), (0, 1)):
        u2, v2 = unproj(H, undistort([px + d[0], py + d[1]], k, c))[0]
        sens.append(math.hypot(u2 - u, v2 - v) * 100)
    return float(x), float(y), {"h_cm": round(sens[0], 1), "v_cm": round(sens[1], 1)}


# ---------- 画像 ----------
def decode_image(data_url):
    b = data_url.split(",", 1)[1] if data_url.startswith("data:") else data_url
    return np.array(Image.open(io.BytesIO(base64.b64decode(b))).convert("RGB")).astype(int)


def color_mask(a, rgb, tol):
    return np.abs(a - np.array(rgb)).max(axis=2) <= tol


def _runs(mask1d, lo, hi, minrun):
    out, s = [], None
    seg = mask1d[lo:hi]
    for i, v in enumerate(seg):
        if v and s is None:
            s = i
        if (not v) and s is not None:
            if i - s >= minrun:
                out.append((lo + s, lo + i - 1))
            s = None
    if s is not None and len(seg) - s >= minrun:
        out.append((lo + s, hi - 1))
    return out


def _tls(P):
    c = P.mean(0)
    _, _, vt = np.linalg.svd(P - c)
    return vt[1], c


def _ransac(P, tol=1.5, it=300, min_inl=20, seed=0):
    P = np.asarray(P, float)
    if len(P) < max(8, min_inl):
        return None
    rng = np.random.default_rng(seed)
    best = None
    for _ in range(it):
        i, j = rng.choice(len(P), 2, replace=False)
        d = P[j] - P[i]
        L = np.hypot(*d)
        if L < 30:
            continue
        n = np.array([-d[1], d[0]]) / L
        inl = np.abs((P - P[i]) @ n) < tol
        if best is None or inl.sum() > best.sum():
            best = inl
    if best is None or best.sum() < min_inl:
        return None
    n, c = _tls(P[best])
    inl = np.abs((P - c) @ n) < tol
    if inl.sum() < min_inl:
        return None
    n, c = _tls(P[inl])
    return {"n": n, "c": c, "inl": int(inl.sum()), "tot": len(P), "mask": inl}


def _intersect(l1, l2):
    A = np.array([l1["n"], l2["n"]])
    if abs(np.linalg.det(A)) < 1e-6:
        return None
    return np.linalg.solve(A, np.array([l1["n"] @ l1["c"], l2["n"] @ l2["c"]]))


def extract_points(a, prof):
    """プロファイル（フリーゾーン色・中央エリア色）に基づき各ラインの外縁の点列を抽出（画像座標のまま）"""
    H_, W_ = a.shape[:2]
    rows = np.where(a.sum(axis=(1, 2)) > 20000)[0]
    y0, y1 = int(rows.min()), int(rows.max())
    F = color_mask(a, prof["free_rgb"], prof.get("free_tol", 42))
    rf = F.mean(axis=1)
    groups, s = [], None
    for y in range(y0, y1 + 2):
        on = y <= y1 and rf[y] > 0.30
        if on and s is None:
            s = y
        if (not on) and s is not None:
            if 10 <= y - s <= 90:
                groups.append((s, y - 1))
            s = None
    best = None
    for i in range(len(groups)):
        for j in range(i + 1, len(groups)):
            gap = groups[j][0] - groups[i][1]
            if 100 <= gap <= 450 and (best is None or gap < best[0]):
                best = (gap, groups[i], groups[j])
    if best is None:
        raise ValueError("フリーゾーン色の帯（奥・手前サイドライン外側）を検出できません。色プロファイルを確認してください。")
    far_g, near_g = best[1], best[2]
    far, near = [], []
    for x in range(0, W_, 2):
        r = [q for q in _runs(F[:, x], far_g[0] - 6, far_g[1] + 14, 5) if far_g[0] <= q[1] <= far_g[1] + 8]
        if r:
            far.append((x, r[-1][1] + 0.5))
        r = [q for q in _runs(F[:, x], near_g[0] - 14, near_g[1] + 8, 5) if near_g[0] - 8 <= q[0] <= near_g[1]]
        if r:
            near.append((x, r[0][0] - 0.5))
    ya, yb = far_g[1] + 8, near_g[0] - 8
    EL, ER = [], []
    for y in range(ya, yb, 2):
        runs = _runs(F[y], 0, W_, 6)
        for (s_, e_) in runs:
            if e_ < W_ * 0.40 and F[y, e_ + 1:e_ + 21].mean() < 0.3:
                EL.append((e_ + 0.5, y)); break
        for (s_, e_) in reversed(runs):
            if s_ > W_ * 0.60 and F[y, max(0, s_ - 20):s_].mean() < 0.3:
                ER.append((s_ - 0.5, y)); break
    AL, AR = [], []
    if prof.get("center_rgb"):
        Cm = color_mask(a, prof["center_rgb"], prof.get("center_tol", 42)) & ~F
        sub = Cm[ya:yb]
        if sub.sum() > 500:
            cx = float(np.median(np.where(sub)[1]))
            lm = prof.get("line_min", 235)
            for y in range(ya, yb, 2):
                runs_c = [q for q in _runs(Cm[y], int(max(0, cx - W_ * 0.25)), int(min(W_, cx + W_ * 0.25)), 30)]
                white = (a[y, :, 0] >= lm) & (a[y, :, 1] >= lm) & (a[y, :, 2] >= lm - 5)
                if not runs_c:
                    continue
                l_edge, r_edge = runs_c[0][0], runs_c[-1][1]
                x = l_edge - 1; k = 0
                while x > 0 and not white[x] and k < 6:
                    x -= 1; k += 1
                if white[x]:
                    while x > 0 and white[x]:
                        x -= 1
                    AL.append((x + 0.5, y))
                x = r_edge + 1; k = 0
                while x < W_ - 1 and not white[x] and k < 6:
                    x += 1; k += 1
                if white[x]:
                    while x < W_ - 1 and white[x]:
                        x += 1
                    AR.append((x - 0.5, y))
    return {"far": far, "near": near, "EL_left": EL, "EL_right": ER, "AL_left": AL, "AL_right": AR}, lens_center(a)


MIN_INL = {"far": 100, "near": 100, "EL_left": 20, "EL_right": 20, "AL_left": 25, "AL_right": 25}


def fit_lines_from_raw(raw, k, c, tol=1.5):
    fits = {}
    for key, P in raw.items():
        if len(P):
            f = _ransac(undistort(P, k, c), tol, min_inl=MIN_INL[key])
            if f:
                fits[key] = f
    return fits


def detect_lines(a, prof, k=0.0):
    raw, c = extract_points(a, prof)
    return fit_lines_from_raw(raw, k, c)


def estimate_k(raw, c):
    """6本のラインがすべて取れているとき、8基準点の再投影誤差が最小になる k を推定する。取れなければ None"""
    base = {}
    for key, P in raw.items():
        P = np.asarray(P, float)
        f = _ransac(P, 3.0, min_inl=MIN_INL[key]) if len(P) else None
        if not f:
            return None
        base[key] = P[f["mask"]]

    def rms_for(k):
        fits = {}
        for key, P in base.items():
            n, c0 = _tls(undistort(P, k, c))
            fits[key] = {"n": n, "c": c0}
        pts = _points_from_fits(fits)
        names = [n for n in pts if n.split("×")[0] in ("AL_left", "AL_right", "EL_left", "EL_right")]
        if len(names) < 8:
            return 1e9
        return float(np.sqrt((_fit(names, pts)[1] ** 2).mean()))
    grid = np.linspace(-0.08, 0.12, 41)
    k0 = grid[int(np.argmin([rms_for(k) for k in grid]))]
    fine = np.linspace(k0 - 0.005, k0 + 0.005, 21)
    vals = [rms_for(k) for k in fine]
    kb = float(fine[int(np.argmin(vals))])
    return kb, min(vals), rms_for(0.0)


def _points_from_fits(fits):
    pts = {}
    for name, w in POINTS.items():
        a, b = name.split("×")
        if a in fits and b in fits:
            p = _intersect(fits[a], fits[b])
            if p is not None and -600 < p[0] < 1900 and -300 < p[1] < 1400:
                pts[name] = p
    return pts


def _fit(names, pts):
    Wd = [POINTS[n] for n in names]; Im = [pts[n] for n in names]
    H = dlt(Wd, Im)
    res = np.linalg.norm(proj(H, Wd) - np.array(Im), axis=1)
    return H, res


def _grade(rms, n):
    if n < 6:
        return "nocheck"
    return "good" if rms <= 2.5 else ("warn" if rms <= 5 else "bad")


def auto_calibrate(a, prof):
    raw, c = extract_points(a, prof)
    est = estimate_k(raw, c)
    kp = prof.get("lens_k")
    # A per-frame estimate is preferable when all required court lines are visible.
    # Use the venue value only as a fallback for frames that cannot estimate k.
    if est is not None:
        k, src = est[0], "estimated"
    elif kp is not None:
        k, src = float(kp), "profile"
    else:
        k, src = 0.0, "none"
    fits = fit_lines_from_raw(raw, k, c)
    if "far" not in fits or "near" not in fits:
        raise ValueError("サイドラインを検出できません。")
    pts = _points_from_fits(fits)
    base = [n for n in pts if n.startswith("AL_") or n.startswith("CL")]
    cand = []
    for S in (["EL_left", "EL_right"], ["EL_left"], ["EL_right"], []):
        names = base + [n for n in pts if n.split("×")[0] in S]
        if len(names) >= 4 and sum(n.endswith("far") for n in names) >= 2 and sum(n.endswith("near") for n in names) >= 2:
            H, res = _fit(names, pts)
            cand.append((S, names, H, res, float(np.sqrt((res ** 2).mean()))))
    if not cand:
        raise ValueError("基準点が4点未満です（アタックライン/エンドラインを検出できません）。手動で基準点を指定してください。")
    full = [c for c in cand if len(c[1]) >= 6]
    if full:
        both = [c for c in full if len(c[0]) == 2]
        pick = both[0] if both and both[0][4] <= 1.5 else min(full, key=lambda c: c[4])
    else:
        pick = max(cand, key=lambda c: len(c[1]))
    S, names, H, res, rms = pick
    out = _result(H, names, pts, res, rms, "auto", k, c)
    out["note"] = "使用: " + "、".join(sorted({n.split('×')[0] for n in names})) + f" / {len(names)}点"
    out["k_est"] = None if est is None else round(est[0], 4)
    out["k_source"] = src
    return out


def _result(H, names, pts, res, rms, source, k=0.0, c=(0.0, 0.0), shown=None):
    """pts は補正後座標。points の px,py は画面表示用に画像座標へ戻す（shown があればそれを使う）"""
    pl = []
    for n, r in zip(names, res):
        px, py = (shown[n] if shown else distort(pts[n], k, c)[0])
        pl.append({"name": n, "u": POINTS[n][0], "v": POINTS[n][1], "px": float(px), "py": float(py), "res": round(float(r), 2)})
    return {"H": [float(v) for v in H.flatten()], "rms": round(rms, 2), "grade": _grade(rms, len(names)),
            "source": source, "lens": {"k": round(float(k), 5), "cx": float(c[0]), "cy": float(c[1])}, "points": pl}


def manual_calibrate(points, k=0.0, c=(640.0, 360.0)):
    shown = {p["name"]: (float(p["px"]), float(p["py"])) for p in points if p["name"] in POINTS}
    pts = {n: undistort(v, k, c)[0] for n, v in shown.items()}
    names = list(pts)
    if len(names) < 4 or sum(n.endswith("far") for n in names) < 2 or sum(n.endswith("near") for n in names) < 2:
        raise ValueError("手動校正は4点以上、かつ奥・手前サイドライン上の点を各2点以上指定してください。")
    H, res = _fit(names, pts)
    out = _result(H, names, pts, res, float(np.sqrt((res ** 2).mean())), "manual", k, c, shown)
    out["note"] = f"手動 {len(names)}点"
    out["k_source"] = "profile" if abs(float(k)) > 1e-12 else "none"
    return out


# ---------- 重ね描き ----------
def overlay(Hflat, side, show_sub=True, k=0.0, c=(0.0, 0.0)):
    H = np.array(Hflat, float).reshape(3, 3)
    lens_center_xy = c

    def P(x, y):
        u, v = xy_to_uv(x, y, side)
        return distort(proj(H, [[u, v]]), k, lens_center_xy)[0].tolist()

    lines = []

    def seg(p, q, kind, n=24):
        pts = [P(p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t) for t in np.linspace(0, 1, n)]
        lines.append({"kind": kind, "pts": pts})

    m1, m3 = 1 / 9, 3 / 9
    for kind, m in (("out1", m1), ("out3", m3)):
        corners = [(-m, -m), (1 + m, -m), (1 + m, 1 + m), (-m, 1 + m)]
        for i in range(4):
            seg(corners[i], corners[(i + 1) % 4], kind)
    corners = [(0, 0), (1, 0), (1, 1), (0, 1)]
    for i in range(4):
        seg(corners[i], corners[(i + 1) % 4], "court")
    for t in (1 / 3, 2 / 3):
        seg((t, 0), (t, 1), "zone")
    seg((0, .5), (1, .5), "zone")
    if show_sub:
        for t in (1 / 9, 2 / 9, 4 / 9, 5 / 9, 7 / 9, 8 / 9):
            seg((t, 0), (t, 1), "sub")
        for ty in (1 / 6, 2 / 6, 4 / 6, 5 / 6):
            seg((0, ty), (1, ty), "sub")
    # 相手コート外周（参考）とセンターライン
    for (p, q) in (((0, 0), (0, -1)), ((1, 0), (1, -1)), ((0, -1), (1, -1))):
        seg(p, q, "opp")
    seg((-m3, 0), (1 + m3, 0), "net")
    from court_geom import layout_cells
    labels = []
    for c_ in layout_cells():
        px, py = P(c_["x"], c_["y"])
        labels.append({"px": px, "py": py, "zone": c_["zone"], "sub": c_["sub"]})
    return {"lines": lines, "labels": labels}
