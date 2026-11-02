"""La zona pedida no se cuela por palabras genéricas ni por otro municipio (bug del encargo de Hernán:
«Laureles Campestre» y «Envigado lomas de los mesa» salían como El Poblado con 92 % de encaje)."""
from types import SimpleNamespace

import pytest

from src.services import busqueda as b

CLAVES_POBLADO = {"poblado", "campestre", "lomas", "vegas", "santa maria angeles", "poblado castropol"}


@pytest.fixture(autouse=True)
def gazetteer_falso(monkeypatch):
    g = SimpleNamespace(municipios={"medellin": "Medellín", "envigado": "Envigado", "rionegro": "Rionegro"})
    monkeypatch.setattr(b, "gazetteer", lambda: g)


def en_poblado(**p):
    return b._en_zona("El Poblado", CLAVES_POBLADO, "medellin", p)


def test_subbarrio_generico_en_el_titulo_no_cuenta():
    assert not en_poblado(ciudad="Medellín", barrio="Laureles", titulo="Apartamento para la venta en Laureles Campestre")


def test_otro_municipio_no_cuenta():
    assert not en_poblado(ciudad="Envigado", barrio="Loma De Los Mesa", zona="Envigado lomas de los mesa")
    assert not en_poblado(ciudad="Envigado", barrio="Las Vegas", titulo="Apartamento en Las Vegas")


def test_los_del_poblado_siguen_contando():
    assert en_poblado(ciudad="Medellín", barrio="Castropol", titulo="Apartamento de lujo en El Poblado")
    assert en_poblado(ciudad="Medellín", barrio="Alquiler Santa Maria De Los Angeles")
    assert en_poblado(ciudad="Medellín", barrio="Lomas")
    assert en_poblado(ciudad="El Poblado", barrio="El Poblado")


def test_nombre_del_lugar_sin_palabras_de_aviso():
    assert b._nombre_lugar("Alquiler Santa Maria De Los Angeles") == "Santa Maria De Los Angeles"
    assert b._nombre_lugar("Se vende en Laureles") == "Laureles"
    assert b._nombre_lugar("Laureles") == "Laureles"
