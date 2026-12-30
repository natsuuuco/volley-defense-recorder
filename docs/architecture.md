# アーキテクチャ

このツールは、バレーボールの守備プレーを 1 台の PC で記録・検証・集計します。列と値の定義は[データ辞書](data_dictionary.md)を参照してください。

## 構成

矢印は、主な依存の向きです。

```mermaid
flowchart TB
    ui["ブラウザ画面<br/>recorder.html"] -->|HTTP / JSON| server["recorder.py"]
    server --> ops["record_ops.py / match_ops.py<br/>入力の検査と書込み値の組み立て"]
    server --> calib["court_calib.py<br/>画像の校正と座標変換"]
    server --> store["store.py<br/>保存層"]
    server --> geom["court_geom.py<br/>Zone / Sub / area / ext"]
    ops --> geom
    ops --> fields["fields.py"]
    fields --> matrix[("config/field_matrix.json<br/>定義表")]
    schema["schema.py<br/>DDL の生成と版の確認"] --> fields
    ops --> schema
    store --> schema
    store --> db[("SQLite")]
    check["check_data.py"] --> store
    views["sql/analysis_views.sql<br/>analysis_views.py"] --> store
```

| 層 | モジュール | 役割 | 持たないもの |
| --- | --- | --- | --- |
| HTTP | `recorder.py` | ルーティング、排他、バックアップ、位置ログ | SQL、入力規則 |
| 操作 | `record_ops.py`、`match_ops.py` | 入力の検査、書込み値の組み立て、画面向けの整形 | DB と HTTP へのアクセス |
| 定義 | `fields.py`、`field_matrix.json` | 項目、値、`action_type` ごとの規則、自動算出 | |
| 保存 | `store.py`、`schema.py` | 読み書き、トランザクション、値域の制約 | 入力規則 |
| 計算 | `court_geom.py`、`court_calib.py` | 座標の判定、射影変換 | 保存 |
| 検査・集計 | `check_data.py`、`analysis_views.py` | 整合性チェック、SQL による集計 | 記録の変更 |

`record_ops.py` と `match_ops.py` は DB にも HTTP にも触れないため、単体でテストできます。

## 記録の流れ

```mermaid
sequenceDiagram
    participant U as 画面
    participant S as recorder.py
    participant O as record_ops
    participant D as store
    U->>S: POST /confirm (position_type=start)
    S->>O: plan_start：検査、固定値、自動算出
    S->>D: 試合の登録を確認し、insert
    S-->>U: 保存した行と警告
    U->>S: POST /confirm (position_type=touch / land)
    S->>O: plan_edit
    S->>D: update
    U->>S: POST /update_fields
    S->>O: plan_update_fields
    S->>D: update
```

- START で行を作成し、以後は `id` を指定して同じ行を更新します。
- START の保存時に、得点・`rally_seq`・映像時刻の逆行などを警告します。警告があっても保存します。
- 位置を保存するたびに、`data/position_log.csv` へ座標と校正の情報を追記します。追記に失敗しても、DB の記録は残り、画面に警告が出ます。
- DB の複製は、起動時（既存の DB の場合）と、起動後に最初に既存の記録や試合を訂正する直前に作ります。
- 取り消し（`/cancel`）できるのは、起動後に作成した行のうち、DB の最後の行だけです。

## 定義表とスキーマ

`config/field_matrix.json` が定義の唯一の元です。画面の項目、入力の検査、DDL、データ辞書は、この表を参照して作ります。

| 判断 | 理由 |
| --- | --- |
| DB の制約は値域（enum、整数の範囲、座標）だけにする | `action_type` ごとの必須・固定の規則は暫定の部分があり、DB 制約にすると変更のたびに再構築が必要になるため |
| NULL（未確認）と `none`（該当なし）を区別する | 集計の母数を、未確認と対象外で取り違えないため |
| DB が開けるかは、生成される DDL のハッシュで判定する | 説明文の修正では開けるまま、値域の変更だけを検出するため |
| 定義表の版だけが違う場合は、警告にする | 値域が同じであれば、データを扱えるため |
| 重複を防ぐ UNIQUE 制約は置かない | 1 ラリーに、同じ `action_type` の行が複数できるため |

値域を変えると、既存の DB は `SchemaMismatch` で開けません。`migrate_db.py` で、現在のスキーマに移行します。

- 1 つのトランザクション内で表を作り直して全行を戻し、値と型の一致、外部キー、整合性を確認します。失敗した場合は取り消します。
- 既定はドライランで、メモリ上の複製で移行を試します。`--apply` は、DB を複製してから移行します。
- 追加できる列は、空欄を許すものだけです。列の削除、値の名称変更、新しい制約に違反する行がある場合は、移行しません。

## 座標と校正

保存する座標は、守備側コートを基準にした (x, y) です。1.0 は 9 m で、コート外は 0〜1 の外側の値になります。`court_geom.classify` が Zone・Sub・area・ext を算出します。ラインはコートに含みます。ext の閾値は設定で変更でき、値は記録した時点の設定で算出します。

入力方法は 2 つあります。

- **コート図:** 図の上の指定が、そのまま座標になります。
- **画像モード（任意。numpy と Pillow が必要）:** 画像上のクリックを、次の手順で座標に変換します。

1. 基準点を決めます。自動校正は、会場プロファイル（床の色）でラインを検出して RANSAC で当てはめます。手動校正は 4 点以上（両サイドライン上に各 2 点以上）を指定します。
2. レンズ歪みを除算モデル（係数 k）で補正し、DLT で射影変換行列 H を求めます。
3. クリック位置を補正して H の逆変換にかけ、座標にします。1 px あたりの床上の距離も返します。

再投影誤差の RMS が 2.5 px 以下なら good、5 px 以下なら warn、それより大きいと bad です。基準点が 6 点未満の場合は nocheck（誤差を評価できない）です。画像はリクエストの中で処理し、ファイルに保存しません。この値は画素上の当てはめの指標で、床上の実測精度ではありません。

## HTTP API

`127.0.0.1` だけで待ち受けます。POST の本文は JSON のオブジェクトです。

ブラウザで開いた別のページからの要求を防ぐため、次の要求を拒否します。

- `Host` が `127.0.0.1` または `localhost`（待ち受けポート）でない要求（403）。DNS リバインディングの対策です。
- `Origin` が `Host` と異なる POST（403）。`Origin` の無い要求は受け付けます。
- `Content-Type` が `application/json` でない POST（415）。

| メソッドとパス | 役割 | 書込み先 |
| --- | --- | --- |
| GET `/`、`/index.html` | 画面 | |
| GET `/state` | 直近の記録、試合の一覧、版 | |
| GET `/matrix` | 定義表 | |
| GET `/layout` | コート図の Zone / Sub の配置 | |
| GET `/profiles` | 会場プロファイルと基準点の一覧 | |
| POST `/classify` | 座標 → Zone / Sub / area / ext | |
| POST `/parse_ts` | 映像時刻の表記を整える | |
| POST `/autofill` | 自動算出される値の確認 | |
| POST `/settings` | ext の閾値を保存 | `data/position_settings.json` |
| POST `/profile_save` | 会場プロファイルを保存 | `config/venue_profiles.json` |
| POST `/profile_lens` | プロファイルのレンズ係数を保存 | `config/venue_profiles.json` |
| POST `/calib_auto`、`/calib_manual` | 校正 | |
| POST `/overlay` | 画像に重ねる線の座標 | |
| POST `/pix2court` | 画素 → コート座標 | |
| POST `/confirm` | START の追加、または編集中の行の位置の更新 | DB、位置ログ |
| POST `/set_pos` | `id` を指定して位置を再設定 | DB、位置ログ |
| POST `/update_fields` | 詳細項目と得点の更新 | DB |
| POST `/cancel` | 直前の行の取り消し | DB |
| POST `/load_row`、`/find_rows` | 行の読み込み、ラリー内の行の検索 | |
| POST `/add_match`、`/update_match` | 試合の登録・訂正 | DB |

本文や `Content-Length` が不正な場合は 400、存在しないパスは 404、それ以外の失敗（入力の検査エラーを含む）は 500 です。失敗時の本文は `{"ok": false, "error": "..."}` です（404 を除く）。

## 制限事項

- 認証はありません。要求元の検査はブラウザ経由の要求が対象で、同じ PC の別のプログラムからの要求は防げません。使わないときは終了してください。
- 入力の検査エラーも 500 で返り、400 と区別していません。
- 設定と会場プロファイルの書込みは、排他制御の対象外です。
- 画像モードの自動校正（`/calib_auto`）の実処理には、テストがありません。
- ロスターを登録する画面はありません。CSV から `src/import_roster.py` で登録します。
- `reception`、`set`、`return` の定義は暫定です。

## 拡張点

位置の種類（start / touch / land）は、`schema.POSITION_GROUPS` の表で管理しています。DDL、行の整形、データ辞書は、この表を参照します。

種類を追加するには、この表への 1 行のほかに、定義表の `positions`、位置の説明、画面の対応が必要です。DDL が変わるため、既存の DB は `migrate_db.py` で移行します（追加する列は空欄になります）。

攻撃者の位置などの記録は、拡張の候補で、実装していません。
