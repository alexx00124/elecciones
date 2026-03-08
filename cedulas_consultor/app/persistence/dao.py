"""
Data Access Objects (DAO).

Toda la lógica de acceso a base de datos está aquí.
Las capas superiores nunca escriben SQL directamente.

Importante: SQLite con WAL soporta concurrencia de lecturas, pero
las escrituras se serializan. Usar asyncio.Lock externo si múltiples
corrutinas escriben simultáneamente para evitar "database is locked".
"""
from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

import sqlite3

from app.persistence.database import get_connection
from app.persistence.models import Job, JobStatus, Record, RecordStatus

logger = logging.getLogger(__name__)


class JobDAO:
    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path

    def create(self, job: Job) -> None:
        now = datetime.utcnow().isoformat()
        with get_connection(self._db_path) as conn:
            conn.execute(
                """
                INSERT INTO jobs (id, name, status, total, processed, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job.id,
                    job.name,
                    job.status.value,
                    job.total,
                    job.processed,
                    now,
                    now,
                ),
            )
            conn.commit()
        logger.debug("Job creado: %s", job.id)

    def get_by_id(self, job_id: str) -> Optional[Job]:
        with get_connection(self._db_path) as conn:
            row = conn.execute(
                "SELECT * FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
        return _row_to_job(row) if row else None

    def list_all(self) -> list[Job]:
        with get_connection(self._db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC"
            ).fetchall()
        return [_row_to_job(r) for r in rows]

    def update_status(self, job_id: str, status: JobStatus) -> None:
        with get_connection(self._db_path) as conn:
            conn.execute(
                "UPDATE jobs SET status=?, updated_at=? WHERE id=?",
                (status.value, datetime.utcnow().isoformat(), job_id),
            )
            conn.commit()

    def increment_processed(self, job_id: str) -> None:
        with get_connection(self._db_path) as conn:
            conn.execute(
                "UPDATE jobs SET processed=processed+1, updated_at=? WHERE id=?",
                (datetime.utcnow().isoformat(), job_id),
            )
            conn.commit()

    def delete(self, job_id: str) -> None:
        with get_connection(self._db_path) as conn:
            conn.execute("DELETE FROM jobs WHERE id=?", (job_id,))
            conn.commit()


class RecordDAO:
    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path

    def bulk_create(self, records: list[Record]) -> None:
        """Inserta múltiples records en una sola transacción."""
        now = datetime.utcnow().isoformat()
        data = [
            (
                r.id, r.job_id, r.cedula, r.status.value,
                r.attempt, now, now,
            )
            for r in records
        ]
        with get_connection(self._db_path) as conn:
            conn.executemany(
                """
                INSERT INTO records
                    (id, job_id, cedula, status, attempt, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                data,
            )
            conn.commit()
        logger.info("Insertados %d records para job.", len(records))

    def get_next_pending(self, job_id: str) -> Optional[Record]:
        """Toma el siguiente record pendiente o en retry."""
        with get_connection(self._db_path) as conn:
            row = conn.execute(
                """
                SELECT * FROM records
                WHERE job_id=? AND status IN ('pending', 'retry')
                ORDER BY created_at ASC
                LIMIT 1
                """,
                (job_id,),
            ).fetchone()
        return _row_to_record(row) if row else None

    def get_by_id(self, record_id: str) -> Optional[Record]:
        with get_connection(self._db_path) as conn:
            row = conn.execute(
                "SELECT * FROM records WHERE id=?", (record_id,)
            ).fetchone()
        return _row_to_record(row) if row else None

    def list_by_job(
        self,
        job_id: str,
        status: Optional[RecordStatus] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Record]:
        with get_connection(self._db_path) as conn:
            if status:
                rows = conn.execute(
                    """
                    SELECT * FROM records WHERE job_id=? AND status=?
                    ORDER BY created_at ASC LIMIT ? OFFSET ?
                    """,
                    (job_id, status.value, limit, offset),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM records WHERE job_id=?
                    ORDER BY created_at ASC LIMIT ? OFFSET ?
                    """,
                    (job_id, limit, offset),
                ).fetchall()
        return [_row_to_record(r) for r in rows]

    def count_by_status(self, job_id: str) -> dict[str, int]:
        with get_connection(self._db_path) as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) as cnt FROM records WHERE job_id=? GROUP BY status",
                (job_id,),
            ).fetchall()
        return {row["status"]: row["cnt"] for row in rows}

    def update_status(self, record_id: str, status: RecordStatus) -> None:
        with get_connection(self._db_path) as conn:
            conn.execute(
                "UPDATE records SET status=?, updated_at=? WHERE id=?",
                (status.value, datetime.utcnow().isoformat(), record_id),
            )
            conn.commit()

    def update_result(self, record_id: str, updates: dict) -> None:
        """
        Actualiza campos de resultado. Solo acepta columnas conocidas
        para evitar inyección de nombres de columna.
        """
        allowed_columns = {
            "status", "attempt", "nombre", "puesto_votacion", "mesa", "zona",
            "departamento", "municipio", "localidad", "codigo_localidad",
            "direccion", "result_raw", "mensaje_error",
            "screenshot_path", "consulted_at",
        }
        filtered = {k: v for k, v in updates.items() if k in allowed_columns}
        if not filtered:
            return

        filtered["updated_at"] = datetime.utcnow().isoformat()
        set_clause = ", ".join(f"{col}=?" for col in filtered)
        values = list(filtered.values()) + [record_id]

        with get_connection(self._db_path) as conn:
            conn.execute(
                f"UPDATE records SET {set_clause} WHERE id=?",
                values,
            )
            conn.commit()

    def mark_errors_as_retry(self, job_id: str) -> int:
        """Marca todos los records con error como retry para reprocesar."""
        with get_connection(self._db_path) as conn:
            cursor = conn.execute(
                """
                UPDATE records SET status='retry', updated_at=?
                WHERE job_id=? AND status='error'
                """,
                (datetime.utcnow().isoformat(), job_id),
            )
            conn.commit()
        count = cursor.rowcount
        logger.info("Marcados %d records como retry en job %s", count, job_id)
        return count


# --- Funciones de mapeo privadas ---

def _row_to_job(row: sqlite3.Row) -> Job:
    return Job(
        id=row["id"],
        name=row["name"],
        status=JobStatus(row["status"]),
        total=row["total"],
        processed=row["processed"],
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


def _row_to_record(row: sqlite3.Row) -> Record:
    return Record(
        id=row["id"],
        job_id=row["job_id"],
        cedula=row["cedula"],
        status=RecordStatus(row["status"]),
        attempt=row["attempt"],
        nombre=row["nombre"],
        puesto_votacion=row["puesto_votacion"],
        mesa=row["mesa"],
        zona=row["zona"],
        departamento=row["departamento"],
        municipio=row["municipio"],
        localidad=row["localidad"],
        codigo_localidad=row["codigo_localidad"],
        direccion=row["direccion"],
        result_raw=row["result_raw"],
        mensaje_error=row["mensaje_error"],
        screenshot_path=row["screenshot_path"],
        consulted_at=(
            datetime.fromisoformat(row["consulted_at"])
            if row["consulted_at"]
            else None
        ),
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )
