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


# ── equipo y leads detectados (migración 085) ─────────────────────────────

from src.services import constructora_service as cons  # noqa: E402


def test_conteo_por_quien_lo_tiene():
    leads = {1: {}, 2: {}, 3: {}, 4: {}, 5: {}}
    estados = {2: {"estado": "contactado", "asignado_a": 10}, 3: {"estado": "nuevo", "asignado_a": 11},
               4: {"estado": "descartado", "asignado_a": 10}, 5: {"estado": "interesado", "asignado_a": 11}}
    n = cons._conteo(leads, estados, uid=10)
    assert (n["libres"], n["mios"], n["equipo"]) == (1, 1, 2)
    assert n["descartado"] == 1 and n["total"] == 5 and n["en_gestion"] == 2


def test_solo_se_ve_lo_que_el_detector_valido():
    leads = {1: {}, 2: {}, 3: {}}
    estados = {1: {"visible": True}, 2: {"visible": False}}
    assert set(cons._visibles(leads, estados, detecta=True)) == {1}
    # Antes de la primera corrida del detector se ve todo el cruce.
    assert set(cons._visibles(leads, estados, detecta=False)) == {1, 2, 3}


def test_jev_sin_llave_no_esconde_nada(monkeypatch):
    from src.services import busqueda_jev
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    assert busqueda_jev.calificar([{"texto": "x", "pedido": {}, "inmueble": "y"}] * 2) == [None, None]


def test_inmueble_corto_para_jev():
    pr = {"nombre": "Livorno", "zona": "Loma de San José", "ciudad": "Sabaneta", "descripcion": "Proyecto nuevo",
          "_constructora": "Conaltura",
          "tipologias": [{"id": 7, "nombre": "Tipo B", "tipo": "Apartamento", "precio": 461_000_000, "area": 55.0,
                          "habitaciones": 2, "banos": 2, "parqueaderos": 1}]}
    t = cons._inmueble_corto(pr, 7)
    assert "Loma de San José, Sabaneta" in t and "55 m²" in t and "Conaltura" in t


# ── lo que exige el pedido, visible antes de la llave (feedback 12-nov) ───

def test_resumen_trae_los_requisitos_del_pedido():
    c = {"tipos": ["apartamento"], "zonas": ["El Poblado"], "antiguedad_max_anios": 5, "estados": ["remodelado", "nuevo"],
         "exigencias": ["piscina", "salón social"], "excluye": ["cuarto_servicio"]}
    r = cs.resumen_pedido(c)
    assert "máx. 5 años de construido" in r and "remodelado o nuevo" in r
    assert "con piscina y salón social" in r and "sin cuarto de servicio" in r


def test_antiguedad_contra_el_ano_del_inmueble():
    crit = {"tipos": ["apartamento"], "zonas": ["El Poblado"], "ciudades": ["Medellín"], "antiguedad_max_anios": 5}
    _, raz, _ = cs.puntuar({**FICHA, "ano": 2008}, crit)
    fila = next(f for f in cs.detalle_encaje({**FICHA, "ano": 2008}, crit, raz) if f["criterio"] == "Antigüedad")
    assert fila["estado"] == "no" and fila["tuyo"] == "Construido en 2008"
    _, raz, _ = cs.puntuar(FICHA, crit)   # sin año: por confirmar
    assert next(r for r in raz if r["criterio"] == "antiguedad")["ok"] is None
