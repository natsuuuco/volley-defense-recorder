"""check_data.py のコマンドラインの終了コードと出力: 開けない DB は、トレースバックではなく終了コード 2 とメッセージ1行。

0＝指摘なし（または WARN / INFO のみ） / 1＝ERROR あり / 2＝DB が無い・開けない。
"""
import copy
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

import check_data as CD
import fields as FD
import generate_sample_data as GS
from store import SqliteStore

SRC = Path(CD.__file__).resolve().parent


def mismatched_db(path):
    """enum の値が現在の定義と異なる DB（値域の変更 → SchemaMismatch になる）。"""
    m2 = copy.deepcopy(FD.MATRIX)
    f = next(f for f in m2["fields"] if f["kind"] == "enum")
    f["values"] = f["values"][:-1]
    SqliteStore(path, matrix=m2).close()
    return path


def old_digest_db(path):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.executemany("INSERT INTO schema_meta VALUES (?, ?)",
                     [("schema_version", "1"), ("matrix_version", "0"), ("matrix_digest", "x")])
    conn.commit()
    conn.close()
    return path


def unrelated_sqlite_db(path):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE t (a)")
    conn.commit()
    conn.close()
    return path


def not_a_database(path):
    Path(path).write_text("これは SQLite のファイルではありません\n" * 20, encoding="utf-8")
    return path


MAKERS = [mismatched_db, old_digest_db, unrelated_sqlite_db, not_a_database]


@pytest.mark.parametrize("make", MAKERS)
def test_unopenable_db_gives_exit_code_2_and_one_line(tmp_path, capsys, make):
    db = make(tmp_path / "x.sqlite3")
    before = db.read_bytes()
    assert CD.main(["--db", str(db)]) == 2
    out = capsys.readouterr().out
    assert len(out.strip().splitlines()) == 1 and out.startswith("DB を開けません: ")
    assert "Traceback" not in out
    assert db.read_bytes() == before                        # 開けない DB を変更しない


def test_message_tells_what_to_do(tmp_path, capsys):
    CD.main(["--db", str(mismatched_db(tmp_path / "a.sqlite3"))])
    assert "再構築" in capsys.readouterr().out
    CD.main(["--db", str(old_digest_db(tmp_path / "b.sqlite3"))])
    assert "migrate_db" in capsys.readouterr().out


def run_check_data(db, io_encoding):
    """実コマンドとして実行する。標準入出力の文字コードを固定し、OS のロケールに依存させない。"""
    env = {**os.environ, "PYTHONIOENCODING": io_encoding}
    return subprocess.run([sys.executable, str(SRC / "check_data.py"), "--db", str(db)],
                          capture_output=True, text=True, encoding="utf-8", env=env, timeout=30)


@pytest.mark.parametrize("make", MAKERS)
def test_real_command_exits_with_2_and_prints_no_traceback(tmp_path, make):
    db = make(tmp_path / "x.sqlite3")
    r = run_check_data(db, "utf-8")
    assert r.returncode == 2
    assert r.stderr == "" and "Traceback" not in r.stdout
    assert len(r.stdout.strip().splitlines()) == 1
    assert r.stdout.startswith("DB を開けません: ")


@pytest.mark.parametrize("make", MAKERS)
def test_real_command_survives_stdout_that_cannot_encode_japanese(tmp_path, make):
    """英語環境の Windows（cp1252）相当。標準出力が ASCII でも、落ちずに終了コード 2 とエスケープ表記の1行を返す。"""
    db = make(tmp_path / "x.sqlite3")
    r = run_check_data(db, "ascii")
    assert r.returncode == 2
    assert r.stderr == "" and "Traceback" not in r.stdout
    assert len(r.stdout.strip().splitlines()) == 1
    assert r.stdout.startswith("DB ") and "\\u" in r.stdout


def test_missing_db_is_exit_code_2_and_is_not_created(tmp_path, capsys):
    db = tmp_path / "none.sqlite3"
    assert CD.main(["--db", str(db)]) == 2
    assert "見つかりません" in capsys.readouterr().out and not db.exists()


def test_clean_db_is_exit_code_0(tmp_path):
    db = tmp_path / "sample.sqlite3"
    assert GS.main(["--db", str(db)]) == 0
    assert CD.main(["--db", str(db)]) == 0


def test_db_with_error_is_exit_code_1(tmp_path, capsys):
    db = tmp_path / "sample.sqlite3"
    GS.main(["--db", str(db)])
    with SqliteStore(db) as s:
        rid = s.find({"action_type": "cover"})[0]["id"]
        s.update(rid, {"cover_status": "none", "cover_ready": "ready", "toucher": "subject"})   # 自動算出（actual）と不一致
    capsys.readouterr()
    assert CD.main(["--db", str(db)]) == 1
    assert "[ERROR]" in capsys.readouterr().out
