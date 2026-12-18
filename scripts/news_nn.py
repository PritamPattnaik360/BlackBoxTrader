"""
A small neural net for the news reaction model, trained from scratch (no pretrained weights),
to compare against the logistic regression in news_model.py on the same inputs.

Words and word pairs are hashed into buckets, each bucket learns a 32-number embedding, a
headline is the tf-idf-weighted sum of its buckets' embeddings, and that plus the dense
features (rule score, tags, context) goes through one hidden layer to P(beats SPY).
Needs torch (CPU is fine). Used by train_news_model.py --model nn.
"""
import numpy as np
import pandas as pd

from app.services.nlp_engine.news_model import N_HASH, NewsModel


class NewsNN:
    def __init__(self, dim: int = 32, hidden: int = 32, epochs: int = 4, lr: float = 2e-3,
                 batch: int = 512, weight_decay: float = 1e-5, seed: int = 0):
        self.dim, self.hidden, self.epochs, self.lr = dim, hidden, epochs, lr
        self.batch, self.weight_decay, self.seed = batch, weight_decay, seed
        self.feats = NewsModel()           # reuse its hasher, tf-idf and scaler
        self.net = None
        self.info: dict = {}

    def _net(self, n_dense: int):
        import torch
        from torch import nn

        class Net(nn.Module):
            def __init__(s):
                super().__init__()
                s.emb = nn.EmbeddingBag(N_HASH, self.dim, mode="sum")
                nn.init.normal_(s.emb.weight, std=0.01)
                s.mlp = nn.Sequential(nn.Linear(self.dim + n_dense, self.hidden), nn.ReLU(),
                                      nn.Dropout(0.2), nn.Linear(self.hidden, 1))

            def forward(s, idx, offsets, wts, dense):
                return s.mlp(torch.cat([s.emb(idx, offsets, per_sample_weights=wts), dense], 1)).squeeze(1)
        return Net()

    @staticmethod
    def _batch(X, rows):
        import torch
        sub = X[rows]
        text = sub[:, :N_HASH].tocsr()
        dense = torch.tensor(sub[:, N_HASH:].toarray(), dtype=torch.float32)
        return (torch.tensor(text.indices, dtype=torch.long), torch.tensor(text.indptr[:-1], dtype=torch.long),
                torch.tensor(text.data, dtype=torch.float32), dense)

    def fit(self, df: pd.DataFrame, y: np.ndarray, weight: np.ndarray | None = None) -> "NewsNN":
        import torch
        torch.manual_seed(self.seed)
        rng = np.random.default_rng(self.seed)
        X = self.feats._matrix(df, fit=True)
        self.net = self._net(X.shape[1] - N_HASH)
        opt = torch.optim.Adam(self.net.parameters(), lr=self.lr, weight_decay=self.weight_decay)
        yt = torch.tensor(np.asarray(y), dtype=torch.float32)
        wt = torch.tensor(np.ones(len(y)) if weight is None else np.asarray(weight), dtype=torch.float32)
        loss_fn = torch.nn.BCEWithLogitsLoss(reduction="none")
        self.net.train()
        for _ in range(self.epochs):
            order = rng.permutation(len(y))
            for i in range(0, len(order), self.batch):
                rows = order[i:i + self.batch]
                logits = self.net(*self._batch(X, rows))
                loss = (loss_fn(logits, yt[rows]) * wt[rows]).mean()
                opt.zero_grad()
                loss.backward()
                opt.step()
        return self

    def predict(self, df: pd.DataFrame) -> np.ndarray:
        import torch
        X = self.feats._matrix(df, fit=False)
        self.net.eval()
        out = []
        with torch.no_grad():
            for i in range(0, X.shape[0], 4096):
                out.append(torch.sigmoid(self.net(*self._batch(X, np.arange(i, min(i + 4096, X.shape[0]))))).numpy())
        return np.concatenate(out) if out else np.array([])
