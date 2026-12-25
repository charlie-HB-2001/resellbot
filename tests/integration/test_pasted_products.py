"""Alta de una lista de productos con sus tallas."""

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.application import products
from app.application.errors import RuleViolation
from app.application.pasted_products import add_products, read_products, split_sizes
from app.domain.models import Category, SizeError
from app.infrastructure.database.models import Product, Variant


@pytest.mark.parametrize(
    ("text", "sizes"),
    [
        ("42", ["EU 42"]),
        ("40-42, 42,5 44", ["EU 40", "EU 41", "EU 42", "EU 42.5", "EU 44"]),
        ("42,43,42", ["EU 42", "EU 43"]),
        ("42 2/3 43 1/3", ["EU 42 2/3", "EU 43 1/3"]),
        ("US 9 M, US 9.5 uk 8", ["US 9 M", "US 9.5", "UK 8"]),
        ("s, M l One Size", ["S", "M", "L", "ONE SIZE"]),
    ],
)
def test_sizes_are_read_as_people_write_them(text: str, sizes: list[str]) -> None:
    assert split_sizes(text, "EU") == sizes


def test_plain_numbers_use_the_chosen_system() -> None:
    assert split_sizes("9 9.5 EU 42", "US M") == ["US 9 M", "US 9.5 M", "EU 42"]


@pytest.mark.parametrize("text", ["", "hola", "45-40", "US"])
def test_unknown_sizes_are_rejected(text: str) -> None:
    with pytest.raises(SizeError):
        split_sizes(text, "EU")


def test_list_is_saved_once(session: Session) -> None:
    text = (
        "Marca;Nombre;SKU;Tallas\n"
        "Nike; Dunk Low; dd1391-100; 40-42\n\n"
        "adidas\tSamba OG\tB75806\t41 42\n"
        "Nike; dunk low; ; 44\n"
    )
    assert add_products(session, text, system="EU", category=Category.SNEAKERS) == (2, 6)
    session.commit()
    dunk = session.scalar(select(Product).where(Product.name == "Dunk Low"))
    assert dunk.category == "sneakers"
    assert {(v.size, v.sku) for v in dunk.variants} == {
        ("EU 40", "DD1391-100"),
        ("EU 41", "DD1391-100"),
        ("EU 42", "DD1391-100"),
        ("EU 44", None),
    }
    # Otra vez, con una talla más y solo el SKU.
    assert not read_products(session, text, system="EU").new
    assert add_products(session, "DD1391-100; 42 43", system="EU") == (0, 1)
    with pytest.raises(RuleViolation, match="nada nuevo"):
        add_products(session, text, system="EU")


def test_any_error_saves_nothing(session: Session) -> None:
    owner = products.create_product(session, brand="Marca", name="Dueño")
    products.create_variant(session, owner.id, size="EU 42", sku="A1")
    session.commit()
    text = (
        "Nike; Dunk; B2; 42\nNike; Otra; A1; 42\nNike; Mal; C3; hola\nZZ; 42\nNike\nOtro; X; B2; 42"
    )
    with pytest.raises(RuleViolation) as error:
        add_products(session, text, system="EU")
    message = str(error.value)
    assert all(f"Línea {n}" in message for n in (2, 3, 4, 5, 6)) and "Línea 1" not in message
    assert session.scalar(select(func.count(Variant.id))) == 1


def test_huge_lists_are_rejected(session: Session) -> None:
    assert read_products(session, "a;b;1\n" * 201, system="EU").errors
    many = "\n".join(f"Marca; P{n}; ; 1-90" for n in range(6))
    assert "500" in read_products(session, many, system="EU").errors[0]
