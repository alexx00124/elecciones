"""
Orquestador de procesamiento de cédulas.

Responsabilidades:
- Gestionar la cola de records pendientes
- Coordinar múltiples DirectAPIClient (uno por operador)
- Manejar reintentos con backoff exponencial
- Emitir eventos de estado a la UI (vía callback)
- Recuperarse ante caídas (reanudar desde el último estado en DB)

ESTRATEGIA PRINCIPAL: API directa sin browser
    DirectAPIClient llama la API REST directamente con aiohttp + CapMonster.
    No requiere Chrome, no hay banner de automatización, no hay bloqueos.

    Si los headers expiran (API devuelve 401/403), el sistema pausa y emite
    un evento 'headers_expired' para que el operador renueve con capturar_headers.py.

El procesador es stateless respecto a la DB: todo se persiste inmediatamente.
Si el proceso cae, al reanudarlo sigue desde los records con status != 'done'.
"""
from __future__ import annotations

import asyncio
import json as _json
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from app.automation.api_client import DirectAPIClient
from app.business.extractor import extract_from_api_json
from app.config import get_config
from app.persistence.dao import JobDAO, RecordDAO
from app.persistence.models import JobStatus, Record, RecordStatus

logger = logging.getLogger(__name__)
config = get_config()

# Tipo del callback de eventos de estado enviados a la UI
EventCallback = Callable[[dict], None]


class QueryExecutionResult:
    """Resultado de ejecutar una consulta (compatible con browser_engine)."""
    def __init__(
        self,
        success: bool,
        api_json: Optional[dict] = None,
        error_message: Optional[str] = None,
        timed_out: bool = False,
        screenshot_path: Optional[Path] = None,
    ) -> None:
        self.success = success
        self.api_json = api_json
        self.error_message = error_message
        self.timed_out = timed_out
        self.screenshot_path = screenshot_path


class ProcessorSession:
    """
    Sesión de procesamiento para un operador específico.
    Usa DirectAPIClient para llamar la API sin browser.
    """

    def __init__(
        self,
        operator_id: str,
        job_id: str,
        job_dao: JobDAO,
        record_dao,
        emit_event: EventCallback,
    ) -> None:
        self.operator_id = operator_id
        self.job_id = job_id
        self._job_dao = job_dao
        self._record_dao = record_dao
        self._emit = emit_event
        self._api_client = DirectAPIClient()
        self._active = False
        self._paused = False
        self._headers_expired = False
        self._current_record_id: Optional[str] = None
        self._db_lock = asyncio.Lock()

    async def start(self) -> None:
        """Inicia el cliente API y comienza a procesar la cola."""
        logger.info("[Op:%s] Iniciando sesión de procesamiento (API directa).", self.operator_id)
        self._active = True
        await self._api_client.start()

        if not self._api_client.headers_loaded:
            logger.warning(
                "[Op:%s] Sin headers capturados — usando headers genéricos. "
                "Si la API rechaza las consultas, corre capturar_headers.py.",
                self.operator_id,
            )

        await self._process_loop()

    async def pause(self) -> None:
        logger.info("[Op:%s] Pausa solicitada.", self.operator_id)
        self._paused = True

    async def resume(self) -> None:
        logger.info("[Op:%s] Reanudación solicitada.", self.operator_id)
        self._paused = False
        self._headers_expired = False
        if not self._active:
            self._active = True
            await self._process_loop()

    async def stop(self) -> None:
        logger.info("[Op:%s] Detención solicitada.", self.operator_id)
        self._active = False
        await self._api_client.stop()

    def signal_captcha_resolved(self) -> None:
        """Compatibilidad — no aplica en modo API directa."""
        logger.info("[Op:%s] signal_captcha_resolved (no-op en modo API directa).", self.operator_id)

    def signal_headers_renewed(self) -> None:
        """El operador renovó los headers. Recargar y reanudar."""
        self._api_client._load_captured_headers()
        self._headers_expired = False
        logger.info("[Op:%s] Headers renovados. Reanudando procesamiento.", self.operator_id)

    async def _process_loop(self) -> None:
        """Loop principal: toma records pendientes y los procesa uno a uno."""
        while self._active:
            if self._paused:
                await asyncio.sleep(1)
                continue

            if self._headers_expired:
                # Esperar a que el operador renueve los headers
                await asyncio.sleep(5)
                continue

            if hasattr(self._record_dao, "get_next_pending_async"):
                record = await self._record_dao.get_next_pending_async(self.job_id)
            else:
                record = self._record_dao.get_next_pending(self.job_id)

            if not record:
                logger.info(
                    "[Op:%s] No hay más records pendientes. Finalizando.",
                    self.operator_id,
                )
                await self._finalize_job_if_complete()
                break

            await self._process_record(record)

            # Pausa entre consultas para no saturar la API
            await asyncio.sleep(1.5)

        self._active = False

    async def _process_record(self, record: Record) -> None:
        """Procesa un único record con reintentos."""
        self._current_record_id = record.id
        attempt = record.attempt + 1

        logger.info(
            "[Op:%s] Procesando cédula %s (intento %d/%d)",
            self.operator_id, record.cedula, attempt, config.MAX_RETRIES,
        )

        async with self._db_lock:
            self._record_dao.update_result(record.id, {
                "status": RecordStatus.PROCESSING.value,
                "attempt": attempt,
            })
        self._emit({
            "event": "record_updated",
            "record_id": record.id,
            "status": RecordStatus.PROCESSING.value,
            "cedula": record.cedula,
            "attempt": attempt,
        })

        # Llamar la API directamente
        exec_result = await self._run_api_query(record.cedula)

        if exec_result.success and exec_result.api_json:
            await self._handle_success(record, exec_result, attempt)
        else:
            # Detectar si los headers expiraron
            if exec_result.api_json and exec_result.api_json.get("_error_status") in (401, 403):
                self._headers_expired = True
                self._emit({
                    "event": "headers_expired",
                    "operator_id": self.operator_id,
                    "message": (
                        "Los headers de sesión expiraron. "
                        "Corre capturar_headers.py y luego reanuda."
                    ),
                })
                # Devolver el record a pending para reprocesarlo tras renovar
                async with self._db_lock:
                    self._record_dao.update_result(record.id, {
                        "status": RecordStatus.RETRY.value,
                        "attempt": attempt,
                        "mensaje_error": "Headers expirados — pendiente de renovación",
                    })
            else:
                await self._handle_failure(record, exec_result, attempt)

        self._current_record_id = None

    async def _run_api_query(self, cedula: str) -> QueryExecutionResult:
        """Ejecuta una consulta a la API REST y devuelve el resultado."""
        try:
            api_json = await self._api_client.query_cedula(cedula)
            # Si la API responde con _error_status, es un fallo controlado
            if "_error_status" in api_json:
                return QueryExecutionResult(
                    success=False,
                    api_json=api_json,
                    error_message=api_json.get("_error", f"API error {api_json['_error_status']}"),
                )
            return QueryExecutionResult(success=True, api_json=api_json)
        except Exception as exc:
            logger.exception("[Op:%s] Error inesperado consultando cédula %s", self.operator_id, cedula)
            return QueryExecutionResult(success=False, error_message=str(exc))

    async def _handle_success(
        self,
        record: Record,
        exec_result: QueryExecutionResult,
        attempt: int,
    ) -> None:
        """Extrae datos del JSON y persiste el resultado exitoso."""
        api_json: dict = exec_result.api_json or {}
        extracted = extract_from_api_json(api_json)
        raw_str = _json.dumps(api_json, ensure_ascii=False)[:50000]

        updates = {
            "status": RecordStatus.DONE.value,
            "attempt": attempt,
            "nombre": extracted.get("nombre"),
            "puesto_votacion": extracted.get("puesto_votacion"),
            "mesa": extracted.get("mesa"),
            "zona": extracted.get("zona"),
            "departamento": extracted.get("departamento"),
            "municipio": extracted.get("municipio"),
            "localidad": extracted.get("localidad"),
            "codigo_localidad": extracted.get("codigo_localidad"),
            "direccion": extracted.get("direccion"),
            "result_raw": raw_str,
            "screenshot_path": None,
            "consulted_at": datetime.utcnow().isoformat(),
            "mensaje_error": (
                extracted.get("extraction_notes")
                if not extracted.get("extraction_success")
                else None
            ),
        }

        if extracted.get("no_result"):
            updates["mensaje_error"] = "Cédula no encontrada en el sistema electoral"

        async with self._db_lock:
            self._record_dao.update_result(record.id, updates)
            self._job_dao.increment_processed(self.job_id)

        self._emit({
            "event": "record_done",
            "record_id": record.id,
            "cedula": record.cedula,
            "status": updates["status"],
            "nombre": updates.get("nombre"),
            "puesto_votacion": updates.get("puesto_votacion"),
        })
        logger.info(
            "[Op:%s] Cédula %s completada. Puesto: %s",
            self.operator_id, record.cedula, updates.get("puesto_votacion"),
        )

    async def _handle_failure(
        self,
        record: Record,
        exec_result: QueryExecutionResult,
        attempt: int,
    ) -> None:
        """Reintento o error definitivo."""
        error_msg = exec_result.error_message or "Error desconocido"

        if attempt < config.MAX_RETRIES and not exec_result.timed_out:
            new_status = RecordStatus.RETRY
            logger.warning(
                "[Op:%s] Cédula %s falló (intento %d). Reintentando. Error: %s",
                self.operator_id, record.cedula, attempt, error_msg,
            )
        else:
            new_status = RecordStatus.ERROR
            logger.error(
                "[Op:%s] Cédula %s falló definitivamente tras %d intentos. Error: %s",
                self.operator_id, record.cedula, attempt, error_msg,
            )

        async with self._db_lock:
            self._record_dao.update_result(record.id, {
                "status": new_status.value,
                "attempt": attempt,
                "mensaje_error": error_msg,
            })
            if new_status == RecordStatus.ERROR:
                self._job_dao.increment_processed(self.job_id)

        self._emit({
            "event": "record_error",
            "record_id": record.id,
            "cedula": record.cedula,
            "status": new_status.value,
            "error": error_msg,
        })

        if new_status == RecordStatus.RETRY:
            await asyncio.sleep(config.RETRY_DELAY_SECONDS)

    async def _finalize_job_if_complete(self) -> None:
        counts = self._record_dao.count_by_status(self.job_id)
        pending = counts.get("pending", 0) + counts.get("retry", 0) + counts.get("processing", 0)

        if pending == 0:
            async with self._db_lock:
                self._job_dao.update_status(self.job_id, JobStatus.COMPLETED)
            self._emit({
                "event": "job_completed",
                "job_id": self.job_id,
                "counts": counts,
            })
            logger.info("Job %s completado.", self.job_id)


class ProcessorManager:
    """
    Gestiona múltiples ProcessorSessions (una por operador).
    Punto de entrada principal de la capa de negocio.
    """

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._job_dao = JobDAO(db_path)
        self._record_dao = RecordDAO(db_path)
        self._sessions: dict[str, ProcessorSession] = {}
        self._event_callbacks: list[EventCallback] = []
        self._queue_lock = asyncio.Lock()

    def register_event_callback(self, callback: EventCallback) -> None:
        self._event_callbacks.append(callback)

    def _emit(self, event: dict) -> None:
        for cb in self._event_callbacks:
            try:
                cb(event)
            except Exception as exc:
                logger.warning("Error en event callback: %s", exc)

    async def start_operator_session(
        self,
        job_id: str,
        operator_id: Optional[str] = None,
    ) -> str:
        op_id = operator_id or str(uuid.uuid4())[:8]

        if op_id in self._sessions and self._sessions[op_id]._active:
            raise ValueError(f"El operador {op_id} ya tiene una sesión activa.")

        job = self._job_dao.get_by_id(job_id)
        if not job:
            raise ValueError(f"Job {job_id} no encontrado.")

        if job.status not in (JobStatus.RUNNING, JobStatus.PAUSED):
            self._job_dao.update_status(job_id, JobStatus.RUNNING)

        record_dao_safe = _LockedRecordDAO(self._record_dao, self._queue_lock)

        session = ProcessorSession(
            operator_id=op_id,
            job_id=job_id,
            job_dao=self._job_dao,
            record_dao=record_dao_safe,
            emit_event=self._emit,
        )
        self._sessions[op_id] = session

        asyncio.create_task(session.start(), name=f"session_{op_id}")
        logger.info("Sesión iniciada para operador %s en job %s", op_id, job_id)
        return op_id

    async def pause_session(self, operator_id: str) -> None:
        await self._get_session(operator_id).pause()

    async def resume_session(self, operator_id: str) -> None:
        await self._get_session(operator_id).resume()

    async def stop_session(self, operator_id: str) -> None:
        await self._get_session(operator_id).stop()
        del self._sessions[operator_id]

    def signal_captcha_resolved(self, operator_id: str) -> None:
        self._get_session(operator_id).signal_captcha_resolved()

    def signal_headers_renewed(self, operator_id: str) -> None:
        """Notifica que el operador renovó los headers capturados."""
        self._get_session(operator_id).signal_headers_renewed()

    async def retry_errors(self, job_id: str) -> int:
        count = self._record_dao.mark_errors_as_retry(job_id)
        return count

    def get_active_sessions(self) -> list[dict]:
        return [
            {
                "operator_id": op_id,
                "job_id": s.job_id,
                "active": s._active,
                "paused": s._paused,
                "headers_expired": s._headers_expired,
                "current_record_id": s._current_record_id,
            }
            for op_id, s in self._sessions.items()
        ]

    def _get_session(self, operator_id: str) -> ProcessorSession:
        if operator_id not in self._sessions:
            raise ValueError(f"No existe sesión para operador {operator_id}")
        return self._sessions[operator_id]


class _LockedRecordDAO:
    """
    Wrapper de RecordDAO que serializa get_next_pending con un lock.
    Evita que múltiples operadores tomen el mismo record simultáneamente.
    """

    def __init__(self, dao: RecordDAO, lock: asyncio.Lock) -> None:
        self._dao = dao
        self._lock = lock

    async def get_next_pending_async(self, job_id: str) -> Optional[Record]:
        async with self._lock:
            record = self._dao.get_next_pending(job_id)
            if record:
                self._dao.update_status(record.id, RecordStatus.PROCESSING)
            return record

    def __getattr__(self, name: str):
        return getattr(self._dao, name)
