"""Texto del portal para el dueño y sus clientes (texto_dueno, 10-nov-2026). Sin BD."""
from src.services import texto_dueno as t


def test_firma_es_del_dueno_y_del_inmueble(monkeypatch):
    monkeypatch.setenv("FYNDER_MCP_SECRET", "x" * 32)
    w = t.firma(66627, 546)
    assert t.firma_valida(66627, 546, w)
    assert not t.firma_valida(66627, 541, w)          # otro usuario con la misma firma
    assert not t.firma_valida(66628, 546, w)          # otro inmueble
    assert not t.firma_valida(66627, 546, None) and not t.firma_valida("x", 546, w)


def test_texto_sin_telefonos_ni_links():
    limpio = t._limpio("Apto en El Poblado. Llama al 300 123 4567 o mira www.wasi.co/123 y escribe a ana@inmo.com")
    assert "300" not in limpio and "wasi.co" not in limpio and "@" not in limpio and "Poblado" in limpio
    assert t._limpio("   ") is None
