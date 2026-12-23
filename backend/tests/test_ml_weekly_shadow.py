from datetime import date
import json
import os
import stat

import pytest

from scripts import ml_weekly_shadow as shadow


def test_capture_time_requires_wednesday_before_eleven_rome():
    assert shadow.validate_capture_time("2026-12-30T09:59:00+00:00").date() == date(2026, 12, 30)
    with pytest.raises(ValueError):
        shadow.validate_capture_time("2026-12-30T10:00:00+00:00")
    with pytest.raises(ValueError):
        shadow.validate_capture_time("2026-12-29T09:00:00+00:00")


def fixture_backup(tmp_path, day="2026-12-30T09:59:00+00:00"):
    path = tmp_path / "backup.json"
    params = [{"nome": key, "valore": value} for key, value in shadow.BASELINE.items()]
    path.write_text(json.dumps({
        "created_at": day,
        "collections": {"parametri": params,
                        "prodotti": [{"codice": "P", "created_at": "2026-10-01"}],
                        "vendite": []},
    }))
    return path


def test_capture_freezes_thursday_to_next_friday_and_hash(tmp_path, monkeypatch):
    path = fixture_backup(tmp_path)
    monkeypatch.setattr(shadow, "inspect_export", lambda path: {"file_sha256": "a" * 64})
    monkeypatch.setattr(shadow, "reconciled_sales", lambda *args: (
        {"P": {"NEGOZIO": [2] * 90, "VENDING": [0] * 90}},
        {"P": {"issues": []}},
        {"legacy_rows": 0, "matched_rows": 0, "canonical_events": 0,
         "duplicate_copies": 0, "unresolved_rows": 0},
    ))
    snapshot = shadow.capture(path)
    assert snapshot["decision_day"] == "2026-12-30"
    assert snapshot["target_start"] == "2026-12-31"
    assert snapshot["target_end"] == "2027-01-08"
    assert snapshot["ordinary_delivery_day"] == "2027-01-01"
    assert snapshot["scenario_delivery_day"] == "2027-01-01"
    assert snapshot["next_review_day"] == "2027-01-06"
    assert snapshot["protection_horizon_days"] == 9
    assert snapshot["delivery_scenario"] == "ordinary_same_week_friday"
    assert snapshot["series_count"] == 1
    assert snapshot["rows"][0]["baseline_total"] == 18
    assert snapshot["rows"][0]["candidate_total"] == 18
    assert snapshot["snapshot_sha256"] == shadow._digest({
        key: value for key, value in snapshot.items() if key != "snapshot_sha256"
    })


def test_score_requires_settled_backup_and_intact_snapshot(tmp_path, monkeypatch):
    path = fixture_backup(tmp_path)
    monkeypatch.setattr(shadow, "inspect_export", lambda path: {"file_sha256": "a" * 64})
    monkeypatch.setattr(shadow, "reconciled_sales", lambda *args: (
        {"P": {"NEGOZIO": [2] * 90, "VENDING": [0] * 90}},
        {"P": {"issues": []}},
        {"legacy_rows": 0, "matched_rows": 0, "canonical_events": 0,
         "duplicate_copies": 0, "unresolved_rows": 0},
    ))
    snapshot = shadow.capture(path)
    original_candidate = snapshot["rows"][0]["candidate_total"]
    snapshot["rows"][0]["candidate_total"] = 999
    with pytest.raises(ValueError, match="hash mismatch"):
        shadow.score_snapshot(snapshot, path)
    snapshot["rows"][0]["candidate_total"] = original_candidate
    later = tmp_path / "later.json"
    later.write_text(json.dumps({"created_at": "2027-01-18T12:00:00+01:00",
                                 "collections": {}}))
    with pytest.raises(ValueError, match="ten complete settlement days"):
        shadow.score_snapshot(snapshot, later)
    later.write_text(json.dumps({"created_at": "2027-01-19T12:00:00+01:00",
                                 "collections": {}}))
    report = shadow.score_snapshot(snapshot, later)
    assert report["aggregate"]["baseline"]["mae"] == 0
    assert report["aggregate"]["candidate"]["mae"] == 0
    assert report["operational_ready"] is False
    assert report["prospective_provenance_verified"] is False

    snapshot["captured_at_rome"] = "2026-12-30T11:01:00+01:00"
    snapshot["snapshot_sha256"] = shadow._digest({
        key: value for key, value in snapshot.items() if key != "snapshot_sha256"
    })
    with pytest.raises(ValueError, match="Wednesday backup before 11"):
        shadow.score_snapshot(snapshot, later)


def test_scoring_rejects_duplicate_rows_and_negative_forecasts(tmp_path, monkeypatch):
    path = fixture_backup(tmp_path)
    monkeypatch.setattr(shadow, "inspect_export", lambda path: {"file_sha256": "a" * 64})
    monkeypatch.setattr(shadow, "reconciled_sales", lambda *args: (
        {"P": {"NEGOZIO": [2] * 90, "VENDING": [0] * 90}},
        {"P": {"issues": []}},
        {"legacy_rows": 0, "matched_rows": 0, "canonical_events": 0,
         "duplicate_copies": 0, "unresolved_rows": 0},
    ))
    snapshot = shadow.capture(path)
    later = tmp_path / "later.json"
    later.write_text(json.dumps({"created_at": "2027-01-19T12:00:00+01:00",
                                 "collections": {}}))
    snapshot["rows"].append(dict(snapshot["rows"][0]))
    snapshot["series_count"] = 2
    snapshot["snapshot_sha256"] = shadow._digest({
        key: value for key, value in snapshot.items() if key != "snapshot_sha256"
    })
    with pytest.raises(ValueError, match="duplicated"):
        shadow.score_snapshot(snapshot, later)
    snapshot["rows"].pop()
    snapshot["series_count"] = 1
    snapshot["rows"][0]["candidate_total"] = -1
    snapshot["snapshot_sha256"] = shadow._digest({
        key: value for key, value in snapshot.items() if key != "snapshot_sha256"
    })
    with pytest.raises(ValueError, match="forecast is invalid"):
        shadow.score_snapshot(snapshot, later)


def test_private_output_is_exclusive_and_owner_only(tmp_path):
    output = tmp_path / "shadow.json"
    shadow._write_new(output, {"rows": [{"code": "PRIVATE"}]})
    assert stat.S_IMODE(os.stat(output).st_mode) == 0o600
    with pytest.raises(ValueError, match="already exists"):
        shadow._write_new(output, {"rows": []})


def test_persistent_delay_stress_and_v1_compatibility(tmp_path, monkeypatch):
    path = fixture_backup(tmp_path)
    monkeypatch.setattr(shadow, "inspect_export", lambda path: {"file_sha256": "a" * 64})
    monkeypatch.setattr(shadow, "reconciled_sales", lambda *args: (
        {"P": {"NEGOZIO": [2] * 90, "VENDING": [0] * 90}},
        {"P": {"issues": []}},
        {"legacy_rows": 0, "matched_rows": 0, "canonical_events": 0,
         "duplicate_copies": 0, "unresolved_rows": 0},
    ))
    stress = shadow.capture(path, delayed_arrival=True)
    assert stress["ordinary_delivery_day"] == "2027-01-01"
    assert stress["scenario_delivery_day"] == "2027-01-08"
    assert stress["target_end"] == "2027-01-15"
    assert stress["protection_horizon_days"] == 16
    assert stress["scenario_is_hypothetical"] is True
    assert stress["rows"][0]["baseline_total"] == 32
    assert stress["rows"][0]["candidate_total"] == 32
    later = tmp_path / "later.json"
    later.write_text(json.dumps({"created_at": "2027-01-26T12:00:00+01:00",
                                 "collections": {}}))
    assert shadow.score_snapshot(stress, later)["protection_horizon_days"] == 16
    stress["scenario_delivery_day"] = "2027-01-01"
    stress["snapshot_sha256"] = shadow._digest({
        key: value for key, value in stress.items() if key != "snapshot_sha256"
    })
    with pytest.raises(ValueError, match="delivery calendar"):
        shadow.score_snapshot(stress, later)

    legacy = shadow.capture(path)
    legacy["kind"] = "weekly_h9_shadow_v1"
    legacy["model"] = "mean_previous_18_days_scaled_to_9_v1"
    legacy["rows"][0]["baseline_h9"] = legacy["rows"][0].pop("baseline_total")
    legacy["rows"][0]["candidate_h9"] = legacy["rows"][0].pop("candidate_total")
    for key in ("ordinary_delivery_day", "scenario_delivery_day", "next_review_day",
                "delivery_scenario", "scenario_is_hypothetical", "lead_days",
                "review_days", "protection_horizon_days", "supplier_config_matches_calendar"):
        legacy.pop(key)
    legacy["supplier_config_matches_h9"] = False
    legacy["snapshot_sha256"] = shadow._digest({
        key: value for key, value in legacy.items() if key != "snapshot_sha256"
    })
    assert shadow.score_snapshot(legacy, later)["kind"] == "weekly_h9_shadow_score_v1"
