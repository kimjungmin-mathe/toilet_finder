CREATE TABLE IF NOT EXISTS toilets (
    id SERIAL PRIMARY KEY,
    source TEXT NOT NULL,
    osm_id TEXT UNIQUE,
    category TEXT,
    name TEXT NOT NULL,
    address TEXT,
    open_hours TEXT,
    phone TEXT,
    disabled_male INTEGER DEFAULT 0,
    disabled_female INTEGER DEFAULT 0,
    lat DOUBLE PRECISION,
    lon DOUBLE PRECISION,
    created_at TIMESTAMP DEFAULT now()
);

CREATE TABLE IF NOT EXISTS reports (
    id SERIAL PRIMARY KEY,
    toilet_id INTEGER REFERENCES toilets(id) ON DELETE CASCADE,
    reason TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT now()
);

CREATE TABLE IF NOT EXISTS crosswalks (
    id SERIAL PRIMARY KEY,
    sigungu TEXT,
    mgmt_no TEXT,
    lat DOUBLE PRECISION,
    lon DOUBLE PRECISION,
    signal BOOLEAN,
    length_m REAL
);

CREATE INDEX IF NOT EXISTS toilets_latlon ON toilets (lat, lon);
CREATE INDEX IF NOT EXISTS crosswalks_latlon ON crosswalks (lat, lon);
