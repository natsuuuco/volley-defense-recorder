"""試合（matches）の入力検査（match_ops）の単体テスト。"""
import pytest

import match_ops as MO

OK = {"match_id": "SAMPLE-20260101", "season": "2026-27", "team": "team_a", "opponent": "team_b",
      "date": "2026-01-01", "subject_no": "20"}


def test_parse_new_match_ok_normalizes_values():
    m = MO.parse_new_match({**OK, "match_id": " SAMPLE-20260101 ", "opponent": " team_b ", "subject_no": 7})
    assert m == {"match_id": "SAMPLE-20260101", "season": "2026-27", "team": "team_a", "opponent": "team_b",
                 "date": "2026-01-01", "subject_no": 7}


@pytest.mark.parametrize("name", ["match_id", "season", "team", "opponent", "date", "subject_no"])
@pytest.mark.parametrize("blank", ["", "  ", None])
def test_new_match_requires_every_field(name, blank):
    with pytest.raises(ValueError):
        MO.parse_new_match({**OK, name: blank})


def test_missing_key_is_required_error():
    d = dict(OK)
    del d["season"]
    with pytest.raises(ValueError, match="season を入力"):
        MO.parse_new_match(d)


@pytest.mark.parametrize("v", ["a b", "日本", "x/y", "-abc", "_abc", "a" * 65, "M1;DROP"])
def test_match_id_rejects_unsafe_values(v):
    with pytest.raises(ValueError, match="match_id"):
        MO.parse_match_id(v)


@pytest.mark.parametrize("v", ["M1", "SAMPLE-20260101", "sample_1", "a" * 64, "9"])
def test_match_id_accepts(v):
    assert MO.parse_match_id(v) == v


@pytest.mark.parametrize("v", ["2026/01/01", "2026-1-1", "20260101", "2026-13-01", "2026-02-30", "abc", "2026-01-01 "[:-1] + "x"])
def test_date_rejects(v):
    with pytest.raises(ValueError, match="date"):
        MO.parse_date(v)


def test_date_accepts_leap_day_and_trims():
    assert MO.parse_date(" 2028-02-29 ") == "2028-02-29"
    with pytest.raises(ValueError):
        MO.parse_date("2027-02-29")


@pytest.mark.parametrize("v,expected", [("0", 0), ("20", 20), (99, 99), (" 7 ", 7)])
def test_subject_no_ok(v, expected):
    assert MO.parse_subject_no(v) == expected


@pytest.mark.parametrize("v", ["-1", "100", "abc", "1.5", ""])
def test_subject_no_rejects(v):
    with pytest.raises(ValueError):
        MO.parse_subject_no(v)


def test_changes_only_include_given_editable_fields():
    assert MO.parse_match_changes({"match_id": "M1", "opponent": "team_c"}) == {"opponent": "team_c"}
    assert MO.parse_match_changes({"date": "2026-02-02", "subject_no": "5", "opponent": None}) == {"date": "2026-02-02", "subject_no": 5}


def test_changes_ignore_non_editable_fields():
    with pytest.raises(ValueError, match="訂正する項目がありません"):
        MO.parse_match_changes({"match_id": "M1", "season": "x", "team": "y"})


@pytest.mark.parametrize("d", [{"opponent": ""}, {"date": "bad"}, {"subject_no": "x"}, {"opponent": "  "}])
def test_changes_reject_blank_or_invalid(d):
    with pytest.raises(ValueError):
        MO.parse_match_changes(d)


def test_editable_fields_exclude_match_id_season_team():
    assert set(MO.EDITABLE) == {"opponent", "date", "subject_no"}
