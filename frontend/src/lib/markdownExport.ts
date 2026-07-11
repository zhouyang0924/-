// =============================================================================
// Markdown export for a finished contract-review task.
//
// Used by the "下载 Markdown" button on the result page so users can take
// the analysis offline (paste into Notion / WeChat / email / whatever).
// =============================================================================

import {
  ClauseAnalysis,
  ContractAnalysisResult,
  ContractOverview,
  MissingClause,
  TaskDetail,
} from "./api";

function v(s: unknown): string {
  if (s == null) return "";
  if (Array.isArray(s)) return s.join(" / ");
  return String(s);
}

function bullet(items: string[]): string {
  return items.filter(Boolean).map((s) => `- ${s}`).join("\n");
}

function overviewMd(o: ContractOverview | undefined): string {
  if (!o) return "";
  const lines: string[] = ["## 合同概览"];
  if (o.contract_type) lines.push(`**类型**: ${o.contract_type}`);
  if (o.contract_value) lines.push(`**标的**: ${o.contract_value}`);
  if (o.contract_period) lines.push(`**期限**: ${o.contract_period}`);
  if (o.governing_law) lines.push(`**适用法律**: ${o.governing_law}`);
  if (o.jurisdiction) lines.push(`**管辖**: ${o.jurisdiction}`);
  if (o.signing_date) lines.push(`**签订日期**: ${o.signing_date}`);
  if (o.effective_date) lines.push(`**生效日期**: ${o.effective_date}`);

  if (o.parties && o.parties.length > 0) {
    lines.push("", "**当事人**:");
    for (const p of o.parties) {
      const label = [p.role, p.name, p.nature].filter(Boolean).join(" · ");
      lines.push(`- ${label}${p.is_user ? "（我）" : ""}`);
    }
  }

  if (o.tldr) lines.push("", `> ${o.tldr}`);

  const stats: string[] = [];
  if (o.overall_fairness) stats.push(`**总体公平度**: ${o.overall_fairness}`);
  if (typeof o.risk_count_high === "number" && o.risk_count_high > 0)
    stats.push(`高风险 ${o.risk_count_high} 条`);
  if (typeof o.risk_count_medium === "number" && o.risk_count_medium > 0)
    stats.push(`中风险 ${o.risk_count_medium} 条`);
  if (typeof o.missing_count === "number" && o.missing_count > 0)
    stats.push(`缺失 ${o.missing_count} 条`);
  if (stats.length > 0) lines.push("", stats.join(" · "));

  return lines.join("\n");
}

function clausesMd(clauses: ClauseAnalysis[] | undefined): string {
  if (!clauses || clauses.length === 0) return "";
  const lines: string[] = ["## 逐条分析"];
  for (const c of clauses) {
    const head = [c.clause_number, c.clause_title].filter(Boolean).join(" · ");
    const sev = c.severity && c.severity !== "无" ? ` [${c.severity}风险]` : "";
    lines.push("", `### ${head || "条款"}${sev}`);
    if (c.issue_type && c.issue_type !== "无问题")
      lines.push(`**类型**: ${c.issue_type}`);
    if (c.original_text)
      lines.push("", "> " + c.original_text.replace(/\n/g, "\n> "));
    if (c.explanation) lines.push("", c.explanation);
    if (c.suggested_revision)
      lines.push("", "**建议改写**:", "```", c.suggested_revision, "```");
    if (c.legal_basis) lines.push(`**法律依据**: ${c.legal_basis}`);
  }
  return lines.join("\n");
}

function missingMd(missing: MissingClause[] | undefined): string {
  if (!missing || missing.length === 0) return "";
  const lines: string[] = ["## 缺失条款"];
  for (const m of missing) {
    const sev = m.severity && m.severity !== "无" ? ` [${m.severity}]` : "";
    lines.push("", `### ${m.clause_name || "（未命名）"}${sev}`);
    if (m.why_needed) lines.push(m.why_needed);
    if (m.suggested_text)
      lines.push("", "**建议补充**:", "```", m.suggested_text, "```");
  }
  return lines.join("\n");
}

function summaryMd(summary: string | undefined): string {
  if (!summary || !summary.trim()) return "";
  return ["## 总结建议", "", summary.trim()].join("\n");
}

/** Build the full export Markdown for a finished contract review task. */
export function buildFullMarkdown(task: TaskDetail): string {
  const contract: ContractAnalysisResult = task.result_contract || {};
  const blocks: string[] = [];

  blocks.push(`# ${task.filename}`);
  const meta: string[] = [`任务 ID: \`${task.id}\``];
  if (task.contract_type) meta.push(`类型: ${task.contract_type}`);
  if (task.created_at) meta.push(`分析时间: ${task.created_at}`);
  blocks.push(meta.join(" · "));

  blocks.push(overviewMd(contract.overview));
  blocks.push(clausesMd(contract.clauses));
  blocks.push(missingMd(contract.missing_clauses));
  blocks.push(summaryMd(contract.summary));

  // Filter empty sections + collapse to a single Markdown doc.
  return blocks
    .map((b) => b.trim())
    .filter(Boolean)
    .join("\n\n")
    .concat("\n");
}

// Re-export the unused `v` helper so a future "copy single clause" button
// can share the same null-safe stringifier without duplicating the logic.
export { v as stringify };
