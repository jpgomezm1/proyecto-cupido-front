"""
Cuenta de una persona de una constructora (piloto Conaltura): entra con correo y contraseña a
getfynder.com/entrar y llega directo a su vista (/constructora).

Crea la cuenta (o, si el correo ya existe, la liga a la constructora y le pone clave nueva). La clave NO se
imprime: queda en logs/constructora_<correo>.txt (logs/ está en .gitignore) para entregársela por un canal
privado. Sin --aplicar solo muestra lo que haría.

    venv/Scripts/python scripts/cuenta_constructora.py --email ana@conaltura.com --nombre "Ana Pérez"
    venv/Scripts/python scripts/cuenta_constructora.py --email ana@conaltura.com --nombre "Ana Pérez" --aplicar
    venv/Scripts/python scripts/cuenta_constructora.py --lista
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
        uid = scalar(cur, "SELECT id FROM chat_users WHERE lower(email) = %s", (email,))
        verbo = ("Ligo la cuenta existente " if a.aplicar else "Ligaría la cuenta existente ") + str(uid) if uid             else ("Creo una cuenta nueva" if a.aplicar else "Crearía una cuenta nueva")
        print(f"{verbo}: "
              f"{a.nombre} <{email}> → {c['nombre']}")
        if not a.aplicar:
            print("Vista previa: agrega --aplicar para hacerlo.")
            return
        clave = secrets.token_urlsafe(9)
        if uid:
            cur.execute("""UPDATE chat_users SET constructora_id = %s, password_hash = crypt(%s, gen_salt('bf')),
                           activo = TRUE WHERE id = %s""", (c["id"], clave, uid))
        else:
            # Términos: los aceptó la constructora al firmar el piloto; no se le piden en la app.
            uid = scalar(cur, """
                INSERT INTO chat_users (email, nombre, password_hash, activo, origen, telefono_verificado,
                                        constructora_id, terminos_aceptados_at, onboarding_at)
                VALUES (%s, %s, crypt(%s, gen_salt('bf')), TRUE, 'constructora', FALSE, %s, NOW(), NOW())
                RETURNING id
            """, (email, a.nombre.strip(), clave, c["id"]))
        db.conn.commit()

    destino = os.path.join(RAIZ, "logs", f"constructora_{email.replace('@', '_at_')}.txt")
    os.makedirs(os.path.dirname(destino), exist_ok=True)
    with open(destino, "w", encoding="utf-8") as f:
        f.write(f"https://getfynder.com/entrar\ncorreo: {email}\nclave: {clave}\n")
    print(f"Cuenta lista (id {uid}, {c['nombre']}). El acceso quedó en {destino}")


if __name__ == "__main__":
    main()
