"""
Búsqueda inversa: dado un INMUEBLE, qué PEDIDOS de compradores encajan mejor.

1. `resolver_inmueble(entrada)` entiende lo que pegó el agente: un link de
   Wasi/Lobbie (se lee con el scraper, sin guardarlo), un link o código de
   Fynder, o una descripción en texto (Claude la vuelve ficha).
2. `puntuar(ficha, criterios)` compara la ficha con los criterios estructurados
   de un pedido (pedidos.criterios, ver pedidos_ia) y devuelve un puntaje 0-100
   con razones legibles (✓ zona, ✗ pide balcón...). Algunas cosas descartan:
   otro tipo de inmueble, venta vs arriendo, zona excluida, muy por encima del
   presupuesto, algo que el comprador "no acepta".
3. `buscar_compradores(ficha)` puntúa los pedidos recientes y devuelve los
   mejores, con `desbloqueable` (mismas reglas que el cobro) y sin contactos.

Sin Flask: lo usan la API (Findy) y el MCP (find_buyers_for_property).
"""
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from src.services.db import get_db, fetch_all
from src.services.redact import redact_phones
from src.services.textutils import format_cop, strip_accents

DIAS_PEDIDOS = 120          # ventana de pedidos que se consideran (= vigencia de desbloqueo)
SQL_ES_PEDIDO = "COALESCE(p.criterios->>'es_pedido', 'true') <> 'false'"   # la IA dijo que sí es un pedido
PUNTAJE_MINIMO = 70          # semana 1: con 60 salían 250+ «pedidos que encajan» y nada sobresalía

# ---------------------------------------------------------------------------
# Normalización
# ---------------------------------------------------------------------------

_RUIDO = {"el", "la", "los", "las", "de", "del", "sector", "barrio", "zona", "san", "santa"}


def _norm(s: Optional[str]) -> str:
    return re.sub(r"\s+", " ", strip_accents(s or "").lower()).strip()


def _tokens(s: Optional[str]) -> set:
    return {t for t in re.findall(r"[a-z0-9]+", _norm(s)) if t not in _RUIDO and len(t) > 2}


def _misma_zona(a: Optional[str], b: Optional[str]) -> bool:
    """'El Poblado' ~ 'poblado'; 'Loma de las Brujas' ~ 'Las Brujas'; 'Laureles Estadio' ~ 'Laureles'."""
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return False
    if na in nb or nb in na:
        return True
    ta, tb = _tokens(a), _tokens(b)
    return bool(ta and tb and (ta <= tb or tb <= ta))


_FAMILIA_TIPO = {
    "apartamento": "apto", "apartaestudio": "apto", "penthouse": "apto", "duplex": "apto",
    "casa": "casa", "casa campestre": "campestre", "finca": "campestre",
    "lote": "lote", "local": "comercial", "oficina": "comercial", "consultorio": "comercial", "bodega": "bodega",
}


def _familia(tipo: Optional[str]) -> Optional[str]:
    t = _norm(tipo)
    if not t:
        return None
    for clave, fam in _FAMILIA_TIPO.items():
        if clave in t:
            return fam
    if "apto" in t or "aparta" in t or "estudio" in t or "departamento" in t:   # «Departamento» = Pulppo/Tu360
        return "apto"
    return t


# ---------------------------------------------------------------------------
# 1 · Resolver el inmueble
# ---------------------------------------------------------------------------

_URL = re.compile(r"https?://[^\s<>\"']+", re.I)
_CODIGO = re.compile(r"(?:c[oó]d(?:igo)?\.?|#|ref\.?)\s*:?\s*([A-Za-z0-9-]{3,})", re.I)
_DOMINIOS_FYNDER = ("getfynder.com", "fyndercol.netlify.app", "fynder")


def es_entrada_de_inmueble(texto: str) -> bool:
    """¿El mensaje trae un link? (los links siempre son 'tengo este inmueble')."""
    return bool(_URL.search(texto or ""))


def _primera_imagen(urls) -> Optional[str]:
    if isinstance(urls, list):
        return urls[0] if urls else None
    if isinstance(urls, str) and urls.strip():
        return re.split(r"[,\s|]+", urls.strip())[0] or None
    return None


def _ficha_desde_propiedad(p: Dict[str, Any], origen: str = "fynder") -> Dict[str, Any]:
    amen = []
    for campo in ("amenidades_internas", "amenidades_externas"):
        v = p.get(campo)
        if isinstance(v, str):
            amen += [x.strip().lower() for x in re.split(r"[,;|]", v) if x.strip()]
        elif isinstance(v, list):
            amen += [str(x).strip().lower() for x in v if x]
    return {
        "origen": origen,
        "id": p.get("id"),
        "share_slug": p.get("slug") or (str(p["id"]) if p.get("id") else None),
        "titulo": p.get("titulo"),
        "tipo": p.get("tipo_propiedad"),
        "negocio": _norm(p.get("tipo_negocio")) or None,
        "ciudad": p.get("ciudad"),
        "zona": p.get("zona"),
        "precio": int(p["precio"]) if p.get("precio") else None,
        "habitaciones": p.get("habitaciones"),
        "banos": p.get("banos"),
        "parqueaderos": p.get("parqueaderos"),
        "area_m2": float(p["area_construida"]) if p.get("area_construida") else (
            float(p["area_m2"]) if p.get("area_m2") else None),
        "amenidades": amen,
        "ano": int(p["ano_construccion"]) if p.get("ano_construccion") else None,
        "texto": " ".join(str(p.get(k) or "") for k in ("titulo", "descripcion", "descripcion_ai")),
        "imagen": p.get("imagen_principal") or _primera_imagen(p.get("imagenes_urls")),
        "url_origen": p.get("url") or p.get("url_original"),
    }


def _desde_fynder(cur, ref: str) -> Optional[Dict[str, Any]]:
    from src.services.property_service import get_property
    ref = ref.strip().strip("/")
    candidatos = [ref]
    m = re.match(r"^(\d+)", ref)  # /compartir/8387626-apartamento-... -> 8387626
    if m:
        candidatos.append(m.group(1))
    from src.services.db import scalar
    for c in candidatos:
        p = get_property(cur, c)  # número -> id interno; texto -> código
        if p:
            return p
        if c.isdigit():  # los links y códigos que ven los agentes usan codigo_propiedad
            pid = scalar(cur, "SELECT id FROM propiedades WHERE codigo_propiedad = %s LIMIT 1", (c,))
            if pid:
                return get_property(cur, pid)
    return None


def _scrape(url: str) -> Tuple[Optional[Dict[str, Any]], str]:
    host = _norm(url)
    if "lobbie" in host:
        from src.scrapers.lobbie import LobbieScraper
        return LobbieScraper().extract_property_data(url), "lobbie"
    if "tu360" in host or "pulppo" in host:     # asesor.tu360inmobiliario-pulppo.com/property/…
        from src.scrapers.tu360 import Tu360Scraper
        datos = Tu360Scraper(verbose=False).extract_property_data(url)
        if datos and _norm(datos.get("tipo_propiedad")) == "departamento":
            datos["tipo_propiedad"] = "Apartamento"
        return datos, "tu360"
    from src.scrapers import portales
    otro = portales.portal_de(url)
    if otro:                                    # CRM Red, MLS/Xposure
        return portales.extraer(otro, portales.limpiar_url(otro, url)), otro
    from src.scrapers.wasi import WasiScraper  # Wasi también vive en dominios propios de las agencias
    return WasiScraper().extract_property_data(portales.wasi_canonico(url) or url), "wasi"


def resolver_inmueble(cur, entrada: str, previa: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Devuelve {"ficha": {...}} o {"error_type": ..., "mensaje_error": ...}.
    `previa`: la ficha del mensaje anterior de la conversación, para ajustes («¿y si lo bajo a 590?»).
    error_type: propiedad_no_encontrada | link_no_soportado | datos_insuficientes | ai_unavailable
    """
    entrada = (entrada or "").strip()
    url = _URL.search(entrada)

    if url:
        enlace = url.group(0).rstrip(").,;")
        if any(d in enlace.lower() for d in _DOMINIOS_FYNDER):
            ruta = re.sub(r"^https?://[^/]+", "", enlace).split("?")[0]
            ref = ruta.rstrip("/").split("/")[-1]
            p = _desde_fynder(cur, ref)
            if not p:
                return {"error_type": "propiedad_no_encontrada",
                        "mensaje_error": "No encontré ese inmueble en Fynder. Revisa que el link esté completo."}
            return {"ficha": _ficha_desde_propiedad(p, "fynder")}
        try:
            datos, origen = _scrape(enlace)
        except Exception as e:  # noqa: BLE001
            print(f"[COMPRADORES] scraper falló para {enlace}: {type(e).__name__}: {str(e)[:160]}")
            datos, origen = None, "wasi"
        if not datos or not (datos.get("precio") or datos.get("zona") or datos.get("ciudad")):
            return {"error_type": "link_no_soportado",
                    "mensaje_error": "No pude leer ese link. Por ahora leo links de Wasi, Lobbie, Tu360, "
                                     "CRM Red y la MLS de la Lonja; "
                                     "también puedes describirme el inmueble."}
        ficha = _ficha_desde_propiedad({**datos, "url": enlace}, origen)
        ficha["url_origen"] = enlace
        return {"ficha": ficha}

    # Código de Fynder ("código 4521", "#4521") o solo el número
    cod = _CODIGO.search(entrada)
    solo = entrada if re.fullmatch(r"[A-Za-z0-9-]{3,20}", entrada) and any(ch.isdigit() for ch in entrada) else None
    if cod or solo:
        p = _desde_fynder(cur, (cod.group(1) if cod else solo))
        if p:
            return {"ficha": _ficha_desde_propiedad(p, "fynder")}
        if solo:
            return {"error_type": "propiedad_no_encontrada",
                    "mensaje_error": f"No encontré el código {solo} en Fynder."}

    # Descripción en texto -> ficha con IA
    try:
        from src.services.pedidos_ia import ficha_desde_texto
        f = ficha_desde_texto(entrada, previa)
    except Exception as e:  # noqa: BLE001
        print(f"[COMPRADORES] ficha_desde_texto falló: {type(e).__name__}: {str(e)[:160]}")
        return {"error_type": "ai_unavailable", "mensaje_error": None}
    if not (f.get("precio") or f.get("zona") or f.get("ciudad")):
        return {"error_type": "datos_insuficientes",
                "mensaje_error": ("Para buscarle compradores pégame el link de tu inmueble (Wasi, Lobbie o Fynder) o su código, "
                                  "o cuéntamelo así: «apto en Envigado, 3 habitaciones, 450 millones». "
                                  "Si aún no está publicado, súbelo en Mis inmuebles › Publicar y la red lo ve.")}
    if previa and f.get("zona") == previa.get("zona") and f.get("tipo") == previa.get("tipo"):
        # El mismo inmueble ajustado: conserva de dónde vino (link, foto) y suma el texto nuevo.
        return {"ficha": {**previa, **{k: f.get(k) for k in (
            "tipo", "negocio", "ciudad", "zona", "precio", "habitaciones", "banos", "parqueaderos", "area_m2")},
            "amenidades": [a.lower() for a in (f.get("amenidades") or previa.get("amenidades") or [])],
            "texto": f"{previa.get('texto') or ''} {entrada}".strip()}}
    return {"ficha": {
        "origen": "texto", "id": None, "share_slug": None, "titulo": None,
        "tipo": f.get("tipo"), "negocio": f.get("negocio"), "ciudad": f.get("ciudad"), "zona": f.get("zona"),
        "precio": f.get("precio"), "habitaciones": f.get("habitaciones"), "banos": f.get("banos"),
        "parqueaderos": f.get("parqueaderos"), "area_m2": f.get("area_m2"),
        "amenidades": [a.lower() for a in (f.get("amenidades") or [])], "texto": entrada,
        "imagen": None, "url_origen": None,
    }}


def ficha_publica(ficha: Dict[str, Any]) -> Dict[str, Any]:
    """Lo que se devuelve al frontend (sin el texto crudo)."""
    pub = {k: ficha.get(k) for k in ("origen", "id", "share_slug", "titulo", "tipo", "negocio", "ciudad",
                                       "zona", "precio", "habitaciones", "banos", "parqueaderos",
                                       "area_m2", "imagen", "url_origen")}
    pub["precio_legible"] = format_cop(ficha["precio"]) if ficha.get("precio") else None
    return pub


# ---------------------------------------------------------------------------
# 2 · Puntaje inmueble <-> pedido
# ---------------------------------------------------------------------------

def _tiene(ficha: Dict[str, Any], requisito: str) -> Optional[bool]:
    """True si la ficha lo menciona; None si no hay cómo saberlo (por confirmar)."""
    r = _norm(requisito)
    if not r:
        return None
    pool = " ".join([_norm(a) for a in ficha.get("amenidades") or []] + [_norm(ficha.get("texto"))])
    if not pool.strip():
        return None
    raiz = r[:-1] if len(r) > 5 else r  # balcon/balcones
    return True if raiz in pool else None


_SINGULAR = {"habitaciones": "habitación", "baños": "baño", "parqueaderos": "parqueadero"}


def _lista(items: List[str], conj: str = "y", maximo: int = 3) -> str:
    """['Laureles', 'Nogal', 'Belén'] → 'Laureles, Nogal o Belén' (y «y 2 más» si se pasa)."""
    items = [str(i) for i in items if i]
    if len(items) > maximo:
        return ", ".join(items[:maximo]) + f" y {len(items) - maximo} más"
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + f" {conj} {items[-1]}" if items else ""


def resumen_pedido(c: Dict[str, Any], presupuesto: Optional[float] = None) -> str:
    """Lo que busca el comprador, normalizado desde sus criterios (nunca el texto del grupo:
    trae nombres y firmas). «Apartamento en Laureles, Nogal o Belén · 3+ hab · hasta $600 M».
    Semana 1: sin habitaciones ni presupuesto el agente tenía que preguntarlos uno por uno."""
    tipos = _lista([t.capitalize() for t in c.get("tipos") or []], "o") or "Inmueble"
    # Los municipios que el pedido nombró también son lugar («Suramericana, Envigado o Sabaneta»); antes
    # solo salía el barrio y parecía que no encajaba con un inmueble de Sabaneta.
    zonas = list(c.get("zonas") or [])
    extra = [m for m in _municipios_pedidos(c) if not any(_misma_zona(m, z) for z in zonas)]
    lugar = _lista(zonas + extra or c.get("ciudades") or [], "o", 4)
    partes = [f"{tipos} en {lugar}" if lugar else tipos]
    if c.get("habitaciones_min"):
        partes.append(f"{c['habitaciones_min']}+ hab")
    if c.get("area_min") and c.get("area_max") and int(c["area_min"]) == int(c["area_max"]):
        partes.append(f"{int(c['area_min'])} m²")          # «desde 115 · hasta 115» → «115 m²»
        c = {**c, "area_max": None}
    elif c.get("area_min"):
        partes.append(f"desde {int(c['area_min'])} m²")
    pmax = c.get("presupuesto_max") or presupuesto
    if pmax:
        pmin = c.get("presupuesto_min")
        partes.append(f"{_millones(pmin)} a {_millones(pmax)}" if pmin and float(pmin) < float(pmax)
                      else f"hasta {_millones(pmax)}")
    return " · ".join(partes + requisitos_pedido(c))


_ESTADOS = {"nuevo": "nuevo", "remodelado": "remodelado", "para_remodelar": "para remodelar", "sobre_planos": "sobre planos",
            "usado": "usado"}


def _caract(x: Any) -> str:
    """«cuarto_servicio» → «cuarto de servicio» (las etiquetas del buscador)."""
    from src.services.busqueda import _ETIQUETAS_CARACT
    return str(_ETIQUETAS_CARACT.get(str(x), str(x).replace("_", " "))).lower()


def requisitos_pedido(c: Dict[str, Any], tope: int = 5) -> List[str]:
    """Lo que el pedido exige además de lo básico, desde sus criterios (nunca el texto del grupo).
    Feedback 12-nov: un agente gastó una llave en un pedido que pedía «máximo 5 años» y su edificio era
    más viejo; ese dato estaba en los criterios pero no se mostraba antes de abrir el contacto."""
    out: List[str] = []
    if c.get("antiguedad_max_anios"):
        n = int(c["antiguedad_max_anios"])
        out.append(f"máx. {n} {'año' if n == 1 else 'años'} de construido")
    est = [_ESTADOS.get(e, str(e).replace("_", " ")) for e in c.get("estados") or []]
    if est:
        out.append(_lista(est, "o"))
    if c.get("area_max"):
        out.append(f"hasta {int(c['area_max'])} m²")
    if c.get("banos_min"):
        out.append(f"{c['banos_min']}+ baños")
    if c.get("parqueaderos_min"):
        out.append(f"{c['parqueaderos_min']}+ parq.")
    if c.get("piso_min"):
        out.append(f"desde piso {c['piso_min']}")
    if c.get("piso_max"):
        out.append(f"hasta piso {c['piso_max']}")
    oblig = c.get("exigencias") or c.get("obligatorias") or []
    if oblig:
        # «con renta» ya trae el «con»: no repetirlo («con con renta», 15-nov-2026).
        items = [re.sub(r"^con\s+", "", _caract(x)) for x in oblig]
        out.append("con " + _lista(items, "y", 3))
    exc = c.get("excluye") or []
    if exc:
        out.append("sin " + _lista([_caract(x) for x in exc], "ni", 2))
    if c.get("zonas_excluidas"):
        out.append("no en " + _lista(c["zonas_excluidas"], "ni", 2))
    return out[:tope]


def _municipios_pedidos(c: Dict[str, Any]) -> List[str]:
    """Municipios que el pedido nombra como lugar (v2: nivel municipio o región)."""
    if c.get("_v") != 2:
        return []
    from src.services.pedidos_ia import _municipios_de_region
    out: List[str] = []
    for u in c.get("ubicaciones") or []:
        if isinstance(u, dict) and u.get("nivel") == "municipio" and u.get("nombre"):
            out.append(u["nombre"])
        elif isinstance(u, dict) and u.get("nivel") == "region":
            out += _municipios_de_region(u.get("nombre"))
    return list(dict.fromkeys(out))


def puntuar(ficha: Dict[str, Any], c: Dict[str, Any]) -> Tuple[int, List[Dict[str, Any]], bool]:
    """Devuelve (puntaje 0-100, razones, descartado)."""
    razones: List[Dict[str, Any]] = []
    puntos = 0.0
    posibles = 0.0
    duros: List[str] = []   # mínimos claramente incumplidos: el puntaje no pasa de 74

    def razon(criterio, ok, texto):
        razones.append({"criterio": criterio, "ok": ok, "texto": texto})

    # Venta vs arriendo
    neg_p, neg_f = c.get("negocio"), _norm(ficha.get("negocio"))
    if neg_p and neg_f and neg_p not in neg_f:
        return 0, [], True

    # Tipo (descarta si es de otra familia)
    tipos = c.get("tipos") or []
    fam_f = _familia(ficha.get("tipo"))
    if tipos and fam_f:
        if fam_f not in {_familia(t) for t in tipos}:
            return 0, [], True
        puntos += 10
        razon("tipo", True, _lista([t.capitalize() for t in tipos], "o"))
    posibles += 10

    # Exclusiones explícitas ("NO dúplex")
    for ex in c.get("excluye") or []:
        if _tiene(ficha, ex) or _norm(ex) in _norm(ficha.get("tipo")):
            return 0, [], True

    # Zona (30)
    zona_f, ciudad_f = ficha.get("zona"), ficha.get("ciudad")
    for z in c.get("zonas_excluidas") or []:
        if _misma_zona(z, zona_f):
            return 0, [], True
    zonas, ciudades = c.get("zonas") or [], c.get("ciudades") or []
    # Versión 2: los municipios que el pedido nombró como lugar («Envigado, Sabaneta, El Poblado o Laureles»)
    # cuentan aunque también nombre barrios. Las «ciudades» de la v1 mezclan eso con el municipio de cada
    # barrio (Medellín por Laureles), así que solo valen cuando no hay barrios.
    munis = _municipios_pedidos(c)
    # Unidades puntuales («solo en Urbanity») también son un lugar (feedback de Luz, 3-dic-2026: para un
    # inmueble en Rionegro salían 3 pedidos que solo quieren Urbanity, en Medellín).
    unidades = [u["nombre"] for u in c.get("unidades") or []
                if isinstance(u, dict) and u.get("tipo") == "puntual" and u.get("nombre")]
    texto_f = _norm(" ".join(str(ficha.get(k) or "") for k in ("titulo", "texto", "zona")))
    en_unidad = next((u for u in unidades if _norm(u) and _norm(u) in texto_f), None)
    sin_lugar = False
    posibles += 30
    if en_unidad:
        puntos += 30
        razon("zona", True, f"En {en_unidad}")
    elif zonas and any(_misma_zona(z, zona_f) or _misma_zona(z, ciudad_f) for z in zonas):
        puntos += 30
        razon("zona", True, _lista(zonas + munis, "o", 4))
    elif munis and any(_misma_zona(m, ciudad_f) for m in munis):
        puntos += 26
        razon("zona", True, _lista(munis + zonas, "o", 4))
    elif not zonas and ciudades and any(_misma_zona(cc, ciudad_f) for cc in ciudades):
        # Solo pidió la ciudad: cumple, aunque menos preciso que un barrio
        puntos += 22
        razon("zona", True, _lista(ciudades, "o", 4))
    elif zonas or ciudades or munis:
        # Pidió barrios, municipios o una región y ninguno coincide (aunque sea la misma ciudad): no cumple
        razon("zona", False, _lista((zonas + munis) or ciudades, "o", 4))
    elif unidades:
        return 0, [], True            # solo quiere esas unidades y el inmueble no está en ninguna
    else:
        # No dice dónde: puede servir, pero va después de los que sí piden la zona.
        puntos += 12
        sin_lugar = True
        razon("zona", None, "No dice el sector")

    # Presupuesto (25)
    precio, pmax, pmin = ficha.get("precio"), c.get("presupuesto_max"), c.get("presupuesto_min")
    posibles += 25
    if precio and pmin and precio < pmin * 0.75:
        return 0, [], True            # busca desde un precio que este inmueble no alcanza
    if precio and pmax:
        if precio > pmax * 1.3:
            return 0, [], True
        # Muy por debajo de su presupuesto es otro segmento: quien busca hasta $1.700 M no compra uno de $365 M
        # (feedback Conaltura, 11-nov-2026).
        if precio < pmax * 0.5:
            return 0, [], True
        if precio < pmax * 0.65:
            puntos += 8
            razon("presupuesto", None, f"Muy por debajo de su presupuesto: hasta {format_cop(pmax)}")
        elif precio <= pmax * 1.05:
            puntos += 25
            razon("presupuesto", True, f"Hasta {format_cop(pmax)}")
        elif precio <= pmax * 1.15:
            puntos += 12
            razon("presupuesto", None, f"Un poco por encima: hasta {format_cop(pmax)}")
        else:
            razon("presupuesto", False, f"Hasta {format_cop(pmax)}")
    elif pmax:
        razon("presupuesto", None, f"Hasta {format_cop(pmax)}")
        puntos += 8
    else:
        puntos += 10

    # Habitaciones (12), baños (5), área (8), parqueaderos (5)
    def minimo(campo_p, campo_f, peso, etiqueta):
        nonlocal puntos, posibles
        criterio = campo_f  # habitaciones | banos | parqueaderos
        req, val = c.get(campo_p), ficha.get(campo_f)
        if not req:
            return
        posibles += peso
        if val is None:
            razon(criterio, None, f"Pide {req}+ {etiqueta}")
            puntos += peso * 0.4
        elif val >= req:
            puntos += peso
            razon(criterio, True, f"{req}+ {_SINGULAR.get(etiqueta, etiqueta) if req == 1 else etiqueta}")
        elif val == req - 1:
            puntos += peso * 0.3
            razon(criterio, False, f"Pide {req}+ {etiqueta}")
        else:
            razon(criterio, False, f"Pide {req}+ {etiqueta}")
            if criterio == "habitaciones":
                duros.append(criterio)

    minimo("habitaciones_min", "habitaciones", 12, "habitaciones")
    minimo("banos_min", "banos", 5, "baños")
    minimo("parqueaderos_min", "parqueaderos", 5, "parqueaderos")

    area, amin, amax = ficha.get("area_m2"), c.get("area_min"), c.get("area_max")
    pide_area = (f"{int(amin)}–{int(amax)} m²" if amin and amax else
                 f"Desde {int(amin)} m²" if amin else f"Hasta {int(amax or 0)} m²")
    if amin or amax:
        posibles += 8
        # Muy lejos de lo que pide es otro inmueble (15-nov: «desde 300 m²» salía 2.º para uno de 124 m²).
        if area is not None and ((amin and area < amin * 0.75) or (amax and area > amax * 1.35)):
            return 0, [], True
        if area is None:
            puntos += 3
            razon("area", None, pide_area)
        elif (not amin or area >= amin) and (not amax or area <= amax):
            puntos += 8
            razon("area", True, pide_area)
        elif (not amin or area >= amin * 0.92) and (not amax or area <= amax * 1.1):
            # Casi: suma, pero se lo decimos al agente (95 m² cuando pide desde 100)
            puntos += 5
            razon("area", None, f"{pide_area} (el tuyo: {int(area)} m²)")
        else:
            razon("area", False, pide_area)
            duros.append("area")

    # Exigencias (8)
    exig = c.get("exigencias") or []
    if exig:
        posibles += 8
        cumplidas = 0
        for e in exig[:5]:
            t = _tiene(ficha, e)
            if t:
                cumplidas += 1
            razon("exigencias", t, e)
        puntos += 8 * (cumplidas / min(len(exig), 5)) if exig else 0
    for ex in (c.get("excluye") or [])[:3]:
        razon("excluye", None, f"No {_caract(ex)}")
    if c.get("antiguedad_max_anios"):
        from datetime import date
        n = int(c["antiguedad_max_anios"])
        ano = ficha.get("ano")
        cumple = (date.today().year - int(ano)) <= n if ano else None
        razon("antiguedad", cumple, f"Máximo {n} años de construido")
        if cumple is False:
            duros.append("antiguedad")

    puntaje = int(round(100 * puntos / posibles)) if posibles else 0
    # Lo que el comprador pidió como mínimo y el inmueble no tiene (2+ habitaciones menos, el área fuera
    # de lo que pide, la antigüedad conocida y pasada) no puede quedar como «encaja bien» (≥ 75).
    if duros:
        puntaje = min(puntaje, 74)
    # La zona y el presupuesto mandan: sin zona no pasa de 55
    if any(r["criterio"] == "zona" and r["ok"] is False for r in razones):
        puntaje = min(puntaje, 55)
    # Sin lugar: entra apenas en el mínimo (70), al final de la lista y nunca como «encaja bien».
    if sin_lugar:
        puntaje = min(puntaje, PUNTAJE_MINIMO)
    return max(0, min(100, puntaje)), razones, False


# ---------------------------------------------------------------------------
# 3 · Buscar compradores
# ---------------------------------------------------------------------------

# La misma regla del cobro (suscripcion_service): el contacto del pedido se abre con una llave.
from src.services.suscripcion_service import sql_pedido_desbloqueable as _regla_pedido
_SQL_DESBLOQUEABLE = _regla_pedido("p.agente_telefono", "p.fecha_captura", "p.estado")


DIAS_RECIENTE = 30
TOP = 5          # «Empieza por estos 5» (15-nov-2026: antes 3; el agente quiere por dónde empezar, no 80)


def _hace(d: int) -> str:
    if d >= 999:
        return ""
    if d == 0:
        return "hoy"
    if d == 1:
        return "ayer"
    if d < 30:
        return f"hace {d} días"
    m = d // 30
    return "hace 1 mes" if m == 1 else f"hace {m} meses"


def _millones(v: float) -> str:
    return f"${round(v / 1e6):,} M".replace(",", ".")


def _porque(crit: Dict[str, Any], ficha: Dict[str, Any], dias: int, pmax, opcion: Optional[str] = None) -> str:
    """«Su presupuesto te cubre con $60 M de margen · solo busca en Laureles». Cuándo lo pidió ya lo dice la tarjeta."""
    partes = []
    if opcion:
        partes.append(f"Encaja con su opción «{opcion}»")
    precio = ficha.get("precio")
    if precio and pmax:
        margen = float(pmax) - float(precio)
        if margen >= 0:
            partes.append("su presupuesto es justo tu precio" if margen < 5e6 else
                          f"su presupuesto te cubre con {_millones(margen)} de margen")
        elif -margen <= float(precio) * 0.05:
            partes.append(f"pide {_millones(-margen)} menos: negociable")
        else:
            partes.append(f"su presupuesto está {_millones(-margen)} por debajo")
    zonas = crit.get("zonas") or []
    if len(zonas) == 1:
        partes.append(f"solo busca en {zonas[0]}")
    elif len(zonas) > 1 and ficha.get("zona"):
        partes.append(f"busca en {len(zonas)} zonas, entre ellas la tuya")
    texto = " · ".join(partes)
    return texto[:1].upper() + texto[1:]


def _valor(puntaje: int, f: Dict[str, Any], crit: Dict[str, Any], ficha: Dict[str, Any]) -> float:
    """Para ordenar: encaje × frescura, con dos ajustes chicos de lo que hace a un comprador «real»."""
    v = puntaje * _frescura(f.get("fecha_captura"))
    zonas = crit.get("zonas") or []
    if len(zonas) == 1 and ficha.get("zona") and _misma_zona(zonas[0], ficha.get("zona")):
        v *= 1.05     # busca justo ahí
    pmax, precio = crit.get("presupuesto_max") or f.get("presupuesto_estimado"), ficha.get("precio")
    if pmax and precio and float(precio) <= float(pmax) <= float(precio) * 1.25:
        v *= 1.05     # le alcanza sin estar buscando otra cosa
    elif pmax and precio and float(pmax) > float(precio) * 1.35:
        v *= 0.9      # le sobra mucho: probablemente busca algo más grande o mejor ubicado
    return v


def _vale_la_pena(c) -> bool:
    puntaje, f = c[0], c[1]
    return puntaje >= 75 and _dias(f.get("fecha_captura")) <= 60


def _dias(fecha) -> int:
    if not fecha:
        return 999
    from datetime import datetime
    ahora = datetime.now(fecha.tzinfo) if getattr(fecha, "tzinfo", None) else datetime.now()
    return max(0, (ahora - fecha).days)


def _frescura(fecha) -> float:
    return _frescura_dias(_dias(fecha))


def _frescura_dias(d: int) -> float:
    return 1.0 if d <= 14 else 0.92 if d <= 30 else 0.8 if d <= 60 else 0.65


# ---------------------------------------------------------------------------
# Pedidos versión 2: opciones, unidades y el detalle del encaje
# ---------------------------------------------------------------------------

def _variantes(crit: Dict[str, Any]) -> List[Tuple[Optional[str], Dict[str, Any]]]:
    """Un pedido con «O» se evalúa opción por opción: cada una es lo común + lo que cambia esa opción.
    Sin opciones (o versión 1), el pedido tal cual."""
    opciones = [o for o in crit.get("opciones") or [] if isinstance(o, dict)] if crit.get("_v") == 2 else []
    if not opciones:
        return [(None, crit)]
    from src.services.pedidos_ia import _compat_v1
    base = {k: v for k, v in crit.items() if k != "opciones"}
    out = []
    for o in opciones:
        propio = {k: v for k, v in o.items() if v not in (None, [], "") and k not in ("etiqueta", "condicion")}
        m = {**base, **propio, "opciones": []}
        out.append((o.get("etiqueta") or o.get("condicion"), {**m, **_compat_v1(m)}))
    return out


def puntuar_pedido(ficha: Dict[str, Any], crit: Dict[str, Any]) -> Tuple[int, List[Dict[str, Any]], bool, Optional[str], Dict[str, Any]]:
    """`puntuar` sobre la mejor opción del pedido → (puntaje, razones, descartado, opción, criterios de esa opción)."""
    mejor = None
    for etiqueta, c in _variantes(crit):
        puntaje, razones, descartado = puntuar(ficha, c)
        clave = (not descartado, puntaje)
        if mejor is None or clave > mejor[0]:
            mejor = (clave, puntaje, razones, descartado, etiqueta, c)
    _, puntaje, razones, descartado, etiqueta, c = mejor
    return puntaje, razones, descartado, etiqueta, c


_ETIQUETA_CRITERIO = {"tipo": "Tipo", "zona": "Zona", "presupuesto": "Precio", "habitaciones": "Habitaciones",
                      "banos": "Baños", "parqueaderos": "Parqueaderos", "area": "Área", "exigencias": "Pide",
                      "excluye": "No quiere", "antiguedad": "Antigüedad"}


def _tuyo(criterio: str, ficha: Dict[str, Any]) -> Optional[str]:
    if criterio == "zona":
        return ficha.get("zona") or ficha.get("ciudad")
    if criterio == "presupuesto":
        return format_cop(ficha["precio"]) if ficha.get("precio") else None
    if criterio == "tipo":
        return (ficha.get("tipo") or "").capitalize() or None
    if criterio == "area":
        return f"{int(ficha['area_m2'])} m²" if ficha.get("area_m2") else None
    if criterio == "antiguedad":
        return f"Construido en {ficha['ano']}" if ficha.get("ano") else None
    if criterio in ("habitaciones", "banos", "parqueaderos"):
        v = ficha.get(criterio)
        return str(v) if v is not None else None
    return None


def detalle_encaje(ficha: Dict[str, Any], crit: Dict[str, Any], razones: List[Dict[str, Any]],
                   opcion: Optional[str] = None) -> List[Dict[str, Any]]:
    """«¿Por qué encaja?» criterio por criterio: lo que pide · lo de tu inmueble · sí / no / por confirmar."""
    filas = []
    zonas = crit.get("zonas") or []
    for r in razones:
        pide = r["texto"][5:] if r["texto"].startswith("Pide ") else r["texto"]   # la columna ya dice «lo que pide»
        fila = {"criterio": _ETIQUETA_CRITERIO.get(r["criterio"], r["criterio"].capitalize()), "pide": pide[:1].upper() + pide[1:],
                "tuyo": _tuyo(r["criterio"], ficha),
                "estado": "si" if r["ok"] is True else "no" if r["ok"] is False else "duda"}
        n_lugares = len(zonas) + len(_municipios_pedidos(crit))
        if r["criterio"] == "zona" and r["ok"] and n_lugares > 1:
            fila["nota"] = f"1 de sus {n_lugares} opciones de zona"
        pmax = crit.get("presupuesto_max")
        if r["criterio"] == "presupuesto" and ficha.get("precio") and pmax and ficha["precio"] > pmax:
            fila["estado"] = "duda"
            fila["nota"] = f"Tu precio está {_millones(ficha['precio'] - pmax)} por encima: negociable"
        if r["criterio"] in ("exigencias", "excluye") and r["ok"] is not False:
            fila["tuyo"] = "Lo menciona" if r["ok"] else "No lo dice"
        filas.append(fila)
    # Unidades puntuales: «en Urbanity». Es una de sus alternativas, no un requisito si también nombra barrios.
    texto = _norm(" ".join(str(ficha.get(k) or "") for k in ("titulo", "texto", "zona")))
    for u in crit.get("unidades") or []:
        if not isinstance(u, dict) or not u.get("nombre"):
            continue
        dentro = _norm(u["nombre"]) in texto
        if u.get("tipo") == "puntual":
            filas.append({"criterio": "Unidad", "pide": f"En {u['nombre']}", "tuyo": "Está ahí" if dentro else "No está ahí",
                          "estado": "si" if dentro else "no",
                          "nota": "Es una de sus alternativas" if zonas else "La quiere en esa unidad"})
        else:
            filas.append({"criterio": "Estilo", "pide": f"Como {u['nombre']}", "tuyo": None, "estado": "duda",
                          "nota": "Una referencia de cómo la quiere"})
    if opcion:
        filas.insert(0, {"criterio": "Opción", "pide": opcion, "tuyo": None, "estado": "si",
                         "nota": "Su pedido tiene varias opciones: tu inmueble encaja con esta"})
    return filas


_PAGO = {"contado": "De contado", "credito": "Con crédito", "credito_preaprobado": "Crédito preaprobado",
         "leasing": "Leasing", "subsidio": "Con subsidio", "permuta": "Acepta permuta", "mixto": "Pago mixto"}
_PERFIL = {"inversion": "Inversión", "renta_corta": "Rentas cortas", "familia": "Familia", "adulto_mayor": "Adulto mayor",
           "extranjero": "Extranjero", "mascotas": "Con mascotas", "primera_vivienda": "Primera vivienda",
           "estudiante": "Estudiante", "uso_comercial": "Uso comercial"}


def etiquetas_pedido(crit: Dict[str, Any]) -> List[str]:
    """Lo que el agente quiere saber de un vistazo: cómo paga, urgencia, comisión, perfil."""
    out = []
    if crit.get("pago") in _PAGO:
        out.append(_PAGO[crit["pago"]])
    if crit.get("urgencia") == "inmediata":
        out.append("Ingreso inmediato")
    elif crit.get("urgencia") == "pronto":
        out.append("Lo necesita pronto")
    if crit.get("comision"):
        out.append(f"Comisión {crit['comision']}" if "/" in str(crit["comision"]) else "Comparte comisión")
    out += [_PERFIL[x] for x in crit.get("perfil") or [] if x in _PERFIL]
    return out[:4]


def contexto_compradores(candidatos: List[tuple]) -> Dict[str, Any]:
    """Qué piden quienes encajan con el inmueble: lo que más se repite, el presupuesto típico y cómo pagan.
    Sale de todos los pedidos que encajan, no solo de los que se muestran."""
    from collections import Counter
    from src.services.busqueda import _ETIQUETAS_CARACT
    pide, pagos, presupuestos = Counter(), Counter(), []
    for _, f, _, crit in candidatos:
        orig = crit.get("_original") or crit
        caracts = crit.get("obligatorias") if crit.get("_v") == 2 else None
        etiquetas = ([_ETIQUETAS_CARACT.get(c, c) for c in caracts] if caracts is not None
                     else [str(e).lower() for e in crit.get("exigencias") or []])
        pide.update(set(etiquetas))
        if orig.get("pago"):
            pagos["contado" if orig["pago"] == "contado" else "credito" if "credito" in orig["pago"] else "otro"] += 1
        pmax = crit.get("presupuesto_max") or f.get("presupuesto_estimado")
        if pmax:
            presupuestos.append(float(pmax))
    presupuestos.sort()
    return {
        "pedidos": len(candidatos),
        "pide": [{"texto": t, "n": n} for t, n in pide.most_common(5) if n >= 2],
        "presupuesto_mediana": int(presupuestos[len(presupuestos) // 2]) if presupuestos else None,
        "pagan_contado": pagos["contado"], "con_credito": pagos["credito"],
    }


def buscar_compradores(cur, ficha: Dict[str, Any], user_id: Optional[int] = None,
                       dias: int = DIAS_PEDIDOS, limit: int = 15,
                       filas: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """`filas`: los pedidos ya cargados (sin filtrar por precio ni colegas) para cruzar muchos inmuebles con
    una sola consulta (constructora_service)."""
    if filas is not None:
        return _cruzar(cur, ficha, filas, user_id, limit)
    precio = ficha.get("precio")
    # Sin los mensajes de los grupos que la IA marcó como «no es pedido» (saludos, bienvenidas, avisos):
    # 22-nov-2026, eran el 18 % de los pedidos vigentes y encajaban con todo por «apartamento en Medellín».
    condiciones = ["p.criterios IS NOT NULL", "p.fecha_captura > NOW() - make_interval(days => %s)",
                   "p.estado NOT IN ('retirado', 'reemplazado')", SQL_ES_PEDIDO]
    params: List[Any] = [dias]
    if precio:
        # Prefiltro barato: presupuesto desconocido o que alcance (techo 1.3x ya lo descarta puntuar)
        condiciones.append("(NULLIF(p.criterios->>'presupuesto_max','') IS NULL "
                           "OR (p.criterios->>'presupuesto_max')::numeric >= %s)")
        params.append(int(precio / 1.3))
    from src.services import colegas_service   # lista negra: sin los pedidos de esos colegas
    cond_neg, params_neg = colegas_service.filtro_sql(("p.agente_telefono",), user_id)
    if cond_neg:
        condiciones.append(cond_neg)
        params.extend(params_neg)
    filas = fetch_all(cur, f"""
        SELECT p.id, p.texto_pedido, p.presupuesto_estimado, p.fecha_captura, p.criterios, p.canal,
               {_SQL_DESBLOQUEABLE} AS desbloqueable
        FROM pedidos p
        WHERE {' AND '.join(condiciones)}
    """, params)
    return _cruzar(cur, ficha, filas, user_id, limit)


def _cruzar(cur, ficha: Dict[str, Any], filas: List[Dict[str, Any]], user_id: Optional[int],
            limit: int) -> Dict[str, Any]:
    candidatos = []
    for f in filas:
        crit = f["criterios"] if isinstance(f["criterios"], dict) else {}
        puntaje, razones, descartado, opcion, crit_op = puntuar_pedido(ficha, crit)
        if descartado or puntaje < PUNTAJE_MINIMO:
            continue
        candidatos.append((puntaje, f, razones, {**crit_op, "_opcion": opcion, "_original": crit}))
    # Orden: encaje × frescura. Un pedido de hace 3 meses al 100 % vale menos que uno de esta semana
    # al 90 %: ese comprador probablemente ya compró.
    candidatos.sort(key=lambda x: (-_valor(x[0], x[1], x[3], ficha),
                                   -(x[1]["fecha_captura"].timestamp() if x[1].get("fecha_captura") else 0)))
    # El mismo pedido reenviado a varios grupos: se queda el más reciente.
    unicos, huellas = [], set()
    for cand in candidatos:
        crit = {k: v for k, v in cand[3].items() if not k.startswith("_")}
        huella = (json.dumps(crit, sort_keys=True, ensure_ascii=False), _norm(cand[1].get("texto_pedido"))[:200])
        if huella in huellas:
            continue
        huellas.add(huella)
        unicos.append(cand)
    candidatos = unicos
    resumen = {"recientes": sum(1 for c in candidatos if _dias(c[1].get("fecha_captura")) <= DIAS_RECIENTE),
               "perfecto": sum(1 for c in candidatos if c[0] >= 90), "todos": len(candidatos),
               "bien": sum(1 for c in candidatos if c[0] >= 75),
               "vale_la_pena": sum(1 for c in candidatos[TOP:] if _vale_la_pena(c)),
               "mejor": max((c[0] for c in candidatos), default=None),
               # De los que encajan bien, los del último mes (15-nov: «29 encajan» junto a «59 del último mes» confundía).
               "bien_recientes": sum(1 for c in candidatos
                                     if c[0] >= 75 and _dias(c[1].get("fecha_captura")) <= DIAS_RECIENTE)}
    top = candidatos[:limit]

    vistos = set()
    if user_id and top:
        from src.services import suscripcion_service as suscripciones
        vistos = suscripciones.ids_desbloqueados(user_id, "pedido", [t[1]["id"] for t in top])

    from src.services import conexiones_service
    conectando = conexiones_service.estados(user_id, [t[1]["id"] for t in top]) if user_id else {}
    compradores = []
    for i, (puntaje, f, razones, crit) in enumerate(top):
        pmax = crit.get("presupuesto_max") or f.get("presupuesto_estimado")
        dias_f = _dias(f.get("fecha_captura"))
        abierto = f["id"] in vistos
        compradores.append({
            "pedido_id": f["id"],
            # Normalizado desde los criterios; el mensaje original solo con el contacto abierto.
            "busca": resumen_pedido(crit, pmax),
            "mensaje_original": redact_phones(f["texto_pedido"] or "", cut_signatures=True)
            if f["id"] in vistos else None,
            "score": puntaje,
            "nivel": "perfecto" if puntaje >= 90 else "encaja" if puntaje >= 75 else "casi",
            "dias": dias_f,
            "hace": _hace(dias_f),
            # Por qué abrir ESTE contacto y no otro, en una línea.
            "porque": _porque(crit, ficha, dias_f, pmax, crit.get("_opcion")),
            "opcion": crit.get("_opcion"),
            "encaje": detalle_encaje(ficha, crit, razones, crit.get("_opcion")),
            "etiquetas": etiquetas_pedido(crit.get("_original") or crit),
            "accion": ("abierto" if abierto else "llave" if f.get("desbloqueable")
                       else "conectando" if conectando.get(f["id"]) == "conectando" else "conectar"),
            "grupo": "top" if i < TOP else "vale_la_pena" if _vale_la_pena((puntaje, f, razones, crit)) else "resto",
            "razones": razones,
            "presupuesto_estimado": int(pmax) if pmax else None,
            "presupuesto_legible": format_cop(pmax) if pmax else None,
            "fecha": f["fecha_captura"].isoformat() if f.get("fecha_captura") else None,
            # grupo = lo publicó un colega en un grupo de WhatsApp (casi siempre no está en Fynder); fynder = lo
            # creó un agente de Fynder para su cliente.
            "origen": "fynder" if str(f.get("canal") or "").startswith("fynder") else "grupo",
            "desbloqueable": bool(f.get("desbloqueable")),
            "contacto_desbloqueado": f["id"] in vistos,
        })
    return {"total_found": len(candidatos), "compradores": compradores, "conteos": resumen,
            # Lo que piden los que encajan bien (si no hay, todos los cercanos), para que cuadre con las cifras.
            "contexto": contexto_compradores([c for c in candidatos if c[0] >= 75] or candidatos)}


def buscar_compradores_public(entrada: str, user_id: Optional[int] = None, limit: int = 15) -> Dict[str, Any]:
    """Atajo para quien no tiene cursor (MCP): resuelve + busca."""
    with get_db() as db:
        r = resolver_inmueble(db.cursor, entrada)
        if "ficha" not in r:
            return {"modo": "compradores", "propiedad": None, "total_found": 0, "compradores": [], **r}
        res = buscar_compradores(db.cursor, r["ficha"], user_id, limit=limit)
        return {"modo": "compradores", "propiedad": ficha_publica(r["ficha"]), **res,
                "error_type": None, "mensaje_error": None}
