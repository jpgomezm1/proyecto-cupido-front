"""Portales nuevos de los grupos (25-nov-2026): Wasi con dominio propio, CRM Red y Xposure. Sin red."""
import pathlib

import pytest

from src.scrapers import portales as p
from src.services import disponibilidad_service as ds

FIX = pathlib.Path(__file__).parent / "fixtures" / "portales"


def _html(nombre: str) -> str:
    return (FIX / nombre).read_text(encoding="utf-8")


# ── Wasi con dominio propio ────────────────────────────────────────────────────

@pytest.mark.parametrize("url, esperado", [
    ("https://habitarpropiedadraiz.com/apartamento-venta-loma-de-los-balsos-medellin/10289973?shared=whatsapp",
     "https://info.wasi.co/apartamento-venta-loma-de-los-balsos-medellin/10289973"),
    ("http://gustavoarangorealestate.inmo.co/apartamento-venta-medellin/10588451?shared=whatsapp",
     "https://info.wasi.co/apartamento-venta-medellin/10588451"),
    ("https://gouseinmobiliaria.inmo.co/casa-campestre-venta-vereda-pantanillo-el-retiro/9907512",
     "https://info.wasi.co/casa-campestre-venta-vereda-pantanillo-el-retiro/9907512"),
    ("https://vitrina.ejemplo.co/apartamento-arriendo-laureles-medell%C3%ADn/10446209/",
     "https://info.wasi.co/apartamento-arriendo-laureles-medellín/10446209"),
])
def test_wasi_canonico(url, esperado):
    assert p.wasi_canonico(url) == esperado


@pytest.mark.parametrize("url", [
    "https://info.wasi.co/apartamento-venta-medellin/10588451",      # ya es Wasi: lo toma el patrón de siempre
    "https://gouseinmobiliaria.inmo.co/",                             # portada, no una ficha
    "https://www.fincaraiz.com.co/inmueble/apartamento-en-venta/laureles/medellin/10012345",
    "https://app.lobbieapp.com/inmueble/1iMN?a=1",
    "https://www.instagram.com/p/apartamento-venta-x/1234567",
    "https://habitarpropiedadraiz.com/nosotros",
    None,
])
def test_wasi_canonico_no_aplica(url):
    assert p.wasi_canonico(url) is None


def test_link_soportado_en_mensaje():
    msg = "Hermoso apto 🔥 https://habitarpropiedadraiz.com/apartamento-venta-loma-de-los-balsos-medellin/10289973?shared=whatsapp"
    assert p.link_soportado(msg)["url"] == "https://info.wasi.co/apartamento-venta-loma-de-los-balsos-medellin/10289973"
    crm = p.link_soportado("Mira esta ficha: https://ficha.crmred.co/WSVB-6TK4?contacto=0.")
    assert crm == {"portal": "crmred", "url": "https://ficha.crmred.co/WSVB-6TK4",
                   "original": "https://ficha.crmred.co/WSVB-6TK4?contacto=0"}
    mls = p.link_soportado("https://red.redinmobiliariamls.com/listing/Sabaneta/Aves-Marias/368qj?locale=es_CO&u=1373541&pm")
    assert mls["portal"] == "xposure"
    assert mls["url"] == "https://red.redinmobiliariamls.com/listing/Sabaneta/Aves-Marias/368qj?u=1373541"
    assert p.link_soportado("Sígueme https://www.instagram.com/reel/abc/") is None


# ── CRM Red ────────────────────────────────────────────────────────────────────

def test_parse_crmred():
    d = p.parse_crmred(_html("crmred_ficha.html"), "https://ficha.crmred.co/WSVB-6TK4")
    assert d["codigo_propiedad"] == "CRMRED-WSVB-6TK4"
    assert d["fuente"] == "CRMRed"
    assert d["tipo_negocio"] == "Venta" and d["tipo_propiedad"] == "Apartamento"
    assert d["precio"] == 1_850_000_000 and d["administracion"] == 1_543_000
    assert (d["habitaciones"], d["banos"], d["parqueaderos"], d["estrato"]) == (2, 3, 3, 6)
    assert d["area_construida"] == 211
    assert d["zona"] and d["ciudad"] == "Medellín"
    assert round(d["latitud"], 3) == 6.213 and round(d["longitud"], 3) == -75.568
    assert d["total_imagenes"] == 18 and d["imagen_principal"].startswith("https://crmred-bucket")
    assert d["descripcion"] and d["total_amenidades"] > 10


def test_parse_crmred_no_disponible():
    assert p.parse_crmred(_html("crmred_no_disponible.html"), "https://ficha.crmred.co/ZZZZ-9999") is None


# ── Xposure ────────────────────────────────────────────────────────────────────

def test_parse_xposure():
    url = "https://red.redinmobiliariamls.com/listing/Sabaneta/Aves-Marias/368qj?u=1373541"
    d = p.parse_xposure(_html("xposure_ficha.html"), url)
    assert d["codigo_propiedad"] == "MLS-265128"
    assert d["precio"] == 640_000_000 and d["tipo_negocio"] == "Venta"
    assert d["tipo_propiedad"] == "Apartamento"
    assert (d["habitaciones"], d["banos"], d["parqueaderos"], d["piso"]) == (3, 2, 4, 6)
    assert d["area_construida"] == 115 and d["ano_construccion"] == 2016
    assert d["administracion"] == 900_000 and d["predial"] == 500_000
    assert d["ciudad"] == "Sabaneta" and d["zona"]
    assert d["telefono"] == "3206896154"
    assert d["total_imagenes"] > 5 and d["descripcion"].startswith("Espectacular")


def test_parse_xposure_sin_tabla():
    assert p.parse_xposure("<html><title>Login</title></html>", "x") is None


# ── Verificación de disponibilidad ─────────────────────────────────────────────

def test_portal_de_disponibilidad():
    assert ds.portal_de("https://ficha.crmred.co/WSVB-6TK4") == "crmred"
    assert ds.portal_de("https://red.redinmobiliariamls.com/listing/a/b/c?u=1") == "xposure"


def test_detectores():
    assert ds._crmred(200, "https://ficha.crmred.co/WSVB-6TK4", _html("crmred_ficha.html"))[0] == ds.VIVO
    assert ds._crmred(404, "https://ficha.crmred.co/ZZZZ-9999", _html("crmred_no_disponible.html"))[0] == ds.MUERTO
    assert ds._crmred(200, "https://ficha.crmred.co/x", "<html></html>")[0] == ds.INCIERTO
    assert ds._xposure(200, "https://red.redinmobiliariamls.com/listing/a", _html("xposure_ficha.html"))[0] == ds.VIVO
    assert ds._xposure(200, "https://medellin.xposureapp.com/portal/Login", "")[0] == ds.INCIERTO


def test_leer_precio():
    assert ds.leer_precio("crmred", _html("crmred_ficha.html")) == 1_850_000_000
    assert ds.leer_precio("xposure", _html("xposure_ficha.html")) == 640_000_000
