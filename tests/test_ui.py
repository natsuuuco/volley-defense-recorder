"""画面（recorder.html）のテスト（#11b。旧 ui_smoke_7b.py の pytest 化）。実サーバー＋ヘッドレスブラウザ（Playwright）。

  pip install playwright && playwright install chromium
  python -m pytest tests/test_ui.py        … 画面テストだけ
  python -m pytest -m "not ui"             … 画面テストを除く

Playwright・Chromium が使えない環境では、テストはスキップされる。環境変数 REQUIRE_UI=1 のときは、スキップではなく失敗にする（CI の設定漏れを見逃さないため）。
映像・画面ショット・実データは使わない。座標は画面の関数（setDraftFromXY）で直接指定する。各テストは独立（試合 M1、対象選手 #20 を登録済みの空の DB から始まる）。
"""
import os

import pytest

import fields as FD

pytestmark = pytest.mark.ui
REQUIRE = os.environ.get("REQUIRE_UI") == "1"

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    if REQUIRE:
        raise
    pytest.skip("playwright が未導入です（pip install playwright && playwright install chromium）", allow_module_level=True)


def _unavailable(reason):
    if REQUIRE:
        pytest.fail("REQUIRE_UI=1 ですが画面テストを実行できません: " + reason)
    pytest.skip(reason)


@pytest.fixture(scope="module")
def browser():
    pw = sync_playwright().start()
    try:
        b = pw.chromium.launch()
    except Exception as e:                                   # Chromium 未インストール・起動不可
        pw.stop()
        _unavailable("Chromium を起動できません: " + str(e).splitlines()[0])
    yield b
    b.close()
    pw.stop()


class UI:
    def __init__(self, pg, api, errs):
        self.pg, self.api, self.store, self.errs = pg, api, api.store, errs


@pytest.fixture
def ui(browser, api):
    pg = browser.new_page(viewport={"width": 1500, "height": 1000})
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    pg.on("dialog", lambda d: d.accept())
    pg.goto(f"http://127.0.0.1:{api.port}/")
    pg.wait_for_function("MATRIX && state")
    yield UI(pg, api, errs)
    pg.close()


# ---------- 補助 ----------

def head(pg, match="M1", set_no="1", us="3", them="2", rally="1", ts="0:42:57"):
    for k, v in {"match_id": match, "set": set_no, "score_us": us, "score_them": them, "rally_seq": rally, "timestamp": ts}.items():
        pg.fill("#" + k, v)


def set_fields(pg, **kv):
    for k, v in kv.items():
        f = FD.BY_NAME[k]
        pg.evaluate(f"setF('{k}','{v}'" + ("" if f["kind"] == "enum" else ",true") + ")")


def place(pg, x, y):
    """現在のモードで、座標を直接指定して確定する。"""
    pg.evaluate(f"setDraftFromXY({x},{y},{{source:'court',method:'diagram'}})")
    pg.wait_for_function("draft")
    pg.evaluate("confirmPosition()")


def start_cover(pg, ready="ready", tempo="other"):
    pg.select_option("#action", "cover")
    pg.evaluate("onActionChange()")
    head(pg)
    set_fields(pg, spiker="14", attack_tempo=tempo, cover_ready=ready, cover_block_count="2", is_setter_absent="false",
               toucher="none", next_toucher="3", review_flag="none")


def active(pg, name):
    """項目 name のボタンのうち、選択中のもの（無ければ None）。"""
    label = FD.BY_NAME[name]["label"]
    return pg.evaluate("""l=>{const d=[...document.querySelectorAll('#detailBody .fld')].find(x=>x.querySelector('.fl').textContent.replace(/^[◎○] /,'')===l);
        const b=d&&d.querySelector('button.active'); return b?b.textContent:null;}""", label)


# ---------- 起動・表示 ----------

def test_startup_shows_empty_state(ui):
    pg = ui.pg
    assert not ui.errs, ui.errs
    info = pg.inner_text("#fileInfo")
    assert "0行" in info and "最終 id -" in info, info
    assert pg.query_selector("#lockWarn") is None                           # 旧 Excel の警告バナーが無い
    assert pg.get_attribute("#set", "max") == "5"
    assert pg.eval_on_selector_all("#matchList option", "e=>e.map(x=>x.value)") == ["M1"]
    assert pg.title() == "位置入力"
    assert "Win+Shift+S" not in pg.inner_text("#dropZone")


def test_cover_fields_follow_display_order_and_hide_fixed_fields(ui):
    pg = ui.pg
    pg.select_option("#action", "cover")
    pg.evaluate("onActionChange()")
    order = [n for n in FD.MATRIX["display_order"] if FD.rule(n, "cover") not in ("-", "N")]
    shown = pg.evaluate("orderedFields().filter(f=>(f.rules['cover']||'-')!=='-'&&f.rules['cover']!=='N').map(f=>f.name)")
    assert shown == order
    labels = pg.eval_on_selector_all("#detailBody .fl", "e=>e.map(x=>x.textContent.replace(/^[◎○] /,''))")
    assert labels == [FD.BY_NAME[n]["label"] for n in order]
    fixed = [f["name"] for f in FD.MATRIX["fields"] if FD.rule(f["name"], "cover") == "N"]
    assert fixed and all(FD.BY_NAME[n]["label"] not in labels for n in fixed)
    assert "自動で none（非表示）" in pg.inner_text("#detailBody")


def test_attack_tempo_keys(ui):
    pg = ui.pg
    pg.select_option("#action", "cover")
    pg.evaluate("onActionChange()")
    for key, want in (("q", "quick"), ("w", "other"), ("d", "none"), ("e", "none")):     # e は割当なし（値は変わらない）
        pg.keyboard.press(key)
        assert pg.evaluate("newF.attack_tempo") == want, key
    buttons = pg.evaluate("""l=>{const d=[...document.querySelectorAll('#detailBody .fld')].find(x=>x.querySelector('.fl').textContent.includes(l));
        return [...d.querySelectorAll('button')].map(b=>b.textContent);}""", FD.BY_NAME["attack_tempo"]["label"])
    assert buttons == ["quick", "other", "none"]


# ---------- 記録の流れ ----------

def test_start_touch_and_update_fields_use_the_same_id(ui):
    pg = ui.pg
    start_cover(pg, tempo="quick")
    set_fields(pg, toucher="subject", result="rally", evaluation="#")
    pg.evaluate("setDraftFromXY(0.5,0.4,{source:'court',method:'diagram'})")
    pg.wait_for_function("draft")
    pg.evaluate("confirmPosition()")
    pg.wait_for_function("current && current.id")
    cid = pg.evaluate("current.id")
    row = ui.store.get(cid)
    assert row["match_id"] == "M1" and row["video_seconds"] == 2577 and row["start_pos_x"] == 0.5
    assert row["attack_tempo"] == "quick" and row["attack_type"] == "none" and row["attack_course"] == "none"   # N 規則は none で保存
    assert f"id {cid}" in pg.inner_text("#status") and "Excel" not in pg.inner_text("#status")
    assert pg.inner_text("#recent thead th:first-child") == "id"
    assert pg.inner_text("#recent tbody tr:last-child td:first-child") == str(cid)
    assert pg.inner_text("#current").startswith(f"id: {cid}")
    pg.evaluate("setMode('touch')")
    pg.evaluate("setDraftFromXY(0.3,0.6,{source:'court',method:'diagram'})")
    pg.wait_for_function("draft")
    pg.evaluate("confirmPosition()")
    pg.wait_for_function("current.touch && current.touch.x!=null")
    row = ui.store.get(cid)
    assert (row["touch_pos_x"], row["touch_pos_y"]) == (0.3, 0.6)
    pg.evaluate("setF('evaluation','-')")
    pg.evaluate("saveFields()")
    pg.wait_for_function("current.fields.evaluation==='-'")
    assert ui.store.get(cid)["evaluation"] == "-"
    assert not ui.errs, ui.errs


def test_load_search_and_overwrite_position_by_id(ui):
    pg = ui.pg
    code, out = ui.api.start()                                   # 行は API で作る（この画面テストは、既存行の操作を確認する）
    assert code == 200
    rid = out["current"]["id"]
    pg.evaluate("reloadState(false)")
    pg.fill("#editRow", str(rid))
    pg.evaluate("loadRow()")
    pg.wait_for_function("editRow")
    assert pg.evaluate("editRow") == rid and pg.is_visible("#editBanner")
    assert "DBを事前バックアップ" in pg.inner_text("#editBanner")
    pg.evaluate("setMode('land')")
    pg.evaluate("setDraftFromXY(0.7,0.7,{source:'court',method:'diagram'})")
    pg.wait_for_function("draft")
    pg.evaluate("confirmPosition()")
    pg.wait_for_function("current.land && current.land.x!=null")
    assert ui.store.get(rid)["ball_land_x"] == 0.7
    assert len(list((ui.api.tmp / "backup").glob("*.sqlite3"))) == 1       # 初回の編集でバックアップが作られる
    pg.evaluate("endEdit()")
    pg.fill("#match_id", "M1")
    pg.fill("#rally_seq", "1")
    pg.evaluate("searchRows()")
    pg.wait_for_selector("#rowCand tr.pick")
    assert pg.inner_text("#rowCand th:first-child") == "id" and pg.inner_text("#rowCand tr.pick td:first-child") == str(rid)
    pg.click("#rowCand tr.pick")
    pg.wait_for_function("editRow")
    assert pg.evaluate("current.id") == rid


def test_unregistered_match_is_rejected_and_cancel_deletes_last_row(ui):
    pg = ui.pg
    head(pg, match="NOPE", rally="2", ts="0:43:00", us="4")
    pg.evaluate("setMode('start')")
    place(pg, 0.5, 0.4)
    pg.wait_for_function("document.getElementById('status').textContent.includes('登録されていません')")
    assert ui.store.count() == 0
    assert all("500" in e for e in ui.errs), ui.errs                        # 検証済みエラーの想定応答（500）以外のエラーは無い
    pg.fill("#match_id", "M1")
    pg.evaluate("confirmPosition()")
    pg.wait_for_function("current && current.id")
    nid = pg.evaluate("current.id")
    pg.evaluate("cancelRecord()")
    pg.wait_for_function("current===null")
    assert ui.store.get(nid) is None


# ---------- 試合の登録・訂正（#7c） ----------

def fill_match(pg, **kv):
    d = {"mId": "SAMPLE-UI", "mSeason": "2026-27", "mTeam": "team_a", "mOpp": "team_q", "mDate": "2026-11-01", "mNo": "7"}
    d.update(kv)
    pg.evaluate("document.getElementById('matchBox').open=true")
    for i, v in d.items():
        pg.fill("#" + i, v)


def test_match_info_hint_for_unregistered_and_registered(ui):
    pg = ui.pg
    pg.fill("#match_id", "NOPE")
    pg.dispatch_event("#match_id", "input")
    assert "未登録の試合です" in pg.inner_text("#matchInfo")
    pg.fill("#match_id", "M1")
    pg.dispatch_event("#match_id", "input")
    info = pg.inner_text("#matchInfo")
    assert "対象選手 #20" in info and "team_b" in info


def test_register_match_from_screen_then_duplicate_and_invalid_number(ui):
    pg = ui.pg
    fill_match(pg)
    pg.click("text=登録（新規）")
    pg.wait_for_function("document.getElementById('matchMsg').textContent.includes('登録しました')")
    m = ui.store.get_match("SAMPLE-UI")
    assert m and m["subject_no"] == 7 and m["date"] == "2026-11-01"
    assert pg.input_value("#match_id") == "SAMPLE-UI" and "対象選手 #7" in pg.inner_text("#matchInfo")
    assert "SAMPLE-UI" in pg.eval_on_selector_all("#matchList option", "e=>e.map(x=>x.value)")
    pg.click("text=登録（新規）")
    pg.wait_for_function("document.getElementById('matchMsg').textContent.includes('登録済み')")
    assert pg.inner_text("#matchMsg").startswith("エラー") and ui.store.get_match("SAMPLE-UI")["opponent"] == "team_q"
    fill_match(pg, mNo="999")
    pg.click("text=登録（新規）")
    pg.wait_for_function("document.getElementById('matchMsg').textContent.includes('範囲外')")
    assert ui.store.get_match("SAMPLE-UI")["subject_no"] == 7


def test_start_on_registered_match_then_correct_subject_number(ui):
    pg = ui.pg
    ui.store.add_match("SAMPLE-UI", "2026-27", "team_a", "team_q", "2026-11-01", 7)
    pg.evaluate("reloadState(false)")
    pg.select_option("#action", "dig")
    pg.evaluate("onActionChange()")
    head(pg, match="SAMPLE-UI", us="1", them="0", ts="0:10:00")
    set_fields(pg, spiker="3", next_toucher="3", attack_type="spike", attack_course="straight", dig_touch_quality="none",
               toucher="subject", is_setter_absent="false", evaluation="#", result="rally", review_flag="none")
    pg.evaluate("setMode('start')")
    place(pg, 0.5, 0.6)
    pg.wait_for_function("current && current.match_id==='SAMPLE-UI'")
    sid = pg.evaluate("current.id")
    assert ui.store.query("SELECT subject_no FROM v_stats WHERE id=?", (sid,))[0]["subject_no"] == 7
    assert "記録 1行" in pg.inner_text("#matchInfo")
    pg.evaluate("document.getElementById('matchBox').open=true")
    pg.fill("#mId", "")
    pg.click("text=登録内容を読み込む")
    assert (pg.input_value("#mOpp"), pg.input_value("#mNo"), pg.input_value("#mDate")) == ("team_q", "7", "2026-11-01")
    pg.fill("#mOpp", "team_r")
    pg.fill("#mNo", "8")
    pg.click("text=訂正を保存")
    pg.wait_for_function("document.getElementById('matchMsg').textContent.includes('訂正しました')")
    m = ui.store.get_match("SAMPLE-UI")
    assert (m["opponent"], m["subject_no"]) == ("team_r", 8)
    msg = pg.inner_text("#matchMsg")
    assert "7 → 8" in msg and "1 行" in msg                                  # 既存行があるときの警告
    assert (m["match_id"], m["team"], m["season"]) == ("SAMPLE-UI", "team_a", "2026-27")
    assert not ui.errs, ui.errs


# ---------- ball_trajectory（画面の表示と保存値の一致。条件付き固定値: cover で result=point → none） ----------

def test_ball_trajectory_is_filled_with_none_when_result_point_is_chosen(ui):
    pg = ui.pg
    pg.select_option("#action", "cover")
    pg.evaluate("onActionChange()")
    set_fields(pg, result="point")
    assert pg.evaluate("newF.ball_trajectory") == "none" and active(pg, "ball_trajectory") == "none"


def test_ball_trajectory_chosen_before_result_point_is_overridden_on_screen(ui):
    """先に back_zone を選び、あとで result=point にしたとき、画面もサーバーの固定値（none）に合わせる。"""
    pg = ui.pg
    pg.select_option("#action", "cover")
    pg.evaluate("onActionChange()")
    set_fields(pg, ball_trajectory="back_zone")
    assert active(pg, "ball_trajectory") == "back_zone"
    set_fields(pg, result="point")
    assert pg.evaluate("newF.ball_trajectory") == "none"
    assert active(pg, "ball_trajectory") == "none"


def test_ball_trajectory_saved_value_matches_screen_for_new_record(ui):
    pg = ui.pg
    start_cover(pg)
    set_fields(pg, ball_trajectory="back_zone", result="point", evaluation="none")
    shown = active(pg, "ball_trajectory")
    place(pg, 0.5, 0.4)
    pg.wait_for_function("current && current.id")
    saved = ui.store.get(pg.evaluate("current.id"))["ball_trajectory"]
    assert saved == "none" and shown == saved, (shown, saved)


def test_ball_trajectory_on_existing_row_follows_result_point(ui):
    pg = ui.pg
    f = {"spiker": "4", "attack_tempo": "other", "cover_block_count": "2", "cover_ready": "ready", "toucher": "none",
         "next_toucher": "3", "is_setter_absent": "false", "result": "rally", "ball_trajectory": "net_front", "review_flag": "none"}
    code, out = ui.api.start(action_type="cover", fields=f)
    assert code == 200, out
    rid = out["current"]["id"]
    pg.evaluate("reloadState(false)")
    pg.fill("#editRow", str(rid))
    pg.evaluate("loadRow()")
    pg.wait_for_function("editRow")
    assert active(pg, "ball_trajectory") == "net_front"
    pg.evaluate("setF('result','point')")
    pg.wait_for_function("curF.result==='point'")
    assert active(pg, "ball_trajectory") == "none"
    pg.evaluate("saveFields()")
    pg.wait_for_function("current.fields.result==='point'")
    assert ui.store.get(rid)["ball_trajectory"] == "none" and active(pg, "ball_trajectory") == "none"


# ---------- ball_trajectory: 条件が外れたとき（result を point から戻したとき）、自動で入れた値を取り消す ----------

def _cover_new(pg):
    pg.select_option("#action", "cover")
    pg.evaluate("onActionChange()")


def test_ball_trajectory_auto_value_is_cleared_when_result_returns_to_rally(ui):
    pg = ui.pg
    _cover_new(pg)
    set_fields(pg, result="point")
    assert active(pg, "ball_trajectory") == "none"
    set_fields(pg, result="rally")
    assert not pg.evaluate("newF.ball_trajectory") and active(pg, "ball_trajectory") is None       # 未選択（必須項目）に戻る


def test_ball_trajectory_earlier_choice_is_restored_when_result_returns_to_rally(ui):
    pg = ui.pg
    _cover_new(pg)
    set_fields(pg, ball_trajectory="back_zone")
    set_fields(pg, result="point")
    assert active(pg, "ball_trajectory") == "none"
    set_fields(pg, result="rally")
    assert active(pg, "ball_trajectory") == "back_zone"


def test_ball_trajectory_none_chosen_by_the_user_is_kept(ui):
    pg = ui.pg
    _cover_new(pg)
    set_fields(pg, ball_trajectory="none")
    set_fields(pg, result="point")
    set_fields(pg, result="rally")
    assert active(pg, "ball_trajectory") == "none"                 # 自動ではなく、利用者が選んだ値は残す


def test_ball_trajectory_restored_on_existing_row_and_saved_value_follows(ui):
    pg = ui.pg
    f = {"spiker": "4", "attack_tempo": "other", "cover_block_count": "2", "cover_ready": "ready", "toucher": "none",
         "next_toucher": "3", "is_setter_absent": "false", "result": "rally", "ball_trajectory": "net_front", "review_flag": "none"}
    code, out = ui.api.start(action_type="cover", fields=f)
    assert code == 200, out
    rid = out["current"]["id"]
    pg.evaluate("reloadState(false)")
    pg.fill("#editRow", str(rid))
    pg.evaluate("loadRow()")
    pg.wait_for_function("editRow")
    set_fields(pg, result="point")
    assert active(pg, "ball_trajectory") == "none"
    set_fields(pg, result="rally")
    assert active(pg, "ball_trajectory") == "net_front"
    pg.evaluate("saveFields()")
    pg.wait_for_function("current.fields.result==='rally'")
    assert ui.store.get(rid)["ball_trajectory"] == "net_front"


def test_ball_trajectory_none_stored_with_point_is_kept_when_row_is_loaded_and_result_changes(ui):
    """限界（仕様として固定）: 読み込んだ行の none が、自動か利用者の選択かは、行からは分からない。そのため、取り消さない。"""
    pg = ui.pg
    f = {"spiker": "4", "attack_tempo": "other", "cover_block_count": "2", "cover_ready": "ready", "toucher": "none",
         "next_toucher": "3", "is_setter_absent": "false", "result": "point", "review_flag": "none"}
    code, out = ui.api.start(action_type="cover", fields=f)
    assert code == 200, out
    rid = out["current"]["id"]
    pg.evaluate("reloadState(false)")
    pg.fill("#editRow", str(rid))
    pg.evaluate("loadRow()")
    pg.wait_for_function("editRow")
    assert active(pg, "ball_trajectory") == "none"
    set_fields(pg, result="rally")
    assert active(pg, "ball_trajectory") == "none"
