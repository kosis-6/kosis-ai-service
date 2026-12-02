"""재검증되지 않은 계산 방법 캐시를 비운다.

기존 dynamic_plans 는 status=ok 만으로 저장되어 질문과 지표·칸이 맞는지 검증되지 않았다.
캐시는 재생성 가능한 계산 경로이므로, 새 검증 흐름을 적용할 때 기존 항목을 폐기한다.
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
    # 삭제된 계산 경로는 안전하게 복원할 수 없다.
    pass
