"""Factories for cord blood / stem cell registry tests."""

from __future__ import annotations

from dataclasses import replace

from conftest import NOW
from veinline.blood import BloodGroup
from veinline.stemcell import CordUnit, HlaTyping, ProcessingStatus

# The recipient most search tests type against; a unit built with the
# same alleles is an exact 6/6 match for them.
RECIPIENT_HLA = HlaTyping(a=("A*02:01", "A*03:01"), b=("B*07:02", "B*44:02"),
                          dr=("DRB1*04:01", "DRB1*15:01"))

def make_unit(unit_id: str = "CB-1", **changes: object) -> CordUnit:
    """A cryopreserved, available 6/6 unit for RECIPIENT_HLA by default.

    Counts are comfortably adequate for a 20 kg recipient (TNC
    60M/kg, CD34 300k/kg); dose tests override them to the boundary.
    The cryo position defaults per unit so several units can share a
    tank in one store without colliding.
    """
    base = CordUnit(
        unit_id=unit_id, collected_at=NOW, collection_site="City Maternity",
        volume_ml=95, total_nucleated_cells=1_200_000_000, cd34_cells=6_000_000,
        hla_a_one="A*02:01", hla_a_two="A*03:01", hla_b_one="B*07:02",
        hla_b_two="B*44:02", hla_dr_one="DRB1*04:01", hla_dr_two="DRB1*15:01",
        blood_group=BloodGroup.O_POS, cryo_tank="TANK-1",
        cryo_position=f"POS-{unit_id}")
    return replace(base, **changes)  # type: ignore[arg-type]


def make_unbanked(unit_id: str = "CB-1",
                  status: ProcessingStatus = ProcessingStatus.COLLECTED) -> CordUnit:
    """A unit still in processing: no tank position, never searchable."""
    return make_unit(unit_id, processing_status=status, cryo_tank=None, cryo_position=None)
