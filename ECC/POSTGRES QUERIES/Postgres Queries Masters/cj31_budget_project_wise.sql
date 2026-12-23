-- =============================================================================
-- CJ31 — Display Original Budget, PROJECT-WISE replica (SAP ECC)
-- Source  : staging tables written by MASTERS/sap_budget_master.py
--           (sap_stg_ecc.stg_sap_cj31_<table>; the portal's budget_pipeline writes the same names)
-- Status  : same logic as the validated S/4HANA query; not yet validated against CJ31 on ECC — check LEDNR / VERSN / value codes first
--
-- One row per WBS element: budget, supplement, return, transfers, current budget,
-- distributed to lower levels, distributable, released, planned total.
-- POSID is shown with the CJ31 mask XXXX/XX-XXXX-XX (SRNL24003101000000 → SRNL/24-0031-01).
-- Parent WBS is derived from the POSID prefix (PRHI not extracted).
-- Amounts: currencies with 0 decimals (UGX, JPY, KRW, RWF) are multiplied by 100.
-- Totals : sum level-1 rows only, or sum "distributable" across all rows.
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
    SELECT objnr, max(twaer) AS twaer,
           SUM(wtges) FILTER (WHERE wrttp = '41' AND vorga = 'KBUD') AS original_budget,
           SUM(wtges) FILTER (WHERE wrttp = '41' AND vorga = 'KBN0') AS supplement,
           SUM(wtges) FILTER (WHERE wrttp = '41' AND vorga = 'KBR0') AS return_amt,
           SUM(wtges) FILTER (WHERE wrttp = '41' AND vorga NOT IN ('KBUD','KBN0','KBR0')) AS transfers_other,
           SUM(wtges) FILTER (WHERE wrttp = '41') AS current_budget,
           SUM(wtges) FILTER (WHERE wrttp = '45') AS released_budget,
           SUM(wtges) FILTER (WHERE wrttp = '10') AS planned_total
    FROM bpge_n GROUP BY objnr
),
wbs AS (
    SELECT trim(w.pspnr) AS pspnr, trim(w.posid) AS posid, w.post1, trim(w.objnr) AS objnr, trim(w.psphi) AS psphi,
           NULLIF(trim(w.stufe), '')::int AS stufe,
           w.pbukr, w.pkokr, w.pgsbr, w.werks, w.prctr, w.fkstl, w.akstl, w.prart, w.vernr,
           substr(trim(w.posid),1,4)||'/'||substr(trim(w.posid),5,2)||'-'||substr(trim(w.posid),7,4)||
           CASE WHEN substr(trim(w.posid),11,2) NOT IN ('','00') THEN '-'||substr(trim(w.posid),11,2) ELSE '' END AS posid_display
    FROM sap_stg_ecc.stg_sap_cj31_prps w
),
parent_map AS (
    SELECT DISTINCT ON (c.objnr) c.objnr AS child_objnr, p.objnr AS parent_objnr
    FROM wbs c JOIN wbs p ON p.psphi = c.psphi AND p.stufe = c.stufe - 1
                         AND c.posid LIKE rtrim(p.posid, '0') || '%'
    ORDER BY c.objnr, length(rtrim(p.posid, '0')) DESC
),
child AS (
    SELECT pm.parent_objnr, SUM(v.current_budget) AS distributed
    FROM parent_map pm JOIN vals v ON v.objnr = pm.child_objnr GROUP BY pm.parent_objnr
),
proj_top AS (
    SELECT DISTINCT ON (psphi) psphi, posid_display AS project_id, post1 AS project_desc
    FROM wbs WHERE stufe = 1 ORDER BY psphi, posid
)
SELECT pt.project_id, COALESCE(pj.post1, pt.project_desc) AS project_desc,
       w.posid_display AS wbs_element, w.posid AS wbs_internal, w.post1 AS wbs_desc, w.stufe AS level,
       w.pbukr AS company_code, w.pkokr AS controlling_area, w.pgsbr AS business_area, w.werks AS plant,
       w.prctr AS profit_center, w.fkstl AS resp_cost_center, w.akstl AS req_cost_center,
       w.prart AS project_type, w.vernr AS resp_person, v.twaer AS currency,
       COALESCE(v.original_budget,0) AS budget, COALESCE(v.supplement,0) AS supplement,
       COALESCE(v.return_amt,0) AS return_amt, COALESCE(v.transfers_other,0) AS transfers_other,
       COALESCE(v.current_budget,0) AS current_budget, COALESCE(c.distributed,0) AS distributed,
       COALESCE(v.current_budget,0) - COALESCE(c.distributed,0) AS distributable,
       COALESCE(v.released_budget,0) AS released_budget, COALESCE(v.planned_total,0) AS planned_total
FROM wbs w
JOIN vals v           ON v.objnr = w.objnr
LEFT JOIN child c     ON c.parent_objnr = w.objnr
LEFT JOIN proj_top pt ON pt.psphi = w.psphi
LEFT JOIN sap_stg_ecc.stg_sap_cj31_proj pj ON trim(pj.pspnr) = w.psphi
ORDER BY pt.project_id, w.posid;
