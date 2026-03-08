"""
Prueba rápida de stealth + click automático en reCAPTCHA.

Uso:
    python test_stealth.py 1000460643

Abre Chrome, aplica stealth, llena la cédula, hace clic en el checkbox
del reCAPTCHA y reporta si se resolvió solo o si apareció el challenge.
"""
import asyncio
import sys

from playwright.async_api import async_playwright
from playwright_stealth import Stealth

TARGET_URL = "https://eleccionescolombia.registraduria.gov.co/identificacion"
CHROME_USER_DATA = "/mnt/c/Users/David/AppData/Local/Google/Chrome/User Data"
API_FRAGMENT = "api/v1/citizen/get-information"

api_event = asyncio.Event()
api_json = {}


async def on_response(response):
    if API_FRAGMENT not in response.url:
        return
    try:
        body = await response.body()
        import json
        api_json["data"] = json.loads(body.decode("utf-8"))
    except Exception as e:
        api_json["error"] = str(e)
    finally:
        api_event.set()


async def try_click_recaptcha(page) -> bool:
    """Hace clic en el checkbox y espera aprobación."""
    recaptcha_frame = None
    for frame in page.frames:
        if "recaptcha/api2/anchor" in frame.url or "recaptcha/enterprise/anchor" in frame.url:
            recaptcha_frame = frame
            break

    if not recaptcha_frame:
        print("  ✗ No se encontró iframe anchor del reCAPTCHA.")
        return False

    print(f"  ✓ Iframe anchor encontrado: {recaptcha_frame.url[:80]}...")
    checkbox = await recaptcha_frame.query_selector("#recaptcha-anchor, .recaptcha-checkbox")
    if not checkbox:
        print("  ✗ Checkbox no encontrado dentro del iframe.")
        return False

    print("  → Haciendo clic en el checkbox...")
    await checkbox.click()

    print("  → Esperando aprobación (hasta 8s)...")
    for i in range(16):
        await asyncio.sleep(0.5)

        token = await page.evaluate(
            "document.querySelector('textarea[name=\"g-recaptcha-response\"]')?.value || ''"
        )
        if token and len(token) > 20:
            print(f"  ✓ TOKEN PRESENTE ({len(token)} chars) — reCAPTCHA RESUELTO AUTOMÁTICAMENTE")
            return True

        # Chequear si apareció el bframe con el challenge de imágenes
        for frame in page.frames:
            if "recaptcha/api2/bframe" in frame.url or "recaptcha/enterprise/bframe" in frame.url:
                try:
                    visible = await frame.evaluate(
                        "document.querySelector('.rc-imageselect-challenge') !== null"
                    )
                    if visible:
                        print(f"  ✗ Challenge de imágenes aparecio en el intento {i+1} — stealth insuficiente.")
                        return False
                except Exception:
                    pass

    print("  ✗ Timeout (8s) sin aprobación.")
    return False


def copy_chrome_profile() -> str:
    """Copia el perfil Default de Chrome a /tmp para no bloquear Chrome abierto."""
    import shutil
    src = f"{CHROME_USER_DATA}/Default"
    dst = "/tmp/chrome_profile_copy/Default"
    dst_root = "/tmp/chrome_profile_copy"
    if not __import__("os").path.exists(dst):
        print(f"[profile] Copiando perfil Chrome a {dst_root} ...")
        try:
            shutil.copytree(
                src, dst,
                ignore=shutil.ignore_patterns(
                    "*.log", "*.lock", "SingletonLock", "SingletonCookie",
                    "SingletonSocket", "Cache", "Code Cache", "GPUCache",
                    "ShaderCache", "IndexedDB", "databases", "Session Storage",
                    "Local Storage",
                ),
            )
            print(f"[profile] Perfil copiado OK.")
        except Exception as e:
            print(f"[profile] Error copiando: {e}. Usando directorio vacío.")
            __import__("os").makedirs(dst_root, exist_ok=True)
    else:
        print(f"[profile] Usando copia existente en {dst_root}")
    return dst_root


async def main():
    cedula = sys.argv[1] if len(sys.argv) > 1 else "1000460643"
    print(f"\n=== TEST STEALTH + CLICK reCAPTCHA ===")
    print(f"Cédula: {cedula}\n")

    profile_dir = copy_chrome_profile()

    async with async_playwright() as p:
        try:
            context = await p.chromium.launch_persistent_context(
                user_data_dir=profile_dir,
                channel="chrome",
                headless=False,
                args=[
                    "--start-maximized",
                    "--disable-blink-features=AutomationControlled",
                ],
                no_viewport=True,
            )
            print("[browser] Chrome con perfil copiado iniciado.")
        except Exception as e:
            print(f"[browser] Chrome no disponible ({e}). Usando Chromium sin perfil.")
            browser = await p.chromium.launch(
                headless=False,
                args=["--start-maximized", "--disable-blink-features=AutomationControlled"],
            )
            context = await browser.new_context(
                viewport=None,
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
            )

        pages = context.pages
        page = pages[0] if pages else await context.new_page()

        print("[stealth] Aplicando stealth...")
        await Stealth().apply_stealth_async(page)
        print("[stealth] Stealth aplicado.")

        context.on("response", on_response)

        print(f"[nav] Navegando a {TARGET_URL}...")
        await page.goto(TARGET_URL, wait_until="networkidle", timeout=30000)
        print("[nav] Página cargada.\n")

        # Llenar cédula
        selector = "input[placeholder='Ej: 12345678'], input[type='number'], input[type='text']"
        await page.wait_for_selector(selector, state="visible", timeout=10000)
        await page.fill(selector, "")
        await asyncio.sleep(0.3)
        await page.type(selector, cedula, delay=80)
        print(f"[form] Cédula '{cedula}' ingresada.\n")

        # Esperar a que el iframe del reCAPTCHA esté cargado
        print("[captcha] Esperando iframe del reCAPTCHA...")
        await page.wait_for_selector("iframe[src*='recaptcha']", timeout=10000)
        await asyncio.sleep(1)  # Dar tiempo al iframe de inicializarse completamente

        # Listar todos los frames para diagnóstico
        print("[captcha] Frames detectados:")
        for frame in page.frames:
            if "google" in frame.url or "recaptcha" in frame.url:
                print(f"  - {frame.url[:100]}")

        print()
        solved = await try_click_recaptcha(page)

        if solved:
            print("\n[submit] Enviando formulario...")
            try:
                btn = await page.query_selector("button[type='submit'], button:has-text('Consultar')")
                if btn:
                    await btn.click()
                    print("[submit] Formulario enviado. Esperando respuesta de la API...")
                    try:
                        await asyncio.wait_for(api_event.wait(), timeout=30)
                        print(f"\n[API] RESPUESTA RECIBIDA:")
                        import json
                        print(json.dumps(api_json.get("data", api_json), indent=2, ensure_ascii=False)[:1000])
                    except asyncio.TimeoutError:
                        print("[API] Timeout esperando respuesta de la API.")
                else:
                    print("[submit] Botón no encontrado.")
            except Exception as e:
                print(f"[submit] Error: {e}")
        else:
            print("\n[RESULTADO] Stealth + click NO fue suficiente para este intento.")
            print("            El reCAPTCHA requiere resolución de imágenes.")
            print("            Opciones:")
            print("            1. Recargar saldo en 2captcha.com")
            print("            2. Resolver manualmente (operador hace clic en el browser)")

        print("\nCerrando en 5 segundos...")
        await asyncio.sleep(5)
        await context.close()


if __name__ == "__main__":
    asyncio.run(main())
