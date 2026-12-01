"""앱 역할에 alembic_version 읽기 권한 (ADR-0022 §3)

Revision ID: 0014
Revises: 0013

prod 시작 점검(`orbit.api.startup`)이 `orbit_app`으로 DB 리비전을 읽는다. `alembic_version`은
소유자(`orbit_owner`)가 만들어서 권한을 따로 주지 않으면 앱이 읽지 못해 시작을 거부한다.
읽기 권한만 준다. 쓰기는 마이그레이션 전용이다.
"""

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("GRANT SELECT ON alembic_version TO orbit_app")


def downgrade() -> None:
    op.execute("REVOKE SELECT ON alembic_version FROM orbit_app")
