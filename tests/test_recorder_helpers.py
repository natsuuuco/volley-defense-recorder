"""recorder の補助部分の単体テスト: 値の検査（to_int）、位置ログの退避、起動時の引数、定数の整合。

recorder.py は import しても、サーバー起動・DB の読み書きは行わない（__main__ のときのみ）。
時刻・得点・座標の検査は record_ops のテスト（test_record_ops.py）、HTTP の各処理は test_recorder_http.py。
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

import fields as FD
import record_ops as RO
import recorder as R
import schema as S

SRC = Path(R.__file__).resolve().parent


# ---------- to_int ----------


@pytest.mark.parametrize("v,expected", [("5", 5), (" 5 ", 5), (7, 7), ("0", 0)])
def test_to_int_ok(v, expected):
    assert RO.to_int(v, "n") == expected


@pytest.mark.parametrize("v", ["", "abc", "5.0", None])
def test_to_int_not_integer(v):
    with pytest.raises(ValueError, match="整数"):
        RO.to_int(v, "n")


def test_to_int_range_is_inclusive():
    assert RO.to_int("0", "n", 0, 99) == 0
    assert RO.to_int("99", "n", 0, 99) == 99
    with pytest.raises(ValueError, match="範囲外"):
        RO.to_int("-1", "n", 0, 99)
    with pytest.raises(ValueError, match="範囲外"):
        RO.to_int("100", "n", 0, 99)


# ---------- 定数の整合 ----------


def test_pos_kinds_follow_schema_and_matrix():
    assert R.POS_KINDS == tuple(g.key for g in S.POSITION_GROUPS)
    assert set(R.POS_KINDS) == set(FD.MATRIX["positions"])


def test_default_db_path_is_data_stats_sqlite3():
    assert R.DB_PATH == R.ROOT / "data" / "stats.sqlite3"


def test_import_does_not_open_a_database():
    assert R.STORE is None
    with pytest.raises(ValueError, match="DB が開かれていません"):
        R.db()


# ---------- current_id / get_row ----------


@pytest.mark.parametrize("d", [{}, {"current_id": None}, {"current_id": ""}, {"current_id": 0}, {"current_id": "0"}])
def test_current_id_missing(d):
    with pytest.raises(ValueError, match="編集中レコードがありません"):
        R.current_id(d)


def test_current_id_ok():
    assert R.current_id({"current_id": "12"}) == 12
    with pytest.raises(ValueError, match="整数"):
        R.current_id({"current_id": "abc"})


# ---------- 位置ログの退避 ----------


def test_init_log_moves_old_format_log_aside(tmp_path, monkeypatch):
    log = tmp_path / "position_log.csv"
    log.write_text("logged_at,operation,excel_row,match_id\n1,confirm,2,M1\n", encoding="utf-8-sig")
    monkeypatch.setattr(R, "LOG_CSV", log)
    R.init_log()
    assert not log.exists()
    moved = list(tmp_path.glob("position_log_old_*.csv"))
    assert len(moved) == 1 and "excel_row" in moved[0].read_text(encoding="utf-8-sig")


def test_init_log_keeps_current_format_log(tmp_path, monkeypatch):
    log = tmp_path / "position_log.csv"
    log.write_text(",".join(RO.LOG_COLS) + "\n", encoding="utf-8-sig")
    monkeypatch.setattr(R, "LOG_CSV", log)
    R.init_log()
    assert log.exists() and not list(tmp_path.glob("position_log_old_*.csv"))


def test_log_columns_use_row_id_not_excel_row():
    assert "row_id" in RO.LOG_COLS and "excel_row" not in RO.LOG_COLS


# ---------- 起動時の引数 ----------


def run_cli(*args):
    """標準入出力の文字コードを UTF-8 に固定する（OS のロケールに依存させない。Windows の標準エラーは、表現できない文字をエスケープする）。"""
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    return subprocess.run([sys.executable, str(SRC / "recorder.py"), *args],
                          capture_output=True, text=True, encoding="utf-8", env=env, timeout=30)


def test_cli_rejects_removed_excel_option():
    r = run_cli("--excel", "x.xlsx")
    assert r.returncode != 0
    assert "--excel は廃止" in r.stderr and "--db" in r.stderr


def test_cli_reports_missing_option_value():
    r = run_cli("--db")
    assert r.returncode != 0 and "--db の値がありません" in r.stderr


def test_cli_refuses_db_built_from_another_definition(tmp_path):
    import sqlite3
    db = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.executemany("INSERT INTO schema_meta VALUES (?, ?)", [("schema_version", "0"), ("matrix_version", "0"), ("matrix_digest", "x")])
    conn.commit()
    conn.close()
    r = run_cli("--db", str(db), "--no-browser", "--port", "0")
    assert r.returncode != 0 and "起動できません" in r.stderr


# ---------- ポートの二重使用 ----------


def test_second_server_cannot_bind_the_same_port():
    first = R.Server(("127.0.0.1", 0), R.Handler)
    try:
        with pytest.raises(OSError):
            R.Server(("127.0.0.1", first.server_address[1]), R.Handler)
    finally:
        first.server_close()


def test_server_does_not_reuse_address_on_windows():
    assert R.Server.allow_reuse_address == (__import__("os").name != "nt")


# ---------- 公開版に残してはいけない識別情報（画面・サーバー・新規モジュール） ----------


@pytest.mark.parametrize("name", ["recorder.py", "recorder.html", "record_ops.py", "match_ops.py"])
def test_no_identifying_strings_in_tool_sources(name):
    text = (SRC / name).read_text(encoding="utf-8")
    for s in ("Win+Shift+S",):
        assert s not in text, f"{name} に {s} が残っています"
