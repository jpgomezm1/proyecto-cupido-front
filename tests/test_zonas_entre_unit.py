"""«Entre Benedictinos y Las Brujas» suma los barrios del medio (feedback VIP 9-nov, Daniel). Sin BD ni IA."""
import pytest

from src.services import barrios_service as bs
from src.services import busqueda as b


def _barrio(i, nombre, lat, lng, tipo="barrio", mun="envigado"):
    return {"id": i, "nombre": nombre, "lat": lat, "lng": lng, "tipo": tipo, "municipio": mun.title(),
            "municipio_clave": mun, "comuna": None, "clave": bs.clave(nombre)}


class _Cat:
    def __init__(self, barrios):
        self.barrios = {x["id"]: x for x in barrios}
        self.por_municipio = {}
        for x in barrios:
            self.por_municipio.setdefault(x["municipio_clave"], []).append(x)

    def por_texto(self, texto, municipio):
        k = bs.clave(texto)
        for x in self.barrios.values():
            if x["clave"] == k or x["clave"].endswith(" " + k):
                return x["id"], 1.0
        return None


@pytest.fixture(autouse=True)
def catalogo(monkeypatch):
    cat = _Cat([
        _barrio(1, "Benedictinos", 6.1781, -75.5733),
        _barrio(2, "Loma de las Brujas", 6.1612, -75.5758, tipo="sector"),
        _barrio(3, "Loma del Esmeraldal", 6.1700, -75.5740),
        _barrio(4, "Loma del Chocho", 6.1660, -75.5750),
        _barrio(5, "El Escobero", 6.1730, -75.5720),
        _barrio(6, "Zona Envigado lejos", 6.1500, -75.6200),          # fuera de la elipse
        _barrio(7, "Sector Grande", 6.1700, -75.5745, tipo="sector"),  # los sectores no se suman
        _barrio(8, "Otro municipio", 6.1700, -75.5738, mun="medellin"),
    ])
    monkeypatch.setattr(bs, "catalogo", lambda *a, **k: cat)
    return cat


def _ped(*nombres):
    return {"ubicaciones": [{"nombre": n, "municipio": "Envigado"} for n in nombres]}


def test_entre_suma_los_del_medio():
    p = _ped("Benedictinos", "Las Brujas")
    r = b.zonas_entre("Está buscando apto ENTRE Benedictinos y Las Brujas, 3 alcobas", p)
    assert r["entre"] == ["Benedictinos", "Loma de las Brujas"]
    assert set(r["agregadas"]) == {"Loma del Esmeraldal", "Loma del Chocho", "El Escobero"}
    nombres = [u["nombre"] for u in p["ubicaciones"]]
    assert nombres[:2] == ["Benedictinos", "Las Brujas"]            # «Las Brujas» no se repite como «Loma de las Brujas»
    assert all(u.get("por_cercania") for u in p["ubicaciones"][2:])


def test_desde_hasta_tambien():
    assert b.zonas_entre("desde benedictinos hasta la loma de las brujas", _ped())["agregadas"]


@pytest.mark.parametrize("texto", [
    "apto de 3 habitaciones entre 800 y 900 millones en Envigado",
    "Busco en Benedictinos, 3 hab",
    "entre semana me puede llamar",
])
def test_sin_tramo_no_toca_nada(texto):
    p = _ped("Benedictinos")
    assert b.zonas_entre(texto, p) is None and len(p["ubicaciones"]) == 1


def test_chips_marcan_lo_que_sumo_findy():
    p = _ped("Benedictinos")
    p["ubicaciones"].append({"nombre": "Loma del Chocho", "por_cercania": True})
    assert [c["texto"] for c in b.chips(p) if c["tipo"] == "zona"] == ["Benedictinos", "+ Loma del Chocho"]


def test_al_ajustar_se_conserva_la_marca():
    previo = {**_ped("Benedictinos"), "entre": ["Benedictinos", "Loma de las Brujas"]}
    previo["ubicaciones"].append({"nombre": "Loma del Chocho", "por_cercania": True})
    nuevo = _ped("Benedictinos", "Loma del Chocho")                 # la IA lo devuelve sin la marca
    b._conservar_cercania(nuevo, previo)
    assert nuevo["ubicaciones"][1].get("por_cercania") and nuevo["entre"] == previo["entre"]


def test_alrededores_no_cruza_de_comuna(monkeypatch):
    """A 1,5 km de Simón Bolívar están Laureles y La Castellana: otro mercado, otra comuna."""
    def b(i, nombre, lat, lng, comuna, tipo="barrio"):
        return {**_barrio(i, nombre, lat, lng, tipo=tipo, mun="medellin"), "comuna": comuna}
    cat = _Cat([b(86, "Simón Bolívar", 6.2530, -75.6010, "12 - La América"),
                b(87, "Santa Mónica", 6.2540, -75.6040, "12 - La América"),
                b(88, "La Castellana", 6.2570, -75.5980, "11 - Laureles-Estadio"),
                b(89, "La América", 6.2500, -75.6100, "12 - La América", tipo="sector"),
                b(90, "Lejos", 6.2300, -75.6300, "12 - La América")])
    monkeypatch.setattr(bs, "catalogo", lambda *a, **k: cat)
    assert bs.alrededores(86) == [86, 87]
