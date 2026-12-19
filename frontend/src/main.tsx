import { StrictMode, useEffect, useState, useSyncExternalStore } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { Activity, ArrowUpRight, Blocks, BookOpen, ChevronRight, CodeXml, Database, LayoutDashboard, Moon, Sun, Terminal } from 'lucide-react'
import '@fontsource-variable/inter'
import '@fontsource/ibm-plex-mono/400.css'
import '@fontsource/ibm-plex-mono/500.css'
import { api, apiUrl } from './api'
import { Workbench } from './Workbench'
import { RepositoryPage } from './Repository'
import { History, JobDetails } from './Jobs'
import { Dashboard, MetricsPage } from './Metrics'
import { ContextPage } from './Context'
import './styles.css'

const navigation = [
  { id: 'dashboard', text: 'Dashboard', icon: LayoutDashboard, group: 'Workspace' },
  { id: 'workbench', text: 'Workbench', icon: CodeXml, group: 'Workspace' },
  { id: 'repositories', text: 'Repositories', icon: Blocks, group: 'Workspace' },
  { id: 'jobs', text: 'Migration jobs', icon: Activity, group: 'Operations' },
  { id: 'metrics', text: 'Metrics', icon: Activity, group: 'Operations' },
  { id: 'context', text: 'Context index', icon: Database, group: 'Operations' },
] as const

function subscribe(notify: () => void) {
  window.addEventListener('hashchange', notify)
  return () => window.removeEventListener('hashchange', notify)
}

function route() {
  return window.location.hash.replace(/^#\/?/, '')
}

function getTheme() {
  try { return localStorage.getItem('legacy-migrator-theme') === 'dark' ? 'dark' : 'light' }
  catch { return 'light' }
}

const docs = import.meta.env.DEV && !import.meta.env.VITE_API_BASE
  ? 'http://127.0.0.1:8000/docs' : apiUrl('/docs')

function App() {
  const current = useSyncExternalStore(subscribe, route)
  const [section, detail] = current.split('/')
  const item = navigation.find((entry) => entry.id === section) ?? navigation[0]
  const [theme, setTheme] = useState(getTheme)
  const health = useQuery({ queryKey: ['health'], queryFn: ({ signal }) => api<{ status: string }>('/health', { signal }), refetchInterval: 15_000 })
  useEffect(() => {
    document.documentElement.dataset.theme = theme
    try { localStorage.setItem('legacy-migrator-theme', theme) } catch { /* Theme works for this session. */ }
  }, [theme])
  useEffect(() => {
    window.scrollTo({ top: 0 })
    document.title = `${item.text} · LegacyMigrator`
  }, [current, item.text])

  return <div className="app-shell">
    <a className="skip-link" href="#main-content" onClick={(event) => {
      event.preventDefault()
      document.querySelector<HTMLElement>('#main-content')?.focus()
    }}>Skip to content</a>
    <aside className="sidebar">
      <a className="brand" href="#dashboard"><span className="brand-icon"><Terminal size={22} strokeWidth={2.1} /></span><span>LegacyMigrator</span></a>
      <nav aria-label="Primary navigation">
        {['Workspace', 'Operations'].map((group) => <div className="nav-group" key={group}><div className="nav-heading">{group}</div>
          {navigation.filter((entry) => entry.group === group).map((entry) =>
            <a key={entry.id} className="nav-link" aria-current={entry.id === item.id ? 'page' : undefined} href={`#${entry.id}`}>
              <entry.icon size={18} strokeWidth={1.8} /><span>{entry.text}</span>
            </a>)}
        </div>)}
      </nav>
      <div className="sidebar-footer"><a href={docs} target="_blank" rel="noreferrer"><BookOpen size={16} /> API documentation <ArrowUpRight size={14} /></a></div>
    </aside>
    <div className="main-shell">
      <header className="topbar">
        <div className="breadcrumbs"><span>Workspace</span><ChevronRight size={15} /><strong>{item.text}</strong></div>
        <div className="topbar-actions">
          <button type="button" className={`connection ${health.data?.status === 'ok' && !health.isError ? 'online' : ''}`}
            onClick={() => void health.refetch()} title="Refresh backend health"><i />{health.isPending ? 'Checking API' : health.isError || health.data?.status !== 'ok' ? 'API unavailable' : 'Backend online'}</button>
          <button className="icon-button theme-button" aria-label={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'} onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>
            {theme === 'dark' ? <Sun size={19} /> : <Moon size={18} />}
          </button>
        </div>
      </header>
      <main id="main-content" tabIndex={-1} className="content">
        {item.id === 'dashboard' && <Dashboard />}
        {item.id === 'workbench' && <Workbench key={detail} initialLanguage={detail === 'javascript' ? 'javascript' : 'python'} />}
        {item.id === 'repositories' && <RepositoryPage />}
        {item.id === 'jobs' && (detail && /^[a-f0-9]{32}$/.test(detail) ? <JobDetails jobId={detail} key={detail} /> : <History />)}
        {item.id === 'metrics' && <MetricsPage />}
        {item.id === 'context' && <ContextPage />}
      </main>
    </div>
  </div>
}

const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 5000 }, mutations: { retry: false } } })
createRoot(document.getElementById('root')!).render(<StrictMode><QueryClientProvider client={client}><App /></QueryClientProvider></StrictMode>)
