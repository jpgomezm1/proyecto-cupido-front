"""Retoque de fotos sin IA generativa: mismo tamaño, más luminosa y la misma escena (no inventa)."""
import io

import numpy as np
from PIL import Image, ImageDraw

from src.services.retoque_fotos import _luminancia, retocar


def _foto_oscura() -> bytes:
    im = Image.new("RGB", (800, 600), (70, 60, 50))          # cuarto oscuro y cálido
    d = ImageDraw.Draw(im)
    d.rectangle([500, 100, 700, 350], fill=(230, 235, 240))  # ventana
    d.rectangle([100, 380, 400, 560], fill=(40, 40, 45))     # mueble
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def _arr(datos: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(datos)).convert("RGB"), dtype=np.float32) / 255


def test_mismo_tamano_y_jpeg():
    out, tipo = retocar(_foto_oscura())
    assert tipo == "image/jpeg" and Image.open(io.BytesIO(out)).size == (800, 600)


def test_queda_mas_luminosa():
    original = _foto_oscura()
    assert _luminancia(_arr(retocar(original)[0])).mean() > _luminancia(_arr(original)).mean() * 1.04


def test_no_cambia_la_escena():
    """La estructura (bordes) es la misma: correlación alta entre los gradientes de antes y después."""
    a = _luminancia(_arr(_foto_oscura()))
    b = _luminancia(_arr(retocar(_foto_oscura())[0]))
    ga, gb = np.abs(np.diff(a, axis=1)).ravel(), np.abs(np.diff(b, axis=1)).ravel()
    assert np.corrcoef(ga, gb)[0, 1] > 0.9
