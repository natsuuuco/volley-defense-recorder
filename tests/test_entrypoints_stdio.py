"""すべての実行入口（`if __name__ == "__main__":`）が safe_stdio() を呼ぶこと。

標準出力が日本語を表現できない文字コード（英語環境の Windows のパイプなど）でも、UnicodeEncodeError で落ちないようにするため。
実行入口を追加したときに呼び忘れると、このテストが失敗する。
"""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import console

SRC = Path(console.__file__).resolve().parent
MAIN = re.compile(r'^if __name__ == "__main__":[ \t]*\r?$', re.M)


def entrypoints():
    return sorted(p for p in SRC.glob("*.py") if p != Path(console.__file__).resolve()
                  and MAIN.search(p.read_text(encoding="utf-8")))


def run_ascii(script, *args):
    """標準出力を ASCII に固定して実行する（英語環境の Windows 相当。どの OS でも再現できる）。"""
    env = {**os.environ, "PYTHONIOENCODING": "ascii"}
    return subprocess.run([sys.executable, str(SRC / script), *args], capture_output=True, text=True,
                          encoding="utf-8", env=env, timeout=30)


def test_entrypoints_are_found():
    names = {p.name for p in entrypoints()}
    assert {"check_data.py", "recorder.py", "schema.py"} <= names


@pytest.mark.parametrize("path", entrypoints(), ids=lambda p: p.name)
def test_entrypoint_calls_safe_stdio(path):
    lines = path.read_text(encoding="utf-8").splitlines()
    i = next(n for n, line in enumerate(lines) if line.rstrip() == 'if __name__ == "__main__":')
    assert any("safe_stdio()" in line for line in lines[i + 1:i + 4]), f"{path.name} の実行入口で safe_stdio() を呼んでいません"


def test_schema_command_prints_ddl_with_ascii_stdout():
    r = run_ascii("schema.py")
    assert r.returncode == 0 and "CREATE TABLE" in r.stdout


def test_analysis_views_command_missing_db_exits_2_with_ascii_stdout(tmp_path):
    r = run_ascii("analysis_views.py", "--db", str(tmp_path / "none.sqlite3"))
    assert r.returncode == 2 and "Traceback" not in r.stderr
