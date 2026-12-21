from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.orm import Session

from app.infrastructure.database.models import (
    Drop,
    FinancialRecordDeletionError,
    InventoryLot,
    MarketObservation,
    Product,
    Purchase,
    Sale,
    Source,
    Variant,
)

T0 = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)


def _product_with_variant(session: Session) -> tuple[Product, Variant]:
    product = Product(brand="Marca", name="Modelo", category="sneakers")
    variant = Variant(product=product, sku="SKU-1", size="EU 42", region="EU")
    session.add_all([product, variant])
    session.flush()
    return product, variant


def _source(session: Session) -> Source:
    source = Source(name="Fuente", source_type="manual_import")
    session.add(source)
    session.flush()
    return source


def test_create_product_and_variant(session: Session) -> None:
    product, variant = _product_with_variant(session)
    session.commit()
    stored = session.scalar(select(Product).where(Product.id == product.id))
    assert stored is not None
    assert [v.size for v in stored.variants] == ["EU 42"]
    assert variant.product_id == product.id
    assert stored.created_at.tzinfo is UTC


def test_unknown_category_is_null_not_invented(session: Session) -> None:
    product = Product(brand="Marca", name="Sin categoría")
    session.add(product)
    session.commit()
    assert product.category is None


def test_negative_price_rejected_by_database(session: Session) -> None:
    _, variant = _product_with_variant(session)
    source = _source(session)
    session.add(
        MarketObservation(
            variant_id=variant.id,
            source_id=source.id,
            observed_at=T0,
            price_minor=-100,
            currency="EUR",
            observation_type="active_listing",
        )
    )
    with pytest.raises(IntegrityError, match="price_positive"):
        session.flush()


def test_invalid_enum_and_currency_rejected(session: Session) -> None:
    _, variant = _product_with_variant(session)
    source = _source(session)
    session.add(
        MarketObservation(
            variant_id=variant.id,
            source_id=source.id,
            observed_at=T0,
            price_minor=100,
            currency="EUR",
            observation_type="listing",
        )
    )
    with pytest.raises(IntegrityError, match="observation_type_valid"):
        session.flush()
    session.rollback()
    _, variant = _product_with_variant(session)
    session.add(Drop(product_id=variant.product_id, source_id=_source(session).id, currency="eur"))
    with pytest.raises(IntegrityError, match="currency_iso"):
        session.flush()


def test_datetimes_stored_in_utc_and_naive_rejected(session: Session) -> None:
    _, variant = _product_with_variant(session)
    source = _source(session)
    madrid = timezone(timedelta(hours=1))
    obs = MarketObservation(
        variant_id=variant.id,
        source_id=source.id,
        observed_at=datetime(2026, 11, 1, 11, 0, tzinfo=madrid),
        price_minor=100,
        currency="EUR",
        observation_type="ask",
    )
    session.add(obs)
    session.commit()
    session.expire_all()
    assert session.get(MarketObservation, obs.id).observed_at == T0

    session.add(
        MarketObservation(
            variant_id=variant.id,
            source_id=source.id,
            observed_at=datetime(2026, 11, 1),
            price_minor=100,
            currency="EUR",
            observation_type="ask",
        )
    )
    with pytest.raises(StatementError, match="zona horaria"):
        session.flush()


def _purchase_lot_sale(session: Session) -> tuple[Purchase, InventoryLot, Sale]:
    _, variant = _product_with_variant(session)
    purchase = Purchase(
        variant=variant, quantity=1, unit_purchase_price_minor=12000, status="received"
    )
    lot = InventoryLot(
        purchase=purchase,
        variant=variant,
        quantity_acquired=1,
        quantity_available=0,
        unit_cost_basis_minor=12500,
    )
    sale = Sale(
        inventory_lot=lot,
        quantity=1,
        gross_sale_minor=18000,
        status="completed",
        sold_at=T0,
        settled_at=T0,
    )
    session.add_all([purchase, lot, sale])
    session.commit()
    return purchase, lot, sale


@pytest.mark.parametrize("target", [0, 1, 2])
def test_purchases_lots_and_sales_cannot_be_deleted(session: Session, target: int) -> None:
    records = _purchase_lot_sale(session)
    session.delete(records[target])
    with pytest.raises(FinancialRecordDeletionError):
        session.flush()
    session.rollback()
    assert session.scalar(select(Sale)) is not None


def test_deleting_variant_with_history_is_blocked(session: Session) -> None:
    purchase, _, _ = _purchase_lot_sale(session)
    session.delete(purchase.variant)
    with pytest.raises(IntegrityError, match="FOREIGN KEY"):
        session.flush()
    session.rollback()
    assert session.scalar(select(Purchase)) is not None


def test_lot_available_quantity_cannot_exceed_acquired(session: Session) -> None:
    purchase, _, _ = _purchase_lot_sale(session)
    session.add(
        InventoryLot(
            purchase=purchase,
            variant=purchase.variant,
            quantity_acquired=1,
            quantity_available=2,
            unit_cost_basis_minor=100,
        )
    )
    with pytest.raises(IntegrityError, match="quantity_available_range"):
        session.flush()
