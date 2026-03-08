"""
Exportación de resultados a Excel y CSV.

Usa openpyxl para Excel con formato profesional:
- Encabezados con color
- Anchos de columna automáticos
- Filtros habilitados
- Columna de estado con colores por valor

Para CSV: encoding UTF-8 con BOM para compatibilidad con Excel en Windows.
"""
from __future__ import annotations

import csv
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.persistence.dao import RecordDAO
from app.persistence.models import RecordStatus

logger = logging.getLogger(__name__)

# Columnas del reporte en orden
REPORT_COLUMNS = [
    ("cedula",           "Cédula"),
    ("status",           "Estado"),
    ("puesto_votacion",  "Puesto de Votación"),
    ("mesa",             "Mesa"),
    ("zona",             "Zona"),
    ("departamento",     "Departamento"),
    ("municipio",        "Municipio"),
    ("localidad",        "Localidad"),
    ("codigo_localidad", "Código Localidad"),
    ("direccion",        "Dirección"),
    ("nombre",           "Nombre"),
    ("attempt",          "Intentos"),
    ("consulted_at",     "Fecha Consulta"),
    ("mensaje_error",    "Mensaje / Error"),
    ("screenshot_path",  "Ruta Screenshot"),
]

# Colores de estado para Excel
STATUS_COLORS = {
    RecordStatus.DONE.value: "C6EFCE",       # Verde claro
    RecordStatus.ERROR.value: "FFC7CE",       # Rojo claro
    RecordStatus.INVALID.value: "FFEB9C",     # Amarillo
    RecordStatus.PENDING.value: "FFFFFF",      # Blanco
    RecordStatus.RETRY.value: "DDEBF7",       # Azul claro
    RecordStatus.PROCESSING.value: "E2EFDA",  # Verde muy claro
    RecordStatus.CAPTCHA_PENDING.value: "FCE4D6",  # Naranja claro
}

HEADER_FILL = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
HEADER_FONT = Font(bold=True, color="FFFFFF", size=11)


def export_to_excel(
    job_id: str,
    record_dao: RecordDAO,
    output_dir: Path,
    filename: Optional[str] = None,
) -> Path:
    """
    Exporta todos los records de un job a un archivo Excel formateado.

    Args:
        job_id: ID del job a exportar.
        record_dao: DAO para acceder a los records.
        output_dir: Directorio donde guardar el archivo.
        filename: Nombre de archivo (sin extensión). Se genera automáticamente si None.

    Returns:
        Path del archivo generado.
    """
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    fname = filename or f"resultados_{job_id[:8]}_{timestamp}"
    output_path = output_dir / f"{fname}.xlsx"

    logger.info("Generando Excel para job %s -> %s", job_id, output_path)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Resultados"

    # Escribir encabezados
    header_labels = [label for _, label in REPORT_COLUMNS]
    ws.append(header_labels)
    _format_header_row(ws)

    # Escribir datos (paginado para no cargar todo en memoria)
    batch_size = 200
    offset = 0
    row_idx = 2

    while True:
        records = record_dao.list_by_job(job_id, limit=batch_size, offset=offset)
        if not records:
            break

        for record in records:
            record_dict = record.to_dict()
            row_data = [
                _format_value(record_dict.get(field))
                for field, _ in REPORT_COLUMNS
            ]
            ws.append(row_data)

            # Colorear fila según estado
            status_val = record_dict.get("status", "")
            fill_color = STATUS_COLORS.get(status_val, "FFFFFF")
            fill = PatternFill(start_color=fill_color, end_color=fill_color, fill_type="solid")
            for col_idx in range(1, len(REPORT_COLUMNS) + 1):
                ws.cell(row=row_idx, column=col_idx).fill = fill

            row_idx += 1

        offset += batch_size

    # Ajustar anchos de columna
    _auto_fit_columns(ws)

    # Habilitar filtros
    ws.auto_filter.ref = ws.dimensions

    # Congelar primera fila
    ws.freeze_panes = "A2"

    wb.save(str(output_path))
    logger.info("Excel generado: %s (%d filas de datos)", output_path, row_idx - 2)
    return output_path


def export_to_csv(
    job_id: str,
    record_dao: RecordDAO,
    output_dir: Path,
    filename: Optional[str] = None,
) -> Path:
    """
    Exporta todos los records de un job a CSV (UTF-8 BOM para Excel en Windows).
    """
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    fname = filename or f"resultados_{job_id[:8]}_{timestamp}"
    output_path = output_dir / f"{fname}.csv"

    logger.info("Generando CSV para job %s -> %s", job_id, output_path)

    with open(output_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f, delimiter=",", quotechar='"', quoting=csv.QUOTE_MINIMAL)

        # Encabezados
        writer.writerow([label for _, label in REPORT_COLUMNS])

        # Datos paginados
        batch_size = 200
        offset = 0
        total = 0

        while True:
            records = record_dao.list_by_job(job_id, limit=batch_size, offset=offset)
            if not records:
                break
            for record in records:
                record_dict = record.to_dict()
                writer.writerow([
                    _format_value(record_dict.get(field))
                    for field, _ in REPORT_COLUMNS
                ])
                total += 1
            offset += batch_size

    logger.info("CSV generado: %s (%d filas)", output_path, total)
    return output_path


def _format_header_row(ws: openpyxl.worksheet.worksheet.Worksheet) -> None:
    """Aplica formato al encabezado."""
    for cell in ws[1]:
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center")


def _auto_fit_columns(ws: openpyxl.worksheet.worksheet.Worksheet) -> None:
    """Ajusta el ancho de columnas basado en el contenido."""
    MIN_WIDTH = 10
    MAX_WIDTH = 50

    for col_idx, (_, label) in enumerate(REPORT_COLUMNS, start=1):
        col_letter = get_column_letter(col_idx)
        max_len = len(label)

        for row in ws.iter_rows(min_col=col_idx, max_col=col_idx, min_row=2):
            for cell in row:
                if cell.value:
                    max_len = max(max_len, len(str(cell.value)))

        adjusted = min(max(max_len + 2, MIN_WIDTH), MAX_WIDTH)
        ws.column_dimensions[col_letter].width = adjusted


def _format_value(value) -> str:
    """Convierte un valor a string para exportación."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)
