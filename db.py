import os
from contextlib import closing
from datetime import date, timedelta

import psycopg2

# 2026-08-27: ported from pyodbc/T-SQL to psycopg2/PostgreSQL. The SQL Server
# estate (INTBI-1 and the INTBI-4 mssql facade) is retired; the only store is
# PostgreSQL on INTBI-4 (192.168.140.131:5432, db inteleca, schema per legacy DB).
# Sales reads come from intelebase.vw_sales_history_legacy -- the old
# inteleca_virtual_sales_log.inteleca_virtual_sales_history froze at 2026-03-20.
# Set ITAD_DB_USER / ITAD_DB_PASSWORD to a PG role that is a member of
# intelebase_sales_read plus the wipe_records / inteleca_virtual_warehouse /
# inteleca_virtual_sales_log read roles.
_HOST = os.environ.get("ITAD_DB_SERVER", "192.168.140.131")
_PORT = os.environ.get("ITAD_DB_PORT", "5432")
_DBNAME = os.environ.get("ITAD_DB_NAME", "inteleca")
_USER = os.environ.get("ITAD_DB_USER")
_PASSWORD = os.environ.get("ITAD_DB_PASSWORD")


def get_conn():
    return psycopg2.connect(
        host=_HOST, port=_PORT, dbname=_DBNAME, user=_USER, password=_PASSWORD,
        connect_timeout=10, application_name="ITAD_Facility_Dashboard",
    )


def _rows(cursor):
    cols = [d[0] for d in cursor.description]
    return [dict(zip(cols, row)) for row in cursor.fetchall()]


def _scalar(cursor):
    row = cursor.fetchone()
    return row[0] if row else None


# Inteleca_Virtual_WH stores Date_Received / Unit_Cost as text. These mirror the
# old TRY_CAST(...) expressions: blank -> NULL, otherwise cast.
RECV_DATE = "NULLIF(date_received,'')::date"
UNIT_COST = "NULLIF(regexp_replace(unit_cost, '[$,]', '', 'g'),'')::numeric"

SALES = "intelebase.vw_sales_history_legacy"
WH = "inteleca_virtual_warehouse.inteleca_virtual_wh"
COMPLIANCE = "inteleca_virtual_warehouse.compliance_verification_log"
RMA = "inteleca_virtual_sales_log.rma_data"
ERASURE = "wipe_records.erasureinfo"

# -- Overview KPIs -------------------------------------------------------------

def get_overview():
    mtd_start = date.today().replace(day=1).isoformat()

    with closing(get_conn()) as cn:
        cur = cn.cursor()

        # Received today / MTD
        cur.execute(f"""
            SELECT
                SUM(CASE WHEN {RECV_DATE} = CURRENT_DATE THEN 1 ELSE 0 END),
                SUM(CASE WHEN {RECV_DATE} >= %s THEN 1 ELSE 0 END)
            FROM {WH}
            WHERE {RECV_DATE} >= %s
        """, (mtd_start, mtd_start))
        recv_today, recv_mtd = cursor_row(cur)

        # Wipes today / MTD / pass rate MTD
        cur.execute(f"""
            SELECT
                SUM(CASE WHEN starttime::date = CURRENT_DATE THEN 1 ELSE 0 END),
                SUM(CASE WHEN starttime::date >= %s THEN 1 ELSE 0 END),
                SUM(CASE WHEN starttime::date >= %s AND state = 'Successful' THEN 1 ELSE 0 END),
                SUM(CASE WHEN starttime::date >= %s
                         AND state IN ('Fail','Failed','Not_Erased','Cancelled') THEN 1 ELSE 0 END)
            FROM {ERASURE}
            WHERE starttime::date >= %s
        """, (mtd_start, mtd_start, mtd_start, mtd_start))
        wipes_today, wipes_mtd, wipe_pass, wipe_not_pass = cursor_row(cur)
        wipe_total = (wipe_pass or 0) + (wipe_not_pass or 0)
        wipe_pass_rate = round(100.0 * wipe_pass / wipe_total, 1) if wipe_total else None

        # Available inventory count
        cur.execute(f"SELECT COUNT(*) FROM {WH} WHERE status = 'Available'")
        available = _scalar(cur)

        # FAIL condition % of available
        cur.execute(f"""
            SELECT
                SUM(CASE WHEN condition_code = 'FAIL' THEN 1 ELSE 0 END) * 100.0 / NULLIF(COUNT(*),0)
            FROM {WH}
            WHERE status = 'Available'
        """)
        fail_pct = _scalar(cur)
        fail_pct = round(float(fail_pct), 1) if fail_pct is not None else None

        # Revenue / margin MTD
        cur.execute(f"""
            SELECT SUM(unit_price), SUM(gross_margin), COUNT(*),
                   SUM(gross_margin)*100.0/NULLIF(SUM(unit_price),0)
            FROM {SALES}
            WHERE date_invoiced >= %s
        """, (mtd_start,))
        rev_mtd, gm_mtd, units_sold_mtd, gm_pct = cursor_row(cur)

        # Open RMAs
        cur.execute(f"""
            SELECT COUNT(*) FROM {RMA}
            WHERE status NOT IN ('Closed','Voided')
        """)
        open_rmas = _scalar(cur)

        # Compliance verified MTD
        cur.execute(f"""
            SELECT COUNT(*) FROM {COMPLIANCE}
            WHERE verified_date >= %s AND verification_status = 'VERIFIED'
        """, (mtd_start,))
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

# -- Receiving -----------------------------------------------------------------

def get_receiving():
    mtd_start = date.today().replace(day=1).isoformat()
    d30 = (date.today() - timedelta(days=30)).isoformat()

    with closing(get_conn()) as cn:
        cur = cn.cursor()

        # 30-day trend
        cur.execute(f"""
            SELECT to_char({RECV_DATE}, 'YYYY-MM-DD') as day, COUNT(*) as units
            FROM {WH}
            WHERE {RECV_DATE} >= %s
              AND {RECV_DATE} <= CURRENT_DATE
            GROUP BY 1
            ORDER BY day
        """, (d30,))
        trend = _rows(cur)

        # By vendor MTD
        cur.execute(f"""
            SELECT vendor as "Vendor", COUNT(*) as units
            FROM {WH}
            WHERE {RECV_DATE} >= %s
            GROUP BY vendor ORDER BY units DESC
            LIMIT 15
        """, (mtd_start,))
        by_vendor = _rows(cur)

        # By PO MTD
        cur.execute(f"""
            SELECT po_id as "PO_ID", vendor as "Vendor",
                   COUNT(*) as units,
                   MIN({RECV_DATE}) as first_recv,
                   MAX({RECV_DATE}) as last_recv,
                   SUM({UNIT_COST}) as total_cost
            FROM {WH}
            WHERE {RECV_DATE} >= %s
            GROUP BY po_id, vendor ORDER BY COUNT(*) DESC
            LIMIT 50
        """, (mtd_start,))
        by_po = _rows(cur)
        for r in by_po:
            for k in ('first_recv', 'last_recv'):
                if r[k]: r[k] = str(r[k])[:10]
            if r['total_cost'] is not None: r['total_cost'] = float(r['total_cost'])

        # Condition at intake MTD
        cur.execute(f"""
            SELECT condition_code as "Condition_Code", COUNT(*) as units
            FROM {WH}
            WHERE {RECV_DATE} >= %s
            GROUP BY condition_code ORDER BY units DESC
        """, (mtd_start,))
        by_condition = _rows(cur)

        # By warehouse MTD
        cur.execute(f"""
            SELECT warehouse as "Warehouse", COUNT(*) as units
            FROM {WH}
            WHERE {RECV_DATE} >= %s
            GROUP BY warehouse ORDER BY units DESC
        """, (mtd_start,))
        by_warehouse = _rows(cur)

    return {
        "trend": _serialize(trend),
        "by_vendor": by_vendor,
        "by_po": _serialize(by_po),
        "by_condition": by_condition,
        "by_warehouse": by_warehouse,
    }

# -- Blancco -------------------------------------------------------------------

def get_blancco():
    mtd_start = date.today().replace(day=1).isoformat()
    d30 = (date.today() - timedelta(days=30)).isoformat()

    with closing(get_conn()) as cn:
        cur = cn.cursor()

        # 30-day stacked trend pass/fail/not_erased
        cur.execute(f"""
            SELECT to_char(starttime::date, 'YYYY-MM-DD') as day,
                   SUM(CASE WHEN state='Successful' THEN 1 ELSE 0 END) as passed,
                   SUM(CASE WHEN state IN ('Fail','Failed') THEN 1 ELSE 0 END) as failed,
                   SUM(CASE WHEN state='Not_Erased' THEN 1 ELSE 0 END) as not_erased,
                   COUNT(*) as total
            FROM {ERASURE}
            WHERE starttime::date >= %s
            GROUP BY 1
            ORDER BY day
        """, (d30,))
        trend = _rows(cur)

        # MTD summary
        cur.execute(f"""
            SELECT COUNT(*) as total,
                   SUM(CASE WHEN state='Successful' THEN 1 ELSE 0 END) as passed,
                   SUM(CASE WHEN state IN ('Fail','Failed') THEN 1 ELSE 0 END) as failed,
                   SUM(CASE WHEN state='Not_Erased' THEN 1 ELSE 0 END) as not_erased,
                   AVG(EXTRACT(EPOCH FROM (endtime - starttime)) / 60.0) as avg_minutes
            FROM {ERASURE}
            WHERE starttime::date >= %s
        """, (mtd_start,))
        summary = _rows(cur)[0]

        # By interface type
        cur.execute(f"""
            SELECT interfacetype as "InterfaceType",
                   COUNT(*) as total,
                   SUM(CASE WHEN state='Successful' THEN 1 ELSE 0 END) as passed,
                   SUM(CASE WHEN state IN ('Fail','Failed') THEN 1 ELSE 0 END) as failed,
                   SUM(CASE WHEN state='Successful' THEN 1 ELSE 0 END)*100.0/NULLIF(COUNT(*),0) as pass_rate
            FROM {ERASURE}
            WHERE starttime::date >= %s
              AND interfacetype IS NOT NULL AND interfacetype != ''
            GROUP BY interfacetype ORDER BY total DESC
        """, (mtd_start,))
        by_interface = _rows(cur)
        for r in by_interface:
            if r['pass_rate'] is not None: r['pass_rate'] = round(float(r['pass_rate']), 1)

        # Top failing models
        cur.execute(f"""
            SELECT model as "Model", vendor as "Vendor",
                   COUNT(*) as total_fails,
                   COUNT(DISTINCT inventoryid) as unique_drives
            FROM {ERASURE}
            WHERE state IN ('Fail','Failed') AND starttime::date >= %s
              AND model IS NOT NULL AND model != ''
            GROUP BY model, vendor ORDER BY total_fails DESC
            LIMIT 15
        """, (mtd_start,))
        top_fails = _rows(cur)

        # Drive health summary
        cur.execute("""
            SELECT COUNT(*) as total_drives,
                   AVG(poweronhours) as avg_hours,
                   SUM(CASE WHEN poweronhours > 30000 THEN 1 ELSE 0 END) as over_30k,
                   MAX(poweronhours) as max_hours
            FROM wipe_records.drivehealthmetrics
        """)
        health = _rows(cur)[0]
        for k in ('avg_hours', 'max_hours'):
            if health[k] is not None: health[k] = round(float(health[k]), 0)

        # By chassis type (SystemInfo)
        cur.execute("""
            SELECT chassistype as "ChassisType", COUNT(*) as units
            FROM wipe_records.systeminfo
            WHERE chassistype IS NOT NULL AND chassistype != ''
            GROUP BY chassistype ORDER BY units DESC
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

# -- Grading / Defects ---------------------------------------------------------

def get_grading():
    d30 = (date.today() - timedelta(days=30)).isoformat()

    with closing(get_conn()) as cn:
        cur = cn.cursor()

        # By category
        cur.execute("""
            SELECT dc.categoryname as "CategoryName", COUNT(*) as defect_count
            FROM wipe_records.inventorydefects id2
            JOIN wipe_records.defects d ON id2.defectid = d.defectid
            JOIN wipe_records.defectcategories dc ON d.categoryid = dc.categoryid
            GROUP BY dc.categoryname ORDER BY defect_count DESC
        """)
        by_category = _rows(cur)

        # Top 15 defects
        cur.execute("""
            SELECT d.defectname as "DefectName", dc.categoryname as "CategoryName", COUNT(*) as cnt
            FROM wipe_records.inventorydefects id2
            JOIN wipe_records.defects d ON id2.defectid = d.defectid
            JOIN wipe_records.defectcategories dc ON d.categoryid = dc.categoryid
            GROUP BY d.defectname, dc.categoryname ORDER BY cnt DESC
            LIMIT 15
        """)
        top_defects = _rows(cur)

        # 30-day trend (by SyncTime)
        cur.execute("""
            SELECT to_char(synctime::date, 'YYYY-MM-DD') as day, COUNT(*) as defects
            FROM wipe_records.inventorydefects
            WHERE synctime::date >= %s
            GROUP BY 1
            ORDER BY day
        """, (d30,))
        trend = _rows(cur)

        # Defects by manufacturer (via SystemInfo join)
        cur.execute("""
            SELECT si.manufacturer as "Manufacturer", COUNT(*) as defect_count
            FROM wipe_records.inventorydefects id2
            JOIN wipe_records.systeminfo si ON id2.inventoryid = si.inventoryid
            WHERE si.manufacturer IS NOT NULL AND si.manufacturer != ''
            GROUP BY si.manufacturer ORDER BY defect_count DESC
            LIMIT 15
        """)
        by_mfgr = _rows(cur)

        # Condition distribution of available inventory
        cur.execute(f"""
            SELECT condition_code as "Condition_Code", COUNT(*) as units
            FROM {WH}
            WHERE status = 'Available'
            GROUP BY condition_code ORDER BY units DESC
        """)
        cond_dist = _rows(cur)

    return {
        "by_category": by_category,
        "top_defects": top_defects,
        "trend": trend,
        "by_mfgr": by_mfgr,
        "cond_dist": cond_dist,
    }

# -- Inventory -----------------------------------------------------------------

AGE_BUCKET = f"""
                CASE
                    WHEN CURRENT_DATE - {RECV_DATE} < 30  THEN '0-30d'
                    WHEN CURRENT_DATE - {RECV_DATE} < 60  THEN '30-60d'
                    WHEN CURRENT_DATE - {RECV_DATE} < 90  THEN '60-90d'
                    WHEN CURRENT_DATE - {RECV_DATE} < 180 THEN '90-180d'
                    WHEN CURRENT_DATE - {RECV_DATE} < 365 THEN '180-365d'
                    ELSE '365d+'
                END"""

def get_inventory():
    with closing(get_conn()) as cn:
        cur = cn.cursor()

        # By condition
        cur.execute(f"""
            SELECT condition_code as "Condition_Code", COUNT(*) as units,
                   SUM({UNIT_COST}) as cost_basis
            FROM {WH}
            WHERE status = 'Available'
            GROUP BY condition_code ORDER BY units DESC
        """)
        by_condition = _rows(cur)
        for r in by_condition:
            if r['cost_basis'] is not None: r['cost_basis'] = float(r['cost_basis'])

        # Top 15 manufacturers
        cur.execute(f"""
            SELECT mfgr as "Mfgr", COUNT(*) as units
            FROM {WH}
            WHERE status = 'Available' AND mfgr IS NOT NULL AND mfgr != ''
            GROUP BY mfgr ORDER BY units DESC
            LIMIT 15
        """)
        by_mfgr = _rows(cur)

        # Aging buckets (days since Date_Received)
        cur.execute(f"""
            SELECT {AGE_BUCKET} as bucket,
                COUNT(*) as units,
                SUM({UNIT_COST}) as cost_basis
            FROM {WH}
            WHERE status = 'Available'
              AND {RECV_DATE} > '1950-01-01'
            GROUP BY 1
        """)
        aging = _rows(cur)
        bucket_order = ['0-30d','30-60d','60-90d','90-180d','180-365d','365d+']
        aging.sort(key=lambda r: bucket_order.index(r['bucket']) if r['bucket'] in bucket_order else 99)
        for r in aging:
            if r['cost_basis'] is not None: r['cost_basis'] = float(r['cost_basis'])

        # By rep
        cur.execute(f"""
            SELECT rep as "Rep", COUNT(*) as units
            FROM {WH}
            WHERE status = 'Available' AND rep IS NOT NULL AND rep != ''
            GROUP BY rep ORDER BY units DESC
            LIMIT 20
        """)
        by_rep = _rows(cur)

        # Summary totals
        cur.execute(f"""
            SELECT
                SUM(CASE WHEN status='Available' THEN 1 ELSE 0 END) as available,
                SUM(CASE WHEN status='Reserved' THEN 1 ELSE 0 END) as reserved,
                SUM({UNIT_COST}) as total_cost,
                AVG(CASE WHEN {RECV_DATE} > '1950-01-01'
                         THEN CURRENT_DATE - {RECV_DATE} END) as avg_age_days
            FROM {WH}
            WHERE status IN ('Available','Reserved')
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

# -- Sales ---------------------------------------------------------------------

def get_sales():
    today = date.today()
    mtd_start = today.replace(day=1).isoformat()
    qtd_start = date(today.year, ((today.month - 1) // 3) * 3 + 1, 1).isoformat()
    ytd_start = date(today.year, 1, 1).isoformat()
    d30 = (today - timedelta(days=30)).isoformat()

    with closing(get_conn()) as cn:
        cur = cn.cursor()

        # 30-day daily revenue + margin
        cur.execute(f"""
            SELECT to_char(date_invoiced, 'YYYY-MM-DD') as day,
                   SUM(unit_price) as revenue,
                   SUM(gross_margin) as gross_margin,
                   COUNT(*) as units
            FROM {SALES}
            WHERE date_invoiced >= %s
            GROUP BY 1
            ORDER BY day
        """, (d30,))
        trend = _rows(cur)
        for r in trend:
            r['revenue'] = float(r['revenue'] or 0)
            r['gross_margin'] = float(r['gross_margin'] or 0)

        # MTD/QTD/YTD summary
        summaries = []
        for label, start in [('MTD', mtd_start), ('QTD', qtd_start), ('YTD', ytd_start)]:
            cur.execute(f"""
                SELECT COUNT(*) as units,
                       SUM(unit_price) as revenue,
                       SUM(gross_margin) as gross_margin,
                       SUM(gross_margin)*100.0/NULLIF(SUM(unit_price),0) as gm_pct
                FROM {SALES}
                WHERE date_invoiced >= %s
            """, (start,))
            r = _rows(cur)[0]
            r['period'] = label
            r['revenue'] = float(r['revenue'] or 0)
            r['gross_margin'] = float(r['gross_margin'] or 0)
            r['gm_pct'] = round(float(r['gm_pct']), 1) if r['gm_pct'] else None
            summaries.append(r)

        # By SO rep MTD
        cur.execute(f"""
            SELECT so_rep as "SO_Rep",
                   COUNT(*) as units,
                   SUM(unit_price) as revenue,
                   SUM(gross_margin) as gross_margin,
                   SUM(gross_margin)*100.0/NULLIF(SUM(unit_price),0) as gm_pct
            FROM {SALES}
            WHERE date_invoiced >= %s AND so_rep IS NOT NULL AND so_rep != ''
            GROUP BY so_rep ORDER BY revenue DESC
            LIMIT 20
        """, (mtd_start,))
        by_rep = _rows(cur)
        for r in by_rep:
            r['revenue'] = float(r['revenue'] or 0)
            r['gross_margin'] = float(r['gross_margin'] or 0)
            r['gm_pct'] = round(float(r['gm_pct']), 1) if r['gm_pct'] else None

        # By condition MTD
        cur.execute(f"""
            SELECT condition_code as "Condition_Code",
                   COUNT(*) as units,
                   SUM(unit_price) as revenue,
                   SUM(gross_margin) as gross_margin,
                   AVG(date_invoiced - date_received) as avg_dis
            FROM {SALES}
            WHERE date_invoiced >= %s
            GROUP BY condition_code ORDER BY revenue DESC
        """, (mtd_start,))
        by_condition = _rows(cur)
        for r in by_condition:
            r['revenue'] = float(r['revenue'] or 0)
            r['gross_margin'] = float(r['gross_margin'] or 0)
            if r['avg_dis'] is not None: r['avg_dis'] = round(float(r['avg_dis']), 0)

        # By mfgr MTD
        cur.execute(f"""
            SELECT mfgr as "Mfgr", SUM(unit_price) as revenue, SUM(gross_margin) as gross_margin
            FROM {SALES}
            WHERE date_invoiced >= %s AND mfgr IS NOT NULL AND mfgr != ''
            GROUP BY mfgr ORDER BY revenue DESC
            LIMIT 15
        """, (mtd_start,))
        by_mfgr = _rows(cur)
        for r in by_mfgr:
            r['revenue'] = float(r['revenue'] or 0)
            r['gross_margin'] = float(r['gross_margin'] or 0)

        # Pipeline: received vs sold per day (30d)
        cur.execute(f"""
            SELECT to_char(date_invoiced, 'YYYY-MM-DD') as day, COUNT(*) as sold
            FROM {SALES}
            WHERE date_invoiced >= %s
            GROUP BY 1
            ORDER BY day
        """, (d30,))
        sold_daily = {r['day']: r['sold'] for r in _rows(cur)}

        cur.execute(f"""
            SELECT to_char({RECV_DATE}, 'YYYY-MM-DD') as day, COUNT(*) as received
            FROM {WH}
            WHERE {RECV_DATE} >= %s
              AND {RECV_DATE} <= CURRENT_DATE
            GROUP BY 1
            ORDER BY day
        """, (d30,))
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

# -- RMA -----------------------------------------------------------------------

def get_rma():
    mtd_start = date.today().replace(day=1).isoformat()

    with closing(get_conn()) as cn:
        cur = cn.cursor()

        # Summary
        cur.execute(f"""
            SELECT
                SUM(CASE WHEN status NOT IN ('Closed','Voided') THEN 1 ELSE 0 END) as open_count,
                SUM(CASE WHEN status='Closed' AND closeddate >= %s THEN 1 ELSE 0 END) as closed_mtd,
                SUM(CASE WHEN status NOT IN ('Closed','Voided') THEN amount ELSE 0 END) as open_value,
                AVG(CASE WHEN status='Closed' AND closeddate IS NOT NULL AND openeddate IS NOT NULL
                         THEN closeddate::date - openeddate::date END) as avg_cycle_days
            FROM {RMA}
        """, (mtd_start,))
        summary = _rows(cur)[0]
        if summary['open_value'] is not None: summary['open_value'] = float(summary['open_value'])
        if summary['avg_cycle_days'] is not None: summary['avg_cycle_days'] = round(float(summary['avg_cycle_days']), 1)

        # By reason code
        cur.execute(f"""
            SELECT reasoncode,
                   SUM(CASE WHEN status NOT IN ('Closed','Voided') THEN 1 ELSE 0 END) as open_cnt,
                   SUM(CASE WHEN status='Closed' THEN 1 ELSE 0 END) as closed_cnt
            FROM {RMA}
            WHERE reasoncode IS NOT NULL AND reasoncode != ''
            GROUP BY reasoncode
            ORDER BY SUM(CASE WHEN status NOT IN ('Closed','Voided') THEN 1 ELSE 0 END)
                   + SUM(CASE WHEN status='Closed' THEN 1 ELSE 0 END) DESC
        """)
        by_reason = _rows(cur)

        # 6-month monthly trend
        cur.execute(f"""
            SELECT to_char(openeddate, 'YYYY-MM') as month, COUNT(*) as rma_count,
                   SUM(amount) as value
            FROM {RMA}
            WHERE openeddate >= CURRENT_DATE - INTERVAL '6 months'
            GROUP BY 1
            ORDER BY month
        """)
        trend = _rows(cur)
        for r in trend:
            if r['value'] is not None: r['value'] = float(r['value'])

        # Open RMA list top 50
        cur.execute(f"""
            SELECT
                r.returnid, r.soid, r.cvcode, r.status, r.amount, r.reasoncode, r.sorep,
                r.openeddate,
                CURRENT_DATE - r.openeddate::date as days_open
            FROM {RMA} r
            WHERE r.status NOT IN ('Closed','Voided')
            ORDER BY r.openeddate ASC
            LIMIT 50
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

# -- Compliance ----------------------------------------------------------------

def get_compliance():
    mtd_start = date.today().replace(day=1).isoformat()
    d30 = (date.today() - timedelta(days=30)).isoformat()

    with closing(get_conn()) as cn:
        cur = cn.cursor()

        # MTD summary
        cur.execute(f"""
            SELECT
                SUM(CASE WHEN verification_status='VERIFIED' THEN 1 ELSE 0 END) as verified,
                SUM(CASE WHEN verification_status='PENDING' THEN 1 ELSE 0 END) as pending,
                SUM(CASE WHEN verification_status='FAILED' THEN 1 ELSE 0 END) as failed,
                COUNT(*) as total,
                SUM(CASE WHEN verification_status='VERIFIED' THEN 1 ELSE 0 END)*100.0/NULLIF(COUNT(*),0) as verify_rate
            FROM {COMPLIANCE}
            WHERE verification_date >= %s
        """, (mtd_start,))
        summary = _rows(cur)[0]
        if summary['verify_rate'] is not None: summary['verify_rate'] = round(float(summary['verify_rate']), 1)

        # By compliance standard
        cur.execute(f"""
            SELECT compliance_standards_applied as standard,
                   COUNT(*) as cnt,
                   SUM(CASE WHEN verification_status='VERIFIED' THEN 1 ELSE 0 END) as verified
            FROM {COMPLIANCE}
            WHERE verification_date >= %s
              AND compliance_standards_applied IS NOT NULL
            GROUP BY compliance_standards_applied
            ORDER BY cnt DESC
        """, (mtd_start,))
        by_standard = _rows(cur)

        # 30-day trend
        cur.execute(f"""
            SELECT to_char(verification_date::date, 'YYYY-MM-DD') as day,
                   COUNT(*) as total,
                   SUM(CASE WHEN verification_status='VERIFIED' THEN 1 ELSE 0 END) as verified
            FROM {COMPLIANCE}
            WHERE verification_date::date >= %s
            GROUP BY 1
            ORDER BY day
        """, (d30,))
        trend = _rows(cur)

        # By item source x status
        cur.execute(f"""
            SELECT item_source as "Item_Source", verification_status as "Verification_Status", COUNT(*) as cnt
            FROM {COMPLIANCE}
            WHERE verification_date >= %s
              AND item_source IS NOT NULL
            GROUP BY item_source, verification_status
            ORDER BY item_source, verification_status
        """, (mtd_start,))
        by_source = _rows(cur)

    return {
        "summary": summary,
        "by_standard": by_standard,
        "trend": trend,
        "by_source": by_source,
    }

# -- Helpers -------------------------------------------------------------------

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
