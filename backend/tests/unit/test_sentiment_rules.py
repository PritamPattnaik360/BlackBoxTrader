"""Built-in headline sentiment (replaced FinBERT): direction, negation, hedges, tags and output shape."""
import ast
from pathlib import Path

import pytest

from app.services.nlp_engine import sentiment
from app.services.nlp_engine.sentiment import label_to_score, score_text, score_texts


@pytest.mark.parametrize("headline", [
    "Roblox stock jumps on BofA upgrade to Buy",
    "SentinelOne Stock Surges Nearly 20% as Cybersecurity Firm Lifts Annual Outlook",
    "Broadcom gives upbeat outlook, tops revenue and earnings estimates",
    "Tesla registrations jump in Sweden, Norway and Denmark",
    "Chipmaker wins $2 billion contract from US Army",
    "Nvidia hits record high as AI demand accelerates",
    "Shares up 12% after better-than-expected quarter",
])
def test_positive(headline):
    assert score_text(headline) >= sentiment.LABEL_THRESHOLD


@pytest.mark.parametrize("headline", [
    "Tesla Stock Extends Brutal Selloff as SpaceX Merger Collapse Triggers Fresh Downgrades",
    "Amazon (AMZN) Stock Slips As Q3 Earnings Reflect Profit Reset",
    "CoreWeave, Nebius, and Iren stocks sink as analyst cuts neocloud spending forecast",
    "Retailer misses estimates as holiday demand fades",
    "Guerrilla RF Announces Closing of Public Offering of Common Stock",
    "Drugmaker plunges 40% after FDA issues complete response letter",
    "Analyst cuts price target on Apple",
])
def test_negative(headline):
    assert score_text(headline) <= -sentiment.LABEL_THRESHOLD


@pytest.mark.parametrize("headline", [
    "Apple Developing Robotic Smart Display Device",
    "Nvidia 10-Q filing deadline; Fed decision ahead - what's moving markets",
    "Marsh Executives Confirmed as Speakers for ClimateTech Connect 2027",
    "",
])
def test_neutral(headline):
    assert abs(score_text(headline)) < sentiment.LABEL_THRESHOLD


def test_negation_flips():
    assert score_text("FDA approves drug") > 0
    assert score_text("FDA has not approved the drug yet") < 0
    assert score_text("Company fails to beat estimates") < 0


def test_hedge_halves():
    plain = score_text("Stock soars on takeover")
    assert 0 < score_text("Stock could soar on takeover?") < plain


def test_red_flag_outweighs_upbeat_words():
    assert score_text("Biotech shares rise despite share offering") < 0


def test_publisher_suffix_ignored():
    assert score_text("Stock surges - Seeking Alpha") == score_text("Stock surges")


def test_shape_matches_what_aggregator_expects():
    out = score_texts(["Stock soars", "Stock plunges", "Company names new CFO"])
    assert [r["label"] for r in out] == ["positive", "negative", "neutral"]
    assert all(0 <= r["score"] <= 1 for r in out)
    assert label_to_score(out[0]["label"], out[0]["score"]) > 0 > label_to_score(out[1]["label"], out[1]["score"])
    assert label_to_score("neutral", 0.9) == 0.0
    assert score_texts([]) == []


def test_no_ml_model_imports_in_app():
    """The bot scores news with its own rules: nothing in the app may pull in torch or transformers."""
    app_dir = Path(__file__).resolve().parents[2] / "app"
    offenders = []
    for py in app_dir.rglob("*.py"):
        tree = ast.parse(py.read_bytes().decode("utf-8", errors="replace"))   # config.py has a stray cp1252 byte
        for node in ast.walk(tree):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            if any(n.split(".")[0] in ("torch", "transformers") for n in names):
                offenders.append(str(py.relative_to(app_dir)))
    assert offenders == []
