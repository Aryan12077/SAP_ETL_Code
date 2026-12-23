/* ZMM_AGE - ECC stock ageing. Same query as the portal pipeline "Inventory ageing (ECC)" (step version 4).
   Reads the staging tables sap_stg_ecc.stg_sap_ageing_* in PICFARE_ECC, which that pipeline fills. */
/* Inventory ageing, modelled on ZMM_AGE (program ZMM_MATERIAL_AGE). Same step for ECC and S/4HANA.
   One row per material and plant with stock. Stock is walked back through the monthly history (MBEWH):
   an increase is a layer of that month, and the walk stops at the first month without an increase.
   Fiscal periods are turned into calendar months with the company code's fiscal year variant (T009B),
   because company 2600 runs July to June.
   Stock that is exactly 365 days old (same month last year) counts as more than 365 days, as in ZMM_AGE. */
WITH plants AS (
    SELECT DISTINCT ON (TRIM(k.bwkey))
        TRIM(k.bwkey) AS bwkey,
        TRIM(k.bukrs) AS bukrs,
        TRIM(t.waers) AS waers,
        TRIM(t.periv) AS periv,
        CASE WHEN TRIM(t.waers) IN ('UGX','RWF','JPY','KRW','VND','CLP','PYG','BIF','DJF','GNF','KMF','XAF','XOF','XPF')
             THEN 100 ELSE 1 END::NUMERIC AS scale
    FROM sap_stg_ecc.stg_sap_ageing_t001k k
    LEFT JOIN sap_stg_ecc.stg_sap_ageing_t001 t ON TRIM(t.bukrs) = TRIM(k.bukrs)
    ORDER BY TRIM(k.bwkey)
),

/* Fiscal period -> calendar month. Calendar-year variants (K4) have no rows here. */
periods AS (
    SELECT DISTINCT ON (TRIM(p.periv), TRIM(p.poper)::INT)
        TRIM(p.periv) AS periv,
        TRIM(p.poper)::INT AS period,
        TRIM(p.bumon)::INT AS month,
        CASE WHEN p.reljr LIKE '%-%' THEN -1 WHEN p.reljr LIKE '%1%' THEN 1 ELSE 0 END AS year_shift
    FROM sap_stg_ecc.stg_sap_ageing_t009b p
    WHERE TRIM(p.bdatj) IN ('', '0', '0000')
      AND TRIM(p.poper) ~ '^\d+$'
    ORDER BY TRIM(p.periv), TRIM(p.poper)::INT,
             CASE WHEN p.reljr LIKE '%-%' THEN -1 WHEN p.reljr LIKE '%1%' THEN 1 ELSE 0 END, TRIM(p.bumon)::INT DESC
),

kp AS (
    SELECT (DATE_TRUNC('month', CURRENT_DATE) + INTERVAL '1 month')::DATE - 1 AS p_date
),

/* Current stock (rows of single valuation types are left out: their total is in the material's own row) */
stock AS (
    SELECT
        TRIM(b.matnr) AS matnr,
        TRIM(b.bwkey) AS bwkey,
        CASE WHEN b.lbkum LIKE '%-' THEN -1 ELSE 1 END * NULLIF(REPLACE(TRIM(b.lbkum), '-', ''), '')::NUMERIC
            * CASE WHEN TRIM(b.lbkum) LIKE '-%' THEN -1 ELSE 1 END AS qty,
        CASE WHEN b.salk3 LIKE '%-' THEN -1 ELSE 1 END * NULLIF(REPLACE(TRIM(b.salk3), '-', ''), '')::NUMERIC
            * CASE WHEN TRIM(b.salk3) LIKE '-%' THEN -1 ELSE 1 END AS salk3,
        NULLIF(REPLACE(TRIM(CASE WHEN TRIM(b.vprsv) = 'S' THEN b.stprs ELSE b.verpr END), '-', ''), '')::NUMERIC AS price,
        NULLIF(TRIM(b.peinh), '')::NUMERIC AS peinh,
        CASE WHEN TRIM(b.lfgja) ~ '^[12]\d{3}$' AND TRIM(b.lfmon) ~ '^\d{1,2}$' THEN TRIM(b.lfgja)::INT END AS fyear,
        CASE WHEN TRIM(b.lfgja) ~ '^[12]\d{3}$' AND TRIM(b.lfmon) ~ '^\d{1,2}$' THEN TRIM(b.lfmon)::INT END AS fperiod
    FROM sap_stg_ecc.stg_sap_ageing_mbew b
    WHERE COALESCE(TRIM(b.bwtar), '') = ''
),

history AS (
    SELECT
        TRIM(mh.matnr) AS matnr,
        TRIM(mh.bwkey) AS bwkey,
        CASE WHEN mh.lbkum LIKE '%-' THEN -1 ELSE 1 END * COALESCE(NULLIF(REPLACE(TRIM(mh.lbkum), '-', ''), '')::NUMERIC, 0)
            * CASE WHEN TRIM(mh.lbkum) LIKE '-%' THEN -1 ELSE 1 END AS qty,
        CASE WHEN TRIM(mh.lfgja) ~ '^[12]\d{3}$' AND TRIM(mh.lfmon) ~ '^\d{1,2}$' THEN TRIM(mh.lfgja)::INT END AS fyear,
        CASE WHEN TRIM(mh.lfgja) ~ '^[12]\d{3}$' AND TRIM(mh.lfmon) ~ '^\d{1,2}$' THEN TRIM(mh.lfmon)::INT END AS fperiod
    FROM sap_stg_ecc.stg_sap_ageing_mbewh mh
    WHERE COALESCE(TRIM(mh.bwtar), '') = ''
),

/* Month end of the period in which each stock figure was last changed */
cur AS (
    SELECT s.*, pl.bukrs, pl.waers, COALESCE(pl.scale, 1) AS scale,
        CASE WHEN COALESCE(fp.month, s.fperiod) BETWEEN 1 AND 12
             THEN (MAKE_DATE(s.fyear - COALESCE(fp.year_shift, 0), COALESCE(fp.month, s.fperiod), 1)
                   + INTERVAL '1 month')::DATE - 1 END AS period_end
    FROM stock s
    LEFT JOIN plants pl ON pl.bwkey = s.bwkey
    LEFT JOIN periods fp ON fp.periv = pl.periv AND fp.period = s.fperiod
    WHERE s.qty <> 0
),

old AS (
    SELECT h.matnr, h.bwkey, h.qty,
        CASE WHEN COALESCE(fp.month, h.fperiod) BETWEEN 1 AND 12
             THEN (MAKE_DATE(h.fyear - COALESCE(fp.year_shift, 0), COALESCE(fp.month, h.fperiod), 1)
                   + INTERVAL '1 month')::DATE - 1 END AS period_end
    FROM history h
    LEFT JOIN plants pl ON pl.bwkey = h.bwkey
    LEFT JOIN periods fp ON fp.periv = pl.periv AND fp.period = h.fperiod
),

/* Each history month next to the figure that followed it (rn = 1: today's stock) */
steps AS (
    SELECT
        c.matnr, c.bwkey,
        o.qty AS h_qty,
        o.period_end AS h_pe,
        COALESCE(LAG(o.qty) OVER w, c.qty) AS n_qty,
        COALESCE(LAG(o.period_end) OVER w, c.period_end) AS n_pe,
        ROW_NUMBER() OVER w AS rn,
        COUNT(*) OVER (PARTITION BY c.matnr, c.bwkey) AS n_rows
    FROM cur c
    JOIN old o ON o.matnr = c.matnr AND o.bwkey = c.bwkey AND o.period_end < c.period_end
    WINDOW w AS (PARTITION BY c.matnr, c.bwkey ORDER BY o.period_end DESC)
),

walk AS (
    SELECT *,
        (h_qty <> 0 AND n_qty > h_qty) AS grew,
        COUNT(*) FILTER (WHERE NOT (h_qty <> 0 AND n_qty > h_qty)) OVER (
            PARTITION BY matnr, bwkey ORDER BY rn ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS stopped
    FROM steps
),

layers AS (
    SELECT matnr, bwkey, n_pe AS layer_pe,
        CASE WHEN grew THEN n_qty - h_qty ELSE n_qty END AS layer_qty, FALSE AS no_hist
    FROM walk
    WHERE COALESCE(stopped, 0) = 0

    UNION ALL
    /* history ends while stock was still there: the rest is as old as the oldest month */
    SELECT matnr, bwkey, h_pe, h_qty, FALSE
    FROM walk
    WHERE COALESCE(stopped, 0) = 0 AND grew AND rn = n_rows

    UNION ALL
    SELECT c.matnr, c.bwkey, c.period_end, c.qty, TRUE
    FROM cur c
    WHERE NOT EXISTS (SELECT 1 FROM steps s WHERE s.matnr = c.matnr AND s.bwkey = c.bwkey)
),

agg AS (
    SELECT
        l.matnr, l.bwkey,
        SUM(l.layer_qty) FILTER (WHERE kp.p_date - l.layer_pe <= 30) AS d_0_30,
        SUM(l.layer_qty) FILTER (WHERE kp.p_date - l.layer_pe BETWEEN 31 AND 60) AS d_31_60,
        SUM(l.layer_qty) FILTER (WHERE kp.p_date - l.layer_pe BETWEEN 61 AND 90) AS d_61_90,
        SUM(l.layer_qty) FILTER (WHERE kp.p_date - l.layer_pe BETWEEN 91 AND 120) AS d_91_120,
        SUM(l.layer_qty) FILTER (WHERE kp.p_date - l.layer_pe BETWEEN 121 AND 180) AS d_121_180,
        SUM(l.layer_qty) FILTER (WHERE kp.p_date - l.layer_pe BETWEEN 181 AND 270) AS d_181_270,
        SUM(l.layer_qty) FILTER (WHERE kp.p_date - l.layer_pe BETWEEN 271 AND 364) AS d_271_365,
        SUM(l.layer_qty) FILTER (WHERE kp.p_date - l.layer_pe >= 365) AS d_365,
        SUM(l.layer_qty) FILTER (WHERE l.layer_pe IS NOT NULL) AS allocated,
        BOOL_OR(l.no_hist) AS no_hist
    FROM layers l
    CROSS JOIN kp
    GROUP BY l.matnr, l.bwkey
)

SELECT
    CURRENT_DATE AS "Current Inventory Date",
    LTRIM(c.matnr, '0') AS "Material",
    mk.maktx AS "Material Desc.",
    ma.meins AS "UOM",
    ma.mtart AS "Material Type",
    c.bwkey AS "Plant",
    c.qty AS "Current Quantity",
    c.price * c.scale AS "MM60 Price",
    COALESCE(a.d_0_30, 0) AS "00 - 30 Days",
    COALESCE(a.d_31_60, 0) AS "31 - 60 Days",
    COALESCE(a.d_61_90, 0) AS "61 - 90 Days",
    COALESCE(a.d_91_120, 0) AS "91 - 120 Days",
    COALESCE(a.d_121_180, 0) AS "121 - 180 Days",
    COALESCE(a.d_181_270, 0) AS "181 - 270 Days",
    COALESCE(a.d_271_365, 0) AS "271 - 365 Days",
    COALESCE(a.d_365, 0) AS "More than 365 Days",
    c.qty - COALESCE(a.allocated, 0) AS "unallocated_qty",
    COALESCE(a.no_hist, FALSE) AS "no_history_flag",
    c.salk3 AS "stock_value_internal",
    c.bukrs AS "Company Code",
    c.waers AS "Currency",
    c.peinh AS "Price Unit",
    c.salk3 * c.scale AS "Stock Value"
FROM cur c
LEFT JOIN agg a ON a.matnr = c.matnr AND a.bwkey = c.bwkey
LEFT JOIN sap_stg_ecc.stg_sap_ageing_mara ma ON TRIM(ma.matnr) = c.matnr
LEFT JOIN sap_stg_ecc.stg_sap_ageing_makt mk ON TRIM(mk.matnr) = c.matnr AND TRIM(mk.spras) = 'E'
ORDER BY c.bwkey, c.matnr
