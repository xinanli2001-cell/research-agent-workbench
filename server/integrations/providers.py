"""Documented service presets; selecting a preset never makes a network call.

Presets describe protocol entry points, not live-verified model availability.
Model IDs remain user supplied because permissions, deployments, and catalogs
change independently of this application.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any
from urllib.parse import urlsplit


PROTOCOLS = frozenset({"responses", "chat_completions", "anthropic", "gemini"})
CHECKED_AT = "2026-09-15"


def _preset(id: str, name: str, base: str, protocol: str, docs: str,
            notes: str = "选择支持函数工具调用的对话模型；模型 ID 以服务商控制台为准。",
            model: str = "填写控制台中的模型 ID") -> dict[str, Any]:
    return {"id": id, "name": name, "api_base": base, "api_protocol": protocol,
            "model_placeholder": model, "docs_url": docs, "notes": notes,
            "docs_checked_at": CHECKED_AT, "verification": "protocol_tests_only"}


_CATALOG = [
    _preset("deepseek", "DeepSeek", "https://api.deepseek.com", "responses",
            "https://api-docs.deepseek.com/guides/responses_api/",
            "V4.1 Flash 的模型 ID 为 deepseek-flash。使用完整历史进行连续工具调用。", "deepseek-flash"),
    _preset("openai", "OpenAI", "https://api.openai.com/v1", "responses",
            "https://developers.openai.com/api/docs/guides/function-calling"),
    _preset("anthropic", "Anthropic / Claude", "https://api.anthropic.com/v1", "anthropic",
            "https://platform.claude.com/docs/en/agents-and-tools/tool-use/define-tools",
            "使用 Claude Messages API；保留工具调用中的思考签名。"),
    _preset("gemini", "Google / Gemini", "https://generativelanguage.googleapis.com/v1beta", "gemini",
            "https://ai.google.dev/gemini-api/docs/function-calling",
            "使用 Gemini Developer API；Vertex AI 的项目及 OAuth 接入暂不包含。"),
    _preset("qwen", "阿里百炼 / 通义千问", "https://dashscope.aliyuncs.com/compatible-mode/v1", "chat_completions",
            "https://help.aliyun.com/en/model-studio/base-url",
            "北京区域按量 API 地址。工作空间、地域及 Coding Plan 的地址和密钥需对应。"),
    _preset("qwen_intl", "阿里百炼 / 国际站", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "chat_completions",
            "https://help.aliyun.com/en/model-studio/base-url",
            "新加坡共享入口；专属工作空间可填写控制台提供的地址。"),
    _preset("kimi", "Moonshot / Kimi", "https://api.moonshot.cn/v1", "chat_completions",
            "https://platform.kimi.com/docs/get-api-key",
            "使用 OpenAI 兼容对话接口，完整回传工具与思考字段。"),
    _preset("zhipu", "智谱 / GLM", "https://open.bigmodel.cn/api/paas/v4", "chat_completions",
            "https://docs.bigmodel.cn/cn/guide/models/text/glm-4.7",
            "此为按量 API 地址；Coding Plan 需改为套餐专用地址。"),
    _preset("doubao", "火山方舟 / 豆包", "https://ark.cn-beijing.volces.com/api/v3", "responses",
            "https://www.volcengine.com/docs/82379/1795150",
            "填写支持 Responses 的模型 ID 或推理接入点 ID；其他对话模型可在进阶中切换协议。"),
    _preset("minimax", "MiniMax / 国内", "https://api.minimaxi.com/v1", "chat_completions",
            "https://platform.minimaxi.com/docs/guides/text-chat",
            "国内 API 密钥；M 系列使用独立思考字段并保留完整工具上下文。"),
    _preset("minimax_intl", "MiniMax / 国际", "https://api.minimax.io/v1", "chat_completions",
            "https://platform.minimax.io/docs/api-reference/text-openai-api",
            "国际站 API 密钥；M 系列使用独立思考字段并保留完整工具上下文。"),
    _preset("baidu", "百度千帆 / 文心", "https://qianfan.baidubce.com/v2", "chat_completions",
            "https://cloud.baidu.com/doc/qianfan-docs/s/mm9l6occh",
            "使用千帆 v2 API Key；旧版 AK/SK 签名接口暂不包含。"),
    _preset("tencent", "腾讯 TokenHub / 混元", "https://tokenhub.tencentmaas.com/v1", "chat_completions",
            "https://cloud.tencent.com/document/product/1823/131382",
            "TokenHub 按量入口；原混元服务和 Token Plan 使用各自的地址及密钥。"),
    _preset("siliconflow", "硅基流动 / SiliconFlow", "https://api.siliconflow.cn/v1", "chat_completions",
            "https://docs.siliconflow.cn/docs/userguide/quickstart",
            "模型 ID 通常包含组织前缀，选择支持工具调用的模型。"),
    _preset("openrouter", "OpenRouter", "https://openrouter.ai/api/v1", "chat_completions",
            "https://openrouter.ai/docs/api_reference/overview",
            "模型 ID 使用服务商/模型格式；实际模型及计费取决于所选路由。"),
    _preset("groq", "Groq", "https://api.groq.com/openai/v1", "chat_completions",
            "https://console.groq.com/docs/openai"),
    _preset("together", "Together AI", "https://api.together.ai/v1", "chat_completions",
            "https://docs.together.ai/docs/inference/openai-compatibility"),
    _preset("mistral", "Mistral", "https://api.mistral.ai/v1", "chat_completions",
            "https://docs.mistral.ai/api"),
    _preset("xai", "xAI / Grok", "https://api.x.ai/v1", "responses",
            "https://docs.x.ai/developers/model-capabilities/text/generate-text"),
    _preset("azure", "Azure OpenAI", "", "responses",
            "https://learn.microsoft.com/en-us/azure/foundry/openai/api-version-lifecycle",
            "填写 https://你的资源.openai.azure.com/openai/v1；模型填写部署名称。仅支持 v1 API Key 接入。",
            "填写 Azure 部署名称"),
    _preset("custom", "自定义兼容服务", "", "chat_completions",
            "https://developers.openai.com/api/docs/guides/function-calling",
            "填写服务商提供的地址及模型；可在进阶中选择四类协议。工具调用能力须由模型提供。"),
]


def provider_catalog() -> list[dict[str, Any]]:
    return deepcopy(_CATALOG)


def infer_provider_id(api_base: str) -> str:
    parsed = urlsplit(str(api_base or ""))
    host = (parsed.hostname or "").lower()
    if host.endswith((".openai.azure.com", ".services.ai.azure.com")):
        return "azure"
    for preset in _CATALOG:
        if preset["api_base"] and host == urlsplit(preset["api_base"]).hostname:
            return preset["id"]
    aliases = {"api.moonshot.ai": "kimi", "api.minimax.cn": "minimax",
               "api.z.ai": "zhipu", "api.siliconflow.com": "siliconflow",
               "api.hunyuan.cloud.tencent.com": "tencent",
               "tokenhub-intl.tencentcloudmaas.com": "tencent"}
    if host in aliases:
        return aliases[host]
    if host.endswith(".maas.aliyuncs.com") or host in {"dashscope-us.aliyuncs.com", "cn-hongkong.dashscope.aliyuncs.com"}:
        return "qwen"
    return "custom"


def resolve_protocol(settings: dict[str, Any]) -> str:
    """Resolve once before dispatch, never by probing or retrying another API."""
    protocol = settings.get("api_protocol", "auto") or "auto"
    if protocol in PROTOCOLS:
        return protocol
    if protocol != "auto":
        raise ValueError("不支持的模型 API 协议")
    base = str(settings.get("api_base") or "https://api.openai.com/v1")
    parsed = urlsplit(base)
    path = parsed.path.rstrip("/").lower()
    if path.endswith("/chat/completions") or "/openai" in path and parsed.hostname == "generativelanguage.googleapis.com":
        return "chat_completions"
    if path.endswith("/responses"):
        return "responses"
    if path.endswith("/messages") or "/anthropic" in path:
        return "anthropic"
    provider_id = infer_provider_id(base)
    if provider_id == "custom":
        provider_id = str(settings.get("provider_id") or "custom")
    for preset in _CATALOG:
        if preset["id"] == provider_id and provider_id != "custom":
            return preset["api_protocol"]
    # Unconfigured legacy installations used Responses. Explicitly selecting the
    # custom preset chooses Chat Completions instead of changing old runs.
    return "responses"
