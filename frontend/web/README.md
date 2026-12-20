# Web 界面

苹果风格界面。入口 `src/Workspace.tsx`，地址与路由在 `src/app/router.ts`，视觉系统 `src/apple/theme.css`，页面与通用组件在 `src/apple/`。

五个主入口在宽屏使用侧栏，在窄屏使用标签导航。策略页可以新建回测、查看单次结果。

| 地址 | 页面 | 内容 |
| --- | --- | --- |
| `#/paper` | 模拟实盘 | 当日盈亏、持仓、委托、净值对比和执行诊断 |
| `#/market`、`#/market/:code` | 行情 | 基准指数卡、自选与证券检索、K 线 / 成交量 / 均线、证券信息、基准收盘曲线 |
| `#/strategies` | 策略研究 | 策略分组表（搜索、筛选、列头排序、分页）、运行状态、数据集、模拟账本与因子配置 |
| `#/strategies/:key` | 策略详情 | 策略定义与参数、每次配置尝试的收益/回撤/夏普与状态，点行进入单次回测 |
| `#/runs/:id` | 回测结果 | 四项指标、权益曲线与基准对照、effective_config 配置详情、成交记录分页、数据限制 |
| `#/runs/new` | 新建回测 | 填写参数 → 提交回测任务 → 查看进度与结果 |
| `#/radar`、`#/radar/:target` | 雷达 | 信号概览、宏观指标、逐日与分时观察 |
| `#/data` | 中控台 | 模块状态、日志、采集开关，展开后可选择数据源或执行诊断 |

列表的搜索条件、排序和页码随地址保存。证券详情和每次回测都有独立地址。

操作清单和输入校验统一在 `frontend/display/src/features.ts`。写操作由用户触发。诊断面板展开时才读取数据源，来源命令需要先选中数据源。查询任务使用任务编号，修复使用本次体检返回的可修复项编号。

## 刷新策略

- 策略目录与存档按页面需要读取。新建回测先读目录。提交后按任务编号查询进度，任务成功后刷新存档。
- 模拟实盘每 30 秒刷新一次，离页停止。雷达依次读取最近 5 个交易日的分时数据，同一日期的成功结果复用 60 秒。
- 中控台通过一条 `EventSource` 连接接收 `system.console`。浏览器负责重连，断线期间保留上一份快照并显示重连状态。离页关闭连接。
- 图表首次挂载时加载 ECharts。尺寸变化由 `ResizeObserver` 通知，卸载时断开观察并销毁实例。

总览只读小表、内存态和目录条目数。`data.status` / `data.research_inputs` 会扫数百万行，`research.runs` 要读上千个目录头，都不进每秒流；策略·回测卡只取计数与最近一次任务，完整索引由「进入」下钻按需触发。

`collection.console` 故意不复用 `collection.automatic`：后者是诊断视图，会把历史 job 的全部失败明细塞进响应（实测超过 1 MB），不适合每秒推送。

K 线显示已存区间。指数卡读取每个基准已有的区间。回测结果页用权益曲线的起止日期查询对照基准。

## 协议与验证

浏览器通过 `src/backend.ts` 调用 `POST /api/protocol`，中控台状态额外走 `GET /api/console/stream`（SSE）。两条入口共用同一套 loopback Host / Origin 校验；SSE 请求也通过协议目录进入后端，只是不触发写操作。页面通过 `useOperation` 读取交互状态并提交操作，核心校验输入、追踪请求和结果。页面样式来自 `src/index.css` 和 `src/apple/theme.css`。

运行验证：

```sh
npm run test:dev
npm run lint
npm run build -- --outDir /tmp/readable-web-build
```

受控浏览器检查页：

```sh
node scripts/visual.mjs
```

命令输出临时 HTML 路径。此页使用真实组件与交互核心，后端是固定测试替身，不连接生产服务。可用页面片段：`#market`、`#strategies`、`#result`、`#config`、`#trades`、`#data`、`#run`。未登记的只读 operation 返回空资源以显示空态，写操作仍被测试替身拒绝。

组件测试通过服务端渲染调用真实事件，未替换组件或 hooks；它不验证浏览器生命周期、实际图表绘制或手机尺寸。
