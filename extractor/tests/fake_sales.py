"""Demo SAP with VA05 / VF05N tables, DD03L incl. ROLLNAME, DD04T; plus helpers to change data like users do."""
from datetime import date, timedelta
from extractor import fake_sap as fs

M = "100"
TODAY = date.today().strftime("%Y%m%d")
OLD = "20250110"

def F(name, key=False, typ="CHAR", ln=10, dec=0):
    return (name, key, typ, ln, dec)

ROLL = {"ERDAT": "ERDAT", "AEDAT": "AEDAT", "AUDAT": "AUDAT", "VDATU": "EDATU_VBAK", "ERZET": "ERZET",
        "EDATU": "EDATU", "FKDAT": "FKDAT", "UDATE": "CDDATUM", "UTIME": "CDUZEIT", "CPUDT": "CPUDT",
        "CPUTM": "CPUTM", "BUDAT": "BUDAT", "BEGDA": "BEGDA", "ENDDA": "ENDDA", "WADAT_IST": "WADAT_IST"}
TEXT = {"ERDAT": "Date on which the record was created", "AEDAT": "Date of Last Change", "AUDAT": "Document Date",
        "EDATU_VBAK": "Requested delivery date", "ERZET": "Entry time", "EDATU": "Schedule line date",
        "FKDAT": "Billing date", "CDDATUM": "Creation date of the change document", "CDUZEIT": "Time changed",
        "CPUDT": "Day On Which Accounting Document Was Entered", "CPUTM": "Time of Entry", "BUDAT": "Posting Date",
        "BEGDA": "Start Date", "ENDDA": "End Date", "WADAT_IST": "Actual Goods Movement Date"}

def D(n): return F(n, typ="DATS", ln=8)
def T(n): return F(n, typ="TIMS", ln=6)

SALES_SCHEMA = {
    "VBAK": [F("MANDT", True, "CLNT", 3), F("VBELN", True), D("ERDAT"), T("ERZET"), D("AEDAT"), D("AUDAT"), D("VDATU"),
             F("BSTNK", ln=35), F("WAERK", typ="CUKY", ln=5), F("VKGRP", ln=3), F("KUNNR"), F("BUKRS_VF", ln=4)],
    "VBAP": [F("MANDT", True, "CLNT", 3), F("VBELN", True), F("POSNR", True, "NUMC", 6), F("MATNR", ln=40),
             F("ARKTX", ln=40), F("KWMENG", typ="QUAN", ln=15, dec=3), F("KBMENG", typ="QUAN", ln=15, dec=3),
             F("NETWR", typ="CURR", ln=15, dec=2), F("VRKME", typ="UNIT", ln=3), F("LGORT", ln=4), F("WERKS", ln=4),
             D("ERDAT"), T("ERZET"), D("AEDAT")],
    "VBEP": [F("MANDT", True, "CLNT", 3), F("VBELN", True), F("POSNR", True, "NUMC", 6), F("ETENR", True, "NUMC", 4),
             D("EDATU"), F("WMENG", typ="QUAN", ln=13, dec=3), F("BMENG", typ="QUAN", ln=13, dec=3)],
    "VBPA": [F("MANDT", True, "CLNT", 3), F("VBELN", True), F("POSNR", True, "NUMC", 6), F("PARVW", True, ln=2),
             F("KUNNR"), F("PERNR", typ="NUMC", ln=8)],
    "VBUK": [F("MANDT", True, "CLNT", 3), F("VBELN", True), F("GBSTK", ln=1)],
    "VBUP": [F("MANDT", True, "CLNT", 3), F("VBELN", True), F("POSNR", True, "NUMC", 6), F("GBSTA", ln=1)],
    "VBFA": [F("MANDT", True, "CLNT", 3), F("RUUID", True, ln=22), F("VBELV"), F("POSNV", typ="NUMC", ln=6), F("VBELN"),
             F("POSNN", typ="NUMC", ln=6), F("VBTYP_N", ln=4), D("ERDAT"), T("ERZET")],
    "LIKP": [F("MANDT", True, "CLNT", 3), F("VBELN", True), D("ERDAT"), D("AEDAT"), D("WADAT_IST")],
    "LIPS": [F("MANDT", True, "CLNT", 3), F("VBELN", True), F("POSNR", True, "NUMC", 6), F("VGBEL"), F("LGORT", ln=4),
             D("ERDAT"), D("AEDAT")],
    "KNA1": [F("MANDT", True, "CLNT", 3), F("KUNNR", True), F("NAME1", ln=35), F("NAME2", ln=35), F("ORT01", ln=35),
             F("LAND1", ln=3), D("ERDAT")],
    "PA0002": [F("MANDT", True, "CLNT", 3), F("PERNR", True, "NUMC", 8), D("ENDDA"), D("BEGDA"), F("VORNA", ln=40),
               F("NACHN", ln=40), F("GBORT", ln=40), F("NATIO", ln=3), F("VNAMC", ln=40), F("NCHMC", ln=40)],
    "CDHDR": [F("MANDANT", True, "CLNT", 3), F("OBJECTCLAS", True, ln=15), F("OBJECTID", True, ln=90),
              F("CHANGENR", True, ln=10), D("UDATE"), T("UTIME"), F("USERNAME", ln=12)],
    "VBRK": [F("MANDT", True, "CLNT", 3), F("VBELN", True), F("FKART", ln=4), F("FKTYP", ln=1), F("VBTYP", ln=4),
             D("FKDAT"), F("VKORG", ln=4), F("VTWEG", ln=2), F("KUNAG"), F("KUNRG"), F("NETWR", typ="CURR", ln=15, dec=2),
             F("WAERK", typ="CUKY", ln=5), F("MWSBK", typ="CURR", ln=13, dec=2), F("RFBSK", ln=1), F("ERNAM", ln=12),
             F("BUKRS", ln=4), D("ERDAT"), T("ERZET"), D("AEDAT"), F("BELNR"), F("GJAHR", typ="NUMC", ln=4),
             F("FKSTO", ln=1), F("SFAKN"), F("BSTNK_VF", ln=35), F("SPART", ln=2), F("ZTERM", ln=4)],
    "VBRP": [F("MANDT", True, "CLNT", 3), F("VBELN", True), F("POSNR", True, "NUMC", 6), F("MATNR", ln=40),
             F("ARKTX", ln=40), F("FKIMG", typ="QUAN", ln=13, dec=3), F("VRKME", typ="UNIT", ln=3),
             F("WAVWR", typ="CURR", ln=13, dec=2), F("VKBUR", ln=4), F("LGORT", ln=4), F("WERKS", ln=4),
             F("NETWR", typ="CURR", ln=15, dec=2), F("GSBER", ln=4), D("ERDAT")],
    "T001L": [F("MANDT", True, "CLNT", 3), F("WERKS", True, ln=4), F("LGORT", True, ln=4), F("LGOBE", ln=16)],
    "PA0001": [F("MANDT", True, "CLNT", 3), F("PERNR", True, "NUMC", 8), D("ENDDA"), D("BEGDA"), F("ENAME", ln=40),
               F("SNAME", ln=30), F("BUKRS", ln=4), F("WERKS", ln=4)],
    "MBEW": [F("MANDT", True, "CLNT", 3), F("MATNR", True, ln=40), F("BWKEY", True, ln=4),
             F("STPRS", typ="CURR", ln=11, dec=2), F("VERPR", typ="CURR", ln=11, dec=2)],
    "BKPF": [F("MANDT", True, "CLNT", 3), F("BUKRS", True, ln=4), F("BELNR", True), F("GJAHR", True, "NUMC", 4),
             D("BUDAT"), D("CPUDT"), T("CPUTM"), F("AWTYP", ln=5), F("AWKEY", ln=20)],
}


def install():
    fs.SCHEMA.update(SALES_SCHEMA)
    fs.SCHEMA["DD03L"] = fs.SCHEMA["DD03L"] + [F("ROLLNAME", ln=30)] if not any(f[0] == "ROLLNAME" for f in fs.SCHEMA["DD03L"]) else fs.SCHEMA["DD03L"]
    fs.SCHEMA["DD04T"] = [F("ROLLNAME", True, ln=30), F("DDLANGUAGE", True, "LANG", 1), F("AS4LOCAL", True, ln=1),
                          F("DDTEXT", ln=60)]
    d = fs.DATA
    vbak, vbap, vbep, vbpa, vbuk, vbup, vbfa, lips, likp = [], [], [], [], [], [], [], [], []
    for bukrs, base, n in (("1100", 10000, 20), ("3100", 20000, 5)):
        for i in range(1, n + 1):
            v = f"{base + i:010d}"
            vbak.append({"MANDT": M, "VBELN": v, "ERDAT": OLD, "ERZET": "101500", "AEDAT": "", "AUDAT": OLD,
                         "VDATU": "20250120", "BSTNK": f"PO-{i}", "WAERK": "PGK", "VKGRP": "001",
                         "KUNNR": f"{(i % 4) + 1:010d}", "BUKRS_VF": bukrs})
            vbuk.append({"MANDT": M, "VBELN": v, "GBSTK": "A"})
            for p in ("000010", "000020"):
                vbap.append({"MANDT": M, "VBELN": v, "POSNR": p, "MATNR": f"MAT{i % 3 + 1:04d}", "ARKTX": "Bolt | M10",
                             "KWMENG": "10.000", "KBMENG": "10.000", "NETWR": "100.00", "VRKME": "PC", "LGORT": "0001",
                             "WERKS": "1101", "ERDAT": OLD, "ERZET": "101500", "AEDAT": ""})
                vbup.append({"MANDT": M, "VBELN": v, "POSNR": p, "GBSTA": "A"})
                vbep.append({"MANDT": M, "VBELN": v, "POSNR": p, "ETENR": "0001", "EDATU": "20250120",
                             "WMENG": "10.000", "BMENG": "10.000"})
            vbpa.append({"MANDT": M, "VBELN": v, "POSNR": "000000", "PARVW": "AG", "KUNNR": f"{(i % 4) + 1:010d}"})
            vbpa.append({"MANDT": M, "VBELN": v, "POSNR": "000000", "PARVW": "ZM", "PERNR": f"{(i % 2) + 1:08d}"})
            dl = f"{80000000 + base + i:010d}"
            vbfa.append({"MANDT": M, "RUUID": f"R{v}", "VBELV": v, "POSNV": "000010", "VBELN": dl, "POSNN": "000010",
                         "VBTYP_N": "J", "ERDAT": "20250115", "ERZET": "090000"})
            likp.append({"MANDT": M, "VBELN": dl, "ERDAT": "20250115", "AEDAT": "", "WADAT_IST": ""})
            lips.append({"MANDT": M, "VBELN": dl, "POSNR": "000010", "VGBEL": v, "LGORT": "0001",
                         "ERDAT": "20250115", "AEDAT": ""})
    kna1 = [{"MANDT": M, "KUNNR": f"{k:010d}", "NAME1": f"Customer {k}", "NAME2": "", "ORT01": "Lae", "LAND1": "PG",
             "ERDAT": "20240101"} for k in range(1, 6)]
    pa2 = [{"MANDT": M, "PERNR": f"{k:08d}", "BEGDA": "20200101", "ENDDA": "99991231", "VORNA": f"First{k}",
            "NACHN": f"Last{k}", "GBORT": "", "NATIO": "PG", "VNAMC": "", "NCHMC": ""} for k in (1, 2, 3)]
    vbrk, vbrp, vbpa_b, bkpf = [], [], [], []
    for i in range(1, 31):
        v = f"{90000000 + i:010d}"
        vbrk.append({"MANDT": M, "VBELN": v, "FKART": "F2", "FKTYP": "L", "VBTYP": "M", "FKDAT": "20250201",
                     "VKORG": "1100", "VTWEG": "10", "KUNAG": f"{(i % 4) + 1:010d}", "KUNRG": f"{(i % 4) + 1:010d}",
                     "NETWR": "200.00", "WAERK": "PGK", "MWSBK": "20.00", "RFBSK": "C", "ERNAM": "SALES1",
                     "BUKRS": "1100" if i <= 25 else "3100", "ERDAT": "20250201", "ERZET": "120000", "AEDAT": "",
                     "BELNR": f"{1400000000 + i}", "GJAHR": "2025", "FKSTO": "", "SFAKN": "", "BSTNK_VF": "",
                     "SPART": "00", "ZTERM": "0001"})
        vbrp.append({"MANDT": M, "VBELN": v, "POSNR": "000010", "MATNR": f"MAT{i % 3 + 1:04d}", "ARKTX": "Bolt",
                     "FKIMG": "2.000", "VRKME": "PC", "WAVWR": "50.00", "VKBUR": "BR01", "LGORT": "0001",
                     "WERKS": "1101", "NETWR": "200.00", "GSBER": "", "ERDAT": "20250201"})
        vbpa_b.append({"MANDT": M, "VBELN": v, "POSNR": "000000", "PARVW": "VE", "PERNR": "00000003"})
        bkpf.append({"MANDT": M, "BUKRS": "1100", "BELNR": f"{1400000000 + i}", "GJAHR": "2025", "BUDAT": "20250201",
                     "CPUDT": "20250201", "CPUTM": "120500", "AWTYP": "VBRK", "AWKEY": v})
    d.update({"VBAK": vbak, "VBAP": vbap, "VBEP": vbep, "VBPA": vbpa + vbpa_b, "VBUK": vbuk, "VBUP": vbup,
              "VBFA": vbfa, "LIKP": likp, "LIPS": lips, "KNA1": kna1, "PA0002": pa2, "CDHDR": [],
              "VBRK": vbrk, "VBRP": vbrp,
              "T001L": [{"MANDT": M, "WERKS": "1101", "LGORT": "0001", "LGOBE": "Main store"}],
              "PA0001": [{"MANDT": M, "PERNR": "00000003", "BEGDA": "20200101", "ENDDA": "99991231",
                          "ENAME": "Sales Exec", "SNAME": "EXEC SALES", "BUKRS": "1100", "WERKS": "1101"}],
              "MBEW": [{"MANDT": M, "MATNR": f"MAT{k:04d}", "BWKEY": "1101", "STPRS": "5.00", "VERPR": "5.10"}
                       for k in (1, 2, 3)],
              "BKPF": bkpf})
    makt = [r for r in d["MAKT"] if not r["MATNR"].startswith("MAT0")] + [
        {"MANDT": M, "MATNR": f"MAT{k:04d}", "SPRAS": "E", "MAKTX": f"Material {k}"} for k in (1, 2, 3)]
    d["MAKT"] = makt
    _rebuild_dd()


def _rebuild_dd():
    dd = []
    for tab, fields in fs.SCHEMA.items():
        for pos, (f, key, typ, ln, dec) in enumerate(fields, 1):
            dd.append({"TABNAME": tab, "FIELDNAME": f, "AS4LOCAL": "A", "AS4VERS": "0000", "POSITION": f"{pos:04d}",
                       "KEYFLAG": "X" if key else "", "DATATYPE": typ, "LENG": f"{ln:06d}", "DECIMALS": f"{dec:06d}",
                       "ROLLNAME": ROLL.get(f, f if typ in ("DATS", "TIMS") else "")})
        dd.append({"TABNAME": tab, "FIELDNAME": ".INCLUDE", "AS4LOCAL": "A", "AS4VERS": "0000", "POSITION": "0099",
                   "KEYFLAG": "", "DATATYPE": "", "LENG": "000000", "DECIMALS": "000000", "ROLLNAME": ""})
    fs.DATA["DD03L"] = dd
    fs.DATA["DD04T"] = [{"ROLLNAME": k, "DDLANGUAGE": "E", "AS4LOCAL": "A", "DDTEXT": v} for k, v in TEXT.items()]


def users_change_things():
    """What happens in SAP between two runs."""
    d = fs.DATA
    find = lambda t, **kv: [r for r in d[t] if all(r.get(k) == v for k, v in kv.items())]
    find("VBAK", VBELN="0000010003")[0]["AEDAT"] = TODAY                         # header edited
    d["VBFA"].append({"MANDT": M, "RUUID": "RNEW7", "VBELV": "0000010007", "POSNV": "000010", "VBELN": "0090000099",
                      "POSNN": "000010", "VBTYP_N": "M", "ERDAT": TODAY, "ERZET": "080000"})   # invoiced today
    d["VBAP"] = [r for r in d["VBAP"] if not (r["VBELN"] == "0000010011" and r["POSNR"] == "000020")]  # item deleted
    d["CDHDR"].append({"MANDANT": M, "OBJECTCLAS": "VERKBELEG", "OBJECTID": "0000010011", "CHANGENR": "0000000001",
                       "UDATE": TODAY, "UTIME": "081500", "USERNAME": "SALES1"})
    v = "0000010021"                                                                # brand-new order
    d["VBAK"].append({"MANDT": M, "VBELN": v, "ERDAT": TODAY, "ERZET": "093000", "AEDAT": "", "AUDAT": TODAY,
                      "VDATU": TODAY, "BSTNK": "PO-NEW", "WAERK": "PGK", "VKGRP": "001", "KUNNR": "0000000005",
                      "BUKRS_VF": "1100"})
    d["VBAP"].append({"MANDT": M, "VBELN": v, "POSNR": "000010", "MATNR": "MAT0002", "ARKTX": "New item",
                      "KWMENG": "1.000", "KBMENG": "0.000", "NETWR": "9.99", "VRKME": "PC", "LGORT": "0001",
                      "WERKS": "1101", "ERDAT": TODAY, "ERZET": "093000", "AEDAT": ""})
    d["VBPA"].append({"MANDT": M, "VBELN": v, "POSNR": "000000", "PARVW": "ZM", "PERNR": "00000003"})
    find("VBAK", VBELN="0000020003")[0]["AEDAT"] = TODAY                          # other company code
    # billing
    d["VBRK"].append(dict(find("VBRK", VBELN="0090000001")[0], VBELN="0090000031", ERDAT=TODAY, FKDAT="20251201",
                          BELNR=""))                                                # back-dated new invoice
    d["VBRP"].append(dict(find("VBRP", VBELN="0090000001")[0], VBELN="0090000031"))
    d["VBRK"].append(dict(find("VBRK", VBELN="0090000005")[0], VBELN="0090000032", ERDAT=TODAY, FKART="S1",
                          SFAKN="0090000005", FKDAT=TODAY))                         # cancellation of 90000005
    find("VBRK", VBELN="0090000005")[0]["FKSTO"] = "X"
    find("VBRK", VBELN="0090000010")[0]["RFBSK"] = "D"
    d["BKPF"].append({"MANDT": M, "BUKRS": "1100", "BELNR": "1400000999", "GJAHR": "2026", "BUDAT": TODAY,
                      "CPUDT": TODAY, "CPUTM": "100000", "AWTYP": "VBRK", "AWKEY": "0090000010"})
