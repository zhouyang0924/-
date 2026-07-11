import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  AlertCircle,
  AlertTriangle,
  ChevronLeft,
  ChevronRight,
  FileText,
  Loader2,
  Plus,
  RefreshCw,
  Search,
  Star,
  Trash2,
  X,
} from "lucide-react";
import {
  PagedTasksResponse,
  TagInfo,
  TaskBrief,
  deleteTask,
  listAllTags,
  listTasksPaged,
  setTaskStarred,
  updateTaskTags,
} from "../lib/api";
import { cls, errMsg, formatDate } from "../lib/utils";

const PAGE_SIZE = 30;

// Typical file types served by the extractor; hardcoded because we no
// longer have the full task list to derive distinct values from.
const FILE_TYPE_OPTIONS = [
  "pdf",
  "docx",
  "txt",
  "md",
  "png",
  "jpg",
  "jpeg",
  "webp",
  "bmp",
  "tiff",
];

const STATUS_LABEL: Record<string, { label: string; classes: string }> = {
  pending: { label: "待处理", classes: "bg-slate-100 text-slate-600 border-slate-200" },
  processing: { label: "分析中", classes: "bg-brand-50 text-brand-700 border-brand-200" },
  done: { label: "已完成", classes: "bg-emerald-50 text-emerald-700 border-emerald-200" },
  failed: { label: "失败", classes: "bg-rose-50 text-rose-700 border-rose-200" },
  cancelled: { label: "已取消", classes: "bg-amber-50 text-amber-700 border-amber-200" },
};

export default function History() {
  const [data, setData] = useState<PagedTasksResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [debouncedQ, setDebouncedQ] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [typeFilter, setTypeFilter] = useState("");
  const [tagFilter, setTagFilter] = useState("");
  const [starredOnly, setStarredOnly] = useState(false);
  const [allTags, setAllTags] = useState<TagInfo[]>([]);
  const [page, setPage] = useState(0);
  // Bumped on manual refresh / delete to force a refetch even when nothing
  // else changed in the dependency list below.
  const [refetchKey, setRefetchKey] = useState(0);

  // Debounce the free-text search so we don't hammer the API on every keystroke.
  useEffect(() => {
    const t = window.setTimeout(() => setDebouncedQ(q), 300);
    return () => window.clearTimeout(t);
  }, [q]);

  // Any filter change should send the user back to page 0 — otherwise
  // they may end up on "page 5" of a 1-result filtered set.
  useEffect(() => {
    setPage(0);
  }, [debouncedQ, statusFilter, typeFilter, tagFilter, starredOnly]);

  // Fetch the list of all tags whenever we refetch (cheap aggregation).
  useEffect(() => {
    let cancelled = false;
    listAllTags()
      .then((d) => {
        if (!cancelled) setAllTags(d);
      })
      .catch(() => {
        /* tags are non-essential; swallow */
      });
    return () => {
      cancelled = true;
    };
  }, [refetchKey]);

  // Fetch on every relevant change.
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    listTasksPaged({
      offset: page * PAGE_SIZE,
      limit: PAGE_SIZE,
      q: debouncedQ.trim() || undefined,
      status: statusFilter || undefined,
      fileType: typeFilter || undefined,
      tag: tagFilter || undefined,
      starred: starredOnly ? true : undefined,
    })
      .then((d) => {
        if (!cancelled) setData(d);
      })
      .catch((e) => {
        if (!cancelled) setError(errMsg(e) || "加载失败");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [page, debouncedQ, statusFilter, typeFilter, tagFilter, starredOnly, refetchKey]);

  const tasks: TaskBrief[] = data?.items ?? [];
  const total = data?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const canPrev = page > 0;
  const canNext = (page + 1) * PAGE_SIZE < total;

  function refresh() {
    setRefetchKey((k) => k + 1);
  }

  async function handleDelete(id: string, filename: string) {
    if (!confirm(`删除任务 "${filename}" 及其所有结果？`)) return;
    try {
      await deleteTask(id);
      // Refetch so total / pagination stay in sync.
      refresh();
    } catch (e) {
      alert("删除失败：" + errMsg(e));
    }
  }

  // Optimistic single-row updates so toggling a star or saving tags feels
  // instant; we still refresh tags global list on next refetch.
  function patchRow(id: string, updates: Partial<TaskBrief>) {
    setData((prev) =>
      prev
        ? {
            ...prev,
            items: prev.items.map((t) => (t.id === id ? { ...t, ...updates } : t)),
          }
        : prev,
    );
  }

  async function handleToggleStar(t: TaskBrief) {
    const next = !t.starred;
    patchRow(t.id, { starred: next });
    try {
      await setTaskStarred(t.id, next);
    } catch (e) {
      // rollback on failure
      patchRow(t.id, { starred: !next });
      alert("收藏失败：" + errMsg(e));
    }
  }

  async function handleSaveTags(id: string, tags: string[]) {
    try {
      const updated = await updateTaskTags(id, tags);
      patchRow(id, { tags: updated.tags });
      // Tag list may have new tags — refresh aggregate.
      listAllTags().then(setAllTags).catch(() => {});
    } catch (e) {
      alert("保存标签失败：" + errMsg(e));
    }
  }

  return (
    <div className="max-w-5xl mx-auto px-6 py-8">
      {/* Header */}
      <div className="flex items-end justify-between gap-4 flex-wrap mb-6">
        <div>
          <h1 className="text-2xl font-bold text-slate-900">历史记录</h1>
          <p className="text-[13px] text-slate-500 mt-1">
            所有上传过的任务，按时间倒序排列
          </p>
        </div>
        <button
          onClick={refresh}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 text-[12.5px] text-slate-600 hover:text-brand-700 bg-white border border-slate-200 rounded-md hover:border-brand-300 transition-colors"
        >
          <RefreshCw size={12} /> 刷新
        </button>
      </div>

      {/* Filters */}
      <div className="bg-white border border-slate-200 rounded-lg p-3 mb-4 flex items-center gap-2 flex-wrap text-[13px]">
        <div className="relative flex-1 min-w-[200px]">
          <Search
            size={13}
            className="absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-400"
          />
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="全文搜索：文件名、合同原文、分析内容…"
            className="w-full pl-7 pr-2 py-1.5 rounded-md border border-slate-300 bg-white focus:outline-none focus:ring-2 focus:ring-brand-500 focus:border-brand-500"
          />
        </div>
        <select
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          className="text-[12.5px] rounded-md border border-slate-300 bg-white px-2 py-1.5 focus:outline-none focus:ring-2 focus:ring-brand-500"
        >
          <option value="">全部状态</option>
          <option value="pending">待处理</option>
          <option value="processing">分析中</option>
          <option value="done">已完成</option>
          <option value="failed">失败</option>
          <option value="cancelled">已取消</option>
        </select>
        <select
          value={typeFilter}
          onChange={(e) => setTypeFilter(e.target.value)}
          className="text-[12.5px] rounded-md border border-slate-300 bg-white px-2 py-1.5 focus:outline-none focus:ring-2 focus:ring-brand-500"
        >
          <option value="">全部类型</option>
          {FILE_TYPE_OPTIONS.map((t) => (
            <option key={t} value={t}>
              {t}
            </option>
          ))}
        </select>
        {allTags.length > 0 && (
          <select
            value={tagFilter}
            onChange={(e) => setTagFilter(e.target.value)}
            className="text-[12.5px] rounded-md border border-slate-300 bg-white px-2 py-1.5 focus:outline-none focus:ring-2 focus:ring-brand-500"
          >
            <option value="">全部标签</option>
            {allTags.map(({ tag, count }) => (
              <option key={tag} value={tag}>
                {tag} ({count})
              </option>
            ))}
          </select>
        )}
        <button
          onClick={() => setStarredOnly((v) => !v)}
          className={cls(
            "inline-flex items-center gap-1 text-[12.5px] px-2 py-1.5 rounded-md border transition-colors",
            starredOnly
              ? "bg-amber-50 text-amber-700 border-amber-300"
              : "bg-white text-slate-600 border-slate-300 hover:border-amber-300 hover:text-amber-700",
          )}
          title={starredOnly ? "收藏筛选中，点击关闭" : "仅看收藏的任务"}
        >
          <Star
            size={12}
            className={starredOnly ? "fill-amber-500 text-amber-500" : ""}
          />
          收藏
        </button>
        <div className="text-[12px] text-slate-500 ml-auto">
          共 {total} 条
        </div>
      </div>

      {error && (
        <div className="px-3 py-2 rounded-md bg-rose-50 border border-rose-200 text-[13px] text-rose-700 mb-3 flex items-center gap-2">
          <AlertCircle size={13} /> {error}
        </div>
      )}

      {loading ? (
        <div className="text-slate-500 text-sm flex items-center gap-2 py-12 justify-center">
          <Loader2 size={14} className="animate-spin text-brand-500" /> 加载中…
        </div>
      ) : tasks.length === 0 ? (
        <div className="bg-white border border-slate-200 rounded-lg p-12 text-center text-slate-400 italic text-sm">
          没有匹配的记录
        </div>
      ) : (
        <ul className="space-y-2">
          {tasks.map((t) => {
            const st = STATUS_LABEL[t.status] ?? STATUS_LABEL.pending;
            return (
              <li
                key={t.id}
                className="bg-white border border-slate-200 rounded-lg p-4 hover:border-brand-300 hover:shadow-card transition-all"
              >
                <div className="grid grid-cols-[auto_minmax(0,1fr)_auto_auto_auto] gap-4 items-center">
                  <button
                    onClick={() => handleToggleStar(t)}
                    className={cls(
                      "w-9 h-9 rounded-md flex items-center justify-center shrink-0 transition-colors",
                      t.starred
                        ? "bg-amber-50 text-amber-500 hover:bg-amber-100"
                        : "bg-brand-50 text-brand-600 hover:bg-amber-50 hover:text-amber-500",
                    )}
                    title={t.starred ? "取消收藏" : "收藏"}
                  >
                    {t.starred ? (
                      <Star size={16} className="fill-amber-500" />
                    ) : (
                      <FileText size={16} />
                    )}
                  </button>
                  <div className="min-w-0">
                    <Link
                      to={`/tasks/${t.id}`}
                      className="text-[14px] font-medium text-slate-900 hover:text-brand-700 block truncate"
                    >
                      {t.filename}
                    </Link>
                    <div className="text-[11px] text-slate-400 font-mono mt-0.5 flex items-center gap-2 flex-wrap">
                      <span>{t.id.slice(0, 12)}</span>
                      <span>·</span>
                      <span>{formatDate(t.created_at)}</span>
                    </div>
                    <ResultBadges task={t} />
                    <TagEditor
                      tags={t.tags}
                      onSave={(tags) => handleSaveTags(t.id, tags)}
                    />
                  </div>
                  <span className="text-[11px] uppercase tracking-wide text-slate-500 bg-slate-100 px-2 py-0.5 rounded font-mono">
                    {t.file_type}
                  </span>
                  <span
                    className={cls(
                      "text-[11px] px-2 py-0.5 rounded-full border font-medium",
                      st.classes
                    )}
                  >
                    {st.label}
                  </span>
                  <button
                    onClick={() => handleDelete(t.id, t.filename)}
                    className="text-slate-400 hover:text-rose-600 p-1.5 rounded hover:bg-rose-50 transition-colors"
                    title="删除任务"
                  >
                    <Trash2 size={14} />
                  </button>
                </div>
              </li>
            );
          })}
        </ul>
      )}

      {/* Pagination footer — hidden when everything fits on one page. */}
      {!loading && total > PAGE_SIZE && (
        <div className="mt-4 flex items-center justify-between text-[12.5px] text-slate-600">
          <button
            onClick={() => setPage((p) => Math.max(0, p - 1))}
            disabled={!canPrev}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md border border-slate-200 bg-white hover:border-brand-300 hover:text-brand-700 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
          >
            <ChevronLeft size={13} /> 上一页
          </button>
          <span className="font-mono text-slate-500">
            第 {page + 1} / {totalPages} 页
          </span>
          <button
            onClick={() => setPage((p) => p + 1)}
            disabled={!canNext}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md border border-slate-200 bg-white hover:border-brand-300 hover:text-brand-700 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
          >
            下一页 <ChevronRight size={13} />
          </button>
        </div>
      )}
    </div>
  );
}

/**
 * Compact at-a-glance row of contract-review chips:
 *   - contract type (e.g. “房屋租赁”)
 *   - high / medium risk counts
 *   - missing-clause count
 *
 * Tasks that haven't been analysed yet render nothing.
 */
function ResultBadges({ task }: { task: TaskBrief }) {
  if (!task.has_contract_review && !task.contract_type) return null;
  const chips: { label: string; tone: string }[] = [];
  if (task.contract_type) {
    chips.push({
      label: task.contract_type,
      tone: "bg-brand-50 text-brand-700 border-brand-200",
    });
  }
  if (task.risk_count_high > 0) {
    chips.push({
      label: `高风险 ${task.risk_count_high}`,
      tone: "bg-rose-50 text-rose-700 border-rose-200",
    });
  }
  if (task.risk_count_medium > 0) {
    chips.push({
      label: `中风险 ${task.risk_count_medium}`,
      tone: "bg-amber-50 text-amber-700 border-amber-200",
    });
  }
  if (task.missing_count > 0) {
    chips.push({
      label: `缺失 ${task.missing_count}`,
      tone: "bg-sky-50 text-sky-700 border-sky-200",
    });
  }
  if (chips.length === 0) return null;
  return (
    <div className="flex items-center gap-1 mt-1.5 flex-wrap">
      {task.risk_count_high > 0 && (
        <AlertTriangle size={10} className="text-rose-500" />
      )}
      {chips.map((c, i) => (
        <span
          key={i}
          className={cls(
            "inline-flex items-center gap-1 text-[10.5px] px-1.5 py-0.5 rounded border",
            c.tone,
          )}
        >
          {c.label}
        </span>
      ))}
    </div>
  );
}

/**
 * Inline tag chip editor. Each existing tag is a removable chip; the
 * trailing "+" button reveals a small text input. Enter commits, Esc /
 * blur cancels. Backend enforces the 12-tag cap, so we just respect that
 * client-side to keep the UI tidy.
 */
function TagEditor({
  tags,
  onSave,
}: {
  tags: string[];
  onSave: (tags: string[]) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");

  function commitNew() {
    const t = draft.trim();
    setDraft("");
    setEditing(false);
    if (!t) return;
    if (tags.includes(t)) return;
    if (tags.length >= 12) return;
    onSave([...tags, t]);
  }

  function removeTag(tag: string) {
    onSave(tags.filter((t) => t !== tag));
  }

  return (
    <div className="flex items-center gap-1 mt-1.5 flex-wrap">
      {tags.map((t) => (
        <span
          key={t}
          className="inline-flex items-center gap-1 text-[10.5px] text-brand-700 bg-brand-50 border border-brand-200 px-1.5 py-0.5 rounded group"
        >
          {t}
          <button
            onClick={() => removeTag(t)}
            className="text-brand-400 hover:text-rose-600 transition-colors"
            title={`移除 ${t}`}
          >
            <X size={9} />
          </button>
        </span>
      ))}
      {editing ? (
        <input
          autoFocus
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onBlur={commitNew}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              commitNew();
            } else if (e.key === "Escape") {
              setDraft("");
              setEditing(false);
            }
          }}
          placeholder="新标签…"
          maxLength={32}
          className="text-[10.5px] px-1.5 py-0.5 rounded border border-brand-300 bg-white focus:outline-none focus:ring-1 focus:ring-brand-400 w-24"
        />
      ) : (
        tags.length < 12 && (
          <button
            onClick={() => setEditing(true)}
            className="inline-flex items-center gap-0.5 text-[10.5px] text-slate-400 hover:text-brand-700 border border-dashed border-slate-300 hover:border-brand-300 rounded px-1.5 py-0.5 transition-colors"
            title="添加标签"
          >
            <Plus size={9} />
            标签
          </button>
        )
      )}
    </div>
  );
}
