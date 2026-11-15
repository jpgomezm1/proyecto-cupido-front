from src.core.modelos import ajustes


def test_haiku_55_sin_thinking():
    assert ajustes("claude-haiku-5-5") == {"thinking": {"type": "disabled"}}


def test_otros_sin_cambios():
    assert ajustes("claude-haiku-4-5") == {} and ajustes("claude-sonnet-5-5") == {} and ajustes(None) == {}
