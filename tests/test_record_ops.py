"""record_ops（辞書ベースの記録操作）の単体テスト。Excel にも HTTP にも依存しない。

最後の「保存層との結合」は、plan_* の出力が SqliteStore（DB の制約）にそのまま入ることを確認する。
"""
import copy

import pytest

import court_geom as G
import fields as FD
import record_ops as RO
import schema as S
from store import SqliteStore, StoreError

SETTINGS = G.DEFAULT_SETTINGS
TYPES = FD.TYPES


def base(**kw):
    d = {"match_id": "M1", "set": "1", "rally_seq": "1", "timestamp": "0:42:57", "score_us": "3", "score_them": "2",
         "action_type": "dig", "position": {"x": 0.5, "y": 0.5}}
    d.update(kw)
    return d


def sample_fields(at):
    """action_type の必須（R）項目を、定義表から最初の有効値で埋めた画面の入力。"""
    out = {}
    for f in FD.applicable(at):
        if FD.rule(f["name"], at) != "R":
            continue
        k = f["kind"]
        out[f["name"]] = f["values"][0] if k == "enum" else "3" if k in ("int", "int_or_none") else "x"
    return out


def row_with(**kw):
    r = {"id": 1, "match_id": "M1", "set_no": 1, "score_us": 3, "score_them": 2, "action_type": "dig",
         "video_seconds": 100, "rally_seq": 1}
    r.update(kw)
    return r


# ---------- 値の変換 ----------

@pytest.mark.parametrize("s,sec", [("0:42:57", 2577), ("1:26:59", 5219), ("42:57", 2577), ("０：４２：５７", 2577),
                                   ("0:00:00", 0), ("23:59:59", 86399)])
def test_parse_seconds(s, sec):
    assert RO.parse_seconds(s) == sec


@pytest.mark.parametrize("s", ["", None, "abc", "42", "1:2:3:4", "0:42:57.5"])
def test_parse_seconds_bad_format(s):
    with pytest.raises(ValueError, match="形式が不正"):
        RO.parse_seconds(s)


@pytest.mark.parametrize("s", ["24:00:00", "0:60:00", "0:00:60"])
def test_parse_seconds_out_of_range(s):
    with pytest.raises(ValueError, match="範囲外"):
        RO.parse_seconds(s)


@pytest.mark.parametrize("n,text", [(2577, "0:42:57"), (3600, "1:00:00"), (5219, "1:26:59"), (0, "0:00:00"), (None, "")])
def test_fmt_seconds(n, text):
    assert RO.fmt_seconds(n) == text


@pytest.mark.parametrize("s", ["0:42:57", "1:26:59", "0:00:01", "23:59:59"])
def test_seconds_roundtrip(s):
    assert RO.fmt_seconds(RO.parse_seconds(s)) == s


def test_fmt_seconds_matches_db_view():
    """DB の v_stats.video_timestamp（printf）と同じ書式。"""
    with SqliteStore() as st:
        for sec in (0, 59, 60, 3599, 3600, 5219, 86399):
            assert st.query("SELECT printf('%d:%02d:%02d', ?1 / 3600, ?1 % 3600 / 60, ?1 % 60) AS t", (sec,))[0]["t"] \
                == RO.fmt_seconds(sec)


def test_scores_integer_zero_is_kept():
    """整数の 0 を渡しても NULL にならない（以前は空文字扱いだった）。"""
    assert RO.scores({"score_us": 0, "score_them": 0}) == {"score_us": 0, "score_them": 0}
    assert RO.scores({"score_us": 0}) == {"score_us": 0, "score_them": None}


def test_scores_blank_and_text():
    assert RO.scores({}) == {"score_us": None, "score_them": None}
    assert RO.scores({"score_us": "", "score_them": None}) == {"score_us": None, "score_them": None}
    assert RO.scores({"score_us": " 13 ", "score_them": "0"}) == {"score_us": 13, "score_them": 0}


@pytest.mark.parametrize("d", [{"score_us": "100"}, {"score_them": "-1"}, {"score_us": "x"}, {"score_us": 100}])
def test_scores_invalid(d):
    with pytest.raises(ValueError):
        RO.scores(d)


def test_xy_limit_is_schema_limit():
    assert RO.XY_LIMIT == S.XY_LIMIT


@pytest.mark.parametrize("x,y", [(-1.51, 0.0), (0.0, 2.51), (float("nan"), 0.5)])
def test_check_xy_rejects(x, y):
    with pytest.raises(ValueError, match="想定範囲外"):
        RO.check_xy(x, y)


# ---------- 位置 ----------

def test_position_changes_start_has_no_area():
    cl = G.classify(0.5, 0.75, SETTINGS)
    assert RO.position_changes("start", 0.5, 0.75, cl) == {
        "start_pos_zone": cl["zone"], "start_pos_sub": cl["sub"], "start_pos_x": 0.5, "start_pos_y": 0.75}


def test_position_changes_touch_and_land_have_area_ext():
    cl = G.classify(-0.2, 0.5, SETTINGS)
    for kind, prefix in (("touch", "touch_pos"), ("land", "ball_land")):
        ch = RO.position_changes(kind, -0.2, 0.5, cl)
        assert set(ch) == {prefix + s for s in ("_zone", "_sub", "_area", "_ext", "_x", "_y")}
        assert ch[prefix + "_area"] == "outside_left" and ch[prefix + "_zone"] == "none"


def test_position_changes_rounds_to_five_digits():
    ch = RO.position_changes("start", 0.123456789, 0.987654321, G.classify(0.1, 0.9, SETTINGS))
    assert ch["start_pos_x"] == 0.12346 and ch["start_pos_y"] == 0.98765


@pytest.mark.parametrize("kind", ["touch", "land"])
def test_none_position(kind):
    prefix = {"touch": "touch_pos", "land": "ball_land"}[kind]
    assert RO.none_position_changes(kind) == {
        prefix + "_zone": "none", prefix + "_sub": "none", prefix + "_area": "none", prefix + "_ext": "none",
        prefix + "_x": None, prefix + "_y": None}


def test_none_position_rejects_start():
    with pytest.raises(ValueError, match="START位置を none にはできません"):
        RO.none_position_changes("start")


def test_unknown_position_type():
    for fn in (lambda: RO.position_changes("x", 0, 0, RO.NONE_CL), lambda: RO.none_position_changes("x"),
               lambda: RO.position_update("x", {}, SETTINGS)):
        with pytest.raises(ValueError, match="position_type が不正"):
            fn()


def test_position_update_classifies():
    ch, x, y, cl = RO.position_update("touch", {"position": {"x": "0.5", "y": "0.25"}}, SETTINGS)
    assert (x, y) == (0.5, 0.25) and cl["zone"] == 3 and ch["touch_pos_zone"] == 3 and ch["touch_pos_area"] == "court"


def test_position_update_none_and_missing():
    ch, x, y, cl = RO.position_update("land", {"position_none": True}, SETTINGS)
    assert x is None and y is None and cl == RO.NONE_CL and ch["ball_land_zone"] == "none"
    with pytest.raises(ValueError, match="位置が指定されていません"):
        RO.position_update("touch", {}, SETTINGS)
    with pytest.raises(ValueError, match="START位置を none"):
        RO.position_update("start", {"position_none": True}, SETTINGS)


def test_position_update_out_of_range():
    with pytest.raises(ValueError, match="想定範囲外"):
        RO.position_update("start", {"position": {"x": 3.0, "y": 0.5}}, SETTINGS)


# ---------- field_changes ----------

def test_field_changes_rejects_unknown_action_type():
    with pytest.raises(ValueError, match="action_type が不正"):
        RO.field_changes({}, "block", {})


@pytest.mark.parametrize("at", TYPES)
def test_field_changes_writes_only_applicable_fields(at):
    ch = RO.field_changes({}, at, sample_fields(at), creating=True)
    applicable = {f["name"] for f in FD.applicable(at)}
    assert set(ch) - {"touch_pos_zone", "touch_pos_sub", "touch_pos_area", "touch_pos_ext", "touch_pos_x", "touch_pos_y",
                      "ball_land_zone", "ball_land_sub", "ball_land_area", "ball_land_ext", "ball_land_x", "ball_land_y"} \
        <= applicable


@pytest.mark.parametrize("at", TYPES)
def test_field_changes_fixed_values(at):
    ch = RO.field_changes({}, at, {})
    for f in FD.MATRIX["fields"]:
        r = FD.rule(f["name"], at)
        if r == "N" or r.startswith("F:"):
            assert ch[f["name"]] == FD.fixed_value(f, at)


def test_field_changes_ignores_unknown_and_inapplicable_inputs():
    ch = RO.field_changes({}, "dig", {"nonexistent": "1", "cover_ready": "ready", "notes": "memo"})
    assert "nonexistent" not in ch and "cover_ready" in ch           # dig の cover_ready は N 規則（none 固定）
    assert ch["cover_ready"] == "none" and ch["notes"] == "memo"


def test_field_changes_blank_input_clears():
    assert RO.field_changes({"notes": "old"}, "dig", {"notes": ""})["notes"] is None


def test_field_changes_does_not_mutate_inputs():
    row, fields = {"toucher": "teammate"}, {"evaluation": "#"}
    before = copy.deepcopy((row, fields))
    RO.field_changes(row, "cover", fields, creating=True)
    assert (row, fields) == before


def test_field_changes_rejects_bad_enum_value():
    with pytest.raises(ValueError, match="値が不正"):
        RO.field_changes({}, "dig", {"result": "bogus"})


def test_review_flag_defaults_to_none_only_when_creating():
    assert RO.field_changes({}, "dig", {}, creating=True)["review_flag"] == "none"
    assert "review_flag" not in RO.field_changes({}, "dig", {}, creating=False)
    assert RO.field_changes({"review_flag": "recheck"}, "dig", {}, creating=True).get("review_flag") != "none"
    assert RO.field_changes({}, "dig", {"review_flag": ""}, creating=True)["review_flag"] == "none"


@pytest.mark.parametrize("ready,toucher,status,ev_none", [
    ("ready", "subject", "actual", False), ("moving", "subject", "actual", False),
    ("ready", "teammate", "prepared_only", True), ("moving", "none", "prepared_only", True),
    ("none", "none", "none", False),
])
def test_cover_status_autofill(ready, toucher, status, ev_none):
    ch = RO.field_changes({}, "cover", {"cover_ready": ready, "toucher": toucher})
    assert ch["cover_status"] == status
    assert (ch.get("evaluation") == "none") is ev_none


def test_cover_prepared_only_keeps_given_evaluation():
    ch = RO.field_changes({}, "cover", {"cover_ready": "ready", "toucher": "teammate", "evaluation": "+"})
    assert ch["cover_status"] == "prepared_only" and ch["evaluation"] == "+"


def test_cover_status_uses_existing_row_values():
    """fields に無い項目は、既存行の値で自動算出する（詳細項目の部分更新）。"""
    ch = RO.field_changes({"cover_ready": "ready", "toucher": "teammate"}, "cover", {"toucher": "subject"})
    assert ch["cover_status"] == "actual"


def test_conditional_rule_cover_point_sets_ball_trajectory_none():
    ch = RO.field_changes({}, "cover", {"result": "point", "ball_trajectory": "net_front"})
    assert ch["ball_trajectory"] == "none"
    ch = RO.field_changes({}, "cover", {"result": "rally", "ball_trajectory": "net_front"})
    assert ch["ball_trajectory"] == "net_front"


@pytest.mark.parametrize("toucher", ["teammate", "none"])
def test_touch_position_none_when_not_subject(toucher):
    ch = RO.field_changes({}, "dig", {"toucher": toucher})
    assert ch["touch_pos_zone"] == "none" and ch["touch_pos_area"] == "none" and ch["touch_pos_x"] is None


def test_touch_position_not_none_when_subject_or_unclear_or_already_set():
    assert "touch_pos_zone" not in RO.field_changes({}, "dig", {"toucher": "subject"})
    assert "touch_pos_zone" not in RO.field_changes({}, "dig", {"toucher": "unclear"})
    assert "touch_pos_zone" not in RO.field_changes({"touch_pos_zone": 3}, "dig", {"toucher": "none"})
    assert "touch_pos_zone" not in RO.field_changes({"touch_pos_area": "outside_back"}, "dig", {"toucher": "none"})


def test_touch_position_none_not_applied_to_set_and_return():
    for at in ("set", "return"):
        assert "touch_pos_zone" not in RO.field_changes({}, at, {"toucher": "teammate"})     # touch は必須（R）


def test_land_position_none_when_subject_and_next_toucher_is_number():
    ch = RO.field_changes({}, "dig", {"toucher": "subject", "next_toucher": "7"})
    assert ch["ball_land_zone"] == "none" and ch["ball_land_ext"] == "none" and ch["ball_land_y"] is None


@pytest.mark.parametrize("fields,row", [
    ({"toucher": "subject", "next_toucher": "none"}, {}),
    ({"toucher": "teammate", "next_toucher": "7"}, {}),
    ({"toucher": "subject", "next_toucher": "7"}, {"ball_land_zone": 1}),
    ({"toucher": "subject", "next_toucher": "7"}, {"ball_land_area": "outside_back"}),
])
def test_land_position_not_none(fields, row):
    assert "ball_land_zone" not in RO.field_changes(row, "dig", fields)


def test_set_and_return_toucher_is_fixed_to_subject():
    for at in ("set", "return"):
        assert RO.field_changes({}, at, {"toucher": "teammate"})["toucher"] == "subject"


# ---------- plan_start ----------

def test_plan_start_builds_full_row():
    plan = RO.plan_start(base(fields={"spiker": "14", "result": "rally"}), SETTINGS)
    r = plan.values
    assert (r["match_id"], r["set_no"], r["rally_seq"], r["action_type"]) == ("M1", 1, 1, "dig")
    assert (r["score_us"], r["score_them"], r["video_seconds"]) == (3, 2, 2577)
    assert r["spiker"] == 14 and r["result"] == "rally" and r["review_flag"] == "none"
    assert r["start_pos_zone"] == plan.cl["zone"] and (plan.x, plan.y) == (0.5, 0.5)
    assert "season" not in r and "set" not in r and "video_timestamp" not in r        # 共通の4列は matches が持つ。列名は DB の名前


def test_plan_start_no_position_marks_uncertain():
    plan = RO.plan_start(base(position=None, no_position=True), SETTINGS)
    assert plan.values["review_flag"] == "uncertain" and plan.cl == RO.NONE_CL and plan.x is None
    assert not any(k.startswith("start_pos") for k in plan.values)


def test_plan_start_no_position_keeps_explicit_review_flag():
    plan = RO.plan_start(base(position=None, no_position=True, fields={"review_flag": "recheck"}), SETTINGS)
    assert plan.values["review_flag"] == "recheck"


@pytest.mark.parametrize("change,msg", [
    ({"action_type": "block"}, "action_type が不正"),
    ({"match_id": "  "}, "match_id が必要"),
    ({"set": "6"}, "範囲外"), ({"set": "0"}, "範囲外"), ({"set": ""}, "整数"),
    ({"rally_seq": "0"}, "範囲外"), ({"rally_seq": "x"}, "整数"),
    ({"timestamp": "abc"}, "形式が不正"),
    ({"score_us": ""}, "score_us / score_them は必須"), ({"score_them": None}, "score_us / score_them は必須"),
    ({"position": None}, "STARTの位置が必要"),
    ({"position": {"x": 9, "y": 9}}, "想定範囲外"),
])
def test_plan_start_validation(change, msg):
    with pytest.raises(ValueError, match=msg):
        RO.plan_start(base(**change), SETTINGS)


def test_plan_start_set_five_is_ok_and_score_zero_is_ok():
    r = RO.plan_start(base(set="5", score_us="0", score_them="0"), SETTINGS).values
    assert r["set_no"] == 5 and r["score_us"] == 0 and r["score_them"] == 0


def test_plan_start_cover_autofill_and_touch_none():
    plan = RO.plan_start(base(action_type="cover", fields={"cover_ready": "ready", "toucher": "none"}), SETTINGS)
    assert plan.values["cover_status"] == "prepared_only" and plan.values["evaluation"] == "none"
    assert plan.values["touch_pos_zone"] == "none"


# ---------- plan_edit / plan_update_fields ----------

def test_plan_edit_touch_position_only():
    row = row_with(toucher="subject")
    plan = RO.plan_edit(row, "touch", {"position": {"x": 0.2, "y": 0.1}}, SETTINGS)
    assert set(plan.values) == {"touch_pos_zone", "touch_pos_sub", "touch_pos_area", "touch_pos_ext", "touch_pos_x", "touch_pos_y"}
    assert plan.values["touch_pos_zone"] == 4 and plan.cl["zone"] == 4


def test_plan_edit_with_fields_sees_the_new_position():
    """位置を入れた直後は、toucher=none でも touch を none で上書きしない。"""
    row = row_with(toucher="subject")
    plan = RO.plan_edit(row, "touch", {"position": {"x": 0.2, "y": 0.1}, "fields": {"toucher": "none"}}, SETTINGS)
    assert plan.values["touch_pos_zone"] == 4 and plan.values["toucher"] == "none"


def test_plan_edit_start_position_does_not_touch_other_positions():
    row = row_with(toucher="subject", touch_pos_zone=3)
    plan = RO.plan_edit(row, "start", {"position": {"x": 0.9, "y": 0.9}, "fields": {}}, SETTINGS)
    assert not any(k.startswith("touch_pos") for k in plan.values)


def test_plan_edit_none_position_and_start_rejection():
    plan = RO.plan_edit(row_with(), "land", {"position_none": True}, SETTINGS)
    assert plan.values["ball_land_zone"] == "none" and plan.x is None
    with pytest.raises(ValueError, match="START位置を none"):
        RO.plan_edit(row_with(), "start", {"position_none": True}, SETTINGS)


def test_plan_update_fields_and_scores():
    row = row_with(action_type="cover", cover_ready="ready", toucher="teammate")
    ch = RO.plan_update_fields(row, {"fields": {"toucher": "subject"}, "score_us": "4", "score_them": ""})
    assert ch["toucher"] == "subject" and ch["cover_status"] == "actual" and ch["score_us"] == 4 and "score_them" not in ch


def test_plan_update_fields_score_zero_is_written():
    ch = RO.plan_update_fields(row_with(), {"fields": {}, "score_us": 0, "score_them": "0"})
    assert ch["score_us"] == 0 and ch["score_them"] == 0


def test_plan_update_fields_rejects_bad_score_before_anything():
    with pytest.raises(ValueError):
        RO.plan_update_fields(row_with(), {"fields": {}, "score_us": "100"})


# ---------- start_warnings ----------

def wrow(i, st, us, th, rs, ts, mid="M1"):
    return {"id": i, "match_id": mid, "set_no": st, "score_us": us, "score_them": th, "rally_seq": rs, "video_seconds": ts}


def test_start_warnings_none_for_consistent_sequence():
    prior = [wrow(1, 1, 0, 0, 1, 100), wrow(2, 1, 1, 0, 2, 200)]
    assert RO.start_warnings(wrow(None, 1, 1, 1, 3, 300), prior) == []
    assert RO.start_warnings(wrow(None, 1, 1, 0, 2, 200), prior) == []          # 同一ラリーの2行目（同じ得点・同じ番号・同じ時刻）
    assert RO.start_warnings(wrow(None, 1, 0, 0, 1, 100), []) == []


def test_start_warnings_same_rally_seq_different_score():
    out = RO.start_warnings(wrow(None, 1, 2, 0, 2, 300), [wrow(1, 1, 0, 0, 1, 100), wrow(2, 1, 1, 0, 2, 200)])
    assert any("rally_seq=2" in w and "id 2" in w and "別の得点" in w for w in out)


def test_start_warnings_same_score_different_rally_seq():
    out = RO.start_warnings(wrow(None, 1, 1, 0, 3, 300), [wrow(1, 1, 1, 0, 2, 200)])
    assert any("id 1" in w and "同じ得点" in w and "rally_seq=2" in w for w in out)


def test_start_warnings_score_goes_back():
    out = RO.start_warnings(wrow(None, 1, 1, 3, 5, 400), [wrow(1, 1, 5, 3, 4, 300)])
    assert any("得点が戻っています" in w and "id 1" in w for w in out)


def test_start_warnings_score_may_reset_in_next_set():
    assert RO.start_warnings(wrow(None, 2, 0, 0, 10, 4000), [wrow(1, 1, 25, 20, 9, 3000)]) == []


def test_start_warnings_timestamp_goes_back():
    out = RO.start_warnings(wrow(None, 1, 2, 0, 2, 90), [wrow(1, 1, 1, 0, 1, 3661)])
    assert any("video_timestamp が戻っています" in w and "1:01:01" in w for w in out)


def test_start_warnings_ignores_other_matches():
    prior = [wrow(1, 1, 9, 9, 1, 9999, mid="OTHER")]
    assert RO.start_warnings(wrow(None, 1, 0, 0, 1, 100), prior) == []


def test_start_warnings_tolerates_blank_values():
    prior = [{"id": 1, "match_id": "M1", "set_no": 1, "rally_seq": 1}]
    assert isinstance(RO.start_warnings(wrow(None, 1, 0, 0, 1, 100), prior), list)


# ---------- 画面への応答 ----------

def test_view_position_none_when_unrecorded():
    assert RO.view_position(row_with(), "start") is None
    assert RO.view_position(row_with(), "touch") is None


def test_view_position_values():
    r = row_with(start_pos_zone=1, start_pos_sub=5, start_pos_x=0.8, start_pos_y=0.9,
                 touch_pos_zone="none", touch_pos_sub="none", touch_pos_area="none", touch_pos_ext="none")
    assert RO.view_position(r, "start") == {"zone": 1, "sub": 5, "area": None, "ext": None, "x": 0.8, "y": 0.9}
    assert RO.view_position(r, "touch") == {"zone": "none", "sub": "none", "area": "none", "ext": "none", "x": None, "y": None}


def test_view_fields_all_strings():
    r = row_with(spiker=14, notes=None, cover_block_count=2)
    v = RO.view_fields(r)
    assert set(v) == {f["name"] for f in FD.MATRIX["fields"]}
    assert v["spiker"] == "14" and v["notes"] == "" and v["cover_block_count"] == "2"


def test_record_view_shape():
    r = row_with(video_seconds=2577, spiker=14)
    v = RO.record_view(r)
    assert v["id"] == 1 and v["set"] == 1 and v["timestamp"] == "0:42:57" and v["fields"]["spiker"] == "14"
    assert set(v) >= {"id", "match_id", "set", "rally_seq", "action_type", "score_us", "score_them", "timestamp", "fields",
                      "start", "touch", "land"}
    assert "row" not in v and "set_no" not in v and "video_seconds" not in v


def test_recent_and_candidate_views():
    r = row_with(video_seconds=3661, spiker=14, evaluation="#", result="rally", start_pos_zone=1, touch_pos_zone=5,
                 ball_land_zone="none")
    assert RO.recent_view(r) == {"id": 1, "match_id": "M1", "set": 1, "rally_seq": 1, "action_type": "dig", "spiker": 14,
                                 "evaluation": "#", "result": "rally", "timestamp": "1:01:01", "score_us": 3, "score_them": 2}
    assert RO.candidate_view(r) == {"id": 1, "action_type": "dig", "timestamp": "1:01:01", "spiker": 14,
                                    "start_zone": 1, "touch_zone": 5, "land_zone": "none"}


# ---------- 位置ログ ----------

def test_log_values_matches_columns():
    row = row_with(video_seconds=2577, review_flag="none")
    cl = G.classify(0.5, 0.5, SETTINGS)
    vals = RO.log_values("confirm", row, "start", 0.5, 0.5, cl, None, SETTINGS, "2026-11-28T10:00:00")
    assert len(vals) == len(RO.LOG_COLS) and len(set(RO.LOG_COLS)) == len(RO.LOG_COLS)
    d = dict(zip(RO.LOG_COLS, vals))
    assert d["logged_at"] == "2026-11-28T10:00:00" and d["row_id"] == 1 and d["set"] == 1
    assert d["video_timestamp"] == "0:42:57" and d["source"] == "court" and d["method"] == "diagram"
    assert d["zone"] == cl["zone"] and d["ext1_max_m"] == 1.0 and d["review_flag"] == "none"


def test_log_values_image_source_and_no_position():
    pix = {"source": "image", "method": "point", "px": 10, "py": 20, "rms": 0.5, "lens": {"k": -0.1, "cx": 1, "cy": 2},
           "H": [1, 0, 0], "refs": {"a": 1}}
    d = dict(zip(RO.LOG_COLS, RO.log_values("set_pos", row_with(), "touch", None, None, RO.NONE_CL, pix, SETTINGS, "t")))
    assert d["x"] == "" and d["y"] == "" and d["source"] == "image" and d["method"] == "point"
    assert d["lens_k"] == -0.1 and d["calib_rms"] == 0.5 and d["H"] == "[1, 0, 0]" and d["zone"] == "none"


# ---------- 保存層との結合（DB の制約に通ること） ----------

def new_store():
    st = SqliteStore()
    st.add_match("M1", "2026", "team_a", "team_b", "2026-09-04", subject_no=20)
    return st


@pytest.mark.parametrize("at", TYPES)
def test_plan_start_rows_are_accepted_by_the_database(at):
    d = base(action_type=at, fields=sample_fields(at))
    plan = RO.plan_start(d, SETTINGS)
    with new_store() as st:
        rid = st.insert(plan.values)
        saved = st.get(rid)
        for k, v in plan.values.items():
            assert saved[k] == v
        assert RO.record_view(saved)["timestamp"] == "0:42:57"


def test_plan_start_no_position_is_accepted_by_the_database():
    with new_store() as st:
        rid = st.insert(RO.plan_start(base(position=None, no_position=True), SETTINGS).values)
        assert st.get(rid)["start_pos_zone"] is None and st.get(rid)["review_flag"] == "uncertain"


def test_database_rejects_what_the_plan_does_not_check():
    plan = RO.plan_start(base(match_id="NO_SUCH_MATCH"), SETTINGS)
    with new_store() as st:
        with pytest.raises(StoreError):
            st.insert(plan.values)               # 試合が未登録（外部キー）。画面向けの事前確認は #7a


def test_start_then_edit_flow_against_the_database():
    with new_store() as st:
        d = base(action_type="cover", fields={"cover_ready": "ready", "toucher": "teammate", "evaluation": "none",
                                              "spiker": "14", "result": "rally"})
        plan = RO.plan_start(d, SETTINGS)
        assert RO.start_warnings(plan.values, st.find({"match_id": "M1"})) == []
        rid = st.insert(plan.values)
        assert st.get(rid)["cover_status"] == "prepared_only" and st.get(rid)["touch_pos_zone"] == "none"
        # 2行目: 得点が戻っている → 警告（保存はできる）
        d2 = base(action_type="dig", rally_seq="2", score_us="2", score_them="2", timestamp="0:42:50",
                  fields=sample_fields("dig"))
        p2 = RO.plan_start(d2, SETTINGS)
        warns = RO.start_warnings(p2.values, st.find({"match_id": "M1"}))
        assert len(warns) == 2 and any("得点が戻って" in w for w in warns) and any("video_timestamp が戻って" in w for w in warns)
        rid2 = st.insert(p2.values)
        # 詳細項目の更新（toucher を subject に）→ cover_status が自動で actual
        ch = RO.plan_update_fields(st.get(rid), {"fields": {"toucher": "subject"}, "score_us": "0"})
        st.update(rid, ch)
        assert st.get(rid)["cover_status"] == "actual" and st.get(rid)["score_us"] == 0
        # touch の上書き
        pe = RO.plan_edit(st.get(rid), "touch", {"position": {"x": 0.3, "y": 0.4}}, SETTINGS)
        st.update(rid, pe.values)
        assert st.get(rid)["touch_pos_area"] == "court" and st.get(rid)["touch_pos_x"] == 0.3
        # v_stats は元の列名で読める
        v = st.query("SELECT \"set\", video_timestamp FROM v_stats WHERE id = ?", (rid2,))[0]
        assert v == {"set": 1, "video_timestamp": "0:42:50"}
