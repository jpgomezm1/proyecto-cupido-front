"""¿De quién es un aviso de Wasi reenviado a un grupo? (dueno_aviso, 10-nov-2026). Sin BD."""
import pytest

from src.services import dueno_aviso as da


@pytest.mark.parametrize("envia,asesor,esperado", [
    (["TORO Propiedad Raíz"], "Nombre: \nLuis Jorge Toro J - TORO Propiedad Raíz\n\nTeléfono móvil: \n573***", True),
    (["Gloria Arbelaez"], "Gloria Arbeláez", True),
    (["Luisa Restrepo - Propiedades Carva"], "Propiedades Carva", True),
    (["Gladis Calle"], "Gladis y Liliana Calle Propiedad Raiz", True),
    (["Camila Uribe Vanegas"], "Liliana Vanegas", False),      # un apellido en común no basta
    (["Luz Enith Agudelo"], "Clara Isabel Zabala", False),
    (["Claudia"], "DAVID CARDENAS", False),
    ([], "DAVID CARDENAS", False),
])
def test_misma_persona(envia, asesor, esperado):
    assert da.misma_persona(envia, asesor) is esperado


def test_manda_el_asesor_de_wasi():
    assert da.dueno_por_portal("+573127740067", "+57 312 000 9832", "DAVID CARDENAS", None, ["Claudia"]) == "+573120009832"


def test_se_queda_quien_lo_envia():
    assert da.dueno_por_portal("+573001112233", "3001112233") is None          # mismo número
    assert da.dueno_por_portal("+573001112233", "6044440000") is None          # fijo: no es un asesor
    assert da.dueno_por_portal("+573001112233", None) is None
    assert da.dueno_por_portal("+573001112233", "3119998877", "Luis Jorge Toro J - TORO Propiedad Raíz",
                               None, ["TORO Propiedad Raíz"]) is None
