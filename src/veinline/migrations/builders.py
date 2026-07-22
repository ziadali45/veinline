"""Shared column and statement builders for schema migrations.

Each repeated SQL fragment is written once here; the builders
reproduce the historical DDL byte for byte, including indentation,
so converting a version to builders must never change the schema
it produces. Conventions: _text, _int and _real are NOT NULL,
_optional_text is nullable, _flag is a 0/1 integer defaulting to 0,
_ref is a NOT NULL foreign key and _optional_ref a nullable one.
The plural builders take space-separated column names for a run of
same-shaped columns. One-off column shapes stay as raw SQL strings
at the call site instead of growing a builder for a single use,
and exact columns shared by several tables are the module-level
constants below the builders.
"""

from __future__ import annotations


def _pk(name: str) -> str:
    return f"{name} TEXT PRIMARY KEY"


def _text(name: str) -> str:
    return f"{name} TEXT NOT NULL"


def _texts(names: str) -> tuple[str, ...]:
    return tuple(_text(name) for name in names.split())


def _text_default(name: str, default: str) -> str:
    return f"{name} TEXT NOT NULL DEFAULT '{default}'"


def _blank_texts(names: str) -> tuple[str, ...]:
    return tuple(_text_default(name, "") for name in names.split())


def _optional_text(name: str) -> str:
    return f"{name} TEXT"


def _optional_texts(names: str) -> tuple[str, ...]:
    return tuple(_optional_text(name) for name in names.split())


def _int(name: str) -> str:
    return f"{name} INTEGER NOT NULL"


def _ints(names: str) -> tuple[str, ...]:
    return tuple(_int(name) for name in names.split())


def _flag(name: str) -> str:
    return f"{name} INTEGER NOT NULL DEFAULT 0"


def _flags(names: str) -> tuple[str, ...]:
    return tuple(_flag(name) for name in names.split())


def _real(name: str) -> str:
    return f"{name} REAL NOT NULL"


def _ref(name: str, table: str, column: str) -> str:
    return f"{name} TEXT NOT NULL REFERENCES {table} ({column})"


def _optional_ref(name: str, table: str, column: str) -> str:
    return f"{name} TEXT REFERENCES {table} ({column})"


def _composite_pk(*names: str) -> str:
    return f"PRIMARY KEY ({', '.join(names)})"


def _table(name: str, *columns: str | tuple[str, ...]) -> str:
    flat = [
        item for column in columns for item in ((column,) if isinstance(column, str) else column)
    ]
    body = ",\n            ".join(flat)
    return f"        CREATE TABLE {name} (\n            {body}\n        );\n"


def _index(name: str, table: str, columns: str) -> str:
    return f"        CREATE INDEX {name} ON {table} ({columns});\n"


def _wrapped_index(name: str, table: str, columns: str) -> str:
    return f"        CREATE INDEX {name}\n            ON {table} ({columns});\n"


def _migration(*statements: str) -> str:
    return "\n" + "".join(statements) + "        "


_NOTES = _text_default("notes", "")
_DETAIL = _text_default("detail", "")
_ACTOR = _text("actor")
_CELSIUS = _real("celsius")
_READING_ID = _pk("reading_id")
_HAEMOGLOBIN = "haemoglobin_g_l INTEGER"
_VOLUME_ML = "volume_ml INTEGER NOT NULL CHECK (volume_ml > 0)"
_DEFERRED_UNTIL = _optional_text("deferred_until")
_RESOLVED_AT = _optional_text("resolved_at")
_ACTIVE_STATUS = _text_default("status", "active")
_DONOR_REF = _ref("donor_id", "donors", "donor_id")
_DONATION_REF = _ref("donation_id", "donations", "donation_id")
_OPTIONAL_DONATION = _optional_ref("donation_id", "donations", "donation_id")
_UNIT_REF = _ref("unit_id", "component_units", "unit_id")
_HOSPITAL_REF = _ref("hospital_id", "hospitals", "hospital_id")
_ORDER_REF = _ref("order_id", "hospital_orders", "order_id")
_LINE_REF = _ref("line_id", "order_lines", "line_id")
_ALLOCATION_REF = _ref("allocation_id", "allocations", "allocation_id")
_ISSUE_REF = _ref("issue_id", "issues", "issue_id")
_SHIPMENT_REF = _ref("shipment_id", "shipments", "shipment_id")
_RECIPIENT_REF = _ref("recipient_ref", "recipients", "recipient_ref")
_PRICE_LIST_REF = _ref("price_list_id", "price_lists", "price_list_id")
_INVOICE_REF = _ref("invoice_id", "invoices", "invoice_id")
_CAMPAIGN_REF = _ref("campaign_id", "campaigns", "campaign_id")
_LOCATION_REF = _ref("location_id", "storage_locations", "location_id")
_ROSTER_REF = _ref("roster_id", "rosters", "roster_id")
_STAFF_REF = _ref("staff_id", "staff_members", "staff_id")
_COMPETENCY_REF = _ref("competency_id", "competency_definitions", "competency_id")
_SHIFT_FK = ("FOREIGN KEY (roster_id, shift_id)"
             " REFERENCES roster_shifts (roster_id, shift_id)")
