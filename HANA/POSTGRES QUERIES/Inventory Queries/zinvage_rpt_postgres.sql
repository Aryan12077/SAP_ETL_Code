/* ZINVAGE_RPT - S/4HANA stock ageing. Same query as the portal pipeline "Inventory ageing (HANA)" (step version 5).
   Reads the staging tables sap_stg_hana.stg_sap_ageing_* in PICFARE_HANA, which that pipeline fills:
   run the pipeline once before running this query. */
/* Stock ageing for S/4HANA, following ZINVAGE_RPT (program ZMATERIAL_AGE_NEW_1), its default options:
   batch wise, with values. One row per plant, material, storage location, batch, special stock and sales order.
   All material documents (MATDOC) up to today are netted per age bucket. When issues are higher than receipts in a
   bucket, the rest is taken from the oldest stock first; what no older stock covers is dropped, as in the report.
   Movement 303: receipts are ignored; issues lower the total but not the buckets, as in the report
   (see "Difference Qty").
   Not included: batch dates from ZOLDAGEDATE, Division and Beam No. (Z tables not in the metadata registry). */
WITH docs AS (
    SELECT
        TRIM(m.werks) AS werks, TRIM(m.matnr) AS matnr, TRIM(m.lgort) AS lgort, TRIM(m.charg) AS charg,
        TRIM(m.meins) AS meins, TRIM(m.sobkz) AS sobkz, TRIM(m.mat_kdauf) AS kdauf, TRIM(m.mat_kdpos) AS kdpos,
        TRIM(m.mat_pspnr) AS pspnr,
        TRIM(m.shkzg) AS shkzg,
        (TRIM(m.bwart) = '303') AS is_303,
        TO_DATE(TRIM(m.budat), 'YYYYMMDD') AS budat,
        NULLIF(REPLACE(TRIM(m.menge), '-', ''), '')::NUMERIC * CASE WHEN m.menge LIKE '%-%' THEN -1 ELSE 1 END AS menge
    FROM sap_stg_hana.stg_sap_ageing_matdoc m
    WHERE TRIM(m.lgort) <> ''
      AND COALESCE(TRIM(m.sobkz), '') <> 'F'
      AND TRIM(m.budat) <= TO_CHAR(CURRENT_DATE, 'YYYYMMDD')
      AND m.erfmg NOT LIKE '%-%'
      AND NULLIF(TRIM(m.erfmg), '')::NUMERIC > 0
),

/* Stock per batch: receipts (S) minus issues (H) */
grp AS (
    SELECT
        d.werks, d.matnr, d.lgort, d.charg, d.meins, d.sobkz, d.kdauf, d.kdpos, d.pspnr,
        SUM(CASE WHEN d.shkzg = 'S' AND NOT d.is_303 THEN d.menge WHEN d.shkzg = 'H' THEN -d.menge ELSE 0 END) AS tot_qty,
        MIN(d.budat) AS first_date
    FROM docs d
    GROUP BY d.werks, d.matnr, d.lgort, d.charg, d.meins, d.sobkz, d.kdauf, d.kdpos, d.pspnr
    HAVING SUM(CASE WHEN d.shkzg = 'S' AND NOT d.is_303 THEN d.menge WHEN d.shkzg = 'H' THEN -d.menge ELSE 0 END) <> 0
),

/* Net quantity per age bucket (0 = newest, 10 = oldest) */
net AS (
    SELECT
        d.werks, d.matnr, d.lgort, d.charg, d.meins, d.sobkz, d.kdauf, d.kdpos, d.pspnr,
        CASE
             WHEN CURRENT_DATE - d.budat <= 30 THEN 0
             WHEN CURRENT_DATE - d.budat <= 60 THEN 1
             WHEN CURRENT_DATE - d.budat <= 90 THEN 2
             WHEN CURRENT_DATE - d.budat <= 120 THEN 3
             WHEN CURRENT_DATE - d.budat <= 150 THEN 4
             WHEN CURRENT_DATE - d.budat <= 365 THEN 5
             WHEN CURRENT_DATE - d.budat <= 730 THEN 6
             WHEN CURRENT_DATE - d.budat <= 1095 THEN 7
             WHEN CURRENT_DATE - d.budat <= 1460 THEN 8
             WHEN CURRENT_DATE - d.budat <= 1825 THEN 9
             ELSE 10 END AS bucket,
        SUM(CASE WHEN d.shkzg = 'S' THEN d.menge WHEN d.shkzg = 'H' THEN -d.menge ELSE 0 END) AS q
    FROM docs d
    WHERE NOT d.is_303 AND d.menge > 0
    GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9, 10
),

/* First in, first out: running stock from oldest to newest, never below zero */
run AS (
    SELECT n.*,
        SUM(n.q) OVER w AS s,
        COALESCE(SUM(GREATEST(n.q, 0)) OVER (PARTITION BY n.werks, n.matnr, n.lgort, n.charg, n.meins, n.sobkz, n.kdauf, n.kdpos, n.pspnr
                                    ORDER BY n.bucket ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING), 0) AS newer
    FROM net n
    WINDOW w AS (PARTITION BY n.werks, n.matnr, n.lgort, n.charg, n.meins, n.sobkz, n.kdauf, n.kdpos, n.pspnr
                 ORDER BY n.bucket DESC)
),

fin AS (
    SELECT r.*,
        SUM(r.q) OVER g - LEAST(0, MIN(r.s) OVER g) AS stock_left
    FROM run r
    WINDOW g AS (PARTITION BY r.werks, r.matnr, r.lgort, r.charg, r.meins, r.sobkz, r.kdauf, r.kdpos, r.pspnr)
),

/* What is left sits in the newest receipts */
kept AS (
    SELECT f.werks, f.matnr, f.lgort, f.charg, f.meins, f.sobkz, f.kdauf, f.kdpos, f.pspnr, f.bucket,
        GREATEST(0, LEAST(GREATEST(f.q, 0), f.stock_left - f.newer)) AS left_qty
    FROM fin f
),

buckets AS (
    SELECT k.werks, k.matnr, k.lgort, k.charg, k.meins, k.sobkz, k.kdauf, k.kdpos, k.pspnr,
        SUM(k.left_qty) FILTER (WHERE k.bucket = 0) AS q0,
        SUM(k.left_qty) FILTER (WHERE k.bucket = 1) AS q1,
        SUM(k.left_qty) FILTER (WHERE k.bucket = 2) AS q2,
        SUM(k.left_qty) FILTER (WHERE k.bucket = 3) AS q3,
        SUM(k.left_qty) FILTER (WHERE k.bucket = 4) AS q4,
        SUM(k.left_qty) FILTER (WHERE k.bucket = 5) AS q5,
        SUM(k.left_qty) FILTER (WHERE k.bucket = 6) AS q6,
        SUM(k.left_qty) FILTER (WHERE k.bucket = 7) AS q7,
        SUM(k.left_qty) FILTER (WHERE k.bucket = 8) AS q8,
        SUM(k.left_qty) FILTER (WHERE k.bucket = 9) AS q9,
        SUM(k.left_qty) FILTER (WHERE k.bucket = 10) AS q10,
        SUM(k.left_qty) AS all_buckets
    FROM kept k
    GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9
),

/* Price: last closed month of this year (MBEWH), otherwise the current price (MBEW). x100 for UGX and RWF. */
hist AS (
    SELECT DISTINCT ON (TRIM(mh.matnr), TRIM(mh.bwkey))
        TRIM(mh.matnr) AS matnr, TRIM(mh.bwkey) AS bwkey,
        NULLIF(REPLACE(TRIM(CASE WHEN TRIM(mh.vprsv) = 'S' THEN mh.stprs ELSE mh.verpr END), '-', ''), '')::NUMERIC AS price
    FROM sap_stg_hana.stg_sap_ageing_mbewh mh
    WHERE COALESCE(TRIM(mh.bwtar), '') = ''
      AND TRIM(mh.lfgja) = TO_CHAR(CURRENT_DATE, 'YYYY')
      AND TRIM(mh.lfmon) <= TO_CHAR(CURRENT_DATE, 'MM')
    ORDER BY TRIM(mh.matnr), TRIM(mh.bwkey), TRIM(mh.lfmon) DESC
),

val AS (
    SELECT TRIM(mb.matnr) AS matnr, TRIM(mb.bwkey) AS bwkey,
        NULLIF(REPLACE(TRIM(CASE WHEN TRIM(mb.vprsv) = 'S' THEN mb.stprs ELSE mb.verpr END), '-', ''), '')::NUMERIC AS price,
        NULLIF(REPLACE(TRIM(mb.salk3), '-', ''), '')::NUMERIC * CASE WHEN mb.salk3 LIKE '%-%' THEN -1 ELSE 1 END AS salk3,
        NULLIF(REPLACE(TRIM(mb.lbkum), '-', ''), '')::NUMERIC * CASE WHEN mb.lbkum LIKE '%-%' THEN -1 ELSE 1 END AS lbkum
    FROM sap_stg_hana.stg_sap_ageing_mbew mb
    WHERE COALESCE(TRIM(mb.bwtar), '') = ''
),

prices AS (
    SELECT g.werks, g.matnr,
        100 * COALESCE(NULLIF(MAX(h.price), 0), MAX(v.price), 0) AS price,
        100 * MAX(CASE WHEN v.lbkum > 0 AND v.salk3 > 0 THEN v.salk3 / v.lbkum END) AS book_price
    FROM (SELECT DISTINCT g0.werks, g0.matnr FROM grp g0) g
    LEFT JOIN hist h ON h.matnr = g.matnr AND h.bwkey = g.werks
    LEFT JOIN val v ON v.matnr = g.matnr AND v.bwkey = g.werks
    GROUP BY g.werks, g.matnr
)

SELECT
    CURRENT_DATE AS "Current Inventory Date",
    g.werks AS "Plant",
    LTRIM(g.matnr, '0') AS "Material Code",
    mk.maktx AS "Material Desc.",
    g.meins AS "Units",
    g.tot_qty AS "Total Stock-QTY",
    CASE WHEN g.tot_qty > 0 THEN ROUND(g.tot_qty * COALESCE(p.book_price, p.price), 2) ELSE 0 END AS "Total Amount",
    CURRENT_DATE - g.first_date AS "Days",
    COALESCE(b.q0, 0) AS "QTY (0-30) Days",
    CASE WHEN g.tot_qty > 0 THEN ROUND(COALESCE(b.q0, 0) * p.price, 2) ELSE 0 END AS "AMT (0-30) Days",
    COALESCE(b.q1, 0) AS "QTY (31-60) Days",
    CASE WHEN g.tot_qty > 0 THEN ROUND(COALESCE(b.q1, 0) * p.price, 2) ELSE 0 END AS "AMT (31-60) Days",
    COALESCE(b.q2, 0) AS "QTY (61-90) Days",
    CASE WHEN g.tot_qty > 0 THEN ROUND(COALESCE(b.q2, 0) * p.price, 2) ELSE 0 END AS "AMT (61-90) Days",
    COALESCE(b.q3, 0) AS "QTY (91-120) Days",
    CASE WHEN g.tot_qty > 0 THEN ROUND(COALESCE(b.q3, 0) * p.price, 2) ELSE 0 END AS "AMT (91-120) Days",
    COALESCE(b.q4, 0) AS "QTY (121-150) Days",
    CASE WHEN g.tot_qty > 0 THEN ROUND(COALESCE(b.q4, 0) * p.price, 2) ELSE 0 END AS "AMT (121-150) Days",
    COALESCE(b.q5, 0) AS "QTY (151-365) Days",
    CASE WHEN g.tot_qty > 0 THEN ROUND(COALESCE(b.q5, 0) * p.price, 2) ELSE 0 END AS "AMT (151-365) Days",
    COALESCE(b.q6, 0) AS "QTY (366-730) Days",
    CASE WHEN g.tot_qty > 0 THEN ROUND(COALESCE(b.q6, 0) * p.price, 2) ELSE 0 END AS "AMT (366-730) Days",
    COALESCE(b.q7, 0) AS "QTY (731-1095) Days",
    CASE WHEN g.tot_qty > 0 THEN ROUND(COALESCE(b.q7, 0) * p.price, 2) ELSE 0 END AS "AMT (731-1095) Days",
    COALESCE(b.q8, 0) AS "QTY (1096-1460) Days",
    CASE WHEN g.tot_qty > 0 THEN ROUND(COALESCE(b.q8, 0) * p.price, 2) ELSE 0 END AS "AMT (1096-1460) Days",
    COALESCE(b.q9, 0) AS "QTY (1461-1825) Days",
    CASE WHEN g.tot_qty > 0 THEN ROUND(COALESCE(b.q9, 0) * p.price, 2) ELSE 0 END AS "AMT (1461-1825) Days",
    COALESCE(b.q10, 0) AS "QTY (> 1825) Days",
    CASE WHEN g.tot_qty > 0 THEN ROUND(COALESCE(b.q10, 0) * p.price, 2) ELSE 0 END AS "AMT (> 1825) Days",
    g.lgort AS "Location",
    p.price AS "PRICE1",
    g.sobkz AS "SPECIAL STOCK",
    g.kdauf AS "SALE ORDER",
    NULLIF(g.kdpos, '000000') AS "SO ITEM NO",
    kn.name1 AS "Party Name",
    g.charg AS "BATCH",
    ma.bismt AS "Old Material No.",
    tg.wgbez AS "Material Group Des.",
    g.tot_qty - COALESCE(b.all_buckets, 0) AS "Difference Qty"
FROM grp g
LEFT JOIN buckets b ON (b.werks, b.matnr, b.lgort, b.charg, b.meins, b.sobkz, b.kdauf, b.kdpos, b.pspnr)
                     = (g.werks, g.matnr, g.lgort, g.charg, g.meins, g.sobkz, g.kdauf, g.kdpos, g.pspnr)
LEFT JOIN prices p ON p.werks = g.werks AND p.matnr = g.matnr
LEFT JOIN sap_stg_hana.stg_sap_ageing_mara ma ON TRIM(ma.matnr) = g.matnr
LEFT JOIN sap_stg_hana.stg_sap_ageing_makt mk ON TRIM(mk.matnr) = g.matnr AND TRIM(mk.spras) = 'E'
LEFT JOIN sap_stg_hana.stg_sap_ageing_t023t tg ON TRIM(tg.matkl) = TRIM(ma.matkl) AND TRIM(tg.spras) = 'E'
LEFT JOIN sap_stg_hana.stg_sap_ageing_vbak vb ON TRIM(vb.vbeln) = NULLIF(g.kdauf, '')
LEFT JOIN sap_stg_hana.stg_sap_ageing_kna1 kn ON TRIM(kn.kunnr) = TRIM(vb.kunnr)
ORDER BY g.werks, g.matnr, g.lgort, g.charg
