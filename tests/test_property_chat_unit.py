"""Chat de Findy en la página pública de un inmueble: responde a nombre del agente que compartió."""
from src.api.property_chat import build_system_prompt

CTX = {"property": {"title": "Penthouse en El Poblado", "price_cop": 2_500_000_000, "address": "Cra 43A # 1-50"},
       "visual_summary": None, "image_analyses": []}
AGENTE = {"id": 555, "name": "Sabina Enciso", "phone": "+573001112233", "marca_nombre": "Bienes Raíces SE"}


def test_con_agente_da_su_contacto_y_nunca_el_de_hernan():
    p = build_system_prompt(CTX, AGENTE)
    assert "Sabina Enciso" in p and "+573001112233" in p and "Bienes Raíces SE" in p
    assert "Hern" not in p and "318 777" not in p


def test_sin_agente_no_da_ningun_numero():
    p = build_system_prompt(CTX, None)
    assert "Hern" not in p and "+57" not in p
    assert "nunca inventes" in p


def test_no_expone_la_direccion_y_pide_texto_corto():
    p = build_system_prompt(CTX, AGENTE)
    assert "Cra 43A" not in p
    assert "Nada de títulos" in p
