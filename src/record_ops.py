"""記録操作の純関数（辞書ベース）。Excel のセルにも DB にも触れない。

recorder の HTTP 処理は、次の順で使う（#7a で SqliteStore に付け替える）。

  新規（START 確定）   plan = plan_start(d, settings)
                       warnings = start_warnings(plan.values, store.find({"match_id": ...}))   # 追加前の既存行と比較
                       row_id = store.insert(plan.values)
  位置の上書き         plan = plan_edit(row, kind, d, settings);   store.update(row["id"], plan.values)
  詳細項目の更新       changes = plan_update_fields(row, d);        store.update(row["id"], changes)
  画面への応答         record_view(row) / recent_view(row) / candidate_view(row)
  位置ログ             log_values(...) が CSV の1行（LOG_COLS の順）を返す

row は DB の列名の辞書（set_no、video_seconds。SqliteStore.get / find の戻り値）。
値の検査は ValueError。書込み用の辞書は、そのまま SqliteStore.insert / update に渡せる
（None は空欄＝未確認。none は文字列の "none"＝該当なし）。
"""
import re
from typing import NamedTuple, Optional

import court_geom as G
import fields as FD
import schema as S

XY_LIMIT = S.XY_LIMIT
NONE_CL = {"zone": "none", "sub": "none", "area": "none", "ext": "none", "dist_m": ""}
_GROUPS = {g.key: g for g in S.POSITION_GROUPS}


class Plan(NamedTuple):
    values: dict               # START: 追加する行全体 / 位置の上書き: 更新する列だけ
    x: Optional[float]
    y: Optional[float]
    cl: dict                   # 位置の判定結果（zone / sub / area / ext / dist_m）。位置なしは NONE_CL


# ---------- 値の変換 ----------

def parse_seconds(s):
    """'0:42:57' / '42:57' → 秒（整数）。全角可。"""
    s = (s or "").strip().translate(str.maketrans("：０１２３４５６７８９", ":0123456789"))
    if not re.fullmatch(r"\d{1,2}(:\d{1,2}){1,2}", s):
        raise ValueError(f"video_timestamp の形式が不正です: '{s}'（例 0:42:57 / 42:57）")
    nums = [int(p) for p in s.split(":")]
    h, m, sec = (nums if len(nums) == 3 else [0] + nums)
    if h > 23 or m > 59 or sec > 59:
        raise ValueError(f"video_timestamp の値が範囲外です: '{s}'")
    return h * 3600 + m * 60 + sec


def fmt_seconds(n):
    """秒 → 'h:mm:ss'。None は空文字（DB の v_stats.video_timestamp と同じ書式）。"""
    if n is None:
        return ""
    if isinstance(n, bool) or not isinstance(n, int):
        return str(n)
    return f"{n // 3600}:{n % 3600 // 60:02d}:{n % 60:02d}"


def to_int(v, name, lo=None, hi=None):
    try:
        n = int(str(v).strip())
    except Exception:
        raise ValueError(f"{name} は整数で入力してください: '{v}'")
    if (lo is not None and n < lo) or (hi is not None and n > hi):
        raise ValueError(f"{name} の範囲外です: {n}")
    return n


def scores(d):
    """score_us / score_them。未入力（None・空文字）は None、整数の 0 は 0。"""
    out = {}
    for k in ("score_us", "score_them"):
        v = d.get(k)
        v = "" if v is None else str(v).strip()
        out[k] = to_int(v, k, *S.SCORE_RANGE) if v else None
    return out


def check_xy(x, y):
    if not (XY_LIMIT[0] <= x <= XY_LIMIT[1] and XY_LIMIT[0] <= y <= XY_LIMIT[1]):
        raise ValueError(f"X/Y が想定範囲外です（x={x:.3f}, y={y:.3f}）。校正または基準点を確認してください。")


def _blank(v):
    return v is None or v == ""


# ---------- 位置 ----------

def _group(kind):
    if kind not in _GROUPS:
        raise ValueError("position_type が不正です。")
    return _GROUPS[kind]


def position_changes(kind, x, y, cl):
    """座標と判定結果 → 位置の列の辞書。area / ext は、その位置の種類が持つ場合のみ。"""
    g = _group(kind)
    out = {g.prefix + "_zone": cl["zone"], g.prefix + "_sub": cl["sub"]}
    if g.has_area:
        out[g.prefix + "_area"] = cl["area"]
        out[g.prefix + "_ext"] = cl["ext"]
    out[g.prefix + "_x"] = round(x, 5)
    out[g.prefix + "_y"] = round(y, 5)
    return out


def none_position_changes(kind):
    """該当なし（touch / land）: zone / sub / area / ext は none、x / y は空欄。START には使えない。"""
    g = _group(kind)
    if kind == "start":
        raise ValueError("START位置を none にはできません。位置が確定できない場合は「位置なしで保存」を使ってください。")
    out = {g.prefix + "_zone": "none", g.prefix + "_sub": "none"}
    if g.has_area:
        out[g.prefix + "_area"] = "none"
        out[g.prefix + "_ext"] = "none"
    out[g.prefix + "_x"] = None
    out[g.prefix + "_y"] = None
    return out


def position_update(kind, d, settings):
    """画面の入力（position / position_none）→ (列の辞書, x, y, 判定結果)。"""
    _group(kind)
    if d.get("position_none"):
        return none_position_changes(kind), None, None, NONE_CL
    p = d.get("position")
    if not p:
        raise ValueError("位置が指定されていません。")
    x, y = float(p["x"]), float(p["y"])
    check_xy(x, y)
    cl = G.classify(x, y, settings)
    return position_changes(kind, x, y, cl), x, y, cl


# ---------- 項目（定義表に従う） ----------

def field_changes(row, at, fields, creating=False):
    """項目定義表（field_matrix.json）に従い、書き込む列の辞書を返す（row は変更しない）。

    入力項目（R / O）は fields にあるものだけ、固定値（N / F:*）は常に、自動算出（cover_status、
    条件付き固定値）も反映する。creating のときは review_flag の空欄を none にする。
    対象選手以外の処理（toucher が teammate / none）は touch_pos を、対象選手の触球後に同チームの
    次の選手が触れた場合は land を、それぞれ none にする（その位置が未入力のときのみ）。
    """
    if at not in FD.TYPES:
        raise ValueError(f"action_type が不正です: '{at}'（{'/'.join(FD.TYPES)}）")
    ch = {}
    for f in FD.MATRIX["fields"]:
        name, r = f["name"], FD.rule(f["name"], at)
        if r in ("R", "O"):
            if fields and name in fields:
                ch[name] = FD.convert(f, fields[name])
        elif r == "N" or r.startswith("F:"):
            ch[name] = FD.fixed_value(f, at)
    cur = {**row, **ch}
    if creating and _blank(cur.get("review_flag")):
        ch["review_flag"] = cur["review_flag"] = "none"
    auto = FD.autofill(at, {f["name"]: cur.get(f["name"]) for f in FD.MATRIX["fields"]})
    ch.update(auto)
    cur.update(auto)

    def unset(kind):
        g = _GROUPS[kind]
        return _blank(cur.get(g.prefix + "_zone")) and (not g.has_area or _blank(cur.get(g.prefix + "_area")))
    if FD.MATRIX["positions"]["touch"].get(at) == "O":
        if cur.get("toucher") in ("teammate", "none") and unset("touch"):
            ch.update(none_position_changes("touch"))
    if FD.MATRIX["positions"]["land"].get(at) == "O":
        nt = cur.get("next_toucher")
        if cur.get("toucher") == "subject" and isinstance(nt, int) and not isinstance(nt, bool) and unset("land"):
            ch.update(none_position_changes("land"))
    return ch


# ---------- 操作の計画（検査と、書き込む値の組み立て） ----------

def new_row(d):
    """START の共通列（match_id、set_no、score、action_type、video_seconds、rally_seq）を検査して返す。"""
    at = d.get("action_type")
    if at not in FD.TYPES:
        raise ValueError("action_type が不正です。")
    match_id = (d.get("match_id") or "").strip()
    if not match_id:
        raise ValueError("match_id が必要です。")
    set_no = to_int(d.get("set"), "set", *S.SET_RANGE)
    rally = to_int(d.get("rally_seq"), "rally_seq", 1)
    ts = parse_seconds(d.get("timestamp"))
    sc = scores(d)
    if sc["score_us"] is None or sc["score_them"] is None:
        raise ValueError("score_us / score_them は必須です（当該プレー時点の得点）。")
    if not d.get("position") and not d.get("no_position"):
        raise ValueError("STARTの位置が必要です（位置が確定できない場合は「位置なしで保存」）。")
    return {"match_id": match_id, "set_no": set_no, "action_type": at, "score_us": sc["score_us"],
            "score_them": sc["score_them"], "video_seconds": ts, "rally_seq": rally}


def plan_start(d, settings):
    """START 確定: 追加する行全体を返す。season / team / opponent / date は matches が持つため、継承は不要。"""
    row = new_row(d)
    at = row["action_type"]
    row.update(field_changes(row, at, d.get("fields"), creating=True))
    if d.get("no_position"):
        x = y = None
        cl = NONE_CL
        if _blank(row.get("review_flag")) or row["review_flag"] == "none":
            row["review_flag"] = "uncertain"
    else:
        pos, x, y, cl = position_update("start", d, settings)
        row.update(pos)
    return Plan(row, x, y, cl)


def plan_edit(row, kind, d, settings):
    """既存行の位置（kind）を上書きする。fields が指定されていれば、詳細項目も同時に更新する。"""
    pos, x, y, cl = position_update(kind, d, settings)
    ch = dict(pos)
    if d.get("fields") is not None:
        ch.update(field_changes({**row, **pos}, row["action_type"], d["fields"], creating=False))
    return Plan(ch, x, y, cl)


def plan_update_fields(row, d):
    """詳細項目と score の更新（更新する列の辞書）。score は指定されたものだけ。"""
    ch = field_changes(row, row["action_type"], d.get("fields") or {}, creating=False)
    ch.update({k: v for k, v in scores(d).items() if v is not None})
    return ch


# ---------- 整合性の警告（START 保存時。保存は妨げない） ----------

def start_warnings(row, prior):
    """row と、同じ試合の追加前の既存行（古い順）を比較して、警告の一覧を返す。"""
    def tot(r):
        return (r.get("score_us") or 0) + (r.get("score_them") or 0)

    def lab(r):
        return f"id {r.get('id')}"
    mid, st, rs, ts = row.get("match_id"), row.get("set_no"), row.get("rally_seq"), row.get("video_seconds")
    us, th = row.get("score_us") or 0, row.get("score_them") or 0
    same = [r for r in prior if r.get("match_id") == mid]
    out = []
    for r in same:
        if r.get("rally_seq") == rs and (r.get("set_no"), tot(r)) != (st, tot(row)):
            out.append(f"rally_seq={rs} は {lab(r)} では別の得点（set {r.get('set_no')}、{r.get('score_us')}-{r.get('score_them')}）です")
            break
    for r in same:
        if r.get("set_no") == st and tot(r) == tot(row) and r.get("rally_seq") != rs:
            out.append(f"{lab(r)} は同じ得点（{r.get('score_us')}-{r.get('score_them')}）ですが rally_seq={r.get('rally_seq')} です（同一ラリーなら同じ番号）")
            break
    ins = [r for r in same if r.get("set_no") == st]
    if ins and (us < (ins[-1].get("score_us") or 0) or th < (ins[-1].get("score_them") or 0)):
        out.append(f"直前の同一セットの行（{lab(ins[-1])}、{ins[-1].get('score_us')}-{ins[-1].get('score_them')}）より得点が戻っています")
    if same and isinstance(ts, int) and isinstance(same[-1].get("video_seconds"), int) and ts < same[-1]["video_seconds"]:
        out.append(f"直前の行（{lab(same[-1])}、{fmt_seconds(same[-1]['video_seconds'])}）より video_timestamp が戻っています")
    return out


# ---------- 画面への応答 ----------

def view_position(row, kind):
    """位置（zone / sub / area / ext / x / y）。未記録なら None。"""
    g = _group(kind)
    z, x = row.get(g.prefix + "_zone"), row.get(g.prefix + "_x")
    a = row.get(g.prefix + "_area") if g.has_area else None
    if z is None and x is None and a is None:
        return None
    y = row.get(g.prefix + "_y")
    return {"zone": z, "sub": row.get(g.prefix + "_sub"), "area": a,
            "ext": row.get(g.prefix + "_ext") if g.has_area else None,
            "x": float(x) if x is not None else None, "y": float(y) if y is not None else None}


def view_fields(row):
    return {f["name"]: "" if row.get(f["name"]) is None else str(row[f["name"]]) for f in FD.MATRIX["fields"]}


def record_view(row):
    """編集中レコード（画面の current）。"""
    out = {"id": row["id"], "match_id": row.get("match_id"), "set": row.get("set_no"), "rally_seq": row.get("rally_seq"),
           "action_type": row.get("action_type"), "score_us": row.get("score_us"), "score_them": row.get("score_them"),
           "timestamp": fmt_seconds(row.get("video_seconds")), "fields": view_fields(row)}
    for g in S.POSITION_GROUPS:
        out[g.key] = view_position(row, g.key)
    return out


def recent_view(row):
    """直近の記録の一覧（画面の recent）。"""
    return {"id": row["id"], "match_id": row.get("match_id"), "set": row.get("set_no"), "rally_seq": row.get("rally_seq"),
            "action_type": row.get("action_type"), "spiker": row.get("spiker"), "evaluation": row.get("evaluation"),
            "result": row.get("result"), "timestamp": fmt_seconds(row.get("video_seconds")),
            "score_us": row.get("score_us"), "score_them": row.get("score_them")}


def candidate_view(row):
    """同じラリーの行の候補（画面の find_rows）。"""
    return {"id": row["id"], "action_type": row.get("action_type"), "timestamp": fmt_seconds(row.get("video_seconds")),
            "spiker": row.get("spiker"), "start_zone": row.get("start_pos_zone"),
            "touch_zone": row.get("touch_pos_zone"), "land_zone": row.get("ball_land_zone")}


# ---------- 位置ログ（CSV の1行） ----------

LOG_COLS = ["logged_at", "operation", "row_id", "match_id", "set", "rally_seq", "action_type", "video_timestamp",
            "position_type", "source", "method", "px", "py", "px1", "py1", "px2", "py2", "eye_x", "eye_y", "img_w", "img_h",
            "side", "profile", "calib_rms", "lens_k", "lens_cx", "lens_cy", "H", "refs", "x", "y", "zone", "sub", "area", "ext", "dist_m",
            "ext1_max_m", "ext2_max_m", "review_flag"]


def log_values(op, row, kind, x, y, cl, pix, settings, logged_at):
    """位置ログの1行（LOG_COLS の順）。row は変更後の行。logged_at は呼び出し側で決める（テストしやすくするため）。"""
    import json
    pix = pix or {}
    lens = pix.get("lens") or {}
    src = pix.get("source", "court")
    vals = {
        "logged_at": logged_at, "operation": op, "row_id": row.get("id"), "match_id": row.get("match_id"),
        "set": row.get("set_no"), "rally_seq": row.get("rally_seq"), "action_type": row.get("action_type"),
        "video_timestamp": fmt_seconds(row.get("video_seconds")), "position_type": kind, "source": src,
        "method": pix.get("method", "diagram" if src == "court" else ""),
        "px": pix.get("px", ""), "py": pix.get("py", ""), "px1": pix.get("px1", ""), "py1": pix.get("py1", ""),
        "px2": pix.get("px2", ""), "py2": pix.get("py2", ""), "eye_x": pix.get("eye_x", ""), "eye_y": pix.get("eye_y", ""),
        "img_w": pix.get("img_w", ""), "img_h": pix.get("img_h", ""), "side": pix.get("side", ""),
        "profile": pix.get("profile", ""), "calib_rms": pix.get("rms", ""),
        "lens_k": lens.get("k", ""), "lens_cx": lens.get("cx", ""), "lens_cy": lens.get("cy", ""),
        "H": json.dumps(pix.get("H"), ensure_ascii=False) if pix.get("H") else "",
        "refs": json.dumps(pix.get("refs"), ensure_ascii=False) if pix.get("refs") else "",
        "x": "" if x is None else round(x, 5), "y": "" if y is None else round(y, 5),
        "zone": cl["zone"], "sub": cl["sub"], "area": cl["area"], "ext": cl["ext"], "dist_m": cl["dist_m"],
        "ext1_max_m": settings["ext_level1_max_m"], "ext2_max_m": settings["ext_level2_max_m"],
        "review_flag": row.get("review_flag"),
    }
    return [vals[c] for c in LOG_COLS]
