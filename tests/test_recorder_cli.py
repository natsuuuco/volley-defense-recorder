"""recorder.py の引数処理のテスト（サーバーは起動しない）。"""
import os
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

import recorder  # noqa: E402


def run(*args):
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    return subprocess.run([sys.executable, str(SRC / "recorder.py"), *args], capture_output=True,
                          text=True, encoding="utf-8", env=env, timeout=30)


def test_help_prints_usage_and_exits_without_serving():
    for flag in ("--help", "-h"):
        r = run(flag)
        assert r.returncode == 0
        assert "使い方" in r.stdout and "--db" in r.stdout and "--port" in r.stdout
        assert "ブラウザ:" not in r.stdout          # 起動表示が出ない＝サーバーを起動していない


def test_unknown_argument_is_rejected():
    r = run("--prot", "9000")
    assert r.returncode != 0
    assert "不明な引数" in r.stderr and "--prot" in r.stderr


def test_unknown_args_helper():
    assert recorder.unknown_args([]) == []
    assert recorder.unknown_args(["--db", "x.sqlite3", "--port", "9000", "--no-browser"]) == []
    assert recorder.unknown_args(["--db", "x", "--foo", "bar"]) == ["--foo", "bar"]
