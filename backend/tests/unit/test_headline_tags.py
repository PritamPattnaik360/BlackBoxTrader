"""Headline tagger: real headlines from the bot's own news history, including ones that used to misfire."""
import pytest

from app.services.nlp_engine.headline_tags import RED_FLAGS, macro_topics, red_flags, tag


@pytest.mark.parametrize("headline, expected", [
    ("Guerrilla RF, Inc. Announces Closing of Public Offering of Common Stock - Nasdaq", "offering"),
    ("XYZ Prices $200 Million Offering of Common Stock", "offering"),
    ("Charles River Laboratories Prices Offering of $1.0 Billion Convertible Senior Notes", "offering"),
    ("Retailer files for bankruptcy protection after sales slump", "bankruptcy"),
    ("Nvidia stock key levels to watch as DOJ probe extends the selloff - Yahoo Finance", "investigation"),
    ("Nvidia Shares Fall 1.3% Following Report of US Investigation Into Former Megaspeed Executive", "investigation"),
    ("Biotech receives Nasdaq deficiency notice over minimum bid price", "delisting"),
    ("Lululemon Ditches Shoes and Cuts Outlook and Wall Street Still Isn't Buying It", "guidance_cut"),
    ("Hormel Foods (NYSE:HRL) Stock Gets Downgrade from Barclays - MarketBeat", "downgrade"),
    ("Drugmaker gets complete response letter from FDA for lead candidate", "fda_reject"),
    ("Exchange halts trading in shares pending news", "halt"),
    ("Freedom Holding stock dropped after SEC lawsuit alleging securities fraud", "fraud"),
    ("Short-seller report targets AppLovin", "fraud"),
])
def test_red_flags_found(headline, expected):
    assert expected in red_flags(headline)


@pytest.mark.parametrize("headline", [
    # each of these was flagged by an earlier version of the rules
    "Charles River Laboratories (CRL) Lines Up $1 Billion In Convertible Notes",       # CRL is the ticker
    "KR,CRL,ATO,BIIB,MAR | Stock Prices | Quote Comparison - Yahoo Finance",
    "Bank of America Hosts 2,700 Scaminars in 2026, Will Expand Scam and Fraud Education Program",
    "Jeff Bezos, in 2018, predicted Amazon will eventually 'go bankrupt' and he gave a date",
    "Apple Prices Offering of $5 Billion Senior Notes",                                 # debt, not dilution
    "Startup closes non-dilutive financing round",
    "Factory production halted after storm",
    "Jack Henry Investigation Notice: SueWallSt Notifies Investors of Pending Investigation Into Jack Henry",
    "INVESTOR ALERT: Pomerantz Law Firm Investigates Claims On Behalf of Investors of XYZ",
    "Apple Restores Services Following Brief Outage",
])
def test_no_false_red_flags(headline):
    assert red_flags(headline) == set()


@pytest.mark.parametrize("headline, expected", [
    ("Broadcom gives upbeat outlook, tops revenue and earnings estimates", "earnings_beat"),
    ("UiPath Q3 Earnings & Revenues Beat Estimates, Stock Declines 8.5%", "earnings_beat"),
    ("Retailer misses estimates as holiday demand fades", "earnings_miss"),
    ("Okta Lifts Outlook as Revenue Grows, AI Offerings Ramp Up - WSJ", "guidance_raise"),
    ("Roblox stock jumps on BofA upgrade to Buy", "upgrade"),
    ("Chipmaker agrees to acquire rival for $4 billion", "mna"),
    ("FDA approves new obesity drug from Lilly", "fda_approve"),
    ("GoDaddy Pairs a Debt Sale With a USD 750 Million Buyback", "buyback"),
])
def test_event_types(headline, expected):
    assert expected in tag(headline)


def test_mixed_headline_keeps_both_sides():
    t = tag("lululemon Beats Q3 Earnings Estimates, Cuts Outlook on Soft Demand")
    assert {"earnings_beat", "guidance_cut"} <= t


@pytest.mark.parametrize("headline, expected", [
    ("Stock Market Today: Tech Futures Bounce Ahead Of Fed Meet", "fed_rates"),
    ("The dollar is breaking out ahead of the Fed and key inflation data", "inflation"),
    ("Stocks End Sharply Lower on Tech Worries and Weak US Payrolls", "jobs"),
    ("Taiwan weighs tighter export controls on advanced chips", "tariffs"),
    ("Oil jumps after missile strikes near shipping lanes", "geopolitics"),
    ("A Government Shutdown Could Hit Dec. 11, the Same Week as the Fed Decision and CPI", "shutdown"),
])
def test_macro_topics(headline, expected):
    assert expected in macro_topics(headline)


@pytest.mark.parametrize("headline", [
    "Console makers fight a price war over the holidays",
    "Is it time to buy Nvidia stock?",
])
def test_no_false_macro_or_mna(headline):
    assert "geopolitics" not in tag(headline) and "mna" not in tag(headline)


def test_empty_and_red_flag_set():
    assert tag("") == set() and red_flags(None or "") == set()
    assert "downgrade" in RED_FLAGS and "upgrade" not in RED_FLAGS
