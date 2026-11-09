"""Calidad del aviso: el precio se compara solo contra inmuebles parecidos y se dice contra cuáles
(feedback VIP 6 y 9-nov: «me califica carito… ¿frente a qué?»). Sin BD."""
from src.services import radar_service as r


def _x(i, area, m2, hab=3, tipo="apartamento", barrio=1, ano=None, clave="simon bolivar"):
    return {"id": i, "tipo": tipo, "area": area, "precio": area * m2, "m2": m2, "hab": hab, "ano": ano,
            "barrio_id": barrio, "clave": clave, "titulo": f"Apto {i}", "codigo_propiedad": str(i)}


OBJ = {"id": 0, "tipo": "apartamento", "area": 60, "hab": 2, "ano": None, "barrio_id": 1, "barrio": "Simón Bolívar"}


def test_no_mezcla_tamanos():
    # Grandes y baratos por m² (los que antes hundían el típico) vs pequeños parecidos.
    pool = [_x(i, 180, 5e6) for i in range(1, 9)] + [_x(i, 58, 8.5e6, hab=2) for i in range(10, 16)]
    c = r.parecidos(OBJ, pool, vecinos=lambda b: {b})
    assert c["n"] == 6 and c["mediana_m2"] == 8.5e6
    assert c["criterio"] == "apartamentos de 45–75 m², 1–3 hab en Simón Bolívar"
    assert len(c["ejemplos"]) == 5 and not c["alrededores"]


def test_si_no_alcanza_en_el_barrio_mira_alrededores():
    pool = [_x(i, 60, 8e6, hab=2) for i in range(1, 3)] + [_x(i, 62, 9e6, hab=2, barrio=2) for i in range(3, 8)]
    c = r.parecidos(OBJ, pool, vecinos=lambda b: {1, 2})
    assert c["alrededores"] and c["criterio"].endswith("en Simón Bolívar y alrededores") and c["n"] == 7


def test_con_ano_compara_por_antiguedad():
    pool = [_x(i, 60, 7e6, hab=2, ano=1985) for i in range(1, 7)] + [_x(i, 60, 10e6, hab=2, ano=2019) for i in range(7, 13)]
    c = r.parecidos({**OBJ, "ano": 2020}, pool, vecinos=lambda b: {b})
    assert c["mediana_m2"] == 10e6 and "construidos entre 2010 y 2030" in c["criterio"]


def test_pocos_parecidos_no_califica():
    pool = [_x(i, 60, 8e6, hab=2) for i in range(1, 4)] + [_x(i, 60, 8e6, tipo="casa") for i in range(4, 12)]
    assert r.parecidos(OBJ, pool, vecinos=lambda b: {b}) is None


def test_sin_barrio_del_catalogo_usa_el_nombre():
    pool = [_x(i, 60, 8e6, hab=2, barrio=None) for i in range(1, 7)]
    c = r.parecidos({**OBJ, "barrio_id": None, "clave": "simon bolivar"}, pool, vecinos=lambda b: {b})
    assert c and c["n"] == 6 and not c["alrededores"]


def test_no_se_compara_consigo_mismo():
    pool = [_x(0, 60, 99e6, hab=2)] + [_x(i, 60, 8e6, hab=2) for i in range(1, 6)]
    assert r.parecidos(OBJ, pool, vecinos=lambda b: {b})["mediana_m2"] == 8e6
