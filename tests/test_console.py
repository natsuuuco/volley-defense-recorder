"""console.safe_stdio: 文字コードで表現できない文字を、例外ではなくエスケープで出力する。"""
import io
import os
import subprocess
import sys
from pathlib import Path

import console

SRC = Path(console.__file__).resolve().parent


def test_unencodable_text_is_escaped_not_raised(monkeypatch):
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="ascii", newline="\n"))
    console.safe_stdio()
    print("DB を開けません")
    sys.stdout.flush()
    assert raw.getvalue() == b"DB \\u3092\\u958b\\u3051\\u307e\\u305b\\u3093\n"


def test_streams_without_reconfigure_are_left_alone(monkeypatch):
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    console.safe_stdio()                                       # 例外にならない


def test_without_it_the_same_output_fails_and_with_it_succeeds():
    """標準出力が ASCII のとき: 呼ばなければ落ち、呼べば出力できる（どの OS でも再現できる）。"""
    env = {**os.environ, "PYTHONIOENCODING": "ascii", "PYTHONPATH": str(SRC)}

    def run(code):
        return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                              encoding="utf-8", env=env, timeout=30)

    assert run("print('日本語')").returncode != 0
    ok = run("import console; console.safe_stdio(); print('日本語')")
    assert ok.returncode == 0 and ok.stdout.strip() == "\\u65e5\\u672c\\u8a9e"
