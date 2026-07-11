// =============================================================================
// Public read-only share view — minimal MVP.
//
// Renders the same contract review payload the private result page shows,
// but without any "rerun / delete / ask" affordances, no auth, and with
// the original contract text deliberately hidden.
// =============================================================================

import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import {
  AlertTriangle,
  FileText,
  Loader2,
  Lock,
} from "lucide-react";
import {
  ClauseAnalysis,
  ContractAnalysisResult,
  ContractOverview,
  FigureMeta,
  MissingClause,
  RiskSeverity,
  SharedTask,
  fetchSharedTask,
} from "../lib/api";
import { cls, errMsg, formatDate } from "../lib/utils";

const SEVERITY_STYLE: Record<RiskSeverity, string> = {
  高: "bg-rose-50 text-rose-700 border-rose-200",
  中: "bg-amber-50 text-amber-700 border-amber-200",
  低: "bg-sky-50 text-sky-700 border-sky-200",
  无: "bg-slate-50 text-slate-500 border-slate-200",
};

export default function Share() {
  const { token = "" } = useParams();
  const [task, setTask] = useState<SharedTask | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetchSharedTask(token)
      .then((d) => {
        if (!cancelled) setTask(d);
      })
      .catch((e) => {
        if (!cancelled) setError(errMsg(e));
      });
    return () => {
      cancelled = true;
    };
  }, [token]);

  if (error) {
    return (
      <div className="max-w-3xl mx-auto px-6 py-16 text-center">
        <AlertTriangle size={32} className="mx-auto text-rose-500 mb-3" />
        <div className="text-[15px] text-slate-800 font-semibold">
          无法打开分享
        </div>
        <div className="text-[13px] text-slate-500 mt-1.5">{error}</div>
      </div>
    );
  }
  if (!task) {
    return (
      <div className="max-w-3xl mx-auto px-6 py-16 text-center text-slate-500 text-sm">
        <Loader2 size={14} className="animate-spin text-brand-500 inline mr-2" />
        加载分享内容…
      </div>
    );
  }

  const contract: ContractAnalysisResult = task.result_contract || {};
  const overview = contract.overview || {};
  const clauses = contract.clauses || [];
  const missing = contract.missing_clauses || [];
  const figures: FigureMeta[] = task.result_figures || [];

  return (
    <div className="max-w-4xl mx-auto px-6 py-6 space-y-5">
      <div className="border-b border-slate-200 pb-4">
        <div className="text-[11px] uppercase tracking-wider text-slate-400 flex items-center gap-1.5 mb-2">
          <Lock size={11} /> 公开分享 · 只读
        </div>
        <h1 className="text-[20px] font-semibold text-slate-900 flex items-center gap-2">
          <FileText size={17} className="text-brand-600" />
          {task.filename}
        </h1>
        <div className="mt-1.5 text-[11.5px] text-slate-400 flex items-center gap-2 flex-wrap font-mono">
          <span>{task.id.slice(0, 12)}</span>
          <span>·</span>
          <span>{formatDate(task.created_at)}</span>
          {task.contract_type && (
            <>
              <span>·</span>
              <span className="text-brand-600">{task.contract_type}</span>
            </>
          )}
        </div>
      </div>

      <OverviewCard overview={overview} />

      {figures.length > 0 && (
        <div className="bg-white border border-slate-200 rounded-lg p-4 text-[12.5px] text-slate-500 italic">
          原始合同含 {figures.length} 张附件图片；为保护隐私，分享视图不展示。
        </div>
      )}

      <ClausesSection clauses={clauses} />
      <MissingSection missing={missing} />
      <SummaryCard summary={contract.summary || ""} />

      <div className="text-[11.5px] text-slate-400 text-center pt-4 border-t border-slate-100">
        本页面由「验合同」生成 · 仅供参考，不构成法律意见
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Sub-components — kept local; shared with Result.tsx via copy-paste rather
// than a fragile extraction since the MVPs are tiny.
// ---------------------------------------------------------------------------

function OverviewCard({ overview }: { overview: ContractOverview }) {
  const hasAny =
    overview.contract_type ||
    overview.tldr ||
    overview.parties?.length ||
    overview.contract_value ||
    overview.contract_period;
  if (!hasAny) {
    return (
      <div className="bg-white border border-slate-200 rounded-lg p-5 text-[13px] text-slate-400 italic">
        合同概览不可用。
      </div>
    );
  }
  const metricItems: { label: string; value: string }[] = [];
  if (overview.contract_value)
    metricItems.push({ label: "标的", value: overview.contract_value });
  if (overview.contract_period)
    metricItems.push({ label: "期限", value: overview.contract_period });
  if (overview.jurisdiction)
    metricItems.push({ label: "管辖", value: overview.jurisdiction });
  if (overview.signing_date)
    metricItems.push({ label: "签订日期", value: overview.signing_date });

  return (
    <section className="bg-white border border-slate-200 rounded-lg shadow-card p-5 space-y-4">
      <div className="flex items-baseline justify-between gap-3 flex-wrap">
        <div className="text-[15px] font-semibold text-slate-900">合同概览</div>
        {overview.overall_fairness && (
          <div className="text-[12px] text-slate-500">
            总体公平度：
            <span className="text-slate-800 font-medium">
              {overview.overall_fairness}
            </span>
          </div>
        )}
      </div>

      {overview.tldr && (
        <p className="text-[14px] text-slate-800 leading-7 border-l-4 border-brand-300 pl-3 italic">
          {overview.tldr}
        </p>
      )}

      {overview.parties && overview.parties.length > 0 && (
        <div>
          <div className="text-[12px] uppercase tracking-wider text-slate-400 mb-1.5">
            当事人
          </div>
          <ul className="space-y-1 text-[13.5px]">
            {overview.parties.map((p, i) => (
              <li key={i} className="flex items-baseline gap-2">
                <span className="text-slate-500 min-w-[64px]">{p.role || "—"}</span>
                <span className="text-slate-900 font-medium">{p.name || "—"}</span>
                {p.nature && (
                  <span className="text-[11.5px] text-slate-400">· {p.nature}</span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {metricItems.length > 0 && (
        <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
          {metricItems.map((m, i) => (
            <div key={i} className="text-[13px]">
              <div className="text-[11px] uppercase tracking-wider text-slate-400">
                {m.label}
              </div>
              <div className="text-slate-900 mt-0.5">{m.value}</div>
            </div>
          ))}
        </div>
      )}

      <RiskCounts task={overview} />
    </section>
  );
}

function RiskCounts({ task }: { task: ContractOverview }) {
  const high = task.risk_count_high ?? 0;
  const med = task.risk_count_medium ?? 0;
  const miss = task.missing_count ?? 0;
  if (!high && !med && !miss) return null;
  return (
    <div className="flex items-center gap-2 flex-wrap pt-2 border-t border-slate-100 text-[12px]">
      {high > 0 && (
        <span className="inline-flex items-center gap-1 bg-rose-50 text-rose-700 border border-rose-200 rounded px-2 py-0.5">
          高风险 {high} 条
        </span>
      )}
      {med > 0 && (
        <span className="inline-flex items-center gap-1 bg-amber-50 text-amber-700 border border-amber-200 rounded px-2 py-0.5">
          中风险 {med} 条
        </span>
      )}
      {miss > 0 && (
        <span className="inline-flex items-center gap-1 bg-sky-50 text-sky-700 border border-sky-200 rounded px-2 py-0.5">
          缺失 {miss} 条
        </span>
      )}
    </div>
  );
}

function ClausesSection({ clauses }: { clauses: ClauseAnalysis[] }) {
  if (clauses.length === 0) return null;
  return (
    <section className="bg-white border border-slate-200 rounded-lg shadow-card overflow-hidden">
      <div className="px-5 py-3 border-b border-slate-200 flex items-baseline justify-between">
        <div className="text-[15px] font-semibold text-slate-900">逐条分析</div>
        <div className="text-[12px] text-slate-500">{clauses.length} 条</div>
      </div>
      <ul className="divide-y divide-slate-100">
        {clauses.map((c, i) => {
          const severity: RiskSeverity = (c.severity as RiskSeverity) || "无";
          return (
            <li key={i} className="px-5 py-4 space-y-2.5">
              <div className="flex items-baseline justify-between gap-3 flex-wrap">
                <div className="text-[14px] font-semibold text-slate-900">
                  {c.clause_number || "条款"}
                  {c.clause_title && (
                    <span className="text-slate-500 font-normal ml-1.5">
                      · {c.clause_title}
                    </span>
                  )}
                </div>
                {severity !== "无" && (
                  <span
                    className={cls(
                      "text-[11px] px-1.5 py-0.5 rounded border font-medium",
                      SEVERITY_STYLE[severity],
                    )}
                  >
                    {severity}风险
                  </span>
                )}
              </div>
              {c.original_text && (
                <blockquote className="text-[12.5px] text-slate-500 italic border-l-2 border-slate-200 pl-2.5 whitespace-pre-wrap">
                  {c.original_text}
                </blockquote>
              )}
              {c.explanation && (
                <p className="text-[13.5px] text-slate-800 leading-7 whitespace-pre-wrap">
                  {c.explanation}
                </p>
              )}
              {c.suggested_revision && (
                <pre className="font-sans whitespace-pre-wrap text-[12.5px] text-slate-700 bg-emerald-50/40 border border-emerald-100 rounded p-2.5 leading-6">
                  {c.suggested_revision}
                </pre>
              )}
              {c.legal_basis && (
                <div className="text-[12px] text-slate-500">
                  法律依据：
                  <span className="text-slate-700">{c.legal_basis}</span>
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function MissingSection({ missing }: { missing: MissingClause[] }) {
  if (missing.length === 0) return null;
  return (
    <section className="bg-white border border-slate-200 rounded-lg shadow-card overflow-hidden">
      <div className="px-5 py-3 border-b border-slate-200 flex items-baseline justify-between">
        <div className="text-[15px] font-semibold text-slate-900">缺失条款</div>
        <div className="text-[12px] text-slate-500">{missing.length} 条</div>
      </div>
      <ul className="divide-y divide-slate-100">
        {missing.map((m, i) => {
          const severity: RiskSeverity = (m.severity as RiskSeverity) || "中";
          return (
            <li key={i} className="px-5 py-4 space-y-2">
              <div className="flex items-baseline justify-between gap-3 flex-wrap">
                <div className="text-[14px] font-semibold text-slate-900">
                  {m.clause_name || "（未命名）"}
                </div>
                <span
                  className={cls(
                    "text-[11px] px-1.5 py-0.5 rounded border font-medium",
                    SEVERITY_STYLE[severity],
                  )}
                >
                  {severity}
                </span>
              </div>
              {m.why_needed && (
                <p className="text-[13.5px] text-slate-700 leading-6">{m.why_needed}</p>
              )}
              {m.suggested_text && (
                <pre className="font-sans whitespace-pre-wrap text-[12.5px] text-slate-700 bg-sky-50/40 border border-sky-100 rounded p-2.5 leading-6">
                  {m.suggested_text}
                </pre>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function SummaryCard({ summary }: { summary: string }) {
  if (!summary.trim()) return null;
  return (
    <section className="bg-white border border-slate-200 rounded-lg shadow-card p-5">
      <div className="text-[15px] font-semibold text-slate-900 mb-2">总结建议</div>
      <p className="text-[14px] text-slate-800 leading-7 whitespace-pre-wrap">
        {summary}
      </p>
    </section>
  );
}
