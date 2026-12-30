"""Data download: retries on rate limits, and refuses bad downloads. No network."""

import importlib.util
from pathlib import Path
from unittest import mock

import pandas as pd
import pytest

SCRIPT = Path(__file__).parent.parent / "src" / "fetch_data.py"
_spec = importlib.util.spec_from_file_location("fetch_data", SCRIPT)
fetch_data = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fetch_data)


def _response(status: int, **attrs) -> mock.Mock:
    error = fetch_data.requests.HTTPError(str(status)) if status >= 400 else None
    return mock.Mock(status_code=status, raise_for_status=mock.Mock(side_effect=error), **attrs)


def _sales(months: list[str]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "month": months,
            "town": "BEDOK",
            "flat_type": "4 ROOM",
            "block": "1",
            "street_name": "BEDOK STH AVE 1",
            "storey_range": "04 TO 06",
            "floor_area_sqm": 90.0,
            "flat_model": "Improved",
            "lease_commence_date": 1980,
            "remaining_lease": "53 years",
            "resale_price": [500000.0 + i for i in range(len(months))],
        }
    )


@pytest.fixture
def http(monkeypatch):
    """Patch out the network and the waiting; tests set ``http.side_effect``."""
    monkeypatch.setattr(fetch_data.time, "sleep", mock.Mock())
    get = mock.Mock()
    monkeypatch.setattr(fetch_data.requests, "get", get)
    return get


def test_retries_rate_limits_and_dropped_connections(http):
    timeout = fetch_data.requests.Timeout()
    http.side_effect = [_response(429), _response(503), timeout, _response(200)]
    assert fetch_data.get_with_retry("x").status_code == 200
    assert [c.args[0] for c in fetch_data.time.sleep.call_args_list] == [10, 20, 40]


def test_gives_up_with_a_clear_error(http):
    http.side_effect = [_response(429)] * 5
    with pytest.raises(RuntimeError, match="HTTP 429"):
        fetch_data.get_with_retry("x")


def test_client_errors_are_not_retried(http):
    http.side_effect = [_response(404)]
    with pytest.raises(fetch_data.requests.HTTPError):
        fetch_data.get_with_retry("x")
    assert http.call_count == 1


def test_update_fills_in_a_partly_downloaded_month(http, tmp_path):
    path = tmp_path / "sales.csv"
    _sales(["2026-05", "2026-06"]).to_csv(path, index=False)
    full = _sales(["2026-06", "2026-05", "2026-06", "2026-07"])
    http.side_effect = [
        _response(200, json=lambda: {"data": {"message": "initiated"}}),
        _response(200, json=lambda: {"data": {"url": "https://example.test/sales.csv"}}),
        _response(200, content=full.to_csv(index=False).encode()),
    ]
    fetch_data.update_dataset(path)
    urls = [c.args[0].rsplit("/", 1)[-1] for c in http.call_args_list]
    assert urls == ["initiate-download", "poll-download", "sales.csv"]
    assert pd.read_csv(path)["month"].tolist() == ["2026-05", "2026-06", "2026-06", "2026-07"]


@pytest.mark.parametrize(
    "bad",
    [
        _sales(["2026-05"]),
        _sales(["2026-04", "2026-05"]),
        _sales(["2026-05", "2026-06"]).drop(columns="town"),
        _sales(["2026-05", "2026-06"]).assign(resale_price=[None, 500000]),
    ],
    ids=["truncated", "older", "missing-column", "missing-price"],
)
def test_bad_downloads_are_rejected(bad):
    with pytest.raises(ValueError):
        fetch_data.validate(bad, _sales(["2026-05", "2026-06"]))
