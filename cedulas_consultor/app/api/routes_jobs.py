"""
Endpoints de gestión de jobs y sesiones de operador.
"""
from __future__ import annotations

import logging
import uuid
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Body
from pydantic import BaseModel

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/jobs", tags=["jobs"])

# El ProcessorManager se inyecta desde main.py vía dependencia
_processor_manager = None
_job_dao = None
_record_dao = None


def setup(processor_manager, job_dao, record_dao) -> None:
    """Inyección de dependencias desde main.py."""
    global _processor_manager, _job_dao, _record_dao
    _processor_manager = processor_manager
    _job_dao = job_dao
    _record_dao = record_dao


class StartSessionRequest(BaseModel):
    job_id: str
    operator_id: Optional[str] = None


class RetryErrorsRequest(BaseModel):
    job_id: str


@router.get("/")
def list_jobs():
    """Lista todos los jobs."""
    jobs = _job_dao.list_all()
    return {"jobs": [j.to_dict() for j in jobs]}


@router.get("/{job_id}")
def get_job(job_id: str):
    """Detalle de un job con conteo de estados."""
    job = _job_dao.get_by_id(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {job_id} no encontrado")

    counts = _record_dao.count_by_status(job_id)
    return {"job": job.to_dict(), "counts": counts}


@router.get("/{job_id}/records")
def list_records(job_id: str, status: Optional[str] = None, limit: int = 100, offset: int = 0):
    """Lista records de un job con paginación opcional."""
    from app.persistence.models import RecordStatus
    status_filter = None
    if status:
        try:
            status_filter = RecordStatus(status)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Estado inválido: {status}")

    records = _record_dao.list_by_job(job_id, status=status_filter, limit=limit, offset=offset)
    return {"records": [r.to_dict() for r in records]}


@router.post("/sessions/start")
async def start_session(req: StartSessionRequest):
    """Inicia una sesión de procesamiento para un operador."""
    try:
        op_id = await _processor_manager.start_operator_session(
            job_id=req.job_id,
            operator_id=req.operator_id,
        )
        return {"operator_id": op_id, "status": "started"}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/sessions/{operator_id}/pause")
async def pause_session(operator_id: str):
    try:
        await _processor_manager.pause_session(operator_id)
        return {"status": "paused"}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/sessions/{operator_id}/resume")
async def resume_session(operator_id: str):
    try:
        await _processor_manager.resume_session(operator_id)
        return {"status": "resumed"}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/sessions/{operator_id}/stop")
async def stop_session(operator_id: str):
    try:
        await _processor_manager.stop_session(operator_id)
        return {"status": "stopped"}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/sessions/{operator_id}/captcha-resolved")
def captcha_resolved(operator_id: str):
    """El operador indica que resolvió el CAPTCHA (compatibilidad)."""
    try:
        _processor_manager.signal_captcha_resolved(operator_id)
        return {"status": "signal_sent"}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/sessions/{operator_id}/headers-renewed")
def headers_renewed(operator_id: str):
    """El operador renovó los headers capturados con capturar_headers.py."""
    try:
        _processor_manager.signal_headers_renewed(operator_id)
        return {"status": "headers_reloaded"}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/sessions/active")
def get_active_sessions():
    """Lista las sesiones activas."""
    return {"sessions": _processor_manager.get_active_sessions()}


@router.post("/retry-errors")
async def retry_errors(req: RetryErrorsRequest):
    """Marca todos los records con error como retry."""
    count = await _processor_manager.retry_errors(req.job_id)
    return {"marked_for_retry": count}


@router.delete("/{job_id}")
def delete_job(job_id: str):
    """Elimina un job y todos sus records (cascada)."""
    job = _job_dao.get_by_id(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {job_id} no encontrado")
    _job_dao.delete(job_id)
    return {"deleted": job_id}
