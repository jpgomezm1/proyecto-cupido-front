"""Catálogo del agente (catalogo_service): lectura de filtros."""
from src.services.catalogo_service import _num


def test_numeros_de_los_filtros():
    assert _num("700000000") == 700000000
    assert _num("700.000.000") == 700000000
    assert _num("3") == 3
    assert _num("") is None and _num(None) is None and _num("abc") is None and _num("-5") is None
