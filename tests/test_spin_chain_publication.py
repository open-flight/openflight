"""A selected collision-spin route keeps its own weaker provenance in publication."""

import pytest

from openflight import server, shot_models
from tests.every_metric import fusion_shot


def collision_spin_shot(spin_confidence=0.5):
    shot = fusion_shot(spin_confidence=spin_confidence)
    shot.club_speed_full = {
        "status": "experimental",
        "value_mph": 90.0,
        "range_mph": None,
        "referred_to": "impact",
        "reference_point": "clubhead",
        "source": "experimental full clubhead speed",
        "note": "rests on experimental direction",
    }
    shot_models._attach_collision_model(shot)
    server._resolve_spin(shot)
    return shot


def test_selected_collision_spin_preserves_experimental_label_and_numeric_uncertainty():
    shot = collision_spin_shot()
    chain = shot.input_sources["spin"]
    record = shot.to_dict()["metrics"]["spin_rate"]
    assert chain["route"] == "collision" and chain["label"] == "experimental"
    assert record["status"] == "experimental"
    assert record["value"] == shot.spin_rpm == chain["value"]
    sigma = shot.collision_model["metrics"]["spin_rate"]["sigma"]
    assert record["range"] == [shot.spin_rpm - sigma, shot.spin_rpm + sigma]
    assert chain["note"] in record["note"]


@pytest.mark.parametrize(
    "fault", ["value", "route", "missing_value", "label", "absent", "collision"]
)
def test_stale_or_unselected_chain_cannot_relabel_collision_spin(fault):
    shot = collision_spin_shot()
    chain = shot.input_sources["spin"]
    if fault == "value":
        chain["value"] += 1.0
    elif fault == "route":
        chain["route"] = "ops"
    elif fault == "missing_value":
        chain["value"] = None
    elif fault == "label":
        chain["label"] = "unknown"
    elif fault == "collision":
        shot.spin_rpm_collision += 1.0
    else:
        shot.input_sources.pop("spin")
    record = shot.to_dict()["metrics"]["spin_rate"]
    assert record["status"] == "estimated"
    assert record["value"] == shot.spin_rpm


def test_selected_route_never_upgrades_existing_collision_status():
    shot = collision_spin_shot()
    shot.input_sources["spin"]["label"] = "measured"
    assert shot.to_dict()["metrics"]["spin_rate"]["status"] == "estimated"


@pytest.mark.parametrize("stale_collision_chain", [False, True])
def test_accepted_ops_spin_stays_independent_of_experimental_collision(stale_collision_chain):
    shot = collision_spin_shot(spin_confidence=0.99)
    server._resolve_spin(shot)
    assert shot.input_sources["spin"]["route"] == "ops"
    if stale_collision_chain:
        shot.input_sources["spin"].update(route="collision", label="experimental")
    record = shot.to_dict()["metrics"]["spin_rate"]
    assert record["status"] == "measured"
    assert record["value"] == shot.spin_rpm
