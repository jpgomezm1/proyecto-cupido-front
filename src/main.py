#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Servidor Flask para recibir webhooks de UltraMSG
"""

import sys
import io

# Configurar UTF-8 para evitar errores de encoding en Windows
if sys.platform == 'win32' and 'pytest' not in sys.modules:
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8')

from flask import Flask, request, jsonify
from flask_cors import CORS
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
import os
import json
from datetime import datetime
from dotenv import load_dotenv
from src.core.whatsapp_bot import WhatsAppBot
from src.api.properties import api_bp
from src.api.analytics import analytics_bp
from src.api.auth import auth_bp
from src.api.agents import agents_bp
from src.api.search import search_bp
from src.api.deals import deals_bp
from src.api.property_chat import property_chat_bp
from src.api.bulk_upload import bulk_bp
from src.api.conversations import conversations_bp
from src.api.analisis import analisis_bp
from src.api.chat_auth import chat_auth_bp
from src.api.listings import listings_bp
from src.api.share import share_bp
from src.api.chat_users_admin import chat_users_admin_bp
from src.api.shared_selections import shared_selections_bp
from src.api.favorites import favorites_bp
from src.api.transcribe import transcribe_bp
from src.api.ai_costs import ai_costs_bp
from src.api.system_health import system_health_bp
from src.api.activity import activity_bp
from src.api.whatsapp_groups import whatsapp_groups_bp
from src.api.pedidos import pedidos_bp
from src.api.dashboard import dashboard_bp
from src.api.dependencies import dependencies_bp
from src.api.alerts import alerts_bp
from src.api.share_analytics import share_analytics_bp
from src.api.feedback import feedback_bp
from src.api.platform_costs import platform_costs_bp
from src.api.suscripciones import suscripciones_chat_bp, suscripciones_admin_bp
from src.api.constructora import constructora_bp
from src.api.pagos import pagos_bp
from src.api.registro import registro_bp
from src.api.cuenta import cuenta_bp
from src.api.mapa import mapa_bp
from src.api.logros import logros_bp
from src.api.clientes import clientes_bp
from src.api.herramientas import herramientas_bp
from src.api.admin_negocio import admin_negocio_bp
from src.api.admin_agentes import admin_agentes_bp
from src.api.valorador import valorador_bp
from src.api.indice import indice_bp
from src.api.admin_ventas import admin_ventas_bp
from src.api.kapso_webhook import kapso_webhook_bp
from src.api.admin_instagram import admin_instagram_bp
import sentry_sdk
from sentry_sdk.integrations.flask import FlaskIntegration
from sentry_sdk.integrations.rq import RqIntegration
import newrelic.agent

load_dotenv()

# Inicializar Sentry para error tracking y performance monitoring
sentry_dsn = os.getenv('SENTRY_DSN')
if sentry_dsn:
    sentry_sdk.init(
        dsn=sentry_dsn,
        integrations=[
            FlaskIntegration(),
            RqIntegration(),
        ],
        traces_sample_rate=0.1,  # 10% de requests para performance monitoring
        profiles_sample_rate=0.1,  # 10% para profiling
        environment=os.getenv('FLASK_ENV', 'production'),
        send_default_pii=False,  # No enviar datos personales
    )
    print("[OK] Sentry inicializado para error tracking")

app = Flask(__name__)

# Habilitar CORS para permitir peticiones desde el frontend.
# El dominio público sale de FYNDER_FRONTEND_URL (con y sin www); el de Netlify
# se mantiene para que los links viejos sigan funcionando.
def _origenes_frontend():
    from src.services.textutils import FRONTEND_URL
    origenes = {
        "https://fyndercol.netlify.app",
        "https://dash-admin-hrjg.netlify.app",
        FRONTEND_URL,
    }
    # Orígenes locales solo en desarrollo: en producción (Heroku, DYNO) un sitio
    # en localhost no debe poder llamar la API con credenciales.
    if not os.getenv("DYNO") or os.getenv("CORS_PERMITIR_LOCALHOST") == "1":
        origenes |= {"http://localhost:8080", "http://localhost:5173", "http://localhost:4242"}
    esquema, _, host = FRONTEND_URL.partition("://")
    if host:
        origenes.add(f"{esquema}://{host[4:]}" if host.startswith("www.") else f"{esquema}://www.{host}")
    return sorted(origenes)


CORS(app,
     origins=_origenes_frontend(),
     supports_credentials=True,
     allow_headers=["Content-Type", "Authorization"],
     methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])

# Rate limiting para prevenir abuso (DoS, brute force)
# Usa Redis en produccion, memoria en desarrollo
# IMPORTANTE: Excluir OPTIONS requests para no bloquear CORS preflight
def rate_limit_key_func():
    """
    Key function que obtiene la IP del cliente para rate limiting.
    - Excluye OPTIONS requests (CORS preflight)
    - Maneja correctamente proxies de Heroku (X-Forwarded-For)
    - Retorna IP por defecto si no puede determinar el cliente
    """
    if request.method == 'OPTIONS':
        return None  # None = no aplicar rate limit

    # Heroku agrega la IP real del cliente AL FINAL de X-Forwarded-For. Lo que
    # venga antes lo puede escribir el cliente (falsificable), así que se usa la
    # última entrada.
    forwarded_for = request.headers.get('X-Forwarded-For', '')
    if forwarded_for:
        client_ip = forwarded_for.split(',')[-1].strip()
        if client_ip:
            return client_ip

    # Fallback a get_remote_address
    remote_addr = get_remote_address()
    if remote_addr:
        return remote_addr

    # Ultimo fallback - usar IP genérica para no romper el rate limiter
    # Esto agrupa todos los requests sin IP identificable
    return "unknown-client"

# Configurar storage para rate limiter
# Heroku Redis usa certificados auto-firmados, necesita ssl_cert_reqs=None
redis_url = os.getenv('REDIS_URL')
if redis_url and redis_url.startswith('rediss://'):
    # Redis con SSL (Heroku) - agregar parametro para certificados auto-firmados
    storage_uri = f"{redis_url}?ssl_cert_reqs=none"
elif redis_url:
    storage_uri = redis_url
else:
    storage_uri = 'memory://'

limiter = Limiter(
    app=app,
    key_func=rate_limit_key_func,
    default_limits=["5000 per day", "500 per hour"],
    storage_uri=storage_uri,
    # Si Redis no responde, se sigue atendiendo (con límites en memoria) en vez
    # de devolver 500 en todas las rutas.
    swallow_errors=True,
    in_memory_fallback_enabled=True,
)
print("[OK] Rate limiter inicializado")

# Blueprints de administración: exigen el JWT del admin (traen contactos de
# agentes, que es lo que Fynder cobra). Va ANTES de registrarlos. Las rutas en
# `publicos` las usan páginas públicas / del chat o no pueden mandar headers
# (EventSource, links de descarga). Escape: ADMIN_GUARD_ENFORCE=false (solo log).
from src.api.access import proteger_admin
for _bp, _publicos in (
    (agents_bp, ()),
    (analytics_bp, ('get_market_prices',)),
    (activity_bp, ()),
    (dashboard_bp, ()),
    (deals_bp, ()),
    (system_health_bp, ()),
    (whatsapp_groups_bp, ()),
    (pedidos_bp, ()),
    (ai_costs_bp, ()),
    (alerts_bp, ()),
    (platform_costs_bp, ()),
    (bulk_bp, ('get_progress', 'get_status', 'download_template_propias',
               'download_template_externas')),
    (share_analytics_bp, ('track_event',)),
    (admin_negocio_bp, ()),
    (admin_agentes_bp, ()),
    (admin_ventas_bp, ()),
    (admin_instagram_bp, ()),
    (dependencies_bp, ()),
):
    proteger_admin(_bp, _publicos)

# Registrar blueprints de la API
app.register_blueprint(api_bp)
app.register_blueprint(analytics_bp)
app.register_blueprint(auth_bp)
app.register_blueprint(agents_bp)
app.register_blueprint(search_bp)
app.register_blueprint(deals_bp)
app.register_blueprint(property_chat_bp)
app.register_blueprint(bulk_bp)
app.register_blueprint(conversations_bp)
app.register_blueprint(analisis_bp)
app.register_blueprint(chat_auth_bp)
app.register_blueprint(listings_bp)
app.register_blueprint(share_bp)
app.register_blueprint(chat_users_admin_bp)
app.register_blueprint(shared_selections_bp)
app.register_blueprint(favorites_bp)
app.register_blueprint(transcribe_bp)
app.register_blueprint(ai_costs_bp)
app.register_blueprint(system_health_bp)
app.register_blueprint(activity_bp)
app.register_blueprint(whatsapp_groups_bp)
app.register_blueprint(pedidos_bp)
app.register_blueprint(dashboard_bp)
app.register_blueprint(dependencies_bp)
app.register_blueprint(alerts_bp)
app.register_blueprint(share_analytics_bp)
app.register_blueprint(feedback_bp)
app.register_blueprint(platform_costs_bp)
app.register_blueprint(suscripciones_chat_bp)
app.register_blueprint(suscripciones_admin_bp)
app.register_blueprint(pagos_bp)
app.register_blueprint(registro_bp)
app.register_blueprint(cuenta_bp)
app.register_blueprint(mapa_bp)
app.register_blueprint(logros_bp)
app.register_blueprint(clientes_bp)
app.register_blueprint(herramientas_bp)
app.register_blueprint(admin_negocio_bp)
app.register_blueprint(admin_agentes_bp)
app.register_blueprint(valorador_bp)
app.register_blueprint(indice_bp)
app.register_blueprint(admin_ventas_bp)
app.register_blueprint(kapso_webhook_bp)   # público y firmado (HMAC de Kapso)
app.register_blueprint(admin_instagram_bp)
app.register_blueprint(constructora_bp)

# Límites estrictos en lo que llama a la IA sin sesión (el chat del inmueble lo
# usa el comprador en la página pública): por IP, para que no se pueda abusar.
for _ep, _lim in (
    ("property_chat.chat_with_property", "15 per hour;60 per day"),
    ("property_chat.chat_with_property_by_slug", "15 per hour;60 per day"),
    ("api.improve_description", "60 per hour"),
    ("transcribe.transcribe_audio", "60 per hour"),
    ("herramientas.fotos_mejorar", "20 per hour"),
    # Directorio de agentes y selecciones: evita recorrer ids en bloque.
    ("chat_auth.get_agent_public_info", "60 per hour;300 per day"),
    ("shared_selections.create_selection", "60 per hour"),
    ("shared_selections.generate_pdf", "10 per hour"),
    ("shared_selections.interes_cliente", "60 per hour;200 per day"),
    # Fuerza bruta de claves.
    ("auth.login", "5 per minute;30 per hour"),
    ("chat_auth.login", "8 per minute;40 per hour"),
    ("registro.clave_codigo", "5 per hour;20 per day"),
    ("registro.clave_restablecer", "10 per hour;30 per day"),
    # Valorador público: cada valoración consulta la base y cada contacto manda un WhatsApp.
    ("valorador.valorar", "30 per hour;100 per day"),
    ("valorador.contacto", "6 per hour;15 per day"),
    ("valorador.verificar", "20 per hour"),
    ("valorador.barrios", "300 per hour"),
):
    if _ep in app.view_functions:
        app.view_functions[_ep] = limiter.limit(_lim)(app.view_functions[_ep])

# Inicializar bot
bot = WhatsAppBot()

# Directorio para logs de webhooks
WEBHOOK_LOGS_DIR = "logs"
os.makedirs(WEBHOOK_LOGS_DIR, exist_ok=True)


def log_webhook(data: dict, response: dict):
    """Guardar log del webhook para debugging"""
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    log_file = os.path.join(WEBHOOK_LOGS_DIR, f"webhook_{timestamp}.json")

    log_data = {
        'timestamp': datetime.now().isoformat(),
        'request': data,
        'response': response
    }

    try:
        with open(log_file, 'w', encoding='utf-8') as f:
            json.dump(log_data, f, indent=2, ensure_ascii=False)
    except Exception as e:
        print(f"⚠️  Error guardando log: {e}")


@app.route('/')
def home():
    """Endpoint raíz - información del servidor"""
    return jsonify({
        'status': 'running',
        'service': 'WhatsApp Bot - TU360 Property Search',
        'version': '2.0.0',
        'endpoints': {
            'whatsapp': {
                'webhook': '/webhook (POST)',
                'health': '/health (GET)',
                'test': '/test (POST)',
                'send': '/send (POST)',
                'search': '/search (POST)'
            },
            'api': {
                'properties': '/api/properties (GET)',
                'property_by_slug': '/api/properties/:slug (GET)',
                'property_images': '/api/property-images (GET)',
                'property_images_by_id': '/api/property-images/:property_id (GET)',
                'health': '/api/health (GET)'
            },
            'deals': {
                'list': '/api/deals (GET)',
                'create': '/api/deals (POST)',
                'detail': '/api/deals/:id (GET)',
                'update_estado': '/api/deals/:id/estado (PUT)',
                'add_activity': '/api/deals/:id/actividad (POST)',
                'pipeline': '/api/deals/pipeline (GET)',
                'stats': '/api/deals/stats (GET)',
                'contactos': '/api/deals/contactos (GET)'
            }
        }
    })


@app.route('/health')
def health():
    """Endpoint de health check"""
    base_ok = True
    try:
        from src.services.db import get_db, scalar
        with get_db() as db:
            scalar(db.cursor, "SELECT 1")
    except Exception:  # noqa: BLE001
        base_ok = False
    return jsonify({
        'status': 'healthy' if base_ok else 'degraded',
        'database': base_ok,
        'timestamp': datetime.now().isoformat(),
        'bot_initialized': bot is not None
    }), 200 if base_ok else 503


@app.route('/webhook', methods=['POST'])
@limiter.limit("100 per minute")  # Alto para webhooks legitimos de UltraMSG
def webhook():
    """
    Endpoint para recibir webhooks de UltraMSG

    UltraMSG envía los mensajes entrantes a este endpoint.
    El formato típico incluye: from, body, type, id, etc.
    """
    # Token secreto (ULTRAMSG_WEBHOOK_TOKEN): configura en UltraMSG la URL
    # .../webhook?token=<valor>. Sin la variable se acepta (con aviso) para no
    # cortar el bot mientras se configura.
    esperado = os.getenv('ULTRAMSG_WEBHOOK_TOKEN')
    if esperado:
        import hmac
        if not hmac.compare_digest(request.args.get('token', ''), esperado):
            return jsonify({'status': 'error', 'error': 'token inválido'}), 403
    else:
        print("⚠️ /webhook sin ULTRAMSG_WEBHOOK_TOKEN: cualquiera puede simular mensajes")

    # === FASE 3: New Relic - webhook recibido ===
    newrelic.agent.record_custom_metric('Custom/Webhook/Received', 1)

    try:
        # Obtener datos del webhook
        webhook_data = request.get_json() if request.is_json else request.form.to_dict()

        # Procesar mensaje con el bot (el bot decide qué loguear)
        response = bot.handle_incoming_message(webhook_data)

        # === FASE 3: New Relic - metricas por tipo de respuesta ===
        status = response.get('status', 'unknown')
        if status == 'queued':
            newrelic.agent.record_custom_metric('Custom/Webhook/Queued', 1)
        elif status == 'captacion_exitosa':
            newrelic.agent.record_custom_metric('Custom/Webhook/CapturaDirecta', 1)
        elif status == 'captacion_error':
            newrelic.agent.record_custom_metric('Custom/Webhook/CapturaError', 1)
        elif status == 'ignored':
            newrelic.agent.record_custom_metric('Custom/Webhook/Ignored', 1)

        # Solo loguear captaciones exitosas o errores
        if response.get('status') in ['captacion_exitosa', 'captacion_error', 'error']:
            log_webhook(webhook_data, response)

        return jsonify({
            'status': 'success',
            'processed': True,
            'response': response
        }), 200

    except Exception as e:
        # === FASE 3: New Relic - error en webhook ===
        newrelic.agent.record_custom_metric('Custom/Webhook/Exception', 1)

        print(f"❌ Error procesando webhook: {e}")
        import traceback
        traceback.print_exc()

        return jsonify({
            'status': 'error',
            'error': str(e)
        }), 500


@app.route('/test', methods=['POST'])
def test():
    """
    Endpoint de prueba para simular un webhook
    Útil para testing sin necesidad de mensajes reales de WhatsApp
    """
    from src.api.access import es_admin
    if not es_admin():
        return jsonify({'status': 'error', 'error': 'Solo administradores'}), 401
    try:
        data = request.get_json()

        if not data:
            return jsonify({
                'status': 'error',
                'message': 'No se recibieron datos'
            }), 400

        # Simular webhook
        print("\n🧪 TEST WEBHOOK SIMULADO\n")
        response = bot.handle_incoming_message(data)

        return jsonify({
            'status': 'success',
            'test': True,
            'response': response
        }), 200

    except Exception as e:
        print(f"❌ Error en test: {e}")
        return jsonify({
            'status': 'error',
            'error': str(e)
        }), 500


@app.route('/send', methods=['POST'])
def send():
    """
    Endpoint para enviar mensajes manualmente (útil para testing)

    Body JSON:
    {
        "to": "+573001234567",
        "message": "Hola, esto es una prueba"
    }
    """
    from src.api.access import es_admin
    if not es_admin():
        return jsonify({'status': 'error', 'error': 'Solo administradores'}), 401
    try:
        data = request.get_json()

        if not data or 'to' not in data or 'message' not in data:
            return jsonify({
                'status': 'error',
                'message': 'Faltan campos requeridos: to, message'
            }), 400

        to = data['to']
        message = data['message']

        result = bot.send_message(to, message)

        return jsonify({
            'status': 'success',
            'result': result
        }), 200

    except Exception as e:
        print(f"❌ Error enviando mensaje: {e}")
        return jsonify({
            'status': 'error',
            'error': str(e)
        }), 500


@app.route('/search', methods=['POST'])
def search():
    """
    Endpoint para buscar propiedades y enviar resultados

    Body JSON:
    {
        "to": "+573001234567",
        "query": "Busco apto en Laureles, 2 habitaciones, hasta 500 millones"
    }
    """
    from src.api.access import es_admin
    if not es_admin():
        return jsonify({'status': 'error', 'error': 'Solo administradores'}), 401
    try:
        data = request.get_json()

        if not data or 'to' not in data or 'query' not in data:
            return jsonify({
                'status': 'error',
                'message': 'Faltan campos requeridos: to, query'
            }), 400

        to = data['to']
        query = data['query']

        print(f"\n🔍 Búsqueda solicitada para: {to}")
        print(f"📝 Query: {query}\n")

        success = bot.send_search_results(to, query)

        return jsonify({
            'status': 'success' if success else 'error',
            'sent': success
        }), 200 if success else 500

    except Exception as e:
        print(f"❌ Error en búsqueda: {e}")
        return jsonify({
            'status': 'error',
            'error': str(e)
        }), 500


if __name__ == '__main__':
    print("=" * 80)
    print("  🤖 WHATSAPP BOT SERVER - TU360 PROPERTY SEARCH")
    print("=" * 80)
    print(f"  Instance ID: {bot.instance_id}")
    print(f"  Base URL: {bot.base_url}")
    print("=" * 80)
    print("\n📋 Endpoints disponibles:")
    print("  • GET  /         - Información del servidor")
    print("  • GET  /health   - Health check")
    print("  • POST /webhook  - Recibir mensajes de WhatsApp (configurar en UltraMSG)")
    print("  • POST /test     - Test webhook simulado")
    print("  • POST /send     - Enviar mensaje manual")
    print("  • POST /search   - Buscar propiedades y enviar resultados")
    print("\n" + "=" * 80)
    print("🌐 Para exponer el servidor públicamente, usa:")
    print("   • ngrok http 5000")
    print("   • localtunnel (lt --port 5000)")
    print("   • serveo.net")
    print("=" * 80 + "\n")

    # Obtener puerto de variable de entorno o usar 5050 por defecto
    port = int(os.environ.get('PORT', 5050))

    # Correr servidor
    # debug mode controlado por variable de entorno (seguro para produccion)
    DEBUG_MODE = os.getenv('FLASK_DEBUG', 'false').lower() == 'true'
    # La revalidación de inventario corre en el worker (worker.py), no aquí.
    app.run(host='0.0.0.0', port=port, debug=DEBUG_MODE)
