# データ辞書

<!-- このファイルは src/gen_data_dictionary.py が生成します。直接編集しないでください。 -->

定義表の版: `0.4.0-provisional` ／ スキーマの版: `1`

## ER 図

図には、キーと主な列だけを示します。実線は外部キー、破線は外部キーを持たない論理的な参照です。

```mermaid
erDiagram
    matches ||--o{ stats : "match_id"
    matches ||--o{ stats_excluded : "match_id"
    roster |o..o{ matches : "team + subject_no（外部キーなし）"
    matches {
        TEXT match_id PK
        TEXT team
        INTEGER subject_no
    }
    roster {
        TEXT team PK
        INTEGER number PK
    }
    stats {
        INTEGER id PK
        TEXT match_id FK
        TEXT action_type
        INTEGER rally_seq
    }
    stats_excluded {
        INTEGER id PK
        TEXT match_id FK
        TEXT excluded_reason
    }
    schema_meta {
        TEXT key PK
        TEXT value
    }
```

## 共通の規則

- 空欄（NULL）は「未確認」または「対象外」、`none` は「定義上の該当なし」です。
- DB の制約は値域だけです。`action_type` ごとの必須・固定・対象外は、入力時の処理と `check_data.py` が扱います。
- 座標は、x が守備側からネットに向かって左(0)→右(1)、y がネット(0)→エンドライン(1)です。1.0 は 9 m です。

## matches（試合）

| 列 | 型 | 制約 | 値域 | 説明 |
| --- | --- | --- | --- | --- |
| `match_id` | TEXT | PK | 空文字は不可 | 大会略号＋試合日で一意（例: SAMPLE-20260108） |
| `season` | TEXT | 必須 |  | 例: 2026-27 |
| `team` | TEXT | 必須 |  | 自チーム（チーム識別子。例: example_team） |
| `opponent` | TEXT | 必須 |  | 大会公式表記に合わせる |
| `date` | TEXT | 必須 | `YYYY-MM-DD`（実在する日付） | YYYY-MM-DD |
| `subject_no` | INTEGER | 必須 | 0〜99 | 対象選手の背番号（試合ごとに設定） |

## roster（ロスター）

| 列 | 型 | 制約 | 値域 | 説明 |
| --- | --- | --- | --- | --- |
| `team` | TEXT | PK |  | チーム識別子 |
| `number` | INTEGER | PK | 0〜99 | 背番号 |
| `position` | TEXT |  |  | ポジション |
| `family_name` | TEXT |  |  | 姓 |
| `given_name` | TEXT |  |  | 名 |
| `note` | TEXT |  |  | 備考 |

## stats（記録（1 行 = 1 プレー））

| 列 | 型 | 制約 | 値域 | 説明 |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | PK |  | 行の識別子（自動採番）。画面と HTTP API は、この値で行を指定する |
| `match_id` | TEXT | 必須 | `matches.match_id` を参照 | 大会略号＋試合日で一意（例: SAMPLE-20260108） |
| `set_no` | INTEGER | 必須 | 1〜5 | 1〜5 |
| `score_us` | INTEGER | 必須 | 0〜99 | 当該プレー時点の自チーム得点 |
| `score_them` | INTEGER | 必須 | 0〜99 | 当該プレー時点の相手得点 |
| `action_type` | TEXT | 必須 | `dig` / `cover` / `reception` / `set` / `return` | dig / cover / reception / set / return。1レコード＝1つの分析対象行動 |
| `video_seconds` | INTEGER | 必須 | 0〜86399 | 起点の映像時刻（秒）。v_stats の video_timestamp は h:mm:ss の文字列 |
| `rally_seq` | INTEGER | 必須 | 1 以上 | 試合内で、対象選手が関与して記録したラリーの連番（セットをまたぐ。各試合の最初のラリーを 1 とする）。同一ラリーの複数レコードは同じ番号。記録していないラリーは数えない（欠番なし）。実ラリーは (set, score_us+score_them) で識別できる |
| `spiker` | INTEGER |  | 0〜99 | dig＝相手攻撃者 / cover＝味方攻撃者 |
| `attack_tempo` | TEXT |  | `quick` / `other` / `none` | quick＝アタッカーが、セッターのトス（ボールがセッターの手を離れる）より前に踏み切って跳ぶ攻撃（映像と実況解説で確認。ポジションでは定義しない） / other＝quick以外の攻撃 / none＝判定不能（トスや踏み切りが映像で確認できない。集計では別層）。分析では quick／other の2値で扱う |
| `attack_type` | TEXT |  | `spike` / `feint` / `off_speed` / `chance_ball` / `none` | spike / feint / off_speed＝攻撃の打ち方、chance_ball＝球の種類（打ち方の区分とは別の軸。記録上は攻撃の種類として扱う）。攻撃者の位置（後衛等）は記録しないため専用の値は持たない |
| `attack_course` | TEXT |  | `straight` / `cross` / `none` | スパイカーからストレート方向へ抜ける＝straight / 対角方向＝cross（ブロックがストレートを締めてクロスが中央寄りに見える場合もcross）/ 中央で方向性が明確でない＝無理に決めずnone |
| `dig_touch_quality` | TEXT |  | `block_touch` / `block_touch_slowed` / `unclear` / `none` | none＝味方ブロック接触なし / block_touch＝接触あり・勢い減衰なし / block_touch_slowed＝接触で勢いが明確に弱まった / unclear＝スロー再生・実況でも確認できない（ラリーが続きリプレイがない場合を含む）。推測で他の値にせず、集計では別層として扱う |
| `cover_block_count` | INTEGER |  | `1` / `2` / `3` / `none` | 味方の攻撃に対する相手のブロック枚数（1 / 2 / 3） / none＝ブロックなし（dig は none 固定。自動） |
| `ball_trajectory` | TEXT |  | `net_front` / `back_zone` / `none` | net_front＝ブロック等に当たってネット前方向へ落ちるボール（勢いが落ちてネット際に落ちるものを含む） / back_zone＝後方へ抜けるボール / none＝軌道分類不要／ブロックに接触せず直接アウト／result=point（相手コートに決まった・ブロックアウトを含む）は none 固定（自動） / 味方が処理した後の動きは反映しない（ブロック反発の方向を記録し、判別できなければ none。処理の経緯は notes） |
| `cover_ready` | TEXT |  | `ready` / `moving` / `none` | ready＝所定位置に到達して停止し、インパクト時点まで維持 / moving＝インパクト時点でも移動中（歩いている場合を含む）/ none＝dig 行の固定値（cover では欠番。記録しない）。判定時点は味方攻撃のインパクト時点。判断に迷う場合は moving |
| `cover_status` | TEXT |  | `actual` / `prepared_only` / `none` | actual＝カバーが実際に発生し対象選手がボールに触った / prepared_only＝位置取り・準備はしたが実際のカバーは発生しなかった / none＝カバー対象外。自動: cover_ready=none→none / ready・moving かつ toucher=subject→actual / それ以外→prepared_only |
| `toucher` | TEXT |  | `subject` / `teammate` / `unclear` / `none` | subject＝対象選手が触球 / teammate＝味方が処理 / unclear＝確定できない / none＝誰も触れず落下 |
| `next_toucher` | INTEGER |  | 0〜99 / `none` | 起点後、対象選手以外で最初に触れた同チームの選手の背番号。対象選手が触球した場合は、その次に触れた同チームの選手（setではアタッカー）。toucher=teammate の場合は、処理した味方の背番号。誰も触れない（落下／相手コートへ返球）ならnone |
| `is_setter_absent` | TEXT |  | `true` / `false` | true＝セッターがコートにいない（例: サーブ時に、セッターがオポジットと交代する一時的なローテ）/ false＝セッターがコートにいる。セッターがいるのに返せなかったのか、いないため別の選手がトスを上げたのかを区別する分析軸（評価補正には使わない） |
| `evaluation` | TEXT |  | `#` / `+` / `-` / `/` / `=` / `none` | prepared_only等、実際の結果を評価しない場合はnone。ノータッチでの「=」は、ボールがコート内に落下した場合のみ（dig/reception）。コート外・観客席へ出た場合はnone（落下位置はlandに記録。観客席はland=none） |
| `result` | TEXT |  | `point` / `lost` / `rally` | その行動の直後にラリーが決着したか。point＝自チームの得点で決着（例: 対象選手の返球が相手コートに落下）/ lost＝失点で決着（自コートへの落下、コート外、ネット等）/ rally＝決着せずラリーが続く（味方が処理して続く場合、相手コートへ返って続く場合を含む）。ラリー全体の勝敗ではない。対象選手の触球後、次の同チームの接触でラリーが決着した場合（コート外・ネット・自コートへの落下、または相手コートへ直接決まった場合）も、その決着（point / lost）とする。次の接触が成功してラリーが続く場合は rally とする |
| `review_flag` | TEXT |  | `recheck` / `support` / `airborne` / `uncertain` / `none` | support＝床の支持位置(手・膝・体幹)で記録 / airborne＝接触の瞬間に空中（踏切位置を記録）/ uncertain＝位置を確定できず空欄 / recheck＝要再確認。none以外はnotesにも理由を記載。※到達可能性・責務はreview_flagに含めず、notesのタグで記録 |
| `notes` | TEXT |  | 自由記述 | 確認した事実と推測を分けて記述。責務タグ（toucher=noneかつコート内落下の行のみ）: [resp:self] / [resp:teammate]＋近い味方の背番号 / [resp:shared]（お見合い）。タグなし＝未判定。範囲外: [unreachable:stands]。ダイレクト攻撃（自チームの乱れから直接返ったボールへの相手攻撃）: [direct] |
| `start_pos_zone` | INTEGER |  | 1〜6 / `none` | 座標から自動算出（Zone 1〜6、Sub 1〜9） |
| `start_pos_sub` | INTEGER |  | 1〜9 / `none` | 座標から自動算出（Zone 1〜6、Sub 1〜9） |
| `start_pos_x` | REAL |  | -1.5〜2.5 | 起点時点の対象選手の位置。0〜1、1.0=9m。座標が正で、Zone/Subはこの座標から算出 |
| `start_pos_y` | REAL |  | -1.5〜2.5 | 起点時点の対象選手の位置。0〜1、1.0=9m。座標が正で、Zone/Subはこの座標から算出 |
| `touch_pos_zone` | INTEGER |  | 1〜6 / `none` | 触球しなければnone。コート外はnone |
| `touch_pos_sub` | INTEGER |  | 1〜9 / `none` | 触球しなければnone。コート外はnone |
| `touch_pos_area` | TEXT |  | `court` / `outside_left` / `outside_right` / `outside_front` / `outside_back` / `outside_corner` / `none` | court / outside_left / outside_right / outside_back / outside_front / outside_corner / none |
| `touch_pos_ext` | TEXT |  | `level1` / `level2` / `level3` / `none` | コート外のみ。自コート矩形からの最短距離の区分（level1 ≦ 1m、level2 ≦ 3m、level3 それ以上。閾値は設定で変更可）。実測mではない |
| `touch_pos_x` | REAL |  | -1.5〜2.5 | 対象選手が実際に触球した位置。触球しなければ空欄 |
| `touch_pos_y` | REAL |  | -1.5〜2.5 | 対象選手が実際に触球した位置。触球しなければ空欄 |
| `ball_land_zone` | INTEGER |  | 1〜6 / `none` | コート外・通常の成功プレーはnone |
| `ball_land_sub` | INTEGER |  | 1〜9 / `none` | コート外・通常の成功プレーはnone |
| `ball_land_area` | TEXT |  | `court` / `outside_left` / `outside_right` / `outside_front` / `outside_back` / `outside_corner` / `none` | touch_pos_area と同じ区分 |
| `ball_land_ext` | TEXT |  | `level1` / `level2` / `level3` / `none` | touch_pos_ext と同じ区分 |
| `ball_land_x` | REAL |  | -1.5〜2.5 | 次の選手が触れずに最終的に落下・場外となった位置 |
| `ball_land_y` | REAL |  | -1.5〜2.5 | 次の選手が触れずに最終的に落下・場外となった位置 |
| `excel_row` | INTEGER |  |  | 外部データから取り込んだ行の、元の行番号。画面で記録した行は空欄 |

## stats_excluded（除外した行の退避先）

列は `stats` と同じで、次の列が加わります。

| 列 | 型 | 制約 | 値域 | 説明 |
| --- | --- | --- | --- | --- |
| `excluded_reason` | TEXT |  |  | stats から除外した理由 |

## schema_meta（版の管理）

| 列 | 型 | 制約 | 値域 | 説明 |
| --- | --- | --- | --- | --- |
| `key` | TEXT | PK |  | 項目名（schema_version / matrix_version / ddl_digest） |
| `value` | TEXT | 必須 |  | 値 |

## action_type ごとの入力規則

`R` = 必須入力(◎)、`O` = 条件付き(○)、`N` = none固定(自動)、`-` = 空欄(対象外)、`AUTO` = 自動算出、`F:値` = 固定値(自動)

| 項目 | dig | cover | reception | set | return |
| --- | --- | --- | --- | --- | --- |
| `spiker` | R | R | - | - | - |
| `attack_tempo` | N | R | - | - | - |
| `attack_type` | R | N | - | - | - |
| `attack_course` | R | N | - | - | - |
| `dig_touch_quality` | R | N | - | - | - |
| `cover_block_count` | N | R | - | - | - |
| `ball_trajectory` | N | R | - | - | - |
| `cover_ready` | N | R | - | - | - |
| `cover_status` | N | AUTO | - | - | - |
| `toucher` | R | R | R | F:subject | F:subject |
| `next_toucher` | R | R | R | R | - |
| `is_setter_absent` | R | R | R | - | - |
| `evaluation` | R | R | R | R | - |
| `result` | R | R | R | R | R |
| `review_flag` | R | R | R | R | R |
| `notes` | O | O | O | O | O |

位置の列の規則:

| 位置（列の接頭辞） | dig | cover | reception | set | return |
| --- | --- | --- | --- | --- | --- |
| start（`start_pos_*`） | R | R | R | R | R |
| touch（`touch_pos_*`） | O | O | O | R | R |
| land（`ball_land_*`） | O | O | O | - | - |

- touch: ○＝toucherがsubjectのとき必須。subject以外(teammate/none)なら none で確定
- land: ○＝対象選手が触れなかった／触球後に次の選手が触れず落下した場合。該当なしは none で確定。対象選手が触球し、next_toucher が背番号の場合は none を自動入力（未入力のときのみ）。reception もノータッチのときは記録する（「=」のコート内外の判定に必要）。cover で result=point（相手コートへの落下、ブロックアウトを含む）の行は land を記録しない（空欄＝対象外）。映像から確認できない場合も空欄（未確認）

条件付きの固定値:

- `action_type=cover`、`result=point` のとき、`ball_trajectory=none`

## v_stats（ビュー）

`stats` と `matches` を `match_id` で結合した 47 列のビューです。集計はこのビューを読みます。

- `matches` から加わる列: `season`、`team`、`opponent`、`date`、`subject_no`
- `set` は `stats.set_no` の別名です。
- `video_timestamp` は `video_seconds` を h:mm:ss にした文字列です。

列順: `id`, `match_id`, `season`, `team`, `opponent`, `date`, `set`, `score_us`, `score_them`, `action_type`, `video_timestamp`, `video_seconds`, `rally_seq`, `spiker`, `attack_tempo`, `attack_type`, `attack_course`, `dig_touch_quality`, `cover_block_count`, `ball_trajectory`, `cover_ready`, `cover_status`, `toucher`, `next_toucher`, `is_setter_absent`, `evaluation`, `result`, `review_flag`, `notes`, `start_pos_zone`, `start_pos_sub`, `start_pos_x`, `start_pos_y`, `touch_pos_zone`, `touch_pos_sub`, `touch_pos_area`, `touch_pos_ext`, `touch_pos_x`, `touch_pos_y`, `ball_land_zone`, `ball_land_sub`, `ball_land_area`, `ball_land_ext`, `ball_land_x`, `ball_land_y`, `subject_no`, `excel_row`
