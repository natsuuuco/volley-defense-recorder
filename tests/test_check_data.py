"""check_data（stats の整合性チェック）のテスト。

DB（メモリ上の SqliteStore）に合成の行を入れ、v_stats の形で check() に渡す。実データは使わない。
各検査につき、正常な行で指摘が出ないこと、1項目だけ壊した行で該当の指摘が出ることを確認する。
"""
import hashlib

import pytest

import check_data as CD
import court_geom as G
from store import SqliteStore


def pos(prefix, x, y, area=True):
    """座標から Zone/Sub（と area/ext）を、判定関数どおりに埋めた位置の列。"""
    c = G.classify(x, y)
    d = {f"{prefix}_x": x, f"{prefix}_y": y, f"{prefix}_zone": c["zone"], f"{prefix}_sub": c["sub"]}
    if area:
        d[f"{prefix}_area"], d[f"{prefix}_ext"] = c["area"], c["ext"]
    return d


def no_touch():
    return {"touch_pos_zone": "none", "touch_pos_sub": "none", "touch_pos_area": "none", "touch_pos_ext": "none",
            "touch_pos_x": None, "touch_pos_y": None}


def common(**kw):
    d = {"match_id": "M1", "set_no": 1, "score_us": 3, "score_them": 2, "video_seconds": 100, "rally_seq": 1}
    d.update(kw)
    return d


def cover_row(**kw):
    """正常な cover（構えて、誰も触れず）の行。"""
    d = common(action_type="cover", spiker=14, attack_tempo="other", attack_type="none", attack_course="none",
               dig_touch_quality="none", cover_block_count=2, ball_trajectory="net_front", cover_ready="ready",
               cover_status="prepared_only", toucher="none", next_toucher="none", is_setter_absent="false",
               evaluation="none", result="rally", review_flag="none")
    d.update(pos("start_pos", 0.5, 0.25, area=False))
    d.update(no_touch())
    d.update(kw)
    return d


def dig_row(**kw):
    """正常な dig（対象選手が触球し、次の選手が触れた）の行。"""
    d = common(action_type="dig", spiker=14, attack_tempo="none", attack_type="spike", attack_course="straight",
               dig_touch_quality="none", cover_block_count="none", ball_trajectory="none", cover_ready="none",
               cover_status="none", toucher="subject", next_toucher=5, is_setter_absent="false", evaluation="+",
               result="rally", review_flag="none")
    d.update(pos("start_pos", 0.5, 0.75, area=False))
    d.update(pos("touch_pos", 0.52, 0.72))
    d.update(pos("ball_land", 0.6, 0.4))
    d.update(kw)
    return d


def notouch_dig(**kw):
    """正常な dig（誰も触れず、コート内に落下）の行。"""
    d = dig_row(toucher="none", next_toucher="none", evaluation="=", result="lost")
    d.update(no_touch())
    d.update(pos("ball_land", 0.5, 0.8))
    d.update(kw)
    return d


def set_row(**kw):
    d = common(action_type="set", toucher="subject", next_toucher=5, evaluation="+", result="rally", review_flag="none")
    d.update(pos("start_pos", 0.5, 0.3, area=False))
    d.update(pos("touch_pos", 0.5, 0.3))
    d.update(kw)
    return d


def reception_row(**kw):
    d = common(action_type="reception", toucher="subject", next_toucher=5, is_setter_absent="false", evaluation="#",
               result="rally", review_flag="none")
    d.update(pos("start_pos", 0.5, 0.8, area=False))
    d.update(pos("touch_pos", 0.5, 0.8))
    d.update(pos("ball_land", 0.5, 0.3))
    d.update(kw)
    return d


def run(rows, **kw):
    """行を DB に入れ、v_stats 経由で check() を実行する。"""
    with SqliteStore(":memory:") as s:
        s.add_match("M1", "2026-27", "team_a", "team_b", "2026-09-04", 20)
        s.add_match("M2", "2026-27", "team_a", "team_c", "2026-09-08", 20)
        for r in rows:
            s.insert(r)
        return CD.check(CD.load_rows(s), **kw)


def titles(issues, level=None):
    return [t for lv, t, d in issues if level is None or lv == level]


def has(issues, level, text):
    return any(lv == level and text in t for lv, t, d in issues)


# ---------- 正常な行 ----------


@pytest.mark.parametrize("make", [cover_row, dig_row, notouch_dig, set_row, reception_row])
def test_valid_rows_have_no_issues(make):
    assert run([make()]) == []


def test_empty_input():
    assert CD.check([]) == []


# ---------- 1) 項目定義 ----------


def test_required_field_blank():
    i = run([dig_row(spiker=None)])
    assert has(i, "ERROR", "必須項目が空欄")


def test_none_fixed_field_not_none():
    i = run([dig_row(attack_tempo="quick")])
    assert has(i, "ERROR", "none固定の項目が none でない")


def test_fixed_value_mismatch():
    i = run([set_row(toucher="teammate", **no_touch())])
    assert has(i, "ERROR", "固定値の不一致")


def test_not_applicable_field_has_value():
    i = run([reception_row(spiker=14)])
    assert has(i, "ERROR", "対象外の項目に入力がある")


# ---------- 2) cover の自動算出・条件付き固定値 ----------


def test_cover_status_mismatch():
    assert has(run([cover_row(cover_status="actual")]), "ERROR", "cover_status が自動算出と不一致")


def test_prepared_only_with_evaluation():
    i = run([cover_row(evaluation="+")])
    assert has(i, "ERROR", "prepared_only なのに evaluation")


def test_actual_cover_is_valid():
    i = run([cover_row(toucher="subject", cover_status="actual", evaluation="+", next_toucher=5,
                       **pos("touch_pos", 0.5, 0.25), **pos("ball_land", 0.5, 0.6))])
    assert i == []


def test_conditional_rule_trajectory_for_point():
    i = run([cover_row(result="point", ball_trajectory="net_front")])
    assert has(i, "ERROR", "条件付き固定値の不一致")
    assert run([cover_row(result="point", ball_trajectory="none")]) == []


# ---------- 2c) cover の result=point の land ----------


def test_cover_point_with_land_recorded():
    i = run([cover_row(result="point", ball_trajectory="none", **pos("ball_land", 0.5, 0.6))])
    assert has(i, "WARN", "result=point なのに land が記録されている")


def test_cover_point_with_land_none_is_ok():
    i = run([cover_row(result="point", ball_trajectory="none", ball_land_zone="none")])
    assert not has(i, "WARN", "result=point なのに land")


def test_cover_point_land_blank_gives_no_info_when_subject_touched():
    row = cover_row(result="point", ball_trajectory="none", toucher="subject", cover_status="actual", evaluation="+",
                    next_toucher=5, **pos("touch_pos", 0.5, 0.25))
    assert run([row]) == []                                    # land が空欄でも、この行は記録対象外


def test_cover_rally_with_subject_touch_and_land_blank_gives_info():
    row = cover_row(toucher="subject", cover_status="actual", evaluation="+", next_toucher=5,
                    **pos("touch_pos", 0.5, 0.25))
    assert has(run([row]), "INFO", "land が空欄")


# ---------- 3) 座標との整合 ----------


def test_zone_sub_mismatch_with_coordinates():
    i = run([dig_row(start_pos_zone=1, start_pos_sub=1)])         # x=.5, y=.75 は Zone 6
    assert has(i, "ERROR", "座標と Zone/Sub が不一致")


def test_area_ext_mismatch_with_coordinates():
    i = run([dig_row(touch_pos_area="outside_left", touch_pos_ext="level1")])
    assert has(i, "ERROR", "座標と area/ext が不一致")


def test_outside_coordinates_with_matching_values():
    i = run([notouch_dig(evaluation="none", **pos("ball_land", 1.2, 0.6))])
    assert i == []


# ---------- 4) touch / land ----------


def test_subject_without_touch_coordinates():
    i = run([dig_row(touch_pos_x=None, touch_pos_y=None)])
    assert has(i, "ERROR", "touch 座標がない")


def test_non_subject_with_touch_position():
    i = run([notouch_dig(touch_pos_zone=6, touch_pos_sub=5)])
    assert has(i, "ERROR", "toucher が対象選手以外なのに touch が none でない")


def test_subject_touched_next_touched_land_blank_is_info():
    i = run([dig_row(ball_land_x=None, ball_land_y=None, ball_land_zone=None, ball_land_sub=None,
                     ball_land_area=None, ball_land_ext=None)])
    assert has(i, "INFO", "land が空欄")


def test_teammate_with_next_none():
    i = run([dig_row(toucher="teammate", next_toucher="none", evaluation="none", **no_touch())])
    assert has(i, "WARN", "toucher=teammate なのに next_toucher が none")


# ---------- 5) ノータッチの evaluation ----------


def test_notouch_inside_requires_equal_evaluation():
    assert has(run([notouch_dig(evaluation="none")]), "ERROR", "コート内落下のノータッチなのに evaluation が = でない")


def test_notouch_outside_cannot_be_equal():
    i = run([notouch_dig(evaluation="=", **pos("ball_land", 0.5, 1.3))])
    assert has(i, "ERROR", "コート外落下なのに evaluation が =")


def test_notouch_land_none_cannot_be_equal():
    row = notouch_dig(evaluation="=", ball_land_x=None, ball_land_y=None, ball_land_zone="none", ball_land_sub="none",
                      ball_land_area="none", ball_land_ext="none")
    assert has(run([row]), "ERROR", "land=none（観客席等）なのに evaluation が =")


def test_notouch_land_missing():
    row = notouch_dig(ball_land_x=None, ball_land_y=None, ball_land_zone=None, ball_land_sub=None,
                      ball_land_area=None, ball_land_ext=None)
    assert has(run([row]), "WARN", "ノータッチで land が未記録")


def test_notouch_dig_outside_eight_neighbors():
    row = notouch_dig(**pos("start_pos", 0.1, 0.1, area=False), **pos("ball_land", 0.9, 0.9))   # Zone 4 → Zone 1
    assert has(run([row]), "WARN", "8近傍の外")


# ---------- 6) notes とフラグ・タグ ----------


def test_review_flag_without_reason():
    assert has(run([dig_row(review_flag="recheck")]), "WARN", "review_flag が none 以外なのに notes に理由がない")
    assert not has(run([dig_row(review_flag="recheck", notes="再確認が必要")]), "WARN", "notes に理由がない")


def test_review_flag_with_only_tag_has_no_reason():
    assert has(run([dig_row(review_flag="recheck", notes="[resp:teammate]")]), "WARN", "notes に理由がない")


def test_resp_tag_on_wrong_row():
    assert has(run([dig_row(notes="[resp:teammate] 5")]), "WARN", "責務タグが対象外の行にある")


def test_resp_tag_on_valid_row_is_ok():
    assert run([notouch_dig(notes="[resp:teammate] 5")]) == []


def test_resp_teammate_without_number():
    assert has(run([notouch_dig(notes="[resp:teammate]")]), "WARN", "背番号が併記されていない")


def test_resp_tag_with_undeterminable_note():
    assert has(run([notouch_dig(notes="[resp:subject] 判定不能")]), "WARN", "判定不能")


# ---------- 7) 外れ値 ----------


def test_long_move_is_info_and_threshold_is_configurable():
    row = dig_row(**pos("start_pos", 0.1, 0.1, area=False), **pos("touch_pos", 0.9, 0.9))
    assert has(run([row]), "INFO", "の距離が")
    assert not has(run([row], long_dist=20.0), "INFO", "の距離が")


# ---------- 7b) is_setter_absent ----------


def test_setter_absent_true_majority():
    rows = [cover_row(rally_seq=i + 1, video_seconds=i, is_setter_absent="true", score_us=i, score_them=0)
            for i in range(10)]
    assert has(run(rows), "WARN", "is_setter_absent=true が過半数")


def test_setter_absent_few_rows_not_flagged():
    rows = [cover_row(rally_seq=i + 1, video_seconds=i, is_setter_absent="true", score_us=i, score_them=0)
            for i in range(9)]
    assert not has(run(rows), "WARN", "is_setter_absent=true が過半数")


# ---------- 8) 時刻・ラリー・得点 ----------


def seq_rows(spec):
    """spec: [(set, us, them, rally_seq, video_seconds), ...] → cover の行。"""
    return [cover_row(set_no=s, score_us=u, score_them=t, rally_seq=q, video_seconds=v) for s, u, t, q, v in spec]


def test_clean_sequence_has_no_issues():
    assert run(seq_rows([(1, 0, 0, 1, 10), (1, 1, 0, 2, 20), (1, 1, 1, 3, 30), (2, 0, 0, 4, 40)])) == []


def test_video_time_goes_back():
    assert has(run(seq_rows([(1, 0, 0, 1, 50), (1, 1, 0, 2, 20)])), "WARN", "video_timestamp が前の行より戻っている")


def test_same_rally_with_different_scores():
    assert has(run(seq_rows([(1, 0, 0, 1, 10), (1, 1, 0, 1, 20)])), "ERROR", "同一 rally_seq 内で set / score が不一致")


def test_same_score_total_with_multiple_rally_seq():
    i = run(seq_rows([(1, 0, 0, 1, 10), (1, 0, 0, 2, 20)]))
    assert has(i, "ERROR", "同じ(set, 得点合計)に複数の rally_seq")


def test_rally_seq_not_starting_at_one():
    i = run(seq_rows([(1, 0, 0, 3, 10), (1, 1, 0, 4, 20)]))
    assert has(i, "WARN", "1 から始まっていない")
    assert not has(run(seq_rows([(1, 0, 0, 3, 10), (1, 1, 0, 4, 20)]), full_range=False), "WARN", "1 から始まっていない")


def test_rally_seq_gap():
    assert has(run(seq_rows([(1, 0, 0, 1, 10), (1, 1, 0, 3, 20)])), "WARN", "rally_seq に欠番")


def test_score_goes_back():
    assert has(run(seq_rows([(1, 5, 5, 1, 10), (1, 4, 7, 2, 20)])), "ERROR", "得点が後退している")


def test_set_goes_back():
    assert has(run(seq_rows([(2, 0, 0, 1, 10), (1, 1, 0, 2, 20)])), "ERROR", "set が後退している")


def test_matches_are_checked_separately():
    rows = seq_rows([(1, 0, 0, 1, 10), (1, 1, 0, 2, 20)])
    rows += [cover_row(match_id="M2", rally_seq=1, video_seconds=5)]          # 別の試合の連番・時刻は独立
    assert run(rows) == []


def test_rows_are_checked_in_id_order_regardless_of_input_order():
    with SqliteStore(":memory:") as s:
        s.add_match("M1", "2026-27", "team_a", "team_b", "2026-09-04", 20)
        for r in seq_rows([(1, 0, 0, 1, 10), (1, 1, 0, 2, 5)]):
            s.insert(r)
        rows = CD.load_rows(s)
    assert titles(CD.check(list(reversed(rows)))) == titles(CD.check(rows))
    assert has(CD.check(list(reversed(rows))), "WARN", "戻っている")


# ---------- DB の読み込み・要約・CLI ----------


def test_load_rows_filters(tmp_path):
    with SqliteStore(":memory:") as s:
        s.add_match("M1", "2026-27", "team_a", "team_b", "2026-09-04", 20)
        s.add_match("M2", "2026-27", "team_a", "team_c", "2026-09-08", 20)
        for r in [cover_row(rally_seq=1), cover_row(rally_seq=2, score_us=4), cover_row(match_id="M2")]:
            s.insert(r)
        assert [r["id"] for r in CD.load_rows(s)] == [1, 2, 3]
        assert [r["id"] for r in CD.load_rows(s, from_id=2)] == [2, 3]
        assert [r["id"] for r in CD.load_rows(s, match="M2")] == [3]
        assert [r["id"] for r in CD.load_rows(s, from_id=2, match="M1")] == [2]


def test_summarize():
    s = CD.summarize([("ERROR", "a", 1), ("WARN", "b", 2), ("WARN", "c", 3)])
    assert s == {"ERROR": 1, "WARN": 2, "INFO": 0}


def make_db(path, rows):
    with SqliteStore(path) as s:
        s.add_match("M1", "2026-27", "team_a", "team_b", "2026-09-04", 20)
        for r in rows:
            s.insert(r)


def file_hash(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


def test_cli_clean_db_exits_zero_and_does_not_modify(tmp_path, capsys):
    db = tmp_path / "stats.sqlite3"
    make_db(db, seq_rows([(1, 0, 0, 1, 10), (1, 1, 0, 2, 20)]))
    h = file_hash(db)
    assert CD.main(["--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert "指摘なし" in out and "2行" in out
    assert file_hash(db) == h


def test_cli_exit_code_one_on_error(tmp_path, capsys):
    db = tmp_path / "stats.sqlite3"
    make_db(db, [dig_row(attack_tempo="quick")])
    assert CD.main(["--db", str(db)]) == 1
    out = capsys.readouterr().out
    assert "[ERROR] none固定の項目が none でない" in out and "(1, 'attack_tempo', 'quick')" in out


def test_cli_warn_only_exits_zero(tmp_path, capsys):
    db = tmp_path / "stats.sqlite3"
    make_db(db, [dig_row(review_flag="recheck")])
    assert CD.main(["--db", str(db)]) == 0
    assert "[WARN]" in capsys.readouterr().out


def test_cli_missing_db_does_not_create_it(tmp_path, capsys):
    db = tmp_path / "nope.sqlite3"
    assert CD.main(["--db", str(db)]) == 2
    assert not db.exists() and "DB が見つかりません" in capsys.readouterr().out


def test_cli_from_id_and_match(tmp_path, capsys):
    db = tmp_path / "stats.sqlite3"
    make_db(db, [dig_row(attack_tempo="quick"), cover_row(rally_seq=1)])
    assert CD.main(["--db", str(db), "--from-id", "2"]) == 0       # id 1 の ERROR は対象外
    assert "id 2 以降" in capsys.readouterr().out
    assert CD.main(["--db", str(db), "--match", "M1"]) == 1
    assert CD.main(["--db", str(db), "--match", "NONE"]) == 0
    assert "0行" in capsys.readouterr().out


def test_importing_module_runs_no_check():
    """import しただけでは何も実行されない（旧版は import すると検査が走った）。"""
    import importlib
    importlib.reload(CD)
    assert callable(CD.check) and callable(CD.main)
