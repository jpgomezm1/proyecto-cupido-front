"""
Invitaciones a la beta por WhatsApp (Kapso), migración 089.

El worker llama `tanda()` a las :00 y :30. Reglas:
  - Horario de Bogotá: lunes a viernes de 8 a. m. a 6 p. m.; sábado y domingo nada (dic-2026).
  - Tope diario (beta_campana.tope_diario, 50 por defecto), repartido entre los turnos que quedan
    del día para que no salgan todos de golpe.
  - Solo con la campaña activa (interruptor en Admin › WhatsApp) y la plantilla configurada.
  - A cada agente le sale UNA invitación en la vida (invitacion_at); los que ya tienen cuenta,
    los cerrados y los excluidos no salen.

La plantilla (FYNDER_BETA_PLANTILLA, aprobada por Meta) la firma Hernán Ríos y lleva el video de
presentación de Fynder en el encabezado (FYNDER_BETA_VIDEO_URL) y dos variables: {{1}} el primer nombre
y {{2}} el gancho con los datos del propio agente (sin contactos de nadie). Sus dos botones son
«Sí, quiero entrar» y «No, gracias». La v1 (fynder_beta_invitacion, sin video) sigue reconocida.

Cuando responde (`al_recibir`), todo por WhatsApp:
  - «Sí, quiero entrar» / «sí» → le llega solo el link de registro de un toque: su celular queda
    verificado, porque nos escribió desde él. Plan: Cierre gratis hasta el 15-ene-2027 (periodos con
    precio 0, referencia 'invitacion-gratis'); después paga el precio normal si quiere seguir (NO Fundador).
  - Cuando crea la cuenta (`registrado`) → bienvenida con el grupo de agentes, el manual y Findy.
  - «No, gracias» / «no» / «stop» → 'excluido', confirmación y no se le vuelve a escribir.
  - Otra cosa (preguntas) → la contesta el asistente con IA (beta_asistente_service), que también
    puede dejarla en el inbox para una persona.
"""

import base64
import hashlib
import hmac
import math
import os
import time
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from src.services import kapso_service as kapso
from src.services import ventas_service as ventas
from src.services import whatsapp_inbox_service as inbox
from src.services.db import fetch_all, fetch_one, get_db, scalar

TZ = timezone(timedelta(hours=-5), "America/Bogota")   # Colombia no tiene horario de verano
# (hora de inicio, hora de fin) por día de la semana; lunes = 0. Domingo no está: no se manda.
HORARIO = {0: (8, 18), 1: (8, 18), 2: (8, 18), 3: (8, 18), 4: (8, 18)}   # sábado y domingo no
# Subida gradual (dic-2026): el límite de Meta de la línea es TIER_2K (2.000 personas en 24 h, compartido con
# las otras líneas del portafolio de irrelevant), pero son mensajes en frío: si mucha gente bloquea o reporta,
# Meta baja la calidad y frena el número. Por eso: 100, 200 y 300 los tres primeros días con envíos, y después
# el tope que se ponga en el admin. Nunca más de LIMITE_USO del límite de Meta (deja aire a las otras líneas).
RAMPA = (100, 200, 300)
DIA_MINIMO = 20                    # menos envíos que esto en un día (pruebas) no cuenta para la subida
LIMITE_USO = 0.4
LIMITES_META = {"TIER_250": 250, "TIER_1K": 1000, "TIER_2K": 2000, "TIER_10K": 10000, "TIER_100K": 100000}
CALIDAD_MALA = {"YELLOW", "RED"}   # con esto la campaña se apaga sola y avisa por correo
FALLOS_SEGUIDOS_MAX = 3          # tres envíos rechazados seguidos: para la tanda (algo anda mal)
# Meta frena plantillas de marketing a quien ya recibió muchas (131049) o por calidad (131050 no: ese es
# «el usuario dejó de aceptar marketing»). El agente vuelve a la fila a los REINTENTO_DIAS días.
CODIGOS_REINTENTO = {131049}
REINTENTO_DIAS = 3
REINTENTOS_MAX = 2
FIRMA = os.getenv("FYNDER_BETA_FIRMA", "Hernán Ríos")
FRONT = os.getenv("FYNDER_FRONTEND_URL", "https://getfynder.com").rstrip("/")

BOTON_SI = "Sí, quiero entrar"
BOTON_NO = "No, gracias"
BOTONES_SI_ANTERIORES = ("Quiero mi acceso",)      # la plantilla v1
PLANTILLA_V1 = "fynder_beta_invitacion"            # sin video en el encabezado
PLAN_GRATIS = "pro"                                # Cierre: 30 llaves al mes
# Hasta el 15-ene-2027 al final del día en Bogotá, la misma fecha del plan Fundador.
GRATIS_HASTA = datetime(2027, 1, 16, 5, 0, tzinfo=timezone.utc)
GRUPO_VIP = os.getenv("FYNDER_GRUPO_VIP", "https://chat.whatsapp.com/FvTZaH4GEs5D2bwMQU4lrp")


def _plantilla() -> Optional[str]:
    return os.getenv("FYNDER_BETA_PLANTILLA") or None


def _idioma() -> str:
    return os.getenv("FYNDER_BETA_PLANTILLA_IDIOMA", "es")


def video_url() -> Optional[str]:
    """El video del encabezado (mp4 público, máx. 16 MB). La plantilla v1 no lleva video."""
    if _plantilla() == PLANTILLA_V1:
        return None
    return os.getenv("FYNDER_BETA_VIDEO_URL") or f"{FRONT}/videos/fynder-presentacion.mp4"


# ── la campaña ───────────────────────────────────────────────────────────────

def campana(limite_meta: Optional[str] = None) -> Dict[str, Any]:
    with get_db() as db:
        c = fetch_one(db.cursor, "SELECT activa, tope_diario, actualizado_por, actualizado_at FROM beta_campana WHERE id = 1")
    c = dict(c or {"activa": False, "tope_diario": 50})
    c["actualizado_at"] = inbox._iso(c.get("actualizado_at"))
    c["plantilla"] = _plantilla()
    c["kapso"] = kapso.configurado()
    c["horario"] = "L-V 8 a. m.–6 p. m. · sábado y domingo no"
    c["en_horario"] = turnos_restantes(datetime.now(TZ)) > 0
    with get_db() as db:
        c.update(tope_hoy(db.cursor, int(c.get("tope_diario") or 0), limite_meta))
    return c


NUMERO_LINEA = os.getenv("FYNDER_WA_NUMERO", "+57 323 908 9461")
_LINEA_CACHE: Dict[str, Any] = {"at": 0.0, "datos": None}
LINEA_CACHE_SEG = 300


def linea() -> Dict[str, Any]:
    """Estado de la línea para la barra del admin: número, calidad de Meta y límite. Se guarda 5 min en
    memoria para no pegarle a Kapso con cada refresco; si Kapso falla, lo dice sin tumbar la página."""
    ahora = time.time()
    if _LINEA_CACHE["datos"] and ahora - _LINEA_CACHE["at"] < LINEA_CACHE_SEG:
        return _LINEA_CACHE["datos"]
    datos: Dict[str, Any] = {"numero": NUMERO_LINEA, "calidad": None, "limite": None, "estado": None, "error": None}
    if not kapso.configurado():
        datos["error"] = "Kapso no está configurado"
    else:
        try:
            datos.update(kapso.estado_linea())
        except kapso.KapsoError as e:
            datos["error"] = e.mensaje[:200]
    datos["limite_campana"] = int(LIMITES_META.get(datos.get("limite") or "", 0) * LIMITE_USO) or None
    datos["revisado_at"] = datetime.now(timezone.utc).isoformat()
    _LINEA_CACHE.update(at=ahora, datos=datos)
    return datos


def configurar(activa: Optional[bool] = None, tope_diario: Optional[int] = None, admin: Optional[str] = None) -> Dict[str, Any]:
    sets, params = [], []
    if activa is not None:
        if activa and not (kapso.configurado() and _plantilla()):
            raise ValueError("Falta configurar Kapso (KAPSO_API_KEY, KAPSO_PHONE_NUMBER_ID) o la plantilla "
                             "(FYNDER_BETA_PLANTILLA) en Heroku.")
        sets.append("activa = %s"); params.append(bool(activa))
    if tope_diario is not None:
        t = int(tope_diario)
        if not 0 <= t <= 500:
            raise ValueError("El tope diario va de 0 a 500.")
        sets.append("tope_diario = %s"); params.append(t)
    if sets:
        with get_db() as db:
            db.cursor.execute(f"UPDATE beta_campana SET {', '.join(sets)}, actualizado_por = %s, actualizado_at = NOW() "
                              f"WHERE id = 1", (*params, admin))
            db.conn.commit()
    return campana()


def turnos_restantes(ahora: datetime) -> int:
    """Turnos del worker (:00 y :30) que quedan hoy dentro del horario, contando el actual."""
    rango = HORARIO.get(ahora.weekday())
    if not rango:
        return 0
    ini, fin = rango
    inicio = ahora.replace(hour=ini, minute=0, second=0, microsecond=0)
    final = ahora.replace(hour=fin, minute=0, second=0, microsecond=0)
    if ahora >= final:
        return 0
    desde = max(ahora, inicio)
    # turnos de :00 y :30 en [desde, final): el actual cuenta si estamos dentro del horario
    minutos = (final - desde).total_seconds() / 60
    return max(1, math.ceil(minutos / 30)) if ahora >= inicio else 0


def dias_con_envio(cur) -> int:
    """Días anteriores a hoy en que salieron invitaciones de la campaña (para la subida gradual)."""
    # Un día cuenta si salieron al menos DIA_MINIMO: las pruebas (--probar) también son origen 'campana'.
    return scalar(cur, f"""
        SELECT COUNT(*) FROM (
            SELECT (ocurrido_at AT TIME ZONE 'America/Bogota')::date FROM wa_mensajes
            WHERE origen = 'campana' AND ocurrido_at < {inbox._HOY_BOGOTA}
            GROUP BY 1 HAVING COUNT(*) >= {DIA_MINIMO}
        ) d
    """) or 0


def tope_hoy(cur, tope_diario: int, limite_meta: Optional[str] = None) -> Dict[str, Any]:
    d = dias_con_envio(cur)
    tope, motivo = tope_diario, "el tope que pusiste"
    if d < len(RAMPA) and RAMPA[d] < tope:
        tope, motivo = RAMPA[d], f"subida gradual, día {d + 1} de {len(RAMPA)}"
    techo = int(LIMITES_META.get(limite_meta or "", 0) * LIMITE_USO)
    if techo and techo < tope:
        tope, motivo = techo, f"límite de Meta de la línea ({limite_meta})"
    return {"tope_hoy": tope, "motivo": motivo, "dias_con_envio": d}


def _apagar_por_calidad(calidad: str, log=print) -> None:
    configurar(activa=False, admin=f"automático: calidad {calidad} en Meta")
    log(f"[BETA] calidad {calidad}: campaña apagada")
    try:
        from src.services import correo_service as correo
        txt = (f"Meta bajó la calidad de la línea de WhatsApp de las invitaciones a {calidad}. "
               "La campaña se apagó sola para no perder el número. Revisa el inbox (bloqueos, reportes, "
               "respuestas molestas) y vuelve a prenderla en Admin › WhatsApp con un tope más bajo.")
        for para in correo.avisos_registro():
            correo.enviar(para, f"⚠️ Campaña de WhatsApp apagada: calidad {calidad}", f"<p>{txt}</p>", txt,
                          "beta-calidad", esperar=True)
    except Exception as e:  # noqa: BLE001
        log(f"[BETA] no se pudo avisar por correo: {e}")


def enviados_hoy(cur) -> int:
    return scalar(cur, f"SELECT COUNT(*) FROM wa_mensajes WHERE origen = 'campana' AND ocurrido_at >= {inbox._HOY_BOGOTA}") or 0


# ── el mensaje ───────────────────────────────────────────────────────────────

def _limpio(s: str) -> str:
    """Meta rechaza variables con saltos de línea, tabs o más de 4 espacios seguidos."""
    return re.sub(r"\s+", " ", s or "").strip()


def _articulo(que: str) -> str:
    femeninos = ("casa", "finca", "oficina", "bodega", "habitación", "habitacion", "parcela", "cabaña", "villa")
    return "una" if (que or "").lower().startswith(femeninos) else "un"


def frase_gancho(a: Dict[str, Any]) -> str:
    """El match concreto del agente (sin contactos de nadie), o el mensaje general."""
    g = a.get("gancho") or {"tipo": "general"}
    def mas(n: int, que: str) -> str:
        if not n or n < 2:
            return ""
        return " Y hay otro más." if n == 2 else f" Y hay {n - 1} {que} más."
    if g.get("tipo") == "inmueble" and g.get("n"):
        que = f"tu {g.get('tipo_inmueble') or 'inmueble'}" + (f" en {g['zona']}" if g.get("zona") else "")
        precio = ventas._millones(g.get("precio"))
        frase = f"Encontré un comprador para {que}{f' de {precio}' if precio else ''}"
        frase += f": busca {g['comprador']}." if g.get("comprador") else "."
        return frase + mas(g["n"], "compradores") + \
            " Crea tu cuenta y ves su contacto para cerrar el negocio."
    if g.get("tipo") == "pedido" and g.get("n"):
        frase = f"Para tu cliente que busca {g['busca']} encontré "
        frase += f"{_articulo(g['inmueble'])} {g['inmueble']}." if g.get("inmueble") else "un inmueble que le sirve."
        return frase + mas(g["n"], "opciones") + \
            " Crea tu cuenta y ves el contacto para cerrar el negocio."
    return "Le escribes a Findy qué busca tu cliente y te lo encuentra entre los inmuebles de los colegas."


def parametros(a: Dict[str, Any]) -> List[str]:
    return [_limpio(ventas._primer_nombre(a.get("nombre")) or "colega"), _limpio(frase_gancho(a))]


def vista_previa(a: Dict[str, Any]) -> str:
    """El texto como le llega al agente (para el inbox y el admin). Debe calcar la plantilla de Meta."""
    nombre, gancho = parametros(a)
    return texto_plantilla().replace("{{1}}", nombre).replace("{{2}}", gancho)


def texto_plantilla() -> str:
    return (f"Hola {{{{1}}}}, soy {FIRMA}, de Fynder.\n\n{{{{2}}}}\n\n"
            "Fynder es la red donde los agentes de Medellín cruzan sus inmuebles con lo que buscan sus clientes. "
            "En el video ves cómo funciona 👆\n\n"
            "¿Quieres usarlo gratis?")


def definicion_plantilla(nombre: str, handle_video: Optional[str] = None) -> Dict[str, Any]:
    """Lo que se le manda a Meta para crear la plantilla (scripts/beta_whatsapp.py --crear-plantilla).
    `handle_video` es el ejemplo del encabezado que sube Kapso (kapso_service.handle_ejemplo)."""
    encabezado = ([{"type": "HEADER", "format": "VIDEO", "example": {"header_handle": [handle_video]}}]
                  if handle_video else [])
    return {
        "name": nombre, "language": _idioma(), "category": "MARKETING",
        "components": encabezado + [
            {"type": "BODY", "text": texto_plantilla(),
             "example": {"body_text": [["Carlos", "Encontré un comprador para tu apartamento en Laureles de $620 "
                                                  "millones: busca apartamento de 3 habitaciones en Laureles hasta "
                                                  "$650 millones. Crea tu cuenta y ves su contacto para cerrar el "
                                                  "negocio."]]}},
            {"type": "BUTTONS", "buttons": [{"type": "QUICK_REPLY", "text": BOTON_SI},
                                            {"type": "QUICK_REPLY", "text": BOTON_NO}]},
        ],
    }


# ── el link de registro de un toque ──────────────────────────────────────────

def _firma(datos: str) -> str:
    secreto = os.getenv("JWT_SECRET")
    if not secreto:
        raise RuntimeError("Falta JWT_SECRET")
    mac = hmac.new(f"fynder-beta-invitacion:{secreto}".encode(), datos.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac[:18]).decode().rstrip("=")


def token_para(tel: str) -> str:
    """`<celular en base36>.<firma>`: corto, para que el link se vea limpio en WhatsApp. No vence: solo lo
    recibe el dueño del celular, y crear la cuenta lo gasta (el celular ya no se puede registrar dos veces)."""
    datos = _base36(int(tel))    # el celular no queda en claro en la analítica
    return f"{datos}.{_firma(datos)[:12]}"


def _base36(n: int) -> str:
    dig = "0123456789abcdefghijklmnopqrstuvwxyz"
    s = ""
    while n:
        n, r = divmod(n, 36)
        s = dig[r] + s
    return s or "0"


def leer_token(token: str) -> Optional[str]:
    """El celular (10 dígitos) del token, o None si es falso o venció."""
    partes = (token or "").strip().split(".")
    if len(partes) == 2:            # el corto (dic-2026)
        tel, firma = partes
        if not hmac.compare_digest(_firma(tel)[:12], firma):
            return None
    elif len(partes) == 3:          # los primeros links, con vencimiento
        tel, vence, firma = partes
        if not hmac.compare_digest(_firma(f"{tel}.{vence}"), firma):
            return None
        try:
            if int(vence, 36) < time.time():
                return None
        except ValueError:
            return None
    else:
        return None
    try:
        return inbox._tel10(str(int(tel, 36)))
    except ValueError:
        return None


def link_registro(tel: str) -> str:
    """Corto: /r/<token> lo abre el front como /registro?inv=…&desde=whatsapp (con las UTM)."""
    return f"{FRONT}/r/{quote(token_para(tel))}"


def invitacion(token: str) -> Optional[Dict[str, Any]]:
    """Lo que necesita la pantalla de registro: nombre sugerido y el celular enmascarado."""
    tel = leer_token(token)
    if not tel:
        return None
    with get_db() as db:
        cur = db.cursor
        a = fetch_one(cur, "SELECT nombre FROM ventas_agentes WHERE telefono_10 = %s", (tel,))
        h = fetch_one(cur, "SELECT nombre_perfil FROM wa_hilos WHERE telefono_10 = %s", (tel,))
        cuenta = scalar(cur, """
            SELECT 1 FROM chat_users WHERE RIGHT(REGEXP_REPLACE(COALESCE(telefono, ''), '[^0-9]', '', 'g'), 10) = %s
               AND telefono_verificado
        """, (tel,))
    nombre = (h or {}).get("nombre_perfil") or (a or {}).get("nombre") or ""
    if nombre and not ventas._primer_nombre(nombre):
        nombre = ""   # «Inmobiliaria XYZ» no es un nombre de persona
    return {"nombre": nombre.strip()[:60], "celular": f"{tel[:3]} ••• {tel[-4:]}", "ya_tiene_cuenta": bool(cuenta)}


def registrado(user_id: int, tel: str) -> None:
    """Lo llama registro_service al crear la cuenta con el link."""
    with get_db() as db:
        cur = db.cursor
        cur.execute("""
            UPDATE ventas_agentes SET registrado_at = COALESCE(registrado_at, NOW()), user_id = %s,
                   ultimo_contacto_at = NOW(), actualizado_at = NOW()
            WHERE telefono_10 = %s
        """, (user_id, tel))
        nuevo = bool(cur.rowcount)
        if nuevo:
            ventas._evento(cur, tel, "registrado", "Creó su cuenta con el link de la invitación", "whatsapp")
            periodos = activar_gratis(cur, user_id)
            if periodos:
                ventas._evento(cur, tel, "plan_gratis", f"Cierre gratis hasta el 15-ene ({periodos} periodos)",
                               "whatsapp")
        db.conn.commit()
    if nuevo and kapso.configurado():
        try:
            _bienvenida(tel)
        except Exception as e:  # noqa: BLE001 — la cuenta ya quedó creada; la bienvenida es un plus
            print(f"[BETA] no salió la bienvenida a …{tel[-4:]}: {e}")


def activar_gratis(cur, user_id: int) -> int:
    """Plan Cierre sin costo hasta GRATIS_HASTA, en periodos de 30 días (el último recortado a la fecha,
    sin días de gracia: el 16-ene ya no tiene plan). Dentro de la transacción del caller. Devuelve
    cuántos periodos creó (0 si ya pasó la fecha o ya los tenía)."""
    from src.services import suscripcion_service as suscripciones
    if scalar(cur, "SELECT 1 FROM suscripciones WHERE user_id = %s AND referencia_pago = 'invitacion-gratis'",
              (user_id,)):
        return 0
    plan = fetch_one(cur, "SELECT * FROM planes WHERE codigo = %s", (PLAN_GRATIS,))
    if not plan:
        return 0
    inicio = suscripciones._ahora()
    tramos = []
    while inicio < GRATIS_HASTA:
        fin = min(inicio + timedelta(days=suscripciones.DIAS_PERIODO), GRATIS_HASTA)
        if (GRATIS_HASTA - fin) < timedelta(days=3):     # no dejar un periodo de 1-2 días: se alarga este
            fin = GRATIS_HASTA
        tramos.append((inicio, fin))
        inicio = fin
    creados = 0
    for i, (a, b) in enumerate(tramos):
        if (b - a) < timedelta(days=1):
            continue
        gracia = b if b >= GRATIS_HASTA else b + timedelta(days=suscripciones.DIAS_GRACIA)
        cur.execute("""
            INSERT INTO suscripciones (user_id, plan_codigo, desbloqueos_incluidos, fotos_ia_incluidas, precio_cop,
                                       inicio, fin, gracia_hasta, referencia_pago, notas, activada_por)
            VALUES (%s, %s, %s, %s, 0, %s, %s, %s, 'invitacion-gratis', 'Invitación por WhatsApp: Cierre gratis '
                    'hasta el 15 de enero', 'invitacion')
        """, (user_id, PLAN_GRATIS, plan["desbloqueos_mes"], plan.get("fotos_ia") or 0, a, b, gracia))
        creados += 1
    return creados


# ── la tanda ─────────────────────────────────────────────────────────────────

def elegibles(cur, limite: int) -> List[Dict[str, Any]]:
    return fetch_all(cur, """
        SELECT v.* FROM ventas_agentes v
        WHERE v.estado = 'pendiente' AND v.invitacion_at IS NULL AND v.user_id IS NULL
          AND (v.reintentar_despues IS NULL OR v.reintentar_despues <= NOW())
          AND (v.reintentos > 0 OR NOT EXISTS (SELECT 1 FROM wa_hilos h WHERE h.telefono_10 = v.telefono_10
                                                 AND h.ultimo_saliente_at IS NOT NULL))
        ORDER BY v.reintentos, v.prioridad DESC, v.ultima_actividad DESC NULLS LAST
        LIMIT %s
    """, (limite,))


def tanda(ahora: Optional[datetime] = None, forzar_cupo: Optional[int] = None, log=print) -> Dict[str, Any]:
    ahora = ahora or datetime.now(TZ)
    c = campana()
    if not c["activa"] and forzar_cupo is None:
        return {"saltada": "campaña apagada"}
    if not (c["kapso"] and c["plantilla"]):
        return {"saltada": "falta configurar Kapso o la plantilla"}
    turnos = turnos_restantes(ahora)
    if not turnos and forzar_cupo is None:
        return {"saltada": "fuera de horario"}
    aprobada = plantilla_aprobada()
    if aprobada is False:
        return {"saltada": "la plantilla no está aprobada por Meta"}
    try:
        linea = kapso.estado_linea()
    except kapso.KapsoError:
        linea = {}
    if linea.get("calidad") in CALIDAD_MALA:
        _apagar_por_calidad(linea["calidad"], log)
        return {"saltada": f"calidad {linea['calidad']} en Meta: campaña apagada"}

    with get_db() as db:
        cur = db.cursor
        hoy = enviados_hoy(cur)
        if forzar_cupo is not None:
            cupo = forzar_cupo
        else:
            tope = tope_hoy(cur, c["tope_diario"], linea.get("limite"))["tope_hoy"]
            cupo = max(0, math.ceil((tope - hoy) / turnos))
        if cupo <= 0:
            return {"saltada": "tope del día", "enviados_hoy": hoy}
        lote = elegibles(cur, cupo)
        sin_gancho = [a for a in lote if (a.get("gancho") or {}).get("v") != ventas.GANCHO_V]
        if sin_gancho:
            ctx = ventas._contexto(cur)
            for a in sin_gancho:
                a["gancho"] = ventas.calcular_gancho(cur, a["telefono_10"], ctx)
            db.conn.commit()

    enviados = fallidos = seguidos = 0
    for a in lote:
        ok = invitar(a)
        if ok:
            enviados += 1; seguidos = 0
        else:
            fallidos += 1; seguidos += 1
            if seguidos >= FALLOS_SEGUIDOS_MAX:
                log(f"[BETA] {seguidos} fallos seguidos: paro la tanda")
                break
    return {"enviados": enviados, "fallidos": fallidos, "cupo": cupo, "enviados_hoy": hoy + enviados}


def plantilla_aprobada() -> Optional[bool]:
    """True/False según Meta; None si no se pudo consultar (no frena la tanda por un tropiezo de red)."""
    try:
        for p in kapso.plantillas():
            if p.get("name") == _plantilla() and p.get("language") == _idioma():
                return p.get("status") == "APPROVED"
        return False
    except kapso.KapsoError:
        return None


def invitar(a: Dict[str, Any]) -> bool:
    """Una invitación. Marca invitacion_at pase lo que pase, para no escribirle dos veces a nadie."""
    tel, plantilla = a["telefono_10"], _plantilla()
    params = parametros(a)
    texto = vista_previa(a)
    with get_db() as db:
        cur = db.cursor
        # Bloqueo: si otra tanda ya lo tomó, no sale dos veces.
        cur.execute("""
            UPDATE ventas_agentes SET invitacion_at = NOW() WHERE telefono_10 = %s AND invitacion_at IS NULL
        """, (tel,))
        if not cur.rowcount:
            db.conn.commit()
            return False
        mid = inbox.registrar_saliente(cur, tel, texto, tipo="template", plantilla=plantilla, origen="campana",
                                       por="tanda")
        db.conn.commit()
    try:
        wamid = kapso.enviar_plantilla(tel, plantilla, _idioma(), params, referencia=f"fynder:{mid}",
                                       video_url=video_url())
    except kapso.KapsoError as e:
        with get_db() as db:
            cur = db.cursor
            inbox.marcar_fallido(cur, mid, {"code": e.codigo, "message": e.mensaje}, ambiguo=e.ambiguo)
            ventas._evento(cur, tel, "invitacion_fallida", e.mensaje[:300], "tanda")
            if not e.ambiguo:
                # Rechazo inmediato = problema nuestro (plantilla, llave, parámetros), no del agente:
                # vuelve a la fila para la próxima tanda. Lo del destinatario llega después por webhook.
                cur.execute("UPDATE ventas_agentes SET invitacion_at = NULL WHERE telefono_10 = %s", (tel,))
            db.conn.commit()
        return e.ambiguo   # ambiguo: pudo salir, no cuenta como fallo seguido
    with get_db() as db:
        cur = db.cursor
        inbox.marcar_enviado(cur, mid, wamid)
        cur.execute("""
            UPDATE ventas_agentes SET estado = CASE WHEN estado = 'pendiente' THEN 'enviado' ELSE estado END,
                   enviado_at = COALESCE(enviado_at, NOW()), ultimo_contacto_at = NOW(), actualizado_at = NOW()
            WHERE telefono_10 = %s
        """, (tel,))
        ventas._evento(cur, tel, "mensaje_enviado", texto[:1000], "tanda")
        db.conn.commit()
    return True


def al_fallar(wamid: str, error: Dict[str, Any]) -> None:
    """Meta rechazó la entrega (número sin WhatsApp, etc.): queda en el historial del agente."""
    with get_db() as db:
        cur = db.cursor
        h = fetch_one(cur, """
            SELECT h.telefono_10 FROM wa_mensajes m JOIN wa_hilos h ON h.id = m.hilo_id WHERE m.wamid = %s
        """, (wamid,))
        if h:
            ventas._evento(cur, h["telefono_10"], "invitacion_fallida",
                           f"{error.get('code') or ''} {error.get('title') or error.get('message') or ''}".strip()[:300],
                           "whatsapp")
            try:
                codigo = int(error.get("code") or 0)
            except (TypeError, ValueError):
                codigo = 0
            if codigo in CODIGOS_REINTENTO:
                # Solo si el que falló es la invitación (no una respuesta) y le quedan reintentos.
                cur.execute("""
                    UPDATE ventas_agentes SET invitacion_at = NULL, reintentos = reintentos + 1,
                           reintentar_despues = NOW() + make_interval(days => %s),
                           estado = CASE WHEN estado IN ('enviado', 'pendiente') THEN 'pendiente' ELSE estado END,
                           actualizado_at = NOW()
                    WHERE telefono_10 = %s AND reintentos < %s AND acepto_at IS NULL AND user_id IS NULL
                      AND EXISTS (SELECT 1 FROM wa_mensajes m WHERE m.wamid = %s AND m.origen = 'campana')
                """, (REINTENTO_DIAS, h["telefono_10"], REINTENTOS_MAX, wamid))
                if cur.rowcount:
                    ventas._evento(cur, h["telefono_10"], "reintento",
                                   f"Meta frenó la invitación ({codigo}); se reintenta en {REINTENTO_DIAS} días",
                                   "whatsapp")
        db.conn.commit()


# ── respuestas ───────────────────────────────────────────────────────────────

def _plano(t: str) -> str:
    t = unicodedata.normalize("NFKD", (t or "").lower())
    return re.sub(r"[^a-z0-9 ]", " ", "".join(c for c in t if not unicodedata.combining(c))).strip()


# Palabras sueltas que solo cuentan como «sí» si son todo el mensaje («ok gracias» suele ser un no amable).
_SI_EXACTO = {"si", "sii", "siii", "ok", "okay", "listo", "va", "bueno", "perfecto", "obvio", "dale", "claro",
              "de una", "hagale", "por favor", "si por favor", "si claro", "claro que si", "si senor"}
_SI = re.compile(r"^(quiero|si me interesa|me interesa|si quiero|si dale|si claro|claro que si|dale|de una|hagale)")
_NO = re.compile(r"^(no gracias|no me interesa|no me escribas|no mas|no|stop|basta|baja|cancelar|"
                 r"no estoy interesad[oa]|no quiero)\b")


def clasificar(tipo: str, texto: str) -> str:
    """'si', 'no' u 'otro'. Los botones mandan su texto exacto."""
    t = _plano(texto)
    if t == _plano(BOTON_SI) or t in {_plano(b) for b in BOTONES_SI_ANTERIORES}:
        return "si"
    if t == _plano(BOTON_NO):
        return "no"
    if len(t) > 60:          # un mensaje largo lo lee una persona
        return "otro"
    if _NO.match(t) and not t.startswith(("no se", "no tengo cuenta")):
        return "no"
    if t in _SI_EXACTO or _SI.match(t):
        return "si"
    return "otro"


def _responder_solo(tel: str, texto: str, por: str = "fynder") -> bool:
    with get_db() as db:
        mid = inbox.registrar_saliente(db.cursor, tel, texto, origen="auto", por=por)
        db.conn.commit()
    try:
        wamid = kapso.enviar_texto(tel, texto, referencia=f"fynder:{mid}")
    except kapso.KapsoError as e:
        with get_db() as db:
            inbox.marcar_fallido(db.cursor, mid, {"code": e.codigo, "message": e.mensaje}, ambiguo=e.ambiguo)
            db.conn.commit()
        return False
    with get_db() as db:
        inbox.marcar_enviado(db.cursor, mid, wamid)
        db.conn.commit()
    return True


def al_recibir(tel: str, tipo: str, texto: str) -> str:
    """Respuesta de alguien de la lista. Solo contesta solo a los que invitamos."""
    with get_db() as db:
        cur = db.cursor
        a = fetch_one(cur, "SELECT * FROM ventas_agentes WHERE telefono_10 = %s FOR UPDATE", (tel,))
        if not a or not a.get("invitacion_at"):
            db.conn.commit()
            return "entrante"
        if a["estado"] in ("enviado", "pendiente"):
            cur.execute("UPDATE ventas_agentes SET estado = 'respondio', ultimo_contacto_at = NOW(), "
                        "actualizado_at = NOW() WHERE telefono_10 = %s", (tel,))
            ventas._evento(cur, tel, "estado", f"{a['estado']} → respondio", "whatsapp")
        db.conn.commit()

    decision = clasificar(tipo, texto)
    if decision == "no":
        excluir(tel, f"Respondió: {texto[:80]}")
        _responder_solo(tel, "Listo, no te vuelvo a escribir. ¡Muchos éxitos con tus negocios! 🙌")
        return "no"
    if decision == "si":
        return dar_acceso(tel, a)
    from src.services import beta_asistente_service as asistente
    asistente.atender_en_segundo_plano(tel)    # la IA contesta o lo deja en el inbox para una persona
    return "otro"


def dar_acceso(tel: str, a: Dict[str, Any]) -> str:
    """El agente dijo que sí: le llega el link de registro de un toque (o el de entrar, si ya tiene cuenta)."""
    nombre = ventas._primer_nombre(a.get("nombre"))
    if a.get("registrado_at") or a.get("user_id"):
        _responder_solo(tel, f"¡Ya tienes tu cuenta! Entra aquí con tu correo y tu clave: {FRONT}/entrar")
        return "ya_tiene_cuenta"
    primera = a.get("acepto_at") is None
    with get_db() as db:
        cur = db.cursor
        cur.execute("UPDATE ventas_agentes SET acepto_at = COALESCE(acepto_at, NOW()), actualizado_at = NOW() "
                    "WHERE telefono_10 = %s", (tel,))
        if primera:
            ventas._evento(cur, tel, "acepto_beta", "Pidió entrar a Fynder", "whatsapp")
        db.conn.commit()
    _responder_solo(tel, f"¡Listo{f', {nombre}' if nombre else ''}! 🙌 Crea tu cuenta aquí y quedas con el plan "
                         f"gratis:\n{link_registro(tel)}")
    return "si"


def link_bienvenida(nombre: Optional[str]) -> str:
    return f"{FRONT}/bienvenida" + (f"?n={quote(nombre)}" if nombre else "")


def mensaje_bienvenida(nombre: Optional[str]) -> str:
    """Corto: la guía de cómo empezar (con el manual) y el grupo, dejando claro que no es para buscar."""
    return (f"¡Ya estás en Fynder{f', {nombre}' if nombre else ''}! 🎉 Aquí ves cómo empezar:\n"
            f"{link_bienvenida(nombre)}\n\n"
            f"Y el manual, con todo lo que puedes hacer:\n{FRONT}/manual\n\n"
            "Tus búsquedas se las pides a Findy, en la app. Si quieres, únete también al grupo de agentes, "
            f"donde compartimos novedades y tips (no es para pedir inmuebles):\n{GRUPO_VIP}")


def _bienvenida(tel: str) -> None:
    """Después de crear la cuenta. Solo si la ventana de 24 h de WhatsApp sigue abierta."""
    with get_db() as db:
        cur = db.cursor
        a = fetch_one(cur, "SELECT nombre FROM ventas_agentes WHERE telefono_10 = %s", (tel,))
        abierta = scalar(cur, "SELECT 1 FROM wa_hilos WHERE telefono_10 = %s "
                              "AND ultimo_entrante_at > NOW() - INTERVAL '23 hours 50 minutes'", (tel,))
    if not abierta:
        return
    if _responder_solo(tel, mensaje_bienvenida(ventas._primer_nombre((a or {}).get("nombre"))), por="bienvenida"):
        with get_db() as db:
            ventas._evento(db.cursor, tel, "bienvenida", "Grupo de agentes, Findy y manual por WhatsApp", "whatsapp")
            db.conn.commit()


def excluir(tel: str, motivo: str) -> None:
    with get_db() as db:
        cur = db.cursor
        cur.execute("""
            INSERT INTO ventas_agentes (telefono_10, estado, notas) VALUES (%s, 'excluido', %s)
            ON CONFLICT (telefono_10) DO UPDATE SET estado = 'excluido',
                notas = COALESCE(ventas_agentes.notas || E'\n', '') || EXCLUDED.notas,
                ultimo_contacto_at = NOW(), actualizado_at = NOW()
        """, (tel, motivo[:200]))
        ventas._evento(cur, tel, "estado", f"→ excluido ({motivo[:120]})", "whatsapp")
        db.conn.commit()


def proxima_tanda(limite: int = 10) -> List[Dict[str, Any]]:
    """Los siguientes de la fila con el mensaje que les va a llegar (vista previa en el admin)."""
    with get_db() as db:
        filas = elegibles(db.cursor, limite)
    return [{"telefono_10": a["telefono_10"], "nombre": a.get("nombre"), "inmobiliaria": a.get("inmobiliaria"),
             "inmuebles_activos": a.get("inmuebles_activos"), "mensaje": vista_previa(a)} for a in filas]


# ── prospectos y rendimiento (Admin › WhatsApp › Prospectos) ─────────────────

# En qué va cada prospecto, de lo más avanzado a lo menos. La primera que cumple gana.
# Respuesta automática de WhatsApp Business (saludo o mensaje de ausencia del negocio): texto que llega
# a los pocos segundos de nuestro mensaje, o que tiene la forma típica de esos saludos. Los botones de la
# plantilla («Sí, quiero entrar», «No, gracias») son tipo 'button' y nunca cuentan como automáticos.
_AUTO_PATRON = (r"gracias por (comunicarte|comunicarse|escribir|escribirnos|contactar|tu mensaje|su mensaje)"
                r"|en (este momento|breve) (no|te|le|nos)|te (responderemos|responderé|contactaremos)"
                r"|le (responderemos|contactaremos)|horario de atenci|mensaje autom|no estoy disponible"
                r"|fuera (del|de) (horario|la oficina)")
AUTO_SQL = f"""(m.direccion = 'in' AND m.tipo = 'text' AND (
    m.texto ~* '{_AUTO_PATRON}'
    OR (LENGTH(COALESCE(m.texto, '')) >= 30 AND m.ocurrido_at - (
        SELECT MAX(o.ocurrido_at) FROM wa_mensajes o
        WHERE o.hilo_id = m.hilo_id AND o.direccion = 'out' AND o.ocurrido_at <= m.ocurrido_at) <= INTERVAL '15 seconds')))"""

ETAPAS = [
    ("registrado", "Se registró", "v.registrado_at IS NOT NULL"),
    ("ya_en_fynder", "Ya estaba en Fynder", "v.estado IN ('fundador', 'pago')"),
    ("no_quiere", "No quiere", "v.estado IN ('excluido', 'no_interesa')"),
    ("acepto", "Aceptó", "v.acepto_at IS NOT NULL"),
    ("respondio", "Respondió", "r.respondio"),
    ("automatica", "Respuesta automática", "r.automatica"),
    ("reintento", "Reintento programado", "v.reintentar_despues > NOW() AND v.invitacion_at IS NULL"),
    ("reboto", "Rebotó", "u.estado = 'fallido'"),
    ("leido", "Leído", "u.estado = 'leido'"),
    ("entregado", "Entregado", "u.estado = 'entregado'"),
    ("enviado", "Enviado", "v.invitacion_at IS NOT NULL"),
    ("por_enviar", "Por enviar", "TRUE"),
]

_BASE_PROSPECTOS = """
    WITH ult AS (
        SELECT DISTINCT ON (h.telefono_10) h.telefono_10, h.id AS hilo_id, m.estado, m.error, m.ocurrido_at
        FROM wa_mensajes m JOIN wa_hilos h ON h.id = m.hilo_id
        WHERE m.origen = 'campana'
        ORDER BY h.telefono_10, m.id DESC
    ), e AS (
        SELECT h.telefono_10, m.texto, m.ocurrido_at, {auto} AS auto
        FROM wa_mensajes m JOIN wa_hilos h ON h.id = m.hilo_id
        WHERE m.direccion = 'in'
    ), r AS (
        SELECT telefono_10,
               COALESCE(BOOL_OR(NOT auto), FALSE) AS respondio,
               COALESCE(BOOL_OR(auto), FALSE) AND NOT COALESCE(BOOL_OR(NOT auto), FALSE) AS automatica,
               MAX(ocurrido_at) FILTER (WHERE NOT auto) AS respondio_at,
               (ARRAY_AGG(texto ORDER BY ocurrido_at DESC) FILTER (WHERE NOT auto))[1] AS respuesta,
               (ARRAY_AGG(texto ORDER BY ocurrido_at DESC) FILTER (WHERE auto))[1] AS respuesta_auto
        FROM e GROUP BY 1
    ), t AS (
        SELECT v.*, u.hilo_id, u.estado AS envio_estado, u.error AS envio_error, u.ocurrido_at AS envio_at,
               r.respondio_at, r.respuesta, r.respuesta_auto,
               CASE {casos} END AS etapa
        FROM ventas_agentes v
        LEFT JOIN ult u ON u.telefono_10 = v.telefono_10
        LEFT JOIN r ON r.telefono_10 = v.telefono_10
    )
"""


def _base_prospectos() -> str:
    casos = " ".join(f"WHEN {cond} THEN '{k}'" for k, _n, cond in ETAPAS)
    return _BASE_PROSPECTOS.replace("{auto}", AUTO_SQL).replace("{casos}", casos)


def prospectos(etapa: Optional[str] = None, q: Optional[str] = None, limite: int = 50,
               offset: int = 0) -> Dict[str, Any]:
    """Todos los de ventas_agentes con la etapa de la invitación, y el conteo por etapa."""
    cond, params = ["TRUE"], []
    if etapa and etapa in {k for k, _n, _c in ETAPAS}:
        cond.append("etapa = %s"); params.append(etapa)
    if q and q.strip():
        cond.append("(nombre ILIKE %s OR inmobiliaria ILIKE %s OR telefono_10 LIKE %s)")
        params += [f"%{q.strip()}%", f"%{q.strip()}%", f"%{''.join(c for c in q if c.isdigit()) or q.strip()}%"]
    base = _base_prospectos()
    with get_db() as db:
        cur = db.cursor
        filas = fetch_all(cur, base + f"""
            SELECT telefono_10, nombre, inmobiliaria, fuente, estado, prioridad, etapa, gancho->>'tipo' AS gancho,
                   inmuebles_activos, pedidos_90d, ultima_actividad, notas, creado_at,
                   invitacion_at, acepto_at, registrado_at, reintentos, reintentar_despues, hilo_id,
                   envio_estado, envio_error->>'code' AS error_codigo, envio_error->>'message' AS error_mensaje,
                   envio_at, respondio_at, user_id, LEFT(respuesta, 300) AS respuesta,
                   LEFT(respuesta_auto, 300) AS respuesta_auto
            FROM t WHERE {' AND '.join(cond)}
            ORDER BY COALESCE(registrado_at, acepto_at, respondio_at, envio_at, invitacion_at) DESC NULLS LAST,
                     prioridad DESC, telefono_10
            LIMIT %s OFFSET %s
        """, (*params, limite, offset))
        total = scalar(cur, base + f"SELECT COUNT(*) FROM t WHERE {' AND '.join(cond)}", params) or 0
        conteo = {r["etapa"]: r["n"] for r in fetch_all(cur, base + "SELECT etapa, COUNT(*) AS n FROM t GROUP BY 1")}
    for f in filas:
        for k in ("invitacion_at", "acepto_at", "registrado_at", "reintentar_despues", "envio_at", "respondio_at",
                  "ultima_actividad", "creado_at"):
            f[k] = inbox._iso(f.get(k))
    return {"prospectos": filas, "total": total,
            "etapas": [{"k": k, "nombre": n, "n": conteo.get(k, 0)} for k, n, _c in ETAPAS],
            "todos": sum(conteo.values())}


def _presupuesto_dia(indice: int, tope: int) -> int:
    return min(RAMPA[indice], tope) if indice < len(RAMPA) else tope


def rendimiento(dias: int = 14) -> Dict[str, Any]:
    """Por día (Bogotá): presupuesto vs. enviados, entregados, leídos, rebotados, respuestas y registros,
    y el plan de los próximos días hábiles hasta vaciar la fila."""
    c = campana()
    tope = int(c.get("tope_diario") or 0)
    with get_db() as db:
        cur = db.cursor
        envios = fetch_all(cur, f"""
            SELECT (m.ocurrido_at AT TIME ZONE 'America/Bogota')::date AS dia,
                   COUNT(*) AS enviados,
                   COUNT(*) FILTER (WHERE m.estado IN ('entregado', 'leido')) AS entregados,
                   COUNT(*) FILTER (WHERE m.estado = 'leido') AS leidos,
                   COUNT(*) FILTER (WHERE m.estado = 'fallido') AS rebotados,
                   COUNT(*) FILTER (WHERE m.estado IN ('pendiente', 'enviado')) AS en_camino
            FROM wa_mensajes m
            WHERE m.origen = 'campana' AND m.ocurrido_at > NOW() - make_interval(days => %s)
            GROUP BY 1 ORDER BY 1
        """, (dias,))
        resp_sql = """
            SELECT (primera AT TIME ZONE 'America/Bogota')::date AS dia, COUNT(*) AS n FROM (
                SELECT h.telefono_10, MIN(m.ocurrido_at) AS primera
                FROM wa_mensajes m JOIN wa_hilos h ON h.id = m.hilo_id
                JOIN ventas_agentes v ON v.telefono_10 = h.telefono_10 AND v.invitacion_at IS NOT NULL
                WHERE m.direccion = 'in' AND m.ocurrido_at >= v.invitacion_at AND {filtro}
                GROUP BY 1
            ) x WHERE primera > NOW() - make_interval(days => %s) GROUP BY 1
        """
        respuestas = {r["dia"]: r["n"] for r in fetch_all(cur, resp_sql.replace("{filtro}", f"NOT {AUTO_SQL}"), (dias,))}
        automaticas = {r["dia"]: r["n"] for r in fetch_all(cur, resp_sql.replace("{filtro}", AUTO_SQL), (dias,))}
        aceptaron = {r["dia"]: r["n"] for r in fetch_all(cur, """
            SELECT (acepto_at AT TIME ZONE 'America/Bogota')::date AS dia, COUNT(*) AS n FROM ventas_agentes
            WHERE acepto_at > NOW() - make_interval(days => %s) GROUP BY 1
        """, (dias,))}
        registros = {r["dia"]: r["n"] for r in fetch_all(cur, """
            SELECT (registrado_at AT TIME ZONE 'America/Bogota')::date AS dia, COUNT(*) AS n FROM ventas_agentes
            WHERE registrado_at > NOW() - make_interval(days => %s) GROUP BY 1
        """, (dias,))}
        por_enviar = scalar(cur, """
            SELECT COUNT(*) FROM ventas_agentes WHERE estado = 'pendiente' AND invitacion_at IS NULL
        """) or 0
        previos = dias_con_envio(cur)
    hoy = datetime.now(TZ).date()
    por_dia: Dict[Any, Dict[str, Any]] = {}
    indice = 0
    for e in envios:
        d = e["dia"]
        cuenta = e["enviados"] >= DIA_MINIMO or d == hoy
        presupuesto = c.get("tope_hoy") if d == hoy else (_presupuesto_dia(indice, tope) if cuenta else None)
        if cuenta and d != hoy:
            indice += 1
        por_dia[d] = {**e, "presupuesto": presupuesto, "prueba": not cuenta}
    dias_salida = []
    for d in sorted(set(por_dia) | set(respuestas) | set(aceptaron) | set(registros) | {hoy}):
        x = por_dia.get(d) or {"enviados": 0, "entregados": 0, "leidos": 0, "rebotados": 0, "en_camino": 0,
                               "presupuesto": c.get("tope_hoy") if d == hoy else None, "prueba": False}
        dias_salida.append({"dia": d.isoformat(), "hoy": d == hoy, **{k: x[k] for k in (
            "enviados", "entregados", "leidos", "rebotados", "en_camino", "presupuesto", "prueba")},
            "respuestas": respuestas.get(d, 0), "automaticas": automaticas.get(d, 0), "aceptaron": aceptaron.get(d, 0), "registros": registros.get(d, 0)})
    # Plan: lo que queda de hoy y los próximos días hábiles.
    plan, quedan, i = [], por_enviar, previos
    hoy_row = next((x for x in dias_salida if x["hoy"]), None)
    restantes_hoy = max(0, (c.get("tope_hoy") or 0) - (hoy_row["enviados"] if hoy_row else 0)) if c.get("activa") else 0
    if turnos_restantes(datetime.now(TZ)) > 0 and restantes_hoy and quedan:
        n = min(restantes_hoy, quedan)
        plan.append({"dia": hoy.isoformat(), "presupuesto": n, "hoy": True})
        quedan -= n
        i += 1
    elif hoy_row and hoy_row["enviados"] >= DIA_MINIMO:
        i += 1
    d = hoy
    while quedan > 0 and len(plan) < 30 and tope > 0:
        d = d + timedelta(days=1)
        if not HORARIO.get(d.weekday()):
            continue
        n = min(_presupuesto_dia(i, tope), quedan)
        plan.append({"dia": d.isoformat(), "presupuesto": n, "hoy": False})
        quedan -= n
        i += 1
    tot = {k: sum(x[k] for x in dias_salida if not x["prueba"]) for k in
           ("enviados", "entregados", "leidos", "rebotados", "respuestas", "automaticas", "aceptaron", "registros")}
    return {"dias": dias_salida, "plan": plan, "por_enviar": por_enviar, "totales": tot,
            "tope_diario": tope, "tope_hoy": c.get("tope_hoy"), "motivo": c.get("motivo"), "activa": c.get("activa"),
            "termina": plan[-1]["dia"] if plan else None}
