# 摘要目标与实现对照（2026-09-15）

项目摘要提出四个挑战：跨专门领域泛化、多步骤多工具协调、长流程一致性、AI 科研产出的有效性与有用性评估。本轮在 0.1 基础上补齐对应能力，并参考 GitHub 上的开源科研 Agent 设计。**所有参考项目均只借鉴设计思路，没有复制源代码。**

## 参考项目与借鉴点

| 项目 | 许可 | 借鉴的设计 | 本仓库落点 |
|---|---|---|---|
| [Agent Laboratory](https://github.com/SamuelSchmidgall/AgentLaboratory) | MIT | 文献→实验→写作三阶段；mle-solver 写代码并运行；copilot 模式人在环 | S4 代码起草与执行、代码批准收件箱 |
| [AI-Scientist-v2](https://github.com/sakanaai/ai-scientist-v2)（基于 AIDE） | AI Scientist Source License | 有上限的调试深度（max_debug_depth）；自动审稿评分；必须在沙箱中运行生成代码 | 最多 N 次修复循环、`review_scores` 评分块、Docker 无网络沙箱 |
| [PaperQA2](https://github.com/Future-House/paper-qa) | Apache-2.0 | 多提供方元数据；检索片段→按问题打分的上下文摘要（RCS）→带引用的回答 | `retrieval.py` BM25 片段召回、S2 证据提取、引文逐字定位后才入库 |
| [paper-search-mcp](https://github.com/openags/paper-search-mcp) | MIT | arXiv / PubMed / Semantic Scholar 多源检索 | `literature.py` 新增 OpenAlex、Semantic Scholar、PubMed 适配器与 DOI/标题去重 |
| [DeepAnalyze](https://github.com/ruc-datalab/DeepAnalyze) | MIT | Analyze→Code→Execute→Answer 数据分析循环；Docker 沙箱 | 数据概况（`dataprofile.py`）→代码→执行→results.json |
| [FAROS](https://github.com/OpenNSWM-Lab/FAROS) | 未声明 | PlanPackage 类型化契约；Research Memory；ReviewX 主张-证据-测量一致性审计 | `contracts.py` 执行契约与研究记忆、`evaluation.py` 自动评估 |
| [Open Science Desktop](https://github.com/ai4s-research/open-science) | MIT | 本地优先、溯源记录、执行需人工批准 | 代码运行前批准、执行尝试逐次留档 |
| [ARIS / Auto-Research-In-Sleep](https://github.com/wanshuiyin/Auto-claude-code-research-in-sleep)（[arXiv:2605.03042](https://arxiv.org/abs/2605.03042)） | MIT | 执行者与异家族审查者对抗协作；experiment-audit 审计维度；result-to-claim 判定（先程序核对，再审查判定，失败即关闭）；assumption ledger；零上下文稿件冷读审计、致命反驳（kill-argument）、文献查新与有上限的自动审稿返修循环 | `assurance.py`、独立审查模型设置、S2 文献查新、S4 实验审计、S5 结果-主张判定、S7 冷读审计/致命反驳/自动返修循环 |
| [Why LLMs Aren't Scientists Yet](https://arxiv.org/abs/2601.03315) | 论文 | 六类失败模式：训练数据偏好、执行漂移、记忆退化、过度兴奋、领域知识不足、科研品味弱 | 评估报告中的失败模式信号与审稿人 `failure_modes` 字段 |

## 挑战 → 功能

### 1. 跨专门领域泛化
- 项目新增 `domain`：通用、计算机/机器学习、生物医学、社会科学、自然科学（`server/domains.py`）。
- 领域决定默认文献数据库（如生物医学优先 PubMed，机器学习优先 arXiv + Semantic Scholar）、报告规范（CONSORT/STROBE/PRISMA、APA JARS、ML 复现清单等）以及 S1/S3/S5/S6/S7 的领域检查要点。
- 边界：领域文本是可编辑的提示，不代表系统具备该领域专家判断。

### 2. 多步骤、多工具协调
- **S2 文献**：S1 状态块给出英文检索式 → 按领域调用多个提供方 → 去重 → BM25 召回片段 → 模型提取证据 → 引文必须能在来源中逐字定位，否则丢弃。
- **S4 执行**：已确认的执行契约 + 真实数据概况 → 模型起草 Python → 静态预检 → **研究者批准** → 无网络、只读输入、限 CPU/内存的容器运行 → 失败时带 stderr 修复（默认最多 4 次尝试）→ 每次尝试都保存为 `execution_attempt` 产物 → 成功后保存 `results.json`、图表和代码。
- 契约不可用或镜像缺失时，自动退回原有固定 CSV 描述统计，并记录原因。
- **从任意阶段开始**：运行可指定 `start_stage`，缺失的上游阶段在输入包 `missing_upstream` 中标明。

### 3. 长流程一致性
- **研究记忆**（`research_memory` 表，版本化）：S1/S2/S3/S5/S6 在输出末尾给出 `state_update`，合并为研究问题、假设及状态、关键决策、约束、未决问题、主要发现、检索式，注入后续每个阶段。
- **执行契约**（`analysis_contract` 产物）：S3 输出类型化 JSON（设计类型、假设 id、检验方法、判定标准、数据集变量、随机种子、是否允许因果表述），按真实数据列校验；S4 结果必须按假设 id 输出，缺失会记录 `execution.drift` 事件。
- 原有冻结输入、哈希校验、计划版本与不自动重发外部调用等机制保持不变。

### 4. 有效性与有用性评估
- **自动评估**（`GET /api/projects/{id}/evaluation`，S7 结束时冻结为 `evaluation_report` 产物），均为可复算的确定性检查：
  - 引用可解析性（虚构的来源 ID）、所引来源的阅读范围；
  - 主张与所引来源的词汇重合、是否有已定位引文（跨语言时标记为无法评估，不计入支持率）；
  - 稿件数字与执行结果数值的一致率；
  - 契约假设是否被执行检验、是否写入稿件；
  - 缺少设计支持的因果措辞、缺少检验的“显著”；
  - 两份隔离审查的结构化评分与分歧；
  - 失败模式信号、模型调用、token、费用、执行尝试次数、人工用时。
- **基准测试**（`scripts/benchmark.py`）：三个预设已知答案的合成任务（真实线性效应、无差异、混杂关联），给流程的判定正确性、效应估计、数值一致性、引用、因果措辞和契约覆盖打分。`--mock` 验证流水线本身，`--live` 使用真实模型评估。
- 自动信号**不会**满足人工导出门禁；主张台账中的人工检查仍是接受稿件的前提。

### 5. 跨模型保证层（2026-09-17，借鉴 ARIS）
- **独立审查模型**：设置中单独配置审查模型的服务商、模型、密钥（与执行模型分开保存）和单价。实验审计、结果-主张判定、S7 两份审查都由它完成；产物记录执行和审查的模型家族及独立性（跨家族 / 同家族 / 未核实 / 退回执行模型）。开启"必须使用独立审查"后，审查模型不可用时暂停，不会悄悄退回执行模型。
- **S4 实验完整性审计**：代码运行成功后，只把代码、`results.json`、契约和输入指纹交给审查模型（不给执行过程的解释），检查 7 个维度：真值来源、自归一化指标、结果是否由代码计算产生、死代码、结论范围、评估类型、数据处理台账。程序先检查硬编码结果常量、未调用的函数和未声明的数据处理，程序结论与审查结论取更严重的一方；审查者漏掉的维度记为 BLOCKED。
- **S5 结果-主张判定**：先由程序逐个假设核对结果文件中是否有数值记录，再由审查模型判定 yes / partial / no。强制规则：缺少数值记录判 no；预设判定标准未满足时 yes 降为 partial；实验审计 FAIL 时 yes 降为 partial，置信度降为 low；审查者没有给出判定时记为 unreviewed。
- **判定约束下游**：研究记忆中的假设状态不能强于判定；S5/S6 提示要求措辞不超过判定；自动评估新增"措辞强于判定"信号，并汇总审计结论、判定分布和审查独立性。
- **数据处理台账**：分析代码必须在 `results.json` 中输出 `assumptions`，与契约的缺失处理等规则对照。
- **S2 文献查新检查（Novelty Check，2026-12-06）**：检索与证据提取后，先由程序计算研究问题/假设与已入库文献的词汇重合度、可读来源数与全文占比，再交由审查模型评估 `novel_angle | incremental | overlapping | insufficient_literature`。强制规则：自动剔除不在项目来源中的虚构引用 ID；可读文献少于 2 篇时 `novel_angle` 强制下调为 `insufficient_literature`；存在 `direct_overlap` 时强制下调为 `overlapping`；高词汇重合（≥0.70）时下调为 `incremental`。查新结论注入 S3 设计与 S6 写稿，自动评估新增“新颖性宣称超出查新结论”信号。
- **S7 零上下文稿件审计（Zero-Context Manuscript Audit，2026-12-06）**：剥离研究目标、研究记忆、讨论决策与计划叙述，只把稿件正文与事实清单交给审查模型作冷读检查（占位符残留、内部数字与引用自洽、方法样本独立可读性、局限披露、越界宣称、结构完整性），程序检查与审查结论合并且更严重者胜出，遗漏维度记为 `BLOCKED`。
- **S7 致命反驳检查（Kill-Argument，2026-12-06）**：针对当前稿件构造最强潜在拒稿反驳，区分 `fatal_unresolvable_without_new_data`（需新实验的致命硬伤）、`major_resolvable_by_revision`（可通过改写与收窄主张化解）和 `minor_or_none`。当实验完整性审计为 `FAIL` 或所有假设均不支持却作正向核心宣称时，程序强制升级为 `fatal_unresolvable_without_new_data` 并要求降级核心结论。
- **有上限的 S7→S6 自动审稿—返修循环（Bounded Auto-Revision Loop，2026-12-06）**：可配置 `max_review_rounds`（1–3 轮，默认 2 轮）。当冷读审计、致命反驳、隔离审查或自动一致性指标触发返修条件且未达轮数上限时，自动由执行模型生成新版本 `manuscript`（严格保留历史版本供 Diff 对比，禁止编造新实验、新数字或新引用，对无法靠改写解决的硬伤须下调主张并在局限性披露），随后进入下一轮冷读审计与复审；复审收敛或达到上限即停止。
- 所有审计和判定都是建议性信号，不会阻止导出，也不替代人工主张检查。

## 验证状态

| 项 | 结果 | 能说明什么 |
|---|---|---|
| `pytest`（2026-12-06） | 128 passed | 新增查新强制降级、零上下文隔离、致命反驳升级、自动返修收敛与触顶停止、OA PDF SSRF 防护与全文升级、候选主张/问题提取、AI 语义预核验门禁隔离、精确 DAG 失效传播及未知调用人工核对恢复 |
| `pytest`（2026-09-17） | 119 passed | 含审查模型路由、密钥分开存储、必须独立审查时暂停、硬编码/死代码/台账检查、判定强制规则、记忆约束、措辞强于判定 |
| `benchmark.py --mock`（2026-09-17） | 4/4，含反例任务 | 反例中代码直接写入数值：即使脚本审查者给出 PASS，程序检查仍判 FAIL，判定降为 partial/low |
| `pytest`（2026-09-15） | 111 passed | 核心逻辑、新增的检索解析、契约、记忆、证据定位、代码循环（模拟沙箱）、评估指标、指定起始阶段 |
| `scripts/benchmark.py --mock` | 3/3 任务完成，mean_score 1.0 | 真实数据库、真实 Docker 科学计算镜像、真实评估贯通；模型为脚本，**不证明任何真实模型的科研能力** |
| `scripts/verify_local_workflow.py` | passed | 原有固定配方路径与备份恢复未回归 |
| 浏览器检查 | 评估面板、研究记忆、代码批准卡片、领域选择可见 | 临时数据目录；未在界面中批准会调用真实模型的步骤 |

## 仍未验证边界（需真实运行实测）

1. **真实单模型与跨家族双模型实测**：尚未用真实付费 API 跑 `benchmark.py --live`，也尚未用两个不同家族真实模型实测跨模型审计、查新、致命反驳与自动返修循环的实际效果。
2. **非开放获取文献与扫描件**：付费墙或反爬验证页面不会绕过，仅支持合法 HTTPS 开放获取 PDF；扫描图片 PDF 不做 OCR，保留为 `metadata`/`excerpt` 范围。
3. **个人净节时验收（M3）**：需通过真实个人科研课题的实际使用与用时登记验证。
