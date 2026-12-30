"""指定した試合の rally_seq を、記録順（id 順）の連番に振り直す（既定はドライラン）。

  python src/renumber_rally_seq.py --match SAMPLE-20260113 [--from-id 170]          … 変更内容を表示するだけ
  python src/renumber_rally_seq.py --match SAMPLE-20260113 [--from-id 170] --apply  … DB を複製（data/backup/）したうえで保存
  python src/renumber_rally_seq.py --match SAMPLE-20260113 --start 1 [--apply]      … 1 から振り直す（試合ごとの連番）
  （対象の DB は --db で指定。既定は data/stats.sqlite3）

規則: 行の並び順（id 順）で (set, score_us+score_them) が変わるたびに +1。同一ラリーの行は同じ番号になる。
      開始番号は、--start で指定する（試合ごとに 1 から振る運用では --start 1）。省略時は、対象範囲の最初の行の rally_seq を維持する。
中止する場合: 同じ (set, 得点合計) が離れた行に再び現れるとき（得点の入力ミスの可能性）。先に得点を直してから実行する。
recorder を起動したまま実行しないでください（DB への同時書込みを避けるため）。
"""
import argparse
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
DATA = ROOT / "data"          # DB・ログ・バックアップ（Git管理外）
DEFAULT_DB = DATA / "stats.sqlite3"


class RenumberError(ValueError):
    """振り直せない（行がない、得点の入力ミスの疑い、開始番号が不正など）。"""


def plan_renumber(rows: List[Dict], start: Optional[int] = None) -> List[Tuple[int, int, int]]:
    """id 順の行（id, set_no, score_us, score_them, rally_seq を持つ辞書）→ [(id, 旧 rally_seq, 新 rally_seq), ...]。"""
    if not rows:
        raise RenumberError("対象の行がありません")
    rows = sorted(rows, key=lambda r: r["id"])
    seq = start if start is not None else rows[0]["rally_seq"]
    if seq is None or seq < 1:
        raise RenumberError("開始番号は 1 以上にしてください")
    prev, seen, plan = None, {}, []
    for r in rows:
        k = (r["set_no"], (r["score_us"] or 0) + (r["score_them"] or 0))
        if k != prev:
            if k in seen:
                raise RenumberError(f"中止: (set {k[0]}, 得点合計 {k[1]}) が id {seen[k]} と id {r['id']} に離れて現れます。"
                                    "得点の入力ミスを先に直してください。")
            if prev is not None:
                seq += 1
            seen[k] = r["id"]
            prev = k
        plan.append((r["id"], r["rally_seq"], seq))
    return plan


def renumber(store, match_id: str, from_id: int = 1, start: Optional[int] = None, apply: bool = False,
             backup_dir=None) -> dict:
    """試合の rally_seq を振り直す。戻り値: {"rows", "changes": [(id, 旧, 新)], "applied", "backup"}。"""
    rows = [r for r in store.find({"match_id": match_id}, order_by="id") if r["id"] >= from_id]
    if not rows:
        raise RenumberError(f"{match_id} の行が見つかりません（id {from_id} 以降）")
    plan = plan_renumber(rows, start)
    changes = [(i, o, n) for i, o, n in plan if o != n]
    result = {"rows": len(rows), "first_id": rows[0]["id"], "last_id": rows[-1]["id"], "changes": changes,
              "applied": False, "backup": None}
    if apply and changes:
        result["backup"] = store.backup(backup_dir or DATA / "backup")
        with store.transaction():                          # 途中で失敗したら全体を取り消す
            for i, _, n in changes:
                store.update(i, {"rally_seq": n})
        result["applied"] = True
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="rally_seq の振り直し（既定はドライラン）")
    ap.add_argument("--match", required=True, help="対象の match_id")
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--from-id", type=int, default=1, help="この id 以上の行のみ対象")
    ap.add_argument("--start", type=int, help="開始番号（試合ごとに 1 から振る運用では 1）")
    ap.add_argument("--apply", action="store_true", help="実行する（省略時はドライラン）")
    args = ap.parse_args(argv)
    db = Path(args.db)
    if not db.exists():                                    # SqliteStore は無いファイルを新規作成するため、先に確認する
        print(f"DB が見つかりません: {db}")
        return 2
    from store import SqliteStore, StoreError
    try:
        with SqliteStore(db) as store:
            r = renumber(store, args.match, args.from_id, args.start, args.apply, db.parent / "backup")
    except (RenumberError, StoreError) as e:
        print(e)
        return 1
    ch = r["changes"]
    print(f"{args.match}: {r['rows']}行（id {r['first_id']}〜{r['last_id']}）、変更 {len(ch)}行")
    for i, o, n in ch[:40]:
        print(f"  id {i}: rally_seq {o} → {n}")
    if len(ch) > 40:
        print(f"  ... ほか {len(ch) - 40}行")
    if r["applied"]:
        print(f"{len(ch)}行を更新しました。バックアップ: {r['backup']}")
    elif not args.apply:
        print("ドライランです。更新するには --apply を付けて実行してください。")
    else:
        print("変更なし")
    return 0


if __name__ == "__main__":
    from console import safe_stdio
    safe_stdio()
    sys.exit(main())
