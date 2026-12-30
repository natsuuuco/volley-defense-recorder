"""HTTP API の通しテスト。画面・画像・映像は使わず、座標は直接指定する。

  1. test_scenario_*  … 記録の一連の流れ（試合登録 → cover / dig / reception / set / return の START・TOUCH →
                        詳細の更新 → 既存行の位置の修正）を API で再現し、DB の値を検査する。
  2. test_replay_*    … 合成データ（generate_sample_data）の全行を API に流し込み、保存された行が生成した行と
                        全項目で一致するか、check_data が ERROR・WARN 0 件かを検査する。
                        全 action_type・全 enum 値・Zone 1〜6 × Sub 1〜9 の全マス・全 area / ext を通る。

注意: 生成側（generate_sample_data）と API は、固定値の規則（fields.fixed_value）を共有している。
規則そのものの誤りは検出できない。検出できるのは、API・自動算出・DB の保存の整合である。
"""
import pytest

import check_data as CD
import court_geom as G
import fields as FD
import generate_sample_data as GEN
import record_ops as RO
import recorder as R
import schema as S

MATCH = {"match_id": "SAMPLE-FLOW", "season": "sample-season", "team": "example_team",
         "opponent": "example_opponent", "date": "2030-02-01", "subject_no": 7}


@pytest.fixture
def flow(api):
    """api に、通しテスト用の試合を画面と同じ API（/add_match）で登録したもの。"""
    code, out = api.post("/add_match", MATCH)
    assert code == 200 and out["ok"], out
    return api


def start(api, at, x_y, fields, rally, ts, **kw):
    # score_us はラリーごとに進める（同じ得点合計に複数の rally_seq があると check_data が ERROR にする）
    d = {"position_type": "start", "match_id": MATCH["match_id"], "set": 1, "rally_seq": rally, "timestamp": ts,
         "score_us": rally - 48, "score_them": 5, "action_type": at, "fields": fields}
    if x_y is None:
        d["no_position"] = True
    else:
        d["position"] = {"x": x_y[0], "y": x_y[1]}
    d.update(kw)
    code, out = api.post("/confirm", d)
    assert code == 200 and out["ok"], out
    return out["current"]["id"]


def put_pos(api, kind, row_id, x_y=None, none=False):
    d = {"position_type": kind, "current_id": row_id}
    d.update({"position_none": True} if none else {"position": {"x": x_y[0], "y": x_y[1]}})
    code, out = api.post("/confirm", d)
    assert code == 200 and out["ok"], out
    return out


# ---------- 1. 記録の一連の流れ ----------


def test_scenario_match_registration_is_required_before_start(api):
    code, out = api.start(match_id=MATCH["match_id"])
    assert code == 500 and "登録されていません" in out["error"] and api.store.count() == 0
    assert api.post("/add_match", MATCH)[0] == 200
    assert api.start(match_id=MATCH["match_id"])[0] == 200


def test_scenario_cover_start_touch_then_update_fields(flow):
    api = flow
    f = {"spiker": "4", "attack_tempo": "other", "cover_block_count": "2", "ball_trajectory": "none", "cover_ready": "ready",
         "toucher": "teammate", "next_toucher": "3", "is_setter_absent": "true", "result": "point"}
    cid = start(api, "cover", (0.7, 0.2), f, 60, "0:52:10")
    row = api.store.get(cid)
    assert row["cover_status"] == "prepared_only" and row["evaluation"] == "none"       # 自動算出（味方が触球）
    assert row["touch_pos_zone"] == "none" and row["touch_pos_x"] is None               # 対象選手以外の触球 → touch は none
    assert (row["start_pos_x"], row["start_pos_y"]) == (0.7, 0.2)
    exp = G.classify(0.7, 0.2, R.SETTINGS)
    assert (row["start_pos_zone"], row["start_pos_sub"]) == (exp["zone"], exp["sub"])
    put_pos(api, "touch", cid, none=True)
    assert api.store.get(cid)["touch_pos_zone"] == "none"
    code, out = api.post("/update_fields", {"current_id": cid, "fields": {"toucher": "subject", "evaluation": "+"}})
    assert code == 200 and out["ok"]
    row = api.store.get(cid)
    assert (row["toucher"], row["evaluation"], row["cover_status"]) == ("subject", "+", "actual")
    assert row["attack_type"] == row["attack_course"] == "none"                          # N 規則（cover では none 固定）


def test_scenario_dig_reception_set_return_and_edit(flow):
    api = flow
    dig = start(api, "dig", (0.5, 0.5), {"spiker": "11", "attack_type": "spike", "attack_course": "cross", "dig_touch_quality": "none",
                                        "toucher": "subject", "next_toucher": "3", "is_setter_absent": "false", "evaluation": "#",
                                        "result": "rally", "review_flag": "support"}, 61, "0:53:00")
    put_pos(api, "touch", dig, (0.46, 0.5))
    row = api.store.get(dig)
    assert row["review_flag"] == "support" and row["touch_pos_zone"] is not None and row["attack_tempo"] == "none"
    # 位置なしで START（reception）→ review_flag=uncertain、座標は空欄
    rec = start(api, "reception", None, {"toucher": "subject", "is_setter_absent": "true", "evaluation": "-", "result": "rally",
                                        "next_toucher": "3"}, 62, "0:54:00")
    put_pos(api, "touch", rec, (0.5, 0.3))                      # 触球位置は別に確定できる（START が位置なしでも）
    row = api.store.get(rec)
    assert row["start_pos_x"] is None and row["start_pos_y"] is None and row["review_flag"] == "uncertain"
    # set / return: START と TOUCH を別々に確定。toucher は定義表の固定値
    for at, rally, ts, sx, extra in (("set", 63, "0:55:00", (0.6, 0.55), {"next_toucher": "14", "evaluation": "#"}),
                                     ("return", 64, "0:56:00", (0.45, 0.5), {})):
        rid = start(api, at, sx, {"result": "rally", **extra}, rally, ts)
        put_pos(api, "touch", rid, (0.3, 0.45))
        row = api.store.get(rid)
        assert row["toucher"] == FD.fixed_value(FD.BY_NAME["toucher"], at) == "subject"
        assert (row["touch_pos_x"], row["touch_pos_y"]) == (0.3, 0.45) and row["start_pos_x"] == sx[0]
    # 既存行の修正（set_pos）: dig の touch をコート外へ。初回の編集なので、事前にバックアップが 1 つ作られる
    code, out = api.post("/set_pos", {"id": dig, "position_type": "touch", "position": {"x": 0.5, "y": -0.1}})
    assert code == 200 and out["before"] is not None
    row = api.store.get(dig)
    exp = G.classify(0.5, -0.1, R.SETTINGS)
    assert (row["touch_pos_area"], row["touch_pos_ext"]) == (exp["area"], exp["ext"]) and row["touch_pos_area"] == "outside_front"
    assert len(list((api.tmp / "backup").glob("*.sqlite3"))) == 1
    # 画面の「直近の記録」と状態
    st = api.get("/state")[1]
    assert st["row_count"] == 4 and st["last_id"] == rid and {m["match_id"]: m["rows"] for m in st["match_info"]}[MATCH["match_id"]] == 4
    # 全体の整合: 通しで作った行に ERROR がない
    errs = [x for x in CD.check(CD.load_rows(api.store)) if x[0] == "ERROR"]
    assert errs == [], errs


# ---------- 2. 合成データのリプレイ ----------

POS = {"start": "start_pos", "touch": "touch_pos", "land": "ball_land"}
SKIP_COLS = {"id", "excel_row"}


def input_fields(row):
    """生成した行 → API に送る詳細項目（入力項目 R / O で、値のあるもの）。"""
    at = row["action_type"]
    return {f["name"]: str(row[f["name"]]) for f in FD.applicable(at)
            if FD.rule(f["name"], at) in ("R", "O") and row.get(f["name"]) is not None}


def replay(api, data):
    """生成したデータの stats の全行を、画面と同じ API で記録する。戻り値は (生成した行, 保存された id) の一覧。"""
    for m in data["matches"]:
        assert api.post("/add_match", m)[1]["ok"]
    done = []
    for r in data["stats"]:
        d = {"position_type": "start", "match_id": r["match_id"], "set": r["set_no"], "rally_seq": r["rally_seq"],
             "timestamp": RO.fmt_seconds(r["video_seconds"]), "score_us": r["score_us"], "score_them": r["score_them"],
             "action_type": r["action_type"], "fields": input_fields(r)}
        if r["start_pos_x"] is None:
            d["no_position"] = True
        else:
            d["position"] = {"x": r["start_pos_x"], "y": r["start_pos_y"]}
        code, out = api.post("/confirm", d)
        assert code == 200 and out["ok"], (r, out)
        rid = out["current"]["id"]
        for kind in ("touch", "land"):
            pre = POS[kind]
            if r.get(pre + "_x") is not None:
                put_pos(api, kind, rid, (r[pre + "_x"], r[pre + "_y"]))
            elif r.get(pre + "_zone") == "none":
                put_pos(api, kind, rid, none=True)
        done.append((r, rid))
    return done


def diffs(expected, actual):
    out = []
    for k, v in expected.items():
        if k in SKIP_COLS:
            continue
        a = actual.get(k)
        same = (a == pytest.approx(v, abs=1e-5)) if isinstance(v, float) and a is not None else a == v
        if not same:
            out.append((k, v, a))
    return out


@pytest.fixture(scope="module")
def sample():
    return GEN.generate(seed=GEN.DEFAULT_SEED)


@pytest.fixture
def replayed(api, sample):
    done = replay(api, sample)
    return api, sample, done


def test_replay_saved_rows_equal_generated_rows(replayed):
    api, sample, done = replayed
    assert len(done) == len(sample["stats"]) and api.store.count() == len(sample["stats"])
    bad = []
    for r, rid in done:
        d = diffs(r, api.store.get(rid))
        if d:
            bad.append((rid, r["action_type"], d[:4]))
    assert bad == [], f"{len(bad)} 行で不一致: {bad[:3]}"


def test_replay_ids_are_consecutive_in_order(replayed):
    _, _, done = replayed
    ids = [rid for _, rid in done]
    assert ids == list(range(ids[0], ids[0] + len(ids)))


def test_replay_database_passes_check_data_without_error_or_warn(replayed):
    api, _, _ = replayed
    found = CD.check(CD.load_rows(api.store))
    assert [x for x in found if x[0] in ("ERROR", "WARN")] == [], found[:5]


def test_replay_covers_every_action_type_and_enum_value(replayed):
    api, _, _ = replayed
    rows = api.store.find()
    assert {r["action_type"] for r in rows} == set(FD.TYPES)
    for f in FD.MATRIX["fields"]:
        if f["kind"] == "enum":
            have = {str(r[f["name"]]) for r in rows}
            assert set(f["values"]) <= have, (f["name"], set(f["values"]) - have)


def test_replay_covers_all_zone_sub_cells_and_areas(replayed):
    api, _, _ = replayed
    rows = api.store.find()
    cells = {(r[p + "_zone"], r[p + "_sub"]) for r in rows for p in POS.values() if isinstance(r[p + "_zone"], int)}
    assert cells == {(z, s) for z in S.ZONES for s in S.SUBS}
    assert {r[p + "_area"] for r in rows for p in ("touch_pos", "ball_land")} >= set(S.AREAS) - {None}
