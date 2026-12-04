"""
Operación de las invitaciones a la beta por WhatsApp (Kapso, migración 089).

    python scripts/beta_whatsapp.py --numeros                 # números del proyecto de Kapso (elige el de Fynder)
    python scripts/beta_whatsapp.py --plantillas              # plantillas de la WABA y su estado en Meta
    python scripts/beta_whatsapp.py --crear-plantilla fynder_invitacion_v2     # la somete a Meta (con el video)
    python scripts/beta_whatsapp.py --preguntar 3001234567 "¿de dónde sacaste mi número?"
                                                              # qué contestaría la IA (no envía nada)
    python scripts/beta_whatsapp.py --vista-previa 10         # los 10 siguientes de la fila y su mensaje
    python scripts/beta_whatsapp.py --probar 3001234567       # te manda la plantilla a TU celular (prueba)
    python scripts/beta_whatsapp.py --estado                  # campaña, embudo y hoy
    python scripts/beta_whatsapp.py --webhook https://proyecto-cupido-backend-….herokuapp.com/api/webhooks/kapso
                                                              # registra el webhook en Kapso (si no existe)

Lee el .env (KAPSO_API_KEY, KAPSO_PHONE_NUMBER_ID, KAPSO_WABA_ID, FYNDER_BETA_PLANTILLA…).
Solo --crear-plantilla, --probar y --webhook hacen algo fuera de la lectura.
"""

import argparse
import io
import json
import os
import sys

if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from src.services import beta_whatsapp_service as beta  # noqa: E402
from src.services import kapso_service as kapso  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--numeros", action="store_true")
    ap.add_argument("--plantillas", action="store_true")
    ap.add_argument("--crear-plantilla", metavar="NOMBRE")
    ap.add_argument("--vista-previa", type=int, metavar="N")
    ap.add_argument("--probar", metavar="CELULAR")
    ap.add_argument("--estado", action="store_true")
    ap.add_argument("--preguntar", nargs=2, metavar=("CELULAR", "MENSAJE"))
    ap.add_argument("--webhook", metavar="URL")
    a = ap.parse_args()

    if a.numeros:
        for n in kapso.numeros():
            print({k: n.get(k) for k in ("id", "phone_number_id", "display_phone_number", "verified_name", "name",
                                         "status", "quality_rating", "business_account_id", "waba_id")
                   if n.get(k) is not None})
    if a.plantillas:
        for p in kapso.plantillas():
            print(f"  {p.get('name'):<32} {p.get('language'):<6} {p.get('category'):<14} {p.get('status')}")
    if a.crear_plantilla:
        handle = None
        if a.crear_plantilla != beta.PLANTILLA_V1:
            os.environ["FYNDER_BETA_PLANTILLA"] = a.crear_plantilla   # para que video_url() lo tome
            url = beta.video_url()
            print(f"Subiendo el video de ejemplo desde {url} …")
            handle = kapso.handle_ejemplo(url)
        d = beta.definicion_plantilla(a.crear_plantilla, handle)
        print(json.dumps(d, ensure_ascii=False, indent=2))
        print(kapso.crear_plantilla(d))
        print(f"\nSometida a Meta. Cuando quede APPROVED, pon FYNDER_BETA_PLANTILLA={a.crear_plantilla} en Heroku.")
    if a.vista_previa:
        for x in beta.proxima_tanda(a.vista_previa):
            print(f"\n— {x['nombre'] or '(sin nombre)'} · {x['inmobiliaria'] or ''} · {x['inmuebles_activos']} inm.")
            print(x["mensaje"])
    if a.probar:
        tel = "".join(c for c in a.probar if c.isdigit())[-10:]
        # Lo deja en la lista como invitado (fuente 'otro') para que su respuesta siga el flujo real.
        from src.services.db import get_db
        with get_db() as db:
            db.cursor.execute("""
                INSERT INTO ventas_agentes (telefono_10, nombre, fuente, estado, gancho, notas)
                VALUES (%s, 'Prueba', 'otro', 'pendiente', '{"tipo": "inventario", "n": 12}'::jsonb, 'Número de prueba')
                ON CONFLICT (telefono_10) DO UPDATE SET invitacion_at = NULL, acepto_at = NULL,
                    estado = CASE WHEN ventas_agentes.estado = 'excluido' THEN 'pendiente' ELSE ventas_agentes.estado END
            """, (tel,))
            db.conn.commit()
        from src.services.db import fetch_one
        with get_db() as db:
            agente = fetch_one(db.cursor, "SELECT * FROM ventas_agentes WHERE telefono_10 = %s", (tel,))
        ok = beta.invitar(dict(agente))
        print(f"{'Enviada' if ok else 'NO salió'} a …{tel[-4:]}. Mira el inbox en Admin › Ventas › WhatsApp y toca "
              "«Sí, quiero entrar»: si ese celular no tiene cuenta en Fynder, te llega el link de un toque.")
    if a.webhook:
        existentes = [w for w in kapso.webhooks() if (w.get("url") or "").rstrip("/") == a.webhook.rstrip("/")]
        if existentes:
            print(f"Ya existe: {existentes[0].get('id')} (activo={existentes[0].get('active')})")
        else:
            print(kapso.crear_webhook(a.webhook))
    if a.preguntar:
        from src.services import beta_asistente_service as asistente
        from src.services.db import fetch_one, get_db
        tel = "".join(c for c in a.preguntar[0] if c.isdigit())[-10:]
        with get_db() as db:
            agente = fetch_one(db.cursor, "SELECT * FROM ventas_agentes WHERE telefono_10 = %s", (tel,))
            conv = asistente._conversacion(db.cursor, tel)
        conv.append({"direccion": "in", "texto": a.preguntar[1], "tipo": "text"})
        print(json.dumps(asistente.decidir(conv, dict(agente or {"nombre": "Prueba"})), ensure_ascii=False, indent=2))
    if a.estado:
        from src.services import whatsapp_inbox_service as inbox
        print(json.dumps({"campana": beta.campana(), "metricas": inbox.metricas()}, ensure_ascii=False,
                         indent=2, default=str))


if __name__ == "__main__":
    main()
