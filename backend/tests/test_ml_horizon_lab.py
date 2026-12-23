from datetime import date, timedelta

import pytest

from scripts import ml_horizon_lab as lab


@pytest.mark.parametrize("horizon", [7, 14])
def test_target_calendars_do_not_overlap_across_stages(horizon):
    windows = lab.origin_windows(date(2026, 12, 12), horizon)
    validation_targets = {
        origin + timedelta(days=offset)
        for origin in windows["validation"] for offset in range(1, horizon + 1)
    }
    holdout_targets = {
        origin + timedelta(days=offset)
        for origin in windows["holdout"] for offset in range(1, horizon + 1)
    }
    assert validation_targets.isdisjoint(holdout_targets)
    assert max(holdout_targets) == date(2026, 12, 12)


@pytest.mark.parametrize("horizon", [9, 16])
def test_wednesday_cycle_targets_do_not_overlap(horizon):
    windows = lab.wednesday_windows(date(2026, 12, 12), horizon)
    validation_targets = {
        origin + timedelta(days=offset)
        for origin in windows["validation"] for offset in range(1, horizon + 1)
    }
    holdout_targets = {
        origin + timedelta(days=offset)
        for origin in windows["holdout"] for offset in range(1, horizon + 1)
    }
    assert validation_targets.isdisjoint(holdout_targets)
    assert max(holdout_targets) <= date(2026, 12, 12)


def test_ordinary_wednesday_cycle_ends_on_december_eleventh():
    windows = lab.wednesday_windows(date(2026, 12, 12), 9)
    assert windows == {
        "validation": [date(2026, 11, 4), date(2026, 11, 11)],
        "holdout": [date(2026, 11, 25), date(2026, 12, 2)],
    }
    assert windows["validation"][-1] + timedelta(days=9) <= windows["holdout"][0]
    assert windows["holdout"][-1] + timedelta(days=9) == date(2026, 12, 11)


def test_delivery_dates_are_separate_from_protection_horizons():
    origin = date(2025, 12, 3)  # Wednesday 3, as in the user's example
    ordinary = lab.weekly_cycle(origin, 9)
    delayed = lab.weekly_cycle(origin, 16)
    assert ordinary["assumed_delivery_date"] == "2025-12-05"
    assert ordinary["order_to_delivery_days"] == 2
    assert ordinary["protection_horizon_days"] == 9
    assert ordinary["next_assumed_delivery_date"] == "2025-12-12"
    assert delayed["assumed_delivery_date"] == "2025-12-12"
    assert delayed["order_to_delivery_days"] == 9
    assert delayed["protection_horizon_days"] == 16
    assert delayed["next_assumed_delivery_date"] == "2025-12-19"
    assert delayed["arrival_assumption"] == "persistent_one_week_delay_stress_counterfactual"
    assert delayed["delay_notice_on_friday_modeled"] is False


def test_wednesday_cutoff_includes_imports_before_eleven_rome():
    rows = {"vendite": [
        {"id": "before", "created_at": "2026-12-02T09:59:00+00:00"},
        {"id": "at", "created_at": "2026-12-02T10:00:00+00:00"},
        {"id": "after", "created_at": "2026-12-02T10:01:00+00:00"},
    ]}
    observed = lab.asof_before_cutoff(rows, date(2026, 12, 2))
    assert [row["id"] for row in observed["vendite"]] == ["before"]


def test_holdout_only_runs_candidate_chosen_on_validation(monkeypatch):
    monkeypatch.setattr(lab, "frozen_cohort", lambda *args: (
        [("P", "NEGOZIO")], {"excluded": {}}))
    monkeypatch.setattr(lab, "reconciled_sales", lambda *args: (
        {"P": {"NEGOZIO": [1] * 90}}, {"P": {"issues": []}},
        {"unresolved_rows": 0}))
    seen_models = []

    def fake_stage(collections, cohort, truth, truth_start, origins, horizon, models):
        seen_models.append(set(models))
        baseline = {"n": 100, "mae": 10,
                    "underestimate_rate": .3, "underestimate_units": 100}
        mean3 = {"n": 100, "mae": 8,
                 "underestimate_rate": .2, "underestimate_units": 80}
        if len(seen_models) == 1:
            all_scores = {"baseline_7_scaled": baseline, "mean_3_scaled": mean3,
                          **{name: {"n": 100, "mae": 11, "underestimate_rate": .4,
                                    "underestimate_units": 110} for name in models
                             if name not in ("baseline_7_scaled", "mean_3_scaled")}}
        else:
            all_scores = {"baseline_7_scaled": baseline, "mean_3_scaled": mean3}
        return {"all": all_scores,
                "channels": {"NEGOZIO": all_scores, "VENDING": all_scores}}

    monkeypatch.setattr(lab, "_stage", fake_stage)
    result = lab.evaluate({}, target_end=date(2026, 12, 12), horizon=14)
    assert result["selected_on_validation"] == "mean_3_scaled"
    assert seen_models[1] == {"baseline_7_scaled", "mean_3_scaled"}
    assert result["passes_horizon_research_threshold"] is False  # only one series


def test_horizon_outside_declared_scenarios_is_rejected():
    with pytest.raises(ValueError):
        lab.evaluate({}, target_end=date(2026, 12, 12), horizon=30)


def test_full_day_target_starts_after_order_day(monkeypatch):
    origin = date(2026, 12, 2)
    start = origin - timedelta(days=10)
    truth = [0] * 90
    truth[10] = 10  # partial order day must not be a full-day target
    truth[11] = 2
    monkeypatch.setattr(lab, "reconciled_sales", lambda *args: (
        {"P": {"NEGOZIO": [0] * 90}}, {"P": {"issues": []}},
        {"unresolved_rows": 0}))
    result = lab._stage({}, [("P", "NEGOZIO")], {"P": {"NEGOZIO": truth}},
                        start, [origin], 9, {"zero": lambda history: 0})
    assert result["all"]["zero"]["mae"] == 2
