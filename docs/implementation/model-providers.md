# 模型 API 兼容范围与用量监控

文档与接口核对日期：2026-09-15。此表说明本平台接入的协议与预设，具体模型仍需具备文本生成、函数工具调用能力，并使用有权限的 API Key。模型名称由用户填写，不将发布名称自动当作可调用 ID。

## 服务商预设

| 服务商 | 默认协议 | API 基址 | 官方依据 |
| --- | --- | --- | --- |
| DeepSeek | responses | `https://api.deepseek.com` | [接口文档](https://api-docs.deepseek.com/guides/responses_api/) |
| OpenAI | responses | `https://api.openai.com/v1` | [接口文档](https://developers.openai.com/api/docs/guides/function-calling) |
| Anthropic / Claude | anthropic | `https://api.anthropic.com/v1` | [接口文档](https://platform.claude.com/docs/en/agents-and-tools/tool-use/define-tools) |
| Google / Gemini | gemini | `https://generativelanguage.googleapis.com/v1beta` | [接口文档](https://ai.google.dev/gemini-api/docs/function-calling) |
| 阿里百炼 / 通义千问 | chat_completions | `https://dashscope.aliyuncs.com/compatible-mode/v1` | [接口文档](https://help.aliyun.com/en/model-studio/base-url) |
| 阿里百炼 / 国际站 | chat_completions | `https://dashscope-intl.aliyuncs.com/compatible-mode/v1` | [接口文档](https://help.aliyun.com/en/model-studio/base-url) |
| Moonshot / Kimi | chat_completions | `https://api.moonshot.cn/v1` | [接口文档](https://platform.kimi.com/docs/get-api-key) |
| 智谱 / GLM | chat_completions | `https://open.bigmodel.cn/api/paas/v4` | [接口文档](https://docs.bigmodel.cn/cn/guide/models/text/glm-4.7) |
| 火山方舟 / 豆包 | responses | `https://ark.cn-beijing.volces.com/api/v3` | [接口文档](https://www.volcengine.com/docs/82379/1795150) |
| MiniMax / 国内 | chat_completions | `https://api.minimaxi.com/v1` | [接口文档](https://platform.minimaxi.com/docs/guides/text-chat) |
| MiniMax / 国际 | chat_completions | `https://api.minimax.io/v1` | [接口文档](https://platform.minimax.io/docs/api-reference/text-openai-api) |
| 百度千帆 / 文心 | chat_completions | `https://qianfan.baidubce.com/v2` | [接口文档](https://cloud.baidu.com/doc/qianfan-docs/s/mm9l6occh) |
| 腾讯 TokenHub / 混元 | chat_completions | `https://tokenhub.tencentmaas.com/v1` | [接口文档](https://cloud.tencent.com/document/product/1823/131382) |
| 硅基流动 / SiliconFlow | chat_completions | `https://api.siliconflow.cn/v1` | [接口文档](https://docs.siliconflow.cn/docs/userguide/quickstart) |
| OpenRouter | chat_completions | `https://openrouter.ai/api/v1` | [接口文档](https://openrouter.ai/docs/api_reference/overview) |
| Groq | chat_completions | `https://api.groq.com/openai/v1` | [接口文档](https://console.groq.com/docs/openai) |
| Together AI | chat_completions | `https://api.together.ai/v1` | [接口文档](https://docs.together.ai/docs/inference/openai-compatibility) |
| Mistral | chat_completions | `https://api.mistral.ai/v1` | [接口文档](https://docs.mistral.ai/api) |
| xAI / Grok | responses | `https://api.x.ai/v1` | [接口文档](https://docs.x.ai/developers/model-capabilities/text/generate-text) |
| Azure OpenAI | responses | `由用户填写` | [接口文档](https://learn.microsoft.com/en-us/azure/foundry/openai/api-version-lifecycle) |
| 自定义兼容服务 | chat_completions | `由用户填写` | [接口文档](https://developers.openai.com/api/docs/guides/function-calling) |

预设包含区域入口与自定义项。地区、按量计费与 Coding Plan 可能需要不同地址、密钥和模型名称；填写控制台给出的完整基址。修改服务主机时，旧密钥不会自动转发至新主机。

## 工作流适配边界

- OpenAI / DeepSeek Responses：保留原始 output 项进行无状态续接；最终正文只提取助手 message 中的 output_text。
- Chat Completions：转换系统指令、函数定义与工具结果；回传完整助手消息中的 reasoning_content、reasoning_details 等上下文字段。MiniMax 使用 reasoning_split。
- Claude Messages：转换 input_schema、tool_use / tool_result，保留 thinking 签名与 redacted_thinking。
- Gemini generateContent：转换 contents / parts 与 functionResponse，保留模型回复中的 thoughtSignature。
- 响应截断、拒绝、未知传输结果分别处理；一次派发只调用选定协议，不在出错后自动切换模型、协议或重试。
- 研究步骤仍只调用平台注册的工具。图像、音频、视频生成、Embedding、厂商托管 Agent、AWS Bedrock 签名、Vertex OAuth、Azure 旧版部署接口不属于本轮支持范围。
- 协议级模拟验证不等于所有服务商和模型都完成了真实联调；真实调用取决于账号权限、网络、模型能力和供应商实现。

## 用量与预算

默认 monitor 模式记录调用次数、服务商返回的输入/输出 token、已返回的缓存/推理计数和近期调用。输入/输出包含的缓存/推理 token 不重复相加。无单价的费用为未知；费用为按保存单价计算的 USD 估算，不能当成供应商账单。未知调用结果保留待核对状态。

预算与调用收进进阶选项；monitor 模式不要求先填单价、全局预算或项目预算。启用 enforced 后，按跨项目累计上限和当前项目上限检查预留与估算支出。已有正预算的旧配置保留限制。更换模式不删除历史记录，也不重新给历史用量套上新价格。

模型凭证及“允许调用”状态不会因升级自动启用。用户在模型表单执行“保存并启用模型”后，主动推进研究才会派发请求；保存表单本身不测试模型、不产生费用。

## 验证记录

本轮具体测试结果见 `model-compatibility-validation.md`。全部开发测试使用隔离数据和模拟 HTTP 响应，不读取真实 API Key。
