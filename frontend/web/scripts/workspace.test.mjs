import test from 'node:test';
import assert from 'node:assert/strict';
import {build} from '../../display/node_modules/esbuild/lib/main.js';
import {mkdtemp,writeFile,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join,resolve} from 'node:path';
import {pathToFileURL} from 'node:url';
const dir=await mkdtemp(join(tmpdir(),'lianghua-components-'));
const out=join(dir,'fixture.mjs');
const bundle=await build({entryPoints:[resolve('scripts/workspace.fixture.jsx')],bundle:true,write:false,platform:'node',format:'esm',jsx:'transform',jsxFactory:'capture',jsxFragment:'Fragment',inject:[resolve('scripts/capture.jsx')],alias:{'@display':resolve('../display/src')},loader:{'.css':'empty'},mainFields:['module','main'],external:['node:*'],banner:{js:"import {createRequire} from 'node:module';const require=createRequire(import.meta.url);"}});
await writeFile(out,bundle.outputFiles[0].text);
const {fixture,strategyGroups,runConfig,originalGroups,amount,day,parameters,configuration,attemptNames,errorMessage,go,routeNow,DEFAULT_LIST}=await import(pathToFileURL(out));
test.after(()=>rm(dir,{recursive:true,force:true}));
const find=(tree,label)=>{const node=(tree.nodes.find(n=>n.props['aria-label']===label)??tree.nodes.find(n=>n.children.flat().includes(label)));assert.ok(node,label);return node.props;};
const settle=()=>new Promise(resolve=>setImmediate(resolve));
const run=(id,strategy_id,config={})=>({id,run_id:id,strategy_id,status:'complete',qualification:'unverified',limitations:[],metrics:{total_return:.1},manifest_file:'',manifest_sha256:'',metrics_sha256:'',source_hashes:{},config_hash:id,effective_config:config});

test('catalog module and strategy IDs group the same history without changing stored records',()=>{
 const spec={strategy_id:'signal',module:'plugins.example',name:'策略',defaults:{},parameters:[]};
 const runs=[run('a','plugins.example',{start:'2020-01-01',end:'2021-01-01',initial_cash:'100.00'}),run('b','signal'),run('c','old',{module:'plugins.example'}),run('d','unknown')];
 const before=JSON.stringify(runs),groups=strategyGroups(runs,[spec]);
 assert.equal(originalGroups(runs,[spec]).length,4);assert.equal(groups.length,2);assert.deepEqual(groups[0].runs.map(r=>r.id),['a','b','c']);assert.equal(groups[0].runs[0],runs[0]);assert.equal(JSON.stringify(runs),before);assert.equal(runConfig(runs[0]).initial_cash,'100.00');
 const ambiguous=strategyGroups([run('a','shared')],[{...spec,module:'shared'},{...spec,strategy_id:'other',module:'shared'}]);
 assert.equal(ambiguous.find(g=>g.key==='shared').runs.length,1);
});

test('the market page reads a selected security and renders its K-line', async()=>{
 const stock={代码:'sh.600000',名称:'测试证券',交易所:'上海',状态:'现存'};
 const f=fixture({'data.search':{items:[stock]},'data.bars':{dates:['2020-01-01'],candles:[[1,2,1,2]],volumes:[100]}});
 try{
  go({name:'market'});
  await f.edit('apple:market',{watch:[stock]});
  find(f.render(),'搜索股票代码或名称').onChange({target:{value:' test '}});
  assert.equal(f.core.snapshot().targets['apple:market'].values.keyword,' test ');
  await f.read('apple:market:search','data.search',{q:'test'});
  const item=f.render().nodes.find(node=>node.props.className==='rail-item');
  assert.ok(item);
  item.props.onClick();
  const bars={code:stock.代码,freq:'日',adj:'不复权'};
  await f.read('apple:market:bars','data.bars',bars);
  const tree=f.render();
  assert.match(tree.html,/测试证券/);
  const option=tree.nodes.find(node=>node.props.option).props.option;
  assert.equal(option.series[0].type,'candlestick');
  assert.deepEqual(option.xAxis[0].data,['2020-01-01']);
  assert.deepEqual(f.calls,[{operation:'data.search',data:{q:'test'}},{operation:'data.bars',data:bars}]);
  assert.ok(!tree.nodes.some(node=>node.children.includes('分时')));
 }finally{f.core.dispose()}
});

test('the data page observes one stream and writes only after user events', async()=>{
 // The console state is supplied by SSE, not by an operation read on mount.
 // Injecting it here is the same seam a server render uses; it must never turn
 // into a protocol request from the page itself.
 const snapshot={status:'live',value:{at:1,modules:[
  {key:'service',label:'系统日志',level:'error',summary:'1 个模块异常',facts:[
   {label:'运行时间',value:'2 分'},
   {label:'异常模块',value:1,detail:'行情采集 · 数据源：代理不可用'}],
   events:[{at:'2026-11-27T15:30:41',label:'沪深 · 日线采集',
    detail:'从新浪采集 新浪不复权日线（daily_sina）成功，处理 5204 条',level:'ok'},
   {at:'2026-11-28T09:12:07',label:'场内ETF · 日线采集',
    detail:'从新浪采集 ETF 不复权日线完成，处理 1476 条',level:'ok'},
   {at:'2026-11-28T10:02:11',label:'沪深 · 复权事实',
    detail:'采集 复权事实已中断，数据源代理不可用',level:'error'}],detail:'service.info'},
  {key:'collection',label:'行情采集 · 数据源',level:'ok',summary:'自动续采未开启 · 1 个数据源',facts:[
   {label:'自动续采',value:'未开启'},{label:'状态',value:'运行中'},{label:'排队等待',value:'2 个任务'}],
   tasks:[{label:'新浪不复权日线',id:'daily_sina',done:37,total:5204,at:null,records:12840}],
   events:[{at:'2026-11-28T09:12:07',label:'沪深',detail:'采集完成，处理 1476 条',level:'ok'}],detail:'collection.automatic'},
  {key:'research',label:'策略研究 · 回测',level:'ok',summary:'125 个策略 · 最近回测已完成',facts:[
   {label:'回测尝试',value:1202}],events:[],detail:'research.runs'},
  {key:'radar',label:'雷达',level:'idle',summary:'尚未扫描',facts:[],events:[],detail:'radar.scan'},
 ]}};
 const f=fixture({'collection.set_automatic':{enabled:true},'collection.start':{status:'running'}},snapshot);
 try{
  go({name:'data'});
  let tree=f.render();
  assert.match(tree.html,/系统日志/);
  assert.ok(tree.html.includes('aria-label="系统健康总览"'),'top-level health verdict banner must be visible');
  assert.match(tree.html,/全系统运行正常|系统存在/);
  assert.match(tree.html,/自动续采未开启/);
  assert.match(tree.html,/策略研究 · 回测/);
  assert.match(tree.html,/1,202/);
  assert.ok(!tree.html.includes('1970'),'counts must not be formatted as epochs');
  assert.match(tree.html,/雷达/);
  assert.match(tree.html,/刷新行情采集 · 数据源/);
  // A log line stays whole in the DOM and exposes a hover path; truncation is
  // CSS-only so screen readers, find-in-page and copy still see everything.
  const long='从新浪采集 新浪不复权日线（daily_sina）成功，处理 5204 条';
  assert.ok(tree.html.includes(long),'full log text must remain in the DOM');
  assert.ok(tree.html.includes(`title="${long}"`),'truncated lines keep a title with the full text');
  // A log is ordered by time of day, not by date only: same-day lines read in order.
  assert.ok(tree.html.includes('11-27 15:30:41'),'log needs the time of day');
  assert.ok(tree.html.includes('11-28 09:12:07'),'log keeps ISO instants readable');
  assert.match(tree.html,/中控台/,'the page is named after its role, not its data source');
  assert.equal((tree.html.match(/class="module-events log-rail"/g)??[]).length,1,
   'all history lives in one rail, not one feed per card');
  assert.ok(!tree.html.includes('日志流'),'a single log region needs no visible title');
  assert.ok(tree.html.includes('aria-label="系统日志"'),'the untitled rail still names itself for assistive tech');
  assert.ok(!tree.html.includes('aria-label="行情采集 · 数据源 日志"'),
   'a card summarises its own state and no longer owns a log feed');
  assert.ok(tree.html.includes('title="行情采集 · 数据源：代理不可用"'),
   'an anomaly count reveals the module names on hover');
  assert.ok(tree.html.includes('11-28 10:02:11'),'the rail is not clipped to three lines');
  // A reading lives in its own progress block with an ARIA value, never as a
  // bar glued under each log entry.
  assert.ok(tree.html.includes('class="module-tasks"'),'progress belongs to a dedicated task block');
  assert.ok(tree.nodes.some(node=>node.props.role==='progressbar'&&node.props['aria-valuenow']===37),
   'the current task exposes its live value to assistive tech');
  assert.ok(!tree.html.includes('event-bar'),'log lines must not carry progress bars');
  assert.ok(tree.html.includes('已处理 ')&&tree.html.includes('12,840'),
   'a live task shows how many rows it has written');
  // 37/5204 rounds to 1%, which used to render a zero-width fill and read as
  // "stopped". Keep the real sub-percent reading and a visible stop instead.
  assert.ok(tree.html.includes('0.7%'),'a sub-percent ratio keeps its honest decimal reading');
  assert.ok(tree.html.includes('width:max(6px, 1%)'),'the fill never collapses below a visible stop');
  assert.ok(tree.html.includes('已处理 37，共 5204，0.7%'),
   'assistive tech gets the ratio behind a rounded percentage');
  assert.ok(tree.html.includes('title="新浪不复权日线 · daily_sina"'),
   'the display name is human but the machine id stays reachable');
  assert.ok(tree.html.includes('lamp ok active'),'an in-flight task animates its lamp');
  assert.ok(tree.html.includes('stream-dot live'),'the observation stream shows its own liveness');
  assert.ok(find(tree,'进入策略研究 · 回测'),'each live card can drill into its module');
  assert.equal(find(tree,'自动采集').disabled,false);
  assert.equal(f.calls.length,0);
  assert.ok(!f.calls.some(call=>['collection.automatic','collection.current'].includes(call.operation)));
  find(tree,'自动采集').onChange({target:{checked:true}});
  await settle();
  find(f.render(),'启动采集').onClick();
  await settle();
  assert.deepEqual(f.calls.filter(call=>['collection.set_automatic','collection.start'].includes(call.operation)),[
   {operation:'collection.set_automatic',data:{market:'沪深',enabled:true}},
   {operation:'collection.start',data:{mode:'auto'}},
  ]);
 }finally{go({name:'market'});f.core.dispose()}
});

test('console observation is one SSE stream, not a set of polled reads',async()=>{
 const {readFile}=await import('node:fs/promises');
 const source=await readFile(new URL('../src/apple/console.ts',import.meta.url),'utf8');
 assert.ok(source.includes("new EventSource('/api/console/stream')"),'one stream must own observation');
 assert.ok(source.includes("addEventListener('console'"),'the stream must decode console events');
 assert.ok(!source.includes('fetch('),'the console must not poll through fetch');
 assert.ok(!source.includes('collection.automatic'),'diagnostic payloads must stay off the console');
 const css=await readFile(new URL('../src/apple/theme.css',import.meta.url),'utf8');
 assert.match(css,/grid-template-columns:repeat\(2,minmax\(0,1fr\)\)/,'the board must lay out as two columns');
 assert.match(css,/prefers-reduced-motion:reduce/,'motion must have a static fallback');
 assert.match(css,/\.task-track\.indeterminate/,'an unmeasured task needs an indeterminate bar');
 assert.match(css,/@keyframes task-live/,'a measured bar still pulses so it does not look hung');
 assert.match(css,/\.task-track>span\{[^}]*animation:task-live/,'the pulse binds to the real fill');
 assert.ok(!css.includes('event-bar'),'log lines must not carry progress styling');
 assert.match(css,/transform:scale\(1\.32\)/,'the lamp must animate on the compositor');
 assert.match(css,/\.lamp\.queued\{animation:lamp-live 2\.8s/,'queued work needs its own slower cadence');
 // A viewport-height cap on the card ignored where the card sits below the
 // header, so the page grew past the fold and the wheel left the rail. The
 // console now owns a fixed-height surface and only the rail scrolls.
 assert.match(css,/\.content\.console-page\{[^}]*height:calc\(100dvh - 56px\)[^}]*display:flex/,
  'the console page is a viewport-height flex surface');
 assert.match(css,/\.content\.console-page>\.console-layout\{[^}]*flex:1 1 auto/,
  'the board takes the remaining height instead of growing the page');
 assert.match(css,/\.log-rail-card\{[^}]*height:100%[^}]*min-height:0/,
  'the rail card fills its grid row, not a guessed viewport cap');
 assert.match(css,/\.log-rail\{[^}]*flex:1[^}]*min-height:0[^}]*overflow-y:auto[^}]*overscroll-behavior:contain/,
  'the rail shrinks inside the card and scrolls on its own axis');
 assert.ok(!/\.log-rail-card\{[^}]*max-height:calc\(100vh/.test(css),
  'a viewport-height cap would push the card below the fold again');
 assert.match(css,/\.console-cards\{[^}]*grid-auto-rows:max-content[^}]*overflow-y:auto/,
  'rows take their content height and the grid scrolls instead of overlapping cards');
 assert.ok(!/\.console-cards\{[^}]*align-content:start/.test(css),
  'align-content:start squeezed auto rows and pushed the tall card onto the next row');
 assert.ok(!/\.console-cards>\.card\{[^}]*align-self:start/.test(css),
  'a card no longer needs to force its own height once rows size to content');
 assert.match(css,/@media \(prefers-reduced-motion:reduce\)/,
  'the visible stop still has a static fallback');
});

test('the run page sends one trimmed server configuration path after submission', async()=>{
 const f=fixture({'cli.backtest':{run_id:'batch',intervals:[]}});
 try{
  go({name:'newRun',module:'plugins.example'});
  const tree=f.render();
  assert.equal(f.calls.length,0);
  assert.equal(find(tree,'按文件运行回测').disabled,true);
  find(tree,'配置文件路径').onChange({target:{value:' /server/config.json '}});
  assert.equal(f.calls.length,0);
  function hasConfigInput(child) {
   return child?.props?.['aria-label']==='配置文件路径'
    || (child?.props?.children != null && [child.props.children].flat().some(hasConfigInput));
  }
  const serverForm=f.render().nodes.find(node=>node.type==='form'&&node.children.some(hasConfigInput));
  assert.ok(serverForm);
  serverForm.props.onSubmit({preventDefault(){}});
  await settle();
  assert.deepEqual(f.calls,[{operation:'cli.backtest',data:{config:'/server/config.json'}}]);
  assert.match(f.render().html,/batch/);
  find(f.render(),'配置文件路径').onChange({target:{value:'/other.json'}});
  assert.doesNotMatch(f.render().html,/batch/);
 }finally{go({name:'market'});f.core.dispose()}
});

test('the run form submits once and reads its own job',async()=>{
 const module='plugins.strategies.moving_average_cross';
 const spec={module,strategy_id:module,name:'双均线',defaults:{},parameters:[]};
 const catalog={items:[spec],availability:{ready:true,datasets:[{id:'fixture'}]}};
 const f=fixture({'backtest.strategies':catalog,'backtest.submit':{job_id:'job-1'},
   'backtest.job':{job_id:'job-1',running:true,status:'running'}});
 try{
  go({name:'newRun',module});
  await f.read('apple:catalog','backtest.strategies');
  await f.edit('apple:run',{capital:'9007199254740993.10',start:'2020-01-01',end:'2020-01-03'});
  const page=f.render();
  assert.equal(find(page,'运行回测').disabled,false);
  assert.doesNotMatch(page.html,/运行预检|预检结果/);
  page.nodes.find(node=>node.type==='form').props.onSubmit({preventDefault(){}});
  await settle();
  assert.deepEqual(f.calls.slice(1),[{operation:'backtest.submit',data:{module,params:{},
    initial_cash:'9007199254740993.10',start:'2020-01-01',end:'2020-01-03',dataset_id:'fixture'}},
    {operation:'backtest.job',data:{id:'job-1'}}]);
 }finally{go({name:'market'});f.core.dispose()}
});

test('the sidebar lists destinations, and creating or opening a run is not one',()=>{
 const f=fixture();try{
  const tree=f.render();
  const nav=tree.nodes.filter(n=>n.props['data-od-id']?.startsWith('nav-'));
  // A destination is a place you can be without first choosing an object.
  // "新建回测" is an action and "回测结果" is whatever you last opened, so
  // neither can be a peer of 行情 — they live at #/runs/new and #/runs/<id>.
  assert.deepEqual(nav.map(n=>n.props['data-od-id']),['nav-paper','nav-market','nav-strategies','nav-radar','nav-data','nav-settings']);
  assert.match(tree.html,/行情/);assert.match(tree.html,/中控台/);
  assert.doesNotMatch(tree.html,/数据审核|数据同步|营销/);
  assert.equal(f.calls.length,0);
  assert.deepEqual(nav.map(n=>n.props.href),['#/paper','#/market','#/strategies','#/radar','#/data','#/settings']);
  go({name:'radar'});
  assert.deepEqual(routeNow(),{name:'radar'});
  assert.match(f.render().html,/<h1>雷达<\/h1>/);
  const dailyLink=find(f.render(),'国家队进出场');
  assert.equal(dailyLink.href,'#/radar/daily');
  go({name:'radarTarget',target:'daily'});
  assert.deepEqual(routeNow(),{name:'radarTarget',target:'daily'});
 }finally{go({name:'market'});f.core.dispose()}
});

test('every screen has an address, and a bad address resolves to something real',async()=>{
 const {parse,href,DEFAULT_LIST}=await import(pathToFileURL(out)).then(m=>m.router??m);
 const list={...DEFAULT_LIST};
 assert.deepEqual(parse('#/strategies'),{name:'strategies',list});
 assert.deepEqual(parse('#/strategies/plugins.example?'),{name:'strategy',key:'plugins.example'});
 assert.deepEqual(parse('#/runs/attempt-1'),{name:'run',id:'attempt-1'});
 assert.deepEqual(parse('#/runs/new?module=plugins.example'),{name:'newRun',module:'plugins.example'});
 assert.deepEqual(parse('#/radar'),{name:'radar'});
 // Round trip: what a page writes is what a page can read back.
 for(const route of [{name:'market'},{name:'strategies',list:{...list,q:'均线',page:3}},{name:'strategy',key:'a b'},{name:'run',id:'x/y'},{name:'newRun',module:'m'},{name:'radar'},{name:'data'}]){
  assert.deepEqual(parse(href(route)),route);
 }
 // An unknown or truncated address is not a blank screen.
 assert.deepEqual(parse('#/nonsense'),{name:'market'});
 assert.deepEqual(parse('#/strategies/'),{name:'strategies',list});
 assert.equal(parse('#/runs/').name,'market');
});

test('the strategy list is sorted, searchable and paged by facts the archive can prove',async()=>{
 const router=await import(pathToFileURL(out));
 const spec=(id,name)=>({strategy_id:id,module:'plugins.'+id,name,description:'规则',defaults:{},parameters:[]});
 const catalog={items:[spec('alpha','甲策略'),spec('beta','乙策略')]};
 const runs=[run('a1','alpha'),run('a2','alpha'),run('a3','alpha'),run('b1','beta')];
 const f=fixture({'research.runs':{items:runs,total:4},'backtest.strategies':catalog});
 try{
  await f.read('apple:archives','research.runs',{limit:2000});await f.read('apple:catalog','backtest.strategies');
  // Default order is attempt count, descending: the strategy you actually use
  // is the one at the top, and the order is a stated fact, not an accident.
  router.go({name:'strategies',list:{...router.DEFAULT_LIST}},true);
  let tree=f.render();
  assert.ok(tree.html.indexOf('甲策略')<tree.html.indexOf('乙策略'),'more attempts first');
  assert.doesNotMatch(tree.html,/点一行进入策略详情/);
  find(tree,'甲策略').onClick({stopPropagation(){}});
  assert.deepEqual(router.routeNow(),{name:'strategy',key:'alpha'});
  assert.doesNotMatch(tree.html,/最近一次/,'no column claims a recency the archive cannot prove');

  // Searching by name narrows the list without losing the other strategy's data.
  router.go({name:'strategies',list:{...router.DEFAULT_LIST,q:'乙'}},true);
  tree=f.render();
  assert.doesNotMatch(tree.html,/甲策略/);assert.match(tree.html,/乙策略/);
  assert.match(tree.html.replaceAll('<!-- -->',''),/1 个策略/);

  // An address that matches nothing says so instead of showing everything.
  router.go({name:'strategies',list:{...router.DEFAULT_LIST,q:'不存在的策略'}},true);
  assert.match(f.render().html,/没有符合筛选条件的策略/);
  router.go({name:'market'},true);
 }finally{router.go({name:'market'},true);f.core.dispose()}
});

test('a screen addressed at an object that is not there says so, and shows nothing else',async()=>{
 const router=await import(pathToFileURL(out));
 const spec={strategy_id:'alpha',module:'plugins.alpha',name:'甲策略',description:'规则',defaults:{},parameters:[]};
 const f=fixture({'research.runs':{items:[run('a1','alpha')],total:1},'backtest.strategies':{items:[spec]}});
 try{
  await f.read('apple:archives','research.runs',{limit:2000});await f.read('apple:catalog','backtest.strategies');
  // A stale or wrong strategy address must not resolve to "the first strategy":
  // that would put another object's numbers under this address.
  router.go({name:'strategy',key:'gone'},true);
  let html=f.render().html;
  assert.match(html,/策略不在存档中/);assert.doesNotMatch(html,/甲策略/);
  assert.match(html,/返回策略列表/);

  router.go({name:'run',id:'gone'},true);
  html=f.render().html;
  assert.match(html,/这次回测不在存档中/);assert.doesNotMatch(html,/甲策略/);

  // The real object still opens, at its own address.
  router.go({name:'strategy',key:'alpha'},true);
  html=f.render().html;
  assert.match(html,/甲策略/);assert.match(html,/配置尝试/);
  router.go({name:'market'},true);
 }finally{router.go({name:'market'},true);f.core.dispose()}
});

test('the strategy detail paginates distinct attempts and opens the correct archive', async()=>{
 const spec={strategy_id:'signal',module:'plugins.example',name:'测试策略',description:'规则',defaults:{},parameters:[]};
 const runs=Array.from({length:21},(_,index)=>run('attempt-'+String(index+1).padStart(2,'0'),index%2?spec.strategy_id:spec.module));
 const f=fixture({'research.runs':{items:runs},'backtest.strategies':{items:[spec]}});
 try{
  await f.read('apple:archives','research.runs',{limit:2000});
  await f.read('apple:catalog','backtest.strategies');
  go({name:'strategy',key:spec.strategy_id});
  const first=f.render();
  assert.match(first.html,/测试策略/);
  assert.match(first.html,/尝试 20</);
  assert.doesNotMatch(first.html,/尝试 21<|attempt-01|attempt-02/);
  find(first,'下一页').onClick();
  const second=f.render();
  assert.match(second.html,/尝试 21</);
  find(second,'尝试 21').onClick({stopPropagation(){}});
  assert.deepEqual(routeNow(),{name:'run',id:runs[20].id});
 }finally{go({name:'market'});f.core.dispose()}
});

test('format and parameter names preserve data; unknown metadata stays explicit',()=>{
 assert.equal(amount('1000000'),'1,000,000');assert.equal(amount('10000000000000001.99'),'10,000,000,000,000,001.99');assert.equal(amount('-0.005'),'-0.01');assert.equal(amount(null),'未提供');assert.equal(day('2024-06-30T23:59:59.999999+00:00'),'2024-06-30');assert.equal(day('2024-02-30'),'未提供');
 const spec={parameters:[{key:'window',label:'观察周期',type:'integer',unit:'天'}]};
 const value=run('secret','module',{params:{window:20,hidden_key:4},market:{codes:['600000','000001']},start:'2024-01-01',end:'2024-12-31',initial_cash:'1000000'}),before=JSON.stringify(value);
 assert.deepEqual(parameters(value,spec),[{name:'观察周期',value:'20 天'},{name:'参数名称未提供',value:'4'}]);assert.equal(configuration(value,spec)[0].value,'600000、000001');assert.equal(JSON.stringify(value),before);
 const names=Object.fromEntries(attemptNames([value]));assert.equal(attemptNames([run('aaa','module'),value],names).get('secret'),'尝试 1');
});

test('the run result displays its equity, stored configuration and paged trade data',async()=>{
 const spec={strategy_id:'signal',module:'plugins.example',name:'测试策略',description:'规则',defaults:{},parameters:[]};
 const archive=run('attempt-one',spec.strategy_id,{start:'2019-01-01',end:'2020-12-31',initial_cash:'100000.00'});
 const orderId='f'.repeat(64);
 const trade={order_id:orderId,symbol:'600000',side:'buy',trade_date:'2020-01-02T00:00:00.000001+00:00',shares:11600,price:34.27,gross_amount:397532,commission:99.38,stamp_duty:0,transfer_fee:3.98,status:'filled'};
 const equity=[{at:'2019-01-01',equity:100000},{at:'2020-12-31',equity:110000}];
 const f=fixture({
  'research.runs':{items:[archive]},'backtest.strategies':{items:[spec]},
  'research.run':({offset})=>({...archive,manifest:{},equity,evidence:[],trades_total:51,
   trades:offset===0?Array.from({length:50},()=>trade):[{...trade,side:'sell'}]}),
  'research.benchmark':{points:[{at:'2019-01-01',close:100},{at:'2020-12-31',close:120}]},
 });
 try{
  await f.read('apple:archives','research.runs',{limit:2000});
  await f.read('apple:catalog','backtest.strategies');
  go({name:'run',id:archive.id});
  await f.read('apple:result:detail','research.run',{id:archive.id,offset:0});
  const page=f.render();
  const chart=page.nodes.find(node=>node.props.option).props.option;
  assert.deepEqual(chart.series[0].data,[100000,110000]);
  find(page,'基准对照').onChange({target:{value:'test-index'}});
  await f.read('apple:result:benchmark','research.benchmark',{id:'test-index',start:'2019-01-01',end:'2020-12-31'});
  const comparison=f.render().nodes.find(node=>node.props.option).props.option;
  assert.deepEqual(comparison.series[1].data,[100000,120000]);
  find(f.render(),'配置详情').onClick();
  assert.match(f.render().html,/100,000/);
  assert.match(f.render().html,/2019-01-01/);
  find(f.render(),'成交记录').onClick();
  const trades=f.render();
  assert.deepEqual(trades.nodes.filter(node=>node.type==='th').map(node=>node.children[0]),
   ['日期','证券','买卖','数量','价格','金额','佣金','印花税','过户费','状态']);
  assert.match(trades.html,/397,532/);
  assert.match(trades.html,/买入/);
  assert.ok(!trades.html.includes(orderId));
  find(trades,'下一页').onClick();
  const offset=f.core.snapshot().targets['apple:result'].values.offset;
  assert.equal(offset,50);
  const inputs={id:archive.id,offset};
  await f.read('apple:result:detail','research.run',inputs);
  assert.deepEqual(f.calls.at(-1),{operation:'research.run',data:inputs});
  assert.match(f.render().html,/卖出/);
  assert.equal(find(f.render(),'下一页').disabled,true);
 }finally{go({name:'market'});f.core.dispose()}
});

test('technical errors are classified without leaking original text',async()=>{
 const secret='a'.repeat(64),raw='Traceback /private/service/plugins.example.py sha256 '+secret;
 const f=fixture({'research.runs':new Error(raw)});
 try{
  go({name:'strategies',list:DEFAULT_LIST});
  assert.doesNotMatch(errorMessage(raw),new RegExp(secret+'|Traceback|plugins|/private'));
  await f.read('apple:archives','research.runs',{limit:2000});
  const page=f.render();
  assert.match(page.html,/操作失败|服务请求失败/);
  assert.doesNotMatch(page.html,new RegExp(secret+'|Traceback|plugins|/private'));
 }finally{go({name:'market'});f.core.dispose()}
});

test('the market has one detail pane and keeps collection controls on the data page',()=>{
 const f=fixture();
 try{
  go({name:'market'});
  const tree=f.render();
  assert.equal(tree.nodes.filter(node=>node.props['data-od-id']==='market-detail').length,1);
  assert.doesNotMatch(tree.html,/collection\.start|collection\.set_automatic|启动采集/);
 }finally{f.core.dispose()}
});

test('recorded security selections remain visible in configuration summaries',()=>{
 const value=run('stored','signal',{symbols:['600009','000002']});
 assert.equal(configuration(value)[0].value,'600009、000002');
 const combined=run('both','signal',{market:{codes:['600009']},symbols:['600009','000002']});
 assert.equal(configuration(combined)[0].value,'600009、000002');
});

test('an archived run still fetches its own detail on open',async()=>{
 // The run list carries headers only; equity, trades and the effective config
 // come from research.run. Gating that request on whether the run is already in
 // the cached archive page left a known run showing "读取中" forever.
 const {readFile}=await import('node:fs/promises');
 const source=await readFile(new URL('../src/apple/Result.tsx',import.meta.url),'utf8');
 const detail=source.split('\n').find(line=>line.includes("'apple:result:detail'")&&line.includes('research.run'));
 assert.ok(detail,'run detail operation must exist');
 assert.ok(!/!known|\bknown\b/.test(detail),'detail must not be gated on archive membership: '+detail);
 assert.match(detail,/,\s*!!runId\s*\)\s*;/, 'only the enabled flag is passed; automatic stays at its default: '+detail);
});

test('benchmark window follows the equity curve instead of a fixed 2020 start',async()=>{
 // A fixed start truncated the comparison line for every run whose backtest
 // began earlier, although the index dataset reaches back to 2003.
 const {readFile}=await import('node:fs/promises');
 const source=await readFile(new URL('../src/apple/Result.tsx',import.meta.url),'utf8');
 assert.ok(!source.includes("'2020-01-01'"),'benchmark start must not be hard-coded');
 assert.ok(/start:\s*day\(equity\[0\]\.at\)/.test(source),'benchmark start must come from the first equity day');
 assert.ok(/end:\s*day\(equity\[equity\.length - 1\]\.at\)/.test(source),'benchmark end must come from the last equity day');
});

test('kline drag and wheel pan the window instead of zooming it',async()=>{
 // A horizontal swipe should walk through time, matching the trading-chart
 // convention. The inside dataZoom defaults (wheel=zoom, no zoomLock) made the
 // gesture feel like a resize, so pin the pan-only configuration.
 const {readFile}=await import('node:fs/promises');
 const source=await readFile(new URL('../src/apple/Market.tsx',import.meta.url),'utf8');
 const lines=source.split('\n');
 const start=lines.findIndex(line=>line.includes("type: 'inside'")&&line.includes('xAxisIndex'));
 assert.ok(start>=0,'inside dataZoom must exist');
 const block=lines.slice(start,start+3).join('\n');
 for(const flag of ['zoomLock: true','moveOnMouseMove: true','moveOnMouseWheel: true','zoomOnMouseWheel: false'])
   assert.ok(block.includes(flag),'missing pan flag: '+flag);
});

test('market kline reads the stored span and has no range picker',async()=>{
 // The chart shows every stored session. The old 250-session default and the
 // "涨跌区间" date inputs are gone; index cards use each benchmark's own span.
 const {readFile}=await import('node:fs/promises');
 const source=await readFile(new URL('../src/apple/Market.tsx',import.meta.url),'utf8');
 assert.ok(!source.includes('benchStart'),'range picker state must be gone');
 assert.ok(!source.includes('涨跌区间'),'range picker label must be gone');
 assert.ok(!source.includes('type="date"'),'no date inputs remain on the market page');
 // data.bars must not be pinned to a window: no start/end in its request.
 const barsCall=source.split('\n').find(line=>line.includes("'data.bars'"));
 assert.ok(barsCall&&!barsCall.includes('start')&&!barsCall.includes('end'),'bars request must not pass a window');
});

test('paper log distinguishes pending orders, fills, cancellations and a recorded hold',async()=>{
 const plan={as_of:'2026-12-02',next_session:'2026-12-03',
  orders:[{symbol:'A',side:'buy',shares:100},{symbol:'B',side:'sell',shares:200}]};
 const f=fixture({'paper.report':{rows:[{at:'2026-12-03',equity:1000,executed_plan:plan,
  trades:[{symbol:'A',side:'buy',shares:100,price:2,gross_amount:200}],
  cancelled:[{symbol:'B',side:'sell',shares:200,reason:'session_ended'}]}],
  today:{cash:800,positions:{A:100},equity:1000},
  plan:{as_of:'2026-12-03',next_session:'2026-12-04',orders:[]}}});
 try{
  go({name:'paper'});
  await f.read('apple:paper','paper.report',{});
  const html=f.render().html;
  for(const action of ['准备买入','准备卖出','买入','撤销卖单','什么都不做','session_ended'])
   assert.ok(html.includes(action),action);
  assert.ok(!html.includes('等待策略决策'));
 }finally{go({name:'market'});f.core.dispose()}
});

test('paper workspace stays viewport-bounded and collapses long order lists and history',async()=>{
 const orders=Array.from({length:25},(_,i)=>({symbol:`sh.6000${String(i).padStart(2,'0')}`,side:'buy',shares:100*(i+1),reason:'regime_h8'}));
 const rows=Array.from({length:45},(_,i)=>({
  at:`2026-10-${String((i%28)+1).padStart(2,'0')}-${i}`,
  equity:1_000_000+i*1000,cash:900_000,positions:{'sh.600000':100},trades:[],
 }));
 const f=fixture({'paper.report':{rows,today:{at:rows[rows.length-1].at,equity:1_044_000,cash:900_000,positions:{'sh.600000':100}},
  previous:{at:rows[rows.length-2].at,equity:1_043_000},change:1000,change_pct:0.001,since_start_pct:0.044,days:45,
  plan:{as_of:'2026-12-04',next_session:'2026-12-07',orders}}});
 try{
  go({name:'paper'});
  await f.read('apple:paper','paper.report',{});
  const html=f.render().html;
  assert.ok(html.includes('paper-page'),'paper route uses viewport-locked container');
  assert.ok(html.includes('下日委托 (25)'),'blotter tab shows order count');
  assert.ok(html.includes('当前持仓 (1)'),'blotter tab shows position count');
  assert.ok(html.includes('历史净值 (45)'),'blotter tab shows ledger row count');
  assert.ok(html.includes('展开全部 25 条委托'),'long plan list is collapsed inside log rail');
  assert.ok(html.includes('加载更早记录（还有 15 天）'),'long daily log is paginated inside rail');
 }finally{go({name:'market'});f.core.dispose()}
});

test('paper workspace renders live opening fills and intraday MTM marks',async()=>{
 const f=fixture({'paper.report':{
  rows:[{at:'2026-12-04',equity:1_000_000,cash:1_000_000,positions:{}}],
  today:{at:'2026-12-04',equity:1_000_000,cash:1_000_000,positions:{}},
  plan:null,
  session:{at:'2026-12-07',executed_at:'2026-12-07T09:31:00+08:00',cash:960_000,
   positions:{'sh.600308':15000},trades:[{symbol:'sh.600308',side:'buy',shares:15000,price:2.53,gross_amount:37950}]},
  live:{at:'2026-12-07',quote_at:'2026-12-07T11:30:00+08:00',phase:'trading',cash:960_000,market_value:39000,
   equity:999_000,positions:{'sh.600308':15000},change:-1000,change_pct:-0.001,since_start_pct:-0.001,
   marks:{'sh.600308':{name:'华泰股份',shares:15000,cost:2.53,open:2.52,previous_close:2.53,price:2.60,market_value:39000,pnl:1050,pnl_pct:0.0277,change_pct:0.0277}}},
 }});
 try{
  go({name:'paper'});
  await f.read('apple:paper','paper.report',{});
  const html=f.render().html;
  for(const token of ['盘中实时','盘中已成交','华泰股份','sh.600308','买入'])
   assert.ok(html.includes(token),token);
  assert.ok(!html.includes('等待策略决策'),'executed live session does not show waiting warning');
 }finally{go({name:'market'});f.core.dispose()}
});

test('paper execution diagnostics separate quote delay, receipt delay and order limits',async()=>{
 const plan={next_session:'2026-12-08',orders:[],submission:{at:'2026-12-08T09:30:00+08:00',
  reserved_cash:'1200',orders:[],cancelled:[],observations:{A:{received_at:'2026-12-08T09:30:05+08:00',
  quote:{data_at:'2026-12-08T09:30:02+08:00'}}}}};
 const row={at:'2026-12-08',source:'sina_best_quote',cash:2000,equity:2000,positions:{},
  trades:[],executed_plan:plan,cancelled:[{symbol:'A',side:'buy',shares:100,reason:'limit_not_marketable'}]};
 const f=fixture({'paper.report':{rows:[row],today:row,plan:null}});
 try{
  go({name:'paper'});await f.read('apple:paper','paper.report',{});
  const html=f.render().html;
  for(const label of ['提交至新报价 2.00–2.00 秒','报价至程序收到 3.00–3.00 秒','超出委托限价 1 笔','交易所停牌及封板状态未核实','提交时冻结 ¥1,200'])
   assert.ok(html.includes(label),label);
 }finally{go({name:'market'});f.core.dispose()}
});

test('radar uses the latest daily date and full intraday basket even on a quiet day',async()=>{
 const day='2026-12-16', prior='2026-12-15';
 const daily={date:day,verdict:'clear',funds:[],reason:'日线未放量',active_count:0,scored:12,total_amount:0};
 const f=fixture({
  'radar.flow':{state:'signal',as_of:'2026-12-04',watermark:day,items:[]},
  'radar.daily':{state:'clear',watermark:day,days:[daily,{...daily,date:prior}]},
  'radar.intraday':{date:day,state:'signal',signal:true,burst_count:6,scored_count:12,items:[]}
 });
 try{
  go({name:'radar'});
  await f.read('apple:radar:flow','radar.flow');
  await f.read('apple:radar:intraday:'+day,'radar.intraday',{day});
  assert.match(f.render().html,/6\/12 只集中成交/);
  await f.read('apple:radar:daily','radar.daily',{days:40});
  go({name:'radarTarget',target:'daily'});
  const list=f.render().html.replaceAll('<!-- -->','');
  assert.match(list,/6\/12/);
  assert.match(list,/分时未扫描/);
  go({name:'radarTarget',target:day});
  const detail=f.render();
  assert.match(detail.html,/达到分时门槛/);
  assert.doesNotMatch(detail.html,/无信号/);
  find(detail,'重新扫描分时').onClick();
  await settle();
  assert.deepEqual(f.calls.at(-1),{operation:'radar.intraday',data:{day}});
 }finally{go({name:'market'});f.core.dispose()}
});

test('paper distinguishes an absent reserve from zero and shows sub-percent chart ticks',async()=>{
 for(const [reserved_cash,expected] of [[undefined,'未提供'],['0','¥0'],['1921.88','¥1,921.88']]){
  const submission={at:'2026-12-18T09:30:00+08:00',orders:[],cancelled:[]};
  if(reserved_cash!==undefined)submission.reserved_cash=reserved_cash;
  const row={at:'2026-12-18',source:'no_execution',equity:1000,cash:1000,positions:{},trades:[],
   executed_plan:{next_session:'2026-12-18',orders:[],submission}};
  const f=fixture({'paper.report':{rows:[{at:'2026-12-17',equity:1010},row],today:row,plan:null}});
  try{
   go({name:'paper'});await f.read('apple:paper','paper.report');
   const tree=f.render(),html=tree.html.replaceAll('<!-- -->','');
   assert.ok(html.includes('提交时冻结 '+expected));
   assert.ok(html.includes('当时冻结 '+expected));
   assert.doesNotMatch(html,/NaN/);
   const tick=tree.nodes.find(n=>n.props.option).props.option.yAxis.axisLabel.formatter;
   assert.deepEqual([0.998,1,1.002].map(tick),['-0.2%','0%','0.2%']);
  }finally{go({name:'market'});f.core.dispose()}
 }
});

test('a reconnecting console keeps the last snapshot without claiming a live connection',()=>{
 const f=fixture({},{status:'retrying',value:{at:Date.now()/1000,modules:[]}});
 try{
  go({name:'data'});
  const html=f.render().html;
  assert.match(html,/重连中/);
  assert.doesNotMatch(html,/状态流正常|stream-dot live/);
 }finally{go({name:'market'});f.core.dispose()}
});

test('market cards give the dates for their return and a deep link uses its own bars before lookup',async()=>{
 const f=fixture({'research.benchmark':{points:[{at:'2013-01-02',close:2},{at:'2026-12-17',close:6}]},
  'data.bars':{dates:['2026-12-17'],candles:[[20,23,18,24]],volumes:[100]}});
 try{
  go({name:'market',code:'sh.600984'});
  await f.read('apple:market:slotA','research.benchmark',{id:'nasdaq_composite'});
  await f.read('apple:market:bars','data.bars',{code:'sh.600984',freq:'日',adj:'不复权'});
  const tree=f.render();
  assert.match(tree.html.replaceAll('<!-- -->',''),/2013-01-02 – 2026-12-17/);
  assert.match(tree.html,/\+200%/);
  assert.match(tree.html,/detail-price num">23</);
  assert.equal(tree.nodes.find(n=>n.props.option).props.option.series[0].type,'candlestick');
 }finally{go({name:'market'});f.core.dispose()}
});

test('factor configuration crosses the display boundary only with valid choices', async()=>{
 const f=fixture({'paper.select':{active:{},archives:[]}});
 const input={action:'configure_factors',reason:'ui_factor_config',factors:['a','b'],
  weight_method:'dynamic_ridge',positions:15,ridge_halflife:90};
 const send=data=>f.read('test:selection','paper.select',data);
 try{
  for(const change of [{factors:[]},{factors:['a','a']},{positions:3},{ridge_halflife:2.1},{unexpected:true}]){
   await send({...input,...change});
  }
  assert.deepEqual(f.calls,[]);
  await send(input);
  await send({action:'reset'});
  await send({action:'rollback',archive_id:'prior'});
  assert.deepEqual(f.calls.map(c=>c.data),[input,{action:'reset'},{action:'rollback',archive_id:'prior'}]);
 }finally{f.core.dispose()}
});

test('paper dual-track renders standby live account, promotion approval banner and parallel arena horse race', async()=>{
 const grad={stage:'incubating',ready:false,disqualified:false,progress:0.25,rebalance_days:5,configured_rebalance_days:5,observed_rebalance_days:null,frequency_label:'周频',days:15,min_days:63,rebalances:3,min_rebalances:12,total_return:0.032,max_drawdown:-0.012,mdd_limit:0.2,sharpe:1.4,avg_drift_bps:8.5,drift_samples:3,gates:{duration:false,fidelity:true,risk:true,performance:true},blockers:[]};
 const arenaA={arena_id:'alpha158',ledger_id:'arena:alpha158',label:'alpha158_dynamic_ridge',arena_status:'active',strategy:'plugins.strategies.alpha158_dynamic_ridge',config:'configs/a.json',paper_start:'2026-12-16',days:15,initial_cash:1_000_000,today:{at:'2026-12-18',equity:1_032_000,cash:100_000,positions:{},nav:1.032},change_pct:0.01,since_start_pct:0.032,graduation:grad,curve:[{at:'2026-12-16',equity:1_000_000,nav:1},{at:'2026-12-18',equity:1_032_000,nav:1.032}]};
 const arenaB={...arenaA,arena_id:'mf_quad',ledger_id:'arena:mf_quad',label:'multi_factor (dedup_12_ml · macro_quad_vol)',graduation:{...grad,days:63,rebalances:12,progress:1,ready:true,stage:'graduated'}};
 const liveReport={
  mode:'live',ledger_id:'live',status:'standby',idle_policy:'cash',strategy:null,config:null,
  paper_start:'2026-12-18',initial_cash:1_000_000,baseline:1_000_000,units:1_000_000,nav:1.0,twr_pct:0,net_invested:1_000_000,total_pnl:0,cashflows:[],
  rows:[{at:'2026-12-18',equity:1_000_000,cash:1_000_000,positions:{},units:1_000_000,nav:1.0,source:'standby_cash'}],
  today:{at:'2026-12-18',equity:1_000_000,cash:1_000_000,positions:{},nav:1.0},previous:null,plan:null,change:null,change_pct:null,since_start_pct:0,days:1,
  workspace:{selected_ledger:'live',live:{status:'standby',strategy:null},arenas:[arenaB,arenaA],pending_promotion:{arena_id:'mf_quad',label:arenaB.label,strategy:arenaB.strategy,config:arenaB.config,proposed_at:'2026-12-18T17:00:00Z',reason:'周频满 63 交易日全部达标',graduation:arenaB.graduation}},
 };
 const f=fixture({'paper.report':liveReport,'paper.select':{live:{}}});
 try{
  go({name:'paper'});
  await f.read('apple:paper','paper.report',{});
  let tree=f.render();
  assert.match(tree.html,/纯现金待命/);
  assert.match(tree.html,/确认切入真正实盘/);
  assert.match(tree.html,/模拟实盘 \(2\)/);
  find(tree,'确认切入真正实盘').onClick();
  await settle();
  assert.deepEqual(f.calls.find(c=>c.operation==='paper.select')?.data,{action:'promote_confirm',arena_id:'mf_quad'});

  // Render arena horse-race view
  const fArena=fixture({'paper.report':{...liveReport,mode:'arena',status:'active',strategy:arenaB.strategy,label:arenaB.label,graduation:arenaB.graduation,workspace:{...liveReport.workspace,selected_ledger:'arena:mf_quad'}}});
  try{
   await fArena.read('apple:paper','paper.report',{});
   const arenaHtml=fArena.render().html.replaceAll('<!-- -->','');
   assert.match(arenaHtml,/并行策略净值赛马/);
   assert.match(arenaHtml,/63\/63 日/);
   assert.match(arenaHtml,/15\/63 日/);
   assert.match(arenaHtml,/已毕业/);
  }finally{fArena.core.dispose()}
 }finally{go({name:'market'});f.core.dispose()}
});

test('radar renders entry/exit confidence meter and ECharts red/green volume bars',async()=>{
 const day='2026-12-23', prior='2026-12-22';
 const buyJudge={direction:'entry',waveform:'impulse',entry_confidence:88,exit_confidence:4,neutral_confidence:8,confidence:88,
  verdict_label:'高确信度 · 国家队进场（88%）',basis:'daily+intraday+shares',summary:'高确信度进场',
  factors:[{label:'成交量形态',score:88,detail:'尖峰脉冲（下跌日放量托底）'},{label:'交易所份额核验',score:92,detail:'沪市宽基份额 当日 +42.7 亿份'}]};
 const sellJudge={direction:'exit',waveform:'plateau',entry_confidence:6,exit_confidence:76,neutral_confidence:18,confidence:76,
  verdict_label:'高确信度 · 国家队离场（76%）',basis:'daily',summary:'高确信度离场',factors:[]};
 const dayRow={date:day,verdict:'signal',funds:[{code:'sh.510300',name:'沪深300ETF',amount:160e8,baseline:60e8,ratio:2.67,year_pct:0.96,active:true,return_pct:-0.016,sign:-1}],
  reason:'6/12 同步放量',active_count:6,scored:12,total_amount:600e8,total_all_amount:820e8,baseline_all_amount:400e8,guard_baseline:380e8,basket_return:-0.016,basket_ratio:2.05,sign:-1,waveform:'impulse',judgment:buyJudge};
 const priorRow={...dayRow,date:prior,basket_return:0.004,sign:1,waveform:'plateau',waveform_info:{waveform:'plateau',plateau_days:10,cv_10d:0.21,plateau_ratio:1.95,elev_10d:0.9},judgment:sellJudge};
 const intra={date:day,state:'signal',signal:true,burst_count:6,scored_count:12,
  shares:{date:day,total_yi:3920.9,delta_1d_yi:42.7,delta_5d_yi:97.3,by_code_delta_yi:{'sh.510300':37.4}},
  judgment:buyJudge,items:[{
  code:'sh.510300',name:'沪深300ETF',at:'20261223141000000',amount:160e8,ratio:1.35,residual_share:0.35,status:'surge',
  window_return:0.0042,window:[0,2],
  series:[
   {at:'20261223140500000',amount:2e8,open:4.0,close:4.01,vwap:4.005,sign:1},
   {at:'20261223141000000',amount:12e8,open:4.01,close:4.03,vwap:4.018,sign:1},
   {at:'20261223141500000',amount:4e8,open:4.03,close:4.02,vwap:4.019,sign:-1},
  ]}]};
 const chinaBoard={ids:['china_pulse'],cards:[{id:'china_pulse',title:'国内政策与 A 股温度',hint:'A股宽度',state:'clear',summary:'中性',note:'说明',as_of:day,events:[],metrics:[
  {key:'cn_turnover',label:'全市场日成交额',unit:'万亿',source:'本地 cn_a',as_of:day,level:1.82,change:0.12,pct:0.88,regime:'常态',state:'clear',chart:'volume_bar',available:true,
   days:[{date:prior,close:1.70,pct:0.7,sign:-1,adv_pct:35},{date:day,close:1.82,pct:0.88,sign:1,adv_pct:68}]}
 ]}]};
 const f=fixture({
  'radar.flow':{state:'signal',as_of:day,watermark:day,items:[],judgment:buyJudge},
  'radar.intraday':intra,
  'radar.scan':{as_of:null,items:[],total_count:1773,surge_count:0},
  'radar.daily':{state:'signal',watermark:day,as_of:day,days:[dayRow,priorRow]},
  'radar.board':chinaBoard,
 });
 try{
  go({name:'radar'});
  await f.read('apple:radar:flow','radar.flow');
  await f.read('apple:radar:intraday:'+day,'radar.intraday',{day});
  await f.read('apple:radar:scan','radar.scan',{summary_only:true});
  const overviewHtml=f.render().html.replaceAll('<!-- -->','');
  assert.match(overviewHtml,/高确信度 · 国家队进场（88%）/);
  assert.match(overviewHtml,/进场 88%/);
  assert.match(overviewHtml,/离场 4%/);
  assert.match(overviewHtml,/1773 只监测中/);

  go({name:'radarTarget',target:'daily'});
  await f.read('apple:radar:daily','radar.daily',{days:40});
  const dailyTree=f.render();
  const dailyOpt=dailyTree.nodes.find(n=>n.props.option)?.props.option;
  assert.equal(dailyOpt.series[0].type,'bar');
  assert.equal(dailyOpt.series[0].data[0].itemStyle.color,'#d93025');
  assert.equal(dailyOpt.series[0].data[1].itemStyle.color,'#16875d');
  assert.ok(dailyOpt.series[0].markArea.data.length===1);
  assert.match(dailyTree.html.replaceAll('<!-- -->',''),/离场 76%/);

  go({name:'radarTarget',target:day});
  const dayTree=f.render();
  const intraOpt=dayTree.nodes.find(n=>n.props.option)?.props.option;
  assert.ok(intraOpt.series.some(s=>s.type==='bar'&&s.name==='5分钟成交额'));
  assert.ok(intraOpt.series.some(s=>s.type==='line'&&s.name==='均价'));
  assert.match(dayTree.html.replaceAll('<!-- -->',''),/交易所份额核验/);
  assert.match(dayTree.html.replaceAll('<!-- -->',''),/份额 \+37\.4 亿份/);

  go({name:'radarTarget',target:'china_pulse'});
  await f.read('apple:radar:board:china_pulse','radar.board',{id:'china_pulse'});
  const macroTree=f.render();
  const macroOpt=macroTree.nodes.find(n=>n.props.option)?.props.option;
  assert.equal(macroOpt.series[0].type,'bar');
  assert.equal(macroOpt.series[0].data[0].itemStyle.color,'rgba(22,135,93,0.68)');
  assert.equal(macroOpt.series[0].data[1].itemStyle.color,'#d93025');
 }finally{go({name:'market'});f.core.dispose()}
});
