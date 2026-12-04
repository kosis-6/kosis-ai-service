"""평가에 사용할 수치 조회 함수와 예외 문항을 묶는다."""

import re

from scripts.evaluation import oracle_demographics, oracle_households

EXCEPTIONS = {
    "s46": ["지원 지표"],
    "s47": ["인구통계"],
    "s48": ["가구"],
    "s49": ["연수구"],
    "s50": ["지역"],
    "s52": ["광주광역시", "광주시"],
    "s53": ["경상남도 고성군", "강원특별자치도 고성군"],
    "s54": ["2024"],
    "s55": ["2022"],
    "s57": ["2052"],
    "s59": ["충청북도", "충청남도"],
}


ORACLES = {
    name: fn
    for module in (oracle_demographics, oracle_households)
    for name, fn in vars(module).items()
    if re.fullmatch(r"s\d\d", name)
}
