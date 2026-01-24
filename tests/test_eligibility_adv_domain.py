"""Advanced eligibility domain: exact windows and scoring."""

from datetime import date

import pytest

from conftest import refused
from veinline import eligibility_adv as adv

ON = date(2026, 12, 24)

def test_medication_catalogue_exact_windows() -> None:
    assert len(adv.MEDICATIONS) == 20
    windows = {med.code: med.washout_days for med in adv.MEDICATIONS}
    assert windows["isotretinoin"] == 30 and windows["dutasteride"] == 180
    assert windows["acitretin"] == 1095 and windows["etretinate"] is None
    assert windows["apixaban"] == 3 and windows["clopidogrel"] == 14
    assert adv.medication_by_code("Warfarin").washout_days == 7
    assert [med.code for med in adv.medications_in_category("antiplatelet")] == [
        "clopidogrel", "prasugrel", "ticagrelor", "aspirin", "ibuprofen"]
    refused("unknown_medication", lambda: adv.medication_by_code("caffeine"))
    refused("unknown_medication_category",
            lambda: adv.medications_in_category("vitamin"))


def test_medication_findings_boundaries() -> None:
    use = adv.MedicationUseAdv("isotretinoin", date(2026, 11, 25))
    finding = adv.medication_findings((use,), on=ON)[0]
    assert finding.code == "medication_isotretinoin"
    assert finding.kind is adv.FindingKind.TEMPORARY
    assert finding.eligible_on == date(2026, 12, 25)
    # On the eligible date itself the window has cleared.
    assert adv.medication_findings((use,), on=date(2026, 12, 25)) == ()
    still = adv.medication_findings(
        (adv.MedicationUseAdv("dutasteride", still_taking=True),), on=ON)[0]
    assert still.kind is adv.FindingKind.OPEN_ENDED and still.eligible_on is None
    permanent = adv.medication_findings(
        (adv.MedicationUseAdv("etretinate", date(2000, 1, 1)),), on=ON)[0]
    assert permanent.kind is adv.FindingKind.PERMANENT
    # Platelet-only drugs bar platelets, not whole blood.
    aspirin = adv.MedicationUseAdv("aspirin", date(2026, 12, 23))
    assert adv.medication_findings((aspirin,), on=ON) == ()
    platelet = adv.medication_findings((aspirin,), on=ON, for_platelets=True)[0]
    assert platelet.eligible_on == date(2026, 12, 26)


@pytest.mark.parametrize("use,code", [
    (adv.MedicationUseAdv("warfarin", ON, still_taking=True), "ambiguous_medication"),
    (adv.MedicationUseAdv("warfarin"), "incomplete_medication"),
    (adv.MedicationUseAdv("warfarin", date(2026, 12, 25)),
     "eligibility_date_in_future"),
])
def test_medication_answer_refusals(use: adv.MedicationUseAdv, code: str) -> None:
    refused(code, lambda: adv.medication_findings((use,), on=ON))
