"""Allow physical control routes without a shop or publishing binding."""

from alembic import op

revision = "0138_device_routes_no_shop"
down_revision = "0137_github_download"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("device_routes", "shop_pk", schema="publishing", nullable=True)
    op.alter_column(
        "device_routes", "binding_version", schema="publishing", nullable=True
    )


def downgrade() -> None:
    # PostgreSQL will reject this if independent routes exist. Never invent
    # a shop, change a binding, or delete a phone in order to roll back.
    op.alter_column(
        "device_routes", "binding_version", schema="publishing", nullable=False
    )
    op.alter_column("device_routes", "shop_pk", schema="publishing", nullable=False)
