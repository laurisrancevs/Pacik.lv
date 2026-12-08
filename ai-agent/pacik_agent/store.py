"""SQLite store for listings, properties, price history, scores and agent actions.

Why SQLite: one agent, a few thousand listings, zero running cost, trivially
backed up as one file (to Cloud Storage, see storage_sync.py). Every table has a
`tenant_id` so the move to PostgreSQL/Firestore for multi-company SaaS is a
storage swap, not a redesign.
"""
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date

SCHEMA = """
CREATE TABLE IF NOT EXISTS properties (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    property_type TEXT NOT NULL,
    address TEXT NOT NULL DEFAULT '',
    address_norm TEXT NOT NULL DEFAULT '',
    address_key TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL DEFAULT '',
    area REAL, rooms INTEGER, floor INTEGER, land_area REAL, land_type TEXT, condition TEXT,
    valuation_json TEXT, valuation_status TEXT, valuation_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_properties_key ON properties(tenant_id, property_type, address_key);

CREATE TABLE IF NOT EXISTS listings (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    property_id INTEGER NOT NULL REFERENCES properties(id),
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    url TEXT, title TEXT, description TEXT,
    price REAL,
    photo_url TEXT,
    seller_type_declared TEXT,
    seller_type TEXT, seller_confidence REAL, seller_evidence TEXT,
    contact_name TEXT, contact_phone TEXT, contact_email TEXT,
    contact_allowed INTEGER NOT NULL DEFAULT 0,
    declared_intent TEXT,
    published_at TEXT,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    relisted_from INTEGER REFERENCES listings(id),
    is_demo INTEGER NOT NULL DEFAULT 0,
    contact_outcome TEXT, contact_outcome_at TEXT, notes TEXT,
    score INTEGER, score_json TEXT, scored_at TEXT,
    UNIQUE (tenant_id, source, source_id)
);
CREATE INDEX IF NOT EXISTS ix_listings_property ON listings(property_id);
CREATE INDEX IF NOT EXISTS ix_listings_phone ON listings(tenant_id, contact_phone);

CREATE TABLE IF NOT EXISTS price_history (
    id INTEGER PRIMARY KEY,
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    observed_at TEXT NOT NULL,
    price REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_price_history_listing ON price_history(listing_id);

CREATE TABLE IF NOT EXISTS import_runs (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    source TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    stats_json TEXT,
    error TEXT
);

CREATE TABLE IF NOT EXISTS crm_actions (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    listing_id INTEGER NOT NULL,
    status TEXT NOT NULL,              -- draft | simulated | sent | rejected
    payload_json TEXT NOT NULL,
    result_json TEXT,
    created_at TEXT NOT NULL, created_by TEXT,
    decided_at TEXT, decided_by TEXT
);
CREATE TABLE IF NOT EXISTS crm_links (
    listing_id INTEGER PRIMARY KEY,
    lead_id TEXT, person_id INTEGER,
    simulated INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

-- Full ss.com listing page as last read by the owner's PC (text, parameters, photo links).
-- Photos themselves are never stored: they are analysed in memory and dropped.
CREATE TABLE IF NOT EXISTS listing_pages (
    listing_id INTEGER PRIMARY KEY,
    first_fetched_at TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    checks INTEGER NOT NULL DEFAULT 1,
    page_status TEXT NOT NULL,              -- ok | removed (confirmed by the source page)
    description TEXT, options_json TEXT, page_price REAL, page_date TEXT, views INTEGER,
    photo_urls_json TEXT, photo_count INTEGER NOT NULL DEFAULT 0,
    desc_hash TEXT, photos_hash TEXT,
    text_json TEXT,                          -- rule-based text analysis
    do_not_contact INTEGER NOT NULL DEFAULT 0, do_not_contact_reason TEXT
);

-- Confirmed changes seen on the source page (not assumptions about a sale).
CREATE TABLE IF NOT EXISTS listing_events (
    id INTEGER PRIMARY KEY,
    listing_id INTEGER NOT NULL,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,                      -- description_changed | photos_changed | removed_confirmed
    details_json TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_listing ON listing_events(listing_id);

-- Parsed facts from other sites the owner's PC reads (extsources.py): tirgusdati.lv advert
-- history (asking prices), kadastrakarte.lv building card. Never the raw page.
CREATE TABLE IF NOT EXISTS external_pages (
    tenant_id TEXT NOT NULL,
    listing_id INTEGER NOT NULL,
    source TEXT NOT NULL,                    -- tirgusdati | kadastrakarte
    url TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    status TEXT NOT NULL,                    -- ok | no_history | no_match
    data_json TEXT,
    PRIMARY KEY (tenant_id, listing_id, source)
);

-- Gemini results, cached by a hash of exactly what was sent (photos + text + facts + prompt).
CREATE TABLE IF NOT EXISTS ai_analyses (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    listing_id INTEGER NOT NULL,
    kind TEXT NOT NULL,                      -- listing (photos+text) | strategy
    input_hash TEXT NOT NULL,
    model TEXT NOT NULL,
    status TEXT NOT NULL,                    -- ok | error
    result_json TEXT,
    tokens_in INTEGER, tokens_out INTEGER, cost_usd REAL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_ai_listing ON ai_analyses(listing_id, kind);
CREATE INDEX IF NOT EXISTS ix_ai_created ON ai_analyses(tenant_id, created_at);

-- Every call outcome with a snapshot of the features at that moment (for learning).
CREATE TABLE IF NOT EXISTS outcome_log (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    listing_id INTEGER NOT NULL,
    outcome TEXT NOT NULL,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    features_json TEXT
);
CREATE INDEX IF NOT EXISTS ix_outcome_listing ON outcome_log(listing_id);

CREATE TABLE IF NOT EXISTS alerts_sent (
    tenant_id TEXT NOT NULL,
    key TEXT NOT NULL,
    kind TEXT NOT NULL,
    listing_id INTEGER,
    at TEXT NOT NULL,
    delivered INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (tenant_id, key)
);

CREATE TABLE IF NOT EXISTS settings (
    tenant_id TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (tenant_id, key)
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    listing_id INTEGER,
    details_json TEXT
);
"""


class Store:
    def __init__(self, path: str = ":memory:"):
        self.path = path
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        if path != ":memory:":
            self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(SCHEMA)
        self._migrate()

    MIGRATIONS = [  # (table, column, type) added after the first deployment
        ("listings", "detected_at", "TEXT"),          # UTC time the agent first saw the advert
        ("listings", "published_ts", "TEXT"),         # source's own publish/bump time, if given
        ("listings", "segment", "INTEGER"),           # owner's priority tier 1-5 (segments.py)
        ("listings", "segment_label", "TEXT"),
        ("alerts_sent", "message_id", "INTEGER"),     # Telegram message, to reply to it in stage 2
        ("listings", "seller_class", "TEXT"),         # OWNER_CONFIRMED … UNKNOWN (sellers.py)
        ("listings", "seller_reasons", "TEXT"),       # JSON list: why, for auditing mistakes
        ("listings", "seller_class_manual", "INTEGER NOT NULL DEFAULT 0"),
        ("listing_pages", "seller_signals_json", "TEXT"),
        ("properties", "cadastre_json", "TEXT"),      # VZD cadastre profile (cadastre.py), once per property
        ("properties", "cadastre_at", "TEXT"),  # company row/logo/www seen in ss.com contacts
    ]

    def _migrate(self):
        with self._lock:
            for table, column, kind in self.MIGRATIONS:
                have = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
                if column not in have:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
            self.conn.execute("CREATE INDEX IF NOT EXISTS ix_listings_detected ON listings(tenant_id, detected_at)")
            self.conn.commit()

    @contextmanager
    def tx(self):
        with self._lock:
            try:
                yield self.conn
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

    def query(self, sql: str, params=()) -> list[dict]:
        with self._lock:
            return [dict(row) for row in self.conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params=()) -> dict | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def checkpoint(self):
        """Fold the WAL into the main file so a single-file copy is complete."""
        with self._lock:
            if self.path != ":memory:":
                self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def close(self):
        with self._lock:
            self.conn.close()

    # ---------------------------------------------------------------- audit
    def audit(self, tenant_id: str, actor: str, action: str, listing_id=None, details=None):
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO audit_log (tenant_id, at, actor, action, listing_id, details_json) "
                "VALUES (?, datetime('now'), ?, ?, ?, ?)",
                (tenant_id, actor, action, listing_id, json.dumps(details or {}, ensure_ascii=False)),
            )


def iso(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value.isoformat()
    return str(value)
