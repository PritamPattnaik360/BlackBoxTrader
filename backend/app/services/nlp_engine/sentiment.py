"""
Headline sentiment, scored with built-in rules: no model, no download, nothing leaves the machine.

How a headline is scored:
  1. Phrases first ("record high", "price target cut", "shares up 5%"), then single words from the
     financial word lists below. Each carries a weight: "soars" counts more than "rises".
  2. A negator up to 3 words before a sentiment word flips it ("not approved", "fails to beat").
  3. The headline tagger (headline_tags) adds weight for what the story IS: a red flag (offering,
     bankruptcy, investigation, ...) pulls hard negative; a beat, raised guidance, upgrade or FDA
     approval pulls positive.
  4. Hedged headlines ("may", "could", "reportedly", a question) count half.
  5. tanh squashes the total into -1..1.

score_texts() keeps the shape the old FinBERT pipeline returned ({label, score}), so
aggregator.generate_signal works unchanged; label_to_score() turns that back into -1..1.
"""
import math
import re

from app.services.nlp_engine.headline_tags import RED_FLAGS, tag

LABEL_THRESHOLD = 0.15   # |value| below this is "neutral"
SCALE = 2.0              # value = tanh(raw / SCALE): raw 1 → 0.46, 2 → 0.76, 3 → 0.91

# ── phrases (checked before words; their words are then not counted again) ─────────────────────────
PHRASES: dict[str, float] = {
    r"record (high|highs|revenue|sales|profit|earnings|quarter|results)": 2.0,
    r"all[- ]time highs?": 2.0,
    r"(shares|stock|stocks)\s+(are\s+)?up\s+\d": 1.5,
    r"\bup\s+\d+(\.\d+)?\s*%": 1.5,
    r"(shares|stock|stocks)\s+(are\s+)?down\s+\d": -1.5,
    r"\bdown\s+\d+(\.\d+)?\s*%": -1.5,
    r"price target (raised|hike|boost)|raises (its |the )?price target|(lifts|boosts) (its |the )?price target": 1.5,
    r"price target (cut|lowered)|(cuts|lowers|slashes) (its |the )?price target": -1.5,
    r"better[- ]than[- ]expected": 1.5,
    r"worse[- ]than[- ]expected": -1.5,
    r"strong (demand|growth|results|quarter|sales)": 1.5,
    r"weak (demand|growth|results|quarter|sales|guidance)": -1.5,
    r"52[- ]week (high|highs)": 1.0,
    r"52[- ]week (low|lows)": -1.0,
    r"(sell|selling)[- ]off": -1.5,
    r"lay(s|ing)? off|job cuts": -1.0,
    r"wins? (a |the )?(contract|deal|order|award)": 1.5,
    r"beaten[- ]down": -0.5,
    r"short squeeze": 1.0,
    r"cash burn": -1.0,
    r"rate hike": -1.0,
}

# ── words ──────────────────────────────────────────────────────────────────────────────────────────
POSITIVE: dict[str, float] = {}
NEGATIVE: dict[str, float] = {}


def _add(table: dict[str, float], weight: float, words: str) -> None:
    for w in words.split():
        table[w] = weight


_add(POSITIVE, 2.0, "soar soars soared soaring surge surges surged surging skyrocket skyrockets skyrocketed "
                    "skyrocketing rocket rockets rocketed blowout smashes smashed breakthrough")
_add(POSITIVE, 1.5, "jump jumps jumped jumping rally rallies rallied rallying beat beats tops topped exceed "
                    "exceeds exceeded exceeding outperform outperforms outperformed upgrade upgrades upgraded "
                    "bullish approval approves approved boost boosts boosted robust stellar spikes spiked "
                    "accelerates accelerated accelerating outperformance")
_add(POSITIVE, 1.0, "rise rises rose rising gain gains gained gaining climb climbs climbed climbing advance "
                    "advances advanced strong stronger strongest growth grows grew growing expand expands "
                    "expanded expanding expansion profitable profitability upbeat optimistic "
                    "optimism positive rebound rebounds rebounded recover recovers recovered recovery bounce "
                    "bounces bounced wins won award awarded partnership partners launches launched dividend "
                    "buyback upside higher momentum milestone tailwind tailwinds demand improves improved "
                    "improving improvement")
# "profit" alone is often neutral ("profit reset", "profit-taking"), so it only leans positive
_add(POSITIVE, 0.5, "deal deals contract opportunity opportunities raises raised lifts lifted profit profits "
                    "restores restored resumes resumed")

_add(NEGATIVE, 2.0, "plunge plunges plunged plunging plummet plummets plummeted plummeting crash crashes crashed "
                    "crashing tank tanks tanked tanking collapse collapses collapsed collapsing nosedive "
                    "bankrupt bankruptcy fraud default defaults")
_add(NEGATIVE, 1.5, "tumble tumbles tumbled tumbling slump slumps slumped slumping sink sinks sank sinking "
                    "miss misses missed downgrade downgrades downgraded lawsuit lawsuits sues sued probe "
                    "investigation recall recalls recalled warns warning warnings disappoint disappoints "
                    "disappointed disappointing disappointment bearish shortfall selloff underperform "
                    "underperforms underperformed slashes slashed halts halted")
_add(NEGATIVE, 1.0, "fall falls fell falling drop drops dropped dropping decline declines declined declining "
                    "slide slides slid sliding weak weaker weakest weakness lower loss losses losing lose "
                    "slowdown slows slowing slower concern concerns fear fears worries worry worried "
                    "pressure pressured headwind headwinds delay delays delayed layoffs downturn struggles "
                    "struggling struggle cuts dip dips dipped slip slips slipped slipping sluggish fined penalty penalties "
                    "shrink shrinks shrank shrinking deficit")
_add(NEGATIVE, 0.5, "risk risks risky volatile volatility uncertainty uncertain caution cautious lags lagging "
                    "outage tariff tariffs")

NEGATORS = frozenset("not no never without fails fail failed failing lacks lack lacking cannot isn't wasn't "
                     "aren't doesn't didn't won't can't".split())
HEDGES = re.compile(r"\b(may|might|could|would|reportedly|rumor|rumors|rumored|considering|weighs|eyes|"
                    r"explores|mulls|if)\b|\?", re.IGNORECASE)
NEGATION_WINDOW = 3

TAG_WEIGHTS: dict[str, float] = {
    **{t: -2.0 for t in RED_FLAGS},
    "earnings_beat": 1.5, "guidance_raise": 1.5, "upgrade": 1.5, "fda_approve": 1.5,
    "earnings_miss": -1.5, "guidance_cut": -1.5,
}

_PHRASES = [(re.compile(rx, re.IGNORECASE), w) for rx, w in PHRASES.items()]
_PUBLISHER_SUFFIX = re.compile(r"\s+[-|]\s+[^-|]{2,60}$")   # "... - MarketBeat", "... | Reuters"
_TOKEN = re.compile(r"[a-z]+(?:'[a-z]+)?")


def score_text(text: str) -> float:
    """One headline → sentiment in -1..1 (0 = neutral or nothing recognised)."""
    if not text:
        return 0.0
    clean = _PUBLISHER_SUFFIX.sub("", text.strip())
    raw = 0.0

    # Phrases, then blank them out so their words aren't counted twice
    for rx, w in _PHRASES:
        if rx.search(clean):
            raw += w
            clean = rx.sub(" ", clean)
    tokens = _TOKEN.findall(clean.lower())

    for i, tok in enumerate(tokens):
        w = POSITIVE.get(tok) or (-NEGATIVE[tok] if tok in NEGATIVE else 0.0)
        if not w:
            continue
        if any(t in NEGATORS for t in tokens[max(0, i - NEGATION_WINDOW):i]):
            w = -0.8 * w   # "not approved", "fails to beat": flipped, a little weaker than the plain opposite
        raw += w

    negated = any(t in NEGATORS for t in tokens)
    for t in tag(text):
        w = TAG_WEIGHTS.get(t, 0.0)
        if w > 0 and negated:
            continue   # the tag rules don't see negation: "FDA has not approved" must not count as an approval
        raw += w

    if HEDGES.search(text):
        raw *= 0.5
    return math.tanh(raw / SCALE)


def score_texts(texts: list[str]) -> list[dict]:
    """Return list of {label, score} for each text. label ∈ {positive, neutral, negative};
    score is the strength (|value|) for positive/negative, like the classifier this replaced."""
    out = []
    for text in texts:
        v = score_text(text)
        if v >= LABEL_THRESHOLD:
            out.append({"label": "positive", "score": round(v, 4)})
        elif v <= -LABEL_THRESHOLD:
            out.append({"label": "negative", "score": round(-v, 4)})
        else:
            out.append({"label": "neutral", "score": round(1 - abs(v), 4)})
    return out


def label_to_score(label: str, confidence: float) -> float:
    """Convert a label + strength to a -1..1 float."""
    label = label.lower()
    if label == "positive":
        return confidence
    if label == "negative":
        return -confidence
    return 0.0
