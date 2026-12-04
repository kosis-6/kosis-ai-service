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
    shape.catch(() => cache.delete(level));
    cache.set(level, shape);
  }
  return shape;
}
