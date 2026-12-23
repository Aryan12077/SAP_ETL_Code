-- Chart of accounts with FS version (S/4HANA) — from the PICFARE query library (HANA/POSTGRES QUERIES/chart_of_accounts_hana_final.sql).
-- Names in double braces are SAP tables (resolved to the pipeline's staging tables) or parameters.

WITH RECURSIVE pc AS (
         SELECT {{FAGL_011PC}}.versn,
            {{FAGL_011PC}}.id,
            NULLIF(NULLIF(TRIM(BOTH FROM {{FAGL_011PC}}.parent), ''::text), '000000'::text) AS parent,
            NULLIF(NULLIF(TRIM(BOTH FROM {{FAGL_011PC}}.child), ''::text), '000000'::text) AS child,
            NULLIF(NULLIF(TRIM(BOTH FROM {{FAGL_011PC}}.nextn), ''::text), '000000'::text) AS nextn,
            TRIM(BOTH FROM {{FAGL_011PC}}.ergsl) AS ergsl,
            NULLIF(TRIM(BOTH FROM {{FAGL_011PC}}.sign), ''::text) AS reverse_sign,
            NULLIF(TRIM(BOTH FROM {{FAGL_011PC}}.type), ''::text) AS node_type
           FROM {{FAGL_011PC}}
        ), sib AS (
         SELECT c.versn,
            c.id,
            1 AS pos
           FROM pc p
             JOIN pc c ON c.versn = p.versn AND c.id = p.child
        UNION ALL
         SELECT n_1.versn,
            n_1.id,
            s_1.pos + 1
           FROM sib s_1
             JOIN pc cur ON cur.versn = s_1.versn AND cur.id = s_1.id
             JOIN pc n_1 ON n_1.versn = cur.versn AND n_1.id = cur.nextn
          WHERE s_1.pos < 9999
        ), tree AS (
         SELECT r.versn,
            r.id,
            r.ergsl,
            r.reverse_sign,
            r.node_type,
            1 AS lvl,
            ARRAY[r.ergsl] AS path,
            '0001'::text AS sort_key
           FROM pc r
          WHERE r.parent IS NULL
        UNION ALL
         SELECT c.versn,
            c.id,
            c.ergsl,
            c.reverse_sign,
            c.node_type,
            t.lvl + 1,
            t.path || c.ergsl,
            ((t.sort_key || '.'::text) || lpad(COALESCE(s_1.pos, 9999)::text, 4, '0'::text)) || COALESCE('#'::text || c.id, ''::text)
           FROM tree t
             JOIN pc c ON c.versn = t.versn AND c.parent = t.id
             LEFT JOIN sib s_1 ON s_1.versn = c.versn AND s_1.id = c.id
          WHERE t.lvl < 20
        ), node AS (
         SELECT DISTINCT ON (tree.versn, tree.ergsl) tree.versn,
            tree.id,
            tree.ergsl,
            tree.reverse_sign,
            tree.node_type,
            tree.lvl,
            tree.path,
            tree.sort_key
           FROM tree
          ORDER BY tree.versn, tree.ergsl, tree.lvl, tree.sort_key
        ), fsv_name AS (
         SELECT DISTINCT ON ({{T011T}}.versn) {{T011T}}.versn,
            NULLIF(TRIM(BOTH FROM {{T011T}}.vstxt), ''::text) AS vstxt
           FROM {{T011T}}
          WHERE {{T011T}}.spras = 'E'::text
          ORDER BY {{T011T}}.versn
        ), node_text AS (
         SELECT DISTINCT ON ({{FAGL_011QT}}.versn, (TRIM(BOTH FROM {{FAGL_011QT}}.ergsl))) {{FAGL_011QT}}.versn,
            TRIM(BOTH FROM {{FAGL_011QT}}.ergsl) AS ergsl,
            NULLIF(TRIM(BOTH FROM {{FAGL_011QT}}.txt45), ''::text) AS txt
           FROM {{FAGL_011QT}}
          WHERE {{FAGL_011QT}}.spras = 'E'::text
          ORDER BY {{FAGL_011QT}}.versn, (TRIM(BOTH FROM {{FAGL_011QT}}.ergsl)), (
                CASE
                    WHEN {{FAGL_011QT}}.txtyp = 'K'::text THEN 0
                    ELSE 1
                END), {{FAGL_011QT}}.txtyp, {{FAGL_011QT}}.zeile
        ), acct AS (
         SELECT t.bukrs,
            t.butxt,
            a_1.ktopl,
            a_1.saknr,
            a_1.xbilk,
            a_1.gvtyp,
            a_1.ktoks,
            a_1.glaccount_type,
            a_1.func_area,
            a_1.xloev,
            a_1.xspeb AS xspeb_chart,
            tx.txt20,
            tx.txt50,
            b.saknr IS NOT NULL AS in_company,
            b.waers,
            b.xopvw,
            b.xkres,
            b.mitkz,
            b.xspeb AS xspeb_cc,
            b.xloeb,
            b.fstag
           FROM {{T001}} t
             JOIN {{SKA1}} a_1 ON a_1.ktopl = t.ktopl
             LEFT JOIN {{SKAT}} tx ON tx.ktopl = a_1.ktopl AND tx.saknr = a_1.saknr AND tx.spras = 'E'::text
             LEFT JOIN {{SKB1}} b ON b.bukrs = t.bukrs AND b.saknr = a_1.saknr
        ), versions AS (
         SELECT DISTINCT pc.versn
           FROM pc
        ), assigned AS (
         SELECT v.versn,
            a_1.bukrs,
            a_1.saknr,
            TRIM(BOTH FROM z.ergsl) AS ergsl,
                CASE
                    WHEN z.ergsl IS NULL THEN 'Not assigned'::text
                    WHEN COALESCE(z.xsoll, ''::text) = 'X'::text AND COALESCE(z.xhabn, ''::text) <> 'X'::text THEN 'Debit balance'::text
                    WHEN COALESCE(z.xhabn, ''::text) = 'X'::text AND COALESCE(z.xsoll, ''::text) <> 'X'::text THEN 'Credit balance'::text
                    ELSE 'Debit and credit'::text
                END AS assignment,
            NULLIF(TRIM(BOTH FROM z.xverd), ''::text) AS xverd
           FROM versions v
             CROSS JOIN acct a_1
             LEFT JOIN {{FAGL_011ZC}} z ON z.versn = v.versn AND z.ktopl = a_1.ktopl AND a_1.saknr >= z.vonkt AND a_1.saknr <= z.biskt
        )
 SELECT s.versn AS "FSV Version",
    a.bukrs AS "Company Code",
    a.butxt AS "Company Name",
    a.ktopl AS "Chart of Accounts",
    n.path[1] AS "Level 1 Code",
    COALESCE(fn.vstxt, t1.txt, n.path[1]) AS "Level 1 Text",
    n.path[2] AS "Level 2 Code",
    t2.txt AS "Level 2 Text",
    n.path[3] AS "Level 3 Code",
    t3.txt AS "Level 3 Text",
    n.path[4] AS "Level 4 Code",
    t4.txt AS "Level 4 Text",
    n.path[5] AS "Level 5 Code",
    t5.txt AS "Level 5 Text",
    n.path[6] AS "Level 6 Code",
    t6.txt AS "Level 6 Text",
    s.ergsl AS "Assigned Level Code",
    tn.txt AS "Assigned Level Text",
    n.lvl AS "Assigned Level",
    array_to_string(n.path, ' -> '::text) AS "Hierarchy Path",
    COALESCE(n.sort_key, '9999'::text) AS "Sort Key",
    s.assignment AS "Assignment",
        CASE
            WHEN n.reverse_sign IS NOT NULL THEN 'Y'::text
            ELSE 'N'::text
        END AS "Reverse Sign",
    a.saknr AS "G/L Account",
    a.txt20 AS "G/L Short Text",
    a.txt50 AS "G/L Long Text",
        CASE
            WHEN a.xbilk = 'X'::text THEN 'Balance Sheet'::text
            ELSE 'Profit & Loss'::text
        END AS "Statement",
    a.gvtyp AS "P&L Statement Type",
    a.ktoks AS "Account Group",
    a.glaccount_type AS "G/L Account Type",
    a.func_area AS "Functional Area",
        CASE
            WHEN a.in_company THEN 'Y'::text
            ELSE 'N'::text
        END AS "Exists in Company Code",
    a.waers AS "Account Currency",
        CASE
            WHEN a.xopvw = 'X'::text THEN 'Y'::text
            ELSE 'N'::text
        END AS "Open Item Managed",
        CASE
            WHEN a.xkres = 'X'::text THEN 'Y'::text
            ELSE 'N'::text
        END AS "Line Item Display",
        CASE a.mitkz
            WHEN 'K'::text THEN 'Vendor'::text
            WHEN 'D'::text THEN 'Customer'::text
            WHEN 'A'::text THEN 'Asset'::text
            ELSE NULL::text
        END AS "Reconciliation Account For",
    a.fstag AS "Field Status Group",
        CASE
            WHEN a.xspeb_chart = 'X'::text OR a.xspeb_cc = 'X'::text THEN 'Y'::text
            ELSE 'N'::text
        END AS "Blocked for Posting",
        CASE
            WHEN a.xloev = 'X'::text OR a.xloeb = 'X'::text THEN 'Y'::text
            ELSE 'N'::text
        END AS "Marked for Deletion"
   FROM assigned s
     JOIN acct a ON a.bukrs = s.bukrs AND a.saknr = s.saknr
     LEFT JOIN node n ON n.versn = s.versn AND n.ergsl = s.ergsl
     LEFT JOIN node_text tn ON tn.versn = s.versn AND tn.ergsl = s.ergsl
     LEFT JOIN node_text t1 ON t1.versn = s.versn AND t1.ergsl = n.path[1]
     LEFT JOIN fsv_name fn ON fn.versn = s.versn
     LEFT JOIN node_text t2 ON t2.versn = s.versn AND t2.ergsl = n.path[2]
     LEFT JOIN node_text t3 ON t3.versn = s.versn AND t3.ergsl = n.path[3]
     LEFT JOIN node_text t4 ON t4.versn = s.versn AND t4.ergsl = n.path[4]
     LEFT JOIN node_text t5 ON t5.versn = s.versn AND t5.ergsl = n.path[5]
     LEFT JOIN node_text t6 ON t6.versn = s.versn AND t6.ergsl = n.path[6]
  ORDER BY s.versn, a.bukrs, (COALESCE(n.sort_key, '9999'::text)), a.saknr, s.assignment;
