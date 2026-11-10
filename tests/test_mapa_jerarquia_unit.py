"""Mapa: cada zona dice su comuna o municipio, y hay un nivel de comunas (feedback VIP 9-nov, Daniel:
«está comparando El Poblado con San Lucas y La Tomatera»). Sin BD."""
import pytest

from src.services import mapa_service as ms


def _inm(i, comuna=None, municipio="Medellín", tipo="barrio", lat=6.20, lng=-75.57, precio=800e6, m2=8e6):
    return {"id": i, "cat_comuna": comuna, "cat_municipio": municipio, "cat_tipo": tipo, "lat": lat, "lng": lng,
            "precio": precio, "precio_m2": m2, "tipo_propiedad": "Apartamento", "fecha_creacion": None}


def test_sin_numero():
    assert ms._sin_numero("14 - El Poblado") == "El Poblado" and ms._sin_numero("Envigado") == "Envigado"


def test_padre_por_mayoria_y_sector():
    san_lucas = [_inm(i, "14 - El Poblado") for i in range(5)] + [_inm(9, "16 - Belén")]
    p = ms._padre(san_lucas)
    assert p == {"id": "c:14 - El Poblado", "nombre": "El Poblado", "nivel": "comuna", "sector": False}
    poblado = [_inm(i, "14 - El Poblado", tipo="sector") for i in range(4)]
    assert ms._padre(poblado)["sector"] is True


def test_fuera_de_medellin_es_el_municipio():
    assert ms._padre([_inm(i, "Zona 9", municipio="Envigado") for i in range(4)])["id"] == "m:Envigado"


def test_sin_mayoria_no_inventa():
    mezcla = [_inm(1, "14 - El Poblado"), _inm(2, "16 - Belén"), _inm(3, municipio="Envigado"), _inm(4, "11 - Laureles-Estadio"),
              _inm(5, municipio="Sabaneta")]
    assert ms._padre(mezcla) is None


@pytest.fixture
def sin_poligonos(monkeypatch):
    monkeypatch.setattr(ms, "_poligonos_comunas", lambda: {"14 - El Poblado": [[-75.57, 6.20], [-75.56, 6.20], [-75.56, 6.21], [-75.57, 6.20]]})


def test_grupos_suman_sus_zonas_sin_repetir_pedidos(sin_poligonos):
    pd = {"id": "c:14 - El Poblado", "nombre": "El Poblado", "nivel": "comuna", "sector": False}
    zonas = {
        "san lucas": {"id": "san lucas", "nombre": "San Lucas", "inmuebles": 5, "_inm": [_inm(i) for i in range(5)], "padre": pd},
        "castropol": {"id": "castropol", "nombre": "Castropol", "inmuebles": 3, "_inm": [_inm(i) for i in range(10, 13)], "padre": pd},
    }
    ped = {"id": 7, "criterios": {"presupuesto_max": 900e6, "tipos": ["apartamento"]}}
    demanda = {"san lucas": [ped], "castropol": [ped, {"id": 8, "criterios": {}}]}
    g = ms._grupos(zonas, demanda)[0]
    assert g["id"] == "c:14 - El Poblado" and g["inmuebles"] == 8 and g["pedidos"] == 2   # el pedido 7 cuenta una vez
    assert g["barrios"] == ["San Lucas", "Castropol"] and g["poligono"][0] == [-75.57, 6.20]   # polígono oficial
    assert set(g["_miembros"]) == {"san lucas", "castropol"} and g["temperatura"] in ("caliente", "tibia", "fria")


def test_tiempo_de_salida_solo_con_muestra_suficiente():
    from datetime import datetime, timezone
    assert ms._dias_entre(datetime(2026, 6, 1), datetime(2026, 11, 1, tzinfo=timezone.utc)) == 153   # mezcla con y sin zona horaria
    assert ms._dias_entre(None, datetime(2026, 11, 1)) is None
    assert ms._tiempo_salida([100, 120, 140, 160]) == {"salidas": 4, "dias_salida": None}            # menos de 5: no se dice
    assert ms._tiempo_salida([100, 120, 140, 160, 300]) == {"salidas": 5, "dias_salida": 140}


def test_grupos_suman_las_salidas(sin_poligonos):
    pd = {"id": "c:14 - El Poblado", "nombre": "El Poblado", "nivel": "comuna", "sector": False}
    zonas = {
        "a": {"id": "a", "nombre": "A", "inmuebles": 4, "_inm": [_inm(i) for i in range(4)], "padre": pd, "_salidas": [90, 100, 110]},
        "b": {"id": "b", "nombre": "B", "inmuebles": 4, "_inm": [_inm(i) for i in range(4, 8)], "padre": pd, "_salidas": [200, 210]},
    }
    g = ms._grupos(zonas, {})[0]
    assert g["salidas"] == 5 and g["dias_salida"] == 110
