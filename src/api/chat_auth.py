#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
API Blueprint para Autenticación de Usuarios de Chat
Sistema de login para la vista compartible de chat
"""

from flask import Blueprint, request, jsonify
from datetime import datetime, timedelta
from functools import wraps
import secrets
import traceback

from src.db.database import DatabaseManager
from src.utils.phone import normalize_colombia_phone

chat_auth_bp = Blueprint('chat_auth', __name__, url_prefix='/api/chat')


def generate_token():
    """Genera un token seguro para la sesión"""
    return secrets.token_urlsafe(64)


def get_current_user():
    """Obtiene el usuario actual desde el token en el header"""
    auth_header = request.headers.get('Authorization')
    if not auth_header or not auth_header.startswith('Bearer '):
        return None

    token = auth_header.split(' ')[1]

    try:
        with DatabaseManager() as db:
            query = """
                SELECT u.id, u.email, u.nombre, u.telefono, u.correo_personal,
                       u.telefono_verificado, u.terminos_aceptados_at
                FROM chat_users u
                JOIN chat_user_sessions s ON s.user_id = u.id
                WHERE s.token = %s
                  -- Solo sesiones de la web: un token del MCP (OAuth o código de
                  -- acceso) no abre la cuenta en el navegador.
                  AND COALESCE(s.tipo, 'chat') = 'chat'
                  AND s.activa = TRUE
                  AND (s.fecha_expiracion IS NULL OR s.fecha_expiracion > NOW())
                  AND u.activo = TRUE
            """
            db.cursor.execute(query, (token,))
            row = db.cursor.fetchone()

            if row:
                # Actualizar último uso
                db.cursor.execute(
                    "UPDATE chat_user_sessions SET ultimo_uso = NOW() WHERE token = %s",
                    (token,)
                )
                db.conn.commit()
                return row

            return None
    except Exception as e:
        print(f"Error verificando token: {e}")
        return None


def user_publico(user) -> dict:
    """Datos del usuario que se le devuelven a él mismo."""
    terminos = user.get('terminos_aceptados_at')
    return {
        'id': user['id'],
        'email': user['email'],
        'nombre': user['nombre'],
        'telefono': user.get('telefono'),
        'correo_personal': user.get('correo_personal'),
        'telefono_verificado': bool(user.get('telefono_verificado')),
        'terminos_aceptados_at': terminos.isoformat() if terminos else None,
        'alertas_correo': _alertas_correo(user['id']),
        'constructora': _constructora(user['id']),
    }


def _constructora(user_id):
    """{id, nombre, logo_url} si la cuenta es de una constructora (piloto Conaltura); None si no o sin la migración 083."""
    try:
        from src.services import constructora_service
        from src.services.db import get_db
        with get_db() as db:
            return constructora_service.de_usuario(db.cursor, user_id)
    except Exception:  # noqa: BLE001
        return None


def _alertas_correo(user_id) -> bool:
    """Preferencia de alertas por correo (True si aún no existe la columna: migración 052)."""
    try:
        from src.services.db import get_db, scalar
        with get_db() as db:
            v = scalar(db.cursor, "SELECT alertas_correo FROM chat_users WHERE id = %s", (user_id,))
        return True if v is None else bool(v)
    except Exception:  # noqa: BLE001
        return True


def require_chat_auth(f):
    """Decorador para requerir autenticación en endpoints"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        user = get_current_user()
        if not user:
            return jsonify({
                'success': False,
                'error': 'No autorizado',
                'code': 'UNAUTHORIZED'
            }), 401
        # Agregar usuario al request context
        request.chat_user = user
        return f(*args, **kwargs)
    return decorated_function


@chat_auth_bp.route('/login', methods=['POST'])
def login():
    """
    Login de usuario de chat

    Body JSON:
    {
        "email": "user@example.com",
        "password": "password123"
    }

    Returns:
    {
        "success": true,
        "data": {
            "token": "...",
            "user": {
                "id": 1,
                "email": "user@example.com",
                "nombre": "Usuario"
            }
        }
    }
    """
    try:
        data = request.get_json()
        if not data or 'email' not in data or 'password' not in data:
            return jsonify({
                'success': False,
                'error': 'Se requieren email y password'
            }), 400

        email = data['email'].strip().lower()
        password = data['password']

        with DatabaseManager() as db:
            # Verificar credenciales
            query = """
                SELECT id, nombre, email, telefono, correo_personal,
                       telefono_verificado, terminos_aceptados_at
                FROM chat_users
                WHERE email = %s
                  AND password_hash = crypt(%s, password_hash)
                  AND activo = TRUE
            """
            db.cursor.execute(query, (email, password))
            user = db.cursor.fetchone()

            if not user:
                return jsonify({
                    'success': False,
                    'error': 'Credenciales inválidas'
                }), 401

            user_id = user['id']

            # Generar token
            token = generate_token()
            expiration = datetime.now() + timedelta(days=30)

            # Crear sesión
            db.cursor.execute(
                """INSERT INTO chat_user_sessions
                   (user_id, token, ip_address, user_agent, fecha_expiracion)
                   VALUES (%s, %s, %s, %s, %s)""",
                (user_id, token, request.remote_addr,
                 request.headers.get('User-Agent', '')[:500], expiration)
            )

            # Registrar login
            db.cursor.execute(
                """UPDATE chat_users
                   SET ultimo_login = NOW(), total_sesiones = total_sesiones + 1
                   WHERE id = %s""",
                (user_id,)
            )

            # Log de uso
            db.cursor.execute(
                """INSERT INTO chat_usage_log (user_id, accion, detalles)
                   VALUES (%s, 'login', %s)""",
                (user_id, '{"ip": "' + (request.remote_addr or '') + '"}')
            )

            db.conn.commit()

            return jsonify({
                'success': True,
                'data': {
                    'token': token,
                    'user': user_publico(user),
                    'expires_at': expiration.isoformat()
                }
            })

    except Exception as e:
        print(f"Error en login: {e}")
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': 'Error en el servidor'
        }), 500


@chat_auth_bp.route('/verify', methods=['GET'])
def verify_token():
    """
    Verifica si el token actual es válido

    Headers:
    Authorization: Bearer <token>

    Returns:
    {
        "success": true,
        "data": {
            "user": {
                "id": 1,
                "email": "user@example.com",
                "nombre": "Usuario"
            }
        }
    }
    """
    user = get_current_user()

    if not user:
        return jsonify({
            'success': False,
            'error': 'Token inválido o expirado',
            'code': 'INVALID_TOKEN'
        }), 401

    return jsonify({
        'success': True,
        'data': {
            'user': user_publico(user)
        }
    })


@chat_auth_bp.route('/logout', methods=['POST'])
@require_chat_auth
def logout():
    """
    Cierra la sesión actual

    Headers:
    Authorization: Bearer <token>
    """
    try:
        auth_header = request.headers.get('Authorization')
        token = auth_header.split(' ')[1]

        with DatabaseManager() as db:
            db.cursor.execute(
                "UPDATE chat_user_sessions SET activa = FALSE WHERE token = %s",
                (token,)
            )
            db.conn.commit()

        return jsonify({
            'success': True,
            'message': 'Sesión cerrada'
        })

    except Exception as e:
        print(f"Error en logout: {e}")
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@chat_auth_bp.route('/mcp-info', methods=['GET'])
@require_chat_auth
def mcp_info():
    """Devuelve la dirección pública del MCP de Fynder para conectar la IA (OAuth)."""
    import os
    base = os.getenv('MCP_PUBLIC_URL', 'http://localhost:8767').rstrip('/')
    return jsonify({'success': True, 'data': {'mcp_url': base + '/mcp'}})


@chat_auth_bp.route('/mcp-token', methods=['POST'])
@require_chat_auth
def crear_mcp_token():
    """
    Emite un código de acceso (bearer token) para conectar el MCP de Fynder a la
    IA del agente. El agente ya está autenticado en el portal, así que solo
    generamos el token para su cuenta.

    Returns:
    {
        "success": true,
        "data": { "token": "...", "mcp_url": "https://.../mcp" }
    }
    """
    import os
    try:
        user = request.chat_user
        from src.services.mcp_signup_service import issue_token_for_user
        token = issue_token_for_user(user['id'], label='Portal Fynder')
        mcp_base = os.getenv('MCP_PUBLIC_URL', 'http://localhost:8767').rstrip('/')
        return jsonify({
            'success': True,
            'data': {
                'token': token,
                'mcp_url': mcp_base + '/mcp',
                'nombre': user.get('nombre'),
            }
        })
    except Exception as e:
        print(f"Error creando token MCP: {e}")
        return jsonify({'success': False, 'error': 'No se pudo generar el código de acceso'}), 500


@chat_auth_bp.route('/me', methods=['GET'])
@require_chat_auth
def get_me():
    """
    Obtiene información del usuario actual

    Headers:
    Authorization: Bearer <token>
    """
    user = request.chat_user

    try:
        with DatabaseManager() as db:
            # Obtener stats del usuario
            db.cursor.execute(
                """SELECT total_sesiones, total_busquedas, ultimo_login, correo_personal
                   FROM chat_users WHERE id = %s""",
                (user['id'],)
            )
            stats = db.cursor.fetchone()

            return jsonify({
                'success': True,
                'data': {
                    **user_publico(user),
                    'correo_personal': stats.get('correo_personal') if stats else None,
                    'total_sesiones': stats['total_sesiones'] if stats else 0,
                    'total_busquedas': stats['total_busquedas'] if stats else 0,
                    'ultimo_login': stats['ultimo_login'].isoformat() if stats and stats['ultimo_login'] else None
                }
            })

    except Exception as e:
        print(f"Error obteniendo usuario: {e}")
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@chat_auth_bp.route('/profile', methods=['PUT'])
@require_chat_auth
def update_profile():
    """
    Actualiza el perfil del usuario autenticado.
    Campos editables: nombre, telefono, correo_personal.
    NO se puede editar: email (login), password, activo.
    """
    try:
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'No se enviaron datos'}), 400

        user = request.chat_user
        user_id = user['id']

        updates = []
        params = []

        if 'nombre' in data:
            nombre = data['nombre'].strip()
            if not nombre:
                return jsonify({'success': False, 'error': 'El nombre no puede estar vacio'}), 400
            updates.append("nombre = %s")
            params.append(nombre)

        if 'telefono' in data:
            nuevo = normalize_colombia_phone(data['telefono'])
            if nuevo != user.get('telefono'):
                # Un teléfono nuevo debe volver a verificarse: si no, cualquiera
                # podría declararse dueño de los inmuebles de otro agente.
                updates.append("telefono = %s")
                params.append(nuevo)
                updates.append("telefono_verificado = FALSE")
                updates.append("telefono_verificado_at = NULL")

        if 'correo_personal' in data:
            correo = data['correo_personal'].strip() if data['correo_personal'] else None
            if correo and '@' not in correo:
                return jsonify({'success': False, 'error': 'El correo personal no es valido'}), 400
            updates.append("correo_personal = %s")
            params.append(correo)

        if not updates:
            return jsonify({'success': False, 'error': 'No se enviaron campos para actualizar'}), 400

        params.append(user_id)

        with DatabaseManager() as db:
            query = f"""
                UPDATE chat_users
                SET {', '.join(updates)}
                WHERE id = %s
                RETURNING id, email, nombre, telefono, correo_personal,
                          telefono_verificado, terminos_aceptados_at
            """
            db.cursor.execute(query, params)
            updated = db.cursor.fetchone()
            db.conn.commit()

            if not updated:
                return jsonify({'success': False, 'error': 'Usuario no encontrado'}), 404

            return jsonify({
                'success': True,
                'data': {
                    'user': user_publico(updated)
                }
            })

    except Exception as e:
        print(f"Error actualizando perfil: {e}")
        traceback.print_exc()
        return jsonify({'success': False, 'error': 'Error en el servidor'}), 500


@chat_auth_bp.route('/agent/<int:user_id>', methods=['GET'])
def get_agent_public_info(user_id: int):
    """
    Obtiene información pública del agente para páginas compartidas.
    No requiere autenticación. Solo agentes activos con teléfono verificado.
    """
    try:
        from src.services.agente_service import agente_publico
        agente = agente_publico(user_id)
        if not agente:
            return jsonify({'success': False, 'error': 'Agente no encontrado'}), 404
        return jsonify({'success': True, 'data': agente}), 200
    except Exception as e:
        print(f"Error obteniendo agente: {e}")
        return jsonify({'success': False, 'error': 'Error en el servidor'}), 500


def log_chat_usage(user_id: int, accion: str, detalles: dict = None):
    """Registra una acción de uso en el log"""
    try:
        with DatabaseManager() as db:
            db.cursor.execute(
                """INSERT INTO chat_usage_log (user_id, accion, detalles)
                   VALUES (%s, %s, %s)""",
                (user_id, accion, str(detalles) if detalles else '{}')
            )

            # Incrementar contador de búsquedas si aplica
            if accion == 'search':
                db.cursor.execute(
                    "UPDATE chat_users SET total_busquedas = total_busquedas + 1 WHERE id = %s",
                    (user_id,)
                )

            db.conn.commit()
    except Exception as e:
        print(f"Error registrando uso: {e}")


# ---------------------------------------------------------------------------
# Números anteriores (migración 073): el agente los declara, el admin los aprueba
# ---------------------------------------------------------------------------

@chat_auth_bp.route('/telefonos-anteriores', methods=['GET'])
@require_chat_auth
def telefonos_anteriores():
    from src.services import telefonos_service as tel
    return jsonify({'success': True, 'data': tel.mis_numeros(request.chat_user['id'])})


@chat_auth_bp.route('/telefonos-anteriores', methods=['POST'])
@require_chat_auth
def agregar_telefono_anterior():
    from src.services import telefonos_service as tel
    try:
        fila = tel.solicitar(request.chat_user['id'], (request.get_json(silent=True) or {}).get('telefono', ''))
        return jsonify({'success': True, 'data': fila})
    except tel.TelefonoError as e:
        return jsonify({'success': False, 'error': str(e)}), 400


@chat_auth_bp.route('/telefonos-anteriores/<int:solicitud_id>', methods=['DELETE'])
@require_chat_auth
def quitar_telefono_anterior(solicitud_id: int):
    from src.services import telefonos_service as tel
    try:
        tel.quitar(request.chat_user['id'], solicitud_id)
        return jsonify({'success': True, 'data': None})
    except tel.TelefonoError as e:
        return jsonify({'success': False, 'error': str(e)}), 400


# ---------------------------------------------------------------------------
# Lista negra de colegas (migración 074, colegas_service)
# ---------------------------------------------------------------------------

@chat_auth_bp.route('/colegas-bloqueados', methods=['GET'])
@require_chat_auth
def colegas_bloqueados():
    from src.services import colegas_service as col
    return jsonify({'success': True, 'data': col.listar(request.chat_user['id'])})


@chat_auth_bp.route('/colegas-bloqueados', methods=['POST'])
@require_chat_auth
def bloquear_colega():
    from src.services import colegas_service as col
    try:
        desbloqueo_id = int((request.get_json(silent=True) or {}).get('desbloqueo_id') or 0)
        return jsonify({'success': True, 'data': col.bloquear(request.chat_user['id'], desbloqueo_id)})
    except (col.ColegaError, ValueError) as e:
        return jsonify({'success': False, 'error': str(e) if isinstance(e, col.ColegaError) else 'Falta el contacto.'}), 400


@chat_auth_bp.route('/colegas-bloqueados/<int:bloqueo_id>', methods=['DELETE'])
@require_chat_auth
def desbloquear_colega(bloqueo_id: int):
    from src.services import colegas_service as col
    try:
        col.quitar(request.chat_user['id'], bloqueo_id)
        return jsonify({'success': True, 'data': None})
    except col.ColegaError as e:
        return jsonify({'success': False, 'error': str(e)}), 400


# ---------------------------------------------------------------------------
# El mismo inmueble más barato en otro agente (duplicados_service, migración 076)
# ---------------------------------------------------------------------------

def _tel10_verificado(user) -> str:
    if not user or not user.get('telefono_verificado'):
        return ''
    return ''.join(ch for ch in (user.get('telefono') or '') if ch.isdigit())[-10:]


@chat_auth_bp.route('/compradores-por-inmueble', methods=['GET'])
@require_chat_auth
def compradores_por_inmueble():
    """Mis inmuebles: cuántos compradores nuevos encajaron con cada uno (últimos 30 días)."""
    from src.services.alertas_service import compradores_por_inmueble as por_inmueble
    return jsonify({'success': True, 'data': {str(k): v for k, v in por_inmueble(request.chat_user['id']).items()}})


@chat_auth_bp.route('/precios-otros-agentes', methods=['GET'])
@require_chat_auth
def precios_otros_agentes():
    """Inmuebles del agente que otro agente publica más barato."""
    from src.services.duplicados_service import alertas_de_precio
    return jsonify({'success': True, 'data': alertas_de_precio(_tel10_verificado(request.chat_user))})


@chat_auth_bp.route('/precios-otros-agentes/<int:propiedad_id>/avisar', methods=['POST'])
@require_chat_auth
def avisar_precio_no_autorizado(propiedad_id: int):
    """«Ese precio no lo autorizó el dueño»: le llega al equipo en Admin › Soporte."""
    from src.services.duplicados_service import alertas_de_precio
    from src.services.db import get_db
    user = request.chat_user
    alerta = next((a for a in alertas_de_precio(_tel10_verificado(user)) if a['id'] == propiedad_id), None)
    if not alerta:
        return jsonify({'success': False, 'error': 'Ese inmueble ya no tiene otra publicación más barata.'}), 400
    with get_db() as db:
        db.cursor.execute("""SELECT 1 FROM soporte_solicitudes WHERE user_id = %s AND categoria = 'precio_no_autorizado'
                                  AND asunto LIKE %s AND created_at > NOW() - INTERVAL '7 days'""",
                               (user['id'], f"%#{propiedad_id} %"))
        if db.cursor.fetchone():
            return jsonify({'success': True, 'data': {'ya_avisado': True}})
        db.cursor.execute("""INSERT INTO soporte_solicitudes (user_id, categoria, asunto, mensaje, estado)
                             VALUES (%s, 'precio_no_autorizado', %s, %s, 'abierta')""", (
            user['id'],
            f"Precio no autorizado: inmueble #{propiedad_id} (otro agente: #{alerta['otro_id']})",
            f"El agente publica el inmueble #{propiedad_id} en ${alerta['mi_precio']:,} y dice que el precio de la "
            f"publicación #{alerta['otro_id']} (${alerta['otro_precio']:,}) no lo autorizó el dueño.".replace(',', '.'),
        ))
        db.conn.commit()
    return jsonify({'success': True, 'data': {'ya_avisado': False}})
