"""automatización: tareas, avisos, idempotencia e historial de correcciones

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-21 22:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "notifications",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("dedupe_key", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_attempt_at", sa.DateTime(), nullable=False),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "status IN ('sending', 'sent', 'failed')", name=op.f("ck_notifications_status_valid")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notifications")),
        sa.UniqueConstraint("dedupe_key", name=op.f("uq_notifications_dedupe_key")),
    )
    op.create_index("ix_notifications_sent_at", "notifications", ["sent_at"], unique=False)

    op.create_table(
        "operation_changes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("record_type", sa.String(length=10), nullable=False),
        sa.Column("record_id", sa.Integer(), nullable=False),
        sa.Column("changed_at", sa.DateTime(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("changes", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "kind IN ('status', 'correction', 'limit_override')",
            name=op.f("ck_operation_changes_kind_valid"),
        ),
        sa.CheckConstraint(
            "record_type IN ('purchase', 'sale')",
            name=op.f("ck_operation_changes_record_type_valid"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_operation_changes")),
    )
    op.create_index(
        "ix_operation_changes_record",
        "operation_changes",
        ["record_type", "record_id"],
        unique=False,
    )

    op.create_table(
        "system_flags",
        sa.Column("key", sa.String(length=50), nullable=False),
        sa.Column("value", sa.String(length=200), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_system_flags")),
    )
    op.create_table(
        "task_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("task_key", sa.String(length=50), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("message", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN ('running', 'ok', 'failed', 'timeout', 'skipped')",
            name=op.f("ck_task_runs_status_valid"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_task_runs")),
    )
    op.create_index(
        "ix_task_runs_task_started", "task_runs", ["task_key", "started_at"], unique=False
    )

    op.create_table(
        "task_states",
        sa.Column("key", sa.String(length=50), nullable=False),
        sa.Column("paused", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_started_at", sa.DateTime(), nullable=True),
        sa.Column("last_finished_at", sa.DateTime(), nullable=True),
        sa.Column("last_status", sa.String(length=10), nullable=True),
        sa.Column("last_message", sa.Text(), nullable=True),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False),
        sa.Column("next_run_at", sa.DateTime(), nullable=True),
        sa.Column("lease_id", sa.String(length=32), nullable=True),
        sa.Column("lease_until", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_task_states")),
    )
    op.create_table(
        "simulated_decisions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("opportunity_id", sa.Integer(), nullable=False),
        sa.Column("decision", sa.String(length=10), nullable=False),
        sa.Column("decided_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "decision IN ('buy', 'skip')", name=op.f("ck_simulated_decisions_decision_valid")
        ),
        sa.ForeignKeyConstraint(
            ["opportunity_id"],
            ["opportunities.id"],
            name=op.f("fk_simulated_decisions_opportunity_id_opportunities"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_simulated_decisions")),
        sa.UniqueConstraint("opportunity_id", name=op.f("uq_simulated_decisions_opportunity_id")),
    )
    op.add_column(
        "market_observations", sa.Column("event_key", sa.String(length=64), nullable=True)
    )
    op.create_index(
        "uq_market_observations_event_key", "market_observations", ["event_key"], unique=True
    )

    op.add_column("purchases", sa.Column("idempotency_key", sa.String(length=64), nullable=True))
    op.create_index("uq_purchases_idempotency_key", "purchases", ["idempotency_key"], unique=True)

    op.add_column("sales", sa.Column("idempotency_key", sa.String(length=64), nullable=True))
    op.create_index("uq_sales_idempotency_key", "sales", ["idempotency_key"], unique=True)

    op.add_column("sources", sa.Column("last_attempt_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    """Se niega si hay historial de operaciones: el esquema anterior lo perdería."""
    count = op.get_bind().scalar(sa.text("SELECT count(*) FROM operation_changes"))
    if count:
        raise RuntimeError(
            f"Hay {count} cambios de compras y ventas en el historial que se perderían; "
            "restaura una copia de seguridad anterior a la migración 0004"
        )
    op.drop_column("sources", "last_attempt_at")

    op.drop_index("uq_sales_idempotency_key", table_name="sales")
    op.drop_column("sales", "idempotency_key")

    op.drop_index("uq_purchases_idempotency_key", table_name="purchases")
    op.drop_column("purchases", "idempotency_key")

    op.drop_index("uq_market_observations_event_key", table_name="market_observations")
    op.drop_column("market_observations", "event_key")

    op.drop_table("simulated_decisions")
    op.drop_table("task_states")
    op.drop_index("ix_task_runs_task_started", table_name="task_runs")

    op.drop_table("task_runs")
    op.drop_table("system_flags")
    op.drop_index("ix_operation_changes_record", table_name="operation_changes")

    op.drop_table("operation_changes")
    op.drop_index("ix_notifications_sent_at", table_name="notifications")

    op.drop_table("notifications")
