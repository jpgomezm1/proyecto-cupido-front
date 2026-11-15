"""Registro de los links de los grupos de oferta (captura_salud, 15-nov-2026). Sin BD."""
from src.services import captura_salud as cs


def test_dominios_sin_media_ni_repetidos():
    t = ("Apto en Laureles https://www.wasi.co/apartamento/123 y otro https://wasi.co/x "
         "foto https://s3.ultramsg.com/abc.jpg https://www.fincaraiz.com.co/inmueble/9 https://wa.me/57300")
    assert cs.dominios(t) == ["wasi.co", "fincaraiz.com.co"]


def test_dominios_vacio():
    assert cs.dominios(None) == [] and cs.dominios("sin links") == []


def test_links_de_portal_orden_y_subdominios():
    t = ("1) https://inmobiliariax.wasi.co/casa/1 2) https://app.lobbieapp.com/sp/abc "
         "3) https://www.metrocuadrado.com/x 4) https://inmobiliariax.wasi.co/casa/1")
    assert cs.links_de_portal(t) == ["https://inmobiliariax.wasi.co/casa/1", "https://app.lobbieapp.com/sp/abc"]


def test_links_de_portal_sin_https():
    assert cs.links_de_portal("mira wasi.co/apto-55 ya") == ["wasi.co/apto-55"]


def test_no_confunde_dominio_parecido():
    assert cs.links_de_portal("https://notwasi.co/x https://wasi.co.evil.com/y") == []


def test_registrar_captura_exito_y_fallo(monkeypatch):
    llamados = []
    monkeypatch.setattr(cs, "registrar_link", lambda *a, **k: llamados.append(a))
    monkeypatch.setattr(cs, "resultado_de", lambda pid: "repetida" if pid == 7 else "nueva")
    cs.registrar_captura({"success": True, "propiedad_id": 7}, "wasi", "https://x.wasi.co/1", "g@g.us", "+573001112233")
    cs.registrar_captura({"success": False, "error": "No se pudo scrappear"}, "lobbie", "https://app.lobbieapp.com/sp/1", "g@g.us", None)
    cs.registrar_captura(None, "wasi", "https://wasi.co/2", None, None)
    assert llamados[0][0] == "repetida" and llamados[0][3] == 7 and llamados[0][4]["dominio"] == "x.wasi.co"
    assert llamados[1][0] == "fallo" and llamados[1][5] == "No se pudo scrappear"
    assert llamados[2][0] == "fallo" and llamados[2][5] == "Sin resultado"


def test_resultado_sin_id_es_fallo():
    assert cs.resultado_de(None) == "fallo"


def test_autor_del_mensaje():
    from src.core.whatsapp_bot import WhatsAppBot
    assert WhatsAppBot._autor({"author": "573001112233@c.us"}) == "+573001112233"
    assert WhatsAppBot._autor({"author": ""}) is None
