from portal_api.gateways.fake import FakeSapGateway
from portal_api.gateways.sap import RfcReader, format_options
from portal_api.services.validation import assess_watermark, infer_watermark_type


def test_format_options_respects_width_and_literals():
    where = "TABNAME IN (" + ", ".join(f"'TABLE_{i:03d}'" for i in range(30)) + ") AND DDTEXT LIKE '%Sales Doc header%'"
    rows = format_options(where)
    assert all(len(r["TEXT"]) <= 72 for r in rows)
    assert any("'%Sales Doc header%'" in r["TEXT"] for r in rows)
    assert " ".join(r["TEXT"] for r in rows) == where


def test_reader_falls_back_to_rfc_read_table():
    s = FakeSapGateway().open({"ashost": "x", "passwd": "p", "_no_bbp": "1"})
    r = RfcReader(s)
    rows = r.read("T000", ["MANDT"])
    assert rows == [["100"]] and r.function_used == "RFC_READ_TABLE"


def test_watermark_rules():
    assert infer_watermark_type({"name": "TIMESTAMP", "dataType": "DEC", "length": 15, "domain": "TZNTSTMPS"}) == "timestamp"
    assert assess_watermark({"name": "CHGNR", "dataType": "NUMC", "length": 3, "description": ""})["suitability"] == "unsuitable"
    assert assess_watermark({"name": "ERDAT", "dataType": "DATS", "length": 8, "description": "Created on"})["suitability"] == "caution"
    assert assess_watermark({"name": "AEDAT", "dataType": "DATS", "length": 8, "description": "Changed on"})["suitability"] == "good"
