"""인구·출생·사망 등 인구통계 평가 문항의 값과 근거를 조회한다."""

from scripts.evaluation import oracle_data


def s01():
    v = oracle_data.one(
        "DT_1B8000H", year=2025, region_code=oracle_data.INCHEON, item_nm=oracle_data.MARRIAGE
    )
    return dict(
        values=[("인천 혼인 건수", v, 0)],
        cond=["인천광역시", "2025", "혼인 건수"],
        basis="DT_1B8000H 혼인건수, 인천 2025",
    )


def s02():
    codes = oracle_data.gu_codes(oracle_data.SEOUL, 2023)
    vals = {oracle_data.name_of(c): oracle_data.pop(2023, c, ages=(20, 29)) for c in codes}
    top, low = max(vals, key=vals.get), min(vals, key=vals.get)
    return dict(
        values=[(k, v, 0) for k, v in vals.items()],
        names=[],
        cond=["서울특별시", "2023", "20대"],
        basis=f"주민등록인구 2023 서울 {len(codes)}개 구, 20~29세 합 (최대 {top}, 최소 {low})",
    )


def s03():
    v = oracle_data.one("INH_1B8000F_01", year=2025, c1_nm="합계출산율(명)")
    return dict(
        values=[("합계출산율", v, 3)],
        cond=["전국", "2025", "합계출산율"],
        basis="INH_1B8000F_01 합계출산율 2025",
    )


def s04():
    v = oracle_data.one(
        "DT_1BB0002", year=2024, region_code=oracle_data.BUSAN, item_nm="다문화 혼인 건수(건)"
    )
    return dict(
        values=[("부산 다문화 혼인", v, 0)],
        cond=["부산광역시", "2024", "다문화 혼인"],
        basis="DT_1BB0002 다문화 혼인 건수, 부산 2024",
    )


def s05():
    c = oracle_data.code_of("시흥시", "경기도")
    v = oracle_data.one("DT_1BB0006", year=2021, region_code=c, item_nm="다문화 출생아수(명)")
    return dict(
        values=[("시흥시 다문화 출생아", v, 0)],
        cond=["시흥시", "2021", "다문화 출생"],
        basis="DT_1BB0006 다문화 출생아수, 경기 시흥시 2021",
    )


def s06():
    h = oracle_data.one("DT_1B83A05", year=2022, region_code=oracle_data.DAEGU, item_nm="남편")
    w = oracle_data.one("DT_1B83A05", year=2022, region_code=oracle_data.DAEGU, item_nm="아내")
    return dict(
        values=[("남편", h, 2), ("아내", w, 2)],
        cond=["대구광역시", "2022", "초혼연령"],
        notice=["남편", "아내"],
        basis="DT_1B83A05 평균초혼연령 남편·아내, 대구 2022",
    )


def s07():
    c = oracle_data.code_of("강남구", "서울특별시")
    v = oracle_data.one("DT_1B81A23", year=2020, region_code=c, item_nm="합계출산율")
    return dict(
        values=[("강남구 합계출산율", v, 3)],
        cond=["강남구", "2020", "합계출산율"],
        notice=["합계출산율"],
        basis="DT_1B81A23 합계출산율, 서울 강남구 2020 ('합계출생율' → 합계출산율)",
    )


def s08():
    v = oracle_data.pop(2025, oracle_data.code_of("유성구", "대전광역시"), ages=(6, 11))
    return dict(
        values=[("유성구 6~11세", v, 0)],
        cond=["유성구", "2025", "6~11세"],
        basis="주민등록인구 2025 대전 유성구 6~11세 합",
    )


def s09():
    codes = [oracle_data.DAEJEON, oracle_data.SEJONG, oracle_data.CHUNGBUK, oracle_data.CHUNGNAM]
    vals = oracle_data.by_region("DT_1BB0002", codes, year=2024, item_nm="다문화 혼인 건수(건)")
    return dict(
        values=[("합계", sum(vals.values()), 0)] + [(k, v, 0) for k, v in vals.items()],
        cond=["충청권", "2024", "다문화 혼인"],
        notice=list(vals),
        basis="DT_1BB0002 2024 대전+세종+충북+충남 다문화 혼인 건수 합",
    )


def s10():
    v = oracle_data.facts(
        "DT_1B81A12",
        year=2025,
        region_code=oracle_data.GYEONGGI,
        item_nm="계",
        c2_nm="계",
        c3_nm=oracle_data.THIRD_PLUS,
    ).value.sum()
    return dict(
        values=[("경기 셋째 이상", v, 0)],
        cond=["경기도", "2025", "셋째 이상"],
        basis="DT_1B81A12 2025 경기 성별 계·연령 계, 출산순위 3아~8아이상 합",
    )


def s11():
    vals = oracle_data.by_region(
        "DT_1B8000H",
        [oracle_data.SEOUL, oracle_data.INCHEON, oracle_data.GYEONGGI],
        year=2025,
        item_nm=oracle_data.BIRTH,
    )
    return dict(
        values=[("수도권 합", sum(vals.values()), 0)] + [(k, v, 0) for k, v in vals.items()],
        cond=["수도권", "2025", "출생아"],
        basis="DT_1B8000H 출생건수 2025 서울+인천+경기",
    )


def s12():
    a = oracle_data.pop(2025, oracle_data.code_of("해운대구", "부산광역시"), ages=(65, None))
    b = oracle_data.pop(2025, oracle_data.code_of("수영구", "부산광역시"), ages=(65, None))
    return dict(
        values=[("합계", a + b, 0), ("해운대구", a, 0), ("수영구", b, 0)],
        cond=["해운대구", "수영구", "2025", "65세 이상"],
        notice=["12월"],
        basis="주민등록인구 2025 부산 해운대구·수영구 65세 이상 합 (12월 31일 기준)",
    )


def s13():
    c = oracle_data.code_of("안산시", "경기도")
    s = oracle_data.series("DT_1BB0006", region_code=c, item_nm="다문화 출생아수(명)")
    last = max(s)
    years = list(range(last - 4, last + 1))
    return dict(
        values=[("5년 합", sum(s[y] for y in years), 0)] + [(f"{y}", s[y], 0) for y in years],
        cond=["안산시", f"{years[0]}~{years[-1]}", "다문화 출생"],
        notice=[f"{years[0]}~{years[-1]}"],
        basis=f"DT_1BB0006 안산시 다문화 출생아수, 수록 마지막 5년({years[0]}~{years[-1]}) 합",
    )


def s14():
    v = oracle_data.one(
        "DT_1B8000H", year=2025, region_code=oracle_data.JEONNAM, item_nm="자연증가건수 (명)"
    )
    return dict(
        values=[("자연증가(절댓값)", v, 0)],
        cond=["전라남도", "2025"],
        basis="DT_1B8000H 자연증가건수 전남 2025 (음수 = 사망이 더 많음)",
    )


def s15():
    s = oracle_data.series("INH_1B8000F_01", c1_nm="출생아수(명)")
    return dict(
        values=[
            ("2024", s[2024], 0),
            ("2025", s[2025], 0),
            ("증가", s[2025] - s[2024], 0),
            ("증감률", oracle_data.pct(s[2025] - s[2024], s[2024]), 2),
        ],
        cond=["2024", "2025", "출생아"],
        basis="INH_1B8000F_01 출생아수 2024 → 2025",
    )


def s16():
    h = oracle_data.series("DT_1B83A05", region_code=oracle_data.GYEONGGI, item_nm="남편")
    w = oracle_data.series("DT_1B83A05", region_code=oracle_data.GYEONGGI, item_nm="아내")
    ys = range(2021, 2026)
    return dict(
        values=[
            ("남편 2021", h[2021], 2),
            ("남편 2025", h[2025], 2),
            ("아내 2021", w[2021], 2),
            ("아내 2025", w[2025], 2),
        ],
        cond=["경기도", "2021", "2025", "초혼연령"],
        notice=["2021", "2025", "남편", "아내"],
        trends={"남편": {y: h[y] for y in ys}, "아내": {y: w[y] for y in ys}},
        basis="DT_1B83A05 경기 평균초혼연령 남편·아내 2021~2025 (최근 5년)",
    )


def s17():
    s = oracle_data.series(
        "DT_1B8000H", region_code=oracle_data.GWANGJU, item_nm="조혼인율 (천명당)"
    )
    return dict(
        values=[
            ("2015", s[2015], 1),
            ("2020", s[2020], 1),
            ("증감률", oracle_data.pct(s[2020] - s[2015], s[2015]), 2),
        ],
        cond=["광주광역시", "2015", "2020"],
        notice=["조혼인율|일반혼인율"],
        trends={"조혼인율": {y: s[y] for y in range(2015, 2021)}},
        basis="DT_1B8000H 조혼인율 광주 2015 → 2020 증감률",
    )


def s18():
    s = {
        y: v
        for y, v in oracle_data.series(
            "DT_1B81A21", region_code=oracle_data.JEONBUK, item_nm="합계출산율"
        ).items()
        if y >= 1990
    }
    y = min(s, key=s.get)
    return dict(
        values=[("최저값", s[y], 2)],
        names=[f"{y}년"],
        cond=["전북특별자치도", "합계출산율"],
        basis=f"DT_1B81A21 전북 합계출산율 {min(s)}~{max(s)} 중 최저 (1990~1992 자료 없음)",
    )


def s19():
    s = oracle_data.series("DT_1B26002", region_code=oracle_data.SEJONG, c2_nm="계", c3_nm="계")
    years, streak = sorted(s), 0
    for y in years:
        if s[y] <= 0:
            break
        streak += 1
    return dict(
        values=[],
        names=[f"{streak}년"],
        cond=["세종특별자치시", "순"],
        notice=[str(years[0])],
        basis=f"DT_1B26002 세종 순이동(계) {years[0]}년부터 연속 양수인 해 수 = {streak}",
    )


def s20():
    s = oracle_data.series("DT_1B81A20", region_code="00", item_nm="첫째 아")
    return dict(
        values=[
            ("2015", s[2015], 2),
            ("2025", s[2025], 2),
            ("연평균", (s[2025] - s[2015]) / 10, 1),
        ],
        cond=["2015", "2025", "첫째"],
        notice=["전국"],
        trends={"첫째아": {y: s[y] for y in range(2015, 2026)}},
        basis="DT_1B81A20 전국 첫째 아 평균 출산연령 (2025-2015) ÷ 10",
    )


def s21():
    s = {
        y: v
        for y, v in oracle_data.series(
            "DT_1B81A21", region_code=oracle_data.SEOUL, item_nm="합계출산율"
        ).items()
        if y >= 2000
    }
    ys = sorted(s)
    rebound = max(ys[i] for i in range(2, len(ys)) if s[ys[i]] > s[ys[i - 1]] < s[ys[i - 2]])
    return dict(
        values=[],
        names=[f"{rebound}년"],
        cond=["서울특별시", "합계출산율"],
        notice=["기준"],
        basis=f"DT_1B81A21 서울 합계출산율 2000~: 감소 후 다시 오른 가장 최근 해 = {rebound}",
    )


def s22():
    vals = oracle_data.by_region(
        "DT_1B8000H",
        [oracle_data.BUSAN, oracle_data.DAEGU],
        year=2025,
        item_nm=oracle_data.MARRIAGE,
    )
    top = max(vals, key=vals.get)
    return dict(
        values=[(k, v, 0) for k, v in vals.items()]
        + [("차이", abs(vals["부산광역시"] - vals["대구광역시"]), 0)],
        names=[top],
        cond=["부산광역시", "대구광역시", "2025"],
        notice=["건수|조혼인율"],
        basis="DT_1B8000H 혼인건수 2025 부산 vs 대구",
    )


def s23():
    vals = oracle_data.by_region(
        "DT_1B81A20", [oracle_data.SEOUL, oracle_data.JEONNAM], year=2025, item_nm="첫째 아"
    )
    top = max(vals, key=vals.get)
    return dict(
        values=[(k, v, 2) for k, v in vals.items()]
        + [("차이", abs(vals["서울특별시"] - vals["전라남도"]), 2)],
        names=[top],
        cond=["서울특별시", "전라남도", "2025", "첫째"],
        basis="DT_1B81A20 첫째 아 평균 출산연령 2025 서울 vs 전남",
    )


def s24():
    h = oracle_data.one("DT_1B83A34", year=2024, region_code=oracle_data.GANGWON, item_nm="남편")
    w = oracle_data.one("DT_1B83A34", year=2024, region_code=oracle_data.GANGWON, item_nm="아내")
    return dict(
        values=[("남자", h, 1), ("여자", w, 1)],
        cond=["강원특별자치도", "2024", "일반혼인율"],
        basis="DT_1B83A34 일반혼인율 남편·아내, 강원 2024",
    )
