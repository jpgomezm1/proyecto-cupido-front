"""
Envío liviano de WhatsApp por UltraMSG.

Espeja `WhatsAppBot.send_message` pero sin instanciar el bot completo (que arrastra
dependencias pesadas). Lo usan servicios que solo necesitan mandar un mensaje
—p. ej. las PUNTAS a Hernán (A2)— desde el proceso MCP.
"""

import os
from typing import Any, Dict

import requests

_TIMEOUT = 20  # segundos


class WhatsAppSendError(Exception):
    """Falla al enviar un WhatsApp por UltraMSG (config faltante o error de red)."""


def enviar_whatsapp(to: str, body: str) -> Dict[str, Any]:
    """
    Envía un mensaje de texto por UltraMSG. `to` en formato internacional (+57...).
    Devuelve la respuesta JSON de UltraMSG, o lanza WhatsAppSendError.
    """
    instance_id = os.getenv("ULTRAMSG_INSTANCE_ID")
    token = os.getenv("ULTRAMSG_TOKEN")
    if not instance_id or not token:
        raise WhatsAppSendError("Faltan credenciales de UltraMSG (ULTRAMSG_INSTANCE_ID / ULTRAMSG_TOKEN).")
    if not to:
        raise WhatsAppSendError("Falta el destinatario (to).")

    url = f"https://api.ultramsg.com/{instance_id}/messages/chat"
    try:
        resp = requests.post(url, data={"token": token, "to": to, "body": body}, timeout=_TIMEOUT)
        resp.raise_for_status()
        return resp.json()
    except requests.exceptions.RequestException as e:
        raise WhatsAppSendError(f"Error enviando WhatsApp: {e}") from e


# ── ¿La instancia está conectada a WhatsApp? ─────────────────────────────────
# Desconectada, UltraMSG igual acepta los mensajes y los deja en cola (6 al 10-nov-2026: tres días sin
# salir ni un código de verificación y Fynder creyéndolos enviados). Se pregunta su estado, con caché.
_ESTADO: Dict[str, Any] = {"t": 0.0, "conectada": True}
_TTL_ESTADO = 60


def instancia_conectada(forzar: bool = False) -> bool:
    """True si la instancia de UltraMSG está autenticada en WhatsApp. Si no se puede saber
    (sin credenciales o sin red), se asume que sí: no se bloquea un envío por una duda."""
    import time
    if not forzar and time.time() - _ESTADO["t"] < _TTL_ESTADO:
        return _ESTADO["conectada"]
    instance_id, token = os.getenv("ULTRAMSG_INSTANCE_ID"), os.getenv("ULTRAMSG_TOKEN")
    conectada = True
    if instance_id and token:
        try:
            r = requests.get(f"https://api.ultramsg.com/{instance_id}/instance/status", params={"token": token}, timeout=8)
            estado = (((r.json() or {}).get("status") or {}).get("accountStatus") or {}).get("status")
            conectada = estado == "authenticated" if estado else True
        except Exception:  # noqa: BLE001
            conectada = True
    _ESTADO.update(t=time.time(), conectada=conectada)
    return conectada


def enviar_whatsapp_seguro(to: str, body: str) -> Dict[str, Any]:
    """Como enviar_whatsapp, pero falla si la instancia está desconectada (en vez de dejarlo en cola)."""
    if not instancia_conectada():
        raise WhatsAppSendError("La instancia de WhatsApp está desconectada: el mensaje no saldría.")
    return enviar_whatsapp(to, body)
