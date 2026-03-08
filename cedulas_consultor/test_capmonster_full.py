"""
Prueba end-to-end: CapMonster resuelve el reCAPTCHA y el sistema consulta la cedula.
"""
import asyncio
import json
import sys
from playwright.async_api import async_playwright
from playwright_stealth import Stealth
from capmonster_python import CapmonsterClient, RecaptchaV2Task

TARGET_URL = "https://eleccionescolombia.registraduria.gov.co/identificacion"
API_FRAGMENT = "api/v1/citizen/get-information"
RECAPTCHA_SITE_KEY = "6Lc9DmgrAAAAAJAjWVhjDy1KSgqzqJikY5z7I9SV"
CAPMONSTER_KEY = "ef22c5b90a81cd6ccc36464bc1bcf002"
CHROME_PROFILE = "/tmp/chrome_profile_copy"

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


async def solve_captcha():
    client = CapmonsterClient(api_key=CAPMONSTER_KEY)
    task = RecaptchaV2Task(websiteURL=TARGET_URL, websiteKey=RECAPTCHA_SITE_KEY)
    print("[capmonster] Enviando reCAPTCHA...")
    task_id = await client.create_task_async(task)
    print(f"[capmonster] Task ID: {task_id} — esperando token...")
    result = await client.join_task_result_async(task_id)
    token = result.get("gRecaptchaResponse") if result else None
    if token:
        print(f"[capmonster] Token recibido ({len(token)} chars)")
    return token


async def inject_token(page, token):
    # Inyectar token en el textarea
    await page.evaluate(f"""
        (function() {{
            var token = {json.dumps(token)};
            var els = document.getElementsByName('g-recaptcha-response');
            for (var i = 0; i < els.length; i++) {{
                els[i].innerHTML = token;
                els[i].value = token;
            }}
        }})();
    """)

    # Disparar el callback de grecaptcha correctamente (clave numerica 0)
    result = await page.evaluate(f"""
        (function() {{
            var token = {json.dumps(token)};
            var log = [];
            try {{
                var cfg = ___grecaptcha_cfg;
                var keys = Object.keys(cfg.clients);
                log.push('keys: ' + keys.join(','));
                for (var i = 0; i < keys.length; i++) {{
                    var client = cfg.clients[keys[i]];
                    // Buscar en profundidad el callback
                    var found = [];
                    function search(obj, depth) {{
                        if (depth > 5 || !obj || typeof obj !== 'object') return;
                        for (var k in obj) {{
                            if (k === 'callback' && typeof obj[k] === 'function') {{
                                found.push(k);
                                try {{ obj[k](token); }} catch(e) {{ log.push('cb err: '+e); }}
                            }}
                            search(obj[k], depth+1);
                        }}
                    }}
                    search(client, 0);
                    log.push('callbacks found: ' + found.join(','));
                }}
            }} catch(e) {{ log.push('outer err: '+e); }}
            return log.join(' | ');
        }})()
    """)
    print(f"[inject] grecaptcha search: {result}")
    await asyncio.sleep(1)


async def main():
    cedula = sys.argv[1] if len(sys.argv) > 1 else "1033097363"
    print(f"\n=== TEST CAPMONSTER END-TO-END ===")
    print(f"Cedula: {cedula}\n")

    async with async_playwright() as p:
        try:
            context = await p.chromium.launch_persistent_context(
                user_data_dir=CHROME_PROFILE,
                channel="chrome",
                headless=False,
                args=["--start-maximized", "--disable-blink-features=AutomationControlled"],
                no_viewport=True,
            )
            print("[browser] Chrome con perfil copiado.")
        except Exception as e:
            print(f"[browser] Usando Chromium ({e})")
            browser = await p.chromium.launch(headless=False, args=["--start-maximized"])
            context = await browser.new_context(viewport=None)

        pages = context.pages
        page = pages[0] if pages else await context.new_page()
        await Stealth().apply_stealth_async(page)
        context.on("response", on_response)

        # Navegar con manejo de redirección a /Home
        selector = "input[placeholder='Ej: 12345678'], input[type='number'], input[type='text']"
        for attempt in range(1, 4):
            print(f"[nav] Navegando... (intento {attempt}/3)")
            await page.goto(TARGET_URL, wait_until="networkidle", timeout=30000)
            current = page.url
            print(f"[nav] URL actual: {current}")
            if "/Home" in current or "/home" in current:
                print(f"[nav] Redirigido a /Home — reintentando en 2s...")
                await asyncio.sleep(2)
                continue
            try:
                await page.wait_for_selector(selector, state="visible", timeout=5000)
                print(f"[nav] Formulario encontrado.")
                break
            except Exception:
                print(f"[nav] Formulario no encontrado, reintentando...")
                await asyncio.sleep(2)
        else:
            print("[!] No se pudo cargar la pagina de consulta despues de 3 intentos.")
            await context.close()
            return

        # Llenar cedula
        await page.fill(selector, "")
        await asyncio.sleep(0.3)
        await page.type(selector, cedula, delay=80)
        print(f"[form] Cedula ingresada.")

        # Esperar iframe reCAPTCHA
        await page.wait_for_selector("iframe[src*='recaptcha']", timeout=10000)
        await asyncio.sleep(1)

        # Resolver con CapMonster
        token = await solve_captcha()
        if not token:
            print("[!] CapMonster no retorno token.")
            await context.close()
            return

        # Inyectar token
        await inject_token(page, token)

        # Diagnostico del boton antes del submit
        btn = await page.query_selector("button[type='submit'], button:has-text('Consultar')")
        if btn:
            is_enabled = await btn.is_enabled()
            is_visible = await btn.is_visible()
            btn_text = await btn.inner_text()
            print(f"[btn] texto='{btn_text}' enabled={is_enabled} visible={is_visible}")

        # Verificar token en el textarea
        token_check = await page.evaluate(
            "document.querySelector('textarea[name=\"g-recaptcha-response\"]')?.value?.length || 0"
        )
        print(f"[token] textarea tiene {token_check} chars")

        # Submit — Playwright click directo ahora que el boton esta enabled
        print("[submit] Enviando formulario con Playwright click...")
        btn = await page.query_selector("button:has-text('Consultar')")
        if btn and await btn.is_enabled():
            await btn.click()
            print("[submit] Clic OK.")
        else:
            # Fallback JS
            await page.evaluate("""
                var btn = Array.from(document.querySelectorAll('button'))
                              .find(b => b.textContent.includes('Consultar'));
                if (btn) { btn.disabled = false; btn.click(); }
            """)
            print("[submit] Clic via JS fallback.")

        # Esperar respuesta API
        print("[api] Esperando respuesta...")
        try:
            await asyncio.wait_for(api_event.wait(), timeout=30)
            data = api_result.get("data", {})
            print(f"\n{'='*50}")
            print("RESULTADO:")
            print(json.dumps(data, indent=2, ensure_ascii=False)[:1000])
            print(f"{'='*50}")

            # Extraer campos clave
            d = data.get("data", {})
            pp = d.get("polling_place", {})
            addr = pp.get("place_address", {})
            print(f"\nPuesto:     {pp.get('stand_code')} - {pp.get('stand')}")
            print(f"Mesa:       {pp.get('table')}")
            print(f"Direccion:  {addr.get('address')}")
            print(f"Municipio:  {addr.get('town')}")
            print(f"\n[OK] FUNCIONA — CapMonster resolvio el reCAPTCHA exitosamente")
        except asyncio.TimeoutError:
            print("[!] Timeout — la API no respondio. El token puede haber sido rechazado.")

        await asyncio.sleep(5)
        await context.close()


if __name__ == "__main__":
    asyncio.run(main())
