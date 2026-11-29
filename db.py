import os

import psycopg2
from psycopg2.extras import RealDictCursor, execute_values

LAT_PER_KM = 0.009
LON_PER_KM = 0.0113
REPORT_LIMIT = 3


def get_db_url():
    try:
        import streamlit as st
        return st.secrets["DATABASE_URL"]
    except Exception:
        return os.environ["DATABASE_URL"]


def connect():
    return psycopg2.connect(get_db_url())


def query(sql, params=None):
    conn = connect()
    cur = conn.cursor(cursor_factory=RealDictCursor)
    cur.execute(sql, params)
    rows = cur.fetchall()
    conn.close()
    return rows


def execute(sql, params=None):
    conn = connect()
    cur = conn.cursor()
    cur.execute(sql, params)
    result = cur.fetchone() if cur.description else None
    conn.commit()
    conn.close()
    return result


def insert_many(sql, rows):
    conn = connect()
    cur = conn.cursor()
    execute_values(cur, sql, rows, page_size=1000)
    conn.commit()
    conn.close()


def create_tables():
    path = os.path.join(os.path.dirname(__file__), "schema.sql")
    with open(path, encoding="utf-8") as f:
        execute(f.read())


def count_rows(table):
    return query(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"]


def make_box(lat, lon, km):
    return (lat - km * LAT_PER_KM, lat + km * LAT_PER_KM,
            lon - km * LON_PER_KM, lon + km * LON_PER_KM)


def get_toilets(lat, lon, km=1.0):
    sql = """
        SELECT t.*, COUNT(r.id) AS reports
        FROM toilets t
        LEFT JOIN reports r ON r.toilet_id = t.id
        WHERE t.lat BETWEEN %s AND %s
          AND t.lon BETWEEN %s AND %s
        GROUP BY t.id
    """
    rows = query(sql, make_box(lat, lon, km))
    for t in rows:
        t["flagged"] = t["reports"] >= REPORT_LIMIT
    return rows


def get_crosswalks(lat, lon, km=2.0):
    sql = """
        SELECT lat, lon, signal FROM crosswalks
        WHERE lat BETWEEN %s AND %s
          AND lon BETWEEN %s AND %s
    """
    return query(sql, make_box(lat, lon, km))


def add_toilet(name, lat, lon, open_hours="", has_disabled=False):
    sql = """
        INSERT INTO toilets (source, category, name, open_hours,
            disabled_male, disabled_female, lat, lon)
        VALUES ('user', '사용자 등록', %s, %s, %s, %s, %s, %s)
        RETURNING id
    """
    d = 1 if has_disabled else 0
    row = execute(sql, (name, open_hours, d, d, lat, lon))
    return row[0]


def add_report(toilet_id, reason):
    sql = "INSERT INTO reports (toilet_id, reason) VALUES (%s, %s)"
    execute(sql, (toilet_id, reason))


def add_osm_toilets(rows):
    sql = """
        INSERT INTO toilets (source, osm_id, category, name,
            open_hours, disabled_male, disabled_female, lat, lon)
        VALUES %s
        ON CONFLICT (osm_id) DO NOTHING
    """
    insert_many(sql, rows)
