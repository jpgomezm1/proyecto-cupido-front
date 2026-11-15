"""Quién vio tu link: las listas compartidas (15-nov-2026). Sin BD."""
from src.api import shared_selections as ss
from src.api import chat_auth
from src.services import marca_service


def _capturar(monkeypatch, quien):
    llamadas = []
    monkeypatch.setattr(chat_auth, "get_current_user", lambda: quien)
    monkeypatch.setattr(marca_service, "registrar_vista", lambda *a: llamadas.append(a))
    return llamadas


def test_cliente_abre_lista_queda_a_nombre_del_agente(monkeypatch):
    ll = _capturar(monkeypatch, None)
    ss._registrar_vista_lista({"user_id": 554}, "abc", None, 6)
    assert ll == [(554, "lista", "lista:abc", "la lista de 6 inmuebles")]


def test_lista_de_un_cliente_lleva_su_nombre(monkeypatch):
    ll = _capturar(monkeypatch, None)
    ss._registrar_vista_lista({"user_id": 554}, "abc", {"cliente": "Ana"}, 3)
    assert ll[0][3] == "la lista para Ana"


def test_el_agente_revisando_su_link_no_cuenta(monkeypatch):
    ll = _capturar(monkeypatch, {"id": 554})
    ss._registrar_vista_lista({"user_id": 554}, "abc", None, 6)
    assert ll == []


def test_sin_dueno_no_hace_nada(monkeypatch):
    ll = _capturar(monkeypatch, None)
    ss._registrar_vista_lista({"user_id": None}, "abc", None, 6)
    assert ll == []
