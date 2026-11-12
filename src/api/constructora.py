"""
Vista de constructora (piloto Conaltura): su inventario y los pedidos que le encajan, con contacto.

    GET /api/chat/constructora/inventario[?refrescar=1]   → inmuebles con cuántos pedidos les encajan
    GET /api/chat/constructora/inmuebles/<id>             → el inmueble y sus pedidos (porcentaje + contacto)
    PUT /api/chat/constructora/inmuebles/<id>/precio      {precio} → el precio de esa tipología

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


@constructora_bp.route('/inventario', methods=['GET'])
@require_chat_auth
def inventario():
    uid = request.chat_user['id']
    return _manejar(lambda: constructora_service.inventario(uid, refrescar=request.args.get('refrescar') == '1'),
                    'inventario')


@constructora_bp.route('/inmuebles/<int:prop_id>', methods=['GET'])
@require_chat_auth
def inmueble(prop_id):
    uid = request.chat_user['id']
    return _manejar(lambda: constructora_service.inmueble(uid, prop_id), 'inmueble')


@constructora_bp.route('/inmuebles/<int:prop_id>/precio', methods=['PUT'])
@require_chat_auth
def precio(prop_id):
    uid = request.chat_user['id']
    body = request.get_json(silent=True) or {}
    return _manejar(lambda: constructora_service.poner_precio(uid, prop_id, body.get('precio')), 'precio')
