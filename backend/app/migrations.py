"""Eenvoudige, automatische databasemigratie.

1. Nieuwe tabellen: create_all.
2. Nieuwe kolommen: ALTER TABLE ... ADD COLUMN met een veilige standaardwaarde.
3. Datamigraties per schemaversie (lijst MIGRATIONS), bijgehouden in app_settings.
Voor elke upgrade maakt install.sh een back-up van de database.
"""
import json
import logging

from sqlalchemy import Boolean, Float, Integer, inspect, text

from .db import Base, engine

log = logging.getLogger("migrations")


def _default_sql(col) -> str:
    d = col.default.arg if col.default is not None and not callable(col.default.arg) else None
    if d is None:
        if col.nullable:
            return ""
        if isinstance(col.type, Boolean):
            d = False
        elif isinstance(col.type, (Integer, Float)):
            d = 0
        else:
            d = ""
    if isinstance(d, bool):
        return f" DEFAULT {1 if d else 0}"
    if isinstance(d, (int, float)):
        return f" DEFAULT {d}"
    return " DEFAULT '" + str(d).replace("'", "''") + "'"


def _add_missing_columns(conn) -> None:
    insp = inspect(conn)
    for table in Base.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue
        existing = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name in existing:
                continue
            coltype = col.type.compile(dialect=conn.dialect)
            sql = f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {coltype}{_default_sql(col)}'
            log.info("Migratie: %s", sql)
            conn.execute(text(sql))


def _m1_prices(conn):
    """v1 -> v2: oude 'price' (incl. BTW) omzetten naar price_excl."""
    conn.execute(text("UPDATE spools SET price_excl = ROUND(price / 1.21, 4), vat_rate = 21 "
                      "WHERE price IS NOT NULL AND price_excl IS NULL"))
    conn.execute(text("UPDATE filaments SET price_excl = ROUND(price / 1.21, 4) "
                      "WHERE price IS NOT NULL AND price_excl IS NULL"))
    conn.execute(text("UPDATE locations SET slot = 'EXT' WHERE kind = 'printer' AND slot IS NULL"))


def _m2_spoolman_fields(conn):
    """v2.1: standaard extra velden voor SpoolmanScale (tag, last_dried)."""
    for key, name in (("tag", "Tag"), ("last_dried", "Laatst gedroogd")):
        conn.execute(text("INSERT OR IGNORE INTO extra_fields(entity_type, key, name, field_type, default_value, \"order\") "
                          "VALUES ('spool', :k, :n, 'text', '\"\"', 0)"), {"k": key, "n": name})


def _m3_category_icons(conn):
    """v2.8: categorie-iconen van emoji naar outline-iconen."""
    for emoji, name in (("🧵", "spool"), ("🟫", "plate"), ("🔥", "nozzle"), ("⚙️", "gear"), ("⚙", "gear")):
        conn.execute(text("UPDATE categories SET icon = :n WHERE icon = :e"), {"n": name, "e": emoji})


MIGRATIONS = [_m1_prices, _m2_spoolman_fields, _m3_category_icons]   # nooit volgorde wijzigen, alleen achteraan toevoegen


def run() -> None:
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        _add_missing_columns(conn)
        row = conn.execute(text("SELECT value FROM app_settings WHERE key = 'schema_version'")).fetchone()
        current = json.loads(row[0]) if row else 0
        for i, m in enumerate(MIGRATIONS, start=1):
            if i > current:
                log.info("Datamigratie %s: %s", i, m.__doc__.strip().splitlines()[0] if m.__doc__ else m.__name__)
                m(conn)
        if current != len(MIGRATIONS):
            conn.execute(text("INSERT OR REPLACE INTO app_settings(key, value) VALUES ('schema_version', :v)"),
                         {"v": json.dumps(len(MIGRATIONS))})
