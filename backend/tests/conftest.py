import pytest


@pytest.fixture(autouse=True)
def _no_entry_filters_by_default(monkeypatch):
    """Entry filters fetch news and earnings dates. Executor tests run with none registered;
    filter tests register exactly the filters they test (see test_filters_framework.py)."""
    from app.services.filters import base
    monkeypatch.setattr(base, "_REGISTRY", {})
