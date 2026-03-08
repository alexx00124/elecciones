import os, re, json, sys

CURL_FILE = os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")), "Desktop", "curl_command.txt")

if not os.path.exists(CURL_FILE):
    print(f"ERROR: No encontre: {CURL_FILE}")
    print()
    print("PASOS:")
    print("1. Abre Chrome -> https://eleccionescolombia.registraduria.gov.co/identificacion")
    print("2. F12 -> Network")
    print("3. Llena cedula + resuelve CAPTCHA + clic Consultar")
    print("4. En Network: clic derecho en el request 'get-information' -> Copy -> Copy as cURL (bash)")
    print("5. Crea en el Escritorio un archivo llamado: curl_command.txt")
    print("6. Pega el comando curl ahi y guarda")
    print("7. Vuelve a ejecutar este script")
    input("Enter para salir...")
    sys.exit(1)

with open(CURL_FILE, encoding="utf-8") as f:
    curl_cmd = f.read()

print("Archivo curl_command.txt encontrado. Extrayendo headers...")

headers = {}
for m in re.finditer(r"'([^':]+):\s([^']+)'", curl_cmd):
    k, v = m.group(1).strip(), m.group(2).strip()
    if k.startswith("-"):
        continue
    headers[k] = v
for m in re.finditer(r'"([^":]+):\s([^"]+)"', curl_cmd):
    k, v = m.group(1).strip(), m.group(2).strip()
    if k.startswith("-"):
        continue
    headers[k] = v

body_match = re.search(r"--data(?:-raw)? '(.+?)'", curl_cmd, re.DOTALL)
if not body_match:
    body_match = re.search(r'--data(?:-raw)? "(.+?)"', curl_cmd, re.DOTALL)
body_str = body_match.group(1).strip() if body_match else "{}"

url_match = re.search(r"'(https://[^']+get-information[^']*)'", curl_cmd)
if not url_match:
    url_match = re.search(r'"(https://[^"]+get-information[^"]*)"', curl_cmd)
url = url_match.group(1) if url_match else "https://apiweb-eleccionescolombia.infovotantes.com/api/v1/citizen/get-information"

print(f"URL: {url}")
print(f"Headers encontrados: {len(headers)}")
for k, v in list(headers.items())[:8]:
    print(f"  {k}: {v[:60]}")
print(f"Body: {body_str[:120]}")

captured = {
    "request": {
        "url": url,
        "method": "POST",
        "headers": headers,
        "body": body_str,
    }
}

desktop = os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")), "Desktop")
out = os.path.join(desktop, "captured_headers.json")
with open(out, "w", encoding="utf-8") as f:
    json.dump(captured, f, indent=2, ensure_ascii=False)

print(f"\nGuardado en: {out}")
print()
print("Ahora copia ese archivo a WSL con este comando en PowerShell:")
print(r"  wsl -d Ubuntu -- bash -c 'cp /mnt/c/Users/David/Desktop/captured_headers.json ~/cositas/elecciones/cedulas_consultor/data/'")
input("\nEnter para salir...")
