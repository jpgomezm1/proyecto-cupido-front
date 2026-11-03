"""Números anteriores (migración 073): validaciones que no tocan la BD y el cambio al número
activo en las capturas de los grupos."""
import pytest

from src.services import telefonos_service as tel


def test_diez_digitos():
    assert tel._diez("+57 305 221 6166") == "3052216166"
    assert tel._diez("573052216166") == "3052216166"
    assert tel._diez(None) == ""


@pytest.mark.parametrize("malo", ["", "123", "6012345678", "abc"])
def test_numero_invalido_no_llega_a_la_bd(malo, monkeypatch):
    monkeypatch.setattr(tel, "get_db", lambda: pytest.fail("no debe abrir la BD"))
    with pytest.raises(tel.TelefonoError):
        tel.solicitar(1, malo)


def test_numero_activo_sin_numero_valido_no_consulta(monkeypatch):
    monkeypatch.setattr(tel, "get_db", lambda: pytest.fail("no debe abrir la BD"))
    assert tel.numero_activo("") is None
    assert tel.numero_activo(None) is None


def test_captura_de_grupo_pasa_al_numero_activo(monkeypatch):
    from src.core.cupido_manager import CupidoManager
    activos = {"3052216166": "+573332779323"}
    monkeypatch.setattr(tel, "numero_activo", lambda t: activos.get(tel._diez(t)))
    data = {"agente_captador_telefono": "+573052216166", "telefono": "573052216166",
            "contacto_responsable": "+573052216166"}
    CupidoManager._numeros_activos(data)
    assert set(data.values()) == {"+573332779323"}

    otro = {"agente_captador_telefono": "+573001112233", "telefono": None}
    CupidoManager._numeros_activos(otro)
    assert otro == {"agente_captador_telefono": "+573001112233", "telefono": None}
