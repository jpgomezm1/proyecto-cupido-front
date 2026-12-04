"""
Admin › Ventas: la lista de agentes para la línea de WhatsApp de ventas (solo
outbound, para conseguir reuniones) y el plan Fundador. Lógica en
services/ventas_service.py y services/fundador_service.py.

    GET  /api/admin/ventas/agentes?estado=&fuente=&q=&limite=&offset=&remitente=
    GET  /api/admin/ventas/hoy                      → a quién llamar hoy
    GET  /api/admin/ventas/agentes/<tel>/historial
    POST /api/admin/ventas/agentes                  {fuente, filas: [{nombre, telefono}]}
    POST /api/admin/ventas/agentes/<tel>            {estado?, notas?, reunion_at?}
    POST /api/admin/ventas/agentes/<tel>/enviado    {texto?}
    POST /api/admin/ventas/agentes/<tel>/gancho     → recalcula el gancho
    POST /api/admin/ventas/agentes/<tel>/fundador   {referencia?, forzar?}
    POST /api/admin/ventas/sembrar                  → agrega celulares nuevos y sincroniza estados

Protegido con el JWT del admin (`proteger_admin` en main.py): trae celulares de agentes.
"""

import traceback

from flask import Blueprint, jsonify, request

from src.services import ventas_service as ventas
from src.services.fundador_service import FundadorError

admin_ventas_bp = Blueprint('admin_ventas', __name__, url_prefix='/api/admin/ventas')


def _ok(data):
    return jsonify({"success": True, "data": data})


def _admin() -> str:
    from src.api.access import admin_actual
    return (admin_actual() or {}).get('email') or 'admin'


def _fallo(e: Exception, contexto: str):
    if isinstance(e, (ventas.VentasError, FundadorError)):
        return jsonify({"success": False, "error": e.mensaje, "codigo": e.codigo}), 400
    print(f"❌ Error en admin_ventas/{contexto}: {e}")
    traceback.print_exc()
    return jsonify({"success": False, "error": "Error en el servidor"}), 500


def _int(nombre: str, defecto: int, maximo: int = 200) -> int:
    try:
        return max(0, min(maximo, int(request.args.get(nombre, defecto))))
    except (TypeError, ValueError):
        return defecto


@admin_ventas_bp.route('/agentes', methods=['GET'])
def listar():
    try:
        return _ok(ventas.listar(
            estado=request.args.get('estado') or None, fuente=request.args.get('fuente') or None,
            q=(request.args.get('q') or '').strip() or None, limite=_int('limite', 50) or 50,
            offset=_int('offset', 0, 100_000), remitente=(request.args.get('remitente') or '').strip()[:40]))
    except Exception as e:  # noqa: BLE001
        return _fallo(e, 'listar')


@admin_ventas_bp.route('/hoy', methods=['GET'])
def hoy():
    try:
        return _ok(ventas.hoy())
    except Exception as e:  # noqa: BLE001
        return _fallo(e, 'hoy')


@admin_ventas_bp.route('/agentes/<tel>/historial', methods=['GET'])
def historial(tel: str):
    try:
        return _ok(ventas.historial(tel))
    except Exception as e:  # noqa: BLE001
        return _fallo(e, 'historial')


@admin_ventas_bp.route('/agentes', methods=['POST'])
def agregar():
    body = request.get_json(silent=True) or {}
    filas = body.get('filas') or []
    if not isinstance(filas, list) or not filas or len(filas) > 500:
        return jsonify({"success": False, "error": "Manda entre 1 y 500 filas."}), 400
    try:
        return _ok(ventas.agregar(filas, body.get('fuente') or 'otro', admin=_admin()))
    except Exception as e:  # noqa: BLE001
        return _fallo(e, 'agregar')


@admin_ventas_bp.route('/agentes/<tel>', methods=['POST'])
def actualizar(tel: str):
    body = request.get_json(silent=True) or {}
    cambios = {k: body[k] for k in ('estado', 'notas', 'reunion_at') if k in body}
    try:
        return _ok(ventas.actualizar(tel, cambios, admin=_admin()))
    except Exception as e:  # noqa: BLE001
        return _fallo(e, 'actualizar')


@admin_ventas_bp.route('/agentes/<tel>/enviado', methods=['POST'])
def enviado(tel: str):
    body = request.get_json(silent=True) or {}
    try:
        return _ok(ventas.marcar_enviado(tel, body.get('texto'), admin=_admin()))
    except Exception as e:  # noqa: BLE001
        return _fallo(e, 'enviado')


@admin_ventas_bp.route('/agentes/<tel>/gancho', methods=['POST'])
def gancho(tel: str):
    try:
        return _ok(ventas.recalcular(tel))
    except Exception as e:  # noqa: BLE001
        return _fallo(e, 'gancho')


@admin_ventas_bp.route('/agentes/<tel>/fundador', methods=['POST'])
def fundador(tel: str):
    body = request.get_json(silent=True) or {}
    try:
        return _ok(ventas.activar_fundador(tel, admin=_admin(), referencia=(body.get('referencia') or None),
                                           forzar=bool(body.get('forzar'))))
    except Exception as e:  # noqa: BLE001
        return _fallo(e, 'fundador')


@admin_ventas_bp.route('/sembrar', methods=['POST'])
def sembrar():
    try:
        return _ok(ventas.sembrar())
    except Exception as e:  # noqa: BLE001
        return _fallo(e, 'sembrar')


# ── WhatsApp (Kapso) e invitaciones a la beta (migración 089) ────────────────
# El módulo Admin › WhatsApp (mvp-tu360/src/pages/admin/whatsapp/). Las acciones sobre el agente
# (no le interesa, no escribirle más, notas) usan POST /agentes/<tel> de arriba.
#
#   GET  /api/admin/ventas/whatsapp/hilos?filtro=<vista>&q=   vistas: todos, sin_leer, respondieron, aceptaron,
#                                                         registrados, ia, escaladas, excluidos (con conteos)
#   GET  /api/admin/ventas/whatsapp/hilos/<id>          → mensajes, agente, gancho, eventos, cuenta (y lo marca leído)
#   POST /api/admin/ventas/whatsapp/hilos/<id>/responder {texto}   (solo dentro de las 24 h)
#   GET  /api/admin/ventas/whatsapp/prospectos?etapa=&q=&limite=&offset=   prospectos con su etapa
#   GET  /api/admin/ventas/whatsapp/rendimiento?dias=    presupuesto vs. enviados por día y el plan
#   GET  /api/admin/ventas/beta                          → campaña, embudo, la próxima tanda y el estado de la línea
#   POST /api/admin/ventas/beta                          {activa?, tope_diario?}

@admin_ventas_bp.route('/whatsapp/hilos', methods=['GET'])
def wa_hilos():
    from src.services import whatsapp_inbox_service as inbox
    try:
        return _ok(inbox.listar_hilos(filtro=request.args.get('filtro') or 'todos',
                                      q=(request.args.get('q') or '').strip()[:60] or None,
                                      limite=_int('limite', 150, 300) or 150))
    except Exception as e:  # noqa: BLE001
        return _fallo(e, 'wa_hilos')


@admin_ventas_bp.route('/whatsapp/prospectos', methods=['GET'])
def wa_prospectos():
    """Todos los prospectos con la etapa de su invitación (Admin › WhatsApp › Prospectos)."""
    from src.services import beta_whatsapp_service as beta
    try:
        return _ok(beta.prospectos(etapa=request.args.get('etapa') or None,
                                   q=(request.args.get('q') or '').strip()[:60] or None,
                                   limite=_int('limite', 50, 5000) or 50, offset=_int('offset', 0, 100000)))
    except Exception as e:  # noqa: BLE001
        return _fallo(e, 'wa_prospectos')


@admin_ventas_bp.route('/whatsapp/rendimiento', methods=['GET'])
def wa_rendimiento():
    """Por día: presupuesto vs. enviados, entregados, leídos, rebotados, respuestas y registros; y el plan."""
    from src.services import beta_whatsapp_service as beta
    try:
        return _ok(beta.rendimiento(dias=_int('dias', 14, 90) or 14))
    except Exception as e:  # noqa: BLE001
        return _fallo(e, 'wa_rendimiento')


@admin_ventas_bp.route('/whatsapp/hilos/<int:hid>', methods=['GET'])
def wa_hilo(hid: int):
    from src.services import whatsapp_inbox_service as inbox
    try:
        d = inbox.detalle(hid)
        if not d:
            return jsonify({"success": False, "error": "No existe esa conversación."}), 404
        return _ok(d)
    except Exception as e:  # noqa: BLE001
        return _fallo(e, 'wa_hilo')


@admin_ventas_bp.route('/whatsapp/hilos/<int:hid>/responder', methods=['POST'])
def wa_responder(hid: int):
    from src.services import whatsapp_inbox_service as inbox
    body = request.get_json(silent=True) or {}
    try:
        return _ok(inbox.responder(hid, str(body.get('texto') or '')[:4000], admin=_admin()))
    except ValueError as e:
        return jsonify({"success": False, "error": str(e)}), 400
    except Exception as e:  # noqa: BLE001
        return _fallo(e, 'wa_responder')


@admin_ventas_bp.route('/beta', methods=['GET'])
def beta_estado():
    from src.services import beta_whatsapp_service as beta
    from src.services import whatsapp_inbox_service as inbox
    try:
        linea = beta.linea()
        return _ok({"campana": beta.campana(linea.get("limite")), "metricas": inbox.metricas(_int('dias', 30, 120) or 30),
                    "proxima": beta.proxima_tanda(5), "linea": linea})
    except Exception as e:  # noqa: BLE001
        return _fallo(e, 'beta_estado')


@admin_ventas_bp.route('/beta', methods=['POST'])
def beta_configurar():
    from src.services import beta_whatsapp_service as beta
    body = request.get_json(silent=True) or {}
    try:
        return _ok(beta.configurar(activa=body.get('activa') if 'activa' in body else None,
                                   tope_diario=body.get('tope_diario') if 'tope_diario' in body else None,
                                   admin=_admin()))
    except ValueError as e:
        return jsonify({"success": False, "error": str(e)}), 400
    except Exception as e:  # noqa: BLE001
        return _fallo(e, 'beta_configurar')
