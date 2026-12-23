-- =============================================================================
-- Vendor (supplier) master — SAP S/4HANA
-- One row per vendor × company code, with the fields of the XK03 / BP supplier screens:
-- name, search terms, account group, address, phone / mobile / e-mail, blocks,
-- reconciliation account, payment terms and methods, first bank account (bank name,
-- SWIFT, IBAN) and the number of bank accounts.
-- Source : staging tables written by MASTERS/sap_vendor_master.py
--          (sap_stg_hana.stg_sap_vendor_master_<table>). Texts are in the language the
--          script extracts (VENDOR_LANGUAGE, default E), so no language filter here.
-- Same logic as the portal template "Vendor master" (portal_api/sql_templates/vendor_master.sql).
-- Vendors without company code data (no LFB1 row) are not included.
-- =============================================================================

WITH CTE_LFB1 AS (
    -- Fan-out driver: one row per (vendor, company code).
    SELECT DISTINCT ON (lifnr, bukrs)
        lifnr, bukrs, akont, zterm, zwels, zahls, sperr, loevm, altkn, busab, reprf, erdat, ernam
    FROM "sap_stg_hana"."stg_sap_vendor_master_lfb1"
    ORDER BY lifnr, bukrs
),

CTE_ADDRESS AS (
    -- Organisation address (international version '' only), the version valid today.
    SELECT DISTINCT ON (addrnumber)
        addrnumber, title, sort2, street, house_num1, str_suppl1, str_suppl2, city2,
        po_box, date_from, date_to
    FROM "sap_stg_hana"."stg_sap_vendor_master_adrc"
    WHERE COALESCE(trim(nation), '') = ''
    ORDER BY addrnumber,
             (COALESCE(date_from, '') <= to_char(current_date, 'YYYYMMDD')) DESC,
             date_from DESC
),

CTE_MOBILE AS (
    -- Mobile number: ADR2 rows flagged as mobile (R3_USER 2 = default mobile, 3 = mobile).
    SELECT DISTINCT ON (addrnumber)
        addrnumber, tel_number AS mobile
    FROM "sap_stg_hana"."stg_sap_vendor_master_adr2"
    WHERE COALESCE(trim(persnumber), '') = '' AND trim(r3_user) IN ('2', '3')
      AND COALESCE(trim(tel_number), '') <> ''
    ORDER BY addrnumber, (trim(flgdefault) = 'X') DESC, trim(r3_user), consnumber
),

CTE_PHONE AS (
    -- Fixed-line number from ADR2 (used when LFA1.TELF1 is empty).
    SELECT DISTINCT ON (addrnumber)
        addrnumber, tel_number AS phone, tel_extens AS extension
    FROM "sap_stg_hana"."stg_sap_vendor_master_adr2"
    WHERE COALESCE(trim(persnumber), '') = '' AND COALESCE(trim(r3_user), '') IN ('', '1')
      AND COALESCE(trim(tel_number), '') <> ''
    ORDER BY addrnumber, (trim(flgdefault) = 'X') DESC, consnumber
),

CTE_EMAIL AS (
    -- Default e-mail address (first one if none is flagged).
    SELECT DISTINCT ON (addrnumber)
        addrnumber, smtp_addr AS email
    FROM "sap_stg_hana"."stg_sap_vendor_master_adr6"
    WHERE COALESCE(trim(persnumber), '') = '' AND COALESCE(trim(smtp_addr), '') <> ''
    ORDER BY addrnumber, (trim(flgdefault) = 'X') DESC, consnumber
),

CTE_BANKS AS (
    -- Bank accounts per vendor; the first (bank ID 0001, as in the Payment Transactions tab)
    -- is shown in full, the others are counted.
    SELECT
        lifnr, bvtyp, banks, bankl, bankn, bkont, koinh,
        COUNT(*) OVER (PARTITION BY lifnr) AS bank_count,
        ROW_NUMBER() OVER (PARTITION BY lifnr
                           ORDER BY NULLIF(trim(bvtyp), '') NULLS LAST, banks, bankl, bankn) AS rn
    FROM "sap_stg_hana"."stg_sap_vendor_master_lfbk"
),

CTE_BANK_NAME AS (
    SELECT DISTINCT ON (banks, bankl) banks, bankl, banka, ort01 AS bank_city, swift
    FROM "sap_stg_hana"."stg_sap_vendor_master_bnka"
    ORDER BY banks, bankl
),

CTE_IBAN AS (
    SELECT DISTINCT ON (banks, bankl, bankn) banks, bankl, bankn, iban
    FROM "sap_stg_hana"."stg_sap_vendor_master_tiban"
    WHERE COALESCE(trim(iban), '') <> ''
    ORDER BY banks, bankl, bankn, iban
),

CTE_PAYMENT_METHOD AS (
    -- T042Z is keyed by country + payment method: the text of the company code's country
    -- would be exact; one text per method is kept here (they rarely differ).
    SELECT DISTINCT ON (zlsch) zlsch, text1
    FROM "sap_stg_hana"."stg_sap_vendor_master_t042z"
    WHERE COALESCE(trim(zlsch), '') <> ''
    ORDER BY zlsch, land1, text1
),

CTE_METHODS AS (
    -- LFB1.ZWELS lists the allowed payment methods as single characters ("CT" = C and T).
    SELECT b.lifnr, b.bukrs,
           string_agg(COALESCE(pm.text1, m.code), ', ' ORDER BY m.pos) AS payment_methods
    FROM CTE_LFB1 b
    CROSS JOIN LATERAL regexp_split_to_table(trim(b.zwels), '') WITH ORDINALITY AS m(code, pos)
    LEFT JOIN CTE_PAYMENT_METHOD pm ON pm.zlsch = m.code
    WHERE m.code <> ''
    GROUP BY b.lifnr, b.bukrs
),

CTE_TERMS AS (
    -- Payment terms text (first line of the term).
    SELECT DISTINCT ON (zterm) zterm, text1
    FROM "sap_stg_hana"."stg_sap_vendor_master_t052u"
    ORDER BY zterm, ztagg
)

SELECT
    /* ── Company / Vendor ──────────────────────────────────────── */
    lb.bukrs                                     AS "company_code",
    lf.lifnr                                     AS "vendor_code",
    COALESCE(NULLIF(trim(t3.title_medi), ''), lf.anred) AS "title",
    lf.name1                                     AS "vendor_name",
    concat_ws(' ', NULLIF(trim(lf.name2), ''), NULLIF(trim(lf.name3), ''),
                   NULLIF(trim(lf.name4), ''))   AS "vendor_name_2",
    lf.sortl                                     AS "search_term_1",
    COALESCE(ad.sort2, '')                       AS "search_term_2",

    /* ── Vendor: General Data ──────────────────────────────────── */
    lf.ktokk                                     AS "account_group",
    COALESCE(t77.txt30, '')                      AS "account_group_name",
    lf.kunnr                                     AS "customer_code",
    lf.begru                                     AS "authorization_group",
    lf.konzs                                     AS "group_key",
    lf.werks                                     AS "plant",
    lf.stcd1                                     AS "tax_number_1",
    lf.stceg                                     AS "vat_registration_no",

    /* ── Address ───────────────────────────────────────────────── */
    COALESCE(NULLIF(trim(concat_ws(' ', NULLIF(trim(ad.street), ''), NULLIF(trim(ad.house_num1), ''))), ''),
             lf.stras)                           AS "street",
    concat_ws(', ', NULLIF(trim(ad.str_suppl1), ''), NULLIF(trim(ad.str_suppl2), ''))
                                                 AS "street_2",
    COALESCE(ad.city2, '')                       AS "district",
    lf.ort01                                     AS "city",
    lf.pstlz                                     AS "postal_code",
    COALESCE(NULLIF(trim(lf.pfach), ''), ad.po_box, '') AS "po_box",
    lf.regio                                     AS "region_code",
    COALESCE(t5u.bezei, '')                      AS "region",
    lf.land1                                     AS "country_code",
    COALESCE(t5t.landx, '')                      AS "country",
    lf.spras                                     AS "language",
    CASE WHEN COALESCE(ad.date_from, '') ~ '^[0-9]{8}$' AND ad.date_from <> '00000000'
         THEN to_date(ad.date_from, 'YYYYMMDD') END AS "address_valid_from",
    CASE WHEN COALESCE(ad.date_to, '') ~ '^[0-9]{8}$' AND ad.date_to <> '00000000'
         THEN to_date(ad.date_to, 'YYYYMMDD') END   AS "address_valid_to",

    /* ── Communication ─────────────────────────────────────────── */
    COALESCE(NULLIF(trim(lf.telf1), ''), ph.phone, '') AS "telephone",
    COALESCE(ph.extension, '')                   AS "telephone_extension",
    COALESCE(mo.mobile, '')                      AS "mobile",
    lf.telfx                                     AS "fax",
    COALESCE(em.email, '')                       AS "email",

    /* ── Control / blocks ──────────────────────────────────────── */
    lf.sperr                                     AS "posting_block_all",
    lb.sperr                                     AS "posting_block_company",
    lf.sperm                                     AS "purchasing_block",
    lf.sperq                                     AS "block_function",
    CASE WHEN trim(lf.loevm) = 'X' OR trim(lb.loevm) = 'X' THEN 'X' ELSE '' END
                                                 AS "deletion_flag",

    /* ── Company code data ─────────────────────────────────────── */
    lb.akont                                     AS "reconciliation_account",
    lb.zterm                                     AS "payment_terms",
    COALESCE(tm.text1, '')                       AS "payment_terms_text",
    lb.zwels                                     AS "payment_method_codes",
    COALESCE(pm.payment_methods, '')             AS "payment_methods",
    lb.zahls                                     AS "payment_block",
    lb.reprf                                     AS "check_double_invoice",
    lb.busab                                     AS "accounting_clerk",
    lb.altkn                                     AS "previous_account_no",
    CASE WHEN COALESCE(lb.erdat, '') ~ '^[0-9]{8}$' AND lb.erdat <> '00000000'
         THEN to_date(lb.erdat, 'YYYYMMDD') END  AS "created_on_company",

    /* ── Bank (first account) ──────────────────────────────────── */
    COALESCE(bk.bvtyp, '')                       AS "bank_id",
    COALESCE(bk.banks, '')                       AS "bank_country",
    COALESCE(bk.bankl, '')                       AS "bank_key",
    COALESCE(bn.banka, '')                       AS "bank_name",
    COALESCE(bn.swift, '')                       AS "swift_code",
    COALESCE(bk.bankn, '')                       AS "bank_account",
    COALESCE(bk.bkont, '')                       AS "bank_control_key",
    COALESCE(ib.iban, '')                        AS "iban",
    COALESCE(bk.koinh, '')                       AS "account_holder",
    COALESCE(bk.bank_count, 0)                   AS "bank_accounts",

    /* ── Created ───────────────────────────────────────────────── */
    CASE WHEN COALESCE(lf.erdat, '') ~ '^[0-9]{8}$' AND lf.erdat <> '00000000'
         THEN to_date(lf.erdat, 'YYYYMMDD') END  AS "created_on",
    lf.ernam                                     AS "created_by"

FROM       "sap_stg_hana"."stg_sap_vendor_master_lfa1" lf
INNER JOIN CTE_LFB1    lb  ON lb.lifnr = lf.lifnr                       -- fan-out
LEFT JOIN  CTE_ADDRESS ad  ON ad.addrnumber = lf.adrnr
LEFT JOIN  "sap_stg_hana"."stg_sap_vendor_master_tsad3t"  t3  ON t3.title = ad.title
LEFT JOIN  CTE_PHONE   ph  ON ph.addrnumber = lf.adrnr
LEFT JOIN  CTE_MOBILE  mo  ON mo.addrnumber = lf.adrnr
LEFT JOIN  CTE_EMAIL   em  ON em.addrnumber = lf.adrnr
LEFT JOIN  "sap_stg_hana"."stg_sap_vendor_master_t077y"   t77 ON t77.ktokk = lf.ktokk
LEFT JOIN  "sap_stg_hana"."stg_sap_vendor_master_t005t"   t5t ON t5t.land1 = lf.land1
LEFT JOIN  "sap_stg_hana"."stg_sap_vendor_master_t005u"   t5u ON t5u.land1 = lf.land1 AND t5u.bland = lf.regio
LEFT JOIN  CTE_METHODS pm  ON pm.lifnr = lf.lifnr AND pm.bukrs = lb.bukrs
LEFT JOIN  CTE_TERMS   tm  ON tm.zterm = lb.zterm
LEFT JOIN  CTE_BANKS   bk  ON bk.lifnr = lf.lifnr AND bk.rn = 1
LEFT JOIN  CTE_BANK_NAME bn ON bn.banks = bk.banks AND bn.bankl = bk.bankl
LEFT JOIN  CTE_IBAN    ib  ON ib.banks = bk.banks AND ib.bankl = bk.bankl AND ib.bankn = bk.bankn

ORDER BY
    lb.bukrs ASC,
    lf.lifnr ASC
