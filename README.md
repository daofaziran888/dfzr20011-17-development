# 水域生态巡护记录

巡护员、监测员和河长在移动端中记录水域生态巡护路线、水质采样与岸线变化，支持离线工作、断网回传和现场照片归档。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 巡护路线 | `patrol_route` | 路线 | 路线名称、起止点位、巡护频次 |
| 水质采样 | `water_sample` | 采样记录 | 采样点、pH值、溶解氧 |
| 岸线变化 | `bankline` | 岸线记录 | 观测点位、变化类型、变化幅度 |
| 物种观察 | `species` | 物种记录 | 物种名称、个体数量、观察生境 |
| 气象观测 | `weather` | 气象记录 | 观测时间、气温、风速 |
| 现场影像 | `photo` | 影像记录 | 拍摄位置、拍摄时间、图片描述 |
| 污染事件 | `pollution` | 事件记录 | 事件描述、发现位置、污染类型 |
| 监测设备 | `device` | 设备 | 设备编号、设备类型、安装位置 |
| 离线同步 | `offline_sync` | 同步队列 | 同步类型、数据条数、创建时间 |
| 任务派发 | `dispatch` | 任务单 | 任务内容、指派人员、执行时段 |
| 月度简报 | `report` | 简报 | 简报周期、覆盖河段、异常项数 |
| 整改督办 | `rectify` | 整改单 | 整改事项、责任单位、整改期限 |
| 季度评估 | `season_report` | 评估报告 | 评估指标、数据来源、评分结果 |
| 本底调查 | `baseline` | 调查记录 | 调查区域、调查方法、调查人员 |
| 预警阈值 | `warning` | 阈值配置 | 监测指标、预警上限、预警下限 |
| 巡护船艇 | `vehicle` | 船艇记录 | 船艇编号、船艇类型、巡航里程 |
| 协调会议 | `meeting` | 会议记录 | 会议主题、参会单位、决议事项 |
| 界桩标识 | `marker` | 界桩 | 界桩编号、经纬度、设置日期 |

## 监测仪离线读数导入与仪器匹配回执（水质采样）

水质采样工作台内置「监测仪离线读数导入 · 仪器匹配回执」面板
（`frontend/src/views/InstrumentImportPanel.vue` + `TraceChain.vue`，
接口封装 `frontend/src/api/instrument.ts`），后端领域逻辑在
`backend/app/services/instrument_import.py`，路由在
`backend/app/routers/instrument.py`（先于通用资源路由注册）。

业务规则（对应 B15/B16 验收场景）：

1. 导入文件可走 JSON（`{device_no, rows:[{瓶号,设备时间,pH值,…}]}`）或 CSV 文本；
   请求必须带现场选中的仪器（`device_id` 或 `device_no`）。
2. **文件设备编号必须与现场选中仪器的 `设备编号` 完全一致**；误选另一台时
   返回 `code=MISMATCH`，只留「设备不匹配」回执，**不向任何瓶号写入读数**。
3. 匹配成功开立仪器匹配回执（`instrument_receipt`，编号 `RCP-xxxx`），
   逐瓶保存原始设备时间与读数；原始文件原样留存于 `instrument_import`
   （含 `文件哈希`、`原始行`、`原始文件内容`）。
4. 同一份文件（内容哈希 + 同一选中设备）多次选中只复用原导入/原回执（`repeated=true`）；
   每一行最多生成一条正式水样；已签收/已入账行重复操作幂等。
5. 逐瓶签收在 `water_sample` 生成 `待确认` 采样记录，并建立
   `water_sample → device(instrument_device)`、
   `water_sample → instrument_receipt(signed_from_receipt)`、
   `water_sample → instrument_import(imported_from_file)` 关联。
6. 确认入账必须有时间依据（`time_evidence`）：
   - B15 凭现场瓶签独立证明 `UTC+8`，可直接确认；
   - B16 瓶签只有设备时间时确认被拦（`TIME_BASIS_MISSING`，行转 `待补证`）；
   - 迟到的 UTC+7 设备校准请求登记在 `calibration_request`，校准员手机可走
     `设备校准` 通道补证；采样员也可从另一部手机提交 `现场瓶签`（UTC+8）依据；
     两条通道 append-only 留痕，最终确认人写入采样记录 `负责人/确认人`，即 B16 实际负责人。
7. 已入账瓶号固化 `原始仪器时间`（原文）、`采用时区`（如 `UTC+8`）与 `时区偏移`
   （如 `+08:00`）快照；之后修改 `/api/instrument/timezone-config` 默认时区不影响核对。
8. 失败/待补证行可通过 `correct` 接口**单独修正**（留 `修正记录`，同步待核采样记录）后重送；
   已入账行禁止修正（`ALREADY_ACCOUNTED`）。
9. `GET /api/instrument/bottles/{瓶号}/trace`（或 `?bottle=B16`）接回原导入，
   返回 原始文件→回执→明细→采样记录→设备→两条时间依据/校准→责任认定→留存核对 全链。

主要接口（均返回 JSON；业务失败也以 `{ok:false,code,message}` 返回）：

| 方法与路径 | 作用 |
| --- | --- |
| `POST /api/instrument/import`（别名 `/import-file`、`/reading-import`） | 导入文件并匹配、开立回执 |
| `GET /api/instrument/receipts` / `/receipts/{id}` | 回执列表/详情（含逐瓶明细） |
| `POST /api/instrument/receipts/{id}/sign` | 逐瓶签收（生成待核水样） |
| `POST /api/instrument/receipts/{id}/confirm` | 时间依据闸门 + 确认入账（固化时区快照） |
| `POST /api/instrument/receipts/{id}/evidence` | 追加时间依据（瓶签/校准，区分手机与提交人） |
| `POST /api/instrument/receipts/{id}/correct` | 单行修正后重送 |
| `POST /api/instrument/calibration-requests`（别名 `/calibrations`、`/api/device/{id}/calibration-requests`） | 校准请求抵达 |
| `GET /api/instrument/bottles/{bottle}/trace` | 瓶号全链追溯与责任认定 |
| `GET/PUT /api/instrument/timezone-config` | 默认时区配置（不影响已入账快照） |

新模块也注册进通用资源路由，可直接 `GET /api/instrument_import`、
`/api/instrument_receipt`、`/api/time_evidence`、`/api/calibration_request`。
手机终端可用 body 的 `client/phone` 或请求头 `X-Client-Id`、`X-Operator` 标识。

验证：

```bash
cd backend
./.venv/bin/python -m unittest tests.test_instrument_import -v   # 21 个场景用例
./.venv/bin/python -m unittest discover -s tests                 # 全部 37 个用例

# 起服务后跑 HTTP 全链路脚本（仅标准库）：
WORKBENCH_DB=/tmp/e2e.sqlite3 ./.venv/bin/uvicorn app.main:app --port 8011 &
python3 /workspace/scripts/e2e_instrument_scenario.py http://127.0.0.1:8011
```

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
