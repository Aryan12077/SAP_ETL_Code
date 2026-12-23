"""Metadata from the PostgreSQL registry (sap_<system>_metadata) instead of RFC calls to DD03L."""
from extractor.extractor import Dd03lMetadata, RegistryMetadata
from extractor.fake_sap import FakeSapConnection
from extractor.tests.test_extractor import check_all, coois, expected, run, spec


def test_metadata_comes_from_the_registry_without_dd03l_calls(pg_params, schema, query, registry, monkeypatch):
    seen = []
    orig = FakeSapConnection.call

    def spy(self, function, **p):
        seen.append(p.get("QUERY_TABLE"))
        return orig(self, function, **p)
    monkeypatch.setattr(FakeSapConnection, "call", spy)
    p = coois(schema)
    assert run(spec(p), pg_params).status == "succeeded"
    assert "DD03L" not in seen and set(seen) == {t["sapTable"] for t in p["tables"]}
    check_all(query, schema, p, expected())


def test_table_missing_from_registry_fails_with_hint(pg_params, schema, query, registry):
    query(f"DELETE FROM \"{registry}\".sap_hana_metadata WHERE sap_table_name = 'JEST'")
    res = run(spec(coois(schema)), pg_params)
    assert res.status == "failed" and res.error.code == "TABLE_NOT_IN_REGISTRY"
    assert "SAP_TABLES" in res.error.hint and res.tables["JEST"].status == "failed"


def test_stale_registry_column_is_reported(pg_params, schema, query, registry):
    query(f"INSERT INTO \"{registry}\".sap_hana_metadata (sap_table_name, sap_field_name, sap_position, sap_datatype, "
          f"sap_length, sap_decimals, source_connection_id, sap_system_type) "
          f"VALUES ('AFKO', 'ZZOLD', 99, 'CHAR', 4, 0, 'HANA', 'HANA')")
    p = coois(schema)
    p["tables"][1]["selectedColumns"].append("ZZOLD")
    res = run(spec(p), pg_params)
    assert res.status == "failed" and "ZZOLD" in str(res.error) and res.tables["AFKO"].status == "failed"


def test_inactive_and_other_language_rows_are_ignored(pg_params, query, registry):
    query(f"UPDATE \"{registry}\".sap_hana_metadata SET is_active = false "
          f"WHERE sap_table_name = 'AUFK' AND sap_field_name = 'KOSTL'")
    query(f"INSERT INTO \"{registry}\".sap_hana_metadata (sap_table_name, sap_field_name, sap_position, sap_keyflag, "
          f"sap_datatype, sap_length, sap_decimals, source_connection_id, sap_system_type, sap_language) "
          f"SELECT sap_table_name, sap_field_name, sap_position, NULL, 'CHAR', 999, 0, source_connection_id, "
          f"sap_system_type, 'DE' FROM \"{registry}\".sap_hana_metadata WHERE sap_table_name = 'AFKO'")
    m = RegistryMetadata(registry, "sap_hana_metadata", pg_params)
    m.prefetch(["AUFK", "AFKO"])
    cols = {c.name: c for c in m.columns(None, "AFKO")}
    assert cols["AUFNR"].key and cols["AUFNR"].length == 12      # the English row wins over the German duplicate
    assert "KOSTL" not in {c.name for c in m.columns(None, "AUFK")}


def test_live_metadata_switch_reads_dd03l(pg_params, schema, query):
    p = coois(schema)
    res = run(spec(p), pg_params, metadata=Dd03lMetadata())
    assert res.status == "succeeded"
    check_all(query, schema, p, expected())
