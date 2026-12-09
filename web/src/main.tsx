import { createRoot } from 'react-dom/client';
import { Activity, ArrowRight, FlaskConical, Ticket } from 'lucide-react';
import { useEffect, useState } from 'react';
import { useResource } from './ui';
import { OpsWorkspace } from './ops';
import { resolveOpsRoute } from './ops/routes';
import './styles.css';

interface Health {
  ready: boolean;
  services?: Record<string, boolean>;
  dependencies?: Record<string, Record<string, boolean | null>>;
}
async function loadHealth(): Promise<Health> {
  const response = await fetch('/api/ops/health');
  const result = await response.json() as Health;
  if (typeof result.ready !== 'boolean') throw new Error('网关状态不可用');
  return result;
}

const navigation = [
  { section: 'incidents', href: '#/ops', label: '工单列表', icon: Ticket },
  { section: 'inject', href: '#/ops/inject', label: '工单注入', icon: FlaskConical },
] as const;

function useRoute() {
  const [hash, setHash] = useState(window.location.hash);
  useEffect(() => {
    const change = () => setHash(window.location.hash);
    window.addEventListener('hashchange', change);
    return () => window.removeEventListener('hashchange', change);
  }, []);
  const route = resolveOpsRoute(hash);
  useEffect(() => {
    if (window.location.hash !== route.hash) {
      window.history.replaceState(null, '', window.location.pathname + window.location.search + route.hash);
    }
  }, [hash, route.hash]);
  return route;
}

function App() {
  const route = useRoute();
  const health = useResource(loadHealth, 12000);
  const blocked = Object.entries(health.data?.dependencies ?? {}).flatMap(([service, dependencies]) =>
    Object.entries(dependencies).filter(([, status]) => status === false).map(([name]) => service + ' · ' + name));
  const unavailable = health.error || health.data?.ready === false || blocked.length > 0;
  return <div className="shell">
    <aside className="sidebar">
      <a className="brand" href="#/ops">
        <span className="brand-icon"><Activity size={22} strokeWidth={1.7} /></span>
        <span><strong>运维工单</strong><small>智能分派 · 根因分析</small></span>
      </a>
      <nav aria-label="工单功能">
        {navigation.map(entry => <a key={entry.section} href={entry.href}
          className={route.section === entry.section ? 'nav-link selected' : 'nav-link'}
          aria-current={route.section === entry.section ? 'page' : undefined}>
          <entry.icon size={19} strokeWidth={1.85} /><span>{entry.label}</span>
          {route.section === entry.section && <ArrowRight size={14} className="nav-indicator" />}
        </a>)}
      </nav>
    </aside>
    <main id="main-content">
      <div className="topbar"><div className="breadcrumb"><span>运维工作台</span><span aria-hidden>/</span><strong>{route.title}</strong></div>
        <div className="topbar-status">
          {(health.data || health.error) && <span className={'pill ' + (unavailable ? 'amber' : 'mint')}
            title={health.error || blocked.join('、') || '工单服务就绪'} role="status">
            <i className="dot" />{health.error ? '网关状态待确认' : unavailable ? '部分服务受限' : '服务就绪'}
          </span>}
          <span className="access-context" title="身份与权限由工单服务验证。">工单协作工作台</span>
        </div>
      </div>
      <div className="main-content">
        <OpsWorkspace id={route.id} />
      </div>
    </main>
  </div>;
}

createRoot(document.getElementById('root')!).render(<App />);
