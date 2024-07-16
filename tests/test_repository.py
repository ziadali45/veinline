"""The repository helpers refuse identifiers outside the allowlist."""

from __future__ import annotations

import pytest

from conftest import raises_code
from veinline.repository import fetch, insert, page, require_new, update
from veinline.store import Store


@pytest.mark.parametrize(
    "call",
    [
        lambda store: fetch(store, "donors; DROP TABLE donors", "D-1", "x"),
        lambda store: require_new(store, "audit_log", "1", "x"),
        lambda store: insert(store, "donations", {"donation_id) VALUES (1": "x"}),
        lambda store: update(store, "donations", "DON-1", {"status = 'x' --": "y"}),
        lambda store: page(store, "donations", [], "collected_at; DROP TABLE donations", (10, 0)),
        lambda store: page(store, "donations", [], "collected_at SIDEWAYS", (10, 0)),
    ],
)
def test_identifiers_outside_allowlist_fail_typed(store: Store, call: object) -> None:
    with raises_code("storage_error"):
        call(store)  # type: ignore[operator]
