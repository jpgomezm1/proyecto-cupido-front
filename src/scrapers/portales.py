"""
Portales que llegan a los grupos de oferta y que no son Wasi, Lobbie ni Pulppo (25-nov-2026).

En noviembre se perdían ~180 links al mes de portales que no leíamos. Los más frecuentes:

- **Páginas de inmobiliarias montadas sobre Wasi** con dominio propio: habitarpropiedadraiz.com,
  gouseinmobiliaria.inmo.co (todo *.inmo.co es Wasi), etc. Usan la misma ruta de Wasi
  (`/<tipo>-<negocio>-<zona>/<id>`) y el id es el mismo de Wasi, así que se leen por
  info.wasi.co con el scraper de siempre: `wasi_canonico()` arma ese link. Así el inmueble queda
  con el link de Wasi (dedupe por código y verificación con el detector de Wasi).
- **CRM Red** (ficha.crmred.co/<CODIGO>): la ficha trae todos los datos en `window.__FICHA__`.
- **Xposure / MLS de la Lonja** (red.redinmobiliariamls.com/listing/...?u=...): tabla de detalles.

Instagram, Facebook y TikTok no se leen: no traen datos estructurados del inmueble.
"""
import html as _html
import json
import re
from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urlsplit, urlunsplit

from src.scrapers.utils import PropertyNormalizer

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

# ── Wasi con dominio propio ────────────────────────────────────────────────────

# Ruta de una ficha de Wasi: un segmento con el tipo y el negocio, y el id numérico.
#   /apartamento-venta-loma-de-los-balsos-medellin/10289973
#   /casa-campestre-venta-vereda-pantanillo-el-retiro/9907512
_RUTA_WASI = re.compile(
    r"^/(?P<slug>[^/?#]*?-(?:venta|arriendo|alquiler|permuta)(?:-[^/?#]*)?)/(?P<id>\d{6,9})/?$", re.I)
# Dominios que nunca son Wasi aunque la ruta se parezca.
_NO_WASI = ("lobbieapp.com", "pulppo", "crmred.co", "xposureapp.com", "redinmobiliariamls.com",
            "fincaraiz.com.co", "metrocuadrado.com", "ciencuadras.com", "instagram.com", "facebook.com")


def _host(url: str) -> str:
    try:
        h = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""
    return h[4:] if h.startswith("www.") else h


def wasi_canonico(url: Optional[str]) -> Optional[str]:
    """Link de info.wasi.co para una ficha de Wasi publicada en el dominio de una inmobiliaria.
    None si el link no tiene la forma de una ficha de Wasi (o ya es de wasi.co)."""
    if not url:
        return None
    host = _host(url)
    if not host or host.endswith("wasi.co") or any(n in host for n in _NO_WASI):
        return None
    m = _RUTA_WASI.match(unquote(urlsplit(url).path))
    if not m:
        return None
    return f"https://info.wasi.co/{m.group('slug')}/{m.group('id')}"


# ── Detección de los portales con lector propio ────────────────────────────────

def portal_de(url: Optional[str]) -> Optional[str]:
    """'crmred' | 'xposure' | None."""
    host = _host(url or "")
    path = urlsplit(url or "").path if url else ""
    if host == "ficha.crmred.co" and re.match(r"^/[A-Za-z0-9]{3,6}-[A-Za-z0-9]{3,6}/?$", path):
        return "crmred"
    if (host.endswith("redinmobiliariamls.com") or host.endswith("xposureapp.com")) and "/listing/" in path:
        return "xposure"
    return None


_URL = re.compile(r"https?://[^\s<>\"']+", re.I)


def link_soportado(texto: Optional[str]) -> Optional[Dict[str, str]]:
    """Primer link del mensaje que leemos con estos lectores: {'portal', 'url'}.
    Para Wasi con dominio propio devuelve el link canónico de info.wasi.co (portal 'wasi')."""
    for u in _URL.findall(texto or ""):
        u = u.rstrip(").,;*_")
        canon = wasi_canonico(u)
        if canon:
            return {"portal": "wasi", "url": canon, "original": u}
        p = portal_de(u)
        if p:
            return {"portal": p, "url": limpiar_url(p, u), "original": u}
    return None


def limpiar_url(portal: str, url: str) -> str:
    """URL estable para guardar: sin parámetros que no cambian la ficha.
    CRM Red: sin ?contacto=. Xposure: conserva ?u= (sin él la ficha pide iniciar sesión)."""
    p = urlsplit(url)
    if portal == "crmred":
        return urlunsplit((p.scheme or "https", p.netloc, p.path.rstrip("/"), "", ""))
    if portal == "xposure":
        u = re.search(r"(?:^|&)u=(\d+)", p.query or "")
        return urlunsplit((p.scheme or "https", p.netloc, p.path, f"u={u.group(1)}" if u else "", ""))
    return url


# ── Utilidades ─────────────────────────────────────────────────────────────────

def _entero(v: Any) -> Optional[int]:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    d = re.sub(r"[^\d]", "", str(v))
    return int(d) if d else None


def _decimal(v: Any) -> Optional[float]:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"\d+(?:[.,]\d+)?", str(v))
    return float(m.group(0).replace(",", ".")) if m else None


def _base(url: str, fuente: str) -> Dict[str, Any]:
    return {"url": url, "fuente": fuente, "fecha_extraccion": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}


def _imagenes(data: Dict[str, Any], urls: List[str]) -> None:
    vistas: List[str] = []
    for u in urls:
        if u and u not in vistas:
            vistas.append(u)
    data["imagenes_urls"] = " | ".join(vistas) if vistas else None
    data["total_imagenes"] = len(vistas)
    data["imagen_principal"] = vistas[0] if vistas else None
    data["imagenes_hd_count"] = len(vistas)
    data["imagenes_thumb_count"] = 0


def _negocio_por_precio(precio: Optional[int]) -> str:
    # Un canon de arriendo en Colombia no pasa de ~$60 millones; una venta no baja de ~$50 millones.
    return "Arriendo" if precio and precio < 50_000_000 else "Venta"


# ── CRM Red ────────────────────────────────────────────────────────────────────

def ficha_crmred(html: str) -> Optional[Dict[str, Any]]:
    """El objeto `window.__FICHA__` de la página (None si no está o es null)."""
    i = html.find("window.__FICHA__")
    if i < 0:
        return None
    j = html.find("=", i)
    resto = html[j + 1:].lstrip()
    if resto.startswith("null"):
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(resto)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def parse_crmred(html: str, url: str) -> Optional[Dict[str, Any]]:
    ficha = ficha_crmred(html)
    inm = (ficha or {}).get("inmueble") or {}
    if not inm.get("codigo"):
        return None
    data = _base(url, "CRMRed")
    data["codigo_propiedad"] = f"CRMRED-{inm['codigo']}"
    titulo = (inm.get("titulo") or "").strip()
    data["titulo"] = PropertyNormalizer.limpiar_titulo_propiedad(titulo) if titulo else None
    data["descripcion"] = (inm.get("descripcion") or "").strip() or None
    data["descripcion_length"] = len(data["descripcion"] or "")
    data["tipo_propiedad"] = PropertyNormalizer.normalizar_tipo_propiedad((inm.get("tipo_inmueble") or {}).get("nombre"))
    neg = PropertyNormalizer.normalizar_tipo_negocio((inm.get("tipo_negocio") or {}).get("nombre"))
    precios = inm.get("precios") or {}
    precio = _entero(precios.get("alquiler") if neg == "Arriendo" else precios.get("venta")) \
        or _entero(precios.get("venta")) or _entero(precios.get("alquiler"))
    data["tipo_negocio"] = neg
    data["precio"] = precio
    data["precio_texto"] = f"${precio:,}".replace(",", ".") if precio else None
    data["administracion"] = _entero(precios.get("administracion"))
    det = inm.get("detalles") or {}
    data["habitaciones"] = _entero(det.get("habitaciones"))
    data["banos"] = _entero(det.get("banos"))
    data["parqueaderos"] = _entero(det.get("parqueaderos"))
    data["piso"] = _entero(det.get("piso"))
    data["estrato"] = _entero(det.get("estrato"))
    data["ano_construccion"] = _entero(det.get("ano_construccion"))
    data["estado"] = "Disponible"
    areas = inm.get("areas") or {}
    data["area_construida"] = _decimal(areas.get("construida")) or _decimal(areas.get("total"))
    ub = inm.get("ubicacion") or {}
    data["pais"] = ub.get("pais") or "Colombia"
    data["departamento"] = PropertyNormalizer.normalizar_departamento(ub.get("departamento"))
    data["ciudad"] = PropertyNormalizer.normalizar_ciudad(ub.get("ciudad"))
    barrio, zona = (ub.get("barrio") or "").strip(), (ub.get("zona") or "").strip()
    data["zona"] = PropertyNormalizer.normalizar_barrio(barrio or zona) if (barrio or zona) else None
    data["direccion_completa"] = ", ".join(x for x in (barrio, zona, ub.get("ciudad")) if x) or None
    data["latitud"] = _decimal(ub.get("latitud"))
    data["longitud"] = _decimal(ub.get("longitud"))
    car = inm.get("caracteristicas") or {}
    internas = [str(x) for x in (car.get("internas") or []) if x]
    externas = [str(x) for x in (car.get("externas") or []) if x]
    data["amenidades_internas"] = " | ".join(sorted(set(internas))) or None
    data["amenidades_externas"] = " | ".join(sorted(set(externas))) or None
    data["total_amenidades"] = len(set(internas + externas))
    imgs = sorted(inm.get("imagenes") or [], key=lambda x: (x or {}).get("orden") or 0)
    _imagenes(data, [(x or {}).get("url") for x in imgs])
    return data


# ── Xposure (MLS de la Lonja de Medellín) ──────────────────────────────────────

def _texto(fragmento: str) -> str:
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", fragmento))).strip()


def tabla_xposure(html: str) -> Dict[str, str]:
    """{'Precio': 'COP 640,000,000', 'Alcobas': '3', ...} de la tabla de detalles."""
    out: Dict[str, str] = {}
    for k, v in re.findall(r"<tr>\s*<td>\s*<strong>(.*?)</strong>\s*</td>\s*<td>(.*?)</td>\s*</tr>", html, re.S | re.I):
        k, v = _texto(k), _texto(v)
        if k and v and k not in out:
            out[k] = v
    return out


def _campo(tabla: Dict[str, str], *nombres: str) -> Optional[str]:
    bajo = {k.lower().strip(" :"): v for k, v in tabla.items()}
    for n in nombres:
        if n.lower() in bajo:
            return bajo[n.lower()]
    return None


def parse_xposure(html: str, url: str) -> Optional[Dict[str, Any]]:
    tabla = tabla_xposure(html)
    texto = _texto(re.sub(r"<script.*?</script>|<style.*?</style>", " ", html, flags=re.S | re.I))
    mls = re.search(r"MLS\S*\s*#\s*(\d{4,})", texto)
    precio = _entero(_campo(tabla, "Precio", "Precio de Venta", "Precio de Alquiler", "Canon"))
    if not mls or not tabla or not precio:
        return None
    data = _base(url, "Xposure")
    data["codigo_propiedad"] = f"MLS-{mls.group(1)}"
    m = re.search(r'<meta[^>]+property="og:title"[^>]+content="([^"]*)"', html) \
        or re.search(r"<title>(.*?)</title>", html, re.S)
    titulo = _texto(m.group(1)).replace(" - Xposure", "").strip() if m else ""
    if titulo.isupper():
        titulo = titulo.capitalize()
    data["titulo"] = PropertyNormalizer.limpiar_titulo_propiedad(titulo) if titulo else None
    m = re.search(r'<meta[^>]+name="description"[^>]+content="([^"]*)"', html)
    desc = _texto(m.group(1)) if m else ""
    desc = re.sub(r"\s*Ver Detalle\s*$", "", desc).strip()
    data["descripcion"] = desc or None
    data["descripcion_length"] = len(desc)
    data["precio"] = precio
    data["precio_texto"] = f"${precio:,}".replace(",", ".")
    alquiler = _campo(tabla, "Precio de Alquiler", "Canon")
    data["tipo_negocio"] = "Arriendo" if alquiler else _negocio_por_precio(precio)
    data["tipo_propiedad"] = PropertyNormalizer.normalizar_tipo_propiedad(_campo(tabla, "Tipo de Propiedad"))
    data["habitaciones"] = _entero(_campo(tabla, "Alcobas", "Habitaciones"))
    data["banos"] = _entero(_campo(tabla, "Baños", "Banos"))
    data["parqueaderos"] = _entero(_campo(tabla, "Número de Estacionamientos", "Numero de Estacionamientos",
                                          "Estacionamientos"))
    data["piso"] = _entero(_campo(tabla, "Piso"))
    data["estrato"] = _entero(_campo(tabla, "Estrato"))
    data["ano_construccion"] = _entero(_campo(tabla, "Año de Construcción", "Ano de Construccion"))
    data["area_construida"] = _decimal(_campo(tabla, "Area de Construida", "Área Construida", "Area Construida",
                                               "Área Total", "Area Total"))
    data["administracion"] = _entero(_campo(tabla, "Administración", "Administracion"))
    data["predial"] = _entero(_campo(tabla, "Predial"))
    data["estado"] = "Disponible"
    zona = _campo(tabla, "Barrio")
    ciudad = _campo(tabla, "Área", "Area", "Ciudad", "Municipio")
    data["zona"] = PropertyNormalizer.normalizar_barrio(zona) if zona else None
    data["ciudad"] = PropertyNormalizer.normalizar_ciudad(ciudad) if ciudad else None
    data["departamento"] = PropertyNormalizer.normalizar_departamento(_campo(tabla, "Departamento"))
    data["pais"] = _campo(tabla, "País", "Pais") or "Colombia"
    data["direccion_completa"] = ", ".join(x for x in (zona, ciudad) if x) or None
    ll = re.search(r"(\d{1,2}\.\d{5,})\s*,\s*(-7\d\.\d{5,})", html)
    if ll:
        data["latitud"], data["longitud"] = float(ll.group(1)), float(ll.group(2))
    # Asesor de la MLS (dueño del aviso): lo usa dueno_aviso para decidir de quién es.
    m = re.search(r'<span class="phone cell-phone">.*?</span>\s*([^<]+)<', html, re.S)
    if m:
        data["telefono"] = re.sub(r"[^\d+]", "", m.group(1)) or None
    fotos = re.findall(r"https://[a-z0-9-]+\.xposureapp\.com/media/\d+/\d+/\d+_\d+\.(?:jpe?g|png|webp)", html, re.I)
    _imagenes(data, fotos)
    return data


# ── Descarga ───────────────────────────────────────────────────────────────────

def extraer(portal: str, url: str) -> Optional[Dict[str, Any]]:
    """Descarga la ficha y la convierte al mismo formato del scraper de Wasi. None si no se pudo."""
    from src.services import url_segura
    r = url_segura.get(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "es-CO,es;q=0.9"}, timeout=30)
    if r.status_code >= 400:
        return None
    if not r.encoding or r.encoding.lower() == "iso-8859-1":
        r.encoding = "utf-8"
    if portal == "crmred":
        return parse_crmred(r.text, url)
    if portal == "xposure":
        return parse_xposure(r.text, url)
    return None
