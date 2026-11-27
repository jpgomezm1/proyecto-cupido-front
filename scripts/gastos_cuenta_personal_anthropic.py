"""
Consumo real de las llaves de Fynder en la cuenta personal de Claude API (27-ago a 27-nov-2026).

Sale del Excel «Débitos Claude API (27 ago - 27 nov 2026) menos consumo Fynder», hoja «Consumo Fynder»:
lo que gastaron las llaves «Fynder» y «Respawn-Fynder» en esa cuenta; el resto de esa cuenta no es de Fynder.
Reemplaza los estimados de esa cuenta que se cruzan con el periodo (sep, 1–8 oct y 27–31 ago); el de julio y el de
1–26 ago siguen estimados porque no hay dato real.

    venv/Scripts/python -X utf8 scripts/gastos_cuenta_personal_anthropic.py [--aplicar]

Escribe en la base: lo corre el usuario. Sin --aplicar solo muestra lo que haría.
"""
import argparse
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(".env")
from src.services import gastos_service as gs  # noqa: E402
from src.services.db import fetch_one, get_db  # noqa: E402

# (fecha de cierre del periodo, texto del periodo, US$ llave Fynder, US$ llave Respawn-Fynder)
PERIODOS = [
    (dt.date(2026, 9, 26), "27 ago–26 sep", 9.21, 0.0),
    (dt.date(2026, 10, 27), "27 sep–27 oct", 30.82, 0.0),
    (dt.date(2026, 11, 27), "28 oct–27 nov", 0.0, 8.94),
]
# Estimados de la cuenta personal que ahora cubre el dato real.
REEMPLAZADOS = ["est:anthropic:2026-09", "est:anthropic:2026-10"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--aplicar", action="store_true")
    a = ap.parse_args()
    antes = gs.resumen()
    with get_db() as db:
        cur = db.cursor
        for fin, texto, fynder, respawn in PERIODOS:
            usd = round(fynder + respawn, 2)
            gs._upsert(cur, fin, "Anthropic",
                       f"Llaves de Fynder en la cuenta personal de Claude API, {texto} "
                       f"(Fynder US${fynder:.2f} + Respawn-Fynder US${respawn:.2f})",
                       "manual", f"anthropic-personal:{fin.isoformat()}", monto_usd=usd,
                       notas="Consumo real por llave (Excel de débitos Claude API 27-ago–27-nov-2026)")
        for ref in REEMPLAZADOS:
            cur.execute("DELETE FROM gastos_operacion WHERE referencia = %s", (ref,))
        # Agosto: el estimado queda solo para el 1–26 (lo demás ya es real).
        reg = float(fetch_one(cur, """SELECT COALESCE(SUM(estimated_cost_usd), 0) AS s FROM ai_usage_log
                                      WHERE provider = 'anthropic' AND created_at >= '2026-08-01'
                                        AND created_at < '2026-08-27'""")["s"] or 0)
        usd_ago = round(reg * gs.FACTOR_REAL, 2)
        cur.execute("DELETE FROM gastos_operacion WHERE referencia = 'est:anthropic:2026-08'")
        if usd_ago > 0:
            gs._upsert(cur, dt.date(2026, 8, 26), "Anthropic",
                       f"Estimado 01–26/08 (otra cuenta): registro de uso US${reg:.2f} × {gs.FACTOR_REAL}",
                       "manual", "est:anthropic:2026-08", monto_usd=usd_ago,
                       notas="Estimado con el registro de uso; desde el 27-ago hay consumo real por llave")
        despues = fetch_one(cur, "SELECT SUM(monto_cop) AS s FROM gastos_operacion WHERE fecha >= %s", (gs.DESDE,))["s"]
        if a.aplicar:
            db.conn.commit()
        else:
            db.conn.rollback()
    total = round(float(despues))
    parte = round(total * gs.PORCENTAJE / 100)
    print(f"Antes:   total ${antes['total_cop']:,.0f} · parte del socio ${antes['parte_socio_cop']:,.0f} "
          f"· pagado ${antes['pagado_cop']:,.0f} · saldo ${antes['saldo_cop']:,.0f}")
    print(f"Después: total ${total:,.0f} · parte del socio ${parte:,.0f} · saldo ${parte - antes['pagado_cop']:,.0f}")
    print("Aplicado." if a.aplicar else "Vista previa (nada se guardó): agrega --aplicar para escribir en la base.")


if __name__ == "__main__":
    main()
