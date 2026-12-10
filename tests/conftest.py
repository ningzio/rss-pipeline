import pytest

from rss_pipeline.ai_runtime.pricing import PriceSync


@pytest.fixture(autouse=True)
def isolated_price_sync(monkeypatch):
    # App fixtures must not poll the public price service. Pricing regressions
    # invoke sync/run explicitly with their own MockTransport and temp SQLite.
    monkeypatch.setattr(PriceSync, "start", lambda self: None)
