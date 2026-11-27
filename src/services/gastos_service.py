"""
Gastos de la operación y cuenta con el socio (migración 087, 15-nov-2026).

Todo lo causado desde FYNDER_SOCIO_DESDE (11-jul-2026) se reparte: el socio debe FYNDER_SOCIO_PORCENTAJE
(50 %) de cada gasto, menos los pagos que va haciendo. Se lleva en pesos: un gasto en dólares se pasa con
la TRM oficial del día (datos.gov.co, tabla trm_diaria).

De dónde sale cada gasto (`origen`):
- api: la facturación del proveedor. Anthropic con ANTHROPIC_ADMIN_KEY (uso por API key, solo las llaves
  de FYNDER_ANTHROPIC_KEYS, a precio de lista); OpenAI con OPENAI_ADMIN_KEY (/organization/costs).
- estimado: sin la llave de administración, el registro de uso propio (ai_usage_log). Cuando llega el dato
  oficial de ese día, reemplaza al estimado.
- recurrente: un cargo por mes (o por año) de gastos_recurrentes.
- manual: lo que se agrega en Admin › Gastos (facturas sueltas, meses viejos).

`sincronizar()` lo corre el worker cada día; también hay un botón en el admin.
"""
import datetime as dt
import os
from decimal import Decimal
from typing import Any, Dict, List, Optional

import requests

from src.services.db import fetch_all, fetch_one, get_db

DESDE = dt.date.fromisoformat(os.getenv("FYNDER_SOCIO_DESDE", "2026-07-11"))
PORCENTAJE = float(os.getenv("FYNDER_SOCIO_PORCENTAJE", "50"))
TRM_RESPALDO = float(os.getenv("FYNDER_TRM_COP", "4000"))
DIAS_SINCRONIZAR = 40
_TRM_URL = "https://www.datos.gov.co/resource/32sa-8pi3.json"

# US$ por millón de tokens (entrada, salida); cache write 1,25x y cache read 0,1x de la entrada.
PRECIOS_ANTHROPIC = {
    "claude-haiku-4-5-20251001": (1, 5), "claude-haiku-4-5": (1, 5), "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-4-6": (3, 15), "claude-sonnet-4-20250514": (3, 15), "claude-sonnet-4-5": (3, 15),
    "claude-sonnet-5": (2, 10), "claude-sonnet-5-5": (2, 10),
    "claude-opus-4-6": (5, 25), "claude-opus-4-7": (5, 25), "claude-opus-4-8": (5, 25),
    "claude-opus-5": (5, 25), "claude-opus-5-5": (4, 20),
}


# ── TRM ──────────────────────────────────────────────────────────────────────

def _bajar_trm(desde: dt.date, hasta: dt.date) -> int:
    """Trae la TRM oficial de los días que falten (cada valor rige desde vigenciadesde hasta vigenciahasta)."""
    try:
        r = requests.get(_TRM_URL, timeout=20, params={
            "$where": f"vigenciahasta >= '{desde.isoformat()}T00:00:00' AND vigenciadesde <= '{hasta.isoformat()}T00:00:00'",
            "$limit": 2000, "$order": "vigenciadesde"})
        r.raise_for_status()
        filas = []
        for f in r.json():
            ini = dt.date.fromisoformat(f["vigenciadesde"][:10])
            fin = dt.date.fromisoformat(f["vigenciahasta"][:10])
            d = max(ini, desde)
            while d <= min(fin, hasta):
                filas.append((d, Decimal(f["valor"])))
                d += dt.timedelta(days=1)
        if filas:
            with get_db() as db:
                db.cursor.executemany("INSERT INTO trm_diaria (fecha, valor) VALUES (%s, %s) "
                                      "ON CONFLICT (fecha) DO UPDATE SET valor = EXCLUDED.valor", filas)
                db.conn.commit()
        return len(filas)
    except Exception as e:  # noqa: BLE001 — sin TRM nueva se usa la última conocida
        print(f"[GASTOS] no se pudo bajar la TRM: {e}")
        return 0


def trm(cur, fecha: dt.date) -> float:
    """TRM del día (o la última anterior conocida; si no hay ninguna, FYNDER_TRM_COP)."""
    f = fetch_one(cur, "SELECT valor FROM trm_diaria WHERE fecha <= %s ORDER BY fecha DESC LIMIT 1", (fecha,))
    return float(f["valor"]) if f else TRM_RESPALDO


# ── Guardar gastos ───────────────────────────────────────────────────────────

def _upsert(cur, fecha: dt.date, proveedor: str, concepto: str, origen: str, referencia: Optional[str],
            monto_usd: Optional[float] = None, monto_cop: Optional[float] = None, notas: Optional[str] = None) -> None:
    t = None
    if monto_usd is not None:
        t = trm(cur, fecha)
        monto_cop = round(float(monto_usd) * t)
    cur.execute("""
        INSERT INTO gastos_operacion (fecha, proveedor, concepto, monto_usd, monto_cop, trm, origen, referencia, notas)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (referencia) DO UPDATE SET monto_usd = EXCLUDED.monto_usd, monto_cop = EXCLUDED.monto_cop,
            trm = EXCLUDED.trm, concepto = EXCLUDED.concepto, actualizado_at = NOW()
    """, (fecha, proveedor, concepto, monto_usd, round(monto_cop or 0), t, origen, referencia, notas))


def _anthropic_oficial(desde: dt.date, hasta: dt.date) -> Optional[Dict[dt.date, float]]:
    """US$ por día de las API keys de Fynder (Admin API). None si no hay ANTHROPIC_ADMIN_KEY o falla."""
    llave = os.getenv("ANTHROPIC_ADMIN_KEY")
    if not llave:
        return None
    nombres = {n.strip() for n in os.getenv("FYNDER_ANTHROPIC_KEYS", "Fynder").split(",") if n.strip()}
    h = {"x-api-key": llave, "anthropic-version": "2023-06-01"}
    base = "https://api.anthropic.com/v1/organizations"

    def paginar(url, params):
        out, page = [], None
        while True:
            r = requests.get(url, headers=h, params=list(params) + ([("page", page)] if page else []), timeout=60)
            r.raise_for_status()
            j = r.json(); out += j.get("data", [])
            if not j.get("has_more"):
                return out
            page = j.get("next_page")
    try:
        ids = {k["id"] for k in paginar(f"{base}/api_keys", [("limit", 100)]) if k.get("name") in nombres}
        uso = paginar(f"{base}/usage_report/messages", [
            ("starting_at", f"{desde.isoformat()}T00:00:00Z"), ("ending_at", f"{hasta.isoformat()}T00:00:00Z"),
            ("bucket_width", "1d"), ("group_by[]", "api_key_id"), ("group_by[]", "model"), ("limit", 31)])
    except Exception as e:  # noqa: BLE001
        print(f"[GASTOS] Admin API de Anthropic: {e}")
        return None
    por_dia: Dict[dt.date, float] = {}
    for b in uso:
        dia = dt.date.fromisoformat(b["starting_at"][:10])
        for r in b.get("results", []):
            if r.get("api_key_id") not in ids:
                continue
            pin, pout = PRECIOS_ANTHROPIC.get(r.get("model"), (3, 15))   # modelo desconocido: precio Sonnet
            cw = r.get("cache_creation") or {}
            cw = sum(int(v or 0) for v in cw.values()) if isinstance(cw, dict) else 0
            st = r.get("server_tool_use") or {}
            web = int(st.get("web_search_requests") or 0) if isinstance(st, dict) else 0
            usd = (int(r.get("uncached_input_tokens") or 0) * pin + cw * pin * 1.25
                   + int(r.get("cache_read_input_tokens") or 0) * pin * 0.1 + int(r.get("output_tokens") or 0) * pout) / 1e6
            por_dia[dia] = por_dia.get(dia, 0.0) + usd + web * 0.01
    return por_dia


def _openai_oficial(desde: dt.date, hasta: dt.date) -> Optional[Dict[dt.date, float]]:
    """US$ por día desde /v1/organization/costs (OPENAI_ADMIN_KEY; OPENAI_PROJECT_ID filtra el proyecto)."""
    llave = os.getenv("OPENAI_ADMIN_KEY")
    if not llave:
        return None
    params = [("start_time", int(dt.datetime.combine(desde, dt.time(), dt.timezone.utc).timestamp())),
              ("end_time", int(dt.datetime.combine(hasta, dt.time(), dt.timezone.utc).timestamp())),
              ("bucket_width", "1d"), ("limit", 180)]
    if os.getenv("OPENAI_PROJECT_ID"):
        params.append(("project_ids", os.getenv("OPENAI_PROJECT_ID")))
    try:
        por_dia: Dict[dt.date, float] = {}
        page = None
        while True:
            r = requests.get("https://api.openai.com/v1/organization/costs", timeout=60,
                             headers={"Authorization": f"Bearer {llave}"}, params=params + ([("page", page)] if page else []))
            r.raise_for_status()
            j = r.json()
            for b in j.get("data", []):
                dia = dt.datetime.fromtimestamp(b["start_time"], dt.timezone.utc).date()
                por_dia[dia] = por_dia.get(dia, 0.0) + sum(float((x.get("amount") or {}).get("value") or 0) for x in b.get("results", []))
            if not j.get("has_more"):
                return por_dia
            page = j.get("next_page")
    except Exception as e:  # noqa: BLE001
        print(f"[GASTOS] costos de OpenAI: {e}")
        return None


def _estimado(cur, proveedor: str, desde: dt.date) -> Dict[dt.date, float]:
    filas = fetch_all(cur, """SELECT (created_at AT TIME ZONE 'UTC')::date AS dia, SUM(estimated_cost_usd) AS usd
                              FROM ai_usage_log WHERE provider = %s AND created_at >= %s GROUP BY 1""", (proveedor, desde))
    return {f["dia"]: float(f["usd"] or 0) for f in filas}


def _cargar_ia(cur, nombre: str, clave: str, oficial: Optional[Dict[dt.date, float]], estimado: Dict[dt.date, float],
               hoy: dt.date) -> Dict[str, int]:
    """El dato oficial reemplaza al estimado del mismo día; el de hoy queda estimado hasta que cierre."""
    n = {"api": 0, "estimado": 0}
    if oficial is not None:
        for dia, usd in oficial.items():
            if dia >= DESDE and dia < hoy and usd > 0:
                _upsert(cur, dia, nombre, f"Uso de {nombre} (llaves de Fynder)", "api", f"{clave}:{dia}", monto_usd=round(usd, 4))
                cur.execute("DELETE FROM gastos_operacion WHERE referencia = %s", (f"{clave}-est:{dia}",))
                n["api"] += 1
    tope = CUBIERTO_HASTA.get(clave)
    if tope:
        cur.execute("DELETE FROM gastos_operacion WHERE referencia LIKE %s AND fecha <= %s", (f"{clave}-est:%", tope))
    for dia, usd in estimado.items():
        if dia < DESDE or usd <= 0 or (tope and dia <= tope):
            continue
        if fetch_one(cur, "SELECT 1 AS x FROM gastos_operacion WHERE referencia = %s", (f"{clave}:{dia}",)):
            continue
        _upsert(cur, dia, nombre, f"Uso de {nombre} (estimado con el registro de uso)", "estimado", f"{clave}-est:{dia}",
                monto_usd=round(usd, 4))
        n["estimado"] += 1
    return n


def _meses(desde: dt.date, hasta: dt.date, periodo: str):
    y, m = desde.year, desde.month
    paso = 12 if periodo == "anual" else 1
    while (y, m) <= (hasta.year, hasta.month):
        yield y, m
        m += paso
        while m > 12:
            m -= 12; y += 1


def _cargar_recurrentes(cur, hoy: dt.date) -> int:
    n = 0
    for r in fetch_all(cur, "SELECT * FROM gastos_recurrentes WHERE activo AND monto > 0"):
        inicio = max(r["desde"], DESDE)
        fin = min(r["hasta"] or hoy, hoy)
        for y, m in _meses(inicio.replace(day=1), fin, r["periodo"]):
            fecha = dt.date(y, m, int(r["dia_cobro"]))
            if fecha < inicio or fecha > fin:
                continue
            usd = float(r["monto"]) if r["moneda"] == "USD" else None
            cop = float(r["monto"]) if r["moneda"] == "COP" else None
            _upsert(cur, fecha, r["proveedor"], r["concepto"], "recurrente", f"rec:{r['id']}:{y}-{m:02d}",
                    monto_usd=usd, monto_cop=cop)
            n += 1
    return n


def sincronizar(completo: bool = False) -> Dict[str, Any]:
    """Pone al día TRM, IA (oficial o estimada) y recurrentes. Idempotente.
    `completo`: la IA desde el corte (11-jul) y no solo los últimos 40 días (la primera carga)."""
    hoy = dt.date.today()
    desde_ia = DESDE if completo else max(DESDE, hoy - dt.timedelta(days=DIAS_SINCRONIZAR))
    with get_db() as db:
        ultima = (fetch_one(db.cursor, "SELECT MAX(fecha) AS f FROM trm_diaria") or {}).get("f")
    # La primera vez trae desde unos días antes del corte; después, desde la última conocida.
    _bajar_trm(ultima or (DESDE - dt.timedelta(days=7)), hoy)
    anthropic_of = _anthropic_oficial(desde_ia, hoy)
    openai_of = _openai_oficial(desde_ia, hoy)
    with get_db() as db:
        cur = db.cursor
        res = {
            "anthropic": _cargar_ia(cur, "Anthropic", "anthropic", anthropic_of, _estimado(cur, "anthropic", desde_ia), hoy),
            "openai": _cargar_ia(cur, "OpenAI", "openai", openai_of, _estimado(cur, "openai", desde_ia), hoy),
            "recurrentes": _cargar_recurrentes(cur, hoy),
            "fuentes": {"anthropic": "api" if anthropic_of is not None else "estimado",
                        "openai": "api" if openai_of is not None else "estimado"},
        }
        db.conn.commit()
    res["trm_recalculados"] = recalcular_trm()
    print(f"[GASTOS] {res}")
    return res


# ── Resumen y edición (Admin › Gastos) ──────────────────────────────────────

def _n(v) -> float:
    return float(v or 0)


def resumen() -> Dict[str, Any]:
    with get_db() as db:
        cur = db.cursor
        total = _n(fetch_one(cur, "SELECT SUM(monto_cop) AS s FROM gastos_operacion WHERE fecha >= %s", (DESDE,))["s"])
        pagado = _n(fetch_one(cur, "SELECT SUM(monto_cop) AS s FROM socio_pagos")["s"])
        por_mes = fetch_all(cur, """SELECT to_char(fecha, 'YYYY-MM') AS mes, proveedor, SUM(monto_cop) AS cop,
                                           SUM(monto_usd) AS usd, array_agg(DISTINCT origen) AS origenes
                                    FROM gastos_operacion WHERE fecha >= %s GROUP BY 1, 2 ORDER BY 1 DESC, 3 DESC""", (DESDE,))
        gastos = fetch_all(cur, """SELECT id, fecha, proveedor, concepto, monto_usd, monto_cop, trm, origen, notas
                                   FROM gastos_operacion WHERE fecha >= %s ORDER BY fecha DESC, id DESC LIMIT 400""", (DESDE,))
        pagos = fetch_all(cur, "SELECT id, fecha, monto_cop, nota, creado_por FROM socio_pagos ORDER BY fecha DESC, id DESC")
        recurrentes = fetch_all(cur, "SELECT * FROM gastos_recurrentes ORDER BY activo DESC, proveedor, id")
        ultima = fetch_one(cur, "SELECT MAX(actualizado_at) AS t FROM gastos_operacion WHERE origen IN ('api', 'estimado')")
        trm_hoy = trm(cur, dt.date.today())
    parte = round(total * PORCENTAJE / 100)
    iso = lambda v: v.isoformat() if hasattr(v, "isoformat") else v  # noqa: E731
    return {
        "desde": DESDE.isoformat(), "porcentaje": PORCENTAJE, "trm_hoy": trm_hoy,
        "total_cop": round(total), "parte_socio_cop": parte, "pagado_cop": round(pagado), "saldo_cop": parte - round(pagado),
        "ultima_actualizacion": iso((ultima or {}).get("t")),
        "fuentes": {"anthropic": "api" if os.getenv("ANTHROPIC_ADMIN_KEY") else "estimado",
                    "openai": "api" if os.getenv("OPENAI_ADMIN_KEY") else "estimado"},
        "por_mes": [{"mes": f["mes"], "proveedor": f["proveedor"], "cop": round(_n(f["cop"])),
                     "usd": round(_n(f["usd"]), 2) if f["usd"] is not None else None, "origenes": list(f["origenes"] or [])}
                    for f in por_mes],
        "gastos": [{**{k: iso(v) for k, v in dict(g).items()}, "monto_usd": _n(g["monto_usd"]) if g["monto_usd"] is not None else None,
                    "monto_cop": round(_n(g["monto_cop"])), "trm": _n(g["trm"]) if g["trm"] is not None else None} for g in gastos],
        "pagos": [{**{k: iso(v) for k, v in dict(p).items()}, "monto_cop": round(_n(p["monto_cop"]))} for p in pagos],
        "recurrentes": [{**{k: iso(v) for k, v in dict(r).items()}, "monto": _n(r["monto"])} for r in recurrentes],
        "faltan_montos": [r["proveedor"] + " · " + r["concepto"] for r in recurrentes if r["activo"] and _n(r["monto"]) <= 0],
    }


def _fecha(v: Any) -> dt.date:
    return dt.date.fromisoformat(str(v)[:10])


def agregar_pago(fecha: Any, monto_cop: Any, nota: Optional[str], por: Optional[str]) -> Dict[str, Any]:
    monto = round(float(monto_cop))
    if monto <= 0:
        raise ValueError("El monto debe ser mayor que cero.")
    with get_db() as db:
        f = fetch_one(db.cursor, "INSERT INTO socio_pagos (fecha, monto_cop, nota, creado_por) VALUES (%s, %s, %s, %s) RETURNING id",
                      (_fecha(fecha), monto, (nota or "").strip()[:500] or None, por))
        db.conn.commit()
    return {"id": f["id"]}


def borrar_pago(pago_id: int) -> None:
    with get_db() as db:
        db.cursor.execute("DELETE FROM socio_pagos WHERE id = %s", (pago_id,))
        db.conn.commit()


def agregar_gasto(fecha: Any, proveedor: str, concepto: str, monto: Any, moneda: str, notas: Optional[str]) -> Dict[str, Any]:
    if not (proveedor or "").strip() or not (concepto or "").strip():
        raise ValueError("Falta el proveedor o el concepto.")
    valor = float(monto)
    if valor <= 0:
        raise ValueError("El monto debe ser mayor que cero.")
    f = _fecha(fecha)
    with get_db() as db:
        cur = db.cursor
        _upsert(cur, f, proveedor.strip()[:80], concepto.strip()[:200], "manual", None,
                monto_usd=valor if moneda == "USD" else None, monto_cop=valor if moneda == "COP" else None,
                notas=(notas or "").strip()[:500] or None)
        db.conn.commit()
    return {"ok": True}


def borrar_gasto(gasto_id: int) -> None:
    """Solo los manuales: lo automático se corrige en su fuente (o en el recurrente)."""
    with get_db() as db:
        db.cursor.execute("DELETE FROM gastos_operacion WHERE id = %s AND origen = 'manual'", (gasto_id,))
        db.conn.commit()


_CAMPOS_REC = ("proveedor", "concepto", "monto", "moneda", "dia_cobro", "periodo", "desde", "hasta", "activo", "notas")


def guardar_recurrente(datos: Dict[str, Any], rec_id: Optional[int] = None) -> Dict[str, Any]:
    valores = {k: datos[k] for k in _CAMPOS_REC if k in datos}
    for k in ("desde", "hasta"):
        if valores.get(k):
            valores[k] = _fecha(valores[k])
        elif k in valores:
            valores[k] = None
    if "moneda" in valores and valores["moneda"] not in ("USD", "COP"):
        raise ValueError("Moneda inválida.")
    with get_db() as db:
        cur = db.cursor
        if rec_id:
            if valores:
                sets = ", ".join(f"{k} = %s" for k in valores)
                cur.execute(f"UPDATE gastos_recurrentes SET {sets} WHERE id = %s", (*valores.values(), rec_id))
            # Los cargos ya generados de este recurrente se recalculan con el monto nuevo.
            cur.execute("DELETE FROM gastos_operacion WHERE referencia LIKE %s", (f"rec:{rec_id}:%",))
        else:
            if not valores.get("proveedor") or not valores.get("concepto"):
                raise ValueError("Falta el proveedor o el concepto.")
            cols = ", ".join(valores)
            f = fetch_one(cur, f"INSERT INTO gastos_recurrentes ({cols}) VALUES ({', '.join(['%s'] * len(valores))}) RETURNING id",
                          tuple(valores.values()))
            rec_id = f["id"]
        _cargar_recurrentes(cur, dt.date.today())
        db.conn.commit()
    return {"id": rec_id}


def cargar_historial_anthropic(filas: List[Dict[str, Any]], llaves: List[str]) -> Dict[str, Any]:
    """Carga el costo diario oficial de Anthropic sacado con la Admin API (filas: fecha, api_key, usd)."""
    por_dia: Dict[dt.date, float] = {}
    for f in filas:
        if f.get("api_key") in llaves:
            d = dt.date.fromisoformat(f["fecha"][:10])
            por_dia[d] = por_dia.get(d, 0.0) + float(f.get("usd") or 0)
    with get_db() as db:
        n = _cargar_ia(db.cursor, "Anthropic", "anthropic", por_dia, {}, dt.date.today())
        db.conn.commit()
    return {"dias": len(por_dia), "usd": round(sum(por_dia.values()), 2), **n}


# Lo que no tiene factura en el sistema (15-nov-2026). Anthropic del 11-jul al 8-oct salió de otra cuenta: se
# estima con el registro de uso de esos días (ai_usage_log) por FACTOR_REAL, la relación entre la factura real y
# lo registrado del 9 al 31 de oct (US$71,74 contra ~US$32: el registro no veía el caché ni todas las llamadas).
# Esos días no llevan además el estimado diario del registro (sería contarlos dos veces).
FACTOR_REAL = float(os.getenv("FYNDER_GASTOS_FACTOR_REAL", "2.25"))
CUBIERTO_HASTA = {"anthropic": dt.date(2026, 10, 8)}   # hasta aquí lo cubre el estimado mensual de abajo
# Desde el 27-ago hay consumo real por llave de esa cuenta (scripts/gastos_cuenta_personal_anthropic.py).
_PERIODOS_ANTHROPIC = [("2026-07", "2026-07-11", "2026-07-31"), ("2026-08", "2026-08-01", "2026-08-26")]


def cargar_estimados_faltantes() -> Dict[str, Any]:
    total, filas = 0.0, 0
    with get_db() as db:
        cur = db.cursor
        # lo de una carga anterior que ya no aplica (el estimado de OpenAI lo da su registro diario)
        cur.execute("DELETE FROM gastos_operacion WHERE referencia LIKE 'est:openai:%%'")
        for mes, ini, fin in _PERIODOS_ANTHROPIC:
            reg = float(fetch_one(cur, """SELECT COALESCE(SUM(estimated_cost_usd), 0) AS s FROM ai_usage_log
                                          WHERE provider = 'anthropic' AND created_at >= %s AND created_at < %s::date + 1""",
                                  (ini, fin))["s"] or 0)
            usd = round(reg * FACTOR_REAL, 2)
            ref = f"est:anthropic:{mes}"
            if usd <= 0:
                cur.execute("DELETE FROM gastos_operacion WHERE referencia = %s", (ref,))
                continue
            _upsert(cur, dt.date.fromisoformat(fin), "Anthropic",
                    f"Estimado {ini[8:]}–{fin[8:]}/{mes[5:]} (otra cuenta): registro de uso US${reg:.2f} × {FACTOR_REAL}",
                    "manual", ref, monto_usd=usd,
                    notas="Estimado con el registro de uso de esos días; reemplázalo por la factura si la tienes")
            total += usd; filas += 1
        db.conn.commit()
    return {"filas": filas, "usd": round(total, 2)}


def recalcular_trm() -> int:
    """Pesos de los gastos en dólares con la TRM de su día (por si se cargaron antes de tener la TRM)."""
    with get_db() as db:
        db.cursor.execute("""
            UPDATE gastos_operacion g SET
                trm = t.valor, monto_cop = ROUND(g.monto_usd * t.valor), actualizado_at = NOW()
            FROM (SELECT g2.id, (SELECT valor FROM trm_diaria WHERE fecha <= g2.fecha ORDER BY fecha DESC LIMIT 1) AS valor
                  FROM gastos_operacion g2 WHERE g2.monto_usd IS NOT NULL) t
            WHERE g.id = t.id AND t.valor IS NOT NULL AND g.trm IS DISTINCT FROM t.valor""")
        n = db.cursor.rowcount
        db.conn.commit()
    return n
