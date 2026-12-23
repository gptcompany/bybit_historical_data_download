"""Declared series starts, offline through the CLI boundary."""

import gzip
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from bybit_data_downloader import backfill, backfill_series
from scripts import cold_deploy as deploy
from series_fixture import declaration, write_declaration

END = datetime.now(timezone.utc).date() - timedelta(days=1)
BTC = ("BTCUSDT", "trade", None)
ETH = ("ETHUSDT", "trade", None)


def ago(days):
    return END - timedelta(days=days)


def trade_day(symbol, day):
    midnight = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    start = int(midnight.timestamp())
    rows = [
        "timestamp,symbol,side,size,price,tickDirection,trdMatchID,"
        "grossValue,homeNotional,foreignNotional"
    ]
    rows += [
        f"{start + i * 60},{symbol},Buy,1,2,PlusTick,{i},2,1,2" for i in range(1440)
    ]
    return gzip.compress(("\n".join(rows) + "\n").encode(), mtime=0)


@pytest.fixture
def upstream(monkeypatch):
    """Publishes every BTC/ETH trade day of the last week except the `missing` ones."""
    missing, requested, bodies = set(), [], {}
    for symbol in ("BTCUSDT", "ETHUSDT"):
        for n in range(6):
            url = backfill.job_for(ago(n), symbol, "trade", None)["url"]
            bodies[url] = (symbol, ago(n))

    def respond(request):
        key = bodies.get(str(request.url))
        requested.append(key)
        if key is None or key in missing:
            return httpx.Response(404)
        body = trade_day(*key)
        return httpx.Response(
            200, headers={"Content-Length": str(len(body))}, content=body
        )

    client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kwargs: client(transport=httpx.MockTransport(respond)),
    )
    return SimpleNamespace(missing=missing, requested=requested)


def run(root, capsys, *first, end=END, types="trade", dry_run=False):
    arguments = [*first, "--end-date", str(end), "--types", types]
    arguments += ["--data-root", str(root)] + (["--dry-run"] if dry_run else [])
    backfill.main(arguments)
    return json.loads(capsys.readouterr().out.splitlines()[-1])


@pytest.mark.parametrize("dry_run", [True, False])
def test_range_skips_days_before_the_declared_start(
    tmp_path, capsys, open_series, upstream, dry_run
):
    write_declaration(open_series, {ETH: ago(1)})

    result = run(
        tmp_path / "cold", capsys, "--start-date", str(ago(2)), dry_run=dry_run
    )

    assert (result["outcome"], result["files"]) == ("success", 5)
    assert ("ETHUSDT", ago(2)) not in upstream.requested
    model = deploy.PlanSummary if dry_run else deploy.RunSummary
    model.model_validate_json(json.dumps(result))


def test_resume_starts_at_the_declared_start(tmp_path, capsys, open_series, upstream):
    write_declaration(open_series, {BTC: ago(2), ETH: ago(1)})

    result = run(tmp_path / "cold", capsys, "--from-last-complete")

    assert result["days"][0] == str(ago(2))
    assert (result["outcome"], result["downloaded"]) == ("success", 5)
    assert ("ETHUSDT", ago(2)) not in upstream.requested


@pytest.mark.parametrize("day", [0, 2], ids=["yesterday", "older"])
def test_undeclared_404_still_fails_visibly(
    tmp_path, capsys, open_series, upstream, day
):
    write_declaration(open_series, {BTC: ago(2), ETH: ago(2)})
    upstream.missing.add(("BTCUSDT", ago(day)))
    before = open_series.read_text()

    with pytest.raises(httpx.HTTPStatusError):
        run(tmp_path / "cold", capsys, "--from-last-complete")

    result = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert (result["outcome"], result["error_day"]) == ("failure", str(ago(day)))
    assert open_series.read_text() == before


def changed(change):
    data = declaration({BTC: date(2026, 11, 10)})
    change(data)
    return json.dumps(data)


MALFORMED = {
    "not-json": "{",
    "duplicate-key": '{"series": [], "series": []}',
    "unknown-field": changed(lambda data: data.update(extra=1)),
    "missing-series": "{}",
    "duplicate-series": changed(lambda data: data["series"].append(data["series"][0])),
    "undeclared-request": changed(lambda data: data["series"].pop(0)),
    "klines-without-interval": changed(
        lambda data: data["series"][-1].update(interval=None)
    ),
    "trade-with-interval": changed(
        lambda data: data["series"][0].update(interval="1m")
    ),
    "impossible-date": changed(
        lambda data: data["series"][0].update(start="2026-11-31")
    ),
}


@pytest.mark.parametrize("name", [*MALFORMED, "missing-file"])
@pytest.mark.parametrize("first", ["--start-date", "--from-last-complete"])
def test_bad_declaration_fails_closed_before_network(
    tmp_path, capsys, monkeypatch, open_series, name, first
):
    if name == "missing-file":
        open_series.unlink()
    else:
        open_series.write_text(MALFORMED[name])
    requests = []
    client = httpx.Client
    transport = httpx.MockTransport(
        lambda request: requests.append(request) or httpx.Response(404)
    )
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client(transport=transport))
    value = [str(END)] if first == "--start-date" else []

    with pytest.raises(Exception):
        run(tmp_path / "cold", capsys, first, *value)

    result = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert result["outcome"] == "failure"
    assert result["error_message"].startswith("Invalid series declaration")
    assert requests == []


def test_versioned_file_declares_every_default_series_from_10_november(
    tmp_path, capsys, monkeypatch
):
    versioned = Path(backfill_series.__file__).with_name("series.json")
    monkeypatch.setattr(backfill_series, "SERIES_FILE", versioned)
    client = httpx.Client
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, headers={"Content-Length": "1"})
    )
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client(transport=transport))

    result = run(
        tmp_path,
        capsys,
        "--start-date",
        "2026-11-09",
        end=date(2026, 11, 10),
        types="trade,orderbook,klines,funding,openinterest,longshortratio",
        dry_run=True,
    )

    assert {job["day"] for job in result["jobs"]} == {"2026-11-10"}
    assert result["files"] == 16
