"""
Carga el inventario de una constructora (piloto Conaltura) desde un JSON: un inmueble por tipología.

    venv/Scripts/python scripts/cargar_constructora.py scripts/data/conaltura_inventario.json
    venv/Scripts/python scripts/cargar_constructora.py scripts/data/conaltura_inventario.json --aplicar
    venv/Scripts/python scripts/cargar_constructora.py scripts/data/conaltura_inventario.json --aplicar --quitar-demo

- `codigo_propiedad` estable (CONALTURA-<proyecto>-<tipo>): correrlo otra vez actualiza, no duplica.
- El precio es el oficial que publica la constructora; si lo cambia en su vista (`campos_editados` con
  'precio'), un cargue nuevo no lo pisa (`insert_property`).
- El contacto que reciben los agentes (sin llave) es la línea de ventas del JSON (`ventas.telefono`).
- Las tipologías que ya no vienen en el JSON quedan inactivas.
- `--quitar-demo`: borra los 29 inmuebles inventados del portal de 2026-07 (origen Constructora_Portal).
"""
import argparse
import io
import json
import os
import sys
from datetime import datetime

if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(RAIZ, ".env"))

from src.db.database import DatabaseManager  # noqa: E402
from src.services.textutils import format_cop  # noqa: E402

FRONTEND = os.getenv("FYNDER_FRONTEND_URL", "https://getfynder.com").rstrip("/")


def _num(v):
    return f"{v:g}".replace(".", ",") if isinstance(v, (int, float)) else str(v)


def _precio(p: dict, t: dict) -> int:
    return int(t.get("precio") or p["precio_desde"])


def _linea_precio(p: dict, t: dict) -> str:
    if t.get("precio") and t.get("precio_apto"):
        partes = [f"apartamento {format_cop(t['precio_apto'])}"]
        if t.get("precio_parqueadero"):
            partes.append(f"parqueadero {format_cop(t['precio_parqueadero'])}")
        if t.get("precio_util"):
            partes.append(f"cuarto útil {format_cop(t['precio_util'])}")
        return f"Precio: {format_cop(t['precio'])} ({' + '.join(partes)})."
    return (f"Precio: {format_cop(_precio(p, t))}"
            + (f" ({p['nota_precio'].split(' - ')[0].strip('* ').lower()})" if p.get("nota_precio") else "") + ".")


def filas(data: dict) -> list:
    nombre_c = data["constructora"]
    ventas = data.get("ventas") or {}
    out = []
    for p in data["proyectos"]:
        for t in p["tipologias"]:
            # `clave` distingue dos tipos con la misma letra (Prato A de 70 y de 92,6 m²).
            codigo = f"{nombre_c}-{p['slug']}-{t.get('clave') or t.get('codigo') or 'U'}".upper().replace(" ", "")
            tipo = t.get("tipo") or p.get("tipo") or "Apartamento"
            area = float(t["area"])
            titulo = f"{p['nombre']} · {tipo}{' tipo ' + t['codigo'] if t.get('codigo') else ''} · {_num(area)} m² · {p['ciudad']}"
            espacios = []
            if t.get("habitaciones"):
                espacios.append(f"{t['habitaciones']} {'alcoba' if t['habitaciones'] == 1 else 'alcobas'}"
                                + (f" ({t['nota_alcobas']})" if t.get("nota_alcobas") else ""))
            if t.get("banos"):
                espacios.append(f"{t['banos']} {'baño' if t['banos'] == 1 else 'baños'}")
            if t.get("balcon"):
                espacios.append("balcón")
            privada = f" ({_num(t['area_privada'])} m² privados)" if t.get("area_privada") else ""
            desc = "\n\n".join(x for x in [
                f"{p['nombre']}, proyecto de {nombre_c} en {p['zona']}, {p['ciudad']}.",
                p.get("descripcion"),
                f"{'Tipología ' + t['codigo'] if t.get('codigo') else tipo}: {_num(area)} m² construidos{privada}"
                + (f", {', '.join(espacios)}." if espacios else "."),
                ("Zonas comunes: " + ", ".join(p["amenidades"]) + ".") if p.get("amenidades") else None,
                f"Entrega: {t.get('entrega') or p['entrega']}." if (t.get("entrega") or p.get("entrega")) else None,
                # El precio es el oficial de la tipología (no un «desde»): el de la lista de precios si la
                # tipología lo trae (`precio`, total con parqueadero y útil), si no el de la web del proyecto.
                _linea_precio(p, t),
            ] if x)
            imgs = (p.get("fotos") or [])[:1] + ([t["plano"]] if t.get("plano") else []) + (p.get("fotos") or [])[1:14]
            out.append({
                "codigo_propiedad": codigo,
                "fuente": "Constructora",
                "url": f"{FRONTEND}/propiedad/{codigo}",
                "titulo": titulo,
                "precio": _precio(p, t),
                "precio_texto": format_cop(_precio(p, t)),
                "tipo_propiedad": tipo,
                "tipo_negocio": "Venta",
                "estado": "Disponible",
                "pais": "Colombia",
                "departamento": p.get("departamento") or "Antioquia",
                "ciudad": p["ciudad"],
                "zona": p["zona"],
                "latitud": p.get("lat"),
                "longitud": p.get("lng"),
                "ubicacion_aproximada": True,
                "area_construida": area,
                "habitaciones": t.get("habitaciones"),
                "banos": t.get("banos"),
                "parqueaderos": t.get("parqueaderos", p.get("parqueaderos")),
                "estrato": p.get("estrato"),
                "amenidades_internas": "|".join(t.get("amenidades") or []) or None,
                "amenidades_externas": "|".join(p.get("amenidades") or []) or None,
                "total_amenidades": len(p.get("amenidades") or []) + len(t.get("amenidades") or []) or None,
                "descripcion": desc,
                "descripcion_length": len(desc),
                "imagenes_urls": "|".join(imgs) or None,
                "total_imagenes": len(imgs) or None,
                "imagen_principal": imgs[0] if imgs else None,
                "fecha_extraccion": datetime.now(),
                "agente_captador_telefono": ventas.get("telefono"),
                "asesor": ventas.get("nombre") or f"Sala de ventas {nombre_c}",
                "telefono": ventas.get("telefono"),
                "inmobiliaria": nombre_c,
                "origen": "Constructora",
                # Texto propio de la constructora: no hay portal de origen que ocultar.
                "anonimizado_version": 1,
            })
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("archivo")
    ap.add_argument("--aplicar", action="store_true")
    ap.add_argument("--quitar-demo", action="store_true")
    ap.add_argument("--telefono", help="línea de ventas (+573XXXXXXXXX): el contacto que reciben los agentes")
    a = ap.parse_args()
    data = json.load(open(a.archivo, encoding="utf-8"))
    cid = int(data["constructora_id"])
    tel = (data.get("ventas") or {}).get("telefono")
    if a.telefono:
        data.setdefault("ventas", {})["telefono"] = tel = a.telefono
    props = filas(data)
    for x in props:
        print(f"  {x['codigo_propiedad']:<28} {x['titulo'][:62]:<62} {x['precio_texto']:>16} "
              f"{x['habitaciones'] or '-'} hab {x['banos'] or '-'} b  {x['total_imagenes'] or 0} fotos")
    print(f"{len(props)} tipologías de {len(data['proyectos'])} proyectos → constructora {cid}")
    if not tel:
        # Sin --telefono: la línea de ventas que ya tiene cargada (así un recargue de precios no la pide).
        with DatabaseManager() as db:
            db.cursor.execute("""SELECT agente_captador_telefono AS t FROM propiedades
                                 WHERE constructora_id = %s AND activa AND agente_captador_telefono IS NOT NULL
                                 ORDER BY id LIMIT 1""", (cid,))
            r = db.cursor.fetchone()
        tel = (r or {}).get("t")
        if tel:
            data.setdefault("ventas", {})["telefono"] = tel
            props = filas(data)
            print(f"Línea de ventas: la que ya está cargada (…{''.join(ch for ch in tel if ch.isdigit())[-4:]}).")
        else:
            print("Falta la línea de ventas (--telefono 3XXXXXXXXX o ventas.telefono en el JSON): es el contacto que reciben los agentes.")
    if not a.aplicar:
        print("Vista previa: agrega --aplicar para cargarlas.")
        return
    from src.services.suscripcion_service import contacto_usable
    if not contacto_usable(tel):
        sys.exit(f"La línea de ventas «{tel}» no es un celular válido: no se carga.")

    with DatabaseManager() as db:
        cur = db.cursor
        cur.execute("SELECT nombre FROM constructoras WHERE id = %s AND activa", (cid,))
        if not cur.fetchone():
            sys.exit(f"No hay una constructora activa con id {cid}.")
        ids = []
        for x in props:
            pid = db.insert_property(dict(x))
            if not pid:
                sys.exit(f"No se pudo guardar {x['codigo_propiedad']}: no sigo.")
            ids.append(pid)
        # La línea de ventas siempre se actualiza (insert_property conserva el captador de una fila existente).
        cur.execute("""UPDATE propiedades SET constructora_id = %s, activa = TRUE, agente_captador_telefono = %s,
                              telefono = %s, asesor = %s WHERE id = ANY(%s)""",
                    (cid, tel, tel, (data.get("ventas") or {}).get("nombre") or f"Sala de ventas {data['constructora']}", ids))
        cur.execute("""UPDATE propiedades SET activa = FALSE
                       WHERE constructora_id = %s AND origen = 'Constructora' AND NOT (id = ANY(%s)) AND activa""",
                    (cid, ids))
        print(f"Inactivas por no venir en el archivo: {cur.rowcount}")
        if a.quitar_demo:
            cur.execute("SAVEPOINT demo")
            try:
                cur.execute("DELETE FROM propiedades WHERE constructora_id = %s AND origen = 'Constructora_Portal'", (cid,))
                print(f"Demo borrados: {cur.rowcount}")
            except Exception as e:  # noqa: BLE001 — con referencias, se desligan en vez de borrarse
                cur.execute("ROLLBACK TO SAVEPOINT demo")
                cur.execute("""UPDATE propiedades SET constructora_id = NULL, activa = FALSE
                               WHERE constructora_id = %s AND origen = 'Constructora_Portal'""", (cid,))
                print(f"Demo desligados (no se pudieron borrar: {str(e).splitlines()[0]}): {cur.rowcount}")
        db.conn.commit()
    print(f"Listo: {len(ids)} tipologías activas. Ids {min(ids)}–{max(ids)}.")


if __name__ == "__main__":
    main()
