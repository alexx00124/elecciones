"""
Orquestador de procesamiento de cédulas.

Responsabilidades:
- Gestionar la cola de records pendientes
- Coordinar múltiples BrowserSessions (uno por operador)
- Manejar reintentos con backoff
- Emitir eventos de estado a la UI (vía callback)
- Recuperarse ante caídas (reanudar desde el último estado en DB)

El procesador es stateless respecto a la DB: todo se persiste inmediatamente.
Si el proceso cae, al reanudarlo sigue desde los records con status != 'done'.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from app.automation.browser_engine import BrowserSession, QueryExecutionResult
from app.business.extractor import extract_from_api_json
from app.config import get_config
from app.persistence.dao import JobDAO, RecordDAO
from app.persistence.models import Job, JobStatus, Record, RecordStatus

logger = logging.getLogger(__name__)
config = get_config()

# Tipo del callback de eventos de estado enviados a la UI
EventCallback = Callable[[dict], None]


class ProcessorSession:
    """
    Sesión de procesamiento para un operador específico.
    Maneja el ciclo de vida de una BrowserSession y procesa
    records de la cola de forma secuencial.
    """

    def __init__(
        self,
        operator_id: str,
        job_id: str,
        job_dao: JobDAO,
        record_dao,  # RecordDAO or _LockedRecordDAO
        emit_event: EventCallback,
    ) -> None:
        self.operator_id = operator_id
        self.job_id = job_id
        self._job_dao = job_dao
        self._record_dao = record_dao
        self._emit = emit_event
        self._browser = BrowserSession(operator_id)
        self._active = False
        self._paused = False
        self._current_record_id: Optional[str] = None
        # Lock para serializar escrituras en DB desde esta sesión
        self._db_lock = asyncio.Lock()

    async def start(self) -> None:
        """Inicia el browser y comienza a procesar la cola."""
        logger.info("[Op:%s] Iniciando sesión de procesamiento.", self.operator_id)
        self._active = True
        await self._browser.start()
        await self._browser.navigate_to_query_page()
        await self._process_loop()

    async def pause(self) -> None:
        """Pausa el procesamiento después del record actual."""
        logger.info("[Op:%s] Pausa solicitada.", self.operator_id)
        self._paused = True

    async def resume(self) -> None:
        """Reanuda el procesamiento."""
        logger.info("[Op:%s] Reanudación solicitada.", self.operator_id)
        self._paused = False
        if not self._active:
            self._active = True
            await self._process_loop()

    async def stop(self) -> None:
        """Detiene el procesamiento y cierra el browser."""
        logger.info("[Op:%s] Detención solicitada.", self.operator_id)
        self._active = False
        await self._browser.stop()

    def signal_captcha_resolved(self) -> None:
        """El operador dice que resolvió el CAPTCHA."""
        self._browser.signal_captcha_resolved()

    async def _process_loop(self) -> None:
        """Loop principal: toma records pendientes y los procesa uno a uno."""
        while self._active:
            if self._paused:
                await asyncio.sleep(1)
                continue

            record = self._record_dao.get_next_pending(self.job_id)
            if not record:
                logger.info(
                    "[Op:%s] No hay más records pendientes. Finalizando.",
                    self.operator_id,
                )
                await self._finalize_job_if_complete()
                break

            await self._process_record(record)

            # Pequeña pausa entre consultas para no saturar el servidor
            await asyncio.sleep(1.5)

        self._active = False

    async def _process_record(self, record: Record) -> None:
        """Procesa un único record con manejo de reintentos."""
        self._current_record_id = record.id
        attempt = record.attempt + 1

        logger.info(
            "[Op:%s] Procesando cédula %s (intento %d/%d)",
            self.operator_id, record.cedula, attempt, config.MAX_RETRIES,
        )

        # Marcar como en proceso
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

        # Callback para cuando aparece el CAPTCHA
        async def on_captcha_ready():
            async with self._db_lock:
                self._record_dao.update_status(record.id, RecordStatus.CAPTCHA_PENDING)
            self._emit({
                "event": "captcha_required",
                "record_id": record.id,
                "operator_id": self.operator_id,
                "cedula": record.cedula,
            })

        # Ejecutar consulta en el browser
        exec_result: QueryExecutionResult = await self._browser.run_query(
            cedula=record.cedula,
            record_id=record.id,
            screenshots_dir=config.SCREENSHOTS_DIR,
            on_captcha_ready=on_captcha_ready,
        )

        # Procesar resultado
        if exec_result.success and exec_result.api_json:
            await self._handle_success(record, exec_result, attempt)
        else:
            await self._handle_failure(record, exec_result, attempt)

        self._current_record_id = None

        # Preparar browser para siguiente consulta
        if self._active and not self._paused:
            await self._browser.reset_for_next_query()

    async def _handle_success(
        self,
        record: Record,
        exec_result: QueryExecutionResult,
        attempt: int,
    ) -> None:
        """Procesa un resultado exitoso: extrae datos del JSON de la API y persiste."""
        import json as _json
        api_json: dict = exec_result.api_json or {}
        extracted = extract_from_api_json(api_json)

        # Guardar JSON raw en BD para debug / auditoría
        raw_str = _json.dumps(api_json, ensure_ascii=False)[:50000]

        screenshot_rel = (
            str(exec_result.screenshot_path.relative_to(config.ROOT_DIR))
            if exec_result.screenshot_path
            else None
        )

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
            "screenshot_path": screenshot_rel,
            "consulted_at": datetime.utcnow().isoformat(),
            "mensaje_error": (
                extracted.get("extraction_notes")
                if not extracted.get("extraction_success")
                else None
            ),
        }

        if extracted.get("no_result"):
            updates["status"] = RecordStatus.DONE.value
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
        """Maneja un fallo: reintento si quedan intentos, error definitivo si no."""
        error_msg = exec_result.error_message or "Error desconocido"

        screenshot_rel = (
            str(exec_result.screenshot_path.relative_to(config.ROOT_DIR))
            if exec_result.screenshot_path
            else None
        )

        if attempt < config.MAX_RETRIES and not exec_result.timed_out:
            new_status = RecordStatus.RETRY
            logger.warning(
                "[Op:%s] Cédula %s falló (intento %d). Marcando para retry. Error: %s",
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
                "screenshot_path": screenshot_rel,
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

        # Backoff antes del siguiente intento si va a reintentar
        if new_status == RecordStatus.RETRY:
            await asyncio.sleep(config.RETRY_DELAY_SECONDS)

    async def _finalize_job_if_complete(self) -> None:
        """Marca el job como completado si todos los records están procesados."""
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
        # Lock para evitar que dos operadores tomen el mismo record
        self._queue_lock = asyncio.Lock()

    def register_event_callback(self, callback: EventCallback) -> None:
        """Registra un callback que recibe todos los eventos de estado."""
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
        """
        Inicia una sesión de procesamiento para un operador.
        Retorna el operator_id asignado.
        """
        op_id = operator_id or str(uuid.uuid4())[:8]

        if op_id in self._sessions and self._sessions[op_id]._active:
            raise ValueError(f"El operador {op_id} ya tiene una sesión activa.")

        # Asegurarse que el job existe
        job = self._job_dao.get_by_id(job_id)
        if not job:
            raise ValueError(f"Job {job_id} no encontrado.")

        # Cambiar el job a 'running' si no lo está
        if job.status not in (JobStatus.RUNNING, JobStatus.PAUSED):
            self._job_dao.update_status(job_id, JobStatus.RUNNING)

        # Monkey-patch RecordDAO para usar el lock compartido de la cola
        # (evitar que dos operadores tomen el mismo pending record)
        record_dao_safe = _LockedRecordDAO(self._record_dao, self._queue_lock)

        session = ProcessorSession(
            operator_id=op_id,
            job_id=job_id,
            job_dao=self._job_dao,
            record_dao=record_dao_safe,
            emit_event=self._emit,
        )
        self._sessions[op_id] = session

        # Iniciar en background task (no bloquear la llamada)
        asyncio.create_task(session.start(), name=f"session_{op_id}")
        logger.info("Sesión iniciada para operador %s en job %s", op_id, job_id)

        return op_id

    async def pause_session(self, operator_id: str) -> None:
        session = self._get_session(operator_id)
        await session.pause()

    async def resume_session(self, operator_id: str) -> None:
        session = self._get_session(operator_id)
        await session.resume()

    async def stop_session(self, operator_id: str) -> None:
        session = self._get_session(operator_id)
        await session.stop()
        del self._sessions[operator_id]

    def signal_captcha_resolved(self, operator_id: str) -> None:
        session = self._get_session(operator_id)
        session.signal_captcha_resolved()

    async def retry_errors(self, job_id: str) -> int:
        """Marca todos los records con error como retry."""
        count = self._record_dao.mark_errors_as_retry(job_id)
        return count

    def get_active_sessions(self) -> list[dict]:
        return [
            {
                "operator_id": op_id,
                "job_id": s.job_id,
                "active": s._active,
                "paused": s._paused,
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
                # Marcar inmediatamente como 'processing' dentro del lock
                self._dao.update_status(record.id, RecordStatus.PROCESSING)
            return record

    def __getattr__(self, name: str):
        return getattr(self._dao, name)
