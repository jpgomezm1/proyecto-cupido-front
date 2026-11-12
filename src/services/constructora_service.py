"""
Vista de constructora (piloto Conaltura, nov-2026).

La constructora entra a Fynder con correo y contraseña (una cuenta de `chat_users` con `constructora_id`)
y ve sus proyectos. Cada proyecto agrupa sus tipologías (un inmueble por tipología en `propiedades`) y los
pedidos que les encajan —los leads—, cada uno una sola vez aunque le sirvan varias tipologías, con su
porcentaje de encaje y el contacto de quien lo publicó, sin llaves: el mismo cruce que «Compradores para tu
inmueble» (`compradores_service`). La constructora marca en qué va cada lead (`constructora_leads`).

Excepción a «el contacto solo sale por un desbloqueo» (CLAUDE.md): la constructora es cliente B2B de
Fynder y paga por esta vista. Se respetan las mismas reglas del pedido que con una llave
(`sql_pedido_desbloqueable`: menos de 120 días, no retirado, celular usable y quien lo hizo no pidió no
ser contactado).

Su inventario es visible para los agentes como cualquier inmueble, con su logo, y abrir su contacto (la
línea de ventas de la constructora) no gasta llave (`suscripcion_service._evaluar`, motivo `constructora`).
"""
import re
import threading
import time
from typing import Any, Dict, List, Optional

from src.services import compradores_service as cs
from src.services.db import fetch_all, fetch_one, get_db
from src.services.redact import redact_phones
from src.services.textutils import format_cop, strip_accents

CACHE_SEGUNDOS = 15 * 60
ESTADOS = ("nuevo", "contactado", "interesado", "descartado")
_cache: Dict[int, tuple] = {}
_lock = threading.Lock()
_PLANO = re.compile(r"tipo|tipolog|planta|plano", re.I)


class ConstructoraError(Exception):
    def __init__(self, codigo: str, mensaje: str, status: int = 400):
        super().__init__(mensaje)
        self.codigo, self.mensaje, self.status = codigo, mensaje, status


def de_usuario(cur, user_id: int) -> Optional[Dict[str, Any]]:
    """La constructora de una cuenta, o None si es un agente."""
    return fetch_one(cur, """
        SELECT c.id, c.nombre, c.logo_url FROM chat_users u JOIN constructoras c ON c.id = u.constructora_id
        WHERE u.id = %s AND c.activa
    """, (user_id,))


def marcas(cur, ids: List[int]) -> Dict[int, Dict[str, Any]]:
    """{propiedad_id: {nombre, logo_url}} de los inmuebles de una constructora (para las tarjetas)."""
    ids = [int(i) for i in ids if i]
    if not ids:
        return {}
    filas = fetch_all(cur, """
        SELECT p.id, c.nombre, c.logo_url FROM propiedades p JOIN constructoras c ON c.id = p.constructora_id
        WHERE p.id = ANY(%s) AND c.activa
    """, (ids,))
    return {f["id"]: {"nombre": f["nombre"], "logo_url": f["logo_url"]} for f in filas}


def _exigir(cur, user_id: int) -> Dict[str, Any]:
    c = de_usuario(cur, user_id)
    if not c:
        raise ConstructoraError("no_constructora", "Esta cuenta no es de una constructora.", 403)
    return c


def _pedidos(cur) -> List[Dict[str, Any]]:
    return fetch_all(cur, f"""
        SELECT p.id, p.texto_pedido, p.presupuesto_estimado, p.fecha_captura, p.criterios,
               {cs._SQL_DESBLOQUEABLE} AS desbloqueable
        FROM pedidos p
        WHERE p.criterios IS NOT NULL AND p.fecha_captura > NOW() - make_interval(days => %s)
          AND p.estado NOT IN ('retirado', 'reemplazado')
    """, (cs.DIAS_PEDIDOS,))


def _inmuebles(cur, constructora_id: int) -> List[Dict[str, Any]]:
    return fetch_all(cur, """
        SELECT p.* FROM propiedades p WHERE p.constructora_id = %s AND p.activa ORDER BY p.area_construida, p.id
    """, (constructora_id,))


# ── proyectos y tipologías ────────────────────────────────────────────────

def _slug(texto: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", strip_accents(texto or "").lower()).strip("-")


def nombres(titulo: Optional[str]) -> tuple:
    """«Livorno · Apartamento tipo A · 62 m² · Sabaneta» → («Livorno», «Tipo A»)."""
    partes = [x.strip() for x in (titulo or "").split(" · ")]
    proyecto = partes[0] if partes else "Proyecto"
    tipo = partes[1] if len(partes) > 1 else ""
    m = re.search(r"tipo\s+(.+)$", tipo, re.I)
    return proyecto, (f"Tipo {m.group(1)}" if m else tipo or "Tipología")


def _imagenes(p: Dict[str, Any]) -> List[str]:
    return [u for u in (p.get("imagenes_urls") or "").split("|") if u.strip()]


def _tipologia(p: Dict[str, Any]) -> Dict[str, Any]:
    imgs = _imagenes(p)
    _, nombre = nombres(p.get("titulo"))
    return {
        "id": p["id"], "nombre": nombre, "tipo": p.get("tipo_propiedad"),
        "area": float(p["area_construida"]) if p.get("area_construida") else None,
        "habitaciones": p.get("habitaciones"), "banos": p.get("banos"), "parqueaderos": p.get("parqueaderos"),
        "precio": int(p["precio"]) if p.get("precio") else None,
        "plano": next((u for u in imgs if _PLANO.search(u.rsplit("/", 1)[-1])), None),
        "share_slug": p.get("codigo_propiedad") or str(p["id"]),
    }


def _agrupar(props: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for p in props:
        nombre, _ = nombres(p.get("titulo"))
        pr = out.setdefault(_slug(nombre), {
            "slug": _slug(nombre), "nombre": nombre, "ciudad": p.get("ciudad"), "zona": p.get("zona"),
            "descripcion": None, "amenidades": [], "fotos": [], "tipologias": [], "_props": [],
        })
        pr["_props"].append(p)
        pr["tipologias"].append(_tipologia(p))
        for u in _imagenes(p):
            if not _PLANO.search(u.rsplit("/", 1)[-1]) and u not in pr["fotos"]:
                pr["fotos"].append(u)
        if not pr["descripcion"]:
            parrafos = [x for x in (p.get("descripcion") or "").split("\n\n") if x.strip()]
            pr["descripcion"] = parrafos[1] if len(parrafos) > 2 else (parrafos[0] if parrafos else None)
        if not pr["amenidades"]:
            pr["amenidades"] = [x.strip() for x in (p.get("amenidades_externas") or "").split("|") if x.strip()]
    for pr in out.values():
        precios = [t["precio"] for t in pr["tipologias"] if t["precio"]]
        areas = [t["area"] for t in pr["tipologias"] if t["area"]]
        pr["precio_min"], pr["precio_max"] = (min(precios), max(precios)) if precios else (None, None)
        pr["area_min"], pr["area_max"] = (min(areas), max(areas)) if areas else (None, None)
    return out


# ── el cruce (cacheado) ───────────────────────────────────────────────────

def _cruce(cur, cid: int, refrescar: bool = False) -> Dict[str, Any]:
    """{slug: proyecto con `leads`: {pedido_id: el mejor encaje + qué tipologías le sirven}}."""
    with _lock:
        hit = _cache.get(cid)
    if hit and not refrescar and time.time() - hit[0] < CACHE_SEGUNDOS:
        return hit[1]
    proyectos = _agrupar(_inmuebles(cur, cid))
    filas = _pedidos(cur) if proyectos else []
    for pr in proyectos.values():
        leads: Dict[int, Dict[str, Any]] = {}
        for p, t in zip(pr.pop("_props"), pr["tipologias"]):
            r = cs.buscar_compradores(None, cs._ficha_desde_propiedad(p), filas=filas, limit=100_000)
            t["leads"] = r["total_found"]
            for x in r["compradores"]:
                lead = leads.get(x["pedido_id"])
                tip = {"id": t["id"], "nombre": t["nombre"], "area": t["area"], "score": x["score"]}
                if not lead or x["score"] > lead["score"]:
                    leads[x["pedido_id"]] = {**x, "tipologias": (lead or {}).get("tipologias", []) + [tip]}
                else:
                    lead["tipologias"].append(tip)
        for lead in leads.values():
            lead["tipologias"].sort(key=lambda z: -z["score"])
        pr["leads"] = leads
    out = {"proyectos": proyectos, "pedidos_vigentes": len(filas), "calculado": time.time()}
    with _lock:
        _cache[cid] = (time.time(), out)
    return out


def _estados(cur, cid: int) -> Dict[int, Dict[str, Any]]:
    try:
        return {f["pedido_id"]: f for f in fetch_all(cur, """
            SELECT pedido_id, estado, nota, actualizado_at FROM constructora_leads WHERE constructora_id = %s
        """, (cid,))}
    except Exception:  # noqa: BLE001 — sin la migración 084, todos nuevos
        cur.connection.rollback()
        return {}


def _conteo(leads: Dict[int, Any], estados: Dict[int, Any]) -> Dict[str, int]:
    n = {e: 0 for e in ESTADOS}
    for pid in leads:
        n[(estados.get(pid) or {}).get("estado") or "nuevo"] += 1
    return {**n, "total": len(leads), "en_gestion": n["contactado"] + n["interesado"]}


def proyectos(user_id: int, refrescar: bool = False) -> Dict[str, Any]:
    with get_db() as db:
        c = _exigir(db.cursor, user_id)
        cruce = _cruce(db.cursor, c["id"], refrescar)
        estados = _estados(db.cursor, c["id"])
    items = []
    for pr in cruce["proyectos"].values():
        items.append({**{k: v for k, v in pr.items() if k not in ("leads", "descripcion", "amenidades")},
                      "fotos": pr["fotos"][:5], "total_fotos": len(pr["fotos"]),
                      "leads": _conteo(pr["leads"], estados)})
    items.sort(key=lambda x: -x["leads"]["nuevo"])
    todos = {pid for pr in cruce["proyectos"].values() for pid in pr["leads"]}
    return {"constructora": c, "proyectos": items, "pedidos_vigentes": cruce["pedidos_vigentes"],
            "resumen": {"proyectos": len(items), "tipologias": sum(len(x["tipologias"]) for x in items),
                        **_conteo({pid: 1 for pid in todos}, estados)}}


def proyecto(user_id: int, slug: str) -> Dict[str, Any]:
    """Un proyecto: galería, tipologías y sus leads con contacto y estado."""
    with get_db() as db:
        cur = db.cursor
        c = _exigir(cur, user_id)
        pr = _cruce(cur, c["id"])["proyectos"].get(slug)
        if not pr:
            raise ConstructoraError("no_encontrado", "Ese proyecto no está en tu inventario.", 404)
        estados = _estados(cur, c["id"])
        ids = list(pr["leads"])
        contactos = {f["id"]: f for f in fetch_all(cur, f"""
            SELECT p.id, p.agente_telefono, p.agente_nombre, p.texto_pedido,
                   {cs._SQL_DESBLOQUEABLE} AS desbloqueable
            FROM pedidos p WHERE p.id = ANY(%s)
        """, (ids,))} if ids else {}

    from src.services.suscripcion_service import _limpiar_texto_captador, contacto_usable
    leads = []
    for pid, x in pr["leads"].items():
        f = contactos.get(pid) or {}
        tel10 = contacto_usable(f.get("agente_telefono")) if f.get("desbloqueable") else None
        e = estados.get(pid) or {}
        leads.append({
            **{k: x.get(k) for k in ("pedido_id", "busca", "score", "dias", "hace", "porque", "opcion", "encaje",
                                     "etiquetas", "presupuesto_legible", "fecha", "tipologias")},
            "mensaje": redact_phones(f.get("texto_pedido") or "", cut_signatures=True) if tel10 else None,
            "contacto": {"nombre": _limpiar_texto_captador(f.get("agente_nombre")) or None, "telefono": f"+57{tel10}"}
            if tel10 else None,
            "sin_contacto": None if tel10 else (
                "Pidió no ser contactado" if contacto_usable(f.get("agente_telefono")) else "Sin un celular válido"),
            "estado": e.get("estado") or "nuevo", "nota": e.get("nota"),
            "estado_at": e["actualizado_at"].isoformat() if e.get("actualizado_at") else None,
        })
    # Primero los que mejor encajan y los más frescos (un 100 % de hace 3 meses vale menos que un 90 % de esta semana).
    leads.sort(key=lambda z: -(z["score"] * cs._frescura_dias(z["dias"])))
    return {"constructora": c, "proyecto": {k: v for k, v in pr.items() if k != "leads"},
            "leads": leads, "conteo": _conteo(pr["leads"], estados)}


# ── escrituras de la constructora ─────────────────────────────────────────

PRECIO_MIN, PRECIO_MAX = 20_000_000, 50_000_000_000


def poner_precio(user_id: int, prop_id: int, precio: Any) -> Dict[str, Any]:
    """La constructora cambia el precio de una tipología (un cargue nuevo no lo pisa: `campos_editados`)."""
    try:
        precio = int(float(precio))
    except (TypeError, ValueError):
        raise ConstructoraError("precio_invalido", "Escribe el precio en pesos, por ejemplo 480.000.000.")
    if not PRECIO_MIN <= precio <= PRECIO_MAX:
        raise ConstructoraError("precio_invalido", "Escribe el precio completo en pesos, por ejemplo 480.000.000.")
    with get_db() as db:
        c = _exigir(db.cursor, user_id)
        db.cursor.execute("""
            UPDATE propiedades SET precio = %s, precio_texto = %s, editado_por_agente_at = NOW(),
                   campos_editados = (SELECT ARRAY(SELECT DISTINCT unnest(COALESCE(campos_editados, '{}') || ARRAY['precio'])))
            WHERE id = %s AND constructora_id = %s RETURNING id
        """, (precio, format_cop(precio), prop_id, c["id"]))
        if not db.cursor.fetchone():
            raise ConstructoraError("no_encontrado", "Ese inmueble no es de tu inventario.", 404)
        db.conn.commit()
    with _lock:
        _cache.pop(c["id"], None)
    return {"id": prop_id, "precio": precio}


def marcar_lead(user_id: int, pedido_id: int, estado: Optional[str], nota: Optional[str] = None) -> Dict[str, Any]:
    """En qué va un lead: nuevo · contactado · interesado · descartado (y una nota opcional)."""
    if estado not in ESTADOS:
        raise ConstructoraError("estado_invalido", "Estado no válido.")
    nota = (nota or "").strip()[:500] or None
    with get_db() as db:
        c = _exigir(db.cursor, user_id)
        db.cursor.execute("""
            INSERT INTO constructora_leads (constructora_id, pedido_id, estado, nota, actualizado_por, actualizado_at)
            VALUES (%s, %s, %s, %s, %s, NOW())
            ON CONFLICT (constructora_id, pedido_id) DO UPDATE SET estado = EXCLUDED.estado,
                nota = COALESCE(EXCLUDED.nota, constructora_leads.nota),
                actualizado_por = EXCLUDED.actualizado_por, actualizado_at = NOW()
            RETURNING estado, nota
        """, (c["id"], int(pedido_id), estado, nota, user_id))
        r = db.cursor.fetchone()
        db.conn.commit()
    return {"pedido_id": int(pedido_id), "estado": r["estado"], "nota": r["nota"]}
