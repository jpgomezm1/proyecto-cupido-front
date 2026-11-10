"""Código de verificación del celular: por dónde sale (WhatsApp, SMS o ninguno) y la alerta de UltraMSG.
10-nov-2026: UltraMSG estuvo tres días desconectado y los códigos quedaban en cola sin salir. Sin BD ni red."""
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest

from src.services import captura_salud
from src.services import registro_service as svc
from src.services import sms_sender
from src.services import whatsapp_sender as ws


class _Cur:
    def execute(self, sql, params=None):
        pass


class _DB:
    cursor = _Cur()

    class conn:
        @staticmethod
        def commit():
            pass


@pytest.fixture
def entorno(monkeypatch):
    est = {"wa": [], "sms": [], "conectada": True, "sms_ok": True, "wa_falla": False}

    @contextmanager
    def get_db():
        yield _DB()

    monkeypatch.setattr(svc, "get_db", get_db)
    monkeypatch.setattr(svc, "fetch_one", lambda cur, sql, p=None: {"id": 7, "telefono": "+573001112233",
                                                                     "telefono_verificado": False, "activo": True})
    monkeypatch.setattr(svc, "scalar", lambda cur, sql, p=None: 0)
    monkeypatch.setattr(svc, "_telefono_en_otra_cuenta", lambda cur, tel, uid: False)
    monkeypatch.setattr(svc, "instancia_conectada", lambda forzar=False: est["conectada"])

    def wa(to, body):
        if est["wa_falla"]:
            raise ws.WhatsAppSendError("falló")
        est["wa"].append((to, body))
    monkeypatch.setattr(svc, "enviar_whatsapp_seguro", wa)
    monkeypatch.setattr(sms_sender, "disponible", lambda: est["sms_ok"])
    monkeypatch.setattr(sms_sender, "enviar_sms", lambda to, body: est["sms"].append((to, body)))
    return est


def test_whatsapp_conectado_sale_por_whatsapp(entorno):
    r = svc.enviar_codigo(7)
    assert r["canal"] == "whatsapp" and r["enviado"] and len(entorno["wa"]) == 1 and not entorno["sms"]


def test_whatsapp_caido_sale_por_sms(entorno):
    entorno["conectada"] = False
    r = svc.enviar_codigo(7)
    assert r["canal"] == "sms" and r["enviado"] and not entorno["wa"]
    assert entorno["sms"][0][0] == "+573001112233" and r["whatsapp_conectado"] is False


def test_si_whatsapp_falla_al_enviar_va_por_sms(entorno):
    entorno["wa_falla"] = True
    assert svc.enviar_codigo(7)["canal"] == "sms"


def test_pedir_sms_aunque_whatsapp_funcione(entorno):
    r = svc.enviar_codigo(7, canal="sms")
    assert r["canal"] == "sms" and not entorno["wa"]


def test_sin_whatsapp_ni_sms_ofrece_el_respaldo(entorno):
    entorno["conectada"], entorno["sms_ok"] = False, False
    r = svc.enviar_codigo(7)
    assert r["enviado"] is False and r["canal"] is None and r["sms_disponible"] is False


def test_nunca_por_correo(entorno):
    # Un código por correo no prueba que el celular sea suyo (y verificarlo da el control de su inventario).
    import inspect
    assert "correo_service" not in inspect.getsource(svc.enviar_codigo)


def test_alerta_whatsapp_desconectado_avisa_una_vez(monkeypatch):
    avisos = []
    monkeypatch.setattr(ws, "instancia_conectada", lambda forzar=False: False)
    import src.services.correo_service as cs
    monkeypatch.setattr(cs, "enviar", lambda *a, **k: avisos.append(a[1]))
    monkeypatch.setattr(captura_salud, "_ultimo_aviso_wa", None)
    t = datetime(2026, 11, 10, 15, tzinfo=timezone.utc)
    assert captura_salud.revisar_whatsapp(t)["avisado"]
    assert "avisado" not in captura_salud.revisar_whatsapp(t)          # no repite en la misma hora
    assert avisos == ["Fynder: WhatsApp desconectado"]
    monkeypatch.setattr(ws, "instancia_conectada", lambda forzar=False: True)
    assert captura_salud.revisar_whatsapp(t)["conectada"] and captura_salud._ultimo_aviso_wa is None


def test_estado_de_ultramsg(monkeypatch):
    class R:
        def __init__(self, estado):
            self.estado = estado

        def json(self):
            return {"status": {"accountStatus": {"status": self.estado}}}
    monkeypatch.setenv("ULTRAMSG_INSTANCE_ID", "x")
    monkeypatch.setenv("ULTRAMSG_TOKEN", "y")
    for estado, esperado in (("authenticated", True), ("standby", False), ("qr", False)):
        monkeypatch.setattr(ws.requests, "get", lambda *a, e=estado, **k: R(e))
        assert ws.instancia_conectada(forzar=True) is esperado
