"""Convertidor de tallas con las guías de cada marca."""

import pytest

from app.domain.sizes import CHARTS, equivalent_sizes


@pytest.mark.parametrize(
    ("brand", "size", "men", "women", "eu"),
    [
        ("Nike", "EU 42", "8.5", "10", "42"),
        ("jordan", "US 10 W", "8.5", "10", "42"),
        ("Nike", "US 8.5M", "8.5", "10", "42"),
        ("Nike", "UK 7,5", "8.5", "10", "42"),
        ("adidas", "EU 42 2/3", "9", "10", "42 2/3"),
        ("Yeezy", "US 9.0 M", "9", "10", "42 2/3"),
        ("New Balance", "EU 41.5", "8", None, "41.5"),
    ],
)
def test_each_brand_uses_its_chart(brand, size, men, women, eu) -> None:
    row = equivalent_sizes(brand, size)
    assert (row.us_men, row.us_women, row.eu) == (men, women, eu)


@pytest.mark.parametrize(
    ("brand", "size"),
    [
        ("Asics", "EU 42"),  # sin tabla
        ("Nike", "US 9"),  # ¿de hombre o de mujer?
        ("Nike", "UK 6"),  # la guía la da para EU 39 y EU 40
        ("Nike", "EU 42 2/3"),  # no existe en Nike
        ("Nike", "US 5Y"),
        ("Nike", "EU 42 M"),
        ("New Balance", "US 9 W"),
        ("Nike", "XL"),
    ],
)
def test_without_a_single_answer_nothing_is_converted(brand: str, size: str) -> None:
    assert equivalent_sizes(brand, size) is None


@pytest.mark.parametrize("chart", CHARTS)
def test_every_label_of_a_row_leads_back_to_it(chart: str) -> None:
    brand = {"Nike y Jordan": "Nike", "adidas y Yeezy": "adidas"}.get(chart, chart)
    for row in CHARTS[chart]:
        for label in row.labels():
            if (brand, label) != ("Nike", "UK 6"):
                assert equivalent_sizes(brand, label) == row
