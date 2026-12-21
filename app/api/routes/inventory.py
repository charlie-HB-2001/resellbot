"""Compras, existencias y ventas del modo activo (simulación o real)."""

from __future__ import annotations

import json

from fastapi import APIRouter
from sqlalchemy.orm import Session

from app.api.deps import SessionDep, SettingsDep, SimulationDep
from app.api.schemas import (
    CurrencySummaryOut,
    InventorySummaryOut,
    LotOut,
    OperationChangeOut,
    PurchaseCorrection,
    PurchaseCreate,
    PurchaseOut,
    PurchaseStatusUpdate,
    ResultsOut,
    SaleCorrection,
    SaleCreate,
    SaleOut,
    SaleResultOut,
    SaleUpdate,
)
from app.application import inventory
from app.application.history import list_changes
from app.application.results import compare_results
from app.domain.models import RecordType
from app.infrastructure.database.models import Sale

router = APIRouter(tags=["inventario"])


def _sale_out(sale: Sale) -> SaleOut:
    out = SaleOut.model_validate(sale)
    out.realized_profit_minor = inventory.sale_realized_profit(sale)
    return out


def _history(session: Session, record_type: RecordType, record_id: int) -> list[OperationChangeOut]:
    return [
        OperationChangeOut(
            changed_at=change.changed_at,
            kind=change.kind,
            changes=json.loads(change.changes),
            reason=change.reason,
        )
        for change in list_changes(session, record_type, record_id)
    ]


@router.get("/purchases", response_model=list[PurchaseOut])
def list_purchases(session: SessionDep, simulation: SimulationDep):
    return inventory.list_purchases(session, simulation=simulation)


@router.post("/purchases", response_model=PurchaseOut, status_code=201)
def create_purchase(
    body: PurchaseCreate, session: SessionDep, simulation: SimulationDep, settings: SettingsDep
):
    """Anota una compra hecha por el usuario. No compra nada."""
    purchase = inventory.create_purchase(
        session, simulation=simulation, limits=settings.capital, **body.model_dump()
    )
    session.commit()
    return purchase


@router.patch("/purchases/{purchase_id}", response_model=PurchaseOut)
def change_purchase_status(
    purchase_id: int,
    body: PurchaseStatusUpdate,
    session: SessionDep,
    simulation: SimulationDep,
    settings: SettingsDep,
):
    purchase = inventory.change_purchase_status(
        session,
        purchase_id,
        body.status,
        simulation=simulation,
        condition=body.condition,
        limits=settings.capital,
        ignore_limits=body.ignore_limits,
    )
    session.commit()
    return purchase


@router.post("/purchases/{purchase_id}/corrections", response_model=PurchaseOut)
def correct_purchase(
    purchase_id: int, body: PurchaseCorrection, session: SessionDep, simulation: SimulationDep
):
    """Corrige un dato mal anotado. Conserva el valor anterior y el motivo."""
    changes = body.model_dump(exclude_unset=True, exclude={"reason"})
    purchase = inventory.correct_purchase(
        session, purchase_id, changes, reason=body.reason, simulation=simulation
    )
    session.commit()
    return purchase


@router.get("/purchases/{purchase_id}/history")
def purchase_history(purchase_id: int, session: SessionDep) -> list[OperationChangeOut]:
    return _history(session, RecordType.PURCHASE, purchase_id)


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


@router.get("/sales/results")
def sale_results(session: SessionDep, simulation: SimulationDep) -> ResultsOut:
    """Beneficio realizado de las ventas cobradas frente al estimado al comprar."""
    report = compare_results(session, simulation=simulation)
    totals = ("currency", "estimated_profit_minor", "realized_profit_minor", "difference_minor")
    counts = ("below_estimate", "without_estimate", "refunded")
    return ResultsOut(
        simulation_mode=simulation,
        **{name: getattr(report, name) for name in (*totals, *counts)},
        results=[
            SaleResultOut(
                sale_id=result.sale.id,
                **{
                    name: getattr(result, name)
                    for name in SaleResultOut.model_fields
                    if name != "sale_id"
                },
            )
            for result in report.results
        ],
    )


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


@router.post("/sales/{sale_id}/corrections")
def correct_sale(
    sale_id: int, body: SaleCorrection, session: SessionDep, simulation: SimulationDep
) -> SaleOut:
    """Corrige un dato mal anotado, también de una venta liquidada. Deja historial."""
    changes = body.model_dump(exclude_unset=True, exclude={"reason"})
    sale = inventory.correct_sale(
        session, sale_id, changes, reason=body.reason, simulation=simulation
    )
    session.commit()
    return _sale_out(sale)


@router.get("/sales/{sale_id}/history")
def sale_history(sale_id: int, session: SessionDep) -> list[OperationChangeOut]:
    return _history(session, RecordType.SALE, sale_id)
