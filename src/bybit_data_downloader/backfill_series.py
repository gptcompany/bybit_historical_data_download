"""Versioned declaration of series start days and proven upstream absences."""
import json
import os
from datetime import date, timedelta
from pathlib import Path
from typing import List, Literal, Optional

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator

from .backfill_execute import BackfillDataError

SERIES_FILE = Path(__file__).with_name("series.json")


class Closed(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class SeriesKey(Closed):
    symbol: str = Field(pattern=r"^[A-Z0-9]+USDT$")
    type: Literal["trade", "orderbook", "klines", "funding", "openinterest", "longshortratio"]
    interval: Optional[Literal["1m", "5m", "15m"]] = None

    @property
    def key(self):
        return self.symbol, self.type, self.interval


class Series(SeriesKey):
    start: date


class Absence(SeriesKey):
    """A closed day the source does not publish, with the upstream answer that proves it."""
    day: date
    reason: str = Field(min_length=1)
    url: str = Field(pattern=r"^https://\S+$")
    status_code: int = Field(ge=100, le=599)
    read_at: AwareDatetime


class Declaration(Closed):
    series: List[Series] = Field(min_length=1)
    absences: List[Absence]

    @model_validator(mode="after")
    def consistent(self):
        starts = {item.key: item.start for item in self.series}
        if len(starts) != len(self.series):
            raise ValueError("duplicate series")
        if any((item.type == "klines") != (item.interval is not None) for item in self.series):
            raise ValueError("interval belongs to klines only")
        if len({(item.key, item.day) for item in self.absences}) != len(self.absences):
            raise ValueError("duplicate absence")
        for item in self.absences:
            if item.key not in starts or item.day < starts[item.key]:
                raise ValueError("absence outside the declared series")
            if item.read_at.utcoffset() != timedelta(0) or item.read_at.date() <= item.day:
                raise ValueError("absence must be read in UTC after its day closed")
        return self


def unique_keys(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate JSON key")
    return dict(pairs)


def load_declaration(series):
    """Start day per series and absent (series, day) pairs; any defect fails before network use."""
    try:
        text = SERIES_FILE.read_text(encoding="utf-8")
        json.loads(text, object_pairs_hook=unique_keys)  # pydantic keeps the last duplicate silently.
        declaration = Declaration.model_validate_json(text)
        starts = {item.key: item.start for item in declaration.series}
        if set(series) - set(starts):
            raise ValueError("requested series has no declared start")
    except ValidationError as error:
        first = error.errors()[0]
        reason = "/".join(map(str, first["loc"])) + ": " + first["msg"]
    except OSError as error:
        reason = os.strerror(error.errno) if error.errno else type(error).__name__
    except ValueError as error:
        reason = str(error)
    else:
        return starts, {(item.key, item.day) for item in declaration.absences}
    raise BackfillDataError(f"Invalid series declaration: {reason}")


def series_day(key, day):
    """One series on one day, as run summaries list it."""
    return dict(zip(("symbol", "type", "interval"), key), day=day.isoformat())


def excluded(declared, series, first, end, absences_from):
    """Summary fields for what the declaration removes from a run."""
    starts, absent = declared
    applied = [series_day(key, day) for key, day in sorted(absent, key=lambda item: (item[1], str(item[0])))
               if key in series and absences_from <= day <= end]
    early = sum(max(0, (min(starts[key], end + timedelta(days=1)) - first).days) for key in series)
    return dict(absences_applied=applied, before_start_skipped=early)
