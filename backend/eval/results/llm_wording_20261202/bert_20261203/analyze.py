# ruff: noqa  (실험 기록 스크립트: 돌린 그대로 둔다)
import collections
import json
import sys

rows = json.load(open(sys.argv[1], encoding="utf-8"))
out = json.load(open(sys.argv[2], encoding="utf-8"))


def auc(pos, neg):  # pos 가 높아야 함 (E), neg 낮아야 함 (X)
    w = sum((p > n) + 0.5 * (p == n) for p in pos for n in neg)
    return w / (len(pos) * len(neg))


for name, sc in out.items():
    print(f"\n######## {name.split('/')[-1]}")
    for mode in ("whole_e", "min_e"):
        E = [s[mode] for r, s in zip(rows, sc) if r["label"] == "E"]
        X = [s[mode] for r, s in zip(rows, sc) if r["label"] == "X"]
        Xr = [s[mode] for r, s in zip(rows, sc) if r["label"] == "X" and r["src"] == "real"]
        Xs = [s[mode] for r, s in zip(rows, sc) if r["label"] == "X" and r["src"] == "syn"]
        Rr = [s[mode] for r, s in zip(rows, sc) if r["label"] == "R"]
        t = sorted(E)[len(E) // 10]  # E 의 10% 를 버리는 문턱
        rej = lambda v: sum(x < t for x in v)
        kinds = collections.Counter(
            r.get("kind") for r, s in zip(rows, sc) if r["src"] == "syn" and s[mode] < t
        )
        print(
            f"  [{mode}] AUC(E vs X)={auc(E, X):.3f} real={auc(E, Xr):.3f} syn={auc(E, Xs):.3f} | 문턱 {t:.3f}: "
            f"X 잡음 {rej(X)}/{len(X)} (실제 {rej(Xr)}/{len(Xr)}, 합성 {rej(Xs)}/{len(Xs)} {dict(kinds)}), R 걸림 {rej(Rr)}/{len(Rr)}"
        )
        for r, s in zip(rows, sc):
            if r["label"] == "X" and r["rule_ok"] and r["src"] == "real":
                print(
                    f"     규칙 통과 오답 {r['k']:18s} {s[mode]:.3f} {'잡음' if s[mode] < t else '놓침'}"
                )
