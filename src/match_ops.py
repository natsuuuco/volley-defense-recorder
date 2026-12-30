"""試合（matches）の入力検査。画面・HTTP から独立した純関数（単体テストできる）。

  parse_new_match(d)      … 新規登録の入力 → store.add_match に渡す辞書（6項目）
  parse_match_changes(d)  … 訂正の入力 → store.update_match に渡す辞書（訂正できる項目のみ）

match_id は変更不可。season / team はロスター（team と背番号）との結び付きがあるため、訂正の対象外。
"""
import re
from datetime import datetime

import record_ops as RO
import schema as S

EDITABLE = ("opponent", "date", "subject_no")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-]{0,63}")
LABELS = {"match_id": "match_id", "season": "season", "team": "team", "opponent": "opponent", "date": "date",
          "subject_no": "対象選手の背番号"}


def _text(d: dict, name: str) -> str:
    v = d.get(name)
    s = "" if v is None else str(v).strip()
    if not s:
        raise ValueError(f"{LABELS[name]} を入力してください。")
    return s


def parse_match_id(v) -> str:
    s = "" if v is None else str(v).strip()
    if not s:
        raise ValueError("match_id を入力してください。")
    if not _ID.fullmatch(s):
        raise ValueError(f"match_id は半角の英数字・ハイフン・アンダースコアで、64文字以内にしてください: '{s}'")
    return s


def parse_date(v) -> str:
    s = "" if v is None else str(v).strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        raise ValueError(f"date は YYYY-MM-DD の形式で入力してください: '{s}'")
    try:
        datetime.strptime(s, "%Y-%m-%d")
    except ValueError:
        raise ValueError(f"date が存在しない日付です: '{s}'")
    return s


def parse_subject_no(v) -> int:
    lo, hi = S.JERSEY_RANGE
    return RO.to_int(v, LABELS["subject_no"], lo, hi)


def parse_new_match(d: dict) -> dict:
    return {"match_id": parse_match_id(d.get("match_id")), "season": _text(d, "season"), "team": _text(d, "team"),
            "opponent": _text(d, "opponent"), "date": parse_date(d.get("date")),
            "subject_no": parse_subject_no(d.get("subject_no"))}


def parse_match_changes(d: dict) -> dict:
    """訂正の入力。指定された（None でない）項目だけを検査して返す。空欄の指定はエラー（空にはできない）。"""
    out = {}
    for k in EDITABLE:
        if d.get(k) is None:
            continue
        out[k] = {"opponent": lambda: _text(d, "opponent"), "date": lambda: parse_date(d.get("date")),
                  "subject_no": lambda: parse_subject_no(d.get("subject_no"))}[k]()
    if not out:
        raise ValueError("訂正する項目がありません（opponent / date / 対象選手の背番号）。")
    return out
