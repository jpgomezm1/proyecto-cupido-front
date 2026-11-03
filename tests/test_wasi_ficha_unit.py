"""La ficha de Wasi se lee con las etiquetas de hoy («Alcobas:», «Garajes:», «Tipo de inmueble:»…)
y con las viejas («Habitaciones:», «Garaje:», «Tipo Inmueble:»). Bug de nov-2026: Wasi cambió
el texto y desde octubre casi nada entraba con alcobas ni tipo."""
from bs4 import BeautifulSoup

from src.scrapers.wasi import WasiScraper, campos_ficha_wasi

NUEVA = """<div class="list-info-1a"><ul>
<li><strong>Estado:</strong> Usado</li>
<li><strong>País:</strong> Colombia</li>
<li><strong>Departamento:</strong> Antioquia</li>
<li><strong>Ciudad:</strong> Medellín.</li>
<li><strong>Zona / barrio:</strong> Poblado, Los Balsos</li>
<li><strong>Área Construida:</strong> 92 m&sup2;</li>
<li><strong>Área Privada:</strong> 92 m&sup2;</li>
<li><strong>Alcobas:</strong> 3</li>
<li><strong>Baños:</strong> 2</li>
<li><strong>Garajes:</strong> 1</li>
<li><strong>Estrato:</strong> 6</li>
<li><strong>Piso:</strong> 7</li>
<li><strong>Año construcción: </strong> 2011</li>
<li><strong>Tipo de inmueble:</strong> Apartamento</li>
<li><strong>Negocio:</strong> Venta</li>
<li><strong>Valor Administración:</strong> $825.000 COP</li>
</ul></div>"""

VIEJA = """<div class="list-info-1a"><ul>
<li><strong>Provincia:</strong> Antioquia</li>
<li><strong>Zona:</strong> Laureles</li>
<li><strong>Área Construida:</strong> 120,5 m²</li>
<li><strong>Habitaciones:</strong> 4</li>
<li><strong>Baños:</strong> 3</li>
<li><strong>Garaje:</strong> 2</li>
<li><strong>Año de construcción:</strong> 1998</li>
<li><strong>Tipo Inmueble:</strong> Casa</li>
<li><strong>Administración:</strong> $ 400.000</li>
</ul></div>"""


def _sopa(html):
    return BeautifulSoup(html, "html.parser")


def test_ficha_nueva():
    s = WasiScraper.__new__(WasiScraper)
    soup = _sopa(NUEVA)
    f = s._extract_physical_features(soup)
    assert (f["habitaciones"], f["banos"], f["parqueaderos"], f["estrato"], f["piso"]) == (3, 2, 1, 6, 7)
    assert f["area_construida"] == 92.0 and f["ano_construccion"] == 2011
    assert s._extract_costs(soup)["administracion"] == 825000
    ubic = s._extract_location(soup)
    assert ubic["ciudad"] == "Medellín" and ubic["zona"] == "Poblado, Los Balsos" and ubic["departamento"] == "Antioquia"
    assert campos_ficha_wasi(soup)["tipo_propiedad"] == "Apartamento"


def test_ficha_vieja_sigue_funcionando():
    s = WasiScraper.__new__(WasiScraper)
    soup = _sopa(VIEJA)
    f = s._extract_physical_features(soup)
    assert (f["habitaciones"], f["banos"], f["parqueaderos"], f["ano_construccion"]) == (4, 3, 2, 1998)
    assert f["area_construida"] == 120.5
    assert s._extract_costs(soup)["administracion"] == 400000
    assert s._extract_location(soup)["zona"] == "Laureles"
    assert campos_ficha_wasi(soup)["tipo_propiedad"] == "Casa"


def test_sin_ficha_no_revienta():
    s = WasiScraper.__new__(WasiScraper)
    f = s._extract_physical_features(_sopa("<html></html>"))
    assert f["habitaciones"] is None and f["banos"] is None
