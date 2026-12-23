# UPS (Universal Precision Screws) — SAP S/4HANA extraction

Same layout as `ECC\` and `HANA\`: one folder per module, Postgres report queries in `POSTGRES QUERIES\`.

| Folder | Scripts |
|---|---|
| (1) SALES | ZUE_Sales_Register_UPS.py — ZUE sales register (ZSD_UE_DTLS) |
| (2) PURCHASE | ZGR_Details_UPS.py — GR details register |
| (3)–(5), HR, MASTERS | (empty for now) |
| POSTGRES QUERIES\Sales Queries | zue_sales_register_ups_postgres.sql, zue_diagnostics_ups_postgres.sql |

## Connection (.env in the PICFARE FINAL root)
SAP: `UPS_ROUTER, UPS_ASHOST, UPS_SYSNR, UPS_CLIENT, UPS_USER, UPS_PASSWD, UPS_LANG`
(read through `connections.get_sap_params("UPS")`; a missing value stops the script and names it).
PostgreSQL: `PG_*`; staging schema `STAGING_SCHEMA_UPS` (default `sap_stg_ups`).

## Run (from the PICFARE FINAL root, venv active)
    python "UPS\(1) SALES\ZUE_Sales_Register_UPS.py" --from 01.11.2026 --to 30.11.2026
    python "UPS\(2) PURCHASE\ZGR_Details_UPS.py" --from 01.09.2026 --to 30.09.2026
Exports go to `PICFARE FINAL\Claude outputs`; logs to a `logs` folder next to each script.
