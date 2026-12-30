"""renumber_rally_seq（rally_seq の振り直し。DB 版）のテスト。合成データのみ。"""
import hashlib

import pytest

import renumber_rally_seq as RR
from store import SqliteStore


def row(set_no, us, them, seq, match="M1", sec=0, **kw):
    d = {"match_id": match, "set_no": set_no, "score_us": us, "score_them": them, "action_type": "cover",
         "video_seconds": sec, "rally_seq": seq}
    d.update(kw)
    return d


def make_store(rows, path=":memory:"):
    s = SqliteStore(path)
    s.add_match("M1", "2026-27", "team_a", "team_b", "2026-09-04", 20)
    s.add_match("M2", "2026-27", "team_a", "team_c", "2026-09-08", 20)
    for r in rows:
        s.insert(r)
    return s


def seqs(s, match="M1"):
    return [r["rally_seq"] for r in s.find({"match_id": match}, order_by="id")]


def test_plan_basic_same_rally_shares_number():
    rows = [dict(id=1, set_no=1, score_us=0, score_them=0, rally_seq=9),
            dict(id=2, set_no=1, score_us=0, score_them=0, rally_seq=9),
            dict(id=3, set_no=1, score_us=1, score_them=0, rally_seq=9),
            dict(id=4, set_no=2, score_us=0, score_them=0, rally_seq=9)]
    assert RR.plan_renumber(rows, 1) == [(1, 9, 1), (2, 9, 1), (3, 9, 2), (4, 9, 3)]


def test_plan_keeps_first_number_when_start_omitted():
    rows = [dict(id=1, set_no=1, score_us=0, score_them=0, rally_seq=5),
            dict(id=2, set_no=1, score_us=1, score_them=0, rally_seq=5)]
    assert RR.plan_renumber(rows) == [(1, 5, 5), (2, 5, 6)]


def test_plan_sorts_by_id():
    rows = [dict(id=2, set_no=1, score_us=1, score_them=0, rally_seq=1),
            dict(id=1, set_no=1, score_us=0, score_them=0, rally_seq=1)]
    assert RR.plan_renumber(rows, 1) == [(1, 1, 1), (2, 1, 2)]


def test_plan_aborts_when_same_score_reappears_apart():
    rows = [dict(id=1, set_no=1, score_us=0, score_them=0, rally_seq=1),
            dict(id=2, set_no=1, score_us=1, score_them=0, rally_seq=2),
            dict(id=3, set_no=1, score_us=0, score_them=0, rally_seq=3)]
    with pytest.raises(RR.RenumberError, match="離れて現れます"):
        RR.plan_renumber(rows, 1)


def test_plan_rejects_empty_and_bad_start():
    with pytest.raises(RR.RenumberError):
        RR.plan_renumber([], 1)
    with pytest.raises(RR.RenumberError, match="1 以上"):
        RR.plan_renumber([dict(id=1, set_no=1, score_us=0, score_them=0, rally_seq=1)], 0)


def test_dry_run_changes_nothing(tmp_path):
    s = make_store([row(1, 0, 0, 4), row(1, 1, 0, 4), row(1, 1, 1, 7)])
    r = RR.renumber(s, "M1", start=1)
    assert [c[2] for c in r["changes"]] == [1, 2, 3] and not r["applied"] and r["backup"] is None
    assert seqs(s) == [4, 4, 7]


def test_apply_updates_only_target_match_and_makes_backup(tmp_path):
    db = tmp_path / "stats.sqlite3"
    s = make_store([row(1, 0, 0, 4), row(1, 1, 0, 5), row(1, 1, 1, 7), row(1, 0, 0, 40, match="M2")], db)
    r = RR.renumber(s, "M1", start=1, apply=True, backup_dir=tmp_path / "backup")
    assert r["applied"] and seqs(s) == [1, 2, 3] and seqs(s, "M2") == [40]      # 他の試合は変えない
    assert r["backup"].exists()
    with SqliteStore(r["backup"]) as old:
        assert seqs(old) == [4, 5, 7]                                            # 複製は変更前
    s.close()


def test_apply_changes_only_rally_seq_column(tmp_path):
    s = make_store([row(1, 0, 0, 4, notes="x", toucher="none"), row(1, 1, 0, 4)])
    before = [{k: v for k, v in r.items() if k != "rally_seq"} for r in s.find({}, order_by="id")]
    RR.renumber(s, "M1", start=1, apply=True, backup_dir=tmp_path / "b")
    after = [{k: v for k, v in r.items() if k != "rally_seq"} for r in s.find({}, order_by="id")]
    assert before == after


def test_from_id_limits_range(tmp_path):
    s = make_store([row(1, 0, 0, 1), row(1, 1, 0, 2), row(1, 2, 0, 9), row(1, 3, 0, 9)])
    r = RR.renumber(s, "M1", from_id=3, apply=True, backup_dir=tmp_path / "b")        # 開始番号は id 3 の行の 9 を維持
    assert seqs(s) == [1, 2, 9, 10] and r["first_id"] == 3


def test_no_changes_makes_no_backup(tmp_path):
    s = make_store([row(1, 0, 0, 1), row(1, 1, 0, 2)])
    r = RR.renumber(s, "M1", start=1, apply=True, backup_dir=tmp_path / "b")
    assert r["changes"] == [] and not r["applied"] and not (tmp_path / "b").exists()


def test_abort_leaves_db_unchanged(tmp_path):
    s = make_store([row(1, 0, 0, 1), row(1, 1, 0, 2), row(1, 0, 0, 3)])
    with pytest.raises(RR.RenumberError):
        RR.renumber(s, "M1", start=1, apply=True, backup_dir=tmp_path / "b")
    assert seqs(s) == [1, 2, 3] and not (tmp_path / "b").exists()


def test_unknown_match_or_empty_range():
    s = make_store([row(1, 0, 0, 1)])
    with pytest.raises(RR.RenumberError, match="見つかりません"):
        RR.renumber(s, "NOPE")
    with pytest.raises(RR.RenumberError, match="見つかりません"):
        RR.renumber(s, "M1", from_id=99)


def test_apply_is_atomic_when_update_fails(tmp_path):
    s = make_store([row(1, 0, 0, 4), row(1, 1, 0, 5), row(1, 2, 0, 6)])
    orig = s.update
    calls = []

    def flaky(i, ch, table="stats"):
        calls.append(i)
        if len(calls) == 2:
            raise RuntimeError("boom")
        return orig(i, ch, table)

    s.update = flaky
    with pytest.raises(RuntimeError):
        RR.renumber(s, "M1", start=1, apply=True, backup_dir=tmp_path / "b")
    s.update = orig
    assert seqs(s) == [4, 5, 6]                                                  # 途中で失敗しても、全体が取り消される


def file_hash(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


def test_cli_dry_run_then_apply(tmp_path, capsys):
    db = tmp_path / "stats.sqlite3"
    make_store([row(1, 0, 0, 4), row(1, 1, 0, 5)], db).close()
    h = file_hash(db)
    assert RR.main(["--db", str(db), "--match", "M1", "--start", "1"]) == 0
    out = capsys.readouterr().out
    assert "ドライラン" in out and "rally_seq 4 → 1" in out and file_hash(db) == h
    assert RR.main(["--db", str(db), "--match", "M1", "--start", "1", "--apply"]) == 0
    out = capsys.readouterr().out
    assert "更新しました" in out and (tmp_path / "backup").is_dir()
    with SqliteStore(db) as s:
        assert seqs(s) == [1, 2]


def test_cli_errors(tmp_path, capsys):
    assert RR.main(["--db", str(tmp_path / "nope.sqlite3"), "--match", "M1"]) == 2
    assert not (tmp_path / "nope.sqlite3").exists()
    db = tmp_path / "stats.sqlite3"
    make_store([row(1, 0, 0, 1)], db).close()
    capsys.readouterr()
    assert RR.main(["--db", str(db), "--match", "NOPE"]) == 1
    assert "見つかりません" in capsys.readouterr().out
