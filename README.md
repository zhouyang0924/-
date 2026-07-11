# 合同审查 · Contract Analyzer (DeepSeek + FastAPI + React)

> 签合同前 5 分钟，看明白合同里的坑。

由 [`english-analyzer`](../english-analyzer)（SCI 论文阅读工作台）fork 而来（见 `MIGRATION.md`），领域换成**合同 / 法律文书 AI 审查**：
**上传 PDF / Word / 图片(自动 OCR) / 直接粘贴合同文本** → DeepSeek 完成 **合同概览 · 逐条条款风险分析 · 缺失条款识别 · 最终建议**。SQLite 持久化历史，SSE 实时流式推送，Docker 一键部署。

## 功能

- **合同概览（overview）**：合同类型、当事人、标的金额、期限、管辖，一句话核心评价 + 整体公平性判断。
- **逐条条款分析（clauses）**：原文摘录 → 问题类型（不公平 / 模糊 / 违法 / 违约不对等）→ 高/中/低风险 → 通俗解释 + 可直接替换的改写建议 + 法律依据。
- **缺失条款识别（missing_clauses）**：对照该类合同"应有条款清单"，指出漏了什么、为什么该有、建议补充文本。
- **最终建议（summary）**：给用户的签约决策建议（仅风险提示，不构成法律意见）。
- **附件图片解析（figures_analysis）**：户型图、设备清单等图片附件辅助识别。
- **自由提问**：针对该份合同继续追问（启用「深度思考」后调用 deepseek-reasoner）。

## 快速开始

```bash
# 1) 配置
cp .env.example .env        # 填入 DEEPSEEK_API_KEY

# 2) Docker 一键起（前端已打包进后端镜像）
docker compose up -d --build
# 打开 http://localhost:8006

# 3) 本地开发模式
cd backend && pip install -r requirements.txt && uvicorn app.main:app --reload   # 后端 :8000
cd frontend && npm install && npm run dev                                        # 前端 :5173
```

> 本仓库多项目并存，宿主端口约定：contract-analyzer 固定用 **8006**（容器内仍为 8000）。

## 目录

```
backend/app/
  main.py            FastAPI 入口（title: Contract Analyzer）
  pipeline.py        多阶段调度：overview/clauses/missing_clauses/summary + figures_analysis
  analyzers/contract_review.py   合同审查领域逻辑
  prompts/contract/  5 个领域 prompt（质量决定一切）
  extract.py         PDF/DOCX/图片文本抽取（含 OCR）
  llm.py             DeepSeek wrapper（流式 + 用量记录）
frontend/src/        React + Vite + Tailwind（PDF 阅读器 + 条款分析联动）
```

## 测试

```bash
cd backend && python -m pytest -q
```

## 红线（必读）

- 输出一律是**风险提示 / 条款建议**，不是法律意见，不冒充律师。
- 不承诺"合同没问题"；最终决策由用户负责（ToS 已写明）。
- 合同涉隐私：公开分享功能默认关闭。

## 部署

详见 `DEPLOYMENT.md`（Render Blueprint / Docker Compose / 自托管三方案），Render 蓝图见 `render.yaml`。
