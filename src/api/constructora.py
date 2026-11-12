"""
Vista de constructora (piloto Conaltura): sus proyectos, las tipologías y los leads (pedidos que encajan).

    GET /api/chat/constructora/proyectos[?refrescar=1]      → proyectos con galería, tipologías y conteo de leads
    GET /api/chat/constructora/proyectos/<slug>             → un proyecto con sus leads (encaje, contacto, estado)
    PUT /api/chat/constructora/inmuebles/<id>/precio        {precio} → el precio de una tipología
    PUT /api/chat/constructora/leads/<pedido_id>            {estado, nota?} → en qué va el lead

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
    return _manejar(lambda: constructora_service.marcar_lead(uid, pedido_id, body.get('estado'), body.get('nota')),
                    'lead')
