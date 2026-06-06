"""Append-only schema migrations.

Each version is applied once, in order, inside its own transaction.
Existing versions are never edited after release: a schema change is a
new version appended here, so a database created by any earlier build
upgrades by replaying only the versions it has not seen.

Conventions shared by every table: timestamps are ISO-8601 UTC text,
dates are ISO calendar dates, booleans are 0/1 integers, and short
lists (such as eligibility reason codes) are JSON text. Money, where a
later area needs it, is integer USD cents.
"""

from __future__ import annotations

# Shared column and statement builders. Each repeated SQL fragment is
# written once here; the builders reproduce the historical DDL byte for
# byte, including indentation, so converting a version to builders must
# never change the schema it produces. Conventions: _text, _int and
# _real are NOT NULL, _optional_text is nullable, _flag is a 0/1 integer
# defaulting to 0, _ref is a NOT NULL foreign key and _optional_ref a
# nullable one. The plural builders take space-separated column names
# for a run of same-shaped columns. One-off column shapes stay as raw
# SQL strings at the call site instead of growing a builder for a
# single use, and exact columns shared by several tables are the
# module-level constants below the builders.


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

MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        1,
        _migration(
            _table(
                "donors",
                _pk("donor_id"),
                _texts("full_name blood_group date_of_birth sex"),
                "weight_kg REAL",
                _text_default("contact", ""),
                _DEFERRED_UNTIL,
                _text_default("deferral_reason", ""),
                _flag("permanently_deferred"),
            ),
            _table(
                "audit_log",
                "audit_id INTEGER PRIMARY KEY AUTOINCREMENT",
                _texts("occurred_at actor action entity_type entity_id"),
                _DETAIL,
            ),
            _index("audit_entity_idx", "audit_log", "entity_type, entity_id"),
        ),
    ),
    (
        2,
        _migration(
            _table(
                "collection_sessions",
                _pk("session_id"),
                _texts("site_name session_date starts_at ends_at"),
                "capacity INTEGER NOT NULL CHECK (capacity > 0)",
                _text_default("status", "planned"),
                _blank_texts("lead_actor notes"),
            ),
            _table(
                "donor_assessments",
                _pk("assessment_id"),
                _DONOR_REF,
                _texts("assessed_on donation_kind"),
                _HAEMOGLOBIN,
                _int("eligible"),
                _text_default("reason_codes", "[]"),
                _optional_text("reassess_on"),
                _ACTOR,
            ),
            _wrapped_index("assessments_donor_idx", "donor_assessments", "donor_id, assessed_on"),
            _table(
                "donor_deferrals",
                _pk("deferral_id"),
                _DONOR_REF,
                _text("kind"),
                _DEFERRED_UNTIL,
                _text("reason"),
                _texts("recorded_on actor"),
                _optional_text("lifted_on"),
                _text_default("lifted_by", ""),
            ),
            _index("deferrals_donor_idx", "donor_deferrals", "donor_id, recorded_on"),
            _table(
                "donations",
                _pk("donation_id"),
                _DONOR_REF,
                _optional_ref("session_id", "collection_sessions", "session_id"),
                _text("donation_type"),
                _text_default("status", "collected"),
                _texts("blood_group collected_at"),
                _VOLUME_ML,
                _HAEMOGLOBIN,
                _text_default("eligibility_reason_codes", "[]"),
                _blank_texts("label_check notes"),
            ),
            _index("donations_donor_idx", "donations", "donor_id, collected_at"),
            _index("donations_status_idx", "donations", "status, collected_at"),
            _table(
                "donor_reactions",
                _pk("reaction_id"),
                _DONOR_REF,
                _OPTIONAL_DONATION,
                _texts("reaction_type severity occurred_at"),
                _blank_texts("symptoms treatment"),
                _RESOLVED_AT,
                _flag("follow_up_required"),
                _text_default("follow_up_notes", ""),
            ),
            _index("reactions_donor_idx", "donor_reactions", "donor_id, occurred_at"),
        ),
    ),
    (
        3,
        _migration(
            _table(
                "component_units",
                _pk("unit_id"),
                _OPTIONAL_DONATION,
                _optional_ref("parent_unit_id", "component_units", "unit_id"),
                _text("component_type"),
                _text("blood_group"),
                _text_default("status", "quarantined"),
                _VOLUME_ML,
                _texts("collected_at expires_at created_at"),
                _optional_ref("location_id", "storage_locations", "location_id"),
                _text_default("discard_reason", ""),
                _optional_texts("irradiated_at washed_at frozen_at thawed_at"),
                _NOTES,
            ),
            _wrapped_index(
                "component_units_stock_idx",
                "component_units",
                "status, component_type, blood_group, expires_at",
            ),
            _index("component_units_donation_idx", "component_units", "donation_id"),
            _index("component_units_location_idx", "component_units", "location_id"),
            _table(
                "component_parents",
                _ref("child_unit_id", "component_units", "unit_id"),
                _ref("parent_unit_id", "component_units", "unit_id"),
                _text("relation"),
                _composite_pk("child_unit_id", "parent_unit_id", "relation"),
            ),
            _wrapped_index("component_parents_parent_idx", "component_parents", "parent_unit_id"),
        ),
    ),
    (
        4,
        _migration(
            _table(
                "test_results",
                _pk("result_id"),
                _DONATION_REF,
                _texts("test_code stage result"),
                _optional_text("confirmed_group"),
                _DETAIL,
                _texts("performed_at performed_by"),
                _NOTES,
            ),
            _wrapped_index(
                "test_results_donation_idx", "test_results", "donation_id, test_code, stage"
            ),
            _table(
                "lookback_cases",
                _pk("case_id"),
                _DONOR_REF,
                _ref("trigger_donation_id", "donations", "donation_id"),
                _ref("prior_donation_id", "donations", "donation_id"),
                _text("test_code"),
                _text_default("status", "open"),
                _text("created_at"),
                _RESOLVED_AT,
                _text_default("resolution_notes", ""),
            ),
            _index("lookback_donor_idx", "lookback_cases", "donor_id, status"),
            _table(
                "donor_antibodies",
                _DONOR_REF,
                _texts("specificity identified_on"),
                _NOTES,
                _composite_pk("donor_id", "specificity"),
            ),
        ),
    ),
    (
        5,
        _migration(
            _table(
                "storage_locations",
                _pk("location_id"),
                _texts("name kind"),
                _real("temp_min_celsius"),
                _real("temp_max_celsius"),
                "capacity_units INTEGER NOT NULL CHECK (capacity_units > 0)",
                _ACTIVE_STATUS,
                _NOTES,
            ),
            _table(
                "component_movements",
                _pk("movement_id"),
                _UNIT_REF,
                _optional_ref("from_location_id", "storage_locations", "location_id"),
                _optional_ref("to_location_id", "storage_locations", "location_id"),
                _text("moved_at"),
                _ACTOR,
                _text_default("reason", ""),
            ),
            _index("movements_unit_idx", "component_movements", "unit_id, moved_at"),
            _table(
                "temperature_readings",
                _READING_ID,
                _ref("location_id", "storage_locations", "location_id"),
                _text("recorded_at"),
                _CELSIUS,
                _ACTOR,
                _NOTES,
            ),
            _wrapped_index(
                "temperature_location_idx", "temperature_readings", "location_id, recorded_at"
            ),
            _table(
                "stock_targets",
                _texts("component_type blood_group"),
                "target_units INTEGER NOT NULL CHECK (target_units >= 0)",
                _composite_pk("component_type", "blood_group"),
            ),
        ),
    ),
    (
        6,
        _migration(
            _table(
                "hospitals",
                _pk("hospital_id"),
                _text("name"),
                _ACTIVE_STATUS,
                _blank_texts("contact notes"),
            ),
            _table(
                "hospital_orders",
                _pk("order_id"),
                _HOSPITAL_REF,
                _text_default("status", "placed"),
                _texts("urgency placed_at required_by placed_by"),
                _NOTES,
            ),
            _index("orders_hospital_idx", "hospital_orders", "hospital_id, placed_at"),
            _index("orders_status_idx", "hospital_orders", "status, required_by"),
            _table(
                "order_lines",
                _pk("line_id"),
                _ORDER_REF,
                _texts("component_type patient_group patient_ref"),
                "quantity INTEGER NOT NULL CHECK (quantity > 0)",
                _text("required_by"),
                _flags("antibody_screen_negative patient_group_confirmed"),
                _text_default("required_antigens", "[]"),
                _flags("irradiated_required washed_required"),
                _NOTES,
            ),
            _index("order_lines_order_idx", "order_lines", "order_id, line_id"),
            _index("order_lines_patient_idx", "order_lines", "patient_ref, required_by"),
        ),
    ),
    (
        7,
        _migration(
            _table(
                "allocations",
                _pk("allocation_id"),
                _LINE_REF,
                _ORDER_REF,
                _UNIT_REF,
                _text_default("status", "reserved"),
                _int("exact_group"),
                _texts("allocated_at reservation_expires_at allocated_by"),
                _optional_text("released_at"),
                _blank_texts("release_reason notes"),
            ),
            _index("allocations_line_idx", "allocations", "line_id, status"),
            _index("allocations_unit_idx", "allocations", "unit_id, status"),
            _wrapped_index(
                "allocations_expiry_idx", "allocations", "status, reservation_expires_at"
            ),
            _table(
                "unit_antigen_results",
                _UNIT_REF,
                _text("antigen"),
                _int("negative"),
                _texts("tested_at tested_by"),
                _composite_pk("unit_id", "antigen"),
            ),
            _table(
                "crossmatches",
                _pk("crossmatch_id"),
                _ALLOCATION_REF,
                _UNIT_REF,
                _texts("patient_ref method result performed_at expires_at performed_by"),
                _NOTES,
            ),
            _wrapped_index(
                "crossmatches_allocation_idx", "crossmatches", "allocation_id, performed_at"
            ),
        ),
    ),
    (
        8,
        _migration(
            _table(
                "issues",
                _pk("issue_id"),
                _ORDER_REF,
                _HOSPITAL_REF,
                _texts("issued_at issued_by"),
                _NOTES,
            ),
            _index("issues_order_idx", "issues", "order_id, issued_at"),
            _table(
                "issue_units",
                _ISSUE_REF,
                "allocation_id TEXT NOT NULL UNIQUE REFERENCES allocations (allocation_id)",
                _UNIT_REF,
                _LINE_REF,
                _composite_pk("issue_id", "allocation_id"),
            ),
            _table(
                "shipments",
                _pk("shipment_id"),
                _ISSUE_REF,
                _HOSPITAL_REF,
                _ref("box_location_id", "storage_locations", "location_id"),
                _text_default("status", "packed"),
                _text("packed_at"),
                _optional_texts("dispatched_at delivered_at"),
                _blank_texts("received_by notes"),
            ),
            _index("shipments_issue_idx", "shipments", "issue_id, status"),
            _table(
                "shipment_units",
                _SHIPMENT_REF,
                _UNIT_REF,
                _composite_pk("shipment_id", "unit_id"),
            ),
            _table(
                "custody_events",
                _pk("event_id"),
                _SHIPMENT_REF,
                _texts("kind occurred_at actor"),
                _blank_texts("handed_to notes"),
            ),
            _index("custody_shipment_idx", "custody_events", "shipment_id, occurred_at"),
            _table(
                "shipment_temperatures",
                _READING_ID,
                _SHIPMENT_REF,
                _text("observed_at"),
                _CELSIUS,
                _ACTOR,
            ),
            _wrapped_index(
                "shipment_temperatures_idx", "shipment_temperatures", "shipment_id, observed_at"
            ),
            _table(
                "unit_returns",
                _pk("return_id"),
                _UNIT_REF,
                _ALLOCATION_REF,
                _HOSPITAL_REF,
                _texts("issued_at returned_at"),
                _int("seal_intact"),
                "minimum_celsius REAL",
                "maximum_celsius REAL",
                _texts("outcome reason_code detail"),
                _text_default("status", "pending_release"),
                _text("received_by"),
                _NOTES,
            ),
            _index("unit_returns_unit_idx", "unit_returns", "unit_id, returned_at"),
        ),
    ),
    (
        9,
        _migration(
            _table(
                "recipients",
                _pk("recipient_ref"),
                _text("blood_group"),
                _texts("registered_at registered_by"),
                _flag("antibody_history"),
                _text_default("known_antibodies", "[]"),
                _NOTES,
            ),
            _table(
                "transfusions",
                _pk("transfusion_id"),
                "unit_id TEXT NOT NULL UNIQUE REFERENCES component_units (unit_id)",
                _RECIPIENT_REF,
                _HOSPITAL_REF,
                _ORDER_REF,
                _ISSUE_REF,
                _ALLOCATION_REF,
                _text("transfused_at"),
                _text("outcome"),
                _VOLUME_ML,
                _text("recorded_by"),
                _NOTES,
            ),
            _index("transfusions_recipient_idx", "transfusions",
                   "recipient_ref, transfused_at"),
            _index("transfusions_hospital_idx", "transfusions", "hospital_id, transfused_at"),
        ),
    ),
    (
        10,
        _migration(
            _table(
                "donor_phenotypes",
                "donor_id TEXT PRIMARY KEY REFERENCES donors (donor_id)",
                _texts("tested_at method"),
                _flag("bombay"),
                _NOTES,
            ),
            _table(
                "donor_phenotype_results",
                _ref("donor_id", "donor_phenotypes", "donor_id"),
                _text("antigen"),
                _int("negative"),
                _composite_pk("donor_id", "antigen"),
            ),
            _index("phenotype_results_antigen_idx", "donor_phenotype_results",
                   "antigen, negative"),
        ),
    ),
    (
        11,
        _migration(
            _table(
                "adverse_events",
                _pk("event_id"),
                _UNIT_REF,
                _HOSPITAL_REF,
                _texts("reported_at onset_timing reaction_type severity imputability outcome"),
                _text_default("status", "reported"),
                _text("description"),
                _text_default("findings", ""),
                _optional_text("concluded_at"),
            ),
            _index("adverse_events_unit_idx", "adverse_events", "unit_id, reported_at"),
            _wrapped_index(
                "adverse_events_status_idx", "adverse_events", "status, reported_at"
            ),
            _table(
                "recalls",
                _pk("recall_id"),
                _ref("event_id", "adverse_events", "event_id"),
                _texts("initiated_at initiated_by reason"),
            ),
            _index("recalls_event_idx", "recalls", "event_id"),
            _table(
                "recall_units",
                _ref("recall_id", "recalls", "recall_id"),
                _UNIT_REF,
                _text("previous_status"),
                _text("quarantined_at"),
                _optional_ref("allocation_id", "allocations", "allocation_id"),
                _optional_ref("order_id", "hospital_orders", "order_id"),
                _optional_ref("hospital_id", "hospitals", "hospital_id"),
                _composite_pk("recall_id", "unit_id"),
            ),
            _index("recall_units_unit_idx", "recall_units", "unit_id"),
        ),
    ),
    (
        12,
        _migration(
            _table(
                "apheresis_machines",
                _pk("machine_id"),
                _text("site"),
                _text_default("procedures", "[]"),
                _text_default("status", "active"),
                _NOTES,
            ),
            _index("apheresis_machines_site_idx", "apheresis_machines", "site, status"),
            _table(
                "apheresis_appointments",
                _pk("appointment_id"),
                _DONOR_REF,
                _ref("machine_id", "apheresis_machines", "machine_id"),
                _texts("procedure starts_at"),
                "duration_minutes INTEGER NOT NULL CHECK (duration_minutes > 0)",
                _text_default("status", "booked"),
                _NOTES,
            ),
            _wrapped_index("apheresis_appointments_machine_idx", "apheresis_appointments",
                           "machine_id, starts_at"),
            _wrapped_index("apheresis_appointments_donor_idx", "apheresis_appointments",
                           "donor_id, starts_at"),
        ),
    ),
    (
        13,
        _migration(
            _table(
                "nonconformances",
                _pk("nonconformance_id"),
                _texts("area severity description reported_at reported_by"),
                _text_default("status", "open"),
                _blank_texts("root_cause"),
                _optional_texts("linked_entity_type linked_entity_id closed_at"),
            ),
            _index("nonconformances_status_idx", "nonconformances", "status, reported_at"),
            _index("nonconformances_area_idx", "nonconformances", "area, severity"),
            _table(
                "capa_actions",
                _pk("capa_id"),
                _ref("nonconformance_id", "nonconformances", "nonconformance_id"),
                _texts("kind description owner due_date"),
                _text_default("status", "planned"),
                _blank_texts("effectiveness_check"),
                _optional_texts("completed_at verified_at"),
                _blank_texts("verified_by"),
            ),
            _index("capa_nonconformance_idx", "capa_actions", "nonconformance_id, status"),
            _index("capa_due_idx", "capa_actions", "status, due_date"),
            _table(
                "quality_documents",
                _pk("document_id"),
                _texts("title version review_due_date"),
                _text_default("status", "effective"),
                _optional_text("effective_date"),
                _optional_ref("supersedes_id", "quality_documents", "document_id"),
            ),
            _index("quality_documents_review_idx", "quality_documents",
                   "status, review_due_date"),
        ),
    ),
    (
        14,
        _migration(
            _table(
                "operators",
                _pk("actor"),
                "role TEXT NOT NULL CHECK (role IN ('viewer', 'operator', 'admin'))",
                "active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))",
            ),
            _index("operators_role_idx", "operators", "role, active"),
        ),
    ),
    (
        15,
        _migration(
            _table(
                "price_lists",
                _pk("price_list_id"),
                _text("effective_from"),
                _ints("irradiated_surcharge_minor washed_surcharge_minor"
                      " emergency_delivery_fee_minor"),
            ),
            _index("price_lists_effective_idx", "price_lists", "effective_from"),
            _table(
                "price_list_items",
                _PRICE_LIST_REF,
                _text("component_type"),
                "unit_price_minor INTEGER NOT NULL CHECK (unit_price_minor >= 0)",
                _composite_pk("price_list_id", "component_type"),
            ),
            _table(
                "contracts",
                _pk("contract_id"),
                _HOSPITAL_REF,
                _PRICE_LIST_REF,
                _ints("discount_percent tax_percent payment_terms_days"),
                _text("starts_on"),
                _optional_text("ends_on"),
                _text_default("status", "draft"),
                _NOTES,
            ),
            _index("contracts_hospital_idx", "contracts", "hospital_id, status"),
            _table(
                "invoices",
                _pk("invoice_id"),
                _HOSPITAL_REF,
                _ref("contract_id", "contracts", "contract_id"),
                _texts("period_start period_end"),
                _ints("discount_percent tax_percent payment_terms_days subtotal_minor"
                      " discount_minor tax_minor total_minor"),
                _text_default("status", "draft"),
                _optional_texts("issued_on due_date paid_on"),
                _NOTES,
            ),
            _index("invoices_hospital_idx", "invoices", "hospital_id, status"),
            _index("invoices_due_idx", "invoices", "status, due_date"),
            _table(
                "invoice_lines",
                _pk("line_id"),
                _INVOICE_REF,
                _text("kind"),
                _text("description"),
                _ints("quantity unit_price_minor amount_minor"),
                _optional_text("component_type"),
                _optional_ref("issue_id", "issues", "issue_id"),
                _optional_ref("unit_id", "component_units", "unit_id"),
            ),
            _index("invoice_lines_invoice_idx", "invoice_lines", "invoice_id"),
            _index("invoice_lines_unit_idx", "invoice_lines", "unit_id, kind"),
            _index("invoice_lines_issue_idx", "invoice_lines", "issue_id, kind"),
        ),
    ),
    (
        16,
        _migration(
            _table(
                "campaigns",
                _pk("campaign_id"),
                _texts("name component_type"),
                _optional_text("blood_group"),
                _text_default("required_antigens", "[]"),
                _texts("starts_on ends_on"),
                "goal_units INTEGER NOT NULL CHECK (goal_units > 0)",
                _text_default("status", "draft"),
                _NOTES,
            ),
            _index("campaigns_status_idx", "campaigns", "status, starts_on"),
            _wrapped_index("campaigns_target_idx", "campaigns",
                           "component_type, blood_group, status"),
            _table(
                "invitations",
                _CAMPAIGN_REF,
                _DONOR_REF,
                _text("channel"),
                _text_default("status", "invited"),
                _text("invited_at"),
                _optional_text("responded_at"),
                _NOTES,
                _composite_pk("campaign_id", "donor_id"),
            ),
            _index("invitations_donor_idx", "invitations", "donor_id, status"),
            _index("invitations_status_idx", "invitations", "campaign_id, status"),
            _table(
                "contact_preferences",
                "donor_id TEXT PRIMARY KEY REFERENCES donors (donor_id)",
                _flag("opted_out"),
                _optional_text("preferred_channel"),
                _text("updated_at"),
                _NOTES,
            ),
            _index("contact_preferences_opted_out_idx", "contact_preferences", "opted_out"),
        ),
    ),
    (
        17,
        _migration(
            _table(
                "vehicles",
                _pk("vehicle_id"),
                "capacity_boxes INTEGER NOT NULL CHECK (capacity_boxes > 0)",
                "capacity_seats INTEGER NOT NULL CHECK (capacity_seats >= 2)",
                _real("temp_min_celsius"),
                _real("temp_max_celsius"),
                _text_default("status", "available"),
                _NOTES,
            ),
            _index("vehicles_status_idx", "vehicles", "status"),
            _table(
                "session_plans",
                _pk("plan_id"),
                _ref("session_id", "collection_sessions", "session_id"),
                _ref("vehicle_id", "vehicles", "vehicle_id"),
                _texts("planned_departure_at planned_return_at"),
                "expected_units INTEGER NOT NULL CHECK (expected_units > 0)",
                _text_default("status", "planned"),
                _optional_texts("departed_at returned_at"),
                _NOTES,
            ),
            _index("session_plans_vehicle_idx", "session_plans",
                   "vehicle_id, planned_departure_at"),
            _index("session_plans_session_idx", "session_plans", "session_id, status"),
            _table(
                "plan_crew",
                _ref("plan_id", "session_plans", "plan_id"),
                _texts("actor role"),
                _composite_pk("plan_id", "actor"),
            ),
            _index("plan_crew_actor_idx", "plan_crew", "actor"),
            _table(
                "plan_checklist",
                _ref("plan_id", "session_plans", "plan_id"),
                _text("item"),
                _text_default("checked_by", ""),
                _optional_text("checked_at"),
                _composite_pk("plan_id", "item"),
            ),
            _table(
                "plan_route_stops",
                _ref("plan_id", "session_plans", "plan_id"),
                "sequence INTEGER NOT NULL CHECK (sequence > 0)",
                _texts("name arrives_at"),
                _composite_pk("plan_id", "sequence"),
            ),
        ),
    ),
    (
        18,
        _migration(
            _table(
                "reagent_lots",
                _pk("lot_id"),
                _texts("item_type lot_number expiry_date"),
                "quantity INTEGER NOT NULL CHECK (quantity >= 0)",
                _texts("storage_band received_at"),
                _text_default("status", "in_stock"),
                "UNIQUE (item_type, lot_number)",
            ),
            _wrapped_index("reagent_lots_fefo_idx", "reagent_lots",
                           "item_type, status, expiry_date, lot_id"),
            _table(
                "consumable_par_levels",
                _pk("item_type"),
                "par_level INTEGER NOT NULL CHECK (par_level >= 0)",
            ),
            _table(
                "consumable_movements",
                _pk("movement_id"),
                _ref("lot_id", "reagent_lots", "lot_id"),
                _text("kind"),
                "quantity_delta INTEGER NOT NULL CHECK (quantity_delta != 0)",
                _text_default("reason", ""),
                _optional_ref("session_id", "collection_sessions", "session_id"),
                _texts("occurred_at actor"),
            ),
            _index("consumable_movements_lot_idx", "consumable_movements",
                   "lot_id, occurred_at"),
            _index("consumable_movements_session_idx", "consumable_movements", "session_id"),
            _table(
                "equipment",
                _pk("equipment_id"),
                _text("kind"),
                "serial_number TEXT NOT NULL UNIQUE",
                _text("location"),
                _optional_text("calibration_due"),
                _text("maintenance_due"),
                _text_default("status", "in_service"),
            ),
            _index("equipment_status_idx", "equipment", "status, maintenance_due"),
            _table(
                "equipment_checks",
                _pk("check_id"),
                _ref("equipment_id", "equipment", "equipment_id"),
                _texts("kind performed_at outcome next_due performed_by"),
                _NOTES,
            ),
            _index("equipment_checks_asset_idx", "equipment_checks",
                   "equipment_id, performed_at"),
        ),
    ),
    (
        19,
        _migration(
            # QC targets and readings are exact decimals stored as
            # canonical decimal text (see veinline.lab_qc); REAL
            # would round a boundary z-score before it is scored.
            _table(
                "qc_lots",
                _pk("lot_id"),
                _texts("test_code level lot_number target_mean target_sd unit expiry_date"),
                _NOTES,
                "UNIQUE (test_code, level, lot_number)",
            ),
            _index("qc_lots_test_idx", "qc_lots", "test_code, level, expiry_date"),
            _table(
                "qc_runs",
                _pk("run_id"),
                _ref("lot_id", "qc_lots", "lot_id"),
                _text("value"),
                _texts("performed_at performed_by"),
                _NOTES,
            ),
            _index("qc_runs_lot_idx", "qc_runs", "lot_id, performed_at"),
        ),
    ),
    (
        20,
        _migration(
            _table(
                "donor_screenings",
                _pk("screening_id"),
                _DONOR_REF,
                _texts("screened_on catalogue_version answers_json"),
                _flags("eligible permanent"),
                _optional_texts("earliest_eligible_on reassess_on"),
                _optional_ref("deferral_id", "donor_deferrals", "deferral_id"),
                _ACTOR,
                _NOTES,
            ),
            _index("donor_screenings_donor_idx", "donor_screenings",
                   "donor_id, screened_on, screening_id"),
            _table(
                "screening_findings",
                _ref("screening_id", "donor_screenings", "screening_id"),
                _texts("rule_code kind"),
                _optional_texts("anchor_on eligible_on"),
                _text("detail"),
                _composite_pk("screening_id", "rule_code"),
            ),
            _index("screening_findings_rule_idx", "screening_findings", "rule_code"),
        ),
    ),
    (
        21,
        _migration(
            _table(
                "transfer_requests",
                _pk("transfer_id"),
                _ref("from_location_id", "storage_locations", "location_id"),
                _ref("to_location_id", "storage_locations", "location_id"),
                _texts("component_type blood_group"),
                "quantity INTEGER NOT NULL CHECK (quantity > 0)",
                _text("urgency"),
                _text_default("status", "requested"),
                _texts("requested_at requested_by"),
                _NOTES,
                _optional_texts("approved_at picked_at dispatched_at received_at cancelled_at"),
                _optional_ref("box_location_id", "storage_locations", "location_id"),
                _text_default("cancel_reason", ""),
            ),
            _index("transfer_requests_status_idx", "transfer_requests", "status, requested_at"),
            _index("transfer_requests_from_idx", "transfer_requests",
                   "from_location_id, status"),
            _index("transfer_requests_to_idx", "transfer_requests", "to_location_id, status"),
            _table(
                "transfer_units",
                _ref("transfer_id", "transfer_requests", "transfer_id"),
                _UNIT_REF,
                _text("outcome"),
                _text("picked_at"),
                _optional_text("received_at"),
                _NOTES,
                _composite_pk("transfer_id", "unit_id"),
            ),
            _index("transfer_units_unit_idx", "transfer_units", "unit_id, outcome"),
            _table(
                "site_stock_targets",
                _LOCATION_REF,
                _texts("component_type blood_group"),
                "target_units INTEGER NOT NULL CHECK (target_units >= 0)",
                _composite_pk("location_id", "component_type", "blood_group"),
            ),
            _index("site_stock_targets_cell_idx", "site_stock_targets",
                   "component_type, blood_group, location_id"),
        ),
    ),
    (
        22,
        _migration(
            _table(
                "competency_definitions",
                _pk("competency_id"),
                _texts("title area method"),
                "validity_months INTEGER NOT NULL CHECK (validity_months BETWEEN 1 AND 60)",
                "UNIQUE (area, title)",
            ),
            _index("competency_definitions_area_idx", "competency_definitions",
                   "area, competency_id"),
            _table(
                "staff_members",
                _pk("staff_id"),
                "operator_name TEXT NOT NULL UNIQUE",
                _text("full_name"),
                _text_default("job_title", ""),
                "active INTEGER NOT NULL DEFAULT 1",
            ),
            _table(
                "training_records",
                _pk("training_id"),
                _ref("staff_id", "staff_members", "staff_id"),
                _ref("competency_id", "competency_definitions", "competency_id"),
                _texts("trained_on trainer"),
                _NOTES,
            ),
            _index("training_records_staff_idx", "training_records",
                   "staff_id, competency_id, trained_on"),
            _table(
                "competency_assessments",
                _pk("assessment_id"),
                _ref("staff_id", "staff_members", "staff_id"),
                _ref("competency_id", "competency_definitions", "competency_id"),
                _texts("assessed_on assessor outcome evidence"),
                _NOTES,
            ),
            _index("competency_assessments_staff_idx", "competency_assessments",
                   "staff_id, competency_id, assessed_on"),
        ),
    ),
    (
        23,
        _migration(
            # Neonatal/paediatric patients are opaque references with a
            # weight in whole grams; aliquot sets are dedicated to one
            # infant from one parent unit, and each aliquot is a real
            # component unit so traceability follows the child bags.
            _table(
                "neonatal_patients",
                _pk("patient_ref"),
                _texts("blood_group date_of_birth"),
                "weight_grams INTEGER NOT NULL CHECK (weight_grams BETWEEN 300 AND 100000)",
                _texts("registered_at registered_by"),
                _NOTES,
            ),
            _table(
                "neonatal_unit_cmv",
                "unit_id TEXT PRIMARY KEY REFERENCES component_units (unit_id)",
                _flag("cmv_negative"),
                _texts("tested_at tested_by"),
            ),
            _table(
                "neonatal_aliquot_sets",
                _pk("set_id"),
                _ref("patient_ref", "neonatal_patients", "patient_ref"),
                _ref("parent_unit_id", "component_units", "unit_id"),
                _optional_ref("donor_id", "donors", "donor_id"),
                _texts("component_type blood_group"),
                "dose_ml INTEGER NOT NULL CHECK (dose_ml > 0)",
                "aliquot_count INTEGER NOT NULL CHECK (aliquot_count > 0)",
                _flags("dedicated closed_system irradiated cmv_negative"),
                "max_age_days INTEGER",
                _text_default("required_antigens", "[]"),
                "remainder_ml INTEGER NOT NULL CHECK (remainder_ml >= 0)",
                _text_default("status", "reserved"),
                _texts("expires_at reserved_at reserved_by"),
                _NOTES,
            ),
            _index("neonatal_sets_patient_idx", "neonatal_aliquot_sets",
                   "patient_ref, reserved_at"),
            _index("neonatal_sets_parent_idx", "neonatal_aliquot_sets", "parent_unit_id"),
            _table(
                "neonatal_aliquots",
                _pk("aliquot_id"),
                _ref("set_id", "neonatal_aliquot_sets", "set_id"),
                _ref("patient_ref", "neonatal_patients", "patient_ref"),
                "unit_id TEXT NOT NULL UNIQUE REFERENCES component_units (unit_id)",
                _optional_ref("donor_id", "donors", "donor_id"),
                "sequence INTEGER NOT NULL CHECK (sequence > 0)",
                _VOLUME_ML,
                _text_default("status", "reserved"),
                _text("expires_at"),
                _optional_text("issued_at"),
                _text_default("issued_by", ""),
                _optional_ref("issue_id", "issues", "issue_id"),
                _optional_text("transfused_at"),
                _optional_ref("transfusion_id", "transfusions", "transfusion_id"),
                "transfused_volume_ml INTEGER",
                _NOTES,
            ),
            _index("neonatal_aliquots_patient_idx", "neonatal_aliquots",
                   "patient_ref, status"),
            _index("neonatal_aliquots_set_idx", "neonatal_aliquots", "set_id, sequence"),
            _index("neonatal_aliquots_donor_idx", "neonatal_aliquots", "donor_id, status"),
        ),
    ),
    (
        24,
        _migration(
            # One molecular panel per donor, replaced whole on re-test
            # like donor_phenotypes; allele calls are its child rows.
            _table(
                "donor_genotypes",
                "donor_id TEXT PRIMARY KEY REFERENCES donors (donor_id)",
                _texts("tested_at assay"),
                _NOTES,
            ),
            _table(
                "donor_genotype_calls",
                _ref("donor_id", "donor_genotypes", "donor_id"),
                _texts("gene allele_one allele_two"),
                _composite_pk("donor_id", "gene"),
            ),
            _index("genotype_calls_gene_idx", "donor_genotype_calls",
                   "gene, allele_one, allele_two"),
        ),
    ),
    (
        25,
        _migration(
            # Clinical audit cycles: topics carry their criteria as
            # JSON text; cases keep an opaque ref plus the source
            # record sampled, findings judge one criterion each.
            _table(
                "audit_topics",
                _pk("topic_id"),
                _texts("kind title standard"),
                "target_percent INTEGER NOT NULL CHECK (target_percent BETWEEN 1 AND 100)",
                _text_default("criteria", "[]"),
            ),
            _index("audit_topics_kind_idx", "audit_topics", "kind, topic_id"),
            _table(
                "audit_cycles",
                _pk("cycle_id"),
                _ref("topic_id", "audit_topics", "topic_id"),
                _texts("period_start period_end sample_criteria sample_source"),
                "target_sample_size INTEGER NOT NULL CHECK (target_sample_size > 0)",
                _text("lead_auditor"),
                _optional_ref("hospital_id", "hospitals", "hospital_id"),
                _optional_ref("previous_cycle_id", "audit_cycles", "cycle_id"),
                _text_default("status", "planned"),
                _text_default("conclusion", ""),
                _optional_text("closed_at"),
            ),
            _index("audit_cycles_topic_idx", "audit_cycles", "topic_id, period_start"),
            _index("audit_cycles_status_idx", "audit_cycles", "status, period_end"),
            _table(
                "audit_cases",
                _pk("case_id"),
                _ref("cycle_id", "audit_cycles", "cycle_id"),
                _texts("case_ref assessed_by assessed_at"),
                _optional_text("source_record_id"),
                _NOTES,
                "UNIQUE (cycle_id, case_ref)",
            ),
            _index("audit_cases_cycle_idx", "audit_cases", "cycle_id, assessed_at"),
            _table(
                "audit_findings",
                _ref("case_id", "audit_cases", "case_id"),
                _texts("criterion outcome"),
                _text_default("evidence", ""),
                _composite_pk("case_id", "criterion"),
            ),
            _index("audit_findings_criterion_idx", "audit_findings", "criterion, outcome"),
            _table(
                "audit_action_plans",
                _pk("action_id"),
                _ref("cycle_id", "audit_cycles", "cycle_id"),
                _texts("description owner due_date"),
                _optional_text("criterion"),
                _optional_ref("capa_id", "capa_actions", "capa_id"),
                _optional_ref("nonconformance_id", "nonconformances", "nonconformance_id"),
                _text_default("status", "planned"),
            ),
            _index("audit_actions_cycle_idx", "audit_action_plans", "cycle_id, due_date"),
        ),
    ),
    (
        26,
        _migration(
            # Banked cord blood units: one row per unit, HLA alleles as
            # flat columns matching the domain record. Tank/position
            # are nullable (present exactly when cryopreserved) so the
            # unique pair never collides on unbanked units.
            _table(
                "cord_blood_units",
                _pk("unit_id"),
                _texts("collected_at collection_site"),
                "volume_ml INTEGER NOT NULL CHECK (volume_ml BETWEEN 10 AND 300)",
                "total_nucleated_cells INTEGER NOT NULL"
                " CHECK (total_nucleated_cells BETWEEN 10000000 AND 5000000000)",
                "cd34_cells INTEGER NOT NULL CHECK (cd34_cells BETWEEN 0 AND 50000000)",
                _texts("hla_a_one hla_a_two hla_b_one hla_b_two hla_dr_one hla_dr_two"),
                _text("blood_group"),
                _text_default("processing_status", "cryopreserved"),
                _text_default("status", "available"),
                _optional_texts("cryo_tank cryo_position reserved_for reserved_at"
                                " discard_reason"),
                _NOTES,
                "UNIQUE (cryo_tank, cryo_position)",
            ),
            _index("cord_units_search_idx", "cord_blood_units",
                   "status, processing_status, blood_group"),
            _index("cord_units_tank_idx", "cord_blood_units", "cryo_tank, cryo_position"),
        ),
    ),
    (
        27,
        _migration(
            # Therapeutic apheresis patients are opaque references;
            # weight is whole grams and haematocrit / prescription
            # multiples are exact fraction text, never REAL.
            _table(
                "therapeutic_patients",
                _pk("patient_ref"),
                _text("diagnosis"),
                "weight_grams INTEGER NOT NULL CHECK (weight_grams BETWEEN 5000 AND 300000)",
                _texts("haematocrit registered_at registered_by"),
                _NOTES,
            ),
            _index("therapeutic_patients_diagnosis_idx", "therapeutic_patients",
                   "diagnosis, patient_ref"),
            _table(
                "therapeutic_courses",
                _pk("course_id"),
                _ref("patient_ref", "therapeutic_patients", "patient_ref"),
                _text("procedure"),
                "planned_sessions INTEGER NOT NULL CHECK (planned_sessions BETWEEN 1 AND 30)",
                "interval_days INTEGER NOT NULL CHECK (interval_days BETWEEN 1 AND 90)",
                _texts("starts_on replacement_kind plasma_volumes fraction_remaining"),
                _optional_text("blood_volumes"),
                _text_default("status", "active"),
                _optional_text("created_at"),
                _text("created_by"),
                _NOTES,
            ),
            _index("therapeutic_courses_patient_idx", "therapeutic_courses",
                   "patient_ref, status, starts_on"),
            _table(
                "therapeutic_sessions",
                _pk("session_id"),
                _ref("course_id", "therapeutic_courses", "course_id"),
                _ref("patient_ref", "therapeutic_patients", "patient_ref"),
                _ref("machine_id", "apheresis_machines", "machine_id"),
                "sequence INTEGER NOT NULL CHECK (sequence > 0)",
                _text("performed_at"),
                "processed_ml INTEGER NOT NULL CHECK (processed_ml > 0)",
                _text("replacement_kind"),
                "replacement_units INTEGER NOT NULL CHECK (replacement_units >= 0)",
                _texts("outcome recorded_by"),
                _NOTES,
                "UNIQUE (course_id, sequence)",
            ),
            _index("therapeutic_sessions_course_idx", "therapeutic_sessions",
                   "course_id, sequence"),
            _index("therapeutic_sessions_machine_idx", "therapeutic_sessions",
                   "machine_id, performed_at"),
            _table(
                "therapeutic_adverse_events",
                _pk("event_id"),
                _ref("session_id", "therapeutic_sessions", "session_id"),
                _texts("kind severity occurred_at action_taken recorded_by"),
                _NOTES,
            ),
            _index("therapeutic_adverse_session_idx", "therapeutic_adverse_events",
                   "session_id, occurred_at"),
        ),
    ),
    (
        28,
        _migration(
            # Donor iron management: ferritin is exact fraction text
            # of ng/mL, never REAL; advice dose is elemental iron mg.
            _table(
                "ferritin_results",
                _pk("result_id"),
                _DONOR_REF,
                _texts("ferritin_ng_ml assayed_on assay recorded_by"),
                _NOTES,
            ),
            _index("ferritin_results_donor_idx", "ferritin_results",
                   "donor_id, assayed_on, result_id"),
            _table(
                "iron_supplement_advice",
                _pk("advice_id"),
                _DONOR_REF,
                _texts("advised_on preparation"),
                "elemental_iron_mg INTEGER NOT NULL"
                " CHECK (elemental_iron_mg BETWEEN 0 AND 200)",
                "doses_per_week INTEGER NOT NULL CHECK (doses_per_week BETWEEN 0 AND 14)",
                "duration_days INTEGER NOT NULL CHECK (duration_days BETWEEN 0 AND 365)",
                _text("advised_by"),
                _optional_ref("based_on_result_id", "ferritin_results", "result_id"),
                _NOTES,
            ),
            _index("iron_advice_donor_idx", "iron_supplement_advice",
                   "donor_id, advised_on, advice_id"),
        ),
    ),
    (
        29,
        _migration(
            # Patient blood management: haemoglobin and ferritin are
            # exact fraction text (g/dL and ng/mL), never REAL; the
            # patient is an opaque hospital reference, as elsewhere.
            _table(
                "pbm_screenings",
                _pk("screening_id"),
                _texts("patient_ref sex procedure haemoglobin_g_dl screened_on recorded_by"),
                _optional_texts("ferritin_ng_ml surgery_on"),
                "weight_grams INTEGER CHECK (weight_grams BETWEEN 30000 AND 300000)",
                _NOTES,
            ),
            _index("pbm_screenings_patient_idx", "pbm_screenings",
                   "patient_ref, screened_on, screening_id"),
            _table(
                "pbm_plans",
                _pk("plan_id"),
                _ref("screening_id", "pbm_screenings", "screening_id"),
                _texts("planned_on iron_action iron_preparation"),
                "iron_dose_mg INTEGER NOT NULL CHECK (iron_dose_mg BETWEEN 0 AND 2000)",
                "iron_doses_per_week INTEGER NOT NULL"
                " CHECK (iron_doses_per_week BETWEEN 0 AND 14)",
                "iron_duration_days INTEGER NOT NULL"
                " CHECK (iron_duration_days BETWEEN 0 AND 180)",
                _text("txa_decision"),
                "txa_dose_mg INTEGER NOT NULL CHECK (txa_dose_mg BETWEEN 0 AND 2000)",
                _text("txa_contraindications"),
                _flag("salvage_planned"),
                _text("planned_by"),
                _NOTES,
            ),
            _index("pbm_plans_screening_idx", "pbm_plans",
                   "screening_id, planned_on, plan_id"),
            _table(
                "pbm_cell_salvage",
                _pk("salvage_id"),
                _ref("screening_id", "pbm_screenings", "screening_id"),
                "collected_ml INTEGER NOT NULL CHECK (collected_ml BETWEEN 0 AND 10000)",
                "processed_ml INTEGER NOT NULL CHECK (processed_ml BETWEEN 0 AND 10000)",
                "returned_ml INTEGER NOT NULL CHECK (returned_ml BETWEEN 0 AND 10000)",
                _texts("recorded_on recorded_by"),
                _NOTES,
            ),
            _index("pbm_salvage_screening_idx", "pbm_cell_salvage",
                   "screening_id, recorded_on, salvage_id"),
            _table(
                "pbm_transfusion_episodes",
                _pk("episode_id"),
                _ref("screening_id", "pbm_screenings", "screening_id"),
                _texts("transfused_on pre_transfusion_hb_g_dl"),
                "units_given INTEGER NOT NULL CHECK (units_given BETWEEN 1 AND 20)",
                _flag("reassessed_between_units"),
                _texts("exception recorded_by"),
                _optional_text("post_transfusion_hb_g_dl"),
                _NOTES,
            ),
            _index("pbm_episodes_screening_idx", "pbm_transfusion_episodes",
                   "screening_id, transfused_on, episode_id"),
        ),
    ),
    (
        30,
        _migration(
            # Massive transfusion protocol: shock index is exact
            # fraction text, never REAL; pack accounting counts are
            # per component with platelets in apheresis doses.
            _table(
                "mtp_activations",
                _pk("activation_id"),
                _texts("patient_ref mechanism"),
                "systolic_bp INTEGER NOT NULL CHECK (systolic_bp BETWEEN 30 AND 300)",
                "heart_rate INTEGER NOT NULL CHECK (heart_rate BETWEEN 20 AND 250)",
                _flag("fast_positive"),
                "abc_score INTEGER NOT NULL CHECK (abc_score BETWEEN 0 AND 4)",
                _text("shock_index"),
                _text_default("status", "active"),
                _texts("activated_at activated_by"),
                _text_default("override_reason", ""),
                _optional_text("deactivated_at"),
                *_blank_texts("deactivated_by deactivation_reason"),
                _NOTES,
            ),
            _index("mtp_activations_patient_idx", "mtp_activations",
                   "patient_ref, status, activated_at"),
            _table(
                "mtp_pack_issues",
                _pk("pack_id"),
                _ref("activation_id", "mtp_activations", "activation_id"),
                "pack_number INTEGER NOT NULL CHECK (pack_number BETWEEN 1 AND 20)",
                _texts("issued_at issued_by"),
                "rbc_issued INTEGER NOT NULL CHECK (rbc_issued BETWEEN 0 AND 30)",
                "plasma_issued INTEGER NOT NULL CHECK (plasma_issued BETWEEN 0 AND 30)",
                "platelet_doses_issued INTEGER NOT NULL"
                " CHECK (platelet_doses_issued BETWEEN 0 AND 30)",
                "rbc_transfused INTEGER NOT NULL CHECK (rbc_transfused BETWEEN 0 AND 30)",
                "plasma_transfused INTEGER NOT NULL"
                " CHECK (plasma_transfused BETWEEN 0 AND 30)",
                "platelet_doses_transfused INTEGER NOT NULL"
                " CHECK (platelet_doses_transfused BETWEEN 0 AND 30)",
                "rbc_returned INTEGER NOT NULL DEFAULT 0"
                " CHECK (rbc_returned BETWEEN 0 AND 30)",
                "plasma_returned INTEGER NOT NULL DEFAULT 0"
                " CHECK (plasma_returned BETWEEN 0 AND 30)",
                "platelet_doses_returned INTEGER NOT NULL DEFAULT 0"
                " CHECK (platelet_doses_returned BETWEEN 0 AND 30)",
                "rbc_wasted INTEGER NOT NULL DEFAULT 0 CHECK (rbc_wasted BETWEEN 0 AND 30)",
                "plasma_wasted INTEGER NOT NULL DEFAULT 0"
                " CHECK (plasma_wasted BETWEEN 0 AND 30)",
                "platelet_doses_wasted INTEGER NOT NULL DEFAULT 0"
                " CHECK (platelet_doses_wasted BETWEEN 0 AND 30)",
                _NOTES,
                "UNIQUE (activation_id, pack_number)",
            ),
            _index("mtp_packs_activation_idx", "mtp_pack_issues",
                   "activation_id, pack_number"),
        ),
    ),
    (
        31,
        _migration(
            # External quality assessment: assigned values, SDs and
            # participant results are exact decimal text, never REAL.
            # Assigned pair is both-null until evaluation reveals it.
            _table(
                "eqa_schemes",
                _pk("scheme_id"),
                _texts("name provider discipline"),
                "distributions_per_year INTEGER NOT NULL"
                " CHECK (distributions_per_year BETWEEN 1 AND 52)",
                _text("enrolled_on"),
                _NOTES,
            ),
            _index("eqa_schemes_discipline_idx", "eqa_schemes", "discipline, scheme_id"),
            _table(
                "eqa_distributions",
                _pk("distribution_id"),
                _ref("scheme_id", "eqa_schemes", "scheme_id"),
                _texts("reference issued_on closes_on"),
                _text_default("status", "planned"),
                _NOTES,
                "UNIQUE (scheme_id, reference)",
            ),
            _index("eqa_distributions_scheme_idx", "eqa_distributions",
                   "scheme_id, issued_on, distribution_id"),
            _index("eqa_distributions_status_idx", "eqa_distributions", "status, closes_on"),
            _table(
                "eqa_samples",
                _pk("sample_id"),
                _ref("distribution_id", "eqa_distributions", "distribution_id"),
                _texts("analyte unit"),
                _optional_texts("assigned_value assigned_sd"),
                _NOTES,
                "CHECK ((assigned_value IS NULL AND assigned_sd IS NULL)"
                " OR (assigned_value IS NOT NULL AND assigned_sd IS NOT NULL))",
            ),
            _index("eqa_samples_distribution_idx", "eqa_samples",
                   "distribution_id, analyte, sample_id"),
            _table(
                "eqa_results",
                _pk("result_id"),
                _ref("distribution_id", "eqa_distributions", "distribution_id"),
                _ref("sample_id", "eqa_samples", "sample_id"),
                _texts("participant_id value method reported_at reported_by"),
                _NOTES,
                "UNIQUE (sample_id, participant_id)",
            ),
            _index("eqa_results_participant_idx", "eqa_results",
                   "participant_id, reported_at, result_id"),
            _index("eqa_results_distribution_idx", "eqa_results",
                   "distribution_id, sample_id, participant_id"),
            _table(
                "eqa_corrective_links",
                _pk("link_id"),
                _ref("result_id", "eqa_results", "result_id"),
                _text("reason"),
                _optional_ref("nonconformance_id", "nonconformances", "nonconformance_id"),
                _optional_ref("capa_id", "capa_actions", "capa_id"),
                _NOTES,
                "CHECK (nonconformance_id IS NOT NULL OR capa_id IS NOT NULL)",
            ),
            _index("eqa_links_result_idx", "eqa_corrective_links", "result_id, link_id"),
        ),
    ),
    (
        32,
        _migration(
            # Donor notification and counselling: topics are JSON text,
            # partner references are opaque, and no status is stored
            # on the notification itself -- it is derived on read.
            _table(
                "donor_notifications",
                _pk("notification_id"),
                _DONOR_REF,
                _texts("trigger trigger_ref triggered_on due_on created_by"),
                _NOTES,
            ),
            _index("donor_notifications_donor_idx", "donor_notifications",
                   "donor_id, triggered_on, notification_id"),
            _index("donor_notifications_due_idx", "donor_notifications",
                   "due_on, notification_id"),
            _table(
                "notification_attempts",
                _pk("attempt_id"),
                _ref("notification_id", "donor_notifications", "notification_id"),
                _texts("attempted_at channel outcome attempted_by"),
                _NOTES,
            ),
            _index("notification_attempts_notification_idx", "notification_attempts",
                   "notification_id, attempted_at, attempt_id"),
            _table(
                "counselling_sessions",
                _pk("session_id"),
                _ref("notification_id", "donor_notifications", "notification_id"),
                _texts("held_at counsellor topics"),
                _flag("referral_made"),
                *_blank_texts("referral_to"),
                _flag("understanding_confirmed"),
                _NOTES,
            ),
            _index("counselling_sessions_notification_idx", "counselling_sessions",
                   "notification_id, held_at, session_id"),
            _table(
                "partner_notification_tasks",
                _pk("task_id"),
                _ref("notification_id", "donor_notifications", "notification_id"),
                _texts("partner_ref created_on due_on"),
                _text_default("status", "pending"),
                _optional_text("resolved_on"),
                *_blank_texts("resolved_by"),
                _NOTES,
                "UNIQUE (notification_id, partner_ref)",
            ),
            _index("partner_tasks_notification_idx", "partner_notification_tasks",
                   "notification_id, due_on, task_id"),
            _index("partner_tasks_status_idx", "partner_notification_tasks",
                   "status, due_on, task_id"),
        ),
    ),
    (
        33,
        _migration(
            # Laboratory sample custody: volume and receipt
            # temperature are exact decimal text, never REAL;
            # rejection reasons are a JSON list of stable codes.
            _table(
                "lab_samples",
                _pk("sample_id"),
                _texts("sample_type source_ref collected_at collected_by container volume_ml"),
                _optional_ref("parent_sample_id", "lab_samples", "sample_id"),
                _text_default("status", "registered"),
                _optional_text("decided_at"),
                _text_default("decided_by", ""),
                _text_default("rejection_reasons", "[]"),
                _optional_texts("retain_until disposed_at"),
                *_blank_texts("disposed_by disposal_method"),
                _NOTES,
            ),
            _index("lab_samples_source_idx", "lab_samples",
                   "source_ref, collected_at, sample_id"),
            _index("lab_samples_status_idx", "lab_samples", "status, retain_until"),
            _index("lab_samples_parent_idx", "lab_samples", "parent_sample_id, sample_id"),
            _table(
                "lab_sample_transfers",
                _pk("transfer_id"),
                _ref("sample_id", "lab_samples", "sample_id"),
                _texts("from_holder to_holder dispatched_at"),
                _optional_text("received_at"),
                *_flags("haemolysed clotted mislabelled"),
                _optional_text("temperature_celsius"),
                _NOTES,
            ),
            _index("lab_transfers_sample_idx", "lab_sample_transfers",
                   "sample_id, dispatched_at, transfer_id"),
        ),
    ),
    (
        34,
        _migration(
            # Pathogen reduction: dose, energy, illumination, yields,
            # and haemolysis are exact fraction text, never REAL.
            # One treatment per unit; quality checks hang off the
            # treatment and measure yield pair and/or haemolysis.
            _table(
                "pathogen_treatments",
                _pk("treatment_id"),
                _UNIT_REF,
                _texts("method component_type"),
                "volume_ml INTEGER NOT NULL CHECK (volume_ml > 0)",
                _texts("dose_umol energy_dose energy_unit illumination_minutes"),
                _texts("treated_at treated_by expiry_before expiry_after"),
                _NOTES,
                "UNIQUE (unit_id)",
            ),
            _index("pathogen_treatments_method_idx", "pathogen_treatments",
                   "method, component_type, treated_at"),
            _table(
                "pathogen_quality_checks",
                _pk("check_id"),
                _ref("treatment_id", "pathogen_treatments", "treatment_id"),
                _texts("checked_at checked_by"),
                _optional_texts("pre_platelet_yield post_platelet_yield haemolysis_percent"),
                _NOTES,
                "CHECK ((pre_platelet_yield IS NULL) = (post_platelet_yield IS NULL))",
                "CHECK (pre_platelet_yield IS NOT NULL OR haemolysis_percent IS NOT NULL)",
            ),
            _index("pathogen_checks_treatment_idx", "pathogen_quality_checks",
                   "treatment_id, checked_at, check_id"),
        ),
    ),
    (
        35,
        _migration(
            # Accreditation: a standard's clauses are unique by ref
            # within it, evidence hangs off clauses with an expiry,
            # one finding judges one clause per assessment cycle, and
            # corrective actions carry their severity deadline.
            _table(
                "accreditation_standards",
                _pk("standard_id"),
                _texts("title body version effective_on review_due_on"),
            ),
            _table(
                "accreditation_clauses",
                _pk("clause_id"),
                _ref("standard_id", "accreditation_standards", "standard_id"),
                _texts("clause_ref clause_group title requirement_level requirement"),
                "UNIQUE (standard_id, clause_ref)",
            ),
            _index("accreditation_clauses_standard_idx", "accreditation_clauses",
                   "standard_id, clause_group, clause_ref"),
            _table(
                "accreditation_evidence",
                _pk("evidence_id"),
                _ref("clause_id", "accreditation_clauses", "clause_id"),
                _texts("kind title reference collected_on collected_by"),
                _optional_text("expires_on"),
                _NOTES,
            ),
            _index("accreditation_evidence_clause_idx", "accreditation_evidence",
                   "clause_id, collected_on, evidence_id"),
            _table(
                "accreditation_assessments",
                _pk("assessment_id"),
                _ref("standard_id", "accreditation_standards", "standard_id"),
                _texts("assessor scheduled_on"),
                _text_default("status", "planned"),
                *_blank_texts("conclusion"),
                _optional_text("closed_at"),
            ),
            _index("accreditation_assessments_standard_idx", "accreditation_assessments",
                   "standard_id, scheduled_on, assessment_id"),
            _table(
                "accreditation_findings",
                _pk("finding_id"),
                _ref("assessment_id", "accreditation_assessments", "assessment_id"),
                _ref("clause_id", "accreditation_clauses", "clause_id"),
                _texts("outcome raised_on"),
                *_blank_texts("description"),
                _optional_ref("evidence_id", "accreditation_evidence", "evidence_id"),
                "UNIQUE (assessment_id, clause_id)",
            ),
            _index("accreditation_findings_assessment_idx", "accreditation_findings",
                   "assessment_id, clause_id"),
            _table(
                "accreditation_actions",
                _pk("action_id"),
                _ref("finding_id", "accreditation_findings", "finding_id"),
                _texts("description owner due_date"),
                _text_default("status", "planned"),
            ),
            _index("accreditation_actions_finding_idx", "accreditation_actions",
                   "finding_id, due_date, action_id"),
            _index("accreditation_actions_status_idx", "accreditation_actions",
                   "status, due_date, action_id"),
        ),
    ),
    (
        36,
        _migration(
            # HLA-matched platelet support: A/B typing for patients and
            # donors, antibody panels (specificities JSON, PRA derived
            # from counts), and CCI episodes (counts/BSA/dose exact
            # fraction text, never REAL).
            _table(
                "hla_patient_typings",
                _pk("patient_ref"),
                _texts("hla_a_one hla_a_two hla_b_one hla_b_two typed_at"),
                _NOTES,
            ),
            _table(
                "hla_donor_typings",
                _ref("donor_id", "donors", "donor_id"),
                _texts("hla_a_one hla_a_two hla_b_one hla_b_two typed_at"),
                _NOTES,
                _composite_pk("donor_id"),
            ),
            _table(
                "hla_antibody_panels",
                _pk("panel_id"),
                _texts("patient_ref tested_at"),
                _text_default("specificities", "[]"),
                "panel_reactive INTEGER NOT NULL CHECK (panel_reactive >= 0)",
                "panel_total INTEGER NOT NULL CHECK (panel_total > 0)",
                _NOTES,
                "CHECK (panel_reactive <= panel_total)",
            ),
            _index("hla_antibody_panels_patient_idx", "hla_antibody_panels",
                   "patient_ref, tested_at, panel_id"),
            _table(
                "hla_cci_episodes",
                _pk("episode_id"),
                _texts("patient_ref transfused_at timing"),
                _texts("pre_count post_count bsa_m2 dose_e11"),
                _NOTES,
            ),
            _index("hla_cci_episodes_patient_idx", "hla_cci_episodes",
                   "patient_ref, transfused_at, episode_id"),
        ),
    ),
    (
        37,
        _migration(
            # Blood wastage events: one root-caused loss per unit.
            # Component, group, volume, and site are copied from the
            # unit at recording time so the event still describes
            # the loss after the unit row moves on; cost is integer
            # minor units, never REAL.
            _table(
                "wastage_events",
                _pk("event_id"),
                _UNIT_REF,
                _texts("component_type blood_group"),
                _optional_ref("location_id", "storage_locations", "location_id"),
                _texts("reason wasted_at recorded_by"),
                _VOLUME_ML,
                "unit_cost_minor INTEGER NOT NULL CHECK (unit_cost_minor >= 0)",
                _NOTES,
                "UNIQUE (unit_id)",
            ),
            _index("wastage_events_wasted_idx", "wastage_events",
                   "wasted_at, event_id"),
            _index("wastage_events_cell_idx", "wastage_events",
                   "component_type, blood_group, wasted_at"),
            _index("wastage_events_reason_idx", "wastage_events",
                   "reason, wasted_at"),
            _index("wastage_events_site_idx", "wastage_events",
                   "location_id, wasted_at"),
        ),
    ),
    (
        38,
        _migration(
            # Transfusion reaction workups: one reaction per report,
            # linked to the patient reference and the unit (and the
            # transfusion record when known). Grade/imputability are
            # the derived verdicts stored at report time; evidence is
            # JSON codes. Vitals are one row per phase, workup items
            # one row per completed checklist test.
            _table(
                "transfusion_reactions",
                _pk("reaction_id"),
                _texts("patient_ref"),
                _UNIT_REF,
                _optional_ref("transfusion_id", "transfusions", "transfusion_id"),
                _texts("reaction_type onset_at reported_at"),
                "onset_minutes INTEGER NOT NULL CHECK (onset_minutes >= 0)",
                _texts("grade imputability alternative_cause symptoms"),
                _text_default("evidence", "[]"),
                _NOTES,
                _text_default("recorded_by", ""),
            ),
            _index("transfusion_reactions_patient_idx", "transfusion_reactions",
                   "patient_ref, onset_at"),
            _index("transfusion_reactions_unit_idx", "transfusion_reactions",
                   "unit_id, onset_at"),
            _index("transfusion_reactions_type_idx", "transfusion_reactions",
                   "reaction_type, onset_at"),
            _table(
                "reaction_vitals",
                _ref("reaction_id", "transfusion_reactions", "reaction_id"),
                _text("phase"),
                _ints("temp_tenths systolic diastolic pulse resp_rate spo2"),
                _composite_pk("reaction_id", "phase"),
            ),
            _table(
                "reaction_workup_items",
                _ref("reaction_id", "transfusion_reactions", "reaction_id"),
                _texts("test_code completed_at"),
                _text_default("result", ""),
                _composite_pk("reaction_id", "test_code"),
            ),
            _index("reaction_workup_items_reaction_idx", "reaction_workup_items",
                   "reaction_id, completed_at"),
        ),
    ),
    (
        39,
        _migration(
            # Donor infectious screening algorithm: recorded panel
            # evaluations per donation (marker outcomes as recorded,
            # repeats comma-joined, state/disposition derived at
            # write time) and NAT minipools with member donations and
            # their individual resolution outcomes.
            _table(
                "screening_algo_evaluations",
                _pk("evaluation_id"),
                _DONATION_REF,
                _texts("evaluated_at decision"),
                _ACTOR,
                _NOTES,
            ),
            _index("screening_algo_evaluations_donation_idx",
                   "screening_algo_evaluations", "donation_id, evaluated_at"),
            _table(
                "screening_algo_marker_results",
                _ref("evaluation_id", "screening_algo_evaluations", "evaluation_id"),
                _texts("marker initial state disposition"),
                _text_default("repeats", ""),
                _optional_text("confirmatory"),
                _composite_pk("evaluation_id", "marker"),
            ),
            _index("screening_algo_marker_results_marker_idx",
                   "screening_algo_marker_results", "marker, state"),
            _table(
                "screening_algo_pools",
                _pk("pool_id"),
                _texts("marker outcome recorded_at"),
                _ACTOR,
                _NOTES,
            ),
            _index("screening_algo_pools_marker_idx", "screening_algo_pools",
                   "marker, recorded_at"),
            _table(
                "screening_algo_pool_members",
                _ref("pool_id", "screening_algo_pools", "pool_id"),
                _DONATION_REF,
                "position INTEGER NOT NULL CHECK (position >= 1)",
                _optional_text("individual_outcome"),
                _text("disposition"),
                _composite_pk("pool_id", "donation_id"),
                "UNIQUE (pool_id, position)",
            ),
            _index("screening_algo_pool_members_donation_idx",
                   "screening_algo_pool_members", "donation_id, disposition"),
        ),
    ),
    (
        40,
        _migration(
            # Haemoglobin variants: one confirmed pattern per record
            # with its exact indices/fractions as text (Fractions,
            # never floats), plus recorded screening decisions whose
            # distinct donors are the prevalence denominator.
            _table(
                "haemoglobin_variant_records",
                _pk("record_id"),
                _DONOR_REF,
                _texts("variant tested_on method"),
                _texts("mcv_fl mch_pg mchc_g_dl rbc_10e12_l"),
                _texts("haemoglobin_g_dl haematocrit_pct"),
                _texts("hba2_pct hbf_pct variant_pct recorded_by"),
                _NOTES,
            ),
            _index("haemoglobin_records_donor_idx",
                   "haemoglobin_variant_records", "donor_id, tested_on, record_id"),
            _index("haemoglobin_records_variant_idx",
                   "haemoglobin_variant_records", "variant, tested_on"),
            _table(
                "haemoglobin_screenings",
                _pk("screening_id"),
                _DONOR_REF,
                _texts("screened_on step mentzer_index mentzer_reading"),
                _optional_text("suggested_variant"),
                _text_default("reasons", "[]"),
                _text_default("next_tests", "[]"),
                _ACTOR,
                _NOTES,
            ),
            _index("haemoglobin_screenings_donor_idx",
                   "haemoglobin_screenings", "donor_id, screened_on, screening_id"),
            _index("haemoglobin_screenings_step_idx",
                   "haemoglobin_screenings", "step, screened_on"),
        ),
    ),
    (
        41,
        _migration(
            # Inventory optimisation: recorded par policies per cell
            # (demand mean/variance and service level as exact
            # fraction text, never REAL) and simulation runs replayed
            # against a policy, rates likewise exact or NULL.
            _table(
                "inventory_opt_policies",
                _pk("policy_id"),
                _texts("component_type blood_group"),
                _ints("lead_days review_days history_days"),
                _texts("service_level mean_daily variance_daily"),
                _ints("safety_stock reorder_point order_up_to available_units"),
                _flag("below_par"),
                _texts("recorded_at"),
                _ACTOR,
                _NOTES,
                "CHECK (lead_days >= 0 AND review_days >= 1 AND history_days >= 1)",
                "CHECK (safety_stock >= 0 AND reorder_point >= 0 AND order_up_to >= 0)",
            ),
            _index("inventory_opt_policies_cell_idx", "inventory_opt_policies",
                   "component_type, blood_group, recorded_at"),
            _table(
                "inventory_opt_simulations",
                _pk("simulation_id"),
                _ref("policy_id", "inventory_opt_policies", "policy_id"),
                _ints("history_days opening_units shelf_life_days"),
                _ints("total_demand fulfilled_units unmet_units stockout_days"),
                _ints("wastage_units orders_placed units_ordered closing_units"),
                _optional_texts("fill_rate wastage_rate"),
                _texts("average_closing_units recorded_at"),
                _ACTOR,
                _NOTES,
                "CHECK (history_days >= 1 AND shelf_life_days >= 1)",
                "CHECK (unmet_units >= 0 AND wastage_units >= 0)",
            ),
            _index("inventory_opt_simulations_policy_idx",
                   "inventory_opt_simulations", "policy_id, recorded_at"),
        ),
    ),
    (
        42,
        _migration(
            # Donor retention: a recorded travel band per donor,
            # frozen per-donor snapshots (factor points beside the
            # score), and reactivation campaigns with their ranked
            # targets, each target pointing at its snapshot.
            _table(
                "retention_profiles",
                "donor_id TEXT PRIMARY KEY REFERENCES donors (donor_id)",
                _texts("distance_band updated_at actor"),
                _NOTES,
            ),
            _table(
                "retention_snapshots",
                _pk("snapshot_id"),
                _DONOR_REF,
                _texts("as_of lifecycle_state"),
                "risk_score INTEGER NOT NULL CHECK (risk_score BETWEEN 0 AND 100)",
                "recency_points INTEGER NOT NULL CHECK (recency_points BETWEEN 0 AND 40)",
                "frequency_points INTEGER NOT NULL"
                " CHECK (frequency_points BETWEEN 0 AND 25)",
                "deferral_points INTEGER NOT NULL CHECK (deferral_points BETWEEN 0 AND 20)",
                "distance_points INTEGER NOT NULL CHECK (distance_points BETWEEN 0 AND 15)",
                _text("distance_band"),
                "donation_count INTEGER NOT NULL CHECK (donation_count >= 0)",
                "component_count INTEGER NOT NULL CHECK (component_count >= 0)",
                _optional_texts("first_donation_on last_donation_on"),
                "deferral_count INTEGER NOT NULL CHECK (deferral_count >= 0)",
                _texts("actor created_at"),
                _NOTES,
                "CHECK (risk_score = recency_points + frequency_points"
                " + deferral_points + distance_points)",
            ),
            _index("retention_snapshots_donor_idx", "retention_snapshots",
                   "donor_id, as_of"),
            _index("retention_snapshots_state_idx", "retention_snapshots",
                   "lifecycle_state, as_of, risk_score"),
            _table(
                "reactivation_campaigns",
                _pk("campaign_id"),
                _texts("name as_of"),
                "min_score INTEGER NOT NULL CHECK (min_score BETWEEN 0 AND 100)",
                "target_limit INTEGER NOT NULL CHECK (target_limit BETWEEN 1 AND 1000)",
                "target_count INTEGER NOT NULL CHECK (target_count >= 0)",
                _texts("created_by created_at"),
                _NOTES,
                "CHECK (target_count <= target_limit)",
            ),
            _index("reactivation_campaigns_as_of_idx", "reactivation_campaigns",
                   "as_of, campaign_id"),
            _table(
                "reactivation_targets",
                _ref("campaign_id", "reactivation_campaigns", "campaign_id"),
                _DONOR_REF,
                "target_rank INTEGER NOT NULL CHECK (target_rank >= 1)",
                "risk_score INTEGER NOT NULL CHECK (risk_score BETWEEN 0 AND 100)",
                _text("lifecycle_state"),
                _text_default("reason_codes", "[]"),
                _ref("snapshot_id", "retention_snapshots", "snapshot_id"),
                _composite_pk("campaign_id", "donor_id"),
                "UNIQUE (campaign_id, target_rank)",
                "UNIQUE (snapshot_id)",
            ),
            _index("reactivation_targets_donor_idx", "reactivation_targets",
                   "donor_id, campaign_id"),
        ),
    ),
    (
        43,
        _migration(
            # Distribution routes: one recorded plan per sequencing
            # (planner input order or nearest-neighbour + 2-opt,
            # linked to its source), with the vehicle envelope, exact
            # Fraction timing/cost as text, feasibility verdict and
            # reason codes frozen at recording; stops carry the grid
            # point, window, leg, and schedule judged for it.
            _table(
                "route_plans",
                _pk("plan_id"),
                _optional_ref("source_plan_id", "route_plans", "plan_id"),
                _texts("method vehicle_id"),
                _ints("depot_x_metres depot_y_metres capacity_units"),
                _ints("speed_metres_per_minute cold_chain_leg_minutes shift_minutes"),
                _ints("fixed_cost_minor cost_per_km_minor"),
                _texts("depart_at"),
                _ints("point_count load_units remaining_capacity_units"),
                _int("total_distance_metres"),
                _texts("total_travel_minutes total_wait_minutes duration_minutes"),
                _texts("cost_exact_minor"),
                _int("cost_minor"),
                _flag("feasible"),
                _text_default("reason_codes", "[]"),
                _texts("recorded_at"),
                _ACTOR,
                _NOTES,
                "CHECK (capacity_units >= 1 AND speed_metres_per_minute >= 1)",
                "CHECK (cold_chain_leg_minutes >= 1 AND shift_minutes >= 1)",
                "CHECK (point_count >= 1 AND load_units >= 1)",
                "CHECK (total_distance_metres >= 0 AND cost_minor >= 0)",
                "CHECK (feasible IN (0, 1))",
            ),
            _index("route_plans_recorded_idx", "route_plans",
                   "recorded_at, plan_id"),
            _index("route_plans_source_idx", "route_plans", "source_plan_id"),
            _table(
                "route_plan_stops",
                _ref("plan_id", "route_plans", "plan_id"),
                _int("sequence"),
                _texts("point_id"),
                _ints("x_metres y_metres demand_units"),
                _ints("window_start_minutes window_end_minutes service_minutes"),
                _int("leg_distance_metres"),
                _texts("leg_travel_minutes arrival_minutes wait_minutes"),
                _texts("departure_minutes cold_chain_remaining_minutes"),
                _int("load_after_units"),
                _composite_pk("plan_id", "sequence"),
                "UNIQUE (plan_id, point_id)",
                "CHECK (sequence >= 1 AND demand_units >= 1)",
                "CHECK (window_end_minutes >= window_start_minutes)",
                "CHECK (leg_distance_metres >= 0 AND service_minutes >= 0)",
            ),
            _index("route_plan_stops_plan_idx", "route_plan_stops",
                   "plan_id, sequence"),
        ),
    ),
    (
        44,
        _migration(
            # Red-cell exchange: plans freeze their exact derived
            # fractions as text beside the measured inputs, and
            # sessions record processed volume, units given, and the
            # measured post-exchange results they are judged on.
            _table(
                "exchange_plans",
                _pk("plan_id"),
                _texts("patient_ref indication sex"),
                _ints("height_cm weight_grams"),
                _text("blood_group"),
                _texts("initial_haematocrit target_haematocrit initial_hbs target_hbs"),
                _texts("fraction_remaining total_blood_volume_ml"),
                _texts("initial_rbc_ml target_rbc_ml donor_rbc_ml"),
                _int("donor_unit_volume_ml"),
                _text("donor_unit_haematocrit"),
                _int("units_required"),
                _text("match_level"),
                _text_default("antibody_antigens", "[]"),
                _flag("sickle_negative"),
                _int("max_unit_age_days"),
                _texts("planned_on created_at created_by"),
                _NOTES,
                "CHECK (height_cm BETWEEN 120 AND 220 AND weight_grams >= 30000)",
                "CHECK (units_required BETWEEN 1 AND 24 AND sickle_negative = 1)",
                "CHECK (max_unit_age_days BETWEEN 1 AND 35)",
            ),
            _index("exchange_plans_patient_idx", "exchange_plans",
                   "patient_ref, planned_on, plan_id"),
            _table(
                "exchange_sessions",
                _pk("session_id"),
                _ref("plan_id", "exchange_plans", "plan_id"),
                _texts("patient_ref machine_id performed_at"),
                _ints("units_used processed_ml"),
                _optional_texts("post_haematocrit post_hbs"),
                _texts("outcome recorded_by"),
                _NOTES,
                "CHECK (units_used BETWEEN 0 AND 24)",
                "CHECK (processed_ml BETWEEN 100 AND 20000)",
            ),
            _index("exchange_sessions_plan_idx", "exchange_sessions",
                   "plan_id, performed_at, session_id"),
            _index("exchange_sessions_patient_idx", "exchange_sessions",
                   "patient_ref, performed_at, session_id"),
        ),
    ),
    (
        45,
        _migration(
            # Rare blood programme: registry entries keyed by donor,
            # frozen rare units with their (de)glycerolisation events
            # and thaw/wash checks, and international requests.
            # Fractions (glycerol, recovery, haemolysis) are exact
            # text, never REAL; antigen profiles are JSON text.
            _table(
                "rare_donor_registrations",
                "donor_id TEXT PRIMARY KEY REFERENCES donors (donor_id)",
                _texts("phenotype_code"),
                _text_default("negative_antigens", "[]"),
                _texts("country_code centre status"),
                _flags("consent_contact consent_international"),
                _texts("registered_on"),
                _ACTOR,
                _NOTES,
            ),
            _index("rare_registrations_phenotype_idx", "rare_donor_registrations",
                   "phenotype_code, status, donor_id"),
            _table(
                "frozen_rare_units",
                _pk("frozen_unit_id"),
                _DONOR_REF,
                _texts("phenotype_code blood_group"),
                _text_default("negative_antigens", "[]"),
                _text("source_unit_id"),
                "volume_ml INTEGER NOT NULL CHECK (volume_ml BETWEEN 100 AND 500)",
                _texts("glycerol_method glycerol_pct storage_location"),
                _texts("storage_celsius status glycerolised_at frozen_expires_on"),
                _optional_texts("thawed_at post_thaw_expires_at"),
                _ACTOR,
                _NOTES,
            ),
            _index("frozen_rare_units_phenotype_idx", "frozen_rare_units",
                   "phenotype_code, status, frozen_expires_on"),
            _index("frozen_rare_units_donor_idx", "frozen_rare_units",
                   "donor_id, glycerolised_at"),
            _table(
                "rare_unit_events",
                _pk("event_id"),
                _ref("frozen_unit_id", "frozen_rare_units", "frozen_unit_id"),
                _texts("kind method occurred_at glycerol_pct"),
                _ints("pre_volume_ml post_volume_ml"),
                _ACTOR,
                _NOTES,
                "CHECK (pre_volume_ml > 0 AND post_volume_ml > 0)",
            ),
            _index("rare_unit_events_unit_idx", "rare_unit_events",
                   "frozen_unit_id, occurred_at, event_id"),
            _table(
                "thaw_wash_checks",
                _pk("check_id"),
                _ref("frozen_unit_id", "frozen_rare_units", "frozen_unit_id"),
                _texts("checked_at wash_method"),
                _ints("pre_freeze_rbc_ml recovered_rbc_ml"),
                _texts("recovery_pct haematocrit_pct haemolysis_pct"),
                _text("residual_glycerol_pct"),
                _flag("passed"),
                _text_default("reason_codes", "[]"),
                _text("expires_at"),
                _ACTOR,
                _NOTES,
                "CHECK (recovered_rbc_ml <= pre_freeze_rbc_ml)",
            ),
            _index("thaw_wash_checks_unit_idx", "thaw_wash_checks",
                   "frozen_unit_id, checked_at, check_id"),
            _table(
                "international_rare_requests",
                _pk("request_id"),
                _text("phenotype_code"),
                _text_default("required_antigens", "[]"),
                _text("blood_group"),
                "units_needed INTEGER NOT NULL CHECK (units_needed BETWEEN 1 AND 20)",
                _texts("requesting_country requesting_centre patient_ref"),
                _texts("urgency status requested_at needed_by"),
                _optional_ref("matched_frozen_unit_id", "frozen_rare_units",
                              "frozen_unit_id"),
                _optional_ref("matched_donor_id", "donors", "donor_id"),
                _ACTOR,
                _NOTES,
            ),
            _index("rare_requests_status_idx", "international_rare_requests",
                   "status, needed_by, request_id"),
            _index("rare_requests_phenotype_idx", "international_rare_requests",
                   "phenotype_code, status, requested_at"),
        ),
    ),
    (
        46,
        _migration(
            # Workforce rostering: one recorded plan per period with
            # its working-time limits frozen beside it, shifts with
            # per-competency headcount requirements, declared staff
            # availability, and assignments. Infeasible rosters record
            # whole; verdicts derive from these rows plus the live
            # competency ledger, so nothing caches a stale standing.
            _table(
                "rosters",
                _pk("roster_id"),
                _texts("name starts_on ends_on"),
                _ints("max_weekly_minutes min_rest_minutes max_shift_minutes"),
                _ints("max_night_shifts_per_week max_consecutive_nights"),
                _int("max_consecutive_days"),
                _ACTOR,
                _texts("created_at"),
                _NOTES,
                "CHECK (ends_on >= starts_on)",
                "CHECK (max_weekly_minutes BETWEEN 60 AND 10080)",
                "CHECK (min_rest_minutes BETWEEN 0 AND 2880)",
                "CHECK (max_shift_minutes BETWEEN 30 AND 1440)",
                "CHECK (max_night_shifts_per_week BETWEEN 0 AND 7)",
                "CHECK (max_consecutive_nights BETWEEN 0 AND 14)",
                "CHECK (max_consecutive_days BETWEEN 1 AND 14)",
            ),
            _index("rosters_period_idx", "rosters", "starts_on, roster_id"),
            _table(
                "roster_shifts",
                _ROSTER_REF,
                _texts("shift_id starts_at ends_at"),
                _composite_pk("roster_id", "shift_id"),
                "CHECK (ends_at > starts_at)",
            ),
            _index("roster_shifts_start_idx", "roster_shifts",
                   "roster_id, starts_at, shift_id"),
            _table(
                "roster_requirements",
                _texts("roster_id shift_id"),
                _COMPETENCY_REF,
                "required_count INTEGER NOT NULL"
                " CHECK (required_count BETWEEN 1 AND 50)",
                _composite_pk("roster_id", "shift_id", "competency_id"),
                _SHIFT_FK,
            ),
            _index("roster_requirements_skill_idx", "roster_requirements",
                   "competency_id, roster_id, shift_id"),
            _table(
                "roster_availability",
                _ROSTER_REF,
                _STAFF_REF,
                _texts("starts_at ends_at"),
                _composite_pk("roster_id", "staff_id", "starts_at", "ends_at"),
                "CHECK (ends_at > starts_at)",
            ),
            _index("roster_availability_staff_idx", "roster_availability",
                   "staff_id, roster_id, starts_at"),
            _table(
                "roster_assignments",
                _pk("assignment_id"),
                _texts("roster_id shift_id"),
                _STAFF_REF,
                _COMPETENCY_REF,
                _SHIFT_FK,
            ),
            _index("roster_assignments_roster_idx", "roster_assignments",
                   "roster_id, shift_id, staff_id"),
            _index("roster_assignments_staff_idx", "roster_assignments",
                   "staff_id, roster_id, shift_id"),
        ),
    ),
    (
        47,
        _migration(
            # Donor adverse-event surveillance: graded events with
            # site/experience snapshots for exact per-10,000 rates,
            # and their follow-up attempts. Evidence and risk
            # factors are JSON text from closed code sets.
            _table(
                "donor_safety_events",
                _pk("event_id"),
                _DONOR_REF,
                _OPTIONAL_DONATION,
                _texts("event_type severity imputability alternative_cause"),
                _texts("site_name experience occurred_at reported_at"),
                "onset_minutes INTEGER NOT NULL CHECK (onset_minutes >= 0)",
                _texts("symptoms treatment"),
                _text_default("evidence", "[]"),
                _text_default("risk_factors", "[]"),
                _texts("follow_up_due_at"),
                _ACTOR,
                _NOTES,
            ),
            _index("donor_safety_events_donor_idx", "donor_safety_events",
                   "donor_id, occurred_at, event_id"),
            _index("donor_safety_events_type_idx", "donor_safety_events",
                   "event_type, occurred_at, event_id"),
            _index("donor_safety_events_site_idx", "donor_safety_events",
                   "site_name, occurred_at, event_id"),
            _index("donor_safety_events_due_idx", "donor_safety_events",
                   "follow_up_due_at, event_id"),
            _table(
                "donor_safety_followups",
                _pk("followup_id"),
                _ref("event_id", "donor_safety_events", "event_id"),
                _texts("attempted_at method outcome"),
                _flag("symptoms_resolved"),
                _optional_text("next_due_at"),
                _ACTOR,
                _NOTES,
            ),
            _index("donor_safety_followups_event_idx", "donor_safety_followups",
                   "event_id, attempted_at, followup_id"),
        ),
    ),
    (
        48,
        _migration(
            # Advanced forecasting: fitted Holt-Winters model runs
            # (exact fractions as text, seasonal indices JSON text)
            # with their backtest accuracy, and the candidate scores
            # model selection ranked for each run.
            _table(
                "forecast_adv_models",
                _pk("model_id"),
                _texts("kind component_type blood_group"),
                _ints("history_days period holdout_days"),
                _texts("alpha beta gamma level trend"),
                _text_default("seasonal_indices", "[]"),
                _texts("residual_mean residual_variance mae smape bias"),
                _optional_text("mape"),
                _int("mape_days"),
                _text("poor_threshold"),
                _flag("poor"),
                _texts("selected_model history_start history_end recorded_at"),
                _ACTOR,
                _NOTES,
                "CHECK (history_days >= 4 AND period BETWEEN 2 AND 31)",
                "CHECK (holdout_days BETWEEN 1 AND 90 AND mape_days >= 0)",
                "CHECK (poor IN (0, 1))",
            ),
            _index("forecast_adv_models_cell_idx", "forecast_adv_models",
                   "component_type, blood_group, recorded_at, model_id"),
            _table(
                "forecast_adv_candidates",
                _ref("model_id", "forecast_adv_models", "model_id"),
                _int("rank"),
                _texts("candidate_name candidate_kind mae smape bias"),
                _optional_text("mape"),
                _composite_pk("model_id", "rank"),
                "UNIQUE (model_id, candidate_name)",
                "CHECK (rank >= 1)",
            ),
        ),
    ),
    (
        49,
        _migration(
            # Donor appointments: session plans with chair/staff
            # capacity inputs, bookings carrying their no-show factor
            # snapshot, and the reminder rows scheduled at booking.
            _table(
                "appointment_session_plans",
                _pk("plan_id"),
                _texts("site_name session_date starts_at ends_at"),
                _ints("chairs nurses screeners medical_officers slot_minutes"),
                _int("overbook_percent"),
                _ACTOR,
                _NOTES,
                "CHECK (chairs BETWEEN 1 AND 60 AND nurses BETWEEN 1 AND 60)",
                "CHECK (screeners BETWEEN 1 AND 30)",
                "CHECK (medical_officers BETWEEN 1 AND 20)",
                "CHECK (slot_minutes BETWEEN 5 AND 60)",
                "CHECK (overbook_percent BETWEEN 0 AND 50)",
            ),
            _index("appointment_plans_site_idx", "appointment_session_plans",
                   "site_name, session_date, plan_id"),
            _table(
                "donor_appointments",
                _pk("appointment_id"),
                _ref("plan_id", "appointment_session_plans", "plan_id"),
                _DONOR_REF,
                _texts("kind starts_at booked_at status distance_band"),
                _text("reminder_channel"),
                _ints("lead_days prior_no_shows prior_attended"),
                _flag("first_time"),
                _int("no_show_score"),
                _ACTOR,
                _NOTES,
                "CHECK (lead_days >= 0 AND prior_no_shows >= 0)",
                "CHECK (prior_attended >= 0 AND first_time IN (0, 1))",
                "CHECK (no_show_score BETWEEN 0 AND 100)",
            ),
            _index("donor_appointments_plan_idx", "donor_appointments",
                   "plan_id, starts_at, appointment_id"),
            _index("donor_appointments_donor_idx", "donor_appointments",
                   "donor_id, starts_at, appointment_id"),
            "        CREATE UNIQUE INDEX donor_appointments_active_idx\n"
            "            ON donor_appointments (plan_id, donor_id)\n"
            "            WHERE status IN ('booked', 'waitlisted');\n",
            _table(
                "appointment_reminders",
                _pk("reminder_id"),
                _ref("appointment_id", "donor_appointments", "appointment_id"),
                _texts("kind channel remind_at status"),
                _ACTOR,
                _NOTES,
            ),
            _index("appointment_reminders_due_idx", "appointment_reminders",
                   "status, remind_at, reminder_id"),
            _index("appointment_reminders_appointment_idx", "appointment_reminders",
                   "appointment_id, remind_at, reminder_id"),
        ),
    ),
    (
        50,
        _migration(
            # Equipment maintenance management: recurring schedules on
            # exact class intervals with their completions, breakdown
            # downtime, spare parts and their consumption, and service
            # contracts. Reliability/compliance derive from these rows.
            _table(
                "maintenance_schedules",
                _pk("schedule_id"),
                _ref("equipment_id", "equipment", "equipment_id"),
                _text("task_kind"),
                "interval_days INTEGER NOT NULL CHECK (interval_days > 0)",
                _texts("last_done_on next_due_on"),
                _ACTOR,
                _NOTES,
                "UNIQUE (equipment_id, task_kind)",
                "CHECK (next_due_on > last_done_on)",
            ),
            _index("maintenance_schedules_due_idx", "maintenance_schedules",
                   "next_due_on, schedule_id"),
            _table(
                "maintenance_completions",
                _pk("completion_id"),
                _ref("schedule_id", "maintenance_schedules", "schedule_id"),
                _ref("equipment_id", "equipment", "equipment_id"),
                _texts("task_kind completed_on outcome next_due_on"),
                _ACTOR,
                _NOTES,
            ),
            _index("maintenance_completions_asset_idx", "maintenance_completions",
                   "equipment_id, completed_on, completion_id"),
            _table(
                "breakdowns",
                _pk("breakdown_id"),
                _ref("equipment_id", "equipment", "equipment_id"),
                _texts("failure_mode severity reported_at"),
                _optional_texts("responded_at restored_at"),
                _text_default("root_cause", ""),
                _ACTOR,
                _NOTES,
            ),
            _index("breakdowns_asset_idx", "breakdowns",
                   "equipment_id, reported_at, breakdown_id"),
            _index("breakdowns_open_idx", "breakdowns", "restored_at, reported_at"),
            _table(
                "spare_parts",
                _pk("part_id"),
                _texts("equipment_kind part_code description"),
                "quantity_on_hand INTEGER NOT NULL CHECK (quantity_on_hand >= 0)",
                "reorder_level INTEGER NOT NULL CHECK (reorder_level >= 0)",
                "unit_cost_minor INTEGER NOT NULL CHECK (unit_cost_minor >= 0)",
                "lead_time_days INTEGER NOT NULL CHECK (lead_time_days >= 0)",
                _ACTOR,
                _NOTES,
                "UNIQUE (equipment_kind, part_code)",
            ),
            _index("spare_parts_kind_idx", "spare_parts",
                   "equipment_kind, quantity_on_hand, part_id"),
            _table(
                "spare_part_uses",
                _pk("use_id"),
                _ref("part_id", "spare_parts", "part_id"),
                _ref("breakdown_id", "breakdowns", "breakdown_id"),
                "quantity INTEGER NOT NULL CHECK (quantity > 0)",
                _text("used_at"),
                _ACTOR,
                _NOTES,
            ),
            _index("spare_part_uses_breakdown_idx", "spare_part_uses",
                   "breakdown_id, used_at, use_id"),
            _table(
                "service_contracts",
                _pk("contract_id"),
                _ref("equipment_id", "equipment", "equipment_id"),
                _texts("provider coverage_level starts_on ends_on"),
                "response_hours INTEGER NOT NULL CHECK (response_hours > 0)",
                "preventive_visits_per_year INTEGER NOT NULL"
                " CHECK (preventive_visits_per_year >= 0)",
                "annual_cost_minor INTEGER NOT NULL CHECK (annual_cost_minor >= 0)",
                _ACTOR,
                _NOTES,
                "CHECK (ends_on > starts_on)",
            ),
            _index("service_contracts_asset_idx", "service_contracts",
                   "equipment_id, starts_on, contract_id"),
        ),
    ),
    (
        51,
        _migration(
            # National transfusion audit dataset: one aggregate return
            # per site, indicator and period, with per-field
            # completeness counts over its eligible cases. Rates,
            # percentiles and funnel limits derive from these rows.
            _table(
                "audit_dataset_submissions",
                _pk("submission_id"),
                _texts("site_code period_start period_end indicator"),
                _ints("eligible_cases excluded_cases denominator numerator"),
                _text("submitted_at"),
                _ACTOR,
                _NOTES,
                "UNIQUE (site_code, period_start, period_end, indicator)",
                "CHECK (eligible_cases >= 0 AND excluded_cases >= 0)",
                "CHECK (denominator >= 0 AND numerator BETWEEN 0 AND denominator)",
                "CHECK (denominator + excluded_cases = eligible_cases)",
                "CHECK (period_end >= period_start)",
            ),
            _index("audit_dataset_peer_idx", "audit_dataset_submissions",
                   "indicator, period_start, period_end, site_code"),
            _table(
                "audit_dataset_completeness",
                _ref("submission_id", "audit_dataset_submissions", "submission_id"),
                _text("field_name"),
                _ints("present_count expected_count"),
                _composite_pk("submission_id", "field_name"),
                "CHECK (expected_count >= 0)",
                "CHECK (present_count BETWEEN 0 AND expected_count)",
            ),
            _index("audit_dataset_completeness_idx", "audit_dataset_completeness",
                   "submission_id, field_name"),
        ),
    ),
    (
        52,
        _migration(
            # Donor iron programme: enrolment courses with exact
            # fraction baseline ferritin and minor-unit costs, and
            # their dispensing packs with reported doses taken.
            # Adherence, response, and effectiveness derive on read.
            _table(
                "iron_program_enrolments",
                _pk("enrolment_id"),
                _DONOR_REF,
                _texts("enrolled_on baseline_ferritin_ng_ml baseline_status preparation"),
                "elemental_iron_mg INTEGER NOT NULL"
                " CHECK (elemental_iron_mg BETWEEN 10 AND 200)",
                "doses_per_week INTEGER NOT NULL CHECK (doses_per_week BETWEEN 1 AND 7)",
                "duration_days INTEGER NOT NULL CHECK (duration_days BETWEEN 28 AND 180)",
                "tablet_cost_minor INTEGER NOT NULL CHECK (tablet_cost_minor >= 0)",
                "programme_cost_minor INTEGER NOT NULL CHECK (programme_cost_minor >= 0)",
                _ACTOR,
                _NOTES,
            ),
            _index("iron_program_enrolments_donor_idx", "iron_program_enrolments",
                   "donor_id, enrolled_on, enrolment_id"),
            _table(
                "iron_program_dispensing",
                _pk("dispense_id"),
                _ref("enrolment_id", "iron_program_enrolments", "enrolment_id"),
                _text("dispensed_on"),
                "tablets_dispensed INTEGER NOT NULL CHECK (tablets_dispensed > 0)",
                "tablets_taken INTEGER NOT NULL CHECK (tablets_taken >= 0)",
                _ACTOR,
                _NOTES,
            ),
            _index("iron_program_dispensing_course_idx", "iron_program_dispensing",
                   "enrolment_id, dispensed_on, dispense_id"),
        ),
    ),
    (
        53,
        _migration(
            # Cold-chain qualification: IQ/OQ/PQ protocol runs with
            # their itemised checks and exact alarm thresholds, and
            # temperature mapping studies with per-probe exact
            # statistics. Fractions are text, as everywhere exact
            # values are stored; only MKT is a real.
            _table(
                "cold_chain_qualifications",
                _pk("qualification_id"),
                _ref("equipment_id", "equipment", "equipment_id"),
                _texts("component_type stage performed_at season outcome reason_codes"),
                _ints("checks_passed checks_total"),
                _texts("setpoint_celsius alarm_low_celsius alarm_high_celsius"),
                "alarm_delay_minutes INTEGER NOT NULL"
                " CHECK (alarm_delay_minutes BETWEEN 0 AND 1440)",
                _flag("alarm_valid"),
                _optional_text("next_due_on"),
                _ACTOR,
                _NOTES,
                "CHECK (checks_passed BETWEEN 0 AND checks_total)",
                "CHECK (alarm_valid IN (0, 1))",
            ),
            _index("cold_chain_qual_asset_idx", "cold_chain_qualifications",
                   "equipment_id, stage, performed_at, qualification_id"),
            _table(
                "cold_chain_checks",
                _ref("qualification_id", "cold_chain_qualifications", "qualification_id"),
                _texts("item result"),
                _composite_pk("qualification_id", "item"),
            ),
            _table(
                "cold_chain_mappings",
                _pk("mapping_id"),
                _ref("equipment_id", "equipment", "equipment_id"),
                _texts("component_type started_at"),
                "interval_minutes INTEGER NOT NULL"
                " CHECK (interval_minutes BETWEEN 1 AND 1440)",
                _ints("probe_count reading_count"),
                _texts("outcome reason_codes mean_celsius variance_celsius2"),
                _texts("median_celsius minimum_celsius maximum_celsius"),
                _texts("hot_probe cold_probe uniformity_celsius in_band_fraction"),
                _real("mean_kinetic_temperature_celsius"),
                _texts("degree_hours_above degree_hours_below disposition"),
                _ACTOR,
                _NOTES,
                "CHECK (probe_count >= 3 AND reading_count >= probe_count * 2)",
            ),
            _index("cold_chain_mapping_asset_idx", "cold_chain_mappings",
                   "equipment_id, started_at, mapping_id"),
            _table(
                "cold_chain_mapping_probes",
                _ref("mapping_id", "cold_chain_mappings", "mapping_id"),
                _text("probe_id"),
                _int("reading_count"),
                _texts("mean_celsius variance_celsius2 minimum_celsius maximum_celsius"),
                _texts("degree_hours_above degree_hours_below"),
                _composite_pk("mapping_id", "probe_id"),
            ),
        ),
    ),
    (
        54,
        _migration(
            # Hospital service level agreements: per-urgency delivery
            # windows and exact fraction targets under a billing
            # contract, period measurements with exact rates and
            # minor-unit credits, and their per-urgency rows.
            _table(
                "sla_definitions",
                _pk("sla_id"),
                _HOSPITAL_REF,
                _ref("contract_id", "contracts", "contract_id"),
                _text("effective_from"),
                _optional_text("effective_to"),
                _ints("emergency_minutes urgent_minutes routine_minutes"),
                _texts("fill_rate_target on_time_target"),
                "monthly_fee_minor INTEGER NOT NULL CHECK (monthly_fee_minor >= 0)",
                _ints("fill_credit_percent on_time_credit_percent"
                      " emergency_credit_percent credit_cap_percent"),
                _ACTOR,
                _NOTES,
                "CHECK (effective_to IS NULL OR effective_to >= effective_from)",
                "CHECK (emergency_minutes BETWEEN 15 AND 1440)",
                "CHECK (urgent_minutes BETWEEN 30 AND 4320)",
                "CHECK (routine_minutes BETWEEN 60 AND 10080)",
                "CHECK (emergency_minutes <= urgent_minutes"
                " AND urgent_minutes <= routine_minutes)",
                "CHECK (fill_credit_percent BETWEEN 0 AND 100)",
                "CHECK (on_time_credit_percent BETWEEN 0 AND 100)",
                "CHECK (emergency_credit_percent BETWEEN 0 AND 100)",
                "CHECK (credit_cap_percent BETWEEN 0 AND 100)",
            ),
            _index("sla_definitions_hospital_idx", "sla_definitions",
                   "hospital_id, effective_from, sla_id"),
            _table(
                "sla_measurements",
                _pk("measurement_id"),
                _ref("sla_id", "sla_definitions", "sla_id"),
                _HOSPITAL_REF,
                _texts("period_start period_end measured_at status"),
                _ints("orders_count required_units issued_units"),
                _optional_text("fill_rate"),
                _ints("on_time_orders late_orders pending_orders"),
                _optional_texts("on_time_rate fill_shortfall on_time_shortfall"),
                _ints("credit_minor monthly_fee_minor"),
                _ACTOR,
                _text_default("reason_codes", "[]"),
                _NOTES,
                "UNIQUE (sla_id, period_start, period_end)",
                "CHECK (period_end >= period_start)",
                "CHECK (orders_count >= 0 AND required_units >= 0)",
                "CHECK (issued_units BETWEEN 0 AND required_units)",
                "CHECK (credit_minor >= 0 AND monthly_fee_minor >= 0)",
            ),
            _index("sla_measurements_hospital_idx", "sla_measurements",
                   "hospital_id, period_start, period_end, measurement_id"),
            _table(
                "sla_measurement_urgency",
                _ref("measurement_id", "sla_measurements", "measurement_id"),
                _text("urgency"),
                _ints("orders_count required_units issued_units"),
                _optional_text("fill_rate"),
                _ints("on_time_orders late_orders pending_orders"),
                _optional_texts("on_time_rate mean_delivery_minutes"
                                " worst_delivery_minutes"),
                _composite_pk("measurement_id", "urgency"),
                "CHECK (issued_units BETWEEN 0 AND required_units)",
            ),
        ),
    ),
    (
        55,
        _migration(
            # Component QC sampling: one sampled unit with its verdict,
            # and its measurements each snapshotting the exact limits
            # and criterion they were judged against. Fractions are
            # text; a unit is sampled once, so unit_id is unique.
            _table(
                "component_qc_samples",
                _pk("sample_id"),
                _ref("unit_id", "component_units", "unit_id"),
                _texts("component_type sampled_at outcome reason_codes"),
                _ACTOR,
                _NOTES,
            ),
            "        CREATE UNIQUE INDEX component_qc_samples_unit_idx\n"
            "            ON component_qc_samples (unit_id);\n",
            _index("component_qc_samples_month_idx", "component_qc_samples",
                   "component_type, sampled_at, sample_id"),
            _table(
                "component_qc_measurements",
                _ref("sample_id", "component_qc_samples", "sample_id"),
                _texts("parameter value"),
                _flag("passed"),
                _optional_texts("lower_limit upper_limit"),
                _text("criterion"),
                _composite_pk("sample_id", "parameter"),
                "CHECK (passed IN (0, 1))",
            ),
        ),
    ),
    (
        56,
        _migration(
            # Advanced donor eligibility: one judged assessment per
            # row with its decision, earliest/reassess dates, exact
            # IRA score (fraction as text), and itemised findings.
            # The catalogue version judged under is frozen on the row.
            _table(
                "eligibility_adv_assessments",
                _pk("assessment_id"),
                _DONOR_REF,
                _texts("assessed_on decision"),
                _flags("eligible permanent"),
                _optional_texts("earliest_eligible_on reassess_on"),
                _ints("ira_score ira_max_score"),
                _texts("ira_band ira_fraction finding_codes catalogue_version"),
                _ACTOR,
                _NOTES,
                "CHECK (eligible IN (0, 1) AND permanent IN (0, 1))",
                "CHECK (ira_score BETWEEN 0 AND ira_max_score)",
                "CHECK (permanent = 0 OR earliest_eligible_on IS NULL)",
            ),
            _index("eligibility_adv_donor_idx", "eligibility_adv_assessments",
                   "donor_id, assessed_on, assessment_id"),
            _index("eligibility_adv_decision_idx", "eligibility_adv_assessments",
                   "decision, reassess_on, assessment_id"),
            _table(
                "eligibility_adv_findings",
                _ref("assessment_id", "eligibility_adv_assessments", "assessment_id"),
                _texts("code category kind"),
                _optional_texts("anchor_on eligible_on"),
                _text("detail"),
                _composite_pk("assessment_id", "code"),
            ),
            _index("eligibility_adv_finding_category_idx",
                   "eligibility_adv_findings", "category, code, assessment_id"),
        ),
    ),
    (
        57,
        _migration(
            # Hospital transfusion committee: sittings with their
            # standing agenda (JSON identifiers) and presented KPI
            # counts, and the actions a quorate sitting raises.
            _table(
                "committee_meetings",
                _pk("meeting_id"),
                _HOSPITAL_REF,
                _text("held_on"),
                "cadence_months INTEGER NOT NULL CHECK (cadence_months IN (1, 2, 3, 6))",
                _text("chair"),
                _ints("attendees quorum"),
                _text_default("agenda_items", "[]"),
                _texts("period_start period_end"),
                _ints("issued_units wasted_units crossmatched_units transfused_units"),
                _ints("transfusion_episodes single_unit_episodes"),
                _ACTOR,
                _NOTES,
                "CHECK (attendees >= 0 AND quorum >= 1)",
                "CHECK (period_start <= period_end AND period_end < held_on)",
                "CHECK (issued_units >= 0 AND wasted_units BETWEEN 0 AND issued_units)",
                "CHECK (crossmatched_units >= 0 AND transfused_units >= 0)",
                "CHECK (single_unit_episodes BETWEEN 0 AND transfusion_episodes)",
                "CHECK (transfusion_episodes <= transfused_units)",
            ),
            _index("committee_meetings_hospital_idx", "committee_meetings",
                   "hospital_id, held_on, meeting_id"),
            _table(
                "committee_actions",
                _pk("action_id"),
                _ref("meeting_id", "committee_meetings", "meeting_id"),
                _HOSPITAL_REF,
                _texts("title owner priority opened_on due_on status"),
                _optional_text("closed_on"),
                _blank_texts("closure_note"),
                _ACTOR,
                _NOTES,
                "CHECK (due_on >= opened_on)",
                "CHECK (status IN ('open', 'closed'))",
                "CHECK ((status = 'open' AND closed_on IS NULL)"
                " OR (status = 'closed' AND closed_on >= opened_on))",
            ),
            _index("committee_actions_hospital_idx", "committee_actions",
                   "hospital_id, status, due_on, action_id"),
            _index("committee_actions_meeting_idx", "committee_actions",
                   "meeting_id, due_on, action_id"),
        ),
    ),
    (
        58,
        _migration(
            # Typed donor panel: one membership row per enrolled
            # donor, freezing how extensively they were typed when
            # they joined; coverage itself is always derived live
            # from the current phenotype snapshot, never this row.
            _table(
                "donor_panel_members",
                _ref("donor_id", "donors", "donor_id"),
                _text("enrolled_on"),
                _ints("typed_count_at_enrolment negative_count_at_enrolment"),
                _ACTOR,
                _NOTES,
                _composite_pk("donor_id"),
                "CHECK (typed_count_at_enrolment BETWEEN 0 AND 16)",
                "CHECK (negative_count_at_enrolment"
                " BETWEEN 0 AND typed_count_at_enrolment)",
            ),
            _index("donor_panel_enrolled_idx", "donor_panel_members",
                   "enrolled_on, donor_id"),
        ),
    ),
    (
        59,
        _migration(
            # Plasma for fractionation: one pool of one class with its
            # exact volumes and inventory-hold end, its members (a unit
            # joins one pool ever, so unit_id is unique), one frozen
            # shipment per pool, product yields judged exactly
            # (fractions as text), and lookback cases implicating a
            # pool when a member donation later tests reactive.
            _table(
                "fractionation_pools",
                _pk("pool_id"),
                _texts("plasma_class status"),
                _ints("target_volume_ml total_volume_ml unit_count"),
                _texts("assembled_at hold_until"),
                _ACTOR,
                _NOTES,
                "CHECK (target_volume_ml > 0 AND total_volume_ml > 0)",
                "CHECK (unit_count > 0)",
            ),
            _index("fractionation_pools_status_idx", "fractionation_pools",
                   "status, hold_until, pool_id"),
            _table(
                "fractionation_pool_members",
                _ref("pool_id", "fractionation_pools", "pool_id"),
                _UNIT_REF,
                _DONATION_REF,
                _DONOR_REF,
                _int("volume_ml"),
                _text("grade"),
                _composite_pk("pool_id", "unit_id"),
                "CHECK (volume_ml > 0)",
            ),
            "        CREATE UNIQUE INDEX fractionation_members_unit_idx\n"
            "            ON fractionation_pool_members (unit_id);\n",
            _index("fractionation_members_donation_idx",
                   "fractionation_pool_members", "donation_id, pool_id"),
            _table(
                "fractionation_shipments",
                _pk("shipment_id"),
                _ref("pool_id", "fractionation_pools", "pool_id"),
                _texts("fractionator shipped_at"),
                _int("volume_ml"),
                _text("celsius"),
                _ACTOR,
                _NOTES,
                "CHECK (volume_ml > 0)",
            ),
            "        CREATE UNIQUE INDEX fractionation_shipments_pool_idx\n"
            "            ON fractionation_shipments (pool_id);\n",
            _table(
                "fractionation_yields",
                _pk("yield_id"),
                _ref("pool_id", "fractionation_pools", "pool_id"),
                _texts("product expected actual recovery standing recorded_at"),
                _ACTOR,
                _NOTES,
                "UNIQUE (pool_id, product)",
            ),
            _table(
                "fractionation_lookback_cases",
                _pk("case_id"),
                _ref("pool_id", "fractionation_pools", "pool_id"),
                _DONATION_REF,
                _DONOR_REF,
                _text("pool_status"),
                _int("implicated_volume_ml"),
                _texts("exposure_fraction opened_at"),
                _ACTOR,
                _NOTES,
                "UNIQUE (pool_id, donation_id)",
                "CHECK (implicated_volume_ml > 0)",
            ),
            _index("fractionation_lookback_donation_idx",
                   "fractionation_lookback_cases", "donation_id, case_id"),
        ),
    ),
    (
        60,
        _migration(
            # Donor centre capacity planning: one plan freezing a
            # centre's sessions, stations, staff, demand, and exact
            # yield fraction (text), plus recorded scenario deltas
            # against it. Throughput and gaps are always derived
            # from these inputs, never stored.
            _table(
                "capacity_plans",
                _pk("plan_id"),
                _text("centre_name"),
                _ints("period_days sessions session_minutes chairs beds"
                      " chair_minutes bed_minutes turnaround_minutes"
                      " nurses screeners medical_officers nurse_minutes"
                      " screener_minutes medical_officer_minutes"
                      " demand_donations"),
                _texts("yield_fraction recorded_at"),
                _ACTOR,
                _NOTES,
                "CHECK (period_days BETWEEN 1 AND 366)",
                "CHECK (sessions BETWEEN 1 AND 1464)",
                "CHECK (session_minutes BETWEEN 30 AND 960)",
                "CHECK (chairs BETWEEN 0 AND 200 AND beds BETWEEN 0 AND 200)",
                "CHECK (chairs + beds >= 1)",
                "CHECK (demand_donations >= 0)",
            ),
            _index("capacity_plans_centre_idx", "capacity_plans",
                   "centre_name, recorded_at, plan_id"),
            _table(
                "capacity_scenarios",
                _pk("scenario_id"),
                _ref("plan_id", "capacity_plans", "plan_id"),
                _ints("extra_sessions extended_minutes extra_chairs extra_beds"
                      " extra_nurses extra_screeners extra_medical_officers"),
                _text("recorded_at"),
                _ACTOR,
                _NOTES,
                "CHECK (extra_sessions >= 0 AND extended_minutes >= 0)",
                "CHECK (extra_chairs >= 0 AND extra_beds >= 0)",
                "CHECK (extra_nurses >= 0 AND extra_screeners >= 0"
                " AND extra_medical_officers >= 0)",
            ),
            _index("capacity_scenarios_plan_idx", "capacity_scenarios",
                   "plan_id, recorded_at, scenario_id"),
        ),
    ),
    (
        61,
        _migration(
            # Blood shortage playbook: one assessment freezing a
            # stock cell's issuable units, exact daily use (fraction
            # text), and the raw/effective alert levels hysteresis
            # decided; cover and gaps derive live. Actions record
            # the prescribed response, hospital-facing kinds carrying
            # hospital/channel/acknowledged as the communication log.
            _table(
                "shortage_assessments",
                _pk("assessment_id"),
                _texts("site_name component_type blood_group"),
                _int("available_units"),
                _texts("daily_use previous_level raw_level level recorded_at"),
                _ACTOR,
                _NOTES,
                "CHECK (available_units BETWEEN 0 AND 1000000)",
                "CHECK (raw_level IN ('green', 'amber', 'red'))",
                "CHECK (level IN ('green', 'amber', 'red'))",
                "CHECK (previous_level IN ('', 'green', 'amber', 'red'))",
            ),
            _index("shortage_assessments_cell_idx", "shortage_assessments",
                   "site_name, component_type, blood_group, recorded_at, assessment_id"),
            _table(
                "shortage_actions",
                _pk("action_id"),
                _ref("assessment_id", "shortage_assessments", "assessment_id"),
                _text("kind"),
                _int("units"),
                _blank_texts("hospital_name channel"),
                _flag("acknowledged"),
                _text("recorded_at"),
                _ACTOR,
                _NOTES,
                "CHECK (units BETWEEN 0 AND 1000000)",
                "CHECK (acknowledged IN (0, 1))",
            ),
            _index("shortage_actions_assessment_idx", "shortage_actions",
                   "assessment_id, recorded_at, action_id"),
        ),
    ),
    (
        62,
        _migration(
            # Targeted donor recall campaigns: one campaign freezing
            # its segment rule (group, antigen-negative set as JSON,
            # lapsed window), channel mix, target, capacity, budget,
            # and stop thresholds (response floor as exact fraction
            # text), plus one funnel outcome row per campaign day.
            # Conversion, cost, pacing, and stop verdicts are derived.
            _table(
                "recall_campaigns",
                _pk("campaign_id"),
                _texts("name blood_group required_antigens"),
                _ints("lapsed_min_days lapsed_max_days segment_size"
                      " target_usable_units daily_booking_capacity duration_days"
                      " budget_minor max_cost_per_usable_minor"
                      " sms_contacts email_contacts phone_contacts letter_contacts"
                      " sms_cost_minor email_cost_minor phone_cost_minor"
                      " letter_cost_minor"),
                _texts("min_response_rate recorded_at"),
                _ACTOR,
                _NOTES,
                "CHECK (lapsed_min_days >= 1 AND lapsed_max_days >= lapsed_min_days)",
                "CHECK (segment_size >= 1 AND target_usable_units >= 1)",
                "CHECK (target_usable_units <= segment_size)",
                "CHECK (daily_booking_capacity >= 1 AND duration_days >= 1)",
                "CHECK (budget_minor >= 0 AND max_cost_per_usable_minor >= 1)",
                "CHECK (sms_contacts + email_contacts + phone_contacts"
                " + letter_contacts = segment_size)",
            ),
            _index("recall_campaigns_group_idx", "recall_campaigns",
                   "blood_group, recorded_at, campaign_id"),
            _table(
                "recall_campaign_outcomes",
                _pk("outcome_id"),
                _ref("campaign_id", "recall_campaigns", "campaign_id"),
                _ints("day_index contacted responses bookings donations"
                      " usable_units spend_minor"),
                _text("recorded_at"),
                _ACTOR,
                _NOTES,
                "UNIQUE (campaign_id, day_index)",
                "CHECK (day_index >= 1 AND spend_minor >= 0)",
                "CHECK (contacted >= responses AND responses >= bookings"
                " AND bookings >= donations AND donations >= usable_units"
                " AND usable_units >= 0)",
            ),
            _index("recall_outcomes_campaign_idx", "recall_campaign_outcomes",
                   "campaign_id, day_index, outcome_id"),
        ),
    ),
    (
        63,
        _migration(
            # Transfusion threshold decisions: frozen inputs only
            # (measurement exact as integer/Fraction text, units,
            # reassessment, override reason + justification); the
            # appropriateness verdict derives live from policy.
            _table(
                "threshold_decisions",
                _pk("decision_id"),
                _texts("patient_ref component_type context"),
                "hb_g_l INTEGER",
                "platelet_count INTEGER",
                _optional_texts("inr fibrinogen_g_l"),
                "weight_grams INTEGER",
                _int("units_given"),
                _flag("reassessed_between_units"),
                _text("override_reason"),
                _blank_texts("override_justification"),
                _texts("decided_at recorded_by"),
                _NOTES,
                "CHECK (units_given >= 0)",
                "CHECK (reassessed_between_units IN (0, 1))",
            ),
            _index("threshold_decisions_patient_idx", "threshold_decisions",
                   "patient_ref, decided_at, decision_id"),
            _index("threshold_decisions_component_idx", "threshold_decisions",
                   "component_type, decided_at, decision_id"),
        ),
    ),
    (
        64,
        _migration(
            # Donor session site evaluations: one row freezing the
            # venue measures, yield history, spend, and thresholds an
            # evaluation was judged under (minimum score as exact
            # fraction text). Scores, cost per donation, the
            # keep/relocate/drop recommendation, and trial verdict
            # are derived live, never stored.
            _table(
                "site_evaluations",
                _pk("evaluation_id"),
                _texts("site_id site_name kind"),
                _ints("access_minutes target_access_minutes space_sqm"
                      " required_space_sqm available_power_kw required_power_kw"),
                _flag("backup_power"),
                _ints("parking_spaces required_parking_spaces"
                      " catchment_population target_catchment_population"
                      " donation_stations sessions_held attendees donations"
                      " usable_units total_cost_minor sessions_per_year"
                      " target_donations_per_session"
                      " max_cost_per_donation_minor"),
                _texts("min_overall_score recorded_at"),
                _ACTOR,
                _NOTES,
                "CHECK (kind IN ('established', 'trial'))",
                "CHECK (backup_power IN (0, 1))",
                "CHECK (sessions_held >= 1 AND sessions_per_year >= 1)",
                "CHECK (attendees >= donations AND donations >= usable_units"
                " AND usable_units >= 0)",
                "CHECK (total_cost_minor >= 0"
                " AND max_cost_per_donation_minor >= 1)",
                "CHECK (donation_stations >= 1 AND required_power_kw >= 1)",
            ),
            _index("site_evaluations_site_idx", "site_evaluations",
                   "site_id, recorded_at, evaluation_id"),
            _index("site_evaluations_kind_idx", "site_evaluations",
                   "kind, recorded_at, evaluation_id"),
        ),
    ),
    (
        65,
        _migration(
            # Donor consent: one row per grant of one scope on one
            # form version (expiry frozen as granted, status derived
            # live), and one row per withdrawal naming its grant.
            # Coverage, suspension, and re-consent triggers derive
            # from these rows and the form catalogue, never stored.
            _table(
                "consent_grants",
                _pk("grant_id"),
                _DONOR_REF,
                _text("scope"),
                _int("form_version"),
                _texts("method granted_on expires_on"),
                _ACTOR,
                _NOTES,
                "CHECK (scope IN ('donation', 'testing', 'research',"
                " 'contact_email', 'contact_sms', 'contact_phone',"
                " 'contact_post', 'data_sharing'))",
                "CHECK (method IN ('in_person', 'paper', 'online', 'phone'))",
                "CHECK (form_version >= 1 AND expires_on > granted_on)",
            ),
            _index("consent_grants_donor_idx", "consent_grants",
                   "donor_id, scope, granted_on, grant_id"),
            _table(
                "consent_withdrawals",
                _pk("withdrawal_id"),
                _ref("grant_id", "consent_grants", "grant_id"),
                _DONOR_REF,
                _texts("scope withdrawn_on reason"),
                _ACTOR,
                _NOTES,
                "UNIQUE (grant_id)",
                "CHECK (scope IN ('donation', 'testing', 'research',"
                " 'contact_email', 'contact_sms', 'contact_phone',"
                " 'contact_post', 'data_sharing'))",
            ),
            _index("consent_withdrawals_donor_idx", "consent_withdrawals",
                   "donor_id, withdrawn_on, withdrawal_id"),
        ),
    ),
    (
        66,
        _migration(
            # Remote blood fridge issue: each issue freezes the
            # fridge stock snapshot it was judged against (par counts,
            # exact temperature fractions as text, monitoring and
            # wastage counts), so par standing, excursion quarantine,
            # allocation, eligibility, and replenishment all derive
            # live from frozen inputs and are never stored.
            _table(
                "remote_fridge_stock",
                _pk("stock_id"),
                _texts("fridge_id site_name component_type"),
                _ints("o_neg_on_hand o_neg_par o_pos_on_hand o_pos_par"
                      " a_neg_on_hand a_neg_par a_pos_on_hand a_pos_par"
                      " expiring_within_48h units_received expired_wasted"
                      " temperature_wasted damaged_wasted"),
                _texts("current_temperature_celsius min_temperature_celsius"
                       " max_temperature_celsius"),
                _ints("minutes_out_of_band longest_excursion_minutes"
                      " readings_expected readings_recorded"),
                _flag("alarm_acknowledged"),
                _texts("expected_daily_use recorded_at recorded_by"),
                "CHECK (component_type IN ('red_cells', 'whole_blood'))",
                "CHECK (o_neg_par >= 1 AND o_pos_par >= 1"
                " AND a_neg_par >= 1 AND a_pos_par >= 1)",
                "CHECK (o_neg_on_hand >= 0 AND o_pos_on_hand >= 0"
                " AND a_neg_on_hand >= 0 AND a_pos_on_hand >= 0)",
                "CHECK (expired_wasted + temperature_wasted"
                " + damaged_wasted <= units_received)",
                "CHECK (readings_expected >= 1"
                " AND readings_recorded BETWEEN 0 AND readings_expected)",
                "CHECK (longest_excursion_minutes"
                " BETWEEN 0 AND minutes_out_of_band)",
                "CHECK (alarm_acknowledged IN (0, 1))",
            ),
            _index("remote_stock_fridge_idx", "remote_fridge_stock",
                   "fridge_id, recorded_at, stock_id"),
            _table(
                "remote_issues",
                _pk("issue_id"),
                _ref("stock_id", "remote_fridge_stock", "stock_id"),
                _texts("patient_ref patient_group"),
                _int("units_requested"),
                _flags("antibody_screen_negative patient_group_confirmed"
                       " historical_antibody"),
                _ints("sample_age_minutes shortest_unit_expiry_hours"),
                _flag("emergency_override"),
                _text("issued_at"),
                _ACTOR,
                _NOTES,
                "CHECK (units_requested BETWEEN 1 AND 20)",
                "CHECK (sample_age_minutes >= 0"
                " AND shortest_unit_expiry_hours >= 0)",
                "CHECK (antibody_screen_negative IN (0, 1)"
                " AND patient_group_confirmed IN (0, 1)"
                " AND historical_antibody IN (0, 1)"
                " AND emergency_override IN (0, 1))",
            ),
            _index("remote_issues_stock_idx", "remote_issues",
                   "stock_id, issued_at, issue_id"),
            _index("remote_issues_patient_idx", "remote_issues",
                   "patient_ref, issued_at, issue_id"),
        ),
    ),
)
