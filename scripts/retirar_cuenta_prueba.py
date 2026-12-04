"""
Retira una cuenta de prueba para poder volver a registrarse con el mismo correo y celular.

No borra la fila (tiene suscripciones, eventos y otras tablas amarradas): la desactiva, le cambia el
correo por uno inválido y le quita el celular. Deja su fila de ventas_agentes como recién llegada,
para que la invitación por WhatsApp se pueda probar de punta a punta.

    python scripts/retirar_cuenta_prueba.py 553            # muestra lo que haría
    python scripts/retirar_cuenta_prueba.py 553 --aplicar  # lo hace
"""

import io
import os
import sys

if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from src.services.db import fetch_one, get_db  # noqa: E402


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        return
    user_id = int(sys.argv[1])
    aplicar = "--aplicar" in sys.argv
    with get_db() as db:
        cur = db.cursor
        u = fetch_one(cur, "SELECT id, nombre, email, telefono, activo FROM chat_users WHERE id = %s", (user_id,))
        if not u:
            print("No existe esa cuenta.")
            return
        tel10 = "".join(c for c in (u["telefono"] or "") if c.isdigit())[-10:]
        print(f"Cuenta #{u['id']}: {u['nombre']} · {u['email']} · {u['telefono']} · activa={u['activo']}")
        if not aplicar:
            print("Se desactivaría, con correo y celular liberados. Corre de nuevo con --aplicar.")
            return
        cur.execute("""
            UPDATE chat_users SET activo = FALSE, email = %s, telefono = NULL, telefono_verificado = FALSE
            WHERE id = %s
        """, (f"retirada-{user_id}@fynder.invalid", user_id))
        cur.execute("UPDATE chat_user_sessions SET activa = FALSE WHERE user_id = %s", (user_id,))
        if tel10:
            cur.execute("""
                UPDATE ventas_agentes SET user_id = NULL, registrado_at = NULL, acepto_at = NULL, invitacion_at = NULL,
                       reintentos = 0, reintentar_despues = NULL, estado = 'pendiente', actualizado_at = NOW()
                WHERE telefono_10 = %s
            """, (tel10,))
        db.conn.commit()
        print("Listo: cuenta desactivada; el correo y el celular quedan libres para registrarse de nuevo.")


if __name__ == "__main__":
    main()
