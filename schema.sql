CREATE TABLE IF NOT EXISTS toilets (
    id            BIGSERIAL PRIMARY KEY,
    source        TEXT NOT NULL CHECK (source IN ('public', 'osm', 'user')),
    source_id     TEXT,
    name          TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 100),
    address       TEXT,
    lat           DOUBLE PRECISION NOT NULL CHECK (lat BETWEEN 33.0 AND 39.5),
    lon           DOUBLE PRECISION NOT NULL CHECK (lon BETWEEN 124.0 AND 132.0),
    open_hours    TEXT,
    is_unisex     BOOLEAN,
    has_disabled  BOOLEAN,
    has_diaper    BOOLEAN,
    note          TEXT,
    created_by    TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    is_active     BOOLEAN NOT NULL DEFAULT TRUE,
    UNIQUE (source, source_id)
);

CREATE INDEX IF NOT EXISTS idx_toilets_lat_lon ON toilets (lat, lon) WHERE is_active;

CREATE TABLE IF NOT EXISTS toilet_reports (
    id             BIGSERIAL PRIMARY KEY,
    toilet_id      BIGINT NOT NULL REFERENCES toilets(id) ON DELETE CASCADE,
    reason         TEXT NOT NULL,
    detail         TEXT CHECK (detail IS NULL OR char_length(detail) <= 500),
    reporter_hash  TEXT NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (toilet_id, reporter_hash)
);
CREATE INDEX IF NOT EXISTS idx_reports_toilet ON toilet_reports (toilet_id);
CREATE INDEX IF NOT EXISTS idx_reports_reporter_time ON toilet_reports (reporter_hash, created_at);

CREATE TABLE IF NOT EXISTS crosswalks (
    id          BIGSERIAL PRIMARY KEY,
    source_id   TEXT UNIQUE NOT NULL,
    lat         DOUBLE PRECISION NOT NULL CHECK (lat BETWEEN 33.0 AND 39.5),
    lon         DOUBLE PRECISION NOT NULL CHECK (lon BETWEEN 124.0 AND 132.0),
    has_signal  BOOLEAN,
    length_m    REAL,
    lanes       SMALLINT,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_crosswalks_lat_lon ON crosswalks (lat, lon);

CREATE OR REPLACE VIEW toilets_with_reports AS
SELECT t.*,
       COALESCE(r.report_count, 0) AS report_count
FROM toilets t
LEFT JOIN (
    SELECT toilet_id, COUNT(*) AS report_count
    FROM toilet_reports
    GROUP BY toilet_id
) r ON r.toilet_id = t.id
WHERE t.is_active;
