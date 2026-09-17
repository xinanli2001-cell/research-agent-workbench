# 后端核心交接记录

日期：2026-09-14

本轮负责文件为 `server/app.py`、`server/db.py`、`server/workflow.py`、`server/security.py`、`server/models.py`、`server/__init__.py` 与 `tests/test_core.py`。当前工作区验证命令为：

```text
python -m compileall -q server
.venv/bin/pytest -q
```

最近结果为 `42 passed`，另有 Starlette/httpx 弃用警告。额外的 live mock 流程验证了：创建 queued run、后台推进到 S3 方法确认收件箱、回答后进入 S4 人工执行收件箱；Responses 超时进入 `reconciliation` 并保留预算预留。没有发起真实计费调用。

已实现的边界包括项目与来源隔离、来源和产物版本、对象文件原子写入、CSRF 与本地 Host 校验、write-only 原子 0600 密钥、微美元预算预留、幂等命令、SSE 事件、演示标记、稿件 stale/证据状态导出门禁、恶意归档拒绝，以及 live 缺资源时 `waiting_resource`。

联调时需要优先核对以下事项：

1. `create_run` 已先持久化并在线程中推进，但后台调度的暂停/取消竞态仍需复测。网络调用不应持有调度锁；回调提交前必须再次检查 run 状态、计划版本与调度代次，暂停或取消后不得提交响应产物。
2. 当前输入预算的实现使用 UTF-8 字节数除以 4 作为估算。这个值不是中文或任意 tokenizer 的严格上界，不能直接作为硬预算安全证明；应改为适配器提供的保守 token 上界或在硬预算模式下拒绝无法可靠估算的请求。
3. 工具白名单目前只把 `read_source` 的精确 schema 传给 Responses，并将返回的 `tool_calls` 原样放入收件箱。尚未完成服务端真实执行、项目/来源版本校验、结果按 `call_id` 回填以及有界的下一轮 Responses 请求。
4. S2 会调用文献适配器，S3 会生成方法确认收件箱，S4 在已有 CSV 且 executor 可用时调用固定执行器；人工结果提交、S4 输出与 S5 数值消费仍需在集成时完成闭环。没有 CSV 或容器时会明确等待，不生成成功结果。
5. S7 live mock 已有两次独立 Responses 请求的实现方向，但应在集成时复测报告输入 manifest、稿件 hash、来源版本和 review context 是否都持久化并互相隔离。
6. Workflow 有 OS 调度锁的实现入口 `acquire_dispatcher()`/`close()`；服务生命周期必须调用 `wf.close()` 与 `db.close()`，重启扫描和未结束尝试的 `reconciliation` 登记仍需接入。
7. `app.py` 仍需在集成时挂载 metrics、review、frontend/dist 静态服务与最终 lifespan；这些不属于本轮核心文件修改。

`add_file_source` 已改用 `server.integrations.documents.parse_document`，因此 XLSX、CSV、PDF、DOCX 的统一大小和解析限制由集成模块负责。检索来源会把 DOI/URL/标题身份写入内容指纹，避免相同摘要或空元数据记录被错误合并；归档会按内容哈希校验。

