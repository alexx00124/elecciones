"""
Configuración centralizada del sistema.
Carga variables desde .env y expone un objeto Config inmutable.
"""
from __future__ import annotations

import os
from pathlib import Path
from functools import lru_cache

from dotenv import load_dotenv

# Carga .env desde la raíz del proyecto
_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(_ROOT / ".env")


class Config:
    # --- Rutas base ---
    ROOT_DIR: Path = _ROOT
    DATA_DIR: Path = _ROOT / "data"
    UPLOADS_DIR: Path = DATA_DIR / "uploads"
    SCREENSHOTS_DIR: Path = DATA_DIR / "screenshots"
    EXPORTS_DIR: Path = DATA_DIR / "exports"
    DB_PATH: Path = DATA_DIR / "cedulas.db"
    LOGS_DIR: Path = _ROOT / "logs"

    # --- Servidor ---
    HOST: str = os.getenv("HOST", "127.0.0.1")
    PORT: int = int(os.getenv("PORT", "8000"))

    # --- Target ---
    TARGET_URL: str = os.getenv(
        "TARGET_URL",
        "https://eleccionescolombia.registraduria.gov.co/identificacion",
    )

    # --- Comportamiento del procesador ---
    MAX_RETRIES: int = int(os.getenv("MAX_RETRIES", "3"))
    RETRY_DELAY_SECONDS: float = float(os.getenv("RETRY_DELAY_SECONDS", "5.0"))
    CAPTCHA_TIMEOUT_SECONDS: int = int(os.getenv("CAPTCHA_TIMEOUT_SECONDS", "300"))
    RESULT_TIMEOUT_SECONDS: int = int(os.getenv("RESULT_TIMEOUT_SECONDS", "30"))

    # --- Browser ---
    # "chromium" | "firefox" | "webkit" — usar chrome real con channel="chrome"
    BROWSER_CHANNEL: str = os.getenv("BROWSER_CHANNEL", "chrome")
    BROWSER_HEADLESS: bool = os.getenv("BROWSER_HEADLESS", "false").lower() == "true"

    # --- CAPTCHA solvers ---
    # CapMonster Cloud (recomendado — $0.04/1000, 25x más barato que 2captcha)
    # Obtener en: https://capmonster.cloud
    CAPMONSTER_API_KEY: str = os.getenv("CAPMONSTER_API_KEY", "")

    # 2captcha (fallback — $0.95/1000)
    # Obtener en: https://2captcha.com
    TWOCAPTCHA_API_KEY: str = os.getenv("TWOCAPTCHA_API_KEY", "")

    # --- Validación de cédulas ---
    CEDULA_MIN_LENGTH: int = int(os.getenv("CEDULA_MIN_LENGTH", "6"))
    CEDULA_MAX_LENGTH: int = int(os.getenv("CEDULA_MAX_LENGTH", "10"))

    # --- Seguridad mínima ---
    # No se expone la API a la red pública por defecto (HOST=127.0.0.1)
    # Para múltiples operadores en red local, cambiar a 0.0.0.0 explícitamente
    ALLOW_NETWORK_ACCESS: bool = (
        os.getenv("ALLOW_NETWORK_ACCESS", "false").lower() == "true"
    )

    def __init__(self) -> None:
        """Crea directorios requeridos si no existen."""
        for directory in [
            self.DATA_DIR,
            self.UPLOADS_DIR,
            self.SCREENSHOTS_DIR,
            self.EXPORTS_DIR,
            self.LOGS_DIR,
        ]:
            directory.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_config() -> Config:
    """Singleton de configuración. Usar esta función siempre."""
    return Config()
