from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
from pathlib import Path

import pandas as pd

import db

KOREA_LAT = (33.0, 39.5)
KOREA_LON = (124.0, 132.0)
GEOCODE_CACHE = Path(".geocode_cache.json")


def read_table(path: str) -> pd.DataFrame:
    p = Path(path)
    if p.suffix.lower() in (".xlsx", ".xls"):
        return pd.read_excel(p, dtype=str)
    last_err = None
    for enc in ("utf-8-sig", "cp949", "euc-kr"):
        try:
            return pd.read_csv(p, dtype=str, encoding=enc, low_memory=False)
        except UnicodeDecodeError as e:
            last_err = e
    raise last_err


def _find_col(df: pd.DataFrame, *keywords: str, exclude: tuple[str, ...] = ()) -> str | None:
    for kw in keywords:
        for c in df.columns:
            name = str(c).replace(" ", "")
            if kw.lower() in name.lower() and not any(x in name for x in exclude):
                return c
    return None


def _yes(v) -> bool | None:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    s = str(v).strip().upper()
    if s in ("Y", "YES", "있음", "유", "O", "1", "TRUE"):
        return True
    if s in ("N", "NO", "없음", "무", "X", "0", "FALSE"):
        return False
    try:
        return float(s) > 0
    except ValueError:
        return None


def _clean(v) -> str | None:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    s = str(v).strip()
    return s or None


def geocode_kakao(address: str, cache: dict) -> tuple[float, float] | None:
    if address in cache:
        return tuple(cache[address]) if cache[address] else None
    import requests

    key = os.environ["KAKAO_REST_KEY"]
    r = requests.get(
        "https://dapi.kakao.com/v2/local/search/address.json",
        headers={"Authorization": f"KakaoAK {key}"},
        params={"query": address},
        timeout=10,
    )
    r.raise_for_status()
    docs = r.json().get("documents", [])
    res = (float(docs[0]["y"]), float(docs[0]["x"])) if docs else None
    cache[address] = res
    time.sleep(0.05)
    return res


def normalize_public(df: pd.DataFrame, geocode: bool = False) -> list[dict]:
    c_name = _find_col(df, "화장실명", "시설명", "명칭")
    c_road = _find_col(df, "도로명주소", "도로명")
    c_jibun = _find_col(df, "지번주소", "지번")
    c_lat = _find_col(df, "WGS84위도", "위도", "latitude", "lat")
    c_lon = _find_col(df, "WGS84경도", "경도", "longitude", "lon")
    c_hours_detail = _find_col(df, "개방시간상세")
    c_hours = _find_col(df, "개방시간", exclude=("상세",))
    c_unisex = _find_col(df, "남녀공용")
    c_disabled = _find_col(df, "장애인용대변기", "장애인")
    c_diaper = _find_col(df, "기저귀교환대유무", "기저귀")

    print("감지된 열:", json.dumps(
        {"이름": c_name, "도로명": c_road, "지번": c_jibun, "위도": c_lat, "경도": c_lon, "개방시간": c_hours},
        ensure_ascii=False,
    ))
    if not c_name:
        raise SystemExit("화장실 이름 열을 찾지 못했습니다. 파일의 열 이름을 확인해 주세요.")
    if not (c_lat and c_lon) and not geocode:
        raise SystemExit(
            "위도/경도 열이 없습니다. --geocode 옵션과 KAKAO_REST_KEY 환경변수로 주소→좌표 변환을 사용하세요."
        )

    cache = json.loads(GEOCODE_CACHE.read_text()) if GEOCODE_CACHE.exists() else {}
    out, skipped = [], 0
    for _, row in df.iterrows():
        name = _clean(row.get(c_name))
        address = _clean(row.get(c_road)) if c_road else None
        address = address or (_clean(row.get(c_jibun)) if c_jibun else None)
        lat = lon = None
        if c_lat and c_lon:
            try:
                lat, lon = float(row[c_lat]), float(row[c_lon])
            except (TypeError, ValueError):
                lat = lon = None
        if (lat is None or pd.isna(lat)) and geocode and address:
            ll = geocode_kakao(address, cache)
            if ll:
                lat, lon = ll
        if not name or lat is None or lon is None or pd.isna(lat) or pd.isna(lon):
            skipped += 1
            continue
        if not (KOREA_LAT[0] <= lat <= KOREA_LAT[1] and KOREA_LON[0] <= lon <= KOREA_LON[1]):
            skipped += 1
            continue
        sid = hashlib.md5(f"{name}|{address}|{round(lat, 5)}|{round(lon, 5)}".encode()).hexdigest()
        out.append(
            {
                "source_id": sid,
                "name": name,
                "address": address,
                "lat": lat,
                "lon": lon,
                "open_hours": (_clean(row.get(c_hours_detail)) if c_hours_detail else None)
                or (_clean(row.get(c_hours)) if c_hours else None),
                "is_unisex": _yes(row.get(c_unisex)) if c_unisex else None,
                "has_disabled": _yes(row.get(c_disabled)) if c_disabled else None,
                "has_diaper": _yes(row.get(c_diaper)) if c_diaper else None,
            }
        )
    if geocode:
        GEOCODE_CACHE.write_text(json.dumps(cache, ensure_ascii=False))
    dedup = {r["source_id"]: r for r in out}
    print(f"정상 {len(dedup)}건, 좌표 없음/범위 밖으로 제외 {skipped}건")
    return list(dedup.values())


def _num(v) -> float | None:
    try:
        f = float(str(v).replace(",", "").strip())
        return None if pd.isna(f) else f
    except (TypeError, ValueError):
        return None


def normalize_crosswalks(df: pd.DataFrame) -> list[dict]:
    c_id = _find_col(df, "횡단보도관리번호", "관리번호")
    c_lat = _find_col(df, "위도", "latitude")
    c_lon = _find_col(df, "경도", "longitude")
    c_signal = _find_col(df, "보행자신호등유무", "신호등")
    c_len = _find_col(df, "횡단보도연장", "연장", "길이")
    c_lanes = _find_col(df, "차로수")
    print("감지된 열:", json.dumps(
        {"관리번호": c_id, "위도": c_lat, "경도": c_lon, "신호등": c_signal, "연장": c_len, "차로수": c_lanes},
        ensure_ascii=False,
    ))
    if not (c_lat and c_lon):
        raise SystemExit("위도/경도 열이 없습니다. 전국횡단보도표준데이터 파일인지 확인해 주세요.")
    lens = pd.to_numeric(df[c_len], errors="coerce") if c_len else pd.Series(dtype=float)
    in_cm = bool(lens.dropna().median() > 200) if not lens.dropna().empty else False

    out, skipped = {}, 0
    for _, row in df.iterrows():
        lat, lon = _num(row.get(c_lat)), _num(row.get(c_lon))
        if lat is None or lon is None or not (KOREA_LAT[0] <= lat <= KOREA_LAT[1] and KOREA_LON[0] <= lon <= KOREA_LON[1]):
            skipped += 1
            continue
        length = _num(row.get(c_len)) if c_len else None
        if length is not None:
            length = length / 100 if in_cm else length
            length = length if 2 <= length <= 80 else None
        lanes = _num(row.get(c_lanes)) if c_lanes else None
        if length is None and lanes:
            length = lanes * 3.2
        sid = _clean(row.get(c_id)) if c_id else None
        sid = sid or hashlib.md5(f"{round(lat, 6)}|{round(lon, 6)}".encode()).hexdigest()
        out[sid] = {
            "source_id": sid,
            "lat": lat,
            "lon": lon,
            "has_signal": _yes(row.get(c_signal)) if c_signal else None,
            "length_m": length,
            "lanes": int(lanes) if lanes and lanes < 30 else None,
        }
    print(f"정상 {len(out)}건, 좌표 없음/범위 밖으로 제외 {skipped}건")
    return list(out.values())


def load_osm(lat: float, lon: float, dist: int) -> list[dict]:
    import osmnx as ox

    gdf = ox.features_from_point((lat, lon), tags={"amenity": "toilets"}, dist=dist)
    out = []
    for idx, row in gdf.iterrows():
        geom = row.geometry
        pt = geom if geom.geom_type == "Point" else geom.centroid
        name = _clean(row.get("name")) or "공중화장실(OSM)"
        out.append(
            {
                "source_id": f"{idx[0]}/{idx[1]}" if isinstance(idx, tuple) else str(idx),
                "name": name,
                "address": _clean(row.get("addr:full")) or _clean(row.get("addr:street")),
                "lat": pt.y,
                "lon": pt.x,
                "open_hours": _clean(row.get("opening_hours")),
                "is_unisex": _yes(row.get("unisex")),
                "has_disabled": _yes(row.get("wheelchair")),
                "has_diaper": _yes(row.get("changing_table")),
            }
        )
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="공공화장실 데이터 적재")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="Neon 에 테이블/뷰 생성")
    p_csv = sub.add_parser("csv", help="공공데이터포털 CSV/XLSX 적재")
    p_csv.add_argument("path")
    p_csv.add_argument("--geocode", action="store_true", help="좌표 없는 행을 카카오 주소검색으로 변환")
    p_cw = sub.add_parser("crosswalk", help="전국횡단보도표준데이터 CSV/XLSX 적재")
    p_cw.add_argument("path")
    p_osm = sub.add_parser("osm", help="OSM amenity=toilets 적재")
    p_osm.add_argument("--lat", type=float, required=True)
    p_osm.add_argument("--lon", type=float, required=True)
    p_osm.add_argument("--dist", type=int, default=5000)
    args = ap.parse_args()

    if args.cmd == "init":
        db.init_schema()
        print("스키마 생성 완료")
    elif args.cmd == "csv":
        db.init_schema()
        rows = normalize_public(read_table(args.path), geocode=args.geocode)
        print("적재:", db.upsert_toilets(rows, "public"), "건")
    elif args.cmd == "crosswalk":
        db.init_schema()
        rows = normalize_crosswalks(read_table(args.path))
        print("적재:", db.upsert_crosswalks(rows), "건")
    elif args.cmd == "osm":
        db.init_schema()
        rows = load_osm(args.lat, args.lon, args.dist)
        print("적재:", db.upsert_toilets(rows, "osm"), "건")


if __name__ == "__main__":
    main()
