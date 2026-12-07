from datetime import datetime
import pytest
from backend.business_time import business_day

@pytest.mark.parametrize('instant, expected', [
 ('2026-07-01T22:30:00+00:00','2026-07-02'),
 ('2026-11-01T23:30:00+00:00','2026-11-02'),
 ('2026-03-29T00:30:00+00:00','2026-03-29'),
 ('2026-03-29T01:30:00+00:00','2026-03-29'),
 ('2026-10-25T00:30:00+00:00','2026-10-25'),
 ('2026-10-25T01:30:00+00:00','2026-10-25'),
])
def test_rome_commercial_day(instant, expected):
    assert business_day(datetime.fromisoformat(instant)).isoformat() == expected

def test_naive_timestamp_is_ambiguous():
    with pytest.raises(ValueError):
        business_day(datetime(2026, 11, 1))
