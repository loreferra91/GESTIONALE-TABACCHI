from datetime import date
import json

import pytest

from scripts import ml_forecast_asof_lab as lab


def test_asof_filters_late_recordings_and_ledger_events():
    origin = date(2026, 12, 10)
    collections = {
        "vendite": [
            {"id": "available", "created_at": "2026-12-09T12:00:00+01:00"},
            {"id": "late", "created_at": "2026-12-11T12:00:00+01:00"},
            {"id": "unknown"},
        ],
        "vending_accounting_events": [
            {"id": "available", "first_seen_at": "2026-12-09T12:00:00+01:00"},
            {"id": "late", "first_seen_at": "2026-12-10T12:00:00+01:00"},
        ],
    }
    observed = lab.asof_collections(collections, origin)
    assert [row["id"] for row in observed["vendite"]] == ["available", "unknown"]
    assert [row["id"] for row in observed["vending_accounting_events"]] == ["available"]


def test_threshold_requires_underestimated_units_as_well_as_rate():
    reference = {"n": 100, "mae": 1, "underestimate_rate": .3,
                 "underestimate_units": 20}
    candidate = {"n": 100, "mae_improvement_fraction": .2,
                 "underestimate_rate": .2, "underestimate_units": 21}
    assert not lab.passes_threshold(reference, candidate)
    candidate["underestimate_units"] = 19
    assert lab.passes_threshold(reference, candidate)


def test_evaluation_rejects_unresolved_asof_reconciliation(monkeypatch):
    monkeypatch.setattr(lab, "frozen_cohort", lambda *args: (
        [("P", "NEGOZIO")], {"excluded": {}, "legacy_reconciliation": {}}))
    calls = 0

    def fake_reconcile(*args, **kwargs):
        nonlocal calls
        calls += 1
        return ({"P": {"NEGOZIO": [1] * 90}}, {"P": {"issues": []}},
                {"unresolved_rows": int(calls > 1), "legacy_rows": 0,
                 "canonical_events": 0, "duplicate_copies": 0})

    monkeypatch.setattr(lab, "reconciled_sales", fake_reconcile)
    with pytest.raises(ValueError, match="incomplete"):
        lab.evaluate({}, target_end=date(2026, 12, 12),
                     validation_days=7, holdout_days=7)


def test_future_evidence_requires_a_declared_unseen_window(tmp_path, monkeypatch):
    backup = tmp_path / "backup.json"
    backup.write_text(json.dumps({"created_at": "2027-01-31T12:00:00+01:00",
                                  "collections": {"vendite": []}}))
    monkeypatch.setattr(lab, "inspect_export", lambda path: {"file_sha256": "a" * 64})
    monkeypatch.setattr(lab, "evaluate", lambda *args, **kwargs: {
        "windows": {"validation_start": "2026-12-24"},
        "passes_research_threshold": True,
    })
    assert not lab.run(backup)["evidence_ready_for_review"]
    assert lab.run(backup, independent_after=date(2026, 12, 23))["evidence_ready_for_review"]
    assert not lab.run(backup, independent_after=date(2026, 12, 24))["evidence_ready_for_review"]


def test_cohort_preserves_sales_older_than_catalog_creation(monkeypatch):
    def fake_reconcile(asof, *args, **kwargs):
        assert [row["data"] for row in asof["vendite"]] == ["2026-09-01"]
        return ({"P": {"NEGOZIO": [1] * 90, "VENDING": [0] * 90}},
                {"P": {"issues": []}},
                {"legacy_rows": 0, "matched_rows": 0, "canonical_events": 0,
                 "duplicate_copies": 0, "unresolved_rows": 0})

    monkeypatch.setattr(lab, "reconciled_sales", fake_reconcile)
    collections = {
        "vendite": [
            {"codice": "P", "data": "2026-09-01",
             "created_at": "2026-09-01T10:00:00+02:00"},
            {"codice": "P", "data": "2026-08-01",
             "created_at": "2026-12-20T10:00:00+01:00"},
        ],
        "prodotti": [{"codice": "P", "created_at": "2026-11-10"}],
    }
    cohort, _ = lab.frozen_cohort(collections, date(2026, 11, 15),
                                  date(2026, 12, 12))
    assert cohort == [("P", "NEGOZIO")]


def test_evaluation_rejects_eventual_quality_issue(monkeypatch):
    monkeypatch.setattr(lab, "frozen_cohort", lambda *args: (
        [("P", "NEGOZIO")], {"excluded": {}, "legacy_reconciliation": {}}))
    monkeypatch.setattr(lab, "reconciled_sales", lambda *args, **kwargs: (
        {"P": {"NEGOZIO": [1] * 90}}, {"P": {"issues": ["UNCERTAIN"]}},
        {"unresolved_rows": 0, "legacy_rows": 0,
         "canonical_events": 0, "duplicate_copies": 0},
    ))
    with pytest.raises(ValueError, match="Eventual"):
        lab.evaluate({}, target_end=date(2026, 12, 12),
                     validation_days=7, holdout_days=7)
