# 开源 UI 选型与迁移记录

日期：2026-09-14。用户偏好：WorkBuddy 类型；目标：套用到现有个人科研 Agent。

| 候选 | 官方仓库 | 核验许可 | 与本项目适配 |
| --- | --- | --- | --- |
| Eigent | https://github.com/eigent-ai/eigent | Apache-2.0 | React/FastAPI；侧栏、会话、预览组件边界明确，选择为轻量源码复用来源 |
| AionUi | https://github.com/iOfficeAI/AionUi | Apache-2.0 | 任务/对话/文件三栏适合视觉参考；Electron/AionCore 不整套引入 |
| Open Cowork | https://github.com/OpenCoworkAI/open-cowork | MIT | Sidebar/ChatView/ContextPanel/TracePanel 可参考；Electron IPC 依赖需要拆解 |
| assistant-ui | https://github.com/assistant-ui/assistant-ui | MIT | React 对话 primitives，适合后续流式会话；当前后端没有任意聊天协议，本次不为外观引入假运行时 |

所有许可均查看仓库 LICENSE；没有用 GitHub 星数代表质量。主要复用固定到 Eigent `6bb55842f73766f7b219aa5ef5bcf5965f3acdaa`，实际文件和修改见根目录 THIRD_PARTY_NOTICES.md。

## 为什么不是替换整套产品

现有平台已经有科研项目、版本、证据、预算与七阶段执行接口。完整 Electron 应用替换会引入另一套会话/状态存储和模型运行时。本次只迁移边界清晰的前端代码与视觉组织，再连接现有真实 API。

## 实际交付

- Eigent SidebarShell 精简适配组件、中性色 token、完整许可证。
- WorkBuddy 风格任务主页：真实目标/附件创建、可编辑模板、历史任务搜索。
- 中央研究要求和真实事件记录；保存要求与推进分开，不伪造自由聊天。
- 右侧产物列表/Markdown 预览、依据与决策；既有资料/稿件/运行/设置流程保留。
- 本地技能目录与搜索，只显示后端返回的可用状态。

## 明确没有迁移的能力

没有引入 WorkBuddy 的 Ask/Plan 切换、远程助理、连接器市场、浏览器控制、任意聊天流或自动调度；界面不会展示不可用的操作。此轮不配置真实模型、不启用计费、不更改项目研究内容。

## 官方证据

- WorkBuddy 新建任务界面：https://www.workbuddy.cn/docs/workbuddy/From-Beginner-to-Expert-Guide/Function-Description/Task-Bar
- WorkBuddy 任务管理：https://www.workbuddy.cn/docs/workbuddy/Task-Management
- Eigent 技术栈：https://github.com/eigent-ai/eigent/blob/6bb55842f73766f7b219aa5ef5bcf5965f3acdaa/README.md
- Eigent SidebarShell：https://github.com/eigent-ai/eigent/blob/6bb55842f73766f7b219aa5ef5bcf5965f3acdaa/src/components/Layout/AppSidebar/SidebarShell.tsx
- Eigent token：https://github.com/eigent-ai/eigent/blob/6bb55842f73766f7b219aa5ef5bcf5965f3acdaa/src/style/token.css
- Eigent LICENSE：https://github.com/eigent-ai/eigent/blob/6bb55842f73766f7b219aa5ef5bcf5965f3acdaa/LICENSE
- AionUi LICENSE：https://github.com/iOfficeAI/AionUi/blob/main/LICENSE
- Open Cowork LICENSE：https://github.com/OpenCoworkAI/open-cowork/blob/main/LICENSE
- assistant-ui LICENSE：https://github.com/assistant-ui/assistant-ui/blob/main/LICENSE
