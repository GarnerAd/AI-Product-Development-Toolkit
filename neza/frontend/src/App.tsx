import { useEffect, useRef, useState, useCallback } from 'react'
import ErrorBoundary from './components/ErrorBoundary'
import StatusBar, { type WorkflowStatus } from './components/StatusBar'
import TopBar from './components/TopBar'
import WorkspaceTabs from './components/WorkspaceTabs'
import { APP_VERSION, TABS, type TabId } from './lib/config'
import { api } from './lib/api'
import { MarketSocket } from './lib/ws'
import { keepScreenAwake } from './lib/wakeLock'
import type {
  BrokerAccountView,
  BrokerPositionView,
  LiveTradingStatus,
  NewsItem,
  TickerChip,
} from './lib/types'
import Agents from './screens/Agents'
import Btst from './screens/Btst'
import Mkts from './screens/Mkts'
import News from './screens/News'
import NodeScreen from './screens/Node'
import Port from './screens/Port'
import Research from './screens/Research'
import GlobalEconomy from './screens/GlobalEconomy'
import SovereignBonds from './screens/SovereignBonds'

export default function App() {
  const [tab, setTab] = useState<TabId>('MKTS')
  const [openTabs, setOpenTabs] = useState<TabId[]>([...TABS])
  const [chips, setChips] = useState<TickerChip[]>([])
  const [account, setAccount] = useState<BrokerAccountView | null>(null)
  const [positions, setPositions] = useState<BrokerPositionView[]>([])
  const [news, setNews] = useState<NewsItem[]>([])
  const [newsError, setNewsError] = useState<string | null>(null)
  const [version, setVersion] = useState(APP_VERSION)
  const [mode, setMode] = useState('PAPER')
  const [liveStatus, setLiveStatus] = useState<LiveTradingStatus | null>(null)
  const [connected, setConnected] = useState(false)
  const [latency, setLatency] = useState<number | null>(null)
  const [paused, setPaused] = useState(false)
  const [workflow, setWorkflow] = useState<WorkflowStatus | null>(null)
  const [clock, setClock] = useState(() => new Date().toTimeString().slice(0, 8))

  const pausedRef = useRef(paused)
  useEffect(() => {
    pausedRef.current = paused
  }, [paused])

  // Initial REST snapshot (REST fills the shell, WS keeps it live thereafter).
  useEffect(() => {
    api.meta().then((m) => {
      setVersion(m.version)
      setMode(m.mode)
    }).catch(() => {})
    api.tickerChips().then((r) => setChips(r.chips)).catch(() => {})
    api.brokerAccount().then(setAccount).catch(() => {})
    api.brokerPositions().then(setPositions).catch(() => {})
    api.liveTrading().then(setLiveStatus).catch(() => {})
  }, [])

  // The news wire is polled once for the whole shell: the status-bar ticker and
  // the NEWS screen read the same list, so the endpoint is hit once a minute
  // rather than once per caller (which doubled the cold-boot sweep). The NEWS
  // screen asks for sentiment too, which the ticker ignores.
  const loadNews = useCallback(() => {
    api
      .newsWire({ sentiment: true })
      .then((r) => {
        setNews(r.items)
        setNewsError(null)
      })
      .catch((e) => setNewsError(String(e)))
  }, [])

  useEffect(() => {
    loadNews()
    const id = window.setInterval(loadNews, 60000)
    return () => window.clearInterval(id)
  }, [loadNews])

  // Switching accounts moves the book to the other venue: everything the shell
  // shows about money — equity, cash, positions — has to be re-read, not kept.
  const onLiveChange = (next: LiveTradingStatus) => {
    setLiveStatus(next)
    setMode(next.mode)
    api.brokerAccount().then(setAccount).catch(() => {})
    api.brokerPositions().then(setPositions).catch(() => {})
  }

  // Wall clock, refreshed every second.
  useEffect(() => {
    const id = window.setInterval(() => setClock(new Date().toTimeString().slice(0, 8)), 1000)
    return () => window.clearInterval(id)
  }, [])

  // Hold a screen wake lock so the dashboard does not sleep while it is open.
  useEffect(() => keepScreenAwake(), [])

  // Live stream.
  useEffect(() => {
    const socket = new MarketSocket()
    socket.onStatus(setConnected)
    socket.onMessage((msg) => {
      if (msg.type === 'tick' && !pausedRef.current) {
        const data = msg.data as
          | { chips?: TickerChip[]; account?: BrokerAccountView; positions?: BrokerPositionView[] }
          | undefined
        setChips(data?.chips ?? [])
        if (data?.account) setAccount(data.account)
        if (data?.positions) setPositions(data.positions)
      } else if (msg.type === 'latency') {
        setLatency(msg.ms as number)
      }
    })
    socket.connect()
    return () => socket.disconnect()
  }, [])

  const renderScreen = (t: TabId) => {
    switch (t) {
      case 'MKTS':
        return <Mkts liveChips={chips} positions={positions} />
      case 'BTST':
        return <Btst />
      case 'PORT':
        return <Port livePositions={positions} chips={chips} />
      case 'NODE':
        return <NodeScreen onRunEvent={setWorkflow} visible={t === tab} />
      case 'AGENTS':
        return <Agents />
      case 'NEWS':
        return <News items={news} error={newsError} onRefresh={loadNews} />
      case 'RSCH':
        return <Research />
      case 'ECON':
        return <GlobalEconomy />
      case 'SOV':
        return <SovereignBonds />
    }
  }

  const closeTab = (t: TabId) => {
    setOpenTabs((ts) => {
      if (ts.length <= 1) return ts // never close the last window
      const next = ts.filter((x) => x !== t)
      if (t === tab) setTab(next[0] ?? 'MKTS')
      return next
    })
  }

  const addTab = (t: TabId) => {
    setOpenTabs((ts) => (ts.includes(t) ? ts : [...ts, t]))
    setTab(t)
  }

  return (
    <div className="flex h-screen w-screen flex-col bg-void">
      <TopBar
        activeTab={tab}
        onTab={setTab}
        chips={chips}
        clock={clock}
        connected={connected}
        liveStatus={liveStatus}
        onLiveChange={onLiveChange}
      />

      <WorkspaceTabs
        openTabs={openTabs}
        activeTab={tab}
        onTab={setTab}
        onClose={closeTab}
        onAdd={addTab}
      />

      {/* Every open window stays mounted so its state survives switching; only
          the active one is visible. */}
      <main className="min-h-0 flex-1">
        {openTabs.map((t) => (
          <div key={t} className={t === tab ? 'h-full' : 'hidden'}>
            <ErrorBoundary label={t}>{renderScreen(t)}</ErrorBoundary>
          </div>
        ))}
      </main>

      <StatusBar
        news={news}
        latency={latency}
        paused={paused}
        onTogglePause={() => setPaused((p) => !p)}
        connected={connected}
        version={version}
        mode={liveStatus?.mode ?? mode}
        account={account}
        workflow={tab === 'NODE' ? workflow : null}
      />
    </div>
  )
}