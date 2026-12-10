"""
Headline tagger: keyword rules that say WHAT a headline is about, alongside FinBERT's positive/negative.

Three families:
  RED_FLAGS    deal-breakers for opening a long (share offering, bankruptcy, investigation, ...)
  EVENT_TYPES  company events (earnings beat/miss, guidance, M&A, analyst action, FDA, buyback)
  MACRO        market-wide topics (Fed/rates, inflation, jobs, tariffs, geopolitics, bank stress, ...)

Rules favour precision over recall: a red flag can block a trade once its filter is enforced,
so a vague word ("cut", "probe" in a product context) must not trigger on its own.
"""
import re

_RULES: dict[str, str] = {
    # ── red flags ─────────────────────────────────────────────────────────────
    # Share sales dilute holders; a plain debt sale ("prices offering of senior notes") does not, a convertible one can
    "offering":      r"\b(public|secondary|stock|share|equity|common stock|direct|registered direct|at-the-market|atm)\s+offering\b"
                     r"|\boffering\s+of\b(?:[^.]|\.\d){0,40}\b(shares|common stock|ads|units|convertible)\b",
    "bankruptcy":    r"\b(files?|filed|filing)\s+for\s+bankruptcy\b|\bbankruptcy\s+(protection|filing|court)\b"
                     r"|\bchapter\s+(11|7)\b|\binsolven(t|cy)\b|\bgoing[- ]concern\b",
    "investigation": r"\b(sec|doj|ftc|justice department|federal)\b[^.]{0,40}\b(probe|investigat\w*|subpoena\w*)\b"
                     r"|\b(probe|investigation)\s+(into|of)\b|\bclass[- ]action\b|\bsubpoena\w*\b",
    "delisting":     r"\bdelist(ing|ed)?\b|\bnon-?compliance\b[^.]{0,40}\b(nasdaq|nyse)\b"
                     r"|\b(nasdaq|nyse)\b[^.]{0,40}\bdeficiency\s+notice\b",
    "guidance_cut":  r"\b(cuts?|lowers?|slashes?|reduces?|withdraws?)\b[^.]{0,30}\b(guidance|outlook|forecast)\b"
                     r"|\b(guidance|outlook|forecast)\s+(cut|lowered|slashed|withdrawn)\b|\bprofit warning\b",
    "downgrade":     r"\bdowngrade[sd]?\b|\bcuts?\b[^.]{0,20}\bto\s+(sell|underperform|underweight|neutral|hold)\b",
    "fda_reject":    r"\bcomplete response letter\b|\bfda\b[^.]{0,40}\b(rejects?|declines?|refuses?)\b"
                     r"|\bclinical hold\b|\b(trial|study)\b[^.]{0,30}\b(fails?|failed|misses?|missed)\b",
    "halt":          r"\btrading\s+(halt(ed)?|suspend(ed)?|suspension)\b|\bhalts?\s+trading\b",
    "fraud":         r"\b(securities|accounting|alleged|accused of|charged with)\s+fraud\b"
                     r"|\bfraud\s+(charges?|allegations?|probe|lawsuit|case)\b|\baccounting\s+(irregularit\w+|issues?)\b"
                     r"|\brestate[sd]?\s+(earnings|results|financials)\b|\brestatement\b"
                     r"|\bshort[- ]sell(er|ing)\s+(report|attack)\b",
    # ── event types ───────────────────────────────────────────────────────────
    "earnings_beat":  r"\b(beats?|tops?|exceeds?|surpass\w*)\b[^.]{0,40}\b(estimates?|expectations?|consensus|views?)\b",
    "earnings_miss":  r"\b(miss(es|ed)?|falls? short of|below)\b[^.]{0,40}\b(estimates?|expectations?|consensus|views?)\b",
    "guidance_raise": r"\b(raises?|lifts?|boosts?|hikes?|ups)\b[^.]{0,30}\b(guidance|outlook|forecast)\b",
    "mna":            r"\b(to acquire|acquires|acquisition of|merger|to merge|buyout|takeover bid|takeover offer)\b",
    "upgrade":        r"\bupgrade[sd]?\b|\braises?\b[^.]{0,20}\bto\s+(buy|outperform|overweight)\b",
    "fda_approve":    r"\bfda\b[^.]{0,40}\b(approv\w+|clears?|clearance|grants?)\b",
    "buyback":        r"\b(buyback|share repurchase|repurchase program)\b",
    # ── macro topics ──────────────────────────────────────────────────────────
    "fed_rates":   r"\b(fed|fomc|federal reserve|powell|rate (hike|cut|decision)|interest rates?|treasury yields?)\b",
    "inflation":   r"\b(inflation|cpi|ppi|pce|consumer prices?)\b",
    "jobs":        r"\b(payrolls?|nonfarm|jobless claims|unemployment rate|jobs report)\b",
    "tariffs":     r"\btariffs?\b|\btrade war\b|\bexport (ban|controls?|curbs?)\b",
    "geopolitics": r"\bwar\s+(in|with|on)\s+[A-Z]|\b(invasion|missiles?|airstrikes?|military strikes?|ceasefire)\b"
                   r"|\bsanctions?\s+(on|against)\b",
    "bank_stress": r"\bbank (run|failure|collapse)\b|\bdeposit (flight|outflows?)\b|\bfdic\b[^.]{0,30}\b(seiz\w+|takeover)\b",
    "shutdown":    r"\bgovernment shutdown\b|\bdebt ceiling\b|\bdefault\b[^.]{0,20}\b(u\.?s\.?|treasury)\b",
    "recession":   r"\brecession\b|\bgdp\b[^.]{0,30}\b(contract\w*|shrink\w*|negative)\b",
}

RED_FLAGS = frozenset({"offering", "bankruptcy", "investigation", "delisting", "guidance_cut",
                       "downgrade", "fda_reject", "halt", "fraud"})
EVENT_TYPES = frozenset({"earnings_beat", "earnings_miss", "guidance_raise", "mna", "upgrade",
                         "fda_approve", "buyback"})
MACRO = frozenset({"fed_rates", "inflation", "jobs", "tariffs", "geopolitics", "bank_stress",
                   "shutdown", "recession"})

_COMPILED = {name: re.compile(rx, re.IGNORECASE) for name, rx in _RULES.items()}

# Law-firm press releases ("investor alert", "notifies investors of investigation", "lead plaintiff deadline")
# are advertising, not news: they repeat for weeks after any drop. Their legal tags are dropped.
_LAW_FIRM_AD = re.compile(
    r"\b(law firm|shareholder alert|investor alert|securities alert|investors? (notice|alert|reminder)"
    r"|notifies investors|investigation notice|lead plaintiff|class action (deadline|reminder|filed on behalf)"
    r"|deadline alert|rosen law|pomerantz|levi & korsinsky|bragar|faruqi|glancy|kessler topaz|robbins geller"
    r"|bronstein|schall law|suewallst|bernstein liebhard|kirby mcinerney|portnoy law)\b",
    re.IGNORECASE)
_LEGAL_TAGS = frozenset({"investigation", "fraud"})


def tag(text: str) -> set[str]:
    """Every tag whose rule matches the text (headline, or headline + summary)."""
    if not text:
        return set()
    tags = {name for name, rx in _COMPILED.items() if rx.search(text)}
    if tags & _LEGAL_TAGS and _LAW_FIRM_AD.search(text):
        tags -= _LEGAL_TAGS
    return tags


def red_flags(text: str) -> set[str]:
    return tag(text) & RED_FLAGS


def macro_topics(text: str) -> set[str]:
    return tag(text) & MACRO
