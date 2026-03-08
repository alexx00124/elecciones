"""
Pruebas para el extractor de datos del DOM.
Usa HTML sintético para probar cada estrategia de extracción.

Ejecutar: pytest tests/test_extractor.py -v
"""
import pytest
from app.business.extractor import extract_result


HTML_CON_TABLA = """
<html><body>
<table>
  <tr><td>Nombre</td><td>GARCIA LOPEZ CARLOS ANDRES</td></tr>
  <tr><td>Puesto de Votación</td><td>COLEGIO DISTRITAL SAN CRISTOBAL</td></tr>
  <tr><td>Dirección</td><td>CLL 19 SUR 1 - 60 ESTE</td></tr>
  <tr><td>Municipio</td><td>BOGOTÁ D.C.</td></tr>
  <tr><td>Departamento</td><td>CUNDINAMARCA</td></tr>
  <tr><td>Mesa</td><td>003</td></tr>
</table>
</body></html>
"""

HTML_CON_SELECTORES = """
<html><body>
<div data-testid="nombre-ciudadano">PEREZ RODRIGUEZ MARIA</div>
<div data-testid="puesto-votacion">ESCUELA NORMAL SUPERIOR</div>
<div data-testid="direccion-puesto">CRA 5 # 12-34</div>
<div data-testid="municipio">MEDELLÍN</div>
<div data-testid="departamento">ANTIOQUIA</div>
<div data-testid="mesa">007</div>
</body></html>
"""

HTML_NO_ENCONTRADO = """
<html><body>
<div class="alert">No se encontró información para el documento consultado.</div>
</body></html>
"""

HTML_ERROR_SERVICIO = """
<html><body>
<h1>Error interno del servidor</h1>
<p>Por favor intente más tarde.</p>
</body></html>
"""

HTML_VACIO = ""


class TestExtractResult:
    def test_extraccion_desde_tabla(self):
        result = extract_result(HTML_CON_TABLA)
        assert result["nombre"] == "GARCIA LOPEZ CARLOS ANDRES"
        assert result["puesto_votacion"] == "COLEGIO DISTRITAL SAN CRISTOBAL"
        assert result["direccion"] == "CLL 19 SUR 1 - 60 ESTE"
        assert result["municipio"] == "BOGOTÁ D.C."
        assert result["departamento"] == "CUNDINAMARCA"
        assert result["mesa"] == "003"
        assert result["extraction_success"] is True
        assert result["no_result"] is False
        assert result["page_error"] is False

    def test_extraccion_desde_selectores_css(self):
        result = extract_result(HTML_CON_SELECTORES)
        assert result["nombre"] == "PEREZ RODRIGUEZ MARIA"
        assert result["puesto_votacion"] == "ESCUELA NORMAL SUPERIOR"
        assert result["municipio"] == "MEDELLÍN"
        assert result["extraction_success"] is True

    def test_no_encontrado(self):
        result = extract_result(HTML_NO_ENCONTRADO)
        assert result["no_result"] is True
        assert result["extraction_success"] is False
        assert result["nombre"] is None

    def test_error_de_servicio(self):
        result = extract_result(HTML_ERROR_SERVICIO)
        assert result["page_error"] is True

    def test_html_vacio(self):
        result = extract_result(HTML_VACIO)
        assert result["extraction_success"] is False
        assert "vacío" in result["extraction_notes"].lower()

    def test_html_sin_datos_conocidos(self):
        result = extract_result("<html><body><p>Hola mundo</p></body></html>")
        assert result["extraction_success"] is False
        assert result["no_result"] is False
        assert result["page_error"] is False
        # Debe tener nota de que no encontró selectores
        assert len(result["extraction_notes"]) > 0

    def test_nunca_lanza_excepcion(self):
        # El extractor NUNCA debe lanzar excepción, sin importar el input
        casos_raros = [
            None,
            "no-es-html",
            "<div><<>>",
            "🎉👋",
            "<script>alert('xss')</script>",
        ]
        for caso in casos_raros:
            try:
                result = extract_result(caso or "")
                assert isinstance(result, dict)
            except Exception as e:
                pytest.fail(f"extract_result lanzó excepción con input '{caso}': {e}")
