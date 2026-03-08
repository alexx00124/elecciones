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
from playwright_stealth import Stealth  # type: ignore[import]

from app.config import get_config

# Clave del reCAPTCHA v2 de la Registraduría (obtenida inspeccionando el DOM)
RECAPTCHA_SITE_KEY = "6Lc9DmgrAAAAAJAjWVhjDy1KSgqzqJikY5z7I9SV"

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

    # Ruta al perfil real de Chrome en Windows (accesible desde WSL via /mnt/c)
    CHROME_USER_DATA = "/mnt/c/Users/David/AppData/Local/Google/Chrome/User Data"

    # Puerto CDP de Chrome en Windows (accesible desde WSL via IP del host)
    CDP_WINDOWS_URLS = [
        "http://localhost:9222",       # Si se corre desde Windows directamente
        "http://172.26.48.1:9222",     # IP típica del host Windows desde WSL
        "http://host.docker.internal:9222",
    ]

    async def _launch_chrome_with_cdp(self) -> None:
        """
        Lanza Chrome en Windows con --remote-debugging-port=9222
        usando cmd.exe desde WSL. Mata el Chrome existente primero.
        """
        import subprocess
        chrome_path = r"/mnt/c/Program Files/Google/Chrome/Application/chrome.exe"
        user_data = r"/mnt/c/Users/David/AppData/Local/Google/Chrome/User Data"
        try:
            # Matar Chrome existente
            subprocess.run(["cmd.exe", "/c", "taskkill /F /IM chrome.exe"], capture_output=True)
            await asyncio.sleep(2)
            # Lanzar Chrome con debugging
            subprocess.Popen([
                chrome_path,
                "--remote-debugging-port=9222",
                f"--user-data-dir={user_data}",
                "--no-first-run",
            ])
            await asyncio.sleep(4)
            logger.info("[Op:%s] Chrome lanzado con --remote-debugging-port=9222.", self.operator_id)
        except Exception as exc:
            logger.warning("[Op:%s] No se pudo lanzar Chrome: %s", self.operator_id, exc)

    async def _try_connect_cdp(self) -> bool:
        """
        Intenta conectar a Chrome real vía CDP (puerto 9222).
        Si Chrome no está corriendo, lo lanza automáticamente.
        Retorna True si la conexión fue exitosa.
        """
        import urllib.request

        # Detectar la IP del host Windows desde WSL dinámicamente
        try:
            import subprocess
            result = subprocess.run(
                ["ip", "route", "show", "default"],
                capture_output=True, text=True,
            )
            host_ip = result.stdout.split("via")[1].strip().split()[0]
        except Exception:
            host_ip = "172.26.48.1"

        cdp_urls = [
            "http://localhost:9222",
            f"http://{host_ip}:9222",
        ]

        for cdp_url in cdp_urls:
            try:
                urllib.request.urlopen(f"{cdp_url}/json/version", timeout=2)
                browser = await self._playwright.chromium.connect_over_cdp(cdp_url)
                self._context = browser.contexts[0] if browser.contexts else await browser.new_context()
                logger.info("[Op:%s] Conectado a Chrome real via CDP (%s).", self.operator_id, cdp_url)
                return True
            except Exception:
                continue

        # Chrome no está disponible — lanzarlo y reintentar
        logger.info("[Op:%s] Chrome CDP no disponible. Lanzando Chrome...", self.operator_id)
        await self._launch_chrome_with_cdp()

        for cdp_url in cdp_urls:
            try:
                urllib.request.urlopen(f"{cdp_url}/json/version", timeout=2)
                browser = await self._playwright.chromium.connect_over_cdp(cdp_url)
                self._context = browser.contexts[0] if browser.contexts else await browser.new_context()
                logger.info("[Op:%s] Conectado a Chrome tras lanzarlo (%s).", self.operator_id, cdp_url)
                return True
            except Exception:
                continue

        return False

    async def start(self) -> None:
        """
        Inicia el browser. Estrategia en cascada:
        1. CDP — conectar a Chrome real ya abierto con --remote-debugging-port=9222
           (sin --enable-automation, el sitio no bloquea el acceso)
        2. launch_persistent_context — Chrome con perfil real (requiere Chrome cerrado)
        3. Chromium empaquetado — último recurso (puede ser bloqueado por el sitio)
        """
        logger.info("[Op:%s] Iniciando browser...", self.operator_id)
        self._playwright = await async_playwright().start()

        # Estrategia 1: CDP (Chrome real ya abierto con debugging port)
        try:
            connected = await self._try_connect_cdp()
            if connected:
                logger.info("[Op:%s] Chrome real via CDP listo.", self.operator_id)
        except Exception as exc:
            logger.debug("[Op:%s] CDP no disponible: %s", self.operator_id, exc)
            connected = False

        if not connected:
            # Estrategia 2: launch_persistent_context con perfil real
            try:
                self._context = await self._playwright.chromium.launch_persistent_context(
                    user_data_dir=self.CHROME_USER_DATA,
                    channel="chrome",
                    headless=config.BROWSER_HEADLESS,
                    args=[
                        "--start-maximized",
                        "--disable-blink-features=AutomationControlled",
                        "--disable-features=ServiceWorker",
                    ],
                    no_viewport=True,
                )
                logger.info("[Op:%s] Chrome lanzado con perfil real.", self.operator_id)
                connected = True
            except Exception as exc:
                logger.warning(
                    "[Op:%s] Perfil real no disponible (%s). Usando Chromium.", self.operator_id, exc
                )

        if not connected:
            # Estrategia 3: Chromium empaquetado
            browser = await self._playwright.chromium.launch(
                headless=config.BROWSER_HEADLESS,
                args=[
                    "--start-maximized",
                    "--disable-blink-features=AutomationControlled",
                ],
            )
            self._context = await browser.new_context(
                viewport=None,
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
            )
            logger.info("[Op:%s] Chromium empaquetado iniciado.", self.operator_id)

        # Obtener página activa o abrir una nueva
        pages = self._context.pages
        self._page = pages[0] if pages else await self._context.new_page()

        # Stealth
        await Stealth().apply_stealth_async(self._page)
        logger.info("[Op:%s] Stealth aplicado.", self.operator_id)

        # Interceptor de respuestas API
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
        if self._context:
            await self._context.close()
        if self._playwright:
            await self._playwright.stop()
        self._is_open = False
        logger.info("[Op:%s] Browser cerrado.", self.operator_id)

    async def navigate_to_query_page(self) -> None:
        """
        Navega a la URL de consulta oficial.
        Si el sitio redirige a /Home (anti-bot), reintenta hasta 3 veces
        con una pausa entre intentos para que las cookies se estabilicen.
        """
        if not self._page:
            raise RuntimeError("Browser no iniciado. Llamar start() primero.")

        target = config.TARGET_URL
        for attempt in range(1, 4):
            logger.info("[Op:%s] Navegando a %s (intento %d/3)", self.operator_id, target, attempt)
            await self._page.goto(target, wait_until="networkidle", timeout=30000)

            current = self._page.url
            # Si el sitio redirigió a /Home, navegar de vuelta a /identificacion
            if "/Home" in current or "/home" in current:
                logger.warning(
                    "[Op:%s] Redirigido a %s — reintentando en 2s...",
                    self.operator_id, current,
                )
                await asyncio.sleep(2)
                continue

            # Verificar que el formulario está presente
            try:
                await self._page.wait_for_selector(
                    SELECTOR_INPUT_CEDULA, state="visible", timeout=5000
                )
                logger.info("[Op:%s] Página de consulta cargada correctamente.", self.operator_id)
                return
            except Exception:
                logger.warning(
                    "[Op:%s] Formulario no encontrado en intento %d, reintentando...",
                    self.operator_id, attempt,
                )
                await asyncio.sleep(2)

        # Si después de 3 intentos sigue en /Home, intentar navegar directo via JS
        logger.warning("[Op:%s] Forzando navegación directa via location.href", self.operator_id)
        await self._page.evaluate(f"window.location.href = '{target}'")
        await self._page.wait_for_load_state("networkidle", timeout=15000)
        logger.info("[Op:%s] Página cargada (forzado). URL: %s", self.operator_id, self._page.url)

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

            # Paso 2: Detectar CAPTCHA e intentar resolverlo automáticamente
            has_captcha = await self._detect_recaptcha()
            if has_captcha:
                logger.info(
                    "[Op:%s] reCAPTCHA detectado para cédula %s. "
                    "Intentando resolución automática con stealth + click...",
                    self.operator_id, cedula,
                )
                # Intento 1: CapMonster Cloud (más barato, $0.04/1000)
                token: Optional[str] = None
                if config.CAPMONSTER_API_KEY:
                    logger.info("[Op:%s] Resolviendo con CapMonster Cloud...", self.operator_id)
                    token = await self._solve_recaptcha_capmonster()

                # Intento 2: 2captcha como fallback
                if not token and config.TWOCAPTCHA_API_KEY:
                    logger.info("[Op:%s] Resolviendo con 2captcha...", self.operator_id)
                    token = await self._solve_recaptcha_with_2captcha()

                if token:
                    await self._inject_captcha_token(token)
                    await self._submit_form()
                else:
                    logger.info(
                        "[Op:%s] Sin solver disponible o todos fallaron. "
                        "El operador debe resolver el CAPTCHA manualmente.",
                        self.operator_id,
                    )
                    if on_captcha_ready:
                        await on_captcha_ready()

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
        # Navegar si la página no está en la URL correcta o fue redirigida a /Home
        current_url = self._page.url
        if "/Home" in current_url or "/home" in current_url or \
                not current_url.startswith(config.TARGET_URL.split("?")[0]):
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

    async def _solve_recaptcha_capmonster(self) -> Optional[str]:
        """
        Resuelve el reCAPTCHA v2 via CapMonster Cloud (API v4 async).
        Costo: $0.04 por 1000 CAPTCHAs (25x más barato que 2captcha).
        Retorna el token resuelto, o None si hay error o saldo cero.
        """
        from capmonster_python import CapmonsterClient, RecaptchaV2Task  # type: ignore[import]

        client = CapmonsterClient(api_key=config.CAPMONSTER_API_KEY)
        task = RecaptchaV2Task(
            websiteURL=config.TARGET_URL,
            websiteKey=RECAPTCHA_SITE_KEY,
        )
        try:
            logger.info(
                "[Op:%s] Enviando reCAPTCHA a CapMonster...",
                self.operator_id,
            )
            task_id = await client.create_task_async(task)
            result = await client.join_task_result_async(task_id)
            token = result.get("gRecaptchaResponse") if result else None
            if token:
                logger.info(
                    "[Op:%s] Token recibido de CapMonster (%d chars).",
                    self.operator_id, len(token),
                )
            return token
        except Exception as exc:
            logger.error(
                "[Op:%s] Error resolviendo con CapMonster: %s",
                self.operator_id, exc,
            )
            return None

    async def _try_solve_recaptcha_click(self) -> bool:
        """
        Intenta resolver el reCAPTCHA v2 haciendo clic programático en el checkbox.

        Con playwright-stealth activo, Google no detecta el browser como bot y
        en muchos casos aprueba el reCAPTCHA con un simple clic en el checkbox,
        sin mostrar el challenge de imágenes.

        Retorna True si el reCAPTCHA quedó marcado como resuelto (token presente),
        False si aún requiere resolución manual o de imágenes.
        """
        if not self._page:
            return False
        try:
            # El checkbox del reCAPTCHA está dentro de un iframe
            # Buscar el iframe del anchor (el que tiene el checkbox visible)
            recaptcha_frame = None
            for frame in self._page.frames:
                if "recaptcha/api2/anchor" in frame.url or "recaptcha/enterprise/anchor" in frame.url:
                    recaptcha_frame = frame
                    break

            if not recaptcha_frame:
                logger.debug("[Op:%s] No se encontró iframe del anchor de reCAPTCHA.", self.operator_id)
                return False

            # Hacer clic en el checkbox dentro del iframe
            checkbox = await recaptcha_frame.query_selector("#recaptcha-anchor, .recaptcha-checkbox")
            if not checkbox:
                logger.debug("[Op:%s] Checkbox de reCAPTCHA no encontrado en iframe.", self.operator_id)
                return False

            await checkbox.click()
            logger.info("[Op:%s] Clic en checkbox de reCAPTCHA realizado.", self.operator_id)

            # Esperar hasta 8 segundos para que el reCAPTCHA se resuelva solo
            # (Google evalúa el fingerprint del browser y decide si aprobar o pedir imágenes)
            for _ in range(16):
                await asyncio.sleep(0.5)
                # Verificar si el token ya está disponible (reCAPTCHA aprobado)
                token_value = await self._page.evaluate(
                    "document.querySelector('textarea[name=\"g-recaptcha-response\"]')?.value || ''"
                )
                if token_value and len(token_value) > 20:
                    logger.info(
                        "[Op:%s] reCAPTCHA aprobado automáticamente (token de %d chars).",
                        self.operator_id, len(token_value),
                    )
                    return True

                # Verificar si apareció el challenge de imágenes (bframe)
                bframe = None
                for frame in self._page.frames:
                    if "recaptcha/api2/bframe" in frame.url or "recaptcha/enterprise/bframe" in frame.url:
                        bframe = frame
                        break
                if bframe:
                    # Verificar si el challenge está visible
                    try:
                        challenge_visible = await bframe.evaluate(
                            "document.querySelector('.rc-imageselect-challenge') !== null"
                        )
                        if challenge_visible:
                            logger.info(
                                "[Op:%s] reCAPTCHA mostró challenge de imágenes — no se puede resolver automáticamente.",
                                self.operator_id,
                            )
                            return False
                    except Exception:
                        pass

            logger.warning("[Op:%s] Timeout esperando aprobación de reCAPTCHA por click.", self.operator_id)
            return False

        except Exception as exc:
            logger.warning("[Op:%s] Error en _try_solve_recaptcha_click: %s", self.operator_id, exc)
            return False

    async def _solve_recaptcha_with_2captcha(self) -> Optional[str]:
        """
        Envía el reCAPTCHA a 2captcha.com y espera el token de resolución.

        Usa run_in_executor para no bloquear el event loop de asyncio mientras
        2captcha procesa la imagen (puede tardar 20-60 segundos).

        Retorna el token resuelto, o None si hay error.
        """
        from twocaptcha import TwoCaptcha  # type: ignore[import]

        solver = TwoCaptcha(config.TWOCAPTCHA_API_KEY)
        loop = asyncio.get_event_loop()
        try:
            logger.info(
                "[Op:%s] Enviando reCAPTCHA a 2captcha (sitekey=%s url=%s)...",
                self.operator_id, RECAPTCHA_SITE_KEY, config.TARGET_URL,
            )
            result = await loop.run_in_executor(
                None,
                lambda: solver.recaptcha(
                    sitekey=RECAPTCHA_SITE_KEY,
                    url=config.TARGET_URL,
                ),
            )
            token = result.get("code") if isinstance(result, dict) else str(result)
            logger.info(
                "[Op:%s] Token recibido de 2captcha: %s...",
                self.operator_id, token[:40] if token else "None",
            )
            return token
        except Exception as exc:
            logger.error(
                "[Op:%s] Error resolviendo CAPTCHA con 2captcha: %s",
                self.operator_id, exc,
            )
            return None

    async def _inject_captcha_token(self, token: str) -> None:
        """
        Inyecta el token de reCAPTCHA y dispara el callback interno de React.

        Método verificado en producción:
        1. Inyectar en textarea g-recaptcha-response
        2. Buscar recursivamente el callback en ___grecaptcha_cfg.clients
        3. Llamarlo con el token — React actualiza su estado interno y habilita el botón
        """
        if not self._page:
            return
        try:
            await self._page.evaluate(f"""
                (function() {{
                    var token = {json.dumps(token)};

                    // 1. Inyectar en textarea
                    var els = document.getElementsByName('g-recaptcha-response');
                    for (var i = 0; i < els.length; i++) {{
                        els[i].innerHTML = token;
                        els[i].value = token;
                    }}

                    // 2. Buscar y llamar el callback recursivamente en grecaptcha_cfg
                    if (typeof ___grecaptcha_cfg !== 'undefined') {{
                        var keys = Object.keys(___grecaptcha_cfg.clients);
                        for (var i = 0; i < keys.length; i++) {{
                            var client = ___grecaptcha_cfg.clients[keys[i]];
                            (function search(obj, depth) {{
                                if (depth > 5 || !obj || typeof obj !== 'object') return;
                                for (var k in obj) {{
                                    if (k === 'callback' && typeof obj[k] === 'function') {{
                                        try {{ obj[k](token); }} catch(e) {{}}
                                    }}
                                    search(obj[k], depth + 1);
                                }}
                            }})(client, 0);
                        }}
                    }}
                }})();
            """)
            logger.info("[Op:%s] Token inyectado y callback de React disparado.", self.operator_id)
            await asyncio.sleep(1.0)
        except Exception as exc:
            logger.warning(
                "[Op:%s] Error inyectando token: %s", self.operator_id, exc
            )

    async def _submit_form(self) -> None:
        """
        Hace clic en el botón Consultar.
        Reintenta hasta 10s esperando que React lo habilite tras inyectar el token.
        """
        try:
            btn = await self._page.wait_for_selector(
                "button:has-text('Consultar')",
                state="visible",
                timeout=5000,
            )
            if not btn:
                logger.warning("[Op:%s] Botón Consultar no encontrado.", self.operator_id)
                return

            # Esperar hasta 10s a que React habilite el botón
            for _ in range(20):
                if await btn.is_enabled():
                    await btn.click()
                    logger.info("[Op:%s] Formulario enviado (clic en Consultar).", self.operator_id)
                    return
                await asyncio.sleep(0.5)

            # Último intento: forzar clic con JS aunque esté deshabilitado
            logger.warning(
                "[Op:%s] Botón Consultar sigue deshabilitado tras 10s. "
                "Intentando submit via JS...",
                self.operator_id,
            )
            await self._page.evaluate(
                "document.querySelector(\"button[type='submit'], form\")?.dispatchEvent(new Event('submit', {bubbles:true}))"
            )
        except Exception as exc:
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
