"""DB を、現在のコードのスキーマ（制約・列）に移行する。データは変えない。

  python src/migrate_db.py                     … ドライラン（既定。メモリ上の複製で移行を試す。DB は変更しない）
  python src/migrate_db.py --apply             … 実行（移行前に backup/ へ複製する）
  python src/migrate_db.py --db 別.sqlite3      … 対象を指定（複数指定可。既定は data/stats.sqlite3）

使う場面: schema.py の制約の変更や、定義表への項目の追加で、DB が開けなくなった（SchemaMismatch）とき。

安全策:
  - 1つのトランザクション内で、表を作り直して全行を戻し、全セル（値と型）・外部キー・整合性を検査する。
    どれか1つでも失敗すれば取り消す。採番（削除した id を再利用しない）も引き継ぐ。
  - 次の場合は移行しない: 新しい制約に違反する行がある、列・表が失われる、追加する列が NOT NULL、
    このツールが作っていない索引・ビュー等がある。
  - 値の変換（enum の名称変更など）は行わない。
  - 出力は件数と id のみ（記録の値は出さない）。
"""
import argparse
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

import schema as S

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "stats.sqlite3"
DATA_TABLES = ("matches", "roster", "stats", "stats_excluded")       # 戻す順（外部キーの参照先が先）
ORDER = {"matches": "match_id", "roster": "team, number", "stats": "id", "stats_excluded": "id"}


class MigrationError(Exception):
    """移行できない。DB は変更されていない。"""


def _objects(conn) -> dict:
    """sqlite_master の {名前: (種類, SQL)}。SQLite が自動で作るものは除く。"""
    return {name: (kind, sql) for kind, name, sql in conn.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}


def _target(matrix):
    """現在のコードが作る DB（メモリ上）の、オブジェクトと列。"""
    ref = sqlite3.connect(":memory:")
    try:
        S.create(ref, matrix)
        cols = {t: {r[1]: bool(r[3]) for r in ref.execute(f"PRAGMA table_info({t})")} for t in DATA_TABLES}
        meta = dict(ref.execute("SELECT key, value FROM schema_meta"))
        return _objects(ref), cols, meta
    finally:
        ref.close()


def _read(conn, table):
    cur = conn.execute(f"SELECT * FROM {table} ORDER BY {ORDER[table]}")
    names = [d[0] for d in cur.description]
    return names, [tuple(r) for r in cur.fetchall()]


def _check_source(conn, matrix) -> bool:
    """移行の前提を検査する。True: 移行が必要。False: 現在のスキーマと同じ。"""
    objects, cols, meta = _target(matrix)
    have = _objects(conn)
    try:
        have_meta = dict(conn.execute("SELECT key, value FROM schema_meta"))
    except sqlite3.Error:
        raise MigrationError("schema_meta がありません（このツールの DB ではありません）")
    if have_meta.get("schema_version") != meta["schema_version"]:
        raise MigrationError(f"スキーマの版が違います（DB: {have_meta.get('schema_version')}、現在: {meta['schema_version']}）")
    if have == objects and have_meta.get("ddl_digest") == meta["ddl_digest"]:
        return False
    extra = sorted(set(have) - set(objects))
    if extra:
        raise MigrationError("現在のスキーマに無いものがあります（移行すると失われます）: " + ", ".join(extra))
    for t in DATA_TABLES:
        if t not in have:
            raise MigrationError(f"表がありません: {t}")
        old = [r[1] for r in conn.execute(f"PRAGMA table_info({t})")]
        lost = [c for c in old if c not in cols[t]]
        if lost:
            raise MigrationError(f"{t}: 現在のスキーマに無い列があります（移行すると失われます）: {', '.join(lost)}")
        required = [c for c, not_null in cols[t].items() if not_null and c not in old]
        if required:
            raise MigrationError(f"{t}: 追加する列が NOT NULL です: {', '.join(required)}")
    return True


def _rebuild(conn, matrix) -> dict:
    """conn（自動コミット）の表を作り直す。戻り値は表ごとの件数。失敗すれば取り消して MigrationError。"""
    conn.execute("PRAGMA foreign_keys = OFF")          # トランザクションの外でのみ変更できる
    conn.execute("BEGIN IMMEDIATE")
    try:
        before = {t: _read(conn, t) for t in DATA_TABLES}
        sequence = conn.execute("SELECT name, seq FROM sqlite_sequence").fetchall()
        have = _objects(conn)
        for kind in ("view", "table"):                  # 索引は表と一緒に消える
            for name, (k, _) in have.items():
                if k == kind:
                    conn.execute(f"DROP {kind.upper()} {name}")
        S.create(conn, matrix, commit=False)

        bad = []
        for t in DATA_TABLES:
            names, rows = before[t]
            sql = f"INSERT INTO {t} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})"
            failed = []
            for row in rows:
                try:
                    conn.execute(sql, row)
                except sqlite3.IntegrityError:
                    failed.append(row[0])
            if failed:
                label = " / id: " + ", ".join(map(str, failed[:10])) if "id" == names[0] else ""
                bad.append(f"{t} {len(failed)}行{label}")
        if bad:
            raise MigrationError("新しい制約に違反する行があります（先に値を直してください）: " + "、".join(bad))

        conn.execute("DELETE FROM sqlite_sequence")
        conn.executemany("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", [tuple(r) for r in sequence])

        report = {}
        for t in DATA_TABLES:
            names, rows = before[t]
            cur = conn.execute(f"SELECT {', '.join(names)} FROM {t} ORDER BY {ORDER[t]}")
            after = [tuple(r) for r in cur.fetchall()]
            typed = lambda rs: [[(type(v), v) for v in r] for r in rs]      # 1 と 1.0、'1' を区別する
            if typed(rows) != typed(after):
                raise MigrationError(f"{t}: 移行前後でデータが一致しません")
            report[t] = {"rows": len(rows), "cells": len(rows) * len(names)}
        if conn.execute("PRAGMA foreign_key_check").fetchall():
            raise MigrationError("外部キーの違反があります（参照先の試合が無い行）")
        if [r[0] for r in conn.execute("PRAGMA integrity_check")] != ["ok"]:
            raise MigrationError("整合性検査に失敗しました")
        conn.commit()
        return report
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise


def _backup_copy(path: Path) -> Path:
    dest_dir = path.parent if path.parent.name == "backup" else path.parent / "backup"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dst = dest_dir / f"{path.stem}_premigrate_{datetime.now():%Y%m%d_%H%M%S_%f}.sqlite3"
    src = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    out = sqlite3.connect(str(dst))
    try:
        src.backup(out)
    finally:
        out.close()
        src.close()
    return dst


def migrate(path, apply: bool = False, matrix: Optional[dict] = None) -> dict:
    """1つの DB を移行する。status: 'dry-run' / 'migrated' / 'up-to-date'。移行できなければ MigrationError。"""
    path = Path(path)
    if not path.exists():
        raise MigrationError(f"ファイルがありません: {path}")
    try:
        source = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            if not _check_source(source, matrix):
                return {"status": "up-to-date"}
            trial = sqlite3.connect(":memory:", isolation_level=None)
            try:
                source.backup(trial)
                report = _rebuild(trial, matrix)             # 実行前に、複製で必ず試す
            finally:
                trial.close()
        finally:
            source.close()
        if not apply:
            return {"status": "dry-run", "tables": report}
        backup = _backup_copy(path)
        conn = sqlite3.connect(str(path), isolation_level=None)
        try:
            report = _rebuild(conn, matrix)
        finally:
            conn.close()
        return {"status": "migrated", "tables": report, "backup": str(backup)}
    except sqlite3.Error as e:
        raise MigrationError(f"SQLite のエラーです: {e}") from e


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", action="append", help="対象の DB（複数指定可）。省略時は data/stats.sqlite3")
    ap.add_argument("--apply", action="store_true", help="実行する（省略時はドライラン）")
    args = ap.parse_args(argv)
    failed = 0
    for p in args.db or [DEFAULT_DB]:
        try:
            r = migrate(p, apply=args.apply)
        except MigrationError as e:
            failed += 1
            print(f"[中止] {p}: {e}")
            continue
        if r["status"] == "up-to-date":
            print(f"[変更なし] {p}: 現在のスキーマと同じです")
            continue
        print(f"[完了] {p}\n  複製: {r['backup']}" if r["status"] == "migrated"
              else f"[ドライラン] {p}: 移行できます（--apply で実行）")
        for t, c in r["tables"].items():
            print(f"  {t}: {c['rows']}行、{c['cells']}セル、一致")
    return 1 if failed else 0


if __name__ == "__main__":
    from console import safe_stdio
    safe_stdio()
    sys.exit(main())
