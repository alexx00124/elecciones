"""
Test de la API directo desde Windows (IP colombiana).

Ejecutar en PowerShell:
    python test_api_windows.py 1033097363

Si Python no está en PATH de Windows:
    & "C:\Users\David\AppData\Local\Programs\Python\Python314\python.exe" test_api_windows.py 1033097363

NO requiere venv — solo usa stdlib (urllib, json, ssl).
El token de CapMonster se solicita via HTTPS a capmonster.cloud.
"""
import json
import ssl
import sys
import time
import urllib.error
import urllib.request

CEDULA = sys.argv[1] if len(sys.argv) > 1 else "1033097363"
CAPMONSTER_API_KEY = "ef22c5b90a81cd6ccc36464bc1bcf002"
RECAPTCHA_SITE_KEY = "6Lc9DmgrAAAAAJAjWVhjDy1KSgqzqJikY5z7I9SV"
RECAPTCHA_PAGE_URL = "https://eleccionescolombia.registraduria.gov.co/identificacion"
API_URL = "https://apiweb-eleccionescolombia.infovotantes.com/api/v1/citizen/get-information"

ctx = ssl.create_default_context()

def post_json(url, payload, headers=None):
    data = json.dumps(payload).encode("utf-8")
    h = {"Content-Type": "application/json", "Accept": "application/json"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, headers=h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30, context=ctx) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, raw

def solve_captcha_capmonster():
    print("[1/3] Creando tarea de reCAPTCHA en CapMonster...")
    status, resp = post_json(
        "https://api.capmonster.cloud/createTask",
        {
            "clientKey": CAPMONSTER_API_KEY,
            "task": {
                "type": "NoCaptchaTaskProxyless",
                "websiteURL": RECAPTCHA_PAGE_URL,
                "websiteKey": RECAPTCHA_SITE_KEY,
            },
        },
    )
    if status != 200 or resp.get("errorId", 0) != 0:
        raise RuntimeError(f"CapMonster createTask error: {resp}")
    task_id = resp["taskId"]
    print(f"    task_id={task_id}")

    print("[2/3] Esperando solución (30-60s)...")
    for attempt in range(24):
        time.sleep(5)
        status, result = post_json(
            "https://api.capmonster.cloud/getTaskResult",
            {"clientKey": CAPMONSTER_API_KEY, "taskId": task_id},
        )
        if status == 200 and result.get("status") == "ready":
            token = result["solution"]["gRecaptchaResponse"]
            print(f"    Token recibido: {len(token)} chars")
            return token
        elif result.get("errorId", 0) != 0:
            raise RuntimeError(f"CapMonster error: {result}")
        print(f"    Intento {attempt+1}/24 — status: {result.get('status','?')}")

    raise RuntimeError("Timeout esperando solución de reCAPTCHA")


def query_cedula(cedula, token):
    print(f"[3/3] Consultando cédula {cedula}...")
    status, body = post_json(
        API_URL,
        {"identification": cedula, "captcha": token},
        headers={
            "Origin": "https://eleccionescolombia.registraduria.gov.co",
            "Referer": "https://eleccionescolombia.registraduria.gov.co/",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
        },
    )
    return status, body


if __name__ == "__main__":
    print(f"=== Test API directa ===")
    print(f"Cédula: {CEDULA}")
    print()

    try:
        token = solve_captcha_capmonster()
    except Exception as e:
        print(f"ERROR resolviendo CAPTCHA: {e}")
        sys.exit(1)

    status, body = query_cedula(CEDULA, token)

    print()
    print(f"HTTP Status: {status}")
    print(f"Response:")
    print(json.dumps(body, indent=2, ensure_ascii=False) if isinstance(body, dict) else body[:500])

    if isinstance(body, dict) and body.get("status") is True:
        data = body.get("data", {})
        pp = data.get("polling_place", {})
        pa = pp.get("place_address", {})
        print()
        print("=== RESULTADO EXTRAIDO ===")
        print(f"  Puesto: {pp.get('stand_code')} - {pp.get('stand')}")
        print(f"  Mesa:   {pp.get('table')}")
        print(f"  Dir:    {pa.get('address')}")
        print(f"  Ciudad: {pa.get('town')}, {pa.get('state')}")
        print(f"  Zona:   {pa.get('zone')}")
