from __future__ import annotations

import uuid
from datetime import datetime, timezone


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def pick(record: dict, keys: tuple[str, ...]) -> dict:
    return {k: record[k] for k in keys if k in record}


# SAP logon language (PyRFC 'lang', e.g. EN) -> one-character DDIC language key (DDLANGUAGE)
_SAP_LANG = {"EN": "E", "DE": "D", "FR": "F", "ES": "S", "IT": "I", "PT": "P", "NL": "N", "ZH": "1", "JA": "J",
             "RU": "R", "AR": "A", "TR": "T", "PL": "L"}


def ddic_language(lang: str | None) -> str:
    if not lang:
        return "E"
    lang = lang.strip().upper()
    return lang if len(lang) == 1 else _SAP_LANG.get(lang, "E")
