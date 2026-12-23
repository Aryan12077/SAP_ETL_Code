-- ZMPRODR – machine production summary (S/4HANA) — from the PICFARE query library (HANA/POSTGRES QUERIES/Production Queries/zmprodr_postgres.sql part 1).
-- Names in double braces are SAP tables (resolved to the pipeline's staging tables) or parameters.

WITH params AS (
    SELECT DATE '2026-01-01' AS date_from,   -- S_BUDAT-LOW
           DATE '2026-06-30' AS date_to,     -- S_BUDAT-HIGH
           NULL::text[] AS machine_list,     -- S_MACH
           NULL::text[] AS arbpl_list,       -- S_ARBPL
           NULL::text[] AS section_list,     -- S_SECT (section code)
           NULL::text[] AS dauat_list        -- S_DAUAT
),
p AS (
    SELECT *, to_char(date_from, 'YYYYMMDD') AS d_from, to_char(date_to, 'YYYYMMDD') AS d_to,
           (date_to - date_from + 1) AS days
    FROM params
),
sect_txt AS (
    SELECT DISTINCT ON (domvalue_l) domvalue_l, ddtext
    FROM   {{DD07T}}
    WHERE  domname = 'ZSACTIONNAME' AND ddlanguage = 'E'
    ORDER  BY domvalue_l, valpos
),
i_data AS (                                   -- machines + looms
    SELECT 1 AS src, a.werks, a.arbpl, a.machine, a.ktext, ''::text AS sectioncode, ''::text AS sectionname
    FROM   {{ZMACHINENO}} a
    UNION ALL
    SELECT 2, z.werks, '', z.loomno, '', z.sectionname, coalesce(t.ddtext, '')
    FROM   {{ZLOOM}} z
    LEFT   JOIN sect_txt t ON t.domvalue_l = z.sectionname
),
i_afru AS (
    SELECT a.arbpl, a.machine, ''::text AS sectionname,
           COALESCE(NULLIF(regexp_replace(btrim(a.std_prod), '^(.*)-$', '-\1'), '')::numeric, 0) AS std_prod,
           COALESCE(NULLIF(regexp_replace(btrim(b.gmnga), '^(.*)-$', '-\1'), '')::numeric, 0)    AS gmnga,
           b.gmein
    FROM   {{ZMACHINENO}} a
    CROSS  JOIN p
    JOIN   {{AFRU}} b ON b.zzmachine = a.machine AND b.werks = a.werks
    LEFT   JOIN {{AFPO}} c ON c.aufnr = b.aufnr
    WHERE  b.budat BETWEEN p.d_from AND p.d_to
      AND  b.stokz = '' AND b.stzhl = ''
      AND  (p.dauat_list IS NULL OR c.dauat = ANY (p.dauat_list))
    UNION ALL
    SELECT '', z.loomno, coalesce(t.ddtext, ''),
           COALESCE(NULLIF(regexp_replace(btrim(z.std_prod), '^(.*)-$', '-\1'), '')::numeric, 0),
           COALESCE(NULLIF(regexp_replace(btrim(b.gmnga), '^(.*)-$', '-\1'), '')::numeric, 0),
           b.gmein
    FROM   {{ZLOOM}} z
    CROSS  JOIN p
    JOIN   {{AFRU}} b ON b.zzmachine = z.sectionname || z.loomno AND b.werks = z.werks
    LEFT   JOIN {{AFPO}} c ON c.aufnr = b.aufnr
    LEFT   JOIN sect_txt t ON t.domvalue_l = z.sectionname
    WHERE  b.budat BETWEEN p.d_from AND p.d_to
      AND  b.stokz = '' AND b.stzhl = ''
      AND  (p.dauat_list IS NULL OR c.dauat = ANY (p.dauat_list))
),
afru_grp AS (
    SELECT arbpl, machine, sectionname,
           sum(gmnga) AS gmnga, min(gmein) AS gmein, min(std_prod) AS std_prod
    FROM   i_afru
    GROUP  BY arbpl, machine, sectionname
),
final AS (
    SELECT d.src, d.werks, d.arbpl, d.machine, d.ktext, d.sectioncode, d.sectionname,
           coalesce(g.std_prod, 0) * p.days AS std_prod_total,
           coalesce(g.gmein, '')            AS gmein,
           coalesce(g.gmnga, 0)             AS gmnga_raw,
           p.date_from, p.date_to
    FROM   i_data d
    CROSS  JOIN p
    LEFT   JOIN afru_grp g ON g.arbpl = d.arbpl AND g.machine = d.machine AND g.sectionname = d.sectionname
    WHERE  (p.machine_list IS NULL OR d.machine     = ANY (p.machine_list))
      AND  (p.arbpl_list   IS NULL OR d.arbpl       = ANY (p.arbpl_list))
      AND  (p.section_list IS NULL OR d.sectioncode = ANY (p.section_list))
)
SELECT werks                    AS "Plant",
       date_from                AS "From Date",
       date_to                  AS "To Date",
       arbpl                    AS "Work Center",
       machine                  AS "Machine No.",
       ktext                    AS "MCN Description",
       std_prod_total           AS "Std. Production",
       gmein                    AS "Uom",
       round(gmnga_raw / 10, 3) AS "Act. Production",
       CASE WHEN std_prod_total <> 0
            THEN round(gmnga_raw / std_prod_total * 100, 3) ELSE 0 END AS "Achieve %",
       sectionname              AS "Section"
FROM   final
ORDER  BY src, arbpl, machine, sectioncode;
