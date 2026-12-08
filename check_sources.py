"""
check_sources.py — verify the live data sources before switching them on.

    python check_sources.py
    python check_sources.py --item "Bauzaun" --from 2026-11-01 --to 2026-11-03
    python check_sources.py --ticket 48213                 # looked up in every configured account
    python check_sources.py --region us --ticket 1107

Tests the easyJOB connection even while INVENTORY_SOURCE=mock. Read-only.
"""
import argparse
from datetime import date

from rich.console import Console

from config import settings

console = Console()


def check_erp(item, start, end):
    console.rule("easyJOB (SQL Server)")
    from integrations.easyjob import EasyJobInventory
    inv = EasyJobInventory()
    try:
        sites = inv.sites()
        console.print(f"[green]OK[/green] connected — {len(sites)} sites: {', '.join(sites[:8])}{' …' if len(sites) > 8 else ''}")
        if not item:
            return
        hits = inv.find_items(item, limit=5)
        console.print(f"find_items({item!r}) → {len(hits)} hits")
        for h in hits:
            console.print(f"   {h['number']}  {h['name']}  ({h['category']} / {h['sub_category']}, owned {h['owned_total']})")
        article, candidates = inv.resolve_item(item)
        if article is None:
            if candidates:
                console.print("[yellow]Several matches — pass one exact item number with --item to test availability.[/yellow]")
            else:
                console.print("[yellow]No article matches — try another word (article names may be English).[/yellow]")
            return
        s, e = date.fromisoformat(start), date.fromisoformat(end)
        console.print(f"availability of {article['number']} {article['name']}, {start} … {end}:")
        for r in inv.availability(article["id"], s, e):
            console.print(f"   {r['site']:<28} available {r['available']:>6}  owned {r['owned']:>6}  "
                          f"tightest day {r['tightest_day']}")
        jobs = inv.confirmed_jobs(article["id"], s, e, limit=5)
        console.print(f"confirmed jobs in period: {len(jobs)}")
        for j in jobs:
            console.print(f"   {j['job_number']}  {j['job_name']}  {j['site']}  {j['out_date']}→{j['in_date']}  qty {j['quantity']}")
    except Exception as e:
        console.print(f"[red]FAILED[/red] {e}")


def check_freshdesk(ticket, only=None):
    from integrations.freshdesk import REGIONS, FreshdeskClient, configured_regions, summarise_ticket
    configured = configured_regions()
    for region in ([only.upper()] if only else REGIONS):
        console.rule(f"Freshdesk {region}")
        if region not in configured:
            console.print(f"[yellow]not configured[/yellow] (FRESHDESK_{'US_' if region == 'US' else ''}DOMAIN / _API_KEY)")
            continue
        try:
            fd = FreshdeskClient(region=region)
            me = fd.me()
            console.print(f"[green]OK[/green] authenticated as {me.get('contact', {}).get('name')} on {fd.domain}")
            if ticket:
                console.print(summarise_ticket(fd.get_ticket(ticket)))
        except Exception as e:
            console.print(f"[red]FAILED[/red] {e}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--item", help="article name or number to test")
    ap.add_argument("--from", dest="start", default=date.today().isoformat())
    ap.add_argument("--to", dest="end", default=date.today().isoformat())
    ap.add_argument("--ticket")
    ap.add_argument("--region", choices=["de", "us"], help="check one Freshdesk account only")
    a = ap.parse_args()
    console.print(f"INVENTORY_SOURCE={settings.inventory_source}")
    check_erp(a.item, a.start, a.end)
    check_freshdesk(a.ticket, a.region)
