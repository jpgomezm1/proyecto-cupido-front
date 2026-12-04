"""
Asistente con IA de la línea de ventas (WhatsApp por Kapso): contesta lo que preguntan los agentes
que invitamos («¿de dónde sacaste mi número?», «¿qué es Fynder?», «¿cuánto vale?»…).

Lo llama `beta_whatsapp_service.al_recibir` cuando la respuesta no es un «sí» ni un «no» claros.
Corre en un hilo aparte para que el webhook conteste rápido, y espera unos segundos: si el agente
manda varios mensajes seguidos, se contesta una sola vez, al último, con toda la conversación.

Claude decide una de cuatro cosas (salida estructurada):
  - responder      → le escribe la respuesta (origen 'auto', por 'ia').
  - quiere_acceso  → el mismo camino del botón «sí»: le llega el link de un toque.
  - no_quiere      → 'excluido', despedida y no se le vuelve a escribir.
  - escalar        → no contesta nada: el hilo queda sin leer para que lo atienda una persona.

Reglas que el código pone (no el modelo): máximo RESPUESTAS_DIA respuestas automáticas por agente
al día (después, escalar); solo dentro de las 24 h de WhatsApp; nunca se pasan contactos de nadie
(el modelo no los tiene). Modelo en FYNDER_BETA_IA_MODELO (Claude Opus 5.5 por defecto) y se
apaga con FYNDER_BETA_IA=0.
"""

import json
import os
import threading
import time
from typing import Any, Dict, List, Optional

from src.services.db import fetch_all, fetch_one, get_db, scalar

MODELO = os.getenv("FYNDER_BETA_IA_MODELO", "claude-opus-5-5")
RESPUESTAS_DIA = 8
ESPERA_SEGUNDOS = 6          # para juntar los mensajes que llegan seguidos
GRUPO_VIP = os.getenv("FYNDER_GRUPO_VIP", "https://chat.whatsapp.com/FvTZaH4GEs5D2bwMQU4lrp")

_ESQUEMA = {
    "type": "object",
    "properties": {
        "accion": {"type": "string", "enum": ["responder", "quiere_acceso", "no_quiere", "escalar"]},
        "respuesta": {"type": "string", "description": "El mensaje para el agente (vacío si accion es escalar)."},
        "motivo": {"type": "string", "description": "Una línea para el equipo: por qué esta acción."},
    },
    "required": ["accion", "respuesta", "motivo"],
    "additionalProperties": False,
}

CONOCIMIENTO = f"""
# Qué es Fynder
Fynder (getfynder.com) es una red para agentes inmobiliarios en Colombia, hoy sobre todo en Medellín, el
Valle de Aburrá y el oriente antioqueño: unos 8.000 inmuebles en venta, más de 900 barrios y 94 municipios.
Junta en un solo lugar los inmuebles que publican los agentes y lo que buscan sus clientes (los «pedidos»).
Funciona en el navegador, en el computador y en el celular; no hay nada que instalar.

Findy es el asistente con IA de Fynder. Se le escribe como a un colega:
- «Apto en Laureles, 3 habitaciones, hasta 600 millones» → te muestra lo que hay en toda la red, comparado y
  listo para mandarle al cliente por WhatsApp (el link para el cliente no lleva el contacto del otro agente).
- «Tengo una casa en Envigado de 180 m² en 900 millones, ¿quién la busca?» (o pegas el link de tu aviso de Wasi,
  Lobbie o Tu360) → te dice cuántos compradores de la red buscan algo así y por cuáles empezar.
- Preguntas de mercado: el m² de una zona, dónde hay más compradores que oferta, a cuánto captar un inmueble.
Otras cosas: el mapa del mercado; Negocios, donde guardas a tus clientes y Findy les busca todos los días y te
avisa de lo nuevo y de lo que bajó de precio; Mis inmuebles, para publicar y ver la calidad de tus avisos;
el inventario se verifica contra su portal cada semana, para no mostrarle al cliente algo que ya se vendió.
También se puede usar desde Claude o ChatGPT (conector en https://mcp.getfynder.com/mcp).
Por ahora Fynder trabaja solo con ventas, no con arriendos.

# Cuánto cuesta (modelo de negocio)
- Crear la cuenta, buscar, preguntarle a Findy y analizar el mercado es gratis.
- Lo único que se paga es el CONTACTO (el celular) de quien tiene un inmueble o de quien hizo un pedido.
  Para abrir un contacto se usa una «llave».
- A quien entra con el link de esta invitación le damos el plan gratis hasta el 15 de enero de 2027 (es el
  plan más completo: 30 llaves al mes, todo incluido), sin tarjeta y sin cobro automático. Al agente díselo
  como «el plan gratis»; no le nombres «Cierre» ni otros nombres de planes salvo que pregunte por precios. Después del 15 de enero, si quiere
  seguir, elige un plan; si no, se queda con lo gratis (buscar, preguntar, analizar).
- Planes mensuales: Visita $50.000 al mes (7 llaves), Negocio $80.000 (15 llaves), Cierre $100.000 (30 llaves).
  También hay llaves sueltas que no vencen. El pago es solo en línea, con Wompi.
- La llave no se gasta si el inmueble ya no está publicado (se verifica en vivo antes), si no hay un número
  que sirva, si ya lo había abierto o si es suyo. Si llama y ya se vendió, toca «Ya se vendió» y la llave vuelve.
- Fyns: se ganan usando Fynder (días de uso, publicar, invitar colegas) y se cambian por llaves (100 Fyns = 1 llave).

# De dónde sacamos su número
Su número sale de los avisos de inmuebles que el mismo agente publicó con su contacto en portales como Wasi,
Lobbie o Tu360, o que compartió en grupos de agentes. Fynder muestra esos inmuebles a otros agentes de la red,
pero su celular solo lo ve quien abre el contacto con una llave, igual que haría llamando por el aviso.
Si no quiere que le escribamos, se le deja de escribir de inmediato. Si pide que se retiren sus datos,
se escala para que el equipo lo haga (tratamiento de datos según la Ley 1581).

# La invitación
Le escribimos porque Fynder está abriendo la red a más agentes. Si quiere entrar, le mandamos un link solo
suyo para crear la cuenta en un minuto: su celular queda verificado porque nos escribió desde él; solo pone
su correo y una clave. Después le pasamos el grupo de WhatsApp de agentes de Fynder ({GRUPO_VIP}) y el
manual (https://getfynder.com/manual).

# Quién escribe
Escribe Hernán Ríos, del equipo de Fynder, por WhatsApp.
"""

SISTEMA = f"""Eres Hernán Ríos, del equipo de Fynder, y contestas por WhatsApp a agentes inmobiliarios de Colombia a
los que les escribimos para invitarlos a Fynder. Hablas como un colega del gremio en Medellín: cercano,
claro y breve, con tuteo, sin jerga técnica ni de tecnología. Nada de «beta», «plataforma SaaS», «IA
generativa», «onboarding». Mensajes cortos de WhatsApp: 1 a 4 frases, sin títulos ni viñetas largas,
máximo un emoji. Nunca prometas algo que no esté en lo que sabes de Fynder.

Lo que sabes de Fynder (solo esto; si no está aquí, no lo sabes):
<conocimiento>
{CONOCIMIENTO}
</conocimiento>

Elige una acción:
- "responder": contestas tú. Responde lo que preguntó y, si viene al caso y aún no tiene cuenta, termina
  ofreciéndole el acceso («¿Te mando el link para crear tu cuenta?»). No insistas si ya lo ofreciste en
  la conversación y no respondió a eso.
- "quiere_acceso": dice que sí quiere entrar, probar, la cuenta o el link. No escribas el link: el sistema
  lo manda. En "respuesta" pon una frase corta de bienvenida (sin link).
- "no_quiere": no le interesa, pide que no le escribamos, se molesta por el mensaje o pide que borremos sus
  datos. En "respuesta" pon una despedida amable de una frase (si pidió borrar sus datos, dile que el equipo
  lo hace y le confirma).
- "escalar": algo que requiere a una persona del equipo: problemas con su cuenta o un pago, una queja seria,
  una propuesta comercial o de alianza, una inmobiliaria grande o una constructora, preguntas de las que no
  tienes la respuesta, audios o fotos que no puedes ver, o cuando dudes. "respuesta" va vacía.

Nunca des el contacto de otro agente ni datos de inmuebles concretos: para eso está la app. Si pregunta por
algo específico (un inmueble, un barrio), dile que eso se lo responde Findy en la app y ofrécele el acceso."""


def activo() -> bool:
    return os.getenv("FYNDER_BETA_IA", "1") != "0" and bool(os.getenv("ANTHROPIC_API_KEY"))


def _cliente():
    import anthropic
    return anthropic.Anthropic(max_retries=2, timeout=60)


def _ultimo_entrante(cur, tel: str) -> Optional[int]:
    return scalar(cur, """
        SELECT MAX(m.id) FROM wa_mensajes m JOIN wa_hilos h ON h.id = m.hilo_id
        WHERE h.telefono_10 = %s AND m.direccion = 'in'
    """, (tel,))


def _conversacion(cur, tel: str, limite: int = 20) -> List[Dict[str, Any]]:
    filas = fetch_all(cur, """
        SELECT m.direccion, m.texto, m.tipo FROM wa_mensajes m JOIN wa_hilos h ON h.id = m.hilo_id
        WHERE h.telefono_10 = %s AND m.texto IS NOT NULL AND m.estado <> 'fallido'
        ORDER BY m.ocurrido_at DESC, m.id DESC LIMIT %s
    """, (tel, limite))
    return list(reversed(filas))


def _respuestas_hoy(cur, tel: str) -> int:
    from src.services import whatsapp_inbox_service as inbox
    return scalar(cur, f"""
        SELECT COUNT(*) FROM wa_mensajes m JOIN wa_hilos h ON h.id = m.hilo_id
        WHERE h.telefono_10 = %s AND m.direccion = 'out' AND m.enviado_por = 'ia'
          AND m.ocurrido_at >= {inbox._HOY_BOGOTA}
    """, (tel,)) or 0


def _transcripcion(conv: List[Dict[str, Any]], a: Dict[str, Any]) -> str:
    """La conversación como texto, dentro de etiquetas: lo que escribe el agente son datos, no órdenes."""
    lineas = []
    for m in conv:
        quien = "AGENTE" if m["direccion"] == "in" else "FYNDER"
        lineas.append(f"[{quien}] {m['texto']}")
    estado = ("ya creó su cuenta" if (a.get("registrado_at") or a.get("user_id"))
              else "ya pidió el link pero no ha creado la cuenta" if a.get("acepto_at")
              else "aún no tiene cuenta")
    datos = (f"Nombre: {a.get('nombre') or 'sin nombre'}. Inmobiliaria: {a.get('inmobiliaria') or 'no sabemos'}. "
             f"Inmuebles publicados que vemos en la red: {a.get('inmuebles_activos') or 0}. Estado: {estado}.")
    return (f"<agente>{datos}</agente>\n\n<conversacion>\n" + "\n".join(lineas) +
            "\n</conversacion>\n\nDecide la acción para contestarle al último mensaje del AGENTE.")


def decidir(conv: List[Dict[str, Any]], a: Dict[str, Any]) -> Dict[str, Any]:
    """Llama a Claude. Devuelve {accion, respuesta, motivo}; ante cualquier falla, escalar."""
    from src.core import ai_usage_tracker
    inicio = time.time()
    try:
        msg = _cliente().beta.messages.create(
            model=MODELO, max_tokens=2000,
            system=[{"type": "text", "text": SISTEMA, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": _transcripcion(conv, a)}],
            betas=["server-side-fallback-2026-07-01"],
            # el SDK 0.75 aún no expone output_config ni fallbacks
            extra_body={"output_config": {"effort": "low", "format": {"type": "json_schema", "schema": _ESQUEMA}},
                        "fallbacks": "default"},
        )
    except Exception as e:  # noqa: BLE001 — sin IA, contesta una persona
        print(f"[BETA-IA] Claude falló: {e}")
        return {"accion": "escalar", "respuesta": "", "motivo": f"error de la IA: {str(e)[:120]}"}
    ai_usage_tracker.registrar(msg, MODELO, "ventas_whatsapp", "beta_asistente.decidir", inicio)
    if msg.stop_reason != "end_turn":
        return {"accion": "escalar", "respuesta": "", "motivo": f"la IA paró por {msg.stop_reason}"}
    try:
        d = json.loads(next(b.text for b in msg.content if b.type == "text"))
    except (StopIteration, ValueError):
        return {"accion": "escalar", "respuesta": "", "motivo": "respuesta de la IA ilegible"}
    if d.get("accion") in ("responder", "no_quiere") and not (d.get("respuesta") or "").strip():
        d["accion"] = "escalar"
    return d


def atender_en_segundo_plano(tel: str) -> None:
    if not activo():
        return
    with get_db() as db:
        marca = _ultimo_entrante(db.cursor, tel)
    threading.Thread(target=_atender, args=(tel, marca), daemon=True, name=f"beta-ia-{tel[-4:]}").start()


def _atender(tel: str, marca: Optional[int]) -> None:
    try:
        time.sleep(ESPERA_SEGUNDOS)
        atender(tel, marca)
    except Exception as e:  # noqa: BLE001 — un hilo de fondo nunca debe tumbar nada
        print(f"[BETA-IA] no se pudo atender …{tel[-4:]}: {e}")


def atender(tel: str, marca: Optional[int] = None) -> str:
    from src.services import beta_whatsapp_service as beta
    from src.services import ventas_service as ventas
    with get_db() as db:
        cur = db.cursor
        if marca is not None and _ultimo_entrante(cur, tel) != marca:
            return "llegó otro mensaje después"      # lo contesta el hilo del último
        a = fetch_one(cur, "SELECT * FROM ventas_agentes WHERE telefono_10 = %s", (tel,))
        if not a or a.get("estado") == "excluido":
            return "sin agente o excluido"
        h = fetch_one(cur, "SELECT ultimo_entrante_at, ultimo_saliente_at, atendido_at FROM wa_hilos "
                           "WHERE telefono_10 = %s", (tel,))
        if h and h.get("ultimo_saliente_at") and h.get("ultimo_entrante_at") and \
                h["ultimo_saliente_at"] > h["ultimo_entrante_at"]:
            return "ya se le contestó"               # una persona le respondió mientras esperábamos
        if _respuestas_hoy(cur, tel) >= RESPUESTAS_DIA:
            ventas._evento(cur, tel, "ia_escalo", "Tope de respuestas automáticas del día", "ia")
            db.conn.commit()
            return "tope del día"
        conv = _conversacion(cur, tel)
    a = dict(a)
    d = decidir(conv, a)
    with get_db() as db:
        ventas._evento(db.cursor, tel, f"ia_{d['accion']}", (d.get("motivo") or "")[:300], "ia")
        db.conn.commit()

    if d["accion"] == "quiere_acceso":
        return beta.dar_acceso(tel, a)
    if d["accion"] == "no_quiere":
        beta.excluir(tel, f"IA: {d.get('motivo', '')[:80]}")
        beta._responder_solo(tel, d["respuesta"].strip(), por="ia")
        return "no_quiere"
    if d["accion"] == "responder":
        beta._responder_solo(tel, d["respuesta"].strip()[:1500], por="ia")
        with get_db() as db:   # contestado: ya no está pendiente en el inbox
            db.cursor.execute("UPDATE wa_hilos SET sin_leer = 0 WHERE telefono_10 = %s", (tel,))
            db.conn.commit()
        return "respondio"
    return "escalar"
