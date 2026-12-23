-- Material hierarchy – PGMI (ECC) — from the PICFARE query library (ECC/POSTGRES QUERIES/mara_makt_pgmi_mard_hierarchy.sql).
-- Names in double braces are SAP tables (resolved to the pipeline's staging tables) or parameters.

SELECT 
    -- LEVEL 1: MAIN GROUP
    pg_level1.PRGRP AS MAIN_GROUP,
    makt_main.MAKTX AS MAIN_PGROUP_DESCRIPTION,

    -- LEVEL 2: PRODUCT GROUP
    pg_level1.NRMIT AS PRODUCT_GROUP,
    makt_sub.MAKTX AS PGROUP_DESCRIPTION,

    -- LEVEL 3: MATERIAL
    pg_level2.NRMIT AS MATERIAL,
    makt_mat.MAKTX AS MATERIAL_DESCRIPTION,

    -- MATERIAL DETAILS
    mara.MTART AS MATERIAL_TYPE,
    t134t.MTBEZ AS MATERIAL_TYPE_DESCRIPTION,

    mara.MATKL AS MATERIAL_GROUP,
    t023t.WGBEZ AS MATERIAL_GROUP_DESCRIPTION,

    mara.MEINS AS UOM,

    -- PLANT + STORAGE LOCATION
    mard.WERKS AS PLANT,
    mard.LGORT AS STORAGE_LOCATION

FROM {{PGMI}} pg_level1

INNER JOIN {{PGMI}} pg_level2
    ON pg_level1.NRMIT = pg_level2.PRGRP


-- Main Group Description
LEFT JOIN {{MAKT}} makt_main
    ON pg_level1.PRGRP = makt_main.MATNR
    AND makt_main.SPRAS = 'E'


-- Product Group Description
LEFT JOIN {{MAKT}} makt_sub
    ON pg_level1.NRMIT = makt_sub.MATNR
    AND makt_sub.SPRAS = 'E'


-- Material Description
LEFT JOIN {{MAKT}} makt_mat
    ON pg_level2.NRMIT = makt_mat.MATNR
    AND makt_mat.SPRAS = 'E'


-- Material Master
LEFT JOIN {{MARA}} mara
    ON pg_level2.NRMIT = mara.MATNR


-- Material Type Description
LEFT JOIN {{T134T}} t134t
    ON mara.MTART = t134t.MTART
    AND t134t.SPRAS = 'E'


-- Material Group Description
LEFT JOIN {{T023T}} t023t
    ON mara.MATKL = t023t.MATKL
    AND t023t.SPRAS = 'E'


-- Plant + Storage Location
LEFT JOIN {{MARD}} mard
    ON pg_level2.NRMIT = mard.MATNR
;