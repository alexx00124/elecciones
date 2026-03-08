"""
Cliente HTTP directo a la API REST de la Registraduria.

DESCUBRIMIENTO CLAVE (verificado 2026-03-08):
  - El token reCAPTCHA va en Authorization: Bearer <token>  (NO en el body)
  - El body tiene campos fijos: identification, identification_type, election_code, platform, module
  - No hay cookies de sesion requeridas
  - El servidor bloquea IPs no colombianas (geoblocking) y conexiones desde WSL/Linux
  - La solucion: correr desde Windows (IP colombiana) con urllib

URL:
    POST https://apiweb-eleccionescolombia.infovotantes.com/api/v1/citizen/get-information

Headers requeridos:
    Authorization: Bearer <token_recaptcha>
    Content-Type: application/json
    Origin: https://eleccionescolombia.registraduria.gov.co

Body:
    {
      "identification": "1033097363",
      "identification_type": "CC",
      "election_code": "congreso",
      "platform": "web",
      "module": "polling_place"
    }
"""
from __future__ import annotations

import asyncio
import json
import logging
import ssl
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

from app.config import get_config

logger = logging.getLogger(__name__)
config = get_config()

API_URL = "https://apiweb-eleccionescolombia.infovotantes.com/api/v1/citizen/get-information"
RECAPTCHA_SITE_KEY = "6Lc9DmgrAAAAAJAjWVhjDy1KSgqzqJikY5z7I9SV"
RECAPTCHA_PAGE_URL = "https://eleccionescolombia.registraduria.gov.co/identificacion"
HEADERS_FILE = config.DATA_DIR / "captured_headers.json"

# Headers fijos — no cambian entre consultas
BASE_HEADERS = {
    "accept": "application/json, text/plain, */*",
    "accept-language": "es-419,es;q=0.5",
    "content-type": "application/json",
    "origin": "https://eleccionescolombia.registraduria.gov.co",
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "cross-site",
    "user-agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/145.0.0.0 Safari/537.36"
    ),
}

# Body fijo — solo cambia "identification" por cedula
BODY_TEMPLATE = {
    "identification_type": "CC",
    "election_code": "congreso",
    "platform": "web",
    "module": "polling_place",
}


class DirectAPIClient:
    """
    Llama la API de la Registraduria directamente via HTTP.
    Sin browser, sin Playwright, sin Chrome.

    Requiere correr desde Windows (IP colombiana) — el servidor
    bloquea IPs de otros paises y de WSL/Linux.
    """

    def __init__(self) -> None:
        self._headers_loaded = False
        self._extra_headers: dict = {}

    async def start(self) -> None:
        self._load_extra_headers()
        logger.info("[API] Cliente HTTP directo listo.")

    async def stop(self) -> None:
        logger.info("[API] Cliente HTTP cerrado.")

    def _load_extra_headers(self) -> None:
        """Carga headers adicionales si existen (sec-ch-ua, etc.)."""
        if HEADERS_FILE.exists():
            try:
                with open(HEADERS_FILE, encoding="utf-8") as f:
                    data = json.load(f)
                captured = data.get("request", {}).get("headers", {})
                # Solo tomar headers de "huellas" del browser (no authorization ni cookies)
                for k in ("sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform", "sec-gpc", "priority"):
                    if k in captured:
                        self._extra_headers[k] = captured[k]
                self._headers_loaded = True
                logger.info("[API] Headers extra cargados: %s", list(self._extra_headers.keys()))
            except Exception as exc:
                logger.warning("[API] No se pudo cargar headers extra: %s", exc)

    async def _solve_recaptcha(self) -> Optional[str]:
        """Resuelve reCAPTCHA v2 via CapMonster. Retorna el token Bearer."""
        if not config.CAPMONSTER_API_KEY:
            logger.warning("[API] Sin CAPMONSTER_API_KEY.")
            return None

        from capmonster_python import CapmonsterClient, RecaptchaV2Task  # type: ignore

        client = CapmonsterClient(api_key=config.CAPMONSTER_API_KEY)
        task = RecaptchaV2Task(
            websiteURL=RECAPTCHA_PAGE_URL,
            websiteKey=RECAPTCHA_SITE_KEY,
        )
        try:
            logger.info("[API] Resolviendo reCAPTCHA con CapMonster...")
            task_id = await client.create_task_async(task)
            result = await client.join_task_result_async(task_id)
            token = result.get("gRecaptchaResponse") if result else None
            if token:
                logger.info("[API] Token recibido (%d chars).", len(token))
            return token
        except Exception as exc:
            logger.error("[API] Error CapMonster: %s", exc)
            return None

    async def query_cedula(self, cedula: str) -> dict:
        """
        Consulta una cedula. Retorna el JSON de la API o dict con _error_status.
        """
        # 1. Resolver CAPTCHA — el token va en Authorization: Bearer
        token = await self._solve_recaptcha()
        if not token:
            return {"_error_status": 0, "_error": "No se pudo resolver el CAPTCHA"}

        # 2. Construir headers con Bearer token
        headers = dict(BASE_HEADERS)
        headers.update(self._extra_headers)
        headers["authorization"] = f"Bearer {token}"

        # 3. Body con la cedula
        payload = dict(BODY_TEMPLATE)
        payload["identification"] = cedula

        logger.info("[API] Consultando cedula %s...", cedula)

        # 4. POST via urllib en executor (no bloquea el event loop)
        loop = asyncio.get_event_loop()
        try:
            status, body = await loop.run_in_executor(
                None,
                lambda: _do_post(API_URL, payload, headers),
            )
        except Exception as exc:
            logger.error("[API] Error de red para cedula %s: %s", cedula, exc)
            return {"_error_status": 0, "_error": str(exc)}

        logger.info("[API] Status %d para cedula %s", status, cedula)

        if status in (401, 403):
            logger.error("[API] Acceso denegado (status %d).", status)
            return {
                "_error_status": status,
                "_error": f"Acceso denegado (status {status}). Verifica IP colombiana.",
            }

        if not isinstance(body, dict):
            return {"_error_status": status, "_error": f"Respuesta no-JSON: {str(body)[:200]}"}

        if status != 200:
            return {"_error_status": status, "_body": body}

        logger.info("[API] OK: %s", str(body)[:200])
        return body

    @property
    def headers_loaded(self) -> bool:
        return self._headers_loaded


def _do_post(url: str, payload: dict, headers: dict) -> tuple[int, object]:
    """POST sincrono con urllib. Se ejecuta en thread executor."""
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=30, context=ctx) as resp:
            raw = resp.read().decode("utf-8")
            try:
                return resp.status, json.loads(raw)
            except Exception:
                return resp.status, raw
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, raw
    except Exception as exc:
        raise exc
