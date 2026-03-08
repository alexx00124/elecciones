"""
Gestión de la conexión SQLite y migraciones del schema.

Usa WAL mode para soportar lecturas concurrentes con escrituras,
crítico cuando múltiples operadores procesan en paralelo.
"""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

logger = logging.getLogger(__name__)

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS jobs (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending',
    total       INTEGER DEFAULT 0,
    processed   INTEGER DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS records (
    id               TEXT PRIMARY KEY,
    job_id           TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    cedula           TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'pending',
    attempt          INTEGER DEFAULT 0,
    nombre           TEXT,
    puesto_votacion  TEXT,
    mesa             TEXT,
    zona             TEXT,
    departamento     TEXT,
    municipio        TEXT,
    localidad        TEXT,
    codigo_localidad TEXT,
    direccion        TEXT,
    result_raw       TEXT,
    mensaje_error    TEXT,
    screenshot_path  TEXT,
    consulted_at     TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_records_job_status
    ON records(job_id, status);

CREATE INDEX IF NOT EXISTS idx_records_cedula
    ON records(cedula);

CREATE INDEX IF NOT EXISTS idx_records_status
    ON records(status);
"""


def get_connection(db_path: Path) -> sqlite3.Connection:
    """
    Abre una conexión SQLite con configuración óptima.
    Cada llamada retorna una conexión nueva; el caller es responsable
    de cerrarla. Para uso async, usar en un executor de asyncio.
    """
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")  # Balance entre durabilidad y velocidad
    return conn


def initialize_database(db_path: Path) -> None:
    """
    Crea el schema si no existe. Idempotente: seguro de llamar múltiples veces.
    """
    logger.info("Inicializando base de datos en: %s", db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    with get_connection(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        conn.commit()

    logger.info("Base de datos lista.")
