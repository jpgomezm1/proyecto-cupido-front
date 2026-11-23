"""
Vista de constructora (piloto Conaltura): sus proyectos, las tipologías y los leads (pedidos que encajan).

    GET /api/chat/constructora/proyectos[?refrescar=1]      → proyectos con galería, tipologías y conteo de leads
    GET /api/chat/constructora/proyectos/<slug>             → un proyecto con sus leads (encaje, contacto, estado)
    PUT /api/chat/constructora/inmuebles/<id>/precio        {precio} → el precio de una tipología
    PUT /api/chat/constructora/leads/<pedido_id>            {estado, nota?} → en qué va el lead
    POST /api/chat/constructora/leads/<pedido_id>/tomar     → el primero que llega se lo lleva (409 si ya lo tomaron)
    POST /api/chat/constructora/leads/<pedido_id>/soltar    → vuelve al equipo (quien lo tiene o el admin)
    GET  /api/chat/constructora/novedades                   → la campana: leads nuevos sin ver y los últimos
    POST /api/chat/constructora/novedades/visto             → ya los vi
    GET  /api/chat/constructora/equipo                      → las personas de la cuenta
    POST /api/chat/constructora/equipo                      {nombre, email, rol} → (admin) agrega a alguien; devuelve su clave
    PUT  /api/chat/constructora/equipo/<id>                 {activo?, rol?} → (admin) desactiva o cambia el rol
    POST /api/chat/constructora/equipo/<id>/clave           → (admin) clave nueva para esa persona
    PUT  /api/chat/constructora/clave                       {actual, nueva} → cambiar mi clave

Solo para cuentas con `chat_users.constructora_id`. La lógica vive en `constructora_service.py`.
"""
import traceback

from flask import Blueprint, jsonify, request

from src.api.chat_auth import require_chat_auth
from src.services import constructora_service

constructora_bp = Blueprint('constructora', __name__, url_prefix='/api/chat/constructora')


def _manejar(fn, contexto: str):
    try:
        return jsonify({"success": True, "data": fn()})
    except constructora_service.ConstructoraError as e:
        return jsonify({"success": False, "error": e.mensaje, "code": e.codigo}), e.status
    except Exception as e:  # noqa: BLE001
        print(f"❌ Error en constructora/{contexto}: {e}")
        traceback.print_exc()
        return jsonify({"success": False, "error": "Error en el servidor"}), 500


@constructora_bp.route('/proyectos', methods=['GET'])
@require_chat_auth
def proyectos():
    uid = request.chat_user['id']
    return _manejar(lambda: constructora_service.proyectos(uid, refrescar=request.args.get('refrescar') == '1'),
                    'proyectos')


@constructora_bp.route('/proyectos/<slug>', methods=['GET'])
@require_chat_auth
def proyecto(slug):
    uid = request.chat_user['id']
    return _manejar(lambda: constructora_service.proyecto(uid, slug), 'proyecto')


@constructora_bp.route('/inmuebles/<int:prop_id>/precio', methods=['PUT'])
@require_chat_auth
def precio(prop_id):
    uid = request.chat_user['id']
    body = request.get_json(silent=True) or {}
    return _manejar(lambda: constructora_service.poner_precio(uid, prop_id, body.get('precio')), 'precio')


@constructora_bp.route('/leads/<int:pedido_id>', methods=['PUT'])
@require_chat_auth
def lead(pedido_id):
    uid = request.chat_user['id']
    body = request.get_json(silent=True) or {}
    return _manejar(lambda: constructora_service.marcar_lead(uid, pedido_id, body.get('estado'), body.get('nota'),
                                                                body.get('motivo')),
                    'lead')


@constructora_bp.route('/leads/<int:pedido_id>/tomar', methods=['POST'])
@require_chat_auth
def tomar(pedido_id):
    uid = request.chat_user['id']
    return _manejar(lambda: constructora_service.tomar(uid, pedido_id), 'tomar')


@constructora_bp.route('/leads/<int:pedido_id>/soltar', methods=['POST'])
@require_chat_auth
def soltar(pedido_id):
    uid = request.chat_user['id']
    return _manejar(lambda: constructora_service.soltar(uid, pedido_id), 'soltar')


@constructora_bp.route('/novedades', methods=['GET'])
@require_chat_auth
def novedades():
    uid = request.chat_user['id']
    return _manejar(lambda: constructora_service.novedades(uid), 'novedades')


@constructora_bp.route('/novedades/visto', methods=['POST'])
@require_chat_auth
def novedades_visto():
    uid = request.chat_user['id']
    return _manejar(lambda: constructora_service.marcar_visto(uid), 'novedades/visto')


@constructora_bp.route('/equipo', methods=['GET'])
@require_chat_auth
def equipo():
    uid = request.chat_user['id']
    return _manejar(lambda: constructora_service.equipo(uid), 'equipo')


@constructora_bp.route('/equipo', methods=['POST'])
@require_chat_auth
def agregar_persona():
    uid = request.chat_user['id']
    b = request.get_json(silent=True) or {}
    return _manejar(lambda: constructora_service.agregar_persona(uid, b.get('nombre'), b.get('email'), b.get('rol')),
                    'equipo/agregar')


@constructora_bp.route('/equipo/<int:miembro_id>', methods=['PUT'])
@require_chat_auth
def cambiar_persona(miembro_id):
    uid = request.chat_user['id']
    b = request.get_json(silent=True) or {}
    return _manejar(lambda: constructora_service.cambiar_persona(uid, miembro_id, b.get('activo'), b.get('rol')),
                    'equipo/cambiar')


@constructora_bp.route('/equipo/<int:miembro_id>/clave', methods=['POST'])
@require_chat_auth
def nueva_clave(miembro_id):
    uid = request.chat_user['id']
    return _manejar(lambda: constructora_service.nueva_clave(uid, miembro_id), 'equipo/clave')


@constructora_bp.route('/clave', methods=['PUT'])
@require_chat_auth
def mi_clave():
    uid = request.chat_user['id']
    b = request.get_json(silent=True) or {}
    return _manejar(lambda: constructora_service.cambiar_mi_clave(uid, b.get('actual'), b.get('nueva')), 'clave')
