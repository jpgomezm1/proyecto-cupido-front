"""
Uso de los agentes para el admin (Admin › Uso, 15-nov-2026): embudo, uso por función y nivel de cada agente.

Una sola lista de funciones (FUNCIONES), cada una con la tabla que la registra en la base de Fynder, que tiene
todo el historial. De ahí salen las tres vistas:

- embudo(dias): los agentes que se registraron en el periodo y hasta qué paso llegaron (registro → celular →
  buscó → compartió → abrió un contacto → pagó), cuánto se demoraron y quiénes se quedaron en cada paso.
- funciones(dias): cuántos agentes usan cada función y cuántas veces, contra el periodo anterior, y qué
  secciones de la app miran (PostHog si hay llave de lectura; si no, `eventos_uso`).
- agentes(dias): cada agente con sus días activos, su nivel, lo que usó y, de PostHog, sesiones, minutos
  activos y si entra desde el celular.

Sin cuentas internas (FYNDER_CUENTAS_INTERNAS) ni de constructora, ni cuentas pre-cargadas sin entregar.
"""

import os
import time
from statistics import median
from typing import Any, Dict, List, Optional, Tuple

from src.services.db import fetch_all, get_db
from src.services import tablero_service as tablero

# clave, nombre, grupo, consulta (u = chat_users.id, t = cuándo)
FUNCIONES: List[Tuple[str, str, str, str]] = [
    ("findy", "Buscar con Findy", "Buscar", """
        SELECT c.user_id AS u, m.fecha_creacion AS t FROM mensajes_conversacion m
        JOIN conversaciones_busqueda c ON c.id = m.conversacion_id WHERE m.role = 'user'"""),
    ("inmueble", "Abrir la ficha de un inmueble", "Buscar",
     "SELECT user_id, created_at FROM eventos_uso WHERE evento = 'inmueble_abierto'"),
    ("mercado", "Mercado (inventario y mapa)", "Buscar",
     "SELECT user_id, created_at FROM eventos_uso WHERE evento = 'pagina_vista' AND ruta LIKE '/app/mercado%%'"),
    ("analisis", "Análisis a fondo", "Buscar",
     "SELECT user_id, created_at FROM analisis_ia WHERE estado IS DISTINCT FROM 'error'"),
    ("guardar", "Guardar inmuebles", "Clientes", """
        SELECT user_id, fecha_agregada FROM chat_user_favorites
        UNION ALL SELECT c.user_id, ci.created_at FROM cliente_inmuebles ci JOIN clientes_agente c ON c.id = ci.cliente_id"""),
    ("cliente", "Crear un cliente", "Clientes", "SELECT user_id, created_at FROM clientes_agente"),
    ("compartir", "Compartir con un cliente", "Clientes", "SELECT user_id, created_at FROM shared_property_selections"),
    ("visto", "Su cliente abrió lo compartido", "Clientes", "SELECT user_id, primera_vista FROM piezas_vistas"),
    ("alertas", "Leer alertas", "Clientes", "SELECT user_id, leida_at FROM alertas WHERE leida_at IS NOT NULL"),
    ("encargos", "Encargos a Findy", "Clientes", "SELECT user_id, created_at FROM encargos"),
    ("contacto", "Abrir un contacto", "Contactos", "SELECT user_id, created_at FROM desbloqueos"),
    ("publicar", "Publicar un inmueble", "Su inventario",
     "SELECT user_id, created_at FROM eventos_uso WHERE evento = 'inmueble_publicado'"),
    ("fotos_ia", "Fotos con IA", "Su inventario", "SELECT user_id, created_at FROM fotos_mejoradas"),
    ("valorador", "Propietario desde su valorador", "Su inventario",
     "SELECT agente_id, created_at FROM valoraciones WHERE agente_id IS NOT NULL"),
    ("mcp", "Usar Fynder desde su IA (MCP)", "Su IA", "SELECT user_id, created_at FROM mcp_tool_calls"),
    ("pago", "Pagar un plan", "Plan", "SELECT user_id, created_at FROM pagos WHERE estado = 'aprobado'"),
]
NOMBRES = {k: n for k, n, _, _ in FUNCIONES}

# Pasos del embudo: (clave, nombre, funciones que lo cumplen; None = se registró / verificó el celular)
PASOS: List[Tuple[str, str, Optional[Tuple[str, ...]]]] = [
    ("registro", "Se registró", None),
    ("celular", "Verificó su celular", None),
    ("busco", "Buscó (Findy o su IA)", ("findy", "mcp")),
    ("compartio", "Compartió con un cliente", ("compartir",)),
    ("contacto", "Abrió un contacto", ("contacto",)),
    ("pago", "Pagó un plan", ("pago",)),
]

# Nivel por días activos en el periodo (normalizado a 30 días).
NIVELES = [("alto", 8), ("medio", 3), ("bajo", 1)]


def _agentes_sql() -> str:
    return """SELECT id FROM chat_users
              WHERE id <> ALL(%(internos)s) AND constructora_id IS NULL AND eliminada_at IS NULL AND activo
                AND (COALESCE(origen, '') <> 'provision' OR acceso_entregado)"""


def _f_sql() -> str:
    partes = [f"SELECT '{k}' AS k, x.u, x.t FROM ({q}) AS x(u, t)" for k, _, _, q in FUNCIONES]
    return "\n UNION ALL ".join(partes)


def _act_sql() -> str:
    """Un agente está activo el día que usa cualquier función o abre una página de la app."""
    return f"""SELECT u, t FROM f
               UNION ALL SELECT user_id, created_at FROM eventos_uso WHERE evento <> 'cuenta_creada'"""


def _nivel(dias_activos: int, dias: int, alguna_vez: bool) -> str:
    por_mes = dias_activos * 30 / max(dias, 1)
    for nombre, minimo in NIVELES:
        if dias_activos and por_mes >= minimo:
            return nombre
    if dias_activos:
        return "bajo"
    return "dormido" if alguna_vez else "sin_empezar"


def _v(x: Any) -> Any:
    return x.isoformat() if hasattr(x, "isoformat") else x


# ── Embudo ─────────────────────────────────────────────────────────────────

def embudo(dias: int = 90) -> Dict[str, Any]:
    """Agentes registrados en los últimos `dias` (0 = todos) y hasta qué paso llegaron, en orden."""
    with get_db() as db:
        filas = fetch_all(db.cursor, f"""
            WITH ag AS ({_agentes_sql()}), f AS ({_f_sql()}),
                 primeros AS (SELECT u, k, MIN(t) AS t FROM f WHERE u IN (SELECT id FROM ag) GROUP BY u, k)
            SELECT u.id, u.nombre, u.fecha_creacion AS registro,
                   CASE WHEN u.telefono_verificado THEN COALESCE(u.telefono_verificado_at, u.fecha_creacion) END AS celular,
                   (SELECT jsonb_object_agg(p.k, p.t) FROM primeros p WHERE p.u = u.id) AS primeros,
                   (SELECT MAX(t) FROM ({_act_sql()}) a WHERE a.u = u.id) AS ultimo
            FROM chat_users u
            WHERE u.id IN (SELECT id FROM ag) AND (%(dias)s = 0 OR u.fecha_creacion > NOW() - %(dias)s * INTERVAL '1 day')
            ORDER BY u.fecha_creacion DESC
        """, {"internos": tablero._internos(), "dias": int(dias)})

    import datetime as dt

    def fecha(x: Any) -> Optional[dt.datetime]:
        if x is None:
            return None
        if isinstance(x, str):
            x = dt.datetime.fromisoformat(x.replace("Z", "+00:00"))
        return x.replace(tzinfo=None) if getattr(x, "tzinfo", None) else x

    agentes = []
    for f in filas:
        prim = f["primeros"] or {}
        cuando: Dict[str, Optional[dt.datetime]] = {"registro": fecha(f["registro"]), "celular": fecha(f["celular"])}
        for clave, _, fns in PASOS[2:]:
            ts = [fecha(prim[k]) for k in fns or () if prim.get(k)]
            cuando[clave] = min(ts) if ts else None
        # Hasta dónde llegó, en orden: el primer paso que le falta corta el embudo.
        hasta = 0
        for i, (clave, _, _) in enumerate(PASOS):
            if cuando[clave] is None:
                break
            hasta = i
        agentes.append({"id": f["id"], "nombre": f["nombre"], "registro": _v(f["registro"]), "ultimo": _v(f["ultimo"]),
                        "hasta": hasta, "cuando": cuando})

    pasos = []
    for i, (clave, nombre, _) in enumerate(PASOS):
        llegaron = [a for a in agentes if a["hasta"] >= i]
        demoras = [(a["cuando"][clave] - a["cuando"]["registro"]).total_seconds() / 86400
                   for a in llegaron if i > 0 and a["cuando"][clave] and a["cuando"]["registro"]]
        quedaron = [a for a in agentes if a["hasta"] == i]
        pasos.append({
            "clave": clave, "nombre": nombre, "agentes": len(llegaron),
            "dias_mediana": round(max(0.0, median(demoras)), 1) if demoras else None,
            # Los que llegaron aquí y no dieron el paso siguiente (el último paso no tiene siguiente).
            "se_quedaron": [] if i == len(PASOS) - 1 else [
                {"id": a["id"], "nombre": a["nombre"], "registro": a["registro"], "ultimo": a["ultimo"]}
                for a in quedaron],
        })
    return {"dias": int(dias), "total": len(agentes), "pasos": pasos}


# ── Funciones ──────────────────────────────────────────────────────────────

def funciones(dias: int = 30) -> Dict[str, Any]:
    d = int(dias)
    with get_db() as db:
        cur = db.cursor
        filas = fetch_all(cur, f"""
            WITH ag AS ({_agentes_sql()}), f AS ({_f_sql()})
            SELECT k,
                   COUNT(DISTINCT u) FILTER (WHERE t > NOW() - %(d)s * INTERVAL '1 day') AS agentes,
                   COUNT(*) FILTER (WHERE t > NOW() - %(d)s * INTERVAL '1 day') AS veces,
                   COUNT(DISTINCT u) FILTER (WHERE t > NOW() - 2 * %(d)s * INTERVAL '1 day'
                                               AND t <= NOW() - %(d)s * INTERVAL '1 day') AS agentes_antes,
                   COUNT(*) FILTER (WHERE t > NOW() - 2 * %(d)s * INTERVAL '1 day'
                                      AND t <= NOW() - %(d)s * INTERVAL '1 day') AS veces_antes,
                   COUNT(DISTINCT u) AS agentes_siempre, MAX(t) AS ultima
            FROM f WHERE u IN (SELECT id FROM ag) GROUP BY k
        """, {"internos": tablero._internos(), "d": d})
        activos = fetch_all(cur, f"""
            WITH ag AS ({_agentes_sql()}), f AS ({_f_sql()})
            SELECT COUNT(DISTINCT u) FILTER (WHERE t > NOW() - %(d)s * INTERVAL '1 day') AS ahora,
                   COUNT(DISTINCT u) FILTER (WHERE t > NOW() - 2 * %(d)s * INTERVAL '1 day'
                                               AND t <= NOW() - %(d)s * INTERVAL '1 day') AS antes
            FROM ({_act_sql()}) a WHERE u IN (SELECT id FROM ag)
        """, {"internos": tablero._internos(), "d": d})[0]
    por = {f["k"]: f for f in filas}
    lista = []
    for clave, nombre, grupo, _ in FUNCIONES:
        f = por.get(clave) or {}
        lista.append({"clave": clave, "nombre": nombre, "grupo": grupo,
                      "agentes": int(f.get("agentes") or 0), "veces": int(f.get("veces") or 0),
                      "agentes_antes": int(f.get("agentes_antes") or 0), "veces_antes": int(f.get("veces_antes") or 0),
                      "agentes_siempre": int(f.get("agentes_siempre") or 0), "ultima": _v(f.get("ultima"))})
    return {"dias": d, "activos": int(activos["ahora"] or 0), "activos_antes": int(activos["antes"] or 0),
            "funciones": lista, "secciones": secciones(d)}


# Secciones de la app del agente por ruta (/app/<seccion>).
SECCIONES = {"": "Inicio", "findy": "Findy", "mercado": "Mercado", "clientes": "Negocios", "inmuebles": "Mis inmuebles",
             "cuenta": "Mi cuenta", "conectar-ia": "Conectar su IA", "pagina": "Mi página (quitada)",
             "verificar-celular": "Verificar celular", "constructora": "Constructora", "bienvenida": "Bienvenida"}

_CACHE: Dict[Tuple[str, int], Tuple[float, Any]] = {}
_TTL = 600


def _cache(clave: Tuple[str, int], fn):
    if clave in _CACHE and time.time() - _CACHE[clave][0] < _TTL:
        return _CACHE[clave][1]
    res = fn()
    _CACHE[clave] = (time.time(), res)
    return res


def _excluir_posthog() -> str:
    ids = tablero._internos() + _constructoras()
    return " AND ".join(f"distinct_id != 'agente-{i}'" for i in ids) or "1 = 1"


def _constructoras() -> List[int]:
    try:
        with get_db() as db:
            return [int(r["id"]) for r in fetch_all(db.cursor, "SELECT id FROM chat_users WHERE constructora_id IS NOT NULL")]
    except Exception:  # noqa: BLE001
        return []


def secciones(dias: int) -> Dict[str, Any]:
    """Qué secciones de la app abren: vistas y agentes por sección."""
    d = int(dias)

    def de_posthog():
        filas = tablero._hogql(f"""
            SELECT splitByChar('/', ifNull(properties.$pathname, '/'))[3] AS s, count(), count(DISTINCT distinct_id)
            FROM events WHERE event = '$pageview' AND timestamp > now() - INTERVAL {d} DAY
              AND distinct_id LIKE 'agente-%' AND {_excluir_posthog()}
              AND startsWith(ifNull(properties.$pathname, ''), '/app')
            GROUP BY s ORDER BY count() DESC LIMIT 20""")
        return {"fuente": "posthog", "filas": [{"seccion": SECCIONES.get(f[0] or "", f[0] or "Inicio"),
                                                "vistas": int(f[1]), "agentes": int(f[2])} for f in filas]}

    if tablero._posthog_config():
        try:
            return _cache(("secciones", d), de_posthog)
        except Exception:  # noqa: BLE001 — sin PostHog, lo guardado en Fynder
            pass
    with get_db() as db:
        filas = fetch_all(db.cursor, f"""
            WITH ag AS ({_agentes_sql()})
            SELECT split_part(COALESCE(ruta, '/'), '/', 3) AS s, COUNT(*) AS vistas, COUNT(DISTINCT user_id) AS agentes
            FROM eventos_uso WHERE evento = 'pagina_vista' AND created_at > NOW() - %(d)s * INTERVAL '1 day'
              AND user_id IN (SELECT id FROM ag) AND COALESCE(ruta, '') LIKE '/app%%'
            GROUP BY 1 ORDER BY 2 DESC LIMIT 20
        """, {"internos": tablero._internos(), "d": d})
    return {"fuente": "fynder", "filas": [{"seccion": SECCIONES.get(f["s"] or "", f["s"] or "Inicio"),
                                           "vistas": int(f["vistas"]), "agentes": int(f["agentes"])} for f in filas]}


# ── Por agente ─────────────────────────────────────────────────────────────

def _posthog_agentes(dias: int) -> Dict[int, Dict[str, Any]]:
    """Sesiones, minutos activos (grabaciones), dispositivo y última visita de cada agente en PostHog."""
    if not tablero._posthog_config():
        return {}
    d = int(dias)

    def consultar():
        out: Dict[int, Dict[str, Any]] = {}
        for did, ses, ult, disp in tablero._hogql(f"""
                SELECT distinct_id, count(DISTINCT $session_id), max(timestamp), argMax(properties.$device_type, timestamp)
                FROM events WHERE timestamp > now() - INTERVAL {d} DAY AND distinct_id LIKE 'agente-%'
                  AND event != 'mcp_herramienta'
                GROUP BY distinct_id"""):
            if str(did)[7:].isdigit():
                out[int(str(did)[7:])] = {"sesiones": int(ses), "ultima_web": ult, "dispositivo": disp, "minutos": None}
        try:
            for did, mins in tablero._hogql(f"""
                    SELECT distinct_id, round(sum(active_milliseconds) / 60000) FROM raw_session_replay_events
                    WHERE min_first_timestamp > now() - INTERVAL {d} DAY AND distinct_id LIKE 'agente-%'
                    GROUP BY distinct_id"""):
                if str(did)[7:].isdigit():
                    out.setdefault(int(str(did)[7:]), {"sesiones": 0, "ultima_web": None, "dispositivo": None})["minutos"] = int(mins or 0)
        except Exception:  # noqa: BLE001 — las grabaciones son opcionales
            pass
        return out

    try:
        return _cache(("agentes", d), consultar)
    except Exception:  # noqa: BLE001
        return {}


def agentes(dias: int = 30) -> Dict[str, Any]:
    d = int(dias)
    with get_db() as db:
        cur = db.cursor
        base = fetch_all(cur, f"""
            WITH ag AS ({_agentes_sql()}), f AS ({_f_sql()}), act AS ({_act_sql()})
            SELECT u.id, u.nombre, u.fecha_creacion AS registro, u.telefono_verificado AS verificado,
                   (SELECT s.plan_codigo FROM suscripciones s WHERE s.user_id = u.id AND s.estado = 'activa'
                      AND COALESCE(s.gracia_hasta, s.fin) > NOW() ORDER BY s.fin DESC LIMIT 1) AS plan,
                   (SELECT COUNT(DISTINCT a.t::date) FROM act a WHERE a.u = u.id AND a.t > NOW() - %(d)s * INTERVAL '1 day') AS dias_activos,
                   (SELECT MAX(a.t) FROM act a WHERE a.u = u.id) AS ultimo,
                   (SELECT jsonb_object_agg(x.k, x.n) FROM (SELECT k, COUNT(*) AS n FROM f
                      WHERE f.u = u.id AND f.t > NOW() - %(d)s * INTERVAL '1 day' GROUP BY k) x) AS usos
            FROM chat_users u WHERE u.id IN (SELECT id FROM ag)
        """, {"internos": tablero._internos(), "d": d})
    ph = _posthog_agentes(d)
    filas = []
    for f in base:
        usos = {k: int(v) for k, v in (f["usos"] or {}).items()}
        p = ph.get(int(f["id"]), {})
        filas.append({
            "id": f["id"], "nombre": f["nombre"], "registro": _v(f["registro"]), "verificado": bool(f["verificado"]),
            "plan": f["plan"], "dias_activos": int(f["dias_activos"] or 0), "ultimo": _v(f["ultimo"]),
            "nivel": _nivel(int(f["dias_activos"] or 0), d, f["ultimo"] is not None),
            "usos": usos, "funciones_usadas": len(usos),
            "sesiones": p.get("sesiones"), "minutos": p.get("minutos"), "dispositivo": p.get("dispositivo"),
        })
    orden = {"alto": 0, "medio": 1, "bajo": 2, "dormido": 3, "sin_empezar": 4}
    filas.sort(key=lambda a: (orden[a["nivel"]], -a["dias_activos"], -(sum(a["usos"].values()))))
    cfg = tablero._posthog_config()
    return {"dias": d, "agentes": filas,
            "niveles": {k: sum(1 for a in filas if a["nivel"] == k) for k in orden},
            "funciones": [{"clave": k, "nombre": n, "grupo": g} for k, n, g, _ in FUNCIONES],
            "posthog": {"conectado": bool(ph), "proyecto": cfg[1] if cfg else None,
                        "host": cfg[2] if cfg else None}}
