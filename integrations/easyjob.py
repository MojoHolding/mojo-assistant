"""
integrations/easyjob.py
Read-only inventory access to the easyJOB SQL Server database.

Schema and logic come from the MOJO ERP dashboard (table_queries.py), whose
queries were checked against easyJOB's own screens:

  * Items       dbo.StockType (Number, Caption, Inventory = units owned).
                Rows with PolicyFlag bit 128 set are services/fees, not stock.
  * Categories  dbo.StockTypeCategory (sub-category) → dbo.StockTypeCategoryParent
  * Sites       dbo.Stock (Caption like "DE - Pyrbaum"); Usage = 0 = real depot
  * Availability  dbo.GetAvbl2Stocks(IdStockType, from, to, IdStock, …) — one
                row per day. Its `Inventory` column IS the available figure
                (owned − confirmed − offers − workshop + sub-rental), matching
                easyJOB's own "Avlb" column. Do not recompute it by hand.
  * Jobs        dbo.Job + dbo.StockType2Job (Factor = quantity) + dbo.JobState
                (IsConfirmedJob = 1 for booked jobs)

All parameters are bound (:name). Use a db_datareader login.
"""
from __future__ import annotations

from datetime import date

from config import settings

# Items that are services/fees rather than physical stock.
_IS_STOCK = "(ISNULL(st.PolicyFlag, 0) & 128) = 0"

_ITEM_COLUMNS = (
    "st.IdStockType AS id, st.Number AS number, st.Caption AS name, "
    "stcp.Caption AS category, stc.Caption AS sub_category, "
    "CAST(ISNULL(st.Inventory, 0) AS int) AS owned_total "
)
_ITEM_JOINS = (
    "FROM dbo.StockType st "
    "LEFT JOIN dbo.StockTypeCategory stc ON stc.IdStockTypeCategory = st.IdStockTypeCategory "
    "LEFT JOIN dbo.StockTypeCategoryParent stcp "
    "ON stcp.IdStockTypeCategoryParent = stc.IdStockTypeCategoryParent "
)

SQL_FIND_ITEMS = (
    f"SELECT TOP (:limit) {_ITEM_COLUMNS}{_ITEM_JOINS}"
    f"WHERE {_IS_STOCK} AND (st.Number LIKE :pattern OR st.Caption LIKE :pattern) "
    "ORDER BY CASE WHEN st.Number = :exact OR st.Caption = :exact THEN 0 ELSE 1 END, "
    "st.Inventory DESC, st.Caption"
)

SQL_ITEM_EXACT = (
    f"SELECT TOP 2 {_ITEM_COLUMNS}{_ITEM_JOINS}"
    f"WHERE {_IS_STOCK} AND (st.Number = :q OR st.Caption = :q)"
)

# Per site: the LOWEST daily availability in the window is what can be promised
# for the whole period (tightest_day = when that low point is). Sites that
# don't stock the item at all are skipped. One GetAvbl2Stocks call per site.
SQL_AVAILABILITY = (
    "WITH days AS ( "
    "SELECT s.Caption AS site, g.CalcDay, g.Inventory, g.Inv, "
    "ISNULL(g.Confirmed, 0) AS Confirmed, ISNULL(g.Offer, 0) AS Offer, ISNULL(g.Service, 0) AS Service "
    "FROM dbo.Stock s "
    "CROSS APPLY dbo.GetAvbl2Stocks(:item_id, CAST(:start AS datetime), "
    "CAST(DATEADD(DAY, 1, CAST(:end AS date)) AS datetime), "
    "CAST(s.IdStock AS nvarchar(20)), NULL, 0, 0, NULL, 1, DEFAULT) g "
    "WHERE ISNULL(s.Usage, 0) = 0 AND (:site IS NULL OR s.Caption LIKE :site) ), "
    "ranked AS ( SELECT *, ROW_NUMBER() OVER (PARTITION BY site ORDER BY Inventory, CalcDay) AS rn FROM days ) "
    "SELECT site, "
    "CAST(MIN(Inventory) AS int) AS available, "
    "CAST(MAX(Inv) AS int) AS owned, "
    "CAST(MAX(Confirmed) AS int) AS confirmed_peak, "
    "CAST(MAX(Offer) AS int) AS proposed_peak, "
    "CAST(MAX(Service) AS int) AS workshop_peak, "
    "MAX(CASE WHEN rn = 1 THEN CONVERT(varchar(10), CalcDay, 23) END) AS tightest_day "
    "FROM ranked GROUP BY site HAVING MAX(Inv) > 0 "
    "ORDER BY MIN(Inventory) DESC, site"
)

SQL_CONFIRMED_JOBS = (
    "SELECT TOP (:limit) j.Number AS job_number, j.Caption AS job_name, s.Caption AS site, "
    "a.Company AS customer, "
    "CONVERT(varchar(10), j.DayTimeOut, 23) AS out_date, "
    "CONVERT(varchar(10), j.DayTimeIn, 23) AS in_date, "
    "CAST(SUM(ISNULL(st2j.Factor, 0)) AS int) AS quantity "
    "FROM dbo.Job j "
    "INNER JOIN dbo.JobState jst ON jst.IdJobState = j.IdJobState "
    "INNER JOIN dbo.StockType2Job st2j ON st2j.IdJob = j.IdJob "
    "LEFT JOIN dbo.Stock s ON s.IdStock = j.IdStock "
    "LEFT JOIN dbo.Project p ON p.IdProject = j.IdProject "
    "LEFT JOIN dbo.Address a ON a.IdAddress = p.IdAddress_Customer "
    "WHERE st2j.IdStockType = :item_id AND jst.IsConfirmedJob = 1 "
    "AND CAST(j.DayTimeOut AS date) <= :end AND CAST(j.DayTimeIn AS date) >= :start "
    "AND (:site IS NULL OR s.Caption LIKE :site) "
    "GROUP BY j.Number, j.Caption, s.Caption, a.Company, j.DayTimeOut, j.DayTimeIn "
    "ORDER BY SUM(ISNULL(st2j.Factor, 0)) DESC"
)

SQL_SITES = (
    "SELECT s.Caption AS site FROM dbo.Stock s "
    "WHERE ISNULL(s.Usage, 0) = 0 AND s.Caption IS NOT NULL ORDER BY s.Caption"
)


class InventorySourceError(RuntimeError):
    """The easyJOB database can't be reached or a query failed."""


def _like(text: str) -> str:
    """Contains-match with LIKE wildcards in user text treated literally."""
    escaped = text.replace("[", "[[]").replace("%", "[%]").replace("_", "[_]")
    return f"%{escaped}%"


class EasyJobInventory:
    def __init__(self, db_url: str | None = None, engine=None):
        self._db_url = db_url if db_url is not None else settings.inventory_db_url
        self._engine = engine

    def _get_engine(self):
        if self._engine is None:
            if not self._db_url:
                raise InventorySourceError("INVENTORY_DB_URL is not set in .env")
            from sqlalchemy import create_engine
            self._engine = create_engine(self._db_url, pool_pre_ping=True, pool_recycle=1800)
        return self._engine

    def _fetch(self, sql: str, **params) -> list[dict]:
        from sqlalchemy import text
        from sqlalchemy.exc import SQLAlchemyError
        try:
            with self._get_engine().connect() as conn:
                return [dict(r) for r in conn.execute(text(sql), params).mappings().all()]
        except SQLAlchemyError as e:
            raise InventorySourceError(f"easyJOB query failed: {e.__class__.__name__}: {e}") from e

    # ── public API ────────────────────────────────────────────────────────────
    def find_items(self, query: str, limit: int = 10) -> list[dict]:
        q = query.strip()
        return self._fetch(SQL_FIND_ITEMS, pattern=_like(q), exact=q, limit=limit)

    def resolve_item(self, query: str) -> tuple[dict | None, list[dict]]:
        """(item, candidates): an exact number/name match wins; otherwise the
        single search hit; otherwise None plus the candidates to choose from."""
        q = query.strip()
        exact = self._fetch(SQL_ITEM_EXACT, q=q)
        if len(exact) == 1:
            return exact[0], []
        hits = self.find_items(q, limit=8)
        if len(hits) == 1:
            return hits[0], []
        return None, hits

    def availability(self, item_id: int, start: date, end: date, site: str | None = None) -> list[dict]:
        return self._fetch(SQL_AVAILABILITY, item_id=item_id, start=start, end=end,
                           site=_like(site) if site else None)

    def confirmed_jobs(self, item_id: int, start: date, end: date,
                       site: str | None = None, limit: int = 10) -> list[dict]:
        return self._fetch(SQL_CONFIRMED_JOBS, item_id=item_id, start=start, end=end,
                           site=_like(site) if site else None, limit=limit)

    def sites(self) -> list[str]:
        return [r["site"] for r in self._fetch(SQL_SITES)]

    def ping(self) -> dict:
        return {"ok": True, "sites": len(self.sites())}


_instance: EasyJobInventory | None = None


def get_easyjob() -> EasyJobInventory:
    global _instance
    if _instance is None:
        _instance = EasyJobInventory()
    return _instance
