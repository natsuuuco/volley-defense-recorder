"""recorder の HTTP 処理のテスト（#7a: SqliteStore への付け替え）。メモリ上の DB と、実際の HTTP サーバーで確認する。

映像・画面ショット・Excel は不要。行は id で指定する（旧 Excel の行番号ではない）。
画面（recorder.html）は #7b で id に対応するため、ここでは API だけを検査する。
"""
import csv
import http.client
import json
import threading
import urllib.error
import urllib.request

import pytest

import court_geom as G
import fields as FD
import recorder as R


from http_support import Client, sample_fields   # noqa: F401（共有ヘルパー。api フィクスチャは conftest.py）


def backups(api):
    return list((api.tmp / "backup").glob("*.sqlite3"))


# ---------- START（新規追加） ----------


def test_start_inserts_row_and_returns_id(api):
    code, out = api.start()
    assert code == 200 and out["ok"]
    cur = out["current"]
    assert isinstance(cur["id"], int) and "row" not in cur
    row = api.store.get(cur["id"])
    assert (row["match_id"], row["set_no"], row["rally_seq"], row["video_seconds"]) == ("M1", 1, 1, 2577)
    assert (row["start_pos_x"], row["start_pos_y"]) == (0.5, 0.5)
    assert cur["timestamp"] == "0:42:57" and cur["set"] == 1
    assert cur["start"]["zone"] == row["start_pos_zone"]
    assert cur["id"] in R.CREATED_IDS


def test_start_rows_get_consecutive_ids_and_match_info_comes_from_matches(api):
    a = api.start()[1]["current"]["id"]
    b = api.start(rally_seq="2", timestamp="0:43:10")[1]["current"]["id"]
    assert b == a + 1
    v = api.store.query("SELECT season, team, opponent, date, subject_no FROM v_stats WHERE id = ?", (b,))[0]
    assert v == {"season": "2026-27", "team": "team_a", "opponent": "team_b", "date": "2026-09-04", "subject_no": 20}


def test_start_unregistered_match_is_rejected_without_writing(api):
    code, out = api.start(match_id="NOPE")
    assert code == 500 and not out["ok"] and "登録されていません" in out["error"]
    assert api.store.count() == 0 and not R.CREATED_IDS


def test_start_fixed_values_and_autofill_follow_definition(api):
    f = sample_fields("cover", toucher="subject", cover_ready="ready", result="rally")
    _, out = api.start(action_type="cover", fields=f)
    row = api.store.get(out["current"]["id"])
    assert row["cover_status"] == "actual"                    # 自動算出
    assert row["attack_type"] == "none"                        # N 規則は none 固定
    assert row["review_flag"] == "none"


def test_start_conditional_rule_cover_point_sets_ball_trajectory_none(api):
    f = sample_fields("cover", result="point", ball_trajectory="net_front")
    _, out = api.start(action_type="cover", fields=f)
    assert api.store.get(out["current"]["id"])["ball_trajectory"] == "none"


def test_start_no_position_saves_uncertain_without_coordinates(api):
    code, out = api.start(position=None, no_position=True)
    assert code == 200
    row = api.store.get(out["current"]["id"])
    assert row["review_flag"] == "uncertain" and row["start_pos_x"] is None and row["start_pos_zone"] is None
    assert out["classified"]["zone"] == "none"


@pytest.mark.parametrize("override,msg", [
    ({"set": "6"}, "範囲外"), ({"action_type": "foo"}, "action_type が不正"), ({"match_id": ""}, "match_id が必要"),
    ({"timestamp": "abc"}, "形式が不正"), ({"score_us": ""}, "score_us / score_them は必須"),
    ({"position": None}, "STARTの位置が必要"), ({"position": {"x": 9, "y": 0}}, "想定範囲外"),
    ({"rally_seq": "0"}, "範囲外"),
])
def test_start_validation_errors_do_not_write(api, override, msg):
    code, out = api.start(**override)
    assert code == 500 and msg in out["error"]
    assert api.store.count() == 0 and not R.CREATED_IDS


def test_start_returns_warnings_for_score_going_back(api):
    api.start(score_us="5", score_them="4")
    _, out = api.start(rally_seq="2", timestamp="0:43:00", score_us="3", score_them="2")
    assert any("得点が戻っています" in w for w in out["warnings"])


def test_start_warning_labels_use_id_not_row_number(api):
    api.start(score_us="5", score_them="4")
    _, out = api.start(rally_seq="2", timestamp="0:43:00", score_us="3", score_them="2")
    assert all("row " not in w for w in out["warnings"]) and any("id " in w for w in out["warnings"])


# ---------- 位置の上書き（confirm の touch / land、set_pos） ----------


def test_confirm_touch_updates_created_row_without_backup(api):
    cur = api.start()[1]["current"]
    code, out = api.post("/confirm", {"position_type": "touch", "current_id": cur["id"], "position": {"x": 0.3, "y": -0.2}})
    assert code == 200
    row = api.store.get(cur["id"])
    assert (row["touch_pos_x"], row["touch_pos_y"], row["touch_pos_area"]) == (0.3, -0.2, "outside_front")
    assert backups(api) == []                                   # この起動で作成した行は、バックアップ不要


def test_confirm_touch_none_sets_none_values(api):
    cur = api.start()[1]["current"]
    api.post("/confirm", {"position_type": "touch", "current_id": cur["id"], "position_none": True})
    row = api.store.get(cur["id"])
    assert (row["touch_pos_zone"], row["touch_pos_area"], row["touch_pos_x"]) == ("none", "none", None)


def test_confirm_start_none_is_rejected(api):
    cur = api.start()[1]["current"]
    code, out = api.post("/confirm", {"position_type": "start", "current_id": cur["id"], "position_none": True,
                                      "match_id": "M1"})
    assert code == 500                                          # START は新規作成の経路。none はそもそも通らない


def test_confirm_without_current_id(api):
    code, out = api.post("/confirm", {"position_type": "touch", "position": {"x": 0.3, "y": 0.2}})
    assert code == 500 and "編集中レコードがありません" in out["error"]


def test_confirm_bad_position_type(api):
    code, out = api.post("/confirm", {"position_type": "end"})
    assert code == 500 and "position_type が不正" in out["error"]


def test_set_pos_existing_row_backs_up_once_and_returns_before(api):
    rid = api.store.insert({"match_id": "M1", "set_no": 1, "score_us": 1, "score_them": 0, "action_type": "dig",
                            "video_seconds": 10, "rally_seq": 1, "start_pos_zone": 6, "start_pos_sub": 5,
                            "start_pos_x": 0.5, "start_pos_y": 0.7})
    code, out = api.post("/set_pos", {"id": rid, "position_type": "start", "position": {"x": 0.2, "y": 0.6}})
    assert code == 200 and out["before"]["x"] == 0.5 and out["current"]["id"] == rid
    assert api.store.get(rid)["start_pos_x"] == 0.2
    assert len(backups(api)) == 1
    api.post("/set_pos", {"id": rid, "position_type": "start", "position": {"x": 0.25, "y": 0.6}})
    assert len(backups(api)) == 1                               # 2回目以降は追加しない


def test_set_pos_missing_row_and_invalid_input_do_not_back_up(api):
    code, out = api.post("/set_pos", {"id": 999, "position_type": "start", "position": {"x": 0.2, "y": 0.6}})
    assert code == 500 and "の行がありません" in out["error"]
    rid = api.start()[1]["current"]["id"]
    code, out = api.post("/set_pos", {"id": rid, "position_type": "start", "position": {"x": 9, "y": 0}})
    assert code == 500 and "想定範囲外" in out["error"]
    assert backups(api) == []                                   # 検査に通らない入力ではバックアップしない


def test_set_pos_without_id(api):
    code, out = api.post("/set_pos", {"position_type": "start", "position": {"x": 0.2, "y": 0.6}})
    assert code == 500 and "id が指定されていません" in out["error"]


def test_backup_of_non_created_row_edit_via_confirm(api):
    rid = api.store.insert({"match_id": "M1", "set_no": 1, "score_us": 1, "score_them": 0, "action_type": "dig",
                            "video_seconds": 10, "rally_seq": 1})
    api.post("/confirm", {"position_type": "touch", "current_id": rid, "position": {"x": 0.3, "y": 0.4}})
    assert len(backups(api)) == 1


# ---------- 詳細項目の更新 ----------


def test_update_fields_changes_fields_and_scores(api):
    cur = api.start()[1]["current"]
    code, out = api.post("/update_fields", {"current_id": cur["id"], "fields": {"evaluation": "-", "notes": "メモ"},
                                            "score_us": "4", "score_them": "2"})
    assert code == 200
    row = api.store.get(cur["id"])
    assert (row["evaluation"], row["notes"], row["score_us"], row["score_them"]) == ("-", "メモ", 4, 2)
    assert out["current"]["fields"]["evaluation"] == "-"


def test_update_fields_invalid_value_leaves_row_unchanged(api):
    cur = api.start()[1]["current"]
    before = api.store.get(cur["id"])
    code, out = api.post("/update_fields", {"current_id": cur["id"], "fields": {"evaluation": "zzz"}})
    assert code == 500 and "evaluation" in out["error"]
    assert api.store.get(cur["id"]) == before


def test_update_fields_without_current_id(api):
    code, out = api.post("/update_fields", {"fields": {}})
    assert code == 500 and "編集中レコードがありません" in out["error"]


# ---------- 取消・読込・検索・状態 ----------


def test_cancel_deletes_last_created_row(api):
    cur = api.start()[1]["current"]
    code, out = api.post("/cancel", {"id": cur["id"]})
    assert code == 200 and api.store.get(cur["id"]) is None and cur["id"] not in R.CREATED_IDS


def test_cancel_rejects_rows_not_created_in_this_run(api):
    rid = api.store.insert({"match_id": "M1", "set_no": 1, "score_us": 1, "score_them": 0, "action_type": "dig",
                            "video_seconds": 10, "rally_seq": 1})
    code, out = api.post("/cancel", {"id": rid})
    assert code == 500 and "STARTで作成した行以外" in out["error"] and api.store.get(rid) is not None


def test_cancel_rejects_when_not_the_last_row(api):
    first = api.start()[1]["current"]["id"]
    api.start(rally_seq="2", timestamp="0:43:10")
    code, out = api.post("/cancel", {"id": first})
    assert code == 500 and "最後に作成した行ではない" in out["error"] and api.store.get(first) is not None


def test_load_row(api):
    cur = api.start()[1]["current"]
    code, out = api.post("/load_row", {"id": cur["id"]})
    assert code == 200 and out["current"]["id"] == cur["id"] and out["current"]["fields"]["spiker"] == "3"
    code, out = api.post("/load_row", {"id": 9999})
    assert code == 500 and "の行がありません" in out["error"]


def test_find_rows_returns_candidates_with_ids(api):
    a = api.start(rally_seq="7")[1]["current"]["id"]
    b = api.start(rally_seq="7", timestamp="0:42:59", action_type="cover", fields=sample_fields("cover"))[1]["current"]["id"]
    api.start(rally_seq="8", timestamp="0:43:30")
    code, out = api.post("/find_rows", {"match_id": "M1", "rally_seq": "7"})
    assert code == 200 and [r["id"] for r in out["rows"]] == [a, b]
    assert {"action_type", "timestamp", "spiker", "start_zone", "touch_zone", "land_zone"} <= set(out["rows"][0])
    code, out = api.post("/find_rows", {"match_id": "M1", "rally_seq": "x"})
    assert code == 500 and "整数" in out["error"]
    assert api.post("/find_rows", {"match_id": "M1", "rally_seq": "99"})[1]["rows"] == []


def test_state_lists_recent_rows_registered_matches_and_last_id(api):
    api.store.add_match("M2", "2026-27", "team_a", "team_c", "2026-09-08", 20)
    ids = [api.start(rally_seq=str(i), timestamp=f"0:43:{i:02d}")[1]["current"]["id"] for i in range(1, 9)]
    code, st = api.get("/state")
    assert code == 200
    assert st["matrix_version"] == FD.MATRIX["version"]
    assert st["matches"] == ["M1", "M2"] and st["last_id"] == ids[-1] and st["row_count"] == 8 and st["file"] == ":memory:"
    assert [r["id"] for r in st["recent"]] == ids[-R.RECENT_N:]
    assert "row" not in st["recent"][0] and st["recent"][0]["timestamp"].startswith("0:43:")


def test_state_on_empty_db(api):
    _, st = api.get("/state")
    assert st["row_count"] == 0 and st["last_id"] is None and st["recent"] == []


def test_parse_ts_endpoint(api):
    assert api.post("/parse_ts", {"timestamp": "０：４２：５７"})[1]["text"] == "0:42:57"
    assert api.post("/parse_ts", {"timestamp": "bad"})[0] == 500


# ---------- 位置ログ ----------


def read_log(api):
    with open(R.LOG_CSV, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_position_log_records_row_id(api):
    cur = api.start(pix={"source": "image", "px": 10, "py": 20})[1]["current"]
    api.post("/confirm", {"position_type": "touch", "current_id": cur["id"], "position": {"x": 0.3, "y": 0.4}})
    rows = read_log(api)
    assert [r["operation"] for r in rows] == ["confirm", "confirm"]
    assert [r["row_id"] for r in rows] == [str(cur["id"])] * 2
    assert "excel_row" not in rows[0] and rows[0]["video_timestamp"] == "0:42:57" and rows[0]["px"] == "10"
    assert [r["position_type"] for r in rows] == ["start", "touch"]


def test_position_log_failure_does_not_fail_the_save(api, monkeypatch):
    (api.tmp / "blocked").mkdir()
    monkeypatch.setattr(R, "LOG_CSV", api.tmp / "blocked")      # ディレクトリには書けない
    code, out = api.start()
    assert code == 200 and any("位置ログに書き込めませんでした" in w for w in out["warnings"])
    assert api.store.count() == 1


# ---------- その他 ----------


def test_unknown_route_is_404(api):
    code = None
    try:
        urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{api.port}/nope", data=b"{}", method="POST",
                                                      headers={"Content-Type": "application/json"}), timeout=5)
    except urllib.error.HTTPError as e:
        code = e.code
    assert code == 404


def test_matrix_and_layout_endpoints(api):
    assert api.get("/matrix")[1]["version"] == FD.MATRIX["version"]
    assert api.get("/layout")[1]["cells"]


# ---------- 試合の登録・訂正（#7c） ----------

NEW = {"match_id": "SAMPLE-1", "season": "2026-27", "team": "team_a", "opponent": "team_x", "date": "2026-10-01",
       "subject_no": "20"}


def test_add_match_registers_and_lists_it(api):
    code, out = api.post("/add_match", NEW)
    assert code == 200 and out["match_id"] == "SAMPLE-1"
    assert api.store.get_match("SAMPLE-1")["subject_no"] == 20
    info = {m["match_id"]: m for m in out["match_info"]}
    assert info["SAMPLE-1"]["rows"] == 0 and info["SAMPLE-1"]["opponent"] == "team_x"
    assert "SAMPLE-1" in api.get("/state")[1]["matches"]


def test_registered_match_can_be_used_by_start(api):
    api.post("/add_match", NEW)
    code, out = api.start(match_id="SAMPLE-1")
    assert code == 200
    v = api.store.query("SELECT subject_no, opponent FROM v_stats WHERE id = ?", (out["current"]["id"],))[0]
    assert v == {"subject_no": 20, "opponent": "team_x"}
    assert {m["match_id"]: m["rows"] for m in api.get("/state")[1]["match_info"]}["SAMPLE-1"] == 1


def test_add_match_duplicate_is_rejected(api):
    api.post("/add_match", NEW)
    code, out = api.post("/add_match", {**NEW, "opponent": "other"})
    assert code == 500 and "登録済み" in out["error"]
    assert api.store.get_match("SAMPLE-1")["opponent"] == "team_x"      # 既存の内容は変わらない


@pytest.mark.parametrize("override,msg", [
    ({"date": "2026-02-30"}, "存在しない日付"), ({"date": "2026/10/01"}, "YYYY-MM-DD"), ({"subject_no": "100"}, "範囲外"),
    ({"subject_no": ""}, "整数"), ({"match_id": "a b"}, "match_id"), ({"team": ""}, "team を入力"),
])
def test_add_match_validation_errors_do_not_write(api, override, msg):
    code, out = api.post("/add_match", {**NEW, **override})
    assert code == 500 and msg in out["error"]
    assert api.store.get_match(NEW["match_id"]) is None and len(api.store.list_matches()) == 1


def test_match_info_includes_row_count_and_roster_subject(api):
    api.store.set_roster("team_a", 20, position="L", family_name="Sample", given_name="Taro")
    api.start()
    info = {m["match_id"]: m for m in api.get("/state")[1]["match_info"]}["M1"]
    assert (info["rows"], info["subject_no"], info["subject_name"], info["subject_position"]) == (1, 20, "Sample", "L")


def test_update_match_changes_editable_fields_with_backup(api):
    code, out = api.post("/update_match", {"match_id": "M1", "opponent": "team_z", "date": "2026-09-05", "subject_no": "20"})
    assert code == 200 and out["changed"] == ["opponent", "date"] and out["warnings"] == []   # 背番号は同じ値なので変更なし
    m = api.store.get_match("M1")
    assert (m["opponent"], m["date"], m["team"], m["season"]) == ("team_z", "2026-09-05", "team_a", "2026-27")
    assert len(backups(api)) == 1


def test_update_match_subject_change_warns_when_rows_exist(api):
    api.start()
    code, out = api.post("/update_match", {"match_id": "M1", "subject_no": "5"})
    assert code == 200 and out["changed"] == ["subject_no"]
    assert any("20 → 5" in w and "1 行" in w for w in out["warnings"])
    assert api.store.get_match("M1")["subject_no"] == 5


def test_update_match_subject_change_without_rows_has_no_warning(api):
    code, out = api.post("/update_match", {"match_id": "M1", "subject_no": "5"})
    assert code == 200 and out["warnings"] == []


def test_update_match_without_changes_does_not_back_up(api):
    code, out = api.post("/update_match", {"match_id": "M1", "opponent": "team_b"})
    assert code == 200 and out["changed"] == [] and backups(api) == []


def test_update_match_cannot_change_match_id_season_or_team(api):
    code, out = api.post("/update_match", {"match_id": "M1", "season": "x", "team": "y"})
    assert code == 500 and "訂正する項目がありません" in out["error"]
    assert api.store.get_match("M1")["team"] == "team_a"


@pytest.mark.parametrize("d,msg", [
    ({"match_id": "NOPE", "opponent": "x"}, "登録されていません"), ({"opponent": "x"}, "登録されていません"),
    ({"match_id": "M1", "date": "bad"}, "date"), ({"match_id": "M1", "opponent": " "}, "opponent"),
    ({"match_id": "M1", "subject_no": "x"}, "整数"),
])
def test_update_match_errors_leave_data_unchanged(api, d, msg):
    before = api.store.get_match("M1")
    code, out = api.post("/update_match", d)
    assert code == 500 and msg in out["error"]
    assert api.store.get_match("M1") == before and backups(api) == []


# ---------- 残りのエンドポイントと異常系 ----------


@pytest.fixture
def files(api, tmp_path, monkeypatch):
    """設定・プロファイル・HTML の書込み先を tmp_path に向ける（実際の data/ と config/ を変更しない）。"""
    monkeypatch.setattr(R, "DATA", tmp_path / "data")
    monkeypatch.setattr(R, "PROFILES", tmp_path / "venue_profiles.json")
    html = tmp_path / "recorder.html"
    html.write_text("<html><body>test page</body></html>", encoding="utf-8")
    monkeypatch.setattr(R, "HTML", html)
    return api


def raw_post(api, path, body, headers=None):
    """本文をそのまま送る（不正な JSON などの異常系用）。"""
    conn = http.client.HTTPConnection("127.0.0.1", api.port, timeout=10)
    try:
        h = {"Content-Type": "application/json", "Content-Length": str(len(body))}
        h.update(headers or {})
        conn.request("POST", path, body=body, headers=h)
        r = conn.getresponse()
        return r.status, r.read()
    finally:
        conn.close()


def status_of(url_path, api, method="GET", data=None):
    req = urllib.request.Request(f"http://127.0.0.1:{api.port}{url_path}", data=data, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.headers.get("Content-Type"), r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type"), e.read()


# --- 画面（HTML）と未定義のパス ---


def test_get_root_serves_html(files):
    for path in ("/", "/index.html"):
        code, ctype, body = status_of(path, files)
        assert code == 200 and ctype.startswith("text/html") and b"test page" in body


def test_get_unknown_path_is_404(api):
    assert status_of("/nope", api)[0] == 404


# --- 不正な本文 ---


@pytest.mark.parametrize("body", [b"{not json", b"[1, 2]", b'"text"', b"\xff\xfe"])
def test_invalid_json_body_returns_400_and_server_keeps_working(api, body):
    code, raw = raw_post(api, "/confirm", body)
    out = json.loads(raw)
    assert code == 400 and out["ok"] is False and "本文" in out["error"]
    assert api.store.count() == 0
    assert api.get("/state")[0] == 200          # 例外でスレッドが落ちても、サーバーは応答し続ける


def test_invalid_content_length_returns_400(api):
    code, raw = raw_post(api, "/confirm", b"{}", {"Content-Length": "abc"})
    assert code == 400 and json.loads(raw)["ok"] is False


def test_empty_body_is_treated_as_empty_object(api):
    code, raw = raw_post(api, "/confirm", b"", {"Content-Length": "0"})
    assert code == 500 and "position_type" in json.loads(raw)["error"]     # 本文は有効。必須項目が無いというエラー


# --- /classify ---


@pytest.mark.parametrize("x,y", [(0.5, 0.25), (0.0, 1.0), (0.9, 0.9), (-0.111, 0.5), (0.5, -0.2), (1.2, 1.2)])
def test_classify_endpoint_matches_court_geom(api, x, y):
    code, out = api.post("/classify", {"x": x, "y": y})
    exp = G.classify(x, y, R.SETTINGS)
    assert code == 200 and out["ok"]
    assert {k: out[k] for k in exp} == exp


def test_classify_endpoint_uses_current_settings(api):
    api.post("/classify", {"x": 0.5, "y": -0.3})
    R.SETTINGS["ext_level1_max_m"], R.SETTINGS["ext_level2_max_m"] = 0.5, 1.0
    out = api.post("/classify", {"x": 0.5, "y": -0.3})[1]          # ネット面から 2.7m
    assert out["area"] == "outside_front" and out["ext"] == "level3"


def test_classify_missing_or_bad_value_is_an_error(api):
    for d in ({}, {"x": 0.5}, {"x": "abc", "y": 0.5}):
        code, out = api.post("/classify", d)
        assert code == 500 and out["ok"] is False and out["error"]


# --- /autofill ---


def test_autofill_cover_status_and_evaluation(api):
    f = lambda **kw: api.post("/autofill", {"action_type": "cover", "fields": kw})[1]["fields"]
    assert f(cover_ready="ready", toucher="subject") == {"cover_status": "actual"}
    assert f(cover_ready="moving", toucher="teammate") == {"cover_status": "prepared_only", "evaluation": "none"}
    assert f(cover_ready="ready", toucher="teammate", evaluation="+") == {"cover_status": "prepared_only"}   # 入力済みの評価は上書きしない
    assert f(cover_ready="none") == {"cover_status": "none"}
    assert f() == {}


def test_autofill_conditional_rule_follows_definition(api):
    for cr in FD.MATRIX["conditional_rules"]:
        cond = cr["if"]
        out = api.post("/autofill", {"action_type": cond["action_type"],
                                     "fields": {k: v for k, v in cond.items() if k != "action_type"}})[1]
        assert {k: str(v) for k, v in cr["set"].items()}.items() <= out["fields"].items()
    # 条件を満たさない値では、固定しない
    out = api.post("/autofill", {"action_type": "cover", "fields": {"result": "lost"}})[1]
    assert "ball_trajectory" not in out["fields"]


def test_autofill_ignores_invalid_or_unknown_fields(api):
    out = api.post("/autofill", {"action_type": "cover", "fields": {"toucher": "no_such_value", "zzz": "1", "cover_ready": "ready"}})
    assert out[0] == 200 and out[1]["fields"] == {}        # 不正な値と未定義の項目は無視し、エラーにしない


def test_autofill_other_action_types_return_nothing(api):
    assert api.post("/autofill", {"action_type": "dig", "fields": {"toucher": "subject"}})[1]["fields"] == {}


# --- /settings ---


def test_settings_save_updates_memory_and_file(files, tmp_path):
    code, out = files.post("/settings", {"ext_level1_max_m": "2", "ext_level2_max_m": "5"})
    assert code == 200 and out["settings"] == {"ext_level1_max_m": 2.0, "ext_level2_max_m": 5.0}
    assert R.SETTINGS == out["settings"]
    saved = json.loads((tmp_path / "data" / "position_settings.json").read_text(encoding="utf-8"))
    assert saved == out["settings"]
    assert files.get("/state")[1]["settings"] == out["settings"]
    assert G.load_settings(tmp_path / "data") == out["settings"]       # 再起動後に読み戻せる


def test_settings_partial_update_keeps_other_value(files):
    files.post("/settings", {"ext_level1_max_m": 1.5})
    assert R.SETTINGS == {"ext_level1_max_m": 1.5, "ext_level2_max_m": G.DEFAULT_SETTINGS["ext_level2_max_m"]}


@pytest.mark.parametrize("d", [{"ext_level1_max_m": 3, "ext_level2_max_m": 3}, {"ext_level1_max_m": 0},
                               {"ext_level1_max_m": 5}, {"ext_level1_max_m": "abc"}])
def test_settings_invalid_values_change_nothing(files, tmp_path, d):
    before = dict(R.SETTINGS)
    code, out = files.post("/settings", d)
    assert code == 500 and out["ok"] is False
    assert R.SETTINGS == before
    assert not (tmp_path / "data" / "position_settings.json").exists()


# --- /profiles, /profile_save, /profile_lens ---

PROFILE = {"name": "example_venue", "label": "Example", "free_rgb": [10, 20, 30]}


def test_profiles_empty_when_file_is_missing(files):
    out = files.get("/profiles")[1]
    assert out["ok"] and out["profiles"] == {} and "points" in out


def test_profile_save_applies_defaults_and_persists(files):
    code, out = files.post("/profile_save", PROFILE)
    assert code == 200
    p = out["profiles"]["example_venue"]
    assert p == {"label": "Example", "free_rgb": [10, 20, 30], "free_tol": 42, "center_rgb": None, "center_tol": 42, "line_min": 235}
    assert json.loads(R.PROFILES.read_text(encoding="utf-8")) == out["profiles"]
    assert files.get("/profiles")[1]["profiles"] == out["profiles"]


def test_profile_save_sanitizes_name_and_keeps_existing_profiles(files):
    files.post("/profile_save", PROFILE)
    out = files.post("/profile_save", {"name": " new venue/1 ", "free_rgb": [1, 2, 3], "free_tol": "7"})[1]
    assert set(out["profiles"]) == {"example_venue", "new_venue_1"}
    assert out["profiles"]["new_venue_1"]["label"] == "new_venue_1" and out["profiles"]["new_venue_1"]["free_tol"] == 7


def test_profile_save_blank_name_or_missing_color_writes_nothing(files):
    for d in ({"name": "  ", "free_rgb": [1, 2, 3]}, {"name": "x"}, {"name": "x", "free_rgb": [1, 2, 3], "free_tol": "abc"}):
        code, out = files.post("/profile_save", d)
        assert code == 500 and out["ok"] is False
    assert not R.PROFILES.exists()


def test_profile_lens_sets_rounded_k(files):
    files.post("/profile_save", PROFILE)
    out = files.post("/profile_lens", {"profile": "example_venue", "k": 0.123456})[1]
    assert out["profiles"]["example_venue"]["lens_k"] == 0.1235
    assert json.loads(R.PROFILES.read_text(encoding="utf-8"))["example_venue"]["lens_k"] == 0.1235


def test_profile_lens_unknown_profile_or_bad_k(files):
    code, out = files.post("/profile_lens", {"profile": "nothing", "k": 0.1})
    assert code == 500 and "見つかりません" in out["error"]
    files.post("/profile_save", PROFILE)
    code, out = files.post("/profile_lens", {"profile": "example_venue", "k": "abc"})
    assert code == 500
    assert "lens_k" not in json.loads(R.PROFILES.read_text(encoding="utf-8"))["example_venue"]


def test_calib_endpoints_report_missing_libraries(api, monkeypatch):
    monkeypatch.setattr(R, "C", None)
    monkeypatch.setattr(R, "C_ERR", "No module named 'numpy'", raising=False)
    for path in ("/calib_auto", "/calib_manual", "/overlay", "/pix2court"):
        code, out = api.post(path, {})
        assert code == 500 and "numpy" in out["error"], path
    assert api.get("/state")[1]["calib_ready"] is False
    assert api.get("/profiles")[1]["points"] == []


def test_calib_auto_unknown_profile(files, monkeypatch):
    monkeypatch.setattr(R, "C", object())          # 画像処理（numpy / Pillow）は、プロファイル検索の後でしか使わない
    code, out = files.post("/calib_auto", {"profile": "nothing", "image": ""})
    assert code == 500 and "見つかりません" in out["error"]


# --- 行の読み込み・検索の異常系 ---


@pytest.mark.parametrize("d,msg", [({}, "指定されていません"), ({"id": ""}, "指定されていません"), ({"id": "abc"}, "整数"),
                                   ({"id": 0}, "範囲外"), ({"id": 9999}, "がありません")])
def test_load_row_errors(api, d, msg):
    code, out = api.post("/load_row", d)
    assert code == 500 and msg in out["error"]


@pytest.mark.parametrize("d", [{"match_id": "M1"}, {"match_id": "M1", "rally_seq": "abc"}, {"match_id": "M1", "rally_seq": "0"}])
def test_find_rows_invalid_rally_seq(api, d):
    code, out = api.post("/find_rows", d)
    assert code == 500 and out["ok"] is False


def test_find_rows_without_hits_returns_empty_list(api):
    api.start()
    assert api.post("/find_rows", {"match_id": "M1", "rally_seq": "99"})[1]["rows"] == []
    assert api.post("/find_rows", {"match_id": "NONE", "rally_seq": "1"})[1]["rows"] == []
    assert api.post("/find_rows", {"rally_seq": "1"})[1]["rows"] == []


# --- 試合の訂正（match_id の型）、DB 未接続 ---


def test_update_match_with_numeric_match_id_reports_not_registered(api):
    code, out = api.post("/update_match", {"match_id": 123, "opponent": "x"})
    assert code == 500 and "123" in out["error"] and "登録されていません" in out["error"]


def test_update_match_without_match_id(api):
    code, out = api.post("/update_match", {"opponent": "x"})
    assert code == 500 and "未指定" in out["error"]


def test_state_without_database_is_an_error_not_a_crash(api, monkeypatch):
    monkeypatch.setattr(R, "STORE", None)
    code, out = api.get("/state")
    assert code == 500 and "DB が開かれていません" in out["error"]
    code, out = api.post("/load_row", {"id": 1})
    assert code == 500 and "DB が開かれていません" in out["error"]


# --- 同時リクエスト ---


def test_concurrent_starts_are_serialized(api):
    n, results = 12, []
    lock = threading.Lock()

    def work(i):
        r = api.start(rally_seq=str(i + 1), timestamp=f"0:{i:02d}:00", score_us=str(i), score_them="0")
        with lock:
            results.append(r)

    ts = [threading.Thread(target=work, args=(i,)) for i in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert all(code == 200 and out["ok"] for code, out in results)
    ids = {out["current"]["id"] for _, out in results}
    assert len(ids) == n and api.store.count() == n and ids == R.CREATED_IDS


def test_concurrent_first_edits_back_up_only_once(api):
    ids = [api.start(rally_seq=str(i + 1))[1]["current"]["id"] for i in range(3)]
    R.CREATED_IDS.clear()                      # 前回までに作成した行を編集する状況にする
    ts = [threading.Thread(target=api.post, args=("/update_fields", {"current_id": i, "fields": {}, "score_us": "5"}))
          for i in ids]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(backups(api)) == 1


# --- 要求元の検査（Host / Origin / Content-Type） ---


def send(api, method, path, headers, body=b""):
    """指定したヘッダーだけで送る（Host を省略・偽装できるように、http.client の自動付与を止める）。"""
    conn = http.client.HTTPConnection("127.0.0.1", api.port, timeout=10)
    try:
        h = {"Host": f"127.0.0.1:{api.port}", "Content-Length": str(len(body)), **headers}
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for k, v in h.items():
            if v is not None:
                conn.putheader(k, v)
        conn.endheaders(body)
        r = conn.getresponse()
        return r.status, r.read()
    finally:
        conn.close()


MATCH = json.dumps({"match_id": "SAMPLE-X", "season": "2026-27", "team": "team_a", "opponent": "team_b",
                    "date": "2026-01-01", "subject_no": "1"}).encode()
JSON_TYPE = "application/json"


@pytest.mark.parametrize("headers,status", [
    ({"Content-Type": "text/plain"}, 415),
    ({"Content-Type": "application/x-www-form-urlencoded"}, 415),
    ({}, 415),
    ({"Content-Type": JSON_TYPE, "Origin": "http://example.com"}, 403),
    ({"Content-Type": JSON_TYPE, "Origin": "null"}, 403),
    ({"Content-Type": JSON_TYPE, "Origin": "http://127.0.0.1:1"}, 403),
    ({"Content-Type": JSON_TYPE, "Host": "example.com"}, 403),
    ({"Content-Type": JSON_TYPE, "Host": None}, 403),
])
def test_rejected_post_does_not_write(api, headers, status):
    before = len(api.store.list_matches())
    code, raw = send(api, "POST", "/add_match", headers, MATCH)
    assert code == status and json.loads(raw)["ok"] is False
    assert len(api.store.list_matches()) == before


@pytest.mark.parametrize("name", ["127.0.0.1", "localhost", "LOCALHOST"])
def test_same_origin_post_is_accepted(api, name):
    host = f"{name}:{api.port}"
    code, raw = send(api, "POST", "/add_match", {"Host": host, "Origin": f"http://{host.lower()}",
                                                 "Content-Type": "application/json; charset=utf-8"}, MATCH)
    assert code == 200 and json.loads(raw)["ok"] is True


@pytest.mark.parametrize("path", ["/", "/state", "/matrix"])
def test_get_with_foreign_host_is_rejected(api, path):
    code, raw = send(api, "GET", path, {"Host": f"example.com:{api.port}"})
    assert code == 403 and json.loads(raw)["ok"] is False


def test_preflight_is_not_allowed(api):
    code, _ = send(api, "OPTIONS", "/add_match", {"Origin": "http://example.com"})
    assert code == 501


def test_negative_content_length_returns_400(api):
    code, raw = raw_post(api, "/confirm", b"{}", {"Content-Length": "-1"})
    assert code == 400 and json.loads(raw)["ok"] is False
