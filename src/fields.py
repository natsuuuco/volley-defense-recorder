"""項目定義表(field_matrix.json)の読込・変換・自動算出。サーバーと移行スクリプトで共通。"""
import json
from pathlib import Path

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
def _config(name):
    """config/ を優先し、無ければこのファイルと同じフォルダを探す（平らに置いても動く）。どちらにも無ければ config/ を返す。"""
    for d in (ROOT / "config", BASE):
        if (d / name).exists():
            return d / name
    return (ROOT / "config" if (ROOT / "config").is_dir() else BASE) / name


MATRIX = json.loads(_config("field_matrix.json").read_text(encoding="utf-8"))
TYPES = [t["name"] for t in MATRIX["types"]]
BY_NAME = {f["name"]: f for f in MATRIX["fields"]}


def rule(name, at):
    return BY_NAME[name]["rules"].get(at, "-")


def applicable(at):
    """そのaction_typeで書込み対象になる項目（R/O/N/AUTO/F:*）"""
    return [f for f in MATRIX["fields"] if rule(f["name"], at) != "-"]


def fixed_value(f, at):
    r = rule(f["name"], at)
    if r == "N":
        return "none"
    if r.startswith("F:"):
        return r[2:]
    return None


def convert(f, v):
    """画面/APIの値 → Excelに書く値。空は None。"""
    if v is None:
        return None
    if isinstance(v, str):
        v = v.strip()
    if v == "":
        return None
    k = f["kind"]
    if k == "text":
        return str(v)
    if k == "int":
        n = _int(f, v)
        return n
    if k == "int_or_none":
        return "none" if str(v) == "none" else _int(f, v)
    if k == "enum":
        if str(v) not in f["values"]:
            raise ValueError(f"{f['name']} の値が不正です: '{v}'（{ '/'.join(f['values']) }）")
        s = str(v)
        return int(s) if f["name"] == "cover_block_count" and s.isdigit() else s
    raise ValueError("未対応の kind: " + k)


def _int(f, v):
    try:
        n = int(str(v).strip())
    except Exception:
        raise ValueError(f"{f['name']} は整数で入力してください: '{v}'")
    if n < f.get("min", 0) or n > f.get("max", 99):
        raise ValueError(f"{f['name']} の範囲外です: {n}")
    return n


def autofill(at, vals):
    """vals: {項目名: 値(Excelに入っている型)}。自動算出できる項目だけ返す。"""
    out = {}
    if at == "cover":
        ready, t = vals.get("cover_ready"), vals.get("toucher")
        status = None
        if ready == "none":
            status = "none"
        elif ready in ("ready", "moving") and t:
            status = "actual" if t == "subject" else "prepared_only"
        if status:
            out["cover_status"] = status
            if status == "prepared_only" and vals.get("evaluation") in (None, ""):
                out["evaluation"] = "none"
    # 条件付き固定値（field_matrix.json の conditional_rules。例: cover で result=point → ball_trajectory=none）
    for cr in MATRIX.get("conditional_rules", []):
        c = cr["if"]
        if c.get("action_type") == at and all(vals.get(k) == x for k, x in c.items() if k != "action_type"):
            out.update(cr["set"])
    return out
