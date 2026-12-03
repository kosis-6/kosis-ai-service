# ruff: noqa  (실험 기록 스크립트: 돌린 그대로 둔다)
"""템플릿(전제) → 다시 쓴 문장(가설) 함의 점수. 문장 전체 · 문장별 최소 두 가지"""

import json
import re
import sys
import time

import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer

torch.set_num_threads(12)
MODELS = sys.argv[3].split(",")
rows = json.load(open(sys.argv[1], encoding="utf-8"))
SENT = re.compile(r"(?<=[다요])\.\s+|(?<=\))\.\s+")


def sents(t):
    return [s.strip() for s in SENT.split(t) if s.strip()]


out = {}
for name in MODELS:
    tok = AutoTokenizer.from_pretrained(name)
    model = AutoModelForSequenceClassification.from_pretrained(name).eval()
    lab = {v.lower(): int(k) for k, v in model.config.id2label.items()}
    ent = next(i for k, i in lab.items() if k.startswith("entail") or k == "label_0" and False)
    con = next((i for k, i in lab.items() if k.startswith("contra")), None)
    print(name, model.config.id2label, flush=True)

    @torch.no_grad()
    def score(ps, hs):
        res = []
        for i in range(0, len(ps), 16):
            enc = tok(
                ps[i : i + 16],
                hs[i : i + 16],
                return_tensors="pt",
                padding=True,
                truncation=True,
                max_length=512,
            )
            if getattr(model.config, "type_vocab_size", 2) <= 1:
                enc.pop("token_type_ids", None)  # klue-roberta: 문장 구분 ID 를 받지 않음
            pr = model(**enc).logits.softmax(-1)
            res += [(float(x[ent]), float(x[con]) if con is not None else None) for x in pr]
        return res

    t0 = time.time()
    whole = score([r["p"] for r in rows], [r["h"] for r in rows])
    flat = [(i, s) for i, r in enumerate(rows) for s in sents(r["h"])]
    per = score([rows[i]["p"] for i, _ in flat], [s for _, s in flat])
    mins = {}
    for (i, s), (e, c) in zip(flat, per):
        if i not in mins or e < mins[i][0]:
            mins[i] = (e, c, s)
    out[name] = [
        {
            "whole_e": w[0],
            "whole_c": w[1],
            "min_e": mins[i][0],
            "min_c": mins[i][1],
            "min_s": mins[i][2],
        }
        for i, w in enumerate(whole)
    ]
    print(f"  {len(rows)} pairs + {len(flat)} sentences in {time.time() - t0:.1f}s", flush=True)
    json.dump(out, open(sys.argv[2], "w", encoding="utf-8"), ensure_ascii=False)  # 모델마다 저장
