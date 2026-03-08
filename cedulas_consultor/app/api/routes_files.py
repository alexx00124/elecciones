"""
Endpoints de carga de archivos (Excel/CSV).
"""
from __future__ import annotations

import logging
import shutil
import uuid
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile
from pydantic import BaseModel

from app.business.file_loader import load_file
from app.config import get_config
from app.persistence.models import Job, JobStatus

logger = logging.getLogger(__name__)
config = get_config()

router = APIRouter(prefix="/api/files", tags=["files"])

_job_dao = None
_record_dao = None

ALLOWED_EXTENSIONS = {".xlsx", ".xls", ".csv"}
MAX_FILE_SIZE_MB = 10


def setup(job_dao, record_dao) -> None:
    global _job_dao, _record_dao
    _job_dao = job_dao
    _record_dao = record_dao


@router.post("/upload")
async def upload_file(file: UploadFile = File(...)):
    """
    Recibe un archivo Excel/CSV, valida las cédulas y crea un Job.

    Returns:
        job_id, estadísticas de validación, lista de errores de validación.
    """
    # Validar extensión
    suffix = Path(file.filename).suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Extensión no permitida: '{suffix}'. Use .xlsx, .xls o .csv",
        )

    # Validar tamaño (leer primero en memoria, luego verificar)
    content = await file.read()
    size_mb = len(content) / (1024 * 1024)
    if size_mb > MAX_FILE_SIZE_MB:
        raise HTTPException(
            status_code=413,
            detail=f"Archivo demasiado grande: {size_mb:.1f}MB. Máximo: {MAX_FILE_SIZE_MB}MB",
        )

    # Guardar temporalmente
    file_id = str(uuid.uuid4())[:8]
    safe_name = f"{file_id}_{file.filename}"
    upload_path = config.UPLOADS_DIR / safe_name

    with open(upload_path, "wb") as f:
        f.write(content)

    logger.info("Archivo recibido: %s (%.2f MB)", file.filename, size_mb)

    # Crear Job
    job_id = str(uuid.uuid4())
    job_name = Path(file.filename).stem

    # Cargar y validar registros
    load_result = load_file(upload_path, job_id)

    if not load_result.records:
        upload_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=422,
            detail={
                "message": "No se pudo cargar el archivo.",
                "errors": load_result.errors,
            },
        )

    # Persistir Job
    job = Job(
        id=job_id,
        name=job_name,
        status=JobStatus.PENDING,
        total=load_result.valid_count,  # Solo cuenta válidos para el progreso
    )
    _job_dao.create(job)

    # Persistir records (válidos e inválidos — todos aparecen en el reporte)
    _record_dao.bulk_create(load_result.records)

    logger.info(
        "Job %s creado: total=%d, válidas=%d, inválidas=%d, duplicadas=%d",
        job_id,
        load_result.total_rows,
        load_result.valid_count,
        load_result.invalid_count,
        load_result.duplicate_count,
    )

    return {
        "job_id": job_id,
        "job_name": job_name,
        "statistics": {
            "total_rows": load_result.total_rows,
            "valid": load_result.valid_count,
            "invalid": load_result.invalid_count,
            "duplicates_removed": load_result.duplicate_count,
        },
        "warnings": load_result.errors,
    }
