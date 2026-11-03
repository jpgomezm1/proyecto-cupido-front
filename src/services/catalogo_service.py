"""
Catálogo del agente para sus clientes (beta 3-nov-2026: «¿cómo le muestro todo al cliente sin que
se me vaya con otro agente?»). `getfynder.com/a/<slug>/catalogo`: todo el inventario con la marca
y el WhatsApp del agente, sin el contacto de nadie más ni el link del portal de origen.

- Una publicación por inmueble (los grupos de duplicados_service): el cliente no ve el mismo
  apartamento cuatro veces a precios distintos.
- Sin los inmuebles de la lista negra del agente (colegas_service).
- Cada inmueble abre la ficha compartida de siempre con `?a=<agente>`: el contacto es el del agente.
La dirección es la misma `pagina_slug` del valorador (`/a/<slug>`).
"""
from typing import Any, Dict, Optional

from src.services.db import fetch_all, fetch_one, get_db, scalar

POR_PAGINA = 24
TIPOS = {"apartamento", "apartaestudio", "casa", "casa_campestre", "finca", "lote", "local", "oficina", "bodega"}


class CatalogoError(Exception):
    pass


def _agente(cur, slug: str) -> Dict[str, Any]:
    u = fetch_one(cur, """
        SELECT id, nombre, marca_nombre, logo_url, foto_url, pagina_slug, telefono FROM chat_users
        WHERE LOWER(pagina_slug) = %s AND activo AND telefono_verificado""", ((slug or "").lower(),))
    if not u:
        raise CatalogoError("Este catálogo no existe o ya no está publicado.")
    return u


def _num(v: Any) -> Optional[int]:
    try:
        n = int(float(str(v).replace(".", "").replace(",", "")))
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


def listar(slug: str, filtros: Dict[str, Any]) -> Dict[str, Any]:
    from src.services import colegas_service
    pagina = max(1, min(_num(filtros.get("pagina")) or 1, 200))
    with get_db() as db:
        cur = db.cursor
        u = _agente(cur, slug)
        cond = ["p.activa", "NOT p.es_prueba", "p.precio >= 30000000",
                "COALESCE(f.negocio, lower(p.tipo_negocio), 'venta') <> 'arriendo'"]
        params: list = []
        q = (filtros.get("q") or "").strip()[:60]
        if q:
            cond.append("(COALESCE(f.barrio, p.zona, '') ILIKE %s OR COALESCE(f.ciudad, p.ciudad, '') ILIKE %s OR p.titulo ILIKE %s)")
            params += [f"%{q}%"] * 3
        tipo = (filtros.get("tipo") or "").strip().lower()
        if tipo in TIPOS:
            cond.append("f.tipo = %s")
            params.append(tipo)
        if _num(filtros.get("precio_max")):
            cond.append("p.precio <= %s")
            params.append(_num(filtros["precio_max"]))
        if _num(filtros.get("precio_min")):
            cond.append("p.precio >= %s")
            params.append(_num(filtros["precio_min"]))
        if _num(filtros.get("habitaciones")):
            cond.append("COALESCE(p.habitaciones, f.habitaciones) >= %s")
            params.append(_num(filtros["habitaciones"]))
        cond_neg, params_neg = colegas_service.filtro_sql(("p.agente_captador_telefono", "p.telefono"), u["id"])
        if cond_neg:
            cond.append(cond_neg)
            params += params_neg
        base = f"""
            SELECT DISTINCT ON (COALESCE(h.grupo, p.id))
                   p.id, p.titulo, p.precio, p.imagen_principal, p.fecha_creacion,
                   COALESCE(f.tipo, lower(p.tipo_propiedad)) AS tipo,
                   COALESCE(f.ciudad, p.ciudad) AS ciudad, COALESCE(f.barrio, p.zona) AS barrio,
                   COALESCE(p.habitaciones, f.habitaciones) AS habitaciones,
                   COALESCE(p.banos, f.banos) AS banos,
                   COALESCE(p.area_construida, f.area_m2) AS area
            FROM propiedades p
            LEFT JOIN propiedades_ficha f ON f.propiedad_id = p.id
            LEFT JOIN propiedades_huella h ON h.propiedad_id = p.id
            WHERE {' AND '.join(cond)}
            ORDER BY COALESCE(h.grupo, p.id), p.precio"""
        total = scalar(cur, f"SELECT COUNT(*) FROM ({base}) t", params) or 0
        filas = fetch_all(cur, f"""SELECT * FROM ({base}) t ORDER BY t.fecha_creacion DESC
                                   LIMIT %s OFFSET %s""", params + [POR_PAGINA, (pagina - 1) * POR_PAGINA])
    return {
        "agente": {"id": u["id"], "nombre": u["nombre"], "marca_nombre": u.get("marca_nombre"),
                   "logo_url": u.get("logo_url"), "foto_url": u.get("foto_url"), "slug": u["pagina_slug"],
                   "whatsapp": "".join(ch for ch in (u.get("telefono") or "") if ch.isdigit())[-10:]},
        "items": [{**{k: f[k] for k in ("id", "titulo", "precio", "tipo", "ciudad", "barrio", "habitaciones", "banos")},
                   "area": float(f["area"]) if f["area"] else None, "imagen": f["imagen_principal"]} for f in filas],
        "total": int(total), "pagina": pagina, "por_pagina": POR_PAGINA,
    }


def mi_catalogo(user_id: int) -> Dict[str, Any]:
    """El link del catálogo del agente. Pide el celular verificado (el contacto del catálogo es ese)."""
    from src.services.valorador_service import _asignar_slug
    with get_db() as db:
        cur = db.cursor
        u = fetch_one(cur, "SELECT nombre, pagina_slug, telefono_verificado FROM chat_users WHERE id = %s", (user_id,))
        if not u or not u["telefono_verificado"]:
            return {"slug": None, "motivo": "Verifica tu celular: el catálogo muestra tu WhatsApp."}
        slug = u.get("pagina_slug") or _asignar_slug(cur, user_id, u.get("nombre"))
        db.conn.commit()
    return {"slug": slug, "motivo": None}
