> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# `relay_contact_query` — 工业继电器银合金触点查询改写与灭弧词典换版系统

基于 Python 3.11 纯标准库构建的纯后端搜索改写与工程校验系统，面向电控柜设计师检索继电器银合金触点俗称与交直流分断参数，提供查询解析、电气规格归一、别名图缩点改写、大感性负载错代拦截、数值稳定概率校准与 OOD 拒识、SQLite WAL 灭弧词典原子换版、SHA-256 哈希链审计与离线排序评估能力。

## 架构概览

系统由 8 个物理独立的业务子包与顶层 SQLite WAL / 工作流编排层构成：

- `contact_query_parser`：去除 BOM、全半角转换、零宽格式字符（`Cf`），执行 NFKC 归一，同时保留每个 Token 到原文字符区间 `[char_start, char_end)` 与 UTF-8 字节区间 `[byte_start, byte_end)` 的精确对齐。
- `arc_current_norm`：从检索词中抽取银合金牌号（`AgSnO2` / `AgCdO` / `AgNi` / `AgW` / `Ag`）、触点形式（`1NO1NC` / `1C` / `2C` 等）、额定电流电压、AC-15 / DC-13 / AC-3 负载类别与飞弧能量上限。
- `silver_syn_graph`：构建银合金触点同义改写有向图，利用 Tarjan SCC 强连通分量缩点消环构建有向无环图（DAG），通过长度归一化且带 n-gram 重复阻断的束搜索（Beam Search）生成规范改写树，并绑定 `config_hash` 缓存。
- `inductive_load_guard`：阻断将软银/纯银（`Ag`）或低抗熔焊银镍（`AgNi`）错代至大感性直流或电机启停场景，同时强制执行 UTC 严格半开策略时间窗 `[start, end)` 与重叠窗口冲突检出。
- `relay_prob_cal`：基于局部极值平移 LogSumExp 与温度缩放 Softmax 稳定计算极端区间（如 `±500`）Logits（相对高精度 `Decimal` 误差 `< 1e-6`），并结合 Helmholtz 自由能阈值拒识日常五金等分布外（OOD）输入。
- `arc_dict_rollout`：基于 SQLite WAL `BEGIN IMMEDIATE` 单调版本号乐观锁执行灭弧词典发布与版本回滚，拒绝陈旧版本提交，更新 `config_hash` 并广播失效 `silver_syn_graph`、`inductive_load_guard` 与 `contact_trace_log` 缓存。
- `contact_trace_log`：维护可校验的 SHA-256 哈希链审计台账，支持全链完整性校验与基于 `fsync + os.replace` 的原子 JSON 导出，绑定 `config_hash` 缓存。
- `relay_offline_eval`：计算改写与排序离线指标（MRR / NDCG@k / Recall@k / MAP），并对空正样本与全负样本候选桶给出显式安全状态码，避免除零崩溃。

## 快速运行

### 1. 运行全量单元测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

### 2. CLI 子命令

```bash
# 正常流程演示
PYTHONPATH=src python3 -m relay_contact_query.cli demo

# 脏数据与边界退化演示
PYTHONPATH=src python3 -m relay_contact_query.cli degraded

# 单条查询改写与阻断校验
PYTHONPATH=src python3 -m relay_contact_query.cli rewrite --query "银氧化锡 30A 感性直流"

# 词典换版状态与发布/回滚
PYTHONPATH=src python3 -m relay_contact_query.cli rollout state

# 离线评估
PYTHONPATH=src python3 -m relay_contact_query.cli eval --cases sample_data/relay_eval_cases.json
```

### 3. 启动 HTTP JSON 服务（默认 8000，Compose 映射 `19603:8000`）

```bash
PYTHONPATH=src python3 -m relay_contact_query.server --host 0.0.0.0 --port 8000
```

或使用 Docker Compose：

```bash
docker compose up --build -d
curl -s http://127.0.0.1:19603/healthz
curl -s http://127.0.0.1:19603/routes
```

## HTTP 接口列表

| 方法 | 路径 | 功能说明 |
|---|---|---|
| `GET` | `/healthz` | 服务健康状态与当前活跃词典版本 / `config_hash` |
| `GET` | `/routes` | 全部路由索引与参数契约说明 |
| `POST` | `/api/relay/normalize` | 执行查询清洗、双偏移映射与电气参数归一 |
| `POST` | `/api/relay/rewrite` | 完整执行解析、规范改写树、感性负载护栏与概率/OOD 校准 |
| `POST` | `/api/relay/guard` | 单独校验触点牌号与目标负载/UTC 策略窗口合规性 |
| `GET` | `/api/arc-dict/state` | 查询当前生效灭弧词典版本、哈希及历史版本列表 |
| `POST` | `/api/arc-dict/publish` | 乐观锁发布新版灭弧词典并广播失效下游缓存 |
| `POST` | `/api/arc-dict/rollback` | 乐观锁回滚至指定历史版本并生成新单调版本号 |
| `POST` | `/api/relay/eval` | 运行离线改写排序指标评估（MRR / NDCG@k / Recall@k） |
| `GET` | `/api/audit/chain` | 校验并返回 SHA-256 哈希链审计台账 |
