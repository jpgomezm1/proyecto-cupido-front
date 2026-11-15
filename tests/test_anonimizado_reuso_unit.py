"""Avisos repetidos: se reutiliza el texto ya anonimizado (15-nov-2026). Sin BD."""
from src.db.database import DatabaseManager


class _Cur:
    def __init__(self, fila):
        self.fila, self.sql = fila, None
    def execute(self, sql, params=None):
        self.sql = sql
    def fetchone(self):
        return self.fila


def _db(fila):
    db = DatabaseManager.__new__(DatabaseManager)
    db.cursor = _Cur(fila)
    db.conn = None
    return db


FILA = {"titulo": "Apto anonimizado", "descripcion": "Descripción anonimizada", "titulo_original": "Venta apto",
        "descripcion_original": "Lindo apto  en Laureles\ncon balcón", "anonimizado_version": 2,
        "anonimizado_at": "2026-11-01 10:00:00"}


def test_mismo_texto_reutiliza():
    p = {"codigo_propiedad": "123", "titulo": "Venta apto", "descripcion": "Lindo apto en Laureles con balcón"}
    assert _db(FILA)._reusar_anonimizado(p) is True
    assert p["titulo"] == "Apto anonimizado" and p["descripcion"] == "Descripción anonimizada"
    assert p["anonimizado_version"] == 2 and p["descripcion_original"] == FILA["descripcion_original"]


def test_texto_cambiado_vuelve_a_anonimizar():
    p = {"codigo_propiedad": "123", "titulo": "Venta apto", "descripcion": "Ahora con nuevo precio"}
    assert _db(FILA)._reusar_anonimizado(p) is False and "anonimizado_version" not in p


def test_nuevo_no_hay_fila():
    p = {"codigo_propiedad": "999", "descripcion": "x"}
    assert _db(None)._reusar_anonimizado(p) is False


def test_sin_codigo():
    assert _db(FILA)._reusar_anonimizado({"descripcion": "x"}) is False
