"""校正の往復テスト（#11b）。画像・映像・実データは使わない。

合成のカメラ（ピンホール＋レンズ歪み）で、床の既知の点（コート座標 x, y）を画面の画素に投影し、
  1. その画素のうち 10 個の基準点を /calib_manual に渡して校正し、
  2. 床の格子点・線上の点を、画素 → /pix2court で床の座標へ戻して、元の座標と比較する。
  3. /overlay の線・ラベルの画素を /pix2court で戻し、線が境界値（0, 1/3, 0.5, …）に戻るかを確認する。

順方向（床 → 画素）は、court_calib の関数を使わず、このファイルで独立に書く（逆変換の誤りを打ち消さないため）。
座標の向き（docs の定義）: side='left' は守備コートが画面左。守備側がネットに向かって立つと、画面の上（奥サイドライン）が左手側。
注意: 向きの規則（side と x・y の対応）は、court_calib のドキュメントの定義を、ここに独立に書き写したものである。
"""
import json
import math

import numpy as np
import pytest

import court_calib as C
import court_geom as G
import recorder as R

W, H_IMG = 1280, 720
CENTER = (W / 2.0, H_IMG / 2.0)
K_TRUE = 0.028                     # 放送映像で実測された値の目安（court_calib のドキュメント）
PROFILE = "example_venue"
MM = 0.001


# ---------- 合成カメラ（court_calib に依存しない順方向の投影） ----------

def _camera():
    pos = np.array([1.5, 30.0, 12.0])                         # (u, v, 高さ)。手前サイドラインの外から、少し右にずらして見下ろす
    target = np.array([-0.5, 4.5, 0.0])
    f = target - pos; f /= np.linalg.norm(f)
    r = np.array([-f[1], f[0], 0.0]); r /= np.linalg.norm(r)
    if r[0] < 0:
        r = -r                                                # 画面の右が +u
    up = np.array([0.0, 0.0, 1.0]) - f[2] * f; up /= np.linalg.norm(up)
    return pos, f, r, up, 1000.0


CAM = _camera()


def floor_to_undistorted_px(u, v):
    pos, f, r, up, fl = CAM
    d = np.array([u, v, 0.0]) - pos
    z = d @ f
    return np.array([CENTER[0] + fl * (d @ r) / z, CENTER[1] - fl * (d @ up) / z])


def apply_lens(pu, k):
    """補正後の画素 → 画像上の画素（除算モデルの逆。固定点反復で解く。court_calib.distort は使わない）。"""
    pu = np.asarray(pu, float); c = np.array(CENTER)
    pd = pu.copy()
    for _ in range(200):
        r2 = (((pd - c) / C.FS) ** 2).sum()
        pd = c + (pu - c) * (1 + k * r2)
    return pd


def xy_to_uv(x, y, side):
    return (-9.0 * y, 9.0 * x) if side == "left" else (9.0 * y, 9.0 - 9.0 * x)


def court_px(x, y, side, k=K_TRUE):
    u, v = xy_to_uv(x, y, side)
    return apply_lens(floor_to_undistorted_px(u, v), k)


def ref_points(side, k=K_TRUE, noise=0.0, seed=0):
    rng = np.random.default_rng(seed)
    pts = []
    for name, (u, v) in C.POINTS.items():
        p = apply_lens(floor_to_undistorted_px(u, v), k) + rng.normal(0, noise, 2)
        pts.append({"name": name, "px": float(p[0]), "py": float(p[1])})
    return pts


# ---------- 準備 ----------

@pytest.fixture
def calib(api, tmp_path, monkeypatch):
    """会場プロファイル example_venue（lens_k あり）と、lens_k なし（no_lens）を一時ファイルに作り、校正の呼び出しを返す。"""
    prof = tmp_path / "venue_profiles.json"
    base = {"label": "x", "free_rgb": [0, 0, 0], "free_tol": 42, "center_rgb": None, "center_tol": 42, "line_min": 235}
    prof.write_text(json.dumps({PROFILE: {**base, "lens_k": K_TRUE}, "no_lens": base}), encoding="utf-8")
    monkeypatch.setattr(R, "PROFILES", prof)

    def run(side, profile=PROFILE, noise=0.0, seed=0, k_img=K_TRUE):
        code, out = api.post("/calib_manual", {"profile": profile, "points": ref_points(side, k_img, noise, seed)})
        assert code == 200 and out["ok"], out
        return out
    return api, run


def to_court(api, cal, side, px, py):
    code, out = api.post("/pix2court", {"H": cal["H"], "side": side, "px": float(px), "py": float(py), "lens": cal["lens"]})
    assert code == 200 and out["ok"], out
    return out


def grid():
    """格子点（コート内、線上、コート外 1〜3m の範囲）。"""
    xs = [-1 / 3, -1 / 9, 0.0, 1 / 9, 1 / 3, 0.5, 2 / 3, 8 / 9, 1.0, 1 + 1 / 9, 1 + 1 / 3]
    ys = [-1 / 3, -1 / 9, 0.0, 1 / 6, 1 / 3, 0.5, 2 / 3, 5 / 6, 1.0, 1 + 1 / 9]
    return [(x, y) for x in xs for y in ys]


# ---------- 合成カメラ自体の健全性 ----------

def test_synthetic_camera_orientation_is_as_documented():
    # 奥サイドライン（v=0）は画面の上、手前（v=9）は下。+u は画面の右。レンズ歪み後も同じ。
    assert floor_to_undistorted_px(0, 0)[1] < floor_to_undistorted_px(0, 9)[1]
    assert floor_to_undistorted_px(-9, 4.5)[0] < floor_to_undistorted_px(9, 4.5)[0]
    for side in ("left", "right"):
        pts = [court_px(x, y, side) for x, y in grid()]
        assert all(0 < p[0] < W and 0 < p[1] < H_IMG for p in pts), side            # 格子点は全て画面内
    assert np.allclose(apply_lens([100.0, 50.0], 0.0), [100.0, 50.0])


# ---------- 校正 → 画素 → 床の座標 ----------

@pytest.mark.parametrize("side", ["left", "right"])
def test_calibration_recovers_floor_coordinates(calib, side):
    api, run = calib
    cal = run(side)
    assert cal["grade"] == "good" and cal["rms"] < 0.01 and cal["k_source"] == "profile"
    worst = 0.0
    for x, y in grid():
        px, py = court_px(x, y, side)
        out = to_court(api, cal, side, px, py)
        err = math.hypot(out["x"] - x, out["y"] - y) * 9.0
        worst = max(worst, err)
        assert err < 2 * MM, (x, y, out["x"], out["y"], err)
    assert worst < 2 * MM


@pytest.mark.parametrize("side", ["left", "right"])
def test_classification_of_returned_points_matches_expected(calib, side):
    api, run = calib
    cal = run(side)
    for x, y in grid():
        px, py = court_px(x, y, side)
        out = to_court(api, cal, side, px, py)
        exp = G.classify(x, y, R.SETTINGS)
        # 区切り線上・コートの外周上の点は、数 mm の誤差でどちらの側にも出うるため、区分の比較から除く
        near_edge = min(abs(x * 3 - round(x * 3)), abs(x * 9 - round(x * 9)), abs(y * 6 - round(y * 6)), abs(y - .5)) * 9 < 0.005
        if not near_edge:
            assert (out["zone"], out["sub"], out["area"]) == (exp["zone"], exp["sub"], exp["area"]), (x, y, out)


@pytest.mark.parametrize("side", ["left", "right"])
def test_integer_pixel_click_error_is_within_rounding_bound(calib, side):
    """画面のクリックは整数画素。丸めの上限（0.5px × 床上の 1px あたりの距離の和）以内で戻る。"""
    api, run = calib
    cal = run(side)
    for x, y in grid():
        px, py = (round(v) for v in court_px(x, y, side))
        out = to_court(api, cal, side, px, py)
        bound = 0.5 * (out["sens"]["h_cm"] + out["sens"]["v_cm"]) / 100 + 2 * MM
        # 丸める前の画素から決まる床の点との差が、丸め誤差の範囲に収まる（0.1cm の表示丸めの余裕を含む）
        assert math.hypot(out["x"] - x, out["y"] - y) * 9.0 < bound + 0.001, (x, y, out["sens"])


def test_noisy_reference_points_degrade_gracefully(calib):
    api, run = calib
    cal = run("left", noise=0.4, seed=1)
    assert cal["grade"] == "good" and 0.05 < cal["rms"] <= 2.5
    errs = []
    for x, y in grid():
        if 0 <= x <= 1 and 0 <= y <= 1:
            out = to_court(api, cal, "left", *court_px(x, y, "left"))
            errs.append(math.hypot(out["x"] - x, out["y"] - y) * 9.0)
    assert max(errs) < 0.15, max(errs)                 # 基準点の誤差 0.4px 程度なら、コート内で 15cm 以内


def test_ignoring_lens_distortion_is_detected_by_this_test(calib):
    """陰性対照: 画像は歪んでいるのに lens_k なしで校正すると、往復の誤差が大きくなる（このテストの検出力の確認）。"""
    api, run = calib
    cal = run("left", profile="no_lens", k_img=K_TRUE)
    worst = max(math.hypot(o["x"] - x, o["y"] - y) * 9.0
                for x, y in grid() for o in [to_court(api, cal, "left", *court_px(x, y, "left"))])
    assert worst > 0.02, worst


def test_wrong_side_is_detected_by_this_test(calib):
    api, run = calib
    cal = run("left")
    x, y = 0.2, 0.3
    out = to_court(api, cal, "right", *court_px(x, y, "left"))
    assert math.hypot(out["x"] - x, out["y"] - y) > 0.2


# ---------- 重ね描き（/overlay）→ 画素 → 床の座標: 線が境界値に戻る ----------

def _dist_to_set(v, targets):
    return min(abs(v - t) for t in targets)


def _check_line_points(kind, x, y):
    """overlay の線の種類ごとに、戻った座標が満たすべき境界条件の誤差（m）を返す。"""
    if kind == "court":
        on = min(_dist_to_set(x, (0, 1)) if -MM / 9 <= y <= 1 + MM / 9 else 9, _dist_to_set(y, (0, 1)) if -MM / 9 <= x <= 1 + MM / 9 else 9)
    elif kind == "zone":
        on = min(_dist_to_set(x, (1 / 3, 2 / 3)) if -MM / 9 <= y <= 1 + MM / 9 else 9, _dist_to_set(y, (.5,)) if -MM / 9 <= x <= 1 + MM / 9 else 9)
    elif kind == "sub":
        on = min(_dist_to_set(x, [i / 9 for i in (1, 2, 4, 5, 7, 8)]) if -MM / 9 <= y <= 1 + MM / 9 else 9,
                 _dist_to_set(y, [i / 6 for i in (1, 2, 4, 5)]) if -MM / 9 <= x <= 1 + MM / 9 else 9)
    elif kind == "net":
        on = abs(y)
    elif kind in ("out1", "out3"):
        m = 1 / 9 if kind == "out1" else 1 / 3
        on = min(_dist_to_set(x, (-m, 1 + m)) if -m - MM / 9 <= y <= 1 + m + MM / 9 else 9,
                 _dist_to_set(y, (-m, 1 + m)) if -m - MM / 9 <= x <= 1 + m + MM / 9 else 9)
    else:
        return 0.0
    return on * 9.0


@pytest.mark.parametrize("side", ["left", "right"])
def test_overlay_lines_map_back_to_their_boundary_values(calib, side):
    api, run = calib
    cal = run(side)
    code, ov = api.post("/overlay", {"H": cal["H"], "side": side, "sub": True, "lens": cal["lens"]})
    assert code == 200 and ov["ok"]
    kinds = {ln["kind"] for ln in ov["lines"]}
    assert {"court", "zone", "sub", "net", "out1", "out3", "opp"} <= kinds
    worst = {}
    for ln in ov["lines"]:
        for px, py in ln["pts"]:
            out = to_court(api, cal, side, px, py)
            e = _check_line_points(ln["kind"], out["x"], out["y"])
            worst[ln["kind"]] = max(worst.get(ln["kind"], 0.0), e)
    assert all(e < 2 * MM for e in worst.values()), worst


@pytest.mark.parametrize("side", ["left", "right"])
def test_overlay_labels_map_back_to_their_zone_and_sub(calib, side):
    api, run = calib
    cal = run(side)
    code, ov = api.post("/overlay", {"H": cal["H"], "side": side, "sub": True, "lens": cal["lens"]})
    assert len(ov["labels"]) == 54
    for lb in ov["labels"]:
        out = to_court(api, cal, side, lb["px"], lb["py"])
        assert (out["zone"], out["sub"]) == (lb["zone"], lb["sub"]), (lb, out)


def test_overlay_and_click_are_consistent_with_independent_projection(calib):
    """overlay が描く線の画素が、独立に投影した画素と一致する（描画と変換が同じ誤りを共有していないこと）。"""
    api, run = calib
    cal = run("left")
    _, ov = api.post("/overlay", {"H": cal["H"], "side": "left", "sub": False, "lens": cal["lens"]})
    court = [ln for ln in ov["lines"] if ln["kind"] == "court"]
    corners = {(0, 0): None, (1, 0): None, (1, 1): None, (0, 1): None}
    for (x, y) in corners:
        exp = court_px(x, y, "left")
        got = min((np.array(p) for ln in court for p in ln["pts"]), key=lambda p: np.linalg.norm(p - exp))
        assert np.linalg.norm(got - exp) < 0.05, ((x, y), got, exp)         # 0.05px 以内


def test_manual_calibration_rejects_too_few_points(api):
    code, out = api.post("/calib_manual", {"points": ref_points("left")[:3]})
    assert code >= 400 and out["ok"] is False
