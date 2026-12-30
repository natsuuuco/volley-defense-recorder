"""fields の単体テスト: 項目定義表（field_matrix.json）の整合、値の変換、cover_status の自動算出。

対象選手の値（現在は subject）は、定義表（set の toucher の固定値）から取得する。
値を変更しても、定義表と autofill の記述が一致していれば、テストは書き換え不要。
"""
import re

import pytest

import fields as FD

KINDS = {"text", "int", "int_or_none", "enum"}
RULE_RE = re.compile(r"^(R|O|N|-|AUTO|F:.+)$")

_r = FD.rule("toucher", "set")
assert _r.startswith("F:"), "set の toucher は F:<対象選手の値> の固定値である前提"
SUBJECT = _r[2:]

ALL_FIELDS = FD.MATRIX["fields"]
PAIRS = [(f["name"], at) for f in ALL_FIELDS for at in FD.TYPES]

# ---------- 定義表の整合 ----------


def test_field_names_are_unique():
    names = [f["name"] for f in ALL_FIELDS]
    assert len(names) == len(set(names))


@pytest.mark.parametrize("f", ALL_FIELDS, ids=[f["name"] for f in ALL_FIELDS])
def test_field_definition_is_well_formed(f):
    assert f["kind"] in KINDS
    assert set(f["rules"]) <= set(FD.TYPES)
    if f["kind"] == "enum":
        assert f["values"], "enum には値が必要"
        assert all(isinstance(v, str) for v in f["values"])
        assert len(f["values"]) == len(set(f["values"]))
    if "min" in f and "max" in f:
        assert f["min"] <= f["max"]
    for at, r in f["rules"].items():
        assert RULE_RE.match(r), f"{f['name']}/{at}: 不明な規則 {r!r}"
        if r.startswith("F:") and f["kind"] == "enum":
            assert r[2:] in f["values"], f"{f['name']}/{at}: 固定値が値域にない"


def test_by_name_covers_all_fields():
    assert set(FD.BY_NAME) == {f["name"] for f in ALL_FIELDS}


# ---------- rule / applicable / fixed_value ----------


def test_rule_returns_dash_for_missing_action():
    assert FD.rule(ALL_FIELDS[0]["name"], "no_such_action") == "-"


@pytest.mark.parametrize("at", FD.TYPES)
def test_applicable_excludes_only_dash(at):
    got = [f["name"] for f in FD.applicable(at)]
    expected = [f["name"] for f in ALL_FIELDS if f["rules"].get(at, "-") != "-"]
    assert got == expected


@pytest.mark.parametrize("name,at", PAIRS)
def test_fixed_value_follows_rule(name, at):
    f = FD.BY_NAME[name]
    r = FD.rule(name, at)
    got = FD.fixed_value(f, at)
    if r == "N":
        assert got == "none"
    elif r.startswith("F:"):
        assert got == r[2:]
    else:
        assert got is None


# ---------- convert（定義表に依存しない合成項目で検証） ----------

F_TEXT = {"name": "t", "kind": "text"}
F_INT = {"name": "n", "kind": "int", "min": 1, "max": 20}
F_INT_DEFAULT = {"name": "d", "kind": "int"}                       # min/max 省略 → 0〜99
F_ION = {"name": "x", "kind": "int_or_none", "min": 0, "max": 99}
F_ENUM = {"name": "e", "kind": "enum", "values": ["a", "b"]}
F_CBC = {"name": "cover_block_count", "kind": "enum", "values": ["0", "1", "2", "3"]}


@pytest.mark.parametrize("f", [F_TEXT, F_INT, F_ION, F_ENUM])
@pytest.mark.parametrize("v", [None, "", "   ", "\t"])
def test_convert_empty_is_none(f, v):
    assert FD.convert(f, v) is None


def test_convert_text_strips_and_stringifies():
    assert FD.convert(F_TEXT, "  メモ ") == "メモ"
    assert FD.convert(F_TEXT, 5) == "5"


@pytest.mark.parametrize("v,expected", [("1", 1), (" 20 ", 20), (7, 7)])
def test_convert_int_ok(v, expected):
    assert FD.convert(F_INT, v) == expected


@pytest.mark.parametrize("v", ["0", "21", "-1"])
def test_convert_int_out_of_range(v):
    with pytest.raises(ValueError, match="範囲外"):
        FD.convert(F_INT, v)


@pytest.mark.parametrize("v", ["abc", "1.5", "x1"])
def test_convert_int_not_integer(v):
    with pytest.raises(ValueError, match="整数"):
        FD.convert(F_INT, v)


def test_convert_int_default_range_is_0_to_99():
    assert FD.convert(F_INT_DEFAULT, "0") == 0
    assert FD.convert(F_INT_DEFAULT, 0) == 0          # 0 を空として扱わない
    assert FD.convert(F_INT_DEFAULT, "99") == 99
    with pytest.raises(ValueError):
        FD.convert(F_INT_DEFAULT, "100")


def test_convert_int_or_none():
    assert FD.convert(F_ION, "none") == "none"
    assert FD.convert(F_ION, " none ") == "none"
    assert FD.convert(F_ION, "5") == 5
    assert FD.convert(F_ION, 0) == 0
    with pytest.raises(ValueError):
        FD.convert(F_ION, "abc")
    with pytest.raises(ValueError):
        FD.convert(F_ION, "100")


def test_convert_enum():
    assert FD.convert(F_ENUM, "a") == "a"
    assert FD.convert(F_ENUM, " b ") == "b"
    with pytest.raises(ValueError, match="不正"):
        FD.convert(F_ENUM, "c")


def test_convert_cover_block_count_returns_int():
    assert FD.convert(F_CBC, "2") == 2
    assert FD.convert(F_CBC, 2) == 2
    with pytest.raises(ValueError, match="不正"):
        FD.convert(F_CBC, "4")


def test_convert_unsupported_kind():
    f = {"name": "z", "kind": "zzz"}
    assert FD.convert(f, "") is None                   # 空は kind を見る前に None
    with pytest.raises(ValueError, match="未対応"):
        FD.convert(f, "1")


@pytest.mark.parametrize("f", [f for f in ALL_FIELDS if f["kind"] == "enum"],
                         ids=[f["name"] for f in ALL_FIELDS if f["kind"] == "enum"])
def test_every_enum_value_in_matrix_converts(f):
    for v in f["values"]:
        want = int(v) if f["name"] == "cover_block_count" and v.isdigit() else v
        assert FD.convert(f, v) == want


# ---------- autofill（cover_status の自動算出） ----------


@pytest.mark.parametrize("vals,expected", [
    ({"cover_ready": "none"}, {"cover_status": "none"}),
    ({"cover_ready": "none", "toucher": SUBJECT}, {"cover_status": "none"}),
    ({"cover_ready": "ready", "toucher": SUBJECT}, {"cover_status": "actual"}),
    ({"cover_ready": "moving", "toucher": SUBJECT}, {"cover_status": "actual"}),
    ({"cover_ready": "ready", "toucher": SUBJECT, "evaluation": "+"}, {"cover_status": "actual"}),
])
def test_autofill_cover_basic(vals, expected):
    assert FD.autofill("cover", vals) == expected


@pytest.mark.parametrize("toucher", ["teammate", "none", "unclear"])
@pytest.mark.parametrize("ready", ["ready", "moving"])
@pytest.mark.parametrize("evaluation", [None, ""])
def test_autofill_prepared_only_sets_evaluation_none(toucher, ready, evaluation):
    vals = {"cover_ready": ready, "toucher": toucher, "evaluation": evaluation}
    assert FD.autofill("cover", vals) == {"cover_status": "prepared_only", "evaluation": "none"}


def test_autofill_prepared_only_without_evaluation_key():
    out = FD.autofill("cover", {"cover_ready": "ready", "toucher": "teammate"})
    assert out == {"cover_status": "prepared_only", "evaluation": "none"}


def test_autofill_prepared_only_keeps_existing_evaluation():
    out = FD.autofill("cover", {"cover_ready": "ready", "toucher": "teammate", "evaluation": "+"})
    assert out == {"cover_status": "prepared_only"}


@pytest.mark.parametrize("vals", [
    {},
    {"cover_ready": "ready"},                 # toucher 未入力 → 判定しない
    {"cover_ready": "moving"},
    {"toucher": SUBJECT},                      # cover_ready 未入力
    {"cover_ready": None, "toucher": SUBJECT},
    {"cover_ready": "ready", "toucher": ""},
])
def test_autofill_cover_incomplete_returns_empty(vals):
    assert FD.autofill("cover", vals) == {}


@pytest.mark.parametrize("at", [t for t in FD.TYPES if t != "cover"])
def test_autofill_other_actions_return_empty(at):
    vals = {"cover_ready": "ready", "toucher": SUBJECT}
    assert FD.autofill(at, vals) == {}


def test_autofill_outputs_are_valid_per_matrix():
    """autofill が返す項目・値は、定義表の項目・値域・規則と一致する（コードと定義表の食い違いの検出）。"""
    assert FD.rule("cover_status", "cover") == "AUTO"
    samples = [
        {"cover_ready": "none"},
        {"cover_ready": "ready", "toucher": SUBJECT},
        {"cover_ready": "ready", "toucher": "teammate"},
    ]
    for vals in samples:
        for k, v in FD.autofill("cover", vals).items():
            assert k in FD.BY_NAME
            assert FD.rule(k, "cover") != "-"
            assert FD.convert(FD.BY_NAME[k], v) == v


# ---------- 0.4.0: display_order / conditional_rules ----------

CONDS = FD.MATRIX.get("conditional_rules", [])


def test_display_order_names_are_known_and_unique():
    order = FD.MATRIX["display_order"]            # 配列に無い項目は末尾に表示される（定義表の note）
    assert len(order) == len(set(order))
    assert set(order) <= set(FD.BY_NAME)


@pytest.mark.parametrize("cr", CONDS)
def test_conditional_rule_is_consistent_with_matrix(cr):
    cond, setv = cr["if"], cr["set"]
    at = cond["action_type"]
    assert at in FD.TYPES
    for k, x in cond.items():
        if k != "action_type":
            f = FD.BY_NAME[k]
            assert f["kind"] != "enum" or x in f["values"]
    for k, x in setv.items():
        assert FD.rule(k, at) != "-", f"{k} は {at} で対象外"
        assert FD.convert(FD.BY_NAME[k], x) == x


@pytest.mark.parametrize("cr", CONDS)
def test_conditional_rule_applies_only_when_condition_holds(cr):
    cond, setv = cr["if"], cr["set"]
    at = cond["action_type"]
    vals = {k: x for k, x in cond.items() if k != "action_type"}
    out = FD.autofill(at, vals)
    for k, x in setv.items():
        assert out.get(k) == x
    for k, x in vals.items():                          # 条件の値を別の値にすると適用されない
        f = FD.BY_NAME[k]
        other = next(v for v in f["values"] if v != x)
        changed = dict(vals, **{k: other})
        assert not set(setv) & set(FD.autofill(at, changed))
    for other_at in FD.TYPES:                          # 別の action_type では適用されない
        if other_at != at:
            assert not set(setv) & set(FD.autofill(other_at, vals))


def test_autofill_combines_cover_status_and_conditional_rule():
    out = FD.autofill("cover", {"cover_ready": "ready", "toucher": SUBJECT, "result": "point"})
    assert out["cover_status"] == "actual"
    for cr in CONDS:
        if cr["if"].get("action_type") == "cover" and cr["if"].get("result") == "point":
            assert all(out[k] == x for k, x in cr["set"].items())
