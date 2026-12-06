# 广播直播编务协作台（午间新闻 · 12:12 硬点 + 主台/两地方联播协同）

面向广播直播间的小型协作应用，包含两个共用同一 SQLite、同一套登录与实时刷新的业务域：

1. **编务协作台（0-1 基线）**：制片人编排串联单、记者交稿与退回、主持人确认/重改提纲、
   导播记录实际播出，节目时钟可推进到秒，硬点前给出合法恢复建议，不能把计划改短就声称准点。
2. **联播协同台（本题 feature-2）**：联播节目允许地方台在主台发布的窗口内插入本地内容。
   提供**一主两地方**（中央主台 + 东海 A 台 + 西江 B 台）的本地音源与**秒级统一时间轴模拟**；
   各台保存本台在播来源、地方替换单和实际切换记录；不要求真实推流。

技术栈：React + TypeScript（浏览器操作） · FastAPI（办理接口） · SQLite（业务状态） ·
SSE/轮询实时同步。**不连接真实电台设备**，音源为本地生成的模拟提示音（WAV，无音频算法）。

> 项目类型为“全栈”，按任务要求不提供 OpenAPI/Swagger 页面；FastAPI 自带的 `/docs` 仍保留用于调试。

---

## 一、目录

```
backend/
  app/db.py          # 基线 SQLite schema、12 段样例种子、时钟持久化
  app/joint.py       # 【本题】联播协同：schema/种子、双策略纯算、切源核心、
                     #         120s 缺播守卫、状态聚合、/api/joint/* 路由
  app/recovery.py    # 基线恢复建议纯计算
  app/serialize.py   # 基线段序列化/就绪判定
  app/audio.py       # 本地模拟提示音（WAV）
  app/main.py        # FastAPI 入口（挂载基线路由 + register_joint）
  tests/test_scenarios.py  # 基线 pytest（16 项）
  tests/test_joint.py      # 【本题】联播协同 pytest（16 项）
  e2e_demo.py        # 基线端到端演示（真实 HTTP，54 项断言）
  joint_demo.py      # 【本题】联播协同端到端演示（真实 HTTP，5 场景 82 项断言）
frontend/
  src/components/JointDesk.tsx  # 【本题】联播协同台页面（时间轴/窗口/分台/切源/异常待办）
  src/jointTypes.ts             # 【本题】联播状态类型
  src/components/...            # 基线 8 个页面组件
  smoke-render.tsx              # 【本题】jsdom 渲染冒烟脚本（可选，需 --no-save jsdom）
Dockerfile           # 多阶段构建：Node 构建前端 → Python 运行（已配国内镜像源）
docker-compose.yml   # 一键启动
```

## 二、一键启动（Docker）

> 本隔离环境未安装 Docker CLI，因此**未实际执行** `docker compose up`；配置按标准多阶段构建编写，
> Dockerfile 内 npm/pip 已分别使用 npmmirror 与清华镜像源。有 Docker 的环境：

```bash
docker compose up --build
# 打开 http://localhost:8000
```

- 数据持久化在命名卷 `newsroom-data`（容器内 `/data/newsroom.db`），两个业务域共用该库。
- 首次启动自动写入基线 12:04 样例快照与联播协同标准种子（统一时间轴第 90 秒）。
- 重置演示：`docker compose down -v && docker compose up --build`。

## 三、本地开发与启动

前置：Python 3.12、Node 22（本环境入口 `/opt/python-3.12/bin/python3`、`/opt/node-22/bin/node`）。

```bash
# 1) 后端（已在本仓库 backend/.venv 装好依赖；全新环境请先建 venv）
cd backend
/opt/python-3.12/bin/python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt \
  --index-url https://pypi.tuna.tsinghua.edu.cn/simple
NEWSROOM_DB="$(pwd)/data/newsroom.db" \
  .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000

# 2) 前端（另开终端）
cd frontend
/opt/node-22/bin/npm install --registry=https://registry.npmmirror.com
# 注意：若 ~/.npm 不可写，可加 --cache /tmp/npm-cache --logs-dir /tmp/npm-logs
npm run dev            # http://localhost:5173 ，/api 自动代理到 :8000
# 或：npm run build    # 产物写入 backend/static，由后端直接托管
```

仅启动后端并已构建前端时，浏览器直接开 <http://localhost:8000>（本仓库 `backend/static`
已包含本次构建产物；该目录被 .gitignore 忽略，Docker/CI 会重新构建）。

## 四、演示账号（令牌仅用于本隔离演示）

登录页点击身份即进入，令牌存浏览器本地，右上角可随时切换身份；所有身份都能看到「联播协同」页签。

| 姓名 | 角色 | 演示令牌 | 联播协同入口 |
| --- | --- | --- | --- |
| 梁铮 | 主台协同导播 | `jmain-token`（用户 `jmain-1`） | **默认进入联播协同台**：发布/撤回窗口、选策略、共同放行、闭环异常、重置 |
| 周岚 | 东海 A 台地方导播 | `ja-token`（`jdir-a`） | **默认进入联播协同台**：A 替换单编排、素材就绪、结束确认、切源模拟 |
| 陈屿 | 西江 B 台地方导播 | `jb-token`（`jdir-b`） | **默认进入联播协同台**：B 同上 |
| 沈婧 | 制片人 | `prod-token` | 联播页视同主台协同（与基线制片编排共用账号） |
| 赵野 / 韩松 | 导播 | `dir1-token` / `dir2-token` | 联播页视同主台协同；基线导播控制照旧 |
| 陈默 / 苏远 | 记者 | `rep1-token` / `rep2-token` | 基线记者稿件 |
| 林岚 | 主持人 | `host-token` | 基线主持提纲；联播页为只读围观 |

也可直接用令牌调用 API，例如：

```bash
curl -H "X-Token: jmain-token" http://localhost:8000/api/joint/state
```

## 五、本题（联播协同）验证方式 —— 全部已实际执行

### 1) 后端 pytest：32 项全部通过（基线 16 + 联播 16）

```bash
cd backend
.venv/bin/python -m pytest -q
# 结果：32 passed
```

`tests/test_joint.py` 覆盖：标准算例纯算数字、种子窗口逐条跨稿（JM-02/JM-03）、鉴权与身份映射、
collect 真实区间（A 填 10s/B 0、双台 110 回接）、收齐门禁（一台完成≠全体）、策略互斥、
per_station（A@100/B@110、A 多听 10s 过渡）、错过 100 点在 101 确认→等 110 且必须用已批准填充
（未批准填充 409）、回接被拒→120 应急台号+缺播异常且 A 不被拉回、缺播秒数按真实区间累计、
命令幂等/回复丢失重放/同源自 no-op/模拟端拒绝后查询实际源、跨台 403、窗口发布/撤回生命周期、
W2 替换单随撤回作废、地方退出后移出协调与守卫、稿件加长重算余量且主台不变、待办镜像与闭环、重置。

### 2) 联播端到端演示脚本：82 项断言全部通过（真实 HTTP + 5 个独立 uvicorn + 全新 SQLite）

```bash
cd backend
.venv/bin/python joint_demo.py
# 结果：联播协同演示结果：82 通过 / 0 失败
```

五个场景即题目要求的完整演示剧本，可直接对照界面操作：

- **S1 标准算例·共同放行**：时钟 90→100，A 确认结束并切批准填充；→110，B 确认；主台收齐共同放行@110。
  断言 A 真实填充区间 `[100,110]=10s`、B 填充 0、两台 `returned@110`、主台 MAIN-NET 区间不变。
- **S2 标准算例·逐台放行**：A@100、B@110 各自回接，填充均 0，`live_comparison` 算出 A 比 B 多听 10s 过渡；重复放行幂等。
- **S3 四个规定剧情之三**：① 给 W2 编排替换单后**主台撤回尚未开始的 W2**（替换单作废、产生责任待办；
  已开始的 W1 撤回被拒；另发布 W3 再撤回）；② **B 登记退出联播**（切 B-OWN、替换单作废、
  共同放行只剩 A、越过 121s 守卫不处理 B、A 不被拉回）；③ **A 地方稿 +15s**（40→55，
  顺排结束 115、下一安全点 120、余量 5s；再加 10s 越窗被拒；主台串联单与主源区间逐字段不变）。
- **S4 回接失败 + 应急缺播**：预置 B 模拟端 `reject_once`，110 共同放行 A 成功/B 被拒
  （B 不记回接、仍在地方源，挂 `return_failed` 异常与待办）；**重放同一确定性命令幂等**；
  时钟到 120 守卫把 B 切到 `B-EMERG` 并挂 `missing_common`；到 121/130 实际缺播累计 1s/10s；
  A 始终 MAIN-NET@110 未被重播；汇总 1/2 回接、不得谎称准点；应急命令与区间各只有一条；WAV 音源可下载。
- **S5 模拟端契约**：切换成功/拒绝、`GET /api/joint/sim/stations/{code}/status` 查实际来源、
  command_id 去重、同源自 no-op、跨台 403、未批准音源 409、101s 错过安全点→批准填充到 110（实填 9s）。

### 3) 基线回归：原 e2e 仍 54/0

```bash
cd backend
.venv/bin/python e2e_demo.py     # 结果：54 通过 / 0 失败
```

### 4) 前端构建与运行时渲染冒烟（本容器无 Chromium，未做真实浏览器点击）

```bash
cd frontend
npm run build        # tsc -b 严格类型检查 + vite build，成功；产物 ../backend/static
```

构建结果：`tsc -b` 无错误；输出 `index.html`、`assets/index-*.css`（约 19.6 kB）、
`assets/index-*.js`（约 225 kB）。

另用 jsdom + react-dom/client 对真实状态夹具做了渲染冒烟（`smoke-render.tsx`，
jsdom 以 `--no-save` 临时安装、不写入 package.json/lock）：

```bash
npm install --no-save jsdom --registry=https://registry.npmmirror.com
./node_modules/.bin/tsx smoke-render.tsx joint /tmp/joint-fixture-seed.json \
  联播协同台 题目标准算例 收齐共同放行 东海市广播电视台 西江市广播电视台 …
# SMOKE_OK（3 张台站卡、13 个时间轴条带、全部关键文案）
./node_modules/.bin/tsx smoke-render.tsx joint /tmp/joint-fixture-incident.json 缺播异常 …
# SMOKE_OK（应急/拒绝/逐台按钮/缺播秒数，16 个条带）
./node_modules/.bin/tsx smoke-render.tsx app
# SMOKE_OK（登录页渲染梁铮/周岚等账号）
```

并实际启动 uvicorn 验证：`GET /` 返回托管的 `index.html`（200）、构建 JS 资产 200、
`GET /api/users` 返回 9 个账号（含 3 个联播账号）、`GET /api/joint/state` 返回种子状态。

> 说明：本容器缺少 Chromium 所需系统库且无 root 安装条件，未执行真实浏览器点击自动化；
> 页面交互由 TypeScript 严格构建 + jsdom 渲染冒烟 + 后端 32 项 pytest + 82 项真实 HTTP 断言共同覆盖。
> Docker Compose 因环境无 Docker CLI 未实际执行。以上均为本轮真实执行结果。

## 六、联播协同模型要点（为什么这样实现）

### 统一时间轴与标准算例

联播域使用独立的整数秒时钟 `joint_session.now_sec`（种子停在 **T+90s**，可 +1/+10/+30、
跳到指定秒或自动走秒；每次推进后运行截止守卫）。主台 W1 窗口为第 **60–120s**：

- 窗口逐条跨过主台稿件 **JM-02《全国要闻联播·窗口覆盖段一》[60,100]** 与
  **JM-03《联播过渡专题（可选过渡）》[100,120]**；JM-01 止于 60、JM-04 起于 120 只在边界相接，
  不计为“跨窗口替换”，而分别是窗口前必播与**第 120 秒必须全台接入的共同段 JM-04 [120,180]**。
- 回接安全点 **100 / 110 / 120**；100–120 为可选过渡区。
- 种子替换单：A 稿 40s（顺排 60→100）、B 稿 50s（60→110），素材均已就绪；
  第 60 秒两台已按单从 MAIN-NET 切到各自地方音源（种子切换记录与真实区间）。

题目算例由纯函数 `compute_strategy_outcomes(confirms, safe_points, common_start)` 计算，
页面「题目标准算例」卡片与实时 `live_comparison` 共用它：

| 策略 | A 确认@100 | B 确认@110 | 放行点 | A 填充 | B 填充 | 过渡差异 |
| --- | --- | --- | --- | --- | --- | --- |
| **collect 收齐共同放行（默认）** | 等至 110 | 110 | **110** | **10s**（已批准填充 [100,110]） | 0 | 两台同点回接，各听 10s 过渡 |
| **per_station 逐台放行** | **100 即回** | **110 回** | 各自首个安全点 | 0 | 0 | **A 比 B 多听 10s 可选过渡** |

实时页面的填充用时、回接区间起点全部来自 `joint_intervals` 真实区间（开放区间计到当前秒），
计划时长只用于“预计结束/回接余量”，不覆盖实际。

### 三条事实严格分离

1. **素材就绪**：替换单稿件 `material_ready`（可逐条标记/撤销，带时间戳）。
2. **地方导播确认结束**：`POST /api/joint/stations/{sid}/end-confirm` 写 `end_confirm_sec`
   （一次性事实，不可覆盖）；它**不**切源、**不**产生回接。
3. **实际回接成功**：只有切源核心把目标源 `MAIN-NET` 切换成功并写入区间后，才写
   `returned_at_sec` 并记 `return_connected` 事件；模拟端返回 `rejected` 时来源不变、不记回接。

### 唯一在播来源与切换幂等

- `joint_intervals` 对每台有部分唯一索引 `WHERE end_sec IS NULL`，配合 `BEGIN IMMEDIATE`
  写事务；所有切换（窗口切出、手动、模拟端、等待填充、两种放行、应急守卫、退出）走同一个
  `switch_source()` 核心，**不存在两个并发计时器各自记成功**。
- 同目标源切换为 no-op（不新开区间）；`command_id` 唯一：回复丢失时用同一命令重放，
  直接返回已存记录（`deduped=true`），不会重复切回破坏已接节目。客户端应先
  `GET /api/joint/sim/stations/{code}/status` 查实际来源。
- 填充/应急音源必须 `approved=1`（种子含一个未批准填充 `*-FILL-NO` 用于验证 409）；
  每台任一时刻只有一个来源，因此等待填充不会与主台叠播。

### 两种协调策略与截止守卫（开发者选择：两者都实现，默认 collect）

- 主台可在页顶切换 `collect` / `per_station`（仅主台令牌；地方导播无权也无需切换）。
- collect：所有**在参加**台都有结束确认后，按各台确认时刻求“下一个安全点”的最大值作为共同放行点，
  且放行只能在当前时钟恰好位于该安全点时执行（时钟不符会提示走到对应秒，不拿计划覆盖实际）。
- per_station：主台对单台执行，当前秒必须是安全点且不早于该台确认时刻；错过安全点（如 101s 确认）
  只能等下一个（110s），期间用已批准填充。
- **120s 硬守卫**：时钟推进/设置越过共同必接点时，对仍未 `returned_at_sec` 的在籍地方台，
  按预先配置切到其 `*-EMERG` 应急台号（命令 id 幂等），并开 `missing_common` 严重异常；
  缺播秒数按该台非共同源真实区间累计。已回接台（如 S4 中的 A）直接跳过，**不会被拉回重播**；
  退出联播的台（`status=exited`）不参与协调与守卫。任何情况下汇总都区分
  `returned_count/participant_count/all_returned` 与未闭环异常，禁止“一台完成当全体完成”。

### 窗口撤回、退出与加长

- 窗口仅在 `status=published` 且 `now < start_sec`（尚未开始）时可撤回；撤回后置 `withdrawn`、
  作废该窗口 active 替换单、写事件与责任待办；已开始窗口撤回 409，已发生记录全部保留。
- 发布新窗口需校验起止与安全点范围；窗口跨稿由区间相交实时计算并逐条列出重叠秒数。
- 地方稿加长/改时长后，替换单从窗口起点顺排重算 `projected_end_sec / next_safe_sec /
  margin_to_next_safe / margin_to_common`；若合计越过窗口结束（侵占共同段）拒绝保存。
  主台 `joint_main_items` 与 ST-MAIN 来源区间在任何地方编排操作中都不被写入。

### 责任待办与下一共同段

- 联播待办 `joint_todos`（窗口值守、素材、撤回、退出、回接失败、缺播等）支持完成/重开，
  并镜像一条 `[联播协同]` 前缀的全局 `todos`，因此基线「交班待办」页也能看到；全部参加台回接后
  窗口值守待办自动结清。
- 「下一共同段准备」卡片给出共同段信息与五项检查：共同段编排、参加台实际在网数、未闭环异常、
  下一窗口状态、未完成责任待办。

### 主要 HTTP 接口（均在 `/api/joint` 下，`X-Token` 鉴权；GET 状态任意登录身份可读）

| 方法/路径 | 角色 | 作用 |
| --- | --- | --- |
| `GET /state` | 任意登录 | 全量聚合：时钟/窗口跨稿/主台稿件/三台状态/真实区间/记录/异常/待办/事件/双策略算例/准备检查 |
| `POST /clock/advance`、`/clock/set` | 主台/地方 | 秒级模拟时钟推进/跳转（推进后跑截止守卫） |
| `POST /reset` | 主台 | 恢复标准种子 |
| `POST /windows`、`POST /windows/{id}/withdraw` | 主台 | 发布/撤回窗口 |
| `POST /strategy` | 主台 | 切换 collect / per_station |
| `POST /stations/{sid}/plan` | 本台/主台 | 保存地方替换单（全量条目+时长校验） |
| `POST /plan-items/{iid}/material`、`/plan-items/{iid}/extend` | 本台/主台 | 素材就绪、稿件加长重算 |
| `POST /stations/{sid}/end-confirm` | 本台/主台 | 人工确认地方结束（事实二） |
| `POST /stations/{sid}/exit` | 本台/主台 | 地方退出联播 |
| `POST /sim/switch` | 本台/主台 | 本地模拟端切源（可带 command_id 幂等、outcome 注入成功/拒绝） |
| `GET /sim/stations/{code}/status` | 任意登录 | 查询模拟端**实际**来源区间/最近命令/故障模式 |
| `POST /sim/fault` | 本台/主台 | 设置 ok / reject_once / reject_all |
| `POST /coordinate/wait-fill` | 本台/主台 | 切入已批准填充等待 |
| `POST /coordinate/collect-release` | 主台 | 收齐共同安全点一起回接 |
| `POST /coordinate/release-station` | 主台 | 逐台在安全点放行 |
| `POST /todos`、`/todos/{id}/done|reopen` | 登录 | 责任待办 |
| `POST /anomalies/{id}/resolve` | 主台 | 异常闭环 |
| `GET /source/{key}/tone.wav?token=` | 登录 | 模拟音源 WAV |

## 七、界面导览（推荐演示路径）

1. 用 **梁铮 `jmain-token`** 登录，自动进入「联播协同」页：顶部是秒级时钟与控制；
   「题目标准算例」卡片给出 A100/B110 双策略对照与时间轴；下方是实时三行真实来源区间轴。
2. 点「+10 秒」到 100；切换身份为 **周岚（A）**（或在同页用 A 身份的浏览器/令牌）点
   「② 导播确认地方已结束」，再点「切入批准填充等待」；回梁铮页把时钟走到 110，
   看 A 卡片填充区间变成 `[100,110] 10s`。
3. 切 **陈屿（B）** 在 110 确认结束；回梁铮点「收齐共同放行」：两台同时回接，
   时间轴上 A 的绿色填充条与两台蓝色主源条一目了然。
4. 四个规定剧情可用 `joint_demo.py` 一键复现；界面上对应入口为：窗口卡「撤回尚未开始窗口」、
   B 卡片「登记该地方退出联播」、A 替换单「临时加长 +15s」、模拟故障选「下一次拒绝」后放行，
   再把时钟推进到 120+ 观察红色应急条带、缺播秒数与责任待办。
5. 「联播协同」页签对基线六个账号同样开放；`prod-token`/`dir1-token`/`dir2-token`
   具有主台协同权限，`host-token`/记者令牌为只读。

## 八、交班与实时

- 联播待办镜像进基线交班待办（`/api/todos` 与「交班待办」页），完成状态双向同步。
- 联播页每 1.5s 轮询 `/api/joint/state`（基线主页面仍走 SSE `/api/stream` + 4s 轮询兜底）；
  所有写操作后立即刷新。多角色同屏演示时多个浏览器标签各自轮询即可看到状态推进。

## 九、已知边界

- 联播域为独立秒级模拟时钟（相对时间轴秒，非真实墙钟），与基线 12:04 节目时钟互不改写。
- 本地音源为 2 秒/4 秒合成提示音 WAV，仅证明音源链路与“切换生效”语义，不做音频处理、不推流。
- 协调策略实现了题目要求的两种并允许主台切换；未做跨进程分布式协调（SQLite 单库 + 写事务足以支撑本演示）。
- Docker Compose 未在本环境实际执行（无 Docker CLI）；前端未做真实浏览器点击（无 Chromium 系统库），
  已用 tsc 严格构建、jsdom 渲染冒烟与真实 HTTP e2e 替代验证。
