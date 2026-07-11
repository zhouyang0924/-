"""Domain-specific analyzers built on top of ``app.llm``.

contract-analyzer 项目从 english-analyzer (SCI 论文分析) 迁移而来。
原 ``translation`` 与 ``sci_paper`` analyzer 已移除，将替换为：

- ``contract_review`` — 解析合同 / 法律文书，定位风险条款、缺失条款、不
                        公平条款，并给出建议修改方案
- 可选 ``figures_analysis`` — 合同附件中的图片 / 户型图 / 设备清单等

迁移完成前，本包只暴露图片解析；合同分析模块上线后再加入。
详见根目录 ``MIGRATION.md``。
"""

from .contract_review import analyze_contract
from .figures_analysis import analyze_figures

__all__ = [
    "analyze_contract",
    "analyze_figures",
]
