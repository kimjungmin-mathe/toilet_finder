from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path
from typing import Iterable

import psycopg
from psycopg.rows import dict_row

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

REPORT_THRESHOLD = int(os.getenv("REPORT_THRESHOLD", "3"))
MAX_REPORTS_PER_HOUR = int(os.getenv("MAX_REPORTS_PER_HOUR", "10"))

REPORT_REASONS = [
    "화장실이 존재하지 않음",
    "폐쇄되었거나 이용할 수 없음",
    "위치가 잘못 표시됨",
    "개방시간 정보가 다름",
    "기타",
]


def get_dsn() -> str:
    dsn = os.getenv("DATABASE_URL")
    if dsn:
        return dsn
    try:
        import streamlit as st

        return st.secrets["DATABASE_URL"]
    except Exception as exc:
        raise RuntimeError(
            "DATABASE_URL 을 찾을 수 없습니다. 환경변수나 .streamlit/secrets.toml 에 "
            "Neon 연결 문자열을 넣어 주세요."
        ) from exc


def connect() -> psycopg.Connection:
    return psycopg.connect(get_dsn(), row_factory=dict_row, connect_timeout=15)


def init_schema() -> None:
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with connect() as conn:
        conn.execute(sql)


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def bbox_around(lat: float, lon: float, radius_m: float) -> tuple[float, float, float, float]:
    dlat = radius_m / 111_320.0
    dlon = radius_m / (111_320.0 * math.cos(math.radians(lat)))
    return lat - dlat, lat + dlat, lon - dlon, lon + dlon


def hash_reporter(raw_id: str) -> str:
    salt = os.getenv("REPORTER_SALT", "toilet-finder")
    return hashlib.sha256(f"{salt}:{raw_id}".encode()).hexdigest()


def _decorate(rows: list[dict]) -> list[dict]:
    for r in rows:
        r["flagged"] = r["report_count"] >= REPORT_THRESHOLD
    return rows


def fetch_toilets_in_bbox(min_lat: float, max_lat: float, min_lon: float, max_lon: float) -> list[dict]:
    sql = """
        SELECT id, source, name, address, lat, lon, open_hours,
               is_unisex, has_disabled, has_diaper, note, created_by, report_count
        FROM toilets_with_reports
        WHERE lat BETWEEN %s AND %s AND lon BETWEEN %s AND %s
    """
    with connect() as conn:
        rows = conn.execute(sql, (min_lat, max_lat, min_lon, max_lon)).fetchall()
    return _decorate(rows)


def fetch_toilets_near(lat: float, lon: float, radius_m: float) -> list[dict]:
    rows = fetch_toilets_in_bbox(*bbox_around(lat, lon, radius_m))
    for r in rows:
        r["dist_m"] = haversine_m(lat, lon, r["lat"], r["lon"])
    rows = [r for r in rows if r["dist_m"] <= radius_m]
    rows.sort(key=lambda r: r["dist_m"])
    return rows


def add_user_toilet(
    *,
    name: str,
    lat: float,
    lon: float,
    address: str | None = None,
    open_hours: str | None = None,
    is_unisex: bool | None = None,
    has_disabled: bool | None = None,
    has_diaper: bool | None = None,
    note: str | None = None,
    created_by: str | None = None,
) -> int:
    name = name.strip()
    if not (1 <= len(name) <= 100):
        raise ValueError("화장실 이름은 1~100자로 입력해 주세요.")
    if not (33.0 <= lat <= 39.5 and 124.0 <= lon <= 132.0):
        raise ValueError("대한민국 범위 밖의 좌표입니다.")
    sql = """
        INSERT INTO toilets (source, name, address, lat, lon, open_hours,
                             is_unisex, has_disabled, has_diaper, note, created_by)
        VALUES ('user', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
    """
    with connect() as conn:
        row = conn.execute(
            sql,
            (
                name,
                (address or "").strip() or None,
                lat,
                lon,
                (open_hours or "").strip() or None,
                is_unisex,
                has_disabled,
                has_diaper,
                (note or "").strip()[:500] or None,
                (created_by or "").strip()[:30] or None,
            ),
        ).fetchone()
    return row["id"]


def add_report(toilet_id: int, reason: str, reporter_raw_id: str, detail: str | None = None) -> tuple[bool, str]:
    if reason not in REPORT_REASONS:
        return False, "알 수 없는 신고 사유입니다."
    reporter = hash_reporter(reporter_raw_id)
    with connect() as conn:
        recent = conn.execute(
            "SELECT COUNT(*) AS n FROM toilet_reports "
            "WHERE reporter_hash = %s AND created_at > now() - interval '1 hour'",
            (reporter,),
        ).fetchone()["n"]
        if recent >= MAX_REPORTS_PER_HOUR:
            return False, "짧은 시간에 신고가 너무 많습니다. 잠시 후 다시 시도해 주세요."
        cur = conn.execute(
            """
            INSERT INTO toilet_reports (toilet_id, reason, detail, reporter_hash)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (toilet_id, reporter_hash) DO NOTHING
            """,
            (toilet_id, reason, (detail or "").strip()[:500] or None, reporter),
        )
        if cur.rowcount == 0:
            return False, "이미 이 화장실을 신고하셨습니다."
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM toilet_reports WHERE toilet_id = %s", (toilet_id,)
        ).fetchone()["n"]
    msg = f"신고가 접수되었습니다. (누적 {count}건)"
    if count >= REPORT_THRESHOLD:
        msg += " — 이제 '신고가 많은 공공화장실'로 표시됩니다."
    return True, msg


def fetch_crosswalks_near(lat: float, lon: float, radius_m: float) -> list[dict]:
    min_lat, max_lat, min_lon, max_lon = bbox_around(lat, lon, radius_m)
    with connect() as conn:
        rows = conn.execute(
            "SELECT lat, lon, has_signal, length_m FROM crosswalks "
            "WHERE lat BETWEEN %s AND %s AND lon BETWEEN %s AND %s",
            (min_lat, max_lat, min_lon, max_lon),
        ).fetchall()
    return [
        {"lat": r["lat"], "lon": r["lon"], "signal": bool(r["has_signal"]), "length_m": r["length_m"]}
        for r in rows
    ]


def upsert_crosswalks(rows: Iterable[dict]) -> int:
    sql = """
        INSERT INTO crosswalks (source_id, lat, lon, has_signal, length_m, lanes)
        VALUES (%(source_id)s, %(lat)s, %(lon)s, %(has_signal)s, %(length_m)s, %(lanes)s)
        ON CONFLICT (source_id) DO UPDATE SET
            lat = EXCLUDED.lat, lon = EXCLUDED.lon, has_signal = EXCLUDED.has_signal,
            length_m = EXCLUDED.length_m, lanes = EXCLUDED.lanes, updated_at = now()
    """
    payload = list(rows)
    if not payload:
        return 0
    with connect() as conn:
        with conn.cursor() as cur:
            cur.executemany(sql, payload)
    return len(payload)


def upsert_toilets(rows: Iterable[dict], source: str) -> int:
    sql = """
        INSERT INTO toilets (source, source_id, name, address, lat, lon, open_hours,
                             is_unisex, has_disabled, has_diaper)
        VALUES (%(source)s, %(source_id)s, %(name)s, %(address)s, %(lat)s, %(lon)s,
                %(open_hours)s, %(is_unisex)s, %(has_disabled)s, %(has_diaper)s)
        ON CONFLICT (source, source_id) DO UPDATE SET
            name = EXCLUDED.name,
            address = EXCLUDED.address,
            lat = EXCLUDED.lat,
            lon = EXCLUDED.lon,
            open_hours = EXCLUDED.open_hours,
            is_unisex = EXCLUDED.is_unisex,
            has_disabled = EXCLUDED.has_disabled,
            has_diaper = EXCLUDED.has_diaper,
            updated_at = now()
    """
    payload = []
    for r in rows:
        d = {
            "source": source,
            "source_id": r["source_id"],
            "name": str(r["name"])[:100],
            "address": r.get("address"),
            "lat": float(r["lat"]),
            "lon": float(r["lon"]),
            "open_hours": r.get("open_hours"),
            "is_unisex": r.get("is_unisex"),
            "has_disabled": r.get("has_disabled"),
            "has_diaper": r.get("has_diaper"),
        }
        payload.append(d)
    if not payload:
        return 0
    with connect() as conn:
        with conn.cursor() as cur:
            cur.executemany(sql, payload)
    return len(payload)
