"""Referidos (migración 077): el premio sale al verificar y respeta el máximo del mes."""
from src.services import logros_service, referidos_service as r


class Cur:
    def __init__(self, fila, este_mes):
        self.fila, self.este_mes = fila, este_mes


class Db:
    def __init__(self, cur):
        self.cursor = cur
        self.conn = type("C", (), {"commit": lambda self: None})()
    def __enter__(self): return self
    def __exit__(self, *a): return False


def _armar(monkeypatch, fila, este_mes):
    cur = Cur(fila, este_mes)
    otorgados = []
    monkeypatch.setattr(r, "get_db", lambda: Db(cur))
    monkeypatch.setattr(r, "fetch_one", lambda c, sql, p: c.fila)
    monkeypatch.setattr(r, "scalar", lambda c, sql, p: c.este_mes)
    monkeypatch.setattr(logros_service, "_otorgar",
                        lambda c, uid, cod, ref, premio, ia, ver: otorgados.append((uid, cod, ref, premio, ver)) or 1)
    return otorgados


def test_premia_a_los_dos(monkeypatch):
    o = _armar(monkeypatch, {"id": 9, "referido_por": 3, "telefono_verificado": True, "ref_verificado": True, "ref_activo": True}, 0)
    assert r.premiar(9)["ok"]
    assert o == [(3, "referido", "user:9", r.PREMIO_INVITA, True), (9, "invitado", "por:3", r.PREMIO_INVITADO, True)]


def test_tope_del_mes_deja_el_logro_sin_fyns(monkeypatch):
    o = _armar(monkeypatch, {"id": 9, "referido_por": 3, "telefono_verificado": True, "ref_verificado": True, "ref_activo": True}, r.MAX_MES)
    r.premiar(9)
    assert o[0][3] == 0 and o[1][3] == r.PREMIO_INVITADO


def test_sin_invitacion_o_sin_verificar_no_premia(monkeypatch):
    o = _armar(monkeypatch, {"id": 9, "referido_por": None, "telefono_verificado": True, "ref_verificado": None, "ref_activo": None}, 0)
    assert not r.premiar(9)["ok"] and o == []
    o = _armar(monkeypatch, {"id": 9, "referido_por": 3, "telefono_verificado": False, "ref_verificado": True, "ref_activo": True}, 0)
    assert not r.premiar(9)["ok"] and o == []
