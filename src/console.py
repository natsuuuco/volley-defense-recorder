"""コマンドライン実行時の標準入出力の設定。

Windows で出力がパイプやリダイレクトのとき、文字コードは OS のロケール（英語環境では cp1252）になり、
日本語のメッセージを標準出力に書くと UnicodeEncodeError で落ちる。標準エラー出力は、Python が変換できない文字を
エスケープして書くため落ちない。そこで標準出力も同じ扱い（エスケープ）にして、メッセージが出せずに終了コードが
変わる事態を防ぐ。コンソールが日本語を表示できる環境（cp932・UTF-8 など）では、表示は変わらない。

コマンドとして実行するとき（`if __name__ == "__main__":`）にだけ呼ぶ。import しただけでは何も変更しない。
"""
import sys


def safe_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)      # pytest の捕捉用ストリームなどには無い
        if reconfigure is not None:
            reconfigure(errors="backslashreplace")
