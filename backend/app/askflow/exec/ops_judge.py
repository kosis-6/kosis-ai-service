"""판정 · 관계: 예/아니오 · 구간 나누기(범용 기준) · 합칠 수 없는 비교의 방향 세기 · 상관.

compare_pairs_direction (결정: 비율이라 합칠 수 없는 비교):
짝마다 A와 B를 비교해 A가 큰 짝 · 작은 짝 · 같은 짝을 센다. 값 = A가 큰 짝 수, 글 = 세 수.
"""

from app.askflow.exec.align import pairs
from app.askflow.exec.frame import Frame, Key
from app.askflow.exec.ops_rank import CMP


def yes_no(f, args):
    a = f[0]
    ((op, ref),) = args["condition"].items()
    out = a.derive({}, kind="bool", unit="")
    if isinstance(ref, Frame):
        got, _ = pairs(a, ref)
    else:
        got = [(k, v, float(ref)) for k, v in a.cells.items()]
    for k, x, y in got:
        if x is None or y is None:
            out.cells[k] = None
            out.text[k] = "판단할 수 없음"
            continue
        ok = CMP[op](x, y)
        out.cells[k] = 1.0 if ok else 0.0
        out.text[k] = "예" if ok else "아니오"
    return out


def classify(f, args):
    a = f[0]
    th, labels = args["thresholds"], args["labels"]
    out = a.derive({}, kind="label", unit="")
    for k, v in a.cells.items():
        out.cells[k] = v
        out.text[k] = "판단할 수 없음" if v is None else labels[sum(1 for t in th if v >= t)]
    return out


def compare_pairs_direction(f, args):
    a, b = f
    got, missing = pairs(a, b)
    more = less = same = 0
    for _, x, y in got:
        if x is None or y is None:
            continue
        more, less, same = more + (x > y), less + (x < y), same + (x == y)
    out = a.derive({Key(): float(more)}, kind="number", unit="쌍")
    out.text = {Key(): f"A가 큰 짝 {more} · 작은 짝 {less} · 같은 짝 {same}"}
    out.missing = [*out.missing, *missing]
    return out


def correlation(f, args):
    got, _ = pairs(f[0], f[1])
    xs = [(x, y) for _, x, y in got if x is not None and y is not None]
    r = None
    if len(xs) >= 3:
        n = len(xs)
        mx, my = sum(x for x, _ in xs) / n, sum(y for _, y in xs) / n
        sxy = sum((x - mx) * (y - my) for x, y in xs)
        sx = sum((x - mx) ** 2 for x, _ in xs) ** 0.5
        sy = sum((y - my) ** 2 for _, y in xs) ** 0.5
        r = sxy / (sx * sy) if sx and sy else None
    out = f[0].derive({Key(): r}, kind="number", unit="")
    out.text = {Key(): f"짝 {len(xs)}개로 계산 (상관은 인과가 아님)"}
    return out


OPS = {
    "yes_no": yes_no,
    "classify": classify,
    "compare_pairs_direction": compare_pairs_direction,
    "correlation": correlation,
}
