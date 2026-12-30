-- 分析用ビュー（SQLite 3.25 以上）。第1〜3弾の集計を、v_stats を元に SQL で再現する。
--
-- 一時ビュー（TEMP VIEW）として、接続ごとに作る。DB ファイルは変更しない（schema.py の ddl_digest に影響しない）。
-- 読み込みは src/analysis_views.py の load()、または SqliteStore.load_analysis_views()。何度読み込んでも同じ結果。
-- 関数 hyp(dx, dy)（√(dx²+dy²)）は、load() が接続に登録する。
--
-- 単位: 位置は m（座標 1.0 = 9 m）。深さ = ネットからの距離（y）、左右 = x。
--
-- ビューの関係:
--   v_stats（永続）
--     ├─ a_cover_ready … カバー（cover_ready = ready）の位置          第1弾・第2弾
--     └─ a_dig_subject … 対象選手が触球したディグの移動距離         第3弾
--   a_values（series, grp, id, v の縦持ち） → a_ranked → a_quantile → a_stats（n・四分位・件数）
--
-- 分位数は線形補間（numpy・pandas の既定と同じ）。位置 = (n-1)×p、値 = v[lo] + (v[lo+1]-v[lo])×(位置-lo)。

DROP VIEW IF EXISTS temp.a_stats;
DROP VIEW IF EXISTS temp.a_quantile;
DROP VIEW IF EXISTS temp.a_ranked;
DROP VIEW IF EXISTS temp.a_values;
DROP VIEW IF EXISTS temp.a_dig_move_far;
DROP VIEW IF EXISTS temp.a_dig_subject;
DROP VIEW IF EXISTS temp.a_cover_counts;
DROP VIEW IF EXISTS temp.a_cover_ready;

-- ---------- 入力 ----------

-- カバーのうち、構えている（ready）ときの位置。moving（移動途中）は構えの位置取りではないため含めない。
CREATE TEMP VIEW a_cover_ready AS
SELECT id, match_id, spiker, attack_tempo, cover_block_count,
       start_pos_x * 9.0 AS x_m,
       start_pos_y * 9.0 AS y_m
FROM v_stats
WHERE action_type = 'cover' AND cover_ready = 'ready'
  AND start_pos_x IS NOT NULL AND start_pos_y IS NOT NULL;

-- カバーの記録行数（位置あり）。ready の割合の確認用。
CREATE TEMP VIEW a_cover_counts AS
SELECT cover_ready, COUNT(*) AS n
FROM v_stats
WHERE action_type = 'cover' AND start_pos_x IS NOT NULL AND start_pos_y IS NOT NULL
GROUP BY cover_ready;

-- 対象選手が触球したディグ。移動距離 = 攻撃のインパクト時点の足元（start）→ 触球位置（touch）の直線距離。
-- 触球位置がコート外の行も含む。触れなかった行（toucher が subject 以外）は含めない。
CREATE TEMP VIEW a_dig_subject AS
SELECT id, match_id, opponent, "set" AS set_no, score_us, score_them, video_timestamp, excel_row,
       attack_type,
       hyp(touch_pos_x * 9.0 - start_pos_x * 9.0, touch_pos_y * 9.0 - start_pos_y * 9.0) AS dist_m
FROM v_stats
WHERE action_type = 'dig' AND toucher = 'subject'
  AND start_pos_x IS NOT NULL AND start_pos_y IS NOT NULL
  AND touch_pos_x IS NOT NULL AND touch_pos_y IS NOT NULL;

-- 3 m 以上動いたディグ（第3弾の個別表示）。長い順。
CREATE TEMP VIEW a_dig_move_far AS
SELECT id, dist_m, attack_type, opponent, set_no, score_us, score_them, video_timestamp, excel_row
FROM a_dig_subject
WHERE dist_m >= 3
ORDER BY dist_m DESC, id;

-- ---------- 縦持ち（系列 series、集団 grp、行 id、値 v） ----------
--
-- cover_depth_m    ネットからの距離。grp: all / spiker=N / tempo=quick / tempo=other / tempo=…|blockers=N
-- cover_lateral_m  左右の位置。grp: spiker=N
-- dig_move_m       ディグの移動距離。grp: all / attack_type=…
-- tempo: quick と、それ以外（other・none・未記録（NULL）を含む）の2値。quick 以外は「quick ではない」全て。

CREATE TEMP VIEW a_values AS
SELECT 'cover_depth_m' AS series, 'all' AS grp, id, y_m AS v FROM a_cover_ready
UNION ALL
SELECT 'cover_depth_m', 'spiker=' || spiker, id, y_m FROM a_cover_ready WHERE spiker IS NOT NULL
UNION ALL
SELECT 'cover_lateral_m', 'spiker=' || spiker, id, x_m FROM a_cover_ready WHERE spiker IS NOT NULL
UNION ALL
SELECT 'cover_depth_m', 'tempo=' || CASE WHEN attack_tempo IS 'quick' THEN 'quick' ELSE 'other' END, id, y_m
FROM a_cover_ready
UNION ALL
SELECT 'cover_depth_m',
       'tempo=' || CASE WHEN attack_tempo IS 'quick' THEN 'quick' ELSE 'other' END
                || '|blockers=' || cover_block_count, id, y_m
FROM a_cover_ready WHERE cover_block_count IS NOT NULL
UNION ALL
SELECT 'dig_move_m', 'all', id, dist_m FROM a_dig_subject
UNION ALL
SELECT 'dig_move_m', 'attack_type=' || attack_type, id, dist_m FROM a_dig_subject WHERE attack_type IS NOT NULL;

-- 昇順の順位 r（0 始まり）と件数 n。同値は id で順序を固定する。
CREATE TEMP VIEW a_ranked AS
SELECT series, grp, id, v,
       ROW_NUMBER() OVER (PARTITION BY series, grp ORDER BY v, id) - 1 AS r,
       COUNT(*)     OVER (PARTITION BY series, grp)                  AS n
FROM a_values;

-- 四分位（p = 0.25 / 0.5 / 0.75）。線形補間。
CREATE TEMP VIEW a_quantile AS
WITH ps(p) AS (VALUES (0.25), (0.5), (0.75)),
pos AS (
  SELECT DISTINCT series, grp, ps.p AS p,
         CAST((n - 1) * ps.p AS INTEGER)                              AS lo,
         (n - 1) * ps.p - CAST((n - 1) * ps.p AS INTEGER)             AS frac
  FROM a_ranked CROSS JOIN ps
)
SELECT pos.series, pos.grp, pos.p,
       lo_row.v + (COALESCE(hi_row.v, lo_row.v) - lo_row.v) * pos.frac AS q
FROM pos
JOIN a_ranked lo_row ON lo_row.series = pos.series AND lo_row.grp = pos.grp AND lo_row.r = pos.lo
LEFT JOIN a_ranked hi_row ON hi_row.series = pos.series AND hi_row.grp = pos.grp AND hi_row.r = pos.lo + 1;

-- 系列・集団ごとの要約。
--   n_le_3      v が 3 以下（深さの「ネットから 3 m 以内」）
--   n_ge_3      v が 3 以上、n_ge_1 が 1 以上、n_lt_0_5 が 0.5 未満（移動距離）
-- 閾値の列は全系列に付くが、意味があるのは上記の系列のみ。
CREATE TEMP VIEW a_stats AS
SELECT s.series, s.grp,
       COUNT(*) AS n,
       MIN(s.v) AS min_v,
       MAX(s.v) AS max_v,
       (SELECT q FROM a_quantile x WHERE x.series = s.series AND x.grp = s.grp AND x.p = 0.25) AS q25,
       (SELECT q FROM a_quantile x WHERE x.series = s.series AND x.grp = s.grp AND x.p = 0.5)  AS median,
       (SELECT q FROM a_quantile x WHERE x.series = s.series AND x.grp = s.grp AND x.p = 0.75) AS q75,
       SUM(s.v <= 3)  AS n_le_3,
       SUM(s.v >= 3)  AS n_ge_3,
       SUM(s.v >= 1)  AS n_ge_1,
       SUM(s.v < 0.5) AS n_lt_0_5
FROM a_values s
GROUP BY s.series, s.grp;
