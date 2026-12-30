"""目分量の1クリックと、両足2点の中点の差を position_log.csv から集計する（検証用）。

使い方: 同じ足元を「1クリック（目分量）→続けて両足2点（Shift+クリック2回）」の順で取ると、
2点モードの行に直前の1クリックの座標(eye_x, eye_y)が記録される。20点ほど溜めてから実行:
  python src/check_midpoint_error.py
出力: 差の分布(cm)と、Sub/Zoneが食い違う割合。1.0=9mとして換算。
"""
import csv, math, statistics
from pathlib import Path
import court_geom as G

rows = [r for r in csv.DictReader(open(Path(__file__).resolve().parent.parent / "data" / "position_log.csv", encoding="utf-8-sig"))
        if r["method"] == "two_point" and r["eye_x"] != "" and r["x"] != ""]
if not rows:
    raise SystemExit("比較できる記録がありません（1クリック→2点モードの順に取った行が必要です）。")
dx, dy, dd, sub_diff, zone_diff = [], [], [], 0, 0
for r in rows:
    ex, ey, x, y = float(r["eye_x"]), float(r["eye_y"]), float(r["x"]), float(r["y"])
    a, b = (x - ex) * 900, (y - ey) * 900          # cm（左右方向, 奥行方向）
    dx.append(abs(a)); dy.append(abs(b)); dd.append(math.hypot(a, b))
    c1, c2 = G.classify(ex, ey), G.classify(x, y)
    zone_diff += c1["zone"] != c2["zone"]
    sub_diff += (c1["zone"], c1["sub"]) != (c2["zone"], c2["sub"])
q = lambda v, p: sorted(v)[min(len(v) - 1, int(len(v) * p))]
print(f"件数 {len(rows)}")
print(f"差（距離） 平均 {statistics.mean(dd):.1f}cm / 中央値 {statistics.median(dd):.1f}cm / 90%点 {q(dd, .9):.1f}cm")
print(f"左右方向 平均 {statistics.mean(dx):.1f}cm / 奥行方向 平均 {statistics.mean(dy):.1f}cm")
print(f"Sub が食い違う割合 {sub_diff / len(rows):.0%} / Zone が食い違う割合 {zone_diff / len(rows):.0%}")
