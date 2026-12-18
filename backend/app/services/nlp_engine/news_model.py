"""
News reaction model: the chance a stock beats SPY after a headline about it.

Trained from scratch on our own data (Alpaca's headline archive + the stock's price bars,
scripts/train_news_model.py); no pretrained or outside model. Inputs:
  * the words and word pairs of the headline and the start of its summary (hashed, tf-idf)
  * the in-repo rule score (sentiment.score_text) and headline tags (headline_tags.tag)
  * context: how many stocks the story names, how far the stock moved vs SPY just before
    the headline, the time of day
Output: P(stock beats SPY over the label's horizon), as a probability.

The fitted model is saved to data/models/news_model.joblib with its walk-forward test results.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import sparse

from app.services.nlp_engine import headline_tags, sentiment

logger = logging.getLogger(__name__)

MODEL_PATH = Path(__file__).parents[4] / "data" / "models" / "news_model.joblib"
N_HASH = 2 ** 18
SUMMARY_CHARS = 300
TAGS = sorted(headline_tags.RED_FLAGS | headline_tags.EVENT_TYPES | headline_tags.MACRO)
CONTEXT = ["prior_ret", "prior_day_ret", "minute", "n_symbols"]
DENSE = ["rule_headline", "rule_summary", "has_summary", *CONTEXT, *(f"tag_{t}" for t in TAGS)]


def text_of(headline: str, summary: str) -> str:
    return f"{headline or ''} . {(summary or '')[:SUMMARY_CHARS]}"


def dense_features(df: pd.DataFrame) -> pd.DataFrame:
    """Rule score, tags and context for rows with headline, summary and the CONTEXT columns."""
    out = pd.DataFrame(index=df.index)
    out["rule_headline"] = [sentiment.score_text(h) for h in df["headline"]]
    out["rule_summary"] = [sentiment.score_text(s[:SUMMARY_CHARS]) if s else 0.0 for s in df["summary"]]
    out["has_summary"] = (df["summary"].str.len() > 0).astype(float)
    for c in CONTEXT:
        out[c] = df[c].astype(float).fillna(0.0) if c in df else 0.0
    out["n_symbols"] = np.log1p(out["n_symbols"])
    out["prior_ret"] = out["prior_ret"].clip(-0.1, 0.1) * 100
    out["prior_day_ret"] = out["prior_day_ret"].clip(-0.2, 0.2) * 100
    out["minute"] = out["minute"] / 390.0
    tags = [headline_tags.tag(f"{h} {s[:SUMMARY_CHARS]}") for h, s in zip(df["headline"], df["summary"])]
    for t in TAGS:
        out[f"tag_{t}"] = [1.0 if t in ts else 0.0 for ts in tags]
    return out[DENSE]


@dataclass
class NewsModel:
    """tf-idf over hashed word n-grams + dense features -> logistic regression."""
    C: float = 0.5
    info: dict = field(default_factory=dict)

    def __post_init__(self):
        from sklearn.feature_extraction.text import HashingVectorizer, TfidfTransformer
        from sklearn.preprocessing import StandardScaler
        self.hasher = HashingVectorizer(n_features=N_HASH, ngram_range=(1, 2), alternate_sign=False,
                                        norm=None, token_pattern=r"(?u)\b[a-zA-Z][a-zA-Z']+\b")
        self.tfidf = TfidfTransformer(sublinear_tf=True)
        self.scaler = StandardScaler()
        self.clf = None

    def _matrix(self, df: pd.DataFrame, fit: bool) -> sparse.csr_matrix:
        counts = self.hasher.transform([text_of(h, s) for h, s in zip(df["headline"], df["summary"])])
        text = self.tfidf.fit_transform(counts) if fit else self.tfidf.transform(counts)
        d = dense_features(df).to_numpy()
        d = self.scaler.fit_transform(d) if fit else self.scaler.transform(d)
        return sparse.hstack([text, sparse.csr_matrix(d)]).tocsr()

    def fit(self, df: pd.DataFrame, y: np.ndarray, weight: np.ndarray | None = None) -> "NewsModel":
        from sklearn.linear_model import LogisticRegression
        X = self._matrix(df, fit=True)
        self.clf = LogisticRegression(C=self.C, max_iter=2000, solver="liblinear")
        self.clf.fit(X, y, sample_weight=weight)
        return self

    def predict(self, df: pd.DataFrame) -> np.ndarray:
        """P(stock beats SPY) for each row."""
        return self.clf.predict_proba(self._matrix(df, fit=False))[:, 1]

    def top_terms(self, n: int = 25) -> dict:
        """The dense features' weights (the hashed words can't be named back)."""
        coef = self.clf.coef_[0]
        dense = dict(zip(DENSE, coef[N_HASH:]))
        return dict(sorted(dense.items(), key=lambda kv: -abs(kv[1]))[:n])


def save(model: NewsModel, path: Path = MODEL_PATH) -> None:
    import joblib
    path.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(model, path, compress=3)


_loaded: dict = {"mtime": None, "model": None}


def load(path: Path = MODEL_PATH) -> NewsModel | None:
    """The saved model, reloaded when the file changes; None if there isn't one."""
    try:
        m = path.stat().st_mtime
    except OSError:
        return None
    if _loaded["mtime"] != m:
        import joblib
        try:
            _loaded.update(mtime=m, model=joblib.load(path))
        except Exception as e:
            logger.warning(f"Could not load news model: {e}")
            _loaded.update(mtime=m, model=None)
    return _loaded["model"]
