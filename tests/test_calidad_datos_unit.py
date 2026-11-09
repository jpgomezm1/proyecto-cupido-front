"""Calidad del aviso: qué datos faltan (feedback VIP 5-nov: «no tiene parqueadero y me lo califica mal»). Sin BD."""
from src.services.radar_service import datos_faltantes

COMPLETO = {"area_construida": 38, "habitaciones": 1, "banos": 1, "parqueaderos": 1, "estrato": 4, "administracion": 273319}


def test_completo():
    assert datos_faltantes(COMPLETO) == []


def test_sin_parqueadero_es_un_dato():
    assert datos_faltantes({**COMPLETO, "parqueaderos": 0}) == []


def test_sin_administracion_es_un_dato():
    assert datos_faltantes({**COMPLETO, "administracion": 0}) == []


def test_vacio_si_falta():
    assert datos_faltantes({**COMPLETO, "parqueaderos": None, "administracion": None}) == ["parqueaderos", "administración"]


def test_cero_en_area_o_banos_es_dato_mal_cargado():
    assert datos_faltantes({**COMPLETO, "area_construida": 0, "banos": 0, "estrato": 0}) == ["área", "baños", "estrato"]
