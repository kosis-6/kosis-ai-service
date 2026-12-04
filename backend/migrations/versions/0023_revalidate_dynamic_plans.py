"""검증하지 않은 계산 방법 캐시를 비운다.

기존 dynamic_plans는 status가 ok라는 것만 보고 저장돼 질문과 지표, 칸이 맞는지 검증되지 않았다. 다시
만들 수 있는 캐시이므로 기존 항목을 버린다.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("DELETE FROM app.dynamic_plans")


def downgrade() -> None:
    pass
