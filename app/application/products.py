"""Casos de uso de productos y variantes. El llamador hace ``commit``."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.application.errors import (
    ConflictError,
    RuleViolation,
    check_changes,
    clean_text,
    get_or_fail,
    require_text,
)
from app.domain.models import Category, SizeError, normalize_size
from app.infrastructure.database.models import Product, Variant


def _ensure_unique_product(
    session: Session, brand: str, name: str, exclude_id: int | None = None
) -> None:
    existing = session.scalar(
        select(Product).where(
            func.lower(Product.brand) == brand.lower(),
            func.lower(Product.name) == name.lower(),
            Product.id != (exclude_id or 0),
        )
    )
    if existing is not None:
        raise ConflictError(f"Ya existe {brand} {name} (id {existing.id})")


def create_product(
    session: Session,
    *,
    brand: str,
    name: str,
    category: Category | None = None,
    description: str | None = None,
) -> Product:
    brand, name = require_text(brand, "La marca"), require_text(name, "El nombre")
    _ensure_unique_product(session, brand, name)
    product = Product(
        brand=brand,
        name=name,
        category=Category(category).value if category else None,
        description=description,
    )
    session.add(product)
    session.flush()
    return product


def update_product(session: Session, product_id: int, changes: dict[str, Any]) -> Product:
    check_changes(changes, ("brand", "name", "category", "description"), ("brand", "name"))
    product = get_product(session, product_id)
    brand = require_text(changes.get("brand", product.brand), "La marca")
    name = require_text(changes.get("name", product.name), "El nombre")
    _ensure_unique_product(session, brand, name, exclude_id=product.id)
    product.brand, product.name = brand, name
    if "category" in changes:
        category = changes["category"]
        product.category = Category(category).value if category else None
    if "description" in changes:
        product.description = changes["description"]
    session.flush()
    return product


def get_product(session: Session, product_id: int) -> Product:
    return get_or_fail(session, Product, product_id, "un producto")


def list_products(session: Session, search: str | None = None) -> list[Product]:
    query = select(Product).options(selectinload(Product.variants))
    if text := clean_text(search):
        query = query.where(
            (Product.brand + " " + Product.name).icontains(text, autoescape=True)
            | Product.variants.any(Variant.sku.icontains(text, autoescape=True))
        )
    return list(session.scalars(query.order_by(Product.brand, Product.name)))


def _checked_variant(
    session: Session,
    product: Product,
    size: str,
    sku: str | None,
    colorway: str | None,
    region: str | None,
    exclude_id: int = 0,
) -> dict[str, str | None]:
    """Los datos normalizados, si no chocan con otro producto ni con otra variante."""
    try:
        size = normalize_size(size)
    except SizeError as exc:
        raise RuleViolation(str(exc)) from exc
    sku = sku.upper() if (sku := clean_text(sku)) else None
    colorway, region = clean_text(colorway), clean_text(region)
    if sku:
        owner = session.scalar(
            select(Variant).where(Variant.sku == sku, Variant.product_id != product.id)
        )
        if owner is not None:
            raise ConflictError(
                f"El SKU {sku} ya pertenece a otro producto "
                f"({owner.product.brand} {owner.product.name})"
            )
    duplicate = session.scalar(
        select(Variant).where(
            Variant.id != exclude_id,
            Variant.product_id == product.id,
            Variant.size == size,
            Variant.sku.is_not_distinct_from(sku),
            Variant.colorway.is_not_distinct_from(colorway),
            Variant.region.is_not_distinct_from(region),
        )
    )
    if duplicate is not None:
        raise ConflictError(f"Esa variante ya existe (id {duplicate.id})")
    return {"size": size, "sku": sku, "colorway": colorway, "region": region}


def create_variant(
    session: Session,
    product_id: int,
    *,
    size: str,
    sku: str | None = None,
    colorway: str | None = None,
    region: str | None = None,
) -> Variant:
    product = get_product(session, product_id)
    values = _checked_variant(session, product, size, sku, colorway, region)
    variant = Variant(product=product, **values)
    session.add(variant)
    session.flush()
    return variant


def update_variant(session: Session, variant_id: int, changes: dict[str, Any]) -> Variant:
    """Corrige los datos de una variante. Conserva sus precios, compras y oportunidades."""
    fields = ("size", "sku", "colorway", "region")
    check_changes(changes, fields, ("size",))
    variant = get_variant(session, variant_id)
    current = {name: getattr(variant, name) for name in fields}
    values = _checked_variant(
        session, variant.product, **(current | changes), exclude_id=variant.id
    )
    for name, value in values.items():
        setattr(variant, name, value)
    session.flush()
    return variant


def get_variant(session: Session, variant_id: int) -> Variant:
    return get_or_fail(session, Variant, variant_id, "una variante")


def variant_label(variant: Variant) -> str:
    parts = [f"{variant.product.brand} {variant.product.name}", variant.size]
    parts += [part for part in (variant.colorway, variant.sku) if part]
    return " · ".join(parts)
