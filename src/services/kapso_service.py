"""
Cliente de Kapso (API oficial de WhatsApp de Meta a través de Kapso), la línea de ventas de Fynder.

Es el único lugar que habla con Kapso. Variables de entorno:

    KAPSO_API_KEY           llave del proyecto de Kapso
    KAPSO_PHONE_NUMBER_ID   el número de Fynder (no el de irrelevant/Órbita)
    KAPSO_WABA_ID           cuenta de WhatsApp Business (para listar/crear plantillas)
    KAPSO_WEBHOOK_SECRET    secreto con el que Kapso firma el webhook (HMAC-SHA256 del cuerpo)

Regla de errores (la misma de Órbita): un 4xx es «no se envió»; un timeout o un 5xx es ambiguo
(pudo salir) y NO se reintenta solo, para no mandarle dos veces el mensaje a nadie.
"""

import hashlib
import hmac
import os
from typing import Any, Dict, List, Optional

import requests

META = "https://api.kapso.ai/meta/whatsapp/v24.0"
PLATAFORMA = "https://api.kapso.ai/platform/v1"
TIMEOUT = 15


class KapsoError(Exception):
    def __init__(self, mensaje: str, ambiguo: bool = False, codigo: Optional[int] = None,
                 detalle: Optional[Dict[str, Any]] = None):
        super().__init__(mensaje)
        self.mensaje, self.ambiguo, self.codigo, self.detalle = mensaje, ambiguo, codigo, detalle or {}


def configurado() -> bool:
    return bool(os.getenv("KAPSO_API_KEY") and os.getenv("KAPSO_PHONE_NUMBER_ID"))


def _numero() -> str:
    pnid = os.getenv("KAPSO_PHONE_NUMBER_ID")
    if not pnid:
        raise KapsoError("Falta KAPSO_PHONE_NUMBER_ID")
    return pnid


def _llamar(metodo: str, url: str, **kw) -> Dict[str, Any]:
    llave = os.getenv("KAPSO_API_KEY")
    if not llave:
        raise KapsoError("Falta KAPSO_API_KEY")
    try:
        r = requests.request(metodo, url, headers={"X-API-Key": llave}, timeout=TIMEOUT, **kw)
    except requests.RequestException as e:
        raise KapsoError(f"Kapso no respondió: {e}", ambiguo=True)
    try:
        cuerpo = r.json()
    except ValueError:
        cuerpo = {"texto": r.text[:500]}
    if r.status_code >= 500 or r.status_code == 408:
        raise KapsoError(f"Kapso {r.status_code}", ambiguo=True, codigo=r.status_code, detalle=cuerpo)
    if r.status_code >= 400:
        err = (cuerpo.get("error") if isinstance(cuerpo, dict) else None) or cuerpo
        msg = err.get("message") if isinstance(err, dict) else str(err)
        raise KapsoError(f"Kapso {r.status_code}: {msg}", codigo=r.status_code, detalle=cuerpo)
    return cuerpo if isinstance(cuerpo, dict) else {"data": cuerpo}


# ── envíos ───────────────────────────────────────────────────────────────────

def _enviar(telefono_10: str, cuerpo: Dict[str, Any], referencia: Optional[str] = None) -> str:
    """Devuelve el wamid. `referencia` vuelve en los webhooks de estado (biz_opaque_callback_data)."""
    datos = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": f"57{telefono_10}", **cuerpo}
    if referencia:
        datos["biz_opaque_callback_data"] = referencia
    res = _llamar("POST", f"{META}/{_numero()}/messages", json=datos)
    try:
        return res["messages"][0]["id"]
    except (KeyError, IndexError, TypeError):
        raise KapsoError("Kapso respondió sin id de mensaje", ambiguo=True, detalle=res)


def enviar_texto(telefono_10: str, texto: str, referencia: Optional[str] = None) -> str:
    """Texto libre: solo dentro de las 24 h desde el último mensaje de la persona."""
    return _enviar(telefono_10, {"type": "text", "text": {"body": texto[:4096], "preview_url": True}}, referencia)


def enviar_plantilla(telefono_10: str, nombre: str, idioma: str, parametros_cuerpo: List[str],
                     referencia: Optional[str] = None, video_url: Optional[str] = None) -> str:
    componentes = []
    if video_url:   # encabezado de video: WhatsApp lo descarga del link (https, mp4, máx. 16 MB)
        componentes.append({"type": "header", "parameters": [{"type": "video", "video": {"link": video_url}}]})
    if parametros_cuerpo:
        componentes.append({"type": "body", "parameters": [{"type": "text", "text": p} for p in parametros_cuerpo]})
    return _enviar(telefono_10, {"type": "template",
                                 "template": {"name": nombre, "language": {"code": idioma}, "components": componentes}},
                   referencia)


def marcar_leido(wamid: str) -> None:
    try:
        _llamar("POST", f"{META}/{_numero()}/messages",
                json={"messaging_product": "whatsapp", "status": "read", "message_id": wamid})
    except KapsoError:
        pass   # cosmético: no importa si falla


# ── plantillas y número ──────────────────────────────────────────────────────

def plantillas() -> List[Dict[str, Any]]:
    waba = os.getenv("KAPSO_WABA_ID")
    if not waba:
        raise KapsoError("Falta KAPSO_WABA_ID")
    return _llamar("GET", f"{META}/{waba}/message_templates", params={"limit": 100}).get("data", [])


def crear_plantilla(definicion: Dict[str, Any]) -> Dict[str, Any]:
    waba = os.getenv("KAPSO_WABA_ID")
    if not waba:
        raise KapsoError("Falta KAPSO_WABA_ID")
    return _llamar("POST", f"{META}/{waba}/message_templates", json=definicion)


def handle_ejemplo(url: str, mime: str = "video/mp4") -> str:
    """El ejemplo que Meta pide para revisar una plantilla con video en el encabezado
    (`example.header_handle`): Kapso baja el archivo del link y lo sube con el resumable upload."""
    r = _llamar("POST", f"{PLATAFORMA}/whatsapp/media", json={"media_ingest": {
        "phone_number_id": _numero(), "source": url, "delivery": "meta_resumable_asset", "mime_type": mime}})
    h = ((r.get("data") or {}).get("target") or {}).get("handle")
    if not h:
        raise KapsoError("Kapso no devolvió el handle del ejemplo", detalle=r)
    return h


def numeros() -> List[Dict[str, Any]]:
    return _llamar("GET", f"{PLATAFORMA}/whatsapp/phone_numbers").get("data", [])


def estado_linea() -> Dict[str, Any]:
    """Calidad del número según Meta (GREEN/YELLOW/RED) y su límite de personas por 24 h (TIER_2K…)."""
    d = _llamar("GET", f"{META}/{_numero()}",
                params={"fields": "quality_rating,whatsapp_business_manager_messaging_limit,status"})
    return {"calidad": d.get("quality_rating"), "limite": d.get("whatsapp_business_manager_messaging_limit"),
            "estado": d.get("status")}


def salud() -> Dict[str, Any]:
    return _llamar("GET", f"{PLATAFORMA}/whatsapp/phone_numbers/{_numero()}/health")


EVENTOS_WEBHOOK = ["whatsapp.message.received", "whatsapp.message.sent", "whatsapp.message.delivered",
                   "whatsapp.message.read", "whatsapp.message.failed",
                   "whatsapp.contact.marketing_preference_changed"]


def webhooks() -> List[Dict[str, Any]]:
    return _llamar("GET", f"{PLATAFORMA}/whatsapp/phone_numbers/{_numero()}/webhooks").get("data", [])


def crear_webhook(url: str) -> Dict[str, Any]:
    secreto = os.getenv("KAPSO_WEBHOOK_SECRET")
    if not secreto:
        raise KapsoError("Falta KAPSO_WEBHOOK_SECRET (invéntalo largo y ponlo también en Heroku)")
    return _llamar("POST", f"{PLATAFORMA}/whatsapp/phone_numbers/{_numero()}/webhooks", json={
        "whatsapp_webhook": {"url": url, "kind": "kapso", "secret_key": secreto, "events": EVENTOS_WEBHOOK,
                             "active": True, "buffer_enabled": False, "payload_version": "v2"}})


# ── webhook ──────────────────────────────────────────────────────────────────

def firma_valida(cuerpo: bytes, firma: Optional[str]) -> bool:
    secreto = os.getenv("KAPSO_WEBHOOK_SECRET")
    if not secreto or not firma:
        return False
    esperado = hmac.new(secreto.encode(), cuerpo, hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperado, firma.strip().lower())
