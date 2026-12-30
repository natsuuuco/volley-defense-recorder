"""schema の単体テスト（標準ライブラリの sqlite3、メモリ上の DB。ファイル・映像・Excel は不要）。

確認すること: DDL が定義表から生成されること、値域の制約、NULL（未確認）と none（該当なし）の区別、
外部キー、v_stats（旧 Excel と同じ列名・時刻表記）、定義表の版の検出、既存コード（record_ops・fields・court_geom）との整合。
"""
import copy
import sqlite3

import pytest

import court_geom as G
import fields as FD
import record_ops as RO
import schema as S

# 旧 Excel の stats シートの列（共通列 → 項目 → 位置）。v_stats がこの列名・列順を再現することを確認する。
LEGACY_COMMON = ["match_id", "season", "team", "opponent", "date", "set", "score_us", "score_them", "action_type",
                 "video_timestamp", "rally_seq"]
LEGACY_POSCOLS = {
    "start": ("start_pos_zone", "start_pos_sub", "start_pos_x", "start_pos_y"),
    "touch": ("touch_pos_zone", "touch_pos_sub", "touch_pos_area", "touch_pos_ext", "touch_pos_x", "touch_pos_y"),
    "land": ("ball_land_zone", "ball_land_sub", "ball_land_area", "ball_land_ext", "ball_land_x", "ball_land_y"),
}
LEGACY_NEED = LEGACY_COMMON + [f["name"] for f in FD.MATRIX["fields"]] + [c for v in LEGACY_POSCOLS.values() for c in v]


def make_conn(matrix=None):
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON")
    S.create(conn, matrix)
    conn.execute("INSERT INTO matches VALUES ('M1', '2026-27', 'team_a', 'team_b', '2026-09-04', 20)")
    return conn


BASE = {"match_id": "M1", "set_no": 1, "score_us": 3, "score_them": 2, "action_type": "cover",
        "video_seconds": 2577, "rally_seq": 1}


def insert(conn, table="stats", **cols):
    row = dict(BASE, **cols)
    names = ", ".join(row)
    conn.execute(f"INSERT INTO {table} ({names}) VALUES ({', '.join('?' * len(row))})", list(row.values()))


def columns(conn, name):
    return [r[1] for r in conn.execute(f"PRAGMA table_info({name})")]


# ---------- 生成 ----------


def test_ddl_is_deterministic():
    assert S.ddl() == S.ddl()


def test_creates_expected_objects():
    conn = make_conn()
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}
    assert {"matches", "roster", "stats", "stats_excluded", "schema_meta", "v_stats"} <= names


def test_stats_excluded_has_same_columns_plus_reason():
    conn = make_conn()
    assert columns(conn, "stats_excluded") == columns(conn, "stats") + ["excluded_reason"]


def test_stats_columns_cover_every_legacy_excel_column():
    """旧 Excel の列は、stats の列（改名あり）か matches の列のどちらかに存在する。"""
    conn = make_conn()
    have = set(columns(conn, "stats")) | set(S.MATCH_COLUMNS)
    missing = [c for c in LEGACY_NEED if S.RENAMED.get(c, c) not in have]
    assert not missing


def test_view_exposes_every_legacy_excel_column_in_order():
    conn = make_conn()
    view_cols = columns(conn, "v_stats")
    assert [c for c in view_cols if c in LEGACY_NEED] == LEGACY_NEED


def test_position_groups_match_legacy_columns_and_matrix():
    for g in S.POSITION_GROUPS:
        want = list(LEGACY_POSCOLS[g.key])
        assert S.position_column_names(g) == want
        assert g.key in FD.MATRIX["positions"]


def test_xy_limit_matches_record_ops():
    assert S.XY_LIMIT == RO.XY_LIMIT


def test_area_and_ext_values_cover_classify_outputs():
    pts = [(0.5, 0.5), (-0.1, 0.5), (1.1, 0.5), (0.5, -0.1), (0.5, 1.1), (-0.1, -0.1), (-0.5, 0.5), (-0.9, 0.5)]
    for x, y in pts:
        r = G.classify(x, y)
        assert r["area"] in S.AREAS
        assert r["ext"] in S.EXT_LEVELS


def test_generation_follows_matrix_not_hardcoded_values():
    m2 = copy.deepcopy(FD.MATRIX)
    for f in m2["fields"]:
        if f["name"] == "toucher":
            f["values"].append("zzz")
    conn = make_conn(m2)
    insert(conn, toucher="zzz")                       # 定義表に足した値は通る
    conn_default = make_conn()
    with pytest.raises(sqlite3.IntegrityError):
        insert(conn_default, toucher="zzz")           # 既定の定義では通らない


# ---------- 値域の制約 ----------

GOOD = [
    ("toucher", "subject"), ("attack_tempo", "quick"), ("attack_tempo", "other"), ("attack_tempo", "none"),
    ("cover_block_count", 2), ("cover_block_count", "none"), ("next_toucher", "none"), ("next_toucher", 5),
    ("next_toucher", 0), ("spiker", 0), ("spiker", 99), ("notes", "メモ"),
    ("start_pos_zone", "none"), ("start_pos_zone", 1), ("start_pos_zone", 6), ("touch_pos_sub", 9),
    ("touch_pos_area", "outside_corner"), ("touch_pos_ext", "level3"), ("ball_land_area", "court"),
    ("start_pos_x", 0.5), ("start_pos_x", 1), ("ball_land_x", -1.5), ("ball_land_y", 2.5),
]


@pytest.mark.parametrize("col,val", GOOD)
def test_accepts_valid_value(col, val):
    conn = make_conn()
    insert(conn, **{col: val})
    assert conn.execute(f"SELECT {col} FROM stats").fetchone()[0] == val


BAD = [
    ("toucher", "someone"), ("toucher", ""), ("attack_tempo", "2nd"), ("attack_type", "back_attack"),
    ("dig_touch_quality", "one_touch"), ("ball_trajectory", "absorption"), ("result", "win"),
    ("cover_block_count", 4), ("cover_block_count", 0), ("cover_block_count", "abc"),
    ("next_toucher", "abc"), ("next_toucher", 100), ("next_toucher", -1), ("spiker", 100), ("spiker", "abc"),
    ("start_pos_zone", 7), ("start_pos_zone", 0), ("start_pos_zone", "abc"), ("start_pos_sub", 10),
    ("touch_pos_area", "inside"), ("touch_pos_ext", "level4"),
    ("ball_land_x", -1.6), ("ball_land_y", 2.6), ("start_pos_x", "abc"),
    ("set_no", 0), ("set_no", 6), ("score_us", -1), ("score_them", 100), ("action_type", "block"),
    ("video_seconds", -1), ("video_seconds", 86400), ("rally_seq", 0), ("match_id", "NO_SUCH_MATCH"),
]


@pytest.mark.parametrize("col,val", BAD)
def test_rejects_invalid_value(col, val):
    conn = make_conn()
    with pytest.raises(sqlite3.IntegrityError):
        insert(conn, **{col: val})


@pytest.mark.parametrize("col", list(BASE))
def test_required_columns_are_not_null(col):
    conn = make_conn()
    row = {k: v for k, v in BASE.items() if k != col}
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(f"INSERT INTO stats ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))


def test_blank_fields_are_null_not_none():
    """空欄（未確認）は NULL。none（該当なし）とは別の値として保存・取得できる。"""
    conn = make_conn()
    insert(conn, rally_seq=1)
    insert(conn, rally_seq=2, ball_land_zone="none", ball_land_area="none")
    rows = conn.execute("SELECT ball_land_zone, ball_land_area FROM stats ORDER BY rally_seq").fetchall()
    assert rows == [(None, None), ("none", "none")]


def test_every_enum_value_round_trips_through_convert():
    """fields.convert が返す値は、そのまま DB に保存でき、同じ値で取り出せる（コードと DDL の整合）。"""
    conn = make_conn()
    n = 0
    for f in FD.MATRIX["fields"]:
        if f["kind"] != "enum":
            continue
        for v in f["values"]:
            n += 1
            val = FD.convert(f, v)
            insert(conn, rally_seq=n, **{f["name"]: val})
            got = conn.execute(f"SELECT {f['name']} FROM stats WHERE rally_seq = ?", (n,)).fetchone()[0]
            assert got == val and type(got) is type(val)


# ---------- matches / roster ----------


@pytest.mark.parametrize("date", ["2026/09/04", "2026-13-01", "2026-9-4", "", "abc"])
def test_matches_rejects_invalid_date(date):
    conn = make_conn()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO matches VALUES ('M2', 's', 't', 'o', ?, 1)", (date,))


@pytest.mark.parametrize("no", [-1, 100, "abc"])
def test_matches_rejects_invalid_subject_no(no):
    conn = make_conn()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO matches VALUES ('M2', 's', 't', 'o', '2026-09-04', ?)", (no,))


def test_matches_primary_key_is_unique():
    conn = make_conn()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO matches VALUES ('M1', 's', 't', 'o', '2026-09-04', 1)")


def test_roster_key_is_team_and_number():
    conn = make_conn()
    conn.execute("INSERT INTO roster (team, number, position, family_name) VALUES ('team_a', 20, 'L', 'Sample')")
    conn.execute("INSERT INTO roster (team, number) VALUES ('team_b', 20)")      # 別チームの同じ背番号は可
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO roster (team, number) VALUES ('team_a', 20)")


# ---------- v_stats ----------


@pytest.mark.parametrize("ts", ["0:42:57", "1:26:59", "0:00:00", "1:01:01", "23:59:59"])
def test_view_timestamp_matches_record_ops_format(ts):
    sec = RO.parse_seconds(ts)
    conn = make_conn()
    insert(conn, video_seconds=sec)
    assert conn.execute("SELECT video_timestamp FROM v_stats").fetchone()[0] == ts == RO.fmt_seconds(sec)


def test_view_joins_matches_and_restores_legacy_names():
    conn = make_conn()
    insert(conn, set_no=3, toucher="subject")
    conn.row_factory = sqlite3.Row
    r = conn.execute("SELECT * FROM v_stats").fetchone()
    assert (r["season"], r["team"], r["opponent"], r["date"], r["subject_no"]) == ("2026-27", "team_a", "team_b", "2026-09-04", 20)
    assert (r["set"], r["toucher"], r["score_us"], r["score_them"]) == (3, "subject", 3, 2)


# ---------- 版の管理 ----------


def test_check_passes_for_fresh_db():
    S.check(make_conn())


def test_check_fails_when_schema_missing():
    with pytest.raises(S.SchemaMismatch, match="スキーマ"):
        S.check(sqlite3.connect(":memory:"))


def test_check_only_warns_when_matrix_version_differs():
    """定義表の版だけが違う（値域は同じ）場合は、エラーにせず警告を返す。"""
    conn = make_conn()
    m2 = copy.deepcopy(FD.MATRIX)
    m2["version"] = "9.9.9-test"
    warns = S.check(conn, m2)
    assert len(warns) == 1 and "定義表の版" in warns[0] and "9.9.9-test" in warns[0]


def test_check_returns_no_warning_when_versions_match():
    assert S.check(make_conn()) == []


def test_check_ignores_wording_changes_in_matrix():
    """label / hint / note など、DDL に出ない変更では、DB は開ける。"""
    conn = make_conn()
    m2 = copy.deepcopy(FD.MATRIX)
    m2["fields"][0]["label"] = "changed"
    m2["fields"][0]["hint"] = "changed hint"
    assert S.check(conn, m2) == []


def test_check_detects_enum_value_change():
    conn = make_conn()
    m2 = copy.deepcopy(FD.MATRIX)
    f = next(f for f in m2["fields"] if f["kind"] == "enum")
    f["values"] = f["values"] + ["__added__"]
    with pytest.raises(S.SchemaMismatch, match="制約"):
        S.check(conn, m2)


def test_ddl_digest_ignores_key_order_and_wording():
    m = FD.MATRIX
    reordered = dict(reversed(list(m.items())))
    assert S.ddl_digest(m) == S.ddl_digest(reordered)
    m2 = copy.deepcopy(m)
    m2["fields"][0]["label"] = "changed"
    assert S.ddl_digest(m) == S.ddl_digest(m2)


def test_check_rejects_db_without_ddl_digest_with_migration_hint():
    conn = make_conn()
    conn.execute("DELETE FROM schema_meta WHERE key = 'ddl_digest'")
    with pytest.raises(S.SchemaMismatch, match="migrate_db"):
        S.check(conn)


def _int_field(m):
    return next(f for f in m["fields"] if f["kind"] == "int")


def test_check_detects_int_range_change():
    conn = make_conn()
    m2 = copy.deepcopy(FD.MATRIX)
    f = _int_field(m2)
    f["max"] = f.get("max", 99) + 1
    with pytest.raises(S.SchemaMismatch, match="制約"):
        S.check(conn, m2)


def test_check_detects_n_rule_added_to_int_field():
    """int 項目に N 規則（none 固定）を足すと、'none' を保存できる制約に変わる（DDL が変わる）。"""
    conn = make_conn()
    m2 = copy.deepcopy(FD.MATRIX)
    _int_field(m2)["rules"]["reception"] = "N"
    with pytest.raises(S.SchemaMismatch, match="制約"):
        S.check(conn, m2)


def test_check_ignores_rules_and_display_changes():
    """int 以外の rules・conditional_rules・display_order は DB 制約ではないため、DB は開ける。"""
    conn = make_conn()
    m2 = copy.deepcopy(FD.MATRIX)
    for f in m2["fields"]:
        if f["kind"] != "int":
            f["rules"] = {k: "R" for k in f["rules"]}
    m2["conditional_rules"] = []
    m2["display_order"] = list(reversed(m2["display_order"]))
    assert S.check(conn, m2) == []


def test_int_field_with_n_rule_accepts_none():
    """N 規則（none 固定）の項目は、kind が int でも 'none' を保存できる（現在の定義表には該当項目なし。合成の定義表で確認）。"""
    m2 = copy.deepcopy(FD.MATRIX)
    for f in m2["fields"]:
        if f["name"] == "spiker":
            f["rules"]["reception"] = "N"
    insert(make_conn(m2), spiker="none")
    with pytest.raises(sqlite3.IntegrityError):
        insert(make_conn(), spiker="none")
