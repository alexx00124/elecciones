"""
Prueba de conexión CDP a Chrome real ya abierto (sin --enable-automation).

PASOS PREVIOS (hacer UNA SOLA VEZ):
  1. Cerrar Chrome completamente
  2. Abrir Chrome con debugging habilitado:
     En Windows, ejecutar en cmd/powershell:
       chrome.exe --remote-debugging-port=9222 --user-data-dir="C:/Users/David/AppData/Local/Google/Chrome/User Data"
  3. Navegar manualmente a cualquier página (ej. google.com)
  4. Ejecutar este script:
       python test_cdp.py 1000460643

Sin --enable-automation, Google ve el browser como humano y reCAPTCHA
normalmente se aprueba con un solo clic.
"""
import asyncio
import json
import sys

from playwright.async_api import async_playwright
from playwright_stealth import Stealth

TARGET_URL = "https://eleccionescolombia.registraduria.gov.co/identificacion"
API_FRAGMENT = "api/v1/citizen/get-information"
# Chrome corre en Windows; desde WSL se accede via la IP del host Windows
CDP_URL = "http://172.26.48.1:9222"

api_event = asyncio.Event()
api_result = {}


async def on_response(response):
    if API_FRAGMENT not in response.url:
        return
    try:
        body = await response.body()
        api_result["data"] = json.loads(body.decode("utf-8"))
    except Exception as e:
        api_result["error"] = str(e)
    finally:
        api_event.set()


async def try_click_recaptcha(page) -> bool:
    recaptcha_frame = None
    for frame in page.frames:
        if "recaptcha/api2/anchor" in frame.url or "recaptcha/enterprise/anchor" in frame.url:
            recaptcha_frame = frame
            break

    if not recaptcha_frame:
        print("  ✗ Iframe anchor del reCAPTCHA no encontrado.")
        return False

    print(f"  ✓ Iframe: {recaptcha_frame.url[:80]}...")
    checkbox = await recaptcha_frame.query_selector("#recaptcha-anchor, .recaptcha-checkbox")
    if not checkbox:
        print("  ✗ Checkbox no encontrado.")
        return False

    print("  → Clic en checkbox...")
    await checkbox.click()
    print("  → Esperando aprobación (hasta 10s)...")

    for i in range(20):
        await asyncio.sleep(0.5)
        token = await page.evaluate(
            "document.querySelector('textarea[name=\"g-recaptcha-response\"]')?.value || ''"
        )
        if token and len(token) > 20:
            print(f"  ✓ TOKEN PRESENTE ({len(token)} chars) — reCAPTCHA RESUELTO")
            return True

        for frame in page.frames:
            if "recaptcha/api2/bframe" in frame.url or "recaptcha/enterprise/bframe" in frame.url:
                try:
                    visible = await frame.evaluate(
                        "document.querySelector('.rc-imageselect-challenge') !== null"
                    )
                    if visible:
                        print(f"  ✗ Challenge de imágenes en intento {i+1}.")
                        return False
                except Exception:
                    pass

    print("  ✗ Timeout sin aprobación.")
    return False


async def main():
    cedula = sys.argv[1] if len(sys.argv) > 1 else "1000460643"
    print(f"\n=== TEST CDP (Chrome real sin --enable-automation) ===")
    print(f"Cédula: {cedula}")
    print(f"CDP: {CDP_URL}\n")

    async with async_playwright() as p:
        try:
            browser = await p.chromium.connect_over_cdp(CDP_URL)
            print(f"[CDP] Conectado a Chrome real.")
            print(f"[CDP] Contextos disponibles: {len(browser.contexts)}")

            ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
            pages_list = ctx.pages
            page = pages_list[0] if pages_list else await ctx.new_page()

            print(f"[CDP] Usando página: {page.url[:60]}")

        except Exception as e:
            print(f"\n✗ No se pudo conectar al CDP: {e}")
            print("\nVerifica que Chrome esté abierto con --remote-debugging-port=9222")
            print("Comando Windows:")
            print('  "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe" --remote-debugging-port=9222')
            return

        await Stealth().apply_stealth_async(page)
        print("[stealth] Stealth aplicado.")

        ctx.on("response", on_response)

        print(f"[nav] Navegando a {TARGET_URL}...")
        await page.goto(TARGET_URL, wait_until="networkidle", timeout=30000)
        print("[nav] Página cargada.\n")

        selector = "input[placeholder='Ej: 12345678'], input[type='number'], input[type='text']"
        await page.wait_for_selector(selector, state="visible", timeout=10000)
        await page.fill(selector, "")
        await asyncio.sleep(0.3)
        await page.type(selector, cedula, delay=80)
        print(f"[form] Cédula '{cedula}' ingresada.\n")

        print("[captcha] Esperando iframe...")
        await page.wait_for_selector("iframe[src*='recaptcha']", timeout=10000)
        await asyncio.sleep(1.5)

        print("[captcha] Frames de Google detectados:")
        for frame in page.frames:
            if "google" in frame.url or "recaptcha" in frame.url:
                print(f"  - {frame.url[:100]}")
        print()

        solved = await try_click_recaptcha(page)

        if solved:
            print("\n[submit] Enviando formulario...")
            btn = await page.query_selector("button[type='submit'], button:has-text('Consultar')")
            if btn:
                await btn.click()
                print("[API] Esperando respuesta...")
                try:
                    await asyncio.wait_for(api_event.wait(), timeout=30)
                    print("\n[API] RESPUESTA:")
                    print(json.dumps(api_result.get("data", {}), indent=2, ensure_ascii=False)[:800])
                except asyncio.TimeoutError:
                    print("[API] Timeout.")
        else:
            print("\n✗ reCAPTCHA no resuelto automáticamente con CDP tampoco.")
            print("  → La única opción sin costo es resolución manual por el operador.")

        await asyncio.sleep(3)


if __name__ == "__main__":
    asyncio.run(main())
