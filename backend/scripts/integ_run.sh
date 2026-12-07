#!/bin/sh
# 통합 실험 worktree 를 api 컨테이너에서 돌린다 (exp/integrated-1206)
cd /workspace/.wt-integrated/backend
export PYTHONPATH=/workspace/.wt-integrated/backend
exec python "$@"
