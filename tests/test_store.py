import stat
from datetime import date
from pathlib import Path

import pytest

from veinline.blood import BloodGroup
from veinline.donors import Donor, Sex
from veinline.errors import ConflictError, NotFoundError, ValidationError
from veinline.store import Store

TODAY = date(2026, 12, 24)


def make_donor(donor_id: str = "D-1", group: BloodGroup = BloodGroup.O_NEG) -> Donor:
    return Donor(
        donor_id=donor_id,
        full_name="Ada Example",
        blood_group=group,
        date_of_birth=date(1990, 4, 2),
        sex=Sex.FEMALE,
        weight_kg=68.0,
    )


@pytest.fixture()
def store(tmp_path: Path) -> Store:
    with Store(tmp_path / "service.db") as opened:
        yield opened


def test_database_created_owner_only(tmp_path: Path) -> None:
    path = tmp_path / "service.db"
    with Store(path):
        pass
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_add_get_list_round_trip(store: Store) -> None:
    store.add_donor(make_donor(), actor="nurse-1", today=TODAY)
    store.add_donor(make_donor("D-2", BloodGroup.A_POS), actor="nurse-1", today=TODAY)
    assert store.count_donors() == 2
    assert store.get_donor("D-1").blood_group is BloodGroup.O_NEG
    only_o = store.list_donors(blood_group=BloodGroup.O_NEG)
    assert [donor.donor_id for donor in only_o] == ["D-1"]


def test_duplicate_donor_is_a_conflict(store: Store) -> None:
    store.add_donor(make_donor(), actor="nurse-1", today=TODAY)
    with pytest.raises(ConflictError) as caught:
        store.add_donor(make_donor(), actor="nurse-1", today=TODAY)
    assert caught.value.code == "duplicate_donor"
    assert store.count_donors() == 1


def test_blank_actor_is_refused(store: Store) -> None:
    with pytest.raises(ValidationError):
        store.add_donor(make_donor(), actor="  ", today=TODAY)
    assert store.count_donors() == 0


def test_missing_donor_is_not_found(store: Store) -> None:
    with pytest.raises(NotFoundError):
        store.get_donor("D-404")


def test_mutation_and_audit_commit_together(store: Store) -> None:
    store.add_donor(make_donor(), actor="nurse-1", today=TODAY)
    trail = store.audit_trail("donor", "D-1")
    assert len(trail) == 1
    assert trail[0]["actor"] == "nurse-1"
    assert trail[0]["action"] == "donor.add"


def test_failed_transaction_rolls_back_audit(store: Store) -> None:
    with pytest.raises(RuntimeError), store.transaction():
        store.add_donor(make_donor(), actor="nurse-1", today=TODAY)
        raise RuntimeError("simulated failure after write")
    assert store.count_donors() == 0
    assert store.audit_trail("donor", "D-1") == ()
