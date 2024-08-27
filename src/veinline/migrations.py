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

MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        1,
        """
        CREATE TABLE donors (
            donor_id TEXT PRIMARY KEY,
            full_name TEXT NOT NULL,
            blood_group TEXT NOT NULL,
            date_of_birth TEXT NOT NULL,
            sex TEXT NOT NULL,
            weight_kg REAL,
            contact TEXT NOT NULL DEFAULT '',
            deferred_until TEXT,
            deferral_reason TEXT NOT NULL DEFAULT '',
            permanently_deferred INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE audit_log (
            audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
            occurred_at TEXT NOT NULL,
            actor TEXT NOT NULL,
            action TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            detail TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX audit_entity_idx ON audit_log (entity_type, entity_id);
        """,
    ),
    (
        2,
        """
        CREATE TABLE collection_sessions (
            session_id TEXT PRIMARY KEY,
            site_name TEXT NOT NULL,
            session_date TEXT NOT NULL,
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL,
            capacity INTEGER NOT NULL CHECK (capacity > 0),
            status TEXT NOT NULL DEFAULT 'planned',
            lead_actor TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE donor_assessments (
            assessment_id TEXT PRIMARY KEY,
            donor_id TEXT NOT NULL REFERENCES donors (donor_id),
            assessed_on TEXT NOT NULL,
            donation_kind TEXT NOT NULL,
            haemoglobin_g_l INTEGER,
            eligible INTEGER NOT NULL,
            reason_codes TEXT NOT NULL DEFAULT '[]',
            reassess_on TEXT,
            actor TEXT NOT NULL
        );
        CREATE INDEX assessments_donor_idx
            ON donor_assessments (donor_id, assessed_on);
        CREATE TABLE donor_deferrals (
            deferral_id TEXT PRIMARY KEY,
            donor_id TEXT NOT NULL REFERENCES donors (donor_id),
            kind TEXT NOT NULL,
            deferred_until TEXT,
            reason TEXT NOT NULL,
            recorded_on TEXT NOT NULL,
            actor TEXT NOT NULL,
            lifted_on TEXT,
            lifted_by TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX deferrals_donor_idx ON donor_deferrals (donor_id, recorded_on);
        CREATE TABLE donations (
            donation_id TEXT PRIMARY KEY,
            donor_id TEXT NOT NULL REFERENCES donors (donor_id),
            session_id TEXT REFERENCES collection_sessions (session_id),
            donation_type TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'collected',
            blood_group TEXT NOT NULL,
            collected_at TEXT NOT NULL,
            volume_ml INTEGER NOT NULL CHECK (volume_ml > 0),
            haemoglobin_g_l INTEGER,
            eligibility_reason_codes TEXT NOT NULL DEFAULT '[]',
            label_check TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX donations_donor_idx ON donations (donor_id, collected_at);
        CREATE INDEX donations_status_idx ON donations (status, collected_at);
        CREATE TABLE donor_reactions (
            reaction_id TEXT PRIMARY KEY,
            donor_id TEXT NOT NULL REFERENCES donors (donor_id),
            donation_id TEXT REFERENCES donations (donation_id),
            reaction_type TEXT NOT NULL,
            severity TEXT NOT NULL,
            occurred_at TEXT NOT NULL,
            symptoms TEXT NOT NULL DEFAULT '',
            treatment TEXT NOT NULL DEFAULT '',
            resolved_at TEXT,
            follow_up_required INTEGER NOT NULL DEFAULT 0,
            follow_up_notes TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX reactions_donor_idx ON donor_reactions (donor_id, occurred_at);
        """,
    ),
    (
        3,
        """
        CREATE TABLE component_units (
            unit_id TEXT PRIMARY KEY,
            donation_id TEXT REFERENCES donations (donation_id),
            parent_unit_id TEXT REFERENCES component_units (unit_id),
            component_type TEXT NOT NULL,
            blood_group TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'quarantined',
            volume_ml INTEGER NOT NULL CHECK (volume_ml > 0),
            collected_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            location_id TEXT REFERENCES storage_locations (location_id),
            discard_reason TEXT NOT NULL DEFAULT '',
            irradiated_at TEXT,
            washed_at TEXT,
            frozen_at TEXT,
            thawed_at TEXT,
            notes TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX component_units_stock_idx
            ON component_units (status, component_type, blood_group, expires_at);
        CREATE INDEX component_units_donation_idx ON component_units (donation_id);
        CREATE INDEX component_units_location_idx ON component_units (location_id);
        CREATE TABLE component_parents (
            child_unit_id TEXT NOT NULL REFERENCES component_units (unit_id),
            parent_unit_id TEXT NOT NULL REFERENCES component_units (unit_id),
            relation TEXT NOT NULL,
            PRIMARY KEY (child_unit_id, parent_unit_id, relation)
        );
        CREATE INDEX component_parents_parent_idx
            ON component_parents (parent_unit_id);
        """,
    ),
    (
        4,
        """
        CREATE TABLE test_results (
            result_id TEXT PRIMARY KEY,
            donation_id TEXT NOT NULL REFERENCES donations (donation_id),
            test_code TEXT NOT NULL,
            stage TEXT NOT NULL,
            result TEXT NOT NULL,
            confirmed_group TEXT,
            detail TEXT NOT NULL DEFAULT '',
            performed_at TEXT NOT NULL,
            performed_by TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX test_results_donation_idx
            ON test_results (donation_id, test_code, stage);
        CREATE TABLE lookback_cases (
            case_id TEXT PRIMARY KEY,
            donor_id TEXT NOT NULL REFERENCES donors (donor_id),
            trigger_donation_id TEXT NOT NULL REFERENCES donations (donation_id),
            prior_donation_id TEXT NOT NULL REFERENCES donations (donation_id),
            test_code TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL,
            resolved_at TEXT,
            resolution_notes TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX lookback_donor_idx ON lookback_cases (donor_id, status);
        CREATE TABLE donor_antibodies (
            donor_id TEXT NOT NULL REFERENCES donors (donor_id),
            specificity TEXT NOT NULL,
            identified_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (donor_id, specificity)
        );
        """,
    ),
    (
        5,
        """
        CREATE TABLE storage_locations (
            location_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            kind TEXT NOT NULL,
            temp_min_celsius REAL NOT NULL,
            temp_max_celsius REAL NOT NULL,
            capacity_units INTEGER NOT NULL CHECK (capacity_units > 0),
            status TEXT NOT NULL DEFAULT 'active',
            notes TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE component_movements (
            movement_id TEXT PRIMARY KEY,
            unit_id TEXT NOT NULL REFERENCES component_units (unit_id),
            from_location_id TEXT REFERENCES storage_locations (location_id),
            to_location_id TEXT REFERENCES storage_locations (location_id),
            moved_at TEXT NOT NULL,
            actor TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX movements_unit_idx ON component_movements (unit_id, moved_at);
        CREATE TABLE temperature_readings (
            reading_id TEXT PRIMARY KEY,
            location_id TEXT NOT NULL REFERENCES storage_locations (location_id),
            recorded_at TEXT NOT NULL,
            celsius REAL NOT NULL,
            actor TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX temperature_location_idx
            ON temperature_readings (location_id, recorded_at);
        CREATE TABLE stock_targets (
            component_type TEXT NOT NULL,
            blood_group TEXT NOT NULL,
            target_units INTEGER NOT NULL CHECK (target_units >= 0),
            PRIMARY KEY (component_type, blood_group)
        );
        """,
    ),
    (
        6,
        """
        CREATE TABLE hospitals (
            hospital_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            contact TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE hospital_orders (
            order_id TEXT PRIMARY KEY,
            hospital_id TEXT NOT NULL REFERENCES hospitals (hospital_id),
            status TEXT NOT NULL DEFAULT 'placed',
            urgency TEXT NOT NULL,
            placed_at TEXT NOT NULL,
            required_by TEXT NOT NULL,
            placed_by TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX orders_hospital_idx ON hospital_orders (hospital_id, placed_at);
        CREATE INDEX orders_status_idx ON hospital_orders (status, required_by);
        CREATE TABLE order_lines (
            line_id TEXT PRIMARY KEY,
            order_id TEXT NOT NULL REFERENCES hospital_orders (order_id),
            component_type TEXT NOT NULL,
            patient_group TEXT NOT NULL,
            patient_ref TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            required_by TEXT NOT NULL,
            antibody_screen_negative INTEGER NOT NULL DEFAULT 0,
            patient_group_confirmed INTEGER NOT NULL DEFAULT 0,
            required_antigens TEXT NOT NULL DEFAULT '[]',
            irradiated_required INTEGER NOT NULL DEFAULT 0,
            washed_required INTEGER NOT NULL DEFAULT 0,
            notes TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX order_lines_order_idx ON order_lines (order_id, line_id);
        CREATE INDEX order_lines_patient_idx ON order_lines (patient_ref, required_by);
        """,
    ),
    (
        7,
        """
        CREATE TABLE allocations (
            allocation_id TEXT PRIMARY KEY,
            line_id TEXT NOT NULL REFERENCES order_lines (line_id),
            order_id TEXT NOT NULL REFERENCES hospital_orders (order_id),
            unit_id TEXT NOT NULL REFERENCES component_units (unit_id),
            status TEXT NOT NULL DEFAULT 'reserved',
            exact_group INTEGER NOT NULL,
            allocated_at TEXT NOT NULL,
            reservation_expires_at TEXT NOT NULL,
            allocated_by TEXT NOT NULL,
            released_at TEXT,
            release_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX allocations_line_idx ON allocations (line_id, status);
        CREATE INDEX allocations_unit_idx ON allocations (unit_id, status);
        CREATE INDEX allocations_expiry_idx
            ON allocations (status, reservation_expires_at);
        CREATE TABLE unit_antigen_results (
            unit_id TEXT NOT NULL REFERENCES component_units (unit_id),
            antigen TEXT NOT NULL,
            negative INTEGER NOT NULL,
            tested_at TEXT NOT NULL,
            tested_by TEXT NOT NULL,
            PRIMARY KEY (unit_id, antigen)
        );
        CREATE TABLE crossmatches (
            crossmatch_id TEXT PRIMARY KEY,
            allocation_id TEXT NOT NULL REFERENCES allocations (allocation_id),
            unit_id TEXT NOT NULL REFERENCES component_units (unit_id),
            patient_ref TEXT NOT NULL,
            method TEXT NOT NULL,
            result TEXT NOT NULL,
            performed_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            performed_by TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX crossmatches_allocation_idx
            ON crossmatches (allocation_id, performed_at);
        """,
    ),
    (
        8,
        """
        CREATE TABLE issues (
            issue_id TEXT PRIMARY KEY,
            order_id TEXT NOT NULL REFERENCES hospital_orders (order_id),
            hospital_id TEXT NOT NULL REFERENCES hospitals (hospital_id),
            issued_at TEXT NOT NULL,
            issued_by TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX issues_order_idx ON issues (order_id, issued_at);
        CREATE TABLE issue_units (
            issue_id TEXT NOT NULL REFERENCES issues (issue_id),
            allocation_id TEXT NOT NULL UNIQUE REFERENCES allocations (allocation_id),
            unit_id TEXT NOT NULL REFERENCES component_units (unit_id),
            line_id TEXT NOT NULL REFERENCES order_lines (line_id),
            PRIMARY KEY (issue_id, allocation_id)
        );
        CREATE TABLE shipments (
            shipment_id TEXT PRIMARY KEY,
            issue_id TEXT NOT NULL REFERENCES issues (issue_id),
            hospital_id TEXT NOT NULL REFERENCES hospitals (hospital_id),
            box_location_id TEXT NOT NULL REFERENCES storage_locations (location_id),
            status TEXT NOT NULL DEFAULT 'packed',
            packed_at TEXT NOT NULL,
            dispatched_at TEXT,
            delivered_at TEXT,
            received_by TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX shipments_issue_idx ON shipments (issue_id, status);
        CREATE TABLE shipment_units (
            shipment_id TEXT NOT NULL REFERENCES shipments (shipment_id),
            unit_id TEXT NOT NULL REFERENCES component_units (unit_id),
            PRIMARY KEY (shipment_id, unit_id)
        );
        CREATE TABLE custody_events (
            event_id TEXT PRIMARY KEY,
            shipment_id TEXT NOT NULL REFERENCES shipments (shipment_id),
            kind TEXT NOT NULL,
            occurred_at TEXT NOT NULL,
            actor TEXT NOT NULL,
            handed_to TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX custody_shipment_idx ON custody_events (shipment_id, occurred_at);
        CREATE TABLE shipment_temperatures (
            reading_id TEXT PRIMARY KEY,
            shipment_id TEXT NOT NULL REFERENCES shipments (shipment_id),
            observed_at TEXT NOT NULL,
            celsius REAL NOT NULL,
            actor TEXT NOT NULL
        );
        CREATE INDEX shipment_temperatures_idx
            ON shipment_temperatures (shipment_id, observed_at);
        CREATE TABLE unit_returns (
            return_id TEXT PRIMARY KEY,
            unit_id TEXT NOT NULL REFERENCES component_units (unit_id),
            allocation_id TEXT NOT NULL REFERENCES allocations (allocation_id),
            hospital_id TEXT NOT NULL REFERENCES hospitals (hospital_id),
            issued_at TEXT NOT NULL,
            returned_at TEXT NOT NULL,
            seal_intact INTEGER NOT NULL,
            minimum_celsius REAL,
            maximum_celsius REAL,
            outcome TEXT NOT NULL,
            reason_code TEXT NOT NULL,
            detail TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending_release',
            received_by TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX unit_returns_unit_idx ON unit_returns (unit_id, returned_at);
        """,
    ),
)
