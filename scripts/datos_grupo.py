"""
Datos del mercado para el mensaje del grupo de agentes (skill `fynder-dato-del-grupo`).

Solo lectura. Saca de la base lo que se movió en los grupos de WhatsApp y en el
inventario en los últimos N días, para que el skill elija UN dato y lo convierta
en un mensaje corto.

Uso (desde proyecto-cupido-front/):
    PYTHONIOENCODING=utf-8 venv/Scripts/python -X utf8 scripts/datos_grupo.py [--dias 7] [--ciudad medellin]
"""
from __future__ import annotations

import argparse
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from src.services.db import get_db  # noqa: E402

GRUPO = "grupo_id LIKE '%%@g.us'"
PROP_GRUPO = "(p.grupo_origen IS NOT NULL OR p.mensaje_original_grupo IS NOT NULL)"


def millones(v, decimales: int = 0) -> str:
    if v is None:
        return "—"
    m = float(v) / 1_000_000
    txt = f"{m:,.{decimales}f}".replace(",", "_").replace(".", ",").replace("_", ".")
    return f"${txt} millones"


def filas(cur, sql, params):
    cur.execute(sql, params)
    return [dict(r) for r in cur.fetchall()]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dias", type=int, default=7)
    args = ap.parse_args()
    d = {"d": str(args.dias)}
    intervalo = "now() - (%(d)s || ' days')::interval"

    with get_db() as db:
        cur = db.cursor

        # 1. Movimiento de los grupos
        mov = filas(cur, f"""
            SELECT
              (SELECT count(DISTINCT left(texto_pedido, 80)) FROM pedidos WHERE {GRUPO} AND fecha_captura > {intervalo}
                 AND COALESCE((criterios->>'es_pedido')::boolean, true)) AS pedidos,
              (SELECT count(DISTINCT agente_telefono) FROM pedidos WHERE {GRUPO} AND fecha_captura > {intervalo}) AS agentes_pedidos,
              (SELECT count(*) FROM pedidos WHERE {GRUPO} AND fecha_captura > {intervalo} AND criterios->>'negocio' = 'arriendo') AS pedidos_arriendo,
              (SELECT count(*) FROM propiedades p WHERE {PROP_GRUPO} AND p.fecha_creacion > {intervalo}
                 AND NOT COALESCE(p.es_prueba, false)) AS inmuebles,
              (SELECT count(DISTINCT agente_captador_telefono) FROM propiedades p WHERE {PROP_GRUPO}
                 AND p.fecha_creacion > {intervalo}) AS agentes_inmuebles,
              (SELECT count(DISTINCT grupo_id) FROM pedidos WHERE {GRUPO} AND fecha_captura > {intervalo}) AS grupos
        """, d)[0]
        print(f"== MOVIMIENTO EN LOS GRUPOS (últimos {args.dias} días)")
        print(f"pedidos de compradores: {mov['pedidos']} (de {mov['agentes_pedidos']} agentes; arriendo: {mov['pedidos_arriendo']})")
        print(f"inmuebles nuevos compartidos: {mov['inmuebles']} (de {mov['agentes_inmuebles']} agentes)")
        print(f"grupos con pedidos: {mov['grupos']}")

        # 2. Demanda contra oferta por barrio (pedidos del periodo vs inventario activo)
        print("\n== DEMANDA vs OFERTA POR BARRIO (pedidos del periodo vs inmuebles activos hoy)")
        dem = filas(cur, f"""
            WITH ped AS (
              SELECT b.id, b.nombre, b.municipio, count(DISTINCT left(p.texto_pedido, 80)) n
              FROM pedidos p, unnest(p.barrio_ids) bid JOIN barrios b ON b.id = bid
              WHERE p.{GRUPO} AND p.fecha_captura > {intervalo}
              GROUP BY 1, 2, 3),
            ofe AS (
              SELECT pb.barrio_id id, count(*) n
              FROM propiedades p JOIN propiedad_barrio pb ON pb.propiedad_id = p.id
              WHERE p.activa AND NOT COALESCE(p.es_prueba, false)
              GROUP BY 1)
            SELECT ped.nombre, ped.municipio, ped.n pedidos, COALESCE(ofe.n, 0) oferta
            FROM ped LEFT JOIN ofe USING (id)
            ORDER BY ped.n DESC LIMIT 12
        """, d)
        for r in dem:
            ratio = (r["pedidos"] / r["oferta"]) if r["oferta"] else None
            extra = f" · {ratio:.2f} pedidos por inmueble" if ratio else " · SIN oferta activa"
            print(f"  {r['nombre']} ({r['municipio']}): {r['pedidos']} pedidos, {r['oferta']} inmuebles{extra}")

        # 3. Presupuesto de los compradores
        print("\n== PRESUPUESTO DE LOS PEDIDOS DE COMPRA")
        pres = [float(r["v"]) for r in filas(cur, f"""
            SELECT (criterios->>'presupuesto_max')::numeric v FROM pedidos
            WHERE {GRUPO} AND fecha_captura > {intervalo} AND criterios->>'negocio' = 'venta'
              AND (criterios->>'presupuesto_max') IS NOT NULL
              AND (criterios->>'presupuesto_max')::numeric BETWEEN 50000000 AND 20000000000
        """, d)]
        if pres:
            pres.sort()
            q = statistics.quantiles(pres, n=4) if len(pres) >= 4 else [pres[0], statistics.median(pres), pres[-1]]
            print(f"con presupuesto: {len(pres)} · mitad busca hasta {millones(statistics.median(pres))}"
                  f" · la mayoría entre {millones(q[0])} y {millones(q[-1])}")
            for tope in (400e6, 700e6, 1000e6):
                print(f"  hasta {millones(tope)}: {sum(1 for x in pres if x <= tope)} de {len(pres)}")

        # 4. Qué piden
        print("\n== QUÉ PIDEN (tipo y alcobas)")
        for r in filas(cur, f"""
            SELECT t tipo, count(*) n FROM pedidos, jsonb_array_elements_text(COALESCE(criterios->'tipos', '[]'::jsonb)) t
            WHERE {GRUPO} AND fecha_captura > {intervalo} GROUP BY 1 ORDER BY 2 DESC LIMIT 6
        """, d):
            print(f"  {r['tipo']}: {r['n']}")
        for r in filas(cur, f"""
            SELECT criterios->>'habitaciones_min' h, count(*) n FROM pedidos
            WHERE {GRUPO} AND fecha_captura > {intervalo} AND criterios->>'habitaciones_min' IS NOT NULL
            GROUP BY 1 ORDER BY 2 DESC LIMIT 4
        """, d):
            print(f"  desde {r['h']} alcobas: {r['n']}")

        # 5. Precio por m² de apartamentos en venta (barrios con muestra suficiente)
        print("\n== PRECIO DEL m² · APARTAMENTOS EN VENTA ACTIVOS (barrios con 15+)")
        for r in filas(cur, """
            SELECT b.nombre, b.municipio, count(*) n,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY p.precio / NULLIF(p.area_construida, 0)) m2,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY p.precio) precio
            FROM propiedades p JOIN propiedad_barrio pb ON pb.propiedad_id = p.id JOIN barrios b ON b.id = pb.barrio_id
            WHERE p.activa AND NOT COALESCE(p.es_prueba, false) AND p.tipo_propiedad ILIKE 'apartamento%%'
              AND COALESCE(p.tipo_negocio, 'venta') ILIKE '%%venta%%'
              AND p.area_construida BETWEEN 25 AND 600 AND p.precio BETWEEN 80000000 AND 15000000000
            GROUP BY 1, 2 HAVING count(*) >= 15 ORDER BY count(*) DESC LIMIT 12
        """, {}):
            print(f"  {r['nombre']} ({r['municipio']}): {millones(r['m2'], 1)}/m² · precio típico {millones(r['precio'])} · {r['n']} aptos")

        # 6. Bajadas de precio
        print(f"\n== BAJADAS DE PRECIO (últimos {args.dias} días)")
        baj = filas(cur, f"""
            SELECT c.propiedad_id, c.precio_anterior a, c.precio_nuevo n, b.nombre barrio
            FROM cambios_precio c
            LEFT JOIN propiedad_barrio pb ON pb.propiedad_id = c.propiedad_id
            LEFT JOIN barrios b ON b.id = pb.barrio_id
            WHERE c.created_at > {intervalo} AND c.precio_nuevo < c.precio_anterior
              AND c.precio_nuevo > c.precio_anterior * 0.6
        """, d)
        if baj:
            pct = [100 * (1 - float(r["n"]) / float(r["a"])) for r in baj]
            print(f"inmuebles que bajaron: {len(baj)} · bajada típica {statistics.median(pct):.1f} %")
            barrios = {}
            for r in baj:
                if r["barrio"]:
                    barrios[r["barrio"]] = barrios.get(r["barrio"], 0) + 1
            print("  por barrio:", sorted(barrios.items(), key=lambda x: -x[1])[:6])
        else:
            print("sin bajadas registradas")

        # 7. Lo que salió del mercado (publicaciones que dejaron de existir)
        print(f"\n== DETECTADOS COMO RETIRADOS (últimos {args.dias} días; incluye avisos viejos que el validador recién encontró caídos)")
        sal = filas(cur, f"""
            SELECT b.nombre, count(DISTINCT v.propiedad_id) n
            FROM verificaciones_disponibilidad v
            LEFT JOIN propiedad_barrio pb ON pb.propiedad_id = v.propiedad_id
            LEFT JOIN barrios b ON b.id = pb.barrio_id
            WHERE v.veredicto = 'muerto' AND v.created_at > {intervalo}
            GROUP BY 1 ORDER BY 2 DESC
        """, d)
        print(f"total: {sum(r['n'] for r in sal)}")
        print("  por barrio:", [(r["nombre"], r["n"]) for r in sal if r["nombre"]][:6])


if __name__ == "__main__":
    main()
