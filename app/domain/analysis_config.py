"""Parámetros del motor de análisis, reunidos en un único sitio.

Los valores por defecto son una propuesta inicial, no una verdad de mercado. Se
cambian con variables ``ANALYSIS__*`` (ver ``docs/OPORTUNIDADES.md``) y se
guardan con cada cálculo para poder repetirlo.
"""

from __future__ import annotations

from dataclasses import dataclass, fields


@dataclass(frozen=True, slots=True)
class AnalysisConfig:
    # Ventanas temporales, en días
    sales_window_days: int = 60
    recent_window_days: int = 30
    listings_window_days: int = 30
    # Evidencia mínima
    min_comparable_sales: int = 3
    min_sales_for_iqr: int = 4
    source_conflict_basis_points: int = 2_500
    # Costes
    return_reserve_basis_points: int = 300
    conservative_cost_uplift_basis_points: int = 1_000
    fee_max_age_days: int = 180
    # Máximo de cada subpuntuación (deben sumar 100)
    margin_points: int = 30
    demand_points: int = 25
    liquidity_points: int = 20
    quality_points: int = 15
    risk_points: int = 10
    # Con qué valor se alcanza el máximo de cada una
    margin_full_basis_points: int = 2_500
    demand_full_sales: int = 10
    liquidity_full_sales: int = 8
    fresh_days: int = 7
    volatility_low_basis_points: int = 1_000
    volatility_high_basis_points: int = 4_000
    # Confianza
    high_confidence_sales: int = 10
    high_confidence_days: int = 14
    high_confidence_spread_basis_points: int = 2_000
    medium_confidence_days: int = 30
    # Bandas: filtros operativos, no probabilidades de éxito
    review_min_score: int = 60
    watch_min_score: int = 35

    def __post_init__(self) -> None:
        for field in fields(self):
            value = getattr(self, field.name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{field.name} debe ser un entero mayor o igual que 0")
        positive = (
            "recent_window_days",
            "listings_window_days",
            "min_comparable_sales",
            "margin_full_basis_points",
            "demand_full_sales",
            "liquidity_full_sales",
        )
        for name in positive:
            if getattr(self, name) < 1:
                raise ValueError(f"{name} debe ser al menos 1")
        if self.min_sales_for_iqr < 4:
            raise ValueError("min_sales_for_iqr debe ser al menos 4")
        if self.recent_window_days > self.sales_window_days:
            raise ValueError("recent_window_days no puede superar sales_window_days")
        if self.fresh_days >= self.sales_window_days:
            raise ValueError("fresh_days debe ser menor que sales_window_days")
        if self.volatility_low_basis_points >= self.volatility_high_basis_points:
            raise ValueError("volatility_low debe ser menor que volatility_high")
        if self.return_reserve_basis_points > 10_000:
            raise ValueError("La reserva por devoluciones no puede superar el 100 %")
        if not self.watch_min_score <= self.review_min_score <= 100:
            raise ValueError("Las bandas deben cumplir watch_min_score <= review_min_score <= 100")
        total = (
            self.margin_points
            + self.demand_points
            + self.liquidity_points
            + self.quality_points
            + self.risk_points
        )
        if total != 100:
            raise ValueError(f"Las subpuntuaciones deben sumar 100, no {total}")
