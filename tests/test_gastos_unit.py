"""Gastos de la operación y cuenta con el socio (087). Sin BD."""
import datetime as dt
from src.services import gastos_service as gs


def test_meses_mensual_y_anual():
    assert list(gs._meses(dt.date(2026, 7, 1), dt.date(2026, 10, 5), "mensual")) == [(2026, 7), (2026, 8), (2026, 9), (2026, 10)]
    assert list(gs._meses(dt.date(2026, 7, 1), dt.date(2027, 8, 1), "anual")) == [(2026, 7), (2027, 7)]


def _capturar(monkeypatch, recurrentes):
    hechos = []
    monkeypatch.setattr(gs, "fetch_all", lambda cur, sql, p=None: recurrentes)
    monkeypatch.setattr(gs, "_upsert", lambda cur, fecha, prov, conc, origen, ref, monto_usd=None, monto_cop=None, notas=None:
                        hechos.append((fecha, ref, monto_usd, monto_cop)))
    return hechos


def test_recurrente_desde_el_corte(monkeypatch):
    rec = [{"id": 1, "proveedor": "Heroku", "concepto": "web", "monto": 25, "moneda": "USD", "dia_cobro": 1,
            "periodo": "mensual", "desde": dt.date(2026, 1, 1), "hasta": None}]
    hechos = _capturar(monkeypatch, rec)
    gs._cargar_recurrentes(None, dt.date(2026, 11, 15))
    # julio no: su cobro (1-jul) es antes del 11-jul; agosto a noviembre sí
    assert [h[1] for h in hechos] == ["rec:1:2026-08", "rec:1:2026-09", "rec:1:2026-10", "rec:1:2026-11"]
    assert all(h[2] == 25 and h[3] is None for h in hechos)


def test_recurrente_en_pesos_y_dia_futuro(monkeypatch):
    rec = [{"id": 2, "proveedor": "Dominio", "concepto": "x", "monto": 80000, "moneda": "COP", "dia_cobro": 20,
            "periodo": "mensual", "desde": dt.date(2026, 10, 1), "hasta": None}]
    hechos = _capturar(monkeypatch, rec)
    gs._cargar_recurrentes(None, dt.date(2026, 11, 15))
    assert [h[1] for h in hechos] == ["rec:2:2026-10"] and hechos[0][3] == 80000   # el 20-nov aún no llega


class _Cur:
    def __init__(self, existentes=()):
        self.existentes, self.borrados = set(existentes), []
    def execute(self, sql, p=None):
        if sql.startswith("DELETE"): self.borrados.append(p[0])


def test_oficial_reemplaza_estimado(monkeypatch):
    hechos = []
    monkeypatch.setattr(gs, "_upsert", lambda cur, fecha, prov, conc, origen, ref, monto_usd=None, monto_cop=None, notas=None:
                        hechos.append((ref, origen, monto_usd)))
    cur = _Cur(existentes={"anthropic:2026-11-10"})
    monkeypatch.setattr(gs, "fetch_one", lambda c, sql, p=None: {"x": 1} if p and p[0] in c.existentes else None)
    hoy = dt.date(2026, 11, 15)
    oficial = {dt.date(2026, 11, 10): 2.5, dt.date(2026, 11, 15): 9.0, dt.date(2026, 7, 1): 3.0}
    estimado = {dt.date(2026, 11, 10): 2.0, dt.date(2026, 11, 14): 1.2}
    n = gs._cargar_ia(cur, "Anthropic", "anthropic", oficial, estimado, hoy)
    assert ("anthropic:2026-11-10", "api", 2.5) in hechos           # oficial
    assert "anthropic-est:2026-11-10" in cur.borrados               # y se borra su estimado
    assert ("anthropic-est:2026-11-14", "estimado", 1.2) in hechos  # sin oficial: queda el estimado
    assert not any("2026-11-15" in h[0] and h[1] == "api" for h in hechos)  # hoy aún no cierra
    assert not any("2026-07-01" in h[0] for h in hechos)            # antes del corte no cuenta
    assert n == {"api": 1, "estimado": 1}
