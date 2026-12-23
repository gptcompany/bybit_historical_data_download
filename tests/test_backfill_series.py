"""Series starts, declared absences and pending files, offline through the CLI."""

import gzip
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from bybit_data_downloader import backfill, backfill_series
from scripts import cold_deploy as deploy
from series_fixture import absence, declaration, write_declaration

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
        for n in range(-1, 6):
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


def applied(symbol, day):
    return dict(symbol=symbol, type="trade", interval=None, day=str(day))


@pytest.mark.parametrize("dry_run", [True, False])
def test_declared_absences_are_skipped_and_logged(
    tmp_path, capsys, open_series, upstream, dry_run
):
    write_declaration(open_series, {ETH: ago(1)}, [absence("BTCUSDT", "trade", ago(1))])
    upstream.missing.add(("BTCUSDT", ago(1)))
    root = tmp_path / "cold"

    result = run(root, capsys, "--start-date", str(ago(2)), dry_run=dry_run)

    assert (result["outcome"], result["files"]) == ("success", 4)
    assert result.get("absences_applied") == [applied("BTCUSDT", ago(1))]
    assert result.get("before_start_skipped") == 1
    assert ("BTCUSDT", ago(1)) not in upstream.requested
    model = deploy.PlanSummary if dry_run else deploy.RunSummary
    model.model_validate_json(json.dumps(result))
    if not dry_run:
        logged = (root / "logs/backfill.jsonl").read_text().splitlines()[-1]
        assert json.loads(logged).get("absences_applied")


def test_resume_steps_over_declared_absences(tmp_path, capsys, open_series, upstream):
    write_declaration(
        open_series,
        {BTC: ago(2), ETH: ago(1)},
        [absence("BTCUSDT", "trade", ago(2))],
    )
    upstream.missing.add(("BTCUSDT", ago(2)))

    result = run(tmp_path / "cold", capsys, "--from-last-complete")

    assert (result["outcome"], result["downloaded"]) == ("success", 4)
    assert result["days"][0] == str(ago(1))
    assert result.get("absences_applied") == [applied("BTCUSDT", ago(2))]


@pytest.mark.parametrize("dry_run", [True, False])
def test_range_before_every_start_plans_no_file(
    tmp_path, capsys, open_series, upstream, dry_run
):
    write_declaration(open_series, {BTC: ago(1), ETH: ago(1)})

    result = run(
        tmp_path / "cold",
        capsys,
        "--start-date",
        str(ago(3)),
        end=ago(2),
        dry_run=dry_run,
    )

    assert (result["outcome"], result["files"]) == ("success", 0)
    assert result.get("before_start_skipped") == 4
    assert upstream.requested == []
    model = deploy.PlanSummary if dry_run else deploy.RunSummary
    model.model_validate_json(json.dumps(result))


@pytest.mark.parametrize("dry_run", [True, False])
def test_yesterdays_unpublished_file_is_pending(
    tmp_path, capsys, open_series, upstream, dry_run
):
    write_declaration(open_series, {BTC: ago(1), ETH: ago(1)})
    upstream.missing.add(("BTCUSDT", END))
    before = open_series.read_text()

    result = run(tmp_path / "cold", capsys, "--from-last-complete", dry_run=dry_run)

    assert (result["outcome"], result["files"]) == ("success", 3)
    assert result.get("pending") == [applied("BTCUSDT", END)]
    assert "absences_applied" not in result
    assert open_series.read_text() == before
    model = deploy.PlanSummary if dry_run else deploy.RunSummary
    model.model_validate_json(json.dumps(result))


class Tomorrow(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime.now(tz) + timedelta(days=1)


@pytest.mark.parametrize("published", [True, False])
def test_pending_day_stays_due_behind_newer_files(
    tmp_path, capsys, monkeypatch, open_series, upstream, published
):
    write_declaration(open_series, {BTC: END, ETH: END})
    root = tmp_path / "cold"
    upstream.missing.add(("BTCUSDT", END))
    run(root, capsys, "--from-last-complete")

    monkeypatch.setattr(backfill, "datetime", Tomorrow)
    today = END + timedelta(days=1)
    run(root, capsys, "--start-date", str(today), end=today)
    if not published:
        with pytest.raises(httpx.HTTPStatusError):
            run(root, capsys, "--from-last-complete", end=today)
        result = json.loads(capsys.readouterr().out.splitlines()[-1])
        assert (result["outcome"], result["error_day"]) == ("failure", str(END))
        return
    upstream.missing.clear()
    result = run(root, capsys, "--from-last-complete", end=today)

    assert result["days"][0] == str(END)
    assert (result["downloaded"], result["skipped"]) == (1, 3)


@pytest.mark.parametrize("day", [1, 2])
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


def absent(*without, **changes):
    """One BTCUSDT trade absence on 2026-11-12, altered by the arguments."""
    entry = absence("BTCUSDT", "trade", "2026-11-12") | changes
    for name in without:
        del entry[name]
    return changed(lambda data: data["absences"].append(entry))


MALFORMED = {
    "not-json": "{",
    "duplicate-key": '{"series": [], "series": [], "absences": []}',
    "unknown-field": changed(lambda data: data.update(extra=1)),
    "missing-series": "{}",
    "missing-absences": changed(lambda data: data.pop("absences")),
    "absence-of-unknown-series": absent(symbol="SOLUSDT"),
    "absence-before-start": absent(day="2026-11-09"),
    "no-reason": absent(reason=""),
    "no-url": absent("url"),
    "no-status": absent("status_code"),
    "no-reading-time": absent("read_at"),
    "naive-reading-time": absent(read_at="2026-11-20T00:00:00"),
    "non-utc-reading-time": absent(read_at="2026-11-20T00:00:00+07:00"),
    "read-before-day-closed": absent(read_at="2026-11-12T23:59:59Z"),
    "duplicate-absence": changed(
        lambda data: data["absences"].extend(
            [absence("BTCUSDT", "trade", "2026-11-12")] * 2
        )
    ),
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
    assert result.get("before_start_skipped") == 16
    assert json.loads(versioned.read_text()).get("absences") == []


def test_runner_keeps_what_the_declaration_removed(tmp_path, monkeypatch):
    record = json.loads(
        (Path(__file__).parent / "fixtures/dell-trade-run-summary.json").read_text()
    )
    extra = dict(
        absences_applied=[applied("BTCUSDT", "2026-11-12")],
        pending=[applied("ETHUSDT", "2026-11-13")],
        before_start_skipped=2,
    )
    child = SimpleNamespace(returncode=0, stdout=json.dumps(record | extra))
    monkeypatch.setattr(deploy, "drift", lambda *args: {"outcome": "success"})
    monkeypatch.setattr(
        deploy,
        "load_release",
        lambda *args: {"image": "fixture", "image_source_sha": "b" * 40},
    )
    monkeypatch.setattr(deploy, "docker_command", lambda *args: ["offline-child"])
    monkeypatch.setattr(deploy.subprocess, "run", lambda *args, **kwargs: child)

    result = deploy.run_backfill(tmp_path, date(2026, 11, 9), date(2026, 11, 13))

    assert {name: result.get(name) for name in extra} == extra


@pytest.mark.parametrize("day", [0, 1])
def test_404_at_download_is_pending_for_yesterday_only(
    tmp_path, capsys, monkeypatch, open_series, upstream, day
):
    write_declaration(open_series, {BTC: ago(1), ETH: ago(1)})
    lost, root = backfill.job_for(ago(day), *BTC)["url"], tmp_path / "cold"
    cls = type(httpx.Client())
    send = cls.send

    def respond(self, request, **kwargs):
        if (request.method, str(request.url)) == ("GET", lost):
            return httpx.Response(404, request=request)
        return send(self, request, **kwargs)

    monkeypatch.setattr(cls, "send", respond)
    try:
        result, status = run(root, capsys, "--from-last-complete"), None
    except httpx.HTTPStatusError as error:
        status = error.response.status_code
        result = json.loads(capsys.readouterr().out.splitlines()[-1])

    assert (result["outcome"], status) == (
        ("failure", 404) if day else ("success", None)
    )
    if day:
        assert result["error_day"] == str(ago(day))
        return
    assert (result["downloaded"], result["files"]) == (3, 3)
    assert result.get("pending") == [applied("BTCUSDT", END)]
    assert not list(root.rglob(f"BTCUSDT{END}*"))
    assert list(root.rglob(f"ETHUSDT{END}*.manifest.json"))
    deploy.RunSummary.model_validate_json(json.dumps(result))
