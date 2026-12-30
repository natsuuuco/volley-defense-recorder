"""stats の整合性チェック（読み取り専用。DB は変更しない）。

  python src/check_data.py                       … 全行を検査（既定の DB: data/stats.sqlite3）
  python src/check_data.py --from-id 170         … id が 170 以上の行のみ
  python src/check_data.py --match SAMPLE-20260104   … 1試合のみ
  python src/check_data.py --db 別.sqlite3 --long-dist 4.0

ERROR＝定義・自動算出との矛盾 / WARN＝要確認 / INFO＝参考（外れ値など）。ERROR が1件でもあれば終了コード 1。DB が無い・開けない（定義と不一致など）ときは終了コード 2。
指摘の行は DB の id で示す（取り込み元の Excel の行番号は v_stats の excel_row）。
rally_seq は「対象選手が関与して記録したラリーの連番」（試合ごとに 1 から、セットをまたぐ）。実ラリーは (set, score_us+score_them) で識別します。

値域（enum の値、整数の範囲、必須の共通列）は DB の制約が保証するため、ここでは検査しません。
ここで検査するのは、DB 制約にしていない規則（action_type ごとの必須・固定・対象外、自動算出、座標との整合、ラリー・得点の流れなど）です。

使い方（ライブラリとして）:
  issues = check_data.check(store.query("SELECT * FROM v_stats ORDER BY id"))
  # issues: [(level, title, detail), ...]  detail は指摘ごとの詳細（行の id を含む）
"""
import argparse
import math
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import court_geom as G
import fields as FD
from console import safe_stdio

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
DATA = ROOT / "data"          # DB・ログ・バックアップ（Git管理外）
DEFAULT_DB = DATA / "stats.sqlite3"
LEVELS = ("ERROR", "WARN", "INFO")

Issue = Tuple[str, str, object]          # (level, title, detail)

ZP = {4: (0, 0), 3: (1, 0), 2: (2, 0), 5: (0, 1), 6: (1, 1), 1: (2, 1)}
POS = {"start": ("start_pos_zone", "start_pos_sub", None, None, "start_pos_x", "start_pos_y"),
       "touch": ("touch_pos_zone", "touch_pos_sub", "touch_pos_area", "touch_pos_ext", "touch_pos_x", "touch_pos_y"),
       "land": ("ball_land_zone", "ball_land_sub", "ball_land_area", "ball_land_ext", "ball_land_x", "ball_land_y")}
LAND_COLUMNS = ("ball_land_x", "ball_land_y", "ball_land_zone", "ball_land_sub", "ball_land_area", "ball_land_ext")

blank = lambda x: x in (None, "")


def check(rows: List[Dict], long_dist: float = 4.0, full_range: bool = True) -> List[Issue]:
    """v_stats の行（辞書のリスト）を検査して、指摘の一覧を返す。

    rows: 検査対象の行（id 順でなくてもよい）。キーは v_stats の列名（set、video_seconds など）。
    long_dist: start→touch の距離（m）がこれを超える行を INFO で出す。
    full_range: 先頭の行から検査しているか（False のとき、rally_seq が 1 から始まるかの検査を省く）。
    """
    iss: List[Issue] = []
    rows = sorted(rows, key=lambda v: v["id"])

    def add(level, title, detail):
        iss.append((level, title, detail))

    for v in rows:
        r = v["id"]
        at, tc, nt, ev = v["action_type"], v["toucher"], v["next_toucher"], v["evaluation"]
        # 1) 項目定義（R / N / F / 対象外）
        for f in FD.MATRIX["fields"]:
            rule, x = FD.rule(f["name"], at), v[f["name"]]
            if rule == "R" and blank(x):
                add("ERROR", "必須項目が空欄", (r, f["name"]))
            elif rule == "N" and x != "none":
                add("ERROR", "none固定の項目が none でない", (r, f["name"], x))
            elif rule.startswith("F:") and str(x) != rule[2:]:
                add("ERROR", "固定値の不一致", (r, f["name"], x))
            elif rule == "-" and not blank(x):
                add("ERROR", "対象外の項目に入力がある", (r, f["name"], x))
        # 2) cover の自動算出
        if at == "cover":
            exp = FD.autofill("cover", {k: v[k] for k in ("cover_ready", "toucher", "evaluation")}).get("cover_status")
            if exp and v["cover_status"] != exp:
                add("ERROR", "cover_status が自動算出と不一致", (r, v["cover_status"], exp))
            if v["cover_status"] == "prepared_only" and ev != "none":
                add("ERROR", "prepared_only なのに evaluation が none でない", (r, ev))
        # 2b) 条件付き固定値（field_matrix.json の conditional_rules）
        for cr in FD.MATRIX.get("conditional_rules", []):
            cond = cr["if"]
            if at == cond["action_type"] and all(v[k] == x for k, x in cond.items() if k != "action_type"):
                for k, x in cr["set"].items():
                    if str(v[k]) != x:
                        add("ERROR", "条件付き固定値の不一致", (r, k, v[k], x))
        # 2c) cover で result=point の行は land を記録しない（空欄＝対象外）
        if at == "cover" and v["result"] == "point":
            if any(not blank(v[k]) and v[k] != "none" for k in LAND_COLUMNS):
                add("WARN", "cover で result=point なのに land が記録されている（land は記録しない。空欄＝対象外）", r)
        # 3) 座標と Zone/Sub/area/ext
        for k, (kz, ks, ka, ke, kx, ky) in POS.items():
            x, y = v[kx], v[ky]
            if x is not None and y is not None:
                c = G.classify(float(x), float(y))
                if (v[kz], v[ks]) != (c["zone"], c["sub"]):
                    add("ERROR", "座標と Zone/Sub が不一致", (r, k, v[kz], v[ks], c["zone"], c["sub"]))
                if ka and (v[ka], v[ke]) != (c["area"], c["ext"]):
                    add("ERROR", "座標と area/ext が不一致", (r, k, v[ka], v[ke], c["area"], c["ext"]))
        # 4) touch / land
        if tc == "subject" and FD.MATRIX["positions"]["touch"].get(at) in ("R", "O") and v["touch_pos_x"] is None:
            add("ERROR", "toucher=subject なのに touch 座標がない", r)
        if tc in ("none", "teammate") and v["touch_pos_zone"] != "none":
            add("ERROR", "toucher が対象選手以外なのに touch が none でない", (r, v["touch_pos_zone"]))
        land_not_recorded = at == "cover" and v["result"] == "point"        # この行は land を記録しない（空欄が正）
        if (tc == "subject" and isinstance(nt, int) and at in ("dig", "cover", "reception")
                and blank(v["ball_land_zone"]) and not land_not_recorded):
            add("INFO", "対象選手が触球し次の選手が触れたのに land が空欄（none として扱う。新規入力は自動で none）", r)
        if tc == "teammate" and nt == "none":
            add("WARN", "toucher=teammate なのに next_toucher が none（処理した味方の背番号を入れる）", r)
        # 5) ノータッチの evaluation（dig/reception: コート内落下のみ「=」）
        inside = None
        if at in ("dig", "reception") and tc == "none":
            lx, ly = v["ball_land_x"], v["ball_land_y"]
            if lx is not None:
                inside = G.classify(float(lx), float(ly))["inside"]
                if inside and ev != "=":
                    add("ERROR", "コート内落下のノータッチなのに evaluation が = でない", (r, ev))
                if not inside and ev == "=":
                    add("ERROR", "コート外落下なのに evaluation が =", r)
                zs, zl = v["start_pos_zone"], v["ball_land_zone"]
                if at == "dig" and isinstance(zs, int) and isinstance(zl, int):
                    a, b = ZP[zs], ZP[zl]
                    if max(abs(a[0] - b[0]), abs(a[1] - b[1])) > 1:
                        add("WARN", "ノータッチ dig の落下位置が8近傍の外", (r, zs, zl))
            elif v["ball_land_zone"] == "none":
                if ev == "=":
                    add("ERROR", "land=none（観客席等）なのに evaluation が =", r)
            else:
                add("WARN", "ノータッチで land が未記録（コート内外を確認できない）", (r, at, ev))
        # 6) notes とフラグ・タグ
        notes = str(v["notes"] or "")
        flag = v["review_flag"]
        if not blank(flag) and flag != "none" and not re.sub(r"\[[^\]]*\]|\s", "", notes):
            add("WARN", "review_flag が none 以外なのに notes に理由がない", (r, flag))
        resp = re.findall(r"\[resp:(\w+)\]", notes)
        if resp:
            if not (tc == "none" and inside):
                add("WARN", "責務タグが対象外の行にある（対象: toucher=none かつコート内落下の dig / reception）", (r, resp))
            if "teammate" in resp and not re.search(r"\[resp:teammate\]\s*\d+", notes):
                add("WARN", "[resp:teammate] に背番号が併記されていない", r)
            if "判定不能" in notes:
                add("WARN", "責務タグと「判定不能」の記述が併存", r)
        # 7) 外れ値（参考）
        if tc == "subject" and v["touch_pos_x"] is not None and v["start_pos_x"] is not None:
            d = 9 * math.hypot(v["touch_pos_x"] - v["start_pos_x"], v["touch_pos_y"] - v["start_pos_y"])
            if d > long_dist:
                add("INFO", f"start→touch の距離が {long_dist}m 超", (r, at, round(d, 1)))

    # 7b) is_setter_absent の極性（true＝セッター不在。通常はコートにいるため、true が過半数なら取り違えの可能性）
    sa = defaultdict(lambda: defaultdict(int))
    for v in rows:
        x = v["is_setter_absent"]
        if x in ("true", "false", True, False):
            sa[v["match_id"]][str(x).lower()] += 1
    for m, cn in sa.items():
        n = cn["true"] + cn["false"]
        if n >= 10 and cn["true"] / n > 0.5:
            add("WARN", "is_setter_absent=true が過半数（true＝セッター不在。極性の取り違えの可能性）", (m, dict(cn)))

    # 8) 時刻・ラリー・得点（試合ごと）
    by = defaultdict(list)
    for v in rows:
        by[v["match_id"]].append(v)
    for m, mrows in by.items():
        prev = None
        for v in mrows:
            t = v["video_seconds"]
            if prev and t is not None and t < prev[1]:
                add("WARN", "video_timestamp が前の行より戻っている", (m, prev[0], v["id"]))
            if t is not None:
                prev = (v["id"], t)
        rl = defaultdict(list)
        for v in mrows:
            rl[v["rally_seq"]].append(v)
        for k, lst in rl.items():
            if len({(v["set"], v["score_us"], v["score_them"]) for v in lst}) > 1:
                add("ERROR", "同一 rally_seq 内で set / score が不一致", (m, k, [v["id"] for v in lst]))
        key = defaultdict(set)
        for k, lst in rl.items():
            for v in lst:
                key[(v["set"], v["score_us"] + v["score_them"])].add(k)
        for kk, s in key.items():
            if len(s) > 1:
                add("ERROR", "同じ(set, 得点合計)に複数の rally_seq", (m, kk, sorted(s)))
        seq = sorted(k for k in rl if isinstance(k, int))
        if seq and full_range and seq[0] != 1:
            add("WARN", "rally_seq が 1 から始まっていない（試合ごとの連番）", (m, seq[0]))
        if seq:
            miss = [x for x in range(seq[0], seq[-1] + 1) if x not in rl]
            if miss:
                add("WARN", "rally_seq に欠番（記録ラリーの連番のはず）", (m, miss[:10]))
        last = None
        for k in seq:
            v = rl[k][0]
            cur = (v["set"], v["score_us"], v["score_them"])
            if last and cur[0] == last[0] and (cur[1] < last[1] or cur[2] < last[2]):
                add("ERROR", "得点が後退している", (m, k, last, cur))
            if last and cur[0] < last[0]:
                add("ERROR", "set が後退している", (m, k))
            last = cur
    return iss


def summarize(issues: List[Issue]) -> Dict[str, int]:
    return {lv: sum(1 for i in issues if i[0] == lv) for lv in LEVELS}


def load_rows(store, from_id: Optional[int] = None, match: Optional[str] = None) -> List[Dict]:
    """DB（SqliteStore）から、検査対象の行を v_stats の形で取り出す。"""
    sql, conds, params = "SELECT * FROM v_stats", [], []
    if from_id is not None:
        conds.append("id >= ?")
        params.append(from_id)
    if match:
        conds.append("match_id = ?")
        params.append(match)
    if conds:
        sql += " WHERE " + " AND ".join(conds)
    return store.query(sql + " ORDER BY id", params)


def format_report(issues: List[Issue], n_rows: int, label: str, from_id: Optional[int] = None) -> str:
    out = [f"検査対象: {label} / {n_rows}行" + (f"（id {from_id} 以降）" if from_id else "")]
    if not issues:
        out.append("指摘なし")
    for level in LEVELS:
        grouped = defaultdict(list)
        for lv, title, detail in issues:
            if lv == level:
                grouped[title].append(detail)
        for title, lst in grouped.items():
            out.append(f"[{level}] {title}: {len(lst)}件 {lst[:8]}")
    out.append("\n要約: " + str(summarize(issues)))
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="stats の整合性チェック（読み取り専用）")
    ap.add_argument("--db", default=str(DEFAULT_DB), help="検査する DB（既定: data/stats.sqlite3）")
    ap.add_argument("--from-id", type=int, help="この id 以上の行のみ検査する")
    ap.add_argument("--match", help="この match_id の行のみ検査する")
    ap.add_argument("--long-dist", type=float, default=4.0, help="start→touch の距離の参考表示のしきい値（m）")
    args = ap.parse_args(argv)
    db = Path(args.db)
    if not db.exists():                                    # SqliteStore は無いファイルを新規作成するため、先に確認する
        print(f"DB が見つかりません: {db}")
        return 2
    import sqlite3
    import schema as S                                    # 遅延 import（check() だけ使う場合は不要）
    from store import SqliteStore
    try:
        with SqliteStore(db) as store:
            rows = load_rows(store, args.from_id, args.match)
    except (S.SchemaMismatch, sqlite3.DatabaseError) as e:   # 定義と合わない DB、SQLite ではないファイル
        print("DB を開けません: " + " ".join(str(e).split()))
        return 2
    issues = check(rows, args.long_dist, full_range=args.from_id is None or args.from_id <= 1)
    print(format_report(issues, len(rows), db.name, args.from_id))
    return 1 if summarize(issues)["ERROR"] else 0


if __name__ == "__main__":
    safe_stdio()            # 標準出力が日本語を表現できない文字コードでも、落ちずに終了コードを返す
    sys.exit(main())
