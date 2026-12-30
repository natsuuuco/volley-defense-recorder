"""migrate_db.py（現在のスキーマへの移行）のテスト。旧スキーマの DB は、整数の型検査を外した DDL で作る。"""
import copy
import re
import sqlite3

import pytest

import fields as FD
import migrate_db as M
import schema as S
from store import SqliteStore, StoreError

TYPE_CHECK = re.compile(r" AND typeof\((set_no|score_us|score_them|video_seconds|rally_seq)\) = 'integer'")


def row(**kw):
    return {"match_id": "SAMPLE-1", "set_no": 1, "score_us": 0, "score_them": 0, "action_type": "cover",
            "video_seconds": 0, "rally_seq": 1, **kw}


def old_db(path, rows):
    conn = sqlite3.connect(path)
    for stmt in S.ddl():
        conn.execute(TYPE_CHECK.sub("", stmt))
    conn.executemany("INSERT INTO schema_meta VALUES (?, ?)",
                     [("schema_version", str(S.SCHEMA_VERSION)), ("matrix_version", str(FD.MATRIX["version"])),
                      ("ddl_digest", "old")])
    conn.execute("INSERT INTO matches VALUES ('SAMPLE-1', '2026-27', 'team_a', 'team_b', '2026-01-01', 1)")
    for r in rows:
        conn.execute(f"INSERT INTO stats ({', '.join(r)}) VALUES ({', '.join('?' * len(r))})", list(r.values()))
    conn.commit()
    return conn


def dump(path):
    conn = sqlite3.connect(path)
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


def test_dry_run_changes_nothing_and_apply_migrates(tmp_path):
    db = tmp_path / "a.sqlite3"
    conn = old_db(db, [row(), row(rally_seq=2), row(rally_seq=3)])
    conn.execute("DELETE FROM stats WHERE id = 3")           # 削除した id は再利用しない
    conn.commit()
    conn.close()
    with pytest.raises(S.SchemaMismatch):
        SqliteStore(db)
    before = dump(db)

    assert M.migrate(db)["status"] == "dry-run"
    assert dump(db) == before and not (tmp_path / "backup").exists()

    out = M.migrate(db, apply=True)
    assert out["status"] == "migrated" and out["tables"]["stats"]["rows"] == 2
    assert len(list((tmp_path / "backup").iterdir())) == 1
    with SqliteStore(db) as s:
        assert s.count() == 2 and s.insert(row(rally_seq=4)) == 4
        with pytest.raises(StoreError):
            s.insert(row(set_no=1.5))
    assert M.migrate(db, apply=True)["status"] == "up-to-date"


def test_violating_rows_stop_migration(tmp_path):
    db = tmp_path / "a.sqlite3"
    old_db(db, [row(), row(rally_seq=1.5)]).close()
    before = dump(db)
    for apply in (False, True):
        with pytest.raises(M.MigrationError, match="id: 2"):
            M.migrate(db, apply=apply)
    assert dump(db) == before and not (tmp_path / "backup").exists()


def test_unknown_object_stops_migration(tmp_path):
    db = tmp_path / "a.sqlite3"
    conn = old_db(db, [row()])
    conn.execute("CREATE VIEW my_view AS SELECT 1")
    conn.commit()
    conn.close()
    with pytest.raises(M.MigrationError, match="my_view"):
        M.migrate(db, apply=True)


def test_added_column_is_filled_with_null_and_removed_column_stops(tmp_path):
    db = tmp_path / "a.sqlite3"
    with SqliteStore(db) as s:
        s.add_match("SAMPLE-1", "2026-27", "team_a", "team_b", "2026-01-01", subject_no=1)
        s.insert(row())
    wider = copy.deepcopy(FD.MATRIX)
    wider["fields"].append({"name": "extra_note", "kind": "text", "rules": {}})
    assert M.migrate(db, apply=True, matrix=wider)["status"] == "migrated"
    with SqliteStore(db, matrix=wider) as s:
        assert s.get(1)["extra_note"] is None
    with pytest.raises(M.MigrationError, match="extra_note"):
        M.migrate(db, apply=True)


def test_main_exit_codes(tmp_path, capsys):
    assert M.main(["--db", str(tmp_path / "none.sqlite3")]) == 1
    db = tmp_path / "a.sqlite3"
    old_db(db, [row()]).close()
    assert M.main(["--db", str(db)]) == 0
    assert "ドライラン" in capsys.readouterr().out


def test_db_without_ddl_digest_is_migrated_with_data_intact(tmp_path):
    """schema_meta に ddl_digest が無い DB（旧方式の matrix_digest）も、データを保ったまま移行できる。"""
    db = tmp_path / "a.sqlite3"
    with SqliteStore(db) as s:
        s.add_match("SAMPLE-1", "2026-27", "team_a", "team_b", "2026-01-01", 1)
        s.insert(row())
        before = s.find()
    conn = sqlite3.connect(db)
    conn.execute("DELETE FROM schema_meta WHERE key = 'ddl_digest'")
    conn.execute("INSERT INTO schema_meta VALUES ('matrix_digest', 'x')")
    conn.commit()
    conn.close()
    assert M.migrate(db, apply=True)["status"] == "migrated"
    with SqliteStore(db) as s:
        assert s.find() == before
