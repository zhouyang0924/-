# Contract Analyzer · 迁移指南

本项目从 [`english-analyzer`](../english-analyzer) fork 而来，定位从 **SCI 论文分析** 转向 **合同 / 法律文书 AI 审查**。

复制时已经做了一次"取舍"：基础设施 / 工程脚手架全部带过来，**SCI 专属的领域代码留在源仓库**，由本项目按合同审查场景重写。

---

## 🎯 产品定位

**一句话**：帮用户在签合同前 **5 分钟内看明白合同里的坑**，给出可改的修改建议。

**MVP 切入点**（按优先级）：

1. **房屋租赁合同审查**（C 端 / 高频 / 模板成熟 / 小红书 B 站好引流）
2. **劳动合同审查**（C 端 + B 端 HR 双向）
3. **借贷合同 / 借条审查**（小额 C 端，焦虑驱动）
4. **服务合同 / SOW**（B 端，小企业刚需）

> **不要一上来做"通用合同审查"** —— 通用 = 平庸，垂直 = 锐利。先把租房合同做到全网最好用，再横向扩。

**红线** —— 不要踩：

- ❌ 不出"法律意见"，不冒充律师
- ❌ 不签"我们保证合同没问题"类承诺
- ❌ ToS 写明"AI 输出仅供参考，最终决策由用户负责"

---

## ✅ 已复制（开箱即用 / 略改即用）

### 后端

| 路径 | 说明 |
|---|---|
| `backend/app/main.py` | FastAPI 入口 |
| `backend/app/config.py` | 环境变量、上传目录、数据库 URL |
| `backend/app/db.py` | SQLAlchemy 异步会话 |
| `backend/app/models.py` | ORM 模型（**字段名要按合同场景调整**） |
| `backend/app/schemas.py` | Pydantic 模型（**领域模型部分需要重写**） |
| `backend/app/security.py` | 文件类型校验、大小限制、路径净化 |
| `backend/app/llm.py` | DeepSeek API wrapper、流式输出 |
| `backend/app/pipeline.py` | 多阶段 pipeline 调度（**stage 列表需要改**） |
| `backend/app/extract.py` | PDF/DOCX/图片文本抽取（合同基本不需要表格抽取增强，可以直接复用） |
| `backend/app/extract_figures.py` | 图片提取（合同附件用） |
| `backend/app/analyzers/figures_analysis.py` | 图片解析（户型图、设备清单等） |
| `backend/app/routers/tasks.py` | 任务 CRUD / rerun / share / cancel |
| `backend/app/routers/share.py` | 公开分享只读链接（**合同涉私密，默认关闭分享**） |
| `backend/app/routers/stream.py` | SSE 流式推送 |
| `backend/tests/` | 通用测试（`test_translation_align.py` 待删除） |

### 前端

| 路径 | 说明 |
|---|---|
| `frontend/src/App.tsx` | 顶层路由、品牌头 |
| `frontend/src/main.tsx` `index.css` | 入口和全局样式 |
| `frontend/src/pages/Upload.tsx` | 上传页 |
| `frontend/src/pages/Result.tsx` | 结果页主框架 |
| `frontend/src/pages/History.tsx` | 历史列表 |
| `frontend/src/pages/Share.tsx` | 公开分享只读视图（**合同审查可隐藏此功能**） |
| `frontend/src/components/result/Atoms.tsx` | 通用组件 |
| `frontend/src/components/result/AskPanel.tsx` | 提问面板 |
| `frontend/src/components/result/ErrorBoundary.tsx` | 异常边界 |
| `frontend/src/components/result/FigureLightbox.tsx` | 图片放大查看 |
| `frontend/src/components/result/PdfReaderView.tsx` | **PDF 阅读器（关键复用）—— 让用户点合同条款看分析** |
| `frontend/src/lib/` | api / utils / markdown 导出 |
| 配置文件 | `vite.config.ts` / `tailwind.config.js` / `tsconfig*` / `package.json` |

### 根目录

`.dockerignore` `.env.example` `.gitignore` `README.md`（**README 需要重写**）`docker-compose.yml`

---

## ❌ 已跳过（需要按合同场景重写）

### 后端

| 文件 | 替代方案 |
|---|---|
| `backend/app/analyzers/sci_paper.py` | → 新建 `contract_review.py` |
| `backend/app/analyzers/translation.py` | **不需要**（合同基本是中文；英文合同先不做） |
| `backend/app/prompts/sci/*.txt` | → 新建 `prompts/contract/*.txt` |
| `backend/app/prompts/translate.txt` | **不需要** |

### 前端

| 文件 | 替代方案 |
|---|---|
| `frontend/src/components/result/SciPaperView.tsx` | → 新建 `ContractReviewView.tsx` |
| `frontend/src/components/result/QuickBriefView.tsx` | → 新建 `ContractBriefView.tsx`（风险概览 / 一句话评价） |
| `frontend/src/components/result/OverviewView.tsx` | → 新建 `ClauseListView.tsx`（逐条分析） |
| `frontend/src/components/result/SectionViews.tsx` | → 不需要（合同没有 IMRaD） |
| `frontend/src/components/result/TranslationView.tsx` | **不需要** |

---

## 🏗️ 领域模型骨架

直接放进新 `app/schemas.py` 即可（删掉原 SCI 相关的）：

```python
class Party(BaseModel):
    """合同当事人。"""
    name: str                       # 公司或个人名称
    role: str                       # 甲方 / 乙方 / 出租人 / 承租人 / 雇主 / 雇员 / ...
    nature: str | None              # 主体性质：自然人 / 法人 / 个体户 / ...
    is_user: bool = False           # 是否就是上传方（用户标注）


class ContractOverview(BaseModel):
    """合同概览。"""
    contract_type: str              # 房屋租赁 / 劳动 / 借款 / 服务 / NDA / ...
    parties: list[Party]
    contract_value: str | None      # 标的金额（如"月租 5000 元"）
    contract_period: str | None     # 合同期限
    governing_law: str = "中华人民共和国法律"
    jurisdiction: str | None        # 管辖法院 / 仲裁机构
    signing_date: str | None
    effective_date: str | None

    tldr: str                       # 一句话核心评价
    overall_fairness: str           # 公平 / 略偏 / 明显偏 + 哪一方
    risk_count_high: int            # 高风险条款数
    risk_count_medium: int          # 中风险数
    missing_count: int              # 缺失条款数


class ClauseAnalysis(BaseModel):
    """单条款的风险分析。"""
    clause_number: str              # "第 5 条" / "5.2"
    clause_title: str | None        # "违约责任"
    original_text: str              # 原文摘录

    issue_type: str                 # 不公平 / 模糊 / 缺失 / 违法 / 违约不对等 / 无问题
    severity: str                   # 高 / 中 / 低 / 无
    explanation: str                # 给非法律背景用户讲明白
    suggested_revision: str | None  # 建议改写
    legal_basis: str | None         # 法律依据：民法典第 X 条 / 劳动合同法第 Y 条


class MissingClause(BaseModel):
    """合同里应该有但没有的条款。"""
    clause_name: str                # "押金退还期限" / "续租通知期"
    why_needed: str                 # 为什么应该有
    suggested_text: str | None      # 建议补充原文
    severity: str                   # 高 / 中 / 低


class ContractAnalysisResult(BaseModel):
    """合同审查的完整产物。"""
    overview: ContractOverview
    clauses: list[ClauseAnalysis]   # 逐条分析
    missing_clauses: list[MissingClause]  # 缺失条款
    summary: str                    # 给用户的最终建议（500-800 字）
```

---

## 🚀 第一天动手清单

按时间顺序：

### 1. 重命名（30 分钟）

- 全局替换 `读论` / `SCI Reader` → `合同审查` / `Contract Review`
- `frontend/package.json` 的 `name`：`english-analyzer-frontend` → `contract-analyzer-frontend`
- `backend/app/main.py` 的 FastAPI title

### 2. 删除翻译相关代码（1 小时）

- `pipeline.py` 删除 `translation` stage
- `routers/tasks.py` 的 `_VALID_RERUN_STAGES` 移除 `translation`
- `models.py` 的 `result_translation` / `result_translation_paras` 字段
- 前端 `RerunMenu` 移除"只重译"选项
- 前端 `TABS` 移除"原文 · 译文"
- 测试 `test_translation_align.py` 删除

### 3. 重写 `schemas.py`（半天）

按上面的领域模型骨架替换 SCI 相关定义。新增 ORM 字段：

```python
# models.py
class Task(Base):
    # 重命名
    result_contract = Column(JSON, nullable=True)   # 替换 result_sci_paper
    # 删除
    # result_translation = Column(Text, default="")
    # result_translation_paras = Column(JSON, default=list)
    # 新增（便于按类型筛历史）
    contract_type = Column(String(50), nullable=True, index=True)
```

### 4. 写 prompt（1-2 天，**质量决定一切**）

最优先：

- `CONTRACT_OVERVIEW_PROMPT` —— 提取合同类型 / 当事人 / 标的 / 期限 + 一句话核心
- `CLAUSE_ANALYSIS_PROMPT` —— 逐条分析风险点
- `MISSING_CLAUSES_PROMPT` —— 识别缺失条款（需要先准备每种合同类型的"应有清单"）

prompt 要点：

1. **法律依据必须可考证**：要 LLM 输出"民法典第 X 条"时附原文摘录
2. **避免给法律意见**：用语必须是"风险提示" / "条款建议"，绝不能写"建议起诉"
3. **建议修改方案要具体**：不能只说"建议修改"，要给出可直接替换的改写文本
4. **针对受过法律训练的用户**也要让人觉得专业，不能只面向小白

### 5. 准备 1-2 个合同类型的"标准模板"知识

**房屋租赁合同**应有条款清单（举例）：

```yaml
应有条款:
  - 出租人和承租人完整身份信息（含证件号）
  - 房屋详细地址和房屋情况（面积/产权情况）
  - 租赁期限（起止日期）
  - 租金金额、支付方式、支付周期
  - 押金金额、退还条件、退还期限
  - 物业费 / 水电气网费的承担方
  - 房屋使用限制（不得改造 / 不得转租 / 不得用于营业）
  - 维修责任划分
  - 提前退租条件和违约金
  - 续租通知期
  - 违约责任
  - 争议解决方式
  - 签字日期 / 双方签字盖章
```

把这些做成 YAML 配置，让 LLM 对照检查"是否齐全"。

### 6. 找几份样本测试

- 网上下几份房屋租赁合同模板（链家 / 自如 / 个人版）
- 跑通 overview + clause analysis stage
- 看输出 JSON 是否合理、风险点定位是否准

### 7. 重写前端视图（1-2 天）

视图设计建议：

```
┌─────────────────────────────────────────────────────┐
│ 顶栏：风险概览                                        │
│ 高风险 3 条 · 中风险 5 条 · 缺失 2 条                  │
│ 总体评价：本合同明显偏向出租人                         │
└─────────────────────────────────────────────────────┘

┌──────────────┬────────────────────────────────────┐
│ PDF 原文       │ 条款分析（点击 PDF 中条款滚到这里） │
│              │                                  │
│ [合同 PDF]    │ ▼ 第 5 条 · 违约责任 · 高风险      │
│              │   原文："承租人提前退租……"          │
│              │   问题：违约金 = 3 个月房租，过高   │
│              │   建议：改为按剩余月份比例计算       │
│              │   依据：《民法典》第 585 条         │
│              │                                  │
│              │ ▼ 第 6 条 · 押金 · 中风险           │
│              │   ...                            │
└──────────────┴────────────────────────────────────┘
```

复用 `PdfReaderView` 做左侧 PDF 阅读 + 关键词高亮。右侧条款列表是新组件 `ClauseList.tsx`。

### 8. 商业化最小可行版本

- 免费版：每月 1 份
- 付费：9.9 元 / 单份，或 29.9 元 / 月不限次数
- 微信小程序 + 网页双端
- 引流：小红书"如何识别租房合同的坑"系列内容

---

## 🔧 已自动跳过的运行时产物

`node_modules/` `__pycache__/` `.pytest_cache/` `.pytest_data/` `dist/` `data/` `.scratch/` `.venv/` `*.db*` `*.pyc` `*.tsbuildinfo` `.env`

---

## 🔁 与原仓库的关系

`english-analyzer` 保留为 SCI 工具的私人参考实现。两个项目的工程基础设施（PDF 抽取 / LLM wrapper / 任务系统 / 流式 UI）几乎完全相同；如果未来发散太多，可以提取共同部分为内部 npm / pip 包。当前阶段两个仓库各自独立演化即可。

`financial-analyzer`（财报分析）暂未落地，等本项目的合同审查 MVP 跑通、获得 PMF 信号后再启动。
