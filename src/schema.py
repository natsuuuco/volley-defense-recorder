"""SQLite スキーマの生成。項目定義表（config/field_matrix.json）から DDL を作る。

  python src/schema.py            … 生成される DDL を表示する（確認用。DB は作らない）

構成:
  matches        試合マスタ（season / team / opponent / date / 対象選手の背番号）
  roster         ロスター（チーム・背番号・ポジション・氏名）
  stats          記録（1行＝1つの分析対象行動）。match_id で matches を参照
  stats_excluded 足切りで stats から除外した行の退避先（stats と同じ列＋除外理由）
  schema_meta    スキーマの版と、DDL の元にした定義表の版・ダイジェスト
  v_stats        分析用ビュー。旧 Excel の stats シートと同じ列名・列順（set、video_timestamp を含む）

制約は「値域」のみ（enum の値、整数の範囲、Zone / Sub / area / ext、座標の範囲、NOT NULL）。
action_type ごとの必須・固定・対象外の規則（R / N / F / -）は暫定のため DB 制約にせず、
fields.py と check_data で検査する。空欄（NULL）は「未確認」を表し、none（該当なし）とは区別する。
DB が現在のコードで開けるかは、生成される DDL（制約）のハッシュで判定する（ddl_digest）。値域が変わって
DDL が変わった場合のみ SchemaMismatch になり、DB の再構築（src/migrate_db.py）が必要。hint・label・note・rules・conditional_rules・
display_order などの文言・構造の変更は DDL に出ないため DB は開ける。定義表の版（matrix_version）が DB と
異なる場合は、エラーではなく警告（MatrixVersionWarning）にする。
"""
import hashlib
from typing import List, NamedTuple, Optional, Tuple

import fields as FD

SCHEMA_VERSION = 1

XY_LIMIT = (-1.5, 2.5)                      # 座標（1.0=9m）の許容範囲。recorder.XY_LIMIT と同じ値
ZONES = tuple(range(1, 7))
SUBS = tuple(range(1, 10))
AREAS = ("court", "outside_left", "outside_right", "outside_front", "outside_back", "outside_corner", "none")
EXT_LEVELS = ("none", "level1", "level2", "level3")
SET_RANGE = (1, 5)
SCORE_RANGE = (0, 99)
JERSEY_RANGE = (0, 99)                      # 背番号
MAX_VIDEO_SECONDS = 24 * 3600 - 1

MATCH_COLUMNS = ("season", "team", "opponent", "date")      # stats には持たず、matches から参照する列
RENAMED = {"set": "set_no", "video_timestamp": "video_seconds"}   # 旧 Excel の列名 → DB の列名（v_stats で元の名前に戻す）


class PositionGroup(NamedTuple):
    key: str            # field_matrix.json の positions のキー
    prefix: str         # 列名の接頭辞
    has_area: bool      # area / ext の列を持つか


# 位置の種類。4つ目を足すときは、ここに1行足す（定義表の positions にも同じキーが要る）。
POSITION_GROUPS = (
    PositionGroup("start", "start_pos", False),
    PositionGroup("touch", "touch_pos", True),
    PositionGroup("land", "ball_land", True),
)


def position_column_names(g: PositionGroup) -> List[str]:
    cols = [g.prefix + "_zone", g.prefix + "_sub"]
    if g.has_area:
        cols += [g.prefix + "_area", g.prefix + "_ext"]
    return cols + [g.prefix + "_x", g.prefix + "_y"]


def _q(s: str) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def _in(values) -> str:
    return ", ".join(_q(v) for v in values)


def _int_check(c: str, lo: int, hi: int, allow_none: bool) -> str:
    cond = f"(typeof({c}) = 'integer' AND {c} BETWEEN {lo} AND {hi})"
    if allow_none:
        cond = f"({c} = 'none' OR {cond})"
    return f"CHECK ({c} IS NULL OR {cond})"


def field_column(f: dict) -> Tuple[str, str]:
    """定義表の1項目 → (列名, 列定義)。"""
    c, kind = f["name"], f["kind"]
    has_n = any(r == "N" for r in f["rules"].values())     # N 規則（none 固定）の項目は 'none' を保存する
    if kind == "text":
        return c, "TEXT"
    if kind == "int":
        return c, "INTEGER " + _int_check(c, f.get("min", 0), f.get("max", 99), has_n)
    if kind == "int_or_none":
        return c, "INTEGER " + _int_check(c, f.get("min", 0), f.get("max", 99), True)
    if kind == "enum":
        digits = [int(v) for v in f["values"] if v.isdigit()]
        words = [v for v in f["values"] if not v.isdigit()]
        if digits:                                          # 例: cover_block_count（0〜3 は整数、none は文字列）
            parts = [f"(typeof({c}) = 'integer' AND {c} IN ({', '.join(map(str, digits))}))"]
            if words:
                parts.append(f"{c} IN ({_in(words)})")
            return c, "INTEGER CHECK (" + f"{c} IS NULL OR " + " OR ".join(parts) + ")"
        return c, f"TEXT CHECK ({c} IN ({_in(f['values'])}))"
    raise ValueError("未対応の kind: " + kind)


def position_columns(g: PositionGroup) -> List[Tuple[str, str]]:
    out = []
    for c in position_column_names(g):
        if c.endswith("_zone"):
            out.append((c, "INTEGER " + _int_check(c, ZONES[0], ZONES[-1], True)))
        elif c.endswith("_sub"):
            out.append((c, "INTEGER " + _int_check(c, SUBS[0], SUBS[-1], True)))
        elif c.endswith("_area"):
            out.append((c, f"TEXT CHECK ({c} IS NULL OR {c} IN ({_in(AREAS)}))"))
        elif c.endswith("_ext"):
            out.append((c, f"TEXT CHECK ({c} IS NULL OR {c} IN ({_in(EXT_LEVELS)}))"))
        else:
            lo, hi = XY_LIMIT
            out.append((c, f"REAL CHECK ({c} IS NULL OR (typeof({c}) IN ('real', 'integer') AND {c} BETWEEN {lo} AND {hi}))"))
    return out


def stats_columns(matrix: Optional[dict] = None) -> List[Tuple[str, str]]:
    """stats の列（id と excel_row を除く）。列順は、共通列 → 項目 → 位置。"""
    m = matrix or FD.MATRIX
    types = [t["name"] for t in m["types"]]
    cols = [
        ("match_id", "TEXT NOT NULL REFERENCES matches(match_id)"),
        ("set_no", f"INTEGER NOT NULL CHECK (set_no BETWEEN {SET_RANGE[0]} AND {SET_RANGE[1]} AND typeof(set_no) = 'integer')"),
        ("score_us", f"INTEGER NOT NULL CHECK (score_us BETWEEN {SCORE_RANGE[0]} AND {SCORE_RANGE[1]} AND typeof(score_us) = 'integer')"),
        ("score_them", f"INTEGER NOT NULL CHECK (score_them BETWEEN {SCORE_RANGE[0]} AND {SCORE_RANGE[1]} AND typeof(score_them) = 'integer')"),
        ("action_type", f"TEXT NOT NULL CHECK (action_type IN ({_in(types)}))"),
        ("video_seconds", f"INTEGER NOT NULL CHECK (video_seconds BETWEEN 0 AND {MAX_VIDEO_SECONDS} AND typeof(video_seconds) = 'integer')"),
        ("rally_seq", "INTEGER NOT NULL CHECK (rally_seq >= 1 AND typeof(rally_seq) = 'integer')"),
    ]
    cols += [field_column(f) for f in m["fields"]]
    for g in POSITION_GROUPS:
        cols += position_columns(g)
    return cols


def _create_stats(table: str, matrix: Optional[dict], extra: str = "") -> str:
    lines = ["id INTEGER PRIMARY KEY AUTOINCREMENT"]
    lines += [f"{n} {d}" for n, d in stats_columns(matrix)]
    lines.append("excel_row INTEGER")                     # 取り込み元の Excel の行番号（旧記録への参照用）
    if extra:
        lines.append(extra)
    return f"CREATE TABLE {table} (\n  " + ",\n  ".join(lines) + "\n)"


def _view_stats(matrix: Optional[dict]) -> str:
    names = [n for n, _ in stats_columns(matrix)]
    sel = ["s.id", "s.match_id", "m.season", "m.team", "m.opponent", "m.date", 's.set_no AS "set"',
           "s.score_us", "s.score_them", "s.action_type",
           "printf('%d:%02d:%02d', s.video_seconds / 3600, s.video_seconds % 3600 / 60, s.video_seconds % 60) AS video_timestamp",
           "s.video_seconds", "s.rally_seq"]
    skip = {"match_id", "set_no", "score_us", "score_them", "action_type", "video_seconds", "rally_seq"}
    sel += ["s." + n for n in names if n not in skip]
    sel += ["m.subject_no", "s.excel_row"]
    return ("CREATE VIEW v_stats AS\nSELECT\n  " + ",\n  ".join(sel)
            + "\nFROM stats s JOIN matches m ON m.match_id = s.match_id")


def ddl(matrix: Optional[dict] = None) -> List[str]:
    """DDL の文の一覧。"""
    lo, hi = JERSEY_RANGE
    return [
        ("CREATE TABLE matches (\n"
         "  match_id TEXT PRIMARY KEY CHECK (length(match_id) > 0),\n"
         "  season TEXT NOT NULL,\n"
         "  team TEXT NOT NULL,\n"
         "  opponent TEXT NOT NULL,\n"
         "  date TEXT NOT NULL CHECK (date(date) IS NOT NULL AND date = date(date)),\n"
         f"  subject_no INTEGER NOT NULL CHECK (typeof(subject_no) = 'integer' AND subject_no BETWEEN {lo} AND {hi})\n"
         ")"),
        ("CREATE TABLE roster (\n"
         "  team TEXT NOT NULL,\n"
         f"  number INTEGER NOT NULL CHECK (typeof(number) = 'integer' AND number BETWEEN {lo} AND {hi}),\n"
         "  position TEXT,\n"
         "  family_name TEXT,\n"
         "  given_name TEXT,\n"
         "  note TEXT,\n"
         "  PRIMARY KEY (team, number)\n"
         ")"),
        _create_stats("stats", matrix),
        _create_stats("stats_excluded", matrix, "excluded_reason TEXT"),
        "CREATE INDEX idx_stats_match_rally ON stats (match_id, rally_seq)",
        "CREATE INDEX idx_stats_action ON stats (action_type)",
        ("CREATE TABLE schema_meta (\n"
         "  key TEXT PRIMARY KEY,\n"
         "  value TEXT NOT NULL\n"
         ")"),
        _view_stats(matrix),
    ]


# ---------- 版の管理 ----------


class SchemaMismatch(Exception):
    """DB のスキーマが、現在の定義表・コードと一致しない。"""


class MatrixVersionWarning(UserWarning):
    """DB に記録された定義表の版が、現在の定義表の版と異なる（DDL は一致しているため、DB は開ける）。"""


def ddl_digest(matrix: Optional[dict] = None) -> str:
    """生成される DDL 文字列のハッシュ。値域（制約）が変わると変わり、文言・並び順など DDL に出ない変更では変わらない。"""
    text = "\n;\n".join(ddl(matrix))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _meta(matrix: Optional[dict]) -> dict:
    m = matrix or FD.MATRIX
    return {"schema_version": str(SCHEMA_VERSION), "matrix_version": str(m["version"]),
            "ddl_digest": ddl_digest(m)}


def create(conn, matrix: Optional[dict] = None, commit: bool = True) -> None:
    """空の DB にスキーマを作り、版を記録する。commit=False は、呼び出し側のトランザクション内で作る場合（migrate_db.py）。"""
    for stmt in ddl(matrix):
        conn.execute(stmt)
    conn.executemany("INSERT INTO schema_meta (key, value) VALUES (?, ?)", sorted(_meta(matrix).items()))
    if commit:
        conn.commit()


def check(conn, matrix: Optional[dict] = None) -> List[str]:
    """DB が現在のコード・定義表の値域で作られたものか確認する。違えば SchemaMismatch。

    戻り値は警告の一覧（定義表の版が DB の記録と異なる場合のみ。空なら警告なし）。
    """
    try:
        have = dict(conn.execute("SELECT key, value FROM schema_meta").fetchall())
    except Exception:
        raise SchemaMismatch("スキーマが作られていません（schema_meta がありません）")
    want = _meta(matrix)
    if have.get("schema_version") != want["schema_version"]:
        raise SchemaMismatch(f"スキーマの版が DB と一致しません（DB: {have.get('schema_version')}、現在: {want['schema_version']}）。"
                             "src/migrate_db.py での移行が必要です")
    if have.get("ddl_digest") != want["ddl_digest"]:
        raise SchemaMismatch("DB の制約（値域）が現在の定義表と一致しません（enum の値・整数の範囲などが変わっています）。"
                             "DB の再構築が必要です（src/migrate_db.py で移行できます）")
    if have.get("matrix_version") != want["matrix_version"]:
        return [f"定義表の版が DB の記録と異なります（DB: {have.get('matrix_version')}、現在: {want['matrix_version']}）。"
                "値域は一致しているため、DB は使えます"]
    return []


def set_matrix_version(conn, matrix: Optional[dict] = None) -> None:
    """DB に記録された定義表の版を、現在の版に更新する（check が DDL の一致を確認できる DB でのみ呼ぶこと）。"""
    check(conn, matrix)
    conn.execute("UPDATE schema_meta SET value = ? WHERE key = 'matrix_version'", (_meta(matrix)["matrix_version"],))
    conn.commit()


if __name__ == "__main__":
    from console import safe_stdio
    safe_stdio()
    print(";\n\n".join(ddl()) + ";")
