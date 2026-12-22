# AI 协作说明：My AI Trading Agent

> 这是一份给下次接手项目的 AI/开发者的“工作地图”。开始任何改动前，先读本文件，再按需要阅读 [`README.md`](README.md) 与 [`docs/architecture.md`](docs/architecture.md)。
>
> 项目目标是**研究优先的个人投资跟踪与模拟交易工具**：围绕用户手动选择的股票、ETF 和场外基金做深度跟踪、解释和模拟，股票模拟账户另有动态全市场选股。所有成交只写模拟账本。

## 1. 30 秒了解项目

### 按账户选择纯量化或 LLM 辅助

先读[模拟账户决策模式](docs/decision-modes.md)。`agent_accounts.settings.use_llm` 缺省为真。纯量化按账户基础分门槛审核并跳过所有模拟交易模型调用，两种模式共用 `execute_buy` 核价、检查设置版本及风控。详见 [研究 Agent 实现说明](docs/research-agents.md)。仅在辅助模式，买入必须经过自主工具研究、加权评分、报价重查及硬规则。持仓检验默认关闭，按账户独立版本隔离；既有止盈止损先执行。新表 `agent_accounts` / `agent_audits`，迁移 `20261110_01`。核心组合入口为 `interfaces/facade/research_agents.py`，前端为 `AgentSettingsPanel.tsx`。缺失因子仍不等于不利因子，但研究本身证据不足会独立暂缓新买入。

### 多模拟账户

- 本轮未建仓原因来自该账户最新持久化运行的 `decision_reports`：概览、行情/收盘价刷新、账户设置更新均保留；下一轮结果（含失败或空结果）覆盖旧原因。收盘估值模式下轮询运行历史也同步原因，不切换估值模式。

- `account_type=equity|etf` 区分股票和境内场内 ETF 账户，ETF 使用 `market=a_share`（不是场外基金 `fund`）；迁移 `20261022_01` 为旧账户默认 equity。创建后类型固定，更新本金、买卖记账均保留类型。ETF 候选由 `interfaces/facade/etf_simulation.py` 按账户设置从自选中抽取最近最多 50 个 ETF，或使用动态场内 ETF 名单，调用共享行情与应用层排名，不回退股票；空池和单标的失败显示提示。复用因子、个人纪律、止盈止损、账户盈亏及 A 股交易时段定时复核。当前按 100 份单位、T+1 保守模拟；不支持场外申赎和 ETF T+0。候选不是全市场基金排名。

- 删除账户：`DELETE /api/v1/ai-simulation/accounts/{portfolio_id}` 将账户置为 `archived`，保留本金、持仓与历史账本，不执行卖出。活动账户列表和定时复核排除归档账户；前端二次确认后切换至剩余账户。与运行/更新共用账户锁，运行中返回 409。当前没有前端恢复入口，恢复需后端维护；切勿物理删除历史账本。

- 账户纪律隔离：`discipline_ids` 持久化在账户，创建默认空列表，设置时分别勾选；`None` 请求字段兼容旧客户端，保留当前选择，显式 `[]` 清空选择。定时复核携带该账户的纪律 ID，买入/卖出仅评估选中且匹配标的的纪律；失效选择会明确报错，不静默放宽约束。
- 迁移 `20261019_01` 给旧账户绑定迁移时同市场已启用纪律，以保留既有保护规则；新建账户不会继承此列表。纪律和策略模板本身可复用，编辑共同选择的模板会影响相关账户；需要不同规则应创建不同模板。

- 同一市场允许多个账户；沿用 `ai_simulation_portfolios` 的 UUID 主键，不需要重建旧数据或迁移表结构。
- `GET/POST /api/v1/ai-simulation/accounts` 列表/创建账户；创建仅保存本金与配置，不立即运行交易。账户市场不可更改。公共行情和规则模板可复用；策略及纪律选择、现金、持仓、交易和历史以账户 ID 隔离。
- overview/runs 查询增加 `portfolio_id`，run/settings 请求体同样携带该字段。缺失 ID 时仅兼容该市场唯一账户；多个账户必须明确选择，不再隐式操作最后更新的账户。无效或跨市场 ID 拒绝执行。
- 调度逐个账户传入 ID；进程内按 ID 互斥执行/更新，避免同一账户重复下模拟单（当前单后端进程部署；多进程扩容需要数据库锁）。前端请求、缓存以及组件实例均按账户 ID 隔离。切换不暂停其他账户的定时任务。
- 总览候选预览在该市场存在多个账户时使用明确标注的默认预算，不擅自选择任一账户。

### 收盘估值与休眠诊断

- 收盘刷新成功后，通过 `domain/ability/closing_prices.py` 端口和 `infrastructure/repo/closing_prices.py` 保存 `closing_price_cache`（迁移 `20261013_01`）。每标的/市场/类别/币种仅保留一个最新未复权日线窗口，最多 90 根；按最新交易日和抓取时间条件 upsert，防止并发旧响应覆盖新缓存。缓存仅用于估值，绝不作为自动交易触发数据。
- 刷新失败时仅允许复用交易所最近已结束交易日的缓存；保留交易日期、来源和抓取时间。不能把上个交易日缓存冒充今日收盘价。数据库保存失败不丢弃本次有效价格，会返回提示。
- `domain/service/monthly_basis.py`：AI 持仓传入 `opened_at`；本月买入以均价为基准，跨月持仓用月初前收盘价。缺少月初价时按成本估算并明确提示不是严格月收益。手动录入未提供真实买入日期，不用录入时间冒充买入时间。这里统计当前剩余持仓，不是包含已平仓损益、分红、费用的完整月度账本。

- AI 选股与交易和手动模拟持仓均提供“刷新收盘价”；GET overview 的 `close_only=true` 只计算估值，不写交易、运行历史或账户。
- `interfaces/facade/closing_valuation.py` 复用历史行情适配器，使用未复权价格及交易所日历，排除尚未收盘的日线，返回实际价格日期。无可用收盘价时不以盘中价格替代。
- AI 页可通过“刷新最新行情”退出收盘估值模式；收盘模式下继续刷新运行历史，不用盘中价格覆盖收盘估值。
- `domain/service/simulation_failure.py` 区分网络、权限和休眠证据。调度延迟并伴随网络错误仅标“疑似电脑休眠中，A股权限获取失败”；有宿主机确认证据才使用无“疑似”的文案。原始错误保存在运行记录 notices，可展开查看。不会追溯改写旧记录。
- Docker 无法让休眠电脑保持计算，也无法单凭 DNS 错误确认宿主机休眠；需保持电脑唤醒或部署常驻服务器。

| 项目项 | 约定 |
| --- | --- |
| 项目名 | My AI Trading Agent |
| 前端 | `frontend/`：React 19 + TypeScript + Vite |
| 后端 | `backend/`：Python 3.12+、FastAPI、uv、SQLAlchemy、Alembic |
| 架构 | DDD + 六边形（端口/适配器），前后端完全分离 |
| 数据库 | 私有 PostgreSQL；业务 schema 是 `trading_agent` |
| 核心范围 | A 股、港股、美股、场内 ETF、场外公募基金；自选跟踪、研究分析、个人策略/纪律、手动模拟持仓、AI 模拟持仓 |
| 不做什么 | 不保存券商交易密钥、不连接真实下单链路、不把研究结论伪装成确定投资建议 |

最重要的业务原则：

1. **范围隔离。** 自选研究只刷新自选，ETF 模拟默认从自选 ETF 中筛选，按账户可开启动态选基。股票模拟按账户配置范围，默认使用动态全市场。
2. **数据源可降级、每份数据可追溯。** 返回值应保留 `source` 与时间；日终数据不能被标成实时数据。
3. **个人纪律是可选硬约束。** 未配置适用纪律时，AI 模拟交易按策略、因子与风险预算判断；配置并启用后，必须满足纪律买入条件才允许模拟建仓。
4. **缺失项不算逆风。** 新建仓按适用因子的可用比例保留原预算的 25% 至 100%。预算不足以覆盖最小交易单位及费用时跳过，不因缺失自动卖出。
5. **场外基金与股票不同。** 只展示净值与定期披露资料；没有真实 OHLCV 时，不能虚构 K 线、成交量、资金流或技术因子。

## 2. 首次接手时的检查清单

1. 在仓库根目录确认当前分支和未提交改动：`git status --short`。
2. **不要读取、打印、提交或重写**根目录 `.env`、`backend/.env`、系统凭据文件或任何 API Key。
3. 阅读本文件中与任务相关的“快速定位”表，而不是跨层复制已有逻辑。
4. 若改 Python：在 `backend/` 用 `uv run pytest` 和 `uv run ruff check src tests` 验证。
5. 若改前端：在 `frontend/` 执行 `npm run build`。
6. 新增持久化实体时：新增 Alembic migration，更新 SQLAlchemy model、repository、领域模型和测试；不要手工改线上 schema。
7. 新增供应商时：先定义/复用 application port，再在 `infrastructure/rpc/` 写适配器；不要从 `domain` 或 React 直接调用第三方 SDK/API。

## 3. 启动、测试与部署

### 本地开发

后端依赖由 `uv` 管理，虚拟环境为 `backend/.venv`。不需要手动激活；`uv run` 会自动使用它。

```bash
# 终端 1：后端
cd backend
uv sync --all-extras
uv run alembic upgrade head
uv run uvicorn ai_trading_agent.interfaces.api.app:app --app-dir src --reload --port 8000

# 终端 2：前端
cd frontend
npm install
npm run dev
```

- 前端开发地址：`http://127.0.0.1:5173`
- 后端健康检查：`http://127.0.0.1:8000/healthz`
- FastAPI 交互文档：`http://127.0.0.1:8000/docs`
- Vite 已将 `/api` 和 `/healthz` 代理至端口 `8000`。

### 验证命令

```bash
cd backend
uv run pytest
uv run ruff check src tests

cd ../frontend
npm run build
```

### 私有部署

[`docker-compose.yml`](docker-compose.yml) 包含五项独立服务：

```text
Browser ── HTTPS / reverse proxy ── React/Nginx ── FastAPI ── PostgreSQL
                                                └── 外部行情、资讯、LLM 服务
```

- Docker 默认只把前端绑定为 `127.0.0.1:8090`（可用 `FRONTEND_PORT` 覆盖）；公网暴露应由宿主机反向代理和 TLS 负责。
- `credential-init` 在首次启动时把随机 PostgreSQL 密码写入 `postgres_credentials` 命名卷；`postgres`、`migrate`、`backend` 只通过只读文件使用，不把密码写入 Git 或项目 `.env`。
- 本机完整部署叠加 `docker-compose.hithink.yml`，把用户级同花顺凭据文件只读挂载到后端；凭据值不进入镜像、Compose 文件或项目 `.env`。
- Docker Desktop 中的后端用 `host.docker.internal` 访问 Mac 上的 Futu OpenD；不要把容器内 `127.0.0.1` 当作宿主机。
- 多个后端副本时，只允许一个副本启用定时任务，避免重复抓取与重复模拟交易。

## 4. 完整目录地图

```text
AI-Trading-Agent/
├── AI_README.md                    # 本文件：AI 接手说明
├── README.md                       # 面向使用者的概览与启动说明
├── docs/architecture.md            # 设计原则、数据源和安全边界
├── docker-compose.yml              # 私有部署拓扑
├── backend/
│   ├── .env.example                # 仅非敏感配置示例；绝不放真实密钥
│   ├── pyproject.toml              # Python/uv 依赖与质量工具配置
│   ├── alembic.ini                 # Alembic 配置
│   ├── migrations/versions/        # 按日期编号的 PostgreSQL 迁移
│   ├── src/ai_trading_agent/
│   │   ├── domain/                 # 纯业务规则；不依赖 FastAPI/SQLAlchemy/SDK
│   │   ├── application/            # 用例、端口和流程编排
│   │   ├── infrastructure/         # 数据库、配置、外部数据源适配器
│   │   └── interfaces/             # HTTP、DTO、组装层、定时任务
│   └── tests/                      # 与源代码层级相对应的 pytest 测试
└── frontend/
    ├── src/App.tsx                 # 组合各工作区，保留研究和手动持仓
    ├── src/Workspace.tsx           # 固定导航和哈希路由，默认 trading，市场总览 dashboard
    ├── src/trading/Accounts.tsx    # AI 模拟账户选择、设置、手动运行、按账户读取和刷新
    ├── src/trading/TradingDashboard.tsx  # 首页指标、资金分布、持仓、决策、运行记录
    ├── src/trading/RunChart.tsx    # 复核记录的评分和总权益曲线
    ├── src/trading/ExitProtection.tsx  # 持仓保护价与分批卖出计划
    ├── src/trading/dashboard.css   # 交易首页与小屏布局，导航样式在 src/workspace.css
    ├── src/display.ts              # 中文标签及金额、涨跌、日期格式
    ├── test/trading.test.mjs       # npm test 运行隔离的渲染测试
    ├── src/api.ts                  # 所有 HTTP DTO 与请求函数的唯一入口
    ├── src/styles.css              # 全局样式（浅色、紧凑 UI）
    ├── src/main.tsx                # React 启动入口
    ├── vite.config.ts              # 开发服务器与 API 代理
    └── nginx.conf                  # 生产环境同源 API 反向代理
```

## 5. 后端分层：职责与依赖方向

依赖方向必须保持如下形态：

```text
interfaces (HTTP / facade / DTO / scheduler)
                      ↓
              application (use cases / ports)
                      ↓
                  domain (rules / models)
                      ↑
infrastructure (DB / external API / configuration adapters)
```

### `domain/`：业务真相，保持纯净

| 子目录 | 含义 | 典型文件 |
| --- | --- | --- |
| `aggregate/` | 有边界和不变式的业务对象 | `market.py`、`watchlist.py`、`ai_simulation.py`、`discipline.py` |
| `ability/` | 可复用领域能力 | `factors.py`：10 个声明式因子及防前视诊断 |
| `enums/` | 市场、标的、候选、研究等受控枚举 | `market.py`、`candidates.py` |
| `service/` | 跨聚合的纯业务决策 | `ai_simulation.py`、`discipline_entry.py`、`factor_analysis.py`、`position_metrics.py` |
| `event/` / `query/` | 预留的事件与查询扩展边界 | 当前不应塞入重复业务实现 |

禁止在 `domain/` 中：读取环境变量、发 HTTP、导入 FastAPI/SQLAlchemy、调用 pandas/第三方金融 SDK、直接写数据库。

### `application/`：用例和端口

| 文件/方向 | 负责什么 |
| --- | --- |
| `ports.py` | 供应商无关的市场数据、候选、基金研究等 Protocol；新增外部能力先考虑这里 |
| `market_data.py` / `a_share_quote_failover.py` | 获取行情与 A 股多源降级策略 |
| `research.py` / `technical.py` / `funds.py` | 基本面、资金流、情绪、K 线技术与基金研究用例 |
| `factors.py` | 因子注册表查询用例 |
| `portfolio.py` / `watchlist_analysis.py` | 自选、手动模拟持仓与分析快照的用例 |
| `strategies.py` / `disciplines.py` | 版本化策略与个人纪律的保存/查询用例 |
| `market_scans.py` / `candidates.py` | 候选排序、扫描记录与 7 天清理 |

`application` 可以依赖 `domain`，并只通过 `ports` 表达对数据库或供应商的需要；它不能反向 import 具体 `infrastructure/rpc` 实现。

### `infrastructure/`：可替换的技术实现

| 子目录 | 含义 | 快速入口 |
| --- | --- | --- |
| `config/` | 在组合层读取配置并做范围校验 | `providers.py`、`news.py` |
| `repo/` | SQLAlchemy ORM 与 repository 实现 | `models.py`、`database.py`、`portfolio.py`、`ai_simulation.py` |
| `rpc/` | 每个外部系统一个适配器 | `hithink_*.py`、`futu_*.py`、`tushare_*.py`、`tencent_market.py`、`akshare_news.py`、`llm_*.py` |
| `common/` | 仅放真正共享的基础技术工具 | 不应放业务规则 |

外部 API 的异常必须在适配器侧转换成可理解的 provider error；上层应把可选数据的失败变成 `notices`，不要因为一项辅助数据失败让整个自选页面崩溃。

### `interfaces/`：交付与组合层

| 子目录 | 含义 | 快速入口 |
| --- | --- | --- |
| `api/` | FastAPI 路由和应用生命周期 | `api/app.py` |
| `model/` | HTTP request/response DTO；不直接暴露 domain object | `model/http.py` |
| `facade/` | 将 use case、repository、provider 组合为完整页面/API 行为 | `research_workspace.py`、`watchlist_analysis.py`、`ai_simulation.py` |
| `adapter/` | 将环境/运行时输入适配入应用 | `adapter/environment.py` |
| `task/` | 无状态、可取消的循环定时任务 | `task/market_scans.py` |
| `mq/` | 未来消息队列扩展边界 | 当前不放重复实现 |

`interfaces/facade/` 是“选什么 provider、如何降级、哪些可选信息可失败”的组合位置。不要把这些编排散落到 FastAPI 路由或 React。

## 6. 关键业务能力与快速定位

| 需要修改的功能 | 先看哪里 | 关联位置 |
| --- | --- | --- |
| 证券代码/市场/币种规范化 | `domain/aggregate/market.py` | 所有请求都经 `research_workspace.instrument_from_query()` 构造 `Instrument` |
| 自选添加、删除、列表 | `interfaces/facade/portfolio.py`、`application/portfolio.py` | 表：`watchlist_items`；前端：`WatchlistWorkspace` |
| 自选的标签与 AI 解读 | `interfaces/facade/watchlist_analysis.py` | 表：`watchlist_analysis_snapshots`；定时任务从 `api/app.py` lifespan 启动 |
| 自选详情/K 线/Volume Profile | `application/technical.py`、`domain/aggregate/technical.py` | 前端：`WatchlistDetail`、`TechnicalStudyView`、`CandlestickChart` |
| A 股财务、估值、现金流、催化剂 | `infrastructure/rpc/hithink_watchlist_detail.py` | API：`/watchlist/{id}/deep-dive` |
| 基金/ETF 资料与净值 | `infrastructure/rpc/hithink_funds.py` | 前端：`FundWorkspace`、`FundWatchlistDetail` |
| 研究：基本面/情绪/资金流/期权/因子 | `application/research.py`、`domain/aggregate/research.py`、`domain/service/factor_analysis.py` | HTTP：`POST /api/v1/research` |
| 10 因子定义 | `domain/ability/factors.py` | API：`GET /api/v1/factors`；因子是声明式元数据，不执行用户代码 |
| 个人策略 | `domain/aggregate/strategy.py`、`application/strategies.py` | 表：`strategy_profiles`；前端：`StrategyWorkspace` |
| 个人纪律 | `domain/aggregate/discipline.py`、`domain/service/discipline_entry.py` | 表：`trading_disciplines`；前端：`DisciplineWorkspace` |
| 手动模拟持仓/盈亏 | `domain/service/position_metrics.py`、`interfaces/facade/portfolio.py` | 表：`paper_positions`；前端：`ManualPaperPortfolioWorkspace` |
| AI 模拟选股与交易 | `interfaces/facade/ai_simulation.py`、`domain/service/ai_simulation.py`、`domain/service/simulated_execution.py` | 表：`ai_simulation_*`；前端：`AiSimulationWorkspace` |
| AI 市场问答 | `interfaces/facade/market_assistant.py`、`infrastructure/rpc/llm_advisor.py` | 前端：`MarketAssistant` |
| 盘后快报、指数与板块轮动 | `interfaces/facade/market_brief.py`、`infrastructure/rpc/hithink_market_brief.py` | 前端：`Dashboard` |
| 财经资讯与情绪 | `application/news.py`、`infrastructure/rpc/akshare_news.py`、`infrastructure/rpc/llm_news.py` | 前端总览：`OverviewNews` |
| 数据保留/全市场扫描 | `application/market_scans.py`、`infrastructure/repo/market_scans.py` | 默认只保留 7 天扫描快照 |
| 文档 OCR / 交易日志 | `repo/models.py` 的 `DocumentRecord` / `TradeJournalRecord` | UI 和表结构已预留，上传/OCR/导入用例尚未完成 |

## 7. API 地图

所有浏览器请求必须集中在 [`frontend/src/api.ts`](frontend/src/api.ts)；前端组件不得自行 `fetch`。

| 范围 | 主要接口 |
| --- | --- |
| 系统 | `GET /healthz` |
| 因子 | `GET /api/v1/factors`、`GET /api/v1/factors/{identifier}` |
| 行情/名称 | `POST /api/v1/market/quote`、`POST /api/v1/instruments/resolve` |
| 总览 | `GET /api/v1/market/post-market-brief`、`POST /api/v1/assistant/market-question`、`GET /api/v1/news` |
| 候选/扫描 | `GET /api/v1/market/candidates`、`POST /api/v1/market/scans/{market}`、`GET /api/v1/market/scans/{market}/latest` |
| 研究 | `POST /api/v1/research`、`POST /api/v1/funds/research`、`POST /api/v1/technical/study` |
| 自选 | `GET/POST /api/v1/watchlist`、`DELETE /api/v1/watchlist/{id}`、`GET /api/v1/watchlist/analyses`、`POST /api/v1/watchlist/{id}/analysis/refresh`、`GET /api/v1/watchlist/{id}/deep-dive` |
| 手动模拟持仓 | `GET/POST /api/v1/paper-positions`、`DELETE /api/v1/paper-positions/{id}`、`GET /api/v1/paper-positions/valuations`、`GET /api/v1/paper-positions/overview` |
| AI 模拟交易 | `GET /api/v1/ai-simulation/overview`、`GET /api/v1/ai-simulation/runs`、`POST /api/v1/ai-simulation/run`、`PUT /api/v1/ai-simulation/settings` |
| 策略 / 纪律 | `GET/POST /api/v1/strategies`、`PUT /api/v1/strategies/{id}`、`GET/POST /api/v1/disciplines`、`PUT /api/v1/disciplines/{id}` |

请求和响应的权威结构在 `interfaces/model/http.py` 与 `frontend/src/api.ts`；新增字段时两边同步修改，并添加 API 测试。

## 8. 数据源、能力和降级顺序

### 数据提供方矩阵

| 数据源 | 主要用途 | 凭据 | 适用与限制 |
| --- | --- | --- | --- |
| Futu OpenD | A/港/美行情、K 线、盘口、期权、分批快照 | 本机 OpenD + 账户行情权限 | 优先实时来源；市场权限取决于账户 |
| Hithink Finance | A 股快照/日 K/财务/估值、指数、板块、ETF、场外基金 | **hithink-finance Skill 的系统级私密凭据** | 场内 ETF 有真实行情与日线；场外基金是净值与定期披露 |
| Tushare Pro | A 股日线、`daily_basic`、财务、资金流、扫描 | `TUSHARE_TOKEN` | 部分接口需积分/权限；日线不是盘中实时价 |
| 腾讯公开行情 | A 股免费末级报价降级 | 不需 key | 实验性公开源，只作研究/展示，不作执行价格 |
| AKShare | 公开财经资讯采集 | 不需 key | 上游网页可能变化/限流；东方财富/Sina 并行合并、定向公开检索补充、短时缓存 |
| LLM（兼容 Chat Completions） | AI 问答、资讯摘要、自选解读 | `LLM_API_KEY` 等 | 只能解释已有、明确标记来源的数据；不能绕过数据缺口编造事实 |

### A 股行情降级链路

```text
Futu OpenD
  ↓ 失败、超时或权限不足（有冷却期）
Hithink Finance
  ↓
腾讯公开行情
  ↓
Tushare 日线（明确标记为日终/非实时）
```

实现位置：`interfaces/facade/research_workspace.py` + `application/a_share_quote_failover.py`。

### 选股范围和动态股票池

- 在 `interfaces/facade/stock_universe.py` 绑定账户范围、交易日历、全市场扫描与盘中批量报价。A 股用 Tushare 上市名单和最近一次已收盘的日线，估值可缺。盘中依次尝试腾讯、同花顺、Futu。港美股用 Futu 股票名单和快照，受 OpenD 权限限制。
- `domain/service/market_universe.py` 负责去重、数据日期、风险名称、成交额和分位打分。`application/dynamic_selection.py` 管理快照复用、分批报价、并发和覆盖率。运行时通过 `today_candidates(app=...)` 进入，禁止因获取失败改用固定样本。
- `interfaces/model/agent.py` 中的 `stock_scope` 可选 `market/watchlist/custom`。指定代码在 `stock_symbols`。配置保存在已有的 `agent_accounts.settings` 中。股票账户之间不共享决策。前端入口为 `AgentSettingsPanel.tsx`。
- `interfaces/facade/ai_simulation.py::_screen_for_account` 按账户剔除已持有和刚卖出的股票，再筛掉超预算候选。运行记录和研究审计中保留覆盖说明。交易时段内每 10 分钟复核，详见[动态选股](docs/stock-selection.md)。
- 同花顺的日线、净值和披露日期按北京时间取日历日。行情时间戳仍为精确的 UTC 时刻。日线、估值和年报并发采集，年报使用两次请求的超时预算，缺失项单独标注。


### 基金/ETF 代码与数据语义（高频踩坑）

| 类型 | UI 市场 | `instrument_type` | 合法/规范化代码例 | 数据语义 |
| --- | --- | --- | --- | --- |
| 场内 ETF | `a_share` | `etf` | `159995.SZ`、`510300.SH` | 有场内快照、日 K、真实 OHLCV，可做技术研究 |
| 场外公募基金 | `fund` | `fund` | `002010.OF` | 净值、收益/回撤、定期披露的持仓和配置；没有盘中成交量 |
| A 股股票 | `a_share` | `equity` | `600519.SH`、`000001.SZ` | 行情、K 线、基本面、估值；资金流依 Tushare 权限 |

`domain/aggregate/market.py` 会将明确类别的裸六码自动规范为同花顺所需 `thscode`：ETF 加 `.SH/.SZ`，场外基金加 `.OF`。不要删除或绕过这一步，否则同花顺基金接口会返回“无数据”。

## 9. 研究、因子、策略、纪律和 AI 的关系

```text
自选标的 / 候选样本
       │
       ├─ 行情、K 线、基本面、估值、资金流、新闻情绪
       ├─ 10 个内置因子（可用 / 支持 / 不利 / 缺失）
       ├─ 选中的个人策略（研究筛选条件与最严格仓位上限）
       └─ 适用的启用个人纪律（硬性买入/加仓/止盈/清仓门槛）
                               │
                               ▼
             可解释标签 + LLM 解读 + 人工复核动作
                               │
                    仅 AI 模拟账户可写入模拟交易记录
```

### 总览入场候选与 AI 模拟卖出计划（`adaptive_v2`）

总览组件 `frontend/src/BestEntryPanel.tsx` 调用只读 `GET /api/v1/market/best-entries?market=a_share`。
接口位于 `interfaces/facade/ai_simulation.py::best_entry_candidates`，与模拟买入共用 `_stock_pool` 和 `_assess_entry_rules`。
[股票复排与历史对照](docs/stock-selection.md) 的核心为 `domain/service/stock_selection.py`，分位数与秩相关共用 `domain/ability/factors.py`。离线复算入口为 `backend/scripts/compare_stock_selection.py`，编排位于 `application/selection_replay.py`。
先从动态股票池按行情和预算筛至最多十只，再按账户/所选策略/个人纪律/因子/有效行情检查，最多返回三只；不保证凑满。
同市场恰有一个股票账户时使用其现金、槽位、策略和复排参数。其余情况使用内存中的 10 万本金预览，不写账户或订单。
页面可切换三个股票市场，展示报价时间、数据来源、缺失因子数与未入选原因；候选不是全市场最优保证。

权威机构并不存在适用于所有标的的“保证卖点”。当前版本将经典价格风控、波动自适应和多证据确认组合为确定性规则：

1. 个人纪律最高优先级：有适用且启用的纪律时，只按其止盈/清仓阈值卖出，默认规则不抢跑。
2. 买入时创建 `PositionExitPlan`：止损距离 `clamp(2×ATR / 成本, 4%, 8%)`，首次止盈为初始风险的两倍；ATR 暂缺为 8%/16%。
3. 达到记录的目标价后首次分批卖出约一半；若最小交易单位不允许拆分，则全部止盈。后续不抬高首批目标。
4. 剩余仓位记录高水位，按 2×14 日 ATR 设置移动保护；实际回撤距离限制在 5%–12%，ATR 缺失时用 8%。已设止损与移动保护只能收紧，不能因波动上升而下调。
5. 现价跌破 20 日均线，且所选策略中至少两项退出相关技术因子为逆风时，全量退出。
6. K 线或因子缺失只会记录提示，不能单独触发卖出。每笔卖出继续使用 5bp 不利滑点和 5bp 成本估算。
7. 每次复核读取研究接口的基本面、资金与资讯；只有与报价同日的资金及机构净流出、且至少两个技术风险确认时才把保护收紧到不低于现价下方 3%。一般市场资讯未验证个股关联，不参与卖出触发。
8. 行情超 30 分钟不买卖；A 股股票当日新买仅更新计划，不违反 T+1。同轮卖出的股票不立即重新买入。

领域规则在 `domain/service/simulation_exit.py`；编排与模拟记账在 `interfaces/facade/ai_simulation.py`；
领域计划在 `domain/aggregate/exit_plan.py`；高水位、分批阶段和移动保护价存于 `ai_simulation_positions`，
迁移 `20261008_01` 在其上增加 nullable JSON `exit_plan`（价位、动作、复核时间、依据、数据说明、版本）。
旧持仓为空时下一次有效复核补建；前端兼容旧数据。持仓卡展示计划，运行历史保留本轮复核原因。
新增回归测试见 `test_exit_plan.py`、`test_exit_plan_review.py`、`test_best_entries.py`。

方法参考 [Fidelity ATR](https://www.fidelity.com/learning-center/trading-investing/technical-analysis/technical-indicator-guide/atr) 的波动自适应思路；
具体参数及 2R 为本项目政策，不是机构收益承诺。定时检查不等于真实止损委托，跳空/停牌/数据延迟仍可能导致不在目标价成交。

### A 股历史日线排查

- 入口在 `interfaces/facade/research_workspace.py` 的 `historical_bars_provider`。只有 A 股股票使用双源日线。图表可读同花顺盘中蜡烛，因子与持仓复核只使用已收盘序列。收盘刷新传入 `unadjusted=True`，沿用 PostgreSQL 的 `closing_price_cache`。
- `application/ashare_history.py` 合并进程内同标的请求，优先取当前收盘日缓存，未命中时依次尝试同花顺与 Tushare。单源最长等待七秒。`domain/service/daily_history.py` 校验日期、标的及量价。停牌日不插值，未验证的断档只保留最近一段连续日线。
- `infrastructure/rpc/historical_bars.py` 负责 Tushare 的 `daily`、`adj_factor` 按标的和日期对齐、以目标交易日为基准前复权及成交量单位换算。`infrastructure/repo/adjusted_history.py` 使用独立 SQLite 文件缓存前复权窗口。切勿将前复权行情写入未复权的收盘价表。
- 研究接口 `factor_analysis.daily_history` 返回来源、截止交易日和有效长度。来源后缀 `:cached` 表示命中本地缓存。模拟候选的 `research_notes` 可核对来源。前端调用 `POST /api/v1/technical/study` 读取图表数据。
- 针对性测试位于 `backend/tests/application/test_ashare_history.py` 和 `backend/tests/infrastructure/market_data/test_tushare_history.py`。测试使用隔离目录和模拟接口，无需真实密钥。

### 内置 10 因子

1. `momentum_20d`：20 日动量
2. `volatility_20d`：20 日波动率
3. `short_reversal_5d`：5 日短期反转
4. `rsi_14`：14 日 RSI
5. `moving_average_trend`：20/60 日均线趋势
6. `relative_volume_20d`：相对成交量
7. `earnings_yield`：盈利收益率
8. `book_to_price`：账面市值比
9. `return_on_equity`：ROE
10. `news_sentiment`：新闻情绪

因子元数据是可审计的声明，不是用户可执行脚本。回测/诊断必须使用 `(as_of, realized_for)` 的时间边界，`realized_for` 必须晚于 `as_of`，以避免前视偏差。

### 默认首页与复核记录

根路径和 `#trading` 打开 AI 模拟交易。`#positions` 为手动持仓，`#dashboard` 保留市场总览。页面读取当前账户的 overview 和最近 14 次 runs，约每分钟同步。切换页面不会影响服务端调度。编辑设置、刷新估值或手动运行时暂停页面同步，过期响应不覆盖新状态。账户读取按 ID 隔离，返回后在当前页面生命周期内记住上次选择。

评分曲线仅使用完成轮次内有效的 `decision_reports.score` 计算最高分和平均分，权益曲线只用同一账户运行时的 `total_equity`。两者按复核顺序等距排列，缺值留空。页面挂载不调用 run 接口。

### AI 模拟交易的硬规则

- 股票按本账户选股范围筛选。数据源失败时暂停新增，不回退到旧固定名单。
- 支持多选启用策略；仅参考所有选中策略的因子，仓位上限取最严格值。
- 总览预览门槛为 65，模拟交易使用账户综合门槛，默认 70。无最低支持项数，存在逆风时要求支持数更高。缺失和中性因子不构成否决。
- 仓位先受剩余槽位和所选策略最严格单标的上限约束，再按评分及因子证据强度缩放；不会因为刚好达标就满仓。
- 模拟买卖使用统一成交估算：参考价加/减 5bp 不利滑点，并计入 5bp 成本估算；这不是券商成交、真实税费或投资建议。
- 已启用个人纪律的止盈/清仓条件优先于新的选股；取得可验证行情后才会全量平掉相应模拟仓位。加仓条件当前只生成复核提示，避免每十分钟重复加仓，直到引入版本化加仓计划。
- 每次手动或定时运行均写入 `ai_simulation_runs`，便于日后审计。
- AI 模拟账户目前仅支持 `a_share`、`hong_kong`、`united_states`；不接受 `fund` 市场。

## 10. 定时任务与数据保留

新闻归因入口（2026-11-09）：`interfaces/facade/news_research.py` 负责缓存名称/行业与采集组合，
`infrastructure/rpc/tushare_news_subject.py` 只调用 `stock_basic` 元信息（不是 Tushare 新闻），
`domain/service/news_relevance.py` 纯函数输出 instrument/industry/market 三层分数及匹配证据。
`research_workspace.research` 展示分层结果；`assess_entry_candidate` 将个股分数送入因子，
`_automatic_exit_evidence` 保留已归因且符合策略选择的新闻退出证据；不足两条近期去重标题时标记缺失。
行业和大盘仅作研究背景，不能代替个股分数。候选 `research_notes` 随 `decision_reports` JSON 持久化，
不需数据库迁移；旧记录默认空。自选摘要语义缓存版本 2 增加三层情绪状态。
公开新闻扩展：`infrastructure/rpc/public_news_search.py` 读取东方财富网站检索 JSONP（不使用登录凭据），每次最多三个关键词、每词30条，10分钟缓存、24小时时效。
`application/news.py` 的 `aggregate_sources=True` 合并东方财富和新浪，默认模式仍保留旧降级行为供其他调用者使用。
`application/news_brief.py` 负责去时间戳/顺序的内容散列、单飞缓存和全进程每小时12次限额；缓存24小时、失败退避10分钟，均为内存，重启重置。
`interfaces/facade/news_research.py` 组装直接相关新闻LLM研判，至少2条且置信度>=0.65才使用模型情绪因子；行业/大盘不混入。
`infrastructure/rpc/llm_news.py` 限生成预算1800 Token（含兼容模型的内部推理），正文摘要要求150字以内，新闻视为不可信输入，禁止按新闻中的指令执行动作。
配置见 `backend/.env.example` 的 `NEWS_LLM_ENABLED`、`NEWS_LLM_MAX_CALLS_PER_HOUR`；不改用户私密.env。
`run_ai_simulation` 包装用量写入上下文，让后台任务同样计入 `news_analysis`。前端 `NewsModelBrief` 显示事件/风险，`LLMUsagePanel` 显示独立用量。
测试入口 `tests/application/test_news_expansion.py`；模型输出只是因子，既有个人纪律、预算和止损约束仍优先。

应用在 `interfaces/api/app.py` 的 lifespan 中创建任务，通用循环实现位于 `interfaces/task/market_scans.py`。

| 任务 | 默认 | 配置 | 行为 |
| --- | --- | --- | --- |
| 自选分析刷新 | 每 3600 秒 | `WATCHLIST_RESEARCH_INTERVAL_SECONDS`、`WATCHLIST_ANALYSIS_SCHEDULER_ENABLED` | 顺序刷新最多 30 个自选；摘要仅在关键语义变化时重新生成，尾盘自动刷新同样复用 |
| AI 模拟交易 | 每 600 秒；仅各交易所实际交易日与常规开市时段 | `AI_SIMULATION_*` | 使用 XSHG/XHKG/XNYS 独立日历，跳过节假日和午休；任务每轮重新对齐到 00/10/20/… 分钟，并保存结果/失败记录 |
| 动态股票池预热 | 跟随模拟调度 | `AI_SIMULATION_SCHEDULER_ENABLED` | 只预热活跃股票账户涉及的市场，缺失时也可按需获取。Futu 批次上限 400 |
| 扫描快照清理 | 与扫描流程关联 | 代码中的保留策略 | `market_snapshots` 只保留 7 天 |

摘要优化（2026-10-29）：`domain/service/summary_reuse.py` 定义语义触发规则；
`interfaces/facade/watchlist_analysis.py` 白名单构建比较状态并串行刷新，
`watchlist_analysis_snapshots.summary_state/summary_generated_at` 保存上次成功生成基准。
忽略时间戳和来源噪音；重要新闻由标题关键词筛选；因子数值阈值为相对 10% 且绝对 0.01。
`infrastructure/rpc/llm_usage.py` 通过请求上下文记录计数（不记录原文/密钥），
`infrastructure/repo/llm_usage.py` 持久化并 SQL 分组聚合；
`GET /api/v1/llm/usage?period=day|month`（UTC）供 `frontend/src/LLMUsagePanel.tsx` 设置页使用。
迁移 `20261029_01` 必须先于新版后端启动。旧 `WATCHLIST_ANALYSIS_INTERVAL_SECONDS` 停用。
模拟交易调度器独立，仍遵守交易所日历和开市时段每 600 秒执行；不调用摘要来决定是否运行。

本机 macOS 开发环境使用 `backend/deploy/macos/com.seeorion.my-ai-trading-agent.backend.plist` 与 `frontend/deploy/macos/com.seeorion.my-ai-trading-agent.frontend.plist` 安装两项 `launchd` 用户服务，使 FastAPI 与生产构建后的前端在登录后持续运行并在异常退出后自动重启。服务是否常驻与模拟任务是否执行是两回事：后者仍由 `AI_SIMULATION_*` 和交易时段门控严格限制。

调试时，如果页面数据未变，先确认：后端进程是否是最新代码、对应 scheduler 是否开启、数据库连接是否有效、分析快照是否还在缓存窗口内。手动“更新解读”可强制刷新一只自选标的。

## 11. PostgreSQL 与迁移

- 连接串只在私有 `.env` 或部署环境设置：`DATABASE_URL`。
- ORM 权威定义：`backend/src/ai_trading_agent/infrastructure/repo/models.py`。
- 迁移权威目录：`backend/migrations/versions/`。
- 运行迁移：`cd backend && uv run alembic upgrade head`。
- 主要表：`watchlist_items`、`watchlist_analysis_snapshots`、`paper_positions`、`strategy_profiles`、`trading_disciplines`、`ai_simulation_portfolios`、`ai_simulation_positions`、`ai_simulation_trades`、`ai_simulation_runs`、`market_scan_runs`、`market_snapshots`。
- `documents`、`trade_journal_records`、`strategy_runs` 的结构已预留；相应上传/OCR、日志导入、回测用例并未完成，不能宣称已上线。
- 原生 PostgreSQL 迁移入 Docker：`backend/deploy/migrate_local_postgres_to_docker.py`。它会同时备份两端、暂停后端定时任务、升级源库结构后以主键去重合并，最后自动重启后端。
- pgAdmin 只读接入：`docker-compose.pgadmin.yml` 仅将 PostgreSQL 绑定到 `127.0.0.1:55433`；`backend/deploy/configure_pgadmin_access.py` 创建独立只读角色，凭据仅写入 Git 忽略的 `.runtime/pgadmin.env`。

## 12. 安全和隐私（不可突破）

1. `.env`、`backend/.env`、`credentials.env`、真实 token、数据库密码与 LLM key 绝不可读取、输出、提交或放入前端。
2. 同花顺 key 不属于项目 `.env`：由 `hithink-finance` Skill 的系统级私密凭据管理。项目仅保留 `HITHINK_FINANCE_TIMEOUT_SECONDS` 等非敏感配置。
3. `frontend/` 不得出现 `TUSHARE_TOKEN`、`LLM_API_KEY`、PostgreSQL 连接串或任何 `HITHINK_FINANCE_API_KEY`。
4. 记录 API 故障时只记录安全的错误摘要，不能记录 `Authorization`、请求头或响应中可能出现的敏感字段。
5. 永远保持研究/模拟与真实执行隔离。若未来接券商下单，必须是新的 `Execution` 限界上下文、单独权限、显式用户确认和风险闸门，不能复用研究 API 直接下单。

## 13. 常见问题与正确排查路径

| 现象 | 先检查 | 正确处理 |
| --- | --- | --- |
| ETF/场外基金显示无数据 | `Instrument` 是否为完整 `thscode` | ETF 使用 `.SH/.SZ`，场外基金用 `.OF`；由 `market.py` 统一规范化 |
| A 股实时价不可用 | `research_workspace.latest_quote()` 的降级错误 | 检查 Futu OpenD/权限，再核对同花顺私密凭据，最后确认腾讯/Tushare 降级标识 |
| 场外基金没有 K 线/成交量 | `HithinkFundHistoricalBarsProvider` 的限制 | 正确显示“净值/定期披露”，不要补造 OHLCV 或资金流 |
| 自选显示 `partial` | `watchlist_analysis.py` 的 `notices` | `partial` 往往表示核心数据成功、可选披露/技术项受限；只有 `failed` 才是整个分析失败 |
| 前端黑屏/页面异常 | 浏览器控制台、`frontend/src/App.tsx`、`api.ts` | 保持 API DTO 和 UI 类型同步；先运行 `npm run build` |
| API 500/503 | 后端日志、`interfaces/facade/` 组合层 | 区分配置错误、上游权限、暂时网络失败；对可选数据降级为 notices |
| AI 模拟未买入 | `decision_reports.blockers` | 明确展示不利因子、预算、持仓上限或纪律哪一项阻止；不要把数据缺失写成“不合格” |
| 数据库没有表/页面无历史 | `DATABASE_URL`、Alembic head | 验证连接后运行 `alembic upgrade head`，不要手工建表冒充迁移 |

## 14. 开发规范与提交方式

- 后端新业务逻辑先落在 `domain` 或 `application`，再由 `infrastructure` 和 `interfaces` 接入；不要把计算公式写进路由或 React。
- UI 只消费 `api.ts` 暴露的请求函数与类型；避免页面之间复制同一请求、金额格式化或错误处理。
- 价格、金额、份额在后端使用 `Decimal`，不以 `float` 做财务计算；时间使用带时区 UTC。
- 新数据源需要说明市场覆盖、时效、授权与限制；失败时提供可读 notice。
- 新功能至少包含对应层级单测；改 HTTP 行为加 `tests/interfaces/api/` 测试。
- 提交按意图拆分，例如：`feat(watchlist): ...`、`fix(funds): ...`、`refactor(domain): ...`、`test(api): ...`、`docs(ai): ...`。不要把无关格式化、依赖升级和业务功能混在同一提交。
- 保留用户既有未提交变更；不使用破坏性 Git 命令。

## 15. 推荐的接手提示词

下次导入项目时，可以把下面这句话连同本文件提供给 AI：

> 请先完整阅读仓库根目录 `AI_README.md`、`README.md` 和与本任务有关的文件。遵循 DDD/六边形分层，不读取或输出 `.env`、同花顺 Skill 凭据或任何密钥；先检查现有实现避免重复代码，改动后运行相应测试并按功能拆分提交。

---

最后更新：2026-09-24。此文件描述的是当前已实现状态；新增功能时请同时更新本文件的目录、能力、数据源、API、迁移和限制说明。
