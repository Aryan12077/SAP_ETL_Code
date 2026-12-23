-- Company master — from the PICFARE query library (HANA/POSTGRES QUERIES/Postgres Queries Masters/company_master.sql).
-- Names in double braces are SAP tables (resolved to the pipeline's staging tables) or parameters.

SELECT
    TRIM(c.rcomp)   AS group_company_code,
    TRIM(g.name1)   AS group_company_name,
    TRIM(c.bukrs)   AS company_code,
    TRIM(c.butxt)   AS company_name,
    TRIM(c.waers)   AS base_currency_code

FROM {{T001}} c

INNER JOIN {{T880}} g
    ON g.rcomp = c.rcomp

ORDER BY
    c.bukrs;
