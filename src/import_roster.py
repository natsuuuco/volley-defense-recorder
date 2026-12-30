"""CSV からロスターを登録する（既定はドライラン）。

  python src/import_roster.py --csv data/roster.csv                … 登録内容を表示するだけ（DB は変更しない）
  python src/import_roster.py --csv data/roster.csv --apply        … DB を複製（backup/）したうえで登録
  python src/import_roster.py --csv data/roster.csv --db 別.sqlite3 … 対象の DB を指定（既定は data/stats.sqlite3）

CSV: 1行目は列名。team と number は必須。position、family_name、given_name、note は任意。
文字コードは UTF-8（BOM 可）または CP932（日本語版 Excel の既定の CSV）。

  team,number,position,family_name,given_name,note
  example_team,20,L,Sample,Taro,

同じ team と number が登録済みの場合は、CSV にある列だけを置き換える（空欄は未入力になる）。
CSV に無い行は削除しない。1行でも誤りがあれば、何も登録しない。
"""
import argparse
import csv
import io
import sqlite3
import sys
from pathlib import Path

import schema as S
from store import SqliteStore, StoreError

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "stats.sqlite3"
KEYS = ("team", "number")
OPTIONAL = ("position", "family_name", "given_name", "note")


class CsvError(Exception):
    """CSV の誤り。DB は変更されていない。"""


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp932"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    raise CsvError("文字コードを読めません（UTF-8 または CP932 で保存してください）")


def read_csv(path):
    """(CSV にある任意列, 行の一覧) を返す。行は (行番号, {列: 値})。空欄は None。"""
    reader = csv.reader(io.StringIO(_decode(Path(path).read_bytes()), newline=""))
    header = [h.strip() for h in next(reader, [])]
    unknown = [h for h in header if h not in KEYS + OPTIONAL]
    if unknown or len(set(header)) != len(header) or not set(KEYS) <= set(header):
        raise CsvError("1行目の列名が不正です。必須: team, number / 任意: " + ", ".join(OPTIONAL))
    rows, errors, seen = [], [], {}
    check = SqliteStore(":memory:")                  # 値域は DB の制約で検査する
    try:
        for cells in reader:
            line = reader.line_num
            if not any(c.strip() for c in cells):
                continue
            if len(cells) != len(header):
                errors.append(f"{line}行目: 列の数が1行目と違います")
                continue
            r = {h: (c.strip() or None) for h, c in zip(header, cells)}
            if not r["team"] or not (r["number"] or "").isdecimal():
                errors.append(f"{line}行目: team は必須、number は整数で指定してください")
                continue
            r["number"] = int(r["number"])
            key = (r["team"], r["number"])
            if key in seen:
                errors.append(f"{line}行目: {seen[key]}行目と team・number が重複しています")
                continue
            seen[key] = line
            try:
                check.set_roster(r["team"], r["number"], **{k: r[k] for k in OPTIONAL if k in r})
            except StoreError as e:
                errors.append(f"{line}行目: {e}")
                continue
            rows.append((line, r))
    finally:
        check.close()
    if errors:
        raise CsvError("\n".join(errors))
    if not rows:
        raise CsvError("登録する行がありません")
    return [c for c in OPTIONAL if c in header], rows


def plan(store, columns, rows):
    """登録の内容を分類する。戻り値: [(状態, team, number, 変わる列, 登録する値)]。"""
    current = {(r["team"], r["number"]): r for r in store.get_roster()}
    out = []
    for _, r in rows:
        key = (r["team"], r["number"])
        old = current.get(key)
        values = {k: (old[k] if old else None) for k in OPTIONAL}
        values.update({k: r[k] for k in columns})
        changed = [k for k in columns if old and old[k] != values[k]]
        status = "追加" if old is None else ("変更" if changed else "変更なし")
        out.append((status, *key, changed, values))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="CSV からロスターを登録する（既定はドライラン）")
    ap.add_argument("--csv", required=True, help="ロスターの CSV")
    ap.add_argument("--db", default=str(DEFAULT_DB), help="対象の DB（既定: data/stats.sqlite3）")
    ap.add_argument("--apply", action="store_true", help="実行する（省略時はドライラン）")
    args = ap.parse_args(argv)
    try:
        columns, rows = read_csv(args.csv)
    except (CsvError, OSError, csv.Error) as e:
        print(f"CSV を読めません:\n{e}")
        return 1
    db = Path(args.db)
    if not db.is_file() or db.stat().st_size == 0:
        print(f"DB がありません: {db}（先に recorder.py を起動して作成してください）")
        return 2
    try:
        store = SqliteStore(db)
    except (S.SchemaMismatch, StoreError, sqlite3.DatabaseError) as e:
        print(f"DB を開けません: {e}")
        return 2
    with store:
        result = plan(store, columns, rows)
        for status, team, number, changed, _ in result:
            if status != "変更なし":
                print(f"[{status}] {team} #{number}" + (f"（{', '.join(changed)}）" if changed else ""))
        count = {s: sum(r[0] == s for r in result) for s in ("追加", "変更", "変更なし")}
        print("、".join(f"{k} {v}件" for k, v in count.items()))
        known = {t for r in store.query("SELECT team, opponent FROM matches") for t in (r["team"], r["opponent"])}
        others = sorted({r[1] for r in result} - known)
        if known and others:
            print("注意: 登録済みの試合に無いチーム名です（表記を確認してください）: " + ", ".join(others))
        targets = [r for r in result if r[0] != "変更なし"]
        if not targets:
            return 0
        if not args.apply:
            print("ドライランです。登録するには --apply を付けて実行してください。")
            return 0
        backup = store.backup(db.parent / "backup")
        with store.transaction():
            for _, team, number, _, values in targets:
                store.set_roster(team, number, **values)
        print(f"登録しました。複製: {backup}")
    return 0


if __name__ == "__main__":
    from console import safe_stdio
    safe_stdio()
    sys.exit(main())
