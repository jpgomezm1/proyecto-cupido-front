"""Arriendos (15-nov-2026): Findy responde de una, sin IA, y marca la demanda."""
from src.services import busqueda as b


def test_detecta_arriendo():
    for t in ["Hay apartamentos o casas en arriendo?", "Busco apto para arrendar en Laureles", "alquiler en Envigado",
              "MAX $13M de canon"]:
        assert b.pide_arriendo(t), t


def test_no_confunde_con_venta():
    for t in ["Apto en Laureles hasta 600 millones", "apartamento en venta o arriendo en Belén",
              "casa para comprar, hoy está en arriendo"]:
        assert not b.pide_arriendo(t), t


def test_responde_sin_ia(monkeypatch):
    def no_llamar(*a, **k):
        raise AssertionError("no debía llamar a la IA")
    monkeypatch.setattr(b, "buscar", no_llamar)
    r = b.buscar_compat("¿Hay casas en arriendo en Sabaneta?")
    assert r["arriendo"] is True and r["search_type"] == "no_es_busqueda"
    assert r["mensaje_usuario"] == b.MENSAJE_ARRIENDO and r["results"] == []
