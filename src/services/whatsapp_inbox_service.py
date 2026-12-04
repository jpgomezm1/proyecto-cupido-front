"""
Inbox de WhatsApp de la línea de ventas (Kapso), migración 089. Adaptado del de Órbita.

    procesar_webhook(evento, payload, clave)   guarda el evento (idempotente) y lo aplica
    registrar_saliente / marcar_enviado        lo que Fynder manda (tanda, respuesta sola o el admin)
    listar_hilos / detalle / responder         la bandeja de Admin › WhatsApp (vistas en VISTAS)
    metricas                                   el desempeño de la campaña de la beta

Una persona = un hilo (por su celular). El estado de un mensaje solo sube: los webhooks
llegan desordenados (un «entregado» puede llegar después del «leído»).
"""

import json
from typing import Any, Dict, List, Optional, Tuple

from src.services.db import fetch_all, fetch_one, get_db, scalar

RANK = {"pendiente": 0, "enviado": 1, "recibido": 1, "entregado": 2, "leido": 3, "fallido": 4}
_EVENTO_ESTADO = {
    "whatsapp.message.sent": "enviado",
    "whatsapp.message.delivered": "entregado",
    "whatsapp.message.read": "leido",
    "whatsapp.message.failed": "fallido",
}
_HOY_BOGOTA = "date_trunc('day', NOW() AT TIME ZONE 'America/Bogota') AT TIME ZONE 'America/Bogota'"


def _tel10(v: Optional[str]) -> Optional[str]:
    d = "".join(c for c in str(v or "") if c.isdigit())[-10:]
    return d if len(d) == 10 and d.startswith("3") else None


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


# ── hilos y mensajes ─────────────────────────────────────────────────────────

def hilo_id(cur, tel: str, wa_id: Optional[str] = None, nombre: Optional[str] = None,
            conversacion: Optional[str] = None) -> int:
    cur.execute("""
        INSERT INTO wa_hilos (telefono_10, wa_id, nombre_perfil, kapso_conversation_id)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (telefono_10) DO UPDATE SET
            wa_id = COALESCE(EXCLUDED.wa_id, wa_hilos.wa_id),
            nombre_perfil = COALESCE(EXCLUDED.nombre_perfil, wa_hilos.nombre_perfil),
            kapso_conversation_id = COALESCE(EXCLUDED.kapso_conversation_id, wa_hilos.kapso_conversation_id),
            actualizado_at = NOW()
        RETURNING id
    """, (tel, wa_id, nombre, conversacion))
    return cur.fetchone()["id"]


def registrar_saliente(cur, tel: str, texto: str, tipo: str = "text", plantilla: Optional[str] = None,
                       origen: str = "manual", por: Optional[str] = None) -> int:
    """Fila 'pendiente' ANTES de llamar a Kapso: si el envío queda ambiguo, al menos queda rastro."""
    hid = hilo_id(cur, tel)
    cur.execute("""
        INSERT INTO wa_mensajes (hilo_id, direccion, tipo, texto, plantilla, origen, enviado_por)
        VALUES (%s, 'out', %s, %s, %s, %s, %s) RETURNING id
    """, (hid, tipo, texto, plantilla, origen, por))
    mid = cur.fetchone()["id"]
    cur.execute("""
        UPDATE wa_hilos SET ultimo_mensaje_at = NOW(), ultimo_saliente_at = NOW(), ultimo_preview = LEFT(%s, 140),
               ultima_direccion = 'out', actualizado_at = NOW()
        WHERE id = %s
    """, (texto, hid))
    return mid


def marcar_enviado(cur, mensaje_id: int, wamid: str) -> None:
    cur.execute("""
        UPDATE wa_mensajes SET wamid = %s,
               estado = CASE WHEN estado_rank < 1 THEN 'enviado' ELSE estado END,
               estado_rank = GREATEST(estado_rank, 1)
        WHERE id = %s
    """, (wamid, mensaje_id))


def marcar_fallido(cur, mensaje_id: int, error: Dict[str, Any], ambiguo: bool = False) -> None:
    if ambiguo:   # pudo salir: queda pendiente con el error; el webhook de estado lo resuelve si salió
        cur.execute("UPDATE wa_mensajes SET error = %s::jsonb WHERE id = %s", (json.dumps(error), mensaje_id))
    else:
        cur.execute("""
            UPDATE wa_mensajes SET estado = 'fallido', estado_rank = 4, error = %s::jsonb, fallido_at = NOW()
            WHERE id = %s
        """, (json.dumps(error), mensaje_id))


# ── webhook ──────────────────────────────────────────────────────────────────

def _texto_entrante(m: Dict[str, Any]) -> Tuple[str, str]:
    """(tipo, texto legible) de un mensaje que llega."""
    tipo = m.get("type") or "text"
    k = m.get("kapso") or {}
    if tipo == "text":
        return tipo, ((m.get("text") or {}).get("body") or k.get("content") or "")
    if tipo == "button":   # botón de respuesta rápida de una plantilla
        b = m.get("button") or {}
        return tipo, b.get("text") or b.get("payload") or ""
    if tipo == "interactive":
        i = m.get("interactive") or {}
        return tipo, ((i.get("button_reply") or {}).get("title") or (i.get("list_reply") or {}).get("title")
                      or (i.get("nfm_reply") or {}).get("body") or "")
    if tipo == "audio":
        t = (k.get("transcript") or {}).get("text")
        return tipo, f"🎤 {t}" if t else "🎤 Nota de voz"
    if tipo in ("image", "video", "document", "sticker"):
        cap = (m.get(tipo) or {}).get("caption") or ""
        icono = {"image": "📷", "video": "🎬", "document": "📄", "sticker": "💬"}[tipo]
        return tipo, f"{icono} {cap}".strip()
    if tipo == "reaction":
        return tipo, (m.get("reaction") or {}).get("emoji") or "👍"
    if tipo == "location":
        return tipo, "📍 Ubicación"
    return tipo, k.get("content") or f"[{tipo}]"


def _elementos(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    if payload.get("batch") and isinstance(payload.get("data"), list):
        return [x for x in payload["data"] if isinstance(x, dict)]
    return [payload]


def procesar_webhook(evento: str, payload: Dict[str, Any], clave: str) -> Dict[str, Any]:
    """Guarda el evento (si ya llegó, no hace nada) y lo aplica. Devuelve qué hizo."""
    with get_db() as db:
        cur = db.cursor
        cur.execute("""
            INSERT INTO wa_eventos (idempotency_key, evento, payload) VALUES (%s, %s, %s::jsonb)
            ON CONFLICT (idempotency_key) DO NOTHING RETURNING id
        """, (clave, evento, json.dumps(payload)))
        fila = cur.fetchone()
        db.conn.commit()
    if not fila:
        return {"duplicado": True}
    eid = fila["id"]
    try:
        acciones = [_aplicar(evento, x) for x in _elementos(payload)]
        estado, error = "procesado", None
    except Exception as e:  # noqa: BLE001 — se guarda y se puede reprocesar
        acciones, estado, error = [], "error", str(e)[:500]
    with get_db() as db:
        db.cursor.execute("UPDATE wa_eventos SET estado = %s, error = %s, procesado_at = NOW() WHERE id = %s",
                          (estado, error, eid))
        db.conn.commit()
    if error:
        raise RuntimeError(error)
    return {"acciones": acciones}


def _aplicar(evento: str, x: Dict[str, Any]) -> str:
    import os
    pnid = os.getenv("KAPSO_PHONE_NUMBER_ID")
    if pnid and x.get("phone_number_id") and str(x["phone_number_id"]) != pnid:
        return "otro_numero"
    m = x.get("message") or {}
    conv = x.get("conversation") or {}

    if evento == "whatsapp.contact.marketing_preference_changed":
        pref = (x.get("marketing_preference") or {}).get("status")
        tel = _tel10((x.get("contact") or {}).get("wa_id") or conv.get("phone_number"))
        if pref == "stopped" and tel:
            from src.services import beta_whatsapp_service as beta
            beta.excluir(tel, "Pidió en WhatsApp no recibir mensajes de marketing")
            return "excluido"
        return "preferencia"

    if evento in _EVENTO_ESTADO:
        return _estado(m, _EVENTO_ESTADO[evento])

    if evento == "whatsapp.message.received":
        tel = _tel10(m.get("from") or conv.get("phone_number"))
        if not tel:
            return "sin_telefono"
        tipo, texto = _texto_entrante(m)
        with get_db() as db:
            cur = db.cursor
            hid = hilo_id(cur, tel, wa_id=m.get("from"), nombre=conv.get("contact_name"),
                          conversacion=conv.get("id"))
            cur.execute("""
                INSERT INTO wa_mensajes (hilo_id, wamid, direccion, tipo, texto, estado, estado_rank, ocurrido_at)
                VALUES (%s, %s, 'in', %s, %s, 'recibido', 1, COALESCE(to_timestamp(%s::bigint), NOW()))
                ON CONFLICT (wamid) DO NOTHING RETURNING id
            """, (hid, m.get("id"), tipo, texto, m.get("timestamp")))
            nuevo = cur.fetchone()
            if nuevo:
                cur.execute("""
                    UPDATE wa_hilos SET ultimo_mensaje_at = NOW(), ultimo_entrante_at = NOW(),
                           ultimo_preview = LEFT(%s, 140), ultima_direccion = 'in', sin_leer = sin_leer + 1,
                           atendido_at = NULL, actualizado_at = NOW()
                    WHERE id = %s
                """, (texto, hid))
            db.conn.commit()
        if not nuevo:
            return "duplicado"
        from src.services import beta_whatsapp_service as beta
        return beta.al_recibir(tel, tipo, texto)

    return "ignorado"


def _estado(m: Dict[str, Any], estado: str) -> str:
    wamid = m.get("id")
    if not wamid:
        return "sin_wamid"
    rank = RANK[estado]
    error = None
    if estado == "fallido":
        for s in reversed((m.get("kapso") or {}).get("statuses") or []):
            errs = s.get("errors") or []
            if errs:
                e = errs[0]
                error = {"code": e.get("code"), "title": e.get("title"),
                         "message": e.get("message") or (e.get("error_data") or {}).get("details")}
                break
    col = {"entregado": "entregado_at", "leido": "leido_at", "fallido": "fallido_at"}.get(estado)
    with get_db() as db:
        cur = db.cursor
        # Un «fallido» no le gana a un «leído»; lo demás solo sube.
        limite = 3 if estado == "fallido" else rank
        cur.execute(f"""
            UPDATE wa_mensajes SET estado = %s, estado_rank = %s
                   {f', {col} = COALESCE({col}, NOW())' if col else ''}
                   {', error = %s::jsonb' if error else ''}
            WHERE wamid = %s AND estado_rank < %s
        """, (estado, rank, *([json.dumps(error)] if error else []), wamid, limite))
        tocados = cur.rowcount
        # «Leído» implica «entregado».
        if estado == "leido":
            cur.execute("UPDATE wa_mensajes SET entregado_at = COALESCE(entregado_at, leido_at) WHERE wamid = %s",
                        (wamid,))
        db.conn.commit()
    if estado == "fallido" and error:
        from src.services import beta_whatsapp_service as beta
        beta.al_fallar(wamid, error)
    return f"estado_{estado}" if tocados else "estado_viejo"


# ── bandeja del admin ────────────────────────────────────────────────────────

# Las vistas del módulo Admin › WhatsApp (dic-2026). Cada una es una condición sobre `b` (la consulta de abajo):
#   escalada: lo último es del agente y la IA lo dejó para una persona (ia_escalar / ia_escalo después de su mensaje).
#   ia:       la última respuesta que salió la mandó la IA.
VISTAS = {
    "todos": "TRUE",
    "sin_leer": "b.sin_leer > 0",
    "respondieron": "b.ultimo_entrante_at IS NOT NULL",
    "aceptaron": "b.acepto_at IS NOT NULL",
    "registrados": "b.registrado_at IS NOT NULL",
    "ia": "b.ultimo_saliente_por = 'ia'",
    "escaladas": "b.escalada",
    "excluidos": "b.estado = 'excluido'",
}

_BASE_HILOS = """
    WITH b AS (
        SELECT h.id, h.telefono_10, h.nombre_perfil, h.ultimo_mensaje_at, h.ultimo_entrante_at, h.ultimo_preview,
               h.ultima_direccion, h.sin_leer, v.nombre, v.inmobiliaria, v.estado, v.acepto_at, v.registrado_at,
               v.user_id, ult.enviado_por AS ultimo_saliente_por, ult.origen AS ultimo_saliente_origen,
               (h.ultima_direccion = 'in' AND h.ultimo_entrante_at IS NOT NULL AND EXISTS (
                    SELECT 1 FROM ventas_eventos e WHERE e.telefono_10 = h.telefono_10
                      AND e.tipo IN ('ia_escalar', 'ia_escalo') AND e.creado_at >= h.ultimo_entrante_at
               )) AS escalada
        FROM wa_hilos h
        LEFT JOIN ventas_agentes v ON v.telefono_10 = h.telefono_10
        LEFT JOIN LATERAL (
            SELECT m.enviado_por, m.origen FROM wa_mensajes m
            WHERE m.hilo_id = h.id AND m.direccion = 'out' ORDER BY m.ocurrido_at DESC, m.id DESC LIMIT 1
        ) ult ON TRUE
        WHERE h.ultimo_mensaje_at IS NOT NULL
    )
"""


def listar_hilos(filtro: str = "todos", q: Optional[str] = None, limite: int = 100) -> Dict[str, Any]:
    """Los hilos de una vista (con búsqueda) y el conteo de todas las vistas, sin la búsqueda."""
    cond, params = [VISTAS.get(filtro, "TRUE")], []
    if q:
        cond.append("(b.telefono_10 LIKE %s OR b.nombre_perfil ILIKE %s OR b.nombre ILIKE %s OR b.inmobiliaria ILIKE %s)")
        params += [f"%{q}%"] * 4
    with get_db() as db:
        cur = db.cursor
        filas = fetch_all(cur, f"""{_BASE_HILOS}
            SELECT * FROM b WHERE {' AND '.join(cond)}
            ORDER BY b.ultimo_mensaje_at DESC LIMIT %s
        """, (*params, limite))
        conteos = fetch_one(cur, f"""{_BASE_HILOS}
            SELECT {', '.join(f'COUNT(*) FILTER (WHERE {c}) AS {k}' for k, c in VISTAS.items())} FROM b
        """)
        cambio = scalar(cur, "SELECT MAX(actualizado_at) FROM wa_hilos")
    return {"hilos": [{k: _iso(v) for k, v in f.items()} for f in filas], "conteos": conteos,
            "cambio": _iso(cambio)}


def detalle(hid: int) -> Dict[str, Any]:
    with get_db() as db:
        cur = db.cursor
        h = fetch_one(cur, """
            SELECT h.*, v.nombre, v.inmobiliaria, v.estado, v.gancho, v.inmuebles_activos, v.pedidos_90d,
                   v.invitacion_at, v.acepto_at, v.registrado_at, v.user_id, v.notas, v.fuente, v.prioridad,
                   v.enviado_at, v.reunion_at, v.reintentos, v.reintentar_despues,
                   (v.telefono_10 IS NOT NULL) AS en_lista
            FROM wa_hilos h LEFT JOIN ventas_agentes v ON v.telefono_10 = h.telefono_10 WHERE h.id = %s
        """, (hid,))
        if not h:
            return {}
        msgs = fetch_all(cur, """
            SELECT id, direccion, tipo, texto, plantilla, origen, enviado_por, estado, error, ocurrido_at,
                   entregado_at, leido_at
            FROM wa_mensajes WHERE hilo_id = %s ORDER BY ocurrido_at, id LIMIT 500
        """, (hid,))
        eventos = fetch_all(cur, """
            SELECT tipo, detalle, creado_por, creado_at FROM ventas_eventos
            WHERE telefono_10 = %s ORDER BY creado_at DESC, id DESC LIMIT 60
        """, (h["telefono_10"],))
        cuenta = fetch_one(cur, """
            SELECT id, nombre, email, fecha_creacion, ultimo_login FROM chat_users WHERE id = %s
        """, (h["user_id"],)) if h.get("user_id") else None
        escalada = bool(h.get("ultima_direccion") == "in" and h.get("ultimo_entrante_at") and scalar(cur, """
            SELECT 1 FROM ventas_eventos WHERE telefono_10 = %s AND tipo IN ('ia_escalar', 'ia_escalo')
              AND creado_at >= %s LIMIT 1
        """, (h["telefono_10"], h["ultimo_entrante_at"])))
        cur.execute("UPDATE wa_hilos SET sin_leer = 0 WHERE id = %s", (hid,))
        db.conn.commit()
    ventana = h.get("ultimo_entrante_at")
    from datetime import datetime, timedelta, timezone
    abierta = bool(ventana and ventana > datetime.now(timezone.utc) - timedelta(hours=24))
    gancho_texto = None
    if h.get("en_lista") and h.get("gancho"):
        from src.services import beta_whatsapp_service as beta
        try:
            gancho_texto = beta.frase_gancho(h)
        except Exception:  # noqa: BLE001 — un gancho viejo con otra forma no tumba la bandeja
            gancho_texto = None
    return {"hilo": {k: _iso(v) for k, v in h.items()},
            "mensajes": [{k: _iso(v) for k, v in m.items()} for m in msgs],
            "eventos": [{k: _iso(v) for k, v in e.items()} for e in eventos],
            "cuenta": {k: _iso(v) for k, v in cuenta.items()} if cuenta else None,
            "gancho_texto": gancho_texto,
            "escalada": escalada,
            "ventana_abierta": abierta,
            "ventana_hasta": _iso(ventana + timedelta(hours=24)) if ventana else None}


def responder(hid: int, texto: str, admin: Optional[str] = None) -> Dict[str, Any]:
    from src.services import kapso_service as kapso
    texto = (texto or "").strip()
    if not texto:
        raise ValueError("Escribe un mensaje.")
    d = detalle(hid)
    if not d:
        raise ValueError("Esa conversación no existe.")
    if not d["ventana_abierta"]:
        raise ValueError("Pasaron más de 24 h desde su último mensaje: WhatsApp solo deja mandar plantillas.")
    tel = d["hilo"]["telefono_10"]
    with get_db() as db:
        cur = db.cursor
        mid = registrar_saliente(cur, tel, texto, origen="manual", por=admin)
        cur.execute("UPDATE wa_hilos SET atendido_at = NOW() WHERE id = %s", (hid,))
        db.conn.commit()
    try:
        wamid = kapso.enviar_texto(tel, texto, referencia=f"fynder:{mid}")
    except kapso.KapsoError as e:
        with get_db() as db:
            marcar_fallido(db.cursor, mid, {"message": e.mensaje}, ambiguo=e.ambiguo)
            db.conn.commit()
        raise ValueError(f"No se envió: {e.mensaje}")
    with get_db() as db:
        marcar_enviado(db.cursor, mid, wamid)
        db.conn.commit()
    return {"ok": True, "mensaje_id": mid}


def metricas(dias: int = 30) -> Dict[str, Any]:
    """Embudo de la campaña: invitados → entregados → leídos → respondieron → aceptaron → registrados."""
    with get_db() as db:
        cur = db.cursor
        emb = fetch_one(cur, """
            WITH inv AS (
                SELECT DISTINCT ON (h.telefono_10) h.telefono_10, h.id AS hilo_id, m.ocurrido_at, m.estado,
                       m.entregado_at, m.leido_at
                FROM wa_mensajes m JOIN wa_hilos h ON h.id = m.hilo_id
                WHERE m.origen = 'campana' AND m.ocurrido_at > NOW() - make_interval(days => %s)
                ORDER BY h.telefono_10, m.ocurrido_at
            )
            SELECT COUNT(*) AS invitados,
                   COUNT(*) FILTER (WHERE inv.entregado_at IS NOT NULL OR inv.leido_at IS NOT NULL) AS entregados,
                   COUNT(*) FILTER (WHERE inv.leido_at IS NOT NULL) AS leidos,
                   COUNT(*) FILTER (WHERE inv.estado = 'fallido') AS fallidos,
                   COUNT(*) FILTER (WHERE EXISTS (SELECT 1 FROM wa_mensajes r WHERE r.hilo_id = inv.hilo_id
                                                  AND r.direccion = 'in' AND r.ocurrido_at > inv.ocurrido_at)) AS respondieron,
                   COUNT(*) FILTER (WHERE v.acepto_at IS NOT NULL) AS aceptaron,
                   COUNT(*) FILTER (WHERE v.registrado_at IS NOT NULL) AS registrados,
                   COUNT(*) FILTER (WHERE v.estado = 'excluido') AS no_quieren
            FROM inv LEFT JOIN ventas_agentes v ON v.telefono_10 = inv.telefono_10
        """, (dias,))
        por_dia = fetch_all(cur, """
            SELECT (m.ocurrido_at AT TIME ZONE 'America/Bogota')::date AS dia, COUNT(*) AS invitados,
                   COUNT(*) FILTER (WHERE m.leido_at IS NOT NULL) AS leidos,
                   COUNT(*) FILTER (WHERE m.estado = 'fallido') AS fallidos,
                   COUNT(*) FILTER (WHERE v.acepto_at IS NOT NULL) AS aceptaron,
                   COUNT(*) FILTER (WHERE v.registrado_at IS NOT NULL) AS registrados
            FROM wa_mensajes m JOIN wa_hilos h ON h.id = m.hilo_id
            LEFT JOIN ventas_agentes v ON v.telefono_10 = h.telefono_10
            WHERE m.origen = 'campana' AND m.ocurrido_at > NOW() - make_interval(days => %s)
            GROUP BY 1 ORDER BY 1
        """, (dias,))
        hoy = scalar(cur, f"SELECT COUNT(*) FROM wa_mensajes WHERE origen = 'campana' AND ocurrido_at >= {_HOY_BOGOTA}") or 0
        errores = fetch_all(cur, """
            SELECT COALESCE(error->>'title', error->>'message', 'sin detalle') AS motivo, COUNT(*) AS n
            FROM wa_mensajes WHERE origen = 'campana' AND estado = 'fallido'
              AND ocurrido_at > NOW() - make_interval(days => %s)
            GROUP BY 1 ORDER BY 2 DESC LIMIT 5
        """, (dias,))
        por_invitar = scalar(cur, """
            SELECT COUNT(*) FROM ventas_agentes WHERE estado = 'pendiente' AND invitacion_at IS NULL AND user_id IS NULL
        """) or 0
    return {"embudo": emb, "por_dia": [{k: _iso(v) for k, v in d.items()} for d in por_dia],
            "enviados_hoy": hoy, "errores": errores, "por_invitar": por_invitar}
