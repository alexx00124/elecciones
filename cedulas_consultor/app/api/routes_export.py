"""
Endpoints de exportación de resultados.
"""
from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.config import get_config
from app.export.exporter import export_to_csv, export_to_excel

logger = logging.getLogger(__name__)
config = get_config()

router = APIRouter(prefix="/api/export", tags=["export"])

_record_dao = None
_job_dao = None


def setup(job_dao, record_dao) -> None:
    global _job_dao, _record_dao
    _job_dao = job_dao
    _record_dao = record_dao


@router.get("/{job_id}/excel")
def export_excel(job_id: str):
    """Genera y descarga un Excel con todos los resultados del job."""
    _validate_job(job_id)

    try:
        output_path = export_to_excel(
            job_id=job_id,
            record_dao=_record_dao,
            output_dir=config.EXPORTS_DIR,
        )
        return FileResponse(
            path=str(output_path),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            filename=output_path.name,
        )
    except Exception as exc:
        logger.exception("Error generando Excel para job %s", job_id)
        raise HTTPException(status_code=500, detail=f"Error generando Excel: {exc}")


@router.get("/{job_id}/csv")
def export_csv(job_id: str):
    """Genera y descarga un CSV con todos los resultados del job."""
    _validate_job(job_id)

    try:
        output_path = export_to_csv(
            job_id=job_id,
            record_dao=_record_dao,
            output_dir=config.EXPORTS_DIR,
        )
        return FileResponse(
            path=str(output_path),
            media_type="text/csv",
            filename=output_path.name,
        )
    except Exception as exc:
        logger.exception("Error generando CSV para job %s", job_id)
        raise HTTPException(status_code=500, detail=f"Error generando CSV: {exc}")


def _validate_job(job_id: str) -> None:
    job = _job_dao.get_by_id(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {job_id} no encontrado")
