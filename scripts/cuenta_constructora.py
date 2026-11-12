"""
Cuenta de una persona de una constructora (piloto Conaltura): entra con correo y contraseña a
getfynder.com/entrar y llega directo a su vista (/constructora).

Crea la cuenta (o, si el correo ya existe, la liga a la constructora y le pone clave nueva). La clave NO se
imprime: queda en logs/constructora_<correo>.txt (logs/ está en .gitignore) para entregársela por un canal
privado. Sin --aplicar solo muestra lo que haría.

    venv/Scripts/python scripts/cuenta_constructora.py --email ana@conaltura.com --nombre "Ana Pérez"
    venv/Scripts/python scripts/cuenta_constructora.py --email ana@conaltura.com --nombre "Ana Pérez" --aplicar
    venv/Scripts/python scripts/cuenta_constructora.py --lista
    venv/Scripts/python scripts/cuenta_constructora.py --email nuevo@x.com --nombre "Ana" --correo-anterior viejo@x.com --clave '…' --aplicar
"""
import argparse
import io
import os
import re
import secrets
import sys

if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(RAIZ, ".env"))

from src.services.db import fetch_all, fetch_one, get_db, scalar  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--email")
    ap.add_argument("--nombre")
    ap.add_argument("--constructora", type=int, default=1, help="id en `constructoras` (1 = Conaltura)")
    ap.add_argument("--aplicar", action="store_true")
    ap.add_argument("--lista", action="store_true")
    ap.add_argument("--clave", help="clave elegida (mín. 8); sin ella se genera una")
    ap.add_argument("--correo-anterior", help="cambia el correo de esa cuenta por --email")
    a = ap.parse_args()

    with get_db() as db:
        cur = db.cursor
        if a.lista:
            for f in fetch_all(cur, """
                SELECT u.id, u.email, u.nombre, c.nombre AS constructora, u.ultimo_login, u.activo
                FROM chat_users u JOIN constructoras c ON c.id = u.constructora_id ORDER BY u.id"""):
                print(f"{f['id']:>6}  {f['email']:<35} {f['nombre'] or '':<25} {f['constructora']:<12} "
                      f"último ingreso: {f['ultimo_login'] or 'nunca'}{'' if f['activo'] else '  (inactiva)'}")
            return
        if not a.email or not a.nombre:
            ap.error("--email y --nombre son obligatorios")
        email = a.email.strip().lower()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            ap.error("correo no válido")
        c = fetch_one(cur, "SELECT id, nombre FROM constructoras WHERE id = %s AND activa", (a.constructora,))
        if not c:
            ap.error(f"no hay una constructora activa con id {a.constructora}")
        if a.clave is not None and len(a.clave) < 8:
            ap.error("la clave debe tener al menos 8 caracteres")
        uid = scalar(cur, "SELECT id FROM chat_users WHERE lower(email) = %s", (email,))
        if a.correo_anterior:
            if uid:
                ap.error(f"{email} ya tiene una cuenta (id {uid})")
            uid = scalar(cur, "SELECT id FROM chat_users WHERE lower(email) = %s AND constructora_id IS NOT NULL",
                         (a.correo_anterior.strip().lower(),))
            if not uid:
                ap.error(f"no hay una cuenta de constructora con el correo {a.correo_anterior}")
        if uid:
            verbo = f"{'Actualizo' if a.aplicar else 'Actualizaría'} la cuenta {uid}"
        else:
            verbo = "Creo una cuenta nueva" if a.aplicar else "Crearía una cuenta nueva"
        print(f"{verbo}: {a.nombre} <{email}> → {c['nombre']}")
        if not a.aplicar:
            print("Vista previa: agrega --aplicar para hacerlo.")
            return
        clave = a.clave or secrets.token_urlsafe(9)
        if uid:
            cur.execute("""UPDATE chat_users SET constructora_id = %s, password_hash = crypt(%s, gen_salt('bf')),
                           activo = TRUE, email = %s, nombre = %s WHERE id = %s""",
                        (c["id"], clave, email, a.nombre.strip(), uid))
            # Las sesiones abiertas con la clave anterior se cierran.
            cur.execute("UPDATE chat_user_sessions SET activa = FALSE WHERE user_id = %s", (uid,))
        else:
            # Términos: los aceptó la constructora al firmar el piloto; no se le piden en la app.
            uid = scalar(cur, """
                INSERT INTO chat_users (email, nombre, password_hash, activo, origen, telefono_verificado,
                                        constructora_id, terminos_aceptados_at, onboarding_at)
                VALUES (%s, %s, crypt(%s, gen_salt('bf')), TRUE, 'constructora', FALSE, %s, NOW(), NOW())
                RETURNING id
            """, (email, a.nombre.strip(), clave, c["id"]))
        db.conn.commit()

    if a.clave:
        print(f"Cuenta lista (id {uid}, {c['nombre']}): entra con {email} y la clave que elegiste.")
        return
    destino = os.path.join(RAIZ, "logs", f"constructora_{email.replace('@', '_at_')}.txt")
    os.makedirs(os.path.dirname(destino), exist_ok=True)
    with open(destino, "w", encoding="utf-8") as f:
        f.write(f"https://getfynder.com/entrar\ncorreo: {email}\nclave: {clave}\n")
    print(f"Cuenta lista (id {uid}, {c['nombre']}). El acceso quedó en {destino}")


if __name__ == "__main__":
    main()
