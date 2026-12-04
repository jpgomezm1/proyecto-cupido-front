"""
Worker para procesar jobs de Redis Queue.
Ejecutar con: python worker.py
"""
import os
from datetime import datetime
import redis
from rq import Worker, Queue
import sentry_sdk
from sentry_sdk.integrations.rq import RqIntegration

# Inicializar Sentry para el worker
sentry_dsn = os.getenv('SENTRY_DSN')
if sentry_dsn:
    sentry_sdk.init(
        dsn=sentry_dsn,
        integrations=[RqIntegration()],
        traces_sample_rate=0.1,
        environment=os.getenv('FLASK_ENV', 'production'),
    )
    print("[WORKER] Sentry inicializado")

redis_url = os.getenv('REDIS_URL', 'redis://localhost:6379')

# SSL fix para Heroku Redis (usa rediss:// con SSL)
if redis_url.startswith('rediss://'):
    conn = redis.from_url(redis_url, ssl_cert_reqs=None)
else:
    conn = redis.from_url(redis_url)

# Horario de los trabajos programados (nov-2026, costo de Neon): todos corren juntos a las :00 y
# :30, y de madrugada (de 12 a 6 a. m. de Bogotá) no corre nada. Así la base se apaga entre turnos
# y toda la noche, en vez de despertar cada 15 minutos. WORKER_HORAS cambia el horario
# («6-23» por defecto; «0-23» lo deja las 24 horas).
TZ_WORKER = "America/Bogota"
HORAS = os.getenv("WORKER_HORAS", "6-23")


def turno(minuto: str = "0,30", hora: str = HORAS) -> dict:
    """Disparador cron de APScheduler: a las :00 y :30 dentro del horario del worker."""
    return {"trigger": "cron", "minute": minuto, "hour": hora, "timezone": TZ_WORKER}


def _reportar(job: str, e: Exception) -> None:
    """Error de un job programado: al log y a Sentry (un print no lo ve nadie)."""
    print(f"[{job}] Error: {e}")
    try:
        import sentry_sdk
        sentry_sdk.capture_exception(e)
    except Exception:  # noqa: BLE001
        pass


if __name__ == '__main__':
    print(f"[WORKER] Iniciando worker...")
    print(f"[WORKER] Redis URL: {redis_url[:30]}...")

    # Crear la cola con la conexión
    queue = Queue('captures', connection=conn)

    # Revalidación continua del inventario (acuerdo de frescura ≤ 8 días).
    # Corre en un hilo del proceso padre; los jobs de RQ van en procesos hijos.
    if os.getenv('REVALIDACION_ENABLED', 'true').lower() == 'true':
        from apscheduler.schedulers.background import BackgroundScheduler
        from src.services.disponibilidad_service import revalidar_lote

        def _revalidar():
            try:
                print(f"[REVALIDACION] {revalidar_lote()}")
            except Exception as e:  # noqa: BLE001 — nunca tumbar el worker
                _reportar("REVALIDACION", e)

        scheduler = BackgroundScheduler()
        scheduler.add_job(_revalidar, **turno(), id='revalidacion', max_instances=1, coalesce=True)
        scheduler.start()
        print(f"[WORKER] Revalidación de inventario programada (:00 y :30, {HORAS} h)")

    # Criterios de los pedidos nuevos con IA (búsqueda inversa inmueble -> compradores).
    if os.getenv('PEDIDOS_IA_ENABLED', 'true').lower() == 'true':
        from apscheduler.schedulers.background import BackgroundScheduler
        from src.services.pedidos_ia import estructurar_pendientes

        def _pedidos():
            try:
                print(f"[PEDIDOS-IA] {estructurar_pendientes(limit=100, concurrencia=4)}")
            except Exception as e:  # noqa: BLE001 — nunca tumbar el worker
                _reportar("PEDIDOS-IA", e)

        sched_pedidos = BackgroundScheduler()
        sched_pedidos.add_job(_pedidos, **turno(), id='pedidos_ia', max_instances=1, coalesce=True)
        sched_pedidos.start()
        print("[WORKER] Estructuración de pedidos programada (:00 y :30)")

    # Fichas del buscador v3 para inmuebles nuevos o editados: reglas primero
    # (gratis) e IA solo si falta lo esencial. FICHAS_IA=false las deja solo con reglas.
    if os.getenv('FICHAS_ENABLED', 'true').lower() == 'true':
        from apscheduler.schedulers.background import BackgroundScheduler
        from src.services.ficha_service import enriquecer

        def _fichas():
            try:
                con_ia = os.getenv('FICHAS_IA', 'true').lower() == 'true'
                print(f"[FICHAS] {enriquecer(limite=60, hilos=3, con_ia=con_ia)}")
            except Exception as e:  # noqa: BLE001 — nunca tumbar el worker
                _reportar("FICHAS", e)

        sched_fichas = BackgroundScheduler()
        sched_fichas.add_job(_fichas, **turno(), id='fichas', max_instances=1, coalesce=True)
        sched_fichas.start()
        print("[WORKER] Fichas del buscador programadas (:00 y :30)")

    # Embeddings de los activos que no lo tienen (el puntaje semántico del buscador v3).
    # Solo el texto, sin análisis de fotos: ~USD 0,02 por millón de tokens.
    if os.getenv('EMBEDDINGS_ENABLED', 'true').lower() == 'true':
        from apscheduler.schedulers.background import BackgroundScheduler
        from src.core.property_processor import embeddings_pendientes

        def _embeddings():
            try:
                print(f"[EMBEDDINGS] {embeddings_pendientes(limite=300)}")
            except Exception as e:  # noqa: BLE001 — nunca tumbar el worker
                _reportar("EMBEDDINGS", e)

        sched_emb = BackgroundScheduler()
        sched_emb.add_job(_embeddings, **turno(), id='embeddings', max_instances=1, coalesce=True)
        sched_emb.start()
        print("[WORKER] Embeddings pendientes programados (:00 y :30)")

    # El mismo inmueble de varios agentes (migración 076): huella de las portadas nuevas y grupos.
    # Sin IA: descarga la portada y calcula un dHash. ~400 por turno.
    if os.getenv('DUPLICADOS_ENABLED', 'true').lower() == 'true':
        from apscheduler.schedulers.background import BackgroundScheduler
        from src.services import duplicados_service

        def _duplicados():
            try:
                print(f"[DUPLICADOS] {duplicados_service.trabajar()}")
            except Exception as e:  # noqa: BLE001 — nunca tumbar el worker
                _reportar("DUPLICADOS", e)

        sched_dup = BackgroundScheduler()
        sched_dup.add_job(_duplicados, **turno(), id='duplicados', max_instances=1, coalesce=True)
        sched_dup.start()
        print("[WORKER] Duplicados entre agentes programados (:00 y :30)")

    # Gastos de la operación y cuenta con el socio (migración 087): TRM, IA y fijos, 3 veces al día.
    if os.getenv('GASTOS_ENABLED', 'true').lower() == 'true':
        from apscheduler.schedulers.background import BackgroundScheduler
        from src.services import gastos_service

        def _gastos():
            try:
                gastos_service.sincronizar()
            except Exception as e:  # noqa: BLE001 — nunca tumbar el worker
                _reportar("GASTOS", e)

        sched_gastos = BackgroundScheduler()
        sched_gastos.add_job(_gastos, **turno("15", "7,13,20"), id='gastos', max_instances=1, coalesce=True)
        sched_gastos.start()
        print("[WORKER] Gastos y cuenta con el socio programados (7:15, 13:15 y 20:15)")

    # Alarma si deja de entrar inventario de los grupos (ago–oct 2026 estuvo caída 9 semanas sin aviso).
    if os.getenv('CAPTURA_ALERTA_ENABLED', 'true').lower() == 'true':
        from apscheduler.schedulers.background import BackgroundScheduler
        from src.services import captura_salud

        def _salud_captura():
            try:
                r = captura_salud.revisar()
                if r.get("caida"):
                    print(f"[CAPTURA] {r}")
                captura_salud.revisar_whatsapp()   # la instancia de UltraMSG, cada hora y todos los días
            except Exception as e:  # noqa: BLE001 — nunca tumbar el worker
                _reportar("CAPTURA", e)

        sched_cap = BackgroundScheduler()
        sched_cap.add_job(_salud_captura, **turno("0"), id='salud_captura', max_instances=1, coalesce=True)
        sched_cap.start()
        print("[WORKER] Alarma de captura programada (cada hora en punto)")

    # Alertas de cruce: inmuebles nuevos y cambios de precio contra los clientes de
    # cada agente (sin IA: SQL y el puntaje del buscador), y su resumen por correo.
    if os.getenv('ALERTAS_ENABLED', 'true').lower() == 'true':
        from apscheduler.schedulers.background import BackgroundScheduler
        from src.services import alertas_service

        def _alertas():
            # Barrio normalizado de lo nuevo (inmuebles y pedidos) antes de cruzar.
            try:
                from src.services import barrios_service
                print(f"[BARRIOS] {barrios_service.asignar_pendientes()}")
            except Exception as e:  # noqa: BLE001 — sin la migración 059 sigue todo igual
                _reportar("BARRIOS", e)
            # Por separado: si generar falla, los resúmenes pendientes igual salen.
            try:
                print(f"[ALERTAS] {alertas_service.generar()}")
            except Exception as e:  # noqa: BLE001 — nunca tumbar el worker
                _reportar("ALERTAS", e)
            try:
                print(f"[ALERTAS] correo {alertas_service.enviar_resumenes()}")
            except Exception as e:  # noqa: BLE001
                _reportar("ALERTAS-CORREO", e)
            # Leads de las constructoras: pedidos nuevos que encajan con su inventario, validados con Jev.
            try:
                from src.services import constructora_service
                print(f"[CONSTRUCTORA] {constructora_service.detectar()}")
                print(f"[CONSTRUCTORA] resumen {constructora_service.enviar_resumenes()}")
            except Exception as e:  # noqa: BLE001 — sin la migración 085 no hace nada
                _reportar("CONSTRUCTORA", e)
            # Encargos de Findy (mismo ciclo: también es SQL y puntaje, sin IA).
            try:
                from src.services import encargos_service
                print(f"[ENCARGOS] {encargos_service.correr()}")
            except Exception as e:  # noqa: BLE001
                _reportar("ENCARGOS", e)

        sched_alertas = BackgroundScheduler()
        sched_alertas.add_job(_alertas, **turno(), id='alertas', max_instances=1, coalesce=True)
        sched_alertas.start()
        print("[WORKER] Alertas de cruce programadas (:00 y :30)")

    # Correos de recordatorio del plan (por vencer / vencido), idempotentes.
    if os.getenv('CORREOS_RECORDATORIO_ENABLED', 'true').lower() == 'true':
        from apscheduler.schedulers.background import BackgroundScheduler
        from src.services.correo_service import recordatorios_activacion, recordatorios_plan

        def _recordatorios():
            try:
                print(f"[CORREOS] Recordatorios de plan: {recordatorios_plan()}")
            except Exception as e:  # noqa: BLE001 — nunca tumbar el worker
                _reportar("CORREOS", e)
            # La Vitrina: candidatos a diario; el lunes se publica la semana (idempotente).
            try:
                from src.services import vitrina_service
                print(f"[VITRINA] candidatos {vitrina_service.proponer()}")
                if datetime.now().weekday() == 0 and datetime.now().hour >= 6:
                    print(f"[VITRINA] {vitrina_service.publicar_semana()}")
            except Exception as e:  # noqa: BLE001
                _reportar("VITRINA", e)
            # Índice Fynder: el 1 o 2 de cada mes se calcula el mes que cerró (borrador para el admin).
            try:
                from src.services import indice_service
                r = indice_service.cerrar_mes_si_falta()
                if r:
                    print(f"[INDICE] {r}")
            except Exception as e:  # noqa: BLE001 — sin la migración 064 sigue todo igual
                _reportar("INDICE", e)
            if os.getenv('CORREOS_ACTIVACION_ENABLED', 'true').lower() == 'true':
                try:
                    print(f"[CORREOS] Activación: {recordatorios_activacion()}")
                except Exception as e:  # noqa: BLE001
                    _reportar("CORREOS", e)

        sched_correos = BackgroundScheduler()
        sched_correos.add_job(_recordatorios, **turno("0", "6,12,18"), id='correos_plan', max_instances=1, coalesce=True)
        sched_correos.start()
        print("[WORKER] Recordatorios de plan programados (6 a. m., 12 m. y 6 p. m.)")

    # Conciliación de pagos de Wompi: los que quedaron pendientes o rechazados.
    if os.getenv('PAGOS_RECONCILIAR_ENABLED', 'true').lower() == 'true':
        from apscheduler.schedulers.background import BackgroundScheduler
        from src.services.pagos_service import reconciliar

        def _reconciliar():
            try:
                print(f"[PAGOS] Conciliación: {reconciliar()}")
            except Exception as e:  # noqa: BLE001 — nunca tumbar el worker
                _reportar("PAGOS", e)

        def _renovar():
            # Renovación automática con tarjeta (R19): cobra un día antes de vencer, con reintentos.
            try:
                from src.services import renovacion_service
                print(f"[PAGOS] Renovación automática: {renovacion_service.renovar()}")
            except Exception as e:  # noqa: BLE001 — nunca tumbar el worker
                _reportar("RENOVACION", e)

        sched_pagos = BackgroundScheduler()
        # El webhook de Wompi confirma los pagos al instante; esto solo recoge los que se quedaron.
        sched_pagos.add_job(_reconciliar, **turno(), id='pagos_reconciliar', max_instances=1, coalesce=True)
        sched_pagos.add_job(_renovar, **turno("0"), id='pagos_renovar', max_instances=1, coalesce=True)

        def _conexiones():
            # «Te conectamos» (R20): lo pendiente de más de 48 h devuelve la llave.
            try:
                from src.services import conexiones_service
                print(f"[PAGOS] Conexiones: {conexiones_service.vencer()}")
            except Exception as e:  # noqa: BLE001
                _reportar("CONEXIONES", e)

        sched_pagos.add_job(_conexiones, **turno("0"), id='conexiones_vencer', max_instances=1, coalesce=True)
        sched_pagos.start()
        print("[WORKER] Conciliación de pagos programada (:00 y :30)")

    # Invitaciones a la beta por WhatsApp (Kapso, migración 089): tandas a las :00 y :30 dentro del
    # horario de la campaña (L-V 8-18, sábado 8-12, domingo nada). El interruptor y el tope diario
    # viven en Admin › Ventas; BETA_WHATSAPP_ENABLED=false lo apaga del todo.
    if os.getenv('BETA_WHATSAPP_ENABLED', 'true').lower() == 'true':
        from apscheduler.schedulers.background import BackgroundScheduler

        def _beta_whatsapp():
            try:
                from src.services import beta_whatsapp_service
                r = beta_whatsapp_service.tanda()
                if not r.get("saltada") or r.get("saltada") == "tope del día":
                    print(f"[BETA] {r}")
            except Exception as e:  # noqa: BLE001 — nunca tumbar el worker (sin la migración 089 tampoco)
                _reportar("BETA", e)

        sched_beta = BackgroundScheduler()
        sched_beta.add_job(_beta_whatsapp, **turno(hora="8-17"), id='beta_whatsapp', max_instances=1, coalesce=True)
        sched_beta.start()
        print("[WORKER] Invitaciones a la beta por WhatsApp programadas (:00 y :30, 8-17 h)")

    # Instagram de Fynder: Buffer → instagram_posts → correos, a las 7 a. m. y 7 p. m. de Bogotá
    # (12:00 y 00:00 UTC). Buffer limita las llamadas diarias a su API: no lo subas de frecuencia.
    if os.getenv('INSTAGRAM_SYNC_ENABLED', 'true').lower() == 'true':
        from apscheduler.schedulers.background import BackgroundScheduler
        from src.services import instagram_service

        def _instagram():
            if not instagram_service.configurado():
                return
            try:
                print(f"[INSTAGRAM] {instagram_service.sincronizar()}")
            except Exception as e:  # noqa: BLE001 — nunca tumbar el worker
                _reportar("INSTAGRAM", e)

        sched_ig = BackgroundScheduler(timezone="UTC")
        sched_ig.add_job(_instagram, 'cron', hour='0,12', minute=0, id='instagram_sync',
                         max_instances=1, coalesce=True)
        sched_ig.start()
        print("[WORKER] Instagram programado (7 a. m. y 7 p. m. de Bogotá)")

    # Crear worker con la conexión (API moderna de RQ)
    worker = Worker([queue], connection=conn)
    print(f"[WORKER] Escuchando cola 'captures'...")
    worker.work()
