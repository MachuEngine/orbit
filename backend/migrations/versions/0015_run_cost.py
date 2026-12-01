"""run 비용·토큰 기록: `run.cost_usd`, `run.input_tokens`, `run.output_tokens` (ADR-0044 §2)

Revision ID: 0015
Revises: 0014

- 운영 runflow가 run 안 모든 LLM 호출(Agent, Jev)의 합계를 더해 넣는다.
  본문·프롬프트는 저장하지 않는다.
- 비용을 모르는 기존 run과 아직 기록 전인 run은 NULL이다(한도 계산에서는 0으로 본다).
- `run`의 RLS 정책은 그대로다. 앱 역할에는 새 열의 UPDATE 열 권한만 더한다(증분 갱신용).
"""

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE run ADD COLUMN cost_usd numeric, ADD COLUMN input_tokens integer,"
        " ADD COLUMN output_tokens integer"
    )
    op.execute("GRANT UPDATE (cost_usd, input_tokens, output_tokens) ON run TO orbit_app")
    # 한도 검사가 workspace의 최근 run만 훑도록 돕는다
    op.execute("CREATE INDEX run_workspace_created_at ON run (workspace_id, created_at)")


def downgrade() -> None:
    op.execute("DROP INDEX run_workspace_created_at")
    op.execute("ALTER TABLE run DROP COLUMN output_tokens, DROP COLUMN input_tokens")
    op.execute("ALTER TABLE run DROP COLUMN cost_usd")
