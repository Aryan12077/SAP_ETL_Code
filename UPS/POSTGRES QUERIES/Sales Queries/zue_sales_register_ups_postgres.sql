/* ============================================================
   ZUE — Sales Register (ZSD_UE_DTLS) | UPS | PostgreSQL
   Source staging : "sap_stg_ups"."stg_ups_zue_*"
                    (loaded by ZUE_Sales_Register_UPS.py)
   Helpers        : "sap_stg_ups".sap_num()  — SAP number text → numeric
                                                ("123.45-" → -123.45)
                    "sap_stg_ups".sap_date() — 'YYYYMMDD' → date
                    (both created by the Python script)

   Grain   : ITEM LEVEL (VBRK.VBELN + VBRP.POSNR) — same as ZUE
   Columns : 83, in ZUE export order (S/C NO added to ZUE after May 2026). ZUE repeats two headers:
             "Description" (ship-to name)  → aliased "Description (Ship-to)"
             "Cgst amount" (2nd = SGST)    → aliased "Cgst amount (SGST)"

   Condition types (confirmed from the 01–31.05.2026 run):
     PR00  price            → Actual Sales val (WITHOUT DIS.)
     Z005  discount         → Discount / Discount %
     JOCG / JOSG / JOIG     → CGST / SGST / IGST
     JTC1  TCS              → TCS % / Value / Base   (none in May 2026)

   Credit documents (CTE_PARAMS.credit_types): ZUE shows Sales Amount (INR)
   as NEGATIVE for G2, ZCND, ZERD, ZREN, ZG2. All other amounts (net value,
   quantity, tax, cost) stay positive; Gross Margin % uses the absolute
   sales amount. (Checked against the Jan-2026 export: 87/87 rows.)

   Sales Amount (INR) = (Actual price PR00 + Discount Z005) × sales rate.
     Sales rate: INR docs → 1; foreign currency → TCURR rate of type
     CTE_PARAMS.sales_rate_type valid on the billing date (ZUE uses the
     fortnightly customs rate, e.g. EUR 103.70 / 103.35 in Jan-2026, while
     its "Exchange Rate" column still shows VBRK.KURRF). If no rate type is
     set or no rate is found, VBRK.KURRF is used.
   Material Cost = quantity × material master price per unit (MBEW standard
     price, or moving average when price control = V), valued when the
     query runs. Falls back to VBRP.WAVWR when MBEW has no price.
   Zero-quantity billing items are excluded (ZUE does not show them).

   Sources confirmed against the Jan-2026 ZUE export (6,854 rows):
     PaymentTerms  KNVV.ZTERM (customer master)            100%
     ShipToParty   sales order header partner WE           100%
     PO No.        VBKD header BSTKD (keeps trailing dots)   99%+
     Delivery Date last schedule line of the SO item (VBEP) 95%
     Sales Amount  (PR00 + Z005) × TCURR type M on billing date 99.9%
     Payment GL    last debit G/L line of the clearing doc; if none,
                   first credit line shown negative         ~88%

   Parameters (CTE_PARAMS):
     pay_asof — payments cleared after this date are ignored. ZUE shows
                payments as of its own run date (the May-2026 export was
                run on 26.06.2026). Default: no cut-off.

   Custom ZSD_UE_DTLS fields — not in standard tables, returned blank:
     LPSB customer, B/L No, B/L Date, Final Destination,
     Export invoice no, LUT Number, LUT Date, Custom Header,
     RM Price, RM COST, Pre-Carriage By, Container No,
     Dispatch Date, Carting Date, Excise no, Excise date
   ============================================================ */

WITH

/* ── Parameters ────────────────────────────────────────────── */
CTE_PARAMS AS (
    SELECT
        DATE '9999-12-31'                               AS pay_asof,  -- e.g. DATE '2026-06-26'
        ARRAY['G2', 'ZCND', 'ZERD', 'ZREN', 'ZG2']      AS credit_types,  -- negative Sales Amount
        ARRAY['G2', 'ZCND', 'ZERD', 'ZG2']              AS zero_weight_types, -- weights 0 (not ZREN)
        ARRAY['ZIF5', 'ZIF9', 'ZDEX']                   AS sdf_types,     -- S/C NO = 'SDF FORM'
        'M'::text                                       AS sales_rate_type, -- TCURR.KURST for Sales INR
                                                                            -- (confirmed: EUR 103.70/103.35 Jan-26)
        ARRAY[]::text[]                                 AS exclude_customers -- e.g. ARRAY['0000100836','0000100976']
                                                                             -- if the ZUE run excludes them
),

/* ── Billing Header ────────────────────────────────────────── */
CTE_HDR AS MATERIALIZED (
    SELECT
        vbeln, fkart, vkorg, vtweg, spart, kunag, kdgrp, waerk, knumv,
        zterm, bstnk_vf, bukrs, belnr, gjahr,
        "sap_stg_ups".sap_date(erdat)                   AS erdat,
        "sap_stg_ups".sap_date(fkdat)                   AS fkdat,
        CASE
            WHEN "sap_stg_ups".sap_num(kurrf) < 0
                THEN 1 / ABS("sap_stg_ups".sap_num(kurrf))      -- indirect quotation
            WHEN COALESCE("sap_stg_ups".sap_num(kurrf), 0) = 0
                THEN 1
            ELSE "sap_stg_ups".sap_num(kurrf)
        END                                             AS xrate
    FROM "sap_stg_ups"."stg_ups_zue_vbrk"
),

/* ── Billing Items (weights converted to KG) ───────────────── */
CTE_ITM AS MATERIALIZED (
    SELECT
        vbeln, posnr, matnr, arktx, matkl, charg, werks, vkgrp,
        aubel, aupos, vgbel, vgtyp,
        "sap_stg_ups".sap_num(fkimg)                    AS fkimg,
        "sap_stg_ups".sap_num(netwr)                    AS netwr,
        "sap_stg_ups".sap_num(wavwr)                    AS wavwr,
        "sap_stg_ups".sap_num(ntgew)
            * CASE UPPER(gewei) WHEN 'G' THEN 0.001 WHEN 'TO' THEN 1000 ELSE 1 END
                                                        AS ntgew,
        "sap_stg_ups".sap_num(brgew)
            * CASE UPPER(gewei) WHEN 'G' THEN 0.001 WHEN 'TO' THEN 1000 ELSE 1 END
                                                        AS brgew
    FROM "sap_stg_ups"."stg_ups_zue_vbrp"
),

/* ── Pricing Conditions → one row per billing item ─────────── */
CTE_COND AS MATERIALIZED (
    SELECT
        knumv,
        kposn,
        SUM(kwert) FILTER (WHERE kschl = 'PR00')                      AS actual,
        SUM(kwert) FILTER (WHERE kschl = 'Z005')                      AS disc,
        SUM(kwert) FILTER (WHERE kschl = 'JOCG')                      AS cgst_amt,
        SUM(kawrt) FILTER (WHERE kschl = 'JOCG')                      AS cgst_base,
        MAX(kbetr) FILTER (WHERE kschl = 'JOCG')                      AS cgst_kbetr,
        SUM(kwert) FILTER (WHERE kschl = 'JOSG')                      AS sgst_amt,
        SUM(kawrt) FILTER (WHERE kschl = 'JOSG')                      AS sgst_base,
        MAX(kbetr) FILTER (WHERE kschl = 'JOSG')                      AS sgst_kbetr,
        SUM(kwert) FILTER (WHERE kschl = 'JOIG')                      AS igst_amt,
        SUM(kawrt) FILTER (WHERE kschl = 'JOIG')                      AS igst_base,
        MAX(kbetr) FILTER (WHERE kschl = 'JOIG')                      AS igst_kbetr,
        SUM(kwert) FILTER (WHERE kschl = 'JTC1')                      AS tcs_amt,
        SUM(kawrt) FILTER (WHERE kschl = 'JTC1')                      AS tcs_base,
        MAX(kbetr) FILTER (WHERE kschl = 'JTC1')                      AS tcs_kbetr
    FROM (
        SELECT
            knumv,
            kposn,
            UPPER(kschl)                                AS kschl,
            "sap_stg_ups".sap_num(kawrt)                AS kawrt,
            "sap_stg_ups".sap_num(kwert)                AS kwert,
            "sap_stg_ups".sap_num(kbetr)                AS kbetr
        FROM "sap_stg_ups"."stg_ups_zue_conditions"
        WHERE COALESCE(kinak, '') = ''                  -- active conditions only
          AND UPPER(kschl) IN ('PR00', 'Z005', 'JOCG', 'JOSG', 'JOIG', 'JTC1')
    ) c
    GROUP BY knumv, kposn
),

/* ── Partners: Ship-to (WE) + Sales Employee (VE) ──────────── */
CTE_PARTNER AS MATERIALIZED (
    SELECT
        vbeln,
        posnr,
        MAX(NULLIF(kunnr, '')) FILTER (WHERE parvw = 'WE') AS shipto,
        MAX(NULLIF(pernr, '')) FILTER (WHERE parvw = 'VE') AS pernr
    FROM "sap_stg_ups"."stg_ups_zue_vbpa"
    GROUP BY vbeln, posnr
),

/* ── Sales Order Ship-to (used when the billing doc has no WE) ── */
CTE_SO_SHIPTO AS MATERIALIZED (
    SELECT
        vbeln,
        posnr,
        MAX(NULLIF(kunnr, ''))                          AS shipto
    FROM "sap_stg_ups"."stg_ups_zue_vbpa_so"
    WHERE parvw = 'WE'
    GROUP BY vbeln, posnr
),

/* ── Customer sales-area data (customer group) ─────────────── */
CTE_KNVV AS MATERIALIZED (
    SELECT
        kv.kunnr, kv.vkorg, kv.vtweg, kv.spart,
        NULLIF(kv.kdgrp, '')                            AS kdgrp,
        NULLIF(kv.zterm, '')                            AS zterm
    FROM "sap_stg_ups"."stg_ups_zue_knvv" kv
),

/* ── Material valuation price per unit (cost fallback) ─────── */
CTE_MBEW AS MATERIALIZED (
    SELECT DISTINCT ON (matnr, bwkey)
        matnr,
        bwkey,
        ROUND(
            CASE WHEN vprsv = 'S' THEN "sap_stg_ups".sap_num(stprs)
                 ELSE "sap_stg_ups".sap_num(verpr) END
            / NULLIF("sap_stg_ups".sap_num(peinh), 0), 2) AS unit_price
    FROM "sap_stg_ups"."stg_ups_zue_mbew"
    ORDER BY matnr, bwkey, bwtar                        -- valuation-type-free row first
),

/* ── Exchange rates to INR (TCURR, GDATU stored inverted) ──── */
CTE_TCURR AS MATERIALIZED (
    SELECT
        kurst,
        fcurr,
        TO_DATE((99999999 - gdatu::bigint)::text, 'YYYYMMDD') AS valid_from,
        CASE WHEN "sap_stg_ups".sap_num(ukurs) < 0
             THEN 1 / ABS("sap_stg_ups".sap_num(ukurs))      -- indirect quotation
             ELSE "sap_stg_ups".sap_num(ukurs) END
          * COALESCE(NULLIF("sap_stg_ups".sap_num(tfact), 0), 1)
          / COALESCE(NULLIF("sap_stg_ups".sap_num(ffact), 0), 1) AS rate
    FROM "sap_stg_ups"."stg_ups_zue_tcurr"
    WHERE tcurr = 'INR' AND gdatu ~ '^[0-9]{8}$'
),

/* ── Sales Employee Name (current HR record) ───────────────── */
CTE_EMP AS MATERIALIZED (
    SELECT DISTINCT ON (pernr)
        pernr,
        ename
    FROM "sap_stg_ups"."stg_ups_zue_pa0001"
    ORDER BY pernr, begda DESC
),

/* ── Customer Master (sold-to + ship-to) ───────────────────── */
CTE_CUST AS MATERIALIZED (
    SELECT
        k.kunnr,
        k.name1,
        NULLIF(k.stcd3, '')                             AS gstin,
        NULLIF(k.konzs, '')                             AS group_key,
        t.landx                                         AS country
    FROM "sap_stg_ups"."stg_ups_zue_kna1" k
    LEFT JOIN "sap_stg_ups"."stg_ups_zue_t005t" t
        ON t.land1 = k.land1
),

/* ── Sales Order: header + item + business data + schedule ─── */
CTE_SO AS MATERIALIZED (
    SELECT
        ap.vbeln,
        ap.posnr,
        NULLIF(ap.kdmat, '')                            AS cust_part_no,
        "sap_stg_ups".sap_num(ap.kwmeng)                AS sch_qty,
        "sap_stg_ups".sap_date(ak.erdat)                AS so_created,
        COALESCE(NULLIF(kdh.bstkd, ''), NULLIF(ak.bstnk, ''),
                 NULLIF(kdi.bstkd, ''))                 AS po_no,   -- VBKD header PO (keeps trailing dots)
        COALESCE("sap_stg_ups".sap_date(kdi.bstdk),
                 "sap_stg_ups".sap_date(kdh.bstdk),
                 "sap_stg_ups".sap_date(ak.bstdk))      AS po_date,
        ABS(COALESCE("sap_stg_ups".sap_num(kdi.kursk),
                     "sap_stg_ups".sap_num(kdh.kursk))) AS so_xrate,
        COALESCE(ep.edatu, "sap_stg_ups".sap_date(ak.vdatu)) AS delivery_date
    FROM "sap_stg_ups"."stg_ups_zue_vbap" ap
    LEFT JOIN "sap_stg_ups"."stg_ups_zue_vbak" ak
        ON ak.vbeln = ap.vbeln
    LEFT JOIN "sap_stg_ups"."stg_ups_zue_vbkd" kdi
        ON kdi.vbeln = ap.vbeln AND kdi.posnr = ap.posnr
    LEFT JOIN "sap_stg_ups"."stg_ups_zue_vbkd" kdh
        ON kdh.vbeln = ap.vbeln AND kdh.posnr = '000000'
    LEFT JOIN (
        SELECT DISTINCT ON (vbeln, posnr)
            vbeln, posnr, "sap_stg_ups".sap_date(edatu) AS edatu
        FROM "sap_stg_ups"."stg_ups_zue_vbep"
        ORDER BY vbeln, posnr, etenr DESC               -- last schedule line
    ) ep
        ON ep.vbeln = ap.vbeln AND ep.posnr = ap.posnr
),

/* ── Material: group text, sub group, HSN ──────────────────── */
CTE_MAT AS MATERIALIZED (
    SELECT
        m.matnr,
        m.matkl,
        NULLIF(m.extwg, '')                             AS sub_group,
        NULLIF(m.wrkst, '')                             AS sub_group_desc
    FROM "sap_stg_ups"."stg_ups_zue_mara" m
),

/* ── Payment: invoice → clearing doc → first debit G/L line ── */
CTE_INV_CLEAR AS MATERIALIZED (
    SELECT DISTINCT ON (bukrs, belnr, gjahr)
        bukrs,
        belnr,
        gjahr,
        augbl,
        "sap_stg_ups".sap_date(augdt)                   AS augdt
    FROM "sap_stg_ups"."stg_ups_zue_bseg_inv"
    WHERE COALESCE(augbl, '') <> ''
      AND "sap_stg_ups".sap_date(augdt) <= (SELECT pay_asof FROM CTE_PARAMS)
    ORDER BY bukrs, belnr, gjahr, augdt DESC
),

CTE_CLR_HDR AS MATERIALIZED (
    SELECT
        bukrs,
        belnr,
        gjahr,
        "sap_stg_ups".sap_date(budat)                   AS budat
    FROM "sap_stg_ups"."stg_ups_zue_bkpf_clr"
),

CTE_CLR_GL AS MATERIALIZED (
    /* ZUE: last debit G/L line; if the clearing doc has no debit G/L line,
       the first credit line, shown negative */
    SELECT DISTINCT ON (bukrs, belnr, gjahr)
        bukrs,
        belnr,
        gjahr,
        hkont,
        CASE WHEN shkzg = 'H'
             THEN -"sap_stg_ups".sap_num(dmbtr)         -- credit → negative
             ELSE  "sap_stg_ups".sap_num(dmbtr) END     AS dmbtr
    FROM "sap_stg_ups"."stg_ups_zue_bseg_clr"
    ORDER BY bukrs, belnr, gjahr,
             CASE WHEN shkzg = 'S' THEN 0 ELSE 1 END,           -- debit lines first
             CASE WHEN shkzg = 'S' THEN -buzei::int ELSE buzei::int END  -- last debit / first credit
),

CTE_PAY AS MATERIALIZED (
    SELECT
        ic.bukrs,
        ic.belnr,
        ic.gjahr,
        ic.augdt,
        gl.hkont,
        gl.dmbtr,
        COALESCE(sk.txt50, sk2.txt50)                   AS txt50
    FROM CTE_INV_CLEAR ic
    JOIN CTE_CLR_HDR ch
        ON ch.bukrs = ic.bukrs AND ch.belnr = ic.augbl AND ch.budat = ic.augdt
    JOIN CTE_CLR_GL gl
        ON gl.bukrs = ch.bukrs AND gl.belnr = ch.belnr AND gl.gjahr = ch.gjahr
    LEFT JOIN "sap_stg_ups"."stg_ups_zue_t001" t1      -- company's chart of accounts
        ON t1.bukrs = gl.bukrs
    LEFT JOIN "sap_stg_ups"."stg_ups_zue_skat" sk
        ON sk.saknr = gl.hkont AND sk.ktopl = t1.ktopl
    LEFT JOIN (                                         -- fallback if T001 not staged
        SELECT DISTINCT ON (saknr) saknr, txt50
        FROM "sap_stg_ups"."stg_ups_zue_skat"
        ORDER BY saknr, ktopl
    ) sk2
        ON sk2.saknr = gl.hkont
),

/* ── Item base with INR values and condition totals ────────── */
CTE_BASE AS MATERIALIZED (
    SELECT
        h.*,
        i.posnr, i.matnr, i.arktx, i.matkl, i.charg, i.werks, i.vkgrp,
        i.aubel, i.aupos, i.vgbel, i.vgtyp,
        i.fkimg, i.netwr, i.ntgew, i.brgew,
        sr.sales_rate,
        /* (Actual + Discount) × sales rate — unsigned; sign applied in SELECT */
        ROUND(COALESCE(c.actual + COALESCE(c.disc, 0), i.netwr)
              * sr.sales_rate, 2)                       AS sales_inr,
        /* Material master price per unit; VBRP.WAVWR when MBEW has none */
        COALESCE(
            NULLIF(mb.unit_price, 0),
            ROUND(i.wavwr * h.xrate / NULLIF(i.fkimg, 0), 2), 0)
                                                        AS unit_cost,
        COALESCE(
            NULLIF(mb.unit_price, 0),
            ROUND(i.wavwr * h.xrate / NULLIF(i.fkimg, 0), 2), 0)
          * i.fkimg                                     AS mat_cost,
        c.actual,
        COALESCE(c.disc, 0)                             AS disc,
        c.cgst_amt, c.cgst_base, c.cgst_kbetr,
        c.sgst_amt, c.sgst_base, c.sgst_kbetr,
        c.igst_amt, c.igst_base, c.igst_kbetr,
        c.tcs_amt,  c.tcs_base,  c.tcs_kbetr
    FROM CTE_HDR h
    INNER JOIN CTE_ITM i
        ON i.vbeln = h.vbeln
    LEFT JOIN CTE_COND c
        ON c.knumv = h.knumv AND c.kposn = i.posnr
    LEFT JOIN CTE_MBEW mb
        ON mb.matnr = i.matnr AND mb.bwkey = i.werks
    CROSS JOIN CTE_PARAMS prm
    CROSS JOIN LATERAL (
        SELECT CASE
            WHEN h.waerk = 'INR' THEN 1
            ELSE COALESCE(
                (SELECT t.rate
                 FROM CTE_TCURR t
                 WHERE t.kurst = prm.sales_rate_type
                   AND t.fcurr = h.waerk
                   AND t.valid_from <= h.fkdat
                 ORDER BY t.valid_from DESC
                 LIMIT 1),
                h.xrate)
        END AS sales_rate
    ) sr
    WHERE i.fkimg <> 0                                  -- ZUE skips zero-quantity items
      AND NOT (h.kunag = ANY(prm.exclude_customers))
),

/* ── Condition rate: KBETR is 9.00 (S/4) or 90.00 (per mille);
      take the reading closest to KWERT / KAWRT × 100 ────────── */
CTE_RATES AS MATERIALIZED (
    SELECT
        b.vbeln,
        b.posnr,
        r.kind,
        COALESCE(ROUND(
            CASE
                WHEN r.kbetr IS NULL OR r.calc IS NULL THEN r.calc
                WHEN ABS(ABS(r.kbetr) - ABS(r.calc))
                     <= ABS(ABS(r.kbetr) / 10 - ABS(r.calc)) THEN ABS(r.kbetr)
                ELSE ABS(r.kbetr) / 10
            END, 2), 0)                                 AS rate
    FROM CTE_BASE b
    CROSS JOIN LATERAL (VALUES
        ('CGST', b.cgst_kbetr, b.cgst_amt / NULLIF(b.cgst_base, 0) * 100),
        ('SGST', b.sgst_kbetr, b.sgst_amt / NULLIF(b.sgst_base, 0) * 100),
        ('IGST', b.igst_kbetr, b.igst_amt / NULLIF(b.igst_base, 0) * 100),
        ('TCS',  b.tcs_kbetr,  b.tcs_amt  / NULLIF(b.tcs_base,  0) * 100)
    ) AS r(kind, kbetr, calc)
),

CTE_RATE_PIVOT AS MATERIALIZED (
    SELECT
        vbeln,
        posnr,
        MAX(rate) FILTER (WHERE kind = 'CGST')          AS cgst_rate,
        MAX(rate) FILTER (WHERE kind = 'SGST')          AS sgst_rate,
        MAX(rate) FILTER (WHERE kind = 'IGST')          AS igst_rate,
        MAX(rate) FILTER (WHERE kind = 'TCS')           AS tcs_rate
    FROM CTE_RATES
    GROUP BY vbeln, posnr
)

/* ═════════════════════════════════════════════════════════════
   MAIN SELECT — 82 columns in ZUE order
   ═════════════════════════════════════════════════════════════ */
SELECT

    LTRIM(b.vbeln, '0')                                 AS "Billing Document",
    b.erdat                                             AS "Created on",
    b.kunag                                             AS "Customer Code",
    cs.name1                                            AS "Customer name",
    COALESCE(t151k.ktext, t151.ktext)                   AS "Customer Segment",
    CASE WHEN b.matnr ~ '^[0-9]+$'
         THEN LTRIM(b.matnr, '0') ELSE b.matnr END      AS "Material",
    b.arktx                                             AS "Description",
    b.fkimg                                             AS "Invoice Quantity",
    CASE WHEN b.fkart = ANY(prm.credit_types)
         THEN -b.sales_inr ELSE b.sales_inr END         AS "Sales Amount (INR)",
    b.fkart                                             AS "Billing Type",
    LTRIM(b.posnr, '0')                                 AS "Line Item",
    NULL::text                                          AS "LPSB customer",       -- ZSD custom
    b.vkorg                                             AS "Sales Organization",
    b.mat_cost                                          AS "Material Cost",
    NULLIF(mc.steuc, '')                                AS "HSN Code",

    /* ABAP-style: round to 2 dp, then to 0 dp (matches 100% of May export) */
    ROUND(ROUND((b.sales_inr - b.mat_cost)
                / NULLIF(b.sales_inr, 0) * 100, 2), 0)  AS "Gross Margin %",

    COALESCE(NULLIF(b.matkl, ''), mt.matkl)             AS "Material Group",
    b.xrate                                             AS "Exchange Rate",
    tv.vtext                                            AS "Distributed Channel",
    t023.wgbez                                          AS "Material Group Desc.",
    CASE WHEN b.fkart = ANY(prm.zero_weight_types) THEN 0
         ELSE b.ntgew END                               AS "Net Weight(KG)",   -- 0 on credit notes
    so.cust_part_no                                     AS "Customer Part. No.",
    CASE WHEN b.fkart = ANY(prm.zero_weight_types) THEN 0
         ELSE b.brgew END                               AS "Gross Weight(KG)",
    COALESCE(so.po_no, NULLIF(b.bstnk_vf, ''))          AS "PO No.",
    b.netwr                                             AS "Net Sales value",
    COALESCE(NULLIF(em.ename, ''), NULLIF(tg.bezei, '')) AS "Sales Person",
    COALESCE(b.actual, b.netwr - b.disc)                AS "Actual Sales val(WITHOUT DIS.)",
    NULL::text                                          AS "B/L No",              -- ZSD custom
    b.netwr
        + COALESCE(b.cgst_amt, 0)
        + COALESCE(b.sgst_amt, 0)
        + COALESCE(b.igst_amt, 0)                       AS "Net sales Val + Tax",
    NULL::date                                          AS "B/L Date",            -- ZSD custom
    b.waerk                                             AS "Document Currency",
    COALESCE(ssh.shipto, ssi.shipto, ph.shipto, pi.shipto, b.kunag)
                                                        AS "ShipToParty",        -- SO header WE first
    NULLIF(b.charg, '')                                 AS "Batch",
    csh.name1                                           AS "Description (Ship-to)",
    NULL::text                                          AS "Final Destination",   -- ZSD custom
    COALESCE(kv.zterm, NULLIF(b.zterm, ''))             AS "PaymentTerms",       -- customer master
    so.delivery_date                                    AS "Delivery Date",
    so.po_date                                          AS "Custmor PO Date",
    0                                                   AS "%AGE",
    0                                                   AS "%AGE VALUE",
    NULL::text                                          AS "Excise no",
    NULL::date                                          AS "Excise date",
    mt.sub_group                                        AS "Sub Group",
    mt.sub_group_desc                                   AS "Sub Group Description",
    so.sch_qty                                          AS "Sch Qty",
    so.so_xrate                                         AS "SO Exc Rate",

    /* ── GST ─────────────────────────────────────────────── */
    rp.cgst_rate                                        AS "Cgst rate %",
    COALESCE(b.cgst_amt, 0)                             AS "Cgst amount",
    rp.sgst_rate                                        AS "Sgst rate %",
    COALESCE(b.sgst_amt, 0)                             AS "Cgst amount (SGST)",
    rp.igst_rate                                        AS "Igst rate %",
    COALESCE(b.igst_amt, 0)                             AS "Igst amount",

    /* ── Discount (Z005) ─────────────────────────────────── */
    b.disc                                              AS "Discount",
    COALESCE(ROUND(b.disc
        / NULLIF(COALESCE(b.actual, b.netwr - b.disc), 0) * 100, 2), 0)
                                                        AS "Discount %",

    NULL::text                                          AS "Export invoice no",   -- ZSD custom
    NULL::text                                          AS "LUT Number",          -- ZSD custom
    NULL::date                                          AS "LUT Date",            -- ZSD custom
    LTRIM(b.aupos, '0')                                 AS "SO LINE",
    b.aubel                                             AS "SO Number",
    so.so_created                                       AS "SO Created Date",
    NULL::text                                          AS "Custom Header",       -- ZSD custom
    cs.gstin                                            AS "Party GSTN",

    /* ── Payment ─────────────────────────────────────────── */
    py.augdt                                            AS "Payment Date",
    py.hkont                                            AS "Payment Bank GL",
    py.txt50                                            AS "Payment Bank Desc.",
    COALESCE(py.dmbtr, 0)                               AS "Payment Amount",

    cs.group_key                                        AS "Customer Grouping",
    cs.country                                          AS "Country",
    NULL::numeric                                       AS "RM Price",            -- ZSD custom
    NULL::numeric                                       AS "RM COST",             -- = RM Price × Gross Weight
    b.unit_cost                                         AS "FG PRICE",

    /* ── TCS ─────────────────────────────────────────────── */
    rp.tcs_rate                                         AS "TCS %",
    COALESCE(b.tcs_amt, 0)                              AS "TCS Value",
    COALESCE(b.tcs_base, 0)                             AS "TCS Base Value",

    CASE WHEN b.vgtyp = 'J'
         THEN NULLIF(b.vgbel, '') END                   AS "Packlist No.",
    NULL::text                                          AS "Pre-Carriage By",     -- ZSD custom
    NULL::text                                          AS "Container No",        -- ZSD custom
    NULL::date                                          AS "Dispatch Date",       -- ZSD custom
    0                                                   AS "Project Life",
    0                                                   AS "Project Value",
    0                                                   AS "Bal proj sales vale", -- 0 in current ZUE
                                                                                  -- (May-2026 run showed Sales INR)
    NULL::date                                          AS "Carting Date",        -- ZSD custom
    CASE WHEN b.fkart = ANY(prm.sdf_types)
         THEN 'SDF FORM' END                            AS "S/C NO"

FROM CTE_BASE b

CROSS JOIN CTE_PARAMS prm

LEFT JOIN CTE_RATE_PIVOT rp
    ON rp.vbeln = b.vbeln AND rp.posnr = b.posnr

LEFT JOIN CTE_CUST cs                                   -- sold-to
    ON cs.kunnr = b.kunag

LEFT JOIN CTE_PARTNER pi                                -- item-level partners
    ON pi.vbeln = b.vbeln AND pi.posnr = b.posnr

LEFT JOIN CTE_PARTNER ph                                -- header-level partners
    ON ph.vbeln = b.vbeln AND ph.posnr = '000000'

LEFT JOIN CTE_SO_SHIPTO ssi                             -- sales order item ship-to
    ON ssi.vbeln = b.aubel AND ssi.posnr = b.aupos

LEFT JOIN CTE_SO_SHIPTO ssh                             -- sales order header ship-to
    ON ssh.vbeln = b.aubel AND ssh.posnr = '000000'

LEFT JOIN CTE_CUST csh                                  -- ship-to
    ON csh.kunnr = COALESCE(ssh.shipto, ssi.shipto, ph.shipto, pi.shipto, b.kunag)

LEFT JOIN CTE_EMP em
    ON em.pernr = COALESCE(pi.pernr, ph.pernr)

LEFT JOIN "sap_stg_ups"."stg_ups_zue_tvgrt" tg
    ON tg.vkgrp = b.vkgrp

LEFT JOIN CTE_KNVV kv
    ON kv.kunnr = b.kunag AND kv.vkorg = b.vkorg
   AND kv.vtweg = b.vtweg AND kv.spart = b.spart

LEFT JOIN "sap_stg_ups"."stg_ups_zue_t151t" t151k      -- customer master group
    ON t151k.kdgrp = kv.kdgrp

LEFT JOIN "sap_stg_ups"."stg_ups_zue_t151t" t151       -- billing doc group (fallback)
    ON t151.kdgrp = b.kdgrp

LEFT JOIN "sap_stg_ups"."stg_ups_zue_tvtwt" tv
    ON tv.vtweg = b.vtweg

LEFT JOIN CTE_MAT mt
    ON mt.matnr = b.matnr

LEFT JOIN "sap_stg_ups"."stg_ups_zue_marc" mc
    ON mc.matnr = b.matnr AND mc.werks = b.werks

LEFT JOIN "sap_stg_ups"."stg_ups_zue_t023t" t023
    ON t023.matkl = COALESCE(NULLIF(b.matkl, ''), mt.matkl)

LEFT JOIN CTE_SO so
    ON so.vbeln = b.aubel AND so.posnr = b.aupos

LEFT JOIN CTE_PAY py
    ON py.bukrs = b.bukrs AND py.belnr = b.belnr AND py.gjahr = b.gjahr

ORDER BY
    b.erdat ASC,
    b.vbeln ASC,
    b.posnr ASC;
