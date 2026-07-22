import os
import pyodbc
from datetime import date, timedelta

# INTBI-4 mssql container is the primary SQL server (cutover 2026-07-07).
# The Linux container does not accept Windows auth, so set ITAD_DB_USER /
# ITAD_DB_PASSWORD (SQL login) in the environment. Override ITAD_DB_SERVER
# with intbi-1 to fall back to the legacy server (Windows auth).
_SERVER = os.environ.get("ITAD_DB_SERVER", "intbi-4")
_DRIVER = os.environ.get("ITAD_DB_DRIVER", "ODBC Driver 17 for SQL Server")
_USER = os.environ.get("ITAD_DB_USER")
_PASSWORD = os.environ.get("ITAD_DB_PASSWORD")

if _USER:
    CONN_STR = (
        f"DRIVER={{{_DRIVER}}};SERVER={_SERVER};"
        f"UID={_USER};PWD={_PASSWORD};TrustServerCertificate=yes"
    )
else:
    CONN_STR = (
        f"DRIVER={{{_DRIVER}}};SERVER={_SERVER};"
        f"Trusted_Connection=yes;TrustServerCertificate=yes"
    )

def get_conn():
    return pyodbc.connect(CONN_STR)

def _rows(cursor):
    cols = [d[0] for d in cursor.description]
    return [dict(zip(cols, row)) for row in cursor.fetchall()]

def _scalar(cursor):
    row = cursor.fetchone()
    return row[0] if row else None

# ── Overview KPIs ─────────────────────────────────────────────────────────────

def get_overview():
    today = date.today().isoformat()
    mtd_start = date.today().replace(day=1).isoformat()

    with get_conn() as cn:
        cur = cn.cursor()

        # Received today / MTD (nvarchar Date_Received → TRY_CAST)
        cur.execute("""
            SELECT
                SUM(CASE WHEN TRY_CAST(Date_Received AS date) = CAST(GETDATE() AS date) THEN 1 ELSE 0 END),
                SUM(CASE WHEN TRY_CAST(Date_Received AS date) >= ? THEN 1 ELSE 0 END)
            FROM inteleca_virtual_warehouse.dbo.Inteleca_Virtual_WH
            WHERE TRY_CAST(Date_Received AS date) >= ?
        """, mtd_start, mtd_start)
        recv_today, recv_mtd = cursor_row(cur)

        # Wipes today / MTD / pass rate MTD
        cur.execute("""
            SELECT
                SUM(CASE WHEN CAST(StartTime AS date) = CAST(GETDATE() AS date) THEN 1 ELSE 0 END),
                SUM(CASE WHEN CAST(StartTime AS date) >= ? THEN 1 ELSE 0 END),
                SUM(CASE WHEN CAST(StartTime AS date) >= ? AND State = 'Successful' THEN 1 ELSE 0 END),
                SUM(CASE WHEN CAST(StartTime AS date) >= ?
                         AND State IN ('Fail','Failed','Not_Erased','Cancelled') THEN 1 ELSE 0 END)
            FROM Wipe_Records.dbo.ErasureInfo
            WHERE CAST(StartTime AS date) >= ?
        """, mtd_start, mtd_start, mtd_start, mtd_start)
        wipes_today, wipes_mtd, wipe_pass, wipe_not_pass = cursor_row(cur)
        wipe_total = (wipe_pass or 0) + (wipe_not_pass or 0)
        wipe_pass_rate = round(100.0 * wipe_pass / wipe_total, 1) if wipe_total else None

        # Available inventory count
        cur.execute("""
            SELECT COUNT(*) FROM inteleca_virtual_warehouse.dbo.Inteleca_Virtual_WH
            WHERE Status = 'Available'
        """)
        available = _scalar(cur)

        # FAIL condition % of available
        cur.execute("""
            SELECT
                SUM(CASE WHEN Condition_Code = 'FAIL' THEN 1 ELSE 0 END) * 100.0 / NULLIF(COUNT(*),0)
            FROM inteleca_virtual_warehouse.dbo.Inteleca_Virtual_WH
            WHERE Status = 'Available'
        """)
        fail_pct = _scalar(cur)
        fail_pct = round(float(fail_pct), 1) if fail_pct is not None else None

        # Revenue / margin MTD
        cur.execute("""
            SELECT SUM(Unit_Price), SUM(Gross_Margin), COUNT(*),
                   SUM(Gross_Margin)*100.0/NULLIF(SUM(Unit_Price),0)
            -- 2026-06-25: repointed onto deduped IQ-direct shim (legacy table retiring). See memory project_sales_shim_history_gap.
            FROM Intelebase.dbo.vw_sales_history_legacy
            WHERE Date_Invoiced >= ?
        """, mtd_start)
        rev_mtd, gm_mtd, units_sold_mtd, gm_pct = cursor_row(cur)

        # Open RMAs
        cur.execute("""
            SELECT COUNT(*) FROM inteleca_virtual_sales_log.dbo.RMA_Data
            WHERE status NOT IN ('Closed','Voided')
        """)
        open_rmas = _scalar(cur)

        # Compliance verified MTD
        cur.execute("""
            SELECT COUNT(*) FROM inteleca_virtual_warehouse.dbo.Compliance_Verification_Log
            WHERE Verified_Date >= ? AND Verification_Status = 'VERIFIED'
        """, mtd_start)
        verified_mtd = _scalar(cur)

    return {
        "received_today": recv_today or 0,
        "received_mtd": recv_mtd or 0,
        "wipes_today": wipes_today or 0,
        "wipes_mtd": wipes_mtd or 0,
        "wipe_pass_rate": wipe_pass_rate,
        "available_inventory": available or 0,
        "revenue_mtd": float(rev_mtd or 0),
        "gm_mtd": float(gm_mtd or 0),
        "gm_pct": round(float(gm_pct), 1) if gm_pct else None,
        "units_sold_mtd": units_sold_mtd or 0,
        "open_rmas": open_rmas or 0,
        "verified_mtd": verified_mtd or 0,
        "fail_condition_pct": fail_pct,
    }

def cursor_row(cur):
    row = cur.fetchone()
    return row if row else [None] * 10

# ── Receiving ─────────────────────────────────────────────────────────────────

def get_receiving():
    mtd_start = date.today().replace(day=1).isoformat()
    d30 = (date.today() - timedelta(days=30)).isoformat()

    with get_conn() as cn:
        cur = cn.cursor()

        # 30-day trend
        cur.execute("""
            SELECT CAST(TRY_CAST(Date_Received AS date) AS varchar(10)) as day, COUNT(*) as units
            FROM inteleca_virtual_warehouse.dbo.Inteleca_Virtual_WH
            WHERE TRY_CAST(Date_Received AS date) >= ?
              AND TRY_CAST(Date_Received AS date) <= CAST(GETDATE() AS date)
            GROUP BY CAST(TRY_CAST(Date_Received AS date) AS varchar(10))
            ORDER BY day
        """, d30)
        trend = _rows(cur)

        # By vendor MTD
        cur.execute("""
            SELECT TOP 15 Vendor, COUNT(*) as units
            FROM inteleca_virtual_warehouse.dbo.Inteleca_Virtual_WH
            WHERE TRY_CAST(Date_Received AS date) >= ?
            GROUP BY Vendor ORDER BY units DESC
        """, mtd_start)
        by_vendor = _rows(cur)

        # By PO MTD
        cur.execute("""
            SELECT TOP 50 PO_ID, Vendor,
                   COUNT(*) as units,
                   MIN(TRY_CAST(Date_Received AS date)) as first_recv,
                   MAX(TRY_CAST(Date_Received AS date)) as last_recv,
                   SUM(CAST(REPLACE(REPLACE(Unit_Cost,'$',''),',','') AS decimal(18,4))) as total_cost
            FROM inteleca_virtual_warehouse.dbo.Inteleca_Virtual_WH
            WHERE TRY_CAST(Date_Received AS date) >= ?
            GROUP BY PO_ID, Vendor ORDER BY COUNT(*) DESC
        """, mtd_start)
        by_po = _rows(cur)
        for r in by_po:
            for k in ('first_recv', 'last_recv'):
                if r[k]: r[k] = str(r[k])[:10]
            if r['total_cost'] is not None: r['total_cost'] = float(r['total_cost'])

        # Condition at intake MTD
        cur.execute("""
            SELECT Condition_Code, COUNT(*) as units
            FROM inteleca_virtual_warehouse.dbo.Inteleca_Virtual_WH
            WHERE TRY_CAST(Date_Received AS date) >= ?
            GROUP BY Condition_Code ORDER BY units DESC
        """, mtd_start)
        by_condition = _rows(cur)

        # By warehouse MTD
        cur.execute("""
            SELECT Warehouse, COUNT(*) as units
            FROM inteleca_virtual_warehouse.dbo.Inteleca_Virtual_WH
            WHERE TRY_CAST(Date_Received AS date) >= ?
            GROUP BY Warehouse ORDER BY units DESC
        """, mtd_start)
        by_warehouse = _rows(cur)

    return {
        "trend": _serialize(trend),
        "by_vendor": by_vendor,
        "by_po": _serialize(by_po),
        "by_condition": by_condition,
        "by_warehouse": by_warehouse,
    }

# ── Blancco ───────────────────────────────────────────────────────────────────

def get_blancco():
    mtd_start = date.today().replace(day=1).isoformat()
    d30 = (date.today() - timedelta(days=30)).isoformat()

    with get_conn() as cn:
        cur = cn.cursor()

        # 30-day stacked trend pass/fail/not_erased
        cur.execute("""
            SELECT CAST(CAST(StartTime AS date) AS varchar(10)) as day,
                   SUM(CASE WHEN State='Successful' THEN 1 ELSE 0 END) as passed,
                   SUM(CASE WHEN State IN ('Fail','Failed') THEN 1 ELSE 0 END) as failed,
                   SUM(CASE WHEN State='Not_Erased' THEN 1 ELSE 0 END) as not_erased,
                   COUNT(*) as total
            FROM Wipe_Records.dbo.ErasureInfo
            WHERE CAST(StartTime AS date) >= ?
            GROUP BY CAST(CAST(StartTime AS date) AS varchar(10))
            ORDER BY day
        """, d30)
        trend = _rows(cur)

        # MTD summary
        cur.execute("""
            SELECT COUNT(*) as total,
                   SUM(CASE WHEN State='Successful' THEN 1 ELSE 0 END) as passed,
                   SUM(CASE WHEN State IN ('Fail','Failed') THEN 1 ELSE 0 END) as failed,
                   SUM(CASE WHEN State='Not_Erased' THEN 1 ELSE 0 END) as not_erased,
                   AVG(CAST(DATEDIFF(minute, StartTime, EndTime) AS float)) as avg_minutes
            FROM Wipe_Records.dbo.ErasureInfo
            WHERE CAST(StartTime AS date) >= ?
        """, mtd_start)
        summary = _rows(cur)[0]

        # By interface type
        cur.execute("""
            SELECT InterfaceType,
                   COUNT(*) as total,
                   SUM(CASE WHEN State='Successful' THEN 1 ELSE 0 END) as passed,
                   SUM(CASE WHEN State IN ('Fail','Failed') THEN 1 ELSE 0 END) as failed,
                   SUM(CASE WHEN State='Successful' THEN 1 ELSE 0 END)*100.0/NULLIF(COUNT(*),0) as pass_rate
            FROM Wipe_Records.dbo.ErasureInfo
            WHERE CAST(StartTime AS date) >= ?
              AND InterfaceType IS NOT NULL AND InterfaceType != ''
            GROUP BY InterfaceType ORDER BY total DESC
        """, mtd_start)
        by_interface = _rows(cur)
        for r in by_interface:
            if r['pass_rate'] is not None: r['pass_rate'] = round(float(r['pass_rate']), 1)

        # Top failing models
        cur.execute("""
            SELECT TOP 15 Model, Vendor,
                   COUNT(*) as total_fails,
                   COUNT(DISTINCT InventoryID) as unique_drives
            FROM Wipe_Records.dbo.ErasureInfo
            WHERE State IN ('Fail','Failed') AND CAST(StartTime AS date) >= ?
              AND Model IS NOT NULL AND Model != ''
            GROUP BY Model, Vendor ORDER BY total_fails DESC
        """, mtd_start)
        top_fails = _rows(cur)

        # Drive health summary
        cur.execute("""
            SELECT COUNT(*) as total_drives,
                   AVG(PowerOnHours) as avg_hours,
                   SUM(CASE WHEN PowerOnHours > 30000 THEN 1 ELSE 0 END) as over_30k,
                   MAX(PowerOnHours) as max_hours
            FROM Wipe_Records.dbo.DriveHealthMetrics
        """)
        health = _rows(cur)[0]
        for k in ('avg_hours', 'max_hours'):
            if health[k] is not None: health[k] = round(float(health[k]), 0)

        # By chassis type (SystemInfo)
        cur.execute("""
            SELECT ChassisType, COUNT(*) as units
            FROM Wipe_Records.dbo.SystemInfo
            WHERE ChassisType IS NOT NULL AND ChassisType != ''
            GROUP BY ChassisType ORDER BY units DESC
        """)
        by_chassis = _rows(cur)

    return {
        "trend": trend,
        "summary": _serialize_one(summary),
        "by_interface": _serialize(by_interface),
        "top_fails": top_fails,
        "drive_health": _serialize_one(health),
        "by_chassis": by_chassis,
    }

# ── Grading / Defects ─────────────────────────────────────────────────────────

def get_grading():
    d30 = (date.today() - timedelta(days=30)).isoformat()

    with get_conn() as cn:
        cur = cn.cursor()

        # By category
        cur.execute("""
            SELECT dc.CategoryName, COUNT(*) as defect_count
            FROM Wipe_Records.dbo.InventoryDefects id2
            JOIN Wipe_Records.dbo.Defects d ON id2.DefectID = d.DefectID
            JOIN Wipe_Records.dbo.DefectCategories dc ON d.CategoryID = dc.CategoryID
            GROUP BY dc.CategoryName ORDER BY defect_count DESC
        """)
        by_category = _rows(cur)

        # Top 15 defects
        cur.execute("""
            SELECT TOP 15 d.DefectName, dc.CategoryName, COUNT(*) as cnt
            FROM Wipe_Records.dbo.InventoryDefects id2
            JOIN Wipe_Records.dbo.Defects d ON id2.DefectID = d.DefectID
            JOIN Wipe_Records.dbo.DefectCategories dc ON d.CategoryID = dc.CategoryID
            GROUP BY d.DefectName, dc.CategoryName ORDER BY cnt DESC
        """)
        top_defects = _rows(cur)

        # 30-day trend (by SyncTime)
        cur.execute("""
            SELECT CAST(CAST(SyncTime AS date) AS varchar(10)) as day, COUNT(*) as defects
            FROM Wipe_Records.dbo.InventoryDefects
            WHERE CAST(SyncTime AS date) >= ?
            GROUP BY CAST(CAST(SyncTime AS date) AS varchar(10))
            ORDER BY day
        """, d30)
        trend = _rows(cur)

        # Defects by manufacturer (via SystemInfo join)
        cur.execute("""
            SELECT TOP 15 si.Manufacturer, COUNT(*) as defect_count
            FROM Wipe_Records.dbo.InventoryDefects id2
            JOIN Wipe_Records.dbo.SystemInfo si ON id2.InventoryID = si.InventoryID
            WHERE si.Manufacturer IS NOT NULL AND si.Manufacturer != ''
            GROUP BY si.Manufacturer ORDER BY defect_count DESC
        """)
        by_mfgr = _rows(cur)

        # Condition distribution of available inventory
        cur.execute("""
            SELECT Condition_Code, COUNT(*) as units
            FROM inteleca_virtual_warehouse.dbo.Inteleca_Virtual_WH
            WHERE Status = 'Available'
            GROUP BY Condition_Code ORDER BY units DESC
        """)
        cond_dist = _rows(cur)

    return {
        "by_category": by_category,
        "top_defects": top_defects,
        "trend": trend,
        "by_mfgr": by_mfgr,
        "cond_dist": cond_dist,
    }

# ── Inventory ─────────────────────────────────────────────────────────────────

def get_inventory():
    with get_conn() as cn:
        cur = cn.cursor()

        # By condition
        cur.execute("""
            SELECT Condition_Code, COUNT(*) as units,
                   SUM(TRY_CAST(REPLACE(REPLACE(Unit_Cost,'$',''),',','') AS decimal(18,4))) as cost_basis
            FROM inteleca_virtual_warehouse.dbo.Inteleca_Virtual_WH
            WHERE Status = 'Available'
            GROUP BY Condition_Code ORDER BY units DESC
        """)
        by_condition = _rows(cur)
        for r in by_condition:
            if r['cost_basis'] is not None: r['cost_basis'] = float(r['cost_basis'])

        # Top 15 manufacturers
        cur.execute("""
            SELECT TOP 15 Mfgr, COUNT(*) as units
            FROM inteleca_virtual_warehouse.dbo.Inteleca_Virtual_WH
            WHERE Status = 'Available' AND Mfgr IS NOT NULL AND Mfgr != ''
            GROUP BY Mfgr ORDER BY units DESC
        """)
        by_mfgr = _rows(cur)

        # Aging buckets (days since Date_Received)
        cur.execute("""
            SELECT
                CASE
                    WHEN DATEDIFF(day, TRY_CAST(Date_Received AS date), GETDATE()) < 30  THEN '0-30d'
                    WHEN DATEDIFF(day, TRY_CAST(Date_Received AS date), GETDATE()) < 60  THEN '30-60d'
                    WHEN DATEDIFF(day, TRY_CAST(Date_Received AS date), GETDATE()) < 90  THEN '60-90d'
                    WHEN DATEDIFF(day, TRY_CAST(Date_Received AS date), GETDATE()) < 180 THEN '90-180d'
                    WHEN DATEDIFF(day, TRY_CAST(Date_Received AS date), GETDATE()) < 365 THEN '180-365d'
                    ELSE '365d+'
                END as bucket,
                COUNT(*) as units,
                SUM(TRY_CAST(REPLACE(REPLACE(Unit_Cost,'$',''),',','') AS decimal(18,4))) as cost_basis
            FROM inteleca_virtual_warehouse.dbo.Inteleca_Virtual_WH
            WHERE Status = 'Available'
              AND TRY_CAST(Date_Received AS date) > '1950-01-01'
            GROUP BY
                CASE
                    WHEN DATEDIFF(day, TRY_CAST(Date_Received AS date), GETDATE()) < 30  THEN '0-30d'
                    WHEN DATEDIFF(day, TRY_CAST(Date_Received AS date), GETDATE()) < 60  THEN '30-60d'
                    WHEN DATEDIFF(day, TRY_CAST(Date_Received AS date), GETDATE()) < 90  THEN '60-90d'
                    WHEN DATEDIFF(day, TRY_CAST(Date_Received AS date), GETDATE()) < 180 THEN '90-180d'
                    WHEN DATEDIFF(day, TRY_CAST(Date_Received AS date), GETDATE()) < 365 THEN '180-365d'
                    ELSE '365d+'
                END
        """)
        aging = _rows(cur)
        bucket_order = ['0-30d','30-60d','60-90d','90-180d','180-365d','365d+']
        aging.sort(key=lambda r: bucket_order.index(r['bucket']) if r['bucket'] in bucket_order else 99)
        for r in aging:
            if r['cost_basis'] is not None: r['cost_basis'] = float(r['cost_basis'])

        # By rep
        cur.execute("""
            SELECT TOP 20 Rep, COUNT(*) as units
            FROM inteleca_virtual_warehouse.dbo.Inteleca_Virtual_WH
            WHERE Status = 'Available' AND Rep IS NOT NULL AND Rep != ''
            GROUP BY Rep ORDER BY units DESC
        """)
        by_rep = _rows(cur)

        # Summary totals
        cur.execute("""
            SELECT
                SUM(CASE WHEN Status='Available' THEN 1 ELSE 0 END) as available,
                SUM(CASE WHEN Status='Reserved' THEN 1 ELSE 0 END) as reserved,
                SUM(TRY_CAST(REPLACE(REPLACE(Unit_Cost,'$',''),',','') AS decimal(18,4))) as total_cost,
                AVG(CASE WHEN TRY_CAST(Date_Received AS date) > '1950-01-01'
                         THEN DATEDIFF(day, TRY_CAST(Date_Received AS date), GETDATE()) END) as avg_age_days
            FROM inteleca_virtual_warehouse.dbo.Inteleca_Virtual_WH
            WHERE Status IN ('Available','Reserved')
        """)
        summary = _rows(cur)[0]
        if summary['total_cost'] is not None: summary['total_cost'] = float(summary['total_cost'])
        if summary['avg_age_days'] is not None: summary['avg_age_days'] = round(float(summary['avg_age_days']), 0)

    return {
        "by_condition": by_condition,
        "by_mfgr": by_mfgr,
        "aging": aging,
        "by_rep": by_rep,
        "summary": summary,
    }

# ── Sales ─────────────────────────────────────────────────────────────────────

def get_sales():
    today = date.today()
    mtd_start = today.replace(day=1).isoformat()
    qtd_start = date(today.year, ((today.month - 1) // 3) * 3 + 1, 1).isoformat()
    ytd_start = date(today.year, 1, 1).isoformat()
    d30 = (today - timedelta(days=30)).isoformat()

    with get_conn() as cn:
        cur = cn.cursor()

        # 30-day daily revenue + margin
        cur.execute("""
            SELECT CAST(CAST(Date_Invoiced AS date) AS varchar(10)) as day,
                   SUM(Unit_Price) as revenue,
                   SUM(Gross_Margin) as gross_margin,
                   COUNT(*) as units
            FROM Intelebase.dbo.vw_sales_history_legacy
            WHERE Date_Invoiced >= ?
            GROUP BY CAST(CAST(Date_Invoiced AS date) AS varchar(10))
            ORDER BY day
        """, d30)
        trend = _rows(cur)
        for r in trend:
            r['revenue'] = float(r['revenue'] or 0)
            r['gross_margin'] = float(r['gross_margin'] or 0)

        # MTD/QTD/YTD summary
        summaries = []
        for label, start in [('MTD', mtd_start), ('QTD', qtd_start), ('YTD', ytd_start)]:
            cur.execute("""
                SELECT COUNT(*) as units,
                       SUM(Unit_Price) as revenue,
                       SUM(Gross_Margin) as gross_margin,
                       SUM(Gross_Margin)*100.0/NULLIF(SUM(Unit_Price),0) as gm_pct
                FROM Intelebase.dbo.vw_sales_history_legacy
                WHERE Date_Invoiced >= ?
            """, start)
            r = _rows(cur)[0]
            r['period'] = label
            r['revenue'] = float(r['revenue'] or 0)
            r['gross_margin'] = float(r['gross_margin'] or 0)
            r['gm_pct'] = round(float(r['gm_pct']), 1) if r['gm_pct'] else None
            summaries.append(r)

        # By SO rep MTD
        cur.execute("""
            SELECT TOP 20 SO_Rep,
                   COUNT(*) as units,
                   SUM(Unit_Price) as revenue,
                   SUM(Gross_Margin) as gross_margin,
                   SUM(Gross_Margin)*100.0/NULLIF(SUM(Unit_Price),0) as gm_pct
            FROM Intelebase.dbo.vw_sales_history_legacy
            WHERE Date_Invoiced >= ? AND SO_Rep IS NOT NULL AND SO_Rep != ''
            GROUP BY SO_Rep ORDER BY revenue DESC
        """, mtd_start)
        by_rep = _rows(cur)
        for r in by_rep:
            r['revenue'] = float(r['revenue'] or 0)
            r['gross_margin'] = float(r['gross_margin'] or 0)
            r['gm_pct'] = round(float(r['gm_pct']), 1) if r['gm_pct'] else None

        # By condition MTD
        cur.execute("""
            SELECT Condition_Code,
                   COUNT(*) as units,
                   SUM(Unit_Price) as revenue,
                   SUM(Gross_Margin) as gross_margin,
                   AVG(DATEDIFF(day, CAST(Date_Received AS date), CAST(Date_Invoiced AS date))) as avg_dis
            FROM Intelebase.dbo.vw_sales_history_legacy
            WHERE Date_Invoiced >= ?
            GROUP BY Condition_Code ORDER BY revenue DESC
        """, mtd_start)
        by_condition = _rows(cur)
        for r in by_condition:
            r['revenue'] = float(r['revenue'] or 0)
            r['gross_margin'] = float(r['gross_margin'] or 0)
            if r['avg_dis'] is not None: r['avg_dis'] = round(float(r['avg_dis']), 0)

        # By mfgr MTD
        cur.execute("""
            SELECT TOP 15 Mfgr, SUM(Unit_Price) as revenue, SUM(Gross_Margin) as gross_margin
            FROM Intelebase.dbo.vw_sales_history_legacy
            WHERE Date_Invoiced >= ? AND Mfgr IS NOT NULL AND Mfgr != ''
            GROUP BY Mfgr ORDER BY revenue DESC
        """, mtd_start)
        by_mfgr = _rows(cur)
        for r in by_mfgr:
            r['revenue'] = float(r['revenue'] or 0)
            r['gross_margin'] = float(r['gross_margin'] or 0)

        # Pipeline: received vs sold per day (30d)
        cur.execute("""
            SELECT CAST(CAST(Date_Invoiced AS date) AS varchar(10)) as day, COUNT(*) as sold
            FROM Intelebase.dbo.vw_sales_history_legacy
            WHERE Date_Invoiced >= ?
            GROUP BY CAST(CAST(Date_Invoiced AS date) AS varchar(10))
            ORDER BY day
        """, d30)
        sold_daily = {r['day']: r['sold'] for r in _rows(cur)}

        cur.execute("""
            SELECT CAST(TRY_CAST(Date_Received AS date) AS varchar(10)) as day, COUNT(*) as received
            FROM inteleca_virtual_warehouse.dbo.Inteleca_Virtual_WH
            WHERE TRY_CAST(Date_Received AS date) >= ?
              AND TRY_CAST(Date_Received AS date) <= CAST(GETDATE() AS date)
            GROUP BY CAST(TRY_CAST(Date_Received AS date) AS varchar(10))
            ORDER BY day
        """, d30)
        recv_daily = {r['day']: r['received'] for r in _rows(cur)}

        all_days = sorted(set(list(sold_daily.keys()) + list(recv_daily.keys())))
        pipeline = [{"day": d, "received": recv_daily.get(d, 0), "sold": sold_daily.get(d, 0)} for d in all_days]

    return {
        "trend": trend,
        "summaries": summaries,
        "by_rep": by_rep,
        "by_condition": by_condition,
        "by_mfgr": by_mfgr,
        "pipeline": pipeline,
    }

# ── RMA ───────────────────────────────────────────────────────────────────────

def get_rma():
    mtd_start = date.today().replace(day=1).isoformat()

    with get_conn() as cn:
        cur = cn.cursor()

        # Summary
        cur.execute("""
            SELECT
                SUM(CASE WHEN status NOT IN ('Closed','Voided') THEN 1 ELSE 0 END) as open_count,
                SUM(CASE WHEN status='Closed' AND closeddate >= ? THEN 1 ELSE 0 END) as closed_mtd,
                SUM(CASE WHEN status NOT IN ('Closed','Voided') THEN amount ELSE 0 END) as open_value,
                AVG(CASE WHEN status='Closed' AND closeddate IS NOT NULL AND openeddate IS NOT NULL
                         THEN DATEDIFF(day, openeddate, closeddate) END) as avg_cycle_days
            FROM inteleca_virtual_sales_log.dbo.RMA_Data
        """, mtd_start)
        summary = _rows(cur)[0]
        if summary['open_value'] is not None: summary['open_value'] = float(summary['open_value'])
        if summary['avg_cycle_days'] is not None: summary['avg_cycle_days'] = round(float(summary['avg_cycle_days']), 1)

        # By reason code
        cur.execute("""
            SELECT reasoncode,
                   SUM(CASE WHEN status NOT IN ('Closed','Voided') THEN 1 ELSE 0 END) as open_cnt,
                   SUM(CASE WHEN status='Closed' THEN 1 ELSE 0 END) as closed_cnt
            FROM inteleca_virtual_sales_log.dbo.RMA_Data
            WHERE reasoncode IS NOT NULL AND reasoncode != ''
            GROUP BY reasoncode
            ORDER BY SUM(CASE WHEN status NOT IN ('Closed','Voided') THEN 1 ELSE 0 END)
                   + SUM(CASE WHEN status='Closed' THEN 1 ELSE 0 END) DESC
        """)
        by_reason = _rows(cur)

        # 6-month monthly trend
        cur.execute("""
            SELECT FORMAT(openeddate,'yyyy-MM') as month, COUNT(*) as rma_count,
                   SUM(amount) as value
            FROM inteleca_virtual_sales_log.dbo.RMA_Data
            WHERE openeddate >= DATEADD(month,-6,GETDATE())
            GROUP BY FORMAT(openeddate,'yyyy-MM')
            ORDER BY month
        """)
        trend = _rows(cur)
        for r in trend:
            if r['value'] is not None: r['value'] = float(r['value'])

        # Open RMA list top 50
        cur.execute("""
            SELECT TOP 50
                r.returnid, r.soid, r.cvcode, r.status, r.amount, r.reasoncode, r.sorep,
                r.openeddate,
                DATEDIFF(day, r.openeddate, GETDATE()) as days_open
            FROM inteleca_virtual_sales_log.dbo.RMA_Data r
            WHERE r.status NOT IN ('Closed','Voided')
            ORDER BY r.openeddate ASC
        """)
        open_list = _rows(cur)
        for r in open_list:
            if r['openeddate']: r['openeddate'] = str(r['openeddate'])[:10]
            if r['amount'] is not None: r['amount'] = float(r['amount'])

    return {
        "summary": summary,
        "by_reason": by_reason,
        "trend": trend,
        "open_list": open_list,
    }

# ── Compliance ────────────────────────────────────────────────────────────────

def get_compliance():
    mtd_start = date.today().replace(day=1).isoformat()
    d30 = (date.today() - timedelta(days=30)).isoformat()

    with get_conn() as cn:
        cur = cn.cursor()

        # MTD summary
        cur.execute("""
            SELECT
                SUM(CASE WHEN Verification_Status='VERIFIED' THEN 1 ELSE 0 END) as verified,
                SUM(CASE WHEN Verification_Status='PENDING' THEN 1 ELSE 0 END) as pending,
                SUM(CASE WHEN Verification_Status='FAILED' THEN 1 ELSE 0 END) as failed,
                COUNT(*) as total,
                SUM(CASE WHEN Verification_Status='VERIFIED' THEN 1 ELSE 0 END)*100.0/NULLIF(COUNT(*),0) as verify_rate
            FROM inteleca_virtual_warehouse.dbo.Compliance_Verification_Log
            WHERE Verification_Date >= ?
        """, mtd_start)
        summary = _rows(cur)[0]
        if summary['verify_rate'] is not None: summary['verify_rate'] = round(float(summary['verify_rate']), 1)

        # By compliance standard
        cur.execute("""
            SELECT Compliance_Standards_Applied as standard,
                   COUNT(*) as cnt,
                   SUM(CASE WHEN Verification_Status='VERIFIED' THEN 1 ELSE 0 END) as verified
            FROM inteleca_virtual_warehouse.dbo.Compliance_Verification_Log
            WHERE Verification_Date >= ?
              AND Compliance_Standards_Applied IS NOT NULL
            GROUP BY Compliance_Standards_Applied
            ORDER BY cnt DESC
        """, mtd_start)
        by_standard = _rows(cur)

        # 30-day trend
        cur.execute("""
            SELECT CAST(CAST(Verification_Date AS date) AS varchar(10)) as day,
                   COUNT(*) as total,
                   SUM(CASE WHEN Verification_Status='VERIFIED' THEN 1 ELSE 0 END) as verified
            FROM inteleca_virtual_warehouse.dbo.Compliance_Verification_Log
            WHERE CAST(Verification_Date AS date) >= ?
            GROUP BY CAST(CAST(Verification_Date AS date) AS varchar(10))
            ORDER BY day
        """, d30)
        trend = _rows(cur)

        # By item source × status
        cur.execute("""
            SELECT Item_Source, Verification_Status, COUNT(*) as cnt
            FROM inteleca_virtual_warehouse.dbo.Compliance_Verification_Log
            WHERE Verification_Date >= ?
              AND Item_Source IS NOT NULL
            GROUP BY Item_Source, Verification_Status
            ORDER BY Item_Source, Verification_Status
        """, mtd_start)
        by_source = _rows(cur)

    return {
        "summary": summary,
        "by_standard": by_standard,
        "trend": trend,
        "by_source": by_source,
    }

# ── Helpers ───────────────────────────────────────────────────────────────────

def _serialize(rows):
    out = []
    for r in rows:
        d = {}
        for k, v in r.items():
            if hasattr(v, 'isoformat'):
                d[k] = str(v)[:10]
            elif hasattr(v, '__float__'):
                d[k] = float(v)
            else:
                d[k] = v
        out.append(d)
    return out

def _serialize_one(row):
    if not row:
        return {}
    d = {}
    for k, v in row.items():
        if hasattr(v, 'isoformat'):
            d[k] = str(v)[:10]
        elif hasattr(v, '__float__'):
            d[k] = float(v)
        else:
            d[k] = v
    return d
