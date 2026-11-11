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


def test_lote_no_pide_habitaciones_banos_ni_parqueaderos():
    lote = {"tipo_propiedad": "Lote", "area_construida": 1200, "habitaciones": 0, "banos": None, "parqueaderos": None,
            "estrato": None, "administracion": None}
    assert datos_faltantes(lote) == []
    assert datos_faltantes({**lote, "area_construida": None}) == ["área"]


def test_comercial_no_pide_habitaciones():
    local = {"tipo_propiedad": "Local comercial", "area_construida": 80, "habitaciones": None, "banos": None,
             "parqueaderos": None, "estrato": 4, "administracion": 0}
    assert datos_faltantes(local) == []
    assert datos_faltantes({**local, "estrato": None}) == ["estrato"]


def test_clase_tipo():
    from src.services.radar_service import clase_tipo
    assert clase_tipo("Lote") == "lote" and clase_tipo("Terreno") == "lote"
    assert clase_tipo("Oficina") == "comercial" and clase_tipo("Bodega") == "comercial"
    assert clase_tipo("Apartamento") is None and clase_tipo("Finca") is None and clase_tipo(None) is None
