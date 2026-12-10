"""
Entry filters: news- and event-based checks on a NEW day-trade or short entry (never on exits).

Each filter has a mode, `settings.<name>_filter_mode`:
  off      not evaluated
  log      evaluated; a hit is logged and saved on the journal row, but the trade still goes ahead
  enforce  a hit skips the trade, with the filter's reason

Log mode is how a filter earns its place: the trades it WOULD have skipped still happen, so the
day-trade journal shows whether skipping them would have saved or cost money
(scripts/filter_report.py). A filter that errors or lacks data never blocks a trade.
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from app.config import settings

logger = logging.getLogger(__name__)

MODES = ("off", "log", "enforce")


@dataclass(frozen=True)
class EntryContext:
    ticker: str
    side: str                      # "long" | "short"
    now_et: datetime
    components: dict = field(default_factory=dict)   # the signal's quant components (may be empty)


@dataclass(frozen=True)
class Verdict:
    name: str
    reason: str
    mode: str                      # "log" | "enforce" at the time it fired


FilterFn = Callable[[EntryContext], "str | None"]
_REGISTRY: dict[str, FilterFn] = {}


def register(name: str) -> Callable[[FilterFn], FilterFn]:
    """Decorator: a filter returns a reason string when the entry looks risky, else None."""
    def deco(fn: FilterFn) -> FilterFn:
        _REGISTRY[name] = fn
        return fn
    return deco


def registered() -> list[str]:
    return list(_REGISTRY)


def _configured_mode(name: str) -> str:
    return getattr(settings, f"{name}_filter_mode", "off")


def mode(name: str) -> str:
    m = str(_configured_mode(name)).lower()
    return m if m in MODES else "off"


def evaluate(ctx: EntryContext) -> tuple[list[Verdict], list[str]]:
    """Blocking (filters may fetch news or earnings dates). Returns (hits, names of filters that ran)."""
    hits: list[Verdict] = []
    ran: list[str] = []
    for name, fn in _REGISTRY.items():
        m = mode(name)
        if m == "off":
            continue
        try:
            reason = fn(ctx)
        except Exception as e:
            logger.warning(f"[FILTER] {name} failed for {ctx.ticker} — ignored: {e}")
            continue
        ran.append(name)
        if reason:
            hits.append(Verdict(name, reason, m))
            logger.info(f"[FILTER] {name} {'BLOCKS' if m == 'enforce' else 'would skip'} "
                        f"{ctx.side} {ctx.ticker}: {reason}")
    return hits, ran


def first_enforced(hits: list[Verdict]) -> Verdict | None:
    return next((v for v in hits if v.mode == "enforce"), None)


def as_features(hits: list[Verdict], ran: list[str]) -> dict:
    """What goes on the journal row: which filters ran, and what each one flagged."""
    return {"filters": {v.name: v.reason for v in hits}, "filters_ran": ran}
