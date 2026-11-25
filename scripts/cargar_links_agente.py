"""
Carga a Fynder los inmuebles de un agente a partir de una lista de links de Wasi (por ejemplo, cuando el
agente se cambia a un portal nuevo y nos manda el Excel con sus links).

Cada link pasa por la misma captura que los grupos de WhatsApp (`cupido_manager.procesar_captacion_wasi`):
se lee la ficha de Wasi, queda a nombre del agente (por su teléfono verificado) y se procesa como cualquier
captura. Los links que ya están en Fynder se saltan.

Uso (por defecto solo muestra qué haría, sin escribir):
    python scripts/cargar_links_agente.py --agente 543 --excel "ruta.xlsx"
    python scripts/cargar_links_agente.py --agente 543 --excel "ruta.xlsx" --aplicar
"""
import argparse
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from src.services.db import fetch_all, fetch_one, get_db  # noqa: E402

_ID = re.compile(r"/(\d{6,})(?:[/?#]|$)")


def links_del_excel(ruta: str) -> list:
    import openpyxl
    wb = openpyxl.load_workbook(ruta, data_only=True, read_only=True)
    vistos, out = set(), []
    for ws in wb:
        for fila in ws.iter_rows(values_only=True):
            for celda in fila:
                for url in re.findall(r"https?://\S+", str(celda or "")):
                    url = url.strip().rstrip(").,;")
                    m = _ID.search(url)
                    if "wasi" in url.lower() and m and m.group(1) not in vistos:
                        vistos.add(m.group(1))
                        out.append((m.group(1), url))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agente", type=int, required=True, help="id del agente en chat_users")
    ap.add_argument("--excel", required=True)
    ap.add_argument("--aplicar", action="store_true", help="sin esto no escribe nada")
    a = ap.parse_args()

    links = links_del_excel(a.excel)
    with get_db() as db:
        ag = fetch_one(db.cursor, "SELECT id, nombre, telefono, telefono_verificado FROM chat_users WHERE id = %s",
                       (a.agente,))
        if not ag or not ag["telefono_verificado"] or not ag["telefono"]:
            sys.exit("El agente no existe o no tiene el celular verificado: no se puede cargar a su nombre.")
        ya = {}
        for wid, _ in links:
            f = fetch_all(db.cursor, """
                SELECT id, activa, RIGHT(REGEXP_REPLACE(COALESCE(agente_captador_telefono, ''), '[^0-9]', '', 'g'), 10) AS cap
                FROM propiedades WHERE url ~ %s OR codigo_propiedad = %s
            """, (f"/{wid}([/?#]|$)", wid))
            if f:
                ya[wid] = f
    tel10 = re.sub(r"\D", "", ag["telefono"])[-10:]
    nuevos = [(w, u) for w, u in links if w not in ya]
    print(f"Agente: {ag['nombre']} (…{tel10[-4:]}) · {len(links)} links · {len(ya)} ya en Fynder · {len(nuevos)} por cargar")
    for wid, filas in ya.items():
        for f in filas:
            dueno = "suyo" if f["cap"] == tel10 else f"de otro (…{f['cap'][-4:]})"
            print(f"  ya está  {wid}  id {f['id']}  {'activo' if f['activa'] else 'inactivo'}  {dueno}")
    if not a.aplicar:
        for wid, url in nuevos:
            print(f"  cargaría {wid}  {url}")
        print("\nNo se escribió nada. Corre con --aplicar para cargarlos.")
        return

    from src.core.cupido_manager import CupidoManager
    ok, fallas = 0, []
    telefono = "+57" + tel10
    with CupidoManager() as cm:
        for i, (wid, url) in enumerate(nuevos, 1):
            r = cm.procesar_captacion_wasi(url, telefono, f"Carga de su portal de Wasi ({ag['nombre']})",
                                          grupo_id="carga_manual", nombre_agente=ag["nombre"])
            if r.get("success"):
                ok += 1
                print(f"  [{i}/{len(nuevos)}] OK {wid} → id {r.get('propiedad_id')} · {(r.get('titulo') or '')[:60]}")
            else:
                fallas.append((wid, r.get("error")))
                print(f"  [{i}/{len(nuevos)}] FALLÓ {wid}: {r.get('error')}")
            time.sleep(1)   # sin golpear a Wasi
    print(f"\nListo: {ok} cargados, {len(fallas)} fallaron.")
    for wid, err in fallas:
        print(f"  {wid}: {err}")


if __name__ == "__main__":
    main()
