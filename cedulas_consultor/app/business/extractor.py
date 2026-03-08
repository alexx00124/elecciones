"""
Extractor de datos del resultado de consulta.

El resultado viene de la API REST de la Registraduría interceptada por Playwright:
  POST https://apiweb-eleccionescolombia.infovotantes.com/api/v1/citizen/get-information

La función principal es extract_from_api_json() que parsea el JSON directamente.
La función extract_result() (HTML) se mantiene como fallback por compatibilidad.

Estructura JSON esperada de la API (inferida de la respuesta real):
  {
    "data": {
      "puestoVotacion": "50 - SALON COMUNAL...",
      "mesa": "001",
      "zona": "01",
      "departamento": "BOGOTA D.C.",
      "municipio": "BOGOTA D.C.",
      "localidad": "KENNEDY",
      "codigoLocalidad": "08",
      "direccion": "CL 42 B 88 D 05"
    }
  }

NOTA: Los nombres exactos de los campos JSON se ajustan automáticamente mediante
el mapa JSON_KEY_TO_FIELD. Si la API cambia sus nombres de campo, actualizar ese mapa.
"""
from __future__ import annotations

import logging
import re
from typing import Optional

from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Mapeo de claves JSON de la API → campos internos del sistema
# Las claves son comparadas en minúsculas para robustez
# ---------------------------------------------------------------------------
JSON_KEY_TO_FIELD: dict[str, str] = {
    # Posibles variantes del campo puesto de votación
    "puestovotacion":   "puesto_votacion",
    "puesto_votacion":  "puesto_votacion",
    "puesto":           "puesto_votacion",
    "votingplace":      "puesto_votacion",
    "votingstation":    "puesto_votacion",
    # Mesa
    "mesa":             "mesa",
    "table":            "mesa",
    "mesavotacion":     "mesa",
    # Zona
    "zona":             "zona",
    "zone":             "zona",
    # Departamento
    "departamento":     "departamento",
    "department":       "departamento",
    "depto":            "departamento",
    # Municipio
    "municipio":        "municipio",
    "municipality":     "municipio",
    "ciudad":           "municipio",
    # Localidad
    "localidad":        "localidad",
    "locality":         "localidad",
    # Código localidad
    "codigolocalidad":  "codigo_localidad",
    "codigo_localidad": "codigo_localidad",
    "codigobarrio":     "codigo_localidad",
    "localitycode":     "codigo_localidad",
    # Dirección
    "direccion":        "direccion",
    "direccion_":       "direccion",
    "address":          "direccion",
    "direccionpuesto":  "direccion",
}

# Patrones de texto que indican que la cédula no fue encontrada
NO_RESULT_PATTERNS = [
    "no se encontró", "no encontrado", "sin resultados",
    "cédula no registrada", "no existe", "cedula invalida",
    "no hay información", "documento no encontrado", "no se encuentra",
    "not found", "no data",
]

# Patrones que indican error del servidor
ERROR_PAGE_PATTERNS = [
    "error interno", "servicio no disponible", "intente más tarde",
    "internal server error", "service unavailable",
]

# Mapa etiqueta → campo (usado por el extractor HTML fallback)
LABEL_TO_FIELD = {
    "puesto":           "puesto_votacion",
    "mesa":             "mesa",
    "zona":             "zona",
    "departamento":     "departamento",
    "municipio":        "municipio",
    "localidad":        "localidad",
    "codigo localidad": "codigo_localidad",
    "código localidad": "codigo_localidad",
    "direccion":        "direccion",
    "dirección":        "direccion",
}


def _empty_result() -> dict:
    return {
        "puesto_votacion":    None,
        "mesa":               None,
        "zona":               None,
        "departamento":       None,
        "municipio":          None,
        "localidad":          None,
        "codigo_localidad":   None,
        "direccion":          None,
        "extraction_success": False,
        "extraction_notes":   "",
        "no_result":          False,
        "page_error":         False,
    }


def extract_from_api_json(api_json: dict) -> dict:
    """
    Extrae campos del JSON retornado por la API REST de la Registraduría.

    Estructura real verificada de la API:
    {
      "status": true,
      "status_code": 0,
      "data": {
        "is_in_census": true,
        "voter": { "identification": "...", "identification_type": "C.C." },
        "polling_place": {
          "table": 8,
          "stand_code": "29",
          "stand": "COLEGIO TOBERIN B",
          "place_address": {
            "address": "CRA 14 C No. 164-75",
            "state": "BOGOTA D.C.",
            "town": "BOGOTA. D.C.",
            "zone": "01",
            "locality_code": "01",
            "locality_name": "LOCALIDAD 1 USAQUEN"
          }
        }
      }
    }

    Nunca lanza excepción — siempre retorna un dict con todos los campos.
    """
    result = _empty_result()

    if not api_json:
        result["extraction_notes"] = "JSON vacío recibido de la API"
        return result

    # Error de interceptación interna
    if "_error_status" in api_json:
        status = api_json["_error_status"]
        if status == 404:
            result["no_result"] = True
            result["extraction_notes"] = "Cédula no encontrada (API status 404)"
        else:
            result["page_error"] = True
            result["extraction_notes"] = f"Error de API (status {status})"
        return result

    if "_parse_error" in api_json:
        result["page_error"] = True
        result["extraction_notes"] = f"Error al parsear respuesta de API: {api_json['_parse_error']}"
        return result

    # La API retorna {"status": false} cuando no encuentra la cédula
    if api_json.get("status") is False:
        result["no_result"] = True
        result["extraction_notes"] = (
            f"Cédula no encontrada (status_code={api_json.get('status_code')})"
        )
        return result

    # Navegar a data
    data = api_json.get("data", {})
    if not isinstance(data, dict):
        result["extraction_notes"] = "Campo 'data' no es un objeto válido"
        return result

    # Verificar si está en el censo
    if data.get("is_in_census") is False:
        result["no_result"] = True
        result["extraction_notes"] = "Cédula no está en el censo electoral"
        return result

    # Navegar a polling_place
    polling_place = data.get("polling_place", {})
    if not isinstance(polling_place, dict) or not polling_place:
        result["extraction_notes"] = "Campo 'polling_place' no encontrado"
        return result

    place_address = polling_place.get("place_address", {})
    if not isinstance(place_address, dict):
        place_address = {}

    extracted: dict = {}

    # Puesto de votación: stand_code + " - " + stand
    stand_code = _clean_value(str(polling_place.get("stand_code") or ""))
    stand = _clean_value(str(polling_place.get("stand") or ""))
    if stand_code and stand:
        extracted["puesto_votacion"] = f"{stand_code} - {stand}"
    elif stand:
        extracted["puesto_votacion"] = stand

    # Mesa
    table = polling_place.get("table")
    if table is not None:
        extracted["mesa"] = _clean_value(str(table))

    # Zona
    zone = _clean_value(str(place_address.get("zone") or ""))
    if zone:
        extracted["zona"] = zone

    # Departamento
    state = _clean_value(str(place_address.get("state") or ""))
    if state:
        extracted["departamento"] = state

    # Municipio
    town = _clean_value(str(place_address.get("town") or ""))
    if town:
        extracted["municipio"] = town

    # Localidad
    locality_name = _clean_value(str(place_address.get("locality_name") or ""))
    if locality_name:
        extracted["localidad"] = locality_name

    # Código localidad
    locality_code = _clean_value(str(place_address.get("locality_code") or ""))
    if locality_code:
        extracted["codigo_localidad"] = locality_code

    # Dirección
    address = _clean_value(str(place_address.get("address") or ""))
    if address:
        extracted["direccion"] = address

    if extracted:
        result.update(extracted)
        found = [k for k, v in extracted.items() if v]
        result["extraction_success"] = True
        result["extraction_notes"] = f"Campos extraídos: {', '.join(found)}"
        logger.info(
            "Extracción OK — puesto=%s mesa=%s depto=%s municipio=%s",
            result.get("puesto_votacion"),
            result.get("mesa"),
            result.get("departamento"),
            result.get("municipio"),
        )
    else:
        result["extraction_notes"] = (
            f"polling_place sin campos reconocibles. Claves: {list(polling_place.keys())}"
        )
        logger.warning("Sin campos extraídos: %s", str(polling_place)[:300])

    return result


def _clean_value(text: str) -> Optional[str]:
    """Limpia un valor extraído del JSON."""
    if not text:
        return None
    cleaned = re.sub(r"\s+", " ", text).strip()
    if cleaned in ("", "-", "N/A", "n/a", "—", "null", "None", "undefined"):
        return None
    return cleaned


# ---------------------------------------------------------------------------
# Fallback: extractor HTML (por si se necesita en el futuro)
# ---------------------------------------------------------------------------

def extract_result(html_content: str) -> dict:
    """
    Extrae campos del HTML del resultado (fallback, ya no es el método principal).
    Nunca lanza excepción — siempre retorna un dict.
    """
    result = _empty_result()

    if not html_content:
        result["extraction_notes"] = "HTML vacío recibido"
        return result

    try:
        soup = BeautifulSoup(html_content, "html.parser")
    except Exception as exc:
        result["extraction_notes"] = f"Error parseando HTML: {exc}"
        return result

    page_text_lower = soup.get_text(" ", strip=True).lower()

    if any(pat in page_text_lower for pat in ERROR_PAGE_PATTERNS):
        result["page_error"] = True
        result["extraction_notes"] = "La página reportó un error del servicio"
        return result

    if any(pat in page_text_lower for pat in NO_RESULT_PATTERNS):
        result["no_result"] = True
        result["extraction_notes"] = "Cédula no encontrada en el sistema"
        return result

    # Estrategia 1: pares semibold/light en divs hijos directos
    extracted = _extract_from_div_pairs(soup)

    # Estrategia 2: todos los spans semibold de la página
    if not extracted:
        extracted = _extract_from_all_semibold(soup)

    if extracted:
        result.update(extracted)
        found = [k for k, v in extracted.items() if v]
        result["extraction_success"] = len(found) > 0
        result["extraction_notes"] = f"Campos extraídos (HTML): {', '.join(found)}"
    else:
        result["extraction_notes"] = (
            "No se encontraron pares etiqueta-valor en HTML. "
            "Revisar result_raw en BD."
        )
        logger.warning("Extracción HTML fallida — sin pares etiqueta-valor")

    return result


def _extract_from_div_pairs(soup: BeautifulSoup) -> dict:
    """Busca divs con par semibold/light."""
    extracted: dict = {}
    for div in soup.find_all("div"):
        spans = div.find_all("span", recursive=False)
        if len(spans) < 2:
            continue
        label_span = spans[0]
        value_span = spans[1]
        label_cls = " ".join(label_span.get("class", []))
        value_cls = " ".join(value_span.get("class", []))
        if "font-semibold" not in label_cls or "font-light" not in value_cls:
            continue
        label_text = label_span.get_text(strip=True).lower()
        value_text = _clean_value(value_span.get_text(strip=True))
        if not label_text or not value_text:
            continue
        field = _match_html_label(label_text)
        if field and field not in extracted:
            extracted[field] = value_text
    return extracted


def _extract_from_all_semibold(soup: BeautifulSoup) -> dict:
    """Fallback: span semibold + hermano siguiente."""
    extracted: dict = {}
    for label_span in soup.find_all("span"):
        cls = " ".join(label_span.get("class", []))
        if "font-semibold" not in cls:
            continue
        label_text = label_span.get_text(strip=True).lower()
        field = _match_html_label(label_text)
        if not field or field in extracted:
            continue
        value_span = label_span.find_next_sibling("span")
        if not value_span:
            parent = label_span.parent
            if parent:
                siblings = parent.find_all("span")
                for i, s in enumerate(siblings):
                    if s == label_span and i + 1 < len(siblings):
                        value_span = siblings[i + 1]
                        break
        if value_span:
            value = _clean_value(value_span.get_text(strip=True))
            if value:
                extracted[field] = value
    return extracted


def _match_html_label(label_text: str) -> Optional[str]:
    """Mapea texto de etiqueta HTML al campo interno."""
    label_clean = label_text.strip().lower()
    if label_clean in LABEL_TO_FIELD:
        return LABEL_TO_FIELD[label_clean]
    for key, field in LABEL_TO_FIELD.items():
        if key in label_clean:
            return field
    return None
