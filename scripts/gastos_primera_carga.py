"""
Primera carga de los gastos de la operación (migración 087). Escribe en la base: lo corre el usuario.

    venv/Scripts/python -X utf8 scripts/gastos_primera_carga.py [--historial-anthropic RUTA.json] [--aplicar]

1. Baja la TRM oficial desde antes del 11-jul-2026.
2. Si se da el JSON del historial de Anthropic (sacado con la Admin API, una fila por día, llave y modelo),
   carga el costo oficial de las llaves de Fynder (FYNDER_ANTHROPIC_KEYS, por defecto «Fynder»).
3. Carga los estimados de lo que no tiene factura (gastos_service.ESTIMADOS_FALTANTES).
4. Corre la sincronización completa: IA estimada de los días sin dato oficial y los cargos recurrentes.
Sin --aplicar solo muestra lo que haría.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(".env")
from src.services import gastos_service as gs  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--historial-anthropic")
    ap.add_argument("--aplicar", action="store_true")
    a = ap.parse_args()
    llaves = [n.strip() for n in os.getenv("FYNDER_ANTHROPIC_KEYS", "Fynder").split(",") if n.strip()]
    filas = json.load(open(a.historial_anthropic, encoding="utf-8")) if a.historial_anthropic else []
    usd = sum(float(f["usd"]) for f in filas if f.get("api_key") in llaves)
    print(f"Historial de Anthropic: {len(filas)} filas · llaves {llaves} · US$ {usd:,.2f}")
    print(f"Estimados de lo que no tiene factura: US$ {sum(x[4] for x in gs.ESTIMADOS_FALTANTES):,.2f}")
    for ref, fecha, prov, concepto, v in gs.ESTIMADOS_FALTANTES:
        print(f"  {fecha}  {prov:<10} US$ {v:7.2f}  {concepto}")
    if not a.aplicar:
        print("Vista previa: agrega --aplicar para escribir en la base.")
        return
    if filas:
        print("Anthropic oficial:", gs.cargar_historial_anthropic(filas, llaves))
    print("Estimados de lo que no tiene factura:", gs.cargar_estimados_faltantes())
    print("Sincronización completa:", gs.sincronizar(completo=True))
    r = gs.resumen()
    print(f"\nTotal desde {r['desde']}: ${r['total_cop']:,.0f} · parte del socio ({r['porcentaje']:.0f} %): "
          f"${r['parte_socio_cop']:,.0f} · pagado ${r['pagado_cop']:,.0f} · saldo ${r['saldo_cop']:,.0f}")
    if r["faltan_montos"]:
        print("Faltan montos en los fijos:", "; ".join(r["faltan_montos"]))


if __name__ == "__main__":
    main()
