"""
Admin › Uso › Reporte: el reporte de uso (el que se armaba a mano en HTML y se publicaba en Netlify),
calculado en vivo para cualquier periodo.

Cada sección es una consulta de solo lectura; si una falla, esa sección viene en null y el resto del
reporte sigue. El resultado se guarda 5 minutos por periodo (el admin lo pide cada minuto).

Lo que antes eran párrafos escritos a mano («lo que vemos») ahora son reglas sobre las mismas cifras
(`_hallazgos`), sin IA.
"""
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.services import tablero_service as tablero
from src.services import uso_service as uso
from src.services.db import fetch_all, get_db

TTL = 300
_CACHE: Dict[int, Tuple[float, Dict[str, Any]]] = {}

# Agentes que cuentan: los mismos de Admin › Uso (sin internos, constructoras ni cuentas sin entregar).
_AG = uso._agentes_sql()
_VENTA = "COALESCE(criterios->>'es_pedido', 'true') <> 'false'"


def _q(sql: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    p = {"internos": tablero._internos()}
    p.update(params or {})
    with get_db() as db:
        return fetch_all(db.cursor, sql, p)


def _seguro(fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except Exception as e:  # noqa: BLE001 — una sección rota no tumba el reporte
        print(f"[REPORTE_USO] {getattr(fn, '__name__', 'seccion')}: {e}")
        return None


def _f(v: Any) -> Any:
    if v is None:
        return None
    if hasattr(v, "isoformat"):
        return v.isoformat()
    try:
        return float(v) if not isinstance(v, int) else v
    except (TypeError, ValueError):
        return v


def _filas(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{k: _f(v) for k, v in r.items()} for r in rows]


# ── secciones ─────────────────────────────────────────────────────────────

def kpis(d: int) -> Dict[str, Any]:
    """Las cifras del periodo contra el periodo anterior del mismo largo."""
    r = _q(f"""
        WITH f AS ({uso._f_sql()}), act AS ({uso._act_sql()}), ag AS ({_AG}),
        m AS (SELECT c.user_id, m.fecha_creacion t FROM mensajes_conversacion m
              JOIN conversaciones_busqueda c ON c.id = m.conversacion_id
              WHERE m.role = 'assistant' AND c.user_id IN (SELECT id FROM ag))
        SELECT
          (SELECT COUNT(DISTINCT act.u) FROM act JOIN ag ON ag.id = act.u WHERE act.t > NOW() - %(d)s * INTERVAL '1 day') activos,
          (SELECT COUNT(DISTINCT act.u) FROM act JOIN ag ON ag.id = act.u
             WHERE act.t <= NOW() - %(d)s * INTERVAL '1 day' AND act.t > NOW() - 2 * %(d)s * INTERVAL '1 day') activos_antes,
          (SELECT COUNT(*) FROM m WHERE t > NOW() - %(d)s * INTERVAL '1 day') findy,
          (SELECT COUNT(DISTINCT user_id) FROM m WHERE t > NOW() - %(d)s * INTERVAL '1 day') findy_agentes,
          (SELECT COUNT(*) FROM m WHERE t <= NOW() - %(d)s * INTERVAL '1 day' AND t > NOW() - 2 * %(d)s * INTERVAL '1 day') findy_antes,
          (SELECT COUNT(*) FROM desbloqueos WHERE user_id IN (SELECT id FROM ag) AND created_at > NOW() - %(d)s * INTERVAL '1 day') contactos,
          (SELECT COUNT(DISTINCT user_id) FROM desbloqueos WHERE user_id IN (SELECT id FROM ag) AND created_at > NOW() - %(d)s * INTERVAL '1 day') contactos_agentes,
          (SELECT COUNT(*) FROM desbloqueos WHERE user_id IN (SELECT id FROM ag)
             AND created_at <= NOW() - %(d)s * INTERVAL '1 day' AND created_at > NOW() - 2 * %(d)s * INTERVAL '1 day') contactos_antes,
          (SELECT COUNT(*) FROM propiedades WHERE activa) inventario,
          (SELECT COUNT(*) FROM propiedades WHERE fecha_creacion > NOW() - %(d)s * INTERVAL '1 day'
             AND COALESCE(fuente, '') <> 'Constructora') inventario_entradas,
          (SELECT COUNT(*) FROM pedidos WHERE fecha_captura > NOW() - %(d)s * INTERVAL '1 day' AND {_VENTA}) pedidos,
          (SELECT COUNT(*) FROM pedidos WHERE fecha_captura <= NOW() - %(d)s * INTERVAL '1 day'
             AND fecha_captura > NOW() - 2 * %(d)s * INTERVAL '1 day' AND {_VENTA}) pedidos_antes,
          (SELECT COALESCE(SUM(estimated_cost_usd), 0) FROM ai_usage_log WHERE created_at > NOW() - %(d)s * INTERVAL '1 day') ia_usd,
          (SELECT COALESCE(SUM(estimated_cost_usd), 0) FROM ai_usage_log
             WHERE created_at <= NOW() - %(d)s * INTERVAL '1 day' AND created_at > NOW() - 2 * %(d)s * INTERVAL '1 day') ia_usd_antes
    """, {"d": d})[0]
    return {k: _f(v) for k, v in r.items()}


def agentes(d: int) -> Dict[str, Any]:
    """Cada agente activo con su actividad día a día (el mapa de calor) y su nivel, sesiones y minutos."""
    dias_mapa = min(d, 45)
    filas = _q(f"""
        WITH f AS ({uso._f_sql()}), act AS ({uso._act_sql()}), ag AS ({_AG})
        SELECT act.u AS id, (act.t AT TIME ZONE 'America/Bogota')::date AS dia, COUNT(*) AS n
        FROM act JOIN ag ON ag.id = act.u WHERE act.t > NOW() - %(d)s * INTERVAL '1 day'
        GROUP BY 1, 2
    """, {"d": dias_mapa})
    por_agente: Dict[int, Dict[str, int]] = {}
    for f in filas:
        por_agente.setdefault(f["id"], {})[f["dia"].isoformat()] = f["n"]
    info = {a["id"]: a for a in uso.agentes(d)["agentes"]}
    salida = []
    for uid, dias in por_agente.items():
        a = info.get(uid, {})
        salida.append({"id": uid, "nombre": a.get("nombre") or f"Agente {uid}", "nivel": a.get("nivel"),
                       "plan": a.get("plan"), "dias_activos": len(dias), "acciones": sum(dias.values()),
                       "sesiones": a.get("sesiones"), "minutos": a.get("minutos"), "dias": dias})
    salida.sort(key=lambda x: (-x["dias_activos"], -x["acciones"]))
    return {"dias_mapa": dias_mapa, "agentes": salida}


def horas(d: int) -> List[Dict[str, Any]]:
    """Cuándo trabajan: acciones por día de la semana y hora (Bogotá)."""
    return _filas(_q(f"""
        WITH f AS ({uso._f_sql()}), act AS ({uso._act_sql()}), ag AS ({_AG})
        SELECT EXTRACT(isodow FROM act.t AT TIME ZONE 'America/Bogota')::int AS dow,
               EXTRACT(hour FROM act.t AT TIME ZONE 'America/Bogota')::int AS hora, COUNT(*) AS n
        FROM act JOIN ag ON ag.id = act.u WHERE act.t > NOW() - %(d)s * INTERVAL '1 day' GROUP BY 1, 2
    """, {"d": d}))


def findy(d: int) -> Dict[str, Any]:
    """Respuestas por semana, cuántas sin resultados, tiempos, y conversaciones de una sola pregunta."""
    semanas = _filas(_q(f"""
        WITH ag AS ({_AG})
        SELECT date_trunc('week', m.fecha_creacion)::date AS semana, COUNT(*) AS respuestas,
               COUNT(*) FILTER (WHERE COALESCE(m.total_resultados, 0) = 0) AS sin_resultados,
               ROUND((percentile_cont(0.5) WITHIN GROUP (ORDER BY m.tiempo_respuesta_ms) / 1000.0)::numeric, 1) AS segundos
        FROM mensajes_conversacion m JOIN conversaciones_busqueda c ON c.id = m.conversacion_id
        WHERE m.role = 'assistant' AND c.user_id IN (SELECT id FROM ag)
          AND m.fecha_creacion > NOW() - GREATEST(%(d)s, 56) * INTERVAL '1 day'
        GROUP BY 1 ORDER BY 1
    """, {"d": d}))
    conv = _q(f"""
        WITH ag AS ({_AG})
        SELECT COUNT(*) AS conversaciones, COUNT(*) FILTER (WHERE n = 1) AS una_pregunta FROM (
          SELECT c.id, (SELECT COUNT(*) FROM mensajes_conversacion m WHERE m.conversacion_id = c.id AND m.role = 'user') n
          FROM conversaciones_busqueda c WHERE c.user_id IN (SELECT id FROM ag)
            AND c.fecha_creacion > NOW() - %(d)s * INTERVAL '1 day') x WHERE n > 0
    """, {"d": d})[0]
    return {"semanas": semanas, **{k: _f(v) for k, v in conv.items()}}


def inventario(d: int) -> Dict[str, Any]:
    """Entradas y salidas por semana, de qué portal entra y qué tan fresca está la verificación."""
    semanas = _filas(_q("""
        WITH e AS (SELECT date_trunc('week', fecha_creacion)::date s, COUNT(*) n FROM propiedades
                   WHERE fecha_creacion > NOW() - INTERVAL '8 weeks' AND COALESCE(fuente, '') <> 'Constructora' GROUP BY 1),
             s AS (SELECT date_trunc('week', created_at)::date s, COUNT(DISTINCT propiedad_id) n FROM verificaciones_disponibilidad
                   WHERE cambio = 'desactivada' AND created_at > NOW() - INTERVAL '8 weeks' GROUP BY 1)
        SELECT COALESCE(e.s, s.s) AS semana, COALESCE(e.n, 0) AS entraron, COALESCE(s.n, 0) AS salieron
        FROM e FULL JOIN s ON s.s = e.s ORDER BY 1
    """))
    portales = _filas(_q("""
        SELECT CASE WHEN url ILIKE '%%wasi%%' OR url ILIKE '%%inmo.co%%' THEN 'Wasi'
                    WHEN url ILIKE '%%lobbie%%' THEN 'Lobbie'
                    WHEN url ILIKE '%%pulppo%%' OR url ILIKE '%%tu360%%' THEN 'Pulppo / tu360'
                    WHEN url ILIKE '%%crmred%%' OR url ILIKE '%%habitar%%' THEN 'CRM Red'
                    WHEN url ILIKE '%%xposure%%' OR url ILIKE '%%mls%%' THEN 'MLS / Xposure'
                    WHEN url IS NULL OR url = '' THEN 'Subido en Fynder'
                    ELSE 'Otros portales' END AS portal, COUNT(*) AS n
        FROM propiedades WHERE fecha_creacion > NOW() - %(d)s * INTERVAL '1 day' AND COALESCE(fuente, '') <> 'Constructora'
        GROUP BY 1 ORDER BY 2 DESC
    """, {"d": d}))
    fresco = _q("""
        WITH u AS (SELECT p.id, MAX(v.created_at) ult FROM propiedades p
                   LEFT JOIN verificaciones_disponibilidad v ON v.propiedad_id = p.id WHERE p.activa GROUP BY 1)
        SELECT COUNT(*) AS activos, COUNT(*) FILTER (WHERE ult > NOW() - INTERVAL '8 days') AS verificados_8d FROM u
    """)[0]
    return {"semanas": semanas, "portales": portales, **{k: _f(v) for k, v in fresco.items()}}


_BANDAS_VENTA = """CASE WHEN m < 300 THEN '1|Menos de 300' WHEN m < 500 THEN '2|300 a 500' WHEN m < 800 THEN '3|500 a 800'
                        WHEN m < 1200 THEN '4|800 a 1.200' WHEN m < 2000 THEN '5|1.200 a 2.000' ELSE '6|2.000 o más' END"""
_BANDAS_ARRIENDO = """CASE WHEN m < 2 THEN '1|Menos de 2' WHEN m < 3.5 THEN '2|2 a 3,5' WHEN m < 5 THEN '3|3,5 a 5'
                           WHEN m < 8 THEN '4|5 a 8' ELSE '5|8 o más' END"""


def mercado(d: int) -> Dict[str, Any]:
    """Oferta contra demanda por rango de precio, zonas más pedidas y m² de apartamentos por municipio."""
    def bandas(neg: str, expr: str, rango_ped: str, rango_of: str) -> List[Dict[str, Any]]:
        dem = {r["b"]: r["n"] for r in _q(f"""
            SELECT {expr} AS b, COUNT(*) AS n FROM (
              SELECT (criterios->>'presupuesto_max')::numeric / 1e6 AS m FROM pedidos
              WHERE fecha_captura > NOW() - %(d)s * INTERVAL '1 day' AND criterios->>'negocio' = %(neg)s AND {_VENTA}
                AND criterios->>'presupuesto_max' ~ '^[0-9.]+$') x WHERE {rango_ped} GROUP BY 1
        """, {"d": d, "neg": neg})}
        of = {r["b"]: r["n"] for r in _q(f"""
            SELECT {expr} AS b, COUNT(*) AS n FROM (
              SELECT precio / 1e6 AS m FROM propiedades WHERE activa AND tipo_negocio ILIKE %(pat)s AND {rango_of}) x GROUP BY 1
        """, {"pat": f"{neg}%%"})}
        claves = sorted(set(dem) | set(of))
        tot_d, tot_o = sum(dem.values()) or 1, sum(of.values()) or 1
        return [{"rango": k.split("|", 1)[1], "pedidos": dem.get(k, 0), "oferta": of.get(k, 0),
                 "pedidos_pct": round(100 * dem.get(k, 0) / tot_d, 1), "oferta_pct": round(100 * of.get(k, 0) / tot_o, 1)}
                for k in claves]

    zonas = _filas(_q(f"""
        SELECT initcap(z) AS zona, COUNT(*) AS n FROM (
          SELECT lower(trim(jsonb_array_elements_text(criterios->'zonas'))) z FROM pedidos
          WHERE fecha_captura > NOW() - %(d)s * INTERVAL '1 day' AND {_VENTA} AND jsonb_typeof(criterios->'zonas') = 'array') x
        WHERE z <> '' GROUP BY 1 ORDER BY 2 DESC LIMIT 12
    """, {"d": d}))
    m2 = _filas(_q("""
        SELECT pb.municipio, COUNT(*) AS n,
               ROUND((percentile_cont(0.5) WITHIN GROUP (ORDER BY p.precio / p.area_construida) / 1e6)::numeric, 2) AS m2_millones
        FROM propiedades p JOIN propiedad_barrio pb ON pb.propiedad_id = p.id
        WHERE p.activa AND p.tipo_negocio ILIKE 'venta%%' AND p.tipo_propiedad ILIKE 'apartamento%%'
          AND p.area_construida BETWEEN 25 AND 600 AND p.precio > 80e6 AND pb.municipio IS NOT NULL
        GROUP BY 1 HAVING COUNT(*) >= 60 ORDER BY 3 DESC LIMIT 8
    """))
    return {"venta": bandas("venta", _BANDAS_VENTA, "m > 20", "precio > 50e6"),
            "arriendo": bandas("arriendo", _BANDAS_ARRIENDO, "m > 0.3 AND m < 100", "precio > 3e5 AND precio < 1e8"),
            "zonas": zonas, "m2": m2}


_TIPOS_ALERTA = {"comprador": "Compradores para sus inmuebles", "nuevo_inmueble": "Inmuebles para sus clientes",
                 "interes_cliente": "Le interesó a un cliente", "baja_precio": "Bajó de precio", "sube_precio": "Subió de precio"}


def alertas(d: int) -> Dict[str, Any]:
    """Cuántas alertas se generan, cuántas se leen y cuántos compradores terminaron en un contacto."""
    filas = _q(f"""
        WITH ag AS ({_AG})
        SELECT tipo, COUNT(*) AS generadas, COUNT(*) FILTER (WHERE leida_at IS NOT NULL) AS leidas,
               COUNT(*) FILTER (WHERE correo_at IS NOT NULL) AS por_correo, COUNT(DISTINCT user_id) AS agentes
        FROM alertas WHERE created_at > NOW() - %(d)s * INTERVAL '1 day' AND user_id IN (SELECT id FROM ag)
        GROUP BY 1 ORDER BY 2 DESC
    """, {"d": d})
    convertidos = _q(f"""
        WITH ag AS ({_AG})
        SELECT COUNT(DISTINCT a.id) AS n FROM alertas a
        JOIN desbloqueos x ON x.user_id = a.user_id AND x.tipo = 'pedido' AND x.ref_id::text = a.pedido_id::text
                          AND x.created_at >= a.created_at
        WHERE a.tipo = 'comprador' AND a.created_at > NOW() - %(d)s * INTERVAL '1 day' AND a.user_id IN (SELECT id FROM ag)
    """, {"d": d})[0]["n"]
    return {"tipos": [{**{k: _f(v) for k, v in f.items()}, "nombre": _TIPOS_ALERTA.get(f["tipo"], f["tipo"])} for f in filas],
            "compradores_a_contacto": convertidos}


def costo_ia(d: int) -> Dict[str, Any]:
    """Cuánto cuesta la IA por uso y por semana (registro de uso, en dólares)."""
    por_uso = _filas(_q("""
        SELECT COALESCE(usage_type, 'otro') AS uso, COUNT(*) AS llamadas, ROUND(SUM(estimated_cost_usd)::numeric, 2) AS usd
        FROM ai_usage_log WHERE created_at > NOW() - %(d)s * INTERVAL '1 day' GROUP BY 1 ORDER BY 3 DESC NULLS LAST LIMIT 10
    """, {"d": d}))
    semanas = _filas(_q("""
        SELECT date_trunc('week', created_at)::date AS semana, ROUND(SUM(estimated_cost_usd)::numeric, 2) AS usd
        FROM ai_usage_log WHERE created_at > NOW() - INTERVAL '8 weeks' GROUP BY 1 ORDER BY 1
    """))
    return {"por_uso": por_uso, "semanas": semanas}


def mcp(d: int) -> Dict[str, Any]:
    """Uso desde Claude/ChatGPT. Separa lo programado (la misma herramienta en la misma franja de 10 minutos en 3+ días;
    p. ej. una tarea que corre a las 2:34 a. m.) de lo que pide una persona."""
    filas = _q(f"""
        WITH ag AS ({_AG}), c AS (
          SELECT user_id, tool, created_at, to_char(created_at AT TIME ZONE 'America/Bogota', 'HH24') || ':' ||
                 (EXTRACT(minute FROM created_at AT TIME ZONE 'America/Bogota')::int / 10) AS hm
          FROM mcp_tool_calls WHERE created_at > NOW() - %(d)s * INTERVAL '1 day' AND user_id IN (SELECT id FROM ag)),
        prog AS (SELECT user_id, tool, hm FROM c GROUP BY 1, 2, 3
                 HAVING COUNT(DISTINCT (created_at AT TIME ZONE 'America/Bogota')::date) >= 3)
        SELECT c.user_id, COUNT(*) AS llamadas,
               COUNT(*) FILTER (WHERE prog.user_id IS NOT NULL) AS programadas,
               COUNT(DISTINCT (c.created_at AT TIME ZONE 'America/Bogota')::date) AS dias
        FROM c LEFT JOIN prog ON prog.user_id = c.user_id AND prog.tool = c.tool AND prog.hm = c.hm
        GROUP BY 1 ORDER BY 2 DESC
    """, {"d": d})
    nombres = {r["id"]: r["nombre"] for r in _q("SELECT id, nombre FROM chat_users WHERE id = ANY(%(ids)s)",
                                                {"ids": [f["user_id"] for f in filas] or [0]})}
    agentes_ = [{**{k: _f(v) for k, v in f.items()}, "nombre": nombres.get(f["user_id"]) or f"Agente {f['user_id']}"} for f in filas]
    total = sum(a["llamadas"] for a in agentes_)
    prog = sum(a["programadas"] for a in agentes_)
    return {"llamadas": total, "programadas": prog, "humanas": total - prog, "agentes": agentes_}


def _cambio(ahora: float, antes: float) -> Optional[int]:
    return round(100 * (ahora - antes) / antes) if antes else None


def _hallazgos(r: Dict[str, Any]) -> List[Dict[str, str]]:
    """«Lo que vemos»: frases con las cifras del periodo, por reglas (sin IA)."""
    out: List[Dict[str, str]] = []
    k = r.get("kpis") or {}
    d = r["dias"]
    if k:
        c = _cambio(k["activos"], k["activos_antes"])
        if c is not None:
            out.append({"tono": "bien" if c >= 0 else "mal",
                        "texto": f"{k['activos']} agentes usaron Fynder en los últimos {d} días "
                                 f"({'+' if c >= 0 else ''}{c} % contra los {d} anteriores)."})
        c = _cambio(k["findy"], k["findy_antes"])
        if c is not None and abs(c) >= 15:
            out.append({"tono": "bien" if c > 0 else "mal",
                        "texto": f"Findy dio {k['findy']} respuestas a {k['findy_agentes']} agentes: "
                                 f"{'sube' if c > 0 else 'baja'} {abs(c)} % contra el periodo anterior."})
        if k["contactos"]:
            out.append({"tono": "info", "texto": f"Se abrieron {k['contactos']} contactos, de {k['contactos_agentes']} agentes."})
    f = r.get("findy") or {}
    if f.get("conversaciones"):
        p = round(100 * f["una_pregunta"] / f["conversaciones"])
        if p >= 50:
            out.append({"tono": "atencion", "texto": f"{p} % de las conversaciones con Findy no pasan de la primera pregunta."})
    a = r.get("alertas") or {}
    comp = next((t for t in a.get("tipos") or [] if t["tipo"] == "comprador"), None)
    if comp and comp["generadas"]:
        out.append({"tono": "mal" if not a.get("compradores_a_contacto") else "info",
                    "texto": f"{comp['generadas']} alertas de compradores para {comp['agentes']} agentes: "
                             f"{comp['leidas']} leídas y {a.get('compradores_a_contacto', 0)} terminaron en un contacto."})
    m = r.get("mcp") or {}
    if m.get("llamadas") and m.get("programadas", 0) > m["llamadas"] / 2:
        out.append({"tono": "info", "texto": f"Desde la IA: {m['llamadas']} consultas, pero {m['programadas']} son tareas "
                                             f"programadas; las de personas son {m['humanas']}."})
    inv = r.get("inventario") or {}
    if inv.get("activos"):
        p = round(100 * inv["verificados_8d"] / inv["activos"])
        out.append({"tono": "bien" if p >= 85 else "atencion",
                    "texto": f"{p} % del inventario activo se verificó en los últimos 8 días (meta: casi todo)."})
    return out


def reporte(dias: int = 30, fresco: bool = False) -> Dict[str, Any]:
    d = max(7, min(int(dias or 30), 180))
    if not fresco and d in _CACHE and time.time() - _CACHE[d][0] < TTL:
        return _CACHE[d][1]
    r: Dict[str, Any] = {"dias": d, "generado": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    for nombre, fn in (("kpis", kpis), ("agentes", agentes), ("horas", horas), ("findy", findy),
                       ("inventario", inventario), ("mercado", mercado), ("alertas", alertas),
                       ("costo_ia", costo_ia), ("mcp", mcp)):
        r[nombre] = _seguro(lambda fn=fn: fn(d))
    r["funciones"] = _seguro(lambda: uso.funciones(d))
    r["hallazgos"] = _hallazgos(r)
    _CACHE[d] = (time.time(), r)
    return r
