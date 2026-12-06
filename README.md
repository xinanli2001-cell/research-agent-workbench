# 科研搭子 · 个人科研 Agent

把研究问题、材料、设计、执行、分析、稿件和审查放在同一个本地工作区。以提高个人科研效率为目标；研究者负责方法选择、证据判断和最终结论。

当前版本：**0.1，本地开发预览**。具备七阶段最小运行路径；不等于 PRD 的完整首版已放行。已验证与未验证项见 [开发与验收记录](docs/implementation/BUILD_STATUS.md)。

## 启动

当前电脑的依赖与前端已构建。在本目录运行：

```bash
./start.sh
```

打开 **http://127.0.0.1:8765**。只监听本机。关闭浏览器不会结束运行；终端 `Ctrl+C` 停止服务。服务重启会保留项目与最后可靠状态，未知外部调用不会自动重发。

重新安装或迁移到另一台电脑：

```bash
./scripts/setup.sh
./scripts/prepare-executor.sh
./start.sh
```

需要 Python 3.12+、Node.js/npm；自动计算需要运行中的 Docker，以及 `prepare-executor.sh` 构建的固定统计镜像与科学计算镜像。没有 Docker 时仍可整理材料与编辑稿件，自动计算显示等待资源。自动执行不回退到宿主机运行代码。

## 开始使用

1. 新建真实项目，填写研究目标。也可先打开演示项目；演示标签会保留到产物和导出文件。
2. 在「资料与证据」上传 PDF、DOCX、Markdown、TXT、BibTeX、CSV、TSV、XLSX、Python 或 JSON，或执行真实文献检索；对带 HTTPS 开放获取链接（arXiv / OpenAlex / Semantic Scholar / PMC）的文献可自动或手动拉取 OA PDF 并升级为全文来源。Python 文件只作为文本阅读。扫描 PDF 不做 OCR，空页和有限阅读范围单独记录。
3. 在「模型与设置」选择服务商，填写模型 ID、API 基址和 API 密钥，执行「保存并启用模型」。支持 Responses、Chat Completions、Claude Messages、Gemini 四类协议，提供常见服务商和自定义入口，详见 [兼容范围](docs/implementation/model-providers.md)。密钥只写不读，保存在本机权限为 `0600` 的文件里。
4. 点击「推进研究」才会派发模型请求。默认用量监控模式无需先登记价格或预算；可展开「预算与调用」配置 USD 单价、切换强制预算并设置全局和项目上限。没有单价时仍记录 token，费用显示未估算。已有等待运行在运行页继续；重复点击不会派发同一项目的第二个未结束运行。
5. 研究设计生成后，在待输入收件箱检查具体候选并确认。更改设计会形成新计划，旧结果待复核。
6. 研究设计（S3）会附带执行契约：假设编号、检验方法、判定标准和数据变量，并按上传数据的真实列校验。确认后，S4 由模型起草 Python 分析代码；**代码显示在待输入收件箱中，经你批准后**才在无网络、数据只读的科学计算容器中运行（numpy、pandas、scipy、statsmodels、scikit-learn、matplotlib）。失败时带报错自动修复，默认最多 4 次，每次尝试都保留。契约不完整或镜像不可用时，退回固定 CSV 描述统计。
7. 可在「模型与设置 → 独立审查模型」配置另一家族的模型作为审查者（密钥单独保存）。审查模型负责 S2 文献查新检查、S4 实验完整性审计（硬编码结果、死代码、未声明的数据处理等）、S5 结果-主张判定（yes / partial / no），以及 S7 的零上下文稿件冷读审计、致命反驳（Kill-Argument）检查与两份隔离审查；当审查发现严重问题时，可按设定的轮数上限（默认最多 2 轮，最高 3 轮）自动返修稿件并复审。判定会约束研究记忆和稿件措辞；未配置独立审查时由执行模型自审，并明确标注。
8. 工作区的「研究状态」面板显示研究记忆（跨阶段汇总的问题、假设、决策、发现）和自动评估（引用可解析性、数值与执行结果一致率、契约覆盖、因果/显著性/新颖性措辞、跨模型审计与返修轮数、失败模式信号）。自动评估只是可复算信号，不能代替人工检查。
9. 新建任务时可选择研究领域，它决定文献数据库（Crossref、arXiv、OpenAlex、Semantic Scholar、PubMed）、报告规范和各阶段的领域检查要点。「推进研究」旁可以选择从哪个阶段开始。
10. 在「稿件与修改」保存新版本、预览差异，可从稿件与审稿产物一键提取候选关键主张与待修问题入账，也可对跨语言引用主张执行可选的 AI 语义预核验参考；系统的接受与 AI 预核验操作不会把未人工核验内容改成已验证。审阅草稿可导出 Markdown、DOCX 或项目 ZIP。
11. 登记人工准备、工作、检查、纠错和维护用时。修订保留历史；系统不会根据机器等待时间宣称省时。

模型兼容通过隔离数据与模拟 HTTP 响应验证；具体服务商、模型、账号权限和真实研究质量需通过实际使用核验。平台不会自动测试连接或改变已有调用开关，也不会把 Codex 桌面订阅当作模型 API 凭证。

## Skill 迁移方式

只从本机白名单注册 ARS 与有关 Nature 包，为运行复制完整 references、scripts、assets 和共享依赖，并保存与检查文件哈希。调度器按研究阶段加载方法说明；模型可以读取当前阶段的参考文件。复制脚本不表示脚本已自动执行。

唯一调度入口是本平台。Skill 文本不会扩大模型工具权限。当前只读模型工具为项目来源读取与冻结 Skill 资源读取；公开文献检索由阶段控制，CSV 分析由固定容器配方控制。

本地 skill 根目前配置为 `~/.codex/skills` 与 `~/.agents/skills` 下的允许包。迁移电脑时需安装相应包并调整 `server/integrations/skills.py` 的根路径。第三方包许可保持原样，平台没有重新许可或自动公开发布它们。

## 数据与恢复

- 默认数据目录是 `.research-agent/`，由 `.gitignore` 排除。数据库、原文件、产物与 Skill 快照均在本机。
- `RESEARCH_AGENT_DATA_DIR` 可指定另一个目录；`RESEARCH_AGENT_PORT` 可指定端口。同一数据目录只允许一个调度进程。
- ZIP 备份包含项目文件、版本、检查与运行记录，不包含全局设置和 API 密钥。恢复创建新项目、重置可用预算，不覆盖旧项目，也不自动启动运行。
- 用量面板统计本地记录的模型调用，支持全部项目或当前项目范围、最近 30 天和近期记录。单价选填，费用为 USD 估算；服务商返回的 token 与费用估算分开记录。强制预算按全局和项目上限限制新调用，未知调用保留待核对状态，不能当作零费用。已有预算限制在升级后保留。
- 当前不支持服务商账单 API 自动查询；当外部调用因超时或缺少用量进入「待核对」时，请先核对服务商请求日志或账单，再在「模型与设置 → 待核对外部调用」登记未扣费（`$0`）或实际扣费金额解锁运行。

## 验证与开发

```bash
RESEARCH_AGENT_DATA_DIR="$(mktemp -d)" .venv/bin/python -m pytest -q
npm --prefix frontend run build
.venv/bin/python scripts/verify_local_workflow.py
```

基准测试（三个预设已知答案的合成任务，给判定正确性、数值一致性、引用和因果措辞打分）：

```bash
.venv/bin/python scripts/benchmark.py --mock
```

`--mock` 用脚本模型验证流水线和真实 Docker 沙箱，不产生费用；`--live` 需设置 `RESEARCH_AGENT_BENCH_API_KEY` 和 `RESEARCH_AGENT_BENCH_MODEL`，会产生模型费用。摘要目标与实现的对照、参考的开源项目见 [abstract-alignment.md](docs/implementation/abstract-alignment.md)。

`verify_local_workflow.py` 使用临时项目、真实本地 Skill 快照和真实 Docker；模型和检索是进程内明确模拟，**不会产生模型费用**。它验证实际集成，不证明真实模型的研究质量。

源代码：`server/` 为 FastAPI、SQLite 和后台调度；`frontend/` 为 React 与 TypeScript。独立研究审查的 A/B 报告共享冻结原始输入，各自不能读取另一报告；综合在两份报告保存后进行。相同模型可能共享盲点，因此一致意见不会提升证据等级。

PRD 与对抗报告保留在 `docs/prd/`。验收记录会明确区分工程验证、真实服务验证与个人效率试用。

### 界面与开源来源

当前界面“科研搭子”按 WorkBuddy 类型重组为任务导航、研究要求输入、工作记录和结果预览。部分前端组件与中性色来自 Apache-2.0 的 Eigent；见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。选型与交互验收见 [UI 选型](docs/implementation/open-source-ui-selection.md) 和 [UI 验收](docs/implementation/workbuddy-ui-validation.md)。
