"""One-off, read-only: shows how easyJOB stores German article names.
Run:  python explore_easyjob.py  — then send the output. Safe to delete afterwards."""
from sqlalchemy import create_engine, text
from config import settings

eng = create_engine(settings.inventory_db_url)
with eng.connect() as c:
    def show(title, sql, **p):
        print(f"\n== {title}")
        rows = c.execute(text(sql), p).mappings().all()
        for r in rows:
            print("  ", dict(r))
        if not rows:
            print("   (no rows)")

    show("Tables with 'Lng' in the name",
         "SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME LIKE '%Lng%' ORDER BY TABLE_NAME")
    show("Columns of StockTypeLng",
         "SELECT COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = 'StockTypeLng' ORDER BY ORDINAL_POSITION")
    show("Languages (if a Language table exists)",
         "SELECT TOP 10 * FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME IN ('Language','Lng','Languages')")
    show("StockTypeLng rows containing 'Bauzaun'",
         "SELECT TOP 5 * FROM dbo.StockTypeLng WHERE CAST(Caption AS nvarchar(400)) LIKE N'%Bauzaun%'")
    show("StockType rows containing 'fence' (English names)",
         "SELECT TOP 5 IdStockType, Number, Caption, Inventory FROM dbo.StockType "
         "WHERE Caption LIKE N'%fence%' AND (ISNULL(PolicyFlag,0) & 128) = 0 ORDER BY Inventory DESC")
