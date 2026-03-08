"""
Pruebas unitarias para file_loader.py.
No requieren browser ni DB. Puras pruebas de lógica de negocio.

Ejecutar: pytest tests/test_file_loader.py -v
"""
import io
import uuid
from pathlib import Path

import pandas as pd
import pytest

from app.business.file_loader import (
    LoadResult,
    _CEDULA_PATTERN,
    load_file,
)
from app.persistence.models import RecordStatus


# --- Tests de validación de formato ---

class TestCedulaPattern:
    def test_cedula_valida_6_digitos(self):
        assert _CEDULA_PATTERN.match("123456")

    def test_cedula_valida_10_digitos(self):
        assert _CEDULA_PATTERN.match("1234567890")

    def test_cedula_vacia_invalida(self):
        assert not _CEDULA_PATTERN.match("")

    def test_cedula_con_letras_invalida(self):
        assert not _CEDULA_PATTERN.match("123ABC")

    def test_cedula_muy_corta_invalida(self):
        assert not _CEDULA_PATTERN.match("12345")

    def test_cedula_muy_larga_invalida(self):
        assert not _CEDULA_PATTERN.match("12345678901")

    def test_cedula_con_puntos_invalida(self):
        # Los puntos se deben limpiar ANTES de la validación (en el loader)
        assert not _CEDULA_PATTERN.match("1.234.567")


# --- Tests de carga de archivo ---

def make_excel_file(data: dict, tmp_path: Path) -> Path:
    """Helper: crea un Excel temporal con los datos dados."""
    df = pd.DataFrame(data)
    path = tmp_path / "test.xlsx"
    df.to_excel(path, index=False)
    return path


def make_csv_file(data: dict, tmp_path: Path, encoding="utf-8") -> Path:
    df = pd.DataFrame(data)
    path = tmp_path / "test.csv"
    df.to_csv(path, index=False, encoding=encoding)
    return path


class TestLoadFile:
    def test_carga_basica_excel(self, tmp_path):
        path = make_excel_file({"cedula": ["12345678", "87654321"]}, tmp_path)
        result = load_file(path, job_id=str(uuid.uuid4()))
        assert result.valid_count == 2
        assert result.invalid_count == 0
        assert result.duplicate_count == 0
        assert len(result.records) == 2
        assert all(r.status == RecordStatus.PENDING for r in result.records)

    def test_carga_basica_csv(self, tmp_path):
        path = make_csv_file({"cedula": ["12345678", "87654321"]}, tmp_path)
        result = load_file(path, job_id=str(uuid.uuid4()))
        assert result.valid_count == 2

    def test_duplicados_eliminados(self, tmp_path):
        path = make_excel_file(
            {"cedula": ["12345678", "12345678", "87654321"]}, tmp_path
        )
        result = load_file(path, job_id=str(uuid.uuid4()))
        assert result.duplicate_count == 1
        assert result.valid_count == 2
        assert len(result.records) == 2

    def test_cedulas_invalidas_marcadas(self, tmp_path):
        path = make_excel_file(
            {"cedula": ["12345678", "abc", "123", ""]}, tmp_path
        )
        result = load_file(path, job_id=str(uuid.uuid4()))
        assert result.valid_count == 1
        assert result.invalid_count == 3
        invalid_records = [r for r in result.records if r.status == RecordStatus.INVALID]
        assert len(invalid_records) == 3

    def test_columna_cedula_case_insensitive(self, tmp_path):
        path = make_excel_file({"CEDULA": ["12345678"]}, tmp_path)
        result = load_file(path, job_id=str(uuid.uuid4()))
        assert result.valid_count == 1

    def test_columna_faltante_retorna_error(self, tmp_path):
        path = make_excel_file({"documento": ["12345678"]}, tmp_path)
        result = load_file(path, job_id=str(uuid.uuid4()))
        assert result.valid_count == 0
        assert len(result.errors) > 0
        assert "cedula" in result.errors[0].lower()

    def test_cedula_con_puntos_limpiados(self, tmp_path):
        # Algunos archivos vienen con "1.234.567" — debe limpiarse y quedar válida
        path = make_excel_file({"cedula": ["1.234.567"]}, tmp_path)
        result = load_file(path, job_id=str(uuid.uuid4()))
        assert result.valid_count == 1
        assert result.records[0].cedula == "1234567"

    def test_archivo_inexistente_retorna_error(self, tmp_path):
        result = load_file(tmp_path / "noexiste.xlsx", job_id=str(uuid.uuid4()))
        assert result.valid_count == 0
        assert len(result.errors) > 0

    def test_extension_invalida_retorna_error(self, tmp_path):
        bad_file = tmp_path / "archivo.txt"
        bad_file.write_text("cedula\n12345678\n")
        result = load_file(bad_file, job_id=str(uuid.uuid4()))
        assert result.valid_count == 0
        assert len(result.errors) > 0

    def test_job_id_asignado_correctamente(self, tmp_path):
        job_id = str(uuid.uuid4())
        path = make_excel_file({"cedula": ["12345678"]}, tmp_path)
        result = load_file(path, job_id=job_id)
        assert all(r.job_id == job_id for r in result.records)

    def test_records_tienen_uuid_unico(self, tmp_path):
        path = make_excel_file({"cedula": ["12345678", "87654321"]}, tmp_path)
        result = load_file(path, job_id=str(uuid.uuid4()))
        ids = [r.id for r in result.records]
        assert len(ids) == len(set(ids))
