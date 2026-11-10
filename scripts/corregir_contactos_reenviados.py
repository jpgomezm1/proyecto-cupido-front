"""
Contactos ya entregados con el número de quien reenvió el aviso al grupo (antes de la regla de
dueno_aviso, 10-nov-2026): se cambian por el contacto que hoy entrega Fynder para ese inmueble
(el asesor de la ficha). No cobra ni devuelve llaves.

    python scripts/corregir_contactos_reenviados.py 9 13 34 8 21            # vista previa
    python scripts/corregir_contactos_reenviados.py 9 13 34 8 21 --aplicar
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv  # noqa: E402

load_dotenv()
from src.services.db import get_db  # noqa: E402
from src.services.interes_service import cargar_puntas  # noqa: E402


def main():
    aplicar = "--aplicar" in sys.argv
    ids = [int(a) for a in sys.argv[1:] if a.isdigit()]
    with get_db() as db:
        c = db.cursor
        for did in ids:
            c.execute("SELECT id, user_id, ref_id, contacto_telefono, contacto_nombre FROM desbloqueos "
                      "WHERE id = %s AND tipo = 'propiedad'", (did,))
            d = c.fetchone()
            if not d:
                print(did, "no existe")
                continue
            v = cargar_puntas(c, d["ref_id"]).get("vendedor") or {}
            tel, nombre = v.get("telefono"), v.get("nombre")
            print(f"{did} · usuario {d['user_id']} · inmueble {d['ref_id']}: "
                  f"{d['contacto_nombre']} …{(d['contacto_telefono'] or '')[-4:]} → {nombre} …{(tel or '')[-4:]}")
            if aplicar and tel:
                c.execute("UPDATE desbloqueos SET contacto_telefono = %s, contacto_nombre = %s WHERE id = %s",
                          (tel, nombre, did))
        if aplicar:
            db.conn.commit()
            print("Listo.")
        else:
            print("Vista previa: corre con --aplicar para escribir.")


if __name__ == "__main__":
    main()
