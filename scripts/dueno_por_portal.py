"""
Pasa los avisos de Wasi que entraron por un grupo al asesor que los publica en Wasi
(regla de src/services/dueno_aviso.py, 10-nov-2026). Quien los reenvió queda en
`contacto_responsable`.

    python scripts/dueno_por_portal.py            # vista previa, no cambia nada
    python scripts/dueno_por_portal.py --aplicar  # escribe (sin tocar fecha_actualizacion)

No toca: avisos que quien los mandó ya editó en Fynder (se listan para revisar a mano),
ni los que el asesor de Wasi es el mismo agente con otro número.
"""
import argparse
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv  # noqa: E402

load_dotenv()
from src.services import dueno_aviso as da  # noqa: E402
from src.services.db import get_db  # noqa: E402

T = "RIGHT(REGEXP_REPLACE(COALESCE({},''), '[^0-9]', '', 'g'), 10)"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--aplicar", action="store_true")
    args = ap.parse_args()
    with get_db() as db:
        cur = db.cursor
        cur.execute(f"""
            SELECT id, activa, telefono, agente_captador_telefono, asesor, inmobiliaria, editado_por_agente_at
            FROM propiedades
            WHERE origen = 'Wasi_Captado' AND {T.format('telefono')} ~ '^3[0-9]{{9}}$'
              AND {T.format('agente_captador_telefono')} <> '' AND {T.format('telefono')} <> {T.format('agente_captador_telefono')}
        """)
        filas = [dict(r) for r in cur.fetchall()]
        cur.execute(f"""SELECT {T.format('telefono')} t, nombre FROM chat_users
                        WHERE telefono_verificado AND activo""")
        usuarios = {r["t"]: r["nombre"] for r in cur.fetchall()}
        nombres_cache, mover, misma, editadas = {}, [], 0, []
        for f in filas:
            env = da.tel10(f["agente_captador_telefono"])
            if env not in nombres_cache:
                nombres_cache[env] = da.nombres_de(cur, env)
            dueno = da.dueno_por_portal(env, f["telefono"], f["asesor"], f["inmobiliaria"], nombres_cache[env])
            if not dueno:
                misma += 1
            elif f["editado_por_agente_at"]:
                editadas.append(f)
            else:
                mover.append((f["id"], dueno, env, da.tel10(dueno), f["activa"]))
        print(f"Avisos de Wasi con otro número en la ficha: {len(filas)}")
        print(f"  se pasan al asesor de Wasi: {len(mover)} ({sum(1 for m in mover if m[4])} activos)")
        print(f"  mismo agente con otro número (no se tocan): {misma}")
        print(f"  editados por quien los mandó (revisar a mano): {len(editadas)} → {[e['id'] for e in editadas][:20]}")
        pierden = Counter(usuarios[m[2]] for m in mover if m[2] in usuarios)
        ganan = Counter(usuarios[m[3]] for m in mover if m[3] in usuarios)
        print("  agentes de Fynder que dejan de verlos como suyos:", dict(pierden))
        print("  agentes de Fynder que los reciben:", dict(ganan))
        ids = [m[0] for m in mover]
        cur.execute(f"""
            SELECT d.id, d.user_id, d.ref_id FROM desbloqueos d JOIN propiedades p ON p.id = d.ref_id
            WHERE d.tipo = 'propiedad' AND d.estado = 'vigente' AND d.ref_id = ANY(%s)
              AND {T.format('d.contacto_telefono')} = {T.format('p.agente_captador_telefono')}
        """, (ids,))
        malos = [dict(r) for r in cur.fetchall()]
        print(f"  contactos ya entregados con el número de quien lo reenvió: {len(malos)} → {malos}")
        if not args.aplicar:
            print("\nVista previa: no se cambió nada. Corre con --aplicar para escribir.")
            return
        cur.execute("SET LOCAL fynder.sin_fecha = '1'")
        for i in range(0, len(mover), 500):
            lote = mover[i:i + 500]
            cur.execute("""
                UPDATE propiedades p SET agente_captador_telefono = v.dueno,
                       contacto_responsable = COALESCE(p.contacto_responsable, p.agente_captador_telefono)
                FROM (SELECT UNNEST(%s::int[]) AS id, UNNEST(%s::text[]) AS dueno) v
                WHERE p.id = v.id
            """, ([m[0] for m in lote], [m[1] for m in lote]))
        db.conn.commit()
        print(f"\nListo: {len(mover)} avisos pasaron al asesor de Wasi.")


if __name__ == "__main__":
    main()
