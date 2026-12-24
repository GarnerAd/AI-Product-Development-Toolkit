import type { RegionTile } from '../../lib/types'
import Delta from '../../components/Delta'
import { cv } from '../../lib/theme'

/** Tile background alpha scales with magnitude of the move (green/red). */
function tileColor(pct: number): string {
  const alpha = (0.14 + 0.55 * Math.min(1, Math.abs(pct) / 2)).toFixed(2)
  return pct >= 0 ? cv('pos', alpha) : cv('neg', alpha)
}

export default function Heatmap({ tiles }: { tiles: RegionTile[] }) {
  return (
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
      {tiles.map((t) => (
        <div
          key={t.region}
          className="panel flex flex-col gap-1 p-3"
          style={{ background: tileColor(t.change_pct) }}
        >
          <div className="flex items-baseline justify-between">
            <span className="font-mono text-lg text-fg">{t.region}</span>
            <Delta value={t.change_pct} />
          </div>
          <div className="label">{t.name}</div>
          <div className="num text-[10px] text-dim">{t.instrument}</div>
        </div>
      ))}
    </div>
  )
}