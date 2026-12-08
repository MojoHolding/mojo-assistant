"""Ensures `pytest` run from the repo root can import the project packages."""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))


import pytest


@pytest.fixture(autouse=True)
def _demo_inventory_by_default(monkeypatch):
    """Tests must not depend on the developer's .env: use demo inventory unless a
    test switches to a (faked) easyJOB backend itself."""
    from config import settings
    monkeypatch.setattr(settings, "inventory_source", "mock")


@pytest.fixture(autouse=True)
def _neutral_freshdesk_regions(monkeypatch):
    """Region routing must not depend on the developer's .env either."""
    from config import settings
    import integrations.freshdesk as fd
    for name, value in {"freshdesk_default_region": "DE", "freshdesk_us_users": "", "freshdesk_de_users": "",
                        "freshdesk_us_email_domains": "", "freshdesk_us_countries": "US"}.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(fd, "_clients", {})
