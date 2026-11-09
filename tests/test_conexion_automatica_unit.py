"""«Te conectamos» automático (migración 082): el WhatsApp a quien pidió y su respuesta SÍ / NO. Sin BD."""
from contextlib import contextmanager
from datetime import datetime

import pytest

from src.services import conexiones_service as cx


@pytest.mark.parametrize("texto, esperado", [
    ("Sí", "si"), ("si claro!", "si"), ("*SI*", "si"), ("Dale", "si"), ("ok 👍", "si"),
    ("No", "no"), ("no gracias", "no"), ("Ya no lo necesito", "no"),
    ("hola quién es", None), ("Noviembre", None), ("Siempre no", None), ("", None),
])
def test_intencion(texto, esperado):
    assert cx._intencion(texto) == esperado


def test_mensaje_presentacion_trae_inmueble_whatsapp_y_salida():
    m = cx.mensaje_presentacion("carlos pérez", datetime(2026, 11, 3), "Apartamento en Laureles · 3+ hab · hasta $600 M",
                                {"nombre": "Ana Ruiz", "marca_nombre": "Ruiz Inmobiliaria", "telefono": "+573001112233"},
                                {"titulo": "Apto en Laureles", "precio": "$580.000.000", "link": "https://getfynder.com/p/1"})
    assert m.startswith("Hola Carlos 👋")
    assert "del 3 de noviembre" in m and "grupo de WhatsApp" in m          # de dónde salió (transparencia)
    assert "*Ana Ruiz, de Ruiz Inmobiliaria*" in m and "https://getfynder.com/p/1" in m
    assert "https://wa.me/573001112233" in m
    assert "Responde *SÍ* o *NO*" in m and "no quieres más mensajes" in m


def test_mensaje_sin_inmueble_ni_celular():
    m = cx.mensaje_presentacion(None, None, "Casa en Envigado", {"nombre": "Ana"}, None)
    assert m.startswith("Hola 👋") and "wa.me" not in m and "tiene un inmueble que encaja." in m


class _Cur:
    def __init__(self):
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append((" ".join(sql.split()), params))


@pytest.fixture
def entorno(monkeypatch):
    est = {"conexiones": [], "cerradas": [], "wa": [], "avisos": [], "cur": _Cur()}

    class _DB:
        cursor = est["cur"]

        class conn:
            @staticmethod
            def commit():
                pass

    @contextmanager
    def get_db():
        yield _DB()

    monkeypatch.setattr(cx, "get_db", get_db)
    monkeypatch.setattr(cx, "fetch_all", lambda cur, sql, p=None: est["conexiones"] if "FROM conexiones" in sql else [])
    monkeypatch.setattr(cx, "fetch_one", lambda cur, sql, p=None: {"nombre": "Ana Ruiz"})
    monkeypatch.setattr(cx, "_cerrar", lambda cur, c, estado, admin, nota: est["cerradas"].append((c["id"], estado)))
    monkeypatch.setattr(cx, "_avisar_agente", lambda cur, c, estado: est["avisos"].append((c["id"], estado)))
    import src.services.whatsapp_sender as ws
    monkeypatch.setattr(ws, "enviar_whatsapp", lambda to, body: est["wa"].append((to, body)))
    return est


def test_si_acepta_y_avisa(entorno):
    entorno["conexiones"] = [{"id": 7, "user_id": 1, "pedido_id": 9}]
    r = cx.respuesta_privada("573001112233@c.us", "Sí, claro")
    assert r == {"conexiones": [7], "estado": "aceptada"}
    assert entorno["cerradas"] == [(7, "aceptada")] and entorno["avisos"] == [(7, "aceptada")]
    assert entorno["wa"][0][0] == "+573001112233" and "Ana" in entorno["wa"][0][1]


def test_no_rechaza_y_no_vuelve_a_escribir(entorno):
    entorno["conexiones"] = [{"id": 7, "user_id": 1, "pedido_id": 9}]
    assert cx.respuesta_privada("573001112233@c.us", "no gracias")["estado"] == "rechazada"
    assert any("conexiones_no_contactar" in s for s, _ in entorno["cur"].sql)


def test_mensaje_que_no_es_para_esto_se_ignora(entorno):
    entorno["conexiones"] = [{"id": 7, "user_id": 1, "pedido_id": 9}]
    assert cx.respuesta_privada("573001112233@c.us", "¿quién es?") is None
    assert not entorno["cerradas"] and not entorno["wa"]


def test_sin_conexion_pendiente_se_ignora(entorno):
    assert cx.respuesta_privada("573001112233@c.us", "Sí") is None
