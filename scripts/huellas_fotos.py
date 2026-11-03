"""
Arranque del «mismo inmueble de varios agentes» (migración 076): calcula la huella de todas las
portadas activas y arma los grupos. Después lo mantiene el worker (~400 por turno).

Solo escribe en `propiedades_huella` (tabla aparte: no toca `propiedades` ni su frescura).
Se puede cortar y volver a correr: sigue con las que faltan.

    python scripts/huellas_fotos.py             # cuántas faltan (no escribe)
    python scripts/huellas_fotos.py --aplicar   # las calcula (~8.000 portadas, unos 10-15 min)
Usa venv/ o venv-mcp/ (necesita Pillow y requests).
"""
import sys

sys.path.insert(0, ".")

from src.services import duplicados_service as d  # noqa: E402
from src.services.db import get_db, scalar  # noqa: E402

with get_db() as db:
    faltan = scalar(db.cursor, """
        SELECT COUNT(*) FROM propiedades p LEFT JOIN propiedades_huella h ON h.propiedad_id = p.id
        WHERE p.activa AND NOT p.es_prueba AND p.imagen_principal LIKE 'http%%'
          AND (h.propiedad_id IS NULL OR h.imagen <> p.imagen_principal)""")
print(f"Portadas sin huella: {faltan}", flush=True)
if "--aplicar" not in sys.argv:
    print("No se escribió nada. Corre con --aplicar.")
    sys.exit(0)

total = 0
while True:
    r = d.calcular_huellas(limite=300, hilos=10)
    hechas = r["calculadas"] + r["sin_imagen"]
    if not hechas:
        break
    total += hechas
    print(f"  {total}/{faltan} ({r['sin_imagen']} sin imagen en este lote)", flush=True)
print(f"Grupos: {d.agrupar()}", flush=True)
