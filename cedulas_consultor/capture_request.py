"""
Captura el request completo (headers + body) que el browser envía
a la API de la Registraduría cuando se hace una consulta.

Uso:
    python capture_request.py 1000460643

1. Abre Chrome con tu perfil real
2. Llena la cédula, resuelve el CAPTCHA y haz clic en Consultar
3. Este script imprime TODOS los headers y el body del request POST
   — copiarlos para construir el cliente HTTP directo sin browser
"""
import asyncio
import json
import sys

from playwright.async_api import async_playwright

TARGET_URL = "https://eleccionescolombia.registraduria.gov.co/identificacion"
API_FRAGMENT = "api/v1/citizen/get-information"
CHROME_USER_DATA = "/mnt/c/Users/David/AppData/Local/Google/Chrome/User Data"

captured_request = {}
done_event = asyncio.Event()


async def on_request(request):
    if API_FRAGMENT not in request.url:
        return
    print(f"\n{'='*60}")
    print(f"REQUEST CAPTURADO: {request.method} {request.url}")
    print(f"{'='*60}")
    print("\n--- HEADERS ---")
    for name, value in request.headers.items():
        print(f"  {name}: {value}")
    try:
        body = request.post_data
        print(f"\n--- BODY ---")
        print(f"  {body}")
        try:
            parsed = json.loads(body or "{}")
            print(f"\n--- BODY (parsed) ---")
            print(json.dumps(parsed, indent=2, ensure_ascii=False))
        except Exception:
            pass
    except Exception as e:
        print(f"  Error leyendo body: {e}")
    captured_request["done"] = True
    done_event.set()


async def on_response(response):
    if API_FRAGMENT not in response.url:
        return
    print(f"\n{'='*60}")
    print(f"RESPONSE: status={response.status}")
    print(f"{'='*60}")
    print("\n--- RESPONSE HEADERS ---")
    for name, value in response.headers.items():
        print(f"  {name}: {value}")
    try:
        body = await response.body()
        data = json.loads(body.decode("utf-8"))
        print(f"\n--- RESPONSE BODY ---")
        print(json.dumps(data, indent=2, ensure_ascii=False))
    except Exception as e:
        print(f"  Error: {e}")


async def main():
    cedula = sys.argv[1] if len(sys.argv) > 1 else "1000460643"
    print(f"Capturando request para cédula: {cedula}")

    async with async_playwright() as p:
        try:
            context = await p.chromium.launch_persistent_context(
                user_data_dir=CHROME_USER_DATA,
                channel="chrome",
                headless=False,
                args=["--start-maximized", "--disable-blink-features=AutomationControlled"],
                no_viewport=True,
            )
            print("Chrome con perfil real iniciado.")
        except Exception as e:
            print(f"Perfil real no disponible ({e}). Usando Chromium.")
            browser = await p.chromium.launch(headless=False, args=["--start-maximized"])
            context = await browser.new_context(viewport=None)

        pages = context.pages
        page = pages[0] if pages else await context.new_page()

        context.on("request", on_request)
        context.on("response", on_response)

        await page.goto(TARGET_URL, wait_until="networkidle", timeout=30000)

        selector = "input[placeholder='Ej: 12345678'], input[type='number'], input[type='text']"
        await page.wait_for_selector(selector, state="visible", timeout=10000)
        await page.fill(selector, "")
        await asyncio.sleep(0.3)
        await page.type(selector, cedula, delay=80)
        print(f"\nCédula '{cedula}' ingresada.")
        print("\n>>> ACCIÓN: Resuelve el CAPTCHA y haz clic en Consultar <<<\n")

        try:
            await asyncio.wait_for(done_event.wait(), timeout=180)
            print("\n✓ Request capturado exitosamente.")
        except asyncio.TimeoutError:
            print("\n✗ Timeout — no se capturó el request.")

        await asyncio.sleep(3)
        await context.close()


if __name__ == "__main__":
    asyncio.run(main())
