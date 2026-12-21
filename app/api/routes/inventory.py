"""Compras, existencias y ventas del modo activo (simulación o real)."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import SessionDep, SimulationDep
from app.api.schemas import (
    CurrencySummaryOut,
    InventorySummaryOut,
    LotOut,
    PurchaseCreate,
    PurchaseOut,
    PurchaseStatusUpdate,
    SaleCreate,
    SaleOut,
    SaleUpdate,
)
from app.application import inventory
from app.infrastructure.database.models import Sale

router = APIRouter(tags=["inventario"])


def _sale_out(sale: Sale) -> SaleOut:
    out = SaleOut.model_validate(sale)
    out.realized_profit_minor = inventory.sale_realized_profit(sale)
    return out


@router.get("/purchases", response_model=list[PurchaseOut])
def list_purchases(session: SessionDep, simulation: SimulationDep):
    return inventory.list_purchases(session, simulation=simulation)


@router.post("/purchases", response_model=PurchaseOut, status_code=201)
def create_purchase(body: PurchaseCreate, session: SessionDep, simulation: SimulationDep):
    """Anota una compra hecha por el usuario. No compra nada."""
    purchase = inventory.create_purchase(session, simulation=simulation, **body.model_dump())
    session.commit()
    return purchase


@router.patch("/purchases/{purchase_id}", response_model=PurchaseOut)
def change_purchase_status(
    purchase_id: int, body: PurchaseStatusUpdate, session: SessionDep, simulation: SimulationDep
):
    purchase = inventory.change_purchase_status(
        session, purchase_id, body.status, simulation=simulation, condition=body.condition
    )
    session.commit()
    return purchase


@router.get("/inventory", response_model=list[LotOut])
def list_inventory(session: SessionDep, simulation: SimulationDep, include_empty: bool = False):
    return inventory.list_lots(session, simulation=simulation, only_available=not include_empty)


@router.get("/inventory/summary")
def inventory_summary(session: SessionDep, simulation: SimulationDep) -> InventorySummaryOut:
    totals = inventory.inventory_summary(session, simulation=simulation)
    return InventorySummaryOut(
        simulation_mode=simulation, totals=[CurrencySummaryOut.model_validate(t) for t in totals]
    )


@router.get("/sales")
def list_sales(session: SessionDep, simulation: SimulationDep) -> list[SaleOut]:
    return [_sale_out(sale) for sale in inventory.list_sales(session, simulation=simulation)]


@router.post("/sales", status_code=201)
def create_sale(body: SaleCreate, session: SessionDep, simulation: SimulationDep) -> SaleOut:
    """Anota un anuncio o venta hechos por el usuario. No publica ni vende nada."""
    sale = inventory.create_sale(session, simulation=simulation, **body.model_dump())
    session.commit()
    return _sale_out(sale)


@router.patch("/sales/{sale_id}")
def update_sale(
    sale_id: int, body: SaleUpdate, session: SessionDep, simulation: SimulationDep
) -> SaleOut:
    changes = body.model_dump(exclude_unset=True, exclude={"restock"})
    sale = inventory.update_sale(
        session, sale_id, changes, simulation=simulation, restock=body.restock
    )
    session.commit()
    return _sale_out(sale)
