import { useEffect, useState } from 'react'
import { LayoutDashboard, Siren, Truck, Hospital as HospitalIcon, Users, Sun, Moon, ShieldCheck } from 'lucide-react'
import { usePoll, storageGet, storageSet } from './api'
import CommandCenter from './pages/CommandCenter'
import Ambulance from './pages/Ambulance'
import Police from './pages/Police'
import Hospital from './pages/Hospital'
import Citizen from './pages/Citizen'

// Each role has its own link (#/ambulance on the crew's phone, #/police in the patrol car…).
// The Control Station desk (control_station/, port 8100) authorises dispatch and sees every update.
const TABS = [
  { id: 'command', label: 'Command', long: 'Command Center', icon: LayoutDashboard, el: CommandCenter },
  { id: 'ambulance', label: 'Ambulance', icon: Truck, el: Ambulance },
  { id: 'police', label: 'Police', icon: Siren, el: Police },
  { id: 'hospital', label: 'Hospital', icon: HospitalIcon, el: Hospital },
  { id: 'citizen', label: 'Public', long: 'Public & SOS', icon: Users, el: Citizen },
]

function currentTab() {
  const h = window.location.hash.replace(/^#\/?/, '')
  return TABS.some((t) => t.id === h) ? h : 'command'
}

function useTheme() {
  const [theme, setTheme] = useState(() => storageGet('vg_theme', ''))
  useEffect(() => {
    if (theme) document.documentElement.setAttribute('data-theme', theme)
    else document.documentElement.removeAttribute('data-theme')
  }, [theme])
  const dark = theme ? theme === 'dark' : window.matchMedia?.('(prefers-color-scheme: dark)').matches
  return [dark, () => { const t = dark ? 'light' : 'dark'; setTheme(t); storageSet('vg_theme', t) }]
}

export default function App() {
  const [tab, setTab] = useState(currentTab)
  const [dark, toggle] = useTheme()
  const health = usePoll('/api/health', 5000)

  useEffect(() => {
    const on = () => { setTab(currentTab()); window.scrollTo(0, 0) }
    window.addEventListener('hashchange', on)
    return () => window.removeEventListener('hashchange', on)
  }, [])

  const Page = TABS.find((t) => t.id === tab).el
  const online = !health.error && health.data

  return (
    <div className="app">
      <header className="top">
        <div className="brand">
          <svg width="26" height="26" viewBox="0 0 32 32" aria-hidden="true"><path d="M7 9l9 15 9-15" fill="none" stroke="var(--accent)" strokeWidth="3.4" strokeLinecap="round" strokeLinejoin="round" /><circle cx="16" cy="9" r="2.6" fill="var(--crit)" /></svg>
          <span>VegaNodi</span>
        </div>
        <nav className="tabs">
          {TABS.map((t) => (
            <a key={t.id} href={`#/${t.id}`} className={tab === t.id ? 'on' : ''}><t.icon size={16} /><span>{t.long || t.label}</span></a>
          ))}
        </nav>
        <div className="top-right">
          <span className="pill accent label" title="Dispatch is authorised by the Control Station; every responder update is shared with it">
            <ShieldCheck size={14} /> Control Station linked
          </span>
          <span className={`conn ${online ? 'up' : 'down'}`}>{online ? 'Online' : 'Offline'}</span>
          <button className="icon-btn" onClick={toggle} aria-label="Switch light or dark theme">{dark ? <Sun size={17} /> : <Moon size={17} />}</button>
        </div>
      </header>
      <main><Page /></main>
      <nav className="bottom-nav" aria-label="Sections">
        {TABS.map((t) => (
          <a key={t.id} href={`#/${t.id}`} className={tab === t.id ? 'on' : ''}><t.icon size={20} /><span>{t.label}</span></a>
        ))}
      </nav>
    </div>
  )
}
