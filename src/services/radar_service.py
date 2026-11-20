"""
Herramientas para que el agente venda más con lo que solo Fynder ve: la oferta
y la demanda de toda la red al mismo tiempo.

  - `radar()`: el resumen diario de oportunidades.
      · bajo_precio: inmuebles recientes por debajo del precio por m² típico de
        su barrio y tipo (sirven al comprador que busca negocio).
      · bajaron: los que bajaron de precio en las últimas semanas.
      · demanda_sin_atender: zonas y tipos con muchos pedidos de compradores y
        poca oferta en su presupuesto (dónde salir a captar).
      · nuevos_con_demanda: lo que entró esta semana donde más se busca.
  - `calidad(property_id, tel10)`: qué tan bien está publicado un inmueble del
    agente y qué mejorar, con el precio frente a su zona.

Solo SQL y estadística: no usa IA, no tiene costo por consulta. El inventario y
las medianas se cachean unos minutos porque cambian despacio.
"""

import re
import threading
import time
from collections import Counter, defaultdict
from statistics import median
from typing import Any, Dict, List, Optional, Tuple

from src.services import busqueda
from src.services.db import fetch_all, fetch_one, get_db

_CACHE: Dict[str, Tuple[float, Any]] = {}
_LOCK = threading.Lock()
_TTL = 20 * 60


def marcas(user_id: int, ids: List[int]) -> Dict[int, Dict[str, Any]]:
    """Badges de oportunidad para las tarjetas del inventario (sin IA):
    {id: {baja_pct?: bajó de precio en 30 días, vitrina?: está en la Vitrina de esta semana}}.
    La Vitrina solo se marca si el agente ya la abrió esta semana o la tiene semanal: marcarla
    antes regalaría la selección sin gastar su acceso."""
    from src.services import beneficios_service, vitrina_service
    ids = [int(i) for i in ids if str(i).isdigit()][:80]
    if not ids:
        return {}
    out: Dict[int, Dict[str, Any]] = {}
    with get_db() as db:
        cur = db.cursor
        for f in fetch_all(cur, """
            SELECT DISTINCT ON (propiedad_id) propiedad_id, precio_anterior, precio_nuevo FROM cambios_precio
            WHERE propiedad_id = ANY(%s) AND aplicado AND created_at >= NOW() - INTERVAL '30 days'
              AND precio_anterior > 0 AND precio_nuevo <= precio_anterior * 0.98   -- menos del 2 por ciento es ruido (sin el signo: psycopg2 lo toma por parámetro)
            ORDER BY propiedad_id, created_at DESC
        """, (ids,)):
            out.setdefault(f["propiedad_id"], {})["baja_pct"] = round((1 - f["precio_nuevo"] / f["precio_anterior"]) * 100, 1)
        semana = vitrina_service.lunes()
        ve = (beneficios_service.beneficios_en(cur, user_id)["vitrina"] >= 4
              or fetch_one(cur, "SELECT 1 AS ok FROM vitrina_accesos WHERE user_id = %s AND semana = %s", (user_id, semana)))
        if ve:
            for f in fetch_all(cur, """SELECT ref_id FROM vitrina_items WHERE semana = %s AND tipo = 'propiedad' AND ref_id = ANY(%s)""",
                               (semana, ids)):
                out.setdefault(f["ref_id"], {})["vitrina"] = True
    return out


def _cacheado(clave: str, fn):
    with _LOCK:
        v = _CACHE.get(clave)
        if v and time.time() - v[0] < _TTL:
            return v[1]
    dato = fn()
    with _LOCK:
        _CACHE[clave] = (time.time(), dato)
    return dato


def _inventario() -> List[Dict[str, Any]]:
    def cargar():
        with get_db() as db:
            filas = fetch_all(db.cursor, f"""
                SELECT p.id, p.precio, p.fecha_creacion,
                       COALESCE(f.tipo, {busqueda._TIPO_ORIGINAL}) AS tipo,
                       COALESCE(f.barrio, p.zona) AS barrio, COALESCE(f.ciudad, p.ciudad) AS ciudad,
                       COALESCE(p.area_construida, f.area_m2) AS area
                FROM propiedades p LEFT JOIN propiedades_ficha f ON f.propiedad_id = p.id
                WHERE p.activa AND p.precio > 0
                  AND COALESCE(f.negocio, lower(p.tipo_negocio), 'venta') <> 'arriendo'
            """)
        for f in filas:
            f["clave"] = busqueda._clave(f["barrio"])
            f["precio"] = float(f["precio"])
            f["area"] = float(f["area"]) if f["area"] else None
        return filas
    return _cacheado("inventario", cargar)


def _medianas() -> Dict[Tuple[str, str], Tuple[float, int]]:
    """(barrio, tipo) → (mediana de precio por m², cuántos inmuebles)."""
    def calcular():
        grupos = defaultdict(list)
        for f in _inventario():
            if f["area"] and f["area"] >= 20 and f["clave"] and f["tipo"]:
                grupos[(f["clave"], f["tipo"])].append(f["precio"] / f["area"])
        return {k: (median(v), len(v)) for k, v in grupos.items() if len(v) >= 5}
    return _cacheado("medianas", calcular)


def _bandas(presupuesto: float) -> str:
    for tope, nombre in ((400e6, "hasta $400 M"), (700e6, "$400 a $700 M"), (1000e6, "$700 a $1.000 M"),
                         (1500e6, "$1.000 a $1.500 M"), (2500e6, "$1.500 a $2.500 M")):
        if presupuesto <= tope:
            return nombre
    return "más de $2.500 M"


def _demanda() -> List[Dict[str, Any]]:
    """Pedidos de los últimos 120 días por (barrio, tipo), contra la oferta que les alcanza."""
    def calcular():
        with get_db() as db:
            pedidos = fetch_all(db.cursor, """
                SELECT criterios FROM pedidos
                WHERE criterios IS NOT NULL AND fecha_captura > NOW() - INTERVAL '120 days'
            """)
        grupos: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for p in pedidos:
            c = p["criterios"] or {}
            if (c.get("negocio") or "venta") == "arriendo":
                continue
            tipos = [t for t in (c.get("tipos") or []) if t] or []
            for z in c.get("zonas") or []:
                clave = busqueda._clave(z)
                if not clave:
                    continue
                for t in tipos:
                    g = grupos.setdefault((clave, t), {"nombres": Counter(), "presupuestos": [], "pedidos": 0})
                    g["pedidos"] += 1
                    g["nombres"][z.strip().title()] += 1
                    if c.get("presupuesto_max"):
                        g["presupuestos"].append(float(c["presupuesto_max"]))
        inv = _inventario()
        por_clave = defaultdict(list)
        for f in inv:
            por_clave[(f["clave"], f["tipo"])].append(f["precio"])
        out = []
        for (clave, tipo), g in grupos.items():
            if g["pedidos"] < 4:
                continue
            pres = median(g["presupuestos"]) if g["presupuestos"] else None
            oferta_total = len(por_clave.get((clave, tipo), []))
            oferta = sum(1 for x in por_clave.get((clave, tipo), []) if not pres or x <= pres * 1.1)
            out.append({"zona": g["nombres"].most_common(1)[0][0], "tipo": tipo, "pedidos": g["pedidos"],
                        "oferta": oferta, "oferta_total": oferta_total,
                        "presupuesto_tipico": int(pres) if pres else None,
                        "banda": _bandas(pres) if pres else None,
                        "presion": round(g["pedidos"] / (oferta + 1), 2)})
        return sorted(out, key=lambda x: (x["presion"], x["pedidos"]), reverse=True)
    return _cacheado("demanda", calcular)


def _tipo_humano(t: Optional[str]) -> str:
    return (t or "inmueble").replace("_", " ")


def radar(limite: int = 8) -> Dict[str, Any]:
    from src.services.clientes_service import propiedades_mini
    inv = _inventario()
    med = _medianas()
    reciente = time.time() - 120 * 86400

    bajo = []
    for f in inv:
        m = med.get((f["clave"], f["tipo"]))
        if not m or not f["area"] or f["area"] < 20 or f["precio"] < 100e6:
            continue
        ppm = f["precio"] / f["area"]
        desc = 1 - ppm / m[0]
        creado = f["fecha_creacion"].timestamp() if f["fecha_creacion"] else 0
        if 0.15 <= desc <= 0.35:   # más de 35 % casi siempre es un dato mal cargado (área o precio)
            bajo.append((creado >= reciente, desc, f, m))
    # Primero lo reciente (lo que todavía nadie ha movido), luego el mayor descuento.
    bajo.sort(key=lambda x: (x[0], x[1]), reverse=True)
    bajo = [(d, f, m) for _, d, f, m in bajo[:limite]]

    with get_db() as db:
        bajas = fetch_all(db.cursor, """
            SELECT DISTINCT ON (c.propiedad_id) c.propiedad_id, c.precio_anterior, c.precio_nuevo, c.created_at
            FROM cambios_precio c JOIN propiedades p ON p.id = c.propiedad_id AND p.activa
            WHERE c.aplicado AND c.precio_nuevo < c.precio_anterior AND c.created_at > NOW() - INTERVAL '21 days'
            ORDER BY c.propiedad_id, c.created_at DESC
        """)
    bajas.sort(key=lambda b: 1 - b["precio_nuevo"] / b["precio_anterior"], reverse=True)
    bajas = bajas[:limite]

    demanda = _demanda()
    calientes_claves = {(d["zona"] and busqueda._clave(d["zona"]), d["tipo"]): d for d in demanda[:40]}
    semana = time.time() - 10 * 86400
    nuevos = [f for f in inv if f["fecha_creacion"] and f["fecha_creacion"].timestamp() >= semana
              and (f["clave"], f["tipo"]) in calientes_claves]
    nuevos.sort(key=lambda f: calientes_claves[(f["clave"], f["tipo"])]["pedidos"], reverse=True)
    nuevos = nuevos[:limite]

    minis = propiedades_mini([x[1]["id"] for x in bajo] + [b["propiedad_id"] for b in bajas] + [f["id"] for f in nuevos])
    return {
        "bajo_precio": [{**minis[f["id"]], "descuento_pct": round(d * 100), "precio_m2": round(f["precio"] / f["area"]),
                         "mediana_m2_zona": round(m[0]), "comparables": m[1],
                         "lectura": f"{round(d * 100)} % por debajo del metro típico de {_tipo_humano(f['tipo'])} en {f['barrio']}"}
                        for d, f, m in bajo if f["id"] in minis],
        "bajaron": [{**minis[b["propiedad_id"]], "precio_anterior": int(b["precio_anterior"]),
                     "baja_pct": round((1 - b["precio_nuevo"] / b["precio_anterior"]) * 100, 1),
                     "precio_cambio_at": b["created_at"].isoformat()}
                    for b in bajas if b["propiedad_id"] in minis],
        "demanda_sin_atender": demanda[:limite],
        "nuevos_con_demanda": [{**minis[f["id"]], "pedidos_zona": calientes_claves[(f["clave"], f["tipo"])]["pedidos"],
                                "lectura": f"{calientes_claves[(f['clave'], f['tipo'])]['pedidos']} pedidos buscan "
                                           f"{_tipo_humano(f['tipo'])} en {calientes_claves[(f['clave'], f['tipo'])]['zona']}"}
                               for f in nuevos if f["id"] in minis],
    }


# ── comparables parecidos (feedback VIP 9-nov: «¿frente a qué me califica caro?») ──
# El m² de un barrio mezcla aptos de 70 y de 200 m², nuevos y de 30 años. El precio de un aviso se
# compara solo contra los de su mismo tipo y tamaño parecido, y se dice contra cuáles. Se baja de a
# un escalón hasta tener al menos MIN_PARECIDOS; si no alcanza, no se califica el precio.
MIN_PARECIDOS = 5
_PLURAL = {"apartamento": "apartamentos", "apartaestudio": "apartaestudios", "casa": "casas",
           "casa_campestre": "casas campestres", "finca": "fincas", "lote": "lotes", "local": "locales",
           "oficina": "oficinas", "consultorio": "consultorios", "bodega": "bodegas", "edificio": "edificios"}


def _pool() -> List[Dict[str, Any]]:
    def cargar():
        with get_db() as db:
            filas = fetch_all(db.cursor, f"""
                SELECT p.id, p.precio, p.titulo, p.codigo_propiedad,
                       COALESCE(f.tipo, {busqueda._TIPO_ORIGINAL}) AS tipo,
                       COALESCE(p.area_construida, f.area_m2) AS area,
                       COALESCE(p.habitaciones, f.habitaciones) AS hab,
                       COALESCE(p.ano_construccion, f.ano_construccion) AS ano,
                       pb.barrio_id, COALESCE(f.barrio, p.zona) AS barrio_txt
                FROM propiedades p
                LEFT JOIN propiedades_ficha f ON f.propiedad_id = p.id
                LEFT JOIN propiedad_barrio pb ON pb.propiedad_id = p.id
                WHERE p.activa AND p.precio > 0 AND NOT COALESCE(p.es_prueba, FALSE)
                  AND COALESCE(f.negocio, lower(p.tipo_negocio), 'venta') <> 'arriendo'
            """)
        out = []
        for f in filas:
            if not f["area"] or float(f["area"]) < 20 or not f["tipo"]:
                continue
            f["precio"], f["area"] = float(f["precio"]), float(f["area"])
            f["m2"] = f["precio"] / f["area"]
            f["clave"] = busqueda._clave(f.pop("barrio_txt", None))
            out.append(f)
        return out
    return _cacheado("pool_parecidos", cargar)


def _vecinos(barrio_id: int) -> set:
    from src.services import barrios_service as bs
    return set(bs.alrededores(barrio_id))


def _rango(v: float, pct: float) -> Tuple[float, float]:
    return v * (1 - pct), v * (1 + pct)


def parecidos(objetivo: Dict[str, Any], pool: Optional[List[Dict[str, Any]]] = None,
              vecinos=None) -> Optional[Dict[str, Any]]:
    """Comparables de un inmueble: {mediana_m2, n, criterio, alrededores, ejemplos} o None si no alcanzan.
    `objetivo`: id, tipo, area, hab, ano, barrio_id, barrio (nombre) y clave (el barrio en texto, para los
    que no tienen barrio del catálogo: sin vecinos). `pool`/`vecinos` se inyectan en tests."""
    tipo, area = objetivo.get("tipo"), objetivo.get("area")
    bid, clave = objetivo.get("barrio_id"), objetivo.get("clave")
    if not tipo or not area or area < 20 or not (bid or clave):
        return None
    pool = _pool() if pool is None else pool
    vecinos = vecinos or _vecinos
    hab, ano = objetivo.get("hab"), objetivo.get("ano")
    en_barrio = (lambda x: x["barrio_id"] == bid) if bid else (lambda x: x.get("clave") == clave)
    base = [x for x in pool if x["tipo"] == tipo and x["id"] != objetivo.get("id")]
    cerca = None
    escalones = []
    if ano:
        escalones.append(("barrio", 0.25, True, True))
    escalones += [("barrio", 0.25, True, False), ("barrio", 0.35, False, False)]
    if bid:
        escalones += [("vecinos", 0.25, True, False), ("vecinos", 0.35, False, False)]
    for donde, pct, con_hab, con_ano in escalones:
        if con_hab and not hab:
            continue
        if donde == "vecinos" and cerca is None:
            cerca = vecinos(bid)
        a0, a1 = _rango(area, pct)
        sel = [x for x in base
               if (en_barrio(x) if donde == "barrio" else x["barrio_id"] in cerca)
               and a0 <= x["area"] <= a1
               and (not con_hab or (x["hab"] is not None and abs(int(x["hab"]) - int(hab)) <= 1))
               and (not con_ano or (x["ano"] and abs(int(x["ano"]) - int(ano)) <= 10))]
        if len(sel) >= MIN_PARECIDOS:
            partes = [f"de {int(round(a0))}–{int(round(a1))} m²"]
            if con_hab:
                h = int(hab)
                partes.append(f"{max(h - 1, 0)}–{h + 1} hab")
            if con_ano:
                partes.append(f"construidos entre {int(ano) - 10} y {int(ano) + 10}")
            lugar = objetivo.get("barrio") or "su barrio"
            if donde == "vecinos":
                lugar += " y alrededores"
            sel.sort(key=lambda x: abs(x["area"] - area))
            return {
                "mediana_m2": median(x["m2"] for x in sel), "n": len(sel),
                "criterio": f"{_PLURAL.get(tipo, tipo)} {', '.join(partes)} en {lugar}",
                "alrededores": donde == "vecinos",
                "ejemplos": [{"id": x["id"], "titulo": x.get("titulo"), "codigo": x.get("codigo_propiedad"),
                              "precio": x["precio"], "area": x["area"], "hab": x["hab"], "precio_m2": round(x["m2"])}
                             for x in sel[:5]],
            }
    return None


# ── calidad del aviso ──────────────────────────────────────────────────────

# Sin parqueadero o sin administración es un dato real (0); solo falta si está vacío.
# Área, habitaciones, baños y estrato en 0 casi siempre son un dato mal cargado.
_DATOS = (("area_construida", "área", False), ("habitaciones", "habitaciones", False), ("banos", "baños", False),
          ("parqueaderos", "parqueaderos", True), ("estrato", "estrato", False), ("administracion", "administración", True))


# Un lote no tiene habitaciones, baños ni parqueaderos; un local, una oficina o una bodega no tienen
# habitaciones y los baños y parqueaderos son opcionales (feedback VIP 10-nov: no llegaba a 100).
_NO_APLICA = {
    "lote": {"habitaciones", "banos", "parqueaderos", "estrato", "administracion"},
    "comercial": {"habitaciones", "banos", "parqueaderos"},
}


def clase_tipo(tipo: Optional[str]) -> Optional[str]:
    """'lote', 'comercial' o None (vivienda) según el tipo de inmueble."""
    import unicodedata
    t = unicodedata.normalize("NFKD", (tipo or "").lower()).encode("ascii", "ignore").decode()
    if any(x in t for x in ("lote", "terreno")):
        return "lote"
    if any(x in t for x in ("local", "oficina", "bodega", "consultorio", "edificio", "nave", "comercial")):
        return "comercial"
    return None


# Proyectos sobre planos y cesiones de derechos: su m² no se compara con el de usados y la
# administración muchas veces aún no está fijada (feedback VIP 18-nov).
_PROYECTO = re.compile(r"sobre\s+planos?|cesi[oó]n\s+de\s+derechos?|pre-?venta|en\s+construcci[oó]n|proyecto\s+nuevo",
                       re.IGNORECASE)


def es_proyecto(p: Dict[str, Any]) -> bool:
    """Si el aviso dice que es sobre planos, cesión de derechos, preventa o en construcción."""
    return bool(_PROYECTO.search(f"{p.get('titulo') or ''} {p.get('descripcion') or ''}"))


def datos_faltantes(p: Dict[str, Any]) -> List[str]:
    fuera = set(_NO_APLICA.get(clase_tipo(p.get("tipo_propiedad")), set()))
    if es_proyecto(p):
        fuera.add("administracion")
    return [et for k, et, cero_vale in _DATOS
            if k not in fuera and (p.get(k) is None if cero_vale else not p.get(k))]


def calidad(property_id: int, tel10: str) -> Dict[str, Any]:
    """Puntaje 0-100 de qué tan bien está publicado un inmueble del agente y qué mejorar."""
    from src.services import mis_propiedades_service as mp
    with get_db() as db:
        p = mp._salida(mp._cargar(db.cursor, property_id, tel10))
        ficha = fetch_one(db.cursor, "SELECT tipo, barrio FROM propiedades_ficha WHERE propiedad_id = %s", (property_id,))
        validada = fetch_one(db.cursor, """
            SELECT p.fecha_ultima_validacion, COALESCE(p.ano_construccion, f.ano_construccion) AS ano,
                   pb.barrio_id, b.nombre AS barrio_nombre
            FROM propiedades p
            LEFT JOIN propiedades_ficha f ON f.propiedad_id = p.id
            LEFT JOIN propiedad_barrio pb ON pb.propiedad_id = p.id
            LEFT JOIN barrios b ON b.id = pb.barrio_id
            WHERE p.id = %s""", (property_id,))

    checks: List[Dict[str, Any]] = []

    def chequeo(clave, peso, ok, texto_ok, texto_mal, accion=None):
        checks.append({"clave": clave, "peso": peso, "ok": bool(ok), "texto": texto_ok if ok else texto_mal,
                       "accion": None if ok else accion})

    fotos = p["fotos"] or []
    chequeo("fotos", 25, len(fotos) >= 8, f"{len(fotos)} fotos: suficientes.",
            f"Tiene {len(fotos)} {'foto' if len(fotos) == 1 else 'fotos'}; los avisos con 8 o más reciben más interés.",
            "agregar_fotos")
    titulo = (p["titulo"] or "").strip()
    chequeo("titulo", 10, 25 <= len(titulo) <= 90 and not titulo.isupper(), "Título claro y de buen largo.",
            "El título es muy corto, muy largo o está todo en mayúsculas.", "mejorar_titulo")
    desc = (p["descripcion"] or "").strip()
    chequeo("descripcion", 20, len(desc) >= 350, "Descripción completa.",
            f"La descripción tiene {len(desc)} caracteres; una buena cuenta la distribución, el edificio y la zona.",
            "mejorar_descripcion")
    faltan = datos_faltantes(p)
    chequeo("datos", 15, not faltan, "Datos completos.", "Faltan datos: " + ", ".join(faltan) + ".", "completar_datos")
    amen = (p["amenidades_internas"] or []) + (p["amenidades_externas"] or [])
    clase = clase_tipo(p.get("tipo_propiedad"))
    chequeo("amenidades", 5, len(amen) >= (2 if clase == "lote" else 4), "Características bien listadas.",
            "Lista las características (servicios públicos, vía de acceso, topografía, uso del suelo…): son filtros que usan los compradores."
            if clase == "lote" else
            "Lista las características (vitrina, baño, bodega, parqueadero…): son filtros que usan los compradores."
            if clase == "comercial" else
            "Lista las características (balcón, ascensor, piscina…): son filtros que usan los compradores.",
            "completar_datos")

    precio_zona = None
    tipo = (ficha or {}).get("tipo")
    barrio = (ficha or {}).get("barrio") or p.get("zona")
    comp = None
    if tipo and p.get("precio") and p.get("area_construida"):
        comp = parecidos({"id": property_id, "tipo": tipo, "area": float(p["area_construida"]),
                          "hab": p.get("habitaciones"), "ano": (validada or {}).get("ano"),
                          "barrio_id": (validada or {}).get("barrio_id"), "clave": busqueda._clave(barrio),
                          "barrio": (validada or {}).get("barrio_nombre") or barrio})
    # El precio lo decide el propietario: se muestra como consejo y no resta puntos (feedback VIP 18-nov).
    if es_proyecto(p):
        chequeo("precio", 0, True,
                "Proyecto sobre planos o cesión de derechos: su precio no se compara con inmuebles usados.", "")
    elif comp:
        ppm = p["precio"] / p["area_construida"]
        dif = ppm / comp["mediana_m2"] - 1
        precio_zona = {"precio_m2": round(ppm), "mediana_m2_zona": round(comp["mediana_m2"]), "comparables": comp["n"],
                       "diferencia_pct": round(dif * 100, 1), "zona": (validada or {}).get("barrio_nombre") or barrio,
                       "criterio": comp["criterio"], "ejemplos": comp["ejemplos"]}
        frente = f"{comp['n']} {comp['criterio']}"
        chequeo("precio", 0, dif <= 0.15,
                f"Precio en línea con {frente}." if dif >= -0.15
                else f"Precio por debajo de {frente}: es un buen argumento de venta.",
                f"Su metro está {round(dif * 100)} % por encima de {frente}; puede tardar en moverse."
                " Es un consejo: no le resta puntos al aviso.",
                "revisar_precio")
    else:
        chequeo("precio", 0, True, "Pocos inmuebles parecidos (mismo tipo y tamaño) en su zona para comparar el precio.", "")

    # Que Fynder no haya pasado a revisarlo no es culpa del aviso: se informa, sin restar (feedback VIP 5-nov).
    fv = (validada or {}).get("fecha_ultima_validacion")
    if bool(fv) and (time.time() - fv.timestamp()) < 10 * 86400:
        chequeo("vigente", 5, True, "Verificado como publicado esta semana.", "")
    else:
        chequeo("vigente", 0, True, "Fynder revisa cada semana que siga publicado; este lo revisa en los próximos días.", "")

    total = sum(c["peso"] for c in checks)
    puntaje = round(100 * sum(c["peso"] for c in checks if c["ok"]) / total) if total else 0
    nivel = "excelente" if puntaje >= 85 else "bueno" if puntaje >= 65 else "por_mejorar"
    return {"propiedad_id": property_id, "puntaje": puntaje, "nivel": nivel, "checks": checks,
            "precio_vs_zona": precio_zona}
