"""Solo lectura: qué pasa con los links de los grupos de oferta (captura_salud, desde el 15-nov-2026).

    venv/Scripts/python -X utf8 scripts/embudo_captura.py [--dias 7]

Además, una vista histórica por semana desde los eventos Propiedad_Captada (nuevas vs repetidas),
que existen desde antes del registro nuevo.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(".env")
from src.services import captura_salud  # noqa: E402
from src.services.db import fetch_all, get_db  # noqa: E402

ORDEN = ["nueva", "repetida", "repetida_inactiva", "fallo", "no_soportado", "no_texto", "link_extra"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dias", type=int, default=7)
    a = ap.parse_args()

    e = captura_salud.embudo(a.dias)
    print(f"\nLinks de los grupos de oferta, últimos {a.dias} días")
    tot = e["total"]
    n = sum(tot.values()) or 1
    for k in ORDEN + [k for k in tot if k not in ORDEN]:
        if tot.get(k):
            print(f"  {k:<18} {tot[k]:>6}  {100 * tot[k] / n:5.1f} %")
    if e["por_grupo"]:
        print("\nPor grupo")
        for g, r in sorted(e["por_grupo"].items(), key=lambda x: -sum(x[1].values())):
            print(f"  {g[:40]:<40} " + "  ".join(f"{k}={r[k]}" for k in ORDEN if r.get(k)))
    if e["portales_no_leidos"]:
        print("\nPortales que llegan y no leemos")
        for d, c in e["portales_no_leidos"].items():
            print(f"  {d:<40} {c}")

    print("\nHistórico por semana (eventos Propiedad_Captada)")
    with get_db() as db:
        filas = fetch_all(db.cursor, """
          SELECT date_trunc('week', e.fecha_evento)::date sem, COUNT(*) total,
            COUNT(*) FILTER (WHERE p.fecha_creacion >= e.fecha_evento - interval '2 minutes') nuevas,
            COUNT(*) FILTER (WHERE p.fecha_creacion <  e.fecha_evento - interval '2 minutes') repetidas
          FROM eventos_log e LEFT JOIN propiedades p ON p.id = e.propiedad_id
          WHERE e.tipo_evento = 'Propiedad_Captada' AND e.resultado = 'Exitoso'
            AND e.fecha_evento >= now() - interval '10 weeks'
          GROUP BY 1 ORDER BY 1""")
    for f in filas:
        print(f"  {f['sem']}  links {f['total']:>5}  nuevas {f['nuevas']:>5}  repetidas {f['repetidas']:>5}"
              f"  ({100 * f['repetidas'] / (f['total'] or 1):.0f} % repetidas)")


if __name__ == "__main__":
    main()
