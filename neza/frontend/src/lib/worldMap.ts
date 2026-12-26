/** Real country outlines for the Global Economy map.
 *
 *  The first version of this map was twenty bubbles on a graticule: legible, but
 *  not a map. `world-atlas` bundles Natural Earth's 110m country polygons as
 *  TopoJSON (~110 KB, in the bundle, no request), and d3-geo turns them into SVG
 *  path strings once at module load — including the antimeridian split that
 *  keeps Russia's far east from smearing across the frame.
 */
import { geoEquirectangular, geoGraticule10, geoPath } from 'd3-geo'
import type { Feature, FeatureCollection, Polygon } from 'geojson'
import { feature } from 'topojson-client'
import type { GeometryCollection, Topology } from 'topojson-specification'
import topology from 'world-atlas/countries-110m.json'

/** Frame the inhabited world: 84°N down to 58°S, Antarctica dropped. An
 *  equirectangular frame of the whole sphere would spend a third of its height
 *  on ice and push the countries the screen reports on into the top half. */
const LAT_TOP = 84
const LAT_BOTTOM = -58
const PX_PER_DEG = 1000 / 360

export const MAP_W = 1000
export const MAP_H = Math.round((LAT_TOP - LAT_BOTTOM) * PX_PER_DEG)

/** d3's scale is pixels per radian and its y axis grows northward, so the
 *  translate lands 84° above the top edge and the frame is a plain degrees
 *  grid — latitude and longitude at the same scale, no distortion. */
const projection = geoEquirectangular()
  .scale((PX_PER_DEG * 180) / Math.PI)
  .translate([MAP_W / 2, LAT_TOP * PX_PER_DEG])

const path = geoPath(projection)

/** Natural Earth keys its polygons by ISO 3166 numeric code. IMF keys by ISO3
 *  and Comtrade by its own list, so neither feed can supply this and the twenty
 *  entries live here — geometry keys only, not data. */
const ISO_NUMERIC: Record<string, string> = {
  USA: '840', CAN: '124', MEX: '484', BRA: '076', ARG: '032',
  GBR: '826', DEU: '276', FRA: '250', RUS: '643', TUR: '792',
  EGY: '818', NGA: '566', ZAF: '710', SAU: '682', IND: '356',
  CHN: '156', JPN: '392', KOR: '410', IDN: '360', AUS: '036',
}

const ANTARCTICA = '010'

// The bundled JSON has no useful type of its own; it is a Topology, and saying
// so once keeps the cast out of every downstream call.
const topo = topology as unknown as Topology
const world = feature(
  topo,
  topo.objects.countries as GeometryCollection,
) as unknown as FeatureCollection

const land = world.features.filter((f) => String(f.id) !== ANTARCTICA)

/** One path for the whole land mass, drawn behind the data. */
export const WORLD_LAND: string = path({ type: 'FeatureCollection', features: land }) ?? ''

/** 10° graticule, so the ocean reads as a map rather than as empty space. */
export const GRATICULE: string = path(geoGraticule10()) ?? ''

export interface CountryShape {
  /** SVG path data in the map's own coordinate system. */
  d: string
  /** Where the ISO3 label sits — inside the country's largest polygon. */
  cx: number
  cy: number
}

/** Label anchor: the centroid of the largest polygon rather than of the whole
 *  feature. Area-weighted over everything a country owns, France anchors in the
 *  Bay of Biscay (French Guiana is a long way south-west) and the USA drifts
 *  into Montana (Alaska). The biggest lump is where the country is. */
function anchor(f: Feature): [number, number] {
  const geom = f.geometry
  if (geom?.type !== 'MultiPolygon') return path.centroid(f)
  let best = -Infinity
  let point: [number, number] = path.centroid(f)
  for (const coordinates of geom.coordinates) {
    const part: Polygon = { type: 'Polygon', coordinates }
    const area = path.area(part)
    if (area > best) {
      best = area
      point = path.centroid(part)
    }
  }
  return point
}

/** Outlines for the countries the screen reports on, keyed by ISO3. */
export const COUNTRY_SHAPES: Record<string, CountryShape> = {}

for (const [iso3, numeric] of Object.entries(ISO_NUMERIC)) {
  const found = land.find((f) => String(f.id) === numeric)
  if (!found) continue
  const d = path(found)
  if (!d) continue
  const [cx, cy] = anchor(found)
  COUNTRY_SHAPES[iso3] = { d, cx, cy }
}
