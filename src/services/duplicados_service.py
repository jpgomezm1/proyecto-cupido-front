"""
El mismo inmueble publicado por varios agentes (migración 076).

Señal: la foto de portada. Cuando varios agentes publican el mismo inmueble casi siempre usan las
fotos del dueño, así que la huella (dHash 16x16) de la portada coincide aunque la imagen se haya
vuelto a subir y comprimir. Solo la huella da falsos positivos (fachadas o logos parecidos), por
eso además se exige la misma ciudad, área ±3 % y, si ambas la tienen, el mismo número de alcobas.
Calibrado el 3-nov-2026 con 1.200 apartamentos de Envigado y Sabaneta: ≤ 16 bits + área + ciudad
dio solo pares reales.

- `calcular_huellas`: portadas sin huella (o que cambiaron). Lo corre el worker cada 30 min.
- `agrupar`: arma los grupos (union-find) y guarda `grupo` = id más bajo del grupo.
- `grupos_de(ids)` / `otras_publicaciones(id)`: para la búsqueda y la ficha.
- `alertas_de_precio(telefono_10)`: inmuebles del agente que otro publica más barato.
"""
import io
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Iterable, List, Optional

import requests

from src.services.db import fetch_all, get_db

LADO = 16                  # dHash LADO x LADO = 256 bits
MAX_BITS = 16              # diferencia máxima entre huellas del mismo inmueble
AREA_TOL = 0.03            # ±3 %
HUELLA_GENERICA = 8        # si una huella exacta se repite en más inmuebles, es un logo o una foto genérica


def huella(url: str, timeout: int = 15) -> Optional[str]:
    """dHash de la imagen en hex (64 caracteres), o None si no se pudo leer."""
    from PIL import Image
    try:
        r = requests.get(url, timeout=timeout, headers={"User-Agent": "Mozilla/5.0 (Fynder; huellas)"})
        if not r.ok or not r.content:
            return None
        im = Image.open(io.BytesIO(r.content)).convert("L").resize((LADO + 1, LADO))
        px = list(im.tobytes())
        bits = 0
        for i in range(LADO * LADO):
            fila, col = divmod(i, LADO)
            if px[fila * (LADO + 1) + col] > px[fila * (LADO + 1) + col + 1]:
                bits |= 1 << i
        return f"{bits:064x}"
    except Exception:  # noqa: BLE001  (imagen rota, timeout, formato raro)
        return None


def distancia(a: str, b: str) -> int:
    return (int(a, 16) ^ int(b, 16)).bit_count()


def calcular_huellas(limite: int = 400, hilos: int = 8) -> Dict[str, int]:
    """Huella de las portadas activas que no la tienen o cambiaron de foto."""
    with get_db() as db:
        pendientes = fetch_all(db.cursor, """
            SELECT p.id, p.imagen_principal AS imagen FROM propiedades p
            LEFT JOIN propiedades_huella h ON h.propiedad_id = p.id
            WHERE p.activa AND NOT p.es_prueba AND p.imagen_principal LIKE 'http%%'
              AND (h.propiedad_id IS NULL OR h.imagen <> p.imagen_principal)
            ORDER BY p.fecha_creacion DESC LIMIT %s""", (limite,))
    if not pendientes:
        return {"calculadas": 0, "sin_imagen": 0}
    with ThreadPoolExecutor(hilos) as pool:
        hs = list(pool.map(lambda p: huella(p["imagen"]), pendientes))
    with get_db() as db:
        for p, h in zip(pendientes, hs):
            db.cursor.execute("""
                INSERT INTO propiedades_huella (propiedad_id, imagen, dhash, calculada_at) VALUES (%s, %s, %s, NOW())
                ON CONFLICT (propiedad_id) DO UPDATE SET imagen = EXCLUDED.imagen, dhash = EXCLUDED.dhash,
                                                         calculada_at = NOW()""", (p["id"], p["imagen"], h))
        db.conn.commit()
    return {"calculadas": sum(1 for h in hs if h), "sin_imagen": sum(1 for h in hs if not h)}


def _grupos(filas: List[Dict[str, Any]]) -> Dict[int, int]:
    """id -> id más bajo de su grupo, solo para los que tienen gemelos. Puro (testeable)."""
    from collections import Counter, defaultdict
    repetidas = {h for h, n in Counter(f["dhash"] for f in filas).items() if n > HUELLA_GENERICA}
    padre: Dict[int, int] = {}

    def raiz(x: int) -> int:
        while padre.get(x, x) != x:
            padre[x] = padre.get(padre[x], padre[x])
            x = padre[x]
        return x

    por_ciudad: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for f in filas:
        if f["dhash"] and f["dhash"] not in repetidas and f.get("area") and f.get("ciudad"):
            por_ciudad[f["ciudad"]].append(f)
    for lista in por_ciudad.values():
        lista.sort(key=lambda f: f["area"])
        for i, a in enumerate(lista):
            for b in lista[i + 1:]:
                if b["area"] > a["area"] * (1 + AREA_TOL):
                    break
                if a.get("hab") and b.get("hab") and a["hab"] != b["hab"]:
                    continue
                if distancia(a["dhash"], b["dhash"]) <= MAX_BITS:
                    ra, rb = raiz(a["id"]), raiz(b["id"])
                    if ra != rb:
                        padre[max(ra, rb)] = min(ra, rb)
    miembros: Dict[int, List[int]] = defaultdict(list)
    for x in list(padre):
        miembros[raiz(x)].append(x)
    out: Dict[int, int] = {}
    for r, xs in miembros.items():
        grupo = set(xs) | {r}
        if len(grupo) > 1:
            for x in grupo:
                out[x] = min(grupo)
    return out


def agrupar() -> Dict[str, int]:
    """Recalcula los grupos de todos los activos con huella."""
    with get_db() as db:
        cur = db.cursor
        filas = fetch_all(cur, """
            SELECT h.propiedad_id AS id, h.dhash, h.grupo,
                   lower(COALESCE(f.ciudad, p.ciudad)) AS ciudad,
                   COALESCE(p.area_construida, f.area_m2)::float AS area,
                   COALESCE(p.habitaciones, f.habitaciones) AS hab
            FROM propiedades_huella h
            JOIN propiedades p ON p.id = h.propiedad_id AND p.activa
            LEFT JOIN propiedades_ficha f ON f.propiedad_id = p.id
            WHERE h.dhash IS NOT NULL""")
        nuevo = _grupos(filas)
        cambios = [(nuevo.get(f["id"]), f["id"]) for f in filas if nuevo.get(f["id"]) != f["grupo"]]
        for g, pid in cambios:
            cur.execute("UPDATE propiedades_huella SET grupo = %s WHERE propiedad_id = %s", (g, pid))
        # Los inactivos salen de sus grupos.
        cur.execute("""UPDATE propiedades_huella h SET grupo = NULL FROM propiedades p
                       WHERE p.id = h.propiedad_id AND NOT p.activa AND h.grupo IS NOT NULL""")
        db.conn.commit()
    return {"en_grupo": len(nuevo), "grupos": len(set(nuevo.values())), "cambios": len(cambios)}


def trabajar() -> Dict[str, Any]:
    """Lo que corre el worker: huellas nuevas y luego los grupos."""
    return {**calcular_huellas(), **agrupar()}


# ---------------------------------------------------------------------------
# Lectura
# ---------------------------------------------------------------------------

def grupos_de(ids: Iterable[int]) -> Dict[int, Dict[str, Any]]:
    """Para la búsqueda: {id: {grupo, n, precio_min}} de los que tienen gemelos activos."""
    ids = [int(i) for i in ids]
    if not ids:
        return {}
    try:
        with get_db() as db:
            filas = fetch_all(db.cursor, """
                SELECT h.propiedad_id AS id, h.grupo,
                       COUNT(*) OVER (PARTITION BY h.grupo) AS n,
                       MIN(p.precio) OVER (PARTITION BY h.grupo) AS precio_min
                FROM propiedades_huella h JOIN propiedades p ON p.id = h.propiedad_id AND p.activa
                WHERE h.grupo IN (SELECT grupo FROM propiedades_huella WHERE propiedad_id = ANY(%s) AND grupo IS NOT NULL)""",
                               (ids,))
    except Exception:  # noqa: BLE001  (sin la tabla o con un error, la búsqueda sigue igual)
        return {}
    pedidos = set(ids)
    return {f["id"]: {"grupo": f["grupo"], "n": int(f["n"]), "precio_min": f["precio_min"]}
            for f in filas if f["id"] in pedidos and f["n"] > 1}


def otras_publicaciones(propiedad_id: int) -> List[Dict[str, Any]]:
    """Las otras publicaciones activas del mismo inmueble (sin contacto: solo id y precio)."""
    try:
        with get_db() as db:
            return fetch_all(db.cursor, """
                SELECT p.id, p.precio, p.titulo, p.fuente
                FROM propiedades_huella h
                JOIN propiedades_huella yo ON yo.propiedad_id = %s AND yo.grupo IS NOT NULL AND h.grupo = yo.grupo
                JOIN propiedades p ON p.id = h.propiedad_id AND p.activa
                WHERE h.propiedad_id <> %s
                ORDER BY p.precio""", (propiedad_id, propiedad_id))
    except Exception:  # noqa: BLE001
        return []


def alertas_de_precio(telefono_10: str) -> List[Dict[str, Any]]:
    """Inmuebles del agente que otro agente publica más barato: {id, mi_precio, otro_precio, otro_id}."""
    if not telefono_10:
        return []
    try:
        with get_db() as db:
            return fetch_all(db.cursor, """
                WITH mios AS (
                    SELECT p.id, p.precio, h.grupo FROM propiedades p
                    JOIN propiedades_huella h ON h.propiedad_id = p.id AND h.grupo IS NOT NULL
                    WHERE p.activa AND RIGHT(REGEXP_REPLACE(COALESCE(p.agente_captador_telefono, ''), '[^0-9]', '', 'g'), 10) = %s)
                SELECT DISTINCT ON (m.id) m.id, m.precio AS mi_precio, o.id AS otro_id, o.precio AS otro_precio
                FROM mios m
                JOIN propiedades_huella h ON h.grupo = m.grupo AND h.propiedad_id <> m.id
                JOIN propiedades o ON o.id = h.propiedad_id AND o.activa
                WHERE o.precio < m.precio
                  AND RIGHT(REGEXP_REPLACE(COALESCE(o.agente_captador_telefono, ''), '[^0-9]', '', 'g'), 10) <> %s
                ORDER BY m.id, o.precio""", (telefono_10, telefono_10))
    except Exception:  # noqa: BLE001
        return []
