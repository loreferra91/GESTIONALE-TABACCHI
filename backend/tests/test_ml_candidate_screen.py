from datetime import date

from scripts import ml_candidate_screen as screen


def test_candidate_definitions_keep_safety_switch_local_to_slow_sales():
    models = screen.fixed_candidates()
    slow = [0] * 83 + [1, 0, 0, 0, 0, 0, 0]
    fast = [0] * 83 + [3, 3, 3, 3, 3, 3, 3]
    assert models["low_velocity_mean3"](slow, "NEGOZIO") == models["mean_3"](slow, "NEGOZIO")
    assert models["low_velocity_mean3"](fast, "NEGOZIO") == models["baseline_7"](fast, "NEGOZIO")


def test_screen_never_reads_reserved_holdout(monkeypatch):
    seen_ends = []
    monkeypatch.setattr(screen, "frozen_cohort", lambda *args: (
        [("P", "NEGOZIO")], {"excluded": {}, "legacy_reconciliation": {}}))
    monkeypatch.setattr(screen, "asof_collections", lambda collections, origin: collections)

    def fake_reconcile(collections, end):
        seen_ends.append(end)
        return ({"P": {"NEGOZIO": [1] * 90, "VENDING": [0] * 90}},
                {"P": {"issues": []}},
                {"legacy_rows": 0, "matched_rows": 0, "canonical_events": 0,
                 "duplicate_copies": 0, "unresolved_rows": 0})

    monkeypatch.setattr(screen, "reconciled_sales", fake_reconcile)
    result = screen.screen({}, target_end=date(2026, 12, 12),
                           validation_days=7, reserved_holdout_days=7)
    holdout_start = date.fromisoformat(result["reserved_holdout_start"])
    assert result["holdout_evaluated"] is False
    assert max(seen_ends) < holdout_start
    assert result["scores"]["baseline_7"]["n"] == 7
