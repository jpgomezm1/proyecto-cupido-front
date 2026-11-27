"""
Heroku: el web y el worker de proyecto-cupido-backend pasan de Standard-1X (US$25) a Basic (US$7) el 1-dic-2026.
Cierra los dos fijos viejos al 30-nov y crea los nuevos desde el 1-dic, sin tocar los meses ya cobrados.
Escribe en la base: lo corre el usuario.  venv/Scripts/python -X utf8 scripts/gastos_heroku_basic.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(".env")
from src.services import gastos_service as gs  # noqa: E402
from src.services.db import fetch_all, get_db  # noqa: E402

with get_db() as db:
    viejos = fetch_all(db.cursor, """SELECT id, concepto FROM gastos_recurrentes
        WHERE proveedor = 'Heroku' AND concepto LIKE 'Dyno %%Standard-1X%%' AND hasta IS NULL""")
    for v in viejos:
        db.cursor.execute("UPDATE gastos_recurrentes SET hasta = DATE '2026-11-30' WHERE id = %s", (v["id"],))
    db.conn.commit()
print("Cerrados al 30-nov:", [v["concepto"] for v in viejos])
if viejos:
    for proceso in ("web", "worker"):
        gs.guardar_recurrente({"proveedor": "Heroku", "concepto": f"Dyno {proceso} Basic (proyecto-cupido-backend)",
                               "monto": 7, "moneda": "USD", "dia_cobro": 1, "periodo": "mensual",
                               "desde": "2026-12-01", "notas": "Precio de lista; antes Standard-1X (US$25)"})
    print("Creados desde el 1-dic: web Basic y worker Basic (US$7 c/u)")
