import os

import pandas as pd

import db

DATA_DIR = os.path.join(os.path.dirname(__file__), "data")
TOILET_CSV = os.path.join(DATA_DIR, "gyeonggi_toilets.csv")
CROSSWALK_CSV = os.path.join(DATA_DIR, "crosswalks.csv")


def read_csv(path):
    try:
        return pd.read_csv(path, encoding="cp949", dtype=str)
    except UnicodeDecodeError:
        return pd.read_csv(path, encoding="utf-8-sig", dtype=str)


def number(series):
    return pd.to_numeric(series, errors="coerce")


def value(x):
    if pd.isna(x):
        return None
    return x


def float_value(x):
    if pd.isna(x):
        return None
    return float(x)


def korea_coords(df):
    lat = number(df["위도"])
    lon = number(df["경도"])
    ok = lat.between(33, 39) & lon.between(124, 132)
    return lat.where(ok), lon.where(ok)


def load_toilets():
    df = read_csv(TOILET_CSV).drop_duplicates()
    lat, lon = korea_coords(df)
    male = number(df["남성용-장애인용대변기수"]).fillna(0)
    male = male + number(df["남성용-장애인용소변기수"]).fillna(0)
    female = number(df["여성용-장애인용대변기수"]).fillna(0)
    address = df["소재지도로명주소"].fillna(df["소재지지번주소"])
    hours = df["개방시간"].replace(":~:", None)
    phone = df["전화번호"]

    rows = []
    for i in range(len(df)):
        rows.append((
            "public", df["구분"].iloc[i], df["화장실명"].iloc[i],
            value(address.iloc[i]), value(hours.iloc[i]),
            value(phone.iloc[i]),
            int(male.iloc[i]), int(female.iloc[i]),
            float_value(lat.iloc[i]), float_value(lon.iloc[i]),
        ))
    sql = """
        INSERT INTO toilets (source, category, name, address,
            open_hours, phone, disabled_male, disabled_female,
            lat, lon)
        VALUES %s
    """
    db.insert_many(sql, rows)
    return len(rows)


def load_crosswalks():
    df = read_csv(CROSSWALK_CSV)
    lat, lon = korea_coords(df)
    signal = df["보행자신호등유무"] == "Y"
    length = number(df["횡단보도연장"])

    rows = []
    for i in range(len(df)):
        rows.append((
            df["시군구명"].iloc[i], df["횡단보도관리번호"].iloc[i],
            float_value(lat.iloc[i]), float_value(lon.iloc[i]),
            bool(signal.iloc[i]), float_value(length.iloc[i]),
        ))
    sql = """
        INSERT INTO crosswalks
            (sigungu, mgmt_no, lat, lon, signal, length_m)
        VALUES %s
    """
    db.insert_many(sql, rows)
    return len(rows)


def load_if_empty():
    db.create_tables()
    result = {}
    sql = "SELECT COUNT(*) AS n FROM toilets WHERE source = %s"
    if db.query(sql, ("public",))[0]["n"] == 0:
        result["toilets"] = load_toilets()
    if db.count_rows("crosswalks") == 0:
        result["crosswalks"] = load_crosswalks()
    return result


if __name__ == "__main__":
    print(load_if_empty())
