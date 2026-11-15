"""Compradores para un inmueble: reglas del 15-nov-2026 (sin BD)."""
from src.services import compradores_service as cs
from src.api.conversations import _frase_primero

FICHA = {"tipo": "Apartamento", "negocio": "venta", "zona": "El Poblado", "ciudad": "Medellín",
         "precio": 1_500_000_000, "habitaciones": 3, "banos": 3, "parqueaderos": 2, "area_m2": 124.0, "ano": 2005}
BASE = {"tipos": ["apartamento"], "zonas": ["El Poblado"], "presupuesto_max": 1_600_000_000}


def test_area_muy_lejos_descarta():
    _, _, descartado = cs.puntuar(FICHA, {**BASE, "area_min": 300})
    assert descartado


def test_area_casi_no_descarta():
    puntaje, _, descartado = cs.puntuar(FICHA, {**BASE, "area_min": 130})
    assert not descartado and puntaje >= 75


def test_dos_habitaciones_menos_no_encaja_bien():
    puntaje, _, descartado = cs.puntuar(FICHA, {**BASE, "habitaciones_min": 5})
    assert not descartado and puntaje <= 74


def test_una_habitacion_menos_puede_encajar():
    puntaje, _, _ = cs.puntuar(FICHA, {**BASE, "habitaciones_min": 4})
    assert puntaje >= 75


def test_antiguedad_conocida_y_pasada_no_encaja_bien():
    puntaje, _, _ = cs.puntuar(FICHA, {**BASE, "antiguedad_max_anios": 5})
    assert puntaje <= 74


def test_antiguedad_desconocida_no_castiga():
    puntaje, _, _ = cs.puntuar({**FICHA, "ano": None}, {**BASE, "antiguedad_max_anios": 5})
    assert puntaje >= 75


def test_resumen_sin_con_repetido_y_area_exacta():
    r = cs.resumen_pedido({**BASE, "exigencias": ["con renta"], "area_min": 115, "area_max": 115}, None)
    assert "con con" not in r and "con renta" in r
    assert "115 m²" in r and "desde 115" not in r and "hasta 115" not in r


def test_frase_primero():
    c = {"busca": "Apartamento en El Poblado · 3+ hab · hasta $1.800 M · con renta · 2+ parq.", "dias": 2}
    assert _frase_primero(c) == "El primero busca Apartamento en El Poblado · 3+ hab · hasta $1.800 M · con renta y lo pidió hace 2 días."
    assert _frase_primero({"busca": "", "dias": 0}) == "El primero lo pidió hoy."
    assert _frase_primero({"busca": "", "dias": 999}) == ""


def test_top_son_cinco():
    assert cs.TOP == 5
