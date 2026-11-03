"""
Completa las alcobas y el tipo de inmueble de las publicaciones de Wasi que entraron vacías.

Por qué: Wasi cambió «Habitaciones:» por «Alcobas:» y «Tipo Inmueble:» por «Tipo de inmueble:»;
el scraper no las leía y desde junio-2026 casi todo entró sin esos datos (arreglado en el scraper).
La búsqueda no se afectó porque usa la ficha, pero las tarjetas, Mis inmuebles y la edición sí.

Qué hace (solo filas activas, solo campos vacíos):
1. Copia de `propiedades_ficha` las alcobas y el tipo.
2. Con --wasi, las que siguen sin alcobas y son de vivienda las vuelve a leer en Wasi (1 s entre páginas).
Apaga `trigger_actualizar_fecha` DENTRO de la misma transacción, para que `fecha_actualizacion`
(frescura del aviso) no cambie: si algo falla, el ALTER también se deshace.

    python scripts/completar_alcobas_wasi.py                    # muestra cuántas completaría (no escribe)
    python scripts/completar_alcobas_wasi.py --aplicar          # completa desde la ficha
    python scripts/completar_alcobas_wasi.py --aplicar --wasi   # y lo que falte, leyendo Wasi
Usa el venv/ (necesita bs4).
"""
import sys
import time

sys.path.insert(0, ".")

import requests  # noqa: E402
from bs4 import BeautifulSoup  # noqa: E402

from src.scrapers.wasi import campos_ficha_wasi, _entero  # noqa: E402
from src.services.db import fetch_all, get_db, scalar  # noqa: E402

aplicar = "--aplicar" in sys.argv
leer_wasi = "--wasi" in sys.argv

TIPOS = {  # ficha.tipo -> como lo escribe Wasi en propiedades.tipo_propiedad
    "apartamento": "Apartamento", "apartaestudio": "Apartaestudio", "casa": "Casa",
    "casa_campestre": "Casa Campestre", "finca": "Finca", "lote": "Lote", "local": "Local",
    "oficina": "Oficina", "bodega": "Bodega", "edificio": "Edificio", "consultorio": "Consultorio",
    "hotel": "Hoteles", "penthouse": "Penthouse", "duplex": "Dúplex",
}
VIVIENDA = ("apartamento", "apartaestudio", "casa", "casa_campestre", "finca", "penthouse", "duplex")
FILTRO = "p.fuente = 'Wasi' AND p.activa"

with get_db() as db:
    cur = db.cursor
    n_hab = scalar(cur, f"""SELECT COUNT(*) FROM propiedades p JOIN propiedades_ficha f ON f.propiedad_id = p.id
                           WHERE {FILTRO} AND p.habitaciones IS NULL AND f.habitaciones IS NOT NULL""")
    n_tipo = scalar(cur, f"""SELECT COUNT(*) FROM propiedades p JOIN propiedades_ficha f ON f.propiedad_id = p.id
                            WHERE {FILTRO} AND p.tipo_propiedad IS NULL AND f.tipo = ANY(%s)""", (list(TIPOS),))
    pendientes = fetch_all(cur, f"""
        SELECT p.id, p.url FROM propiedades p JOIN propiedades_ficha f ON f.propiedad_id = p.id
        WHERE {FILTRO} AND p.habitaciones IS NULL AND f.habitaciones IS NULL AND f.tipo = ANY(%s)
        ORDER BY p.fecha_creacion DESC""", (list(VIVIENDA),))
    print(f"Desde la ficha: {n_hab} con alcobas y {n_tipo} con tipo.")
    print(f"Vivienda que la ficha tampoco sabe: {len(pendientes)}" + ("" if leer_wasi else " (usa --wasi para leerlas en Wasi)"))

    if not aplicar:
        print("\nNo se escribió nada. Corre con --aplicar.")
        sys.exit(0)

    cur.execute("ALTER TABLE propiedades DISABLE TRIGGER trigger_actualizar_fecha")
    cur.execute(f"""UPDATE propiedades p SET habitaciones = f.habitaciones FROM propiedades_ficha f
                   WHERE f.propiedad_id = p.id AND {FILTRO} AND p.habitaciones IS NULL AND f.habitaciones IS NOT NULL""")
    hab = cur.rowcount
    cur.execute(f"""UPDATE propiedades p SET tipo_propiedad = (%s::jsonb ->> f.tipo) FROM propiedades_ficha f
                   WHERE f.propiedad_id = p.id AND {FILTRO} AND p.tipo_propiedad IS NULL AND f.tipo = ANY(%s)""",
                (__import__("json").dumps(TIPOS), list(TIPOS)))
    tipo = cur.rowcount

    leidas = 0
    if leer_wasi:
        sesion = requests.Session()
        sesion.headers["User-Agent"] = "Mozilla/5.0 (Fynder; completar alcobas)"
        for i, p in enumerate(pendientes, 1):
            url = (p["url"] or "").strip().strip('"')
            try:
                r = sesion.get(url, timeout=20)
                campos = campos_ficha_wasi(BeautifulSoup(r.text, "html.parser")) if r.ok else {}
            except requests.RequestException:
                campos = {}
            alcobas = _entero(campos.get("habitaciones"))
            if alcobas is not None:
                cur.execute("""UPDATE propiedades SET habitaciones = %s,
                                   tipo_propiedad = COALESCE(tipo_propiedad, %s) WHERE id = %s""",
                            (alcobas, campos.get("tipo_propiedad"), p["id"]))
                leidas += 1
            if i % 50 == 0:
                print(f"  {i}/{len(pendientes)} leídas en Wasi, {leidas} con alcobas")
            time.sleep(1)

    cur.execute("ALTER TABLE propiedades ENABLE TRIGGER trigger_actualizar_fecha")
    db.conn.commit()
    print(f"\nListo: {hab} con alcobas y {tipo} con tipo desde la ficha"
          + (f"; {leidas} de {len(pendientes)} leídas en Wasi." if leer_wasi else "."))
