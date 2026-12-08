# `relay_contact_query` 规格与数学契约 (`docs/SPEC.md`)

## 1. 模块输入输出数据结构契约

### 1.1 查询解析 (`contact_query_parser`)
- 输入：`raw_text: str`
- 输出：`ParsedQuery`
  - `raw_text: str`：原始未经修改输入
  - `normalized_text: str`：去除 `Cf`（零宽字符与 BOM `\ufeff`）及执行 NFKC 归一、空白规整后的字符串
  - `tokens: list[AlignedToken]`：每个 Token 严格满足：
    - `0 <= char_start < char_end <= len(raw_text)`
    - `0 <= byte_start < byte_end <= len(raw_text.encode("utf-8"))`
    - `raw_text.encode("utf-8")[byte_start:byte_end].decode("utf-8") == raw_text[char_start:char_end]`
  - `diagnostics: list[str]`：如 `EMPTY_INPUT`、`ONLY_FORMAT_OR_WHITESPACE`、`BOM_STRIPPED`

### 1.2 电气规格归一 (`arc_current_norm`)
- 输出：`NormalizedRelaySpec`
  - `alloy_grade: str`：`{"AgSnO2", "AgCdO", "AgNi", "AgW", "Ag", "UNKNOWN"}`
  - `contact_form: str`：如 `"1NO1NC"`、`"1C"`、`"2C"`、`"1A"`、`"1B"`、`"UNSPECIFIED"`
  - `rated_current_a: float | None`
  - `rated_voltage_v: float | None`
  - `current_type: str`：`{"DC", "AC", "UNKNOWN"}`
  - `utilization_category: str`：`{"DC-13", "DC-12", "DC-1", "AC-15", "AC-3", "AC-1", "UNKNOWN"}`
  - `arc_energy_limit_mj: float`：飞弧能量估算上界（单位 mJ）
  - `inductive_tau_ms: float`：感性负载等效时间常数 $L/R$（ms）

飞弧能量上界公式：
$$E_{\text{arc}} = 0.5 \times V_{\text{eff}} \times I_{\text{eff}} \times t_{\text{arc}} \times k_{\text{cat}} \times k_{\text{break}}$$
其中直流无自然过零点时 $k_{\text{cat}}$ 对 `DC-13` 取 `2.2`、对 `AC-3` 取 `1.45`、对 `AC-15` 取 `1.15`；双断点桥式结构取 $k_{\text{break}} = 0.68$，单断点取 `1.0`。

### 1.3 银合金别名缩点改写 (`silver_syn_graph`)
- 强连通分量缩点：对有向别名图 $G=(V, E)$ 运行 Tarjan SCC，将任意包含环的强连通分量 $C_i$ 合并为唯一代表节点，生成严格无环的凝聚图 $G_{\text{DAG}}$。
- 长度归一化束搜索得分：
  $$S(p) = \frac{\sum_{e \in p} \log(\text{clip}(w_e, 10^{-6}, 1.0))}{\left(\frac{5 + |p|}{6}\right)^{\alpha}}, \quad \alpha \in [0.4, 1.0]$$
- 束搜索阻断规则：禁止已访问节点再入与任意连续 $n$-gram（默认 $n=2$）重复出现，并拒绝输出空串路径。
- 缓存键：`(config_hash, normalized_query, target_load, beam_width, max_steps, ngram_block_size)`。

### 1.4 感性负载护栏与策略时间窗 (`inductive_load_guard`)
- 严格半开区间：每个策略窗口满足 $t_{\text{start}} < t_{\text{end}}$（均归一化为 UTC），有效判定为：
  $$t_{\text{start}} \le t < t_{\text{end}}$$
- 窗口冲突检出：对同负载范围的两窗口 $A, B$，若 $\max(A_{\text{start}}, B_{\text{start}}) < \min(A_{\text{end}}, B_{\text{end}})$，则记录到 `WindowConflictReport` 并阻断模糊放行。
- 抗熔焊阻断规则：
  - `Ag`（软银/纯银）禁止用于 `DC-13`、`AC-3` 电机启停或 $I > 2.0\text{A}$ 感性直流负载；
  - `AgNi` 禁止用于 $I > 8.0\text{A}$ 的 `DC-13` 负载或 $I \ge 12.0\text{A}$ 的电机启停场景（若当前生效窗口阈值更严则按生效窗口执行），统一推荐替换为 `AgSnO2` 或 `AgW`。

### 1.5 概率校准与 Helmholtz 自由能 OOD 拒识 (`relay_prob_cal`)
- 数值稳定 LogSumExp：给定对数几率 $x \in \mathbb{R}^K$ 与 $m = \max_i x_i$：
  $$\text{LogSumExp}(x) = m + \log \sum_{i=1}^{K} \exp(x_i - m)$$
- 温度缩放 Softmax：
  $$p_i(x; T) = \frac{\exp\left(\frac{x_i}{T} - m_T\right)}{\sum_{j=1}^{K} \exp\left(\frac{x_j}{T} - m_T\right)}, \quad m_T = \max_j \frac{x_j}{T}$$
- 精度容限：在 $[-500, +500]$ 极端动态范围内，相对 60 位精度 `decimal.Decimal` 参考实现的最大绝对误差与相对误差均满足 $< 10^{-6}$。
- Helmholtz 自由能拒识：
  $$F(x; T) = -T \cdot \text{LogSumExp}\left(\frac{x}{T}\right)$$
  当 $F(x; T) > \tau_{\text{OOD}}$ 或领域信号命中非继电器日常五金词典且置信度不足时，触发 `is_ood = True` 与原因码 `OOD_HIGH_FREE_ENERGY`。

### 1.6 灭弧词典发布、乐观锁回滚与缓存广播 (`arc_dict_rollout`)
- 数据库事务隔离：SQLite WAL 模式下所有写事务使用 `BEGIN IMMEDIATE`。
- 乐观锁规则：写请求携带 `expected_version`，仅当 `expected_version == active_version` 时提交并自增至 `active_version + 1`；否则立即回滚并返回 `STALE_VERSION_CONFLICT`。
- 回滚不变式：回滚至历史版本 $v_k$ 时，新建单调版本 $v_{\text{cur}} + 1$ 承载 $v_k$ 的快照，绝不倒退版本号。
- 缓存失效传播：提交成功后计算新 `config_hash`（canonical JSON SHA-256），广播失效 `silver_syn_graph`、`inductive_load_guard` 与 `contact_trace_log` 三个下游缓存。

### 1.7 SHA-256 哈希链审计台账 (`contact_trace_log`)
- 链式哈希定义（创世 `prev_hash = "0" * 64`）：
  $$h_n = \text{SHA256}(\text{canonical\_json}(\{\text{seq}: n, \text{prev\_hash}: h_{n-1}, \text{timestamp\_utc}, \text{event\_type}, \text{config\_hash}, \text{payload}\}))$$
- 原子导出：先写入同目录临时文件并执行 `flush()` + `os.fsync(fd)`，再调用 `os.replace(tmp_path, target_path)`。

### 1.8 离线排序评估 (`relay_offline_eval`)
- 指标定义：$\text{MRR}$、$\text{NDCG}@k = \frac{\text{DCG}@k}{\text{IDCG}@k}$、$\text{Recall}@k = \frac{|\text{TopK} \cap \text{Rel}|}{|\text{Rel}|}$、$\text{MAP}$。
- 边界语义：
  - 若查询正例集为空（`len(rel) == 0`），不触发 `0/0`，记入 `empty_positive_queries` 并标注状态码 `NO_POSITIVES`；
  - 若候选集全为负例或为空列表，显式返回 `ALL_NEGATIVE_BUCKET` / `EMPTY_CANDIDATES` 且指标置 `0.0`。
