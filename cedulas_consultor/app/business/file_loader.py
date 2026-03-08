"""
Carga y validación de archivos Excel/CSV con cédulas.

Reglas de validación:
- Columna "cedula" obligatoria (case-insensitive)
- Cédulas deben ser numéricas y tener entre MIN y MAX dígitos
- Se eliminan duplicados (se conserva la primera ocurrencia)
- Los inválidos se marcan como RecordStatus.INVALID, no se descartan
  silenciosamente — siempre aparecen en el reporte final.
"""
from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pandas as pd

from app.config import get_config
from app.persistence.models import Record, RecordStatus

logger = logging.getLogger(__name__)

_CEDULA_PATTERN = re.compile(r"^\d{%d,%d}$" % (
    get_config().CEDULA_MIN_LENGTH,
    get_config().CEDULA_MAX_LENGTH,
))


@dataclass
class LoadResult:
    """Resultado de cargar y validar un archivo."""
    records: list[Record]
    total_rows: int
    valid_count: int
    invalid_count: int
    duplicate_count: int
    errors: list[str]  # Mensajes de error descriptivos para el operador


def load_file(file_path: Path, job_id: str) -> LoadResult:
    """
    Lee un archivo Excel o CSV, valida las cédulas y retorna
    una lista de Records listos para insertar en la DB.

    Args:
        file_path: Ruta al archivo subido.
        job_id: ID del Job al que pertenecen los records.

    Returns:
        LoadResult con records y estadísticas de validación.
    """
    logger.info("Cargando archivo: %s", file_path)
    errors: list[str] = []

    try:
        df = _read_file(file_path)
    except ValueError as exc:
        return LoadResult(
            records=[],
            total_rows=0,
            valid_count=0,
            invalid_count=0,
            duplicate_count=0,
            errors=[str(exc)],
        )

    total_rows = len(df)
    logger.info("Filas leídas: %d", total_rows)

    # Normalizar columna cédula
    df = _normalize_cedula_column(df, errors)
    if df is None:
        return LoadResult(
            records=[],
            total_rows=total_rows,
            valid_count=0,
            invalid_count=total_rows,
            duplicate_count=0,
            errors=errors,
        )

    # Detectar y marcar duplicados (conservar primera ocurrencia)
    before_dedup = len(df)
    duplicate_mask = df["cedula"].duplicated(keep="first")
    duplicate_count = int(duplicate_mask.sum())
    if duplicate_count > 0:
        logger.warning("Duplicados encontrados: %d (se eliminan)", duplicate_count)
        errors.append(
            f"Se eliminaron {duplicate_count} cédulas duplicadas. "
            "Se conservó la primera ocurrencia de cada una."
        )
    df = df[~duplicate_mask].copy()

    # Validar formato de cada cédula
    records = _build_records(df, job_id, errors)

    valid_count = sum(1 for r in records if r.status != RecordStatus.INVALID)
    invalid_count = sum(1 for r in records if r.status == RecordStatus.INVALID)

    logger.info(
        "Carga completa — total=%d, válidas=%d, inválidas=%d, duplicadas=%d",
        total_rows, valid_count, invalid_count, duplicate_count,
    )

    return LoadResult(
        records=records,
        total_rows=total_rows,
        valid_count=valid_count,
        invalid_count=invalid_count,
        duplicate_count=duplicate_count,
        errors=errors,
    )


def _read_file(file_path: Path) -> pd.DataFrame:
    """
    Lee Excel o CSV detectando automáticamente la fila de encabezados.
    Busca la fila que contiene palabras clave como 'cedula', 'nombre', etc.
    en las primeras 10 filas.
    """
    suffix = file_path.suffix.lower()
    try:
        if suffix in (".xlsx", ".xls"):
            df = _read_excel_auto_header(file_path)
        elif suffix == ".csv":
            df = _read_csv_auto_header(file_path)
        else:
            raise ValueError(
                f"Formato no soportado: '{suffix}'. Use .xlsx, .xls o .csv"
            )
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"Error leyendo archivo: {exc}") from exc

    return df


def _read_excel_auto_header(file_path: Path) -> pd.DataFrame:
    """
    Lee Excel buscando la fila de encabezados en las primeras 10 filas.
    Si la fila 0 tiene columnas unnamed, busca más abajo.
    """
    # Leer sin encabezado para inspeccionar
    raw = pd.read_excel(file_path, header=None, dtype=str, nrows=10)

    header_row = _detect_header_row(raw)
    logger.info("Encabezados detectados en fila %d", header_row)

    # Leer de nuevo con el header correcto
    return pd.read_excel(file_path, header=header_row, dtype=str)


def _read_csv_auto_header(file_path: Path) -> pd.DataFrame:
    """Lee CSV buscando la fila de encabezados automáticamente."""
    for encoding in ("utf-8", "latin-1", "utf-8-sig"):
        try:
            raw = pd.read_csv(
                file_path, header=None, dtype=str,
                encoding=encoding, nrows=10
            )
            header_row = _detect_header_row(raw)
            logger.info("Encabezados CSV detectados en fila %d (encoding=%s)", header_row, encoding)
            return pd.read_csv(
                file_path, header=header_row,
                dtype=str, encoding=encoding
            )
        except UnicodeDecodeError:
            continue
    raise ValueError("No se pudo leer el CSV. Guárdalo como UTF-8 o Latin-1.")


def _detect_header_row(raw: pd.DataFrame) -> int:
    """
    Detecta en qué fila están los encabezados buscando palabras clave.
    Retorna el índice de fila (0-based).
    """
    keywords = {
        "cedula", "cdula", "cédula", "cc", "documento", "identificacion",
        "nombre", "apellido", "telefono", "correo", "email",
    }

    import unicodedata

    def normalize(text: str) -> str:
        text = str(text).strip().lower()
        return ''.join(
            c for c in unicodedata.normalize('NFD', text)
            if unicodedata.category(c) != 'Mn'
        )

    for row_idx, row in raw.iterrows():
        row_values = [normalize(v) for v in row.values if pd.notna(v)]
        matches = sum(1 for v in row_values if any(kw in v for kw in keywords))
        if matches >= 1:
            return int(row_idx)

    # Si no encontró ninguna keyword, asumir fila 0
    logger.warning("No se detectaron encabezados con keywords. Usando fila 0.")
    return 0


def _normalize_cedula_column(
    df: pd.DataFrame,
    errors: list[str],
) -> Optional[pd.DataFrame]:
    """
    Busca la columna de cédula por nombre (múltiples variantes) o por contenido.
    Estrategias en orden:
      1. Nombre exacto normalizado (sin tildes, sin espacios)
      2. Nombre que contenga 'cedula', 'cdula' o 'documento'
      3. Columna que tenga mayoría de valores numéricos de 6-10 dígitos
    """
    import unicodedata

    def normalize_col(text: str) -> str:
        """Quita tildes, espacios, puntos y pasa a minúscula."""
        text = str(text).strip().lower()
        text = ''.join(
            c for c in unicodedata.normalize('NFD', text)
            if unicodedata.category(c) != 'Mn'
        )
        return text.replace(" ", "").replace(".", "").replace("_", "")

    # Guardar columnas originales y normalizar para búsqueda
    original_cols = list(df.columns)
    normalized_cols = [normalize_col(c) for c in original_cols]

    logger.debug("Columnas originales: %s", original_cols)
    logger.debug("Columnas normalizadas: %s", normalized_cols)

    # Variantes aceptadas (todas normalizadas: sin tildes, sin espacios)
    CEDULA_ALIASES = {
        "cedula", "cdula", "cc", "documento", "numdoc",
        "numerodocumento", "numerocedula", "nrocedula",
        "cedulaciudadano", "identificacion", "numerodeidentificacion",
        "ceduladeciudadania", "nit",
    }

    found_original = None

    # Estrategia 1: coincidencia exacta normalizada
    for orig, norm in zip(original_cols, normalized_cols):
        if norm in CEDULA_ALIASES:
            found_original = orig
            logger.info("Columna cédula encontrada por nombre exacto: '%s'", orig)
            break

    # Estrategia 2: nombre que contenga la palabra clave
    if not found_original:
        for orig, norm in zip(original_cols, normalized_cols):
            if "cedula" in norm or "cdula" in norm or "documento" in norm:
                found_original = orig
                errors.append(f"Columna '{orig}' interpretada como cédula.")
                logger.info("Columna cédula encontrada por contenido parcial: '%s'", orig)
                break

    # Estrategia 3: buscar columna con valores que parezcan cédulas (numérico 6-10 dígitos)
    if not found_original:
        import re
        cedula_pattern = re.compile(r'^\d{6,10}$')
        best_col = None
        best_score = 0

        for col in original_cols:
            series = df[col].fillna("").astype(str).str.strip()
            # Quitar puntos y espacios para la evaluación
            series_clean = series.str.replace(r'[.\s,]', '', regex=True)
            total = len(series_clean[series_clean != ""])
            if total == 0:
                continue
            matches = series_clean.apply(lambda x: bool(cedula_pattern.match(x))).sum()
            score = matches / total
            if score > best_score and score >= 0.5:
                best_score = score
                best_col = col

        if best_col:
            found_original = best_col
            errors.append(
                f"Columna '{best_col}' detectada automáticamente como cédula "
                f"({best_score:.0%} de valores son numéricos de 6-10 dígitos)."
            )
            logger.info(
                "Columna cédula detectada por contenido numérico: '%s' (score=%.2f)",
                best_col, best_score
            )

    if not found_original:
        available = ", ".join(str(c) for c in original_cols)
        errors.append(
            f"No se encontró columna de cédula. "
            f"Columnas disponibles: {available}. "
            f"Renombra la columna a 'cedula'."
        )
        return None

    # Renombrar a 'cedula' estándar
    df = df.rename(columns={found_original: "cedula"})

    # Limpiar valores: quitar puntos, comas, espacios
    df["cedula"] = (
        df["cedula"]
        .fillna("")
        .astype(str)
        .str.strip()
        .str.replace(r'[.,\s]', '', regex=True)
    )

    return df


def _build_records(
    df: pd.DataFrame,
    job_id: str,
    errors: list[str],
) -> list[Record]:
    """
    Convierte DataFrame en lista de Records con validación individual.
    """
    records: list[Record] = []
    invalid_samples: list[str] = []

    for _, row in df.iterrows():
        cedula_raw = str(row["cedula"]).strip()
        record_id = str(uuid.uuid4())

        if not cedula_raw:
            status = RecordStatus.INVALID
            error_msg = "Cédula vacía"
            invalid_samples.append(f"(vacía en fila {_ + 2})")
        elif not _CEDULA_PATTERN.match(cedula_raw):
            status = RecordStatus.INVALID
            error_msg = (
                f"Formato inválido: '{cedula_raw}' "
                f"(debe tener {get_config().CEDULA_MIN_LENGTH}-"
                f"{get_config().CEDULA_MAX_LENGTH} dígitos numéricos)"
            )
            invalid_samples.append(cedula_raw)
        else:
            status = RecordStatus.PENDING
            error_msg = None

        records.append(
            Record(
                id=record_id,
                job_id=job_id,
                cedula=cedula_raw if cedula_raw else "(vacía)",
                status=status,
                mensaje_error=error_msg,
            )
        )

    if invalid_samples:
        sample = invalid_samples[:5]
        errors.append(
            f"{len(invalid_samples)} cédulas inválidas. "
            f"Ejemplos: {', '.join(sample)}"
        )

    return records
