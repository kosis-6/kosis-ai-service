"""BERT(NLI) 관문 실험 그림 두 장 (docs/bert_nli_*.png). 입력은 bert_20261203/ 의 점수 파일
python docs/bert_nli_draw.py backend/eval/results/llm_wording_20261202/bert_20261203 docs"""
import json
import random
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

plt.rcParams.update({"font.family": "Malgun Gothic", "axes.unicode_minus": False, "font.size": 11})
SRC, OUT = Path(sys.argv[1]), Path(sys.argv[2])
THRESHOLD = 0.2
FLOOR = 1e-4  # 0 은 로그 눈금에 못 그리므로 이 값으로
GREEN, PINK, BLUE, GREY = "#3e9a55", "#e0809a", "#3b78c4", "#5d5570"

rows = json.loads((SRC / "eval.json").read_text(encoding="utf-8"))
out = json.loads((SRC / "nli_out.json").read_text(encoding="utf-8"))
rel = json.loads((SRC / "eval_rel.json").read_text(encoding="utf-8"))
relo = json.loads((SRC / "nli_rel.json").read_text(encoding="utf-8"))
KLUE = "Huffon/klue-roberta-base-nli"
for j, s in enumerate(rel):  # 지난해 → 연도 보정 점수
    out[KLUE][s["orig"]] = relo[KLUE][j]
sel = [
    (r, max(s["min_e"], FLOOR))
    for r, s in zip(rows, out[KLUE])
    if r["rule_ok"] and (r["src"] == "syn" or not r["k"].startswith("dash"))
]

# 1. 점수 분포
groups = [("E", "맞는 문장", GREEN), ("R", "사실이지만\n템플릿에 없는 말", BLUE), ("X", "틀린 문장", PINK)]
rng = random.Random(7)
fig, ax = plt.subplots(figsize=(9, 3.8), dpi=150)
for y, (lab, name, color) in enumerate(groups):
    vals = [v for r, v in sel if r["label"] == lab]
    ax.scatter(vals, [y + rng.uniform(-0.22, 0.22) for _ in vals], s=26, color=color, alpha=0.75,
               edgecolors="white", linewidths=0.5)
    ax.text(1.6, y, f"{len(vals)}개", va="center", color=GREY)
ax.axvline(THRESHOLD, color=GREY, linestyle="--", linewidth=1.2)
ax.text(THRESHOLD * 1.08, -0.5, "문턱 0.2", color=GREY)
ax.text(1.2e-4, 2.45, "← 템플릿으로 돌아감", color=GREY, fontsize=10)
ax.text(0.98, 2.45, "통과 →", color=GREY, fontsize=10, ha="right")
ax.set_xscale("log")
ax.set_xlim(8e-5, 3)
ax.set_ylim(-0.6, 2.75)
ax.set_yticks(range(len(groups)), [g[1] for g in groups])
ax.set_xticks([1e-4, 1e-3, 1e-2, 1e-1, 1], ["0.0001 이하", "0.001", "0.01", "0.1", "1"])
ax.set_xlabel("klue 함의 점수 (다시 쓴 문장 중 가장 낮은 문장)")
ax.set_title("규칙 검증을 통과한 문장의 klue 점수", loc="left", fontsize=13)
for side in ("top", "right"):
    ax.spines[side].set_visible(False)
fig.tight_layout()
fig.savefig(OUT / "bert_nli_scores.png")

# 2. 문턱에 따른 득실
ts = [10 ** (k / 20) for k in range(-80, 0)]  # 문턱 1 은 모든 문장을 버리므로 뺀다
E = [v for r, v in sel if r["label"] == "E"]
X = [v for r, v in sel if r["label"] == "X"]
caught = [100 * sum(v < t for v in X) / len(X) for t in ts]
dropped = [100 * sum(v < t for v in E) / len(E) for t in ts]
fig, ax = plt.subplots(figsize=(9, 3.8), dpi=150)
ax.step(ts, caught, where="post", color=PINK, linewidth=2, label=f"잡는 틀린 문장 (전체 {len(X)}개 중)")
ax.step(ts, dropped, where="post", color=GREEN, linewidth=2, label=f"버리는 맞는 문장 (전체 {len(E)}개 중)")
ax.axvline(THRESHOLD, color=GREY, linestyle="--", linewidth=1.2)
c = sum(v < THRESHOLD for v in X)
d = sum(v < THRESHOLD for v in E)
ax.annotate(f"{c}/{len(X)} ({100 * c / len(X):.0f}%)", (THRESHOLD, 100 * c / len(X)),
            xytext=(10, 8), textcoords="offset points", color=PINK)
ax.annotate(f"{d}/{len(E)} ({100 * d / len(E):.0f}%)", (THRESHOLD, 100 * d / len(E)),
            xytext=(10, 6), textcoords="offset points", color=GREEN)
ax.set_xscale("log")
ax.set_xlim(1e-4, 1)
ax.set_ylim(0, 105)
ax.set_xticks([1e-4, 1e-3, 1e-2, 1e-1, 1], ["0.0001", "0.001", "0.01", "0.1", "1"])
ax.set_ylabel("%")
ax.set_xlabel("문턱 (이보다 낮으면 템플릿으로)")
ax.set_title("문턱을 바꾸면 (klue, 실사용 조건)", loc="left", fontsize=13)
ax.legend(frameon=False, loc="upper left")
for side in ("top", "right"):
    ax.spines[side].set_visible(False)
fig.tight_layout()
fig.savefig(OUT / "bert_nli_threshold.png")
print("ok", len(E), len(X))
