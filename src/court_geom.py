"""座標→Zone/Sub/area/ext の判定（サーバーと再計算スクリプトで共通）。

座標系（自コート＝守備側コート）
  x: 0〜1 = 守備側がネットに向かって立ったときの 左→右（Zone 4/5側が0、Zone 2/1側が1）
  y: 0〜1 = ネット→エンドライン（0=ネット, 1=エンドライン）
  1.0 = 9m（x,yとも）。コート外は 0〜1 の外側の値（例: x=-0.111 は左サイドライン外1m）
  ラインはコートに含む（x,y が 0 または 1 ちょうどはコート内）

Zone配置（一般的な配置）: ネット側(y<0.5)= 4,3,2（左→右）/ バック側(y>=0.5)= 5,6,1（左→右）
Sub: 各Zone内を3x3に分割。行はネット側が1段目（1,2,3 / 4,5,6 / 7,8,9）。「コート位置」シートと同一。

コート外
  area: 左右のみ外=outside_left/right, 奥(エンド側)のみ外=outside_back, ネット側(y<0)のみ外=outside_front,
        左右と前後の両方が外=outside_corner
  ext : 自コート矩形からの最短距離 d(m) で level1: d<=L1, level2: d<=L2, level3: それ以上（L1,L2は設定）
        outside_front は「ネット面からの距離」（相手コート内も含む）。相手コート側の深い位置は level3 になる。
"""
import json, math
from pathlib import Path

COURT_M = 9.0
DEFAULT_SETTINGS = {"ext_level1_max_m": 1.0, "ext_level2_max_m": 3.0}


def load_settings(base):
    s = dict(DEFAULT_SETTINGS)
    p = Path(base) / "position_settings.json"
    if p.exists():
        try:
            s.update({k: float(v) for k, v in json.loads(p.read_text(encoding="utf-8")).items() if k in s})
        except Exception:
            pass
    return s


def save_settings(base, s):
    out = {k: float(s[k]) for k in DEFAULT_SETTINGS}
    if not (0 < out["ext_level1_max_m"] < out["ext_level2_max_m"]):
        raise ValueError("閾値は 0 < level1上限 < level2上限 としてください。")
    Path(base).mkdir(parents=True, exist_ok=True)
    (Path(base) / "position_settings.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def classify(x, y, st=None):
    st = st or DEFAULT_SETTINGS
    x, y = float(x), float(y)
    if 0 <= x <= 1 and 0 <= y <= 1:
        col = min(2, int(x * 3))
        zone = ([4, 3, 2] if y < .5 else [5, 6, 1])[col]
        local_y = y / .5 if y < .5 else (y - .5) / .5
        sub_row = min(2, int(local_y * 3))
        sub_col = min(2, int((x * 3 - col) * 3))
        return {"inside": True, "zone": zone, "sub": sub_row * 3 + sub_col + 1,
                "area": "court", "ext": "none", "dist_m": 0.0}
    lat = x < 0 or x > 1
    lon = y < 0 or y > 1
    if lat and lon:
        area = "outside_corner"
    elif lat:
        area = "outside_left" if x < 0 else "outside_right"
    else:
        area = "outside_front" if y < 0 else "outside_back"
    d = math.hypot(max(-x, x - 1, 0) * COURT_M, max(-y, y - 1, 0) * COURT_M)
    ext = "level1" if d <= st["ext_level1_max_m"] else ("level2" if d <= st["ext_level2_max_m"] else "level3")
    return {"inside": False, "zone": "none", "sub": "none", "area": area, "ext": ext, "dist_m": round(d, 3)}


def layout_cells():
    """コート図に描くZone/Subラベル位置（classifyと同じ関数から生成して不一致を防ぐ）"""
    cells = []
    for half in (0, 1):
        for col in range(3):
            for sr in range(3):
                for sc in range(3):
                    x = (col + (sc + .5) / 3) / 3
                    y = half * .5 + ((sr + .5) / 3) * .5
                    c = classify(x, y)
                    cells.append({"x": x, "y": y, "zone": c["zone"], "sub": c["sub"]})
    return cells
