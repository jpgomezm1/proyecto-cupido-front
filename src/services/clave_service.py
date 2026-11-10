"""
«¿Olvidaste tu clave?» sin pasar por soporte (migración 080).

- `solicitar(usuario)`: el agente escribe su correo o su celular. Si hay una cuenta activa, le llega
  un código de 6 dígitos por WhatsApp (solo al celular VERIFICADO: uno auto-declarado no prueba que
  sea suyo) y por correo (si es un correo real). La respuesta es la misma exista o no la cuenta,
  para no revelar qué correos están registrados.
- `restablecer(usuario, codigo, clave)`: con el código correcto cambia la clave y cierra las
  sesiones web anteriores (las del MCP siguen). Devuelve el correo para que el front entre con la
  clave nueva.

Reglas: el código se guarda como hash, vence a los 15 min, admite 5 intentos y un código nuevo
invalida los anteriores; máximo 3 códigos por cuenta por hora (más el límite por IP en main.py).
"""

import hashlib
import hmac
import json
import re
import secrets
from datetime import timedelta
from typing import Any, Dict, List, Optional

from src.services import correo_service
from src.services.db import get_db, fetch_one, scalar
from src.services.registro_service import MIN_CLAVE, RegistroError
from src.services.textutils import normalize_phone
from src.services.whatsapp_sender import WhatsAppSendError, enviar_whatsapp

VIGENCIA = timedelta(minutes=15)
MAX_INTENTOS = 5
MAX_ENVIOS_HORA = 3

GENERICO = "Si hay una cuenta con ese dato, te enviamos un código."
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _hash(user_id: int, codigo: str) -> str:
    return hashlib.sha256(f"clave:{user_id}:{codigo}".encode()).hexdigest()


def _validar_usuario(usuario: Optional[str]) -> str:
    usuario = (usuario or "").strip()
    if "@" in usuario:
        if not _EMAIL_RE.match(usuario):
            raise RegistroError("invalido", "Escribe un correo válido.", "usuario")
    elif len(re.sub(r"\D", "", usuario)) < 10:
        raise RegistroError("invalido", "Escribe el correo de tu cuenta o tu celular.", "usuario")
    return usuario


def _buscar(cur, usuario: str) -> Optional[Dict[str, Any]]:
    """Cuenta activa por correo, o por celular verificado (los 10 dígitos)."""
    if "@" in usuario:
        return fetch_one(cur, """
            SELECT id, nombre, email, telefono, telefono_verificado FROM chat_users
            WHERE activo AND lower(email) = %s LIMIT 1
        """, (usuario.lower(),))
    tel10 = normalize_phone(usuario)
    if not tel10 or len(tel10) != 10:
        return None
    return fetch_one(cur, """
        SELECT id, nombre, email, telefono, telefono_verificado FROM chat_users
        WHERE activo AND telefono_verificado
          AND RIGHT(REGEXP_REPLACE(COALESCE(telefono, ''), '[^0-9]', '', 'g'), 10) = %s
        ORDER BY id LIMIT 1
    """, (tel10,))


def canales_de(u: Dict[str, Any]) -> List[str]:
    canales: List[str] = []
    if u.get("telefono_verificado") and u.get("telefono"):
        canales.append("whatsapp")
    if correo_service.destinatario_real(u.get("email")):
        canales.append("correo")
    return canales


def solicitar(usuario: Optional[str], ip: Optional[str] = None) -> Dict[str, Any]:
    usuario = _validar_usuario(usuario)
    with get_db() as db:
        cur = db.cursor
        u = _buscar(cur, usuario)
        if not u:
            print("🔑 Recuperar clave: sin cuenta para el dato escrito")
            return {"ok": True, "mensaje": GENERICO}
        recientes = scalar(cur, """
            SELECT COUNT(*) FROM codigos_clave WHERE user_id = %s AND created_at > NOW() - INTERVAL '1 hour'
        """, (u["id"],)) or 0
        if recientes >= MAX_ENVIOS_HORA:
            raise RegistroError("limite", "Ya pediste varios códigos. Revisa tu WhatsApp y tu correo, o espera un rato.")
        canales = canales_de(u)
        if not canales:
            print(f"🔑 Recuperar clave: usuario {u['id']} sin celular verificado ni correo real")
            return {"ok": True, "mensaje": GENERICO}

        codigo = f"{secrets.randbelow(1_000_000):06d}"
        # Un código nuevo invalida los anteriores.
        cur.execute("UPDATE codigos_clave SET usado_at = NOW() WHERE user_id = %s AND usado_at IS NULL", (u["id"],))
        cur.execute("""
            INSERT INTO codigos_clave (user_id, codigo_hash, canales, ip, expira_at)
            VALUES (%s, %s, %s, %s, NOW() + %s)
        """, (u["id"], _hash(u["id"], codigo), ",".join(canales), (ip or "")[:64], VIGENCIA))
        db.conn.commit()

    minutos = int(VIGENCIA.total_seconds() // 60)
    if "whatsapp" in canales:
        # WhatsApp si la instancia está conectada; si no, SMS (el correo sale igual, abajo).
        from src.services import sms_sender
        from src.services.whatsapp_sender import instancia_conectada
        try:
            if not instancia_conectada():
                raise WhatsAppSendError("instancia desconectada")
            enviar_whatsapp(u["telefono"], f"Tu código para cambiar la clave de Fynder es *{codigo}*.\n\n"
                                           f"Vence en {minutos} minutos. Si no lo pediste, ignora este mensaje: "
                                           "tu clave sigue igual.")
        except WhatsAppSendError as e:
            print(f"⚠️ Recuperar clave: no salió el WhatsApp a usuario {u['id']}: {e}")
            if sms_sender.disponible():
                try:
                    sms_sender.enviar_sms(f"+57{re.sub(r'[^0-9]', '', u['telefono'])[-10:]}",
                                          f"Tu codigo para cambiar la clave de Fynder es {codigo}. Vence en {minutos} minutos.")
                except sms_sender.SMSError as e2:
                    print(f"⚠️ Recuperar clave: tampoco salió el SMS: {e2}")
    if "correo" in canales:
        correo_service.codigo_clave(u.get("nombre") or "", u["email"], codigo, minutos)
    print(f"🔑 Recuperar clave: código a usuario {u['id']} por {','.join(canales)}")
    return {"ok": True, "mensaje": GENERICO}


def restablecer(usuario: Optional[str], codigo: Optional[str], clave: Optional[str]) -> Dict[str, Any]:
    usuario = _validar_usuario(usuario)
    codigo = re.sub(r"\D", "", codigo or "")
    if len(codigo) != 6:
        raise RegistroError("invalido", "El código tiene 6 dígitos.", "codigo")
    if len(clave or "") < MIN_CLAVE:
        raise RegistroError("invalido", f"La clave debe tener al menos {MIN_CLAVE} caracteres.", "clave")
    with get_db() as db:
        cur = db.cursor
        u = _buscar(cur, usuario)
        fila = fetch_one(cur, """
            SELECT * FROM codigos_clave
            WHERE user_id = %s AND usado_at IS NULL AND expira_at > NOW()
            ORDER BY created_at DESC LIMIT 1 FOR UPDATE
        """, (u["id"],)) if u else None
        if not fila:
            raise RegistroError("vencido", "El código venció o no es válido. Pide uno nuevo.", "codigo")
        if fila["intentos"] >= MAX_INTENTOS:
            raise RegistroError("limite", "Demasiados intentos. Pide un código nuevo.", "codigo")
        if not hmac.compare_digest(fila["codigo_hash"], _hash(u["id"], codigo)):
            cur.execute("UPDATE codigos_clave SET intentos = intentos + 1 WHERE id = %s", (fila["id"],))
            db.conn.commit()
            quedan = MAX_INTENTOS - fila["intentos"] - 1
            raise RegistroError("incorrecto", "El código no coincide." + (f" Te quedan {quedan} intentos." if quedan else ""), "codigo")

        cur.execute("UPDATE codigos_clave SET usado_at = NOW() WHERE id = %s", (fila["id"],))
        cur.execute("UPDATE chat_users SET password_hash = crypt(%s, gen_salt('bf')) WHERE id = %s", (clave, u["id"]))
        # Cierra las sesiones web abiertas (si alguien más tenía la clave, queda afuera).
        cur.execute("""
            UPDATE chat_user_sessions SET activa = FALSE
            WHERE user_id = %s AND COALESCE(tipo, 'chat') = 'chat' AND activa
        """, (u["id"],))
        cur.execute("INSERT INTO chat_usage_log (user_id, accion, detalles) VALUES (%s, 'clave_restablecida', %s)",
                    (u["id"], json.dumps({"canales": fila.get("canales") or ""})))
        db.conn.commit()
    print(f"🔑 Clave restablecida: usuario {u['id']}")
    correo_service.clave_cambiada(u.get("nombre") or "", u["email"])
    return {"ok": True, "email": u["email"]}
