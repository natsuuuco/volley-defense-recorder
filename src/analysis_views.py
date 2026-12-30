"""分析用ビュー（sql/analysis_views.sql）を、接続に一時ビューとして読み込む。

  python src/analysis_views.py [--db data/stats.sqlite3]     … 第1〜3弾の集計（再現用）を表示する

一時ビューは接続ごとに作る。DB ファイルは変更しない（schema.py の ddl_digest にも影響しない）。
ライブラリとして:
  with SqliteStore(path) as s:
      s.load_analysis_views()
      s.query("SELECT * FROM a_stats WHERE series = 'cover_depth_m'")
要件: SQLite 3.25 以上（ウィンドウ関数）。SQLite 以外の方言は対象外。
"""
import argparse
import math
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
MIN_SQLITE = (3, 25, 0)
VIEW_NAMES = ("a_cover_ready", "a_cover_counts", "a_dig_subject", "a_dig_move_far",
              "a_values", "a_ranked", "a_quantile", "a_stats")


class AnalysisViewError(ValueError):
    """分析用ビューを読み込めない（SQLite の版、v_stats が無い、トランザクション中など）。"""


def sql_path() -> Path:
    """sql/ を優先し、無ければこのファイルと同じフォルダを探す（平らに置いても動く）。"""
    for d in (ROOT / "sql", BASE):
        if (d / "analysis_views.sql").exists():
            return d / "analysis_views.sql"
    return ROOT / "sql" / "analysis_views.sql"


def _hyp(dx, dy):
    return None if dx is None or dy is None else math.hypot(dx, dy)


def load(conn) -> None:
    """接続に分析用の一時ビューを作る（既にあれば作り直す）。"""
    if sqlite3.sqlite_version_info < MIN_SQLITE:
        raise AnalysisViewError(f"SQLite {'.'.join(map(str, MIN_SQLITE))} 以上が必要です（現在: {sqlite3.sqlite_version}）")
    if conn.in_transaction:
        raise AnalysisViewError("トランザクション中は読み込めません")
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'view' AND name = 'v_stats'").fetchone() is None:
        raise AnalysisViewError("v_stats がありません（記録の DB ではありません）")
    conn.create_function("hyp", 2, _hyp, deterministic=True)
    conn.executescript(sql_path().read_text(encoding="utf-8"))


def _fmt(v):
    return "-" if v is None else (f"{v:.2f}" if isinstance(v, float) else str(v))


def _print(rows, cols):
    print("  ".join(f"{c:>10}" for c in cols))
    for r in rows:
        print("  ".join(f"{_fmt(r[c]):>10}" for c in cols))


def report(store) -> None:
    """第1〜3弾の集計（再現用）を表示する。"""
    store.load_analysis_views()
    cols = ["grp", "n", "q25", "median", "q75", "min_v", "max_v"]
    print("== カバーの記録（位置あり）==")
    _print(store.query("SELECT cover_ready, n FROM a_cover_counts ORDER BY cover_ready"), ["cover_ready", "n"])
    print("\n== 第1弾: ready のネットからの距離（m）と 3m 以内 ==")
    _print(store.query("SELECT grp, n, q25, median, q75, min_v, max_v, n_le_3 FROM a_stats "
                       "WHERE series = 'cover_depth_m' AND grp = 'all'"), cols + ["n_le_3"])
    print("\n== 第1弾: アタッカー別（深さ・左右）==")
    _print(store.query("SELECT series, grp, n, median FROM a_stats WHERE grp LIKE 'spiker=%' ORDER BY series, grp"),
           ["series", "grp", "n", "median"])
    print("\n== 第2弾: クイックと、それ以外（深さ、ブロック枚数別を含む）==")
    _print(store.query("SELECT grp, n, median, n_le_3 FROM a_stats WHERE series = 'cover_depth_m' "
                       "AND grp LIKE 'tempo=%' ORDER BY grp"), ["grp", "n", "median", "n_le_3"])
    print("\n== 第3弾: 対象選手が触球したディグの移動距離（m）==")
    _print(store.query("SELECT grp, n, median, q75, max_v, n_lt_0_5, n_ge_1, n_ge_3 FROM a_stats "
                       "WHERE series = 'dig_move_m' ORDER BY grp"),
           ["grp", "n", "median", "q75", "max_v", "n_lt_0_5", "n_ge_1", "n_ge_3"])
    print("\n== 3m 以上の行 ==")
    _print(store.query("SELECT * FROM a_dig_move_far"), ["id", "dist_m", "attack_type", "opponent", "set_no",
                                                         "score_us", "score_them", "video_timestamp", "excel_row"])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="第1〜3弾の集計を SQL（分析用ビュー）で再現して表示する。DB は変更しない")
    ap.add_argument("--db", default=str(ROOT / "data" / "stats.sqlite3"))
    args = ap.parse_args(argv)
    if not Path(args.db).exists():
        print(f"DB がありません: {args.db}")
        return 2
    from store import SqliteStore, StoreError
    import schema
    try:
        with SqliteStore(args.db) as s:
            report(s)
    except (schema.SchemaMismatch, StoreError, sqlite3.DatabaseError) as e:
        print(f"DB を開けません: {e}")
        return 2
    return 0


if __name__ == "__main__":
    from console import safe_stdio
    safe_stdio()
    sys.exit(main())
