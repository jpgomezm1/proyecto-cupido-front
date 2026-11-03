"""
Borra DEFINITIVAMENTE todas las cuentas de agentes (chat_users) menos las que se dejan, para
arrancar la beta con la base limpia (decisión del 2-nov-2026: quedan JP, Hernán y la de demo).

Por qué: las cuentas precargadas y las @fynder.com tienen el celular verificado y bloquean el
registro de esos agentes («Este celular ya está en una cuenta de Fynder»).

Qué hace, en una sola transacción:
- borra sus canjes de códigos de acceso (la FK no es en cascada) y recalcula los usos de cada código;
- borra sus conversaciones de Findy (la FK las dejaría huérfanas con user_id NULL);
- borra las cuentas. Lo demás que es suyo (desbloqueos, clientes, encargos, pagos, sesiones,
  tokens OAuth, Fyns…) se borra en cascada; pedidos, valoraciones y correos quedan sin dueño.

    python scripts/borrar_cuentas_menos.py                # muestra qué borraría (no escribe)
    python scripts/borrar_cuentas_menos.py --aplicar      # borra (no se puede deshacer)
"""
import sys

sys.path.insert(0, ".")

from src.services.db import fetch_all, get_db, scalar  # noqa: E402

QUEDAN = ["jpgomez@stayirrelevant.com", "hernanrios@stayirrelevant.com", "prueba@getfynder.com"]
aplicar = "--aplicar" in sys.argv

with get_db() as db:
    cur = db.cursor
    quedan = fetch_all(cur, "SELECT id, email FROM chat_users WHERE lower(email) = ANY(%s) ORDER BY id", (QUEDAN,))
    if len(quedan) != len(QUEDAN):
        sys.exit(f"Falta alguna de las cuentas que se dejan ({[q['email'] for q in quedan]}); no se hace nada.")
    ids = [r["id"] for r in fetch_all(cur, "SELECT id FROM chat_users WHERE NOT (lower(email) = ANY(%s))", (QUEDAN,))]

    print("Se quedan:", ", ".join(f"{q['email']} (#{q['id']})" for q in quedan))
    print(f"Se borran: {len(ids)} cuentas")
    for r in fetch_all(cur, """
        SELECT split_part(email, '@', 2) AS dominio, COALESCE(origen, '-') AS origen, COUNT(*) AS n
        FROM chat_users WHERE id = ANY(%s) GROUP BY 1, 2 ORDER BY 3 DESC""", (ids,)):
        print(f"  {r['n']:4d}  @{r['dominio']}  ({r['origen']})")
    for tabla, col in (("desbloqueos", "user_id"), ("clientes_agente", "user_id"), ("encargos", "user_id"),
                       ("pagos", "user_id"), ("suscripciones", "user_id"), ("conversaciones_busqueda", "user_id"),
                       ("codigos_acceso_canjes", "user_id")):
        n = scalar(cur, f"SELECT COUNT(*) FROM {tabla} WHERE {col} = ANY(%s)", (ids,))
        print(f"  {tabla}: {n} filas suyas")

    if not aplicar:
        print("\nNo se escribió nada. Corre con --aplicar para borrarlas (no se puede deshacer).")
        sys.exit(0)

    cur.execute("DELETE FROM codigos_acceso_canjes WHERE user_id = ANY(%s)", (ids,))
    cur.execute("""UPDATE codigos_acceso c SET usos = (SELECT COUNT(*) FROM codigos_acceso_canjes k WHERE k.codigo = c.codigo)""")
    cur.execute("DELETE FROM conversaciones_busqueda WHERE user_id = ANY(%s)", (ids,))
    cur.execute("DELETE FROM chat_users WHERE id = ANY(%s)", (ids,))
    borradas = cur.rowcount
    db.conn.commit()
    print(f"\nBorradas {borradas} cuentas. Quedan {scalar(cur, 'SELECT COUNT(*) FROM chat_users')}.")
