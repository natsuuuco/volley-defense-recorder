"""generate_sample_data（合成データの生成）のテスト。"""
import random
import re

import pytest

import check_data as CD
import court_geom as G
import fields as FD
import generate_sample_data as GS
from store import SqliteStore

SEEDS = list(range(20)) + [GS.DEFAULT_SEED, 12345]
BAD_LEVELS = ("ERROR", "WARN")


@pytest.fixture(scope="module")
def data():
    return GS.generate(GS.DEFAULT_SEED)


def _present(rows, name):
    return {str(r[name]) for r in rows if r.get(name) is not None}


# ---------- 再現性 ----------


def test_same_seed_same_data():
    assert GS.generate(5) == GS.generate(5)


def test_different_seed_different_data():
    assert GS.generate(5)["stats"] != GS.generate(6)["stats"]


def test_global_random_state_is_not_used():
    random.seed(1)
    a = GS.generate(9)
    random.seed(2)
    assert GS.generate(9) == a


def test_too_few_rows_rejected():
    with pytest.raises(ValueError):
        GS.generate(1, GS.MIN_ROWS - 1)


def test_min_rows_works_and_is_clean():
    d = GS.generate(3, GS.MIN_ROWS)
    assert len(d["stats"]) == GS.MIN_ROWS
    assert not [i for i in GS.validate(d) if i[0] in BAD_LEVELS]


# ---------- check_data の検査 ----------


@pytest.mark.parametrize("seed", SEEDS)
def test_check_has_no_error_or_warn(seed):
    bad = [i for i in GS.validate(GS.generate(seed)) if i[0] in BAD_LEVELS]
    assert bad == []


# ---------- 網羅性 ----------


def test_all_action_types_present(data):
    assert {r["action_type"] for r in data["stats"]} == set(FD.TYPES)


def test_all_enum_values_present(data):
    for f in FD.MATRIX["fields"]:
        if f["kind"] == "enum":
            assert set(f["values"]) <= _present(data["stats"], f["name"]), f["name"]


def test_all_zone_sub_cells_present_at_start(data):
    cells = {(r["start_pos_zone"], r["start_pos_sub"]) for r in data["stats"]}
    assert cells == {(z, s) for z in range(1, 7) for s in range(1, 10)}


def test_all_areas_and_ext_present_in_touch_and_land(data):
    for prefix in ("touch_pos", "ball_land"):
        assert {"court", "outside_left", "outside_right", "outside_front", "outside_back", "outside_corner", "none"} \
            <= _present(data["stats"], prefix + "_area"), prefix
        assert {"none", "level1", "level2", "level3"} <= _present(data["stats"], prefix + "_ext"), prefix


def test_positions_match_court_geom(data):
    for r in data["stats"]:
        for prefix in ("start_pos", "touch_pos", "ball_land"):
            if r.get(prefix + "_x") is not None:
                c = G.classify(r[prefix + "_x"], r[prefix + "_y"])
                assert (r[prefix + "_zone"], r[prefix + "_sub"]) == (c["zone"], c["sub"])


def test_toucher_values_all_present_in_dig_cover_reception(data):
    for at in ("dig", "cover", "reception"):
        got = {r["toucher"] for r in data["stats"] if r["action_type"] == at}
        assert got == {"subject", "teammate", "unclear", "none"}, at


# ---------- 構造 ----------


def test_rally_seq_and_scores(data):
    for m in data["matches"]:
        rows = [r for r in data["stats"] if r["match_id"] == m["match_id"]]
        seqs = [r["rally_seq"] for r in rows]
        assert seqs == sorted(seqs) and sorted(set(seqs)) == list(range(1, max(seqs) + 1))
        assert all(1 <= r["set_no"] <= 5 for r in rows)
        secs = [r["video_seconds"] for r in rows]
        assert secs == sorted(secs)


def test_excluded_rows_fail_the_cutoff_check(data):
    assert data["excluded"]
    with SqliteStore(":memory:") as s:
        GS.populate(s, data)
        rows = s.find(table="stats_excluded")
        assert len(rows) == len(data["excluded"])
        assert all(r["excluded_reason"] for r in rows)
    # 除外行は、stats に入れると 8 近傍の外の WARN になる（＝足切り対象）
    with SqliteStore(":memory:") as s:
        s.add_match("M", "s", "t", "o", "2030-01-01", 7)
        for r in data["excluded"]:
            r = {k: v for k, v in r.items() if k != "excluded_reason"}
            r["match_id"] = "M"
            s.insert(r)
        titles = {t for lv, t, _ in CD.check(CD.load_rows(s)) if lv == "WARN"}
    assert any("8近傍" in t for t in titles)


def test_roster_and_numbers_are_consistent(data):
    by_team = {}
    for r in data["roster"]:
        by_team.setdefault(r["team"], set()).add(r["number"])
    m = data["matches"][0]
    assert m["subject_no"] in by_team[m["team"]]
    assert {m["opponent"] for m in data["matches"]} <= set(by_team)
    own = by_team[GS.TEAM]
    for r in data["stats"]:
        if isinstance(r.get("next_toucher"), int):
            assert r["next_toucher"] in own and r["next_toucher"] != GS.SUBJECT_NO
        if isinstance(r.get("spiker"), int):
            assert r["spiker"] in own | by_team[GS.OPPONENTS[0]]


def test_all_rows_are_written_to_the_db(data):
    with SqliteStore(":memory:") as s:
        GS.populate(s, data)
        assert s.count() == len(data["stats"])
        assert s.count(table="stats_excluded") == len(data["excluded"])
        assert s.subject("SAMPLE-0001")["position"] == "L"
        assert s.integrity_check()


# ---------- 実データを含まない ----------

NOTE_PATTERN = re.compile(r"^(\[resp:(self|shared)\]|\[resp:teammate\] \d+)?( ?" + re.escape(GS.NOTE_FLAG) + r")?$")


def test_free_text_is_limited_to_synthetic_vocabulary(data):
    """自由記述の列は、生成側が決めた文言だけ（実データの文言が混ざる余地がない）。"""
    for r in data["stats"]:
        assert r["notes"] is None or NOTE_PATTERN.match(r["notes"]), r["notes"]
    assert all(r["notes"] is None or NOTE_PATTERN.match(r["notes"]) for r in data["excluded"])
    assert {r["excluded_reason"] for r in data["excluded"]} == {"サンプル: 落下位置が 8 近傍の外（足切り）"}


def test_ids_teams_names_and_dates_are_synthetic(data):
    assert all(m["match_id"].startswith("SAMPLE-") for m in data["matches"])
    assert all(m["team"].startswith("example") and m["opponent"].startswith("example") for m in data["matches"])
    assert all(m["season"] == GS.SEASON and m["date"].startswith("2030-") for m in data["matches"])
    assert all(r["team"].startswith("example") and r["family_name"] == "Sample"
               and r["given_name"].startswith("Player") for r in data["roster"])
    assert {r["match_id"] for r in data["stats"]} == {m["match_id"] for m in data["matches"]}


# ---------- コマンドライン ----------


def test_cli_creates_db_that_passes_check_data(tmp_path, capsys):
    db = tmp_path / "sample.sqlite3"
    assert GS.main(["--db", str(db), "--seed", "1"]) == 0
    assert db.exists()
    with SqliteStore(db) as s:
        assert s.count() == GS.DEFAULT_ROWS
    assert CD.main(["--db", str(db)]) == 0


def test_cli_does_not_overwrite(tmp_path):
    db = tmp_path / "sample.sqlite3"
    assert GS.main(["--db", str(db)]) == 0
    before = db.read_bytes()
    assert GS.main(["--db", str(db), "--seed", "99"]) == 2
    assert db.read_bytes() == before


def test_cli_same_seed_gives_same_rows(tmp_path):
    a, b = tmp_path / "a.sqlite3", tmp_path / "b.sqlite3"
    assert GS.main(["--db", str(a), "--seed", "4"]) == 0
    assert GS.main(["--db", str(b), "--seed", "4"]) == 0
    with SqliteStore(a) as sa, SqliteStore(b) as sb:
        q = "SELECT * FROM v_stats ORDER BY id"
        assert sa.query(q) == sb.query(q)


def test_cli_csv_output(tmp_path):
    out = tmp_path / "csv"
    assert GS.main(["--db", str(tmp_path / "s.sqlite3"), "--csv-dir", str(out)]) == 0
    assert sorted(p.name for p in out.iterdir()) == ["matches.csv", "roster.csv", "stats.csv"]
    lines = (out / "stats.csv").read_text(encoding="utf-8-sig").splitlines()
    assert len(lines) == GS.DEFAULT_ROWS + 1
    assert GS.main(["--db", str(tmp_path / "s2.sqlite3"), "--csv-dir", str(out)]) == 2     # CSV も上書きしない


def test_cli_rejects_too_few_rows(tmp_path):
    assert GS.main(["--db", str(tmp_path / "s.sqlite3"), "--rows", "5"]) == 2
    assert not (tmp_path / "s.sqlite3").exists()
