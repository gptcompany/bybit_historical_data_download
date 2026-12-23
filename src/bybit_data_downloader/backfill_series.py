"""Versioned declaration of the first day of each series."""
import json
import os
from datetime import date
from pathlib import Path
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .backfill_execute import BackfillDataError

SERIES_FILE = Path(__file__).with_name("series.json")


class Closed(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Series(Closed):
    symbol: str = Field(pattern=r"^[A-Z0-9]+USDT$")
    type: Literal["trade", "orderbook", "klines", "funding", "openinterest", "longshortratio"]
    interval: Optional[Literal["1m", "5m", "15m"]] = None
    start: date

    @property
    def key(self):
        return self.symbol, self.type, self.interval


class Declaration(Closed):
    series: List[Series] = Field(min_length=1)
    absences: list = Field(default_factory=list)

    @model_validator(mode="after")
    def consistent(self):
        if len({item.key for item in self.series}) != len(self.series):
            raise ValueError("duplicate series")
        if any((item.type == "klines") != (item.interval is not None) for item in self.series):
            raise ValueError("interval belongs to klines only")
        return self


def unique_keys(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate JSON key")
    return dict(pairs)


def load_starts(series):
    """First day of each of `series`; any defect in the file fails before network use."""
    try:
        text = SERIES_FILE.read_text(encoding="utf-8")
        json.loads(text, object_pairs_hook=unique_keys)  # pydantic keeps the last duplicate silently.
        starts = {item.key: item.start for item in Declaration.model_validate_json(text).series}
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
        return starts
    raise BackfillDataError(f"Invalid series declaration: {reason}")
