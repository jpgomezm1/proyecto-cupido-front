"""
Webhook de Kapso (WhatsApp de la línea de ventas), migración 089.

    POST /api/webhooks/kapso

Público, pero firmado: `X-Webhook-Signature` es el HMAC-SHA256 (hex) del cuerpo crudo con
KAPSO_WEBHOOK_SECRET. Sin secreto responde 503 (falla cerrado); con firma mala, 401.
`X-Idempotency-Key` se repite en los reintentos: el evento se guarda una sola vez.
Kapso espera respuesta en menos de 10 s y reintenta a los 10 y 40 s si recibe un 5xx.
Se responde 200 aunque aplicar el evento falle (queda en wa_eventos con estado 'error').
"""

import hashlib
import json
import os

from flask import Blueprint, jsonify, request

from src.services import kapso_service as kapso
from src.services import whatsapp_inbox_service as inbox

kapso_webhook_bp = Blueprint('kapso_webhook', __name__, url_prefix='/api/webhooks')


@kapso_webhook_bp.route('/kapso', methods=['POST'])
def recibir():
    if not os.getenv("KAPSO_WEBHOOK_SECRET"):
        return jsonify({"ok": False, "error": "webhook sin configurar"}), 503
    cuerpo = request.get_data(cache=True) or b""
    if not kapso.firma_valida(cuerpo, request.headers.get("X-Webhook-Signature")):
        return jsonify({"ok": False, "error": "firma inválida"}), 401
    try:
        payload = json.loads(cuerpo or b"{}")
    except ValueError:
        return jsonify({"ok": False, "error": "json inválido"}), 400
    evento = request.headers.get("X-Webhook-Event") or payload.get("event") or payload.get("type") or ""
    clave = request.headers.get("X-Idempotency-Key") or hashlib.sha256(cuerpo).hexdigest()
    try:
        res = inbox.procesar_webhook(evento, payload if isinstance(payload, dict) else {"data": payload}, clave)
    except RuntimeError as e:   # se guardó pero no se pudo aplicar: queda para reprocesar
        print(f"⚠️ Webhook Kapso {evento}: {e}")
        return jsonify({"ok": True, "guardado": True}), 200
    except Exception as e:  # noqa: BLE001 — no se pudo ni guardar: que Kapso reintente
        print(f"❌ Webhook Kapso sin guardar {evento}: {e}")
        return jsonify({"ok": False}), 500
    return jsonify({"ok": True, **res}), 200
