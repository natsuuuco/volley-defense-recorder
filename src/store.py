"""SQLite の保存層。記録の書込み・読込みは、すべてこのクラスを通す（Excel や SQL を呼び出し側に書かない）。

  store = SqliteStore("data/stats.sqlite3")
  store.add_match("M1", "2026-27", "team_a", "team_b", "2026-09-04", subject_no=20)
  row_id = store.insert({"match_id": "M1", "set_no": 1, "score_us": 0, "score_them": 0,
                         "action_type": "cover", "video_seconds": 2577, "rally_seq": 1})
  store.update(row_id, {"toucher": "subject"})

役割は保存と取得のみ。項目の自動入力・必須判定などの業務ルールは fields.py と check_data に置く。
値域は DB の制約（schema.py）が検査し、違反は StoreError（ValueError）で返す。
列名は DB の名前（set_no、video_seconds）。旧 Excel の名前との対応は schema.RENAMED。

スレッド: HTTP サーバーの各リクエストから呼べる（接続は共有し、RLock で直列化する）。
トランザクション: 複数の変更を1つにまとめるときは `with store.transaction():`。途中で例外が出ると全体を取り消す。
"""
import re
import sqlite3
import threading
import warnings
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import schema as S

TABLES = ("stats", "stats_excluded")
MATCH_FIELDS = ("season", "team", "opponent", "date", "subject_no")
ROSTER_FIELDS = ("position", "family_name", "given_name", "note")


class StoreError(ValueError):
    """保存・取得に失敗した（制約違反、存在しない id、不明な列など）。画面にはメッセージをそのまま表示できる。"""


def _dict(row) -> Optional[Dict]:
    return None if row is None else dict(row)


class SqliteStore:
    def __init__(self, path=":memory:", matrix: Optional[dict] = None):
        self.path = str(path)
        self._matrix = matrix
        self.warnings: List[str] = []              # 開いたときの警告（定義表の版が DB の記録と異なる場合など）
        self._lock = threading.RLock()
        self._depth = 0
        in_memory = self.path == ":memory:"
        if not in_memory:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        is_new = in_memory or not Path(self.path).exists() or Path(self.path).stat().st_size == 0
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        try:
            self.conn.execute("PRAGMA foreign_keys = ON")
            self.conn.execute("PRAGMA busy_timeout = 5000")
            if is_new:
                self.conn.execute("BEGIN")
                S.create(self.conn, matrix)
            else:
                self.warnings = S.check(self.conn, matrix)   # 値域（DDL）が違う DB は開かない（SchemaMismatch）。版だけの差は警告
        except Exception:
            if self.conn.in_transaction:
                self.conn.rollback()
            self.conn.close()
            raise
        for w in self.warnings:
            warnings.warn(w, S.MatrixVersionWarning, stacklevel=2)
        base = ["id"] + [n for n, _ in S.stats_columns(matrix)] + ["excel_row"]
        self._cols = {"stats": base, "stats_excluded": base + ["excluded_reason"]}

    # ---------- 基盤 ----------

    def sync_matrix_version(self) -> None:
        """DB に記録された定義表の版を、現在の版に更新する（版の警告を解消する。データと制約は変わらない）。"""
        with self._lock:
            S.set_matrix_version(self.conn, self._matrix)
            self.warnings = []

    def close(self):
        with self._lock:
            self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    @contextmanager
    def transaction(self):
        """複数の操作を1つの単位にする。入れ子にしたときは、外側の単位に合流する。"""
        with self._lock:
            if self._depth:
                self._depth += 1
                try:
                    yield
                finally:
                    self._depth -= 1
                return
            self.conn.execute("BEGIN IMMEDIATE")
            self._depth = 1
            try:
                yield
            except BaseException:
                self.conn.rollback()
                raise
            else:
                self.conn.commit()
            finally:
                self._depth = 0

    def _x(self, sql: str, params=()):
        with self._lock:
            try:
                return self.conn.execute(sql, params)
            except sqlite3.IntegrityError as e:
                raise StoreError(f"保存できません（制約に違反しています）: {e}") from e

    def _table(self, table: str) -> str:
        if table not in TABLES:
            raise StoreError(f"不明なテーブルです: {table}（{' / '.join(TABLES)}）")
        return table

    def _check_cols(self, table: str, names, allow_id: bool = False):
        known = set(self._cols[table])
        bad = [n for n in names if n not in known or (n == "id" and not allow_id)]
        if bad:
            raise StoreError(f"不明な列、または指定できない列です: {', '.join(map(str, bad))}")

    # ---------- stats の読み書き ----------

    def insert(self, row: dict, table: str = "stats") -> int:
        """1行を追加して、採番された id を返す。"""
        self._table(table)
        if not row:
            raise StoreError("空の行は追加できません")
        self._check_cols(table, row)
        names = list(row)
        cur = self._x(f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",
                      [row[n] for n in names])
        return cur.lastrowid

    def insert_many(self, rows: List[dict], table: str = "stats") -> List[int]:
        """複数行を1つの単位で追加する。1行でも失敗すれば、全体を取り消す。"""
        with self.transaction():
            return [self.insert(r, table) for r in rows]

    def get(self, row_id: int, table: str = "stats") -> Optional[Dict]:
        self._table(table)
        with self._lock:
            return _dict(self.conn.execute(f"SELECT * FROM {table} WHERE id = ?", (row_id,)).fetchone())

    def update(self, row_id: int, changes: dict, table: str = "stats") -> None:
        """指定した列だけを更新する。id が無ければ StoreError。値が不正なら、行は変更されない。"""
        self._table(table)
        self._check_cols(table, changes)
        if not changes:
            if self.get(row_id, table) is None:
                raise StoreError(f"id={row_id} の行がありません")
            return
        names = list(changes)
        cur = self._x(f"UPDATE {table} SET {', '.join(n + ' = ?' for n in names)} WHERE id = ?",
                      [changes[n] for n in names] + [row_id])
        if cur.rowcount == 0:
            raise StoreError(f"id={row_id} の行がありません")

    def delete(self, row_id: int, table: str = "stats") -> None:
        self._table(table)
        cur = self._x(f"DELETE FROM {table} WHERE id = ?", (row_id,))
        if cur.rowcount == 0:
            raise StoreError(f"id={row_id} の行がありません")

    def find(self, where: Optional[dict] = None, table: str = "stats", order_by: str = "id",
             desc: bool = False, limit: Optional[int] = None) -> List[Dict]:
        """等値条件で検索する。値が None なら IS NULL、list / tuple なら IN。条件は AND で結合する。"""
        self._table(table)
        where = where or {}
        self._check_cols(table, list(where) + [order_by], allow_id=True)
        conds, params = [], []
        for k, v in where.items():
            if v is None:
                conds.append(f"{k} IS NULL")
            elif isinstance(v, (list, tuple)):
                if not v:
                    return []
                conds.append(f"{k} IN ({', '.join('?' * len(v))})")
                params += list(v)
            else:
                conds.append(f"{k} = ?")
                params.append(v)
        sql = f"SELECT * FROM {table}"
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        sql += f" ORDER BY {order_by} {'DESC' if desc else 'ASC'}"
        if limit is not None:
            sql += f" LIMIT {int(limit)}"
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def count(self, where: Optional[dict] = None, table: str = "stats") -> int:
        return len(self.find(where, table))

    def recent(self, n: int = 6, table: str = "stats") -> List[Dict]:
        """直近 n 行を、古い順に返す。"""
        return list(reversed(self.find(table=table, desc=True, limit=n)))

    def last_id(self, table: str = "stats") -> Optional[int]:
        self._table(table)
        with self._lock:
            return self.conn.execute(f"SELECT MAX(id) FROM {table}").fetchone()[0]

    def move_to_excluded(self, row_id: int, reason: str) -> int:
        """足切りで除外する行を、stats から stats_excluded へ移す（1つの単位）。退避先の id を返す。"""
        with self.transaction():
            row = self.get(row_id)
            if row is None:
                raise StoreError(f"id={row_id} の行がありません")
            row.pop("id")
            row["excluded_reason"] = reason
            new_id = self.insert(row, "stats_excluded")
            self.delete(row_id)
            return new_id

    # ---------- 試合・ロスター ----------

    def add_match(self, match_id: str, season: str, team: str, opponent: str, date: str, subject_no: int) -> None:
        self._x("INSERT INTO matches (match_id, season, team, opponent, date, subject_no) VALUES (?, ?, ?, ?, ?, ?)",
                (match_id, season, team, opponent, date, subject_no))

    def get_match(self, match_id: str) -> Optional[Dict]:
        with self._lock:
            return _dict(self.conn.execute("SELECT * FROM matches WHERE match_id = ?", (match_id,)).fetchone())

    def list_matches(self) -> List[Dict]:
        with self._lock:
            return [dict(r) for r in self.conn.execute("SELECT * FROM matches ORDER BY date, match_id").fetchall()]

    def update_match(self, match_id: str, changes: dict) -> None:
        bad = [k for k in changes if k not in MATCH_FIELDS]
        if bad:
            raise StoreError(f"変更できない列です: {', '.join(bad)}")
        if not changes:                               # 変更なしでも、試合の存在は確認する（update と同じ契約）
            if self.get_match(match_id) is None:
                raise StoreError(f"試合 {match_id} がありません")
            return
        cur = self._x(f"UPDATE matches SET {', '.join(k + ' = ?' for k in changes)} WHERE match_id = ?",
                      list(changes.values()) + [match_id])
        if cur.rowcount == 0:
            raise StoreError(f"試合 {match_id} がありません")

    def set_roster(self, team: str, number: int, **info) -> None:
        """ロスターに1人を登録する（同じ team と number があれば置き換える）。"""
        bad = [k for k in info if k not in ROSTER_FIELDS]
        if bad:
            raise StoreError(f"不明な列です: {', '.join(bad)}")
        vals = [info.get(k) for k in ROSTER_FIELDS]
        self._x("INSERT OR REPLACE INTO roster (team, number, position, family_name, given_name, note) "
                "VALUES (?, ?, ?, ?, ?, ?)", [team, number] + vals)

    def get_roster(self, team: Optional[str] = None) -> List[Dict]:
        sql, params = "SELECT * FROM roster", []
        if team is not None:
            sql, params = sql + " WHERE team = ?", [team]
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql + " ORDER BY team, number", params).fetchall()]

    def subject(self, match_id: str) -> Optional[Dict]:
        """試合の対象選手（背番号と、ロスターに登録があれば氏名・ポジション）。試合が無ければ None。"""
        with self._lock:
            r = self.conn.execute(
                "SELECT m.subject_no, r.position, r.family_name, r.given_name FROM matches m "
                "LEFT JOIN roster r ON r.team = m.team AND r.number = m.subject_no WHERE m.match_id = ?",
                (match_id,)).fetchone()
        return _dict(r)

    # ---------- 分析用の読み取り ----------

    def query(self, sql: str, params=()) -> List[Dict]:
        """読み取り専用の SELECT（v_stats など）を実行する。SELECT / WITH 以外と、複数文は拒否する。"""
        s = sql.strip().rstrip(";").strip()
        if not re.match(r"(?is)^(select|with)\b", s) or ";" in s:
            raise StoreError("query は単一の SELECT 文のみ実行できます")
        with self._lock:
            return [dict(r) for r in self.conn.execute(s, params).fetchall()]

    def load_analysis_views(self) -> None:
        """分析用の一時ビュー（sql/analysis_views.sql）をこの接続に作る。DB ファイルは変更しない。"""
        import analysis_views as AV
        with self._lock:
            try:
                AV.load(self.conn)
            except (AV.AnalysisViewError, sqlite3.Error) as e:
                raise StoreError(f"分析用ビューを読み込めません: {e}") from e

    # ---------- バックアップ・検査 ----------

    def backup(self, dest_dir, keep: int = 10) -> Path:
        """DB の複製を dest_dir に作る（SQLite のバックアップ機能。書込み中でも一貫した複製になる）。古いものは keep 件を残して削除。"""
        if keep < 1:
            raise StoreError("keep は 1 以上を指定してください")
        with self._lock:
            if self._depth:
                raise StoreError("トランザクション中はバックアップできません")
            dest_dir = Path(dest_dir)
            dest_dir.mkdir(parents=True, exist_ok=True)
            stem = Path(self.path).stem if self.path != ":memory:" else "memory"
            dst = dest_dir / f"{stem}_{datetime.now():%Y%m%d_%H%M%S_%f}.sqlite3"
            out = sqlite3.connect(str(dst))
            try:
                self.conn.backup(out)
            finally:
                out.close()
            for p in sorted(dest_dir.glob(f"{stem}_20*.sqlite3"))[:-keep]:
                try:
                    p.unlink()
                except OSError:
                    pass
            return dst

    def integrity_check(self) -> bool:
        with self._lock:
            return [r[0] for r in self.conn.execute("PRAGMA integrity_check").fetchall()] == ["ok"]
