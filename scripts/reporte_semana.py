#!/usr/bin/env python3
"""
Informe de uso de la semana (solo lectura). Saca en Markdown lo mismo que el análisis de la primera
semana (3–6 nov 2026) para compararlo cada lunes:

    venv-mcp/Scripts/python scripts/reporte_semana.py                 # los últimos 7 días
    venv-mcp/Scripts/python scripts/reporte_semana.py --desde 2026-11-03 --hasta 2026-11-10
    venv-mcp/Scripts/python scripts/reporte_semana.py --excluir 1,538 > informe.md

--excluir: ids de cuentas internas o de prueba (por defecto 1 y 538, el «Agente de Prueba").
No escribe nada en la base.
"""

import argparse
import os
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.services.db import fetch_all, fetch_one, get_db  # noqa: E402


def _pct(a, b) -> str:
    return f"{round(100 * a / b)} %" if b else "—"


def _seg(ms) -> str:
    return f"{float(ms) / 1000:.1f} s".replace(".", ",") if ms else "—"


def _tabla(filas, columnas) -> str:
    if not filas:
        return "_(nada)_\n"
    out = "| " + " | ".join(t for t, _ in columnas) + " |\n|" + "---|" * len(columnas) + "\n"
    for f in filas:
        out += "| " + " | ".join(str(f.get(k) if f.get(k) is not None else "—") for _, k in columnas) + " |\n"
    return out


def informe(desde: str, hasta: str, excluir: list) -> str:
    P = {"d": desde, "h": hasta, "x": excluir or [0]}
    R = "created_at >= %(d)s::date AND created_at < %(h)s::date AND user_id <> ALL(%(x)s)"
    with get_db() as db:
        c = db.cursor
        q = lambda sql: fetch_all(c, sql, P)          # noqa: E731
        q1 = lambda sql: fetch_one(c, sql, P) or {}   # noqa: E731

        emb = q1("""
            SELECT COUNT(*) total, COUNT(*) FILTER (WHERE telefono_verificado) verif,
              COUNT(*) FILTER (WHERE EXISTS (SELECT 1 FROM conversaciones_busqueda k WHERE k.user_id = u.id)) buscaron,
              COUNT(*) FILTER (WHERE EXISTS (SELECT 1 FROM eventos_uso e WHERE e.user_id = u.id AND e.evento = 'inmueble_abierto')) abrieron,
              COUNT(*) FILTER (WHERE EXISTS (SELECT 1 FROM desbloqueos d WHERE d.user_id = u.id)) contacto,
              COUNT(*) FILTER (WHERE EXISTS (SELECT 1 FROM clientes_agente k WHERE k.user_id = u.id)) cliente,
              COUNT(*) FILTER (WHERE EXISTS (SELECT 1 FROM eventos_uso e WHERE e.user_id = u.id AND e.evento = 'inmueble_publicado')) publico,
              COUNT(*) FILTER (WHERE (SELECT COUNT(DISTINCT (e.created_at AT TIME ZONE 'America/Bogota')::date)
                                      FROM eventos_uso e WHERE e.user_id = u.id) >= 2) volvio
            FROM chat_users u
            WHERE fecha_creacion >= %(d)s::date AND fecha_creacion < %(h)s::date AND id <> ALL(%(x)s)""")

        activos = q(f"""
            WITH a AS (
              SELECT k.user_id, 'findy' f, m.fecha_creacion t FROM mensajes_conversacion m
                JOIN conversaciones_busqueda k ON k.id = m.conversacion_id
                WHERE m.role = 'user' AND m.fecha_creacion >= %(d)s::date AND m.fecha_creacion < %(h)s::date
              UNION ALL SELECT user_id, 'mcp', created_at FROM mcp_tool_calls WHERE {R}
              UNION ALL SELECT user_id, 'ev', created_at FROM eventos_uso WHERE {R})
            SELECT u.id, LEFT(u.nombre, 24) nombre, u.telefono_verificado ver,
              COUNT(DISTINCT (a.t AT TIME ZONE 'America/Bogota')::date) dias,
              COUNT(*) FILTER (WHERE a.f = 'findy') findy, COUNT(*) FILTER (WHERE a.f = 'mcp') mcp,
              (SELECT COUNT(*) FROM desbloqueos d WHERE d.user_id = u.id AND d.created_at >= %(d)s::date
                 AND d.created_at < %(h)s::date) contactos
            FROM chat_users u JOIN a ON a.user_id = u.id WHERE u.id <> ALL(%(x)s)
            GROUP BY u.id ORDER BY dias DESC, findy DESC""")

        findy = q1("""
            SELECT COUNT(*) FILTER (WHERE m.role = 'user') preguntas, COUNT(DISTINCT k.user_id) agentes,
              COUNT(*) FILTER (WHERE m.role = 'assistant' AND COALESCE(m.total_resultados, 0) = 0) sin_resultado,
              COUNT(*) FILTER (WHERE m.role = 'assistant') respuestas,
              COUNT(*) FILTER (WHERE m.role = 'assistant' AND m.search_response->>'modo' = 'compradores') compradores,
              COUNT(*) FILTER (WHERE m.role = 'assistant' AND m.search_response->'intencion'->>'razon' = 'link_o_codigo') por_link,
              ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY m.tiempo_respuesta_ms) FILTER (WHERE m.role = 'assistant')) p50,
              ROUND(PERCENTILE_CONT(0.9) WITHIN GROUP (ORDER BY m.tiempo_respuesta_ms) FILTER (WHERE m.role = 'assistant')) p90
            FROM mensajes_conversacion m JOIN conversaciones_busqueda k ON k.id = m.conversacion_id
            WHERE m.fecha_creacion >= %(d)s::date AND m.fecha_creacion < %(h)s::date AND k.user_id <> ALL(%(x)s)""")

        sin_resp = q("""
            SELECT LEFT(REPLACE(u.content, E'\\n', ' '), 90) pregunta, a.search_response->>'modo' modo
            FROM mensajes_conversacion u JOIN conversaciones_busqueda k ON k.id = u.conversacion_id
            JOIN LATERAL (SELECT * FROM mensajes_conversacion a WHERE a.conversacion_id = u.conversacion_id
                          AND a.role = 'assistant' AND a.id > u.id ORDER BY a.id LIMIT 1) a ON TRUE
            WHERE u.role = 'user' AND u.fecha_creacion >= %(d)s::date AND u.fecha_creacion < %(h)s::date
              AND k.user_id <> ALL(%(x)s) AND COALESCE(a.total_resultados, 0) = 0
              AND COALESCE(a.search_response->>'modo', '') NOT IN ('analisis', 'preanalisis')
            ORDER BY u.id LIMIT 25""")

        try:
            votos = q("""
                SELECT v.voto, v.motivo, LEFT(REPLACE(COALESCE(v.comentario, ''), E'\\n', ' '), 80) comentario,
                       LEFT(REPLACE(u.content, E'\\n', ' '), 70) pregunta
                FROM findy_votos v JOIN mensajes_conversacion m ON m.id = v.mensaje_id
                LEFT JOIN LATERAL (SELECT content FROM mensajes_conversacion x WHERE x.conversacion_id = m.conversacion_id
                                   AND x.role = 'user' AND x.id < m.id ORDER BY x.id DESC LIMIT 1) u ON TRUE
                WHERE v.created_at >= %(d)s::date AND v.created_at < %(h)s::date AND v.user_id <> ALL(%(x)s)
                ORDER BY v.created_at""")
        except Exception:  # noqa: BLE001 — sin la migración 081
            db.conn.rollback()
            votos = []

        alertas = q(f"""SELECT tipo, COUNT(*) creadas, COUNT(leida_at) leidas, COUNT(correo_at) por_correo,
                         COUNT(DISTINCT user_id) agentes FROM alertas WHERE {R} GROUP BY 1 ORDER BY 2 DESC""")
        contactos = q(f"""SELECT tipo, canal, estado, COUNT(*) n FROM desbloqueos WHERE {R} GROUP BY 1, 2, 3 ORDER BY 4 DESC""")
        listas = q1("""
            SELECT COUNT(*) FILTER (WHERE k.created_at >= %(d)s::date AND k.created_at < %(h)s::date) clientes_nuevos,
              COUNT(*) FILTER (WHERE k.lista_share_id IS NOT NULL) con_link,
              (SELECT COUNT(*) FROM cliente_inmuebles i JOIN clientes_agente z ON z.id = i.cliente_id
                 WHERE i.respuesta_cliente = 'si' AND i.respuesta_at >= %(d)s::date AND i.respuesta_at < %(h)s::date
                   AND z.user_id <> ALL(%(x)s)) me_interesa,
              (SELECT COUNT(*) FROM cliente_inmuebles i JOIN clientes_agente z ON z.id = i.cliente_id
                 WHERE i.respuesta_cliente = 'no' AND i.respuesta_at >= %(d)s::date AND i.respuesta_at < %(h)s::date
                   AND z.user_id <> ALL(%(x)s)) no_es_para_mi
            FROM clientes_agente k WHERE k.user_id <> ALL(%(x)s)""")
        links = q1(f"""SELECT COUNT(*) links, SUM(view_count) vistas, SUM(unique_visitors) visitantes,
                        SUM(total_clicks) clics, SUM(whatsapp_clicks) whatsapp FROM shared_property_selections WHERE {R}""")
        mcp = q(f"""SELECT tool, COUNT(*) n, COUNT(DISTINCT user_id) agentes, COUNT(*) FILTER (WHERE NOT ok) errores
                    FROM mcp_tool_calls WHERE {R} GROUP BY 1 ORDER BY 2 DESC LIMIT 12""")
        publicados = q1(f"""SELECT COUNT(*) n, COUNT(DISTINCT user_id) agentes FROM eventos_uso
                            WHERE evento = 'inmueble_publicado' AND {R}""")
        ia = q("""SELECT usage_type, ROUND(SUM(estimated_cost_usd)::numeric, 2) usd FROM ai_usage_log
                  WHERE created_at >= %(d)s::date AND created_at < %(h)s::date GROUP BY 1 ORDER BY 2 DESC LIMIT 8""")

    t = emb.get("total") or 0
    md = [f"# Uso de Fynder · {desde} a {hasta}\n", f"_Sin las cuentas {', '.join(map(str, excluir))}._\n"]
    md.append("## Cuentas nuevas\n")
    md.append(_tabla([
        {"paso": "Crearon cuenta", "n": t, "p": "100 %"},
        {"paso": "Verificaron el celular", "n": emb.get("verif"), "p": _pct(emb.get("verif") or 0, t)},
        {"paso": "Le preguntaron a Findy", "n": emb.get("buscaron"), "p": _pct(emb.get("buscaron") or 0, t)},
        {"paso": "Abrieron un inmueble", "n": emb.get("abrieron"), "p": _pct(emb.get("abrieron") or 0, t)},
        {"paso": "Abrieron un contacto", "n": emb.get("contacto"), "p": _pct(emb.get("contacto") or 0, t)},
        {"paso": "Crearon un cliente", "n": emb.get("cliente"), "p": _pct(emb.get("cliente") or 0, t)},
        {"paso": "Publicaron un inmueble", "n": emb.get("publico"), "p": _pct(emb.get("publico") or 0, t)},
        {"paso": "Volvieron otro día", "n": emb.get("volvio"), "p": _pct(emb.get("volvio") or 0, t)},
    ], [("Paso", "paso"), ("Agentes", "n"), ("%", "p")]))
    md.append(f"\n## Agentes activos ({len(activos)})\n")
    md.append(_tabla(activos, [("Id", "id"), ("Agente", "nombre"), ("Verificado", "ver"), ("Días", "dias"),
                               ("Findy", "findy"), ("IA (MCP)", "mcp"), ("Contactos", "contactos")]))
    md.append("\n## Findy\n")
    md.append(f"- {findy.get('preguntas') or 0} preguntas de {findy.get('agentes') or 0} agentes; "
              f"{findy.get('sin_resultado') or 0} de {findy.get('respuestas') or 0} respuestas sin resultados.\n"
              f"- Compradores: {findy.get('compradores') or 0} (por link: {findy.get('por_link') or 0}).\n"
              f"- Tiempo de respuesta: la mitad en {_seg(findy.get('p50'))}; el 90 % en {_seg(findy.get('p90'))}.\n")
    md.append("\n**Sin resultados (sin contar mercado):**\n")
    md.append(_tabla(sin_resp, [("Pregunta", "pregunta"), ("Modo", "modo")]))
    arriba = sum(1 for v in votos if v["voto"] == 1)
    md.append(f"\n## 👍/👎 en Findy: {arriba} 👍 · {len(votos) - arriba} 👎\n")
    md.append(_tabla([v for v in votos if v["voto"] == -1], [("Motivo", "motivo"), ("Comentario", "comentario"), ("Pregunta", "pregunta")]))
    md.append("\n## Alertas\n")
    md.append(_tabla(alertas, [("Tipo", "tipo"), ("Creadas", "creadas"), ("Leídas", "leidas"), ("Por correo", "por_correo"), ("Agentes", "agentes")]))
    md.append("\n## Contactos abiertos\n")
    md.append(_tabla(contactos, [("Tipo", "tipo"), ("Canal", "canal"), ("Estado", "estado"), ("N", "n")]))
    md.append("\n## Clientes, listas y links\n")
    md.append(f"- Clientes nuevos: {listas.get('clientes_nuevos') or 0}; con link de lista: {listas.get('con_link') or 0}.\n"
              f"- Respuestas del cliente: {listas.get('me_interesa') or 0} «Me interesa» · {listas.get('no_es_para_mi') or 0} «No es para mí».\n"
              f"- Links enviados: {links.get('links') or 0}; {links.get('vistas') or 0} vistas de {links.get('visitantes') or 0} personas, "
              f"{links.get('clics') or 0} clics a inmuebles, {links.get('whatsapp') or 0} a WhatsApp.\n"
              f"- Inmuebles publicados: {publicados.get('n') or 0} por {publicados.get('agentes') or 0} agentes.\n")
    md.append("\n## IA conectada (MCP)\n")
    md.append(_tabla(mcp, [("Herramienta", "tool"), ("Llamadas", "n"), ("Agentes", "agentes"), ("Errores", "errores")]))
    md.append("\n## Costo de IA (US$)\n")
    md.append(_tabla(ia, [("Uso", "usage_type"), ("US$", "usd")]))
    return "".join(md)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    hoy = date.today()
    ap.add_argument("--desde", default=str(hoy - timedelta(days=7)))
    ap.add_argument("--hasta", default=str(hoy + timedelta(days=1)), help="exclusivo")
    ap.add_argument("--excluir", default="1,538")
    a = ap.parse_args()
    excl = [int(x) for x in a.excluir.split(",") if x.strip()]
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    print(informe(a.desde, a.hasta, excl))
