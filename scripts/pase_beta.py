"""
Pase de bienvenida a la beta para UN agente: crea su código de acceso de un solo uso (plan Fundador,
migración 066) y entrega su link personal a getfynder.com/beta y el mensaje de WhatsApp listo.

    venv-mcp/Scripts/python scripts/pase_beta.py --nombre "Ana Restrepo"                     # solo muestra
    venv-mcp/Scripts/python scripts/pase_beta.py --nombre "Ana Restrepo" --celular 3001234567 --aplicar
    venv-mcp/Scripts/python scripts/pase_beta.py --lista                                       # pases creados

- El código es del agente (ANA-K7Q2): un uso, vence el 31-dic-2026 (fin del día en Bogotá) y en
  `notas` queda «Pase beta: <nombre>» para saber quién lo usó.
- Revisa los cupos de Fundador (fundador_service.CUPOS): si no quedan, no crea nada.
- Con --celular arma también el link wa.me con el mensaje ya escrito.
- Sin --aplicar no escribe en la base.
"""
import argparse
import io
import os
import re
import secrets
import sys
import unicodedata
from urllib.parse import quote

if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from src.services import codigos_acceso_service as codigos  # noqa: E402
from src.services import fundador_service as fundador  # noqa: E402
from src.services.db import fetch_all, get_db  # noqa: E402

BASE = "https://getfynder.com/beta"
VENCE = "2027-01-01T04:59:59+00:00"          # 31-dic-2026, fin del día en Bogotá
ALFABETO = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # sin 0/O, 1/I/L: se dictan por teléfono sin confusión
FIRMA = "Juan Pablo"


def _plano(t: str) -> str:
    t = unicodedata.normalize("NFKD", t or "")
    return "".join(c for c in t if not unicodedata.combining(c))


def codigo_para(nombre: str) -> str:
    pila = re.sub(r"[^A-Z]", "", _plano(nombre.split()[0]).upper())[:8] or "FYNDER"
    return f"{pila}-{''.join(secrets.choice(ALFABETO) for _ in range(4))}"


def link_para(nombre: str, codigo: str) -> str:
    # UTM (15-nov-2026): sin ellos todo el tráfico llegaba a PostHog como $direct.
    return f"{BASE}?n={quote(nombre.strip())}&c={quote(codigo)}&utm_source=whatsapp&utm_medium=pase&utm_campaign=beta"


def mensaje(nombre: str, codigo: str, link: str) -> str:
    pila = nombre.strip().split()[0]
    return (f"¡Hola {pila}! 👋 Soy {FIRMA}, de Fynder.\n\n"
            "Te escogimos para la *beta privada de Fynder*: un grupo pequeño de agentes que lo usa antes que nadie "
            "y nos ayuda a construirlo. Findy te busca inmuebles en toda la red, te dice quién busca los tuyos y "
            "cómo está cada zona.\n\n"
            "Aquí está tu pase, con todo para empezar hoy 👇\n"
            f"{link}\n\n"
            f"Tu código es *{codigo}*: te da el plan Fundador gratis hasta el 15 de enero. "
            "Es solo para ti. Cualquier cosa, me escribes. 🙌")


def _celular(c: str) -> str:
    d = re.sub(r"\D", "", c or "")[-10:]
    if len(d) != 10 or not d.startswith("3"):
        raise SystemExit("El celular debe tener 10 dígitos y empezar por 3.")
    return d


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--nombre", help="Nombre del agente como quieres que salga en su pase")
    ap.add_argument("--celular", help="Opcional: arma el link wa.me con el mensaje")
    ap.add_argument("--codigo", help="Opcional: un código a mano (si no, NOMBRE-XXXX)")
    ap.add_argument("--aplicar", action="store_true", help="Crea el código en producción")
    ap.add_argument("--lista", action="store_true", help="Pases creados y si ya se usaron")
    a = ap.parse_args()

    cupos = fundador.cupos()
    if a.lista:
        with get_db() as db:
            filas = fetch_all(db.cursor, """
                SELECT c.codigo, c.notas, c.usos, c.created_at, u.nombre AS quien
                FROM codigos_acceso c
                LEFT JOIN codigos_acceso_canjes k ON k.codigo = c.codigo
                LEFT JOIN chat_users u ON u.id = k.user_id
                WHERE c.notas LIKE 'Pase beta:%%' ORDER BY c.created_at DESC""")
        print(f"Cupos de Fundador: {cupos['usados']} de {cupos['total']} usados ({cupos['libres']} libres)\n")
        for f in filas:
            estado = f"usado por {f['quien']}" if f["usos"] else "sin usar"
            print(f"  {f['codigo']:<14} {f['notas'][len('Pase beta: '):]:<28} {estado:<30} {f['created_at']:%d-%b}")
        return

    if not a.nombre or len(a.nombre.strip()) < 2:
        raise SystemExit("Falta --nombre.")
    nombre = re.sub(r"\s+", " ", a.nombre.strip())[:40]
    celular = _celular(a.celular) if a.celular else None
    codigo = codigos.normalizar(a.codigo) if a.codigo else codigo_para(nombre)

    print(f"Cupos de Fundador: {cupos['usados']} de {cupos['total']} usados ({cupos['libres']} libres)")
    if cupos["libres"] <= 0:
        raise SystemExit("No quedan cupos de Fundador: el código no le aplicaría. Sube FYNDER_FUNDADORES_CUPOS antes.")

    if a.aplicar:
        try:
            codigos.crear(codigo, usos_max=1, vence_at=VENCE, notas=f"Pase beta: {nombre}", creado_por="skill pase-beta")
        except codigos.CodigoError as e:
            if e.codigo != "duplicado" or a.codigo:
                raise SystemExit(f"No se creó: {e.mensaje}")
            codigo = codigo_para(nombre)      # choque improbable: otro sufijo
            codigos.crear(codigo, usos_max=1, vence_at=VENCE, notas=f"Pase beta: {nombre}", creado_por="skill pase-beta")
        print(f"✔ Código creado en producción: {codigo} (1 uso, vence el 31-dic-2026)")
    else:
        print(f"(vista previa: sin --aplicar no se creó nada; el código sería {codigo})")

    link = link_para(nombre, codigo)
    texto = mensaje(nombre, codigo, link)
    print(f"\nLINK: {link}")
    if celular:
        print(f"WHATSAPP: https://wa.me/57{celular}?text={quote(texto)}")
    print("\n----- MENSAJE -----\n" + texto + "\n-------------------")


if __name__ == "__main__":
    main()
