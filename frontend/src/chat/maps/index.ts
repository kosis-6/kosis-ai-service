// 시도 · 시군구 경계 (SVG 경로). 지도 보기를 열 때만 불러온다.
// 원자료: 통계청 SGIS 행정동 경계(공공누리 제1유형) · vuski/admdongkor(CC BY 4.0), 2025년 12월 31일 기준.
// 일반구는 시로 합쳤다 ('경기도 수원시'). 독도는 작은 점으로 울릉군에 남겼다.

export type RegionShape = { code: string; name: string; d: string };
export type MapShape = {
  level: "시도" | "시군구";
  viewBox: string;
  source: string;
  regions: RegionShape[];
};

const loaders: Record<MapShape["level"], () => Promise<{ default: unknown }>> = {
  시도: () => import("./sido.json"),
  시군구: () => import("./sigungu.json"),
};

const cache = new Map<MapShape["level"], Promise<MapShape>>();

export function loadMap(level: MapShape["level"]): Promise<MapShape> {
  let shape = cache.get(level);
  if (!shape) {
    shape = loaders[level]().then((m) => m.default as MapShape);
    // 불러오기에 실패하면 다음에 다시 시도한다
    shape.catch(() => cache.delete(level));
    cache.set(level, shape);
  }
  return shape;
}
