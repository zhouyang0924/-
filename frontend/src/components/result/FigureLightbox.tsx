/**
 * FigureLightbox — shared full-screen figure viewer.
 *
 * Used by both QuickBriefView (top-4 figure gallery) and SciPaperView
 * (per-section strips + unassigned gallery). Click on a thumbnail anywhere
 * opens this overlay with the full image plus the LLM-generated Chinese
 * analysis and the original English caption.
 *
 * Closes on:
 *   - Clicking outside the dialog
 *   - Clicking the X button
 *   - Pressing Esc (handled here so callers don't have to)
 */

import { useEffect } from "react";
import { X } from "lucide-react";
import { FigureMeta, figureUrl } from "../../lib/api";
import { cls } from "../../lib/utils";

export default function FigureLightbox({
  fig,
  taskId,
  onClose,
}: {
  fig: FigureMeta;
  taskId: string;
  onClose: () => void;
}) {
  // Close on Esc so the overlay feels native.
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  const a = fig.analysis;
  const importanceTone =
    a?.importance === "核心"
      ? "bg-rose-50 text-rose-700 border-rose-200"
      : a?.importance === "重要"
      ? "bg-brand-50 text-brand-700 border-brand-200"
      : "bg-slate-100 text-slate-600 border-slate-200";

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm print:hidden"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-label={`Figure ${fig.number}`}
    >
      <div
        className="relative max-w-[90vw] max-h-[90vh] bg-white rounded-lg shadow-2xl overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        <button
          onClick={onClose}
          className="absolute top-2 right-2 z-10 p-1.5 rounded-full bg-white/90 hover:bg-white shadow text-slate-600 hover:text-slate-900 transition-colors"
          title="关闭 (Esc)"
          aria-label="关闭"
        >
          <X size={16} />
        </button>
        <img
          src={figureUrl(taskId, fig.file_name)}
          alt={`Figure ${fig.number}`}
          className="max-w-[90vw] max-h-[80vh] object-contain"
        />
        <div className="px-4 py-3 bg-slate-50 border-t border-slate-200 max-h-[40vh] overflow-y-auto">
          <div className="flex items-center gap-2 flex-wrap">
            <div className="text-[13px] font-semibold text-slate-800">
              Figure {fig.number}
            </div>
            {a && (
              <span
                className={cls(
                  "text-[10px] uppercase tracking-wider px-1.5 py-0.5 rounded border font-medium",
                  importanceTone,
                )}
              >
                {a.importance}
              </span>
            )}
          </div>
          {a?.what_shows && (
            <p className="text-[13px] text-slate-700 leading-6 mt-2">
              {a.what_shows}
            </p>
          )}
          {a?.relevance && (
            <p className="text-[12px] text-slate-600 leading-5 mt-1.5">
              <span className="text-[10px] uppercase tracking-wider text-brand-600 mr-1.5 font-medium">
                主题关联
              </span>
              {a.relevance}
            </p>
          )}
          {a?.key_insight && (
            <p className="text-[12px] text-slate-600 leading-5 mt-1">
              <span className="text-[10px] uppercase tracking-wider text-amber-600 mr-1.5 font-medium">
                看点
              </span>
              {a.key_insight}
            </p>
          )}
          {fig.caption && (
            <p className="text-[11.5px] text-slate-500 mt-2 pt-2 border-t border-slate-200 leading-relaxed italic">
              {fig.caption}
            </p>
          )}
          {(fig.page > 0 || fig.width > 0) && (
            <div className="text-[10.5px] text-slate-400 mt-2">
              Page {fig.page + 1} · {fig.width}×{fig.height}px
              {fig.rendered && " · 矢量渲染"}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
