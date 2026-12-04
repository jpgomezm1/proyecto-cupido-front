"""
Clientes del agente: los compradores con los que trabaja, su perfil y su selección.

El perfil es el mismo "pedido" estructurado del buscador v3 (`busqueda.py`): tipo,
zonas, presupuesto, mínimos, lo obligatorio y lo deseable. Se arma de tres formas:
  - el agente lo cuenta en sus palabras ("Laura busca apto en Laureles…") y la IA
    lo convierte (`descripcion`); si ya hay perfil, el texto nuevo lo ajusta;
  - se copia del pedido de una búsqueda de Findy (`perfil_desde_busqueda`);
  - se edita a mano desde la app (`perfil`).

Con ese perfil Findy busca para el cliente, y las alertas (`alertas_service`)
avisan cuando entra algo que encaja. El teléfono del cliente es un dato del
agente: nunca sale en piezas ni en el MCP.
"""

from typing import Any, Dict, List, Optional

from src.scrapers.utils import PropertyNormalizer
from src.services import busqueda
from src.services.db import fetch_all, fetch_one, get_db, scalar

PROPOSITOS = {"vivir", "invertir", "otro"}
PLAZOS = {"ya", "3_meses", "6_meses", "sin_afan"}
ESTADOS = {"activo", "en_pausa", "cerrado"}
ESTADOS_INMUEBLE = {"sugerido", "enviado", "le_gusta", "visita", "descartado"}
_CLAVES_PERFIL = {
    "negocio", "tipos", "ubicaciones", "ubicaciones_excluidas", "cerca_de", "edificios_referencia",
    "presupuesto_min", "presupuesto_max", "habitaciones_min", "habitaciones_max", "banos_min",
    "parqueaderos_min", "cerca_radio_m", "area_min", "area_max", "piso_min", "piso_max", "estrato_min",
    "antiguedad_max_anios", "administracion_max", "obligatorias", "deseables", "estados",
    "otras_preferencias", "moneda",
}


class ClienteError(Exception):
    def __init__(self, codigo: str, mensaje: str):
        super().__init__(mensaje)
        self.codigo, self.mensaje = codigo, mensaje


# ── perfil ─────────────────────────────────────────────────────────────────

def _limpiar_perfil(p: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Solo las claves del pedido, validadas por el mismo validador del buscador."""
    if not p:
        return {}
    base = {k: v for k, v in dict(p).items() if k in _CLAVES_PERFIL}
    base.setdefault("negocio", "venta")
    validado = busqueda._validar(base)
    return {k: v for k, v in validado.items() if k in _CLAVES_PERFIL and v not in (None, [], "")}


def perfil_desde_texto(texto: str, previo: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """La IA convierte la descripción del agente en perfil (ajustando el anterior si existe)."""
    texto = (texto or "").strip()
    if not texto:
        return dict(previo or {})
    pedido = busqueda.interpretar(texto, previo or None)
    return _limpiar_perfil(pedido)


# ── salida ─────────────────────────────────────────────────────────────────

def slug(propiedad_id: int, titulo: Optional[str]) -> str:
    t = PropertyNormalizer.slugify_titulo(titulo or "") if titulo else ""
    return f"{propiedad_id}-{t}" if t else str(propiedad_id)


def _nombre_lugar(nombre):
    from src.services.busqueda import _nombre_lugar as limpiar
    return limpiar(nombre)


def propiedades_mini(ids: List[int]) -> Dict[int, Dict[str, Any]]:
    """Resumen de inmuebles para tarjetas (sin contactos ni link de origen)."""
    if not ids:
        return {}
    with get_db() as db:
        filas = fetch_all(db.cursor, """
            SELECT p.id, p.titulo, p.precio, p.precio_texto, p.tipo_propiedad, p.activa,
                   COALESCE(f.ciudad, p.ciudad) AS ciudad, COALESCE(p.zona, f.barrio) AS zona,
                   COALESCE(p.habitaciones, f.habitaciones) AS habitaciones,
                   COALESCE(p.banos, f.banos) AS banos,
                   COALESCE(p.area_construida, f.area_m2) AS area_construida,
                   p.imagen_principal
            FROM propiedades p LEFT JOIN propiedades_ficha f ON f.propiedad_id = p.id
            WHERE p.id = ANY(%s)
        """, (list(ids),))
    precios = busqueda.cambios_de_precio([f["id"] for f in filas])
    out = {}
    for f in filas:
        out[f["id"]] = {
            "id": f["id"], "slug": slug(f["id"], f["titulo"]), "titulo": f["titulo"],
            "precio": int(f["precio"]) if f["precio"] else None, "precio_texto": f["precio_texto"],
            "tipo_propiedad": f["tipo_propiedad"], "ciudad": f["ciudad"], "zona": _nombre_lugar(f["zona"]),
            "habitaciones": f["habitaciones"], "banos": f["banos"],
            "area_construida": float(f["area_construida"]) if f["area_construida"] else None,
            "imagen_principal": f["imagen_principal"], "activa": bool(f["activa"]),
            "precio_anterior": None, "precio_cambio_at": None,
            **precios.get(f["id"], {}),
        }
    return out


def _falta_para_red(perfil: Dict[str, Any]) -> Optional[str]:
    from src.services.red_service import _publicable
    return _publicable(perfil)


def _salida(c: Dict[str, Any]) -> Dict[str, Any]:
    perfil = c.get("perfil") or {}
    return {
        "id": c["id"], "nombre": c["nombre"], "telefono": c.get("telefono"),
        "proposito": c.get("proposito"), "plazo": c.get("plazo"), "estado": c["estado"],
        "alertas": bool(c.get("alertas")), "alertas_activas": bool(c.get("alertas")), "notas": c.get("notas"),
        "perfil": perfil, "chips": busqueda.chips(perfil),
        "n_busquedas": int(c.get("n_busquedas") or 0), "n_inmuebles": int(c.get("n_inmuebles") or 0),
        "alertas_nuevas": int(c.get("alertas_nuevas") or 0),
        # Pedido compartido con la red (red_service): si está, y qué le falta al perfil para poder.
        "en_red": bool(c.get("en_red")), "pedido_id": c.get("pedido_id") if c.get("en_red") else None,
        "falta_para_red": _falta_para_red(perfil),
        "created_at": c["created_at"].isoformat(), "updated_at": c["updated_at"].isoformat(),
    }


_SELECT = """
    SELECT c.*,
           (SELECT COUNT(*) FROM conversaciones_busqueda b WHERE b.cliente_id = c.id AND b.activa) AS n_busquedas,
           (SELECT COUNT(*) FROM cliente_inmuebles i WHERE i.cliente_id = c.id AND i.estado <> 'descartado') AS n_inmuebles,
           (SELECT COUNT(*) FROM alertas a WHERE a.cliente_id = c.id AND a.leida_at IS NULL) AS alertas_nuevas,
           (SELECT p.estado <> 'retirado' FROM pedidos p WHERE p.id = c.pedido_id) AS en_red
    FROM clientes_agente c
"""


def _propio(cur, user_id: int, cliente_id: int) -> Dict[str, Any]:
    c = fetch_one(cur, _SELECT + " WHERE c.id = %s AND c.user_id = %s", (cliente_id, user_id))
    if not c:
        raise ClienteError("no_encontrado", "Ese cliente no existe.")
    return c


def _campos(datos: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if "nombre" in datos:
        nombre = (datos.get("nombre") or "").strip()[:120]
        if not nombre:
            raise ClienteError("invalido", "El cliente necesita un nombre.")
        out["nombre"] = nombre
    if "telefono" in datos:
        out["telefono"] = ((datos.get("telefono") or "").strip()[:30]) or None
    if "notas" in datos:
        out["notas"] = ((datos.get("notas") or "").strip()[:4000]) or None
    for k, validos in (("proposito", PROPOSITOS), ("plazo", PLAZOS), ("estado", ESTADOS)):
        if k in datos:
            v = datos.get(k) or None
            if v is not None and v not in validos:
                raise ClienteError("invalido", f"Valor no válido para {k}.")
            if k == "estado" and v is None:
                continue
            out[k] = v
    if "alertas" in datos:
        out["alertas"] = bool(datos.get("alertas"))
    return out


# ── CRUD ───────────────────────────────────────────────────────────────────

def listar(user_id: int, estado: Optional[str] = None) -> List[Dict[str, Any]]:
    with get_db() as db:
        if estado in ESTADOS:
            filas = fetch_all(db.cursor, _SELECT + " WHERE c.user_id = %s AND c.estado = %s ORDER BY c.updated_at DESC",
                              (user_id, estado))
        else:
            filas = fetch_all(db.cursor, _SELECT + " WHERE c.user_id = %s ORDER BY c.updated_at DESC", (user_id,))
    return [_salida(f) for f in filas]


def crear(user_id: int, datos: Dict[str, Any]) -> Dict[str, Any]:
    campos = _campos({"nombre": datos.get("nombre"), **{k: datos[k] for k in datos if k != "nombre"}})
    perfil = _limpiar_perfil(datos.get("perfil"))
    if (datos.get("descripcion") or "").strip():
        try:
            perfil = perfil_desde_texto(datos["descripcion"], perfil or None)
        except Exception as e:  # noqa: BLE001 — sin IA el cliente se crea igual
            print(f"[CLIENTES] No pude interpretar la descripción: {e}")
        if "notas" not in campos:
            from datetime import datetime
            campos["notas"] = f"{datetime.now().strftime('%d/%m')} · Le contaste a Findy: {datos['descripcion'].strip()}"[:4000]
    import json
    with get_db() as db:
        cur = db.cursor
        n = scalar(cur, "SELECT COUNT(*) FROM clientes_agente WHERE user_id = %s", (user_id,)) or 0
        if n >= 500:
            raise ClienteError("limite", "Llegaste al máximo de clientes.")
        cols = ["user_id", "perfil"] + list(campos)
        vals = [user_id, json.dumps(perfil)] + list(campos.values())
        cur.execute(f"INSERT INTO clientes_agente ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) RETURNING id",
                    vals)
        cid = cur.fetchone()["id"]
        db.conn.commit()
        return _salida(_propio(cur, user_id, cid))


def obtener(user_id: int, cliente_id: int) -> Dict[str, Any]:
    from src.services import alertas_service
    with get_db() as db:
        cur = db.cursor
        c = _propio(cur, user_id, cliente_id)
        busquedas = fetch_all(cur, """
            SELECT id, nombre, fecha_actualizacion FROM conversaciones_busqueda
            WHERE cliente_id = %s AND activa ORDER BY fecha_actualizacion DESC LIMIT 30
        """, (cliente_id,))
        filas = fetch_all(cur, """
            SELECT propiedad_id, estado, nota, origen, score, razones, updated_at, respuesta_cliente, respuesta_at, motivo_cliente
            FROM cliente_inmuebles WHERE cliente_id = %s ORDER BY orden NULLS LAST, updated_at DESC
        """, (cliente_id,))
        lista = c.get("lista_share_id")
    minis = propiedades_mini([f["propiedad_id"] for f in filas])
    # El contacto que el agente ya desbloqueó se ve en la selección del cliente (verlo no cuesta).
    from src.services.suscripcion_service import ids_desbloqueados
    abiertos = ids_desbloqueados(user_id, "propiedad", list(minis))
    inmuebles = [{
        "propiedad": {**minis[f["propiedad_id"]], "contacto_desbloqueado": f["propiedad_id"] in abiertos},
        "estado": f["estado"], "nota": f["nota"], "origen": f["origen"],
        "score": round(f["score"], 1) if f["score"] is not None else None, "razones": list(f["razones"] or []),
        "updated_at": f["updated_at"].isoformat(), **_respuesta(f),
    } for f in filas if f["propiedad_id"] in minis]
    return {
        **_salida(c),
        "busquedas": [{"id": b["id"], "nombre": b["nombre"],
                       "fecha_actualizacion": b["fecha_actualizacion"].isoformat() if b["fecha_actualizacion"] else None}
                      for b in busquedas],
        "inmuebles": inmuebles,
        "lista_share_id": lista,
        "alertas": alertas_service.listar(user_id, cliente_id=cliente_id, limite=30),
    }


def actualizar(user_id: int, cliente_id: int, datos: Dict[str, Any]) -> Dict[str, Any]:
    import json
    campos = _campos(datos)
    with get_db() as db:
        actual = _propio(db.cursor, user_id, cliente_id)
    perfil = None
    if "perfil" in datos:
        perfil = _limpiar_perfil(datos.get("perfil"))
    if (datos.get("descripcion") or "").strip():
        try:
            perfil = perfil_desde_texto(datos["descripcion"], perfil if perfil is not None else (actual["perfil"] or None))
        except Exception as e:  # noqa: BLE001
            raise ClienteError("ia_no_disponible", "Findy no pudo leer ese texto ahora. Intenta de nuevo.") from e
    if perfil is not None:
        campos["perfil"] = json.dumps(perfil)
    if (datos.get("descripcion") or "").strip() and "notas" not in campos:
        # Lo que el agente le contó a Findy queda en las notas del cliente: lo puede releer y corregir.
        from datetime import datetime
        dia = datetime.now().strftime("%d/%m")
        linea = f"{dia} · Le contaste a Findy: {datos['descripcion'].strip()}"
        campos["notas"] = ((f"{actual.get('notas')}\n" if actual.get("notas") else "") + linea)[-4000:]
    if campos:
        with get_db() as db:
            sets = ", ".join(f"{k} = %s" for k in campos)
            db.cursor.execute(f"UPDATE clientes_agente SET {sets}, updated_at = NOW() WHERE id = %s AND user_id = %s",
                              list(campos.values()) + [cliente_id, user_id])
            db.conn.commit()
        if "perfil" in campos or "estado" in campos:
            from src.services import red_service
            red_service.sincronizar(user_id, cliente_id)
    with get_db() as db:
        return _salida(_propio(db.cursor, user_id, cliente_id))


def archivar(user_id: int, cliente_id: int) -> Dict[str, Any]:
    actualizar(user_id, cliente_id, {"estado": "cerrado"})
    return {"ok": True}


def perfil(user_id: int, cliente_id: int) -> Dict[str, Any]:
    with get_db() as db:
        return dict(_propio(db.cursor, user_id, cliente_id)["perfil"] or {})


# ── buscar para el cliente ─────────────────────────────────────────────────

# Niveles de encaje (puntaje 0–100 del buscador v3): «le cumple todo» y «casi» (le falta algo).
# Lo de menos de NIVEL_CASI (otra zona, otro presupuesto) no se cuenta ni se muestra.
NIVEL_TODO, NIVEL_CASI = 85, 60


def buscar(user_id: int, cliente_id: int, limite: int = 48) -> Dict[str, Any]:
    """Lo que le sirve al cliente, en grupos, y cómo afinar su perfil para achicar la lista.

    {resultados: [... nivel 'todo' | 'casi'], perfectos, casi, total, facetas: [{grupo, etiqueta, n, cambio}]}
    `cambio` es lo que se suma a su perfil si el agente toca esa faceta; `n`, cuántos de los que le
    cumplen todo quedarían (estimado con los datos de cada aviso).
    """
    with get_db() as db:
        cur = db.cursor
        c = _propio(cur, user_id, cliente_id)
        descartados = {f["propiedad_id"] for f in fetch_all(cur, """
            SELECT propiedad_id FROM cliente_inmuebles WHERE cliente_id = %s AND estado = 'descartado'
        """, (cliente_id,))}
    ped = dict(c["perfil"] or {})
    if not busqueda.chips(ped):
        raise ClienteError("sin_perfil", "Cuéntale a Findy qué busca este cliente para poder sugerirle opciones.")
    limite = max(1, min(int(limite or 48), 60))
    r = busqueda.buscar(busqueda.texto_de_pedido(ped), pedido=ped, limite=2000, reordenar=busqueda.REORDENAR)
    puntaje = lambda x: x.get("score_final", x["score"])  # noqa: E731
    vivos = [x for x in r["resultados"] if x["id"] not in descartados]
    todo = [x for x in vivos if puntaje(x) >= NIVEL_TODO]
    casi = [x for x in vivos if NIVEL_CASI <= puntaje(x) < NIVEL_TODO]
    elegidos = todo[:limite] + casi[:12]
    minis = propiedades_mini([x["id"] for x in elegidos])
    resultados = [{**minis[x["id"]], "score": puntaje(x), "nivel": "todo" if puntaje(x) >= NIVEL_TODO else "casi",
                   "razones": x.get("cumple") or [], "no_cumple": x.get("no_cumple") or []}
                  for x in elegidos if x["id"] in minis]
    return {"resultados": resultados, "perfectos": len(todo), "casi": len(casi), "total": len(todo) + len(casi),
            "facetas": facetas(ped, todo if len(todo) >= 12 else todo + casi)}


def _redondo(n: float) -> int:
    return int(round(n / 10_000_000) * 10_000_000)


def facetas(ped: Dict[str, Any], base: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Preguntas de un toque para afinar el perfil, cada una con cuántos quedarían. Solo las que
    sirven: que dejen algo y quiten de verdad (entre 5 % y 90 % de la lista). Sin IA."""
    n = len(base)
    if n < 8:
        return []
    out: List[Dict[str, Any]] = []

    def sumar(grupo: str, etiqueta: str, cuantos: int, cambio: Dict[str, Any], minimo: Optional[float] = None) -> None:
        if (max(1, n * 0.05) if minimo is None else minimo) <= cuantos <= n * 0.9:
            out.append({"grupo": grupo, "etiqueta": etiqueta, "n": cuantos, "cambio": cambio})

    def num(x: Dict[str, Any], k: str) -> Optional[float]:
        try:
            return float(x[k]) if x.get(k) is not None else None   # el área llega como Decimal
        except (TypeError, ValueError):
            return None
    if not ped.get("habitaciones_min"):
        for k in (2, 3, 4):
            sumar("Habitaciones", f"{k} o más", sum(1 for x in base if (num(x, "habitaciones") or 0) >= k), {"habitaciones_min": k})
    if not ped.get("banos_min"):
        for k in (2, 3):
            sumar("Baños", f"{k} o más", sum(1 for x in base if (num(x, "banos") or 0) >= k), {"banos_min": k})
    if not ped.get("area_min"):
        puestos = 0
        for a in (60, 80, 100, 120, 150, 200, 300):
            cuantos = sum(1 for x in base if (num(x, "area") or 0) >= a)
            if n * 0.15 <= cuantos <= n * 0.85 and puestos < 3:
                sumar("Área", f"Desde {a} m²", cuantos, {"area_min": a})
                puestos += 1
    pmax = ped.get("presupuesto_max")
    if pmax:
        for f in (0.9, 0.8):
            tope = _redondo(pmax * f)
            if tope > (ped.get("presupuesto_min") or 0):
                sumar("Presupuesto", f"Hasta ${tope // 1_000_000:,} M".replace(",", "."),
                      sum(1 for x in base if x.get("precio") and x["precio"] <= tope), {"presupuesto_max": tope})
    # Lo que hoy es «ojalá» y podría ser «sí o sí».
    obligatorias = list(ped.get("obligatorias") or [])
    deseables = list(ped.get("deseables") or [])
    for d in deseables:
        car = d.get("caracteristica")
        etq = busqueda._ETIQUETAS_CARACT.get(car, (car or "").replace("_", " "))
        if not car:
            continue
        # Aquí sirve aunque queden pocos: justo eso es lo que el cliente no negocia.
        sumar("Que sí o sí tenga", etq.capitalize(), sum(1 for x in base if etq in (x.get("cumple") or [])),
              {"obligatorias": obligatorias + [car], "deseables": [y for y in deseables if y.get("caracteristica") != car]}, minimo=3)
    return out


def _respuesta(f: Dict[str, Any]) -> Dict[str, Any]:
    """Lo que el cliente marcó en el link de su lista (responder_desde_lista)."""
    return {"respuesta_cliente": f.get("respuesta_cliente"),
            "respuesta_at": f["respuesta_at"].isoformat() if f.get("respuesta_at") else None,
            "motivo_cliente": f.get("motivo_cliente")}


# ── selección del cliente ──────────────────────────────────────────────────

def _inmueble_salida(cur, cliente_id: int, propiedad_id: int) -> Dict[str, Any]:
    f = fetch_one(cur, """
        SELECT propiedad_id, estado, nota, origen, score, razones, updated_at, respuesta_cliente, respuesta_at, motivo_cliente
        FROM cliente_inmuebles WHERE cliente_id = %s AND propiedad_id = %s
    """, (cliente_id, propiedad_id))
    mini = propiedades_mini([propiedad_id]).get(propiedad_id)
    return {"propiedad": mini, "estado": f["estado"], "nota": f["nota"], "origen": f["origen"],
            "score": f["score"], "razones": list(f["razones"] or []), "updated_at": f["updated_at"].isoformat(),
            **_respuesta(f)}


def guardar_inmueble(user_id: int, cliente_id: int, propiedad_id: int, estado: Optional[str] = None,
                     nota: Optional[str] = None, origen: str = "manual") -> Dict[str, Any]:
    estado = estado or "sugerido"
    if estado not in ESTADOS_INMUEBLE:
        raise ClienteError("invalido", "Estado no válido.")
    with get_db() as db:
        cur = db.cursor
        _propio(cur, user_id, cliente_id)
        if not scalar(cur, "SELECT 1 FROM propiedades WHERE id = %s", (propiedad_id,)):
            raise ClienteError("no_encontrado", "Ese inmueble no existe.")
        # Lo nuevo va al final de la lista (como una playlist); si ya estaba, conserva su puesto.
        cur.execute("""
            INSERT INTO cliente_inmuebles (cliente_id, propiedad_id, estado, nota, origen, orden)
            VALUES (%s, %s, %s, %s, %s,
                    (SELECT COALESCE(MAX(orden), 0) + 1 FROM cliente_inmuebles WHERE cliente_id = %s))
            ON CONFLICT (cliente_id, propiedad_id) DO UPDATE SET
                estado = EXCLUDED.estado, nota = COALESCE(EXCLUDED.nota, cliente_inmuebles.nota), updated_at = NOW()
        """, (cliente_id, propiedad_id, estado, (nota or "").strip()[:1000] or None, origen, cliente_id))
        cur.execute("UPDATE clientes_agente SET updated_at = NOW() WHERE id = %s", (cliente_id,))
        db.conn.commit()
        return _inmueble_salida(cur, cliente_id, propiedad_id)


def actualizar_inmueble(user_id: int, cliente_id: int, propiedad_id: int, datos: Dict[str, Any]) -> Dict[str, Any]:
    sets, vals = [], []
    if "estado" in datos:
        if datos["estado"] not in ESTADOS_INMUEBLE:
            raise ClienteError("invalido", "Estado no válido.")
        sets.append("estado = %s"); vals.append(datos["estado"])
    if "nota" in datos:
        sets.append("nota = %s"); vals.append((datos.get("nota") or "").strip()[:1000] or None)
    with get_db() as db:
        cur = db.cursor
        _propio(cur, user_id, cliente_id)
        if sets:
            cur.execute(f"UPDATE cliente_inmuebles SET {', '.join(sets)}, updated_at = NOW() "
                        "WHERE cliente_id = %s AND propiedad_id = %s", vals + [cliente_id, propiedad_id])
            if cur.rowcount == 0:
                raise ClienteError("no_encontrado", "Ese inmueble no está en la selección del cliente.")
            db.conn.commit()
        return _inmueble_salida(cur, cliente_id, propiedad_id)


def quitar_inmueble(user_id: int, cliente_id: int, propiedad_id: int) -> Dict[str, Any]:
    with get_db() as db:
        cur = db.cursor
        _propio(cur, user_id, cliente_id)
        cur.execute("DELETE FROM cliente_inmuebles WHERE cliente_id = %s AND propiedad_id = %s", (cliente_id, propiedad_id))
        db.conn.commit()
    return {"ok": True}


# ── la lista del cliente (playlist) y su link ──────────────────────────────

LISTA_MAX = 60   # inmuebles que muestra el link del cliente


def ordenar(user_id: int, cliente_id: int, propiedad_ids: List[int]) -> Dict[str, Any]:
    """Guarda el orden de la lista tal como lo dejó el agente (los que no vengan quedan al final)."""
    ids = [int(x) for x in propiedad_ids if str(x).strip().isdigit()]
    with get_db() as db:
        cur = db.cursor
        _propio(cur, user_id, cliente_id)
        for n, pid in enumerate(ids, start=1):
            cur.execute("UPDATE cliente_inmuebles SET orden = %s WHERE cliente_id = %s AND propiedad_id = %s",
                        (n, cliente_id, pid))
        cur.execute("""
            UPDATE cliente_inmuebles SET orden = %s + o.n
            FROM (SELECT propiedad_id, ROW_NUMBER() OVER (ORDER BY orden NULLS LAST, updated_at DESC) AS n
                  FROM cliente_inmuebles WHERE cliente_id = %s AND NOT (propiedad_id = ANY(%s::int[]))) o
            WHERE cliente_inmuebles.cliente_id = %s AND cliente_inmuebles.propiedad_id = o.propiedad_id
        """, (len(ids), cliente_id, ids, cliente_id))
        cur.execute("UPDATE clientes_agente SET updated_at = NOW() WHERE id = %s", (cliente_id,))
        db.conn.commit()
    return {"ok": True}


def ids_lista(cur, cliente_id: int) -> List[int]:
    """Lo que ve el cliente en su link: su lista en orden, sin los descartados ni lo que ya no está activo."""
    filas = fetch_all(cur, """
        SELECT ci.propiedad_id FROM cliente_inmuebles ci JOIN propiedades p ON p.id = ci.propiedad_id
        WHERE ci.cliente_id = %s AND ci.estado <> 'descartado' AND p.activa
        ORDER BY ci.orden NULLS LAST, ci.updated_at DESC LIMIT %s
    """, (cliente_id, LISTA_MAX))
    return [f["propiedad_id"] for f in filas]


def lista_de_share(cur, share_id: str) -> Optional[List[int]]:
    """Si `share_id` es el link de la lista de un cliente, sus inmuebles en vivo; si no, None."""
    c = fetch_one(cur, "SELECT id FROM clientes_agente WHERE lista_share_id = %s AND estado <> 'cerrado'", (share_id,))
    return ids_lista(cur, c["id"]) if c else None


def info_lista(cur, share_id: str) -> Optional[Dict[str, Any]]:
    """Para la página del cliente: su primer nombre y lo que ya respondió de cada inmueble."""
    c = fetch_one(cur, "SELECT id, nombre FROM clientes_agente WHERE lista_share_id = %s AND estado <> 'cerrado'",
                  (share_id,))
    if not c:
        return None
    filas = fetch_all(cur, """
        SELECT propiedad_id, respuesta_cliente FROM cliente_inmuebles
        WHERE cliente_id = %s AND respuesta_cliente IS NOT NULL
    """, (c["id"],))
    return {"cliente": (c["nombre"] or "").split(" ")[0] or None,
            "respuestas": {str(f["propiedad_id"]): f["respuesta_cliente"] for f in filas}}


def responder_desde_lista(share_id: str, propiedad_id: int, interes: str,
                          motivo: Optional[str] = None) -> Dict[str, Any]:
    """El cliente marca un inmueble de su link: «si» (me interesa) o «no» (no es para mí).

    «si» lo pasa a «Le gusta» en la lista del agente y le manda una alerta: es la señal para abrir
    el contacto con una llave. «no» no lo saca del link (el cliente puede cambiar de opinión): el
    agente lo ve marcado y decide si lo descarta. Sin sesión: el link es del cliente.
    """
    if interes not in ("si", "no"):
        raise ClienteError("invalido", "Respuesta no válida.")
    with get_db() as db:
        cur = db.cursor
        c = fetch_one(cur, """
            SELECT id, user_id FROM clientes_agente WHERE lista_share_id = %s AND estado <> 'cerrado'
        """, (share_id,))
        if not c:
            raise ClienteError("no_encontrado", "Esta lista ya no está disponible.")
        fila = fetch_one(cur, """
            SELECT estado FROM cliente_inmuebles WHERE cliente_id = %s AND propiedad_id = %s AND estado <> 'descartado'
        """, (c["id"], propiedad_id))
        if not fila:
            raise ClienteError("no_encontrado", "Ese inmueble ya no está en tu lista.")
        # «Visita» ya es más que «Le gusta»: no se baja.
        nuevo = "le_gusta" if interes == "si" and fila["estado"] in ("sugerido", "enviado") else fila["estado"]
        cur.execute("""
            UPDATE cliente_inmuebles SET respuesta_cliente = %s, respuesta_at = NOW(), motivo_cliente = %s,
                   estado = %s, updated_at = NOW()
            WHERE cliente_id = %s AND propiedad_id = %s
        """, (interes, (motivo or "").strip()[:300] or None, nuevo, c["id"], propiedad_id))
        # Una sola alerta por inmueble: si vuelve a decir que sí, se renueva como no leída.
        cur.execute("DELETE FROM alertas WHERE user_id = %s AND cliente_id = %s AND propiedad_id = %s AND tipo = 'interes_cliente'",
                    (c["user_id"], c["id"], propiedad_id))
        if interes == "si":
            cur.execute("""
                INSERT INTO alertas (user_id, cliente_id, tipo, propiedad_id) VALUES (%s, %s, 'interes_cliente', %s)
            """, (c["user_id"], c["id"], propiedad_id))
        cur.execute("UPDATE clientes_agente SET updated_at = NOW() WHERE id = %s", (c["id"],))
        db.conn.commit()
    return {"respuesta": interes}


def link_lista(user_id: int, cliente_id: int) -> Dict[str, Any]:
    """El link fijo de la lista del cliente (lo crea la primera vez). Siempre muestra la lista actual."""
    import uuid
    with get_db() as db:
        cur = db.cursor
        c = _propio(cur, user_id, cliente_id)
        ids = ids_lista(cur, cliente_id)
        if not ids:
            raise ClienteError("vacia", "Agrega al menos un inmueble activo a su lista para compartirla.")
        share_id = c.get("lista_share_id")
        if not share_id or not scalar(cur, "SELECT 1 FROM shared_property_selections WHERE share_id = %s", (share_id,)):
            share_id = uuid.uuid4().hex[:12]
            cur.execute("""
                INSERT INTO shared_property_selections (share_id, property_ids, user_id, expires_at)
                VALUES (%s, %s, %s, NULL)
            """, (share_id, ids, user_id))
            cur.execute("UPDATE clientes_agente SET lista_share_id = %s WHERE id = %s", (share_id, cliente_id))
        else:
            # property_ids queda como respaldo; la vista pública lee la lista en vivo (lista_de_share).
            cur.execute("UPDATE shared_property_selections SET property_ids = %s, expires_at = NULL WHERE share_id = %s",
                        (ids, share_id))
        db.conn.commit()
    return {"share_id": share_id, "n": len(ids)}


def perfil_desde_busqueda(user_id: int, cliente_id: int, conversation_id: int) -> Dict[str, Any]:
    import json
    with get_db() as db:
        cur = db.cursor
        _propio(cur, user_id, cliente_id)
        conv = fetch_one(cur, """
            SELECT criterios_acumulados FROM conversaciones_busqueda WHERE id = %s AND user_id = %s
        """, (conversation_id, user_id))
    if not conv:
        raise ClienteError("no_encontrado", "Esa búsqueda no existe.")
    crit = conv["criterios_acumulados"] or {}
    if isinstance(crit, str):
        crit = json.loads(crit)
    pedido = crit.get("pedido_v3")
    if not pedido:
        raise ClienteError("sin_perfil", "Esa búsqueda no tiene un pedido que se pueda guardar todavía.")
    return actualizar(user_id, cliente_id, {"perfil": pedido})
