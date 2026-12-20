import {useEffect, type ComponentProps} from 'react';
import {useOperation} from './interaction/model';
import {DEFAULT_LIST, href, useRoute} from './app/router';
import type {Route} from './app/router';
import Data from './apple/Data';
import Paper from './apple/Paper';
import Market from './apple/Market';
import Radar from './apple/Radar';
import Result from './apple/Result';
import RunView from './apple/Run';
import Strategies from './apple/Strategies';
import StrategyDetail from './apple/StrategyDetail';
import Settings from './apple/Settings';
import {Icon} from './apple/ui';
import './apple/theme.css';

const NAV: {id: string; label: string; icon: ComponentProps<typeof Icon>['name']; route: Route}[] = [
  {id: 'paper', label: '实盘', icon: 'paper', route: {name: 'paper'}},
  {id: 'market', label: '行情', icon: 'market', route: {name: 'market'}},
  {id: 'strategies', label: '策略研究', icon: 'strategies', route: {name: 'strategies', list: DEFAULT_LIST}},
  {id: 'radar', label: '雷达', icon: 'radar', route: {name: 'radar'}},
  {id: 'data', label: '中控台', icon: 'data', route: {name: 'data'}},
];

// The sidebar lists destinations, not actions and not consequences: "新建回测"
// is something you do to a strategy and a run is something you open from one,
// so neither belongs in the top-level list.
//
// Every strategy screen still belongs to one section, so the sidebar can say
// where you are even when the second level is a detail.
const SECTION: Record<Route['name'], string> = {
  paper: 'paper', market: 'market', radar: 'radar', radarTarget: 'radar', data: 'data',
  strategies: 'strategies', strategy: 'strategies', newRun: 'strategies', run: 'strategies',
  settings: 'settings',
};

export default function Workspace() {
  const route = useRoute();
  const service = useOperation<{root?: string}>('apple:shell:service', 'service.info');
  const online = !!service.value?.root;
  const section = SECTION[route.name];
  const path = href(route).split('?')[0];
  useEffect(() => { window.scrollTo(0, 0); }, [path]);

  return <div className="apple">
    <header className="topbar">
      <a className="brand" href="#/market"><span className="brand-mark" />量研</a>
      <div className="topmeta">
        <span className={`dot${online ? '' : ' off'}`} />
        <span>{online ? '服务已连接' : '服务状态待确认'}</span>
      </div>
    </header>

    <div className="layout">
      <nav className="sidebar" aria-label="工作区" data-od-id="navigation">
        {NAV.map(item => <a key={item.id} href={href(item.route)} className="side-item"
          data-od-id={`nav-${item.id}`} aria-current={section === item.id ? 'page' : undefined}>
          <span className="ico"><Icon name={item.icon} /></span>{item.label}
        </a>)}
        <div className="side-foot">
          <a href={href({name: 'settings', tab: 'api'})} className="side-item side-gear"
            data-od-id="nav-settings" aria-label="设置" title="设置"
            aria-current={section === 'settings' ? 'page' : undefined}>
            <span className="ico"><Icon name="settings" /></span>
          </a>
        </div>
      </nav>

      <main className={`content${route.name === 'data' ? ' console-page' : route.name === 'paper' ? ' paper-page' : ''}`} data-od-id="workspace">
        {route.name === 'paper' && <Paper />}
        {route.name === 'market' && <Market initialCode={route.code} />}
        {route.name === 'strategies' && <Strategies list={route.list} />}
        {route.name === 'strategy' && <StrategyDetail strategyKey={route.key} />}
        {route.name === 'newRun' && <RunView module={route.module} />}
        {route.name === 'run' && <Result runId={route.id} />}
        {route.name === 'radar' && <Radar />}
        {route.name === 'radarTarget' && <Radar id={route.target} />}
        {route.name === 'data' && <Data />}
        {route.name === 'settings' && <Settings tab={route.tab} />}
      </main>
    </div>
  </div>;
}
