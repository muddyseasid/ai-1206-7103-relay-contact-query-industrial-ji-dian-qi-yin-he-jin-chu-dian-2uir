# 工业继电器银合金触点查询改写与灭弧词典换版系统设计文档

## 1. 项目定位与核心目标
- 应用领域：AI/ML - 搜索与推荐
- 工程定位：面向工业电气控制搜索场景，实现检索词归一化与双偏移对齐、电气规格抽取、无环别名改写树构建、大感性负载安全护栏、稳定概率校准与 OOD 拒识、SQLite WAL 乐观锁词典换版及链式审计的纯标准库后端系统。
- 目标场景：电控柜设计师检索银合金触点俗称与交直流分断参数，以及灭弧词典运维人员执行原子发布、回滚与离线指标回归验证。

## 2. 系统模块划分与调用入口
| 子系统模块 | 核心职责 | 对外入口 | 核心实现 | 测试套件 |
|---|---|---|---|---|
| `contact_query_parser` | 零宽字符/BOM/全半角清洗与字符/UTF-8 字节双偏移对齐 | `POST /api/relay/normalize` / `CLI rewrite` | `src/relay_contact_query/contact_query_parser/service.py` | `tests/test_contact_query_parser.py` |
| `arc_current_norm` | 银合金牌号、触点形式、AC-15/DC-13 等级与飞弧能量上限解析 | `POST /api/relay/normalize` | `src/relay_contact_query/arc_current_norm/service.py` | `tests/test_arc_current_norm.py` |
| `silver_syn_graph` | 别名图 Tarjan SCC 缩点消环、长度归一化束搜索改写树与缓存 | `POST /api/relay/rewrite` | `src/relay_contact_query/silver_syn_graph/service.py` | `tests/test_silver_syn_graph.py` |
| `inductive_load_guard` | 软银/银镍大感性负载错代拦截与 UTC 半开策略窗冲突检出 | `POST /api/relay/guard` | `src/relay_contact_query/inductive_load_guard/service.py` | `tests/test_inductive_load_guard.py` |
| `relay_prob_cal` | 极值平移 LogSumExp/Softmax、温度校准与 Helmholtz 自由能 OOD 拒识 | `POST /api/relay/rewrite` | `src/relay_contact_query/relay_prob_cal/service.py` | `tests/test_relay_prob_cal.py` |
| `arc_dict_rollout` | SQLite WAL 乐观锁词典发版/回滚及下游三模块缓存失效广播 | `POST /api/arc-dict/publish` / `rollback` | `src/relay_contact_query/arc_dict_rollout/service.py` | `tests/test_arc_dict_rollout.py` |
| `contact_trace_log` | SHA-256 哈希链审计台账校验与 `fsync + os.replace` 原子 JSON 导出 | `GET /api/audit/chain` | `src/relay_contact_query/contact_trace_log/service.py` | `tests/test_contact_trace_log.py` |
| `relay_offline_eval` | MRR/NDCG@k/Recall@k 离线评估及空正例/全负桶安全处理 | `POST /api/relay/eval` / `CLI eval` | `src/relay_contact_query/relay_offline_eval/service.py` | `tests/test_relay_offline_eval.py` |

## 3. 关键边界条件与防错设计
| 边界场景 | 潜在风险 | 本项目设计策略 | 代码实现 | 验证测试 |
|---|---|---|---|---|
| 混排全半角、零宽字符与 BOM | NFKC 归一后切片偏移错位或越界 | 簇级归并与字符/UTF-8 字节双偏移映射 | `src/relay_contact_query/contact_query_parser/service.py` | `tests/test_contact_query_parser.py::TestContactQueryParser::test_mixed_cjk_fullwidth_zero_width_offsets` |
| 别名词典存在双向或长环边 | 改写图遍历死循环或束搜索退化空串/复读 | Tarjan SCC 缩点成 DAG + 长度归一化 + n-gram 重复阻断 | `src/relay_contact_query/silver_syn_graph/service.py` | `tests/test_silver_syn_graph.py::TestSilverSynGraph::test_tarjan_scc_condenses_cycles_and_blocks_ngram_repeat` |
| UTC 策略时间窗端点与重叠 | 临界切换点双匹配或并发规则覆盖 | 严格半开区间 `[start, end)` 与重叠窗口显式冲突检出 | `src/relay_contact_query/inductive_load_guard/service.py` | `tests/test_inductive_load_guard.py::TestInductiveLoadGuard::test_half_open_window_boundary_and_overlap_detection` |
| `±500` 量级 Logits 与 OOD 日常五金词 | `exp` 溢出 `NaN/Inf` 或高置信误放行 | 局部极值平移稳定计算并对齐 `Decimal` 基线 + 自由能门限拒识 | `src/relay_contact_query/relay_prob_cal/service.py` | `tests/test_relay_prob_cal.py::TestRelayProbCal::test_extreme_logits_decimal_parity_and_ood_rejection` |
| 灭弧词典并发陈旧写入与缓存滞后 | 旧版提交覆盖新版或下游复用旧规则 | SQLite `BEGIN IMMEDIATE` 单调版本号乐观锁 + `config_hash` 广播失效 | `src/relay_contact_query/arc_dict_rollout/service.py` | `tests/test_arc_dict_rollout.py::TestArcDictRollout::test_stale_version_rejected_and_cache_invalidated` |
| 离线评测空正例与全负候选桶 | 计算 Recall/NDCG 触发除零或指标虚高 | 显式分桶计数与状态码标记，保障全负/空集安全返回 | `src/relay_contact_query/relay_offline_eval/service.py` | `tests/test_relay_offline_eval.py::TestRelayOfflineEval::test_empty_positives_and_all_negative_buckets` |

## 4. 核心一致性与工程不变式
- **版本单调与传播一致性**：`arc_dict_rollout` 的每次发布或回滚均严格递增版本号并生成新 `config_hash`，随后同步触发 `silver_syn_graph`、`inductive_load_guard` 与 `contact_trace_log` 三个下游缓存失效，杜绝跨版本规则混用。
- **幂等与确定性重放**：各子模块不依赖全局可变随机状态；相同输入文本、配置快照与候选 Logits 在任意批顺序下均产出逐位一致的改写树、阻断结论与校准概率。
- **台账原子落盘与防篡改**：所有换版、阻断与评测审计事件均写入 SHA-256 哈希链，导出时先经 `fsync` 落盘再 `os.replace` 替换目标文件。

## 5. 当前范围与运行边界
- 纯 Python 3.11 标准库离线自足运行，不依赖第三方 PyPI 包或外部权重下载服务。
- 已知非目标范围：不包含硬件 PLC 实时串口采集驱动，仅针对工业继电器触点检索词、灭弧策略词典与离线/准在线决策链路提供服务与 CLI 工具。
