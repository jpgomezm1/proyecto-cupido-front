"""
Vista de constructora (piloto Conaltura, nov-2026).

La constructora entra a Fynder con correo y contraseña (una cuenta de `chat_users` con `constructora_id`)
y ve su inventario. En cada inmueble, los pedidos que le encajan, con su porcentaje de encaje y el
contacto de quien los publicó, sin llaves: el mismo cruce que «Compradores para tu inmueble»
(`compradores_service`).

Excepción a «el contacto solo sale por un desbloqueo» (CLAUDE.md): la constructora es cliente B2B de
Fynder y paga por esta vista. Se respetan las mismas reglas del pedido que con una llave
(`sql_pedido_desbloqueable`: menos de 120 días, no retirado, celular usable y quien lo hizo no pidió no
ser contactado).

Su inventario es visible para los agentes como cualquier inmueble, con su logo, y abrir su contacto (la
línea de ventas de la constructora) no gasta llave (`suscripcion_service._evaluar`, motivo
`constructora`).
"""
import threading
import time
from typing import Any, Dict, List, Optional

from src.services import compradores_service as cs
from src.services.db import fetch_all, fetch_one, get_db
from src.services.redact import redact_phones

CACHE_SEGUNDOS = 15 * 60
_cache: Dict[int, tuple] = {}
_lock = threading.Lock()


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


def _inmuebles(cur, constructora_id: int, prop_id: Optional[int] = None) -> List[Dict[str, Any]]:
    extra, params = ("AND p.id = %s", [constructora_id, prop_id]) if prop_id else ("", [constructora_id])
    return fetch_all(cur, f"""
        SELECT p.* FROM propiedades p WHERE p.constructora_id = %s {extra}
        ORDER BY p.activa DESC, p.titulo
    """, params)


def _tarjeta(p: Dict[str, Any]) -> Dict[str, Any]:
    f = cs._ficha_desde_propiedad(p)
    return {
        "id": p["id"], "codigo": p.get("codigo_propiedad"), "share_slug": p.get("codigo_propiedad") or str(p["id"]),
        "titulo": p.get("titulo"), "tipo": p.get("tipo_propiedad"), "ciudad": p.get("ciudad"), "zona": p.get("zona"),
        "precio": int(p["precio"]) if p.get("precio") else None, "area": f.get("area_m2"),
        "habitaciones": p.get("habitaciones"), "banos": p.get("banos"), "parqueaderos": p.get("parqueaderos"),
        "imagen": f.get("imagen"), "activa": bool(p.get("activa")),
        # El cargue pone el precio «desde» del proyecto; el de cada tipología lo pone la constructora.
        "precio_confirmado": "precio" in (p.get("campos_editados") or []),
    }


def _contar(ficha: Dict[str, Any], filas: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Cuántos pedidos le encajan (mismo umbral y misma deduplicación que el detalle)."""
    r = cs.buscar_compradores(None, ficha, filas=filas, limit=0)
    return {"pedidos": r["total_found"], "perfectos": r["conteos"]["perfecto"],
            "recientes": r["conteos"]["recientes"], "mejor": r["conteos"]["mejor"]}


def inventario(user_id: int, refrescar: bool = False) -> Dict[str, Any]:
    with get_db() as db:
        c = _exigir(db.cursor, user_id)
        cid = c["id"]
        with _lock:
            hit = _cache.get(cid)
        if hit and not refrescar and time.time() - hit[0] < CACHE_SEGUNDOS:
            return {**hit[1], "constructora": c}
        props = _inmuebles(db.cursor, cid)
        filas = _pedidos(db.cursor) if props else []
    items = []
    for p in props:
        t = _tarjeta(p)
        t.update(_contar(cs._ficha_desde_propiedad(p), filas) if p.get("activa") else
                 {"pedidos": 0, "perfectos": 0, "recientes": 0, "mejor": None})
        items.append(t)
    items.sort(key=lambda x: (not x["activa"], -(x["mejor"] or 0), -x["pedidos"]))
    out = {"inmuebles": items, "pedidos_vigentes": len(filas),
           "resumen": {"inmuebles": len(items), "con_pedidos": sum(1 for x in items if x["pedidos"]),
                       "pedidos": sum(x["pedidos"] for x in items)},
           "calculado": time.time()}
    with _lock:
        _cache[cid] = (time.time(), out)
    return {**out, "constructora": c}


PRECIO_MIN, PRECIO_MAX = 20_000_000, 50_000_000_000


def poner_precio(user_id: int, prop_id: int, precio: Any) -> Dict[str, Any]:
    """La constructora pone el precio de una tipología (el cargue trae el «desde» del proyecto)."""
    try:
        precio = int(float(precio))
    except (TypeError, ValueError):
        raise ConstructoraError("precio_invalido", "Escribe el precio en pesos, por ejemplo 480.000.000.")
    if not PRECIO_MIN <= precio <= PRECIO_MAX:
        raise ConstructoraError("precio_invalido", "Escribe el precio completo en pesos, por ejemplo 480.000.000.")
    from src.services.textutils import format_cop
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
    return {"id": prop_id, "precio": precio, "precio_confirmado": True}


def inmueble(user_id: int, prop_id: int, limit: int = 60) -> Dict[str, Any]:
    """El inmueble y los pedidos que le encajan, con el contacto de quien los publicó."""
    with get_db() as db:
        cur = db.cursor
        c = _exigir(cur, user_id)
        props = _inmuebles(cur, c["id"], prop_id)
        if not props:
            raise ConstructoraError("no_encontrado", "Ese inmueble no es de tu inventario.", 404)
        p = props[0]
        ficha = cs._ficha_desde_propiedad(p)
        r = cs.buscar_compradores(cur, ficha, limit=limit)
        ids = [x["pedido_id"] for x in r["compradores"]]
        contactos = {f["id"]: f for f in fetch_all(cur, f"""
            SELECT p.id, p.agente_telefono, p.agente_nombre, p.texto_pedido, p.canal,
                   {cs._SQL_DESBLOQUEABLE} AS desbloqueable
            FROM pedidos p WHERE p.id = ANY(%s)
        """, (ids,))} if ids else {}

    from src.services.suscripcion_service import _limpiar_texto_captador, contacto_usable
    pedidos = []
    for x in r["compradores"]:
        f = contactos.get(x["pedido_id"]) or {}
        tel10 = contacto_usable(f.get("agente_telefono")) if f.get("desbloqueable") else None
        pedidos.append({
            **{k: x.get(k) for k in ("pedido_id", "busca", "score", "nivel", "dias", "hace", "porque", "opcion",
                                     "encaje", "etiquetas", "presupuesto_legible", "fecha")},
            "mensaje": redact_phones(f.get("texto_pedido") or "", cut_signatures=True) if tel10 else None,
            "contacto": {"nombre": _limpiar_texto_captador(f.get("agente_nombre")) or None, "telefono": f"+57{tel10}"}
            if tel10 else None,
            "sin_contacto": None if tel10 else (
                "Pidió no ser contactado" if contacto_usable(f.get("agente_telefono")) else "Sin un celular válido"),
        })
    return {"constructora": c, "inmueble": {**_tarjeta(p), "descripcion": p.get("descripcion")},
            "pedidos": pedidos, "total": r["total_found"], "conteos": r["conteos"]}
