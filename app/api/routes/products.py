from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import SessionDep
from app.api.schemas import ProductCreate, ProductOut, ProductUpdate, VariantCreate, VariantOut
from app.application import products

router = APIRouter(prefix="/products", tags=["productos"])


@router.get("", response_model=list[ProductOut])
def list_products(session: SessionDep, search: str | None = None):
    return products.list_products(session, search)


@router.post("", response_model=ProductOut, status_code=201)
def create_product(body: ProductCreate, session: SessionDep):
    product = products.create_product(session, **body.model_dump())
    session.commit()
    return product


@router.get("/{product_id}", response_model=ProductOut)
def get_product(product_id: int, session: SessionDep):
    return products.get_product(session, product_id)


@router.patch("/{product_id}", response_model=ProductOut)
def update_product(product_id: int, body: ProductUpdate, session: SessionDep):
    product = products.update_product(session, product_id, body.model_dump(exclude_unset=True))
    session.commit()
    return product


@router.post("/{product_id}/variants", response_model=VariantOut, status_code=201)
def create_variant(product_id: int, body: VariantCreate, session: SessionDep):
    variant = products.create_variant(session, product_id, **body.model_dump())
    session.commit()
    return variant
