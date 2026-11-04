"""
Retoque de fotos inmobiliarias sin IA generativa (3-nov-2026).

La «mejora con IA» con gpt-image redibujaba la foto entera y a veces inventaba columnas, muebles o
acabados: el inmueble parecía de mentira (feedback de la beta). Este retoque trabaja sobre los
mismos píxeles: solo cambia luz y color, así que es imposible que agregue o quite algo.

Pasos (todos con límites para no exagerar):
1. Balance de blancos (mundo gris al 60 %, corrección máx. ±12 % por canal).
2. Niveles: estira el rango de luminancia entre los percentiles 0,5 y 99,5 (mismo factor en los
   tres canales: no cambia el tono de los objetos).
3. Sombras: curva gamma según el brillo medio, hacia 0,57 (las fotos oscuras suben más), y una
   curva que aclara los tonos bajos (look luminoso).
4. Altas luces: compresión suave por encima de 0,85 (ventanas menos quemadas).
5. Claridad suave (contraste local), contraste +3 % y color +10 %.
6. Nitidez (máscara de enfoque suave).
7. Siempre queda al menos 5 % más luminosa que la original (gamma final si hace falta).
"""
import io
from typing import Tuple

import numpy as np
from PIL import Image, ImageEnhance, ImageFilter, ImageOps

LADO_MAX = 2560
FUERZA_BLANCOS = 0.6      # 1 = gris neutro total; 0,6 deja algo del tono cálido
BRILLO_OBJETIVO = 0.57    # luminancia media a la que se suben las fotos oscuras
LEVANTA_SOMBRAS = 0.22    # cuánto se aclaran los tonos bajos (look luminoso, como un fotógrafo de inmuebles)


def _luminancia(a: np.ndarray) -> np.ndarray:
    return 0.2126 * a[..., 0] + 0.7152 * a[..., 1] + 0.0722 * a[..., 2]


def retocar_array(a: np.ndarray) -> np.ndarray:
    """a: float32 HxWx3 en [0, 1]. Devuelve la foto retocada, mismo tamaño."""
    a = a.astype(np.float32)
    # 1. Balance de blancos (mundo gris) sobre los píxeles de luz media, con tope.
    lum = _luminancia(a)
    medios = (lum > 0.08) & (lum < 0.92)
    if medios.sum() > 1000:
        medias = a[medios].mean(axis=0)
        gris = medias.mean()
        factores = np.clip(gris / np.maximum(medias, 1e-4), 0.88, 1.12)
        a = a * (1 + (factores - 1) * FUERZA_BLANCOS)   # a medias: conserva algo de la calidez del lugar
    # 2. Niveles por luminancia (mismo factor por canal).
    lum = _luminancia(np.clip(a, 0, 1))
    bajo, alto = np.percentile(lum, [0.5, 99.5])
    if alto - bajo > 0.05:
        bajo = min(bajo, 0.12)          # no aplastar fotos con poco negro
        alto = max(alto, 0.80)          # ni inflar las que no tienen blancos
        a = (a - bajo) / (alto - bajo)
    a = np.clip(a, 0, 1)
    # 3. Sombras: gamma según el brillo medio (objetivo ~0,50), entre 0,72 y 1,0.
    media = float(_luminancia(a).mean())
    if 0.02 < media < BRILLO_OBJETIVO:
        gamma = float(np.clip(np.log(BRILLO_OBJETIVO) / np.log(media), 0.65, 1.0))
        a = a ** gamma
    # 3b. Levantar sombras (curva que actúa sobre todo en los tonos bajos, ~0,15-0,35).
    a = a + LEVANTA_SOMBRAS * a * (1 - a) ** 3 * 4
    # 4. Altas luces: rodilla suave por encima de 0,85.
    rodilla = 0.85
    arriba = a > rodilla
    a[arriba] = rodilla + (1 - rodilla) * np.tanh((a[arriba] - rodilla) / (1 - rodilla) * 1.2) / np.tanh(1.2)
    return np.clip(a, 0, 1)   # 5 y 6 (contraste, saturación y nitidez) van con Pillow en retocar()


def _no_mas_oscura(im: Image.Image, media_original: float) -> Image.Image:
    """El contraste y la claridad hunden los oscuros: si la foto quedó más oscura que la original
    (o que el objetivo, si la original era oscura), se sube con una gamma hasta igualar."""
    b = np.asarray(im, dtype=np.float32) / 255.0
    media = float(_luminancia(b).mean())
    objetivo = max(media_original * 1.05, min(BRILLO_OBJETIVO, media_original + 0.08))
    if 0.02 < media < objetivo < 0.98:
        gamma = float(np.clip(np.log(objetivo) / np.log(media), 0.6, 1.0))
        b = b ** gamma
        return Image.fromarray((np.clip(b, 0, 1) * 255 + 0.5).astype(np.uint8), "RGB")
    return im


def retocar(datos: bytes) -> Tuple[bytes, str]:
    """Bytes de la foto original -> (JPEG retocado, 'image/jpeg'). Respeta la orientación EXIF."""
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(datos))).convert("RGB")
    if max(im.size) > LADO_MAX:
        im.thumbnail((LADO_MAX, LADO_MAX), Image.LANCZOS)
    a = np.asarray(im, dtype=np.float32) / 255.0
    out = Image.fromarray((retocar_array(a) * 255 + 0.5).astype(np.uint8), "RGB")
    out = out.filter(ImageFilter.UnsharpMask(radius=28, percent=12, threshold=0))   # claridad (contraste local)
    out = ImageEnhance.Contrast(out).enhance(1.03)
    out = ImageEnhance.Color(out).enhance(1.10)
    out = out.filter(ImageFilter.UnsharpMask(radius=1.6, percent=55, threshold=3))   # nitidez
    out = _no_mas_oscura(out, float(_luminancia(a).mean()))
    buf = io.BytesIO()
    out.save(buf, "JPEG", quality=90, optimize=True, progressive=True)
    return buf.getvalue(), "image/jpeg"
