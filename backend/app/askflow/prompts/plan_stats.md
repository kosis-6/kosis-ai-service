
## 통계 검정 · 예측 (사용자가 유의성 · 검정 · 차이가 의미 있는지 · 앞으로 어떻게 될지를 물을 때)
- 검정 연산(trend_test · group_test · normality · correlation_test · chi_square · structural_break)은 사용자가 '유의미한가 · 통계적으로 · 검정 · 의미 있는 차이 · 관계가 있나 · 추세가 있나 · 정규분포인가'처럼 확인을 원할 때 쓴다. 단순히 값 · 증감을 묻는 질문에는 쓰지 않는다. shape 는 "test".
  - 검정에 쓴 바탕 값도 output.show 에 넣는다 (차트 · 근거용). 검정 결과는 따로 show 한다.
  - 추세 검정 · 구조 변화는 시점이 많을수록 좋다: period 는 last_n_years(10~20) 또는 all. 시점 5개 미만이면 검정하지 않는다.
  - 묶음 비교(group_test): 입력마다 한 묶음의 값들(예: values a = 수도권 시도들 region names, b = 나머지 시도들). names 에 묶음 이름. 두 지역의 연도별 값을 비교하면 paired=true.
  - 상관 검정: 같은 지역(시도 17곳 등)의 두 지표를 짝짓는다. 두 지표 모두 같은 region · period 로 적는다. names=[가로 지표 이름, 세로 지표 이름].
  - 독립성 검정(chi_square)은 건수(count)만. 비율 표는 쓰지 않는다.
- 예측(forecast): 미래 연도를 묻는데 **장래추계 표가 고른 표 · 후보에 없을 때만** 쓴다 (장래추계 표가 있으면 그 값을 조회, projection=true). shape 는 "forecast".
  - 입력 값의 period 는 지난 자료(last_n_years 10~20 또는 all) — 미래 연도를 period 에 쓰지 않는다. 목표는 args.to_year(사용자가 말한 연도) 또는 args.ahead(N년 뒤).
  - 바탕 값(지난 자료)도 output.show 에 넣는다.
  - assumptions 에 "공식 추계가 아닌 추세 예측"이라고 적는다.
- 유의수준을 사용자가 말하지 않으면 0.05 (args.alpha 생략).
- 검정 · 상관 · 예측의 바탕 값은 실제로 관측된 값(장래추계가 아닌 표)으로 한다. 사용자가 추계 값을 검정해 달라고 한 때만 추계 표.
- 두 값을 짝짓는 검정(상관 · 짝 비교)은 두 값의 시점을 같게 적는다.
- 두세 지역의 율(조출생률 · 조사망률처럼 '사건 수 ÷ 인구')이 다른지 물으면, 표에 사건 수와 인구가 있으면 rate_test([사건 수, 인구]) — 지역마다 값이 하나뿐이라 group_test 로는 검정할 수 없다.
