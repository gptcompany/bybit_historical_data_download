import pytest

from bybit_data_downloader import backfill_series
from series_fixture import write_declaration

INVOCATION_ID = "0123456789abcdef0123456789abcdef"


@pytest.fixture(autouse=True)
def systemd_invocation(monkeypatch):
    """Runners execute only inside a systemd unit, which names their container."""
    monkeypatch.setenv("INVOCATION_ID", INVOCATION_ID)


@pytest.fixture(autouse=True)
def open_series(tmp_path_factory, monkeypatch):
    """Older tests use arbitrary days: give them series open since 2000 with no absences."""
    path = write_declaration(tmp_path_factory.mktemp("series") / "series.json")
    monkeypatch.setattr(backfill_series, "SERIES_FILE", path)
    return path
