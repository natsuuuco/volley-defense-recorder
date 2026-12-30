"""store（SqliteStore）の単体テスト。メモリ上の DB と、tmp_path 内のファイルのみを使う。"""
import copy
import sqlite3
import threading
import time
import warnings

import pytest

import fields as FD
import schema as S
import store as ST
from store import SqliteStore, StoreError


def new_store():
    s = SqliteStore()
    s.add_match("M1", "2026-27", "team_a", "team_b", "2026-09-04", 20)
    return s


def row(**kw):
    base = {"match_id": "M1", "set_no": 1, "score_us": 0, "score_them": 0, "action_type": "cover",
            "video_seconds": 100, "rally_seq": 1}
    base.update(kw)
    return base


# ---------- 開く・作る ----------


def test_new_file_store_creates_schema_and_persists(tmp_path):
    p = tmp_path / "sub" / "stats.sqlite3"
    with SqliteStore(p) as s:
        s.add_match("M1", "2026-27", "a", "b", "2026-09-04", 20)
        rid = s.insert(row(toucher="subject"))
    assert p.exists()
    with SqliteStore(p) as s2:                         # 再オープン（版が一致すれば開ける）
        assert s2.get(rid)["toucher"] == "subject"


def test_open_rejects_db_made_with_different_matrix(tmp_path):
    p = tmp_path / "stats.sqlite3"
    SqliteStore(p).close()
    m2 = copy.deepcopy(FD.MATRIX)
    f = next(f for f in m2["fields"] if f["kind"] == "enum")
    f["values"] = f["values"][:-1]                     # enum の値を1つ減らす（値域の変更）
    with pytest.raises(S.SchemaMismatch):
        SqliteStore(p, matrix=m2)


def test_open_rejects_unrelated_sqlite_file(tmp_path):
    p = tmp_path / "other.sqlite3"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE t (a)")
    c.commit()
    c.close()
    with pytest.raises(S.SchemaMismatch):
        SqliteStore(p)


def test_existing_empty_file_is_treated_as_new(tmp_path):
    p = tmp_path / "empty.sqlite3"
    p.write_bytes(b"")
    with SqliteStore(p) as s:
        assert s.count() == 0


# ---------- insert / get ----------


def test_insert_returns_incrementing_ids_and_get_round_trips():
    s = new_store()
    a = s.insert(row(rally_seq=1, toucher="subject", next_toucher=5, cover_block_count=2, excel_row=17))
    b = s.insert(row(rally_seq=2, next_toucher="none", cover_block_count="none"))
    assert b == a + 1
    r = s.get(a)
    assert (r["toucher"], r["next_toucher"], r["cover_block_count"], r["excel_row"]) == ("subject", 5, 2, 17)
    r2 = s.get(b)
    assert (r2["next_toucher"], r2["cover_block_count"]) == ("none", "none")
    assert s.get(9999) is None


def test_null_and_none_are_kept_distinct():
    s = new_store()
    a = s.insert(row())
    b = s.insert(row(rally_seq=2, ball_land_zone="none", ball_land_area="none"))
    assert s.get(a)["ball_land_zone"] is None
    assert s.get(b)["ball_land_zone"] == "none"


@pytest.mark.parametrize("bad", [{}, {"id": 5}, {"no_such_column": 1}, {"toucher; DROP TABLE stats": "x"}])
def test_insert_rejects_empty_or_unknown_columns(bad):
    s = new_store()
    data = dict(row(), **bad) if bad else {}
    with pytest.raises(StoreError):
        s.insert(data)
    assert s.count() == 0


def test_insert_constraint_violation_is_store_error():
    s = new_store()
    with pytest.raises(StoreError, match="制約"):
        s.insert(row(toucher="someone"))
    with pytest.raises(StoreError, match="制約"):
        s.insert(row(match_id="NO_SUCH"))               # 外部キー
    assert s.count() == 0


def test_insert_into_unknown_table_rejected():
    with pytest.raises(StoreError, match="テーブル"):
        new_store().insert(row(), table="matches")


# ---------- update / delete ----------


def test_update_changes_only_given_columns():
    s = new_store()
    rid = s.insert(row(toucher="teammate", evaluation="none"))
    s.update(rid, {"toucher": "subject", "next_toucher": 3})
    r = s.get(rid)
    assert (r["toucher"], r["next_toucher"], r["evaluation"], r["rally_seq"]) == ("subject", 3, "none", 1)


def test_update_can_set_null():
    s = new_store()
    rid = s.insert(row(toucher="subject"))
    s.update(rid, {"toucher": None})
    assert s.get(rid)["toucher"] is None


def test_update_invalid_value_leaves_row_unchanged():
    s = new_store()
    rid = s.insert(row(toucher="subject"))
    with pytest.raises(StoreError, match="制約"):
        s.update(rid, {"toucher": "bad"})
    assert s.get(rid)["toucher"] == "subject"


@pytest.mark.parametrize("changes", [{"id": 9}, {"zzz": 1}])
def test_update_rejects_unknown_columns(changes):
    s = new_store()
    rid = s.insert(row())
    with pytest.raises(StoreError):
        s.update(rid, changes)


def test_update_missing_id_is_error():
    s = new_store()
    with pytest.raises(StoreError, match="id=999"):
        s.update(999, {"toucher": "subject"})
    with pytest.raises(StoreError, match="id=999"):
        s.update(999, {})


def test_delete_removes_row_and_missing_id_is_error():
    s = new_store()
    rid = s.insert(row())
    s.delete(rid)
    assert s.get(rid) is None
    with pytest.raises(StoreError, match="id="):
        s.delete(rid)


def test_ids_are_not_reused_after_delete():
    s = new_store()
    a = s.insert(row())
    s.delete(a)
    assert s.insert(row()) > a


# ---------- find / count / recent / last_id ----------


def seed(s):
    s.add_match("M2", "2026-27", "team_a", "team_c", "2026-09-05", 20)
    ids = []
    for i, (m, r, at) in enumerate([("M1", 1, "cover"), ("M1", 1, "dig"), ("M1", 2, "cover"), ("M2", 1, "cover")]):
        ids.append(s.insert(row(match_id=m, rally_seq=r, action_type=at, video_seconds=100 + i)))
    return ids


def test_find_by_equality_and_order():
    s = new_store()
    ids = seed(s)
    assert [r["id"] for r in s.find({"match_id": "M1"})] == ids[:3]
    assert [r["id"] for r in s.find({"match_id": "M1", "rally_seq": 1})] == ids[:2]
    assert [r["id"] for r in s.find({"match_id": "M1"}, desc=True)] == ids[:3][::-1]
    assert [r["id"] for r in s.find({}, limit=2)] == ids[:2]
    assert [r["id"] for r in s.find(order_by="video_seconds", desc=True, limit=1)] == [ids[-1]]


def test_find_with_none_and_in():
    s = new_store()
    ids = seed(s)
    s.update(ids[0], {"toucher": "subject"})
    assert [r["id"] for r in s.find({"toucher": "subject"})] == [ids[0]]
    assert [r["id"] for r in s.find({"toucher": None})] == ids[1:]
    assert [r["id"] for r in s.find({"action_type": ["dig", "cover"], "match_id": "M2"})] == [ids[3]]
    assert s.find({"action_type": []}) == []


@pytest.mark.parametrize("where", [{"zzz": 1}, {"match_id; DROP TABLE stats": 1}])
def test_find_rejects_unknown_columns(where):
    with pytest.raises(StoreError):
        new_store().find(where)


def test_find_rejects_unknown_order_column():
    with pytest.raises(StoreError):
        new_store().find(order_by="zzz")


def test_count_recent_last_id():
    s = new_store()
    assert s.last_id() is None and s.count() == 0 and s.recent(3) == []
    ids = seed(s)
    assert s.count() == 4 and s.count({"match_id": "M1"}) == 3
    assert s.last_id() == ids[-1]
    assert [r["id"] for r in s.recent(2)] == ids[-2:]
    assert [r["id"] for r in s.recent(10)] == ids


# ---------- transaction ----------


def test_transaction_commits_on_success_and_rolls_back_on_error():
    s = new_store()
    with s.transaction():
        s.insert(row(rally_seq=1))
        s.insert(row(rally_seq=2))
    assert s.count() == 2
    with pytest.raises(RuntimeError):
        with s.transaction():
            s.insert(row(rally_seq=3))
            raise RuntimeError("boom")
    assert s.count() == 2


def test_nested_transaction_joins_outer_and_rolls_back_together():
    s = new_store()
    with pytest.raises(StoreError):
        with s.transaction():
            s.insert(row(rally_seq=1))
            with s.transaction():
                s.insert(row(rally_seq=2))
                s.insert(row(rally_seq=3, toucher="bad"))
    assert s.count() == 0


def test_insert_many_is_atomic():
    s = new_store()
    with pytest.raises(StoreError):
        s.insert_many([row(rally_seq=1), row(rally_seq=2), row(rally_seq=3, set_no=9)])
    assert s.count() == 0
    ids = s.insert_many([row(rally_seq=1), row(rally_seq=2)])
    assert len(ids) == 2 and s.count() == 2


def test_store_usable_after_failed_transaction():
    s = new_store()
    with pytest.raises(StoreError):
        with s.transaction():
            s.insert(row(toucher="bad"))
    s.insert(row())
    assert s.count() == 1


# ---------- move_to_excluded ----------


def test_move_to_excluded_moves_row_with_reason():
    s = new_store()
    rid = s.insert(row(toucher="none", excel_row=42, ball_land_zone="none"))
    new_id = s.move_to_excluded(rid, "足切り（8近傍の外）")
    assert s.get(rid) is None
    moved = s.get(new_id, "stats_excluded")
    assert (moved["excluded_reason"], moved["excel_row"], moved["toucher"], moved["ball_land_zone"]) == ("足切り（8近傍の外）", 42, "none", "none")
    assert s.count() == 0 and s.count(table="stats_excluded") == 1


def test_move_to_excluded_missing_id_changes_nothing():
    s = new_store()
    s.insert(row())
    with pytest.raises(StoreError, match="id=999"):
        s.move_to_excluded(999, "x")
    assert s.count() == 1 and s.count(table="stats_excluded") == 0


# ---------- 試合・ロスター ----------


def test_match_crud():
    s = new_store()
    assert s.get_match("M1")["opponent"] == "team_b"
    s.add_match("M0", "2026-27", "team_a", "team_z", "2026-09-01", 20)
    assert [m["match_id"] for m in s.list_matches()] == ["M0", "M1"]       # 日付順
    s.update_match("M1", {"opponent": "team_x", "subject_no": 14})
    assert (s.get_match("M1")["opponent"], s.get_match("M1")["subject_no"]) == ("team_x", 14)
    assert s.get_match("NONE") is None


def test_match_errors():
    s = new_store()
    with pytest.raises(StoreError):
        s.add_match("M1", "s", "t", "o", "2026-09-04", 1)             # 重複
    with pytest.raises(StoreError):
        s.add_match("M9", "s", "t", "o", "2026/09/04", 1)             # 日付形式
    with pytest.raises(StoreError):
        s.update_match("M1", {"match_id": "X"})                       # 主キーは変更不可
    with pytest.raises(StoreError, match="M9"):
        s.update_match("M9", {"opponent": "x"})


def test_roster_upsert_and_subject_lookup():
    s = new_store()
    assert s.subject("M1") == {"subject_no": 20, "position": None, "family_name": None, "given_name": None}
    s.set_roster("team_a", 20, position="L", family_name="Sample", given_name="Taro")
    s.set_roster("team_a", 20, position="L", family_name="Sample2")      # 置き換え
    s.set_roster("team_b", 20, position="OH")
    assert [(r["team"], r["number"], r["family_name"]) for r in s.get_roster()] == \
        [("team_a", 20, "Sample2"), ("team_b", 20, None)]
    assert len(s.get_roster("team_a")) == 1
    assert s.subject("M1") == {"subject_no": 20, "position": "L", "family_name": "Sample2", "given_name": None}
    assert s.subject("NONE") is None


def test_roster_rejects_unknown_field():
    with pytest.raises(StoreError):
        new_store().set_roster("t", 1, height=190)


# ---------- query ----------


def test_query_reads_view_and_rejects_non_select():
    s = new_store()
    seed(s)
    rows = s.query('SELECT "set", video_timestamp FROM v_stats WHERE match_id = ? ORDER BY id', ("M1",))
    assert rows[0] == {"set": 1, "video_timestamp": "0:01:40"}
    assert s.query("select count(*) AS n from stats;")[0]["n"] == 4
    for bad in ["DELETE FROM stats", "select 1; drop table stats", "PRAGMA table_info(stats)", "  "]:
        with pytest.raises(StoreError):
            s.query(bad)
    assert s.count() == 4


# ---------- backup / 検査 ----------


def test_backup_creates_consistent_copy(tmp_path):
    s = SqliteStore(tmp_path / "stats.sqlite3")
    s.add_match("M1", "2026-27", "a", "b", "2026-09-04", 20)
    ids = [s.insert(row(rally_seq=i, toucher="subject")) for i in range(1, 4)]
    dst = s.backup(tmp_path / "backup")
    assert dst.exists() and dst.suffix == ".sqlite3"
    with SqliteStore(dst) as copy_:                                   # 版の検査も通る
        assert [r["id"] for r in copy_.find()] == ids
        assert copy_.integrity_check()


def test_backup_rotation_keeps_latest(tmp_path):
    s = new_store()
    made = []
    for _ in range(5):
        made.append(s.backup(tmp_path / "bk", keep=3))
        time.sleep(0.002)
    left = sorted((tmp_path / "bk").glob("*.sqlite3"))
    assert left == sorted(made)[-3:]


def test_backup_rejected_inside_transaction_and_bad_keep(tmp_path):
    s = new_store()
    with s.transaction():
        with pytest.raises(StoreError, match="トランザクション"):
            s.backup(tmp_path / "bk")
    with pytest.raises(StoreError, match="keep"):
        s.backup(tmp_path / "bk", keep=0)


def test_integrity_check_ok():
    assert new_store().integrity_check() is True


# ---------- スレッド・終了 ----------


def test_concurrent_inserts_from_threads():
    s = new_store()
    errors, ids = [], []
    lock = threading.Lock()

    def work(k):
        try:
            for i in range(25):
                rid = s.insert(row(rally_seq=k * 100 + i + 1))
                with lock:
                    ids.append(rid)
        except Exception as e:                                        # noqa: BLE001
            errors.append(e)

    ts = [threading.Thread(target=work, args=(k,)) for k in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors
    assert s.count() == 200 and len(set(ids)) == 200


def test_closed_store_raises():
    s = new_store()
    s.close()
    with pytest.raises(sqlite3.ProgrammingError):
        s.count()


def test_subject_lookup_does_not_mix_teams():
    """別チームの同じ背番号の選手を、対象選手として返さない。"""
    s = new_store()
    s.set_roster("team_b", 20, position="OH", family_name="Other")
    assert s.subject("M1") == {"subject_no": 20, "position": None, "family_name": None, "given_name": None}


# ---------- 値域の制約（DB が保証する範囲） ----------

RANGE_OK = [{"set_no": 1}, {"set_no": 5}, {"score_us": 0}, {"score_us": 99}, {"score_them": 99}, {"video_seconds": 0},
            {"video_seconds": S.MAX_VIDEO_SECONDS}, {"rally_seq": 1}, {"start_pos_x": -1.5}, {"start_pos_y": 2.5},
            {"start_pos_zone": 1}, {"start_pos_zone": 6}, {"start_pos_sub": 9}, {"touch_pos_zone": "none"},
            {"touch_pos_area": "outside_corner"}, {"touch_pos_ext": "level3"}, {"ball_land_area": "none"}]
RANGE_NG = [{"set_no": 0}, {"set_no": 6}, {"score_us": -1}, {"score_us": 100}, {"score_them": 100}, {"video_seconds": -1},
            {"video_seconds": S.MAX_VIDEO_SECONDS + 1}, {"rally_seq": 0}, {"start_pos_x": -1.51}, {"start_pos_x": 2.51},
            {"start_pos_y": "abc"}, {"start_pos_zone": 0}, {"start_pos_zone": 7}, {"start_pos_zone": "x"}, {"start_pos_sub": 10},
            {"touch_pos_zone": 7}, {"touch_pos_area": "inside"}, {"touch_pos_ext": "level4"}, {"ball_land_ext": "far"},
            {"action_type": "serve"}, {"evaluation": "!"}]


@pytest.mark.parametrize("kw", RANGE_OK)
def test_boundary_values_are_accepted(kw):
    s = new_store()
    rid = s.insert(row(**kw))
    for k, v in kw.items():
        assert s.get(rid)[k] == v


@pytest.mark.parametrize("kw", RANGE_NG)
def test_out_of_range_values_are_rejected_on_insert_and_update(kw):
    s = new_store()
    with pytest.raises(StoreError, match="制約"):
        s.insert(row(**kw))
    assert s.count() == 0
    rid = s.insert(row())
    before = s.get(rid)
    with pytest.raises(StoreError, match="制約"):
        s.update(rid, kw)
    assert s.get(rid) == before


@pytest.mark.parametrize("subject_no", [-1, 100, "x"])
def test_match_subject_no_range(subject_no):
    with pytest.raises(StoreError):
        new_store().add_match("M9", "s", "t", "o", "2026-09-04", subject_no)


@pytest.mark.parametrize("number", [-1, 100])
def test_roster_number_range(number):
    with pytest.raises(StoreError):
        new_store().set_roster("t", number)


# ---------- stats_excluded ----------


def test_excluded_table_insert_many_find_and_count():
    s = new_store()
    ids = s.insert_many([row(rally_seq=i, excluded_reason="足切り" if i < 3 else "その他") for i in (1, 2, 3)], "stats_excluded")
    assert len(ids) == 3 and s.count() == 0 and s.count(table="stats_excluded") == 3
    assert [r["rally_seq"] for r in s.find({"excluded_reason": "足切り"}, "stats_excluded")] == [1, 2]
    assert s.recent(2, "stats_excluded")[-1]["rally_seq"] == 3
    assert s.last_id("stats_excluded") == ids[-1]
    s.update(ids[0], {"excluded_reason": "訂正"}, "stats_excluded")
    assert s.get(ids[0], "stats_excluded")["excluded_reason"] == "訂正"
    s.delete(ids[1], "stats_excluded")
    assert s.count(table="stats_excluded") == 2


def test_excluded_reason_is_not_a_stats_column():
    s = new_store()
    with pytest.raises(StoreError):
        s.insert(row(excluded_reason="x"))
    with pytest.raises(StoreError):
        s.find({"excluded_reason": "x"})


def test_excluded_insert_many_is_atomic():
    s = new_store()
    with pytest.raises(StoreError):
        s.insert_many([row(rally_seq=1), row(rally_seq=2, set_no=9)], "stats_excluded")
    assert s.count(table="stats_excluded") == 0


def test_move_to_excluded_is_rolled_back_when_insert_fails(monkeypatch):
    s = new_store()
    rid = s.insert(row(toucher="none"))
    monkeypatch.setattr(s, "insert", lambda *a, **k: (_ for _ in ()).throw(StoreError("boom")))
    with pytest.raises(StoreError, match="boom"):
        s.move_to_excluded(rid, "x")
    assert s.get(rid) is not None and s.count(table="stats_excluded") == 0


def test_excluded_rows_are_not_in_v_stats():
    s = new_store()
    s.insert(row())
    s.insert(row(rally_seq=2), "stats_excluded")
    assert [r["rally_seq"] for r in s.query("SELECT rally_seq FROM v_stats")] == [1]


# ---------- v_stats（旧 Excel と同じ列名・列順） ----------

VIEW_HEAD = ["id", "match_id", "season", "team", "opponent", "date", "set", "score_us", "score_them", "action_type",
             "video_timestamp", "video_seconds", "rally_seq"]


def test_v_stats_column_contract():
    s = new_store()
    s.insert(row(excel_row=7))
    cols = list(s.query("SELECT * FROM v_stats")[0])
    assert cols[:len(VIEW_HEAD)] == VIEW_HEAD
    assert cols[-2:] == ["subject_no", "excel_row"]
    assert "set_no" not in cols
    assert len(cols) == len(set(cols))


@pytest.mark.parametrize("sec,text", [(0, "0:00:00"), (59, "0:00:59"), (3661, "1:01:01"), (S.MAX_VIDEO_SECONDS, "23:59:59")])
def test_v_stats_video_timestamp_format(sec, text):
    s = new_store()
    s.insert(row(video_seconds=sec))
    assert s.query("SELECT video_timestamp FROM v_stats")[0]["video_timestamp"] == text


def test_v_stats_joins_match_columns():
    s = new_store()
    s.insert(row())
    r = s.query("SELECT season, team, opponent, date, subject_no FROM v_stats")[0]
    assert r == {"season": "2026-27", "team": "team_a", "opponent": "team_b", "date": "2026-09-04", "subject_no": 20}
    s.update_match("M1", {"subject_no": 14})
    assert s.query("SELECT subject_no FROM v_stats")[0]["subject_no"] == 14      # 試合の訂正がビューに反映される


# ---------- 定義表の版の警告・同期 ----------


def _matrix_with_version(version):
    m = copy.deepcopy(FD.MATRIX)
    m["version"] = version
    return m


def test_version_only_difference_opens_with_warning(tmp_path):
    p = tmp_path / "stats.sqlite3"
    with SqliteStore(p) as s:
        s.add_match("M1", "s", "a", "b", "2026-09-04", 20)
        rid = s.insert(row())
    with pytest.warns(S.MatrixVersionWarning, match="9.9.9-test"):
        s2 = SqliteStore(p, matrix=_matrix_with_version("9.9.9-test"))
    try:
        assert len(s2.warnings) == 1 and "9.9.9-test" in s2.warnings[0]
        assert s2.get(rid) is not None                    # データは読める
    finally:
        s2.close()


def test_same_version_opens_without_warning(tmp_path):
    p = tmp_path / "stats.sqlite3"
    SqliteStore(p).close()
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with SqliteStore(p) as s:
            assert s.warnings == []


def test_sync_matrix_version_clears_warning_and_keeps_data(tmp_path):
    p = tmp_path / "stats.sqlite3"
    with SqliteStore(p) as s:
        s.add_match("M1", "s", "a", "b", "2026-09-04", 20)
        s.insert(row(toucher="subject"))
    m2 = _matrix_with_version("9.9.9-test")
    with pytest.warns(S.MatrixVersionWarning):
        s2 = SqliteStore(p, matrix=m2)
    s2.sync_matrix_version()
    assert s2.warnings == []
    s2.close()
    with warnings.catch_warnings():
        warnings.simplefilter("error")                    # 同期後は、警告なしで開ける
        with SqliteStore(p, matrix=m2) as s3:
            assert s3.count() == 1 and s3.find()[0]["toucher"] == "subject"
            assert s3.integrity_check()


def test_sync_matrix_version_does_not_hide_a_range_change(tmp_path):
    p = tmp_path / "stats.sqlite3"
    SqliteStore(p).close()
    m2 = copy.deepcopy(FD.MATRIX)
    next(f for f in m2["fields"] if f["kind"] == "enum")["values"].append("zzz_new_value")     # 値域の変更
    with pytest.raises(S.SchemaMismatch):
        SqliteStore(p, matrix=m2)


# ---------- backup の保持・命名 ----------


def test_backup_rotation_leaves_unrelated_files_alone(tmp_path):
    s = SqliteStore(tmp_path / "stats.sqlite3")
    bk = tmp_path / "bk"
    bk.mkdir()
    keepers = [bk / "stats_import_baseline.sqlite3", bk / "other_20260101_000000.sqlite3", bk / "notes.txt"]
    for k in keepers:
        k.write_bytes(b"x")
    for _ in range(5):
        s.backup(bk, keep=2)
        time.sleep(0.002)
    assert all(k.exists() for k in keepers)                              # 自動削除の対象は「stats_20…」の名前のみ
    assert len(list(bk.glob("stats_20*.sqlite3"))) == 2


def test_backup_file_name_and_independence(tmp_path):
    s = SqliteStore(tmp_path / "stats.sqlite3")
    s.add_match("M1", "s", "a", "b", "2026-09-04", 20)
    s.insert(row())
    dst = s.backup(tmp_path / "bk")
    assert dst.name.startswith("stats_20") and dst.suffix == ".sqlite3"
    s.insert(row(rally_seq=2))                                           # 複製の後の変更は、複製に入らない
    with SqliteStore(dst) as copy_:
        assert copy_.count() == 1


def test_backup_of_memory_store_uses_memory_stem(tmp_path):
    assert new_store().backup(tmp_path / "bk").name.startswith("memory_20")


def test_update_match_with_no_changes_still_checks_existence():
    s = new_store()
    s.update_match("M1", {})                                           # 存在する試合は、何も変えず成功
    assert s.get_match("M1")["opponent"] == "team_b"
    with pytest.raises(StoreError, match="M9"):
        s.update_match("M9", {})                                       # 存在しない試合は、変更が空でもエラー

