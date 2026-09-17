# 首版实现接口约定

版本 0.1，2026-09-14。需求基线为 `docs/prd/科研Agent平台_PRD.md`。这是开发接口，不改变 PRD 放行条件。实现顺序 M0 → M1 → M2；未运行的真实模型/容器路径保持未验证。

## 文件归属

- 后端核心：`server/app.py`、`server/db.py`、`server/workflow.py`、`server/security.py`、`server/models.py`、`server/__init__.py`、`tests/test_core*.py`。
- 科研集成：`server/integrations/`、`tests/test_integrations*.py`。不修改后端核心文件。
- 界面：`frontend/`、`DESIGN.md`、`.impeccable/`。不修改服务端、PRODUCT.md 或本文件。
- 集成与验收：根依赖、启动脚本、开发说明、验收、跨模块集成。各模块只在自身边界内修改，接口变更先同步。

## 技术与运行

Python 3.12，FastAPI + SQLite + httpx；UI React + TypeScript + Vite。服务监听 127.0.0.1:8765；开发 UI 127.0.0.1:5173 代理 `/api` 到服务。生产服务可静态提供 `frontend/dist`。数据库与对象存储置于可配置 `RESEARCH_AGENT_DATA_DIR`，默认项目 `.research-agent`。测试必须使用临时目录，不污染用户项目。

服务提供 `create_app(data_dir: Path | str | None = None)` 用于 TestClient，导出 `app` 用于 uvicorn。保留后台任务，关闭浏览器不取消运行；服务重启明确登记中断，禁止未知请求重发。金额采用 USD，内部整数微美元或 Decimal。

## 公共 JSON

所有时间 ISO8601 UTC，ID 不透明字符串，状态采用英文值、UI 翻译。JSON 响应直接是对象或数组，不包在 data 字段。错误为 `{detail: string, code?: string}`，版本冲突 409，配置或准入未满足 422，未授权 403。

Project：`{id,title,goal,mode:"demo"|"live",language:"zh"|"en",status,stage,plan_version,budget_usd,created_at,updated_at}`。

Stage：`{id:"S1".."S7",title,status,description}`。执行状态至少 `pending,queued,running,waiting_user,waiting_resource,stopping,stop_unconfirmed,paused,reconciliation,failed,cancelled,completed`。

Source：`{id,project_id,title,filename,kind,doi?,url?,content,read_scope:"full"|"abstract"|"excerpt"|"metadata",sha256,version,created_at,metadata:{}}`。只读元数据检索不能标为全文。

Artifact：`{id,project_id,stage,kind,title,content,version,sha256,evidence_status,acceptance_status,stale:boolean,dependencies:string[],created_at,metadata:{}}`。`evidence_status` 不得由接受按钮提升；稿件支持 Markdown；关键结论受限状态保留。

Run：`{id,project_id,mode,status,current_stage,plan_version,started_at,finished_at?,error?,cost_usd,steps:[{id,stage,status,artifact_ids,error?}]}`。

InboxItem：`{id,project_id,run_id?,plan_version,title,question,kind,status,options:[{value,label}],created_at,answer?}`。

Decision：`{id,project_id,plan_version,source,question,answer,reason?,created_at}`。

Evidence：`{id,project_id,source_id,claim,quote,locator,status,created_at}`。

Event：`{id:number,project_id,type,message,created_at,data:{}}`。项目事件游标递增，先持久化再推送。

ProjectSnapshot：`{project,stages,sources,artifacts,runs,inbox,decisions,evidence,events,metrics:{source_count,artifact_count,pending_count,cost_usd},capabilities}`。后端可以额外返回字段，但不能删除以上字段。

## HTTP

- GET `/api/health` → `{status,version}`。
- GET `/api/bootstrap` → `{csrf_token,capabilities,settings}`，设同源 session；所有写入携带 `X-CSRF-Token`，服务校验 Origin/Host。令牌只属于平台本地会话，不是模型密钥。
- GET `/api/projects` → Project[]。
- POST `/api/projects`，`{title,goal,mode,language?,budget_usd?}` → Project。mode 必填。真实模式不自动计费。
- POST `/api/demo` → Project。用户主动创建演示项目，所有演示材料、运行、导出都有明确标记。
- GET `/api/projects/{id}` → ProjectSnapshot。
- PATCH `/api/projects/{id}`，`{title?,goal?,language?,plan_version}` → Project。研究问题变化增加计划版本、使相关关键产物待复核。
- POST `/api/projects/{id}/sources`，multipart `files`（可多个）→ Source[]。
- POST `/api/projects/{id}/sources/text`，`{title,content,kind?,read_scope?}` → Source。
- POST `/api/projects/{id}/search`，`{query,limit?:5}` → `{sources:Source[],errors:[],query}`。真实搜索写入来源，部分失败保留；演示模式不得掩盖联网行为。
- POST `/api/projects/{id}/evidence`，`{source_id,claim,quote,locator}` → Evidence；引文必须可在登记内容定位，否则保持未核对。
- POST `/api/projects/{id}/runs`，`{command_id,plan_version,max_steps?:7}` → Run。主路径连续推进，遇到实质研究选择入收件箱，缺配置明确等待；命令重复不创建第二次运行。
- POST `/api/runs/{id}/command`，`{action:"pause"|"resume"|"cancel",command_id}` → Run。
- POST `/api/inbox/{id}/answer`，`{value,reason?,plan_version,command_id}` → InboxItem；适用版本检查，明确的方法选择可解锁后续任务。
- POST `/api/projects/{id}/manuscript`，`{content,title?,parent_id?}` → Artifact；保存新版本，用户编辑和模型生成分别记录。
- POST `/api/artifacts/{id}/decision`，`{value:"accepted"|"rejected",reason?}` → Artifact；不得清除证据待核验/矛盾/stale。
- GET `/api/projects/{id}/export?format=md|docx|zip&accepted=false` → 下载文件；默认带状态审阅草稿，accepted=true 需证据与关键问题检查放行。
- POST `/api/projects/restore`，multipart `file` → Project。备份恢复到新 ID；路径、版本与哈希预检，不能覆盖原项目。
- GET `/api/projects/{id}/events?after=0` → SSE，每事件有 `id` 和 JSON data；断线支持 Last-Event-ID 与快照补取。UI 可采用有界轮询兼容，但不得假造进度。
- GET `/api/settings` → 公共配置对象；PATCH 同地址保存允许的设置字段。`api_key` 只写不读，空值默认保留，`clear_api_key:true` 明确删除。权限受限文件持久化，禁止日志和备份输出密钥。
- GET `/api/capabilities` → `{model:{available,reason},executor:{available,reason},skills:[...],search:{available,reason},documents:{available,reason}}`。

公共设置已按 2026-09-15 用户更新扩展：保留原字段，增加 `provider_id`、`api_protocol`、`reasoning_effort`、`timeout_seconds`、`max_tokens_parameter`、`budget_mode`、`cached_input_price_per_million`、`cache_creation_price_per_million`。新增默认输出上限 8192、超时 180 秒，尊重已保存设置。`budget_mode=monitor` 时不要求价格和预算；`enforced` 时才检查价格、全局与项目限额。两种模式均需有效模型配置及明确启用调用。零单价仍代表未登记；缺失费用为 null。

- GET `/api/providers` → `{providers:[{id,name,api_base,api_protocol,model_placeholder,docs_url,notes,docs_checked_at,verification}]}`；选择预设不产生任何模型请求。
- GET `/api/usage?project_id=...` → `{scope,project_id,summary,daily,by_model,recent,budget,currency:"USD"}`；未传项目时统计全局，非法项目 404。金额是按调用时价格快照计算的估算，缺失价格或用量不伪造金额。`known` 表示调用响应已返回，不证明任务成功或产物有效。

## 集成模块接口（同步函数，调度器放入受控线程/工作进程）

`server/integrations/literature.py`：`search_literature(query: str, limit: int = 5) -> dict` 返回 `{sources:[{title,doi,url,content,read_scope,kind,metadata}],errors:[]}`。Crossref 与 arXiv，显式超时和结果数上限，保留提供商原始响应。`parse_document(data: bytes, filename: str) -> dict` 位于 `documents.py`，返回 `{content,kind,read_scope,metadata}`；元数据含页码定位能力或限制，格式错误要抛可读异常。

`server/integrations/llm.py`：保留 `responses_request(settings: dict, input_items: str | list, *, instructions: str = "", tools: list | None = None, request_id: str | None = None) -> dict` 的既有入口，内部按 `api_protocol` 分派四类协议。设置里调用时才加入 api_key。返回 `{id,status,text,output,tool_calls:[{name,arguments,call_id}],usage:{input_tokens,output_tokens}|None,raw,provider_model,api_protocol}`，usage 可包含缓存输入、缓存写入、推理计数。output 保存原生历史及必要封装，text 仅为最终助手正文。`ModelRequestError(message, uncertain: bool, code: str)` 保留；每次有效派发严格一次 HTTP 请求，本地参数校验可在派发前失败。不自动重试、切模型或切协议。调度器记录发送意图，按预算模式决定是否预留；工具调用仍由调度器白名单执行。

`server/integrations/executor.py`：`executor_capability() -> dict`；`run_analysis(csv_path: str|Path, output_dir: str|Path, *, timeout: int = 60, cancel_event=None) -> dict`。只运行版本化的固定 Python 描述统计配方，容器隔离、只读输入、独立输出、无外网和资源限制；缺可用容器不回退宿主。返回 `{status,summary,files:[...],stdout,stderr,exit_code,environment,container_id}`。未知停止不可报 cancelled。任意模型生成代码不在此接口范围。

`server/integrations/skills.py`：`list_skills() -> list[dict]`；`snapshot_skill(name: str, destination: str|Path) -> dict`；`stage_instructions(stage: str, snapshot_root: str|Path) -> dict` 返回 `{instructions,skills:[...],warnings:[]}`。只允许预设本地 skill 根下白名单，保存完整依赖与 manifest 到运行快照，缺依赖显式限制，禁止原始 skill 开启额外工具权限。默认支持 ARS 与相关 Nature 七阶段能力。

`server/integrations/documents.py`：`render_docx(markdown: str) -> bytes`，中文正文与表格，调用者提供状态标记。`parse_document` 同上。实际导出不得包含示例研究结论。

## 共同验收边界

实现要有可运行正负测试，不只页面。演示是可重复的显式示范；真实路径依赖未配置时展示阻塞，不能暗用示范结果。文献实时检索可以用公开非敏感查询做最小联网验证；不得外发用户项目材料。计费运行等用户明确服务和预算。各代理结束报告已跑命令、失败修复、剩余限制，最终统一验收。
