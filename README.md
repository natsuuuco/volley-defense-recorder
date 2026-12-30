# volley-defense-recorder

[![CI](https://github.com/natsuuuco/volley-defense-recorder/actions/workflows/ci.yml/badge.svg)](https://github.com/natsuuuco/volley-defense-recorder/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**English summary.** A local tool for recording and analysing volleyball defensive plays (dig, block cover, reception, set, return) by court position. A Python standard-library HTTP server plus a browser UI writes to SQLite; a rule-based validator (`check_data.py`) and SQL views (`analysis_views.py`) reproduce the aggregations. The UI, messages and field definitions are in Japanese. The repository contains **no real match data, video, video frames or screenshots**; the bundled sample is synthetic and its numbers carry no meaning.

バレーボールの守備プレー（ディグ、ブロックカバー、レセプション、セット、リターン）を、コート上の位置とあわせて記録・検証・集計するローカルツールです。

- **入力:** Python 標準ライブラリの HTTP サーバーとブラウザ画面。記録は SQLite に保存します。
- **検証:** 定義表（`config/field_matrix.json`）に基づく整合性チェック（`check_data.py`）。
- **集計:** SQL ビュー（`sql/analysis_views.sql`）で、位置の中央値・四分位・閾値別件数などを再現できます。
- **テスト:** 純関数、保存層、HTTP API、校正の往復、画面（Playwright）まで pytest で検証し、CI で実行します。

## データと映像の扱い

- このリポジトリには、映像、映像のフレーム、画面ショット、映像由来のデータを含みません。
- サンプルは合成データです（`src/generate_sample_data.py`、seed 固定）。値は項目ごとの一様な選択で、実際の試合の分布を模倣していません。集計結果の数値に意味はありません。

## セットアップ

Python 3.10 以上が必要です（SQL ビューは SQLite 3.25 以上。Python 3.10 の同梱版で満たします）。

```
git clone https://github.com/natsuuuco/volley-defense-recorder.git
cd volley-defense-recorder
python -m venv .venv
.venv\Scripts\activate          # macOS / Linux: source .venv/bin/activate
pip install -r requirements.txt
```

依存は numpy、Pillow のみです（`requirements.txt`）。テストを実行する場合は `pip install -r requirements-dev.txt` を使います。

## クイックスタート（合成データ）

```
python src/generate_sample_data.py                   # data/sample.sqlite3 を作成（既存なら中止）
python src/check_data.py --db data/sample.sqlite3    # 整合性チェック
python src/analysis_views.py --db data/sample.sqlite3  # 集計の表示
```

`check_data.py` の出力例（合成データ 100 行）:

```
検査対象: sample.sqlite3 / 100行
[INFO] start→touch の距離が 4.0m 超: 6件 [(22, 'dig', 9.3), (32, 'dig', 7.8), ...]

要約: {'ERROR': 0, 'WARN': 0, 'INFO': 6}
```

`analysis_views.py` の出力例（冒頭。見出しの「第1〜3弾」は、元の分析の通し番号です）:

```
== カバーの記録（位置あり）==
cover_ready           n
    moving           6
     ready           5

== 第1弾: ready のネットからの距離（m）と 3m 以内 ==
       grp           n         q25      median         q75       min_v       max_v      n_le_3
       all           5        5.16        5.71        6.51        1.41        7.59           1
（以下略）
```

## 記録ツール（recorder）

```
python src/recorder.py --db data/mydata.sqlite3
```

1. DB が無ければ新規に作成します。既にあれば、起動時に `data/backup/` へ複製します（10 件保持）。
2. ブラウザで `http://127.0.0.1:8765/` が開きます。127.0.0.1 のみで待ち受け、認証はありません。別のページからの要求は拒否しますが、ローカル専用です。
3. 最初に、画面の「試合の登録・訂正」で試合（`matches`）と対象選手の背番号を登録します。未登録の試合では START できません。
4. 行は START（起点の位置）→ TOUCH（触球の位置）→ 詳細の更新、の順に記録します。座標は画面上の指定で入力します。画像上のクリックを床の座標に変換する「画像モード」は任意です（numpy・Pillow が必要。画像は同梱していません）。

サンプルを画面で試す場合は、`--db` に、サンプルとは別のファイルを指定してください（`sample.sqlite3` を指定すると、サンプルに行が追加されます）。

オプションは `python src/recorder.py --help` で表示できます。

## コマンド一覧

| コマンド | 役割 | 終了コード |
| --- | --- | --- |
| `python src/recorder.py` | 記録ツール（HTTP サーバー＋画面） | — |
| `python src/check_data.py` | DB の整合性チェック（読み取り専用）。`--from-id`、`--match`、`--long-dist` | 0＝指摘なし（WARN・INFO のみを含む）、1＝ERROR あり、2＝DB が無い・開けない |
| `python src/analysis_views.py` | 分析用ビューによる集計の表示（読み取り専用） | 0、2＝DB が無い・開けない |
| `python src/generate_sample_data.py` | 合成データの生成。`--db`、`--seed`、`--rows`、`--csv-dir` | 既存の出力先は上書きしない |
| `python src/gen_data_dictionary.py` | データ辞書の再生成。既定は比較のみ、`--apply` で書き込み | 0＝一致・書込み済み、1＝不一致 |
| `python src/migrate_db.py` | DB を現在のスキーマに移行。`--db`。既定はドライラン、`--apply` で DB を複製してから移行 | 0＝移行可・移行済み、1＝中止 |
| `python src/import_roster.py --csv ファイル` | CSV からロスターを登録。`--db`。既定はドライラン、`--apply` で DB を複製してから登録 | 0＝成功、1＝CSV の誤り、2＝DB が無い・開けない |
| `python src/renumber_rally_seq.py` | `rally_seq` の振り直し。既定はドライラン、`--apply` で DB を複製してから更新 | — |

`check_data.py` の指摘は、ERROR（定義・自動算出との矛盾）、WARN（要確認）、INFO（参考）に分かれます。DB の制約（値域）で保証する項目は検査せず、action_type ごとの必須・固定・対象外の規則、座標と Zone の整合、ラリー・得点の流れを検査します。

### ロスターを登録する

ロスターは任意です（未登録でも記録できます。登録すると、対象選手の氏名とポジションが表示されます）。CSV の1行目に列名を書きます。`team` と `number` は必須、`position`、`family_name`、`given_name`、`note` は任意です。文字コードは UTF-8 または CP932 です。

```
team,number,position,family_name,given_name,note
example_team,20,L,Sample,Taro,
```

```
python src/import_roster.py --csv data/roster.csv           # 内容の確認（DB は変更しない）
python src/import_roster.py --csv data/roster.csv --apply   # 登録
```

`team` は、試合の登録で指定したチーム名と同じ表記にします。実在の選手名を含む CSV は、Git 管理外の `data/` に置いてください。

### SQL で集計する

```python
from store import SqliteStore          # src/ を PYTHONPATH に置く
with SqliteStore("data/sample.sqlite3") as s:
    s.load_analysis_views()            # 接続ごとの一時ビュー。DB ファイルは変更しない
    print(s.query("SELECT * FROM a_stats WHERE series = 'cover_depth_m'"))
```

ビューは入力（`a_cover_ready`、`a_dig_subject` など）と集計（`a_values` → `a_ranked` → `a_quantile` → `a_stats`）の 2 層です。分位数は線形補間で、numpy の既定と一致することをテストで確認しています。

## データの構成

| 名前 | 内容 |
| --- | --- |
| `matches` | 試合（ID、日付、相手、対象選手の背番号） |
| `roster` | ロスター（チームと背番号が主キー） |
| `stats` | 記録の本体（1 行＝1 プレー） |
| `stats_excluded` | 足切りで除外した行（理由つき） |
| `v_stats` | `stats` を表示用の列名・列順で読むビュー |
| `schema_meta` | スキーマの版、定義表の版、DDL のダイジェスト |

- **定義の元:** `config/field_matrix.json`。スキーマ、画面の項目、検査はここから生成・参照します。定義表の値域が DB と異なると、DB は開けません（`SchemaMismatch`）。`src/migrate_db.py` で移行します。
- **座標:** x は守備側がネットに向かって立ったときの左(0)→右(1)、y はネット(0)→エンド(1)。1.0 は 9 m。Zone（1〜6）、Sub（1〜9）、area、ext は座標から自動算出します。
- **空欄と none:** NULL（未確認）と `none`（定義上の該当なし）は区別します。

- [データ辞書（ER 図を含む）](docs/data_dictionary.md)
- [アーキテクチャ](docs/architecture.md)

## テスト

```
pip install -r requirements-dev.txt
python -m pytest -m "not ui"                       # 画面テスト以外
python -m playwright install chromium
python -m pytest -m ui                             # 画面テスト
```

- 対象: 座標の判定、項目定義、保存層、HTTP API の正常系・異常系、記録の一連の流れ（合成データ全行のリプレイ）、校正の往復（合成カメラ）、SQL ビューと numpy 参照実装の一致、画面。
- Playwright・Chromium が無い環境では、画面テストはスキップされます。`REQUIRE_UI=1` を設定すると、スキップではなく失敗にします。
- 詳細は `tests/README_tests.txt` を参照してください。

## CI

GitHub Actions（`.github/workflows/ci.yml`）で、push（main）、プルリクエスト、手動実行のたびに次を実行します。

- `test`: 画面テスト以外。ubuntu × Python 3.10、ubuntu × 3.12、windows × 3.10。
- `ui`: 画面テスト。ubuntu × 3.10、`REQUIRE_UI=1`。

## ディレクトリ

```
src/       記録ツール、検査、集計、保守スクリプト
config/    定義表（field_matrix.json）、会場プロファイル
sql/       分析用ビュー
docs/      データ辞書、アーキテクチャ
tests/     pytest
data/      DB・ログ・バックアップ（Git 管理外）
```

## ライセンス

MIT License。Copyright (c) 2026 @na2co__。詳細は [LICENSE](LICENSE) を参照してください。
