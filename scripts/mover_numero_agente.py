"""
Pasa a un número nuevo lo que un agente tenía a nombre de sus números viejos (WhatsApp bloqueado,
cambió de línea…). Caso de la beta: Luis Toro, 305 221 6166 y 333 277 9232 → 333 277 9323.

Qué mueve (solo lo que tiene uno de los números viejos):
- propiedades.agente_captador_telefono: quién es el dueño («Mis inmuebles», editar, «propio»).
- propiedades.telefono: el contacto que recibe quien abre el inmueble con una llave (si no, un número muerto).
- pedidos.agente_telefono: sus pedidos de compradores.
Exige que el número nuevo esté VERIFICADO en una cuenta (el control del inventario va por ahí).
Apaga trigger_actualizar_fecha dentro de la transacción: la frescura de los avisos no cambia.

    python scripts/mover_numero_agente.py --de 3052216166 --de 3332779232 --a 3332779323            # muestra qué movería
    python scripts/mover_numero_agente.py --de 3052216166 --de 3332779232 --a 3332779323 --aplicar
"""
import argparse
import re
import sys

sys.path.insert(0, ".")

from src.services.db import fetch_all, fetch_one, get_db  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--de", action="append", required=True, help="número viejo (10 dígitos); se puede repetir")
ap.add_argument("--a", required=True, help="número nuevo (10 dígitos), verificado en Fynder")
ap.add_argument("--aplicar", action="store_true")
args = ap.parse_args()

diez = lambda t: re.sub(r"\D", "", t)[-10:]  # noqa: E731
viejos = sorted({diez(t) for t in args.de})
nuevo = diez(args.a)
if len(nuevo) != 10 or any(len(v) != 10 for v in viejos) or nuevo in viejos:
    sys.exit("Números inválidos: usa 10 dígitos y que el nuevo no esté entre los viejos.")
nuevo_e164 = f"+57{nuevo}"
D10 = "RIGHT(REGEXP_REPLACE(COALESCE({c}, ''), '[^0-9]', '', 'g'), 10)"

with get_db() as db:
    cur = db.cursor
    cuenta = fetch_one(cur, f"""SELECT id, nombre, email FROM chat_users
                               WHERE telefono_verificado AND {D10.format(c='telefono')} = %s""", (nuevo,))
    if not cuenta:
        sys.exit(f"El número {nuevo} no está verificado en ninguna cuenta: primero que verifique su celular.")
    print(f"Destino: {cuenta['nombre']} <{cuenta['email']}> (#{cuenta['id']}), {nuevo_e164}")

    for fila in fetch_all(cur, f"""
        SELECT 'dueño' AS que, activa, COUNT(*) AS n FROM propiedades WHERE {D10.format(c='agente_captador_telefono')} = ANY(%s) GROUP BY 2
        UNION ALL
        SELECT 'contacto', activa, COUNT(*) FROM propiedades WHERE {D10.format(c='telefono')} = ANY(%s) GROUP BY 2
        UNION ALL
        SELECT 'pedido', NULL, COUNT(*) FROM pedidos WHERE {D10.format(c='agente_telefono')} = ANY(%s)
        ORDER BY 1, 2""", (viejos, viejos, viejos)):
        estado = "" if fila["activa"] is None else (" activas" if fila["activa"] else " inactivas")
        print(f"  {fila['que']}: {fila['n']}{estado}")

    if not args.aplicar:
        print("\nNo se escribió nada. Corre con --aplicar.")
        sys.exit(0)

    cur.execute("ALTER TABLE propiedades DISABLE TRIGGER trigger_actualizar_fecha")
    cur.execute(f"UPDATE propiedades SET agente_captador_telefono = %s WHERE {D10.format(c='agente_captador_telefono')} = ANY(%s)",
                (nuevo_e164, viejos))
    duenos = cur.rowcount
    cur.execute(f"UPDATE propiedades SET telefono = %s WHERE {D10.format(c='telefono')} = ANY(%s)", (nuevo_e164, viejos))
    contactos = cur.rowcount
    cur.execute("ALTER TABLE propiedades ENABLE TRIGGER trigger_actualizar_fecha")
    cur.execute(f"UPDATE pedidos SET agente_telefono = %s WHERE {D10.format(c='agente_telefono')} = ANY(%s)", (nuevo_e164, viejos))
    pedidos = cur.rowcount
    db.conn.commit()
    print(f"\nListo: {duenos} inmuebles a su nombre, {contactos} con su número de contacto y {pedidos} pedidos.")
