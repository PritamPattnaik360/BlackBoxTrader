import numpy as np
import pandas as pd

from app.services.nlp_engine import news_model as nm

GOOD = ["wins contract", "expands partnership", "record backlog"]
BAD = ["delays shipment", "loses customer", "cuts outlook"]
DULL = ["announces webinar", "to present at conference", "files report"]


def _rows(n, seed):
    rng = np.random.default_rng(seed)
    rows = []
    for _ in range(n):
        k = rng.integers(3)
        words = (GOOD, BAD, DULL)[k][rng.integers(3)]
        ret = (0.004 if k == 0 else -0.004 if k == 1 else 0.0) + rng.normal(scale=0.01)
        rows.append({"headline": f"Company {rng.integers(500)} {words}", "summary": "", "n_symbols": 1,
                     "prior_ret": 0.0, "prior_day_ret": 0.0, "minute": int(rng.integers(390)), "ret": ret})
    return pd.DataFrame(rows)


def test_model_learns_which_words_move_prices():
    train, test = _rows(4000, 0), _rows(1000, 1)
    model = nm.NewsModel().fit(train, (train["ret"] > 0).astype(int).to_numpy())
    p = model.predict(test)
    assert pd.Series(p).corr(test["ret"], method="spearman") > 0.2
    good = model.predict(pd.DataFrame([{"headline": "Acme wins contract", "summary": "", "n_symbols": 1,
                                        "prior_ret": 0, "prior_day_ret": 0, "minute": 60}]))[0]
    bad = model.predict(pd.DataFrame([{"headline": "Acme cuts outlook", "summary": "", "n_symbols": 1,
                                       "prior_ret": 0, "prior_day_ret": 0, "minute": 60}]))[0]
    assert good > 0.5 > bad


def test_dense_features_include_rule_score_tags_and_context():
    df = pd.DataFrame([{"headline": "Acme announces $2 billion stock offering", "summary": "Dilution ahead.",
                        "n_symbols": 2, "prior_ret": 0.02, "prior_day_ret": -0.05, "minute": 195}])
    d = nm.dense_features(df)
    assert list(d.columns) == nm.DENSE
    assert d.loc[0, "tag_offering"] == 1.0
    assert d.loc[0, "rule_headline"] < 0
    assert d.loc[0, "has_summary"] == 1.0 and d.loc[0, "minute"] == 0.5
    assert d.loc[0, "prior_ret"] == 2.0


def test_context_columns_are_optional():
    df = pd.DataFrame([{"headline": "Acme names new CFO", "summary": ""}])
    d = nm.dense_features(df)
    assert (d[nm.CONTEXT] == 0).all().all()


def test_save_and_load_round_trip(tmp_path):
    train = _rows(500, 2)
    model = nm.NewsModel().fit(train, (train["ret"] > 0).astype(int).to_numpy())
    model.info = {"target": "session_30m"}
    path = tmp_path / "m.joblib"
    nm.save(model, path)
    loaded = nm.load(path)
    assert loaded.info == {"target": "session_30m"}
    np.testing.assert_allclose(loaded.predict(train.head(20)), model.predict(train.head(20)))
    assert nm.load(tmp_path / "missing.joblib") is None
