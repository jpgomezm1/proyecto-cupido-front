#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
API Blueprint para Conversaciones de Búsqueda
Sistema de conversaciones persistentes tipo ChatGPT
"""

from flask import Blueprint, g, request, jsonify
from datetime import datetime
import traceback
import json
import re

from src.db.database import DatabaseManager
from src.core.search_agent import PropertySearchAgent
from src.services import busqueda as busqueda_v3
from src.core.search_context import merge_criteria, generate_conversation_name
from src.core.search_config import normalizar_texto_busqueda
from src.api.chat_auth import require_chat_auth, get_current_user
from src.api.access import sin_contacto, uso_justo
from src.services import compradores_service as compradores
from src.services import findy_intencion, findy_ui

# v2.4: Nuevos módulos para sistema de fases
from src.core.search_state import (
    SearchPhase,
    build_priority_options,
    parse_priority_response,
    apply_priority_weights,
    create_search_state,
    should_ask_priority,
    format_priority_question
)
from src.core.area_validator import (
    validate_area_vs_type,
    apply_area_correction,
    parse_area_validation_response,
    format_area_validation_question
)

conversations_bp = Blueprint('conversations', __name__, url_prefix='/api/conversations')

# Instancia del agente de búsqueda (lazy init)
_search_agent = None


def _cliente_propio(db, user_id, cliente_id) -> bool:
    try:
        db.cursor.execute("SELECT 1 FROM clientes_agente WHERE id = %s AND user_id = %s", (int(cliente_id), user_id))
        return db.cursor.fetchone() is not None
    except (TypeError, ValueError):
        return False


def _con_clientes(db, conversaciones):
    """Agrega `cliente: {id, nombre} | None` a cada conversación (sin la migración 052, None)."""
    for c in conversaciones:
        c['cliente'] = None
    ids = [c['id'] for c in conversaciones if c.get('id')]
    if not ids:
        return
    try:
        db.cursor.execute("""
            SELECT cb.id, cl.id AS cliente_id, cl.nombre AS cliente_nombre
            FROM conversaciones_busqueda cb JOIN clientes_agente cl ON cl.id = cb.cliente_id
            WHERE cb.id = ANY(%s)
        """, (ids,))
        por_conv = {r['id']: {'id': r['cliente_id'], 'nombre': r['cliente_nombre']} for r in db.cursor.fetchall()}
    except Exception:  # noqa: BLE001
        db.conn.rollback()
        return
    for c in conversaciones:
        c['cliente'] = por_conv.get(c.get('id'))


_CLIENTE_MENCIONADO = re.compile(
    r"\bpara (?:mi |la |el )?(?:cliente|clienta)\s+([A-ZÁÉÍÓÚÑ][\wáéíóúñü]+(?:\s+[A-ZÁÉÍÓÚÑ][\wáéíóúñü]+){0,2})")


def _ligar_cliente_mencionado(db, conversation_id, user_id, texto):
    """«…para mi cliente Angela Bravo»: si la conversación no tiene cliente y el agente tiene uno activo
    con ese nombre, la liga a él. Devuelve {id, nombre, perfil} o None. Nunca crea clientes."""
    m = _CLIENTE_MENCIONADO.search(texto or "")
    if not m:
        return None
    try:
        db.cursor.execute("SELECT cliente_id FROM conversaciones_busqueda WHERE id = %s AND user_id = %s",
                          (conversation_id, user_id))
        fila = db.cursor.fetchone()
        if not fila or fila['cliente_id']:
            return None
        nombre = " ".join(m.group(1).split())
        db.cursor.execute("""
            SELECT id, nombre, perfil FROM clientes_agente
            WHERE user_id = %s AND estado = 'activo'
              AND (lower(nombre) = lower(%s) OR lower(nombre) LIKE lower(%s) || ' %%')
            ORDER BY (lower(nombre) = lower(%s)) DESC, updated_at DESC LIMIT 2
        """, (user_id, nombre, nombre, nombre))
        filas = db.cursor.fetchall()
        if not filas or (len(filas) > 1 and filas[0]['nombre'].lower() != nombre.lower()):
            return None   # nadie o ambiguo (dos «Angela»): mejor no adivinar
        c = filas[0]
        db.cursor.execute("UPDATE conversaciones_busqueda SET cliente_id = %s, fecha_actualizacion = NOW() WHERE id = %s",
                          (c['id'], conversation_id))
        return {'id': c['id'], 'nombre': c['nombre'], 'perfil': c['perfil'] or None}
    except Exception as e:  # noqa: BLE001 — si falla, se busca como siempre
        print(f"⚠️ [CLIENTE-MENCIONADO] {e}")
        db.conn.rollback()
        return None


def _perfil_del_cliente(db, conversation_id):
    """El perfil del cliente de la conversación: el punto de partida de su primera búsqueda."""
    try:
        db.cursor.execute("""
            SELECT cl.perfil FROM conversaciones_busqueda cb
            JOIN clientes_agente cl ON cl.id = cb.cliente_id WHERE cb.id = %s
        """, (conversation_id,))
        row = db.cursor.fetchone()
        return (row['perfil'] or None) if row else None
    except Exception:  # noqa: BLE001
        db.conn.rollback()
        return None


def get_search_agent():
    """Obtiene o crea la instancia del agente de búsqueda"""
    global _search_agent
    if _search_agent is None:
        _search_agent = PropertySearchAgent()
    return _search_agent


@conversations_bp.route('', methods=['GET'])
@require_chat_auth
def list_conversations():
    """
    Lista todas las conversaciones activas del usuario autenticado

    Query params:
    - limit: int (default 50)
    - offset: int (default 0)

    Returns:
    {
        "success": true,
        "data": [
            {
                "id": 1,
                "nombre": "Apto Laureles $500M",
                "total_mensajes": 5,
                "fecha_creacion": "2024-12-20T10:30:00",
                "fecha_actualizacion": "2024-12-20T11:45:00",
                "tiempo_relativo": "Hace 30 min"
            }
        ],
        "total": 10
    }
    """
    try:
        limit = request.args.get('limit', 50, type=int)
        offset = request.args.get('offset', 0, type=int)
        user_id = request.chat_user['id']

        with DatabaseManager() as db:
            # Obtener conversaciones activas del usuario
            query = """
                SELECT
                    id,
                    nombre,
                    total_mensajes,
                    total_propiedades_mostradas,
                    fecha_creacion,
                    fecha_actualizacion,
                    CASE
                        WHEN fecha_actualizacion > NOW() - INTERVAL '1 hour'
                            THEN 'Hace ' || EXTRACT(MINUTE FROM NOW() - fecha_actualizacion)::INTEGER || ' min'
                        WHEN fecha_actualizacion > NOW() - INTERVAL '24 hours'
                            THEN 'Hace ' || EXTRACT(HOUR FROM NOW() - fecha_actualizacion)::INTEGER || ' horas'
                        ELSE TO_CHAR(fecha_actualizacion, 'DD Mon')
                    END as tiempo_relativo
                FROM conversaciones_busqueda
                WHERE activa = TRUE AND user_id = %s
                ORDER BY fecha_actualizacion DESC
                LIMIT %s OFFSET %s
            """
            db.cursor.execute(query, (user_id, limit, offset))
            rows = db.cursor.fetchall()

            conversations = []
            for row in rows:
                if isinstance(row, dict):
                    conv = dict(row)
                else:
                    conv = {
                        'id': row[0],
                        'nombre': row[1],
                        'total_mensajes': row[2],
                        'total_propiedades_mostradas': row[3],
                        'fecha_creacion': row[4].isoformat() if row[4] else None,
                        'fecha_actualizacion': row[5].isoformat() if row[5] else None,
                        'tiempo_relativo': row[6]
                    }
                conversations.append(conv)

            _con_clientes(db, conversations)

            # Obtener total del usuario
            db.cursor.execute(
                "SELECT COUNT(*) as count FROM conversaciones_busqueda WHERE activa = TRUE AND user_id = %s",
                (user_id,)
            )
            total = db.cursor.fetchone()['count']

            return jsonify({
                'success': True,
                'data': conversations,
                'total': total
            })

    except Exception as e:
        print(f"Error listando conversaciones: {e}")
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@conversations_bp.route('', methods=['POST'])
@require_chat_auth
def create_conversation():
    """
    Crea una nueva conversación para el usuario autenticado

    Body JSON (opcional):
    {
        "nombre": "Mi búsqueda"
    }

    Returns:
    {
        "success": true,
        "data": {
            "id": 1,
            "nombre": "Nueva Conversación",
            "fecha_creacion": "2024-12-20T10:30:00"
        }
    }
    """
    try:
        data = request.get_json() or {}
        nombre = data.get('nombre', 'Nueva Conversación')
        user_id = request.chat_user['id']
        cliente_id = data.get('cliente_id')

        with DatabaseManager() as db:
            if cliente_id and not _cliente_propio(db, user_id, cliente_id):
                return jsonify({'success': False, 'error': 'Ese cliente no existe'}), 404
            if cliente_id:
                db.cursor.execute("""
                    INSERT INTO conversaciones_busqueda (nombre, user_id, cliente_id)
                    VALUES (%s, %s, %s)
                    RETURNING id, nombre, fecha_creacion
                """, (nombre, user_id, int(cliente_id)))
            else:
                db.cursor.execute("""
                    INSERT INTO conversaciones_busqueda (nombre, user_id)
                    VALUES (%s, %s)
                    RETURNING id, nombre, fecha_creacion
                """, (nombre, user_id))
            row = db.cursor.fetchone()

            # Registrar en log de uso
            db.cursor.execute(
                """INSERT INTO chat_usage_log (user_id, accion, conversacion_id, detalles)
                   VALUES (%s, 'conversation_create', %s, '{}')""",
                (user_id, row['id'] if isinstance(row, dict) else row[0])
            )

            db.conn.commit()

            if isinstance(row, dict):
                conversation = dict(row)
                if 'fecha_creacion' in conversation and conversation['fecha_creacion']:
                    conversation['fecha_creacion'] = conversation['fecha_creacion'].isoformat()
            else:
                conversation = {
                    'id': row[0],
                    'nombre': row[1],
                    'fecha_creacion': row[2].isoformat() if row[2] else None
                }

            _con_clientes(db, [conversation])
            return jsonify({
                'success': True,
                'data': conversation
            }), 201

    except Exception as e:
        print(f"Error creando conversación: {e}")
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@conversations_bp.route('/<int:conversation_id>', methods=['GET'])
@require_chat_auth
def get_conversation(conversation_id):
    """
    Obtiene una conversación con todos sus mensajes

    Returns:
    {
        "success": true,
        "data": {
            "id": 1,
            "nombre": "Apto Laureles $500M",
            "criterios_acumulados": {...},
            "mensajes": [
                {
                    "id": 1,
                    "role": "user",
                    "content": "Busco apartamento...",
                    "fecha_creacion": "2024-12-20T10:30:00"
                },
                {
                    "id": 2,
                    "role": "assistant",
                    "content": "Encontré 5 propiedades...",
                    "search_response": {...},
                    "fecha_creacion": "2024-12-20T10:30:05"
                }
            ]
        }
    }
    """
    try:
        user_id = request.chat_user['id']

        with DatabaseManager() as db:
            # Obtener conversación (solo si pertenece al usuario)
            query_conv = """
                SELECT id, nombre, criterios_acumulados, total_mensajes,
                       fecha_creacion, fecha_actualizacion
                FROM conversaciones_busqueda
                WHERE id = %s AND activa = TRUE AND user_id = %s
            """
            db.cursor.execute(query_conv, (conversation_id, user_id))
            conv_row = db.cursor.fetchone()

            if not conv_row:
                return jsonify({
                    'success': False,
                    'error': 'Conversación no encontrada'
                }), 404

            if isinstance(conv_row, dict):
                conversation = dict(conv_row)
                if 'fecha_creacion' in conversation and conversation['fecha_creacion']:
                    conversation['fecha_creacion'] = conversation['fecha_creacion'].isoformat()
                if 'fecha_actualizacion' in conversation and conversation['fecha_actualizacion']:
                    conversation['fecha_actualizacion'] = conversation['fecha_actualizacion'].isoformat()
            else:
                conversation = {
                    'id': conv_row[0],
                    'nombre': conv_row[1],
                    'criterios_acumulados': conv_row[2] or {},
                    'total_mensajes': conv_row[3],
                    'fecha_creacion': conv_row[4].isoformat() if conv_row[4] else None,
                    'fecha_actualizacion': conv_row[5].isoformat() if conv_row[5] else None
                }

            _con_clientes(db, [conversation])

            # Obtener mensajes
            query_msgs = """
                SELECT id, role, content, criterios_mensaje, criterios_acumulados,
                       propiedades_ids, total_resultados, tiempo_respuesta_ms,
                       search_response, fecha_creacion
                FROM mensajes_conversacion
                WHERE conversacion_id = %s
                ORDER BY fecha_creacion ASC
            """
            db.cursor.execute(query_msgs, (conversation_id,))
            msg_rows = db.cursor.fetchall()

            mensajes = []
            for row in msg_rows:
                if isinstance(row, dict):
                    msg = dict(row)
                    if 'fecha_creacion' in msg and msg['fecha_creacion']:
                        msg['fecha_creacion'] = msg['fecha_creacion'].isoformat()
                    # v2.4: Extract options from search_response for interactive messages
                    if msg.get('search_response'):
                        sr = msg['search_response']
                        if isinstance(sr, str):
                            sr = json.loads(sr)
                        if sr.get('options'):
                            msg['options'] = sr['options']
                        if sr.get('awaiting_response'):
                            msg['awaiting_response'] = sr['awaiting_response']
                        if sr.get('response_type'):
                            msg['response_type'] = sr['response_type']
                else:
                    search_response = row[8]
                    msg = {
                        'id': row[0],
                        'role': row[1],
                        'content': row[2],
                        'criterios_mensaje': row[3],
                        'criterios_acumulados': row[4],
                        'propiedades_ids': row[5],
                        'total_resultados': row[6],
                        'tiempo_respuesta_ms': row[7],
                        'search_response': search_response,
                        'fecha_creacion': row[9].isoformat() if row[9] else None
                    }
                    # v2.4: Extract options from search_response for interactive messages
                    if search_response:
                        sr = search_response
                        if isinstance(sr, str):
                            sr = json.loads(sr)
                        if sr.get('options'):
                            msg['options'] = sr['options']
                        if sr.get('awaiting_response'):
                            msg['awaiting_response'] = sr['awaiting_response']
                        if sr.get('response_type'):
                            msg['response_type'] = sr['response_type']
                mensajes.append(msg)

            _con_votos(db, request.chat_user['id'], mensajes)
            # Los resultados guardados pueden traer contactos (filas viejas).
            conversation['mensajes'] = sin_contacto(mensajes)

            return jsonify({
                'success': True,
                'data': conversation
            })

    except Exception as e:
        print(f"Error obteniendo conversación: {e}")
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


MOTIVOS_VOTO = ('no_entendio', 'resultados', 'faltan_datos', 'lento', 'otro')


def _con_votos(db, user_id, mensajes):
    """El 👍/👎 que el agente le dio a cada respuesta (migración 081). Sin la tabla, sigue sin votos."""
    ids = [m['id'] for m in mensajes if m.get('role') == 'assistant' and m.get('id')]
    if not ids:
        return
    try:
        db.cursor.execute("SELECT mensaje_id, voto, motivo FROM findy_votos WHERE user_id = %s AND mensaje_id = ANY(%s)",
                          (user_id, ids))
        votos = {f['mensaje_id']: f for f in db.cursor.fetchall()}
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ [VOTOS] {e}")
        db.conn.rollback()
        return
    for m in mensajes:
        v = votos.get(m.get('id'))
        if v:
            m['voto'] = {'voto': v['voto'], 'motivo': v['motivo']}


@conversations_bp.route('/mensajes/<int:mensaje_id>/voto', methods=['POST'])
@require_chat_auth
def votar_respuesta(mensaje_id):
    """👍/👎 a una respuesta de Findy. Body: {voto: 1|-1, motivo?, comentario?}. Solo en sus conversaciones."""
    d = request.get_json(silent=True) or {}
    try:
        voto = int(d.get('voto'))
    except (TypeError, ValueError):
        voto = 0
    if voto not in (1, -1):
        return jsonify({'success': False, 'error': 'El voto es 1 o -1'}), 400
    motivo = d.get('motivo') if d.get('motivo') in MOTIVOS_VOTO else None
    comentario = (str(d.get('comentario') or '').strip()[:1000]) or None
    user_id = request.chat_user['id']
    try:
        with DatabaseManager() as db:
            db.cursor.execute("""
                SELECT 1 FROM mensajes_conversacion m JOIN conversaciones_busqueda c ON c.id = m.conversacion_id
                WHERE m.id = %s AND m.role = 'assistant' AND c.user_id = %s
            """, (mensaje_id, user_id))
            if not db.cursor.fetchone():
                return jsonify({'success': False, 'error': 'Mensaje no encontrado'}), 404
            db.cursor.execute("""
                INSERT INTO findy_votos (mensaje_id, user_id, voto, motivo, comentario)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (mensaje_id, user_id) DO UPDATE
                   SET voto = EXCLUDED.voto, motivo = EXCLUDED.motivo,
                       comentario = COALESCE(EXCLUDED.comentario, findy_votos.comentario), updated_at = NOW()
            """, (mensaje_id, user_id, voto, motivo, comentario))
            db.conn.commit()
        return jsonify({'success': True, 'data': {'voto': voto, 'motivo': motivo}})
    except Exception as e:
        print(f"Error guardando voto: {e}")
        traceback.print_exc()
        return jsonify({'success': False, 'error': 'No se pudo guardar'}), 500


@conversations_bp.route('/public/<string:token>', methods=['GET'])
def get_public_conversation(token):
    """
    Conversación compartida (sin autenticación, solo lectura). Exige un link
    FIRMADO (share_service, kind "chat"): antes bastaba el id consecutivo y
    cualquiera podía recorrer las búsquedas de todos los agentes.
    """
    from src.services.share_service import ShareError, verify_token
    if token.isdigit():
        return jsonify({'success': False, 'error': 'Este link ya no es válido. Pídele uno nuevo a tu asesor.'}), 410
    try:
        payload = verify_token(token)
    except ShareError as e:
        return jsonify({'success': False, 'error': str(e)}), 404
    if payload.get('k') != 'chat' or not payload.get('ids'):
        return jsonify({'success': False, 'error': 'Link inválido'}), 404
    return conversacion_lectura(int(payload['ids'][0]))


@conversations_bp.route('/<int:conversation_id>/compartir', methods=['POST'])
@require_chat_auth
def compartir_conversation(conversation_id):
    """Link firmado para compartir una conversación propia (solo lectura)."""
    from src.services.share_service import _frontend_base, make_token
    with DatabaseManager() as db:
        db.cursor.execute("SELECT user_id FROM conversaciones_busqueda WHERE id = %s", (conversation_id,))
        row = db.cursor.fetchone()
    dueno = (row.get('user_id') if isinstance(row, dict) else row[0]) if row else None
    if dueno != request.chat_user['id']:
        return jsonify({'success': False, 'error': 'Conversación no encontrada'}), 404
    token = make_token('chat', [conversation_id], agente_id=request.chat_user['id'])
    return jsonify({'success': True, 'data': {'token': token, 'link': f"{_frontend_base()}/compartir/chat/{token}"}})


def conversacion_lectura(conversation_id):
    """
    Obtiene una conversación en solo lectura (vista compartida y admin).

    Returns:
    {
        "success": true,
        "data": {
            "id": 1,
            "nombre": "Apto Laureles $500M",
            "criterios_acumulados": {...},
            "total_mensajes": 5,
            "mensajes": [...]
        }
    }
    """
    try:
        with DatabaseManager() as db:
            # Obtener conversación (incluyendo inactivas para links compartidos)
            query_conv = """
                SELECT id, nombre, criterios_acumulados, total_mensajes,
                       fecha_creacion, fecha_actualizacion, user_id
                FROM conversaciones_busqueda
                WHERE id = %s
            """
            db.cursor.execute(query_conv, (conversation_id,))
            conv_row = db.cursor.fetchone()

            if not conv_row:
                return jsonify({
                    'success': False,
                    'error': 'Conversación no encontrada'
                }), 404

            if isinstance(conv_row, dict):
                conversation = dict(conv_row)
                if 'fecha_creacion' in conversation and conversation['fecha_creacion']:
                    conversation['fecha_creacion'] = conversation['fecha_creacion'].isoformat()
                if 'fecha_actualizacion' in conversation and conversation['fecha_actualizacion']:
                    conversation['fecha_actualizacion'] = conversation['fecha_actualizacion'].isoformat()
            else:
                conversation = {
                    'id': conv_row[0],
                    'nombre': conv_row[1],
                    'criterios_acumulados': conv_row[2] or {},
                    'total_mensajes': conv_row[3],
                    'fecha_creacion': conv_row[4].isoformat() if conv_row[4] else None,
                    'fecha_actualizacion': conv_row[5].isoformat() if conv_row[5] else None,
                    'user_id': conv_row[6]
                }

            # Obtener mensajes
            query_msgs = """
                SELECT id, role, content, criterios_mensaje, criterios_acumulados,
                       propiedades_ids, total_resultados, tiempo_respuesta_ms,
                       search_response, fecha_creacion
                FROM mensajes_conversacion
                WHERE conversacion_id = %s
                ORDER BY fecha_creacion ASC
            """
            db.cursor.execute(query_msgs, (conversation_id,))
            msg_rows = db.cursor.fetchall()

            mensajes = []
            for row in msg_rows:
                if isinstance(row, dict):
                    msg = dict(row)
                    if 'fecha_creacion' in msg and msg['fecha_creacion']:
                        msg['fecha_creacion'] = msg['fecha_creacion'].isoformat()
                    # v2.4: Extract options from search_response for interactive messages
                    if msg.get('search_response'):
                        sr = msg['search_response']
                        if isinstance(sr, str):
                            sr = json.loads(sr)
                        if sr.get('options'):
                            msg['options'] = sr['options']
                        if sr.get('awaiting_response'):
                            msg['awaiting_response'] = sr['awaiting_response']
                        if sr.get('response_type'):
                            msg['response_type'] = sr['response_type']
                else:
                    search_response = row[8]
                    msg = {
                        'id': row[0],
                        'role': row[1],
                        'content': row[2],
                        'criterios_mensaje': row[3],
                        'criterios_acumulados': row[4],
                        'propiedades_ids': row[5],
                        'total_resultados': row[6],
                        'tiempo_respuesta_ms': row[7],
                        'search_response': search_response,
                        'fecha_creacion': row[9].isoformat() if row[9] else None
                    }
                    # v2.4: Extract options from search_response for interactive messages
                    if search_response:
                        sr = search_response
                        if isinstance(sr, str):
                            sr = json.loads(sr)
                        if sr.get('options'):
                            msg['options'] = sr['options']
                        if sr.get('awaiting_response'):
                            msg['awaiting_response'] = sr['awaiting_response']
                        if sr.get('response_type'):
                            msg['response_type'] = sr['response_type']
                mensajes.append(msg)

            # Los resultados guardados pueden traer contactos (filas viejas).
            conversation['mensajes'] = sin_contacto(mensajes)

            return jsonify({
                'success': True,
                'data': conversation
            })

    except Exception as e:
        print(f"Error obteniendo conversación (lectura): {e}")
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@conversations_bp.route('/<int:conversation_id>', methods=['PUT', 'PATCH'])
@require_chat_auth
def update_conversation(conversation_id):
    """
    Renombra la conversación o la liga a un cliente (PUT o PATCH; el front liga con PATCH).

    Body JSON:
    {
        "nombre": "Nuevo nombre"
    }
    """
    try:
        data = request.get_json()
        if not data or ('nombre' not in data and 'cliente_id' not in data):
            return jsonify({
                'success': False,
                'error': 'Se requiere el campo "nombre" o "cliente_id"'
            }), 400

        user_id = request.chat_user['id']

        if 'cliente_id' in data:
            cliente_id = data.get('cliente_id')
            with DatabaseManager() as db:
                if cliente_id and not _cliente_propio(db, user_id, cliente_id):
                    return jsonify({'success': False, 'error': 'Ese cliente no existe'}), 404
                db.cursor.execute("""
                    UPDATE conversaciones_busqueda SET cliente_id = %s, fecha_actualizacion = NOW()
                    WHERE id = %s AND activa = TRUE AND user_id = %s RETURNING id, nombre
                """, (int(cliente_id) if cliente_id else None, conversation_id, user_id))
                row = db.cursor.fetchone()
                db.conn.commit()
                if not row:
                    return jsonify({'success': False, 'error': 'Conversación no encontrada'}), 404
                conv = {'id': row['id'], 'nombre': row['nombre']}
                _con_clientes(db, [conv])
            if 'nombre' not in data:
                return jsonify({'success': True, 'data': conv})

        nombre = (data.get('nombre') or '').strip()
        if not nombre:
            return jsonify({
                'success': False,
                'error': 'El nombre no puede estar vacío'
            }), 400

        with DatabaseManager() as db:
            query = """
                UPDATE conversaciones_busqueda
                SET nombre = %s, fecha_actualizacion = NOW()
                WHERE id = %s AND activa = TRUE AND user_id = %s
                RETURNING id, nombre
            """
            db.cursor.execute(query, (nombre, conversation_id, user_id))
            row = db.cursor.fetchone()
            db.conn.commit()

            if not row:
                return jsonify({
                    'success': False,
                    'error': 'Conversación no encontrada'
                }), 404

            return jsonify({
                'success': True,
                'data': {
                    'id': row[0] if not isinstance(row, dict) else row['id'],
                    'nombre': row[1] if not isinstance(row, dict) else row['nombre']
                }
            })

    except Exception as e:
        print(f"Error actualizando conversación: {e}")
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@conversations_bp.route('/<int:conversation_id>', methods=['DELETE'])
@require_chat_auth
def delete_conversation(conversation_id):
    """
    Elimina una conversación (soft delete)
    """
    try:
        user_id = request.chat_user['id']

        with DatabaseManager() as db:
            query = """
                UPDATE conversaciones_busqueda
                SET activa = FALSE, fecha_actualizacion = NOW()
                WHERE id = %s AND activa = TRUE AND user_id = %s
                RETURNING id
            """
            db.cursor.execute(query, (conversation_id, user_id))
            row = db.cursor.fetchone()
            db.conn.commit()

            if not row:
                return jsonify({
                    'success': False,
                    'error': 'Conversación no encontrada'
                }), 404

            return jsonify({
                'success': True,
                'message': 'Conversación eliminada'
            })

    except Exception as e:
        print(f"Error eliminando conversación: {e}")
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@conversations_bp.route('/<int:conversation_id>/messages', methods=['POST'])
@require_chat_auth
@uso_justo
def send_message(conversation_id):
    """
    Envía un mensaje a la conversación y ejecuta búsqueda con contexto

    v2.4: Sistema de fases para preguntar prioridad y validar área

    Body JSON:
    {
        "content": "Busco apartamento en Laureles...",
        "modo": "propiedades" | "compradores"   (opcional)
    }

    modo "compradores" (o un link en el mensaje): búsqueda inversa — el agente
    da un inmueble y Findy devuelve los pedidos de compradores que encajan.

    Returns:
    {
        "success": true,
        "data": {
            "user_message": {...},
            "assistant_message": {...}
        }
    }
    """
    try:
        data = request.get_json()
        if not data or 'content' not in data:
            return jsonify({
                'success': False,
                'error': 'Se requiere el campo "content"'
            }), 400

        content = data['content'].strip()
        if not content:
            return jsonify({
                'success': False,
                'error': 'El mensaje no puede estar vacío'
            }), 400

        user_id = request.chat_user['id']

        with DatabaseManager() as db:
            # Verificar que la conversación existe y pertenece al usuario
            db.cursor.execute(
                """SELECT id, nombre, criterios_acumulados, total_mensajes
                   FROM conversaciones_busqueda
                   WHERE id = %s AND activa = TRUE AND user_id = %s""",
                (conversation_id, user_id)
            )
            conv_row = db.cursor.fetchone()

            if not conv_row:
                return jsonify({
                    'success': False,
                    'error': 'Conversación no encontrada'
                }), 404

            if isinstance(conv_row, dict):
                prev_criteria = conv_row.get('criterios_acumulados') or {}
                conv_nombre = conv_row.get('nombre', 'Nueva Conversación')
                total_mensajes = conv_row.get('total_mensajes', 0)
            else:
                prev_criteria = conv_row[2] or {}
                conv_nombre = conv_row[1]
                total_mensajes = conv_row[3] or 0

            # =================================================================
            # v2.7: FALLBACK - Recuperar criterios del último mensaje si están vacíos
            # Esto puede ocurrir si criterios_acumulados es NULL en la BD
            # =================================================================
            if (not prev_criteria or prev_criteria == {}) and total_mensajes > 0:
                print(f"⚠️ v2.7: criterios_acumulados vacío, intentando recuperar del último mensaje")
                db.cursor.execute(
                    """SELECT search_response
                       FROM mensajes_conversacion
                       WHERE conversacion_id = %s AND role = 'assistant'
                       AND search_response IS NOT NULL
                       ORDER BY fecha_creacion DESC LIMIT 1""",
                    (conversation_id,)
                )
                last_msg = db.cursor.fetchone()
                if last_msg:
                    last_search_response = last_msg[0] if not isinstance(last_msg, dict) else last_msg.get('search_response')
                    if last_search_response:
                        try:
                            search_resp = last_search_response if isinstance(last_search_response, dict) else json.loads(last_search_response)
                            prev_criteria = search_resp.get('criteria', {})
                            print(f"✅ v2.7: Recuperados criterios del último mensaje: {list(prev_criteria.keys())}")
                        except (json.JSONDecodeError, TypeError) as e:
                            print(f"⚠️ v2.7: Error al parsear search_response: {e}")

            # v2.12: Logging de refinamiento
            is_refinement = total_mensajes > 0 and bool(prev_criteria)
            if is_refinement:
                _prev_summary = {
                    'tipo': prev_criteria.get('tipo_propiedad'),
                    'ubicaciones': prev_criteria.get('ubicaciones'),
                    'precio_max': prev_criteria.get('precio_max'),
                    'precio_min': prev_criteria.get('precio_min'),
                    'habitaciones': f"{prev_criteria.get('habitaciones_min', '?')}-{prev_criteria.get('habitaciones_max', '?')}",
                    'area': f"{prev_criteria.get('area_min', '?')}-{prev_criteria.get('area_max', '?')}",
                    'amenidades': prev_criteria.get('amenidades_requeridas'),
                }
                print(f"\n{'='*80}")
                print(f"🔁 [REFINEMENT] Mensaje #{total_mensajes + 1} en conversación {conversation_id}")
                print(f"🔁 [REFINEMENT] Mensaje del usuario: \"{content}\"")
                print(f"🔁 [REFINEMENT] Criterios previos cargados de DB:")
                for k, v in _prev_summary.items():
                    if v and v != '?-?':
                        print(f"   📌 {k}: {v}")
                print(f"{'='*80}")
            else:
                print(f"\n{'='*80}")
                print(f"🆕 [NEW-SEARCH] Primera búsqueda en conversación {conversation_id}")
                print(f"🆕 [NEW-SEARCH] Query: \"{content}\"")
                print(f"{'='*80}")

            # Guardar mensaje del usuario
            db.cursor.execute(
                """INSERT INTO mensajes_conversacion
                   (conversacion_id, role, content)
                   VALUES (%s, 'user', %s)
                   RETURNING id, fecha_creacion""",
                (conversation_id, content)
            )
            user_msg_row = db.cursor.fetchone()
            # Se guarda YA (no al final con la respuesta): la búsqueda tarda ~20 s y si el
            # agente se va a WhatsApp y el celular recarga la página, la conversación tiene
            # que mostrar su pregunta y "Findy sigue buscando" en vez de quedar en blanco.
            db.conn.commit()

            if isinstance(user_msg_row, dict):
                user_message = {
                    'id': user_msg_row['id'],
                    'role': 'user',
                    'content': content,
                    'fecha_creacion': user_msg_row['fecha_creacion'].isoformat()
                }
            else:
                user_message = {
                    'id': user_msg_row[0],
                    'role': 'user',
                    'content': content,
                    'fecha_creacion': user_msg_row[1].isoformat() if user_msg_row[1] else None
                }

            # =================================================================
            # Búsqueda inversa: "tengo este inmueble, ¿quién lo busca?"
            # =================================================================
            # Una sola barra: sin modo, Findy decide (reglas → modo anterior → Haiku). Un modo
            # explícito (las opciones, «Cambiar a…») se respeta.
            modo = str(data.get('modo') or '').strip().lower()
            if modo in ('propiedades', 'compradores', 'analisis'):
                razon_modo = 'elegido'
            else:
                modo, razon_modo = findy_intencion.clasificar(content, _modo_previo(db, conversation_id))
            g.findy_intencion = {'modo': modo, 'razon': razon_modo}
            print(f"🧭 [INTENCION] {modo} ({razon_modo})")
            if modo == 'analisis':
                return _responder_preanalisis(db, conversation_id, user_id, user_message, content,
                                              conv_nombre, total_mensajes)
            if modo == 'compradores':
                return _responder_compradores(
                    db, conversation_id, user_id, user_message, content, conv_nombre, total_mensajes,
                    prev_criteria if (prev_criteria or {}).get('modo') == 'compradores' else None
                )

            # Buscador v3 (interruptor FYNDER_BUSQUEDA_V3): entiende el pedido y su
            # refinamiento en una sola llamada; no usa las fases de prioridad/área.
            if busqueda_v3.activo():
                return _execute_search_and_respond(
                    db, conversation_id, user_id, user_message,
                    prev_criteria, conv_nombre, total_mensajes, content, v3=True
                )

            # =================================================================
            # v2.4: SISTEMA DE FASES
            # =================================================================
            search_state = prev_criteria.get('search_state', {})
            phase = search_state.get('phase', 'initial')

            print(f"📊 Fase actual: {phase}")

            # -----------------------------------------------------------------
            # FASE: Esperando respuesta de prioridad
            # -----------------------------------------------------------------
            if phase == SearchPhase.AWAITING_PRIORITY.value:
                print(f"🎯 Procesando selección de prioridad: {content}")
                pending_options = search_state.get('pending_options', [])
                selected_priority = parse_priority_response(content, pending_options)

                if selected_priority:
                    # Aplicar pesos de prioridad
                    prev_criteria = apply_priority_weights(prev_criteria, selected_priority)
                    print(f"✅ Prioridad aplicada: {selected_priority}")

                    # v2.7: Solo verificar área si el usuario la mencionó en su búsqueda original
                    import re
                    original_query = prev_criteria.get('original_query', '')
                    usuario_menciono_area = bool(re.search(
                        r'\d+\s*(?:m2|m²|metros?|mts?)\b',
                        original_query.lower()
                    ))

                    if usuario_menciono_area:
                        area_validation = validate_area_vs_type(prev_criteria)
                        if area_validation:
                            return _handle_area_validation_request(
                                db, conversation_id, user_id, user_message,
                                prev_criteria, area_validation, conv_nombre, total_mensajes
                            )

                    # Ejecutar búsqueda
                    return _execute_search_and_respond(
                        db, conversation_id, user_id, user_message,
                        prev_criteria, conv_nombre, total_mensajes, content
                    )
                else:
                    # No se entendió la respuesta, pedir de nuevo
                    return _handle_priority_retry(
                        db, conversation_id, user_message, pending_options
                    )

            # -----------------------------------------------------------------
            # FASE: Esperando respuesta de validación de área
            # -----------------------------------------------------------------
            elif phase == SearchPhase.AWAITING_AREA_VALIDATION.value:
                print(f"📐 Procesando selección de área: {content}")
                pending_options = search_state.get('pending_options', [])
                selected_option = parse_area_validation_response(content, pending_options)

                if selected_option:
                    # Aplicar corrección de área
                    prev_criteria = apply_area_correction(prev_criteria, selected_option)
                    print(f"✅ Corrección de área aplicada: {selected_option.get('action')}")

                    # Ejecutar búsqueda
                    return _execute_search_and_respond(
                        db, conversation_id, user_id, user_message,
                        prev_criteria, conv_nombre, total_mensajes, content
                    )
                else:
                    # No se entendió, usar opción por defecto (keep_original)
                    prev_criteria['search_state']['phase'] = SearchPhase.READY_TO_SEARCH.value
                    return _execute_search_and_respond(
                        db, conversation_id, user_id, user_message,
                        prev_criteria, conv_nombre, total_mensajes, content
                    )

            # -----------------------------------------------------------------
            # FASE: Mensaje inicial o listo para buscar
            # -----------------------------------------------------------------
            else:
                # v2.8: Normalizar texto (corregir typos) antes de extraer criterios
                content_normalizado = normalizar_texto_busqueda(content)

                # Extraer criterios del mensaje actual
                agent = get_search_agent()
                start_time = datetime.now()

                # Extraer criterios SIN ejecutar búsqueda completa
                new_criteria = agent._extract_search_criteria(
                    content_normalizado,
                    prev_criteria if total_mensajes > 0 else None
                )

                elapsed_ms = int((datetime.now() - start_time).total_seconds() * 1000)

                # v2.12: Log de criterios extraídos por Claude
                if is_refinement:
                    _CAMPOS_BUSQUEDA = ['tipo_propiedad', 'ubicaciones', 'precio_max', 'precio_min',
                                        'habitaciones_min', 'habitaciones_max', 'banos_min', 'banos_max',
                                        'area_min', 'area_max', 'amenidades_requeridas', 'parqueaderos']
                    _new_extracted = {k: new_criteria.get(k) for k in _CAMPOS_BUSQUEDA if new_criteria.get(k) is not None}
                    print(f"🔁 [REFINEMENT] Claude extrajo ({elapsed_ms}ms): {_new_extracted}")

                # Merge de criterios
                accumulated_criteria = merge_criteria(prev_criteria, new_criteria, content)
                accumulated_criteria['original_query'] = content

                # v2.12: Log de resultado del merge con diff
                if is_refinement:
                    _CAMPOS_COMPARAR = ['tipo_propiedad', 'ubicaciones', 'precio_max', 'precio_min',
                                         'habitaciones_min', 'habitaciones_max', 'banos_min', 'banos_max',
                                         'area_min', 'area_max', 'amenidades_requeridas',
                                         'precio_min_implicito', 'precio_max_ajustado']
                    print(f"🔁 [REFINEMENT] Resultado del merge (prev → merged):")
                    for k in _CAMPOS_COMPARAR:
                        prev_val = prev_criteria.get(k)
                        merged_val = accumulated_criteria.get(k)
                        if prev_val != merged_val:
                            print(f"   🔄 {k}: {prev_val} → {merged_val}")
                        elif merged_val is not None:
                            print(f"   ✅ {k}: {merged_val} (sin cambio)")
                    print(f"{'='*80}")

                # Verificar si debemos preguntar por prioridad
                if should_ask_priority(accumulated_criteria):
                    priority_options = build_priority_options(accumulated_criteria)

                    if len(priority_options) > 1:  # Más que solo "Confío en Findy"
                        return _handle_priority_request(
                            db, conversation_id, user_id, user_message,
                            accumulated_criteria, priority_options, conv_nombre, total_mensajes
                        )

                # No hay suficientes criterios para preguntar prioridad
                # v2.7: Solo verificar validación de área si el usuario MENCIONÓ área
                # Patrones que indican que el usuario habló de área
                import re
                usuario_menciono_area = bool(re.search(
                    r'\d+\s*(?:m2|m²|metros?|mts?)\b',
                    content.lower()
                ))

                # Debug: ver qué criterios se extrajeron
                print(f"[DEBUG] Criterios extraídos: area_min={accumulated_criteria.get('area_min')}, area_max={accumulated_criteria.get('area_max')}")
                print(f"[DEBUG] Usuario mencionó área: {usuario_menciono_area}")

                if usuario_menciono_area:
                    area_validation = validate_area_vs_type(accumulated_criteria)
                    if area_validation:
                        return _handle_area_validation_request(
                            db, conversation_id, user_id, user_message,
                            accumulated_criteria, area_validation, conv_nombre, total_mensajes
                        )

                # Ejecutar búsqueda directamente
                return _execute_search_and_respond(
                    db, conversation_id, user_id, user_message,
                    accumulated_criteria, conv_nombre, total_mensajes, content
                )

    except Exception as e:
        print(f"Error enviando mensaje: {e}")
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


def _handle_priority_request(db, conversation_id, user_id, user_message,
                              criteria, priority_options, conv_nombre, total_mensajes):
    """
    Maneja la solicitud de prioridad al usuario

    v2.4: Pregunta qué criterio es más importante antes de buscar
    """
    # Guardar estado de búsqueda en criterios
    criteria['search_state'] = create_search_state(
        phase=SearchPhase.AWAITING_PRIORITY,
        options=priority_options,
        original_query=criteria.get('original_query', '')
    )

    # Formatear pregunta
    assistant_content = format_priority_question(priority_options)

    # Guardar mensaje del asistente con opciones
    search_response_json = json.dumps({
        'criteria': criteria,
        'results': [],
        'total_found': 0,
        'awaiting_response': True,
        'response_type': 'priority_selection',
        'options': [opt.to_dict() for opt in priority_options]
    }, default=str)

    db.cursor.execute(
        """INSERT INTO mensajes_conversacion
           (conversacion_id, role, content, criterios_mensaje,
            criterios_acumulados, propiedades_ids, total_resultados,
            tiempo_respuesta_ms, search_response)
           VALUES (%s, 'assistant', %s, %s, %s, %s, %s, %s, %s)
           RETURNING id, fecha_creacion""",
        (conversation_id, assistant_content, json.dumps({}),
         json.dumps(criteria), [], 0, 0, search_response_json)
    )
    asst_msg_row = db.cursor.fetchone()

    # Actualizar criterios acumulados en la conversación
    db.cursor.execute(
        """UPDATE conversaciones_busqueda
           SET criterios_acumulados = %s, fecha_actualizacion = NOW()
           WHERE id = %s""",
        (json.dumps(criteria), conversation_id)
    )

    # Auto-nombrar conversación si es el primer mensaje
    if total_mensajes == 0 and conv_nombre == 'Nueva Conversación' and criteria:
        new_name = generate_conversation_name(criteria)
        if new_name:
            db.cursor.execute(
                "UPDATE conversaciones_busqueda SET nombre = %s WHERE id = %s",
                (new_name, conversation_id)
            )

    db.conn.commit()

    if isinstance(asst_msg_row, dict):
        assistant_message = {
            'id': asst_msg_row['id'],
            'role': 'assistant',
            'content': assistant_content,
            'criterios_acumulados': criteria,
            'total_resultados': 0,
            'tiempo_respuesta_ms': 0,
            'fecha_creacion': asst_msg_row['fecha_creacion'].isoformat(),
            'options': [opt.to_dict() for opt in priority_options],
            'awaiting_response': True,
            'response_type': 'priority_selection',
            'search_response': {
                'criteria': criteria,
                'results': [],
                'total_found': 0,
                'options': [opt.to_dict() for opt in priority_options],
                'awaiting_response': True,
                'response_type': 'priority_selection'
            }
        }
    else:
        assistant_message = {
            'id': asst_msg_row[0],
            'role': 'assistant',
            'content': assistant_content,
            'criterios_acumulados': criteria,
            'total_resultados': 0,
            'tiempo_respuesta_ms': 0,
            'fecha_creacion': asst_msg_row[1].isoformat() if asst_msg_row[1] else None,
            'options': [opt.to_dict() for opt in priority_options],
            'awaiting_response': True,
            'response_type': 'priority_selection',
            'search_response': {
                'criteria': criteria,
                'results': [],
                'total_found': 0,
                'options': [opt.to_dict() for opt in priority_options],
                'awaiting_response': True,
                'response_type': 'priority_selection'
            }
        }

    return jsonify({
        'success': True,
        'data': {
            'user_message': user_message,
            'assistant_message': assistant_message
        }
    })


def _handle_area_validation_request(db, conversation_id, user_id, user_message,
                                     criteria, area_validation, conv_nombre, total_mensajes):
    """
    Maneja la solicitud de validación de área al usuario

    v2.4: Pregunta si el área es correcta para el tipo de propiedad
    """
    # Guardar estado de búsqueda en criterios
    criteria['search_state'] = create_search_state(
        phase=SearchPhase.AWAITING_AREA_VALIDATION,
        options=area_validation['options'],
        original_query=criteria.get('original_query', ''),
        validation_message=area_validation['message']
    )

    # Formatear pregunta
    assistant_content = format_area_validation_question(area_validation)

    # Guardar mensaje del asistente con opciones
    search_response_json = json.dumps({
        'criteria': criteria,
        'results': [],
        'total_found': 0,
        'awaiting_response': True,
        'response_type': 'area_validation',
        'options': area_validation['options']
    }, default=str)

    db.cursor.execute(
        """INSERT INTO mensajes_conversacion
           (conversacion_id, role, content, criterios_mensaje,
            criterios_acumulados, propiedades_ids, total_resultados,
            tiempo_respuesta_ms, search_response)
           VALUES (%s, 'assistant', %s, %s, %s, %s, %s, %s, %s)
           RETURNING id, fecha_creacion""",
        (conversation_id, assistant_content, json.dumps({}),
         json.dumps(criteria), [], 0, 0, search_response_json)
    )
    asst_msg_row = db.cursor.fetchone()

    # Actualizar criterios acumulados en la conversación
    db.cursor.execute(
        """UPDATE conversaciones_busqueda
           SET criterios_acumulados = %s, fecha_actualizacion = NOW()
           WHERE id = %s""",
        (json.dumps(criteria), conversation_id)
    )

    db.conn.commit()

    if isinstance(asst_msg_row, dict):
        assistant_message = {
            'id': asst_msg_row['id'],
            'role': 'assistant',
            'content': assistant_content,
            'criterios_acumulados': criteria,
            'total_resultados': 0,
            'tiempo_respuesta_ms': 0,
            'fecha_creacion': asst_msg_row['fecha_creacion'].isoformat(),
            'options': area_validation['options'],
            'awaiting_response': True,
            'response_type': 'area_validation',
            'search_response': {
                'criteria': criteria,
                'results': [],
                'total_found': 0,
                'options': area_validation['options'],
                'awaiting_response': True,
                'response_type': 'area_validation'
            }
        }
    else:
        assistant_message = {
            'id': asst_msg_row[0],
            'role': 'assistant',
            'content': assistant_content,
            'criterios_acumulados': criteria,
            'total_resultados': 0,
            'tiempo_respuesta_ms': 0,
            'fecha_creacion': asst_msg_row[1].isoformat() if asst_msg_row[1] else None,
            'options': area_validation['options'],
            'awaiting_response': True,
            'response_type': 'area_validation',
            'search_response': {
                'criteria': criteria,
                'results': [],
                'total_found': 0,
                'options': area_validation['options'],
                'awaiting_response': True,
                'response_type': 'area_validation'
            }
        }

    return jsonify({
        'success': True,
        'data': {
            'user_message': user_message,
            'assistant_message': assistant_message
        }
    })


def _handle_priority_retry(db, conversation_id, user_message, pending_options):
    """
    Maneja el caso donde no se entendió la respuesta de prioridad
    """
    assistant_content = "No entendí tu respuesta. Por favor selecciona una opción:\n\n"
    for opt in pending_options:
        assistant_content += f"{opt.get('emoji', '')} {opt.get('label', '')}\n"

    # Guardar mensaje simple sin modificar el estado
    db.cursor.execute(
        """INSERT INTO mensajes_conversacion
           (conversacion_id, role, content)
           VALUES (%s, 'assistant', %s)
           RETURNING id, fecha_creacion""",
        (conversation_id, assistant_content)
    )
    asst_msg_row = db.cursor.fetchone()
    db.conn.commit()

    if isinstance(asst_msg_row, dict):
        assistant_message = {
            'id': asst_msg_row['id'],
            'role': 'assistant',
            'content': assistant_content,
            'fecha_creacion': asst_msg_row['fecha_creacion'].isoformat(),
            'options': pending_options,
            'awaiting_response': True,
            'response_type': 'priority_selection'
        }
    else:
        assistant_message = {
            'id': asst_msg_row[0],
            'role': 'assistant',
            'content': assistant_content,
            'fecha_creacion': asst_msg_row[1].isoformat() if asst_msg_row[1] else None,
            'options': pending_options,
            'awaiting_response': True,
            'response_type': 'priority_selection'
        }

    return jsonify({
        'success': True,
        'data': {
            'user_message': user_message,
            'assistant_message': assistant_message
        }
    })



def _nombre_compradores(ficha):
    from src.core.search_context import nombre_compradores
    return nombre_compradores(ficha)


def _frase_mejor(c):
    """«El mejor encaja perfecto y lo pidieron hace 2 días.»"""
    nivel = {'perfecto': 'encaja perfecto', 'encaja': 'encaja bien'}.get(c.get('nivel'), 'encaja en parte')
    d = c.get('dias')
    cuando = ('' if d is None or d >= 999 else ' y lo pidieron hoy' if d == 0 else ' y lo pidieron ayer' if d == 1
              else f" y lo pidieron hace {d} días" if d < 60 else f" y lo pidieron hace {d // 30} meses")
    return f"El mejor {nivel}{cuando}."


def _modo_previo(db, conversation_id):
    """El modo de la última respuesta de Findy en la conversación (None si es la primera)."""
    db.cursor.execute(
        """SELECT search_response->>'modo' AS modo FROM mensajes_conversacion
           WHERE conversacion_id = %s AND role = 'assistant' AND search_response IS NOT NULL
           ORDER BY id DESC LIMIT 1""", (conversation_id,))
    fila = db.cursor.fetchone()
    if not fila:
        return None
    modo = fila['modo'] if isinstance(fila, dict) else fila[0]
    return modo or 'propiedades'   # las respuestas de búsqueda viejas no guardaban el modo


def _responder_preanalisis(db, conversation_id, user_id, user_message, content, conv_nombre, total_mensajes):
    """
    Una pregunta de mercado desde la barra única: lo que Fynder sabe gratis (oferta y demanda de la
    zona, sin IA) y el botón «Analizarlo a fondo», que es el que gasta 1 análisis del cupo. Nunca se
    gasta cupo sin que el agente lo pida. No toca los criterios de la conversación: si después sigue
    buscando, la búsqueda anterior sigue ahí.
    """
    start_time = datetime.now()
    zona, balance, rangos = None, None, None
    try:
        encontrada = busqueda_v3.zona_en_texto(content)
        if encontrada:
            from src.services import market_service
            zona, es_municipio = encontrada
            balance = market_service.get_supply_demand_balance(
                zona if es_municipio else None, None if es_municipio else zona, "apartamento")
            rangos = market_service.segmentos_precio(db.cursor, zona if es_municipio else None,
                                                     None if es_municipio else zona, "apartamento", 90)
    except Exception as e:  # noqa: BLE001 — sin datos, queda el botón de análisis
        print(f"⚠️ [PREANALISIS] {type(e).__name__}: {e}")
    ui = findy_ui.programa_preanalisis(content, zona, balance, rangos)
    assistant_content = (f"{zona}: {balance['oferta_inventario']} en venta y {balance['demanda_total']} compradores. "
                         "Para el análisis completo, toca «Analizarlo a fondo»."
                         if zona and balance and balance.get('oferta_inventario') else
                         "Esta pregunta necesita un análisis de mercado: toca «Analizarlo a fondo».")
    search_response = {'modo': 'preanalisis', 'intencion': getattr(g, 'findy_intencion', None), 'ui': ui,
                       'pregunta': content, 'zona': zona, 'results': [], 'criteria': {}, 'total_found': 0}
    elapsed_ms = int((datetime.now() - start_time).total_seconds() * 1000)
    db.cursor.execute(
        """INSERT INTO mensajes_conversacion
           (conversacion_id, role, content, total_resultados, tiempo_respuesta_ms, search_response)
           VALUES (%s, 'assistant', %s, 0, %s, %s) RETURNING id, fecha_creacion""",
        (conversation_id, assistant_content, elapsed_ms, json.dumps(search_response, default=str)))
    fila = db.cursor.fetchone()
    db.cursor.execute("UPDATE conversaciones_busqueda SET fecha_actualizacion = NOW() WHERE id = %s",
                      (conversation_id,))
    if total_mensajes == 0 and conv_nombre == 'Nueva Conversación':
        db.cursor.execute("UPDATE conversaciones_busqueda SET nombre = %s WHERE id = %s",
                          (content[:60], conversation_id))
    db.conn.commit()
    msg_id = fila['id'] if isinstance(fila, dict) else fila[0]
    fecha = fila['fecha_creacion'] if isinstance(fila, dict) else fila[1]
    return jsonify({'success': True, 'data': {'user_message': user_message, 'assistant_message': {
        'id': msg_id, 'role': 'assistant', 'content': assistant_content, 'total_resultados': 0,
        'tiempo_respuesta_ms': elapsed_ms, 'fecha_creacion': fecha.isoformat() if fecha else None,
        'search_response': search_response}}})


def _cambios_ficha(antes, ahora):
    """Qué cambió entre dos fichas, en palabras: ['$590 millones', '2 habitaciones']."""
    out = []
    if ahora.get('precio') and ahora.get('precio') != antes.get('precio'):
        out.append(compradores.format_cop(ahora['precio']))
    for k, etq in (('habitaciones', 'habitaciones'), ('banos', 'baños'), ('parqueaderos', 'parqueaderos')):
        if ahora.get(k) is not None and ahora.get(k) != antes.get(k):
            out.append(f"{ahora[k]} {etq}")
    if ahora.get('area_m2') and ahora.get('area_m2') != antes.get('area_m2'):
        out.append(f"{int(ahora['area_m2'])} m²")
    return out


def _responder_compradores(db, conversation_id, user_id, user_message, content,
                           conv_nombre, total_mensajes, previo=None):
    """
    Modo "Tengo un inmueble": resuelve el inmueble (link de Wasi/Lobbie, link o
    código de Fynder, o descripción) y devuelve los pedidos que mejor encajan.
    El contacto de quien pidió no sale aquí: se desbloquea aparte (tipo pedido).
    """
    start_time = datetime.now()
    previa = (previo or {}).get('ficha')
    resuelto = compradores.resolver_inmueble(db.cursor, content, previa)
    ficha = resuelto.get('ficha')

    if ficha:
        res = compradores.buscar_compradores(db.cursor, ficha, user_id, limit=60)
        total = res['total_found']
        lista = res['compradores']
        lugar = ficha.get('zona') or ficha.get('ciudad')
        tipo = (ficha.get('tipo') or 'inmueble').lower()
        antes = (previo or {}).get('total')
        cambios = _cambios_ficha(previa, ficha) if previa and antes is not None else []
        if cambios:
            dif = total - antes
            cambio = (f"{dif} más que antes" if dif > 0 else f"{-dif} menos que antes" if dif < 0 else "los mismos que antes")
            assistant_content = (f"Con {' y '.join(cambios)}: {total} "
                                 f"{'pedido encaja' if total == 1 else 'pedidos encajan'} ({cambio}).")
        elif lista:
            # Semana 1: «Encontré 324 pedidos» tapaba lo útil. Se cuentan los que encajan bien (≥ 75).
            conteos = res.get('conteos') or {}
            bien, perfecto = conteos.get('bien') or 0, conteos.get('perfecto') or 0
            donde = f"con tu {tipo}{' en ' + lugar if lugar else ''}"
            if perfecto:
                assistant_content = (
                    f"{perfecto} {'comprador encaja' if perfecto == 1 else 'compradores encajan'} perfecto {donde}"
                    + (f" y {bien - perfecto} más encajan bien" if bien > perfecto else "")
                    + f". Empieza por los primeros: {_frase_mejor(lista[0])[0].lower()}{_frase_mejor(lista[0])[1:]}"
                )
            elif bien:
                assistant_content = (
                    f"{bien} {'comprador encaja' if bien == 1 else 'compradores encajan'} bien {donde}. "
                    f"Empieza por los primeros: {_frase_mejor(lista[0])[0].lower()}{_frase_mejor(lista[0])[1:]}"
                )
            else:
                assistant_content = (
                    f"Ningún pedido encaja del todo con tu {tipo}{' en ' + lugar if lugar else ''}; "
                    f"te muestro los {min(total, 3)} más cercanos. {_frase_mejor(lista[0])}"
                )
        else:
            assistant_content = (
                f"Todavía no hay pedidos activos que encajen con tu {tipo}"
                f"{' en ' + lugar if lugar else ''}."
            )
        search_response = {
            'modo': 'compradores',
            'results': [],
            'criteria': {},
            'propiedad': compradores.ficha_publica(ficha),
            'total_found': total,
            'compradores': lista,
            'conteos': res.get('conteos'),
            'intencion': getattr(g, 'findy_intencion', None),
            'error_type': None,
            'mensaje_error': None,
        }
        try:
            search_response['ui'] = findy_ui.programa_compradores(
                assistant_content, search_response['propiedad'], lista, res.get('conteos'), total,
                res.get('contexto'))
        except Exception as e:  # noqa: BLE001 — sin programa, el frontend pinta la vista de siempre
            print(f"⚠️ [FINDY-UI] compradores: {e}")
    else:
        total = 0
        error_type = resuelto.get('error_type') or 'datos_insuficientes'
        assistant_content = resuelto.get('mensaje_error') or (
            'Findy no está disponible en este momento. Intenta de nuevo en unos minutos.'
            if error_type == 'ai_unavailable' else 'No pude entender ese inmueble.')
        search_response = {
            'modo': 'compradores',
            'results': [],
            'criteria': {},
            'propiedad': None,
            'total_found': 0,
            'compradores': [],
            'error_type': error_type,
            'mensaje_error': resuelto.get('mensaje_error'),
        }

    elapsed_ms = int((datetime.now() - start_time).total_seconds() * 1000)
    # La ficha queda en la conversación para los ajustes del siguiente mensaje.
    criterios_conv = {'modo': 'compradores', 'original_query': content,
                      'ficha': ficha or previa, 'total': total if ficha else (previo or {}).get('total')}

    db.cursor.execute(
        """INSERT INTO mensajes_conversacion
           (conversacion_id, role, content, criterios_acumulados, total_resultados,
            tiempo_respuesta_ms, search_response)
           VALUES (%s, 'assistant', %s, %s, %s, %s, %s)
           RETURNING id, fecha_creacion""",
        (conversation_id, assistant_content, json.dumps(criterios_conv), total,
         elapsed_ms, json.dumps(search_response, default=str))
    )
    asst_msg_row = db.cursor.fetchone()
    db.cursor.execute(
        """UPDATE conversaciones_busqueda
           SET criterios_acumulados = %s, fecha_actualizacion = NOW()
           WHERE id = %s""",
        (json.dumps(criterios_conv), conversation_id)
    )
    if total_mensajes == 0 and conv_nombre == 'Nueva Conversación' and ficha:
        db.cursor.execute(
            "UPDATE conversaciones_busqueda SET nombre = %s WHERE id = %s",
            (_nombre_compradores(ficha), conversation_id)
        )
    db.cursor.execute(
        """INSERT INTO chat_usage_log (user_id, accion, conversacion_id, detalles)
           VALUES (%s, 'search_compradores', %s, %s)""",
        (user_id, conversation_id, json.dumps({
            'query': content[:100], 'origen': (ficha or {}).get('origen'),
            'results_count': total, 'error_type': search_response['error_type'],
        }))
    )
    db.cursor.execute(
        "UPDATE chat_users SET total_busquedas = total_busquedas + 1 WHERE id = %s", (user_id,)
    )
    db.conn.commit()

    msg_id = asst_msg_row['id'] if isinstance(asst_msg_row, dict) else asst_msg_row[0]
    fecha = asst_msg_row['fecha_creacion'] if isinstance(asst_msg_row, dict) else asst_msg_row[1]
    assistant_message = {
        'id': msg_id,
        'role': 'assistant',
        'content': assistant_content,
        'criterios_acumulados': criterios_conv,
        'total_resultados': total,
        'tiempo_respuesta_ms': elapsed_ms,
        'fecha_creacion': fecha.isoformat() if fecha else None,
        'search_response': search_response,
    }
    return jsonify({
        'success': True,
        'data': {'user_message': user_message, 'assistant_message': assistant_message}
    })


def _execute_search_and_respond(db, conversation_id, user_id, user_message,
                                 criteria, conv_nombre, total_mensajes, original_content, v3=False):
    """
    Ejecuta la búsqueda y devuelve los resultados

    v2.4: Función auxiliar para ejecutar búsqueda con criterios ya procesados
    v3: el buscador nuevo recibe el texto y el pedido anterior (criteria['pedido_v3'])
    """
    if v3:
        return _execute_search_v3(db, conversation_id, user_id, user_message, criteria,
                                  conv_nombre, total_mensajes, original_content)
    agent = get_search_agent()
    start_time = datetime.now()

    # Limpiar estado de búsqueda antes de ejecutar
    if 'search_state' in criteria:
        criteria['search_state']['phase'] = SearchPhase.READY_TO_SEARCH.value

    # Usar el query original guardado o el contenido actual
    query = criteria.get('original_query', original_content)

    # v2.12: Log de criterios que entran al search engine
    _CAMPOS_SEARCH = ['tipo_propiedad', 'ubicaciones', 'precio_max', 'precio_min',
                       'precio_min_implicito', 'precio_max_ajustado',
                       'habitaciones_min', 'habitaciones_max',
                       'habitaciones_min_filtro', 'habitaciones_max_filtro',
                       'area_min', 'area_max', 'amenidades_requeridas']
    _search_input = {k: criteria.get(k) for k in _CAMPOS_SEARCH if criteria.get(k) is not None}
    print(f"🔍 [SEARCH-INPUT] Criterios que entran a search(): {_search_input}")

    # Ejecutar búsqueda con criterios ya procesados
    search_response = agent.search(
        query,
        limit=10,
        sender='web',
        previous_criteria=criteria  # Pasar criterios con prioridad aplicada
    )

    elapsed_ms = int((datetime.now() - start_time).total_seconds() * 1000)

    # Obtener resultados
    results = search_response.get('results', [])
    total_found = search_response.get('total_found', 0)

    # v2.12: Log de resultado de búsqueda
    search_type = search_response.get('search_type', 'unknown')
    _relaxation = search_response.get('relaxation_applied')
    print(f"🔍 [SEARCH-RESULT] {total_found} resultados, search_type={search_type}, elapsed={elapsed_ms}ms")
    if _relaxation:
        print(f"🔍 [SEARCH-RESULT] Relajación aplicada: nivel={_relaxation.get('level')}, desc={_relaxation.get('descriptions')}")
    if results:
        _top_scores = [(r.get('id'), r.get('match_score', 0)) for r in results[:5]]
        print(f"🔍 [SEARCH-RESULT] Top 5 scores: {_top_scores}")

    # v2.7: NO hacer segundo merge - usar criterios que ya vienen procesados
    # El merge ya se hizo en send_message() línea 751
    # search() puede haber enriquecido los criterios pero NO debe sobrescribirlos
    search_criteria = search_response.get('criteria', {})

    # Empezar con los criterios que ya vienen fusionados (criteria)
    accumulated_criteria = {**criteria}

    # Solo copiar campos CALCULADOS de search_criteria que no existan en criteria
    # Estos son campos que search() genera internamente (zonas_expandidas, segmento_precio, etc.)
    CAMPOS_CALCULADOS = [
        'zonas_expandidas', 'segmento_precio', 'tolerancia_aplicada',
        'precio_min_implicito', 'precio_max_ajustado',
        'area_min_ajustado', 'area_max_ajustado',
        'habitaciones_min_filtro', 'habitaciones_max_filtro',
        'perfil_comprador', 'ubicaciones_geo'
    ]

    for field in CAMPOS_CALCULADOS:
        if field in search_criteria and field not in accumulated_criteria:
            accumulated_criteria[field] = search_criteria[field]

    # Limpiar search_state del resultado final
    if 'search_state' in accumulated_criteria:
        accumulated_criteria['search_state']['phase'] = SearchPhase.READY_TO_SEARCH.value

    return _guardar_y_responder(db, conversation_id, user_id, user_message, criteria,
                                conv_nombre, total_mensajes, original_content,
                                search_response, search_criteria, accumulated_criteria, elapsed_ms)


def _recortar_a_las_mejores(db, conversation_id, previo, search_response):
    """
    «Solo las 5 mejores» sin cambiar el pedido: las 5 primeras de lo que ya le mostramos,
    no una búsqueda nueva (el reordenamiento con IA puede cambiar el orden y traer otras).
    """
    nuevo = (search_response.get('criteria') or {}).get('pedido_v3') or {}
    n = nuevo.get('cantidad')
    if not (n and previo):
        return
    ignorar = {'cantidad', 'es_busqueda'}
    mismo = lambda p: {k: v for k, v in p.items() if k not in ignorar and not k.startswith('_')}
    if mismo(nuevo) != mismo(previo):
        return
    db.cursor.execute(
        """SELECT search_response FROM mensajes_conversacion
           WHERE conversacion_id = %s AND role = 'assistant' AND search_response IS NOT NULL
           ORDER BY id DESC LIMIT 1""", (conversation_id,))
    fila = db.cursor.fetchone()
    anterior = (fila['search_response'] if isinstance(fila, dict) else fila[0]) if fila else None
    if isinstance(anterior, str):
        anterior = json.loads(anterior)
    previos = (anterior or {}).get('results') or []
    if len(previos) <= n:
        return
    search_response['results'] = previos[:n]
    search_response['total_found'] = n
    search_response['mensaje_resultados'] = f"Estas son las {n} mejores de las {len(previos)} que te mostré."


def _execute_search_v3(db, conversation_id, user_id, user_message, criteria,
                       conv_nombre, total_mensajes, original_content):
    start_time = datetime.now()
    previo = (criteria or {}).get('pedido_v3') or _perfil_del_cliente(db, conversation_id)
    # «Busco para mi cliente Angela Bravo»: si ya es su cliente, se liga la búsqueda y se busca con su perfil.
    ligado = _ligar_cliente_mencionado(db, conversation_id, user_id, original_content)
    if ligado and ligado.get('perfil') and busqueda_v3.chips(ligado['perfil']) \
            and not busqueda_v3.trae_pedido(original_content):
        search_response = busqueda_v3.buscar_compat(busqueda_v3.texto_de_pedido(ligado['perfil']),
                                                    pedido=ligado['perfil'])
        search_response['nota'] = f"Busqué con el perfil de {ligado['nombre']}."
    else:
        search_response = busqueda_v3.buscar_compat(original_content, previo=(ligado or {}).get('perfil') or previo)
        if ligado and not search_response.get('total_found') and search_response.get('success', True):
            search_response['mensaje_usuario'] = (
                f"Ligué esta búsqueda a {ligado['nombre']}. Cuéntame qué busca: tipo de inmueble, zona y "
                "presupuesto, y lo guardas como su perfil con un toque.")
    _recortar_a_las_mejores(db, conversation_id, previo, search_response)
    elapsed_ms = int((datetime.now() - start_time).total_seconds() * 1000)
    accumulated_criteria = search_response.get('criteria') or {}
    print(f"🔍 [SEARCH-V3] {search_response.get('total_found', 0)} resultados, "
          f"tipo={search_response.get('search_type')}, elapsed={elapsed_ms}ms")
    return _guardar_y_responder(db, conversation_id, user_id, user_message, criteria,
                                conv_nombre, total_mensajes, original_content,
                                search_response, accumulated_criteria, accumulated_criteria, elapsed_ms)


def _guardar_y_responder(db, conversation_id, user_id, user_message, criteria,
                         conv_nombre, total_mensajes, original_content,
                         search_response, search_criteria, accumulated_criteria, elapsed_ms):
    """Arma el mensaje del asistente, lo guarda con los resultados y responde."""
    results = search_response.get('results', [])
    total_found = search_response.get('total_found', 0)

    # Distinguir un fallo del buscador (ej: cuota de IA agotada) de "0 resultados".
    search_failed = not search_response.get('success', True)
    error_type = search_response.get('error_type')

    if search_failed:
        if error_type == 'ai_unavailable':
            assistant_content = (
                "⚠️ El buscador con IA está temporalmente no disponible. "
                "Por favor intenta de nuevo en unos minutos."
            )
        else:
            assistant_content = search_response.get('error') or (
                "No pude procesar tu búsqueda en este momento. Intenta de nuevo."
            )
    elif total_found > 0:
        # v2.11: Mensaje diferenciado para búsquedas relajadas
        if search_response.get('relaxation_applied'):
            assistant_content = f"No encontré exactamente lo que buscas, pero encontré {total_found} opciones cercanas."
        else:
            priority_msg = ""
            if criteria.get('selected_priority') and criteria['selected_priority'] != 'balanced':
                priority_labels = {
                    'zona': 'zona',
                    'precio': 'precio',
                    'habitaciones': 'habitaciones'
                }
                priority_msg = f" (priorizando {priority_labels.get(criteria['selected_priority'], '')})"
            assistant_content = search_response.get('mensaje_resultados') or                 f"Encontré {total_found} propiedades que coinciden con tu búsqueda{priority_msg}."
    elif search_response.get('mensaje_usuario'):
        assistant_content = search_response['mensaje_usuario']
    else:
        assistant_content = "No encontré propiedades que coincidan exactamente. Intenta con criterios más amplios."
    if search_response.get('nota') and not search_failed:
        assistant_content = f"{search_response['nota']} {assistant_content}"

    # Enriquecer resultados con imágenes
    try:
        results = enrich_results_with_images(results, db)
    except Exception as img_error:
        print(f"⚠️ Error enriqueciendo imágenes: {img_error}")
        try:
            db.conn.rollback()
        except:
            pass

    # El contacto del captador es lo que se cobra: ni se guarda ni se devuelve aquí.
    results = sin_contacto(results)

    # Guardar mensaje del asistente
    # v2.11: Incluir search_type, relaxation_applied, alignment_info
    ui = None
    if accumulated_criteria.get('pedido_v3') is not None or search_response.get('search_type') == 'no_es_busqueda':
        try:
            # O8: la comparativa de los 3 primeros, lista para abrir o mandarle al cliente (link firmado, sin contactos)
            top = [r['id'] for r in results if r.get('id')][:3]
            if len(top) >= 2:
                from src.services.share_service import link_comparativa
                search_response['comparar'] = link_comparativa(top, user_id)
            ui = findy_ui.programa_busqueda(assistant_content, accumulated_criteria, results, search_response)
        except Exception as e:  # noqa: BLE001 — sin programa, el frontend pinta la vista de siempre
            print(f"⚠️ [FINDY-UI] búsqueda: {e}")
    extra_ui = {'modo': 'propiedades', 'intencion': getattr(g, 'findy_intencion', None), 'ui': ui}
    search_response_json = json.dumps({
        **extra_ui,
        'criteria': accumulated_criteria,
        'results': results,
        'total_found': total_found,
        'elapsed_ms': elapsed_ms,
        'search_type': search_response.get('search_type', 'exacta'),
        'relaxation_applied': search_response.get('relaxation_applied'),
        'alignment_info': search_response.get('alignment_info'),
        'error_type': error_type,
    }, default=str)

    propiedades_ids = [r.get('id') for r in results if r.get('id')]

    db.cursor.execute(
        """INSERT INTO mensajes_conversacion
           (conversacion_id, role, content, criterios_mensaje,
            criterios_acumulados, propiedades_ids, total_resultados,
            tiempo_respuesta_ms, search_response)
           VALUES (%s, 'assistant', %s, %s, %s, %s, %s, %s, %s)
           RETURNING id, fecha_creacion""",
        (conversation_id, assistant_content, json.dumps(search_criteria),
         json.dumps(accumulated_criteria), propiedades_ids,
         total_found, elapsed_ms, search_response_json)
    )
    asst_msg_row = db.cursor.fetchone()

    # Actualizar criterios acumulados en la conversación
    db.cursor.execute(
        """UPDATE conversaciones_busqueda
           SET criterios_acumulados = %s, fecha_actualizacion = NOW()
           WHERE id = %s""",
        (json.dumps(accumulated_criteria), conversation_id)
    )

    # Auto-nombrar conversación si es el primer mensaje
    if total_mensajes == 0 and conv_nombre == 'Nueva Conversación' and accumulated_criteria:
        new_name = generate_conversation_name(accumulated_criteria)
        if new_name:
            db.cursor.execute(
                "UPDATE conversaciones_busqueda SET nombre = %s WHERE id = %s",
                (new_name, conversation_id)
            )

    # Registrar búsqueda en log de uso
    search_details = json.dumps({
        'query': original_content[:100],
        'results_count': total_found,
        'criteria': list(accumulated_criteria.keys()) if accumulated_criteria else [],
        'priority': criteria.get('selected_priority', 'none')
    })
    db.cursor.execute(
        """INSERT INTO chat_usage_log (user_id, accion, conversacion_id, detalles)
           VALUES (%s, 'search', %s, %s)""",
        (user_id, conversation_id, search_details)
    )

    # Actualizar total_busquedas del usuario
    db.cursor.execute(
        "UPDATE chat_users SET total_busquedas = total_busquedas + 1 WHERE id = %s",
        (user_id,)
    )

    db.conn.commit()

    # v2.11: Build search_response with relaxation metadata
    search_response_for_frontend = {
        **extra_ui,
        'criteria': accumulated_criteria,
        'results': results,
        'total_found': total_found,
        'elapsed_ms': elapsed_ms,
        'search_type': search_response.get('search_type', 'exacta'),
        'relaxation_applied': search_response.get('relaxation_applied'),
        'alignment_info': search_response.get('alignment_info'),
        'error_type': error_type,
    }

    if isinstance(asst_msg_row, dict):
        assistant_message = {
            'id': asst_msg_row['id'],
            'role': 'assistant',
            'content': assistant_content,
            'criterios_acumulados': accumulated_criteria,
            'total_resultados': total_found,
            'tiempo_respuesta_ms': elapsed_ms,
            'fecha_creacion': asst_msg_row['fecha_creacion'].isoformat(),
            'search_response': search_response_for_frontend
        }
    else:
        assistant_message = {
            'id': asst_msg_row[0],
            'role': 'assistant',
            'content': assistant_content,
            'criterios_acumulados': accumulated_criteria,
            'total_resultados': total_found,
            'tiempo_respuesta_ms': elapsed_ms,
            'fecha_creacion': asst_msg_row[1].isoformat() if asst_msg_row[1] else None,
            'search_response': search_response_for_frontend
        }

    return jsonify({
        'success': True,
        'data': {
            'user_message': user_message,
            'assistant_message': assistant_message
        }
    })


def enrich_results_with_images(results, db):
    """Enriquece los resultados con imágenes de portada"""
    if not results:
        return results

    # Usar imagen_principal que ya viene del search
    for result in results:
        if not result.get('cover_image_url'):
            result['cover_image_url'] = result.get('imagen_principal')

    # Intentar obtener imágenes adicionales de property_images (si existe la tabla)
    try:
        property_ids = [r.get('id') for r in results if r.get('id')]
        if not property_ids:
            return results

        # Verificar si la tabla existe antes de consultar
        db.cursor.execute("""
            SELECT EXISTS (
                SELECT FROM information_schema.tables
                WHERE table_name = 'property_images'
            )
        """)
        table_exists = db.cursor.fetchone()
        if isinstance(table_exists, dict):
            table_exists = table_exists.get('exists', False)
        else:
            table_exists = table_exists[0] if table_exists else False

        if not table_exists:
            return results

        placeholders = ','.join(['%s'] * len(property_ids))
        query = f"""
            SELECT property_id, url
            FROM property_images
            WHERE property_id IN ({placeholders})
            AND is_cover = TRUE
        """
        db.cursor.execute(query, property_ids)
        rows = db.cursor.fetchall()

        cover_map = {}
        for row in rows:
            if isinstance(row, dict):
                cover_map[row['property_id']] = row['url']
            else:
                cover_map[row[0]] = row[1]

        for result in results:
            prop_id = result.get('id')
            if prop_id in cover_map:
                result['cover_image_url'] = cover_map[prop_id]

    except Exception as e:
        print(f"Error obteniendo imágenes: {e}")
        for result in results:
            if not result.get('cover_image_url'):
                result['cover_image_url'] = result.get('imagen_principal')

    return results
