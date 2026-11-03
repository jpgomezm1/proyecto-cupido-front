"""
Revisa con la regla de zona nueva (busqueda._en_zona, commit «la zona no se cuela por subbarrios
genéricos ni por otro municipio») las opciones que los encargos ya guardaron y descarta las que hoy
no pasarían: p. ej. «Laureles Campestre» o «Envigado lomas de los mesa» en un encargo de El Poblado.

Solo toca opciones en estado 'nuevo' o 'visto' que no tengan opinión del agente ni presentación.

    python scripts/limpiar_matches_zona.py            # muestra qué descartaría (no escribe)
    python scripts/limpiar_matches_zona.py --aplicar  # las descarta
"""
import sys

sys.path.insert(0, ".")

from src.services import busqueda  # noqa: E402
from src.services.db import fetch_all, get_db  # noqa: E402
from src.services.encargos_service import UMBRAL_INMUEBLE  # noqa: E402

aplicar = "--aplicar" in sys.argv

with get_db() as db:
    cur = db.cursor
    filas = fetch_all(cur, """
        SELECT m.id, m.encargo_id, m.contraparte_id, m.score, c.perfil, c.nombre
        FROM encargo_matches m
        JOIN encargos e ON e.id = m.encargo_id AND e.tipo = 'buscar_inmueble' AND e.estado = 'activo'
        JOIN clientes_agente c ON c.id = e.cliente_id
        WHERE m.contraparte_tipo = 'propiedad' AND m.estado IN ('nuevo', 'visto') AND m.opinion IS NULL
          AND NOT EXISTS (SELECT 1 FROM presentaciones p WHERE p.match_id = m.id)
    """)
    por_encargo = {}
    for f in filas:
        por_encargo.setdefault(f["encargo_id"], []).append(f)

    descartar = []
    for encargo_id, ms in por_encargo.items():
        ped = dict(ms[0]["perfil"] or {})
        ub = busqueda._ubicaciones(ped)
        if not ub["zonas"]:
            continue
        ids = [m["contraparte_id"] for m in ms]
        props = {p["id"]: p for p in busqueda._candidatos(ped, None, ids=ids)}
        for m in ms:
            p = props.get(m["contraparte_id"])
            r = busqueda._puntuar(p, ped, ub) if p else None
            if not r or r["score"] < UMBRAL_INMUEBLE:
                descartar.append(m["id"])
                print(f"encargo {encargo_id} ({m['nombre']}) · opción {m['id']} · inmueble {m['contraparte_id']}"
                      f" · antes {m['score']:.0f} -> ahora {r['score'] if r else 'fuera'}"
                      f" · {(p or {}).get('barrio') or (p or {}).get('ciudad') or 'ya no está activo'}")

    print(f"\n{len(descartar)} opciones para descartar de {len(filas)} revisadas.")
    if aplicar and descartar:
        cur.execute("UPDATE encargo_matches SET estado = 'descartado' WHERE id = ANY(%s)", (descartar,))
        db.conn.commit()
        print("Descartadas.")
    elif descartar:
        print("No se escribió nada. Corre con --aplicar para descartarlas.")
