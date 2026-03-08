"""
Modelos de datos del sistema.
Dataclasses tipadas como única fuente de verdad de la estructura de datos.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional


class JobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"


class RecordStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    CAPTCHA_PENDING = "captcha_pending"
    DONE = "done"
    ERROR = "error"
    RETRY = "retry"
    INVALID = "invalid"  # Cédula inválida desde la carga inicial


@dataclass
class Job:
    """Representa una sesión de procesamiento (un lote de cédulas)."""
    id: str
    name: str
    status: JobStatus = JobStatus.PENDING
    total: int = 0
    processed: int = 0
    created_at: datetime = field(default_factory=datetime.utcnow)
    updated_at: datetime = field(default_factory=datetime.utcnow)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "status": self.status.value,
            "total": self.total,
            "processed": self.processed,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }


@dataclass
class Record:
    """Representa una cédula individual dentro de un Job."""
    id: str
    job_id: str
    cedula: str
    status: RecordStatus = RecordStatus.PENDING
    attempt: int = 0
    # Campos extraídos del resultado
    nombre: Optional[str] = None
    puesto_votacion: Optional[str] = None
    mesa: Optional[str] = None
    zona: Optional[str] = None
    departamento: Optional[str] = None
    municipio: Optional[str] = None
    localidad: Optional[str] = None
    codigo_localidad: Optional[str] = None
    direccion: Optional[str] = None
    # Auditoría
    result_raw: Optional[str] = None       # HTML crudo del resultado
    mensaje_error: Optional[str] = None
    screenshot_path: Optional[str] = None
    consulted_at: Optional[datetime] = None
    created_at: datetime = field(default_factory=datetime.utcnow)
    updated_at: datetime = field(default_factory=datetime.utcnow)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "job_id": self.job_id,
            "cedula": self.cedula,
            "status": self.status.value,
            "attempt": self.attempt,
            "nombre": self.nombre,
            "puesto_votacion": self.puesto_votacion,
            "mesa": self.mesa,
            "zona": self.zona,
            "departamento": self.departamento,
            "municipio": self.municipio,
            "localidad": self.localidad,
            "codigo_localidad": self.codigo_localidad,
            "direccion": self.direccion,
            "mensaje_error": self.mensaje_error,
            "screenshot_path": self.screenshot_path,
            "consulted_at": (
                self.consulted_at.isoformat() if self.consulted_at else None
            ),
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }


@dataclass
class QueryResult:
    """Resultado estructurado de una consulta individual."""
    success: bool
    nombre: Optional[str] = None
    puesto_votacion: Optional[str] = None
    direccion: Optional[str] = None
    municipio: Optional[str] = None
    departamento: Optional[str] = None
    mesa: Optional[str] = None
    raw_html: Optional[str] = None
    error_message: Optional[str] = None
    screenshot_path: Optional[str] = None
