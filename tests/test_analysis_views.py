"""分析用ビュー（sql/analysis_views.sql）のテスト。合成データのみを使う（実データ・映像由来の値は含まない）。

SQL の結果を、v_stats から Python（numpy）で独立に集計した参照実装と比べる。
参照実装は、第1〜3弾の定義（ready のみ、quick と quick 以外、対象選手が触球したディグ）を、SQL とは別に書き直したもの。
"""
import sqlite3

import numpy as np
import pytest

import analysis_views as AV
import generate_sample_data as GEN
import schema as S
from store import SqliteStore, StoreError

M = 9.0
SEEDS = (2026, 7, 99)
ROWS = 600                      # 既定の 100 行では、ready のカバーが 5 件ほどしかなく、各集団が薄くなる


def build(seed, n_rows=ROWS):
    s = SqliteStore(":memory:")
    GEN.populate(s, GEN.generate(seed, n_rows))
    s.load_analysis_views()
    return s


def cover_row(i, x, y, tempo="other", blockers=1, spiker=1, ready="ready"):
    return {"match_id": "M1", "set_no": 1, "score_us": 0, "score_them": 0, "action_type": "cover",
            "video_seconds": 100 + i, "rally_seq": i + 1, "cover_ready": ready, "attack_tempo": tempo,
            "cover_block_count": blockers, "spiker": spiker, "start_pos_x": x, "start_pos_y": y}


def dig_row(i, sx, sy, tx, ty, atk="spike", toucher="subject"):
    return {"match_id": "M1", "set_no": 1, "score_us": 0, "score_them": 0, "action_type": "dig",
            "video_seconds": 100 + i, "rally_seq": i + 1, "toucher": toucher, "attack_type": atk,
            "start_pos_x": sx, "start_pos_y": sy, "touch_pos_x": tx, "touch_pos_y": ty}


def manual_store(rows):
    s = SqliteStore(":memory:")
    s.add_match("M1", "s", "t", "o", "2030-01-01", 7)
    s.insert_many(rows)
    s.load_analysis_views()
    return s


def stats(s, series, grp):
    r = s.query("SELECT * FROM a_stats WHERE series = ? AND grp = ?", (series, grp))
    assert len(r) == 1, (series, grp)
    return r[0]


# ---------- 参照実装（SQL を使わない） ----------


def reference(rows):
    """{(series, grp): [値]}。v_stats の行（辞書）から、第1〜3弾の定義どおりに作る。"""
    out = {}

    def add(series, grp, v):
        out.setdefault((series, grp), []).append(v)

    for r in rows:
        if r["action_type"] == "cover" and r["cover_ready"] == "ready" \
                and r["start_pos_x"] is not None and r["start_pos_y"] is not None:
            x, y = r["start_pos_x"] * M, r["start_pos_y"] * M
            quick = "quick" if r["attack_tempo"] == "quick" else "other"
            add("cover_depth_m", "all", y)
            if r["spiker"] is not None:
                add("cover_depth_m", f"spiker={r['spiker']}", y)
                add("cover_lateral_m", f"spiker={r['spiker']}", x)
            add("cover_depth_m", f"tempo={quick}", y)
            if r["cover_block_count"] is not None:
                add("cover_depth_m", f"tempo={quick}|blockers={r['cover_block_count']}", y)
        if r["action_type"] == "dig" and r["toucher"] == "subject" \
                and None not in (r["start_pos_x"], r["start_pos_y"], r["touch_pos_x"], r["touch_pos_y"]):
            d = float(np.hypot(r["touch_pos_x"] * M - r["start_pos_x"] * M, r["touch_pos_y"] * M - r["start_pos_y"] * M))
            add("dig_move_m", "all", d)
            add("dig_move_m", f"attack_type={r['attack_type']}", d)
    return out


def assert_stats_match(s, ref):
    got = {(r["series"], r["grp"]): r for r in s.query("SELECT * FROM a_stats")}
    assert set(got) == set(ref)
    for key, vals in ref.items():
        g, a = got[key], np.array(vals)
        assert g["n"] == len(vals), key
        assert g["min_v"] == pytest.approx(a.min(), abs=1e-9), key
        assert g["max_v"] == pytest.approx(a.max(), abs=1e-9), key
        for col, p in (("q25", .25), ("median", .5), ("q75", .75)):
            assert g[col] == pytest.approx(float(np.quantile(a, p)), abs=1e-9), (key, col)
        assert g["n_le_3"] == int((a <= 3).sum()), key
        assert g["n_ge_3"] == int((a >= 3).sum()), key
        assert g["n_ge_1"] == int((a >= 1).sum()), key
        assert g["n_lt_0_5"] == int((a < 0.5).sum()), key


# ---------- 合成データ: SQL と参照実装の一致 ----------


@pytest.mark.parametrize("seed", SEEDS)
def test_stats_match_reference_on_synthetic_data(seed):
    s = build(seed)
    assert_stats_match(s, reference(s.query("SELECT * FROM v_stats")))


@pytest.mark.parametrize("seed", SEEDS)
def test_synthetic_slices_are_not_empty(seed):
    """一致テストが空の集団で素通りしないことの確認。"""
    s = build(seed)
    keys = {(r["series"], r["grp"]): r["n"] for r in s.query("SELECT series, grp, n FROM a_stats")}
    for grp in ("tempo=quick", "tempo=other"):
        assert keys[("cover_depth_m", grp)] >= 10
        for b in (1, 2, 3):
            assert keys[("cover_depth_m", f"{grp}|blockers={b}")] >= 2
    assert sum(1 for (se, g) in keys if se == "cover_depth_m" and g.startswith("spiker=")) >= 3
    for atk in ("spike", "chance_ball"):
        assert keys[("dig_move_m", f"attack_type={atk}")] >= 5
    assert s.query("SELECT COUNT(*) c FROM a_dig_move_far")[0]["c"] >= 1


@pytest.mark.parametrize("seed", SEEDS)
def test_far_rows_are_the_rows_with_distance_3m_or_more(seed):
    s = build(seed)
    far = s.query("SELECT * FROM a_dig_move_far")
    want = sorted((r["id"] for r in s.query("SELECT id, dist_m FROM a_dig_subject") if r["dist_m"] >= 3))
    assert sorted(r["id"] for r in far) == want
    assert [r["dist_m"] for r in far] == sorted((r["dist_m"] for r in far), reverse=True)
    assert all(r["video_timestamp"] and r["opponent"] for r in far)


@pytest.mark.parametrize("seed", SEEDS)
def test_cover_counts_match(seed):
    s = build(seed)
    rows = s.query("SELECT * FROM v_stats WHERE action_type = 'cover' AND start_pos_x IS NOT NULL")
    want = {}
    for r in rows:
        want[r["cover_ready"]] = want.get(r["cover_ready"], 0) + 1
    got = {r["cover_ready"]: r["n"] for r in s.query("SELECT * FROM a_cover_counts")}
    assert got == want and "moving" in got and "ready" in got


# ---------- 手作りの小さなデータ: 端の挙動 ----------


@pytest.mark.parametrize("ys", [[0.5], [0.1, 0.9], [0.1, 0.2, 0.9], [0.4, 0.1, 0.3, 0.2],
                                [0.05, 0.15, 0.25, 0.35, 0.45, 0.55, 0.65]])
def test_quantiles_are_linear_interpolation_for_small_n(ys):
    """n = 1, 2, 3, 4, 7（位置が整数になる場合と、ならない場合）。numpy の既定と一致する。"""
    s = manual_store([cover_row(i, 0.5, y) for i, y in enumerate(ys)])
    g = stats(s, "cover_depth_m", "all")
    a = np.array(ys) * M
    assert g["n"] == len(ys)
    assert g["q25"] == pytest.approx(float(np.quantile(a, .25)), abs=1e-9)
    assert g["median"] == pytest.approx(float(np.quantile(a, .5)), abs=1e-9)
    assert g["q75"] == pytest.approx(float(np.quantile(a, .75)), abs=1e-9)


def test_ties_do_not_change_quantiles():
    s = manual_store([cover_row(i, 0.5, y) for i, y in enumerate([0.2, 0.2, 0.2, 0.6, 0.6])])
    assert stats(s, "cover_depth_m", "all")["median"] == pytest.approx(0.2 * M)


def test_non_quick_includes_none_and_missing_tempo():
    """quick 以外は「quick ではない」で判定する。none や未記録（NULL）も other 側に入る。"""
    rows = [cover_row(0, 0.5, 0.1, tempo="quick"), cover_row(1, 0.5, 0.2, tempo="other"),
            cover_row(2, 0.5, 0.3, tempo="none"), cover_row(3, 0.5, 0.4, tempo=None)]
    s = manual_store(rows)
    assert stats(s, "cover_depth_m", "tempo=quick")["n"] == 1
    assert stats(s, "cover_depth_m", "tempo=other")["n"] == 3


def test_moving_and_no_position_rows_are_excluded_from_ready():
    rows = [cover_row(0, 0.5, 0.2), cover_row(1, 0.5, 0.3, ready="moving"), cover_row(2, None, None),
            cover_row(3, 0.5, 0.4, ready="none")]
    s = manual_store(rows)
    assert stats(s, "cover_depth_m", "all")["n"] == 1
    assert {r["cover_ready"]: r["n"] for r in s.query("SELECT * FROM a_cover_counts")} == {"ready": 1, "moving": 1, "none": 1}


def test_block_count_none_is_its_own_blockers_group_and_stays_in_tempo_group():
    s = manual_store([cover_row(0, 0.5, 0.2, blockers="none"), cover_row(1, 0.5, 0.3, blockers=2)])
    assert stats(s, "cover_depth_m", "tempo=other")["n"] == 2
    groups = [r["grp"] for r in s.query("SELECT grp FROM a_stats WHERE grp LIKE '%blockers=%'")]
    assert sorted(groups) == ["tempo=other|blockers=2", "tempo=other|blockers=none"]


def test_dig_distance_thresholds_and_filters():
    """3-4-5 の直角三角形（1.0 = 9 m）で距離を厳密にする。触れなかった行・位置なしの行は含めない。"""
    rows = [dig_row(0, 0.0, 0.0, 1 / 3, 0.0),                                  # 3.0 m ちょうど（1/3 × 9 = 3.0）
            dig_row(1, 0.0, 0.0, 0.0, 0.4 / 9),                                # 0.4 m
            dig_row(2, 0.0, 0.0, 0.0, 1 / 9, atk="chance_ball"),               # 1.0 m
            dig_row(3, 0.0, 0.0, 0.9, 0.9, toucher="none"),                    # 対象外（触れていない）
            dig_row(4, 0.0, 0.0, None, None)]                                  # 触球位置なし
    s = manual_store(rows)
    g = stats(s, "dig_move_m", "all")
    assert (g["n"], g["n_ge_3"], g["n_ge_1"], g["n_lt_0_5"]) == (3, 1, 2, 1)
    assert stats(s, "dig_move_m", "attack_type=chance_ball")["n"] == 1
    assert [r["dist_m"] for r in s.query("SELECT dist_m FROM a_dig_move_far")] == pytest.approx([3.0])


def test_outside_touch_positions_are_kept():
    s = manual_store([dig_row(0, 0.5, 0.5, 0.5, 1.2)])                         # 触球がエンドライン外
    assert stats(s, "dig_move_m", "all")["median"] == pytest.approx(0.7 * M)


# ---------- 読み込みの性質 ----------


def test_load_is_idempotent_and_does_not_change_the_db_file(tmp_path):
    p = tmp_path / "s.sqlite3"
    with SqliteStore(p) as s:
        GEN.populate(s, GEN.generate(2026, 200))
        before = s.query("SELECT type, name, sql FROM sqlite_master ORDER BY name")
        s.load_analysis_views()
        a = s.query("SELECT * FROM a_stats ORDER BY series, grp")
        s.load_analysis_views()
        assert s.query("SELECT * FROM a_stats ORDER BY series, grp") == a
        assert s.query("SELECT type, name, sql FROM sqlite_master ORDER BY name") == before
        temp = {r["name"] for r in s.query("SELECT name FROM sqlite_temp_master WHERE type = 'view'")}
        assert temp == set(AV.VIEW_NAMES)
    with SqliteStore(p) as s2:                                  # 値域の指紋が変わらず、再び開ける
        assert s2.warnings == []
        with pytest.raises(sqlite3.OperationalError):
            s2.conn.execute("SELECT * FROM a_stats")           # 別の接続には、ビューが無い
    c = sqlite3.connect(p)
    assert c.execute("SELECT value FROM schema_meta WHERE key = 'ddl_digest'").fetchone()[0] == S.ddl_digest()
    c.close()


def test_views_are_readable_with_store_query_and_stay_read_only():
    s = build(2026)
    assert s.query("SELECT COUNT(*) c FROM a_stats")[0]["c"] > 0
    with pytest.raises(StoreError):
        s.query("DELETE FROM stats")


def test_load_is_refused_inside_a_transaction():
    s = SqliteStore(":memory:")
    with s.transaction():
        with pytest.raises(StoreError):
            s.load_analysis_views()


def test_load_requires_a_recorded_db():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE t (a)")
    with pytest.raises(AV.AnalysisViewError):
        AV.load(c)


def test_load_rejects_old_sqlite(monkeypatch):
    monkeypatch.setattr(sqlite3, "sqlite_version_info", (3, 24, 0))
    monkeypatch.setattr(sqlite3, "sqlite_version", "3.24.0")
    with pytest.raises(StoreError):
        SqliteStore(":memory:").load_analysis_views()


def test_cli_missing_db_returns_2(tmp_path, capsys):
    assert AV.main(["--db", str(tmp_path / "none.sqlite3")]) == 2
    assert not (tmp_path / "none.sqlite3").exists()


def test_cli_report_runs_on_sample_db(tmp_path, capsys):
    p = tmp_path / "s.sqlite3"
    with SqliteStore(p) as s:
        GEN.populate(s, GEN.generate(2026, 300))
    assert AV.main(["--db", str(p)]) == 0
    out = capsys.readouterr().out
    assert "第1弾" in out and "第3弾" in out and "tempo=quick" in out
