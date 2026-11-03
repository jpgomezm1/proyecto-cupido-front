"""
Borra DEFINITIVAMENTE una cuenta de agente (chat_users) por correo y devuelve el cupo del código
de acceso que haya usado. Caso: cuenta duplicada de Hernán en la beta (hdrios321@gmail.com).

Mismo orden que borrar_cuentas_menos.py, en una transacción:
canjes de códigos (FK sin cascada) → recalcular usos → conversaciones de Findy → la cuenta
(desbloqueos, clientes, encargos, pagos, suscripciones, Fyns… se borran en cascada).

    python scripts/borrar_cuenta.py correo@dominio.com             # muestra qué borraría (no escribe)
    python scripts/borrar_cuenta.py correo@dominio.com --aplicar   # borra (no se puede deshacer)
"""
import sys

sys.path.insert(0, ".")

from src.services.db import fetch_all, fetch_one, get_db, scalar  # noqa: E402

if len(sys.argv) < 2 or "@" not in sys.argv[1]:
    sys.exit(__doc__)
email = sys.argv[1].strip().lower()
aplicar = "--aplicar" in sys.argv
PROTEGIDAS = {"jpgomez@stayirrelevant.com", "hernanrios@stayirrelevant.com", "prueba@getfynder.com"}
if email in PROTEGIDAS:
    sys.exit(f"{email} es una cuenta del equipo: no se borra con este script.")

with get_db() as db:
    cur = db.cursor
    u = fetch_one(cur, "SELECT id, nombre, email, telefono, telefono_verificado FROM chat_users WHERE lower(email) = %s", (email,))
    if not u:
        sys.exit(f"No hay cuenta con el correo {email}.")
    print(f"Cuenta #{u['id']}: {u['nombre']} <{u['email']}>, {u['telefono']} (verificado: {u['telefono_verificado']})")
    for tabla in ("desbloqueos", "clientes_agente", "encargos", "pagos", "suscripciones",
                  "conversaciones_busqueda", "codigos_acceso_canjes", "creditos_movimientos"):
        print(f"  {tabla}: {scalar(cur, f'SELECT COUNT(*) FROM {tabla} WHERE user_id = %s', (u['id'],))}")
    codigos = [r["codigo"] for r in fetch_all(cur, "SELECT codigo FROM codigos_acceso_canjes WHERE user_id = %s", (u["id"],))]
    if scalar(cur, "SELECT COUNT(*) FROM pagos WHERE user_id = %s", (u["id"],)):
        print("  OJO: tiene pagos registrados.")

    if not aplicar:
        print("\nNo se escribió nada. Corre con --aplicar para borrarla (no se puede deshacer).")
        sys.exit(0)

    cur.execute("DELETE FROM codigos_acceso_canjes WHERE user_id = %s", (u["id"],))
    cur.execute("""UPDATE codigos_acceso c SET usos = (SELECT COUNT(*) FROM codigos_acceso_canjes k WHERE k.codigo = c.codigo)
                   WHERE c.codigo = ANY(%s)""", (codigos,))
    cur.execute("DELETE FROM conversaciones_busqueda WHERE user_id = %s", (u["id"],))
    cur.execute("DELETE FROM chat_users WHERE id = %s", (u["id"],))
    db.conn.commit()
    usos = fetch_all(cur, "SELECT codigo, usos, usos_max FROM codigos_acceso WHERE codigo = ANY(%s)", (codigos,))
    print(f"\nBorrada la cuenta #{u['id']}." + "".join(f" {c['codigo']}: {c['usos']}/{c['usos_max']} usos." for c in usos))
