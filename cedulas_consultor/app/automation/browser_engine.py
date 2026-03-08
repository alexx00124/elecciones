"""
Motor de automatización con Playwright.

Responsabilidades ÚNICAS de este módulo:
- Abrir y mantener el browser
- Navegar a la página de consulta
- Llenar el campo de cédula
- Detectar el reCAPTCHA y DETENERSE
- Esperar señal externa de que el humano resolvió el CAPTCHA
- Interceptar la respuesta JSON de la API REST de la Registraduría
- Navegar al siguiente registro (limpiando el formulario)
- Capturar screenshots
- Retornar el JSON del resultado (NO el HTML del DOM)

NO hace lógica de negocio, NO escribe en la DB, NO valida datos.

PUNTOS FRÁGILES (sin suavizar):
1. Los selectores del formulario son inferidos. Si la página React cambia
   su estructura, FALLARÁN. Hay que actualizarlos manualmente inspeccionando
   el DOM en DevTools.
2. Playwright con Chromium puede ser marcado como bot. Se usa Chrome real
   (channel="chrome") para minimizar esto, pero no es garantía.
3. El reCAPTCHA puede ser v2 visible o v3 invisible. Este código asume v2.
   Si la Registraduría cambia a v3, el flujo de detección cambia.
4. El resultado viene de la API REST (interceptado con page.on('response')),
   NO del DOM. URL de la API:
   POST https://apiweb-eleccionescolombia.infovotantes.com/api/v1/citizen/get-information
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

from playwright.async_api import (
    Browser,
    BrowserContext,
    Page,
    Playwright,
    Response,
    TimeoutError as PlaywrightTimeout,
    async_playwright,
)

from app.config import get_config

logger = logging.getLogger(__name__)
config = get_config()

# --- Selectores de la página de la Registraduría ---
# ATENCIÓN: Estos selectores son los más probables basados en la estructura
# típica de aplicaciones React de la RNEC. DEBEN verificarse contra el DOM real
# la primera vez que se ejecute el sistema y actualizarse si es necesario.

# Selector del campo de input de cédula
# Verificado contra el DOM real: placeholder="Ej: 12345678"
SELECTOR_INPUT_CEDULA = (
    "input[placeholder='Ej: 12345678'], "
    "input[placeholder*='12345678'], "
    "input[placeholder*='édula'], "
    "input[placeholder*='edula'], "
    "input[placeholder*='ocumento'], "
    "input[type='text']"
)

# Selector del botón de consultar/buscar
# La página usa un botón de tipo submit dentro del formulario
SELECTOR_BTN_CONSULTAR = (
    "button[type='submit'], "
    "button:has-text('Consultar'), "
    "button:has-text('Buscar'), "
    "button:has-text('Verificar'), "
    "button:has-text('Ver'), "
    "input[type='submit']"
)

# Selector del iframe de reCAPTCHA — es la señal para detener y esperar al humano
SELECTOR_RECAPTCHA_IFRAME = "iframe[src*='recaptcha'], iframe[title*='reCAPTCHA']"

# Selector del contenedor de resultado
# Verificado: la página usa div con clase shadow-custom-card
SELECTOR_RESULTADO = (
    "div.shadow-custom-card, "
    "[class*='shadow-custom'], "
    "div[class*='rounded-2xl'], "
    "[data-testid='resultado-consulta'], "
    ".resultado-consulta, "
    ".result-container"
)

# Selector para detectar que NO hubo resultado
SELECTOR_NO_RESULTADO = (
    "[data-testid='sin-resultado'], "
    ".no-result, "
    ".alert-warning, "
    ".not-found, "
    "div:has-text('no se encontró'), "
    "div:has-text('No encontrado')"
)

# Token de reCAPTCHA — para verificar si ya fue resuelto
SELECTOR_RECAPTCHA_RESPONSE = "textarea[name='g-recaptcha-response']"


class BrowserSession:
    """
    Encapsula una sesión de browser para UN operador.
    Cada operador tiene su propia instancia de BrowserSession.
    """

    # URL parcial de la API REST que retorna el resultado (usada para filtrar respuestas)
    API_RESULT_URL_FRAGMENT = "api/v1/citizen/get-information"

    def __init__(self, operator_id: str) -> None:
        self.operator_id = operator_id
        self._playwright: Optional[Playwright] = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._page: Optional[Page] = None
        self._is_open = False
        # Evento que el orquestador activa cuando el operador dice "continuar"
        self._captcha_resolved_event: asyncio.Event = asyncio.Event()
        # JSON capturado de la API REST; se resetea en cada run_query
        self._api_response_json: Optional[dict] = None
        self._api_response_event: asyncio.Event = asyncio.Event()

    async def start(self) -> None:
        """Inicia el browser y registra el listener de respuestas API."""
        logger.info("[Op:%s] Iniciando browser...", self.operator_id)
        self._playwright = await async_playwright().start()

        # IMPORTANTE: Se usa Chromium empaquetado de Playwright (NO Chrome real).
        # Chrome real lanza su propio proceso de red que Playwright NO puede interceptar,
        # por lo que page.on("response") no funciona con channel="chrome".
        # Chromium empaquetado enruta TODO el tráfico a través del proxy de Playwright.
        self._browser = await self._playwright.chromium.launch(
            headless=config.BROWSER_HEADLESS,
            args=[
                "--start-maximized",
                "--disable-blink-features=AutomationControlled",
                # Deshabilitar service workers que puedan interceptar las requests
                # antes de que Playwright las vea
                "--disable-features=ServiceWorker",
            ],
        )
        logger.info("[Op:%s] Usando Chromium empaquetado de Playwright.", self.operator_id)

        self._context = await self._browser.new_context(
            viewport=None,
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
        )
        self._page = await self._context.new_page()

        # Interceptar respuestas a nivel de contexto (captura workers también)
        self._context.on("response", self._on_response)

        self._is_open = True
        logger.info("[Op:%s] Browser listo con interceptor de API activado.", self.operator_id)

    async def _on_response(self, response: Response) -> None:
        """
        Handler de respuestas HTTP. Captura la respuesta de la API REST
        de la Registraduría y almacena el JSON.

        Llamado automáticamente por Playwright en cada respuesta de red.
        """
        # Log de diagnóstico AMPLIADO: todas las URLs de red (no solo dominios conocidos)
        # Esto nos permite ver si la llamada llega con una URL inesperada
        url = response.url
        if not any(ext in url for ext in (".js", ".css", ".png", ".svg", ".webp", ".ttf", ".woff", ".ico")):
            logger.info(
                "[Op:%s] RED: status=%d url=%s",
                self.operator_id, response.status, url,
            )

        if self.API_RESULT_URL_FRAGMENT not in url:
            return

        logger.info(
            "[Op:%s] Respuesta API interceptada: %s (status=%d)",
            self.operator_id, response.url, response.status,
        )

        try:
            # Leer el body como bytes primero (más confiable que .json() directo)
            body_bytes = await response.body()
            import json as _json
            body = _json.loads(body_bytes.decode("utf-8"))

            if response.status == 200:
                self._api_response_json = body
                logger.info(
                    "[Op:%s] JSON de API capturado: %s",
                    self.operator_id, str(body)[:400],
                )
            else:
                # La API retornó error (ej. 404 = cédula no encontrada)
                self._api_response_json = {"_error_status": response.status, "_body": body}
                logger.warning(
                    "[Op:%s] API retornó status %d: %s",
                    self.operator_id, response.status, str(body)[:200],
                )
        except Exception as exc:
            logger.error(
                "[Op:%s] ERROR leyendo body de la API: %s", self.operator_id, exc
            )
            self._api_response_json = {"_parse_error": str(exc)}
        finally:
            # Señalar que ya llegó una respuesta de la API (éxito o error)
            self._api_response_event.set()

    async def stop(self) -> None:
        """Cierra el browser limpiamente."""
        if self._browser:
            await self._browser.close()
        if self._playwright:
            await self._playwright.stop()
        self._is_open = False
        logger.info("[Op:%s] Browser cerrado.", self.operator_id)

    async def navigate_to_query_page(self) -> None:
        """Navega a la URL de consulta oficial."""
        if not self._page:
            raise RuntimeError("Browser no iniciado. Llamar start() primero.")

        logger.info("[Op:%s] Navegando a %s", self.operator_id, config.TARGET_URL)
        await self._page.goto(config.TARGET_URL, wait_until="networkidle", timeout=30000)
        logger.info("[Op:%s] Página cargada.", self.operator_id)

    async def run_query(
        self,
        cedula: str,
        record_id: str,
        screenshots_dir: Path,
        on_captcha_ready: Optional[callable] = None,
    ) -> "QueryExecutionResult":
        """
        Ejecuta una consulta completa para una cédula.

        Flujo:
        1. Resetear estado de API anterior
        2. Limpiar formulario y llenar cédula
        3. Detectar reCAPTCHA → PAUSAR y notificar al operador
        4. Esperar evento de resolución (del operador en la UI)
        5. Hacer submit del formulario
        6. Esperar respuesta JSON de la API REST (interceptada)
        7. Tomar screenshot de evidencia
        8. Retornar el JSON capturado

        Args:
            cedula: Número de cédula a consultar.
            record_id: ID del registro (para nombre de screenshot).
            screenshots_dir: Directorio donde guardar screenshots.
            on_captcha_ready: Callback async llamado cuando el CAPTCHA aparece.
        """
        if not self._page:
            raise RuntimeError("Browser no iniciado.")

        # Resetear estado de consulta anterior
        self._captcha_resolved_event.clear()
        self._api_response_json = None
        self._api_response_event.clear()
        screenshot_path: Optional[Path] = None

        try:
            # Paso 1: Limpiar y llenar formulario
            await self._fill_cedula_field(cedula)

            # Paso 2: Notificar que hay CAPTCHA (para que la UI muestre el aviso)
            # pero NO esperar señal manual — el sistema espera la respuesta de la API
            # directamente. El operador solo necesita: resolver CAPTCHA → clic Consultar.
            has_captcha = await self._detect_recaptcha()
            if has_captcha:
                logger.info(
                    "[Op:%s] reCAPTCHA detectado para cédula %s. "
                    "El operador debe resolverlo y hacer clic en Consultar en el browser.",
                    self.operator_id, cedula,
                )
                if on_captcha_ready:
                    await on_captcha_ready()
                # NO esperamos señal manual — esperamos directamente la API

            # Paso 3: Esperar la respuesta JSON de la API REST.
            # Timeout = CAPTCHA_TIMEOUT_SECONDS (300s por defecto) para dar tiempo
            # al operador de resolver el CAPTCHA y hacer clic en Consultar.
            api_json = await self._wait_for_api_response()

            # Paso 5: Screenshot de evidencia
            screenshot_path = await self._take_screenshot(record_id, screenshots_dir)

            if api_json is None:
                return QueryExecutionResult(
                    success=False,
                    error_message="Timeout: no se recibió respuesta de la API REST",
                    screenshot_path=screenshot_path,
                )

            return QueryExecutionResult(
                success=True,
                api_json=api_json,
                screenshot_path=screenshot_path,
            )

        except PlaywrightTimeout as exc:
            logger.error(
                "[Op:%s] Timeout en cédula %s: %s", self.operator_id, cedula, exc
            )
            screenshot_path = await self._take_screenshot(
                f"{record_id}_error", screenshots_dir, force=True
            )
            return QueryExecutionResult(
                success=False,
                error_message=f"Timeout: {exc}",
                screenshot_path=screenshot_path,
            )
        except Exception as exc:
            logger.exception(
                "[Op:%s] Error inesperado en cédula %s", self.operator_id, cedula
            )
            screenshot_path = await self._take_screenshot(
                f"{record_id}_error", screenshots_dir, force=True
            )
            return QueryExecutionResult(
                success=False,
                error_message=str(exc),
                screenshot_path=screenshot_path,
            )

    def signal_captcha_resolved(self) -> None:
        """
        El operador llama a esto (vía API) cuando resolvió el CAPTCHA.
        Desbloquea el flujo de automatización.
        """
        logger.info("[Op:%s] Señal de CAPTCHA resuelto recibida.", self.operator_id)
        self._captcha_resolved_event.set()

    async def _fill_cedula_field(self, cedula: str) -> None:
        """Limpia y llena el campo de cédula."""
        # Navegar si la página ya no está en la URL correcta (por recargas, etc.)
        current_url = self._page.url
        if not current_url.startswith(config.TARGET_URL.split("?")[0]):
            await self.navigate_to_query_page()

        # Esperar que el input esté disponible
        await self._page.wait_for_selector(
            SELECTOR_INPUT_CEDULA,
            state="visible",
            timeout=15000,
        )

        # Limpiar el campo completamente antes de llenar
        await self._page.fill(SELECTOR_INPUT_CEDULA, "")
        await asyncio.sleep(0.3)  # Pequeña pausa para que React procese el clear

        # Escribir la cédula con velocidad humana simulada
        await self._page.type(SELECTOR_INPUT_CEDULA, cedula, delay=80)
        logger.debug("[Op:%s] Cédula %s ingresada.", self.operator_id, cedula)

    async def _detect_recaptcha(self) -> bool:
        """Detecta si hay un iframe de reCAPTCHA visible en la página."""
        try:
            element = await self._page.query_selector(SELECTOR_RECAPTCHA_IFRAME)
            return element is not None
        except Exception:
            return False

    async def _wait_for_captcha_resolution(self) -> bool:
        """
        Espera a que el operador resuelva el CAPTCHA.
        El timeout es configurable (CAPTCHA_TIMEOUT_SECONDS).

        Retorna True si se resolvió, False si hubo timeout.
        """
        try:
            await asyncio.wait_for(
                self._captcha_resolved_event.wait(),
                timeout=config.CAPTCHA_TIMEOUT_SECONDS,
            )
            return True
        except asyncio.TimeoutError:
            logger.warning(
                "[Op:%s] Timeout esperando resolución de CAPTCHA (%ds)",
                self.operator_id, config.CAPTCHA_TIMEOUT_SECONDS,
            )
            return False

    async def _submit_form(self) -> None:
        """
        Hace clic en el botón de consulta.
        Si el botón no existe (el operador ya lo hizo al resolver el captcha),
        simplemente continúa.
        """
        try:
            btn = await self._page.query_selector(SELECTOR_BTN_CONSULTAR)
            if btn:
                is_visible = await btn.is_visible()
                is_enabled = await btn.is_enabled()
                if is_visible and is_enabled:
                    await btn.click()
                    logger.debug("[Op:%s] Formulario enviado.", self.operator_id)
        except Exception as exc:
            # No es crítico — el operador puede haber ya enviado el formulario
            logger.debug(
                "[Op:%s] No se pudo clicar submit (puede ser normal): %s",
                self.operator_id, exc,
            )

    async def _wait_for_api_response(self) -> Optional[dict]:
        """
        Espera a que el interceptor capture la respuesta JSON de la API REST.

        Usa CAPTCHA_TIMEOUT_SECONDS como timeout (default 300s) para dar tiempo
        al operador de resolver el CAPTCHA y hacer clic en Consultar.
        Retorna inmediatamente si el evento ya está seteado.
        """
        timeout = config.CAPTCHA_TIMEOUT_SECONDS
        logger.info(
            "[Op:%s] Esperando respuesta de API REST (timeout=%ds) — "
            "resuelve el CAPTCHA y haz clic en Consultar en el browser...",
            self.operator_id, timeout,
        )
        try:
            await asyncio.wait_for(
                self._api_response_event.wait(),
                timeout=timeout,
            )
            logger.info(
                "[Op:%s] Respuesta API recibida: %s",
                self.operator_id, str(self._api_response_json)[:200],
            )
            return self._api_response_json
        except asyncio.TimeoutError:
            logger.warning(
                "[Op:%s] Timeout (%ds) esperando respuesta de la API REST.",
                self.operator_id, timeout,
            )
            return None

    async def _take_screenshot(
        self,
        record_id: str,
        screenshots_dir: Path,
        force: bool = False,
    ) -> Optional[Path]:
        """Toma un screenshot de la página actual."""
        if not self._page:
            return None

        try:
            timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
            filename = f"{record_id}_{timestamp}.png"
            filepath = screenshots_dir / filename

            await self._page.screenshot(path=str(filepath), full_page=True)
            logger.debug("[Op:%s] Screenshot guardado: %s", self.operator_id, filepath)
            return filepath
        except Exception as exc:
            logger.warning("[Op:%s] No se pudo tomar screenshot: %s", self.operator_id, exc)
            return None

    async def reset_for_next_query(self) -> None:
        """
        Prepara el browser para la siguiente consulta.
        Navega de vuelta a la página inicial limpiando el estado.
        """
        try:
            await self.navigate_to_query_page()
            # Esperar que la página esté lista
            await self._page.wait_for_load_state("networkidle", timeout=15000)
        except Exception as exc:
            logger.warning(
                "[Op:%s] Error al resetear página: %s. Intentando recarga completa.",
                self.operator_id, exc,
            )
            await self._page.reload(wait_until="networkidle")

    @property
    def is_open(self) -> bool:
        return self._is_open


class QueryExecutionResult:
    """Resultado de ejecutar una consulta en el browser."""
    def __init__(
        self,
        success: bool,
        api_json: Optional[dict] = None,
        screenshot_path: Optional[Path] = None,
        error_message: Optional[str] = None,
        timed_out: bool = False,
    ) -> None:
        self.success = success
        self.api_json = api_json
        self.screenshot_path = screenshot_path
        self.error_message = error_message
        self.timed_out = timed_out
