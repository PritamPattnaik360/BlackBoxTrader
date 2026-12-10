"""
Entry-filter report: for each news/event filter, closed day trades it flagged vs the ones it didn't,
and whether it has earned "enforce" (app/services/filters/report.py has the rules).

    cd backend; python ../scripts/filter_report.py
"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.filters.report import load_report  # noqa: E402


def _fmt(s: dict) -> str:
    if not s["count"]:
        return "      -"
    return f"{s['count']:4}  {s['win_rate']:5.0%}  {s['total_pnl']:+10,.2f}  {s['avg_pnl']:+8,.2f}"


def main() -> None:
    rows = asyncio.run(load_report())
    if not rows:
        print("No closed day trades with filter data yet. Filters record from the first trade after deploy.")
        return
    head = "   n   win      total       avg"
    print(f"{'filter':12} {'flagged:' + head:42} {'not flagged:' + head:42} suggestion")
    for r in rows:
        print(f"{r['filter']:12} {_fmt(r['flagged']):42} {_fmt(r['unflagged']):42} {r['suggestion']}")
        print(f"{'':12} {r['why']}")
        for e in r["examples"]:
            print(f"{'':14}{e['ticker']:6} {e['pnl']:+9,.2f}  {e['reason'][:90]}")


if __name__ == "__main__":
    main()
