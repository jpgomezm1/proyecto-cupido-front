"""
SMS por Twilio: respaldo del código de verificación cuando WhatsApp no sale (10-nov-2026: UltraMSG
estuvo tres días desconectado y nadie pudo verificar su celular).

Se activa con las variables de entorno:
    TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN y TWILIO_FROM (número o remitente de Twilio)
    o, en vez de TWILIO_FROM, TWILIO_MESSAGING_SERVICE_SID.
Sin ellas, `disponible()` es False y la app no ofrece el SMS. Sin SDK: un POST a la API REST.
"""
import os
from typing import Any, Dict

import requests

_TIMEOUT = 20


class SMSError(Exception):
    """Falla al enviar un SMS (sin configuración o error del proveedor)."""


def disponible() -> bool:
    return bool(os.getenv("TWILIO_ACCOUNT_SID") and os.getenv("TWILIO_AUTH_TOKEN")
                and (os.getenv("TWILIO_FROM") or os.getenv("TWILIO_MESSAGING_SERVICE_SID")))


def enviar_sms(to: str, body: str) -> Dict[str, Any]:
    """Envía un SMS. `to` en formato internacional (+57…)."""
    if not disponible():
        raise SMSError("El SMS no está configurado (faltan las llaves de Twilio).")
    if not to or not to.startswith("+"):
        raise SMSError("El destinatario debe ir en formato internacional (+57…).")
    sid, token = os.environ["TWILIO_ACCOUNT_SID"], os.environ["TWILIO_AUTH_TOKEN"]
    datos = {"To": to, "Body": body}
    if os.getenv("TWILIO_MESSAGING_SERVICE_SID"):
        datos["MessagingServiceSid"] = os.environ["TWILIO_MESSAGING_SERVICE_SID"]
    else:
        datos["From"] = os.environ["TWILIO_FROM"]
    try:
        r = requests.post(f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
                          data=datos, auth=(sid, token), timeout=_TIMEOUT)
    except requests.exceptions.RequestException as e:
        raise SMSError(f"No se pudo enviar el SMS: {e}") from e
    if r.status_code >= 400:
        try:
            detalle = r.json().get("message")
        except ValueError:
            detalle = r.text[:200]
        raise SMSError(f"Twilio rechazó el SMS ({r.status_code}): {detalle}")
    return r.json()
