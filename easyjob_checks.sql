/* easyjob_checks.sql — the assistant's queries, runnable in SSMS (read-only).
   Change the variables at the top, then run one section at a time (select it, F5). */

DECLARE @search nvarchar(100) = N'fence';        -- part of an article name or number
DECLARE @item   nvarchar(50)  = N'10.0815';      -- exact item number to check
DECLARE @start  date          = '2026-11-01';    -- first day needed
DECLARE @end    date          = '2026-11-03';    -- last day needed
DECLARE @site   nvarchar(100) = NULL;            -- e.g. N'%Pyrbaum%', N'DE - %', or NULL for all

DECLARE @id int = (SELECT TOP 1 IdStockType FROM dbo.StockType WHERE Number = @item);

/* 1. Sites (depots) ---------------------------------------------------------- */
SELECT s.IdStock, s.Caption AS site
FROM dbo.Stock s
WHERE ISNULL(s.Usage, 0) = 0 AND s.Caption IS NOT NULL
ORDER BY s.Caption;

/* 2. Find articles (what find_items does) ------------------------------------ */
SELECT TOP 20 st.IdStockType, st.Number, st.Caption AS name,
       stcp.Caption AS category, stc.Caption AS sub_category,
       CAST(ISNULL(st.Inventory, 0) AS int) AS owned_total
FROM dbo.StockType st
LEFT JOIN dbo.StockTypeCategory stc ON stc.IdStockTypeCategory = st.IdStockTypeCategory
LEFT JOIN dbo.StockTypeCategoryParent stcp ON stcp.IdStockTypeCategoryParent = stc.IdStockTypeCategoryParent
WHERE (ISNULL(st.PolicyFlag, 0) & 128) = 0
  AND (st.Number LIKE N'%' + @search + N'%' OR st.Caption LIKE N'%' + @search + N'%')
ORDER BY st.Inventory DESC, st.Caption;

/* 3. Availability per site for the period (what check_inventory does) ------- */
WITH days AS (
    SELECT s.Caption AS site, g.CalcDay, g.Inventory, g.Inv,
           ISNULL(g.Confirmed, 0) AS Confirmed, ISNULL(g.Offer, 0) AS Offer, ISNULL(g.Service, 0) AS Service
    FROM dbo.Stock s
    CROSS APPLY dbo.GetAvbl2Stocks(@id, CAST(@start AS datetime), CAST(DATEADD(DAY, 1, @end) AS datetime),
                                   CAST(s.IdStock AS nvarchar(20)), NULL, 0, 0, NULL, 1, DEFAULT) g
    WHERE ISNULL(s.Usage, 0) = 0 AND (@site IS NULL OR s.Caption LIKE @site)
), ranked AS (
    SELECT *, ROW_NUMBER() OVER (PARTITION BY site ORDER BY Inventory, CalcDay) AS rn FROM days
)
SELECT site,
       CAST(MIN(Inventory) AS int) AS available,        -- lowest free quantity on any day
       CAST(MAX(Inv)       AS int) AS owned,
       CAST(MAX(Confirmed) AS int) AS confirmed_peak,
       CAST(MAX(Offer)     AS int) AS proposed_peak,
       CAST(MAX(Service)   AS int) AS workshop_peak,
       MAX(CASE WHEN rn = 1 THEN CONVERT(varchar(10), CalcDay, 23) END) AS tightest_day
FROM ranked
GROUP BY site
HAVING MAX(Inv) > 0
ORDER BY MIN(Inventory) DESC, site;

/* 4. Day by day for ONE site — compare this with easyJOB's availability screen */
SELECT CONVERT(varchar(10), g.CalcDay, 23) AS day,
       CAST(g.Inv AS int)                   AS owned,
       CAST(g.Inventory AS int)             AS available,
       CAST(ISNULL(g.Confirmed, 0) AS int)  AS confirmed,
       CAST(ISNULL(g.Offer, 0) AS int)      AS proposed,
       CAST(ISNULL(g.Service, 0) AS int)    AS workshop,
       CAST(ISNULL(g.Supplier, 0) AS int)   AS sub_rental
FROM dbo.Stock s
CROSS APPLY dbo.GetAvbl2Stocks(@id, CAST(@start AS datetime), CAST(DATEADD(DAY, 1, @end) AS datetime),
                               CAST(s.IdStock AS nvarchar(20)), NULL, 0, 0, NULL, 1, DEFAULT) g
WHERE s.Caption = N'DE - Pyrbaum'          -- pick one site from query 1
ORDER BY g.CalcDay;

/* 5. Confirmed jobs using the article in the period -------------------------- */
SELECT TOP 20 j.Number AS job_number, j.Caption AS job_name, s.Caption AS site, a.Company AS customer,
       CONVERT(varchar(10), j.DayTimeOut, 23) AS out_date,
       CONVERT(varchar(10), j.DayTimeIn, 23)  AS in_date,
       CAST(SUM(ISNULL(st2j.Factor, 0)) AS int) AS quantity
FROM dbo.Job j
INNER JOIN dbo.JobState jst     ON jst.IdJobState = j.IdJobState
INNER JOIN dbo.StockType2Job st2j ON st2j.IdJob = j.IdJob
LEFT JOIN dbo.Stock s           ON s.IdStock = j.IdStock
LEFT JOIN dbo.Project p         ON p.IdProject = j.IdProject
LEFT JOIN dbo.Address a         ON a.IdAddress = p.IdAddress_Customer
WHERE st2j.IdStockType = @id AND jst.IsConfirmedJob = 1
  AND CAST(j.DayTimeOut AS date) <= @end AND CAST(j.DayTimeIn AS date) >= @start
  AND (@site IS NULL OR s.Caption LIKE @site)
GROUP BY j.Number, j.Caption, s.Caption, a.Company, j.DayTimeOut, j.DayTimeIn
ORDER BY SUM(ISNULL(st2j.Factor, 0)) DESC;

/* 6. German article names — how is StockTypeLng built? ---------------------- */
SELECT COLUMN_NAME, DATA_TYPE
FROM INFORMATION_SCHEMA.COLUMNS
WHERE TABLE_NAME = 'StockTypeLng'
ORDER BY ORDINAL_POSITION;

SELECT TOP 10 * FROM dbo.StockTypeLng WHERE Caption LIKE N'%Bauzaun%';
