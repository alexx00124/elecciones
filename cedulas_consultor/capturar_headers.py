"""
Captura los headers EXACTOS del request a la API de la Registraduría
usando CDP nativo (websockets puros, sin Playwright).

Playwright NO está involucrado — Chrome no muestra el banner de automatización.

PASOS:
1. Abre Chrome NORMALMENTE (sin flags especiales)
2. Ve a: eleccionescolombia.registraduria.gov.co/identificacion
3. Abre DevTools → F12
4. Activa el debugging port (o usa el método 2 abajo)

MÉTODO MÁS FÁCIL:
1. Cierra Chrome
2. Corre: python capturar_headers.py  (este script lanza Chrome con CDP desde WSL)
3. En el Chrome que se abre, ve a /identificacion MANUALMENTE (sin automation)
4. Llena una cédula, resuelve el CAPTCHA, haz clic en Consultar
5. Este script imprime todos los headers → cópialos a headers.json

Los headers capturados se guardan en: data/captured_headers.json
"""
import asyncio
import json
import subprocess
import time
import urllib.request
import websockets  # type: ignore
from pathlib import Path

CDP_URL = "http://localhost:9222"
API_FRAGMENT = "api/v1/citizen/get-information"
OUTPUT_FILE = Path(__file__).parent / "data" / "captured_headers.json"


def launch_chrome_with_cdp():
    """Lanza Chrome con --remote-debugging-port sin --enable-automation."""
    chrome = r"/mnt/c/Program Files/Google/Chrome/Application/chrome.exe"
    user_data = r"/mnt/c/Users/David/AppData/Local/Google/Chrome/User Data"
    print("[1/3] Cerrando Chrome existente...")
    subprocess.run(["cmd.exe", "/c", "taskkill /F /IM chrome.exe"], capture_output=True)
    time.sleep(2)
    print("[2/3] Abriendo Chrome con debugging (sin --enable-automation)...")
    subprocess.Popen([
        chrome,
        f"--remote-debugging-port=9222",
        f"--user-data-dir={user_data}",
        "--no-first-run",
        # SIN --enable-automation ni ningún flag que Playwright inyecta
    ])
    time.sleep(4)
    print("[3/3] Chrome listo.\n")


def get_debuggable_tab():
    """Obtiene la URL del WebSocket del tab activo."""
    resp = urllib.request.urlopen(f"{CDP_URL}/json", timeout=5)
    tabs = json.loads(resp.read())
    # Preferir el tab de la Registraduría si está abierto
    for tab in tabs:
        if "registraduria" in tab.get("url", ""):
            return tab["webSocketDebuggerUrl"]
    # Si no, usar el primer tab de tipo 'page'
    for tab in tabs:
        if tab.get("type") == "page":
            return tab["webSocketDebuggerUrl"]
    raise RuntimeError("No hay tabs activos en Chrome CDP")


async def capture_api_request(ws_url: str) -> dict:
    """
    Se conecta al tab via WebSocket CDP y escucha requests de red
    sin inyectar nada en la página.
    """
    captured = {}

    async with websockets.connect(ws_url, max_size=50_000_000) as ws:
        # Habilitar el dominio Network para escuchar requests
        await ws.send(json.dumps({"id": 1, "method": "Network.enable", "params": {}}))
        await ws.recv()  # ACK

        print("=" * 60)
        print("CDP conectado — escuchando requests de red")
        print("=" * 60)
        print()
        print("ACCIÓN REQUERIDA:")
        print("  1. En el Chrome que se abrió, ve a:")
        print("     https://eleccionescolombia.registraduria.gov.co/identificacion")
        print("  2. Llena cualquier cédula (ej: 1033097363)")
        print("  3. Resuelve el CAPTCHA manualmente")
        print("  4. Haz clic en 'Consultar'")
        print()
        print("Esperando el request a la API...")
        print()

        # Escuchar eventos CDP hasta que llegue el request que nos interesa
        async for raw_msg in ws:
            msg = json.loads(raw_msg)
            method = msg.get("method", "")

            # Mostrar todas las URLs para diagnóstico
            if method == "Network.requestWillBeSent":
                req = msg["params"]["request"]
                url = req.get("url", "")
                if API_FRAGMENT in url:
                    print(f"\n>>> REQUEST CAPTURADO: {url}")
                    print(f"    Method: {req.get('method')}")
                    print(f"    Headers: {json.dumps(req.get('headers', {}), indent=4, ensure_ascii=False)}")
                    body = req.get("postData", "")
                    print(f"    Body: {body}")
                    captured["request"] = {
                        "url": url,
                        "method": req.get("method"),
                        "headers": req.get("headers", {}),
                        "body": body,
                    }

            elif method == "Network.responseReceived":
                resp = msg["params"]["response"]
                url = resp.get("url", "")
                if API_FRAGMENT in url:
                    print(f"\n>>> RESPONSE HEADERS: {json.dumps(resp.get('headers', {}), indent=4)}")
                    captured["response_headers"] = resp.get("headers", {})
                    captured["request_id"] = msg["params"]["requestId"]

            elif method == "Network.loadingFinished":
                if captured.get("request_id") and msg["params"]["requestId"] == captured["request_id"]:
                    # Leer el body de la respuesta
                    await ws.send(json.dumps({
                        "id": 99,
                        "method": "Network.getResponseBody",
                        "params": {"requestId": captured["request_id"]},
                    }))

            elif msg.get("id") == 99:
                # Respuesta al getResponseBody
                body_b64 = msg.get("result", {}).get("body", "")
                try:
                    captured["response_body"] = json.loads(body_b64)
                except Exception:
                    captured["response_body_raw"] = body_b64
                print(f"\n>>> RESPONSE BODY: {json.dumps(captured.get('response_body', {}), indent=2, ensure_ascii=False)[:500]}")
                break  # Tenemos todo lo que necesitamos

    return captured


async def main():
    # Intentar conectar a Chrome ya abierto, si no lanzarlo
    try:
        urllib.request.urlopen(f"{CDP_URL}/json/version", timeout=2)
        print("Chrome ya está corriendo con CDP.")
    except Exception:
        launch_chrome_with_cdp()

    try:
        ws_url = get_debuggable_tab()
        print(f"Tab activo: {ws_url[:80]}...")
    except Exception as e:
        print(f"Error obteniendo tab: {e}")
        print("Asegúrate de que Chrome esté abierto y tenga al menos una pestaña.")
        return

    try:
        captured = await asyncio.wait_for(
            capture_api_request(ws_url),
            timeout=300,  # 5 minutos para que el usuario actúe
        )
    except asyncio.TimeoutError:
        print("\nTimeout — no se capturó el request en 5 minutos.")
        return

    if not captured.get("request"):
        print("\nNo se capturó ningún request a la API.")
        return

    # Guardar en archivo
    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(captured, f, indent=2, ensure_ascii=False)

    print(f"\n{'='*60}")
    print(f"CAPTURA GUARDADA EN: {OUTPUT_FILE}")
    print(f"{'='*60}")
    print("\nHeaders del request:")
    for k, v in captured["request"]["headers"].items():
        print(f"  {k}: {v[:80] if len(str(v)) > 80 else v}")
    print(f"\nBody del request: {captured['request']['body']}")
    print("\nAhora puedes correr: python run.py")
    print("El sistema usará estos headers para todas las consultas sin browser.")


if __name__ == "__main__":
    asyncio.run(main())
