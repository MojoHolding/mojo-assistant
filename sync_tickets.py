"""
sync_tickets.py
Pull Freshdesk tickets into the ChromaDB `mojo_tickets` collection so
search_past_tickets answers from real history instead of the demo seed.
Syncs every configured account: DE (FRESHDESK_*) and US (FRESHDESK_US_*).

    python sync_tickets.py                      # incremental, all configured accounts
    python sync_tickets.py --region us          # one account only
    python sync_tickets.py --region us --since 2025-01-01   # backfill from a date
    python sync_tickets.py --remove-seed        # drop old demo tickets (ticket_001…) once
    python sync_tickets.py --dry-run            # fetch + count, write nothing

Incremental state lives in .sync_state.json (git-ignored), one entry per
account. Upserts are keyed on region + Freshdesk ticket id (DE: fd_<id>,
US: fd_us_<id>), so re-running is always safe. Each ticket carries a
`region` metadata field; search_past_tickets only returns the asking user's
region. Run it on a schedule (Windows Task Scheduler or an n8n Execute
Command node), e.g. every 30 minutes.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from rich.console import Console

from config import settings
from integrations.freshdesk import (
    REGIONS, FreshdeskClient, configured_regions, iso_utc, normalise_region, ticket_to_document,
)

STATE_FILE = Path(".sync_state.json")
BATCH = 64
console = Console()


def load_state() -> dict:
    """{"DE": {...}, "US": {...}}. The pre-US single-account format counts as DE."""
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    if "last_updated_at" in state:
        state = {"DE": {k: state.pop(k) for k in ("last_updated_at", "last_run") if k in state}, **state}
    return state


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def sync_region(region: str, since: str, store, dry_run: bool) -> tuple[int, str]:
    """Upsert one account's tickets updated since `since`. Returns (count, newest updated_at)."""
    client = FreshdeskClient(region=region)
    collection = settings.chroma_collection_tickets
    console.print(f"[bold]{region}[/bold] {client.domain}: tickets updated since {since}")
    ids, docs, metas = [], [], []
    total, newest = 0, since

    def flush():
        if store and ids:
            store.upsert(collection, documents=docs, ids=ids, metadatas=metas)
        ids.clear(); docs.clear(); metas.clear()

    for ticket in client.iter_tickets(since):
        doc_id, text, meta = ticket_to_document(ticket, region=region)
        ids.append(doc_id); docs.append(text); metas.append(meta)
        total += 1
        newest = max(newest, ticket.get("updated_at") or newest)
        if len(ids) >= BATCH:
            flush()
            console.print(f"  … {total} tickets")
    flush()
    return total, newest


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--region", choices=["de", "us", "all"], default="all",
                    help="which Freshdesk account (default: all configured)")
    ap.add_argument("--since", help="ISO date/time; default = last successful run, else 365 days ago")
    ap.add_argument("--remove-seed", action="store_true", help="delete demo seed tickets (ticket_001…)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    configured = configured_regions()
    if args.region == "all":
        regions = configured
    else:
        regions = [normalise_region(args.region)]
    if not regions:
        console.print("[red]No Freshdesk account configured.[/red] Set FRESHDESK_DOMAIN/FRESHDESK_API_KEY "
                      "(DE) and/or FRESHDESK_US_DOMAIN/FRESHDESK_US_API_KEY (US) in .env")
        return 1
    skipped = [r for r in REGIONS if r not in regions and r not in configured]
    if args.region == "all" and skipped:
        console.print(f"[dim]Not configured, skipped: {', '.join(skipped)}[/dim]")

    store = None if args.dry_run else __import__("rag.vector_store", fromlist=["get_store"]).get_store()
    collection = settings.chroma_collection_tickets
    state = load_state()

    if store:
        # Tickets synced before the US account existed have no region tag: they are DE.
        tagged = store.tag_missing(collection, "region", "DE", id_prefix="fd_")
        if tagged:
            console.print(f"Tagged {tagged} earlier tickets as region DE")

    failed = []
    for region in regions:
        if args.since:
            since = args.since if "T" in args.since else f"{args.since}T00:00:00Z"
        else:
            since = (state.get(region, {}).get("last_updated_at")
                     or iso_utc(datetime.now(timezone.utc) - timedelta(days=365)))
        try:
            total, newest = sync_region(region, since, store, args.dry_run)
        except Exception as e:      # one account failing must not block the other
            console.print(f"[red]{region} failed:[/red] {e}")
            failed.append(region)
            continue
        if args.dry_run:
            console.print(f"[yellow]Dry run:[/yellow] {region}: {total} tickets would be upserted")
            continue
        state[region] = {"last_updated_at": newest, "last_run": iso_utc(datetime.now(timezone.utc))}
        save_state(state)
        console.print(f"[green]{region} done.[/green] {total} tickets upserted · next run from {newest}")

    if store and args.remove_seed:
        seed_ids = [i for i in store.ids(collection) if i.startswith("ticket_")]
        store.delete(collection, seed_ids)
        console.print(f"Removed {len(seed_ids)} demo seed tickets")
    if store:
        console.print(f"Collection now {store.count(collection)} docs")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
