-- Vendor Bill No. check (ZGR, UPS): SAP's value next to every candidate field in staging.
-- The SAP values come from zgr_details_010926_300926.xlsx (rows where Vendor Bill No. <> Migo inv. No.).
WITH sap(mblnr, sap_vendor_bill) AS (VALUES
  ('5001356329', ''),
  ('5001356324', ''),
  ('5001351645', 'DI/26-27/0407'),
  ('5001351642', 'J/W 26/27 353'),
  ('5001351639', 'SI/26-27/257'),
  ('5001351622', '2482/26-27'),
  ('5001356328', ''),
  ('5001356327', ''),
  ('5001355000', '2026-27/0395'),
  ('5001356074', ''),
  ('5001356073', ''),
  ('5001350259', '2HR2627/243'),
  ('5001350256', '2026-27/173'),
  ('5001350507', '26-27/329'),
  ('5001352339', ''),
  ('5001355024', 'JW/26-27/0241'),
  ('5001356072', ''),
  ('5001352336', '')
)
SELECT s.mblnr, s.sap_vendor_bill,
       h.xblnr  AS mkpf_xblnr,
       h.bktxt  AS mkpf_bktxt,
       string_agg(DISTINCT b.belnr || ' xblnr=' || COALESCE(b.xblnr, '') || ' stblg=' || COALESCE(b.stblg, ''), ' | ') AS invoices
FROM sap s
LEFT JOIN "sap_stg_ups".stg_ups_zgr_mkpf h ON ltrim(h.mblnr, '0') = s.mblnr
LEFT JOIN "sap_stg_ups".stg_ups_zgr_rseg r ON r.lfbnr = h.mblnr AND r.lfgja = h.mjahr
LEFT JOIN "sap_stg_ups".stg_ups_zgr_rbkp b ON b.belnr = r.belnr AND b.gjahr = r.gjahr
GROUP BY 1, 2, 3, 4
ORDER BY 1;
