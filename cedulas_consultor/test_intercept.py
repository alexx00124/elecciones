"""
Script de prueba rápida del interceptor de API REST.

Uso:
    python test_intercept.py 1000460643

Abre el browser, llena la cédula, espera a que resuelvas el CAPTCHA
manualmente, luego muestra el JSON capturado de la API.
No usa la UI ni la base de datos.
"""
import asyncio
import json
import sys
from playwright.async_api import async_playwright

TARGET_URL = "https://eleccionescolombia.registraduria.gov.co/identificacion"
API_FRAGMENT = "api/v1/citizen/get-information"

captured = {}
api_event = asyncio.Event()


async def on_response(response):
    url = response.url
    # Mostrar todas las URLs no-asset para diagnóstico
    if not any(ext in url for ext in (".js", ".css", ".png", ".svg", ".webp", ".ttf", ".woff", ".ico", ".map")):
        print(f"  RED: {response.status} {url}")

    if API_FRAGMENT not in url:
        return

    print(f"\n>>> API INTERCEPTADA: {url} (status={response.status})")
    try:
        body = await response.body()
        data = json.loads(body.decode("utf-8"))
        captured["json"] = data
        captured["status"] = response.status
        print(f">>> JSON capturado:\n{json.dumps(data, indent=2, ensure_ascii=False)}")
    except Exception as e:
        captured["error"] = str(e)
        print(f">>> ERROR leyendo body: {e}")
    finally:
        api_event.set()


async def main():
    cedula = sys.argv[1] if len(sys.argv) > 1 else "1000460643"
    print(f"=== Test interceptor API REST ===")
    print(f"Cédula: {cedula}")
    print(f"Buscando: {API_FRAGMENT}\n")

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=False,
            args=[
                "--start-maximized",
                "--disable-blink-features=AutomationControlled",
                "--disable-features=ServiceWorker",
            ],
        )
        context = await browser.new_context(
            viewport=None,
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
        )
        page = await context.new_page()

        # Interceptar a nivel de contexto
        context.on("response", on_response)

        print("Navegando a la página...")
        await page.goto(TARGET_URL, wait_until="networkidle", timeout=30000)
        print("Página cargada.\n")

        # Llenar la cédula
        selector = "input[placeholder='Ej: 12345678'], input[type='number'], input[type='text']"
        await page.wait_for_selector(selector, state="visible", timeout=10000)
        await page.fill(selector, "")
        await asyncio.sleep(0.3)
        await page.type(selector, cedula, delay=80)
        print(f"Cédula '{cedula}' ingresada en el formulario.")

        print("\n" + "="*50)
        print("ACCIÓN REQUERIDA:")
        print("  1. Resuelve el reCAPTCHA en el browser")
        print("  2. Haz clic en 'Consultar'")
        print("  3. Espera el resultado aquí")
        print("="*50 + "\n")

        # Esperar la respuesta de la API (hasta 120 segundos)
        try:
            await asyncio.wait_for(api_event.wait(), timeout=120)
        except asyncio.TimeoutError:
            print("\n!!! TIMEOUT: La API no respondió en 120 segundos.")
            print("    Posibles causas:")
            print("    - El CAPTCHA no fue resuelto")
            print("    - La URL de la API cambió")
            print("    - El request no pasa por Playwright")

        if "json" in captured:
            print(f"\n=== RESULTADO FINAL ===")
            print(f"Status HTTP: {captured.get('status')}")
            print(f"JSON:\n{json.dumps(captured['json'], indent=2, ensure_ascii=False)}")

            # Probar el extractor
            print("\n=== EXTRACTOR ===")
            from app.business.extractor import extract_from_api_json
            extracted = extract_from_api_json(captured["json"])
            for k, v in extracted.items():
                if v is not None and k not in ("extraction_notes",):
                    print(f"  {k}: {v}")
            print(f"  extraction_success: {extracted['extraction_success']}")
            print(f"  notes: {extracted['extraction_notes']}")
        elif "error" in captured:
            print(f"\n!!! Error: {captured['error']}")
        else:
            print("\n!!! No se capturó respuesta de la API.")

        print("\nCerrando browser en 3 segundos...")
        await asyncio.sleep(3)
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
