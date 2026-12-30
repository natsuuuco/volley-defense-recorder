"""import_roster.py（CSV からのロスター登録）のテスト。"""
import pytest

import import_roster as IR
from store import SqliteStore

HEADER = "team,number,position,family_name,given_name,note\n"


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "stats.sqlite3"
    with SqliteStore(path) as s:
        s.add_match("M1", "2026-27", "team_a", "team_b", "2026-09-04", 20)
        s.set_roster("team_a", 20, position="L", family_name="old", note="keep")
    return path


def write(tmp_path, text, encoding="utf-8"):
    path = tmp_path / "roster.csv"
    path.write_bytes(text.encode(encoding))
    return path


def roster(db):
    with SqliteStore(db) as s:
        return {(r["team"], r["number"]): r for r in s.get_roster()}


def run(csv_path, db, *extra):
    return IR.main(["--csv", str(csv_path), "--db", str(db), *extra])


def test_dry_run_changes_nothing(tmp_path, db, capsys):
    before = db.read_bytes()
    assert run(write(tmp_path, HEADER + "team_a,1,OP,f,g,\n"), db) == 0
    out = capsys.readouterr().out
    assert "[追加] team_a #1" in out and "ドライラン" in out
    assert db.read_bytes() == before and not (tmp_path / "backup").exists()


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "cp932"])
def test_apply_registers_and_keeps_columns_not_in_csv(tmp_path, db, encoding):
    path = write(tmp_path, "team,number,family_name\nteam_a,20,新\nteam_b,3,相手\n", encoding)
    assert run(path, db, "--apply") == 0
    got = roster(db)
    assert got[("team_a", 20)]["family_name"] == "新"
    assert got[("team_a", 20)]["position"] == "L" and got[("team_a", 20)]["note"] == "keep"
    assert got[("team_b", 3)]["family_name"] == "相手"
    assert len(list((tmp_path / "backup").iterdir())) == 1


def test_empty_cell_clears_the_value(tmp_path, db, capsys):
    assert run(write(tmp_path, "team,number,note\nteam_a,20,\n"), db, "--apply") == 0
    assert roster(db)[("team_a", 20)]["note"] is None
    assert "[変更] team_a #20（note）" in capsys.readouterr().out


def test_reapplying_the_same_csv_is_noop(tmp_path, db, capsys):
    path = write(tmp_path, HEADER + "team_a,1,OP,f,g,\n")
    run(path, db, "--apply")
    capsys.readouterr()
    assert run(path, db, "--apply") == 0
    assert "変更なし 1件" in capsys.readouterr().out
    assert len(list((tmp_path / "backup").iterdir())) == 1


@pytest.mark.parametrize("bad", ["team_a,abc,,,,", "team_a,-1,,,,", "team_a,1000,,,,", ",1,,,,", "team_a,1",
                                 "team_a,2,,,,\nteam_a,2,,,,"])
def test_one_bad_row_stops_everything(tmp_path, db, capsys, bad):
    before = db.read_bytes()
    assert run(write(tmp_path, HEADER + "team_a,1,OP,f,g,\n" + bad + "\n"), db, "--apply") == 1
    assert "行目" in capsys.readouterr().out and db.read_bytes() == before


@pytest.mark.parametrize("text", ["", "team,position\n", "team,number,height\n", HEADER])
def test_bad_header_or_no_rows(tmp_path, db, text):
    assert run(write(tmp_path, text), db, "--apply") == 1


def test_missing_db_is_not_created(tmp_path):
    missing = tmp_path / "none.sqlite3"
    assert run(write(tmp_path, HEADER + "team_a,1,,,,\n"), missing, "--apply") == 2
    assert not missing.exists()


def test_unknown_team_is_warned(tmp_path, db, capsys):
    run(write(tmp_path, HEADER + "Team_A,1,,,,\n"), db)
    assert "注意" in capsys.readouterr().out
