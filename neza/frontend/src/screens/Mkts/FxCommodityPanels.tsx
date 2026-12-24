import type { ReactNode } from 'react'
import type { CommodityQuote, CryptoQuote, FxQuote } from '../../lib/types'
import Delta from '../../components/Delta'
import { fmtNum } from '../../lib/format'
import { QUOTE_GRID } from './columns'

function Row({ left, right, change }: { left: string; right: string; change: number }) {
  return (
    <div className={`${QUOTE_GRID} border-t border-edge py-1.5 font-mono text-sm`}>
      <span className="truncate text-fg">{left}</span>
      <span className="num text-right text-dim">{right}</span>
      <span className="text-right">
        <Delta value={change} />
      </span>
    </div>
  )
}

function QuotePanel({
  title,
  children,
}: {
  title: string
  children: ReactNode
}) {
  return (
    <div className="panel pb-1">
      <div className="label px-3 py-2">{title}</div>
      <div className="max-h-72 overflow-y-auto">
        <div className={`${QUOTE_GRID} sticky top-0 z-10 bg-panel py-1.5 font-mono text-xs`}>
          <div className="label">&nbsp;</div>
          <div className="label text-right">Level</div>
          <div className="label text-right">Chg</div>
        </div>
        {children}
      </div>
    </div>
  )
}

export default function FxCommodityPanels({
  fx,
  commodities,
  crypto,
}: {
  fx: FxQuote[]
  commodities: CommodityQuote[]
  crypto: CryptoQuote[]
}) {
  return (
    <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
      <QuotePanel title="FX Majors">
        {fx.map((f) => (
          <Row key={f.pair} left={f.pair} right={fmtNum(f.rate, 4)} change={f.change_pct} />
        ))}
      </QuotePanel>
      <QuotePanel title="Commodities">
        {commodities.map((c) => (
          <Row key={c.symbol} left={c.name} right={fmtNum(c.price, c.price > 100 ? 1 : 2)} change={c.change_pct} />
        ))}
      </QuotePanel>
      <QuotePanel title="Crypto">
        {crypto.map((c) => (
          <Row key={c.symbol} left={c.name} right={fmtNum(c.price, c.price < 10 ? 4 : 2)} change={c.change_pct} />
        ))}
      </QuotePanel>
    </div>
  )
}