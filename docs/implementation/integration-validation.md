# 集成层验证记录

日期：2026-09-14（Asia/Shanghai）

本记录只覆盖科研集成模块能力。未启用或读取任何模型凭证，也没有发起计费模型调用。

## 固定容器取消验证

生产配方启动前会检查 `cancel_event`；运行中取消需要用真实容器 ID 执行停止，并用 Docker inspect 确认容器已经停止或已被 `--rm` 移除。固定 CSV 配方本身结束较快，因此本次使用同一固定镜像启动了一个仅用于取消验证的测试命令 `python -c 'import time; time.sleep(120)'`，没有改变生产统计脚本。

命令使用的固定镜像为 `research-agent-python-stats:2026-09-14`，容器名为 `research-agent-cancel-validation-ba79e567fd0a`，容器 ID 为 `669dba3f4b991a479fcae0b56ac5dd17acb234310863100910f2baac0f584516`。

启动后的 `docker inspect` 证据为 `State.Running=true`。随后仅针对该容器执行 `docker stop --time 2`，返回码为 `0`；运行进程返回码为 `137`。停止后的 `docker inspect` 返回码为 `1`，错误为 `no such object`，符合 `--rm` 容器停止后被移除的结果。停止后的 `docker ps -a --filter name=research-agent-cancel-validation-ba79e567fd0a` 返回空列表，未发现遗留运行或退出容器。

这证明了本次实际启动的测试容器已经结束并被清理。它不等同于所有异常 Docker daemon 场景都能确认停止；身份不可得或 inspect 失败时，执行器仍返回 `stop_unconfirmed`。

另外，直接通过生产函数 `run_analysis` 做了同一进程内的测试配方替换：临时将 `executor.RECIPE_SCRIPT` monkeypatch 为 `import time; time.sleep(120)`，测试结束后立即恢复，源文件和生产配方没有改变。取消事件只在 `.container-id` 文件已经存在、内容非空且该 ID 的 `docker inspect` 已报告 `Running=true` 后触发，避免把“文件刚创建但容器尚未进入运行态”误当成可停止身份。该次结果为 `status=cancelled`、容器 ID `cf78be54ceaeca46282b9bc562212032939528631e52827c32162cc6433b06a7`、退出码 `137`、结果文件列表为空；执行器通过 Docker stop 和清理确认后报告 `container absent after stop`。随后对该 ID 执行 `docker inspect` 返回码为 `1`、`no such object`，`docker ps -a --filter id=...` 返回空列表。早于 CID 写入或运行态确认的取消则按单元测试保持 `stop_unconfirmed`，不会假报已取消。

## 多 bundle Skill 快照

使用本地已安装的 Nature 包创建了四个独立 bundle：`nature-academic-search`、`nature-reader`、`nature-paper-card` 和 `nature-ref-verifier`。每个 bundle 都包含完整目录、`MANIFEST.json` 和 `.shared/nature-shared`；发布使用单 bundle 原子移动。

`stage_instructions("S2", snapshot_root)` 实际装配出以上四个 skill，返回 `execution_mode="instructions_only"`，唯一 warning 是明确声明不会执行 skill 工具或授予额外权限。逐文件哈希和共享依赖哈希均通过。现有负测还验证了篡改主包、篡改 `nature-shared`、缺共享依赖、硬链接与特殊文件会使快照不可用或被拒绝。

## 集成测试与真实检索边界

`.venv/bin/pytest -q tests/test_integrations*.py`：18 passed。

追加边界测试后同一命令为 23 passed。新增覆盖 `.py/.json/.tsv` 只读解析、空 PDF 的 `metadata` 降级、按列数调整 SVG 高度，以及输出目录和 skill 快照祖先符号链接拒绝。固定 CSV 配方源码在本地 `compile` 检查通过；本次后续 runner 中镜像暂不可用时，`run_analysis` 如实返回 `waiting_resource`，没有把资源缺失当作计算成功。

此前使用公开、非敏感查询 `machine learning`、`limit=1` 做过最小真实检索：Crossref 返回 1 条摘要范围记录并保留 provider 原始响应；arXiv 请求超时，结果保留为 `provider=arxiv`、`code=timeout`、`uncertain=true` 的 partial error。检索适配器没有将元数据或摘要标记为全文。

真实 Responses API 调用未执行。模型凭证、价格、预算授权和计费核对仍由核心调度器负责；因此本记录不把模拟 HTTP 测试当作真实模型路径完成。
