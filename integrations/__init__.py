"""
integrations/
Real data-source adapters. Everything that talks to a system outside this
process lives here, so agent/tool_executor.py stays a thin dispatcher and the
test suite can run without network or database access.

    easyjob.py        — easyJOB (SQL Server): articles, per-site availability, jobs (read-only)
    freshdesk.py      — Freshdesk v2 REST API: ticket lookup and listing (read-only)
"""
