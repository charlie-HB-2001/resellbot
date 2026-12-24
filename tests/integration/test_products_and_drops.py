from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.orm import Session

from app.application import drops, products
from app.application.errors import ConflictError, NotFoundError, RuleViolation
from app.application.summary import upcoming_drops
from app.domain.models import ReleaseStatus, SourceType


def test_product_and_variant_rules(session: Session) -> None:
    product = products.create_product(session, brand=" Marca ", name="Modelo  Uno")
    assert (product.brand, product.name, product.category) == ("Marca", "Modelo Uno", None)
    with pytest.raises(ConflictError):
        products.create_product(session, brand="marca", name="modelo uno")
    with pytest.raises(RuleViolation):
        products.create_product(session, brand=" ", name="x")
    variant = products.create_variant(session, product.id, size="eu 42", sku="abc-1")
    assert (variant.size, variant.sku) == ("EU 42", "ABC-1")
    products.create_variant(session, product.id, size="EU 43", sku="abc-1")
    with pytest.raises(ConflictError):
        products.create_variant(session, product.id, size="EU 42", sku="ABC-1")
    with pytest.raises(RuleViolation, match="sistema"):
        products.create_variant(session, product.id, size="42")
    other = products.create_product(session, brand="Otra", name="Cosa")
    with pytest.raises(ConflictError, match="otro producto"):
        products.create_variant(session, other.id, size="EU 42", sku="ABC-1")
    assert products.list_products(session, "abc") == [product]


def test_a_variant_is_corrected_with_the_same_rules(session: Session) -> None:
    product = products.create_product(session, brand="Marca", name="Modelo")
    variant = products.create_variant(session, product.id, size="EU 42", sku="ABC-1")
    sibling = products.create_variant(session, product.id, size="EU 43", sku="ABC-1")
    products.update_variant(session, variant.id, {"size": "eu 42.5", "colorway": " Rojo "})
    assert (variant.size, variant.sku, variant.colorway) == ("EU 42.5", "ABC-1", "Rojo")
    products.update_variant(session, variant.id, {"sku": "", "colorway": ""})
    assert (variant.sku, variant.colorway) == (None, None)
    products.update_variant(session, variant.id, {})  # sin cambios no choca consigo misma
    with pytest.raises(ConflictError):
        products.update_variant(session, variant.id, {"size": "EU 43", "sku": "ABC-1"})
    with pytest.raises(RuleViolation, match="sistema"):
        products.update_variant(session, variant.id, {"size": "43"})
    with pytest.raises(RuleViolation):
        products.update_variant(session, variant.id, {"product_id": 1})
    other = products.create_product(session, brand="Otra", name="Cosa")
    products.create_variant(session, other.id, size="EU 42", sku="XYZ")
    with pytest.raises(ConflictError, match="otro producto"):
        products.update_variant(session, sibling.id, {"sku": "xyz"})
    assert (variant.size, sibling.sku) == ("EU 42.5", "ABC-1")
    assert products.list_products(session, "%") == []
    with pytest.raises(NotFoundError):
        products.get_product(session, 999)


def test_update_product_keeps_required_fields(session: Session) -> None:
    product = products.create_product(session, brand="Marca", name="Modelo")
    products.update_product(session, product.id, {"category": "sneakers"})
    assert (product.brand, product.category) == ("Marca", "sneakers")
    with pytest.raises(RuleViolation):
        products.update_product(session, product.id, {"brand": None})


def test_rumors_are_never_listed_as_confirmed(session: Session) -> None:
    product = products.create_product(session, brand="Marca", name="Modelo")
    source = drops.create_source(session, name="Web oficial", source_type=SourceType.OFFICIAL)
    release = datetime(2027, 1, 10, 9, tzinfo=UTC)
    unknown = drops.create_drop(session, product_id=product.id, source_id=source.id)
    dated = drops.create_drop(
        session, product_id=product.id, source_id=source.id, release_at=release
    )
    assert unknown.release_status == "rumor"
    assert drops.list_drops(session) == [dated, unknown]
    assert drops.list_drops(session, confirmed_only=True) == []
    drops.update_drop(session, dated.id, {"release_status": ReleaseStatus.CONFIRMED})
    assert drops.list_drops(session, confirmed_only=True) == [dated]
    later = release + timedelta(days=1)
    assert drops.list_drops(session, release_from=later) == []


@pytest.mark.parametrize(
    "values",
    [
        {"official_url": "javascript:alert(1)"},
        {"currency": "ZZZ"},
        {"retail_price_minor": -1},
        {"last_verified_at": datetime(2999, 1, 1, tzinfo=UTC)},
        {"release_status": None},
    ],
)
def test_invalid_drop_values(session: Session, values: dict) -> None:
    product = products.create_product(session, brand="Marca", name="Modelo")
    source = drops.create_source(session, name="Web", source_type=SourceType.OFFICIAL)
    with pytest.raises(RuleViolation):
        drops.create_drop(session, product_id=product.id, source_id=source.id, **values)


def test_demo_source_cannot_be_created_by_hand(session: Session) -> None:
    with pytest.raises(RuleViolation):
        drops.create_source(session, name="Falsa", source_type=SourceType.DEMO)


def test_drop_without_a_known_hour_is_upcoming_until_its_day_ends(session: Session) -> None:
    product = products.create_product(session, brand="Marca", name="Modelo")
    source = drops.create_source(session, name="Tienda", source_type=SourceType.OFFICIAL)
    midnight = datetime(2027, 3, 9, 23, tzinfo=UTC)  # 10 de marzo, 00:00 en Madrid
    drop = drops.create_drop(
        session,
        product_id=product.id,
        source_id=source.id,
        release_at=midnight,
        release_time_known=False,
    )
    madrid = ZoneInfo("Europe/Madrid")
    assert drops.release_text(drop, madrid) == "10/03/2027, sin hora"
    assert upcoming_drops(session, now=midnight + timedelta(hours=23)) == [drop]
    assert upcoming_drops(session, now=midnight + timedelta(hours=24)) == []
    # Al dar una fecha nueva sin decir nada más, la hora cuenta como conocida.
    drops.update_drop(session, drop.id, {"release_at": midnight + timedelta(hours=9)})
    assert drops.release_text(drop, madrid) == "10/03/2027 09:00"
    assert upcoming_drops(session, now=midnight + timedelta(hours=10)) == []
    with pytest.raises(RuleViolation):
        drops.update_drop(session, drop.id, {"release_time_known": None})
