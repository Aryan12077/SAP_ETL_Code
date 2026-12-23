/* ============================================================
    VA05 — Sales Orders | PostgreSQL
    Version v4

    Grain   : one row per sales document ITEM (VBAP), as in VA05
    Columns : 30, UNCHANGED (names, order, types)

    Change log
    ----------
    v1    Original (one row per schedule line).
    v2-1  "Overall Status" from VBAK.GBSTK, "Item Status" from VBAP.GBSTA
          (VBUK / VBUP are not filled in S/4HANA).
    v3-1  Grain changed from schedule line to item, to match VA05
          (VA05 01.12.2026: 123 rows, one per item; v2 had 146 rows because
          items with two schedule lines appeared twice and repeated
          "Total Item Qty" and "Net Value": 15,290,000 UGX counted twice).
          New CTE_SCHED_ITEM aggregates VBEP per item:
            "Sched. Line"     = first schedule line (lowest ETENR)
            "Dlv. Date"       = date of the first schedule line
            "Sched. Line Qty" = sum of schedule line quantities (WMENG)
            "Confirmed Qty"   = sum of confirmed quantities (BMENG)
          Net value per item verified: 167,751,072 UGX = VA05 Σ.
    v4-1  Pre-sales documents excluded: WHERE ak.vbtyp NOT IN ('A','B')
          (A = inquiry, B = quotation; SAP standard document categories, the
          same in every client). All order types (AUART) and all order
          categories are kept, so the query works for any client.
          The extractor reads every sales document of the company code;
          1161200007 is an inquiry (VBTYP A, type ZIN1) and is not in VA05.
          01.12.2026 after the filter: 123 items / 167,751,072 UGX = VA05.
          Needs VBAK.VBTYP in the extractor.

    PENDING (B) Generic (fashion) header items (blank item status, value 0)
                carry the sum of their variants' quantity. Listed by VA05 too,
                so they stay; quantity totals must exclude them.
    PENDING (C) Status text for a blank status is "Open"; SAP meaning is
                "not relevant" (23 generic items on 01.12.2026).
    PENDING (D) Storage location from the delivery (LIPS) vs VBAP.LGORT.
    PENDING (E) Only categories A and C occurred on 01.12.2026. When other
                categories appear (e.g. G contract, H returns, I free-of-charge
                order, K/L credit/debit memo request), compare the day with
                VA05; if VA05 does not list a category, add it to the NOT IN.
   ============================================================ */

WITH CTE_SCHED_LINES AS (
    SELECT
        vbeln,
        posnr,
        etenr,
        edatu,
        CAST(NULLIF(wmeng, '') AS NUMERIC(18,3)) AS wmeng,
        CAST(NULLIF(bmeng, '') AS NUMERIC(18,3)) AS bmeng
    FROM "sap_stg_hana"."stg_sap_va05_vbep"
    WHERE edatu IS NOT NULL
      AND edatu <> ''
      AND edatu <> '00000000'
),

/* >>> CHANGED (v3-1): one row per item */
CTE_SCHED_ITEM AS (
    SELECT DISTINCT ON (vbeln, posnr)
        vbeln,
        posnr,
        etenr                                                  AS first_etenr,
        edatu                                                  AS delivery_date,
        SUM(wmeng) OVER (PARTITION BY vbeln, posnr)            AS sched_qty,
        SUM(bmeng) OVER (PARTITION BY vbeln, posnr)            AS confirmed_qty
    FROM CTE_SCHED_LINES
    ORDER BY vbeln, posnr, etenr
),

CTE_SOLDTO AS (
    SELECT
        vbeln,
        kunnr   AS soldto_kunnr
    FROM "sap_stg_hana"."stg_sap_va05_vbpa"
    WHERE parvw  = 'AG'
      AND posnr  = '000000'
),

CTE_EMP_RESP AS (
    SELECT
        vbeln,
        posnr,
        pernr   AS emp_pernr
    FROM "sap_stg_hana"."stg_sap_va05_vbpa_er"
    WHERE parvw = 'ZM'
      AND posnr = '000000'
),

CTE_RETURNS AS (
    SELECT DISTINCT
        vbelv   AS vbeln,
        posnv   AS posnr,
        'Y'     AS has_return
    FROM "sap_stg_hana"."stg_sap_va05_vbfa"
    WHERE vbtyp_n = 'H'
),

CTE_INVOICE AS (
    SELECT DISTINCT
        vbelv   AS vbeln,
        posnv   AS posnr,
        'Y'     AS has_invoice
    FROM "sap_stg_hana"."stg_sap_va05_vbfa"
    WHERE vbtyp_n = 'M'
),

CTE_DELIVERY_DOC AS (
    SELECT DISTINCT
        vbelv   AS vbeln,
        posnv   AS posnr,
        'Y'     AS has_delivery
    FROM "sap_stg_hana"."stg_sap_va05_vbfa"
    WHERE vbtyp_n = 'J'
),

CTE_STORAGE_LOC AS (
    SELECT
        f.vbelv AS vbeln,
        f.posnv AS posnr,
        MAX(l.lgort) AS lgort
    FROM "sap_stg_hana"."stg_sap_va05_vbfa" f
    INNER JOIN "sap_stg_hana"."stg_sap_va05_lips" l
        ON l.vbeln = f.vbeln AND l.posnr = f.posnn
    WHERE f.vbtyp_n = 'J'
    GROUP BY f.vbelv, f.posnv
)

SELECT
    /* ── Primary Organizational Data ──────────────────────── */
    ak.bukrs_vf                                 AS "Company Code",
    ap.werks                                    AS "Plant",
    sl.lgort                                    AS "Storage Location",

    /* ── Document Details ─────────────────────────────────── */
    ak.vbeln                                    AS "Document",
    ak.audat                                    AS "Doc. Date",
    ak.bstnk                                    AS "PO Number",
    ap.posnr                                    AS "Item",
    ep.first_etenr                              AS "Sched. Line",        /* >>> CHANGED (v3-1) */
    ap.matnr                                    AS "Material",

    COALESCE(
        NULLIF(mk.maktx, ''),
        NULLIF(ap.arktx, ''),
        '— no description —'
    )                                           AS "Description",

    /* ── Quantities & Units ───────────────────────────────── */
    CAST(NULLIF(ap.kwmeng, '') AS NUMERIC(18,3)) AS "Total Item Qty",
    ep.sched_qty                                AS "Sched. Line Qty",    /* >>> CHANGED (v3-1) */
    ep.confirmed_qty                            AS "Confirmed Qty",      /* >>> CHANGED (v3-1) */
    ap.vrkme                                    AS "Unit / SU",

    /* ── Scaled Net Value Logic ───────────────────────────── */
    CASE
        WHEN ak.waerk IN ('UGX', 'RWF')
        THEN CAST(NULLIF(ap.netwr, '') AS NUMERIC(18,2)) * 100
        ELSE CAST(NULLIF(ap.netwr, '') AS NUMERIC(18,2))
    END                                         AS "Net Value",

    ak.waerk                                    AS "Curr.",

    /* ── Customer Details ─────────────────────────────────── */
    COALESCE(
        NULLIF(pa.soldto_kunnr, ''),
        NULLIF(ak.kunnr, '')
    )                                           AS "Sold-to",
    COALESCE(
        NULLIF(kn.name1, ''),
        '— customer not in master —'
    )                                           AS "Name 1",

    /* ── Employee Responsible Details ─────────────────────── */
    er.emp_pernr                                AS "Personnel No.",
    COALESCE(NULLIF(hr.vorna, ''), '')          AS "First Name",
    COALESCE(NULLIF(hr.nachn, ''), '')          AS "Last Name",

    /* ── Statuses & Flags ─────────────────────────────────── */
    ep.delivery_date                            AS "Dlv. Date",          /* >>> CHANGED (v3-1): first schedule line */
    ak.gbstk                                    AS "Overall Status",
    ap.gbsta                                    AS "Item Status",

    CASE ak.gbstk
        WHEN 'A' THEN 'Not processed'
        WHEN 'B' THEN 'Partially processed'
        WHEN 'C' THEN 'Fully processed'
        ELSE          'Open'                                           /* PENDING (C) */
    END                                         AS "Overall Status Text",

    CASE ap.gbsta
        WHEN 'A' THEN 'Not processed'
        WHEN 'B' THEN 'Partially processed'
        WHEN 'C' THEN 'Fully processed'
        ELSE          'Open'                                           /* PENDING (C) */
    END                                         AS "Item Status Text",

    COALESCE(ret.has_return,   'N')             AS "Has Return",
    COALESCE(inv.has_invoice,  'N')             AS "Has Invoice",
    COALESCE(dlv.has_delivery, 'N')             AS "Has Delivery",
    ak.vkgrp                                    AS "Sales Group"

FROM      "sap_stg_hana"."stg_sap_va05_vbak" ak
INNER JOIN "sap_stg_hana"."stg_sap_va05_vbap" ap ON ap.vbeln = ak.vbeln
INNER JOIN CTE_SCHED_ITEM    ep  ON ep.vbeln = ap.vbeln AND ep.posnr = ap.posnr   /* >>> CHANGED (v3-1) */
LEFT JOIN CTE_SOLDTO         pa  ON pa.vbeln = ak.vbeln
LEFT JOIN "sap_stg_hana"."stg_sap_va05_kna1" kn ON kn.kunnr = COALESCE(NULLIF(pa.soldto_kunnr,''), ak.kunnr)
LEFT JOIN CTE_EMP_RESP        er  ON er.vbeln = ak.vbeln
LEFT JOIN "sap_stg_hana"."stg_sap_va05_pa0002" hr ON hr.pernr = er.emp_pernr
LEFT JOIN CTE_RETURNS        ret ON ret.vbeln = ap.vbeln AND ret.posnr = ap.posnr
LEFT JOIN CTE_INVOICE        inv ON inv.vbeln = ap.vbeln AND inv.posnr = ap.posnr
LEFT JOIN CTE_DELIVERY_DOC   dlv ON dlv.vbeln = ap.vbeln AND dlv.posnr = ap.posnr
LEFT JOIN CTE_STORAGE_LOC    sl  ON sl.vbeln = ap.vbeln AND sl.posnr = ap.posnr
LEFT JOIN "sap_stg_hana"."stg_sap_va05_makt" mk  ON mk.matnr = ap.matnr

WHERE COALESCE(ak.vbtyp, '') NOT IN ('A', 'B')                        /* >>> CHANGED (v4-1): no inquiries / quotations */

ORDER BY
    ak.audat  DESC,
    ak.vbeln  ASC,
    ap.posnr  ASC;