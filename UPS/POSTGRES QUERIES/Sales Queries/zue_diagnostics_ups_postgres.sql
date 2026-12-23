/* ============================================================
   ZUE — DIAGNOSTICS (temporary, for source identification)
   One row per billing item with every candidate source for the
   columns that still differ from the ZUE export. Export the result
   as TSV (same as the register) and compare against ZUE.

   Requires a run of ZUE_Sales_Register_UPS.py that staged:
     vbpa_so, knvv, mbew, t001, likp, vbfa (added 11.12.2026)
   ============================================================ */

WITH
hdr AS (
    SELECT vbeln, vkorg, vtweg, spart, kunag, kdgrp, zterm, bstnk_vf, bukrs, belnr, gjahr,
           CASE WHEN "sap_stg_ups".sap_num(kurrf) < 0 THEN 1 / ABS("sap_stg_ups".sap_num(kurrf))
                WHEN COALESCE("sap_stg_ups".sap_num(kurrf), 0) = 0 THEN 1
                ELSE "sap_stg_ups".sap_num(kurrf) END AS xrate
    FROM "sap_stg_ups"."stg_ups_zue_vbrk"
),
itm AS (
    SELECT vbeln, posnr, matnr, werks, aubel, aupos, vgbel, vgpos,
           "sap_stg_ups".sap_num(fkimg) AS fkimg, "sap_stg_ups".sap_num(wavwr) AS wavwr
    FROM "sap_stg_ups"."stg_ups_zue_vbrp"
),
vbep_agg AS (
    SELECT vbeln, posnr,
        (ARRAY_AGG("sap_stg_ups".sap_date(edatu) ORDER BY etenr))[1]                        AS edatu_first,
        (ARRAY_AGG("sap_stg_ups".sap_date(edatu) ORDER BY etenr DESC))[1]                   AS edatu_last,
        (ARRAY_AGG("sap_stg_ups".sap_date(edatu) ORDER BY etenr)
            FILTER (WHERE "sap_stg_ups".sap_num(bmeng) > 0))[1]                             AS edatu_first_confirmed,
        (ARRAY_AGG("sap_stg_ups".sap_date(mbdat) ORDER BY etenr))[1]                        AS mbdat_first,
        (ARRAY_AGG("sap_stg_ups".sap_date(wadat) ORDER BY etenr))[1]                        AS wadat_first
    FROM "sap_stg_ups"."stg_ups_zue_vbep"
    GROUP BY vbeln, posnr
),
vbfa_agg AS (
    SELECT vbelv, posnv,
        MIN(vbeln) FILTER (WHERE vbtyp_n = 'U') AS flow_proforma,
        MIN(vbeln) FILTER (WHERE vbtyp_n = '8') AS flow_shipment,
        MIN(vbeln) FILTER (WHERE vbtyp_n = 'X') AS flow_handling_unit,
        MIN(vbeln) FILTER (WHERE vbtyp_n = 'J') AS flow_delivery
    FROM "sap_stg_ups"."stg_ups_zue_vbfa"
    GROUP BY vbelv, posnv
),
vbfa_hdr AS (       -- same, ignoring item number
    SELECT vbelv,
        MIN(vbeln) FILTER (WHERE vbtyp_n = 'U') AS flow_proforma,
        MIN(vbeln) FILTER (WHERE vbtyp_n = '8') AS flow_shipment
    FROM "sap_stg_ups"."stg_ups_zue_vbfa"
    GROUP BY vbelv
),
mbew1 AS (
    SELECT DISTINCT ON (matnr, bwkey) matnr, bwkey, vprsv,
        ROUND("sap_stg_ups".sap_num(stprs) / NULLIF("sap_stg_ups".sap_num(peinh), 0), 2) AS stprs_unit,
        ROUND("sap_stg_ups".sap_num(verpr) / NULLIF("sap_stg_ups".sap_num(peinh), 0), 2) AS verpr_unit
    FROM "sap_stg_ups"."stg_ups_zue_mbew"
    ORDER BY matnr, bwkey, bwtar
),
inv_clear AS (
    SELECT DISTINCT ON (bukrs, belnr, gjahr) bukrs, belnr, gjahr, augbl,
           "sap_stg_ups".sap_date(augdt) AS augdt
    FROM "sap_stg_ups"."stg_ups_zue_bseg_inv"
    WHERE COALESCE(augbl, '') <> ''
    ORDER BY bukrs, belnr, gjahr, augdt DESC
),
clr_lines AS (
    SELECT ic.bukrs, ic.belnr, ic.gjahr, g.buzei, g.hkont, g.shkzg,
           "sap_stg_ups".sap_num(g.dmbtr) AS dmbtr
    FROM inv_clear ic
    JOIN "sap_stg_ups"."stg_ups_zue_bkpf_clr" k
      ON k.bukrs = ic.bukrs AND k.belnr = ic.augbl AND "sap_stg_ups".sap_date(k.budat) = ic.augdt
    JOIN "sap_stg_ups"."stg_ups_zue_bseg_clr" g
      ON g.bukrs = k.bukrs AND g.belnr = k.belnr AND g.gjahr = k.gjahr
),
pay AS (
    SELECT bukrs, belnr, gjahr,
        (ARRAY_AGG(hkont ORDER BY buzei)        FILTER (WHERE shkzg = 'S'))[1] AS gl_first_debit,
        (ARRAY_AGG(dmbtr ORDER BY buzei)        FILTER (WHERE shkzg = 'S'))[1] AS amt_first_debit,
        (ARRAY_AGG(hkont ORDER BY buzei DESC)   FILTER (WHERE shkzg = 'S'))[1] AS gl_last_debit,
        (ARRAY_AGG(dmbtr ORDER BY buzei DESC)   FILTER (WHERE shkzg = 'S'))[1] AS amt_last_debit,
        (ARRAY_AGG(hkont ORDER BY dmbtr DESC)   FILTER (WHERE shkzg = 'S'))[1] AS gl_max_debit,
        (ARRAY_AGG(dmbtr ORDER BY dmbtr DESC)   FILTER (WHERE shkzg = 'S'))[1] AS amt_max_debit,
        (ARRAY_AGG(hkont ORDER BY buzei)        FILTER (WHERE shkzg = 'H'))[1] AS gl_first_credit,
        (ARRAY_AGG(dmbtr ORDER BY buzei)        FILTER (WHERE shkzg = 'H'))[1] AS amt_first_credit,
        COUNT(*)                                                               AS clr_gl_lines
    FROM clr_lines
    GROUP BY bukrs, belnr, gjahr
),
marc_all AS (
    SELECT matnr, STRING_AGG(werks || ':' || COALESCE(steuc, ''), ' | ' ORDER BY werks) AS steuc_by_plant
    FROM "sap_stg_ups"."stg_ups_zue_marc"
    GROUP BY matnr
)
SELECT
    LTRIM(i.vbeln, '0')                                         AS "Billing Document",
    LTRIM(i.posnr, '0')                                         AS "Line Item",

    /* Ship-to */
    MAX(pb.kunnr) FILTER (WHERE pb.posnr = i.posnr)             AS shipto_bill_item,
    MAX(pb.kunnr) FILTER (WHERE pb.posnr = '000000')            AS shipto_bill_hdr,
    MAX(ps.kunnr) FILTER (WHERE ps.posnr = i.aupos)             AS shipto_so_item,
    MAX(ps.kunnr) FILTER (WHERE ps.posnr = '000000')            AS shipto_so_hdr,

    /* Customer segment */
    MAX(tb.ktext)                                               AS segment_vbrk,
    MAX(tk.ktext)                                               AS segment_knvv,
    STRING_AGG(DISTINCT kva.vkorg || '/' || kva.vtweg || '/' || kva.spart || '=' || COALESCE(kva.kdgrp, ''), ' | ')
                                                                AS knvv_all_areas,

    /* Payment terms */
    MAX(h.zterm)                                                AS zterm_vbrk,
    MAX(kdi.zterm)                                              AS zterm_vbkd_item,
    MAX(kdh.zterm)                                              AS zterm_vbkd_hdr,
    MAX(kv.zterm)                                               AS zterm_knvv,

    /* Delivery date */
    MAX(ep.edatu_first)                                         AS deliv_vbep_first,
    MAX(ep.edatu_last)                                          AS deliv_vbep_last,
    MAX(ep.edatu_first_confirmed)                               AS deliv_vbep_first_confirmed,
    MAX(ep.mbdat_first)                                         AS deliv_vbep_mbdat,
    MAX(ep.wadat_first)                                         AS deliv_vbep_wadat,
    MAX("sap_stg_ups".sap_date(ak.vdatu))                       AS deliv_vbak_vdatu,
    MAX("sap_stg_ups".sap_date(lk.lfdat))                       AS deliv_likp_lfdat,
    MAX("sap_stg_ups".sap_date(lk.wadat))                       AS deliv_likp_wadat,
    MAX("sap_stg_ups".sap_date(lk.wadat_ist))                   AS deliv_likp_wadat_ist,

    /* PO number */
    MAX(kdi.bstkd)                                              AS po_vbkd_item,
    MAX(kdh.bstkd)                                              AS po_vbkd_hdr,
    MAX(ak.bstnk)                                               AS po_vbak,
    MAX(h.bstnk_vf)                                             AS po_vbrk,

    /* Material cost (per unit, INR) */
    MAX(ROUND(i.wavwr * h.xrate / NULLIF(i.fkimg, 0), 4))       AS unit_wavwr,
    MAX(mb.vprsv)                                               AS mbew_price_control,
    MAX(mb.stprs_unit)                                          AS unit_mbew_stprs,
    MAX(mb.verpr_unit)                                          AS unit_mbew_verpr,

    /* Payment */
    MAX(py.gl_first_debit)                                      AS gl_first_debit,
    MAX(py.amt_first_debit)                                     AS amt_first_debit,
    MAX(py.gl_last_debit)                                       AS gl_last_debit,
    MAX(py.amt_last_debit)                                      AS amt_last_debit,
    MAX(py.gl_max_debit)                                        AS gl_max_debit,
    MAX(py.amt_max_debit)                                       AS amt_max_debit,
    MAX(py.gl_first_credit)                                     AS gl_first_credit,
    MAX(py.amt_first_credit)                                    AS amt_first_credit,
    MAX(py.clr_gl_lines)                                        AS clr_gl_lines,

    /* Packlist No. */
    MAX(i.vgbel)                                                AS delivery,
    MAX(fa.flow_proforma)                                       AS pack_proforma_item,
    MAX(fa.flow_shipment)                                       AS pack_shipment_item,
    MAX(fa.flow_handling_unit)                                  AS pack_hu_item,
    MAX(fh.flow_proforma)                                       AS pack_proforma_hdr,
    MAX(fh.flow_shipment)                                       AS pack_shipment_hdr,

    /* HSN */
    MAX(i.werks)                                                AS plant,
    MAX(ma.steuc_by_plant)                                      AS hsn_by_plant

FROM itm i
JOIN hdr h                                    ON h.vbeln = i.vbeln
LEFT JOIN "sap_stg_ups"."stg_ups_zue_vbpa"    pb  ON pb.vbeln = i.vbeln AND pb.parvw = 'WE'
LEFT JOIN "sap_stg_ups"."stg_ups_zue_vbpa_so" ps  ON ps.vbeln = i.aubel AND ps.parvw = 'WE'
LEFT JOIN "sap_stg_ups"."stg_ups_zue_t151t"   tb  ON tb.kdgrp = h.kdgrp
LEFT JOIN "sap_stg_ups"."stg_ups_zue_knvv"    kv  ON kv.kunnr = h.kunag AND kv.vkorg = h.vkorg
                                                 AND kv.vtweg = h.vtweg AND kv.spart = h.spart
LEFT JOIN "sap_stg_ups"."stg_ups_zue_t151t"   tk  ON tk.kdgrp = kv.kdgrp
LEFT JOIN "sap_stg_ups"."stg_ups_zue_knvv"    kva ON kva.kunnr = h.kunag
LEFT JOIN "sap_stg_ups"."stg_ups_zue_vbkd"    kdi ON kdi.vbeln = i.aubel AND kdi.posnr = i.aupos
LEFT JOIN "sap_stg_ups"."stg_ups_zue_vbkd"    kdh ON kdh.vbeln = i.aubel AND kdh.posnr = '000000'
LEFT JOIN "sap_stg_ups"."stg_ups_zue_vbak"    ak  ON ak.vbeln  = i.aubel
LEFT JOIN vbep_agg                            ep  ON ep.vbeln  = i.aubel AND ep.posnr = i.aupos
LEFT JOIN "sap_stg_ups"."stg_ups_zue_likp"    lk  ON lk.vbeln  = i.vgbel
LEFT JOIN mbew1                               mb  ON mb.matnr  = i.matnr AND mb.bwkey = i.werks
LEFT JOIN pay                                 py  ON py.bukrs  = h.bukrs AND py.belnr = h.belnr AND py.gjahr = h.gjahr
LEFT JOIN vbfa_agg                            fa  ON fa.vbelv  = i.vgbel AND fa.posnv = i.vgpos
LEFT JOIN vbfa_hdr                            fh  ON fh.vbelv  = i.vgbel
LEFT JOIN marc_all                            ma  ON ma.matnr  = i.matnr
GROUP BY i.vbeln, i.posnr
ORDER BY i.vbeln, i.posnr;
