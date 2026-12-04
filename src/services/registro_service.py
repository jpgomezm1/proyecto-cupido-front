"""
Registro autogestionado de agentes en la web y verificación del celular.

- `registrar`: crea la cuenta (origen='web') con clave, celular SIN verificar y
  términos aceptados. El celular declarado no da nada hasta verificarlo.
- `enviar_codigo` / `verificar_codigo`: código de 6 dígitos por WhatsApp
  (UltraMSG). Al verificar, el celular queda `telefono_verificado` y se otorgan
  los créditos de prueba (uno por teléfono, ver `asegurar_prueba`).

Reglas:
  - Un celular verificado pertenece a UNA cuenta activa: "propio" y "mis
    propiedades" se deciden por él, así que nunca se verifica un número que ya
    está verificado en otra cuenta.
  - El código se guarda como hash, vence en 10 min y admite 5 intentos.
  - Límites de envío: 3 por cuenta por hora y 5 por número por día.
"""

import hashlib
import hmac
import re
import secrets
from datetime import timedelta
from typing import Any, Dict, Optional

from src.services import correo_service, suscripcion_service
from src.services.db import get_db, fetch_one, scalar
from src.services.textutils import normalize_phone
from src.services import sms_sender
from src.services.whatsapp_sender import WhatsAppSendError, enviar_whatsapp_seguro, instancia_conectada

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_CLAVE = 8
VIGENCIA_CODIGO = timedelta(minutes=10)
MAX_INTENTOS = 5
MAX_ENVIOS_HORA_USUARIO = 3
MAX_ENVIOS_DIA_TELEFONO = 5
DIAS_SESION = 30


class RegistroError(Exception):
    def __init__(self, codigo: str, mensaje: str, campo: Optional[str] = None):
        super().__init__(mensaje)
        self.codigo = codigo
        self.mensaje = mensaje
        self.campo = campo


def _celular(telefono: Optional[str]) -> str:
    """+57XXXXXXXXXX de un celular colombiano o RegistroError."""
    tel10 = normalize_phone(telefono or "")
    if not tel10 or len(tel10) != 10 or not tel10.startswith("3"):
        raise RegistroError("invalido", "Escribe un celular colombiano de 10 dígitos (empieza por 3).", "telefono")
    return "+57" + tel10


def _hash(user_id: int, codigo: str) -> str:
    return hashlib.sha256(f"{user_id}:{codigo}".encode()).hexdigest()


def _telefono_en_otra_cuenta(cur, telefono: str, user_id: Optional[int]) -> bool:
    tel10 = telefono[-10:]
    return bool(scalar(cur, """
        SELECT 1 FROM chat_users
        WHERE activo AND telefono_verificado AND id <> %s
          AND RIGHT(REGEXP_REPLACE(COALESCE(telefono, ''), '[^0-9]', '', 'g'), 10) = %s
        LIMIT 1
    """, (user_id or 0, tel10)))


# ---------------------------------------------------------------------------
# Registro
# ---------------------------------------------------------------------------

def registrar(nombre: str, email: str, clave: str, telefono: str, acepta_terminos: bool,
              desde: Optional[str] = None, codigo_acceso: Optional[str] = None,
              ref: Optional[str] = None, invitacion: Optional[str] = None) -> Dict[str, Any]:
    nombre = " ".join((nombre or "").split())
    # Link de un toque de la beta (migración 089): el celular sale del token firmado, y como la
    # persona nos escribió desde él por WhatsApp, queda verificado sin el código de 6 dígitos.
    tel_invitacion = None
    if (invitacion or "").strip():
        from src.services import beta_whatsapp_service as beta
        tel_invitacion = beta.leer_token(invitacion.strip())
        if not tel_invitacion:
            raise RegistroError("vencido", "Tu link de invitación venció. Escríbenos por WhatsApp y te mandamos otro.")
        telefono = tel_invitacion
    email = (email or "").strip().lower()
    if len(nombre) < 3:
        raise RegistroError("invalido", "Escribe tu nombre completo.", "nombre")
    if not _EMAIL_RE.match(email) or len(email) > 120:
        raise RegistroError("invalido", "Escribe un correo válido.", "email")
    if len(clave or "") < MIN_CLAVE:
        raise RegistroError("invalido", f"La clave debe tener al menos {MIN_CLAVE} caracteres.", "clave")
    tel = _celular(telefono)
    if not acepta_terminos:
        raise RegistroError("invalido", "Para crear tu cuenta debes aceptar los términos y el tratamiento de datos.", "terminos")
    # Código de la beta: se valida antes de crear la cuenta (uno mal escrito no deja una cuenta a medias).
    from src.services import codigos_acceso_service as codigos
    if (codigo_acceso or "").strip():
        try:
            codigos.validar(codigo_acceso)
        except codigos.CodigoError as e:
            raise RegistroError("invalido", e.mensaje, "codigo")

    with get_db() as db:
        cur = db.cursor
        if scalar(cur, "SELECT 1 FROM chat_users WHERE lower(email) = %s", (email,)):
            raise RegistroError("duplicado", "Ya hay una cuenta con este correo. Entra con tu clave o recupérala.", "email")
        if _telefono_en_otra_cuenta(cur, tel, None):
            raise RegistroError("duplicado", "Este celular ya está en una cuenta de Fynder. Entra con ella o escríbenos.", "telefono")
        cur.execute("""
            INSERT INTO chat_users (email, nombre, password_hash, telefono, activo, origen,
                                    telefono_verificado, terminos_aceptados_at, terminos_version)
            VALUES (%s, %s, crypt(%s, gen_salt('bf')), %s, TRUE, 'web', FALSE, NOW(), %s)
            RETURNING id
        """, (email, nombre, clave, tel, suscripcion_service.TERMINOS_VERSION))
        user_id = cur.fetchone()["id"]
        if tel_invitacion:
            cur.execute("""
                UPDATE chat_users SET telefono_verificado = TRUE, telefono_verificado_at = NOW() WHERE id = %s
            """, (user_id,))
            usuario = fetch_one(cur, """
                SELECT id, telefono, telefono_verificado, origen, acceso_entregado FROM chat_users WHERE id = %s
            """, (user_id,))
            suscripcion_service.asegurar_prueba(cur, usuario)
        # Referidos (migración 077): quién lo invitó. El premio se da al verificar el celular.
        from src.services.referidos_service import quien_invita
        invita = quien_invita(cur, ref)
        if invita and invita != user_id:
            cur.execute("UPDATE chat_users SET referido_por = %s WHERE id = %s", (invita, user_id))
        db.conn.commit()
    print(f"🆕 Registro web: usuario {user_id}")
    from src.services import eventos_uso_service as eventos
    eventos.registrar_uno(user_id, "cuenta_creada",
                          {"desde": desde if desde in eventos.ORIGENES_REGISTRO else "directo"})
    correo_service.bienvenida(nombre, email)
    correo_service.aviso_nuevo_registro(
        user_id, nombre, email, ("+57" + tel_invitacion) if tel_invitacion else telefono,
        via="Invitación por WhatsApp" if tel_invitacion else "Web", desde=desde, verificado=bool(tel_invitacion))
    res: Dict[str, Any] = {"ok": True, "user_id": user_id, "email": email}
    if tel_invitacion:
        eventos.registrar_uno(user_id, "celular_verificado")
        try:
            from src.services import beta_whatsapp_service as beta
            beta.registrado(user_id, tel_invitacion)
        except Exception as e:  # noqa: BLE001 — la cuenta ya quedó; el embudo no la bloquea
            print(f"⚠️ Beta WhatsApp al registrar {user_id}: {e}")
        res["telefono_verificado"] = True
    if (codigo_acceso or "").strip():
        try:
            res["codigo"] = codigos.canjear(user_id, codigo_acceso)
        except codigos.CodigoError as e:    # p. ej. se agotó entre validar y canjear: la cuenta queda igual
            res["codigo_error"] = e.mensaje
    return res


# ---------------------------------------------------------------------------
# Verificación del celular
# ---------------------------------------------------------------------------

def enviar_codigo(user_id: int, telefono: Optional[str] = None, canal: Optional[str] = None) -> Dict[str, Any]:
    """Manda el código por WhatsApp o, si la instancia está desconectada o lo piden (`canal='sms'`), por SMS.
    Nunca por correo: un código por correo no prueba que el celular sea de quien lo pide, y verificarlo da
    el control de los inmuebles publicados con ese número."""
    with get_db() as db:
        cur = db.cursor
        usuario = fetch_one(cur, "SELECT id, telefono, telefono_verificado, activo FROM chat_users WHERE id = %s",
                            (user_id,))
        if not usuario or not usuario["activo"]:
            raise RegistroError("no_encontrado", "Usuario no encontrado.")
        if usuario["telefono_verificado"]:
            raise RegistroError("ya_verificado", "Tu celular ya está verificado.")
        tel = _celular(telefono or usuario.get("telefono"))
        if _telefono_en_otra_cuenta(cur, tel, user_id):
            raise RegistroError("duplicado", "Este celular ya está verificado en otra cuenta de Fynder. Escríbenos si es tuyo.", "telefono")

        envios_hora = scalar(cur, """
            SELECT COUNT(*) FROM codigos_telefono WHERE user_id = %s AND created_at > NOW() - INTERVAL '1 hour'
        """, (user_id,)) or 0
        envios_tel = scalar(cur, """
            SELECT COUNT(*) FROM codigos_telefono WHERE telefono = %s AND created_at > NOW() - INTERVAL '1 day'
        """, (tel,)) or 0
        if envios_hora >= MAX_ENVIOS_HORA_USUARIO or envios_tel >= MAX_ENVIOS_DIA_TELEFONO:
            raise RegistroError("limite", "Ya pediste varios códigos. Espera un rato e inténtalo de nuevo.")

        codigo = f"{secrets.randbelow(1_000_000):06d}"
        # Un código nuevo invalida los anteriores.
        cur.execute("UPDATE codigos_telefono SET usado_at = NOW() WHERE user_id = %s AND usado_at IS NULL", (user_id,))
        cur.execute("""
            INSERT INTO codigos_telefono (user_id, telefono, codigo_hash, expira_at)
            VALUES (%s, %s, %s, NOW() + %s)
        """, (user_id, tel, _hash(user_id, codigo), VIGENCIA_CODIGO))
        if tel != usuario.get("telefono"):
            cur.execute("UPDATE chat_users SET telefono = %s WHERE id = %s", (tel, user_id))
        db.conn.commit()

    # WhatsApp si está conectado; si no (o si lo piden), SMS. Si nada sale, la app ofrece el respaldo:
    # el agente le escribe a Fynder DESDE ese celular y el equipo lo verifica (Admin › Atención › Celulares).
    whatsapp_ok = instancia_conectada()
    sms_ok = sms_sender.disponible()
    usado = None
    if canal != "sms" and whatsapp_ok:
        try:
            enviar_whatsapp_seguro(tel, f"Tu código de Fynder es *{codigo}*.\n\nVence en 10 minutos. "
                                        "Si no lo pediste, ignora este mensaje.")
            usado = "whatsapp"
        except WhatsAppSendError as e:
            print(f"⚠️ Código por WhatsApp a usuario {user_id} no salió: {e}")
    if usado is None and sms_ok:
        try:
            sms_sender.enviar_sms(f"+57{tel[-10:]}", f"Tu codigo de Fynder es {codigo}. Vence en 10 minutos.")
            usado = "sms"
        except sms_sender.SMSError as e:
            print(f"⚠️ Código por SMS a usuario {user_id} no salió: {e}")
    enviado = usado is not None
    return {"ok": True, "telefono": tel, "enviado": enviado, "canal": usado,
            "whatsapp_conectado": whatsapp_ok, "sms_disponible": sms_ok,
            "vence_minutos": int(VIGENCIA_CODIGO.total_seconds() // 60)}


def verificar_codigo(user_id: int, codigo: str) -> Dict[str, Any]:
    codigo = re.sub(r"\D", "", codigo or "")
    if len(codigo) != 6:
        raise RegistroError("invalido", "El código tiene 6 dígitos.", "codigo")
    with get_db() as db:
        cur = db.cursor
        fila = fetch_one(cur, """
            SELECT * FROM codigos_telefono
            WHERE user_id = %s AND usado_at IS NULL AND expira_at > NOW()
            ORDER BY created_at DESC LIMIT 1 FOR UPDATE
        """, (user_id,))
        if not fila:
            raise RegistroError("vencido", "El código venció. Pide uno nuevo.")
        if fila["intentos"] >= MAX_INTENTOS:
            raise RegistroError("limite", "Demasiados intentos. Pide un código nuevo.")
        if not hmac.compare_digest(fila["codigo_hash"], _hash(user_id, codigo)):
            cur.execute("UPDATE codigos_telefono SET intentos = intentos + 1 WHERE id = %s", (fila["id"],))
            db.conn.commit()
            quedan = MAX_INTENTOS - fila["intentos"] - 1
            raise RegistroError("incorrecto", "El código no coincide." + (f" Te quedan {quedan} intentos." if quedan else ""), "codigo")
        if _telefono_en_otra_cuenta(cur, fila["telefono"], user_id):
            raise RegistroError("duplicado", "Este celular ya está verificado en otra cuenta de Fynder. Escríbenos si es tuyo.")

        cur.execute("UPDATE codigos_telefono SET usado_at = NOW() WHERE id = %s", (fila["id"],))
        cur.execute("""
            UPDATE chat_users SET telefono = %s, telefono_verificado = TRUE, telefono_verificado_at = NOW()
            WHERE id = %s
        """, (fila["telefono"], user_id))
        usuario = fetch_one(cur, """
            SELECT id, telefono, telefono_verificado, origen, acceso_entregado FROM chat_users WHERE id = %s
        """, (user_id,))
        suscripcion_service.asegurar_prueba(cur, usuario)
        db.conn.commit()
    estado = suscripcion_service.estado(user_id)
    print(f"✅ Celular verificado: usuario {user_id}")
    try:  # referidos: el premio de quien lo invitó y el suyo (nunca bloquea la verificación)
        from src.services.referidos_service import premiar
        premiar(user_id)
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ Referidos al verificar {user_id}: {e}")
    from src.services import eventos_uso_service as eventos
    eventos.registrar_uno(user_id, "celular_verificado")
    return {"ok": True, "telefono": fila["telefono"], "disponibles": estado.get("disponibles", 0)}
