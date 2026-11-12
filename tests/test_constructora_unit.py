"""Vista de constructora (piloto Conaltura): el cruce con pedidos ya cargados, sin BD."""
from datetime import datetime, timedelta

from src.services import compradores_service as cs

FICHA = {"id": 1, "tipo": "Apartamento", "negocio": "venta", "ciudad": "Medellín", "zona": "El Poblado",
         "precio": 800_000_000, "habitaciones": 3, "banos": 2, "parqueaderos": 1, "area_m2": 95,
         "amenidades": [], "texto": "Apartamento en El Poblado"}


def _pedido(i, crit, dias=3):
    return {"id": i, "texto_pedido": f"Busco {i}", "presupuesto_estimado": None,
            "fecha_captura": datetime.now() - timedelta(days=dias), "criterios": crit, "desbloqueable": True}


def test_sin_pedidos():
    r = cs.buscar_compradores(None, FICHA, filas=[], limit=0)
    assert r["total_found"] == 0 and r["conteos"]["mejor"] is None


def test_cruza_pedidos_cargados_sin_bd():
    encaja = {"tipos": ["apartamento"], "zonas": ["El Poblado"], "ciudades": ["Medellín"],
              "presupuesto_max": 900_000_000, "habitaciones_min": 2}
    no_encaja = {"tipos": ["apartamento"], "zonas": ["El Poblado"], "ciudades": ["Medellín"],
                 "presupuesto_max": 300_000_000}
    r = cs.buscar_compradores(None, FICHA, filas=[_pedido(1, encaja), _pedido(2, no_encaja)], limit=5)
    assert [c["pedido_id"] for c in r["compradores"]] == [1]
    assert r["conteos"]["mejor"] == r["compradores"][0]["score"] >= cs.PUNTAJE_MINIMO


def test_muy_por_debajo_del_presupuesto_no_encaja():
    crit = {"tipos": ["apartamento"], "zonas": ["El Poblado"], "ciudades": ["Medellín"], "presupuesto_max": 1_700_000_000}
    _, _, descartado = cs.puntuar({**FICHA, "precio": 365_000_000}, crit)
    assert descartado
    puntaje, razones, descartado = cs.puntuar({**FICHA, "precio": 1_000_000_000}, crit)
    assert not descartado and any(r["criterio"] == "presupuesto" and r["ok"] is None for r in razones)


def test_por_debajo_del_minimo_no_encaja():
    crit = {"tipos": ["apartamento"], "ciudades": ["Medellín"], "presupuesto_min": 1_200_000_000,
            "presupuesto_max": 1_500_000_000}
    assert cs.puntuar(FICHA, crit)[2]
