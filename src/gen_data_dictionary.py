"""データ辞書（docs/data_dictionary.md）を、schema.py と config/field_matrix.json から生成する。

  python src/gen_data_dictionary.py           … 生成結果と現在のファイルを比較する（書き込まない。違えば終了コード 1）
  python src/gen_data_dictionary.py --apply   … 書き込む（内容が変わる場合は、元のファイルを data/backup/ へ退避）

列の一覧・型・NOT NULL・主キー・外部キーは、空の DB を作って SQLite から読む。
説明は定義表を使い、定義表にない列だけを SUPPLEMENT で補う。説明の無い列があると生成に失敗する。
"""
import argparse
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import fields as FD
import schema as S

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "docs" / "data_dictionary.md"
BACKUP_DIR = ROOT / "data" / "backup"
TABLES = ("matches", "roster", "stats", "stats_excluded", "schema_meta")

# 定義表に説明がない列
SUPPLEMENT = {
    "id": "行の識別子（自動採番）。画面と HTTP API は、この値で行を指定する",
    "video_seconds": "起点の映像時刻（秒）。v_stats の video_timestamp は h:mm:ss の文字列",
    "excel_row": "外部データから取り込んだ行の、元の行番号。画面で記録した行は空欄",
    "subject_no": "対象選手の背番号（試合ごとに設定）",
    "cover_block_count": "cover でのブロックの枚数",
    "excluded_reason": "stats から除外した理由",
    "number": "背番号",
    "position": "ポジション",
    "family_name": "姓",
    "given_name": "名",
    "note": "備考",
    "key": "項目名（schema_version / matrix_version / ddl_digest）",
    "value": "値",
}


# 同じ列名でも、テーブルによって説明が異なるもの
BY_TABLE = {("roster", "team"): "チーム識別子"}


def _expand(name):
    """定義表 columns の 'a_x / y' 形式を、列名の一覧にする。"""
    if " / " not in name:
        return [name]
    first, second = name.split(" / ")
    return [first, first.rsplit("_", 1)[0] + "_" + second]


def descriptions():
    out = {}
    for c in FD.MATRIX["columns"]:
        for n in _expand(c["name"]):
            out[n] = c["definition"]
    # start の位置は area / ext を持たないため、定義表の位置の説明はそのまま列名で引ける
    out["set_no"] = out["set"]
    for f in FD.MATRIX["fields"]:
        if f.get("hint"):
            out[f["name"]] = f["hint"]
    for k, v in SUPPLEMENT.items():
        out.setdefault(k, v)
    return out


def domain(column):
    """stats の列の値域。schema.py の CHECK 制約と対応する（テストで DB に対して確認する）。

    戻り値: (種類, 値の一覧または (下限, 上限), 'none' を保存できるか)
    """
    for f in FD.MATRIX["fields"]:
        if f["name"] != column:
            continue
        kind = f["kind"]
        if kind == "text":
            return ("text", None, False)
        if kind in ("int", "int_or_none"):
            has_none = kind == "int_or_none" or "N" in f["rules"].values()
            return ("int", (f.get("min", 0), f.get("max", 99)), has_none)
        return ("enum", [v for v in f["values"] if v != "none"], "none" in f["values"])
    for g in S.POSITION_GROUPS:
        if column in S.position_column_names(g):
            if column.endswith("_zone"):
                return ("int", (S.ZONES[0], S.ZONES[-1]), True)
            if column.endswith("_sub"):
                return ("int", (S.SUBS[0], S.SUBS[-1]), True)
            if column.endswith("_area"):
                return ("enum", [v for v in S.AREAS if v != "none"], "none" in S.AREAS)
            if column.endswith("_ext"):
                return ("enum", [v for v in S.EXT_LEVELS if v != "none"], "none" in S.EXT_LEVELS)
            return ("real", S.XY_LIMIT, False)
    common = {
        "set_no": ("int", S.SET_RANGE, False),
        "score_us": ("int", S.SCORE_RANGE, False),
        "score_them": ("int", S.SCORE_RANGE, False),
        "action_type": ("enum", [t["name"] for t in FD.MATRIX["types"]], False),
        "video_seconds": ("int", (0, S.MAX_VIDEO_SECONDS), False),
        "rally_seq": ("int", (1, None), False),
    }
    return common.get(column)


def _domain_text(table, column):
    if table in ("stats", "stats_excluded"):
        d = domain(column)
        if d:
            kind, v, has_none = d
            if kind == "text":
                return "自由記述"
            if kind == "enum":
                s = " / ".join(f"`{x}`" for x in v)
            else:
                s = f"{v[0]} 以上" if v[1] is None else f"{v[0]}〜{v[1]}"
            return s + (" / `none`" if has_none else "")
        return "`matches.match_id` を参照" if column == "match_id" else ""
    lo, hi = S.JERSEY_RANGE
    return {("matches", "subject_no"): f"{lo}〜{hi}", ("roster", "number"): f"{lo}〜{hi}",
            ("matches", "date"): "`YYYY-MM-DD`（実在する日付）", ("matches", "match_id"): "空文字は不可"}.get((table, column), "")


def _cell(s):
    return str(s).replace("|", "\\|").replace("\n", " ")


def _table(head, rows):
    out = ["| " + " | ".join(head) + " |", "|" + " --- |" * len(head)]
    out += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def _schema_info():
    """空の DB を作り、(テーブル → 列の情報, テーブル → 外部キー, v_stats の列名) を返す。"""
    conn = sqlite3.connect(":memory:")
    try:
        S.create(conn)
        cols = {t: conn.execute(f"PRAGMA table_info({t})").fetchall() for t in TABLES}
        fks = {t: conn.execute(f"PRAGMA foreign_key_list({t})").fetchall() for t in TABLES}
        view = [r[1] for r in conn.execute("PRAGMA table_info(v_stats)").fetchall()]
    finally:
        conn.close()
    return cols, fks, view


def _er(cols, fks):
    lines = ["```mermaid", "erDiagram"]
    # fk の行: (id, seq, 参照先テーブル, 列, 参照先の列, ...)
    for t in TABLES:
        for fk in fks[t]:
            lines.append(f'    {fk[2]} ||--o{{ {t} : "{fk[3]}"')
    lines.append('    roster |o..o{ matches : "team + subject_no（外部キーなし）"')
    extra = {"matches": ("team", "subject_no"), "stats": ("action_type", "rally_seq"),
             "stats_excluded": ("excluded_reason",), "schema_meta": ("value",)}
    for t in TABLES:
        fk_cols = {fk[3] for fk in fks[t]}
        lines.append(f"    {t} {{")
        for _, name, ctype, _, _, pk in cols[t]:
            if pk or name in fk_cols or name in extra.get(t, ()):
                key = " PK" if pk else (" FK" if name in fk_cols else "")
                lines.append(f"        {ctype} {name}{key}")
        lines.append("    }")
    lines.append("```")
    return "\n".join(lines)


def render() -> str:
    cols, fks, view = _schema_info()
    desc = descriptions()
    stats_names = [c[1] for c in cols["stats"]]
    out = [
        "# データ辞書",
        "",
        "<!-- このファイルは src/gen_data_dictionary.py が生成します。直接編集しないでください。 -->",
        "",
        f"定義表の版: `{FD.MATRIX['version']}` ／ スキーマの版: `{S.SCHEMA_VERSION}`",
        "",
        "## ER 図",
        "",
        "図には、キーと主な列だけを示します。実線は外部キー、破線は外部キーを持たない論理的な参照です。",
        "",
        _er(cols, fks),
        "",
        "## 共通の規則",
        "",
        "- 空欄（NULL）は「未確認」または「対象外」、`none` は「定義上の該当なし」です。",
        "- DB の制約は値域だけです。`action_type` ごとの必須・固定・対象外は、入力時の処理と `check_data.py` が扱います。",
        "- 座標は、x が守備側からネットに向かって左(0)→右(1)、y がネット(0)→エンドライン(1)です。1.0 は 9 m です。",
    ]
    titles = {"matches": "試合", "roster": "ロスター", "stats": "記録（1 行 = 1 プレー）",
              "stats_excluded": "除外した行の退避先", "schema_meta": "版の管理"}
    for t in TABLES:
        out += ["", f"## {t}（{titles[t]}）", ""]
        rows = cols[t]
        if t == "stats_excluded":
            out += ["列は `stats` と同じで、次の列が加わります。", ""]
            rows = [c for c in rows if c[1] not in stats_names]
        body = []
        for _, name, ctype, notnull, _, pk in rows:
            flags = "PK" if pk else ("必須" if notnull else "")
            body.append((f"`{name}`", ctype, flags, _domain_text(t, name), BY_TABLE.get((t, name), desc[name])))
        out.append(_table(("列", "型", "制約", "値域", "説明"), body))
    types = [t["name"] for t in FD.MATRIX["types"]]
    out += ["", "## action_type ごとの入力規則", "",
            "、".join(f"`{k}` = {v}" for k, v in FD.MATRIX["rule_legend"].items()), ""]
    out.append(_table(["項目"] + types,
                      [[f"`{f['name']}`"] + [f["rules"].get(a, "-") for a in types] for f in FD.MATRIX["fields"]]))
    out += ["", "位置の列の規則:", ""]
    out.append(_table(["位置（列の接頭辞）"] + types,
                      [[f"{g.key}（`{g.prefix}_*`）"] + [FD.MATRIX["positions"][g.key].get(a, "-") for a in types]
                       for g in S.POSITION_GROUPS]))
    out += [""] + [f"- {k}: {v}" for k, v in FD.MATRIX["position_notes"].items()]
    out += ["", "条件付きの固定値:", ""]
    for r in FD.MATRIX.get("conditional_rules", []):
        cond = "、".join(f"`{k}={v}`" for k, v in r["if"].items())
        value = "、".join(f"`{k}={v}`" for k, v in r["set"].items())
        out.append(f"- {cond} のとき、{value}")
    from_matches = {"season", "team", "opponent", "date", "subject_no"}
    out += ["", "## v_stats（ビュー）", "",
            f"`stats` と `matches` を `match_id` で結合した {len(view)} 列のビューです。集計はこのビューを読みます。",
            "",
            "- `matches` から加わる列: " + "、".join(f"`{n}`" for n in view if n in from_matches),
            "- `set` は `stats.set_no` の別名です。",
            "- `video_timestamp` は `video_seconds` を h:mm:ss にした文字列です。",
            "",
            "列順: " + ", ".join(f"`{n}`" for n in view), ""]
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="データ辞書を生成する。既定は比較のみで、書き込まない")
    ap.add_argument("--apply", action="store_true", help="ファイルに書き込む")
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    args = ap.parse_args(argv)
    out = Path(args.out)
    new = render()
    old = out.read_text(encoding="utf-8") if out.exists() else None
    if old == new:
        print(f"一致しています: {out}")
        return 0
    if not args.apply:
        print(f"生成結果と一致しません: {out}（書き込むには --apply）")
        return 1
    if old is not None:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        dst = BACKUP_DIR / f"{out.stem}_{datetime.now():%Y%m%d_%H%M%S_%f}{out.suffix}"
        shutil.copy2(out, dst)
        print(f"退避: {dst}")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(new, encoding="utf-8", newline="\n")
    print(f"書き込みました: {out}")
    return 0


if __name__ == "__main__":
    from console import safe_stdio
    safe_stdio()
    sys.exit(main())
