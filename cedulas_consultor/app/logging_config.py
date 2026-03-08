"""
Configuración de logging estructurado.
Usa JSON para producción y formato legible para desarrollo.
"""
from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path


LOG_FORMAT_HUMAN = (
    "%(asctime)s | %(levelname)-8s | %(name)-30s | %(message)s"
)
LOG_FORMAT_JSON = (
    '{"time":"%(asctime)s","level":"%(levelname)s",'
    '"logger":"%(name)s","message":"%(message)s"}'
)


def setup_logging(
    log_dir: Path,
    level: int = logging.INFO,
    use_json: bool = False,
) -> None:
    """
    Configura logging a consola y archivo rotativo.

    Args:
        log_dir: Directorio donde se escriben los logs.
        level: Nivel de logging (INFO por defecto).
        use_json: Si True, usa formato JSON estructurado.
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "cedulas_consultor.log"

    fmt = LOG_FORMAT_JSON if use_json else LOG_FORMAT_HUMAN
    formatter = logging.Formatter(fmt, datefmt="%Y-%m-%dT%H:%M:%S")

    # Handler de consola
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    console_handler.setLevel(level)

    # Handler de archivo con rotación (5MB x 5 archivos)
    file_handler = logging.handlers.RotatingFileHandler(
        log_file,
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    file_handler.setLevel(level)

    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    root_logger.handlers.clear()
    root_logger.addHandler(console_handler)
    root_logger.addHandler(file_handler)

    # Silenciar loggers ruidosos de librerías externas
    logging.getLogger("playwright").setLevel(logging.WARNING)
    logging.getLogger("asyncio").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
