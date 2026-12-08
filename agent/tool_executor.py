"""
agent/tool_executor.py
Executes tool calls requested by the LLM. This is the integration boundary.

    find_items / check_inventory   INVENTORY_SOURCE=easyjob → integrations/easyjob.py (live)
                                   INVENTORY_SOURCE=mock    → MockInventory (demo data)
    search_past_tickets            ChromaDB, filled from Freshdesk by sync_tickets.py
    get_ticket, list_recent_tickets  Freshdesk, live

Ticket tools use the Freshdesk account (DE or US) of the current request —
see integrations.freshdesk.use_region, set by run_agent from the signed-in user.
    stock_by_site, list_sites      easyJOB (or demo data), like check_inventory
"""
import json
from datetime import date

from config import settings


def _as_int(value, field_name: str) -> int:
    """Small local models often send numbers as strings ("400"); coerce at the boundary."""
    if isinstance(value, bool):  # bool is a subclass of int; reject it explicitly
        raise ValueError(f"{field_name} must be a number, got a boolean")
    if isinstance(value, int):
        return value
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} must be an integer, got {value!r}")


def get_store():
    """Resolve the VectorStore lazily so importing this module doesn't load ChromaDB."""
    from rag.vector_store import get_store as _get_store
    return _get_store()


# ── Inventory backends ─────────────────────────────────────────────────────────
# INVENTORY_SOURCE=easyjob → integrations/easyjob.py (live)
# INVENTORY_SOURCE=mock    → MockInventory below (demo data, offline tests)

class MockInventory:
    """Demo stand-in with the same interface as integrations.easyjob.EasyJobInventory."""

    SITE = "DE - Demo"
    ITEMS = [
        {"id": 1, "number": "MB-200", "name": "Crowd Barrier MB-200", "category": "Barriers",
         "sub_category": "Crowd barriers", "owned_total": 450},
        {"id": 2, "number": "GP-4x8", "name": "Ground Protection Mat GP-4x8", "category": "Flooring",
         "sub_category": "Ground protection", "owned_total": 200},
        {"id": 3, "number": "SD-2x1", "name": "Stage Deck SD-2x1", "category": "Stages",
         "sub_category": "Stage decks", "owned_total": 80},
    ]
    JOBS = [
        {"item_id": 1, "job_number": "26-1001.01", "job_name": "Festival Munich", "customer": "Demo GmbH",
         "out_date": "2026-06-26", "in_date": "2026-07-01", "quantity": 400},
        {"item_id": 3, "job_number": "26-1002.01", "job_name": "Gala", "customer": "Demo AG",
         "out_date": "2026-09-10", "in_date": "2026-09-11", "quantity": 40},
    ]

    def find_items(self, query: str, limit: int = 10) -> list[dict]:
        q = query.strip().lower()
        return [i for i in self.ITEMS if q in i["number"].lower() or q in i["name"].lower()][:limit]

    def resolve_item(self, query: str):
        q = query.strip().lower()
        exact = [i for i in self.ITEMS if q in (i["number"].lower(), i["name"].lower())]
        if len(exact) == 1:
            return exact[0], []
        hits = self.find_items(query, limit=8)
        return (hits[0], []) if len(hits) == 1 else (None, hits)

    def _jobs(self, item_id, start, end, site):
        if site and site.lower() not in self.SITE.lower():
            return []
        return [dict(j, site=self.SITE) for j in self.JOBS
                if j["item_id"] == item_id
                and _overlaps(start, end, date.fromisoformat(j["out_date"]), date.fromisoformat(j["in_date"]))]

    def availability(self, item_id, start, end, site=None) -> list[dict]:
        item = next(i for i in self.ITEMS if i["id"] == item_id)
        jobs = self._jobs(item_id, start, end, site)
        if site and site.lower() not in self.SITE.lower():
            return []
        booked = sum(j["quantity"] for j in jobs)
        return [{"site": self.SITE, "available": item["owned_total"] - booked, "owned": item["owned_total"],
                 "confirmed_peak": booked, "proposed_peak": 0, "workshop_peak": 0,
                 "tightest_day": start.isoformat()}]

    def confirmed_jobs(self, item_id, start, end, site=None, limit=10) -> list[dict]:
        jobs = self._jobs(item_id, start, end, site)
        return [{k: v for k, v in j.items() if k != "item_id"} for j in jobs][:limit]

    def sites(self) -> list[str]:
        return [self.SITE]


def _parse_date(value: str, field_name: str) -> date:
    try:
        return date.fromisoformat(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} must be a date in YYYY-MM-DD format, got {value!r}")


def _overlaps(a_start: date, a_end: date, b_start: date, b_end: date) -> bool:
    """Inclusive on both ends: same-day handover counts as a clash."""
    return a_start <= b_end and b_start <= a_end


_mock = MockInventory()


def inventory():
    if settings.inventory_source.lower() == "easyjob":
        from integrations.easyjob import get_easyjob
        return get_easyjob()
    return _mock


def _data_source() -> str:
    return "easyjob" if settings.inventory_source.lower() == "easyjob" else "mock (demo data)"


# ── Tools ──────────────────────────────────────────────────────────────────────

def find_items(query: str, limit: int = 10) -> dict:
    """Search articles by name or item number."""
    query = str(query or "").strip()
    if len(query) < 2:
        return {"error": "query must be at least 2 characters"}
    try:
        limit = max(1, min(_as_int(limit, "limit"), 25))
    except ValueError:
        limit = 10
    items = inventory().find_items(query, limit=limit)
    return {
        "items": [{k: v for k, v in i.items() if k != "id"} for i in items],
        "count": len(items),
        "data_source": _data_source(),
        "note": ("owned_total is the company-wide total. This result has NO per-site numbers and "
                 "NO availability: call stock_by_site (no dates) or check_inventory (dates) for those."
                 if items else "No matching articles. Try a shorter or different word."),
    }


def _resolve_article(inv, item) -> tuple[dict | None, dict | None]:
    """(article, None) or (None, error-dict for the model)."""
    article, candidates = inv.resolve_item(str(item))
    if article is not None:
        return article, None
    if not candidates:
        return None, {"error": f"No article matches {item!r}. Use find_items to search."}
    return None, {
        "error": f"{item!r} matches several articles. Ask the user which one they mean.",
        "candidates": [{"number": c["number"], "name": c["name"], "owned_total": c["owned_total"]}
                       for c in candidates],
    }


def stock_by_site(item: str, site: str | None = None) -> dict:
    """Units held per site and how many are free today — no dates needed."""
    site = (str(site).strip() or None) if site else None
    inv = inventory()
    article, err = _resolve_article(inv, item)
    if err:
        return err
    today = date.today()
    rows = inv.availability(article["id"], today, today, site)
    sites = [{"site": r["site"], "owned": r["owned"], "free_today": r["available"]} for r in rows]
    return {
        "article": {k: article[k] for k in ("number", "name", "category", "sub_category", "owned_total")},
        "date": today.isoformat(),
        "site_filter": site,
        "sites": sites,
        "site_count": len(sites),
        "total_owned_all_sites": sum(s["owned"] for s in sites),
        "total_free_today_all_sites": sum(max(0, s["free_today"]) for s in sites),
        "note": (f"No site{' matching ' + repr(site) if site else ''} holds this article." if not sites else
                 "Use these totals as they are. owned = units held at the site; free_today = not booked "
                 "today. For a future period use check_inventory."),
        "data_source": _data_source(),
    }


def list_sites() -> dict:
    sites = inventory().sites()
    return {"sites": sites, "count": len(sites), "data_source": _data_source()}


def check_inventory(item: str, quantity_needed: int, start_date: str, end_date: str,
                    site: str | None = None) -> dict:
    """Availability of one article per site for a date range, from easyJOB's own calculation."""
    try:
        quantity_needed = _as_int(quantity_needed, "quantity_needed")
        start = _parse_date(start_date, "start_date")
        end = _parse_date(end_date, "end_date")
    except ValueError as e:
        return {"error": str(e)}
    if end < start:
        return {"error": f"end_date {end_date} is before start_date {start_date}."}
    days = (end - start).days + 1
    if days > settings.inventory_max_days:
        return {"error": f"Date range is {days} days; the maximum is {settings.inventory_max_days}. "
                         "Ask for a shorter period."}
    site = (str(site).strip() or None) if site else None

    inv = inventory()
    article, err = _resolve_article(inv, item)
    if err:
        return err

    sites = inv.availability(article["id"], start, end, site)
    for s in sites:
        s["can_fulfil"] = s["available"] >= quantity_needed
        if s["available"] < 0:
            s["overbooked_by"] = -s["available"]

    total_available = sum(max(0, s["available"]) for s in sites)
    best = sites[0] if sites else None
    try:
        jobs = inv.confirmed_jobs(article["id"], start, end, site)
    except Exception as e:   # the job list is extra context; never fail the whole answer over it
        jobs, jobs_note = [], f"Could not load bookings: {e}"
    else:
        jobs_note = ""

    if not sites:
        note = f"No site{' matching ' + repr(site) if site else ''} stocks this article."
    elif best["can_fulfil"]:
        note = f"{best['site']} can supply all {quantity_needed} for the whole period."
    elif total_available >= quantity_needed:
        note = (f"No single site has {quantity_needed}; combined across sites {total_available} "
                "are free (would need transfers).")
    else:
        note = f"Short by {quantity_needed - total_available} even across all sites."

    return {
        "article": {k: article[k] for k in ("number", "name", "category", "sub_category", "owned_total")},
        "requested": quantity_needed,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "days": days,
        "site_filter": site,
        "sites": sites,
        "best_site": best["site"] if best else None,
        "can_fulfil_from_one_site": bool(best and best["can_fulfil"]),
        "total_available_all_sites": total_available,
        "total_owned_all_sites": sum(s.get("owned") or 0 for s in sites),
        "confirmed_jobs_in_period": jobs,
        "note": note + (f" {jobs_note}" if jobs_note else ""),
        "explanation": "available = lowest free quantity on any day of the period "
                       "(after confirmed jobs, offers and workshop), per easyJOB.",
        "data_source": _data_source(),
    }


def search_past_tickets(query: str, top_k: int = 3) -> dict:
    try:
        top_k = max(1, min(_as_int(top_k, "top_k"), 10))
    except ValueError:
        top_k = 3
    from integrations.freshdesk import current_region
    region = current_region()
    hits = get_store().query(settings.chroma_collection_tickets, query, n_results=top_k,
                             where={"region": region})
    return {
        "freshdesk": region,
        "results": [
            {
                "ticket_id": h["metadata"].get("ticket_id", h["id"]),
                "status": h["metadata"].get("status"),
                "updated_at": h["metadata"].get("updated_at"),
                "relevance": h["score"],
                "summary": h["document"][:300] + "..." if len(h["document"]) > 300 else h["document"],
            }
            for h in hits
        ],
        "count": len(hits),
    }


def _freshdesk():
    from integrations.freshdesk import get_freshdesk
    return get_freshdesk()


def get_ticket(ticket_id) -> dict:
    """Live lookup of one Freshdesk ticket: status, priority, group, latest conversation."""
    from integrations.freshdesk import FreshdeskError, current_region, summarise_ticket
    region = current_region()
    try:
        return {"freshdesk": region, **summarise_ticket(_freshdesk().get_ticket(ticket_id))}
    except ValueError as e:
        return {"error": str(e)}
    except FreshdeskError as e:
        if "404" in str(e):
            return {"error": f"Ticket {ticket_id} does not exist in the {region} Freshdesk. If the user gave "
                             "a number with a dot (e.g. 1004626.00) it is an article number: use stock_by_site."}
        raise


def list_recent_tickets(limit: int = 5, status: str | None = None) -> dict:
    """Newest Freshdesk tickets first, optionally filtered by status name."""
    from integrations.freshdesk import ticket_row
    try:
        limit = max(1, min(_as_int(limit, "limit"), 30))
    except ValueError:
        limit = 5
    wanted = str(status).strip().lower() if status else None
    rows = [ticket_row(t) for t in _freshdesk().recent_tickets(per_page=30 if wanted else limit)]
    if wanted:
        rows = [r for r in rows if str(r["status"]).lower() == wanted]
    rows = rows[:limit]
    from integrations.freshdesk import current_region
    return {"freshdesk": current_region(), "tickets": rows, "count": len(rows),
            "note": "Newest first. Use get_ticket for the full details of one ticket."}


# ── Dispatcher ─────────────────────────────────────────────────────────────────

TOOL_MAP = {
    "find_items":          find_items,
    "stock_by_site":       stock_by_site,
    "check_inventory":     check_inventory,
    "list_sites":          list_sites,
    "search_past_tickets": search_past_tickets,
    "get_ticket":          get_ticket,
    "list_recent_tickets": list_recent_tickets,
}


def execute_tool(name: str, arguments: dict) -> str:
    """Called by agent_loop. Returns JSON string of the result."""
    fn = TOOL_MAP.get(name)
    if fn is None:
        return json.dumps({"error": f"Unknown tool: {name}"})
    if isinstance(arguments, str):          # some models send the arguments as a JSON string
        try:
            arguments = json.loads(arguments or "{}")
        except json.JSONDecodeError:
            return json.dumps({"error": f"Arguments for {name} are not valid JSON: {arguments!r}"})
    arguments = arguments or {}
    try:
        return json.dumps(fn(**arguments), default=str)
    except TypeError as e:
        # Usually the model invented or omitted an argument — hand the error
        # back so it can correct itself on the next turn.
        return json.dumps({"error": f"Bad arguments for {name}: {e}"})
    except Exception as e:
        return json.dumps({"error": str(e)})
