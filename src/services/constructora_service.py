"""
Vista de constructora (piloto Conaltura, nov-2026).

La constructora entra a Fynder con correo y contraseña (una cuenta de `chat_users` con `constructora_id`)
y ve sus proyectos. Cada proyecto agrupa sus tipologías (un inmueble por tipología en `propiedades`) y los
pedidos que les encajan —los leads—, cada uno una sola vez aunque le sirvan varias tipologías, con su
porcentaje de encaje y el contacto de quien lo publicó, sin llaves: el mismo cruce que «Compradores para tu
inmueble» (`compradores_service`). La constructora marca en qué va cada lead (`constructora_leads`).

Equipo (migración 085): varias personas por constructora. Un lead lo toma una sola: el primero que llega se
lo lleva (`asignado_a`) y solo esa persona ve el contacto. El admin agrega y desactiva personas.

Leads que llegan solos: el worker (`detectar`, cada 30 min) cruza los pedidos nuevos con el inventario, los
valida con Jev (`busqueda_jev.calificar`: lo que no tiene sentido queda `visible = FALSE`) y los deja en
`constructora_leads` con `detectado_at`. La vista solo muestra lo que el detector ya validó; la campana de
cada persona cuenta lo detectado después de su `constructora_visto_at`.

Excepción a «el contacto solo sale por un desbloqueo» (CLAUDE.md): la constructora es cliente B2B de
Fynder y paga por esta vista. Se respetan las mismas reglas del pedido que con una llave
(`sql_pedido_desbloqueable`: menos de 120 días, no retirado, celular usable y quien lo hizo no pidió no
ser contactado).

Su inventario es visible para los agentes como cualquier inmueble, con su logo, y abrir su contacto (la
línea de ventas de la constructora) no gasta llave (`suscripcion_service._evaluar`, motivo `constructora`).
"""
import json
import os
import re
import secrets
import threading
import time
from typing import Any, Dict, List, Optional

from src.services import compradores_service as cs
from src.services.db import fetch_all, fetch_one, get_db, scalar
from src.services.redact import redact_phones
from src.services.textutils import format_cop, strip_accents

CACHE_SEGUNDOS = 15 * 60
ESTADOS = ("nuevo", "contactado", "interesado", "visita", "separo", "descartado")   # migración 088
MOTIVOS_DESCARTE = ("ya_compro", "no_le_interesa", "presupuesto", "no_contesta", "no_es_pedido", "otro")
# Un pedido de más de 60 días casi siempre ya se resolvió (lo vimos con los agentes): no se muestra.
DIAS_LEAD = int(os.getenv("FYNDER_CONSTRUCTORA_DIAS", "60"))
DIAS_VIEJO = 30             # de 31 a DIAS_LEAD días: «puede que ya compró»
JEV_MINIMO = float(os.getenv("FYNDER_CONSTRUCTORA_JEV_MIN", "1.0"))   # 0..3: por debajo de «marginal», no se muestra
HORAS_NUEVO = 48            # un lead lleva la etiqueta «Nuevo» durante este tiempo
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
        SELECT c.id, c.nombre, c.logo_url, COALESCE(u.constructora_rol, 'asesor') AS rol
        FROM chat_users u JOIN constructoras c ON c.id = u.constructora_id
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


def _exigir(cur, user_id: int, admin: bool = False) -> Dict[str, Any]:
    c = de_usuario(cur, user_id)
    if not c:
        raise ConstructoraError("no_constructora", "Esta cuenta no es de una constructora.", 403)
    if admin and c["rol"] != "admin":
        raise ConstructoraError("solo_admin", "Solo quien administra la cuenta puede hacer esto.", 403)
    return c


def _pedidos(cur) -> List[Dict[str, Any]]:
    return fetch_all(cur, f"""
        SELECT p.id, p.texto_pedido, p.presupuesto_estimado, p.fecha_captura, p.criterios,
               {cs._SQL_DESBLOQUEABLE} AS desbloqueable
        FROM pedidos p
        WHERE p.criterios IS NOT NULL AND p.fecha_captura > NOW() - make_interval(days => %s)
          AND p.estado NOT IN ('retirado', 'reemplazado') AND {cs.SQL_ES_PEDIDO}
    """, (min(DIAS_LEAD, cs.DIAS_PEDIDOS),))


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
    return {f["pedido_id"]: f for f in fetch_all(cur, """
        SELECT l.pedido_id, l.estado, l.nota, l.motivo_descarte, l.actualizado_at, l.asignado_a, l.asignado_at,
               l.detectado_at, l.visible, l.jev, u.nombre AS asignado_nombre
        FROM constructora_leads l LEFT JOIN chat_users u ON u.id = l.asignado_a
        WHERE l.constructora_id = %s
    """, (cid,))}


def _detecta(cur, cid: int) -> bool:
    """¿El detector ya corrió para esta constructora? Desde entonces solo se ve lo que él validó."""
    return scalar(cur, "SELECT 1 FROM alertas_cursor WHERE clave = %s", (f"constructora:{cid}",)) is not None


def _visibles(leads: Dict[int, Any], estados: Dict[int, Any], detecta: bool) -> Dict[int, Any]:
    """Los leads del cruce que se muestran: los que el detector dejó visibles (o todos si aún no corre)."""
    if not detecta:
        return leads
    return {pid: x for pid, x in leads.items() if (estados.get(pid) or {}).get("visible")}


def _conteo(leads: Dict[int, Any], estados: Dict[int, Any], uid: Optional[int] = None) -> Dict[str, int]:
    n = {e: 0 for e in ESTADOS}
    libres = mios = equipo = 0
    for pid in leads:
        e = estados.get(pid) or {}
        est = e.get("estado") or "nuevo"
        n[est] += 1
        if est == "descartado":
            continue
        if not e.get("asignado_a"):
            libres += 1
        elif e["asignado_a"] == uid:
            mios += 1
        else:
            equipo += 1
    return {**n, "total": len(leads), "en_gestion": n["contactado"] + n["interesado"] + n["visita"],
            "libres": libres, "mios": mios, "equipo": equipo}


def proyectos(user_id: int, refrescar: bool = False) -> Dict[str, Any]:
    with get_db() as db:
        c = _exigir(db.cursor, user_id)
        cruce = _cruce(db.cursor, c["id"], refrescar)
        estados = _estados(db.cursor, c["id"])
        detecta = _detecta(db.cursor, c["id"])
    items, todos = [], set()
    for pr in cruce["proyectos"].values():
        vis = _visibles(pr["leads"], estados, detecta)
        todos |= set(vis)
        items.append({**{k: v for k, v in pr.items() if k not in ("leads", "descripcion", "amenidades")},
                      "fotos": pr["fotos"][:5], "total_fotos": len(pr["fotos"]),
                      "leads": _conteo(vis, estados, user_id)})
    items.sort(key=lambda x: -(x["leads"]["libres"] + x["leads"]["mios"]))
    return {"constructora": c, "proyectos": items, "pedidos_vigentes": cruce["pedidos_vigentes"],
            "resumen": {"proyectos": len(items), "tipologias": sum(len(x["tipologias"]) for x in items),
                        **_conteo({pid: 1 for pid in todos}, estados, user_id)}}


def proyecto(user_id: int, slug: str) -> Dict[str, Any]:
    """Un proyecto: galería, tipologías y sus leads con contacto y estado."""
    with get_db() as db:
        cur = db.cursor
        c = _exigir(cur, user_id)
        pr = _cruce(cur, c["id"])["proyectos"].get(slug)
        if not pr:
            raise ConstructoraError("no_encontrado", "Ese proyecto no está en tu inventario.", 404)
        estados = _estados(cur, c["id"])
        vis = _visibles(pr["leads"], estados, _detecta(cur, c["id"]))
        ids = list(vis)
        contactos = {f["id"]: f for f in fetch_all(cur, f"""
            SELECT p.id, p.agente_telefono, p.agente_nombre, p.texto_pedido,
                   {cs._SQL_DESBLOQUEABLE} AS desbloqueable
            FROM pedidos p WHERE p.id = ANY(%s)
        """, (ids,))} if ids else {}

    from src.services.suscripcion_service import _limpiar_texto_captador, contacto_usable
    leads = []
    ahora = time.time()
    for pid, x in vis.items():
        f = contactos.get(pid) or {}
        tel10 = contacto_usable(f.get("agente_telefono")) if f.get("desbloqueable") else None
        e = estados.get(pid) or {}
        asig = e.get("asignado_a")
        mio = asig == user_id
        det = e.get("detectado_at")
        leads.append({
            **{k: x.get(k) for k in ("pedido_id", "busca", "score", "dias", "hace", "porque", "opcion", "encaje",
                                     "etiquetas", "presupuesto_legible", "fecha", "tipologias")},
            "mensaje": redact_phones(f.get("texto_pedido") or "", cut_signatures=True) if tel10 else None,
            # El contacto solo para quien tomó el lead: el primero que llega se lo lleva.
            "contacto": {"nombre": _limpiar_texto_captador(f.get("agente_nombre")) or None, "telefono": f"+57{tel10}"}
            if tel10 and mio else None,
            "contacto_disponible": bool(tel10),
            "sin_contacto": None if tel10 else (
                "Pidió no ser contactado" if contacto_usable(f.get("agente_telefono")) else "Sin un celular válido"),
            "estado": e.get("estado") or "nuevo", "nota": e.get("nota"), "motivo_descarte": e.get("motivo_descarte"),
            "viejo": (x.get("dias") or 0) > DIAS_VIEJO,
            "estado_at": e["actualizado_at"].isoformat() if e.get("actualizado_at") else None,
            "asignado": {"id": asig, "nombre": e.get("asignado_nombre"), "mio": mio,
                         "desde": e["asignado_at"].isoformat() if e.get("asignado_at") else None} if asig else None,
            "nuevo": bool(det and ahora - det.timestamp() < HORAS_NUEVO * 3600),
        })
    # Primero los que mejor encajan y los más frescos (un 100 % de hace 3 meses vale menos que un 90 % de esta semana).
    leads.sort(key=lambda z: -(z["score"] * cs._frescura_dias(z["dias"])))
    return {"constructora": c, "proyecto": {k: v for k, v in pr.items() if k != "leads" and not k.startswith("_")},
            "leads": leads, "conteo": _conteo(vis, estados, user_id)}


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


def _lead_de(cur, cid: int, pedido_id: int) -> None:
    """Que el pedido sea un lead visible de la constructora (no se toma cualquier pedido)."""
    cruce = _cruce(cur, cid)
    if not any(pedido_id in pr["leads"] for pr in cruce["proyectos"].values()):
        raise ConstructoraError("no_encontrado", "Ese lead ya no está en tus proyectos.", 404)
    if _detecta(cur, cid) and scalar(cur, """
        SELECT visible FROM constructora_leads WHERE constructora_id = %s AND pedido_id = %s
    """, (cid, pedido_id)) is not True:
        raise ConstructoraError("no_encontrado", "Ese lead ya no está en tus proyectos.", 404)


def _ya_tomado(cur, cid: int, pedido_id: int) -> ConstructoraError:
    quien = scalar(cur, """
        SELECT u.nombre FROM constructora_leads l JOIN chat_users u ON u.id = l.asignado_a
        WHERE l.constructora_id = %s AND l.pedido_id = %s
    """, (cid, pedido_id))
    return ConstructoraError("tomado", f"Este lead ya lo tomó {quien or 'otra persona del equipo'}.", 409)


def tomar(user_id: int, pedido_id: int) -> Dict[str, Any]:
    """El primero que llega se lo lleva: queda a su nombre y solo esa persona ve el contacto."""
    pedido_id = int(pedido_id)
    with get_db() as db:
        cur = db.cursor
        c = _exigir(cur, user_id)
        _lead_de(cur, c["id"], pedido_id)
        # El UPDATE solo pasa si nadie lo tiene: dos personas a la vez → una gana, la otra recibe «ya lo tomó».
        cur.execute("""
            INSERT INTO constructora_leads (constructora_id, pedido_id, asignado_a, asignado_at, actualizado_por,
                                            actualizado_at, detectado_at)
            VALUES (%s, %s, %s, NOW(), %s, NOW(), NOW())
            ON CONFLICT (constructora_id, pedido_id) DO UPDATE SET asignado_a = EXCLUDED.asignado_a, asignado_at = NOW()
            WHERE constructora_leads.asignado_a IS NULL OR constructora_leads.asignado_a = EXCLUDED.asignado_a
            RETURNING asignado_a
        """, (c["id"], pedido_id, user_id, user_id))
        if not cur.fetchone():
            db.conn.rollback()
            raise _ya_tomado(cur, c["id"], pedido_id)
        db.conn.commit()
    return {"pedido_id": pedido_id, "asignado_a": user_id}


def soltar(user_id: int, pedido_id: int) -> Dict[str, Any]:
    """Devuelve el lead al equipo (quien lo tiene o el admin): vuelve a «por tomar»."""
    pedido_id = int(pedido_id)
    with get_db() as db:
        cur = db.cursor
        c = _exigir(cur, user_id)
        cur.execute("""
            UPDATE constructora_leads SET asignado_a = NULL, asignado_at = NULL, actualizado_por = %s,
                   actualizado_at = NOW(), estado = CASE WHEN estado = 'descartado' THEN estado ELSE 'nuevo' END
            WHERE constructora_id = %s AND pedido_id = %s AND asignado_a IS NOT NULL
              AND (asignado_a = %s OR %s)
            RETURNING pedido_id
        """, (user_id, c["id"], pedido_id, user_id, c["rol"] == "admin"))
        if not cur.fetchone():
            raise ConstructoraError("no_es_tuyo", "Solo quien tomó el lead (o el admin) puede soltarlo.", 403)
        db.conn.commit()
    return {"pedido_id": pedido_id, "asignado_a": None}


def marcar_lead(user_id: int, pedido_id: int, estado: Optional[str], nota: Optional[str] = None,
                motivo: Optional[str] = None) -> Dict[str, Any]:
    """En qué va un lead: nuevo · contactado · interesado · visita · separó · descartado (y una nota opcional).
    Al descartar, el motivo (`MOTIVOS_DESCARTE`) dice qué leads no sirven.

    Solo lo marca quien lo tiene; si nadie lo tiene, marcarlo es tomarlo.
    """
    if estado not in ESTADOS:
        raise ConstructoraError("estado_invalido", "Estado no válido.")
    motivo = motivo if estado == "descartado" and motivo in MOTIVOS_DESCARTE else None
    nota = (nota or "").strip()[:500] or None
    pedido_id = int(pedido_id)
    with get_db() as db:
        cur = db.cursor
        c = _exigir(cur, user_id)
        _lead_de(cur, c["id"], pedido_id)
        cur.execute("""
            INSERT INTO constructora_leads (constructora_id, pedido_id, estado, nota, motivo_descarte, actualizado_por,
                                            actualizado_at, asignado_a, asignado_at, detectado_at)
            VALUES (%s, %s, %s, %s, %s, %s, NOW(), %s, NOW(), NOW())
            ON CONFLICT (constructora_id, pedido_id) DO UPDATE SET estado = EXCLUDED.estado,
                nota = COALESCE(EXCLUDED.nota, constructora_leads.nota),
                motivo_descarte = EXCLUDED.motivo_descarte,
                actualizado_por = EXCLUDED.actualizado_por, actualizado_at = NOW(),
                asignado_a = COALESCE(constructora_leads.asignado_a, EXCLUDED.asignado_a),
                asignado_at = COALESCE(constructora_leads.asignado_at, NOW())
            WHERE constructora_leads.asignado_a IS NULL OR constructora_leads.asignado_a = EXCLUDED.asignado_a
            RETURNING estado, nota, motivo_descarte
        """, (c["id"], pedido_id, estado, nota, motivo, user_id, user_id))
        r = cur.fetchone()
        if not r:
            db.conn.rollback()
            raise _ya_tomado(cur, c["id"], pedido_id)
        db.conn.commit()
    return {"pedido_id": pedido_id, "estado": r["estado"], "nota": r["nota"], "motivo_descarte": r["motivo_descarte"]}


# ── leads que llegan solos (worker) ───────────────────────────────────────

def _inmueble_corto(pr: Dict[str, Any], tip_id: int) -> str:
    """La tipología en una línea para Jev (el mismo formato que la ficha corta del buscador)."""
    from src.services.busqueda import _ficha_corta
    t = next((x for x in pr["tipologias"] if x["id"] == tip_id), pr["tipologias"][0])
    return _ficha_corta({
        "tipo": t.get("tipo"), "precio": t.get("precio") or 0, "barrio": pr.get("zona"), "ciudad": pr.get("ciudad"),
        "area": t.get("area"), "habitaciones": t.get("habitaciones"), "banos": t.get("banos"),
        "parqueaderos": t.get("parqueaderos"),
        "titulo": f"{pr['nombre']} · {t['nombre']} · proyecto nuevo de {pr.get('_constructora') or 'la constructora'}",
        "resumen": (pr.get("descripcion") or "")[:400],
    })


def detectar(cid: Optional[int] = None) -> Dict[str, Any]:
    """Cruza los pedidos con el inventario de cada constructora y guarda los leads que aún no conoce,
    validados con Jev. La primera vez (sin cursor) los guarda con la fecha del pedido, para que la campana
    no cuente como nuevos los que ya estaban."""
    from src.services.busqueda_jev import calificar
    out: Dict[str, Any] = {}
    with get_db() as db:
        cur = db.cursor
        cons = fetch_all(cur, """
            SELECT DISTINCT c.id, c.nombre FROM constructoras c
            JOIN chat_users u ON u.constructora_id = c.id AND u.activo
            WHERE c.activa AND (%s::int IS NULL OR c.id = %s)
        """, (cid, cid))
        for c in cons:
            cruce = _cruce(cur, c["id"], refrescar=True)
            leads: Dict[int, Dict[str, Any]] = {}
            for pr in cruce["proyectos"].values():
                pr["_constructora"] = c["nombre"]
                for pid, x in pr["leads"].items():
                    l = leads.setdefault(pid, {"x": x, "pr": pr, "proyectos": []})
                    l["proyectos"].append({"slug": pr["slug"], "nombre": pr["nombre"]})
                    if x["score"] > l["x"]["score"]:
                        l["x"], l["pr"] = x, pr
            ya = {f["pedido_id"] for f in fetch_all(cur, "SELECT pedido_id FROM constructora_leads WHERE constructora_id = %s",
                                                    (c["id"],))}
            nuevos = [pid for pid in leads if pid not in ya]
            primera = not _detecta(cur, c["id"])
            textos = {f["id"]: f for f in fetch_all(cur, """
                SELECT id, texto_pedido, criterios, fecha_captura FROM pedidos WHERE id = ANY(%s)
            """, (nuevos,))} if nuevos else {}
            pares = [{"texto": redact_phones((textos.get(pid) or {}).get("texto_pedido") or "", cut_signatures=True),
                      "pedido": (textos.get(pid) or {}).get("criterios") or {},
                      "inmueble": _inmueble_corto(leads[pid]["pr"], leads[pid]["x"]["tipologias"][0]["id"])}
                     for pid in nuevos]
            grados = calificar(pares)
            visibles = ocultos = 0
            for pid, g in zip(nuevos, grados):
                l = leads[pid]
                visible = g is None or g >= JEV_MINIMO
                det = (textos.get(pid) or {}).get("fecha_captura") if primera else None
                cur.execute("""
                    INSERT INTO constructora_leads (constructora_id, pedido_id, estado, detectado_at, actualizado_at,
                                                    score, jev, visible, busca, proyectos)
                    VALUES (%s, %s, 'nuevo', COALESCE(%s, NOW()), NOW(), %s, %s, %s, %s, %s::jsonb)
                    ON CONFLICT (constructora_id, pedido_id) DO NOTHING
                """, (c["id"], pid, det, l["x"]["score"], g, visible, l["x"].get("busca"),
                      json.dumps(l["proyectos"], ensure_ascii=False)))
                visibles += visible
                ocultos += not visible
            cur.execute("""
                INSERT INTO alertas_cursor (clave, valor) VALUES (%s, NOW())
                ON CONFLICT (clave) DO UPDATE SET valor = NOW()
            """, (f"constructora:{c['id']}",))
            db.conn.commit()
            out[c["nombre"]] = {"nuevos": visibles, "descartados_jev": ocultos, "sin_jev": sum(g is None for g in grados),
                                "primera": primera}
    return out


# ── campana ───────────────────────────────────────────────────────────────

def novedades(user_id: int) -> Dict[str, Any]:
    """Leads detectados en los últimos 14 días: cuántos sin ver (después de tu última mirada) y los últimos."""
    with get_db() as db:
        cur = db.cursor
        c = _exigir(cur, user_id)
        visto = scalar(cur, "SELECT constructora_visto_at FROM chat_users WHERE id = %s", (user_id,))
        filas = fetch_all(cur, """
            SELECT l.pedido_id, l.detectado_at, l.score, l.busca, l.proyectos, l.asignado_a, u.nombre AS asignado_nombre
            FROM constructora_leads l LEFT JOIN chat_users u ON u.id = l.asignado_a
            JOIN pedidos p ON p.id = l.pedido_id AND COALESCE(p.criterios->>'es_pedido', 'true') <> 'false'
            WHERE l.constructora_id = %s AND l.visible AND l.busca IS NOT NULL
              AND l.detectado_at > NOW() - INTERVAL '14 days'
            ORDER BY l.detectado_at DESC LIMIT 15
        """, (c["id"],))
        sin_ver = scalar(cur, """
            SELECT COUNT(*) FROM constructora_leads l JOIN pedidos p ON p.id = l.pedido_id AND COALESCE(p.criterios->>'es_pedido', 'true') <> 'false'
            WHERE l.constructora_id = %s AND l.visible AND l.busca IS NOT NULL AND l.asignado_a IS NULL
              AND l.detectado_at > COALESCE(%s, NOW() - INTERVAL '14 days')
        """, (c["id"], visto)) or 0
    return {
        "sin_ver": int(sin_ver),
        "items": [{
            "pedido_id": f["pedido_id"], "busca": f["busca"], "score": round(f["score"] or 0),
            "proyectos": f["proyectos"] or [], "detectado_at": f["detectado_at"].isoformat(),
            "visto": bool(visto and f["detectado_at"] <= visto),
            "asignado": {"nombre": f["asignado_nombre"], "mio": f["asignado_a"] == user_id} if f["asignado_a"] else None,
        } for f in filas],
    }


def marcar_visto(user_id: int) -> Dict[str, Any]:
    with get_db() as db:
        _exigir(db.cursor, user_id)
        db.cursor.execute("UPDATE chat_users SET constructora_visto_at = NOW() WHERE id = %s", (user_id,))
        db.conn.commit()
    return {"ok": True}


# ── resumen diario por correo ─────────────────────────────────────────────

HORA_RESUMEN = 7            # hora de Bogotá desde la que sale el resumen del día


def enviar_resumenes() -> Dict[str, int]:
    """Un correo al día por persona de la constructora con los leads nuevos sin tomar desde su último resumen
    (o desde que miró la campana). Lo que hizo volver a los agentes fueron las alertas, no entrar a buscar."""
    from src.services import correo_service
    enviados = 0
    with get_db() as db:
        cur = db.cursor
        hora = scalar(cur, "SELECT EXTRACT(HOUR FROM NOW() AT TIME ZONE 'America/Bogota')")
        if hora is None or int(hora) < HORA_RESUMEN:
            return {"correos": 0}
        personas = fetch_all(cur, """
            SELECT u.id, u.nombre, u.email, u.constructora_id, c.nombre AS constructora,
                   GREATEST(u.constructora_resumen_at, u.constructora_visto_at) AS desde
            FROM chat_users u JOIN constructoras c ON c.id = u.constructora_id AND c.activa
            WHERE u.activo AND u.email IS NOT NULL AND u.eliminada_at IS NULL
              AND (u.constructora_resumen_at IS NULL
                   OR (u.constructora_resumen_at AT TIME ZONE 'America/Bogota')::date
                      < (NOW() AT TIME ZONE 'America/Bogota')::date)
        """)
        for u in personas:
            filas = fetch_all(cur, f"""
                SELECT l.pedido_id, l.score, l.busca, l.proyectos, l.detectado_at
                FROM constructora_leads l JOIN pedidos p ON p.id = l.pedido_id AND COALESCE(p.criterios->>'es_pedido', 'true') <> 'false'
                WHERE l.constructora_id = %s AND l.visible AND l.busca IS NOT NULL AND l.asignado_a IS NULL
                  AND l.estado = 'nuevo' AND p.fecha_captura > NOW() - make_interval(days => %s)
                  AND l.detectado_at > COALESCE(%s, NOW() - INTERVAL '1 day')
                ORDER BY l.score DESC NULLS LAST, l.detectado_at DESC
            """, (u["constructora_id"], DIAS_LEAD, u["desde"]))
            if not filas:
                continue
            try:
                correo_service.resumen_constructora(u["nombre"], u["email"], u["constructora"], filas[:3], len(filas),
                                                    esperar=True)
            except Exception as e:  # noqa: BLE001 — un correo fallido no frena a los demás
                print(f"[CONSTRUCTORA] resumen a {u['id']} falló: {e}")
                continue
            cur.execute("UPDATE chat_users SET constructora_resumen_at = NOW() WHERE id = %s", (u["id"],))
            db.conn.commit()
            enviados += 1
    return {"correos": enviados}


# ── equipo ────────────────────────────────────────────────────────────────

_CORREO = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def equipo(user_id: int) -> Dict[str, Any]:
    with get_db() as db:
        c = _exigir(db.cursor, user_id)
        filas = fetch_all(db.cursor, """
            SELECT u.id, u.nombre, u.email, COALESCE(u.constructora_rol, 'asesor') AS rol, u.activo, u.ultimo_login,
                   COUNT(l.pedido_id) FILTER (WHERE l.estado <> 'descartado') AS leads,
                   COUNT(l.pedido_id) FILTER (WHERE l.estado = 'interesado') AS interesados
            FROM chat_users u
            LEFT JOIN constructora_leads l ON l.asignado_a = u.id AND l.constructora_id = u.constructora_id
            WHERE u.constructora_id = %s GROUP BY u.id ORDER BY u.activo DESC, u.nombre
        """, (c["id"],))
    return {"constructora": c, "yo": user_id, "personas": [{
        **{k: f[k] for k in ("id", "nombre", "email", "rol", "activo")},
        "ultimo_login": f["ultimo_login"].isoformat() if f["ultimo_login"] else None,
        "leads": int(f["leads"] or 0), "interesados": int(f["interesados"] or 0),
    } for f in filas]}


def agregar_persona(user_id: int, nombre: Any, email: Any, rol: Any = "asesor") -> Dict[str, Any]:
    """El admin crea la cuenta de alguien de su equipo. La clave se genera y se muestra una sola vez."""
    nombre = str(nombre or "").strip()[:120]
    email = str(email or "").strip().lower()
    rol = rol if rol in ("admin", "asesor") else "asesor"
    if len(nombre) < 2:
        raise ConstructoraError("nombre", "Escribe el nombre de la persona.")
    if not _CORREO.fullmatch(email):
        raise ConstructoraError("correo", "Ese correo no es válido.")
    clave = secrets.token_urlsafe(9)
    with get_db() as db:
        cur = db.cursor
        c = _exigir(cur, user_id, admin=True)
        if scalar(cur, "SELECT 1 FROM chat_users WHERE lower(email) = %s", (email,)):
            raise ConstructoraError("correo_existe", "Ese correo ya tiene una cuenta en Fynder. Usa otro.", 409)
        # Términos: los aceptó la constructora al firmar el piloto; no se le piden en la app.
        uid = scalar(cur, """
            INSERT INTO chat_users (email, nombre, password_hash, activo, origen, telefono_verificado,
                                    constructora_id, constructora_rol, constructora_visto_at,
                                    terminos_aceptados_at, onboarding_at)
            VALUES (%s, %s, crypt(%s, gen_salt('bf')), TRUE, 'constructora', FALSE, %s, %s, NOW(), NOW(), NOW())
            RETURNING id
        """, (email, nombre, clave, c["id"], rol))
        db.conn.commit()
    return {"id": uid, "nombre": nombre, "email": email, "rol": rol, "clave": clave}


def _miembro(cur, c: Dict[str, Any], miembro_id: int) -> Dict[str, Any]:
    m = fetch_one(cur, "SELECT id, nombre FROM chat_users WHERE id = %s AND constructora_id = %s",
                  (int(miembro_id), c["id"]))
    if not m:
        raise ConstructoraError("no_encontrado", "Esa persona no es de tu equipo.", 404)
    return m


def cambiar_persona(user_id: int, miembro_id: int, activo: Any = None, rol: Any = None) -> Dict[str, Any]:
    """El admin desactiva o reactiva a alguien, o le cambia el rol. Al desactivarlo, sus leads vuelven al equipo."""
    with get_db() as db:
        cur = db.cursor
        c = _exigir(cur, user_id, admin=True)
        m = _miembro(cur, c, miembro_id)
        if m["id"] == user_id and (activo is False or rol == "asesor"):
            raise ConstructoraError("a_ti_mismo", "No puedes quitarte el acceso ni el rol de admin a ti mismo.")
        if rol in ("admin", "asesor"):
            cur.execute("UPDATE chat_users SET constructora_rol = %s WHERE id = %s", (rol, m["id"]))
        if activo is not None:
            cur.execute("UPDATE chat_users SET activo = %s WHERE id = %s", (bool(activo), m["id"]))
            if not activo:
                cur.execute("UPDATE chat_user_sessions SET activa = FALSE WHERE user_id = %s", (m["id"],))
                cur.execute("""
                    UPDATE constructora_leads SET asignado_a = NULL, asignado_at = NULL,
                           estado = CASE WHEN estado = 'descartado' THEN estado ELSE 'nuevo' END
                    WHERE constructora_id = %s AND asignado_a = %s AND estado <> 'descartado'
                """, (c["id"], m["id"]))
        db.conn.commit()
    return {"id": m["id"], "ok": True}


def nueva_clave(user_id: int, miembro_id: int) -> Dict[str, Any]:
    """El admin le genera una clave nueva a alguien del equipo (se muestra una vez; cierra sus sesiones)."""
    clave = secrets.token_urlsafe(9)
    with get_db() as db:
        cur = db.cursor
        c = _exigir(cur, user_id, admin=True)
        m = _miembro(cur, c, miembro_id)
        cur.execute("UPDATE chat_users SET password_hash = crypt(%s, gen_salt('bf')) WHERE id = %s", (clave, m["id"]))
        if m["id"] != user_id:
            cur.execute("UPDATE chat_user_sessions SET activa = FALSE WHERE user_id = %s", (m["id"],))
        db.conn.commit()
    return {"id": m["id"], "clave": clave}


def cambiar_mi_clave(user_id: int, actual: Any, nueva: Any) -> Dict[str, Any]:
    nueva = str(nueva or "")
    if len(nueva) < 8:
        raise ConstructoraError("clave_corta", "La clave nueva debe tener al menos 8 caracteres.")
    with get_db() as db:
        cur = db.cursor
        _exigir(cur, user_id)
        cur.execute("""
            UPDATE chat_users SET password_hash = crypt(%s, gen_salt('bf'))
            WHERE id = %s AND password_hash = crypt(%s, password_hash) RETURNING id
        """, (nueva, user_id, str(actual or "")))
        if not cur.fetchone():
            raise ConstructoraError("clave_actual", "La clave actual no es correcta.", 403)
        db.conn.commit()
    return {"ok": True}
