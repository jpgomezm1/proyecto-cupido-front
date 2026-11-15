"""Llave principal (grants) con respaldo pago (15-nov-2026). Sin red."""
import time
import pytest
from src.core import llave_anthropic as L


@pytest.fixture(autouse=True)
def _limpio(monkeypatch):
    monkeypatch.setattr(L, "_PRINCIPAL", "sk-principal")
    monkeypatch.setattr(L, "_RESPALDO", "sk-respaldo")
    monkeypatch.setattr(L, "_estado", {"activa": "respaldo", "ultima_revision": 0.0})
    monkeypatch.setattr(L, "_registrar", lambda *a: None)


def _crear(ok=True, sin_saldo=False):
    def crear(_recurso, **kw):
        if sin_saldo:
            raise RuntimeError("Your credit balance is too low to access the Anthropic API")
        if not ok:
            raise RuntimeError("timeout")
    return crear


def test_vuelve_a_la_principal_cuando_tiene_saldo(monkeypatch):
    monkeypatch.setattr(L, "_CREAR_ORIGINAL", _crear())
    assert L.revisar() == "principal" and L.llave_activa() == "sk-principal"


def test_sin_saldo_usa_respaldo(monkeypatch):
    monkeypatch.setattr(L, "_estado", {"activa": "principal", "ultima_revision": 0.0})
    monkeypatch.setattr(L, "_CREAR_ORIGINAL", _crear(sin_saldo=True))
    assert L.revisar() == "respaldo" and L.llave_activa() == "sk-respaldo"


def test_error_de_red_no_cambia(monkeypatch):
    monkeypatch.setattr(L, "_CREAR_ORIGINAL", _crear(ok=False))
    assert L.revisar() == "respaldo"


def test_solo_revisa_cada_8_horas(monkeypatch):
    llamadas = []
    monkeypatch.setattr(L, "_CREAR_ORIGINAL", lambda _recurso, **k: llamadas.append(1))
    L.revisar(); L.revisar(); L.revisar()
    assert len(llamadas) == 1
    L._estado["ultima_revision"] = time.time() - 8 * 3600 - 1
    L.revisar()
    assert len(llamadas) == 2


def test_sin_respaldo_no_hace_nada(monkeypatch):
    monkeypatch.setattr(L, "_RESPALDO", "")
    monkeypatch.setattr(L, "_CREAR_ORIGINAL", lambda _recurso, **k: (_ for _ in ()).throw(AssertionError("no debía probar")))
    assert L.revisar() == "respaldo"
