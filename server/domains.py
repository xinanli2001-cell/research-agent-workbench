"""Research-domain profiles: literature providers, reporting norms and stage guidance.

The profiles are concise, editable application text.  They steer the model
toward field conventions (reporting guidelines, statistical cautions) and
select literature providers; they do not certify domain expertise.
"""

from __future__ import annotations

from typing import Any

DOMAINS: dict[str, dict[str, Any]] = {
    "general": {
        "label": "通用 / 跨学科",
        "providers": ["openalex", "crossref", "arxiv"],
        "reporting": "说明数据来源、分析单位、方法选择理由与局限。",
        "guidance": {
            "S1": "把研究目标拆成可检验的问题；区分描述、关联和因果问题。",
            "S3": "明确分析单位、变量定义、比较对象和判定标准；设计类型决定能否作因果解释。",
            "S5": "效应量与不确定性优先于显著性标签；报告失败或不支持的结果。",
            "S6": "结构：引言、方法、结果、讨论、局限。",
            "S7": "检查主张是否超出设计与数据支持的范围。",
        },
    },
    "cs_ml": {
        "label": "计算机 / 机器学习",
        "providers": ["arxiv", "semantic_scholar", "openalex"],
        "reporting": "参照 NeurIPS/ML Reproducibility Checklist：数据划分、基线、超参数、随机种子、计算资源、多次运行方差。",
        "guidance": {
            "S1": "说明任务、数据集、评价指标和与现有基线的关系；避免只追求 SOTA 数字。",
            "S3": "固定训练/验证/测试划分，防止数据泄漏；必须设置合理基线和消融；多随机种子报告均值与离散程度。",
            "S5": "比较时报告标准差或置信区间；小幅提升需说明是否超出种子方差。",
            "S6": "结构：Introduction、Related Work、Method、Experiments、Limitations；给出复现所需超参数。",
            "S7": "检查基线是否公平、是否存在测试集调参或泄漏、结论是否依赖单次运行。",
        },
    },
    "biomedicine": {
        "label": "生物医学 / 公共卫生",
        "providers": ["pubmed", "openalex", "crossref"],
        "reporting": "按研究类型参照 CONSORT（随机试验）、STROBE（观察性研究）、PRISMA（系统综述）、ARRIVE（动物实验）。",
        "guidance": {
            "S1": "用 PICO/PECO 表述问题：人群、干预或暴露、对照、结局。",
            "S3": "明确研究类型、纳入排除标准、主要与次要结局、混杂因素和样本量依据；涉及人类数据须说明伦理与去标识状态（不得虚构伦理批号）。",
            "S5": "报告效应量及 95% 置信区间；多重比较需校正；观察性数据不得作因果结论。",
            "S6": "结构遵循 IMRaD，并按对应报告规范列出条目。",
            "S7": "检查混杂、选择偏倚、多重比较、伦理声明缺失与因果过度解读。",
        },
    },
    "social_science": {
        "label": "社会科学 / 心理 / 教育 / 经济",
        "providers": ["openalex", "crossref", "semantic_scholar"],
        "reporting": "参照 APA JARS；说明抽样、测量信效度、识别策略与预注册状态。",
        "guidance": {
            "S1": "说明理论框架、研究假设方向与可观测含义。",
            "S3": "说明抽样框、测量工具信效度、识别策略（实验、准实验或相关），以及缺失数据处理。",
            "S5": "报告效应量、置信区间与稳健性检验；区分相关与因果；注意生态谬误。",
            "S6": "结构遵循 APA 格式；讨论外部效度与情境限制。",
            "S7": "检查识别假设、遗漏变量、测量问题与过度概括。",
        },
    },
    "natural_science": {
        "label": "物理 / 化学 / 材料 / 地球科学",
        "providers": ["openalex", "crossref", "arxiv"],
        "reporting": "给出单位、测量不确定度、仪器与校准、样品制备和数据处理流程。",
        "guidance": {
            "S1": "说明待测物理量或机制，以及与已有理论或模型的对应关系。",
            "S3": "明确单位与量纲、测量不确定度来源、对照样品与重复次数、拟合模型及其假设。",
            "S5": "所有数值带单位与不确定度；拟合报告残差与参数误差；检查量纲一致性。",
            "S6": "结构：Introduction、Methods、Results、Discussion；方法部分须足以复现。",
            "S7": "检查单位与量纲、误差传播、样本代表性与机制解释的证据强度。",
        },
    },
}


def domain_profile(domain: str | None) -> dict[str, Any]:
    key = domain if domain in DOMAINS else "general"
    return {"id": key, **DOMAINS[key]}


def domain_catalog() -> list[dict[str, Any]]:
    return [{"id": key, "label": value["label"], "providers": value["providers"], "reporting": value["reporting"]} for key, value in DOMAINS.items()]
