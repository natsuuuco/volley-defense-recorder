テストの手順メモ

■ 単体・API テスト（pytest。映像・画面ショット不要）
- 必要: pip install -r requirements-dev.txt（pytest、numpy、Pillow、playwright。画面テストは、加えて playwright install chromium）
- 実行（リポジトリのルートで）:  python -m pytest
- 画面テストを除く:  python -m pytest -m "not ui"
- 主な対象:
    test_court_geom.py / test_fields.py / test_record_ops.py / test_match_ops.py … 純関数（座標の判定、項目定義、値の検査）
    test_schema.py / test_store.py / test_migrate_db.py … DB（スキーマ、保存層、移行）
    test_check_data.py / test_check_data_exit_codes.py / test_renumber_rally_seq.py … 検査・保守スクリプト
    test_recorder_http.py … HTTP の各エンドポイントと異常系（メモリ上の DB と実サーバー）
    test_scenario_flow.py … 記録の一連の流れ（cover / dig / reception / set / return）と、合成データの全行のリプレイ
    test_calibration_roundtrip.py … 校正の往復（合成カメラの画素 → /calib_manual → /pix2court で床の座標へ戻す。/overlay の線・ラベルも）
    test_ui.py … 画面（recorder.html）のテスト。マーカー ui。下の「画面テスト」
    test_generate_sample_data.py … 合成データの生成
    test_import_roster.py … CSV からのロスター登録
    test_recorder_cli.py … recorder.py の引数（--help、不明な引数の拒否）
- 共通の補助: conftest.py（api フィクスチャ）、http_support.py（サーバー起動、API クライアント）。
  recorder.py のグローバル（STORE、ログ、バックアップ、設定）は monkeypatch で tmp_path に差し替える。data/ と config/ は変更しない。
- 対象選手の値は定義表から取得している（旧値は使わない。tests/test_stale_values.py が検査する）。

■ 画面テスト（tests/test_ui.py。マーカー ui。画像・映像・実データ不要）
- 必要: pip install playwright && playwright install chromium
- 実行:  python -m pytest tests/test_ui.py      （画面テストだけ）
         python -m pytest -m "not ui"           （画面テストを除く）
- Playwright または Chromium が使えない環境では、テストはスキップされる（pytest は成功で終わる）。
  環境変数 REQUIRE_UI=1 のときは、スキップではなく失敗にする（CI での設定漏れを見逃さないため）。
    PowerShell:  $env:REQUIRE_UI="1"; python -m pytest tests/test_ui.py
- サーバーは conftest.py の api フィクスチャ（メモリ上の DB、試合 M1・対象選手 #20 を登録済み）を使う。各テストは独立している。
- 座標は画面の関数（setDraftFromXY）で直接指定する。確認項目: 表示順（display_order）、none 固定項目の非表示、attack_tempo のキー割当、
  START → TOUCH → 詳細更新が同じ id、id での読込・検索・位置の上書き、未登録の試合の拒否と取消、試合の登録・訂正、
  ball_trajectory（cover で result=point → none 固定。画面の表示と保存値が一致すること）。

■ 校正の往復テスト（tests/test_calibration_roundtrip.py）の考え方
- 合成のカメラ（ピンホール＋レンズ歪み k=0.028）で、床の既知の点を画素に投影する。順方向は court_calib を使わず、テスト内で独立に書いている。
- 限界: 向き（side と x・y の対応）の規則は、court_calib のドキュメントの定義をテストに書き写したもの。定義そのものの誤りは検出できない。

■ CI（.github/workflows/ci.yml）
- 依存は requirements.txt（実行用）と requirements-dev.txt（テスト用）。CI はこの2つだけを読む。対応する Python は 3.10 以上。
- ジョブ test: python -m pytest -m "not ui"。ubuntu × 3.10、ubuntu × 3.12、windows × 3.10 の3本。
- ジョブ ui: REQUIRE_UI=1、playwright install --with-deps chromium の後に python -m pytest -m ui。ubuntu × 3.10 のみ。
- テスト件数は増減するため、CI のログを参照。
