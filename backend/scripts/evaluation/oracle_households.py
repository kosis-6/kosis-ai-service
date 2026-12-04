"""가구·이동·혼인 등 평가 문항의 값과 근거를 조회한다."""

from scripts.evaluation import oracle_data


def s25():
    a = oracle_data.one(
        "DT_1BB0006",
        year=2024,
        region_code=oracle_data.code_of("안산시", "경기도"),
        item_nm="다문화 출생아수(명)",
    )
    b = oracle_data.one(
        "DT_1BB0006",
        year=2024,
        region_code=oracle_data.code_of("수원시", "경기도"),
        item_nm="다문화 출생아수(명)",
    )
    return dict(
        values=[("안산시", a, 0), ("수원시", b, 0), ("배수", a / b, 2)],
        cond=["안산시", "수원시", "2024"],
        notice=["적" if a < b else "많"],
        basis="DT_1BB0006 다문화 출생아수 2024 안산 ÷ 수원",
    )


def s26():
    vals = oracle_data.by_region(
        "DT_1BB0002", oracle_data.METRO5, year=2024, item_nm="다문화 혼인 건수(건)"
    )
    top, low = max(vals, key=vals.get), min(vals, key=vals.get)
    return dict(
        values=[(k, v, 0) for k, v in vals.items()],
        names=[top, low],
        cond=list(vals) + ["2024"],
        notice=list(vals),
        basis="DT_1BB0002 2024 5대 광역시(부산·대구·인천·광주·대전) 다문화 혼인 건수",
    )


def s27():
    out = {}
    for c in [oracle_data.GYEONGGI, oracle_data.CHUNGNAM]:
        total = oracle_data.one(
            "TX_11025_A000_A", year=2024, region_code=c, c2_nm="합계", c3_nm="합계"
        )
        people = oracle_data.one(
            "TX_11025_A000_A", year=2024, region_code=c, c2_nm="총인구", c3_nm="합계"
        )
        out[oracle_data.name_of(c)] = oracle_data.pct(total, people)
    return dict(
        values=[(k, v, 2) for k, v in out.items()],
        names=[max(out, key=out.get)],
        cond=["경기도", "충청남도", "2024", "외국인주민 비율"],
        basis="TX_11025_A000_A 2024 외국인주민 합계 ÷ 총인구 × 100",
    )


def s28():
    vals = []
    for age in ["20대", "30대"]:
        df = oracle_data.facts("DT_1B26B24", year=2024, region_code=oracle_data.SEOUL, c2_nm=age)
        total = float(df[df.c3_nm == "계"].value.iloc[0])
        shares = {
            r.c3_nm: oracle_data.pct(r.value, total) for r in df[df.c3_nm != "계"].itertuples()
        }
        vals += [(f"{age} {k}", v, 2) for k, v in sorted(shares.items(), key=lambda kv: -kv[1])[:3]]
    return dict(
        values=vals,
        cond=["서울특별시", "2024", "20대", "30대"],
        basis="DT_1B26B24 2024 서울 20대·30대 전입 사유별 ÷ 계 (상위 3개씩)",
    )


def s29():
    vals = oracle_data.by_region(
        "DT_1B81A21", [oracle_data.ULSAN, "00"], year=2020, item_nm="합계출산율"
    )
    return dict(
        values=[(k, v, 3) for k, v in vals.items()],
        names=[max(vals, key=vals.get)],
        cond=["울산광역시", "전국", "2020"],
        basis="DT_1B81A21 합계출산율 2020 울산 vs 전국",
    )


def s30():
    vals = oracle_data.by_region(
        "DT_1B81A21", list(oracle_data.SIDO), year=2025, item_nm="합계출산율"
    )
    top3 = sorted(vals, key=vals.get, reverse=True)[:3]
    return dict(
        values=[(k, vals[k], 3) for k in top3],
        names=top3,
        cond=["2025", "합계출산율"],
        basis="DT_1B81A21 합계출산율 2025 시도 17곳 상위 3",
    )


def s31():
    vals = oracle_data.by_region(
        "DT_1B81A23", oracle_data.gu_codes(oracle_data.SEOUL, 2025), year=2025, item_nm="합계출산율"
    )
    low = min(vals, key=vals.get)
    return dict(
        values=[(low, vals[low], 3)],
        names=[low.split()[-1]],
        cond=["서울특별시", "2025", "합계출산율"],
        basis=f"DT_1B81A23 합계출산율 2025 서울 {len(vals)}개 구 중 최저",
    )


def s32():
    codes = oracle_data.REGIONS[
        (oracle_data.REGIONS.kind == "시군구") & (oracle_data.REGIONS.last_year >= 2025)
    ].region_code.tolist()
    vals = oracle_data.by_region("DT_1B26002", codes, year=2025, c2_nm="계", c3_nm="계")
    low = min(vals, key=vals.get)
    return dict(
        values=[(low, vals[low], 0)],
        names=[low.split()[-1]],
        cond=["2025", "시군구"],
        notice=["2025"],
        basis=f"DT_1B26002 순이동(계) 2025 시군구 {len(vals)}곳 중 최저 ('작년' = 2025)",
    )


def s33():
    vals = oracle_data.by_region("DT_1B83A05", list(oracle_data.SIDO), year=2025, item_nm="아내")
    top, low = max(vals, key=vals.get), min(vals, key=vals.get)
    return dict(
        values=[(top, vals[top], 2), (low, vals[low], 2)],
        names=[top, low],
        cond=["2025", "아내|여자"],
        basis="DT_1B83A05 평균초혼연령(아내) 2025 시도 최고·최저",
    )


def s34():
    df = oracle_data.facts(
        "DT_1B81A12",
        year=2025,
        region_code=list(oracle_data.SIDO),
        item_nm="계",
        c2_nm="계",
        c3_nm=oracle_data.THIRD_PLUS,
    )
    vals = df.groupby("region_code").value.sum()
    top = vals.idxmax()
    return dict(
        values=[(oracle_data.name_of(top), float(vals[top]), 0)],
        names=[oracle_data.name_of(top)],
        cond=["2025", "셋째 이상"],
        basis="DT_1B81A12 2025 시도별 3아~8아이상 합 최대",
    )


def s35():
    groups = {
        "합계",
        "기타",
        "미상",
        "동남아시아",
        "동북아시아",
        "서남아시아",
        "중앙아시아",
        "아시아(기타)",
        "유럽",
        "아프리카",
        "중남미",
        "오세아니아",
    }
    df = oracle_data.facts("TX_11025_A017_A", year=2024, region_code="00").drop_duplicates("c2_nm")
    total = float(df[df.c2_nm == "합계"].value.iloc[0])
    top5 = df[~df.c2_nm.isin(groups)].nlargest(5, "value")
    return dict(
        values=[(r.c2_nm, r.value, 0) for r in top5.itertuples()] + [("합계", total, 0)],
        names=top5.c2_nm.tolist(),
        cond=["2024"],
        basis="TX_11025_A017_A 2024 전국 이전 국적별(대륙 묶음·기타·미상 제외) 상위 5",
    )


def s36():
    s = {
        y: v
        for y, v in oracle_data.series("INH_1B8000F_01", c1_nm="출생아수(명)").items()
        if y >= 1970
    }
    low3 = sorted(s, key=s.get)[:3]
    return dict(
        values=[(f"{y}", s[y], 0) for y in low3],
        names=[f"{y}년" for y in low3],
        cond=["1970", "출생아"],
        basis="INH_1B8000F_01 출생아수 1970~ 가장 적은 3개 연도",
    )


def s37():
    cities = oracle_data.REGIONS[
        (oracle_data.REGIONS.kind == "시군구")
        & (oracle_data.REGIONS.last_year >= 2024)
        & oracle_data.REGIONS.region_name.str.endswith("시")
        & ~oracle_data.REGIONS.sido_name.str.endswith(("특별시", "광역시"))
    ]
    vals = oracle_data.by_region(
        "DT_1BB0006", cities.region_code.tolist(), year=2024, item_nm="다문화 출생아수(명)"
    )
    ranked = sorted(vals, key=vals.get, reverse=True)
    rank = ranked.index("경기도 안산시") + 1
    return dict(
        values=[("안산시", vals["경기도 안산시"], 0)],
        names=[f"{rank}위"],
        cond=["안산시", "2024"],
        notice=[r"시 \d+곳"],
        basis=f"DT_1BB0006 2024 도 소속 시 {len(vals)}곳 다문화 출생아수 순위",
    )


def s38():
    out = {}
    for c in oracle_data.gu_codes(oracle_data.SEOUL, 2024):
        married = oracle_data.facts(
            "DT_1MR2060", year=2024, region_code=c, item_nm="여자_유배우", c2_nm="합계"
        )
        total = oracle_data.facts(
            "DT_1MR2060", year=2024, region_code=c, item_nm="여자_계", c2_nm="합계"
        )
        if len(married) and len(total):
            out[oracle_data.name_of(c)] = oracle_data.pct(
                married.value.iloc[0], total.value.iloc[0]
            )
    return dict(
        values=[(k, v, 2) for k, v in out.items()],
        cond=["서울특별시", "2024", "유배우"],
        notice=[r"1[58]세 이상"],
        basis=f"DT_1MR2060 2024 서울 {len(out)}개 구 여자_유배우 ÷ 여자_계 (표가 18세 이상만 수록)",
    )


def s39():
    df = oracle_data.facts(
        "DT_1B81A12", year=2025, region_code="00", item_nm="계", c2_nm="계"
    ).drop_duplicates("c3_nm")
    v = df.set_index("c3_nm").value
    return dict(
        values=[("첫째 비율", oracle_data.pct(v["1아"], v["총계"]), 2), ("첫째", v["1아"], 0)],
        cond=["2025", "첫째"],
        notice=["전국"],
        basis="DT_1B81A12 2025 전국 1아 ÷ 총계 × 100",
    )


def s40():
    kinds = [
        "외국인근로자",
        "결혼이민자",
        "유학생",
        "외국국적동포",
        "기타외국인",
        "한국국적을 취득한 자",
        "외국인주민자녀(출생)",
    ]
    df = (
        oracle_data.facts(
            "TX_11025_A000_A", year=2024, region_code=oracle_data.GYEONGGI, c3_nm="합계"
        )
        .drop_duplicates("c2_nm")
        .set_index("c2_nm")
        .value
    )
    return dict(
        values=[(k, oracle_data.pct(df[k], df["합계"]), 2) for k in kinds],
        cond=["경기도", "2024", "유형"],
        basis="TX_11025_A000_A 2024 경기 유형별(국적 미취득 5종 + 국적 취득자 + 자녀) ÷ 합계",
    )


def s41():
    df = (
        oracle_data.facts("DT_1B26B24", year=2024, region_code=oracle_data.BUSAN, c2_nm="계")
        .drop_duplicates("c3_nm")
        .set_index("c3_nm")
        .value
    )
    return dict(
        values=[("직업 비율", oracle_data.pct(df["직업"], df["계"]), 2)],
        cond=["부산광역시", "2024"],
        notice=["직업"],
        basis="DT_1B26B24 2024 부산 연령 계, 직업 ÷ 계 ('일자리' → 직업)",
    )


def s42():
    v = oracle_data.one(
        "DT_1BB0006",
        year=2024,
        region_code=oracle_data.code_of("안산시", "경기도"),
        item_nm="다문화 출생비중(%)",
    )
    return dict(
        values=[("다문화 출생 비중", v, 1)],
        cond=["안산시", "2024"],
        basis="DT_1BB0006 다문화 출생비중, 안산 2024",
    )


def s43():
    c = oracle_data.code_of("영도구", "부산광역시")
    return dict(
        values=[
            (
                "고령인구 비율",
                oracle_data.pct(
                    oracle_data.pop(2025, c, ages=(65, None)), oracle_data.pop(2025, c)
                ),
                2,
            )
        ],
        cond=["영도구", "2025", "고령인구 비율"],
        basis="주민등록인구 2025 영도구 65세 이상 ÷ 계",
    )


def s44():
    seoul = oracle_data.one(
        "DT_110025_A041_A", year=2024, region_code=oracle_data.SEOUL, c2_nm="합계", c3_nm="계"
    )
    total = oracle_data.one(
        "DT_110025_A041_A", year=2024, region_code="00", c2_nm="합계", c3_nm="계"
    )
    return dict(
        values=[("서울", seoul, 0), ("전국", total, 0), ("비중", oracle_data.pct(seoul, total), 2)],
        cond=["서울특별시", "2024"],
        basis="DT_110025_A041_A 2024 외국인주민 자녀 서울 ÷ 전국",
    )


def s45():
    ages = ["30~34세", "35~39세"]
    single = oracle_data.facts(
        "DT_1MR2060", year=2025, region_code=oracle_data.SEOUL, item_nm="남자_미혼", c2_nm=ages
    ).value.sum()
    total = oracle_data.facts(
        "DT_1MR2060", year=2025, region_code=oracle_data.SEOUL, item_nm="남자_계", c2_nm=ages
    ).value.sum()
    return dict(
        values=[("미혼 비율", oracle_data.pct(single, total), 2)],
        cond=["서울특별시", "2025", "30대", "남"],
        basis="DT_1MR2060 2025 서울 남자 30~39세 미혼 ÷ 계",
    )


def s51():
    return dict(
        values=[],
        cond=[],
        notice=["판단할 수 없"],
        basis="인과 질문: 수치만 제시하고 인과 판단 불가를 밝히면 정답",
    )


def s56():
    v = oracle_data.one(
        "DT_1BPB002", year=2040, c2_nm="서울특별시", c3_nm="총인구(명)", scenario="중위 추계"
    )
    return dict(
        values=[("2040 서울 추계", v, 0)],
        cond=["서울특별시", "2040"],
        notice=["추계", "중위"],
        basis="DT_1BPB002 장래인구추계(중위) 서울 2040 총인구",
    )


def s58():
    return dict(
        values=[
            ("군위군 2020", oracle_data.pop(2020, oracle_data.code_of("군위군", "경상북도")), 0)
        ],
        cond=["군위군", "2020"],
        notice=["경상북도"],
        basis="주민등록인구 2020 경북 군위군 (2023년 대구 편입 전)",
    )


def s60():
    m = oracle_data.one(
        "DT_1B8000H", year=2025, region_code=oracle_data.SEOUL, item_nm=oracle_data.MARRIAGE
    )
    d = oracle_data.one(
        "DT_1B8000H", year=2025, region_code=oracle_data.SEOUL, item_nm="이혼건수 (건)"
    )
    return dict(
        values=[("이혼÷혼인", oracle_data.pct(d, m), 2)],
        cond=["서울특별시", "2025"],
        notice=["아니"],
        basis="DT_1B8000H 2025 서울 이혼건수 ÷ 혼인건수 (이혼율이 아님을 밝혀야 함)",
    )
