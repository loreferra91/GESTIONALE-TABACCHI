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
    assert snapshot["series_count"] == 1
    assert snapshot["rows"][0]["baseline_h9"] == 18
    assert snapshot["rows"][0]["candidate_h9"] == 18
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
    original_candidate = snapshot["rows"][0]["candidate_h9"]
    snapshot["rows"][0]["candidate_h9"] = 999
    with pytest.raises(ValueError, match="hash mismatch"):
        shadow.score_snapshot(snapshot, path)
    snapshot["rows"][0]["candidate_h9"] = original_candidate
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
    snapshot["rows"][0]["candidate_h9"] = -1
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
