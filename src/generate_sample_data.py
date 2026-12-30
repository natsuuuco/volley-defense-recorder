"""合成データ（サンプル）の生成。seed 固定で、同じ seed なら同じデータになる。

  python src/generate_sample_data.py                        … data/sample.sqlite3 を新規作成（既存なら中止）
  python src/generate_sample_data.py --db 別.sqlite3 --seed 7 --rows 120
  python src/generate_sample_data.py --csv-dir data/sample_csv   … CSV（matches / roster / stats）も出力

用途: README のサンプル、HTTP API・保存層のテスト、SQL ビューの入力。
実データ・映像由来の値は一切含めない。試合 ID は SAMPLE-…、チームは example_…、ロスターは架空。
分布は実データを模倣せず、項目ごとの一様な選択にしている（各値の件数に意味はない）。

保証していること（tests/test_generate_sample_data.py で検査）:
  - 同じ seed で同じデータ。生成にグローバルの乱数状態を使わない。
  - check_data.check が ERROR・WARN ともに 0 件。
  - 全 action_type と、定義表の全 enum 値、Zone 1〜6 × Sub 1〜9 の全 54 マス、全 area・全 ext の値を含む。
既存の DB は上書きしない（出力先が存在すれば中止）。

使い方（ライブラリとして）:
  data = generate(seed=2026)          # {"matches", "roster", "stats", "excluded"}（辞書のリスト）
  with SqliteStore(":memory:") as s:
      populate(s, data)
"""
import argparse
import csv
import random
import sys
from pathlib import Path
from typing import Dict, List

import court_geom as G
import fields as FD

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
DEFAULT_DB = ROOT / "data" / "sample.sqlite3"
DEFAULT_SEED = 2026
DEFAULT_ROWS = 100

SEASON = "sample-season"
TEAM = "example_team"
OPPONENTS = ("example_opponent_a", "example_opponent_b")
SUBJECT_NO = 7
MATCHES = (("SAMPLE-0001", OPPONENTS[0], "2030-01-10"), ("SAMPLE-0002", OPPONENTS[1], "2030-01-17"))
ROSTER_POSITIONS = {1: "OP", 2: "MB", 3: "S", 4: "OH", 5: "OH", 6: "MB", 7: "L", 8: "OH", 9: "MB", 10: "S", 11: "OP", 12: "L"}
NOTE_FLAG = "合成データの注記（review_flag のサンプル）"

# Zone → (列, 段)。ネット側が 4,3,2、バック側が 5,6,1（court_geom と同じ配置）
ZONE_CELL = {4: (0, 0), 3: (1, 0), 2: (2, 0), 5: (0, 1), 6: (1, 1), 1: (2, 1)}

# コート外の座標（x, y）。None の軸は、コート内の乱数で決める。5 種の area と 3 種の ext（既定の設定）を通す。
OUTSIDE = ((-0.05, None),    # outside_left   level1（0.45m）
           (1.2, None),      # outside_right  level2（1.8m）
           (None, 1.5),      # outside_back   level3（4.5m）
           (None, -0.05),    # outside_front  level1（0.45m）
           (-0.2, 1.15),     # outside_corner level2（約2.25m）
           (-0.5, None))     # outside_left   level3（4.5m）

MIN_ROWS = None              # 下で計算（網羅のために必要な最小の行数）


# ---------- 位置 ----------


def _r(rng, lo, hi):
    return round(rng.uniform(lo, hi), 3)


def _pos(prefix, x, y, area=True):
    """座標から Zone/Sub（と area/ext）を、court_geom.classify どおりに埋めた位置の列。"""
    c = G.classify(x, y)
    d = {f"{prefix}_x": x, f"{prefix}_y": y, f"{prefix}_zone": c["zone"], f"{prefix}_sub": c["sub"]}
    if area:
        d[f"{prefix}_area"], d[f"{prefix}_ext"] = c["area"], c["ext"]
    return d


def _none_pos(prefix):
    """位置なし（触れていない、観客席など）。座標は空欄、Zone/Sub/area/ext は none。"""
    return {f"{prefix}_zone": "none", f"{prefix}_sub": "none", f"{prefix}_area": "none", f"{prefix}_ext": "none",
            f"{prefix}_x": None, f"{prefix}_y": None}


def _cell_point(rng, zone, sub):
    """指定した Zone・Sub のマスの内側の点（境界から 0.003 離す）。"""
    col, half = ZONE_CELL[zone]
    sr, sc = divmod(sub - 1, 3)
    x0, y0 = col / 3 + sc / 9, half * .5 + sr * .5 / 3
    m = 0.003
    return _r(rng, x0 + m, x0 + 1 / 9 - m), _r(rng, y0 + m, y0 + .5 / 3 - m)


def _inside(rng):
    return _r(rng, .003, .997), _r(rng, .003, .997)


def _near(rng, p, spread=0.15):
    clamp = lambda v: round(min(max(v, .003), .997), 3)
    return clamp(p[0] + rng.uniform(-spread, spread)), clamp(p[1] + rng.uniform(-spread, spread))


def _outside(rng, idx):
    x, y = OUTSIDE[idx % len(OUTSIDE)]
    return (_r(rng, .1, .9) if x is None else x), (_r(rng, .1, .9) if y is None else y)


def _cheb(z1, z2):
    a, b = ZONE_CELL[z1], ZONE_CELL[z2]
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]))


def _land_point(rng, start, far=False):
    """ノータッチ dig の落下位置（コート内）。far=False は start の Zone の 8 近傍以内、far=True は 8 近傍の外（足切り対象）。"""
    sz = G.classify(*start)["zone"]
    if far and ZONE_CELL[sz][0] == 1:
        raise ValueError("中央の列（Zone 3・6）からは、8 近傍の外に落とせません")
    while True:
        p = _inside(rng)
        d = _cheb(sz, G.classify(*p)["zone"])
        if (d > 1) if far else (d <= 1):
            return p


class _Ctx:
    """生成中の共有状態。start の位置は、54 マスを順に巡る（全マスを通すため）。"""

    def __init__(self, rng):
        self.rng = rng
        self.cells = [(z, s) for z in range(1, 7) for s in range(1, 10)]
        rng.shuffle(self.cells)
        self._i = 0
        self.opp = sorted(ROSTER_POSITIONS)                              # 相手チームの背番号
        self.own = [n for n in sorted(ROSTER_POSITIONS) if n != SUBJECT_NO]   # 自チームの対象選手以外

    def start(self):
        z, s = self.cells[self._i % len(self.cells)]
        self._i += 1
        return _cell_point(self.rng, z, s)


# ---------- 行の組み立て（共通列を除く） ----------


def _vals(name, exclude=("none",)):
    return [v for v in FD.BY_NAME[name]["values"] if v not in exclude]


def _fixed(at):
    """その action_type で none / 固定値になる項目（定義表の N・F 規則）。"""
    d = {"action_type": at}
    for f in FD.applicable(at):
        v = FD.fixed_value(f, at)
        if v is not None:
            d[f["name"]] = v
    return d


def _pick(rng, f, name, values):
    return f[name] if name in f else rng.choice(values)


def _setter_absent(rng, f):
    return f["is_setter_absent"] if "is_setter_absent" in f else ("true" if rng.random() < .1 else "false")


def _flag(rng, f):
    if "review_flag" in f:
        return f["review_flag"]
    return "none" if rng.random() < .85 else rng.choice(_vals("review_flag"))


def _notes(rng, ctx, flag, resp_row, f):
    """責務タグ（toucher=none かつコート内落下の行のみ）と、review_flag の理由。"""
    parts = []
    if resp_row and f.get("resp", rng.random() < .4):
        parts.append(rng.choice([f"[resp:teammate] {rng.choice(ctx.own)}", "[resp:self]", "[resp:shared]"]))
    if flag != "none":
        parts.append(NOTE_FLAG)
    return " ".join(parts) or None


def _dig(rng, ctx, mode, f):
    d = _fixed("dig")
    # 足切り（8 近傍の外）は、両サイドの列（Zone 4・5・2・1）から出発したときだけ成立する
    start = _cell_point(rng, rng.choice((4, 5, 2, 1)), rng.randint(1, 9)) if f.get("land") == "far" else ctx.start()
    atk = _pick(rng, f, "attack_type", _vals("attack_type"))
    d.update(spiker=rng.choice(ctx.opp), attack_type=atk,
             attack_course="none" if atk == "chance_ball" else _pick(rng, f, "attack_course", _vals("attack_course")),
             dig_touch_quality=_pick(rng, f, "dig_touch_quality", _vals("dig_touch_quality", ())),
             toucher=mode, is_setter_absent=_setter_absent(rng, f))
    d.update(_pos("start_pos", *start, area=False))
    flag, resp_row = _flag(rng, f), False
    result = None
    if mode == "subject":
        d.update(_pos("touch_pos", *(_outside(rng, f["out_idx"]) if "out_idx" in f else _near(rng, start))))
        d["next_toucher"] = rng.choice(ctx.own) if rng.random() < .85 else "none"
        d["evaluation"] = _pick(rng, f, "evaluation", ["#", "+", "-", "/"])
        d.update(_pos("ball_land", *_inside(rng)))
    else:
        d.update(_none_pos("touch_pos"))
        d["next_toucher"] = rng.choice(ctx.own) if mode == "teammate" else "none"
        if mode != "none":                                   # teammate / unclear
            d["evaluation"] = "none"
            d.update(_pos("ball_land", *_inside(rng)))
        else:
            r = rng.random()
            land = f.get("land") or ("inside" if r < .7 else "outside" if r < .9 else "none")
            if land in ("inside", "far"):
                d.update(_pos("ball_land", *_land_point(rng, start, far=land == "far")))
                d["evaluation"], result, resp_row = "=", "lost", True
            elif land == "outside":
                d.update(_pos("ball_land", *_outside(rng, f.get("out_idx", rng.randrange(len(OUTSIDE))))))
                d["evaluation"] = "none"
            else:
                d.update(_none_pos("ball_land"))
                d["evaluation"] = "none"
    d["result"] = f["result"] if "result" in f else (result or rng.choice(_vals("result")))
    d["review_flag"] = flag
    d["notes"] = _notes(rng, ctx, flag, resp_row, f)
    return d


def _cover(rng, ctx, mode, f):
    d = _fixed("cover")
    start = ctx.start()
    result = _pick(rng, f, "result", _vals("result"))
    d.update(spiker=rng.choice(ctx.own), attack_tempo=_pick(rng, f, "attack_tempo", _vals("attack_tempo")),
             cover_block_count=int(_pick(rng, f, "cover_block_count", [1, 2, 3])),
             ball_trajectory=_pick(rng, f, "ball_trajectory", _vals("ball_trajectory")),
             cover_ready=_pick(rng, f, "cover_ready", _vals("cover_ready")),
             toucher=mode, is_setter_absent=_setter_absent(rng, f), result=result)
    d.update(_pos("start_pos", *start, area=False))
    if mode == "subject":
        d.update(_pos("touch_pos", *_near(rng, start)))
        d["next_toucher"] = rng.choice(ctx.own) if rng.random() < .85 else "none"
        d["evaluation"] = _pick(rng, f, "evaluation", ["#", "+", "-", "/"])
    else:                                                    # prepared_only の evaluation は autofill が none にする
        d.update(_none_pos("touch_pos"))
        d["next_toucher"] = rng.choice(ctx.own) if mode == "teammate" else "none"
    if result != "point":                                    # result=point の cover は land を記録しない（空欄＝対象外）
        d.update(_pos("ball_land", *_inside(rng)))
    d.update(FD.autofill("cover", d))                        # cover_status、evaluation=none、point のときの ball_trajectory=none
    flag = _flag(rng, f)
    d["review_flag"], d["notes"] = flag, _notes(rng, ctx, flag, False, f)
    return d


def _reception(rng, ctx, mode, f):
    d = _fixed("reception")
    start = ctx.start()
    d.update(toucher=mode, is_setter_absent=_setter_absent(rng, f))
    d.update(_pos("start_pos", *start, area=False))
    flag, resp_row, result = _flag(rng, f), False, None
    if mode == "subject":
        d.update(_pos("touch_pos", *_near(rng, start)))
        d["next_toucher"] = rng.choice(ctx.own) if rng.random() < .85 else "none"
        d["evaluation"] = _pick(rng, f, "evaluation", ["#", "+", "-", "/"])
        d.update(_pos("ball_land", *_inside(rng)))
    else:
        d.update(_none_pos("touch_pos"))
        d["next_toucher"] = rng.choice(ctx.own) if mode == "teammate" else "none"
        if mode != "none":
            d["evaluation"] = "none"
            d.update(_pos("ball_land", *_inside(rng)))
        elif f.get("land", "inside") == "outside":
            d.update(_pos("ball_land", *_outside(rng, f.get("out_idx", 0))))
            d["evaluation"] = "none"
        else:
            d.update(_pos("ball_land", *_inside(rng)))
            d["evaluation"], result, resp_row = "=", "lost", True
    d["result"] = f["result"] if "result" in f else (result or rng.choice(_vals("result")))
    d["review_flag"], d["notes"] = flag, _notes(rng, ctx, flag, resp_row, f)
    return d


def _touch_action(at):
    """set / return（対象選手が触球した行動。位置は start と touch のみ）。"""
    def build(rng, ctx, mode, f):
        d = _fixed(at)
        start = ctx.start()
        d.update(_pos("start_pos", *start, area=False))
        d.update(_pos("touch_pos", *_near(rng, start)))
        if FD.rule("next_toucher", at) != "-":
            d["next_toucher"] = rng.choice(ctx.own) if rng.random() < .85 else "none"
        if FD.rule("evaluation", at) != "-":
            d["evaluation"] = _pick(rng, f, "evaluation", ["#", "+", "-", "/"])
        flag = _flag(rng, f)
        d["result"] = _pick(rng, f, "result", _vals("result"))
        d["review_flag"], d["notes"] = flag, _notes(rng, ctx, flag, False, f)
        return d
    return build


_set, _return = _touch_action("set"), _touch_action("return")
MODES = ("subject", "teammate", "unclear", "none")


# ---------- 計画（網羅用の行 ＋ 乱数で埋める行） ----------


def _coverage_specs():
    """全 enum 値・全 area・全 ext を通すための行の指定。乱数に依存しない（行数は固定）。"""
    atk, course, quality = _vals("attack_type"), _vals("attack_course"), _vals("dig_touch_quality", ())
    ev, result, flags = ["#", "+", "-", "/"], _vals("result"), _vals("review_flag", ())
    tempo, ready, traj = _vals("attack_tempo"), _vals("cover_ready"), _vals("ball_trajectory")
    specs = []
    for k in range(6):                                       # dig: 対象選手が触球（touch はコート外 6 か所）
        f = {"attack_type": atk[k % len(atk)], "attack_course": course[k % len(course)],
             "dig_touch_quality": quality[k % len(quality)], "evaluation": ev[k % 4],
             "result": result[k % len(result)], "review_flag": flags[k % len(flags)], "out_idx": k}
        if k == 1:
            f["is_setter_absent"] = "true"
        specs.append((_dig, "subject", f))
    for k in range(6):                                       # dig: ノータッチ、コート外落下 6 か所
        specs.append((_dig, "none", {"land": "outside", "out_idx": k}))
    specs.append((_dig, "none", {"land": "none"}))           # 落下位置が観客席など（none）
    specs += [(_dig, "none", {"land": "inside", "resp": True})] * 2     # コート内落下（責務タグあり）
    specs += [(_dig, "teammate", {}), (_dig, "unclear", {})]
    for k, mode in enumerate(("subject", "none", "teammate", "unclear", "subject", "none")):   # cover
        specs.append((_cover, mode, {"attack_tempo": tempo[k % len(tempo)], "cover_block_count": [1, 2, 3][k % 3],
                                     "cover_ready": ready[k % len(ready)], "ball_trajectory": traj[k % len(traj)],
                                     "result": result[k % len(result)], "evaluation": ev[k % 4]}))
    for k, (mode, f) in enumerate((("subject", {}), ("subject", {}), ("teammate", {}), ("unclear", {}),
                                   ("none", {"land": "inside"}), ("none", {"land": "outside", "out_idx": 5}))):
        specs.append((_reception, mode, dict(f, evaluation=ev[k % 4])))
    for k in range(3):
        specs.append((_set, "subject", {"evaluation": ev[k], "result": result[k % len(result)]}))
        specs.append((_return, "subject", {"result": result[k % len(result)]}))
    return specs


MIN_ROWS = len(_coverage_specs())


def _random_spec(rng):
    fn = rng.choice((_dig, _cover, _reception, _set, _return))
    return fn, rng.choice(MODES), {}


# ---------- データの生成 ----------


def _roster() -> List[Dict]:
    out = []
    for team in (TEAM,) + OPPONENTS:
        for n, pos in sorted(ROSTER_POSITIONS.items()):
            out.append({"team": team, "number": n, "position": pos, "family_name": "Sample",
                        "given_name": f"Player{n:02d}", "note": None})
    return out


def _assemble_match(rng, match_id, rows):
    """行に、試合・セット・得点・映像の秒・rally_seq を付ける（rally_seq は 1 から。得点は 1 ラリーごとに 1 点）。"""
    chunks, i = [], 0
    while i < len(rows):
        n = rng.choice((1, 1, 2, 3))
        chunks.append(rows[i:i + n])
        i += n
    set_size = max(rng.randint(6, 10), -(-len(chunks) // 5))      # セットは 5 つ以内
    set_no, us, them, seq, in_set, t = 1, 0, 0, 0, 0, rng.randint(300, 900)
    for ch in chunks:
        if in_set == set_size:
            set_no, us, them, in_set = set_no + 1, 0, 0, 0
            t += rng.randint(240, 420)
        seq += 1
        tt = t
        for r in ch:
            r.update(match_id=match_id, set_no=set_no, score_us=us, score_them=them, video_seconds=tt, rally_seq=seq)
            tt += rng.randint(0, 6)
        t = tt + rng.randint(20, 90)
        if rng.random() < .5:
            us += 1
        else:
            them += 1
        in_set += 1
    return rows


def generate(seed: int = DEFAULT_SEED, n_rows: int = DEFAULT_ROWS) -> Dict[str, List[Dict]]:
    """合成データを作る。DB には触れない。戻り値は {"matches", "roster", "stats", "excluded"}（辞書のリスト）。"""
    if n_rows < MIN_ROWS:
        raise ValueError(f"n_rows は {MIN_ROWS} 以上にしてください（全 enum 値を含めるために必要な行数）")
    rng = random.Random(seed)                                # グローバルの乱数状態は使わない
    ctx = _Ctx(rng)
    specs = _coverage_specs() + [_random_spec(rng) for _ in range(n_rows - MIN_ROWS)]
    rng.shuffle(specs)
    rows = [fn(rng, ctx, mode, f) for fn, mode, f in specs]
    cut = int(len(rows) * 0.6)
    stats = _assemble_match(rng, MATCHES[0][0], rows[:cut]) + _assemble_match(rng, MATCHES[1][0], rows[cut:])
    # 足切り（8 近傍の外に落ちたノータッチ dig）の退避先の例。既存のラリーの位置に付ける。
    excluded = []
    for src in (stats[0], stats[1]):
        r = _dig(rng, ctx, "none", {"land": "far"})
        for k in ("match_id", "set_no", "score_us", "score_them", "video_seconds", "rally_seq"):
            r[k] = src[k]
        r["excluded_reason"] = "サンプル: 落下位置が 8 近傍の外（足切り）"
        excluded.append(r)
    matches = [{"match_id": m, "season": SEASON, "team": TEAM, "opponent": opp, "date": date, "subject_no": SUBJECT_NO}
               for m, opp, date in MATCHES]
    return {"matches": matches, "roster": _roster(), "stats": stats, "excluded": excluded}


def populate(store, data: Dict[str, List[Dict]]) -> None:
    """生成したデータを、空の SqliteStore に書き込む（1つの単位。失敗すれば全体を取り消す）。"""
    with store.transaction():
        for m in data["matches"]:
            store.add_match(m["match_id"], m["season"], m["team"], m["opponent"], m["date"], m["subject_no"])
        for r in data["roster"]:
            store.set_roster(r["team"], r["number"], position=r["position"], family_name=r["family_name"],
                             given_name=r["given_name"], note=r["note"])
        store.insert_many(data["stats"])
        store.insert_many(data["excluded"], "stats_excluded")


def validate(data: Dict[str, List[Dict]]):
    """メモリ上の DB に書き込み、check_data.check の指摘（ERROR・WARN・INFO）を返す。"""
    import check_data as CD
    from store import SqliteStore
    with SqliteStore(":memory:") as s:
        populate(s, data)
        return CD.check(CD.load_rows(s))


def export_csv(store, out_dir) -> List[Path]:
    """matches / roster / stats（v_stats の形）を CSV に出力する（UTF-8 BOM 付き。既存のファイルがあれば FileExistsError）。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    tables = {"matches.csv": store.list_matches(), "roster.csv": store.get_roster(),
              "stats.csv": store.query("SELECT * FROM v_stats ORDER BY id")}
    paths = []
    for name, rows in tables.items():
        p = out_dir / name
        with open(p, "x", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        paths.append(p)
    return paths


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="合成データ（サンプル）の生成。既存の DB は上書きしない")
    ap.add_argument("--db", default=str(DEFAULT_DB), help="出力する DB（既定: data/sample.sqlite3。存在すれば中止）")
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED, help=f"乱数の seed（既定: {DEFAULT_SEED}）")
    ap.add_argument("--rows", type=int, default=DEFAULT_ROWS, help=f"stats の行数（既定: {DEFAULT_ROWS}、最小: {MIN_ROWS}）")
    ap.add_argument("--csv-dir", help="CSV の出力先フォルダ（省略すると出力しない）")
    args = ap.parse_args(argv)
    db = Path(args.db)
    if db.exists():
        print(f"出力先が既に存在します（上書きしません）: {db}")
        return 2
    if args.csv_dir and any((Path(args.csv_dir) / n).exists() for n in ("matches.csv", "roster.csv", "stats.csv")):
        print(f"CSV の出力先に既存のファイルがあります（上書きしません）: {args.csv_dir}")
        return 2
    try:
        data = generate(args.seed, args.rows)
    except ValueError as e:
        print(e)
        return 2
    bad = [i for i in validate(data) if i[0] in ("ERROR", "WARN")]
    if bad:                                                  # 生成側の不具合。DB は作らない
        print(f"生成したデータが check_data の検査に通りません（{len(bad)}件）: {bad[:5]}")
        return 1
    from store import SqliteStore
    with SqliteStore(db) as s:
        populate(s, data)
        paths = export_csv(s, args.csv_dir) if args.csv_dir else []
    print(f"作成しました: {db}（seed={args.seed}、stats {len(data['stats'])}行、除外 {len(data['excluded'])}行）")
    for p in paths:
        print(f"  CSV: {p}")
    return 0


if __name__ == "__main__":
    from console import safe_stdio
    safe_stdio()
    sys.exit(main())
