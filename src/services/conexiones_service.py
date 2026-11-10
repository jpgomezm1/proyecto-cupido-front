"""
«Te conectamos» con llave (migración 068, R20; automático desde la 082). Desde el 9-nov-2026 ya no se piden
conexiones nuevas: el contacto de un pedido se abre con la llave, como el de un inmueble (suscripcion_service).
Queda para cerrar las pendientes y para las respuestas SÍ/NO de las que ya se presentaron.

Cuando quien hizo un pedido no está en Fynder, su contacto no se puede abrir con llave (Ley 1581: no
autorizó que se compartiera). El agente paga 1 llave y Fynder le escribe AL INSTANTE por WhatsApp a quien
pidió: el inmueble, el link y el WhatsApp del agente (él sí lo autorizó), para que lo contacte ya, y le
pregunta si le pasa su número. SÍ → el agente recibe su celular (WhatsApp, correo y Contactos). NO → no se
le vuelve a escribir y la llave vuelve. Sin respuesta en 48 h, la llave vuelve sola.
Semana 1: con el paso manual del equipo, las 10 solicitudes cerradas vencieron sin respuesta.

  solicitar(user_id, pedido_id)      cobra la llave (un desbloqueo 'pedido' vigente, SIN contacto), deja la
                                     conexión pendiente y presenta por WhatsApp (si falla, avisa al equipo)
  respuesta_privada(remitente, txt)  el webhook de WhatsApp: SÍ / NO de quien hizo el pedido
  pendientes()                       Admin › Conexiones: lo que hay que atender
  resolver(id, aceptada, admin)      aceptada → el desbloqueo recibe el contacto (sale en Contactos);
                                     rechazada → vuelve la llave
  vencer()                           worker: pendientes de más de 48 h → sin_respuesta, vuelve la llave
  estados(user_id, pedido_ids)       {pedido_id: 'conectando' | 'conectado'} para la tarjeta del comprador
"""

import re
import unicodedata
from typing import Any, Dict, List, Optional

from src.services import suscripcion_service as sus
from src.services.db import fetch_all, fetch_one, get_db, scalar


class ConexionError(Exception):
    def __init__(self, codigo: str, mensaje: str):
        super().__init__(mensaje)
        self.codigo, self.mensaje = codigo, mensaje


def solicitar(user_id: int, pedido_id: int) -> Dict[str, Any]:
    with get_db() as db:
        cur = db.cursor
        u = sus._usuario(cur, user_id)
        if not u or not u.get("activo"):
            raise ConexionError("no_encontrado", "Usuario no encontrado.")
        if u.get("terminos_aceptados_at") is None:
            raise ConexionError("terminos_pendientes", "Antes de usar tu primera llave debes aceptar los términos de Fynder.")
        p = fetch_one(cur, """SELECT id, agente_telefono, agente_nombre, estado FROM pedidos WHERE id = %s""", (pedido_id,))
        if not p or p["estado"] in ("retirado", "reemplazado"):
            raise ConexionError("no_encontrado", "Ese pedido ya no está vigente.")
        tel = sus.contacto_usable(p.get("agente_telefono"))
        if not tel:
            raise ConexionError("sin_contacto", "No tenemos cómo escribirle a quien hizo ese pedido. No se cobra.")
        if sus._es_propio(u, tel[-10:]):
            raise ConexionError("propio", "Ese pedido es tuyo.")
        if _no_contactar(cur, tel[-10:]):
            raise ConexionError("no_contactar", "Quien hizo este pedido pidió no recibir mensajes de Fynder. No se cobra.")
        # Desde el 9-nov-2026 el contacto de un pedido se abre con la llave, como el de un inmueble: Fynder ya no
        # le escribe a nadie por el agente. Lo nuevo va por «Ver contacto» (/api/chat/desbloquear, tipo pedido).
        raise ConexionError("usa_ver_contacto", "Ahora el contacto de quien hizo el pedido se abre directo con tu llave: "
                                                "toca «Ver contacto». No se cobró nada.")
        ya = fetch_one(cur, """SELECT d.id, d.contacto_telefono, c.estado FROM desbloqueos d
                               LEFT JOIN conexiones c ON c.desbloqueo_id = d.id
                               WHERE d.user_id = %s AND d.tipo = 'pedido' AND d.ref_id = %s AND d.estado = 'vigente'""",
                       (user_id, pedido_id))
        if ya:
            return {"ok": True, "ya": True, "estado": "conectado" if ya["contacto_telefono"] else "conectando"}

        cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (sus._LOCK_COBRO, user_id))
        s = sus._saldos(cur, user_id)
        if s["plan_disponibles"] > 0:
            fuente, suscripcion_id = "plan", s["periodo"]["id"]
        elif s["saldo"] > 0:
            fuente, suscripcion_id = "saldo", None
        else:
            db.conn.rollback()
            raise ConexionError("sin_creditos", "No te quedan llaves. Recarga en Mi cuenta › Plan.")
        # La llave se gasta como cualquier contacto, todavía sin el contacto (llega cuando acepte).
        d = fetch_one(cur, """
            INSERT INTO desbloqueos (user_id, tipo, ref_id, fuente_credito, suscripcion_id, canal)
            VALUES (%s, 'pedido', %s, %s, %s, 'conectar')
            ON CONFLICT (user_id, tipo, ref_id) DO UPDATE SET
                estado = 'vigente', fuente_credito = EXCLUDED.fuente_credito, suscripcion_id = EXCLUDED.suscripcion_id,
                contacto_telefono = NULL, contacto_nombre = NULL, canal = 'conectar', created_at = NOW()
            WHERE desbloqueos.estado = 'reembolsado'
            RETURNING id
        """, (user_id, pedido_id, fuente, suscripcion_id))
        if not d:
            db.conn.rollback()
            return {"ok": True, "ya": True, "estado": "conectando"}
        cur.execute("DELETE FROM conexiones WHERE desbloqueo_id = %s", (d["id"],))   # una devuelta antes
        cid = scalar(cur, "INSERT INTO conexiones (desbloqueo_id, user_id, pedido_id) VALUES (%s, %s, %s) RETURNING id",
                     (d["id"], user_id, pedido_id))
        db.conn.commit()
        disponibles = sus._saldos(cur, user_id)["disponibles"]
    presentada = presentar(cid)
    if not presentada:
        _avisar_equipo(cid, u, pedido_id)
    return {"ok": True, "conexion_id": cid, "estado": "conectando", "disponibles": disponibles,
            "presentada": presentada,
            "mensaje": ("Listo: ya le escribimos a quien hizo el pedido con tu inmueble y tu WhatsApp para que te "
                        "contacte. Si nos dice que sí, te pasamos su celular. Si no responde en 48 horas, te "
                        "devolvemos la llave.") if presentada else
                       ("Listo: le pedimos permiso a quien hizo el pedido. Te avisamos en máximo 48 horas; "
                        "si no responde, te devolvemos la llave.")}


# ── presentación automática (migración 082) ───────────────────────────────────

MAX_PRESENTACIONES_DIA = 3      # a una misma persona: si varios colegas piden su pedido el mismo día
# Respuestas al «¿Le paso tu número?»: cortas. Lo largo o ambiguo no se decide solo (queda pendiente).
_SI = re.compile(r"^(si|sii+|claro|dale|ok|okay|listo|de una|por supuesto|con gusto|perfecto|hagale|hágale)\b")
_NO = re.compile(r"^(no|nop|ya no|stop|basta|no gracias|no me interesa)\b")


def _no_contactar(cur, tel10: str) -> bool:
    return bool(scalar(cur, "SELECT 1 FROM conexiones_no_contactar WHERE telefono = %s", (tel10,)))


def _inmueble_de(cur, user_id: int, pedido_id: int) -> Optional[Dict[str, Any]]:
    """El inmueble por el que el agente pidió este pedido: su última búsqueda de compradores donde salió,
    o la alerta de comprador. {titulo, precio, link}."""
    from src.services.textutils import build_share_link, format_cop
    f = fetch_one(cur, """
        SELECT m.search_response->'propiedad' AS p FROM mensajes_conversacion m
        JOIN conversaciones_busqueda c ON c.id = m.conversacion_id
        WHERE c.user_id = %s AND m.role = 'assistant' AND m.search_response->>'modo' = 'compradores'
          AND m.search_response->'compradores' @> %s::jsonb
        ORDER BY m.id DESC LIMIT 1
    """, (user_id, f'[{{"pedido_id": {int(pedido_id)}}}]'))
    p = (f or {}).get("p")
    if p:
        link = build_share_link(p["id"], p.get("titulo"), user_id) if p.get("origen") == "fynder" and p.get("id") \
            else p.get("url_origen")
        titulo = p.get("titulo") or " en ".join(x for x in [(p.get("tipo") or "Inmueble").capitalize(), p.get("zona")] if x)
        return {"titulo": titulo, "precio": p.get("precio_legible") or (format_cop(p["precio"]) if p.get("precio") else None),
                "link": link}
    a = fetch_one(cur, """
        SELECT pr.id, pr.titulo, pr.precio FROM alertas a JOIN propiedades pr ON pr.id = a.propiedad_id
        WHERE a.user_id = %s AND a.pedido_id = %s AND a.tipo = 'comprador' ORDER BY a.id DESC LIMIT 1
    """, (user_id, pedido_id))
    if a:
        return {"titulo": a["titulo"], "precio": format_cop(a["precio"]) if a.get("precio") else None,
                "link": build_share_link(a["id"], a.get("titulo"), user_id)}
    return None


def _primer_nombre(nombre: Optional[str]) -> str:
    n = (nombre or "").strip().split()
    return n[0].capitalize() if n and n[0].isalpha() and len(n[0]) > 1 else ""


def mensaje_presentacion(pide_nombre: Optional[str], fecha, busca: str, agente: Dict[str, Any],
                         inmueble: Optional[Dict[str, Any]]) -> str:
    """El WhatsApp a quien hizo el pedido. Dice de dónde salió su pedido (transparencia, Ley 1581) y qué
    hacer para no recibir más."""
    from src.services.textutils import normalize_phone
    hola = f"Hola {_primer_nombre(pide_nombre)} 👋" if _primer_nombre(pide_nombre) else "Hola 👋"
    cuando = f" del {fecha.day} de {_MESES[fecha.month - 1]}" if fecha else ""
    quien = agente.get("nombre") or "Un colega"
    if agente.get("marca_nombre"):
        quien += f", de {agente['marca_nombre']}"
    lineas = [f"{hola} Te escribe Findy, de Fynder (la red de agentes inmobiliarios).",
              "",
              f"Vimos tu pedido{cuando} en un grupo de WhatsApp de agentes: *{busca}*.",
              "",
              f"*{quien}* tiene un inmueble que encaja"
              + (f": {inmueble['titulo']}" + (f" · {inmueble['precio']}" if inmueble.get("precio") else "") if inmueble else "") + "."]
    if inmueble and inmueble.get("link"):
        lineas.append(f"👉 {inmueble['link']}")
    tel10 = normalize_phone(agente.get("telefono") or "")
    if tel10 and len(tel10) == 10:
        lineas.append(f"Su WhatsApp: https://wa.me/57{tel10}")
    lineas += ["",
               "¿Le paso también tu número para que te escriba? Responde *SÍ* o *NO*.",
               "_Si ya no lo necesitas o no quieres más mensajes de Fynder, responde NO._"]
    return "\n".join(lineas)


_MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
          "noviembre", "diciembre"]


def presentar(conexion_id: int) -> bool:
    """Le escribe a quien hizo el pedido. True si salió el WhatsApp; si no, queda para el equipo."""
    import json
    from src.services import compradores_service as comp
    from src.services.whatsapp_sender import WhatsAppSendError, enviar_whatsapp
    with get_db() as db:
        cur = db.cursor
        c = fetch_one(cur, """
            SELECT c.id, c.user_id, c.pedido_id, pe.agente_telefono, pe.agente_nombre, pe.fecha_captura, pe.criterios,
                   pe.presupuesto_estimado, u.nombre, u.telefono, u.telefono_verificado, u.marca_nombre
            FROM conexiones c JOIN pedidos pe ON pe.id = c.pedido_id JOIN chat_users u ON u.id = c.user_id
            WHERE c.id = %s AND c.estado = 'pendiente'
        """, (conexion_id,))
        if not c:
            return False
        tel = sus.contacto_usable(c["agente_telefono"])
        hoy = scalar(cur, """
            SELECT COUNT(*) FROM conexiones c JOIN pedidos pe ON pe.id = c.pedido_id
            WHERE c.presentada_at > NOW() - INTERVAL '1 day'
              AND RIGHT(REGEXP_REPLACE(COALESCE(pe.agente_telefono, ''), '[^0-9]', '', 'g'), 10) = %s
        """, (tel or "",)) or 0
        error = None
        if not tel:
            error = "sin_contacto"
        elif hoy >= MAX_PRESENTACIONES_DIA:
            error = "tope_diario"
        inmueble = _inmueble_de(cur, c["user_id"], c["pedido_id"])
        crit = c["criterios"] if isinstance(c["criterios"], dict) else {}
        agente = {"nombre": c["nombre"], "marca_nombre": c.get("marca_nombre"),
                  "telefono": c["telefono"] if c.get("telefono_verificado") else None}
        texto = mensaje_presentacion(c["agente_nombre"], c.get("fecha_captura"),
                                     comp.resumen_pedido(crit, c.get("presupuesto_estimado")), agente, inmueble)
        if not error:
            try:
                enviar_whatsapp("+57" + tel, texto)
            except WhatsAppSendError as e:
                error = f"envio: {str(e)[:200]}"
        cur.execute("""UPDATE conexiones SET presentada_at = CASE WHEN %s IS NULL THEN NOW() END,
                       presentacion_error = %s, inmueble = %s WHERE id = %s""",
                    (error, error, json.dumps(inmueble) if inmueble else None, conexion_id))
        db.conn.commit()
    print(f"[CONEXION] {conexion_id}: " + ("presentada por WhatsApp" if not error else f"sin presentar ({error})"))
    return error is None


def _intencion(texto: str) -> Optional[str]:
    """«Sí», «si claro», «Dale!» → si · «No», «ya no», «no gracias» → no · lo demás → None."""
    t = unicodedata.normalize("NFKD", texto or "")
    t = "".join(ch for ch in t if not unicodedata.combining(ch)).lower()
    t = " ".join(re.sub(r"[^a-zñ ]", " ", t).split())
    if not t or len(t) > 60:
        return None
    if _NO.match(t):
        return "no"
    if _SI.match(t):
        return "si"
    return None


def respuesta_privada(remitente: str, texto: str) -> Optional[Dict[str, Any]]:
    """WhatsApp privado al número de Fynder. Si viene de alguien con una conexión presentada y pendiente
    y dice SÍ o NO, la resuelve. Devuelve None si no es para esto (el bot lo ignora como siempre)."""
    from src.services.textutils import normalize_phone
    from src.services.whatsapp_sender import WhatsAppSendError, enviar_whatsapp
    tel10 = normalize_phone((remitente or "").split("@")[0])
    if not tel10 or len(tel10) != 10:
        return None
    decision = _intencion(texto)
    with get_db() as db:
        cur = db.cursor
        conexiones = fetch_all(cur, """
            SELECT c.* FROM conexiones c JOIN pedidos pe ON pe.id = c.pedido_id
            WHERE c.estado = 'pendiente' AND c.presentada_at IS NOT NULL
              AND RIGHT(REGEXP_REPLACE(COALESCE(pe.agente_telefono, ''), '[^0-9]', '', 'g'), 10) = %s
            ORDER BY c.id FOR UPDATE OF c
        """, (tel10,))
        if not conexiones or not decision:
            return None
        estado = "aceptada" if decision == "si" else "rechazada"
        for c in conexiones:
            _cerrar(cur, c, estado, "whatsapp", None)
            cur.execute("UPDATE conexiones SET respuesta = %s WHERE id = %s", ((texto or "")[:300], c["id"]))
        if decision == "no":
            cur.execute("INSERT INTO conexiones_no_contactar (telefono, origen) VALUES (%s, 'respondio_no') "
                        "ON CONFLICT DO NOTHING", (tel10,))
        db.conn.commit()
        agentes = []
        for c in conexiones:
            _avisar_agente(cur, c, estado)
            agentes.append(fetch_one(cur, "SELECT nombre FROM chat_users WHERE id = %s", (c["user_id"],)) or {})
    nombres = ", ".join(sorted({(a.get("nombre") or "el colega").split()[0] for a in agentes}))
    try:
        enviar_whatsapp("+57" + tel10, f"¡Listo! Le pasamos tu número a {nombres} 🙌" if decision == "si"
                        else "Entendido, no te volveremos a escribir. ¡Gracias!")
    except WhatsAppSendError as e:
        print(f"⚠️ confirmación de conexión a {tel10[-4:]}: {e}")
    print(f"[CONEXION] {[c['id'] for c in conexiones]}: {estado} por WhatsApp")
    return {"conexiones": [c["id"] for c in conexiones], "estado": estado}


def _avisar_equipo(cid: int, u: Dict[str, Any], pedido_id: int) -> None:
    from src.services import correo_service   # aquí: el MCP importa este módulo y no trae la librería de correo
    try:
        correo_service.enviar(correo_service.buzon_soporte(), f"Conexión #{cid}: {u.get('nombre') or 'Un agente'} quiere el pedido #{pedido_id}",
                              f"<p>{u.get('nombre')} pagó 1 llave por el pedido #{pedido_id}. Pídele permiso a quien lo hizo "
                              f"y resuélvelo en Admin › Conexiones antes de 48 h.</p>",
                              f"Conexión #{cid}: pedido #{pedido_id}. Resuélvela en Admin › Conexiones antes de 48 h.",
                              "conexion_nueva")
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ aviso conexión {cid}: {e}")


def pendientes() -> List[Dict[str, Any]]:
    with get_db() as db:
        return fetch_all(db.cursor, """
            SELECT c.id, c.estado, c.created_at, c.vence_at, c.pedido_id,
                   u.id AS agente_id, u.nombre AS agente_nombre, u.telefono AS agente_telefono,
                   pe.agente_nombre AS pide_nombre, pe.agente_telefono AS pide_telefono, pe.texto_pedido
            FROM conexiones c
            JOIN chat_users u ON u.id = c.user_id
            JOIN pedidos pe ON pe.id = c.pedido_id
            WHERE c.estado = 'pendiente'
            ORDER BY c.vence_at
        """)


def _cerrar(cur, c: Dict[str, Any], estado: str, admin: Optional[str], nota: Optional[str]) -> None:
    cur.execute("""UPDATE conexiones SET estado = %s, resuelta_at = NOW(), resuelta_por = %s, nota = %s
                   WHERE id = %s""", (estado, admin, nota, c["id"]))
    if estado == "aceptada":
        cur.execute("""UPDATE desbloqueos d SET contacto_telefono = pe.agente_telefono, contacto_nombre = pe.agente_nombre
                       FROM pedidos pe WHERE d.id = %s AND pe.id = %s""", (c["desbloqueo_id"], c["pedido_id"]))
    else:
        cur.execute("UPDATE desbloqueos SET estado = 'reembolsado' WHERE id = %s", (c["desbloqueo_id"],))


def _avisar_agente(cur, c: Dict[str, Any], estado: str) -> None:
    from src.services import correo_service
    u = fetch_one(cur, "SELECT nombre, email, telefono, telefono_verificado FROM chat_users WHERE id = %s", (c["user_id"],))
    if u and estado == "aceptada" and u.get("telefono_verificado") and u.get("telefono"):
        _whatsapp_al_agente(cur, c, u)
    if not u or not u.get("email"):
        return
    if estado == "aceptada":
        asunto = "Te conectamos: ya tienes el contacto"
        cuerpo = "Ya tienes el contacto de quien hizo el pedido. Está en Negocios › Contactos."
    else:
        asunto = "No pudimos conectarte: te devolvimos la llave"
        cuerpo = ("Quien hizo el pedido no aceptó" if estado == "rechazada" else "Quien hizo el pedido no respondió en 48 horas") + \
                 ", así que te devolvimos la llave."
        if c.get("presentada_at") and estado == "sin_respuesta":
            cuerpo += " Igual ya tiene tu inmueble y tu WhatsApp: puede escribirte en cualquier momento."
    try:
        correo_service.enviar(u["email"], asunto, f"<p>{cuerpo}</p>", cuerpo, f"conexion_{estado}")
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ aviso al agente, conexión {c['id']}: {e}")


def _whatsapp_al_agente(cur, c: Dict[str, Any], u: Dict[str, Any]) -> None:
    from src.services.whatsapp_sender import WhatsAppSendError, enviar_whatsapp
    pe = fetch_one(cur, "SELECT agente_nombre, agente_telefono FROM pedidos WHERE id = %s", (c["pedido_id"],)) or {}
    tel = sus.contacto_usable(pe.get("agente_telefono"))
    if not tel:
        return
    quien = pe.get("agente_nombre") or "Quien hizo el pedido"
    try:
        enviar_whatsapp(u["telefono"], f"🤝 *{quien}* aceptó hablar contigo por su pedido.\n\n"
                                       f"Su WhatsApp: https://wa.me/57{tel}\n\nTambién quedó en Fynder › Guardados › Contactos.")
    except WhatsAppSendError as e:
        print(f"⚠️ WhatsApp al agente, conexión {c['id']}: {e}")


def resolver(conexion_id: int, aceptada: bool, admin: Optional[str] = None, nota: Optional[str] = None) -> Dict[str, Any]:
    estado = "aceptada" if aceptada else "rechazada"
    with get_db() as db:
        cur = db.cursor
        c = fetch_one(cur, "SELECT * FROM conexiones WHERE id = %s FOR UPDATE", (conexion_id,))
        if not c:
            raise ConexionError("no_encontrado", "Esa conexión no existe.")
        if c["estado"] != "pendiente":
            raise ConexionError("resuelta", f"Esa conexión ya quedó {c['estado']}.")
        _cerrar(cur, c, estado, admin, nota)
        db.conn.commit()
        _avisar_agente(cur, c, estado)
    return {"ok": True, "estado": estado}


def vencer() -> Dict[str, int]:
    """Worker: lo pendiente de más de 48 h queda sin_respuesta y la llave vuelve."""
    n = 0
    with get_db() as db:
        cur = db.cursor
        for c in fetch_all(cur, "SELECT * FROM conexiones WHERE estado = 'pendiente' AND vence_at < NOW() FOR UPDATE SKIP LOCKED"):
            _cerrar(cur, c, "sin_respuesta", "worker", None)
            db.conn.commit()
            _avisar_agente(cur, c, "sin_respuesta")
            n += 1
    return {"vencidas": n}


def estados(user_id: int, pedido_ids: List[int]) -> Dict[int, str]:
    ids = [int(i) for i in pedido_ids if i is not None]
    if not ids:
        return {}
    with get_db() as db:
        filas = fetch_all(db.cursor, """
            SELECT d.ref_id, d.contacto_telefono FROM desbloqueos d JOIN conexiones c ON c.desbloqueo_id = d.id
            WHERE d.user_id = %s AND d.tipo = 'pedido' AND d.estado = 'vigente' AND d.ref_id = ANY(%s)
        """, (user_id, ids))
    return {f["ref_id"]: ("conectado" if f["contacto_telefono"] else "conectando") for f in filas}
