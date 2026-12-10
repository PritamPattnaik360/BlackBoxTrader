"""
Compare the built-in headline scorer with the FinBERT labels stored on past signals.

FinBERT is not ground truth: this only checks the rules aren't broken. The number that matters is
how often the two point in OPPOSITE directions (one says positive, the other negative).

    cd backend; python ../scripts/compare_sentiment.py [--since 2026-11-01] [--examples 15]
"""
import argparse
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.nlp_engine.sentiment import score_texts  # noqa: E402

LABELS = ("negative", "neutral", "positive")


def load(since: str) -> dict[str, str]:
    """Unique headline → the FinBERT label stored with it."""
    con = sqlite3.connect(ROOT / "backend" / "blackbox.db")
    out: dict[str, str] = {}
    for (raw,) in con.execute("select raw_headlines from signal where created_at >= ?", (since,)):
        try:
            items = json.loads(raw).get("headlines", [])
        except Exception:
            continue
        for h in items:
            if isinstance(h, dict) and h.get("title") and h.get("score") in LABELS:
                out.setdefault(h["title"], h["score"])
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-11-01")
    ap.add_argument("--examples", type=int, default=12)
    args = ap.parse_args()

    stored = load(args.since)
    titles = list(stored)
    ours = [r["label"] for r in score_texts(titles)]
    pairs = Counter(zip((stored[t] for t in titles), ours))
    n = len(titles)

    print(f"{n} unique headlines since {args.since}\n")
    print(f"{'FinBERT \\ ours':>16}" + "".join(f"{l:>10}" for l in LABELS))
    for a in LABELS:
        print(f"{a:>16}" + "".join(f"{pairs[(a, b)]:>10}" for b in LABELS))
    agree = sum(pairs[(l, l)] for l in LABELS)
    opposite = pairs[("positive", "negative")] + pairs[("negative", "positive")]
    print(f"\nsame label      {agree / n:6.1%}")
    print(f"opposite sides  {opposite / n:6.1%}   (target < 5%)")
    print(f"ours neutral    {sum(pairs[(l, 'neutral')] for l in LABELS) / n:6.1%}"
          f"   FinBERT neutral {sum(pairs[('neutral', l)] for l in LABELS) / n:6.1%}")

    for a, b in (("positive", "negative"), ("negative", "positive")):
        ex = [t for t, o in zip(titles, ours) if stored[t] == a and o == b][: args.examples]
        print(f"\n-- FinBERT {a}, ours {b} ({pairs[(a, b)]})")
        for t in ex:
            print("   ", t[:130])


if __name__ == "__main__":
    main()
