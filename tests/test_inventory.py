"""
tests/test_inventory.py
find_items / check_inventory tool behaviour, on the demo inventory and on a
fake easyJOB backend (no database needed).
"""
import json
from datetime import date

import pytest

import agent.tool_executor as te
from agent.tool_executor import check_inventory, execute_tool, find_items
from config import settings


# ── Demo inventory ────────────────────────────────────────────────────────────

def test_find_items_by_name_and_number():
    assert find_items("barrier")["items"][0]["number"] == "MB-200"
    assert find_items("SD-2")["count"] == 1
    assert "id" not in find_items("barrier")["items"][0]


def test_find_items_rejects_tiny_query():
    assert "error" in find_items("a")


def test_booking_in_window_reduces_availability():
    clash = check_inventory("MB-200", 100, "2026-06-28", "2026-06-29")
    free = check_inventory("MB-200", 100, "2027-01-05", "2027-01-07")
    assert clash["sites"][0]["available"] == 50 and free["sites"][0]["available"] == 450
    assert clash["confirmed_jobs_in_period"][0]["job_number"] == "26-1001.01"
    assert free["confirmed_jobs_in_period"] == []


def test_cannot_fulfil_reports_shortfall():
    r = check_inventory("MB-200", 400, "2026-06-28", "2026-06-30")
    assert r["can_fulfil_from_one_site"] is False
    assert "Short by 350" in r["note"]


def test_name_match_works_like_number():
    assert check_inventory("crowd barrier mb-200", 1, "2027-01-01", "2027-01-01")["article"]["number"] == "MB-200"


def test_ambiguous_item_returns_candidates_not_a_guess():
    r = check_inventory("e", 1, "2027-01-01", "2027-01-02")   # matches several demo items
    assert "candidates" in r and len(r["candidates"]) > 1


def test_unknown_item():
    assert "No article" in check_inventory("XX-999", 1, "2027-01-01", "2027-01-02")["error"]


def test_site_filter_with_no_match():
    r = check_inventory("MB-200", 1, "2027-01-01", "2027-01-02", site="Leeds")
    assert r["sites"] == [] and "No site" in r["note"]


@pytest.mark.parametrize("start,end,msg", [
    ("28/06/2026", "2026-06-30", "YYYY-MM-DD"),
    ("2026-06-30", "2026-06-28", "before"),
    ("2026-01-01", "2026-12-31", "maximum"),
])
def test_bad_dates(start, end, msg):
    assert msg in check_inventory("MB-200", 1, start, end)["error"]


def test_quantity_as_string_is_accepted():
    assert check_inventory("MB-200", "10", "2027-01-01", "2027-01-01")["requested"] == 10


# ── easyJOB backend (faked) ───────────────────────────────────────────────────

class FakeEasyJob:
    def __init__(self):
        self.calls = []

    def resolve_item(self, q):
        return {"id": 6162, "number": "10.0815", "name": "Belt Barrier black", "category": "Barriers",
                "sub_category": "Belt barriers", "owned_total": 300}, []

    def availability(self, item_id, start, end, site=None):
        self.calls.append(("availability", item_id, start, end, site))
        return [
            {"site": "DE - Pyrbaum", "available": 14, "owned": 42, "confirmed_peak": 22,
             "proposed_peak": 0, "workshop_peak": 6, "tightest_day": "2026-11-02"},
            {"site": "DE - Köln", "available": 10, "owned": 30, "confirmed_peak": 20,
             "proposed_peak": 0, "workshop_peak": 0, "tightest_day": "2026-11-01"},
            {"site": "UK - Leeds", "available": -3, "owned": 5, "confirmed_peak": 8,
             "proposed_peak": 0, "workshop_peak": 0, "tightest_day": "2026-11-03"},
        ]

    def confirmed_jobs(self, *a, **k):
        raise RuntimeError("timeout")


@pytest.fixture
def easyjob(monkeypatch):
    fake = FakeEasyJob()
    monkeypatch.setattr(settings, "inventory_source", "easyjob")
    import integrations.easyjob
    monkeypatch.setattr(integrations.easyjob, "get_easyjob", lambda: fake)
    return fake


def test_easyjob_per_site_result(easyjob):
    r = check_inventory("Belt Barrier black", 20, "2026-11-01", "2026-11-03", site="DE")
    assert r["data_source"] == "easyjob"
    assert r["best_site"] == "DE - Pyrbaum" and r["can_fulfil_from_one_site"] is False
    assert r["total_available_all_sites"] == 24          # negative site counts as 0
    assert "combined across sites 24" in r["note"]
    assert r["sites"][2]["overbooked_by"] == 3
    assert easyjob.calls[0] == ("availability", 6162, date(2026, 11, 1), date(2026, 11, 3), "DE")


def test_job_list_failure_does_not_break_answer(easyjob):
    r = check_inventory("10.0815", 5, "2026-11-01", "2026-11-03")
    assert r["confirmed_jobs_in_period"] == [] and "Could not load bookings" in r["note"]
    assert r["can_fulfil_from_one_site"] is True


# ── Dispatcher ────────────────────────────────────────────────────────────────

def test_unknown_tool_returns_error_json():
    assert "error" in json.loads(execute_tool("teleport_barriers", {}))


def test_bad_arguments_are_reported_back_to_the_model():
    result = json.loads(execute_tool("check_inventory", {"item": "MB-200", "colour": "blue"}))
    assert "error" in result and "check_inventory" in result["error"]
