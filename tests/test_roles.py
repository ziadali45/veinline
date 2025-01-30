"""Operator registry, bootstrap rule, and the permission matrix."""

from __future__ import annotations

import pytest

from conftest import refused
from veinline.roles import (
    Operator,
    OperatorStore,
    Role,
    enforce_cli_mutation,
    is_mutation,
    minimum_role,
    registry_active,
    require_permission,
)
from veinline.store import Store


@pytest.fixture()
def operators(store: Store) -> OperatorStore:
    operators = OperatorStore(store)
    operators.add_operator(Operator("admin-1", Role.ADMIN), actor="admin-1")
    operators.add_operator(Operator("nurse-1", Role.OPERATOR), actor="admin-1")
    operators.add_operator(Operator("auditor-1", Role.VIEWER), actor="admin-1")
    return operators


def test_first_operator_must_be_admin(store: Store) -> None:
    operators = OperatorStore(store)
    assert not registry_active(store)
    refused("first_operator_must_be_admin",
            lambda: operators.add_operator(Operator("nurse-1", Role.OPERATOR), actor="nurse-1"))
    assert not registry_active(store)
    added = operators.add_operator(Operator(" admin-1 ", Role.ADMIN), actor="bootstrap")
    assert added == Operator("admin-1", Role.ADMIN, active=True)
    assert registry_active(store)
    trail = store.audit_trail("operator", "admin-1")
    assert trail[0]["actor"] == "bootstrap" and trail[0]["action"] == "operator.add"


def test_blank_and_duplicate_operators_refused(operators: OperatorStore, store: Store) -> None:
    refused("blank_operator",
            lambda: operators.add_operator(Operator("  ", Role.VIEWER), actor="admin-1"))
    refused("duplicate_operator",
            lambda: operators.add_operator(Operator("nurse-1", Role.ADMIN), actor="admin-1"))
    assert [op.actor for op in operators.list_operators()] == ["admin-1", "auditor-1", "nurse-1"]


def test_only_admin_manages_registry(operators: OperatorStore, store: Store) -> None:
    refused("permission_denied",
            lambda: operators.add_operator(Operator("nurse-2", Role.OPERATOR), actor="nurse-1"))
    refused("permission_denied", lambda: operators.deactivate_operator("nurse-1", actor="ghost"))
    refused("operator_not_found",
            lambda: operators.deactivate_operator("ghost", actor="admin-1"))


def test_deactivate_rules(operators: OperatorStore, store: Store) -> None:
    refused("last_admin", lambda: operators.deactivate_operator("admin-1", actor="admin-1"))
    gone = operators.deactivate_operator("nurse-1", actor="admin-1")
    assert not gone.active
    refused("operator_inactive",
            lambda: operators.deactivate_operator("nurse-1", actor="admin-1"))
    operators.add_operator(Operator("admin-2", Role.ADMIN), actor="admin-1")
    assert not operators.deactivate_operator("admin-1", actor="admin-2").active
    # A deactivated name is never reused.
    refused("duplicate_operator",
            lambda: operators.add_operator(Operator("admin-1", Role.VIEWER), actor="admin-2"))


@pytest.mark.parametrize(("area", "minimum"), [
    ("donor", Role.OPERATOR), ("order", Role.OPERATOR), ("quality", Role.OPERATOR),
    ("backup", Role.ADMIN), ("data", Role.ADMIN), ("operator", Role.ADMIN),
])
def test_minimum_role_by_area(area: str, minimum: Role) -> None:
    assert minimum_role(area) is minimum


@pytest.mark.parametrize(("actor", "area", "allowed"), [
    ("admin-1", "donor", True), ("admin-1", "backup", True), ("admin-1", "data", True),
    ("nurse-1", "donor", True), ("nurse-1", "backup", False), ("nurse-1", "operator", False),
    ("auditor-1", "donor", False), ("auditor-1", "backup", False),
    ("ghost", "donor", False), ("", "donor", True),  # blank is the mutation's own refusal
])
def test_permission_matrix(operators: OperatorStore, store: Store, actor: str,
                           area: str, allowed: bool) -> None:
    if allowed:
        require_permission(store, actor, area)
    else:
        refused("permission_denied", lambda: require_permission(store, actor, area))


def test_empty_registry_enforces_nothing(store: Store) -> None:
    assert require_permission(store, "anyone", "backup") is None
    enforce_cli_mutation(store, "donor", ["add"], "anyone")


def test_inactive_operator_denied_and_reads_unchecked(
        operators: OperatorStore, store: Store) -> None:
    operators.deactivate_operator("nurse-1", actor="admin-1")
    refused("permission_denied", lambda: require_permission(store, "nurse-1", "donor"))
    enforce_cli_mutation(store, "donor", ["list"], "auditor-1")
    enforce_cli_mutation(store, "test", ["lookback", "list"], "auditor-1")
    refused("permission_denied",
            lambda: enforce_cli_mutation(store, "test", ["lookback", "resolve"], "auditor-1"))


@pytest.mark.parametrize(("verbs", "mutation"), [
    (["add"], True), (["list"], False), (["show"], False), (["verify"], False),
    (["export"], True), (["import"], True), (["create"], True), (["restore"], True),
    (["unit"], False), (["status"], True), (["location-status"], True),
    (["lots"], False), (["low-stock"], False), (["issue"], True), (["receive"], True),
])
def test_mutation_classification(verbs: list[str], mutation: bool) -> None:
    assert is_mutation(verbs) is mutation
