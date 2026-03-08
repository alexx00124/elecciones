"""
Prueba CDP conectando a Chrome en localhost:9222.
Ejecutar desde WSL con el Python del venv.
"""
import asyncio
import json
import sys

from playwright.async_api import async_playwright
from playwright_stealth import Stealth

TARGET_URL = "https://eleccionescolombia.registraduria.gov.co/identificacion"
API_FRAGMENT = "api/v1/citizen/get-information"
CDP_URL = "http://localhost:9222"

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
        print("  [!] Iframe anchor del reCAPTCHA no encontrado.")
        return False

    print(f"  [+] Iframe anchor: {recaptcha_frame.url[:80]}...")
    checkbox = await recaptcha_frame.query_selector("#recaptcha-anchor, .recaptcha-checkbox")
    if not checkbox:
        print("  [!] Checkbox no encontrado.")
        return False

    print("  --> Clic en checkbox...")
    await checkbox.click()
    print("  --> Esperando aprobacion (hasta 10s)...")

    for i in range(20):
        await asyncio.sleep(0.5)
        token = await page.evaluate(
            "document.querySelector('textarea[name=\"g-recaptcha-response\"]')?.value || ''"
        )
        if token and len(token) > 20:
            print(f"  [OK] TOKEN ({len(token)} chars) - reCAPTCHA RESUELTO AUTOMATICAMENTE")
            return True

        for frame in page.frames:
            if "recaptcha/api2/bframe" in frame.url or "recaptcha/enterprise/bframe" in frame.url:
                try:
                    visible = await frame.evaluate(
                        "document.querySelector('.rc-imageselect-challenge') !== null"
                    )
                    if visible:
                        print(f"  [!] Challenge de imagenes en intento {i+1} - stealth insuficiente.")
                        return False
                except Exception:
                    pass

    print("  [!] Timeout sin aprobacion.")
    return False


async def main():
    cedula = sys.argv[1] if len(sys.argv) > 1 else "1000460643"
    print(f"\n=== TEST CDP localhost:9222 ===")
    print(f"Cedula: {cedula}")
    print(f"CDP: {CDP_URL}\n")

    async with async_playwright() as p:
        try:
            browser = await p.chromium.connect_over_cdp(CDP_URL)
            print(f"[CDP] Conectado a Chrome real.")
            print(f"[CDP] Contextos: {len(browser.contexts)}")
        except Exception as e:
            print(f"\n[!] No se pudo conectar: {e}")
            print("Asegurate de que Chrome este abierto con --remote-debugging-port=9222")
            return

        ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
        pages_list = ctx.pages
        page = pages_list[0] if pages_list else await ctx.new_page()
        print(f"[CDP] Pagina activa: {page.url[:80]}")

        await Stealth().apply_stealth_async(page)
        print("[stealth] Stealth aplicado.")

        ctx.on("response", on_response)

        print(f"[nav] Navegando a {TARGET_URL}...")
        await page.goto(TARGET_URL, wait_until="networkidle", timeout=30000)
        print("[nav] Pagina cargada.\n")

        selector = "input[placeholder='Ej: 12345678'], input[type='number'], input[type='text']"
        await page.wait_for_selector(selector, state="visible", timeout=10000)
        await page.fill(selector, "")
        await asyncio.sleep(0.3)
        await page.type(selector, cedula, delay=80)
        print(f"[form] Cedula '{cedula}' ingresada.\n")

        print("[captcha] Esperando iframe del reCAPTCHA...")
        await page.wait_for_selector("iframe[src*='recaptcha']", timeout=10000)
        await asyncio.sleep(1.5)

        print("[captcha] Frames de Google/reCAPTCHA detectados:")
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
                print("[API] Esperando respuesta de la API...")
                try:
                    await asyncio.wait_for(api_event.wait(), timeout=30)
                    print("\n[API] RESPUESTA RECIBIDA:")
                    print(json.dumps(api_result.get("data", {}), indent=2, ensure_ascii=False)[:800])
                    print("\n[RESULTADO] EXITO - el sistema puede funcionar sin CAPTCHA con CDP")
                except asyncio.TimeoutError:
                    print("[API] Timeout esperando respuesta.")
        else:
            print("\n[RESULTADO] CDP tampoco resolvio el reCAPTCHA automaticamente.")
            print("La solucion definitiva es recargar saldo en 2captcha.com (~$3 USD)")

        await asyncio.sleep(4)


if __name__ == "__main__":
    asyncio.run(main())
