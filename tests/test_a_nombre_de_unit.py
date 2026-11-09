"""Traer por link: un número anterior del agente no es «otro agente» (feedback VIP 7-nov, Carolina). Sin BD."""
from contextlib import contextmanager

import pytest

from src.services import telefonos_service as ts


@pytest.fixture
def bd(monkeypatch):
    est = {"captador": "3000000009", "solicitud": None}

    class _DB:
        cursor = object()

    @contextmanager
    def get_db():
        yield _DB()

    def scalar(cur, sql, params=None):
        return est["captador"] if "FROM propiedades" in sql else est["solicitud"]

    monkeypatch.setattr(ts, "get_db", get_db)
    monkeypatch.setattr(ts, "scalar", scalar)
    return est


def test_propio(bd):
    bd["captador"] = "3105709148"
    assert ts.a_nombre_de(1, "3105709148", 9)["de"] == "propio"


def test_numero_anterior_pendiente(bd):
    bd["solicitud"] = "pendiente"
    assert ts.a_nombre_de(1, "3105709148", 9) == {"de": "numero_anterior", "solicitud": "pendiente"}


def test_otro_agente_no_dice_mas(bd):
    assert ts.a_nombre_de(1, "3105709148", 9) == {"de": "otro", "solicitud": None}


def test_sin_verificar(bd):
    assert ts.a_nombre_de(1, "", 9)["de"] == "sin_verificar"


def test_avisa_al_equipo_sin_el_numero_completo(monkeypatch):
    from src.services import correo_service
    enviados = []
    monkeypatch.setattr(correo_service, "enviar", lambda para, asunto, html_, texto, etiqueta, **k: enviados.append((asunto, texto)))
    ts._avisar_equipo("Carolina", "3001119203", 36)
    asunto, texto = enviados[0]
    assert "Carolina" in asunto and "36" in asunto and "9203" in texto and "3001119203" not in texto


def test_si_el_correo_falla_la_solicitud_sigue(monkeypatch):
    from src.services import correo_service

    def falla(*a, **k):
        raise RuntimeError("sin red")
    monkeypatch.setattr(correo_service, "enviar", falla)
    ts._avisar_equipo(None, "3001119203", 0)   # no lanza
