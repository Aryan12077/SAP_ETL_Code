-- =============================================================================
-- CJ31 — Project budget, DEPARTMENT-WISE (SAP ECC)
-- Source  : staging tables written by MASTERS/sap_budget_master.py
--           (sap_stg_ecc.stg_sap_cj31_<table>; the portal's budget_pipeline writes the same names)
-- Status  : same logic as the validated S/4HANA query; not yet validated against CJ31 on ECC — check LEDNR / VERSN / value codes first
--
-- Picfare value codes (BPGE): ledger LEDNR '0002', version VERSN '000';
--   WRTTP 41 = budget (VORGA KBUD original), 45 = released, 10 = planned total.
-- Amounts : currencies with 0 decimals in TCURX (UGX, JPY, KRW, RWF) are stored /100
--           by SAP → multiplied by 100 here.
-- Totals  : level-1 WBS elements only (summing all levels double counts).
-- Department: SAP has no department field filled on projects (PRPS cost centre /
--   business area empty, no WBS settlement rules, CSKS-ABTEI empty), so it is taken
--   from the project description PROJ.POST1. Weaving vs Processing product mapping
--   is still TO BE CONFIRMED with Picfare.
-- =============================================================================

WITH
cur_dec(waers, dec) AS (VALUES ('UGX', 0), ('JPY', 0), ('KRW', 0), ('RWF', 0)),
bpge_n AS (
    SELECT trim(g.objnr) AS objnr, trim(g.wrttp) AS wrttp, trim(g.vorga) AS vorga, trim(g.twaer) AS twaer,
           ROUND((CASE WHEN trim(g.wtges) LIKE '%-' OR trim(g.wtges) LIKE '-%' THEN -1 ELSE 1 END)
             * COALESCE(NULLIF(regexp_replace(g.wtges, '[^0-9.]', '', 'g'), '')::numeric, 0)
             * power(10::numeric, 2 - COALESCE(cd.dec, 2)), 2) AS wtges
    FROM sap_stg_ecc.stg_sap_cj31_bpge g
    LEFT JOIN cur_dec cd ON cd.waers = trim(g.twaer)
    WHERE trim(g.lednr) = '0002' AND trim(g.versn) = '000'
),
vals AS (
    SELECT objnr, max(twaer) AS currency,
           SUM(wtges) FILTER (WHERE wrttp = '41' AND vorga = 'KBUD') AS original_budget,
           SUM(wtges) FILTER (WHERE wrttp = '41') AS current_budget,
           SUM(wtges) FILTER (WHERE wrttp = '45') AS released_budget,
           SUM(wtges) FILTER (WHERE wrttp = '10') AS planned_total
    FROM bpge_n GROUP BY objnr
),
wbs AS (
    SELECT trim(w.objnr) AS objnr, trim(w.psphi) AS psphi, NULLIF(trim(w.stufe), '')::int AS stufe,
           trim(w.pbukr) AS company_code, trim(w.werks) AS plant
    FROM sap_stg_ecc.stg_sap_cj31_prps w
),
dept AS (
    SELECT trim(pj.pspnr) AS psphi, pj.post1 AS project_desc,
           CASE
             WHEN trim(pj.profl) = 'ZSRNCPX'                                THEN 'Capital Projects'
             WHEN pj.post1 ILIKE '%spinning%' OR pj.post1 ILIKE 'YARN%'     THEN 'Spinning'
             WHEN pj.post1 ILIKE '%knitting%' OR pj.post1 ILIKE 'SWEATER%'  THEN 'Knitting'
             WHEN pj.post1 ILIKE '%garment%'  OR pj.post1 ILIKE '%UNIFORM%' THEN 'Garment'
             WHEN pj.post1 ILIKE 'FIN FAB%'   OR pj.post1 ILIKE 'FAB FIN%'  THEN 'Processing'
             WHEN pj.post1 ILIKE '%GREY%' OR pj.post1 ILIKE '%GREIGE%'
               OR pj.post1 ILIKE 'FAB GRG%' OR pj.post1 ILIKE 'P V SUITING%'
               OR pj.post1 ILIKE 'FAB PV YARN DYED%'                        THEN 'Weaving'
             ELSE 'Unassigned'
           END AS department
    FROM sap_stg_ecc.stg_sap_cj31_proj pj
)
SELECT d.department, w.company_code, w.plant, max(v.currency) AS currency,
       count(DISTINCT w.psphi) AS projects,
       COALESCE(SUM(v.original_budget), 0) AS original_budget,
       COALESCE(SUM(v.current_budget), 0)  AS current_budget,
       COALESCE(SUM(v.released_budget), 0) AS released_budget,
       COALESCE(SUM(v.current_budget), 0) - COALESCE(SUM(v.released_budget), 0) AS not_released,
       COALESCE(SUM(v.planned_total), 0)   AS planned_total,
       ROUND(100.0 * COALESCE(SUM(v.current_budget), 0)
             / NULLIF(SUM(SUM(v.current_budget)) OVER (), 0), 2) AS pct_of_total_budget
FROM wbs w
JOIN vals v ON v.objnr = w.objnr
JOIN dept d ON d.psphi = w.psphi
WHERE w.stufe = 1
GROUP BY d.department, w.company_code, w.plant
ORDER BY current_budget DESC;
