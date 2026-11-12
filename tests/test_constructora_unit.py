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
