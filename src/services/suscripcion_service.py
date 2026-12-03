"""
Suscripciones y desbloqueo de contactos (modelo de negocio desde oct-2026).

Lo que se cobra es saber QUIÉN TIENE un inmueble (o quién hizo un pedido): el
contacto. Todo lo demás (búsqueda, análisis, reportes) es gratis con uso justo.

Llaves (los créditos; el saldo NUNCA se guarda: se deriva de las tablas, no puede desfasarse):
  - plan:  las llaves del periodo pagado vigente (incluye 5 días de gracia).
           No se acumulan: un periodo nuevo trae su propio cupo.
  - saldo: llaves que no vencen (prueba de 2 al verificar el teléfono,
           paquetes extra, ajustes) − desbloqueos cobrados contra ese saldo.
  Se consume primero el plan. Un reembolso marca el desbloqueo 'reembolsado' y
  la llave vuelve sola a su fuente.

Reglas de cobro (`desbloquear`):
  - Re-ver un desbloqueo vigente: gratis.
  - Inmueble/pedido propio (teléfono verificado): gratis.
  - Sin contacto usable o inmueble no disponible (verificado en vivo): no cobra.
  - Pedidos: solo si quien lo hizo tiene cuenta Fynder activa, con teléfono
    verificado y términos aceptados (habeas data, Ley 1581).
  - El cobro es una transacción corta con lock por usuario; el chequeo HTTP de
    disponibilidad (hasta 20 s) ocurre ANTES, sin lock ni conexión retenida.
"""

import os
import re
from datetime import timedelta
from typing import Any, Dict, List, Optional, Set

from src.services import seguimiento_service
from src.services.db import get_db, fetch_one, fetch_all, scalar
from src.services.disponibilidad_service import verificar_disponibilidad
from src.services.interes_service import cargar_puntas, _limpiar_texto_captador
from src.services.redact import redact_phones
from src.services.textutils import normalize_phone

TZ = "America/Bogota"
TERMINOS_VERSION = "2026-10"
CREDITOS_PRUEBA = 2
DIAS_PERIODO = 30
DIAS_GRACIA = 5
DIAS_VIGENCIA_PEDIDO = 120  # = compradores_service.DIAS_PEDIDOS
DIAS_PARA_REPORTAR = 15
# Lanzamiento (nov-2026): quien se suscribe en sus primeros 7 días con la cuenta activa
# recibe el doble de llaves en su primer periodo. Se apaga con FYNDER_LANZAMIENTO_DOBLE=0.
DIAS_LANZAMIENTO = 7
PLANES_CON_BONO = ("basico", "medio", "pro")

# Lock transaccional por usuario para el cobro: (clase, user_id).
_LOCK_COBRO = 7101
_LOCK_VALORACION = 7102

_SQL_PHONE10 = "RIGHT(REGEXP_REPLACE(COALESCE({col},''),'[^0-9]','','g'),10)"


def _limite(nombre: str, defecto: int) -> int:
    try:
        return int(os.getenv(nombre, str(defecto)))
    except ValueError:
        return defecto


def limite_busquedas_dia() -> int:
    return _limite("FYNDER_FAIR_USE_DIARIO", 100)


def limite_desbloqueos_dia() -> int:
    return _limite("FYNDER_DESBLOQUEOS_DIA", 25)


def limite_reembolsos_mes() -> int:
    return _limite("FYNDER_REEMBOLSOS_MES", 3)


def url_terminos() -> str:
    base = os.getenv("FYNDER_FRONTEND_URL", "https://fyndercol.netlify.app").rstrip("/")
    return f"{base}/terminos"


def instrucciones_pago() -> str:
    # Solo pasarela (Wompi): sin consignaciones ni activación por WhatsApp.
    return ("Activa o renueva tu plan en línea desde Mi cuenta › Plan en getfynder.com: "
            "PSE, Nequi, tarjeta o botón Bancolombia, con Wompi. Se activa apenas se "
            "aprueba el pago.")


class SuscripcionError(Exception):
    """Error de validación en operaciones de administración."""


def _error(codigo: str, mensaje: str, **extra) -> Dict[str, Any]:
    return {"ok": False, "error": codigo, "mensaje": mensaje, **extra}


# =========================================================================
# Contacto usable
# =========================================================================

def _telefonos_propios() -> Set[str]:
    """Números de Fynder/Hernán: nunca cuentan como contacto de un captador."""
    raw = os.getenv("FYNDER_TELEFONOS_PROPIOS", "")
    return {n for n in (normalize_phone(x) for x in raw.split(",")) if n}


def contacto_usable(tel: Optional[str]) -> Optional[str]:
    """
    Devuelve los 10 dígitos del teléfono si sirve para contactar a alguien, o
    None si no (vacío, enmascarado, id de grupo de WhatsApp, número corto o de
    dígitos repetidos, o un número propio de Fynder).
    """
    if not tel:
        return None
    raw = str(tel).strip()
    if "@g.us" in raw or "*" in raw or re.search(r"[xX]{2,}", raw):
        return None
    digitos = normalize_phone(raw)
    if not digitos or len(digitos) != 10:
        return None
    if len(set(digitos)) == 1:
        return None
    if not (digitos.startswith("3") or digitos.startswith("60")):
        return None
    if digitos in _telefonos_propios():
        return None
    return digitos


# =========================================================================
# Saldo
# =========================================================================

def _usuario(cur, user_id: int) -> Optional[Dict[str, Any]]:
    return fetch_one(cur, """
        SELECT id, nombre, email, telefono, activo, telefono_verificado,
               terminos_aceptados_at, terminos_version, origen, acceso_entregado
        FROM chat_users WHERE id = %s
    """, (user_id,))


def asegurar_prueba(cur, usuario: Dict[str, Any]) -> None:
    """
    Otorga las llaves de prueba (una sola vez por usuario y por teléfono) si
    el teléfono está verificado. Idempotente. El caller hace commit.
    """
    tel10 = normalize_phone(usuario.get("telefono"))
    if not usuario.get("telefono_verificado") or not tel10:
        return
    # Las cuentas precargadas comparten clave estándar y correo predecible: la
    # prueba solo se activa cuando Fynder ya le entregó el acceso al agente.
    if usuario.get("origen") == "provision" and not usuario.get("acceso_entregado"):
        return
    cur.execute("""
        INSERT INTO creditos_movimientos (user_id, tipo, cantidad, telefono_10, referencia, creado_por)
        VALUES (%s, 'prueba', %s, %s, 'Prueba al verificar teléfono', 'sistema')
        ON CONFLICT DO NOTHING
    """, (usuario["id"], CREDITOS_PRUEBA, tel10))


def _periodo_vigente(cur, user_id: int) -> Optional[Dict[str, Any]]:
    """El periodo pagado que aplica hoy (el más reciente, incluida la gracia)."""
    return fetch_one(cur, """
        SELECT s.*, p.nombre AS plan_nombre
        FROM suscripciones s JOIN planes p ON p.codigo = s.plan_codigo
        WHERE s.user_id = %s AND s.estado = 'activa'
          AND s.inicio <= NOW() AND NOW() < s.gracia_hasta
        ORDER BY s.inicio DESC LIMIT 1
    """, (user_id,))


def _saldos(cur, user_id: int) -> Dict[str, Any]:
    periodo = _periodo_vigente(cur, user_id)
    plan_usados = 0
    if periodo:
        plan_usados = scalar(cur, """
            SELECT COUNT(*) FROM desbloqueos
            WHERE suscripcion_id = %s AND fuente_credito = 'plan' AND estado = 'vigente'
        """, (periodo["id"],)) or 0
    abonos = scalar(cur, "SELECT COALESCE(SUM(cantidad), 0) FROM creditos_movimientos WHERE user_id = %s",
                    (user_id,)) or 0
    gastos = scalar(cur, """
        SELECT COUNT(*) FROM desbloqueos
        WHERE user_id = %s AND fuente_credito = 'saldo' AND estado = 'vigente'
    """, (user_id,)) or 0
    plan_incluidos = periodo["desbloqueos_incluidos"] if periodo else 0
    plan_disp = max(0, plan_incluidos - plan_usados)
    saldo = max(0, int(abonos) - int(gastos))
    return {
        "periodo": periodo,
        "plan_incluidos": plan_incluidos,
        "plan_disponibles": plan_disp,
        "saldo": saldo,
        "disponibles": plan_disp + saldo,
    }


def limite_reembolsos_vendido_mes() -> int:
    """«Ya se vendió» en un inmueble tiene su propio tope: no es culpa del contacto y el aviso
    se baja para todos, así que no le quita al agente las devoluciones de los demás motivos."""
    return _limite("FYNDER_REEMBOLSOS_VENDIDO_MES", 10)


def _es_vendido(tipo: Optional[str], motivo: Optional[str]) -> bool:
    return tipo == "propiedad" and motivo == "ya_no_disponible"


def _reembolsos_este_mes(cur, user_id: int, vendido: bool = False) -> int:
    """Devoluciones del mes: las de «ya se vendió» (vendido=True) o las de los demás motivos."""
    return scalar(cur, f"""
        SELECT COUNT(*) FROM reportes_contacto r JOIN desbloqueos d ON d.id = r.desbloqueo_id
        WHERE r.user_id = %s AND r.reembolsado
          AND (d.tipo = 'propiedad' AND r.motivo = 'ya_no_disponible') = %s
          AND r.created_at >= date_trunc('month', NOW() AT TIME ZONE '{TZ}') AT TIME ZONE '{TZ}'
    """, (user_id, vendido)) or 0


def lanzamiento_activo() -> bool:
    return os.getenv("FYNDER_LANZAMIENTO_DOBLE", "1").strip().lower() not in ("0", "false", "no", "")


def ventana_lanzamiento(cur, user_id: int):
    """Hasta cuándo el agente se puede suscribir con el doble de llaves, o None si no aplica:
    cuenta activa (celular verificado y, si es precargada, acceso entregado), nunca suscrito
    y dentro de los 7 días desde que la cuenta quedó activa."""
    if not lanzamiento_activo():
        return None
    f = fetch_one(cur, """
        SELECT u.telefono_verificado, u.origen, u.acceso_entregado,
               GREATEST(u.fecha_creacion, u.telefono_verificado_at, u.acceso_entregado_at) AS desde,
               EXISTS (SELECT 1 FROM suscripciones s WHERE s.user_id = u.id) AS ya_suscrito
        FROM chat_users u WHERE u.id = %s
    """, (user_id,))
    if not f or not f["telefono_verificado"] or f["ya_suscrito"] or not f["desde"]:
        return None
    if f["origen"] == "provision" and not f["acceso_entregado"]:
        return None
    desde = f["desde"]
    if desde.tzinfo is None:
        from datetime import timezone
        desde = desde.replace(tzinfo=timezone.utc)
    vence = desde + timedelta(days=DIAS_LANZAMIENTO)
    return vence if vence > _ahora() else None


def planes_activos(cur) -> List[Dict[str, Any]]:
    """Planes a la venta. `tipo`: 'suscripcion' (mensual), 'paquete' (llaves sueltas que no
    vencen), 'fotos' (fotos con IA que no vencen) o 'complemento' (mensual que se suma a un
    plan). `fotos_ia`: fotos al mes o del paquete."""
    return fetch_all(cur, """
        SELECT codigo, nombre, precio_cop, desbloqueos_mes, fotos_ia, tipo
        FROM planes WHERE activo AND codigo <> 'prueba' ORDER BY orden
    """)


def estado(user_id: int) -> Dict[str, Any]:
    """Plan, saldo y condiciones del usuario (para `mi_plan` y la web)."""
    with get_db() as db:
        cur = db.cursor
        usuario = _usuario(cur, user_id)
        if not usuario:
            return _error("no_encontrado", "Usuario no encontrado.")
        asegurar_prueba(cur, usuario)
        db.conn.commit()
        s = _saldos(cur, user_id)
        periodo = s["periodo"]
        reembolsos = _reembolsos_este_mes(cur, user_id)
        planes = planes_activos(cur)
        vence_lanzamiento = ventana_lanzamiento(cur, user_id)

    plan = None
    if periodo:
        plan = {
            "codigo": periodo["plan_codigo"],
            "nombre": periodo["plan_nombre"],
            "vence": periodo["fin"].isoformat(),
            "gracia_hasta": periodo["gracia_hasta"].isoformat(),
            "en_gracia": bool(periodo["fin"] <= _ahora()),
            "bono_lanzamiento": int(periodo.get("bono_lanzamiento") or 0),
            "precio_cop": int(periodo.get("precio_cop") or 0),
        }
    return {
        "ok": True,
        "plan": plan,
        "plan_incluidos": s["plan_incluidos"],
        "plan_disponibles": s["plan_disponibles"],
        "saldo": s["saldo"],
        "disponibles": s["disponibles"],
        "telefono_verificado": bool(usuario.get("telefono_verificado")),
        "terminos_aceptados": usuario.get("terminos_aceptados_at") is not None,
        "reembolsos_restantes_mes": max(0, limite_reembolsos_mes() - reembolsos),
        "planes": planes,
        "instrucciones_pago": instrucciones_pago(),
        "pago_en_linea": _pago_en_linea(),
        # Doble de llaves el primer mes si se suscribe antes de `vence`.
        "lanzamiento": {"vence": vence_lanzamiento.isoformat(), "dias": DIAS_LANZAMIENTO} if vence_lanzamiento else None,
    }


def _pago_en_linea() -> bool:
    from src.services import pagos_service  # import diferido: pagos_service importa este módulo
    return pagos_service.habilitado()


def _ahora():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc)


# =========================================================================
# Resolución de lo que se desbloquea
# =========================================================================

def _resolver(cur, tipo: str, ref) -> Dict[str, Any]:
    """
    Devuelve {ref_id, contacto: {telefono, nombre, agencia}, titulo, codigo,
    activa?, pedido?} o {error, mensaje}.
    """
    if tipo == "propiedad":
        datos = cargar_puntas(cur, ref)
        if datos.get("error"):
            return {"error": "no_encontrada", "mensaje": datos["error"]}
        prop, vend = datos["propiedad"], datos["vendedor"]
        return {
            "ref_id": prop["id"],
            "codigo": prop.get("codigo"),
            "titulo": prop.get("titulo"),
            "activa": prop.get("activa"),
            "publicacion_original": publicacion_original(prop.get("url")),
            "contacto": {"telefono": vend.get("telefono"), "nombre": vend.get("nombre"),
                         "agencia": vend.get("agencia")},
        }

    if tipo == "pedido":
        try:
            pedido_id = int(ref)
        except (TypeError, ValueError):
            return {"error": "no_encontrada", "mensaje": f"Pedido inválido: {ref}"}
        row = fetch_one(cur, """
            SELECT id, agente_telefono, agente_nombre, texto_pedido, fecha_captura, estado
            FROM pedidos WHERE id = %s
        """, (pedido_id,))
        if not row:
            return {"error": "no_encontrada", "mensaje": f"No encontré el pedido {pedido_id}."}
        texto = redact_phones(row.get("texto_pedido") or "", cut_signatures=True)
        return {
            "ref_id": row["id"],
            "codigo": f"pedido-{row['id']}",
            "titulo": (texto[:120] + "…") if len(texto) > 120 else texto,
            "fecha_captura": row.get("fecha_captura"),
            "estado": row.get("estado"),
            "contacto": {"telefono": row.get("agente_telefono"),
                         "nombre": _limpiar_texto_captador(row.get("agente_nombre")),
                         "agencia": None},
        }

    if tipo == "valoracion":
        from src.services import valorador_service
        return valorador_service.resolver_contacto(cur, ref)

    return {"error": "tipo_invalido", "mensaje": "tipo debe ser 'propiedad', 'pedido' o 'valoracion'."}


# El contacto de quien publicó un pedido se abre con una llave, igual que el de un inmueble (9-nov-2026,
# feedback VIP: «que muestre el contacto y ya uno hace la tarea»; antes solo si quien pidió era usuario de
# Fynder y si no, Fynder le escribía por WhatsApp y había que esperar). Se respeta a quien respondió NO a
# un mensaje de Fynder: su número no se entrega (conexiones_no_contactar).
def sql_pedido_desbloqueable(col_tel: str, col_fecha: str, col_estado: Optional[str] = None) -> str:
    """Fragmento SQL (sin parámetros) con la misma regla que `_evaluar`: pedido vigente, no retirado,
    con un celular de 10 dígitos que empieza por 3 y que no pidió no ser contactado."""
    tel = _SQL_PHONE10.format(col=col_tel)
    return (f"({col_fecha} > NOW() - INTERVAL '{DIAS_VIGENCIA_PEDIDO} days'"
            + (f" AND COALESCE({col_estado}, '') <> 'retirado'" if col_estado else "")
            + f" AND {tel} ~ '^3[0-9]{{9}}$'"
            f" AND NOT EXISTS (SELECT 1 FROM conexiones_no_contactar nc WHERE nc.telefono = {tel}))")


def _pedido_desbloqueable(cur, tel10: str) -> bool:
    """Quien hizo el pedido no pidió que no lo contactaran."""
    try:
        return not scalar(cur, "SELECT 1 FROM conexiones_no_contactar WHERE telefono = %s", (tel10,))
    except Exception:  # noqa: BLE001 — sin la tabla (migración 082), no hay a quién excluir
        return True


def _es_propio(usuario: Dict[str, Any], tel10: Optional[str]) -> bool:
    if not usuario.get("telefono_verificado") or not tel10:
        return False
    return normalize_phone(usuario.get("telefono")) == tel10


def _desbloqueo_existente(cur, user_id: int, tipo: str, ref_id: int) -> Optional[Dict[str, Any]]:
    return fetch_one(cur, """
        SELECT id, estado, fuente_credito, contacto_telefono, contacto_nombre, contacto_agencia
        FROM desbloqueos WHERE user_id = %s AND tipo = %s AND ref_id = %s
    """, (user_id, tipo, ref_id))


DIAS_VERIFICACION_RECIENTE = 3


def _verificado_hace_poco(propiedad_id: int) -> bool:
    """El validador confirmó el inmueble publicado hace pocos días (respaldo cuando la
    verificación en vivo no es concluyente)."""
    with get_db() as db:
        return bool(scalar(db.cursor, """
            SELECT 1 FROM propiedades
            WHERE id = %s AND activa
              AND fecha_ultima_validacion > NOW() - (%s * INTERVAL '1 day')
        """, (propiedad_id, DIAS_VERIFICACION_RECIENTE)))


def publicacion_original(url: Optional[str]) -> Optional[str]:
    """Link de la publicación en el portal de origen (Wasi, Lobbie, Pulppo…).
    Lleva al contacto, así que SOLO sale junto a un contacto desbloqueado: en
    `_exito` y en `listar_desbloqueos`. Las páginas propias de Fynder no cuentan."""
    from src.services.disponibilidad_service import portal_de
    if not url or not str(url).startswith("http") or portal_de(url) == "propio":
        return None
    return url


def _contacto_salida(contacto: Dict[str, Any]) -> Dict[str, Any]:
    out = {"telefono": contacto.get("telefono"), "nombre": contacto.get("nombre"),
           "agencia": contacto.get("agencia")}
    if contacto.get("mensaje_whatsapp"):
        out["mensaje_whatsapp"] = contacto["mensaje_whatsapp"]
    return out


def _de_constructora(cur, propiedad_id: int) -> Optional[str]:
    """Nombre de la constructora aliada (activa) dueña del inmueble, o None."""
    try:
        return scalar(cur, """SELECT c.nombre FROM propiedades p JOIN constructoras c ON c.id = p.constructora_id
                              WHERE p.id = %s AND c.activa""", (propiedad_id,))
    except Exception:  # noqa: BLE001 — sin la columna, como cualquier inmueble
        cur.connection.rollback()
        return None


# Inventario de constructoras aliadas (3-dic-2026): no se abre con llave ni se muestra su línea; el agente le
# escribe al equipo de Fynder, que lo pone en contacto con quien corresponde.
CONTACTO_CONSTRUCTORAS = os.getenv("FYNDER_CONTACTO_CONSTRUCTORAS", "+573183351733")


def _contacto_constructora(r: Dict[str, Any], constructora: str) -> Dict[str, Any]:
    ref = " ".join(x for x in (r.get("titulo"), f"(código {r['codigo']})" if r.get("codigo") else None) if x)
    return {"telefono": CONTACTO_CONSTRUCTORAS, "nombre": "Equipo Fynder",
            "agencia": f"Te pone en contacto con {constructora}",
            "mensaje_whatsapp": f"Hola, vi en Fynder este inmueble de {constructora} y quiero la información: "
                                f"{ref or 'inmueble ' + str(r.get('ref_id'))}"}


def _evaluar(cur, usuario: Dict[str, Any], tipo: str, ref) -> Dict[str, Any]:
    """
    Todo lo que se puede decidir sin HTTP ni cobro. Devuelve
    {r: resolución, existente, costo: 0|1, motivo_gratis} o un error.
    """
    r = _resolver(cur, tipo, ref)
    if r.get("error"):
        return _error(r["error"], r["mensaje"])

    existente = _desbloqueo_existente(cur, usuario["id"], tipo, r["ref_id"])

    # Constructora aliada: gratis y siempre con el contacto del equipo de Fynder, tenga o no línea cargada.
    constructora = _de_constructora(cur, r["ref_id"]) if tipo == "propiedad" else None
    if constructora:
        if r.get("activa") is False:
            return _error("no_disponible", "Este inmueble ya no está disponible. No se cobra.")
        r["contacto"] = _contacto_constructora(r, constructora)
        return {"r": r, "existente": existente, "costo": 0, "motivo_gratis": "constructora",
                "tel10": contacto_usable(CONTACTO_CONSTRUCTORAS)}

    if existente and existente["estado"] == "vigente":
        return {"r": r, "existente": existente, "costo": 0, "motivo_gratis": "ya_desbloqueado"}

    tel10 = contacto_usable(r["contacto"].get("telefono"))
    if not tel10:
        return _error("sin_contacto",
                      "Este inmueble no tiene un contacto válido cargado. No se cobra: "
                      "Fynder puede coordinar por ti con `solicitar_visita`.",
                      sugerencia="solicitar_visita")

    if tipo == "valoracion":
        # Un propietario: de la página del agente es solo suyo y gratis; si no, máximo 3 agentes.
        from src.services import valorador_service
        regla = valorador_service.regla_desbloqueo(cur, usuario["id"], r)
        if regla:
            return _error(regla["error"], regla["mensaje"])
        if r.get("agente_id") == usuario["id"]:
            return {"r": r, "existente": existente, "costo": 0, "motivo_gratis": "propia", "tel10": tel10}
        if valorador_service.agotado(cur, usuario["id"], r["ref_id"]):
            return _error("valoracion_agotada",
                          f"A este propietario ya le escribieron {valorador_service.MAX_AGENTES} agentes, el máximo. No se cobra.")

    if _es_propio(usuario, tel10):
        return {"r": r, "existente": existente, "costo": 0, "motivo_gratis": "propia", "tel10": tel10}

    # La Vitrina: 72 h solo para quien tiene acceso a esa semana y máximo 3 agentes por contacto.
    from src.services import vitrina_service
    regla = vitrina_service.regla_desbloqueo(cur, usuario["id"], tipo, r["ref_id"])
    if regla:
        return _error(regla["error"], regla["mensaje"])

    if tipo == "propiedad" and r.get("activa") is False:
        return _error("no_disponible", "Este inmueble ya no está disponible. No se cobra.")

    if tipo == "pedido":
        if r.get("estado") == "retirado":
            return _error("no_disponible", "Quien hizo este pedido ya no lo está compartiendo. No se cobra.")
        fecha = r.get("fecha_captura")
        if fecha and fecha < (_ahora().replace(tzinfo=None) - timedelta(days=DIAS_VIGENCIA_PEDIDO)):
            return _error("pedido_vencido",
                          f"Este pedido tiene más de {DIAS_VIGENCIA_PEDIDO} días; ya no se puede desbloquear.")
        if not _pedido_desbloqueable(cur, tel10):
            return _error("pedido_no_desbloqueable",
                          "Quien hizo este pedido pidió no ser contactado, así que su contacto no se "
                          "comparte. No se cobra.")

    return {"r": r, "existente": existente, "costo": 1, "motivo_gratis": None, "tel10": tel10}


# =========================================================================
# Preview y desbloqueo
# =========================================================================

# Un aviso con más de 4 meses en Fynder puede estar vendido aunque el portal lo muestre: los agentes
# no siempre lo bajan de Wasi. Medido el 22-nov-2026: 3 de 13 contactos abiertos en avisos de más de
# 5 meses ya estaban vendidos; 0 de 17 en los más recientes.
DIAS_AVISO_VIEJO = 120


def _senales(cur, user_id: int, tipo: str, r: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Señales de confianza para la vista previa, sin datos de contacto:
    - dias: hace cuánto se pidió (pedido) o hace cuánto Fynder verificó que sigue publicado (inmueble);
    - otros_agentes: cuántos colegas ya abrieron este mismo contacto (sin contar devoluciones)."""
    try:
        ref_id = r.get("ref_id")
        if not ref_id:
            return None
        otros = int(scalar(cur, """SELECT COUNT(DISTINCT user_id) FROM desbloqueos
                                   WHERE tipo = %s AND ref_id = %s AND user_id <> %s AND estado <> 'reembolsado'""",
                           (tipo, ref_id, user_id)) or 0)
        dias = None
        dias_en_fynder = None
        if tipo == "pedido" and r.get("fecha_captura"):
            dias = max(0, (_ahora().replace(tzinfo=None) - r["fecha_captura"].replace(tzinfo=None)).days)
        elif tipo == "propiedad":
            f = fetch_one(cur, "SELECT fecha_ultima_validacion, fecha_creacion FROM propiedades WHERE id = %s",
                          (ref_id,)) or {}
            ahora = _ahora().replace(tzinfo=None)
            if f.get("fecha_ultima_validacion"):
                dias = max(0, (ahora - f["fecha_ultima_validacion"].replace(tzinfo=None)).days)
            if f.get("fecha_creacion"):
                dias_en_fynder = max(0, (ahora - f["fecha_creacion"].replace(tzinfo=None)).days)
        return {"tipo": tipo, "dias": dias, "otros_agentes": otros, "dias_en_fynder": dias_en_fynder,
                "aviso_viejo": bool(dias_en_fynder is not None and dias_en_fynder >= DIAS_AVISO_VIEJO)}
    except Exception as e:  # noqa: BLE001 — una señal nunca bloquea la vista previa
        print(f"[DESBLOQUEO] señales: {e}")
        return None


def preview_desbloqueo(user_id: int, tipo: str, ref) -> Dict[str, Any]:
    """Cuánto costaría desbloquear (sin HTTP ni cobro)."""
    with get_db() as db:
        cur = db.cursor
        usuario = _usuario(cur, user_id)
        if not usuario:
            return _error("no_encontrado", "Usuario no encontrado.")
        asegurar_prueba(cur, usuario)
        db.conn.commit()
        s = _saldos(cur, user_id)
        ev = _evaluar(cur, usuario, tipo, ref)
        senales = _senales(cur, user_id, tipo, ev["r"]) if ev.get("r") and ev.get("costo") else None
    if not ev.get("r"):
        return {**ev, "disponibles": s["disponibles"]}
    r = ev["r"]
    return {
        # Antes de gastar la llave (15-nov-2026): qué tan fresco es y cuántos colegas ya lo abrieron.
        "senales": senales,
        "advertencia": (f"Este aviso lleva unos {senales['dias_en_fynder'] // 30} meses publicado: aunque el portal "
                        "lo siga mostrando, puede estar vendido. Si ya se vendió, repórtalo y te devolvemos la llave.")
                       if senales and senales.get("aviso_viejo") else None,
        "ok": True,
        "preview": True,
        "tipo": tipo,
        "codigo": r.get("codigo"),
        "titulo": r.get("titulo"),
        "costo": ev["costo"],
        "motivo_gratis": ev["motivo_gratis"],
        "ya_desbloqueado": ev["motivo_gratis"] == "ya_desbloqueado",
        "disponibles": s["disponibles"],
        "terminos_aceptados": usuario.get("terminos_aceptados_at") is not None,
    }


def desbloquear(user_id: int, tipo: str, ref, canal: str = "mcp") -> Dict[str, Any]:
    """
    Desbloquea el contacto de un inmueble o pedido. Devuelve
      {ok, cobrado, fuente, ya_desbloqueado, desbloqueo_id, contacto{telefono,nombre,agencia},
       disponibilidad, disponibles_restantes, codigo, titulo}
    o {ok: False, error, mensaje, ...} con error en: no_encontrada, sin_contacto,
    no_disponible, sin_creditos, pedido_no_desbloqueable, pedido_vencido,
    terminos_pendientes, limite_diario, tipo_invalido.
    """
    # 1) Validaciones baratas, sin lock.
    with get_db() as db:
        cur = db.cursor
        usuario = _usuario(cur, user_id)
        if not usuario or not usuario.get("activo"):
            return _error("no_encontrado", "Usuario no encontrado o inactivo.")
        if usuario.get("terminos_aceptados_at") is None:
            return _error("terminos_pendientes",
                          "Antes de usar tu primera llave debes aceptar los términos de Fynder.")
        hoy = scalar(cur, f"""
            SELECT COUNT(*) FROM desbloqueos
            WHERE user_id = %s AND (created_at AT TIME ZONE '{TZ}')::date = (NOW() AT TIME ZONE '{TZ}')::date
        """, (user_id,)) or 0
        if hoy >= limite_desbloqueos_dia():
            return _error("limite_diario",
                          f"Llegaste al máximo de {limite_desbloqueos_dia()} llaves por día.")
        asegurar_prueba(cur, usuario)
        db.conn.commit()

        ev = _evaluar(cur, usuario, tipo, ref)
        if not ev.get("r"):
            return ev
        r = ev["r"]

        # Re-ver un desbloqueo vigente: gratis, contacto actual (o la copia si ya no sirve).
        if ev["motivo_gratis"] == "ya_desbloqueado":
            ex = ev["existente"]
            contacto = r["contacto"] if contacto_usable(r["contacto"].get("telefono")) else {
                "telefono": ex["contacto_telefono"], "nombre": ex["contacto_nombre"],
                "agencia": ex["contacto_agencia"]}
            s = _saldos(cur, user_id)
            return _exito(ex["id"], r, contacto, cobrado=False, fuente=ex["fuente_credito"],
                          ya=True, disponibilidad=None, disponibles=s["disponibles"])

        # Chequeo rápido de saldo: evita el HTTP si de todas formas no alcanza.
        if ev["costo"] and _saldos(cur, user_id)["disponibles"] <= 0:
            return _sin_creditos(cur, user_id)

    # 2) Disponibilidad en vivo (solo inmuebles cobrables), sin conexión retenida.
    disponibilidad = None
    if tipo == "propiedad" and ev["costo"]:
        disp = verificar_disponibilidad(r["ref_id"], origen="desbloqueo")
        if disp.get("error"):
            disp = {"estado": "desconocido", "activo": True}
        if disp.get("estado") in ("404", "no_disponible"):
            return _error("no_disponible",
                          "Verifiqué el inmueble y ya no está publicado. No se cobra; "
                          "lo marqué como no disponible.")
        if disp.get("estado") != "disponible" and not _verificado_hace_poco(r["ref_id"]):
            # Solo se cobra con el inmueble CONFIRMADO publicado: en vivo ahora, o por el
            # validador en los últimos días. Un portal que no responde, que bloquea al
            # robot (403/429) o una página que no se reconoce no bastan para cobrar.
            return _error("verificacion_pendiente",
                          "No pude confirmar en el portal de origen que el inmueble siga publicado. "
                          "No se usó ninguna llave; inténtalo de nuevo en unos minutos.")
        disponibilidad = {"estado": disp.get("estado"), "verificado_en": disp.get("verificado_en"),
                          "cambio_precio": disp.get("cambio_precio")}

    # 3) Cobro: transacción corta con lock por usuario.
    with get_db() as db:
        cur = db.cursor
        cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (_LOCK_COBRO, user_id))
        if tipo == "valoracion" and ev["costo"]:
            # Máximo 3 agentes por propietario: se vuelve a contar con el propietario bloqueado.
            from src.services import valorador_service
            cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (_LOCK_VALORACION, r["ref_id"]))
            if valorador_service.agotado(cur, user_id, r["ref_id"]):
                db.conn.rollback()
                return _error("valoracion_agotada",
                              f"A este propietario ya le escribieron {valorador_service.MAX_AGENTES} agentes, el máximo. No se cobra.")
        if ev["costo"]:
            s = _saldos(cur, user_id)
            if s["plan_disponibles"] > 0:
                fuente, suscripcion_id = "plan", s["periodo"]["id"]
            elif s["saldo"] > 0:
                fuente, suscripcion_id = "saldo", None
            else:
                db.conn.rollback()
                return _sin_creditos(cur, user_id)
        else:
            fuente, suscripcion_id = "gratis", None

        c = r["contacto"]
        cur.execute("""
            INSERT INTO desbloqueos (user_id, tipo, ref_id, fuente_credito, suscripcion_id,
                                     motivo_gratis, contacto_telefono, contacto_nombre,
                                     contacto_agencia, disponibilidad_estado, canal)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (user_id, tipo, ref_id) DO UPDATE SET
                estado = 'vigente', fuente_credito = EXCLUDED.fuente_credito,
                suscripcion_id = EXCLUDED.suscripcion_id, motivo_gratis = EXCLUDED.motivo_gratis,
                contacto_telefono = EXCLUDED.contacto_telefono,
                contacto_nombre = EXCLUDED.contacto_nombre,
                contacto_agencia = EXCLUDED.contacto_agencia,
                disponibilidad_estado = EXCLUDED.disponibilidad_estado,
                canal = EXCLUDED.canal, created_at = NOW()
            WHERE desbloqueos.estado = 'reembolsado'
            RETURNING id
        """, (user_id, tipo, r["ref_id"], fuente, suscripcion_id, ev["motivo_gratis"],
              c.get("telefono"), c.get("nombre"), c.get("agencia"),
              (disponibilidad or {}).get("estado"), canal))
        fila = cur.fetchone()
        db.conn.commit()
        s = _saldos(cur, user_id)

    if not fila:
        # Otro request lo desbloqueó al mismo tiempo: no se cobra dos veces.
        return _exito(None, r, c, cobrado=False, fuente=None, ya=True,
                      disponibilidad=disponibilidad, disponibles=s["disponibles"])
    return _exito(fila["id"], r, c, cobrado=fuente != "gratis", fuente=fuente, ya=False,
                  disponibilidad=disponibilidad, disponibles=s["disponibles"])


def _exito(desbloqueo_id, r, contacto, *, cobrado, fuente, ya, disponibilidad, disponibles):
    return {
        "ok": True,
        "desbloqueo_id": desbloqueo_id,
        "codigo": r.get("codigo"),
        "titulo": r.get("titulo"),
        "cobrado": cobrado,
        "fuente": fuente,
        "ya_desbloqueado": ya,
        "contacto": {**_contacto_salida(contacto), "publicacion_original": r.get("publicacion_original")},
        "disponibilidad": disponibilidad,
        "disponibles_restantes": disponibles,
    }


def _sin_creditos(cur, user_id: int) -> Dict[str, Any]:
    return _error("sin_creditos",
                  "No te quedan llaves. Puedes activar o mejorar tu plan, o comprar un "
                  "paquete extra de llaves.",
                  planes=planes_activos(cur), instrucciones_pago=instrucciones_pago(),
                  disponibles=0)


# =========================================================================
# Consulta de desbloqueos
# =========================================================================

def ids_desbloqueados(user_id: int, tipo: str, ref_ids: List[int]) -> Set[int]:
    ids = [int(i) for i in ref_ids if i is not None]
    if not ids:
        return set()
    with get_db() as db:
        rows = fetch_all(db.cursor, """
            SELECT ref_id FROM desbloqueos
            WHERE user_id = %s AND tipo = %s AND estado = 'vigente' AND ref_id = ANY(%s)
              AND (tipo <> 'pedido' OR contacto_telefono IS NOT NULL)   -- «Te conectamos» pendiente: aún sin contacto
        """, (user_id, tipo, ids))
    return {r["ref_id"] for r in rows}


def _tipo_legible(tipo: Optional[str]) -> str:
    from src.services.valorador_service import TIPOS
    return TIPOS.get(tipo or "", (tipo or "Inmueble").capitalize())


def listar_desbloqueos(user_id: int, limit: int = 50, offset: int = 0) -> Dict[str, Any]:
    limit = max(1, min(int(limit or 50), 200))
    with get_db() as db:
        rows = fetch_all(db.cursor, """
            SELECT d.id, d.tipo, d.ref_id, d.fuente_credito, d.motivo_gratis, d.estado, d.canal,
                   d.contacto_telefono, d.contacto_nombre, d.contacto_agencia, d.created_at,
                   p.codigo_propiedad, p.titulo, p.zona, p.ciudad,
                   p.imagen_principal, p.precio, p.tipo_propiedad, p.area_construida,
                   p.habitaciones, p.banos, p.activa, p.url,
                   pe.texto_pedido, pe.presupuesto_estimado,
                   v.tipo_propiedad AS v_tipo, v.area AS v_area, v.barrio AS v_barrio, v.municipio AS v_municipio,
                   v.habitaciones AS v_hab, v.intencion AS v_intencion, v.plazo AS v_plazo, v.resultado AS v_resultado,
                   r.id AS reporte_id, r.reembolsado,
                   s.estado AS seg_estado, s.nota AS seg_nota, s.recordatorio AS seg_recordatorio, s.precio_cierre AS seg_precio_cierre,
                   s.updated_at AS seg_updated_at, s.sirvio AS seg_sirvio,
                   cx.estado AS conexion_estado, cx.vence_at AS conexion_vence
            FROM desbloqueos d
            LEFT JOIN conexiones cx ON cx.desbloqueo_id = d.id
            LEFT JOIN propiedades p ON d.tipo = 'propiedad' AND p.id = d.ref_id
            LEFT JOIN pedidos pe ON d.tipo = 'pedido' AND pe.id = d.ref_id
            LEFT JOIN valoraciones v ON d.tipo = 'valoracion' AND v.id = d.ref_id
            LEFT JOIN reportes_contacto r ON r.desbloqueo_id = d.id
            LEFT JOIN contacto_seguimiento s ON s.desbloqueo_id = d.id
            WHERE d.user_id = %s
            ORDER BY d.created_at DESC
            LIMIT %s OFFSET %s
        """, (user_id, limit, int(offset or 0)))
        total = scalar(db.cursor, "SELECT COUNT(*) FROM desbloqueos WHERE user_id = %s", (user_id,))
    items = []
    for d in rows:
        items.append({
            "desbloqueo_id": d["id"],
            "tipo": d["tipo"],
            "ref_id": d["ref_id"],
            "codigo": d.get("codigo_propiedad") or ({"pedido": f"pedido-{d['ref_id']}",
                                                     "valoracion": f"propietario-{d['ref_id']}"}.get(d["tipo"])),
            "titulo": d.get("titulo") or (f"Propietario · {_tipo_legible(d.get('v_tipo'))} de {float(d['v_area']):.0f} m²"
                                          if d["tipo"] == "valoracion" and d.get("v_area") else None),
            "zona": d.get("zona") or d.get("v_barrio"),
            "ciudad": d.get("ciudad") or d.get("v_municipio"),
            "estado": d["estado"],
            "canal": d.get("canal"),
            "cobrado": d["fuente_credito"] != "gratis",
            "fecha": d["created_at"].isoformat() if d.get("created_at") else None,
            "reportado": d.get("reporte_id") is not None,
            # Reembolsado (el agente reportó que no servía y recuperó la llave): ya no
            # tiene derecho al contacto; si no, el reporte regalaría contactos.
            "contacto": ({"telefono": None, "nombre": d.get("contacto_nombre"), "agencia": d.get("contacto_agencia"),
                          "publicacion_original": None}
                         if d["estado"] == "reembolsado" else
                         {"telefono": d.get("contacto_telefono"), "nombre": d.get("contacto_nombre"),
                          "agencia": d.get("contacto_agencia"),
                          "publicacion_original": publicacion_original(d.get("url"))}),
            # Para mostrar el contacto con su inmueble o su pedido (sin datos de contacto)
            "inmueble": {
                "imagen": d.get("imagen_principal"),
                "precio": int(d["precio"]) if d.get("precio") else None,
                "tipo": d.get("tipo_propiedad"),
                "area": float(d["area_construida"]) if d.get("area_construida") else None,
                "habitaciones": d.get("habitaciones"),
                "banos": d.get("banos"),
                "activa": d.get("activa"),
            } if d["tipo"] == "propiedad" else None,
            # «Te conectamos» (R20): mientras quien pidió no acepte, ni su celular ni su firma.
            "conexion": {"estado": d["conexion_estado"],
                         "vence": d["conexion_vence"].isoformat() if d.get("conexion_vence") else None}
            if d.get("conexion_estado") else None,
            "pedido": {
                "texto": (redact_phones(d.get("texto_pedido") or "", cut_signatures=True)
                          if d.get("conexion_estado") == "pendiente" else d.get("texto_pedido")),
                "presupuesto": int(d["presupuesto_estimado"]) if d.get("presupuesto_estimado") else None,
            } if d["tipo"] == "pedido" else None,
            "propietario": {
                "tipo": _tipo_legible(d.get("v_tipo")),
                "area": float(d["v_area"]) if d.get("v_area") else None,
                "habitaciones": d.get("v_hab"),
                "intencion": d.get("v_intencion"),
                "plazo": d.get("v_plazo"),
                "venta": (d.get("v_resultado") or {}).get("venta"),
            } if d["tipo"] == "valoracion" else None,
            "seguimiento": seguimiento_service.salida(d),
        })
    return {"ok": True, "total": total or 0, "items": items}


# =========================================================================
# Reportes / reembolsos
# =========================================================================

MOTIVOS_REPORTE = {"numero_equivocado", "no_contesta", "no_es_el_agente", "ya_no_disponible", "otro"}


def reportar_invalido(user_id: int, desbloqueo_id: int, motivo: str,
                      detalle: Optional[str] = None) -> Dict[str, Any]:
    """
    Reporta un contacto desbloqueado que no sirve. Si el usuario no ha pasado su
    tope mensual de reembolsos, el crédito se devuelve en el acto; si no, el
    reporte queda para revisión del admin.
    """
    if motivo not in MOTIVOS_REPORTE:
        return _error("motivo_invalido", f"Motivo inválido. Usa uno de: {sorted(MOTIVOS_REPORTE)}.")
    with get_db() as db:
        cur = db.cursor
        cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (_LOCK_COBRO, user_id))
        d = fetch_one(cur, """
            SELECT id, tipo, ref_id, estado, fuente_credito, created_at FROM desbloqueos
            WHERE id = %s AND user_id = %s
        """, (desbloqueo_id, user_id))
        if not d:
            return _error("no_encontrado", "No encontré ese contacto desbloqueado.")
        if d["fuente_credito"] == "gratis":
            return _error("no_cobrado", "Ese contacto no te costó ninguna llave; no hay nada que devolver.")
        if d["estado"] != "vigente":
            return _error("ya_reembolsado", "La llave de ese contacto ya te fue devuelta.")
        if scalar(cur, "SELECT 1 FROM reportes_contacto WHERE desbloqueo_id = %s", (desbloqueo_id,)):
            return _error("ya_reportado", "Ya reportaste ese contacto; lo estamos revisando.")
        if d["created_at"] < _ahora() - timedelta(days=DIAS_PARA_REPORTAR):
            return _error("fuera_de_plazo",
                          f"Los contactos se pueden reportar hasta {DIAS_PARA_REPORTAR} días después de desbloquearlos.")

        vendido = _es_vendido(d["tipo"], motivo)
        tope = limite_reembolsos_vendido_mes() if vendido else limite_reembolsos_mes()
        reembolsar = _reembolsos_este_mes(cur, user_id, vendido) < tope
        cur.execute("""
            INSERT INTO reportes_contacto (desbloqueo_id, user_id, motivo, detalle, reembolsado,
                                           resuelto_at, resolucion)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        """, (desbloqueo_id, user_id, motivo, detalle, reembolsar,
              _ahora() if reembolsar else None, "Reembolso automático" if reembolsar else None))
        if reembolsar:
            cur.execute("UPDATE desbloqueos SET estado = 'reembolsado' WHERE id = %s", (desbloqueo_id,))
        if d["tipo"] == "propiedad" and motivo == "ya_no_disponible":
            # «Ya se vendió» (R23): quien abrió el contacto habló con el dueño. Se baja para todos de una vez,
            # aunque el link siga vivo: desactivada_por = 'reporte_agente' (la revalidación solo reactiva lo
            # que bajó ella misma, desactivada_por = 'validador').
            cur.execute("""
                UPDATE propiedades SET activa = FALSE, desactivada_por = 'reporte_agente',
                       disponibilidad_motivo = 'Un agente reportó que ya se vendió'
                WHERE id = %s AND activa RETURNING id
            """, (d["ref_id"],))
            if cur.fetchone():
                cur.execute("""
                    INSERT INTO verificaciones_disponibilidad (propiedad_id, veredicto, motivo, origen, cambio)
                    VALUES (%s, 'muerto', 'reportado_vendido', 'reporte_agente', 'desactivada')
                """, (d["ref_id"],))
        db.conn.commit()

    if reembolsar:
        return {"ok": True, "reembolsado": True,
                "mensaje": "Gracias por avisar. Te devolvimos la llave y vamos a revisar ese contacto."}
    return {"ok": True, "reembolsado": False,
            "mensaje": "Gracias por avisar. Ya usaste las devoluciones automáticas de llaves de este mes; "
                       "el equipo de Fynder revisa tu reporte y te responde."}


# =========================================================================
# Términos y uso justo
# =========================================================================

def aceptar_terminos(user_id: int, version: str = TERMINOS_VERSION) -> Dict[str, Any]:
    with get_db() as db:
        db.cursor.execute("""
            UPDATE chat_users SET terminos_aceptados_at = NOW(), terminos_version = %s
            WHERE id = %s RETURNING terminos_aceptados_at
        """, (version, user_id))
        row = db.cursor.fetchone()
        db.conn.commit()
    if not row:
        return _error("no_encontrado", "Usuario no encontrado.")
    return {"ok": True, "terminos_version": version,
            "terminos_aceptados_at": row["terminos_aceptados_at"].isoformat()}


def registrar_busqueda(user_id: int) -> Dict[str, Any]:
    """Suma una búsqueda al uso justo del día. {permitido, usadas, limite}."""
    with get_db() as db:
        usadas = scalar(db.cursor, f"""
            INSERT INTO uso_diario (user_id, fecha, busquedas)
            VALUES (%s, (NOW() AT TIME ZONE '{TZ}')::date, 1)
            ON CONFLICT (user_id, fecha) DO UPDATE SET busquedas = uso_diario.busquedas + 1
            RETURNING busquedas
        """, (user_id,))
        db.conn.commit()
    limite = limite_busquedas_dia()
    return {"permitido": usadas <= limite, "usadas": usadas, "limite": limite}


# =========================================================================
# Administración
# =========================================================================

def activar_plan(user_id: int, plan_codigo: str, referencia_pago: Optional[str] = None,
                 notas: Optional[str] = None, admin: Optional[str] = None) -> Dict[str, Any]:
    """
    Registra un periodo pagado de 30 días (+5 de gracia). Si el usuario renueva
    antes de que termine su gracia, el periodo nuevo arranca al `fin` del
    anterior (pagar tarde no regala días).
    """
    with get_db() as db:
        res = activar_plan_en(db.cursor, user_id, plan_codigo, referencia_pago, notas, admin)
        db.conn.commit()
    return res


def activar_plan_en(cur, user_id: int, plan_codigo: str, referencia_pago: Optional[str] = None,
                    notas: Optional[str] = None, admin: Optional[str] = None,
                    precio_cop: Optional[int] = None, ya_pagado: bool = False,
                    bono: Optional[bool] = None) -> Dict[str, Any]:
    """`activar_plan` dentro de una transacción del caller (no hace commit).
    `precio_cop` registra lo realmente pagado (si no, el precio del plan hoy).
    `ya_pagado`: el agente ya pagó (Wompi), así que se activa aunque el plan se
    haya desactivado entre el checkout y la aprobación.
    `bono`: doble de llaves del lanzamiento. None = automático (primera suscripción
    dentro de la ventana); True/False lo fuerza el admin."""
    plan = fetch_one(cur, "SELECT * FROM planes WHERE codigo = %s AND (activo OR %s)", (plan_codigo, ya_pagado))
    if not plan or plan_codigo == "prueba" or plan.get("tipo") in ("paquete", "fotos", "complemento"):
        raise SuscripcionError(f"Plan inválido: {plan_codigo}")
    if not _usuario(cur, user_id):
        raise SuscripcionError(f"Usuario {user_id} no existe")
    cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (_LOCK_COBRO, user_id))
    previo = fetch_one(cur, """
        SELECT fin, gracia_hasta FROM suscripciones
        WHERE user_id = %s AND estado = 'activa' AND gracia_hasta > NOW()
        ORDER BY inicio DESC LIMIT 1
    """, (user_id,))
    inicio = max(_ahora(), previo["fin"]) if previo else _ahora()
    fin = inicio + timedelta(days=DIAS_PERIODO)
    extra = 0
    if plan_codigo in PLANES_CON_BONO and (bono if bono is not None else bool(ventana_lanzamiento(cur, user_id))):
        extra = int(plan["desbloqueos_mes"])
    cur.execute("""
        INSERT INTO suscripciones (user_id, plan_codigo, desbloqueos_incluidos, fotos_ia_incluidas, precio_cop,
                                   inicio, fin, gracia_hasta, referencia_pago, notas, activada_por, bono_lanzamiento)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id, inicio, fin, gracia_hasta
    """, (user_id, plan_codigo, plan["desbloqueos_mes"] + extra, plan.get("fotos_ia") or 0,
          plan["precio_cop"] if precio_cop is None else precio_cop, inicio, fin,
          fin + timedelta(days=DIAS_GRACIA), referencia_pago, notas, admin, extra))
    row = cur.fetchone()
    return {"ok": True, "suscripcion_id": row["id"], "plan": plan_codigo,
            "inicio": row["inicio"].isoformat(), "fin": row["fin"].isoformat(),
            "gracia_hasta": row["gracia_hasta"].isoformat(), "bono_lanzamiento": extra}


def abonar_paquete_en(cur, user_id: int, plan_codigo: str, referencia_pago: str,
                      admin: Optional[str] = None) -> Dict[str, Any]:
    """Llaves sueltas compradas (plan de tipo 'paquete'): se suman al saldo y no vencen.
    Dentro de la transacción del caller (no hace commit)."""
    plan = fetch_one(cur, "SELECT * FROM planes WHERE codigo = %s", (plan_codigo,))
    if not plan or plan.get("tipo") != "paquete" or not plan["desbloqueos_mes"]:
        raise SuscripcionError(f"Paquete inválido: {plan_codigo}")
    cur.execute("""
        INSERT INTO creditos_movimientos (user_id, tipo, cantidad, referencia, creado_por)
        VALUES (%s, 'extra', %s, %s, %s) RETURNING id
    """, (user_id, plan["desbloqueos_mes"], referencia_pago, admin))
    return {"ok": True, "movimiento_id": cur.fetchone()["id"], "llaves": plan["desbloqueos_mes"]}


def cancelar_suscripcion(suscripcion_id: int) -> Dict[str, Any]:
    with get_db() as db:
        db.cursor.execute("UPDATE suscripciones SET estado = 'cancelada' WHERE id = %s RETURNING id",
                          (suscripcion_id,))
        ok = db.cursor.fetchone() is not None
        db.conn.commit()
    return {"ok": ok}


def agregar_creditos(user_id: int, cantidad: int, tipo: str = "extra",
                     referencia: Optional[str] = None, admin: Optional[str] = None) -> Dict[str, Any]:
    if tipo not in ("extra", "ajuste"):
        raise SuscripcionError("tipo debe ser 'extra' o 'ajuste'")
    cantidad = int(cantidad)
    if cantidad == 0 or (tipo == "extra" and cantidad < 0):
        raise SuscripcionError("Cantidad inválida")
    with get_db() as db:
        if not _usuario(db.cursor, user_id):
            raise SuscripcionError(f"Usuario {user_id} no existe")
        db.cursor.execute("""
            INSERT INTO creditos_movimientos (user_id, tipo, cantidad, referencia, creado_por)
            VALUES (%s, %s, %s, %s, %s) RETURNING id
        """, (user_id, tipo, cantidad, referencia, admin))
        mov = db.cursor.fetchone()["id"]
        db.conn.commit()
    return {"ok": True, "movimiento_id": mov}


def verificar_telefono(user_id: int, verificado: bool = True) -> Dict[str, Any]:
    with get_db() as db:
        cur = db.cursor
        if verificado and scalar(cur, """
            SELECT 1 FROM chat_users o JOIN chat_users u ON u.id = %s
            WHERE o.id <> u.id AND o.activo AND o.telefono_verificado AND o.telefono = u.telefono
        """, (user_id,)):
            # Un celular verificado es de UNA cuenta ("propio" y "mis inmuebles" salen de él).
            raise SuscripcionError("Ese celular ya está verificado en otra cuenta activa")
        cur.execute("""
            UPDATE chat_users SET telefono_verificado = %s,
                   telefono_verificado_at = CASE WHEN %s THEN NOW() ELSE NULL END
            WHERE id = %s RETURNING id
        """, (verificado, verificado, user_id))
        if not cur.fetchone():
            raise SuscripcionError(f"Usuario {user_id} no existe")
        if verificado:
            asegurar_prueba(cur, _usuario(cur, user_id))
        db.conn.commit()
    if verificado:
        try:  # referidos: verificado por el admin también cuenta (nunca bloquea)
            from src.services.referidos_service import premiar
            premiar(user_id)
        except Exception as e:  # noqa: BLE001
            print(f"⚠️ Referidos al verificar {user_id}: {e}")
    return {"ok": True, "telefono_verificado": verificado}


def actualizar_plan(codigo: str, **campos) -> Dict[str, Any]:
    permitidos = {"nombre", "precio_cop", "desbloqueos_mes", "fotos_ia", "activo"}
    sets = {k: v for k, v in campos.items() if k in permitidos and v is not None}
    if not sets:
        raise SuscripcionError("Nada que actualizar")
    asignaciones = ", ".join(f"{k} = %s" for k in sets)
    with get_db() as db:
        db.cursor.execute(f"""
            UPDATE planes SET {asignaciones}, updated_at = NOW() WHERE codigo = %s RETURNING *
        """, (*sets.values(), codigo))
        row = db.cursor.fetchone()
        db.conn.commit()
    if not row:
        raise SuscripcionError(f"Plan {codigo} no existe")
    return {"ok": True, "plan": dict(row)}


def listar_planes() -> List[Dict[str, Any]]:
    with get_db() as db:
        return fetch_all(db.cursor, "SELECT * FROM planes ORDER BY orden")


_FILTROS = {
    "vigentes": "s.id IS NOT NULL AND NOW() < s.fin",
    "gracia": "s.id IS NOT NULL AND s.fin <= NOW() AND NOW() < s.gracia_hasta",
    "vencidas": "s.id IS NOT NULL AND s.gracia_hasta <= NOW()",
    "sin_plan": "s.id IS NULL",
    "todas": "TRUE",
}


def listar_suscripciones(filtro: str = "todas", q: Optional[str] = None,
                         limit: int = 300) -> List[Dict[str, Any]]:
    """Usuarios con su último periodo y saldo (para el admin)."""
    where = _FILTROS.get(filtro, "TRUE")
    params: List[Any] = []
    if q:
        where += " AND (u.nombre ILIKE %s OR u.email ILIKE %s OR u.telefono ILIKE %s)"
        params += [f"%{q}%"] * 3
    with get_db() as db:
        rows = fetch_all(db.cursor, f"""
            SELECT u.id, u.nombre, u.email, u.telefono, u.activo, u.telefono_verificado,
                   u.terminos_aceptados_at, u.origen,
                   s.id AS suscripcion_id, s.plan_codigo, s.inicio, s.fin, s.gracia_hasta,
                   s.desbloqueos_incluidos,
                   (SELECT COUNT(*) FROM desbloqueos d
                     WHERE d.suscripcion_id = s.id AND d.fuente_credito = 'plan'
                       AND d.estado = 'vigente') AS plan_usados,
                   (SELECT COALESCE(SUM(c.cantidad), 0) FROM creditos_movimientos c
                     WHERE c.user_id = u.id)
                   - (SELECT COUNT(*) FROM desbloqueos d
                       WHERE d.user_id = u.id AND d.fuente_credito = 'saldo'
                         AND d.estado = 'vigente') AS saldo,
                   (SELECT COUNT(*) FROM desbloqueos d WHERE d.user_id = u.id) AS total_desbloqueos
            FROM chat_users u
            LEFT JOIN LATERAL (
                SELECT * FROM suscripciones s
                WHERE s.user_id = u.id AND s.estado = 'activa'
                ORDER BY s.inicio DESC LIMIT 1
            ) s ON TRUE
            WHERE {where}
            ORDER BY s.fin DESC NULLS LAST, u.nombre
            LIMIT %s
        """, (*params, int(limit)))
    for r in rows:
        for k in ("inicio", "fin", "gracia_hasta", "terminos_aceptados_at"):
            if r.get(k):
                r[k] = r[k].isoformat()
    return rows


def detalle_usuario(user_id: int) -> Dict[str, Any]:
    with get_db() as db:
        cur = db.cursor
        periodos = fetch_all(cur, """
            SELECT * FROM suscripciones WHERE user_id = %s ORDER BY inicio DESC
        """, (user_id,))
        movimientos = fetch_all(cur, """
            SELECT * FROM creditos_movimientos WHERE user_id = %s ORDER BY created_at DESC
        """, (user_id,))
        reportes = fetch_all(cur, """
            SELECT * FROM reportes_contacto WHERE user_id = %s ORDER BY created_at DESC
        """, (user_id,))
    return {"estado": estado(user_id), "periodos": periodos, "movimientos": movimientos,
            "desbloqueos": listar_desbloqueos(user_id, limit=200)["items"], "reportes": reportes}


def listar_reportes(pendientes: bool = True) -> List[Dict[str, Any]]:
    with get_db() as db:
        return fetch_all(db.cursor, f"""
            SELECT r.*, d.tipo, d.ref_id, d.contacto_telefono, d.contacto_nombre,
                   u.nombre AS usuario_nombre, u.email AS usuario_email,
                   p.codigo_propiedad
            FROM reportes_contacto r
            JOIN desbloqueos d ON d.id = r.desbloqueo_id
            JOIN chat_users u ON u.id = r.user_id
            LEFT JOIN propiedades p ON d.tipo = 'propiedad' AND p.id = d.ref_id
            {"WHERE r.resuelto_at IS NULL" if pendientes else ""}
            ORDER BY r.created_at DESC LIMIT 300
        """)


def resolver_reporte(reporte_id: int, reembolsar: bool, resolucion: Optional[str] = None) -> Dict[str, Any]:
    with get_db() as db:
        cur = db.cursor
        rep = fetch_one(cur, "SELECT * FROM reportes_contacto WHERE id = %s", (reporte_id,))
        if not rep:
            raise SuscripcionError(f"Reporte {reporte_id} no existe")
        cur.execute("""
            UPDATE reportes_contacto
            SET reembolsado = reembolsado OR %s, resuelto_at = NOW(), resolucion = %s
            WHERE id = %s
        """, (reembolsar, resolucion, reporte_id))
        if reembolsar:
            cur.execute("UPDATE desbloqueos SET estado = 'reembolsado' WHERE id = %s",
                        (rep["desbloqueo_id"],))
        db.conn.commit()
    return {"ok": True, "reembolsado": reembolsar}
