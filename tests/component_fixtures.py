"""Shared component-area fixtures, loaded via pytest_plugins."""

from __future__ import annotations

import pytest

from component_helpers import derive_whole_blood
from veinline.component_lifecycle import ComponentLifecycle
from veinline.component_store import ComponentStore
from veinline.components import Units
from veinline.store import Store


@pytest.fixture()
def preparation(store: Store) -> ComponentStore:
    return ComponentStore(store)


@pytest.fixture()
def lifecycle(store: Store) -> ComponentLifecycle:
    return ComponentLifecycle(store)


@pytest.fixture()
def derived(store: Store) -> Units:
    return derive_whole_blood(store)
