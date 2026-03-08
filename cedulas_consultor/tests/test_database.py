"""
Pruebas unitarias para la capa de persistencia.
Usa SQLite en memoria (archivo temporal) para aislamiento total.

Ejecutar: pytest tests/test_database.py -v
"""
import uuid
from datetime import datetime
from pathlib import Path

import pytest

from app.persistence.dao import JobDAO, RecordDAO
from app.persistence.database import initialize_database
from app.persistence.models import Job, JobStatus, Record, RecordStatus


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """Base de datos temporal para cada test."""
    path = tmp_path / "test.db"
    initialize_database(path)
    return path


@pytest.fixture
def job_dao(db_path: Path) -> JobDAO:
    return JobDAO(db_path)


@pytest.fixture
def record_dao(db_path: Path) -> RecordDAO:
    return RecordDAO(db_path)


@pytest.fixture
def sample_job(job_dao: JobDAO) -> Job:
    job = Job(id=str(uuid.uuid4()), name="Test Job", total=3)
    job_dao.create(job)
    return job


# --- Tests de Job ---

class TestJobDAO:
    def test_create_and_get(self, job_dao):
        job = Job(id=str(uuid.uuid4()), name="Mi Job", total=10)
        job_dao.create(job)
        retrieved = job_dao.get_by_id(job.id)
        assert retrieved is not None
        assert retrieved.name == "Mi Job"
        assert retrieved.total == 10
        assert retrieved.status == JobStatus.PENDING

    def test_get_nonexistent_returns_none(self, job_dao):
        assert job_dao.get_by_id("nonexistent") is None

    def test_update_status(self, job_dao, sample_job):
        job_dao.update_status(sample_job.id, JobStatus.RUNNING)
        updated = job_dao.get_by_id(sample_job.id)
        assert updated.status == JobStatus.RUNNING

    def test_increment_processed(self, job_dao, sample_job):
        job_dao.increment_processed(sample_job.id)
        job_dao.increment_processed(sample_job.id)
        updated = job_dao.get_by_id(sample_job.id)
        assert updated.processed == 2

    def test_list_all(self, job_dao):
        for i in range(3):
            job_dao.create(Job(id=str(uuid.uuid4()), name=f"Job {i}", total=i))
        jobs = job_dao.list_all()
        assert len(jobs) >= 3

    def test_delete_job(self, job_dao, sample_job):
        job_dao.delete(sample_job.id)
        assert job_dao.get_by_id(sample_job.id) is None


# --- Tests de Record ---

class TestRecordDAO:
    def _make_record(self, job_id: str, cedula: str = "12345678") -> Record:
        return Record(
            id=str(uuid.uuid4()),
            job_id=job_id,
            cedula=cedula,
            status=RecordStatus.PENDING,
        )

    def test_bulk_create(self, record_dao, sample_job):
        records = [self._make_record(sample_job.id, f"{i:08d}") for i in range(5)]
        record_dao.bulk_create(records)
        retrieved = record_dao.list_by_job(sample_job.id)
        assert len(retrieved) == 5

    def test_get_next_pending(self, record_dao, sample_job):
        record_dao.bulk_create([
            self._make_record(sample_job.id, "11111111"),
            self._make_record(sample_job.id, "22222222"),
        ])
        next_record = record_dao.get_next_pending(sample_job.id)
        assert next_record is not None
        assert next_record.status in (RecordStatus.PENDING, RecordStatus.RETRY)

    def test_no_pending_returns_none(self, record_dao, sample_job):
        assert record_dao.get_next_pending(sample_job.id) is None

    def test_update_status(self, record_dao, sample_job):
        record = self._make_record(sample_job.id)
        record_dao.bulk_create([record])
        record_dao.update_status(record.id, RecordStatus.DONE)
        updated = record_dao.get_by_id(record.id)
        assert updated.status == RecordStatus.DONE

    def test_update_result(self, record_dao, sample_job):
        record = self._make_record(sample_job.id)
        record_dao.bulk_create([record])
        record_dao.update_result(record.id, {
            "status": RecordStatus.DONE.value,
            "nombre": "Juan Pérez",
            "puesto_votacion": "Colegio Central",
            "municipio": "Bogotá",
        })
        updated = record_dao.get_by_id(record.id)
        assert updated.status == RecordStatus.DONE
        assert updated.nombre == "Juan Pérez"
        assert updated.municipio == "Bogotá"

    def test_update_result_ignores_invalid_columns(self, record_dao, sample_job):
        record = self._make_record(sample_job.id)
        record_dao.bulk_create([record])
        # No debe lanzar excepción por columnas desconocidas
        record_dao.update_result(record.id, {
            "status": RecordStatus.ERROR.value,
            "columna_inventada": "valor peligroso",
        })
        updated = record_dao.get_by_id(record.id)
        assert updated.status == RecordStatus.ERROR

    def test_count_by_status(self, record_dao, sample_job):
        records = [self._make_record(sample_job.id, f"{i:08d}") for i in range(4)]
        record_dao.bulk_create(records)
        # Marcar algunos con diferentes estados
        record_dao.update_status(records[0].id, RecordStatus.DONE)
        record_dao.update_status(records[1].id, RecordStatus.ERROR)
        counts = record_dao.count_by_status(sample_job.id)
        assert counts.get("done", 0) == 1
        assert counts.get("error", 0) == 1
        assert counts.get("pending", 0) == 2

    def test_mark_errors_as_retry(self, record_dao, sample_job):
        records = [self._make_record(sample_job.id, f"{i:08d}") for i in range(3)]
        record_dao.bulk_create(records)
        record_dao.update_status(records[0].id, RecordStatus.ERROR)
        record_dao.update_status(records[1].id, RecordStatus.ERROR)

        count = record_dao.mark_errors_as_retry(sample_job.id)
        assert count == 2

        for r in records[:2]:
            updated = record_dao.get_by_id(r.id)
            assert updated.status == RecordStatus.RETRY

    def test_list_by_job_with_status_filter(self, record_dao, sample_job):
        records = [self._make_record(sample_job.id, f"{i:08d}") for i in range(3)]
        record_dao.bulk_create(records)
        record_dao.update_status(records[0].id, RecordStatus.DONE)

        done_records = record_dao.list_by_job(sample_job.id, status=RecordStatus.DONE)
        assert len(done_records) == 1
        assert done_records[0].status == RecordStatus.DONE

    def test_cascade_delete_with_job(self, db_path):
        """Al borrar un job, sus records se eliminan en cascada."""
        job_dao = JobDAO(db_path)
        record_dao = RecordDAO(db_path)
        job = Job(id=str(uuid.uuid4()), name="Para borrar", total=1)
        job_dao.create(job)
        record_dao.bulk_create([Record(
            id=str(uuid.uuid4()), job_id=job.id, cedula="12345678"
        )])
        job_dao.delete(job.id)
        records = record_dao.list_by_job(job.id)
        assert len(records) == 0
