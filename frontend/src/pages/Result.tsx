// =============================================================================
// Contract review result page — MVP.
//
// This is intentionally a thin shell over the streaming pipeline:
//   - top status / progress bar
//   - overview card (parties, period, value, fairness, risk counts)
//   - clause-by-clause analysis with severity chips
//   - missing-clause list
//   - synthesised summary
//   - Q&A panel
//   - download Markdown / share / rerun buttons
//
// Polished UI components (sticky chapter nav, side-by-side PDF reader,
// risk donut, etc.) are deliberately left for the next iteration — getting
// the new domain wired up end-to-end matters more than visual flourish.
// =============================================================================

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  AlertCircle,
  AlertTriangle,
  BookOpen,
  CheckCircle2,
  Copy,
  Download,
  ExternalLink,
  FileSearch,
  Gauge,
  Image as ImageIcon,
  Link as LinkIcon,
  Loader2,
  PanelRightClose,
  RefreshCw,
  Share2,
  Trash2,
  XCircle,
} from "lucide-react";
import Markdown from "../components/Markdown";
import AskPanel from "../components/result/AskPanel";
import ErrorBoundary from "../components/result/ErrorBoundary";
import FigureLightbox from "../components/result/FigureLightbox";
import PdfReaderView from "../components/result/PdfReaderView";
import {
  ClauseAnalysis,
  ContractAnalysisResult,
  ContractOverview,
  FigureMeta,
  MissingClause,
  RerunStage,
  RiskSeverity,
  StreamSnapshot,
  TaskDetail,
  cancelTask,
  createShare,
  deleteTask,
  downloadTaskReport,
  figureUrl,
  getTask,
  rerunTask,
  revokeShare,
  setTaskPerspective,
  streamTask,
  taskFileUrl,
} from "../lib/api";
import { buildFullMarkdown } from "../lib/markdownExport";
import { cls, downloadText, errMsg, formatDate } from "../lib/utils";

type StageStatus = "idle" | "running" | "done" | "error";

const STATUS_LABEL: Record<string, { label: string; classes: string }> = {
  pending: { label: "待处理", classes: "bg-slate-100 text-slate-600 border-slate-200" },
  processing: { label: "分析中", classes: "bg-brand-50 text-brand-700 border-brand-200" },
  done: { label: "已完成", classes: "bg-emerald-50 text-emerald-700 border-emerald-200" },
  failed: { label: "失败", classes: "bg-rose-50 text-rose-700 border-rose-200" },
  cancelled: { label: "已取消", classes: "bg-amber-50 text-amber-700 border-amber-200" },
};

const SEVERITY_STYLE: Record<RiskSeverity, string> = {
  高: "bg-rose-50 text-rose-700 border-rose-200",
  中: "bg-amber-50 text-amber-700 border-amber-200",
  低: "bg-sky-50 text-sky-700 border-sky-200",
  无: "bg-slate-50 text-slate-500 border-slate-200",
};

export default function Result() {
  const { id = "" } = useParams();
  const [task, setTask] = useState<TaskDetail | null>(null);
  const [stageStatus, setStageStatus] = useState<Record<string, StageStatus>>({
    figures: "idle",
    contract_review: "idle",
    figures_analysis: "idle",
  });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<"rerun" | "cancel" | "share" | "delete" | null>(null);
  const [shareToken, setShareToken] = useState<string | null>(null);
  const [lightboxIdx, setLightboxIdx] = useState<number | null>(null);
  // Index of the party whose "我是这一方" button is currently in flight to
  // the backend. ``null`` = no click pending. Used to render a spinner so
  // the user gets immediate feedback (the PATCH round-trip can take 100-300
  // ms and previously left the button looking dead).
  const [pickingIdx, setPickingIdx] = useState<number | null>(null);
  // Bumped every time we want to tear down + re-subscribe the SSE
  // stream. The backend closes the stream as soon as the task hits a
  // terminal state (done / failed / cancelled), so a follow-up rerun
  // would otherwise leave the UI without any live updates until refresh.
  const [streamGen, setStreamGen] = useState(0);
  // Side-by-side original-document panel. ``viewerOpen`` toggles the
  // two-column layout; ``viewerQuery`` + ``viewerNonce`` are the
  // contract for ``PdfReaderView``'s free-form search — bumping the
  // nonce retriggers the highlight even when the same snippet is
  // re-clicked. ``PlainTextViewer`` consumes the same pair.
  const [viewerOpen, setViewerOpen] = useState(false);
  const [viewerQuery, setViewerQuery] = useState<string | null>(null);
  const [viewerNonce, setViewerNonce] = useState(0);
  const [viewerHit, setViewerHit] = useState<{ ok: boolean; q: string } | null>(
    null,
  );

  // --- Initial load ---------------------------------------------------------

  useEffect(() => {
    let cancelled = false;
    getTask(id)
      .then((t) => {
        if (cancelled) return;
        setTask(t);
        // Hydrate stage-status flags from the persisted result so a
        // refresh on a "done" task doesn't show empty progress bars.
        const status: Record<string, StageStatus> = {
          figures: t.result_figures?.length ? "done" : "idle",
          contract_review:
            t.result_contract && Object.keys(t.result_contract).length > 0
              ? "done"
              : "idle",
          figures_analysis: t.result_figures?.some((f) => f.analysis)
            ? "done"
            : "idle",
        };
        setStageStatus(status);
      })
      .catch((e) => !cancelled && setError(errMsg(e)));
    return () => {
      cancelled = true;
    };
  }, [id]);

  // --- SSE stream -----------------------------------------------------------

  useEffect(() => {
    if (!id) return;
    const close = streamTask(id, {
      onSnapshot: (snap: StreamSnapshot) => {
        setTask((prev) => {
          if (!prev) return prev;
          const next = { ...prev };
          if (snap.status) next.status = snap.status as TaskDetail["status"];
          if (snap.result_contract)
            next.result_contract = snap.result_contract as ContractAnalysisResult;
          if (snap.result_figures)
            next.result_figures = snap.result_figures as FigureMeta[];
          if (typeof snap.error_msg === "string") next.error_msg = snap.error_msg;
          return next;
        });
      },
      onStageStart: (stage) => {
        setStageStatus((s) => ({ ...s, [stage]: "running" }));
      },
      onStageDone: (stage, data) => {
        setStageStatus((s) => ({ ...s, [stage]: "done" }));
        if (stage === "figures" && Array.isArray(data)) {
          setTask((prev) =>
            prev ? { ...prev, result_figures: data as FigureMeta[] } : prev,
          );
        } else if (stage === "figures_analysis" && Array.isArray(data)) {
          setTask((prev) =>
            prev ? { ...prev, result_figures: data as FigureMeta[] } : prev,
          );
        } else if (stage === "contract_review" && data && typeof data === "object") {
          setTask((prev) =>
            prev
              ? { ...prev, result_contract: data as ContractAnalysisResult }
              : prev,
          );
        }
      },
      onStageError: (stage, message) => {
        setStageStatus((s) => ({ ...s, [stage]: "error" }));
        setError(`阶段 ${stage} 失败: ${message}`);
      },
      onContractOverviewDone: (data) => {
        setTask((prev) => {
          if (!prev) return prev;
          const merged: ContractAnalysisResult = {
            ...(prev.result_contract || {}),
            overview: data,
          };
          return { ...prev, result_contract: merged };
        });
      },
      onContractClauseDone: (clause) => {
        setTask((prev) => {
          if (!prev) return prev;
          const merged: ContractAnalysisResult = {
            ...(prev.result_contract || {}),
            clauses: [...(prev.result_contract?.clauses || []), clause],
          };
          return { ...prev, result_contract: merged };
        });
      },
      onContractSummaryDone: ({ summary }) => {
        setTask((prev) => {
          if (!prev) return prev;
          const merged: ContractAnalysisResult = {
            ...(prev.result_contract || {}),
            summary,
          };
          return { ...prev, result_contract: merged };
        });
      },
      onDone: () => {
        setTask((prev) => (prev ? { ...prev, status: "done" } : prev));
      },
      onFailed: (message) => {
        setTask((prev) =>
          prev
            ? { ...prev, status: "failed", error_msg: message || prev.error_msg }
            : prev,
        );
      },
    });
    return close;
  }, [id, streamGen]);

  // --- Derived --------------------------------------------------------------

  const contract: ContractAnalysisResult = task?.result_contract || {};
  const overview = contract.overview || {};
  const clauses = contract.clauses || [];
  const missing = contract.missing_clauses || [];
  const figures = task?.result_figures || [];
  const isProcessing =
    task?.status === "processing" || task?.status === "pending";

  // --- Actions --------------------------------------------------------------

  const handleRerun = useCallback(
    async (stages?: RerunStage[]) => {
      if (!id) return;
      setBusy("rerun");
      setError(null);
      try {
        await rerunTask(id, { stages });
        setTask((prev) => (prev ? { ...prev, status: "pending" } : prev));
        if (!stages || stages.includes("contract_review")) {
          setStageStatus((s) => ({ ...s, contract_review: "running" }));
        }
        if (!stages || stages.includes("figures")) {
          setStageStatus((s) => ({ ...s, figures: "running" }));
        }
        // The SSE stream was almost certainly already closed by the
        // backend (we just rerun against a terminal task); without
        // resubscribing the new pipeline's events would land in /dev/null
        // and the UI would freeze at "running" until manual refresh.
        setStreamGen((g) => g + 1);
      } catch (e) {
        setError(errMsg(e));
      } finally {
        setBusy(null);
      }
    },
    [id],
  );

  const handleCancel = useCallback(async () => {
    if (!id) return;
    setBusy("cancel");
    try {
      await cancelTask(id);
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(null);
    }
  }, [id]);

  const handleDelete = useCallback(async () => {
    if (!id) return;
    if (!confirm("删除这份合同审查任务？此操作不可撤销。")) return;
    setBusy("delete");
    try {
      await deleteTask(id);
      window.location.href = "/history";
    } catch (e) {
      setError(errMsg(e));
      setBusy(null);
    }
  }, [id]);

  const handleShare = useCallback(async () => {
    if (!id) return;
    setBusy("share");
    try {
      const info = shareToken
        ? await revokeShare(id)
        : await createShare(id);
      setShareToken(info.share_token);
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(null);
    }
  }, [id, shareToken]);

  // Tracks which download is currently in flight. ``"md"`` is essentially
  // instant (client-side), but ``docx`` / ``pdf`` round-trip the backend
  // and can take 100-500 ms; we surface a spinner on the active button so
  // the user knows the click registered.
  const [downloading, setDownloading] = useState<"md" | "docx" | "pdf" | null>(
    null,
  );

  const handleDownload = useCallback(
    async (fmt: "md" | "docx" | "pdf") => {
      if (!task) return;
      setError(null);
      setDownloading(fmt);
      try {
        if (fmt === "md") {
          // Markdown is built client-side from the already-loaded task
          // (no extra API hit, free for the user).
          const md = buildFullMarkdown(task);
          const safe = (task.filename || task.id).replace(/[/\\?%*:|"<>]/g, "_");
          downloadText(`${safe}.md`, md);
        } else {
          await downloadTaskReport(task.id, fmt, task.filename);
        }
      } catch (e) {
        setError(errMsg(e) || `导出 ${fmt.toUpperCase()} 失败`);
      } finally {
        setDownloading(null);
      }
    },
    [task],
  );

  const handleCopyShareLink = useCallback(() => {
    if (!shareToken) return;
    const url = `${window.location.origin}/share/${shareToken}`;
    navigator.clipboard.writeText(url).catch(() => {});
  }, [shareToken]);

  // Jump to a specific contract snippet inside the side viewer. Used by
  // the "跳到原文" button on every clause / missing-clause card. We
  // intentionally trim the snippet to the first ~80 chars (LLM-quoted
  // ``original_text`` may include "……" suffix that breaks fuzzy match)
  // and bump the nonce so re-clicking the same finding still re-scrolls.
  const handleJumpToOriginal = useCallback((snippet: string) => {
    if (!snippet) return;
    // Strip the truncation marker the prompt asks the LLM to use, plus
    // any trailing whitespace; then take a leading window large enough
    // to be unique but small enough that minor LLM paraphrasing of the
    // tail doesn't kill the match.
    let probe = snippet.replace(/[…\.]{2,}\s*$/u, "").trim();
    if (probe.length > 80) probe = probe.slice(0, 80);
    setViewerQuery(probe);
    setViewerNonce((n) => n + 1);
    setViewerHit(null);
    setViewerOpen(true);
  }, []);

  // Toggling "I am this party" — clicking the same party twice clears
  // the choice. Optimistically updates so the chip lights up immediately;
  // the new analysis only kicks in when the user explicitly reruns.
  const handlePickParty = useCallback(
    async (idx: number) => {
      if (!id || !task) return;
      const currentParties = task.result_contract?.overview?.parties || [];
      const alreadyChosen = currentParties[idx]?.is_user;
      const nextIndex = alreadyChosen ? null : idx;
      setError(null);
      setPickingIdx(idx);
      try {
        const updated = await setTaskPerspective(id, nextIndex);
        setTask(updated);
      } catch (e) {
        setError(errMsg(e));
      } finally {
        setPickingIdx(null);
      }
    },
    [id, task],
  );

  // --- Render ---------------------------------------------------------------

  if (!task) {
    return (
      <div className="max-w-4xl mx-auto p-12 text-center text-slate-500 text-sm">
        {error ? (
          <span className="text-rose-600">{error}</span>
        ) : (
          <span className="inline-flex items-center gap-2">
            <Loader2 size={14} className="animate-spin text-brand-500" />
            加载任务…
          </span>
        )}
      </div>
    );
  }

  const st = STATUS_LABEL[task.status] ?? STATUS_LABEL.pending;

  return (
    <ErrorBoundary>
      <div
        className={cls(
          "mx-auto px-4 lg:px-6 py-6 space-y-5",
          // Widen the container when the side viewer is open so the
          // analysis column doesn't get squeezed below readable width.
          viewerOpen ? "max-w-[1500px]" : "max-w-5xl",
        )}
      >
        {/* Header */}
        <div className="flex items-start justify-between gap-4 flex-wrap">
          <div className="min-w-0">
            <h1 className="text-[20px] font-semibold text-slate-900 truncate max-w-[640px]">
              {task.filename}
            </h1>
            <div className="mt-1.5 text-[11.5px] text-slate-400 flex items-center gap-2 flex-wrap font-mono">
              <span>{task.id.slice(0, 12)}</span>
              <span>·</span>
              <span>{formatDate(task.created_at)}</span>
              <span>·</span>
              <span className="uppercase">{task.file_type}</span>
              {overview.contract_type && (
                <>
                  <span>·</span>
                  <span className="text-brand-600">{overview.contract_type}</span>
                </>
              )}
            </div>
          </div>

          <div className="flex items-center gap-2 flex-wrap">
            <span
              className={cls(
                "text-[11.5px] px-2 py-1 rounded-full border font-medium inline-flex items-center gap-1",
                st.classes,
              )}
            >
              {task.status === "processing" && (
                <Loader2 size={11} className="animate-spin" />
              )}
              {task.status === "done" && <CheckCircle2 size={11} />}
              {task.status === "failed" && <XCircle size={11} />}
              {st.label}
            </span>
            {isProcessing ? (
              <button
                onClick={handleCancel}
                disabled={busy === "cancel"}
                className="inline-flex items-center gap-1 px-2.5 py-1.5 text-[12px] rounded-md border border-slate-300 bg-white text-slate-600 hover:border-rose-400 hover:text-rose-600 disabled:opacity-50 transition-colors"
              >
                {busy === "cancel" && <Loader2 size={11} className="animate-spin" />}
                取消
              </button>
            ) : (
              <button
                onClick={() => handleRerun()}
                disabled={busy === "rerun"}
                className="inline-flex items-center gap-1 px-2.5 py-1.5 text-[12px] rounded-md border border-slate-300 bg-white text-slate-600 hover:border-brand-400 hover:text-brand-700 disabled:opacity-50 transition-colors"
              >
                {busy === "rerun" ? (
                  <Loader2 size={11} className="animate-spin" />
                ) : (
                  <RefreshCw size={11} />
                )}
                重新分析
              </button>
            )}
            {/* Download split-button: PDF (read-only client deliverable),
                DOCX (editable for redlining), MD (offline-friendly /
                Notion / WeChat). All three use the same handler with a
                shared in-flight spinner so users get feedback during
                the 100-500ms backend render. */}
            <div
              role="group"
              className="inline-flex items-stretch rounded-md border border-slate-300 bg-white text-[12px] overflow-hidden shadow-sm"
              aria-label="下载报告"
            >
              {(["pdf", "docx", "md"] as const).map((fmt, i) => (
                <button
                  key={fmt}
                  onClick={() => handleDownload(fmt)}
                  disabled={task.status !== "done" || downloading !== null}
                  className={cls(
                    "inline-flex items-center gap-1 px-2.5 py-1.5 text-slate-600 hover:bg-slate-50 hover:text-brand-700 disabled:opacity-50 disabled:cursor-not-allowed transition-colors",
                    i > 0 && "border-l border-slate-200",
                  )}
                  title={
                    fmt === "pdf"
                      ? "下载 PDF 报告（只读）"
                      : fmt === "docx"
                      ? "下载 Word 报告（可编辑 / 律师交付物）"
                      : "下载 Markdown 报告（纯文本）"
                  }
                >
                  {downloading === fmt ? (
                    <Loader2 size={11} className="animate-spin" />
                  ) : (
                    <Download size={11} />
                  )}
                  {fmt === "md" ? "MD" : fmt.toUpperCase()}
                </button>
              ))}
            </div>
            <button
              onClick={handleShare}
              disabled={busy === "share" || task.status !== "done"}
              className={cls(
                "inline-flex items-center gap-1 px-2.5 py-1.5 text-[12px] rounded-md border bg-white transition-colors disabled:opacity-50",
                shareToken
                  ? "border-emerald-300 text-emerald-700 hover:border-emerald-400"
                  : "border-slate-300 text-slate-600 hover:border-brand-400 hover:text-brand-700",
              )}
            >
              {busy === "share" ? (
                <Loader2 size={11} className="animate-spin" />
              ) : (
                <Share2 size={11} />
              )}
              {shareToken ? "取消分享" : "生成分享链接"}
            </button>
            <button
              onClick={() => setViewerOpen((v) => !v)}
              className={cls(
                "inline-flex items-center gap-1 px-2.5 py-1.5 text-[12px] rounded-md border bg-white transition-colors",
                viewerOpen
                  ? "border-brand-300 text-brand-700 hover:border-brand-500"
                  : "border-slate-300 text-slate-600 hover:border-brand-400 hover:text-brand-700",
              )}
              title={viewerOpen ? "关闭原文侧栏" : "打开原文侧栏，逐条对照"}
            >
              {viewerOpen ? <PanelRightClose size={11} /> : <BookOpen size={11} />}
              {viewerOpen ? "收起原文" : "对照原文"}
            </button>
            <a
              href={taskFileUrl(task.id)}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 px-2.5 py-1.5 text-[12px] rounded-md border border-slate-300 bg-white text-slate-600 hover:border-brand-400 hover:text-brand-700 transition-colors"
              title="查看原始合同文件"
            >
              <ExternalLink size={11} />
              原文件
            </a>
            <button
              onClick={handleDelete}
              disabled={busy === "delete"}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 text-[12px] rounded-md border border-slate-300 bg-white text-slate-500 hover:border-rose-400 hover:text-rose-600 disabled:opacity-50 transition-colors"
            >
              {busy === "delete" ? (
                <Loader2 size={11} className="animate-spin" />
              ) : (
                <Trash2 size={11} />
              )}
              删除
            </button>
          </div>
        </div>

        {/* Two-column layout when the original-doc side viewer is open.
            Sticky 460-px viewer on the left + analysis column on the right.
            On small screens (<lg) the aside is hidden and we fall back to
            the single-column flow so the analysis stays readable. */}
        <div
          className={cls(
            viewerOpen
              ? "lg:grid lg:grid-cols-[minmax(0,460px)_minmax(0,1fr)] lg:gap-5 lg:items-start"
              : "",
          )}
        >
          {viewerOpen && task && (
            <aside className="hidden lg:flex lg:flex-col lg:sticky lg:top-3 lg:self-start lg:h-[calc(100vh-1.5rem)] rounded-lg border border-slate-200 bg-white overflow-hidden">
              <OriginalDocViewer
                task={task}
                searchQuery={viewerQuery}
                searchNonce={viewerNonce}
                onHit={(ok, q) => setViewerHit({ ok, q })}
                hitInfo={viewerHit}
                onClose={() => setViewerOpen(false)}
              />
            </aside>
          )}

          <div className="space-y-5 min-w-0">

        {/* Share link banner */}
        {shareToken && (
          <div className="px-3 py-2 rounded-md bg-emerald-50 border border-emerald-200 text-[12.5px] text-emerald-700 flex items-center gap-2 flex-wrap">
            <LinkIcon size={13} />
            <span>分享链接已生成：</span>
            <code className="font-mono text-[11.5px] bg-white border border-emerald-200 rounded px-2 py-0.5 truncate max-w-[420px]">
              {`${window.location.origin}/share/${shareToken}`}
            </code>
            <button
              onClick={handleCopyShareLink}
              className="inline-flex items-center gap-1 text-emerald-700 hover:underline"
            >
              <Copy size={11} /> 复制
            </button>
          </div>
        )}

        {/* Stage progress / errors */}
        <StageProgress status={stageStatus} processing={isProcessing} />
        {error && (
          <div className="px-3 py-2 rounded-md bg-rose-50 border border-rose-200 text-[12.5px] text-rose-700 flex items-center gap-2">
            <AlertCircle size={13} /> {error}
          </div>
        )}
        {task.status === "failed" && task.error_msg && (
          <div className="px-3 py-2 rounded-md bg-rose-50 border border-rose-200 text-[12.5px] text-rose-700">
            <div className="font-semibold mb-1 flex items-center gap-1.5">
              <XCircle size={13} /> 分析失败
            </div>
            <div className="font-mono text-[11.5px]">{task.error_msg}</div>
          </div>
        )}

        {/* Overview */}
        <OverviewCard
          overview={overview}
          onPickParty={handlePickParty}
          onRerunForPerspective={() => handleRerun(["contract_review"])}
          rerunning={busy === "rerun"}
          processing={isProcessing}
          pickingIdx={pickingIdx}
        />

        {/* Figures */}
        {figures.length > 0 && (
          <FiguresSection
            figures={figures}
            taskId={task.id}
            onOpen={setLightboxIdx}
          />
        )}

        {/* Clauses */}
        <ClausesSection
          clauses={clauses}
          processing={isProcessing}
          onJumpToOriginal={handleJumpToOriginal}
        />

        {/* Missing clauses */}
        <MissingSection missing={missing} />

        {/* Summary */}
        <SummaryCard summary={contract.summary || ""} />

        {/* Token / timing telemetry */}
        <UsageFooter progress={task.progress} />

        {/* Ask */}
        <AskPanel taskId={task.id} />

          </div>
          {/* end right column / single-col content */}
        </div>
        {/* end grid wrapper */}

        {/* Lightbox renders as a top-level modal overlay so the side-by-side
            grid doesn't constrain it. */}
        {lightboxIdx != null && figures[lightboxIdx] && (
          <FigureLightbox
            fig={figures[lightboxIdx]}
            taskId={task.id}
            onClose={() => setLightboxIdx(null)}
          />
        )}
      </div>
    </ErrorBoundary>
  );
}

// =============================================================================
// Sub-components
// =============================================================================

function StageProgress({
  status,
  processing,
}: {
  status: Record<string, StageStatus>;
  processing: boolean;
}) {
  const items: { key: string; label: string }[] = [
    { key: "figures", label: "附件图片" },
    { key: "contract_review", label: "合同审查" },
    { key: "figures_analysis", label: "图片解读" },
  ];
  // Hide entirely once the task is finished and nothing is in flight.
  const showAny =
    processing ||
    Object.values(status).some((s) => s === "running" || s === "error");
  if (!showAny) return null;
  return (
    <div className="flex items-center gap-2 flex-wrap text-[12px]">
      {items.map((it) => {
        const s = status[it.key] || "idle";
        const cls_ = cls(
          "inline-flex items-center gap-1.5 px-2 py-1 rounded-md border",
          s === "running" && "bg-brand-50 border-brand-200 text-brand-700",
          s === "done" && "bg-emerald-50 border-emerald-200 text-emerald-700",
          s === "error" && "bg-rose-50 border-rose-200 text-rose-700",
          s === "idle" && "bg-slate-50 border-slate-200 text-slate-500",
        );
        return (
          <span key={it.key} className={cls_}>
            {s === "running" && <Loader2 size={11} className="animate-spin" />}
            {s === "done" && <CheckCircle2 size={11} />}
            {s === "error" && <XCircle size={11} />}
            {it.label}
          </span>
        );
      })}
    </div>
  );
}

function OverviewCard({
  overview,
  onPickParty,
  onRerunForPerspective,
  rerunning,
  processing,
  pickingIdx,
}: {
  overview: ContractOverview;
  onPickParty: (idx: number) => void | Promise<void>;
  onRerunForPerspective: () => void | Promise<void>;
  rerunning: boolean;
  processing: boolean;
  /** Index of the party whose perspective PATCH is currently in flight. */
  pickingIdx: number | null;
}) {
  const hasAny =
    overview.contract_type ||
    overview.tldr ||
    overview.parties?.length ||
    overview.contract_value ||
    overview.contract_period;
  if (!hasAny) {
    return (
      <div className="bg-white border border-slate-200 rounded-lg p-5 text-[13px] text-slate-400 italic">
        合同概览尚未生成（等待分析完成）…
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
  if (overview.effective_date)
    metricItems.push({ label: "生效日期", value: overview.effective_date });

  const parties = overview.parties || [];
  const hasParties = parties.length > 0;
  const hasUserParty = parties.some((p) => p.is_user);

  return (
    <section className="bg-white border border-slate-200 rounded-lg shadow-card p-5 space-y-4">
      <div className="flex items-baseline justify-between gap-3 flex-wrap">
        <div className="text-[15px] font-semibold text-slate-900">合同概览</div>
        {overview.overall_fairness && (
          <div className="text-[12px] text-slate-500">
            总体公平度：
            <span className="text-slate-800 font-medium">{overview.overall_fairness}</span>
          </div>
        )}
      </div>

      {overview.tldr && (
        <p className="text-[14px] text-slate-800 leading-7 border-l-4 border-brand-300 pl-3 italic">
          {overview.tldr}
        </p>
      )}

      {hasParties && (
        <div>
          <div className="text-[12px] uppercase tracking-wider text-slate-400 mb-1.5 flex items-baseline justify-between gap-2">
            <span>当事人</span>
            {!hasUserParty && (
              <span className="text-[11px] normal-case tracking-normal text-slate-400">
                点击右侧按钮标注你是哪一方，建议信将按该视角重写
              </span>
            )}
          </div>
          <ul className="space-y-1 text-[13.5px]">
            {parties.map((p, i) => (
              <li
                key={i}
                className="flex items-center gap-2 group py-0.5"
              >
                <span className="text-slate-500 min-w-[64px]">{p.role || "—"}</span>
                <span className="text-slate-900 font-medium">{p.name || "—"}</span>
                {p.nature && (
                  <span className="text-[11.5px] text-slate-400">· {p.nature}</span>
                )}
                <button
                  type="button"
                  onClick={() => onPickParty(i)}
                  disabled={processing || pickingIdx !== null}
                  className={cls(
                    "ml-auto inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded-full border transition-colors disabled:opacity-40 disabled:cursor-not-allowed",
                    p.is_user
                      ? "bg-brand-50 border-brand-300 text-brand-700 hover:border-brand-400"
                      : "border-slate-200 text-slate-500 bg-white hover:border-brand-300 hover:text-brand-700",
                  )}
                  title={p.is_user ? "点击取消标注" : "标注我是这一方"}
                >
                  {pickingIdx === i && (
                    <Loader2 size={10} className="animate-spin" />
                  )}
                  {p.is_user ? "✓ 我是这一方" : "我是这一方"}
                </button>
              </li>
            ))}
          </ul>
          {hasUserParty && (
            <div className="mt-2.5 text-[12px] text-brand-700 bg-brand-50 border border-brand-200 rounded-md px-3 py-2 flex items-center gap-2 flex-wrap">
              <span>
                已按你的身份标注。点击重新生成，建议信会从你这一方的视角重写。
              </span>
              <button
                type="button"
                onClick={onRerunForPerspective}
                disabled={rerunning || processing}
                className="ml-auto inline-flex items-center gap-1 text-[11.5px] px-2 py-1 rounded border border-brand-300 bg-white text-brand-700 hover:border-brand-500 disabled:opacity-50"
              >
                {rerunning ? (
                  <Loader2 size={11} className="animate-spin" />
                ) : (
                  <RefreshCw size={11} />
                )}
                重新生成建议信
              </button>
            </div>
          )}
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

      <RiskCounts overview={overview} />
    </section>
  );
}

function RiskCounts({ overview }: { overview: ContractOverview }) {
  const high = overview.risk_count_high ?? 0;
  const med = overview.risk_count_medium ?? 0;
  const miss = overview.missing_count ?? 0;
  if (!high && !med && !miss) return null;
  return (
    <div className="flex items-center gap-2 flex-wrap pt-2 border-t border-slate-100 text-[12px]">
      {high > 0 && (
        <span className="inline-flex items-center gap-1 bg-rose-50 text-rose-700 border border-rose-200 rounded px-2 py-0.5">
          <AlertTriangle size={11} /> 高风险 {high} 条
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

function ClausesSection({
  clauses,
  processing,
  onJumpToOriginal,
}: {
  clauses: ClauseAnalysis[];
  processing: boolean;
  onJumpToOriginal: (snippet: string) => void;
}) {
  if (clauses.length === 0) {
    return (
      <section className="bg-white border border-slate-200 rounded-lg p-5 text-[13px] text-slate-400 italic">
        {processing ? "正在逐条审查合同…" : "暂无逐条分析。"}
      </section>
    );
  }
  return (
    <section className="bg-white border border-slate-200 rounded-lg shadow-card overflow-hidden">
      <div className="px-5 py-3 border-b border-slate-200 flex items-baseline justify-between">
        <div className="text-[15px] font-semibold text-slate-900">逐条分析</div>
        <div className="text-[12px] text-slate-500">{clauses.length} 条</div>
      </div>
      <ul className="divide-y divide-slate-100">
        {clauses.map((c, i) => (
          <ClauseRow key={i} clause={c} onJumpToOriginal={onJumpToOriginal} />
        ))}
      </ul>
    </section>
  );
}

function ClauseRow({
  clause,
  onJumpToOriginal,
}: {
  clause: ClauseAnalysis;
  onJumpToOriginal: (snippet: string) => void;
}) {
  const severity: RiskSeverity = (clause.severity as RiskSeverity) || "无";
  return (
    <li className="px-5 py-4 space-y-2.5">
      <div className="flex items-baseline justify-between gap-3 flex-wrap">
        <div className="text-[14px] font-semibold text-slate-900">
          {clause.clause_number || "条款"}
          {clause.clause_title && (
            <span className="text-slate-500 font-normal ml-1.5">· {clause.clause_title}</span>
          )}
        </div>
        <div className="flex items-center gap-1.5">
          {clause.issue_type && clause.issue_type !== "无问题" && (
            <span className="text-[11px] text-slate-500 bg-slate-100 border border-slate-200 rounded px-1.5 py-0.5">
              {clause.issue_type}
            </span>
          )}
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
      </div>
      {clause.original_text && (
        <div className="relative group">
          <blockquote className="text-[12.5px] text-slate-500 italic border-l-2 border-slate-200 pl-2.5 pr-16 whitespace-pre-wrap">
            {clause.original_text}
          </blockquote>
          {/* "跳到原文" — opens / scrolls the side viewer to this snippet.
              Lives inside the blockquote box at top-right; uses opacity
              transition so it doesn't crowd the layout but is always
              keyboard-focusable. */}
          <button
            type="button"
            onClick={() => onJumpToOriginal(clause.original_text || "")}
            className="absolute top-0 right-0 inline-flex items-center gap-1 px-1.5 py-0.5 text-[10.5px] rounded border border-slate-200 bg-white/90 text-slate-500 hover:text-brand-700 hover:border-brand-300 hover:bg-white transition-colors opacity-0 group-hover:opacity-100 focus:opacity-100"
            title="在原文侧栏中定位这一段"
          >
            <FileSearch size={10} />
            跳到原文
          </button>
        </div>
      )}
      {clause.explanation && (
        <Markdown className="text-[13.5px] text-slate-800">
          {clause.explanation}
        </Markdown>
      )}
      {clause.suggested_revision && (
        <div className="text-[12.5px]">
          <div className="text-[11px] uppercase tracking-wider text-emerald-600 mb-1">
            建议改写
          </div>
          {/* Rewritten contract clause text — keep raw whitespace so
              numbered subclauses / indentation survive intact. */}
          <pre className="font-sans whitespace-pre-wrap text-slate-700 bg-emerald-50/40 border border-emerald-100 rounded p-2.5 leading-6">
            {clause.suggested_revision}
          </pre>
        </div>
      )}
      {clause.legal_basis && (
        <div className="text-[12px] text-slate-500">
          法律依据：
          <span className="text-slate-700">{clause.legal_basis}</span>
        </div>
      )}
    </li>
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
                <Markdown className="text-[13.5px] text-slate-700">
                  {m.why_needed}
                </Markdown>
              )}
              {m.suggested_text && (
                /* Proposed contract clause body — same reasoning as
                   suggested_revision above: raw whitespace must survive. */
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
      <Markdown className="text-[14px] text-slate-800">{summary}</Markdown>
    </section>
  );
}

function FiguresSection({
  figures,
  taskId,
  onOpen,
}: {
  figures: FigureMeta[];
  taskId: string;
  onOpen: (idx: number) => void;
}) {
  // Show a quick gallery; clicking opens the lightbox at the matching index.
  const items = useMemo(() => figures.slice(0, 12), [figures]);
  return (
    <section className="bg-white border border-slate-200 rounded-lg shadow-card p-5">
      <div className="flex items-baseline justify-between mb-3">
        <div className="text-[15px] font-semibold text-slate-900 inline-flex items-center gap-1.5">
          <ImageIcon size={13} /> 附件 / 印章页
        </div>
        <div className="text-[12px] text-slate-500">{figures.length} 张</div>
      </div>
      <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-3">
        {items.map((f, i) => (
          <button
            key={`${f.number}-${i}`}
            onClick={() => onOpen(i)}
            className="group text-left border border-slate-200 rounded-md overflow-hidden hover:border-brand-400 transition-colors"
          >
            <img
              src={figureUrl(taskId, f.file_name)}
              alt={f.caption || `图 ${f.number}`}
              className="w-full h-32 object-cover bg-slate-50"
              loading="lazy"
            />
            <div className="px-2 py-1.5 text-[11.5px] text-slate-600 truncate">
              图 {f.number} · 第 {f.page} 页
            </div>
          </button>
        ))}
      </div>
      {figures.length > items.length && (
        <div className="mt-3 text-[11.5px] text-slate-400 text-right">
          其余 {figures.length - items.length} 张可在原文件中查看
        </div>
      )}
      <PreviewHistoryLink />
    </section>
  );
}

// Shape of ``Task.progress.usage`` mirrored from the backend's
// ``UsageAccumulator.to_dict()``. Kept inline here because the rest of
// the codebase doesn't need the type.
interface UsageStats {
  prompt_tokens?: number;
  completion_tokens?: number;
  total_tokens?: number;
  calls?: number;
  elapsed_ms?: number;
  by_stage?: Record<string, UsageStats>;
}

function UsageFooter({ progress }: { progress: Record<string, unknown> }) {
  const usage = (progress?.usage ?? null) as UsageStats | null;
  if (!usage || !usage.calls) return null;

  const total = usage.total_tokens ?? 0;
  const prompt = usage.prompt_tokens ?? 0;
  const completion = usage.completion_tokens ?? 0;
  const calls = usage.calls ?? 0;
  const seconds = ((usage.elapsed_ms ?? 0) / 1000).toFixed(1);

  const stages = usage.by_stage || {};
  const stageEntries = Object.entries(stages).filter(
    ([, v]) => (v?.total_tokens ?? 0) > 0,
  );

  return (
    <section className="text-[11.5px] text-slate-400 px-1 pt-1 pb-2 border-t border-slate-100">
      <div className="flex items-center gap-1.5 flex-wrap">
        <Gauge size={11} />
        <span>
          本次共调用 <span className="text-slate-600">{calls}</span> 次 LLM ·
          消耗 <span className="text-slate-600">{total.toLocaleString()}</span>{" "}
          tokens（输入 {prompt.toLocaleString()} / 输出{" "}
          {completion.toLocaleString()}）· 耗时{" "}
          <span className="text-slate-600">{seconds}</span> 秒
        </span>
      </div>
      {stageEntries.length > 0 && (
        <div className="mt-1 flex items-center gap-2 flex-wrap pl-4">
          {stageEntries.map(([name, v]) => (
            <span key={name} className="font-mono">
              {name}: {(v.total_tokens ?? 0).toLocaleString()} tok
            </span>
          ))}
        </div>
      )}
    </section>
  );
}

function PreviewHistoryLink() {
  return (
    <div className="mt-4 text-[11.5px] text-slate-400 text-center pt-3 border-t border-slate-100">
      <Link to="/history" className="hover:text-brand-700 transition-colors">
        ← 返回历史记录
      </Link>
    </div>
  );
}

// ----------------------------------------------------------------------------
// Original-document side viewer
//
// Three render modes, picked off ``task.file_type``:
//   1. ``pdf``         — page-by-page canvas via ``PdfReaderView`` with
//                        free-form search highlighting that the parent
//                        triggers from any clause's "跳到原文" button.
//   2. ``image``       — show the raw upload (likely a scanned contract);
//                        we have OCR'd ``original_text`` but no spatial
//                        anchoring, so we just display the image.
//   3. anything else   — plain-text scroller (works for docx / txt /
//                        markdown / paste). Search uses NFKC-normalized
//                        substring; the matched span is wrapped in
//                        ``<mark>`` and scrolled into view.
// ----------------------------------------------------------------------------

interface OriginalDocViewerProps {
  task: TaskDetail;
  searchQuery: string | null;
  searchNonce: number;
  onHit: (ok: boolean, q: string) => void;
  hitInfo: { ok: boolean; q: string } | null;
  onClose: () => void;
}

function OriginalDocViewer({
  task,
  searchQuery,
  searchNonce,
  onHit,
  hitInfo,
  onClose,
}: OriginalDocViewerProps) {
  return (
    <>
      {/* Sticky header — title, current-search status chip, close button. */}
      <div className="flex items-center gap-2 px-3 py-2 border-b border-slate-200 bg-slate-50/80 text-[12.5px] shrink-0">
        <FileSearch size={13} className="text-brand-600" />
        <span className="font-semibold text-slate-700">原文对照</span>
        {hitInfo && hitInfo.q && (
          <span
            className={cls(
              "ml-1 px-1.5 py-0.5 rounded text-[11px] border truncate max-w-[180px]",
              hitInfo.ok
                ? "bg-emerald-50 text-emerald-700 border-emerald-200"
                : "bg-rose-50 text-rose-700 border-rose-200",
            )}
            title={hitInfo.ok ? `已定位：${hitInfo.q}` : `未找到：${hitInfo.q}`}
          >
            {hitInfo.ok ? "已定位" : "未找到"} · {hitInfo.q.slice(0, 18)}
            {hitInfo.q.length > 18 ? "…" : ""}
          </span>
        )}
        <button
          onClick={onClose}
          className="ml-auto inline-flex items-center text-slate-400 hover:text-rose-600 transition-colors"
          title="关闭原文侧栏"
          aria-label="关闭原文侧栏"
        >
          <PanelRightClose size={14} />
        </button>
      </div>

      {/* Body — switch on file type. ``flex-1 min-h-0`` lets the inner
          scroll area expand to fill the aside without pushing the header
          off-screen. */}
      <div className="flex-1 min-h-0 overflow-hidden">
        {task.file_type === "pdf" ? (
          <PdfReaderView
            pdfUrl={taskFileUrl(task.id)}
            enParagraphs={[]}
            activeParagraphId={null}
            onParagraphClick={() => {}}
            searchQuery={searchQuery}
            searchNonce={searchNonce}
            onSearchResult={onHit}
            scale={1.4}
          />
        ) : task.file_type === "image" ? (
          <div className="h-full overflow-auto bg-slate-100 p-3 flex items-start justify-center">
            <img
              src={taskFileUrl(task.id)}
              alt={task.filename}
              className="max-w-full h-auto rounded shadow-sm"
            />
          </div>
        ) : (
          <PlainTextViewer
            text={task.original_text || ""}
            searchQuery={searchQuery}
            searchNonce={searchNonce}
            onHit={onHit}
          />
        )}
      </div>
    </>
  );
}

// ----------------------------------------------------------------------------
// Plain-text fallback viewer for non-PDF files (docx / txt / md /
// pasted content). Renders the full ``original_text`` and, on every
// search-nonce bump, NFKC-normalizes both sides to find the first
// occurrence of the probe, wraps it in <mark>, and scrolls it into
// view. Misses are reported back via ``onHit`` so the sidebar header
// can show the red "未找到" chip.
// ----------------------------------------------------------------------------

interface PlainTextViewerProps {
  text: string;
  searchQuery: string | null;
  searchNonce: number;
  onHit: (ok: boolean, q: string) => void;
}

function PlainTextViewer({
  text,
  searchQuery,
  searchNonce,
  onHit,
}: PlainTextViewerProps) {
  // Pre-build a stripped (lowercase NFKC, only word/CJK chars) projection
  // of the source text + a reverse map back to original-string offsets,
  // so substring search survives the same kind of whitespace / fullwidth
  // drift the PDF viewer normalizes away. Recomputed on text change.
  const norm = useMemo(() => {
    const flat: string[] = [];
    const back: number[] = [];
    for (let i = 0; i < text.length; i++) {
      const c = text[i];
      const k = c.normalize("NFKC").toLowerCase();
      // Keep CJK, latin letters, digits — skip all whitespace / punctuation
      // so "第 5 条 押 金" still aligns to "第5条押金".
      for (let j = 0; j < k.length; j++) {
        if (/[\p{L}\p{N}]/u.test(k[j])) {
          flat.push(k[j]);
          back.push(i);
        }
      }
    }
    return { flat: flat.join(""), back };
  }, [text]);

  const [hit, setHit] = useState<{ start: number; end: number } | null>(null);
  const markRef = useRef<HTMLSpanElement | null>(null);
  // Latest onHit lives in a ref so the search effect doesn't re-fire
  // every render when the parent rebinds the callback inline.
  const onHitRef = useRef(onHit);
  onHitRef.current = onHit;

  useEffect(() => {
    const q = (searchQuery || "").trim();
    if (!q) {
      setHit(null);
      return;
    }
    const probe = q
      .normalize("NFKC")
      .toLowerCase()
      .split("")
      .filter((c) => /[\p{L}\p{N}]/u.test(c))
      .join("");
    if (probe.length < 2) {
      setHit(null);
      onHitRef.current(false, q);
      return;
    }
    const idx = norm.flat.indexOf(probe);
    if (idx < 0) {
      setHit(null);
      onHitRef.current(false, q);
      return;
    }
    const start = norm.back[idx];
    const end = norm.back[Math.min(idx + probe.length - 1, norm.back.length - 1)] + 1;
    setHit({ start, end });
    onHitRef.current(true, q);
    // Scroll into view on the next paint, after <mark> has rendered.
    requestAnimationFrame(() => {
      markRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
    });
  }, [searchQuery, searchNonce, norm]);

  if (!text.trim()) {
    return (
      <div className="p-4 text-[12.5px] text-slate-400 italic">
        没有可显示的原文（提取阶段未拿到文本）。
      </div>
    );
  }

  // Render the text as three slices when there's a hit, otherwise just
  // the raw text. Using <pre whitespace-pre-wrap> preserves contract
  // line breaks / indentation.
  return (
    <div className="h-full overflow-auto bg-white">
      <pre className="font-sans whitespace-pre-wrap text-[13px] leading-7 text-slate-800 p-4">
        {hit ? (
          <>
            {text.slice(0, hit.start)}
            <span
              ref={markRef}
              className="bg-amber-200 rounded px-0.5 ring-1 ring-amber-400/60"
            >
              {text.slice(hit.start, hit.end)}
            </span>
            {text.slice(hit.end)}
          </>
        ) : (
          text
        )}
      </pre>
    </div>
  );
}
