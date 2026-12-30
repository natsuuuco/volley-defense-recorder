"""court_geom の単体テスト: 座標 → Zone / Sub / area / ext の判定、設定の読み書き、コート図のラベル位置。"""
import pytest

import court_geom as G

# ---------- classify: コート内 ----------


@pytest.mark.parametrize("x,y,zone", [
    (0.10, 0.10, 4), (0.50, 0.10, 3), (0.90, 0.10, 2),   # ネット側（左→右）
    (0.10, 0.90, 5), (0.50, 0.90, 6), (0.90, 0.90, 1),   # バック側（左→右）
])
def test_inside_zone_layout(x, y, zone):
    r = G.classify(x, y)
    assert r["inside"] is True
    assert r["zone"] == zone
    assert r["area"] == "court"
    assert r["ext"] == "none"
    assert r["dist_m"] == 0.0


@pytest.mark.parametrize("x,y,zone,sub", [
    (0.0, 0.0, 4, 1),        # 左ネット角はコート内
    (1.0, 0.0, 2, 3),        # 右ネット角
    (0.0, 1.0, 5, 7),        # 左エンド角
    (1.0, 1.0, 1, 9),        # 右エンド角
    (0.0, 0.5, 5, 1),        # y=0.5 ちょうどはバック側
    (0.5, 0.5, 6, 2),
    (1 / 3, 0.1, 3, 1),      # 縦の区切り線上は右側のZone
])
def test_inside_boundaries(x, y, zone, sub):
    r = G.classify(x, y)
    assert r["inside"] is True
    assert (r["zone"], r["sub"]) == (zone, sub)


# Zone4（ネット側・左）の3x3 を、各Subの中心で確認する。Sub は 1,2,3 / 4,5,6 / 7,8,9（ネット側が1段目）。
_ZONE4_SUBS = [((sc + 0.5) / 9, (sr + 0.5) / 6, sr * 3 + sc + 1) for sr in range(3) for sc in range(3)]
# Zone5（バック側・左）。y は 0.5 から始まる。
_ZONE5_SUBS = [((sc + 0.5) / 9, 0.5 + (sr + 0.5) / 6, sr * 3 + sc + 1) for sr in range(3) for sc in range(3)]


@pytest.mark.parametrize("x,y,sub", _ZONE4_SUBS)
def test_sub_numbering_front_left(x, y, sub):
    r = G.classify(x, y)
    assert (r["zone"], r["sub"]) == (4, sub)


@pytest.mark.parametrize("x,y,sub", _ZONE5_SUBS)
def test_sub_numbering_back_left(x, y, sub):
    r = G.classify(x, y)
    assert (r["zone"], r["sub"]) == (5, sub)


def test_classify_accepts_numeric_strings():
    assert G.classify("0.5", "0.9")["zone"] == 6


# ---------- classify: コート外 ----------


@pytest.mark.parametrize("x,y,area", [
    (-0.1, 0.5, "outside_left"),
    (1.1, 0.5, "outside_right"),
    (0.5, -0.1, "outside_front"),
    (0.5, 1.1, "outside_back"),
    (-0.1, -0.1, "outside_corner"),
    (1.1, 1.1, "outside_corner"),
    (-0.1, 1.1, "outside_corner"),
    (1.1, -0.1, "outside_corner"),
])
def test_outside_area(x, y, area):
    r = G.classify(x, y)
    assert r["inside"] is False
    assert r["area"] == area
    assert r["zone"] == "none" and r["sub"] == "none"


@pytest.mark.parametrize("x,y,dist,ext", [
    (-0.10, 0.5, 0.9, "level1"),
    (1.10, 0.5, 0.9, "level1"),
    (-0.20, 0.5, 1.8, "level2"),
    (-0.30, 0.5, 2.7, "level2"),
    (-0.40, 0.5, 3.6, "level3"),
    (0.5, -0.20, 1.8, "level2"),     # outside_front はネット面からの距離
    (0.5, 1.20, 1.8, "level2"),
    (0.5, -0.60, 5.4, "level3"),     # 相手コート側の深い位置
    (-1 / 9, -1 / 9, 2 ** 0.5, "level2"),   # 角は直線距離
])
def test_outside_distance_and_ext(x, y, dist, ext):
    r = G.classify(x, y)
    assert r["dist_m"] == pytest.approx(dist, abs=1e-3)
    assert r["ext"] == ext


def test_ext_threshold_is_inclusive_and_configurable():
    # x=-0.5 → 距離 4.5m（浮動小数点で正確に表せる値）
    st = {"ext_level1_max_m": 4.5, "ext_level2_max_m": 6.0}
    assert G.classify(-0.5, 0.5, st)["ext"] == "level1"
    st = {"ext_level1_max_m": 4.49, "ext_level2_max_m": 6.0}
    assert G.classify(-0.5, 0.5, st)["ext"] == "level2"
    st = {"ext_level1_max_m": 1.0, "ext_level2_max_m": 4.0}
    assert G.classify(-0.5, 0.5, st)["ext"] == "level3"


@pytest.mark.parametrize("d", [0.05, 0.15, 0.35, 0.8])
@pytest.mark.parametrize("y", [0.0, 0.3, 0.5, 1.0])
def test_left_right_symmetry_outside(d, y):
    left = G.classify(-d, y)
    right = G.classify(1 + d, y)
    assert left["ext"] == right["ext"]
    assert left["dist_m"] == pytest.approx(right["dist_m"], abs=1e-9)
    assert (left["area"], right["area"]) == ("outside_left", "outside_right")


# ---------- layout_cells ----------


def test_layout_cells_cover_all_zone_sub_pairs_once():
    cells = G.layout_cells()
    assert len(cells) == 54
    pairs = {(c["zone"], c["sub"]) for c in cells}
    assert pairs == {(z, s) for z in range(1, 7) for s in range(1, 10)}


def test_layout_cells_match_classify():
    for c in G.layout_cells():
        r = G.classify(c["x"], c["y"])
        assert (r["zone"], r["sub"]) == (c["zone"], c["sub"])


# ---------- 設定の読み書き ----------


def test_load_settings_defaults_when_file_missing(tmp_path):
    s = G.load_settings(tmp_path)
    assert s == G.DEFAULT_SETTINGS
    s["ext_level1_max_m"] = 99.0          # 返り値を変えても既定値は変わらない
    assert G.DEFAULT_SETTINGS["ext_level1_max_m"] == 1.0


def test_save_then_load_roundtrip_creates_directory(tmp_path):
    base = tmp_path / "data"
    saved = G.save_settings(base, {"ext_level1_max_m": 1.5, "ext_level2_max_m": "4"})
    assert saved == {"ext_level1_max_m": 1.5, "ext_level2_max_m": 4.0}
    assert (base / "position_settings.json").exists()
    assert G.load_settings(base) == saved


@pytest.mark.parametrize("l1,l2", [(2.0, 2.0), (3.0, 1.0), (0.0, 1.0), (-1.0, 2.0)])
def test_save_settings_rejects_invalid_thresholds(tmp_path, l1, l2):
    with pytest.raises(ValueError, match="閾値"):
        G.save_settings(tmp_path, {"ext_level1_max_m": l1, "ext_level2_max_m": l2})
    assert not (tmp_path / "position_settings.json").exists()


def test_load_settings_falls_back_on_corrupted_json(tmp_path):
    (tmp_path / "position_settings.json").write_text("{broken", encoding="utf-8")
    assert G.load_settings(tmp_path) == G.DEFAULT_SETTINGS


def test_load_settings_falls_back_on_non_numeric_value(tmp_path):
    (tmp_path / "position_settings.json").write_text('{"ext_level1_max_m": "abc"}', encoding="utf-8")
    assert G.load_settings(tmp_path) == G.DEFAULT_SETTINGS


def test_load_settings_ignores_unknown_keys_and_merges_partial(tmp_path):
    (tmp_path / "position_settings.json").write_text('{"ext_level2_max_m": 5, "unknown": 1}', encoding="utf-8")
    s = G.load_settings(tmp_path)
    assert s == {"ext_level1_max_m": 1.0, "ext_level2_max_m": 5.0}
