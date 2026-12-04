"""
API de registro autogestionado y verificación del celular.

    POST /api/chat/registro {nombre, email, clave, telefono, acepta_terminos, invitacion?}
         → crea la cuenta (luego el front inicia sesión con /api/chat/login). Con `invitacion`
           (link de un toque de la beta por WhatsApp) el celular sale del token y queda verificado.
    GET  /api/chat/invitacion/<token>                (público) → nombre sugerido y celular enmascarado
    POST /api/chat/telefono/codigo {telefono?}      (require_chat_auth)
         → envía un código de 6 dígitos por WhatsApp
    POST /api/chat/telefono/verificar {codigo}      (require_chat_auth)
         → verifica el celular y otorga los créditos de prueba
    POST /api/chat/clave/codigo {usuario}                      (público)
         → «¿Olvidaste tu clave?»: código por WhatsApp (celular verificado) y correo
    POST /api/chat/clave/restablecer {usuario, codigo, clave}  (público)
         → cambia la clave y cierra las sesiones web anteriores (clave_service.py)

La lógica vive en `src/services/registro_service.py`.
"""

import traceback

from flask import Blueprint, jsonify, request

from src.api.chat_auth import require_chat_auth
from src.services import registro_service as svc

registro_bp = Blueprint('registro', __name__, url_prefix='/api/chat')

_STATUS = {"invalido": 400, "incorrecto": 400, "vencido": 400, "duplicado": 409, "ya_verificado": 409,
           "limite": 429, "envio": 502, "no_encontrado": 404}


def _error(e: svc.RegistroError):
    return jsonify({"success": False, "code": e.codigo, "campo": e.campo, "error": e.mensaje}), \
        _STATUS.get(e.codigo, 400)


def _fallo(e: Exception, contexto: str):
    print(f"❌ Error en {contexto}: {e}")
    traceback.print_exc()
    return jsonify({"success": False, "error": "Error en el servidor"}), 500


@registro_bp.route('/registro', methods=['POST'])
def registro():
    d = request.get_json(silent=True) or {}
    try:
        res = svc.registrar(d.get('nombre'), d.get('email'), d.get('clave'), d.get('telefono'),
                            bool(d.get('acepta_terminos')), desde=d.get('desde'),
                            codigo_acceso=d.get('codigo_acceso'), ref=d.get('ref'),
                            invitacion=d.get('invitacion'))
        return jsonify({"success": True, "data": res}), 201
    except svc.RegistroError as e:
        return _error(e)
    except Exception as e:
        return _fallo(e, 'registro')


@registro_bp.route('/invitacion/<path:token>', methods=['GET'])
def ver_invitacion(token: str):
    """Link de un toque de la beta (WhatsApp): nombre sugerido y celular enmascarado (público)."""
    from src.services import beta_whatsapp_service as beta
    try:
        datos = beta.invitacion(token)
    except Exception as e:
        return _fallo(e, 'ver_invitacion')
    if not datos:
        return jsonify({"success": False, "code": "vencido",
                        "error": "Tu link de invitación venció. Escríbenos por WhatsApp y te mandamos otro."}), 400
    return jsonify({"success": True, "data": datos})


@registro_bp.route('/codigo-acceso', methods=['POST'])
@require_chat_auth
def canjear_codigo_acceso():
    """El código de la beta para una cuenta que ya existe (Mi cuenta › Plan)."""
    from src.services import codigos_acceso_service as codigos
    d = request.get_json(silent=True) or {}
    try:
        return jsonify({"success": True, "data": codigos.canjear(request.chat_user['id'], d.get('codigo'))})
    except codigos.CodigoError as e:
        estado = 409 if e.codigo in ("ya_usado", "ya_fundador", "sin_cupos") else 400
        return jsonify({"success": False, "code": e.codigo, "error": e.mensaje}), estado
    except Exception as e:
        return _fallo(e, 'canjear_codigo_acceso')


@registro_bp.route('/telefono/codigo', methods=['POST'])
@require_chat_auth
def enviar_codigo():
    d = request.get_json(silent=True) or {}
    try:
        canal = d.get('canal') if d.get('canal') in ('whatsapp', 'sms') else None
        return jsonify({"success": True, "data": svc.enviar_codigo(request.chat_user['id'], d.get('telefono'), canal)})
    except svc.RegistroError as e:
        return _error(e)
    except Exception as e:
        return _fallo(e, 'enviar_codigo')


@registro_bp.route('/telefono/verificar', methods=['POST'])
@require_chat_auth
def verificar():
    d = request.get_json(silent=True) or {}
    try:
        return jsonify({"success": True, "data": svc.verificar_codigo(request.chat_user['id'], str(d.get('codigo') or ''))})
    except svc.RegistroError as e:
        return _error(e)
    except Exception as e:
        return _fallo(e, 'verificar_codigo')


@registro_bp.route('/clave/codigo', methods=['POST'])
def clave_codigo():
    from src.services import clave_service
    d = request.get_json(silent=True) or {}
    try:
        return jsonify({"success": True, "data": clave_service.solicitar(d.get('usuario'), request.remote_addr)})
    except svc.RegistroError as e:
        return _error(e)
    except Exception as e:
        return _fallo(e, 'clave_codigo')


@registro_bp.route('/clave/restablecer', methods=['POST'])
def clave_restablecer():
    from src.services import clave_service
    d = request.get_json(silent=True) or {}
    try:
        return jsonify({"success": True,
                        "data": clave_service.restablecer(d.get('usuario'), d.get('codigo'), d.get('clave'))})
    except svc.RegistroError as e:
        return _error(e)
    except Exception as e:
        return _fallo(e, 'clave_restablecer')
