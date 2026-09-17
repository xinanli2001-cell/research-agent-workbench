# WorkBuddy 风格 UI 验收记录

日期：2026-09-14。工程范围：前端重组和与现有 API 的连接；未改动科研后端、实际项目内容或付费配置。

## 来源与复用

Eigent Apache-2.0 SidebarShell 与中性色 token 已固定版本适配；许可证随前端静态资源分发。详见根目录 THIRD_PARTY_NOTICES.md、open-source-ui-selection.md。

## 完成的检查

- TypeScript + Vite production build 通过。最终构建 JS `index-CFnJ2Ovv.js`，CSS `index-Cemf6K9p.css`。
- Impeccable detector 输出 `[]`；最终稿件修复另以 TypeScript build 和实际交互检查验证。
- 真实浏览器检查 1280×900 与 390×844。document.scrollWidth 分别等于 1280、390。桌面三栏、窄窗口任务栏与结果抽屉正常。
- 首轮发现任务输入框遮挡工作记录，改为内容独立滚动、输入框占据单独行；窄窗口旧样式隐藏主导航的问题已修复。
- 首页模板写入草稿；切到技能搜索再返回，草稿保留。
- 隔离后端通过首页建立真实项目；要求保存后 plan_version 从 1 变为 2，API 可读回补充要求。
- 来源 2 详情进入摘录弹窗，默认值正确绑定来源 2；实际保存后 API 核对 source_id 正确。
- 右侧产物列表可打开 Markdown 预览；依据页、资料页、稿件页、运行页和设置入口均连接真实服务。
- 在稿件 v1 编辑未保存草稿，后台经 API 产生 v2，刷新后保留草稿并提示新版本。加载 v2、返回 v1 时，恢复 v1 标题与草稿；保存为 v3，API 验证父依赖仍为 v1。
- 新稿件页不会以 analysis 等非稿件作为稿件；未保存修改时禁止接受/拒绝，导出说明指向最新已保存稿件。
- 浏览器控制台未发现 error；正式 localhost health 和许可文件 HTTP 200。

测试证据见 workbuddy-ui-validation.json。测试使用临时独立数据目录，模型运行数为 0；真实模型、检索和容器执行没有在本次 UI 验收中触发。

## 边界

本次借鉴 WorkBuddy 的任务组织和预览体验，并非迁移其完整 Agent runtime。平台仍依赖原有模型/预算/执行器配置。技能“已安装”来自服务器可用清单，不证明在当前任务中已被调用。默认首页的新建任务只创建项目，执行需在任务内推进。

这次检查验证的是界面交互与数据关联，不是科研输出有效性。
