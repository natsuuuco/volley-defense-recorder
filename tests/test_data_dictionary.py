"""データ辞書（docs/data_dictionary.md）と、定義表・スキーマの乖離を検出する。"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import gen_data_dictionary as GD  # noqa: E402
from store import SqliteStore, StoreError  # noqa: E402


def _base_row():
    return {"match_id": "SAMPLE-1", "set_no": 1, "score_us": 0, "score_them": 0,
            "action_type": "cover", "video_seconds": 0, "rally_seq": 1}


@pytest.fixture
def store():
    with SqliteStore() as s:
        s.add_match("SAMPLE-1", "2026-27", "team_a", "team_b", "2026-01-01", subject_no=1)
        yield s


def test_committed_dictionary_is_up_to_date():
    text = GD.DEFAULT_OUT.read_text(encoding="utf-8")
    assert text == GD.render(), "python src/gen_data_dictionary.py --apply で再生成してください"


def test_every_column_has_description():
    cols, _, view = GD._schema_info()
    desc = GD.descriptions()
    names = {c[1] for t in GD.TABLES for c in cols[t]}
    assert not {n for n in names if not str(desc.get(n, "")).strip()}
    assert len(view) == len(set(view))


def test_documented_domain_matches_db_constraints(store):
    """辞書に書く値域の内側は保存でき、外側は DB が拒否する。"""
    cols, _, _ = GD._schema_info()
    checked = 0
    for name in [c[1] for c in cols["stats"]]:
        d = GD.domain(name)
        if d is None or d[0] == "text":
            continue
        kind, values, has_none = d
        if kind == "enum":
            good = [int(v) if v.isdigit() else v for v in values]
            bad = ["__invalid__"]
        elif kind == "int":
            lo, hi = values
            good = [lo] + ([] if hi is None else [hi])
            bad = [lo - 1] + ([] if hi is None else [hi + 1])
        else:
            lo, hi = values
            good, bad = [lo, hi], [lo - 0.01, hi + 0.01]
        if has_none:
            good.append("none")
        else:
            bad.append("none")
        for v in good:
            store.insert({**_base_row(), name: v})
        for v in bad:
            with pytest.raises(StoreError):
                store.insert({**_base_row(), name: v})
        checked += 1
    assert checked >= 30


@pytest.mark.parametrize("column", ["set_no", "score_us", "score_them", "video_seconds", "rally_seq"])
def test_integer_columns_reject_decimals(store, column):
    with pytest.raises(StoreError):
        store.insert({**_base_row(), column: 1.5})


def test_apply_writes_and_default_does_not(tmp_path, monkeypatch):
    out = tmp_path / "dict.md"
    monkeypatch.setattr(GD, "BACKUP_DIR", tmp_path / "backup")
    assert GD.main(["--out", str(out)]) == 1
    assert not out.exists()
    assert GD.main(["--out", str(out), "--apply"]) == 0
    assert GD.main(["--out", str(out)]) == 0
    out.write_text("old", encoding="utf-8")
    assert GD.main(["--out", str(out), "--apply"]) == 0
    assert [p.read_text(encoding="utf-8") for p in (tmp_path / "backup").iterdir()] == ["old"]
