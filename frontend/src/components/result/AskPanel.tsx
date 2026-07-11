// =============================================================================
// Contract Q&A panel — streaming chat against ``/api/tasks/{id}/ask/stream``.
//
// Scope-by-section was removed (contracts don't have IMRaD); every question
// goes against the full contract text. The "deep thinking" toggle is kept
// because the reasoner model is genuinely useful for tricky clause
// interpretation questions.
// =============================================================================

import { useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  Bot,
  Brain,
  ChevronDown,
  ChevronRight,
  Loader2,
  MessageCircleQuestion,
  Send,
  Square,
  Trash2,
  User,
  X,
} from "lucide-react";
import Markdown from "../Markdown";
import { askTaskStream } from "../../lib/api";
import { useLocalStorage } from "../../lib/useLocalStorage";
import { cls } from "../../lib/utils";

interface QAItem {
  q: string;
  a: string;
  /** Chain-of-thought from the reasoner model, when "deep thinking" was on. */
  reasoning?: string;
  /** Whether this question was asked with "deep thinking" enabled. */
  reasoning_used?: boolean;
  /** Model name returned by the backend (e.g. "deepseek-reasoner"). */
  model?: string;
  ts: number;
}

// Quick-start questions a user is likely to ask about almost any contract.
// Pickable by clicking; sends straight to the backend.
const PRESETS = [
  "这份合同里最容易吃亏的条款是哪一条？",
  "押金 / 违约金 / 提前解除 的约定合理吗？",
  "合同到期 / 续约 / 终止 的条件是什么？",
  "如果对方违约，我能主张哪些权利？",
];

export default function AskPanel({ taskId }: { taskId: string }) {
  const [history, setHistory] = useLocalStorage<QAItem[]>(`qa-history:${taskId}`, []);
  const [q, setQ] = useState("");
  // "Deep thinking" toggle — persisted across refreshes so users who
  // habitually use the reasoner don't have to re-enable it every time.
  const [reasoning, setReasoning] = useLocalStorage<boolean>(
    "ask-reasoning-enabled",
    false,
  );
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Live state for the currently-streaming answer (shown above the
  // committed history list while the model is still typing).
  const [streamQ, setStreamQ] = useState<string | null>(null);
  const [streamAnswer, setStreamAnswer] = useState("");
  // Reasoning channel for the live stream.
  const [streamReasoning, setStreamReasoning] = useState("");
  const [streamModel, setStreamModel] = useState<string>("");
  const [streamUsedReasoning, setStreamUsedReasoning] = useState(false);
  const abortRef = useRef<(() => void) | null>(null);

  // Abort any in-flight stream if the user navigates away.
  useEffect(() => {
    return () => {
      abortRef.current?.();
    };
  }, []);

  // Refs that mirror the streaming-state hooks. The onDone closure must
  // observe the latest reasoning text before it commits to localStorage,
  // otherwise the closure binds the empty initial value (React state
  // setters are asynchronous).
  const streamReasoningRef = useRef(streamReasoning);
  const streamModelRef = useRef(streamModel);
  const streamUsedReasoningRef = useRef(streamUsedReasoning);
  streamReasoningRef.current = streamReasoning;
  streamModelRef.current = streamModel;
  streamUsedReasoningRef.current = streamUsedReasoning;

  function submit(question?: string) {
    const text = (question ?? q).trim();
    if (!text) return;
    // If a previous stream is still running, drop it first.
    abortRef.current?.();
    setLoading(true);
    setError(null);
    setStreamQ(text);
    setStreamAnswer("");
    setStreamReasoning("");
    setStreamModel("");
    setStreamUsedReasoning(reasoning);

    const currentReasoning = reasoning;
    abortRef.current = askTaskStream(
      taskId,
      text,
      {
        onStart: ({ model, reasoning: r }) => {
          setStreamModel(model);
          setStreamUsedReasoning(r);
        },
        onReasoningDelta: (chunk) => {
          setStreamReasoning((prev) => prev + chunk);
        },
        onDelta: (chunk) => {
          setStreamAnswer((prev) => prev + chunk);
        },
        onDone: (full) => {
          if (full.trim()) {
            const finalReasoning = streamReasoningRef.current;
            const finalModel = streamModelRef.current;
            const finalUsed = streamUsedReasoningRef.current;
            setHistory((prev) => [
              {
                q: text,
                a: full.trim(),
                reasoning: finalReasoning.trim() || undefined,
                reasoning_used: finalUsed,
                model: finalModel || undefined,
                ts: Date.now(),
              },
              ...prev,
            ]);
          }
          setStreamQ(null);
          setStreamAnswer("");
          setStreamReasoning("");
          setStreamModel("");
          setStreamUsedReasoning(false);
          setLoading(false);
          abortRef.current = null;
          setQ("");
        },
        onError: (msg) => {
          setError(msg || "提问失败");
          setStreamQ(null);
          setStreamAnswer("");
          setStreamReasoning("");
          setStreamModel("");
          setStreamUsedReasoning(false);
          setLoading(false);
          abortRef.current = null;
        },
      },
      { reasoning: currentReasoning },
    );
  }

  function stopStream() {
    abortRef.current?.();
    abortRef.current = null;
    // If we already buffered partial content, keep it in history so the
    // user doesn't lose what they read.
    if (streamQ && streamAnswer.trim()) {
      setHistory((prev) => [
        {
          q: streamQ,
          a: streamAnswer.trim() + "\n\n[用户中途停止]",
          reasoning: streamReasoning.trim() || undefined,
          reasoning_used: streamUsedReasoning,
          model: streamModel || undefined,
          ts: Date.now(),
        },
        ...prev,
      ]);
    }
    setStreamQ(null);
    setStreamAnswer("");
    setStreamReasoning("");
    setStreamModel("");
    setStreamUsedReasoning(false);
    setLoading(false);
  }

  return (
    <div className="space-y-3">
      {/* Ask card */}
      <div className="bg-white border border-slate-200 rounded-lg shadow-card p-5">
        <div className="flex items-start gap-2.5 mb-4">
          <div className="w-9 h-9 rounded-md bg-brand-50 text-brand-600 flex items-center justify-center shrink-0">
            <MessageCircleQuestion size={17} />
          </div>
          <div>
            <div className="text-[14px] font-semibold text-slate-900">
              向 DeepSeek 提问
            </div>
            <div className="text-[12px] text-slate-500 mt-0.5">
              针对合同任意条款追问。问答历史保存在本地浏览器。
            </div>
          </div>
        </div>

        <div className="flex items-stretch gap-2">
          <textarea
            value={q}
            onChange={(e) => setQ(e.target.value)}
            rows={2}
            placeholder="例如：押金条款是否对承租人不利？(⌘/Ctrl + Enter 发送)"
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) submit();
            }}
            className="flex-1 rounded-md border border-slate-300 bg-white px-3 py-2 text-[13.5px] focus:outline-none focus:ring-2 focus:ring-brand-500 focus:border-brand-500 resize-y leading-6 placeholder:text-slate-400"
          />
          {loading ? (
            <button
              onClick={stopStream}
              className="inline-flex items-center gap-1.5 px-4 self-stretch rounded-md text-[13px] font-medium bg-slate-600 hover:bg-slate-700 text-white shadow-sm transition-colors"
              title="停止生成"
            >
              <Square size={13} />
              停止
            </button>
          ) : (
            <button
              onClick={() => submit()}
              disabled={!q.trim()}
              className="inline-flex items-center gap-1.5 px-4 self-stretch rounded-md text-[13px] font-medium bg-brand-600 hover:bg-brand-700 text-white shadow-sm disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
            >
              <Send size={14} />
              提问
            </button>
          )}
        </div>

        <div className="mt-3 flex flex-wrap items-center gap-1.5">
          {/* Deep-thinking toggle. */}
          <button
            type="button"
            onClick={() => setReasoning(!reasoning)}
            disabled={loading}
            className={cls(
              "inline-flex items-center gap-1.5 text-[11.5px] px-2.5 py-1 rounded-full border transition-colors disabled:opacity-50",
              reasoning
                ? "bg-violet-50 border-violet-300 text-violet-700 hover:bg-violet-100"
                : "bg-white border-slate-300 text-slate-500 hover:border-violet-300 hover:text-violet-700",
            )}
            title={
              reasoning
                ? "已开启深度思考：调用 deepseek-reasoner，可看到推理过程，速度较慢"
                : "开启深度思考：切换到 deepseek-reasoner，输出推理过程，更准但更慢"
            }
          >
            <Brain size={11} />
            深度思考
            {reasoning && (
              <span className="text-[10px] uppercase tracking-wider font-semibold">
                · ON
              </span>
            )}
          </button>
          <span className="w-px h-4 bg-slate-200 mx-0.5" />
          {PRESETS.map((p) => (
            <button
              key={p}
              onClick={() => submit(p)}
              disabled={loading}
              className="text-[11.5px] px-2.5 py-1 rounded-full bg-slate-100 border border-slate-200 text-slate-600 hover:bg-brand-50 hover:border-brand-300 hover:text-brand-700 transition-colors disabled:opacity-50"
            >
              {p}
            </button>
          ))}
        </div>

        {error && (
          <div className="mt-3 flex items-center gap-2 px-3 py-2 bg-rose-50 border border-rose-200 rounded-md text-[12.5px] text-rose-700">
            <AlertCircle size={13} /> {error}
          </div>
        )}
      </div>

      {/* Live streaming answer (above the committed history). */}
      {streamQ && (
        <div className="bg-white border border-brand-200 rounded-lg shadow-card px-5 py-4 space-y-3">
          <div className="flex items-start gap-2.5">
            <div className="w-7 h-7 rounded-full bg-slate-100 text-slate-600 flex items-center justify-center shrink-0">
              <User size={13} />
            </div>
            <div className="flex-1 min-w-0">
              <div className="text-[10.5px] uppercase tracking-wider text-slate-400 mb-1">
                你
                {streamUsedReasoning && (
                  <span className="ml-2 text-violet-600 normal-case tracking-normal">
                    · 深度思考
                  </span>
                )}
              </div>
              <p className="text-[14px] text-slate-900 leading-6 font-medium">{streamQ}</p>
            </div>
          </div>

          {streamUsedReasoning && (
            <ReasoningBlock
              text={streamReasoning}
              streaming={!streamAnswer}
              defaultOpen
            />
          )}

          <div className="flex items-start gap-2.5 pl-1">
            <div className="w-7 h-7 rounded-full bg-brand-50 text-brand-600 flex items-center justify-center shrink-0">
              <Bot size={13} />
            </div>
            <div className="flex-1 min-w-0 bg-brand-50/40 border border-brand-100 rounded-md px-3 py-2">
              <div className="text-[10.5px] uppercase tracking-wider text-brand-600 mb-1 flex items-center gap-1.5">
                {streamModel || "DeepSeek"}
                <Loader2 size={10} className="animate-spin" />
                {streamUsedReasoning && !streamAnswer && (
                  <span className="text-violet-600 normal-case tracking-normal">
                    · 思考中
                  </span>
                )}
              </div>
              {streamAnswer ? (
                <div className="flex items-end gap-0.5">
                  <Markdown className="text-[13.5px] text-slate-800 flex-1 min-w-0">
                    {streamAnswer}
                  </Markdown>
                  <span className="inline-block w-1.5 h-4 bg-brand-400 mb-1 animate-pulse shrink-0" />
                </div>
              ) : (
                <p className="text-[12.5px] text-slate-400 italic leading-6">
                  {streamUsedReasoning
                    ? "正在内部推理，稍等会有最终答案…"
                    : "正在生成…"}
                </p>
              )}
            </div>
          </div>
        </div>
      )}

      {/* History */}
      {history.length > 0 && (
        <div className="bg-white border border-slate-200 rounded-lg shadow-card">
          <div className="flex items-center justify-between px-5 py-3 border-b border-slate-200">
            <div className="text-[13px] font-semibold text-slate-900">
              问答记录 · {history.length}
            </div>
            <button
              onClick={() => {
                if (confirm("清空所有问答记录？")) setHistory([]);
              }}
              className="inline-flex items-center gap-1 text-[11.5px] text-slate-500 hover:text-rose-600 transition-colors"
            >
              <Trash2 size={11} /> 清空
            </button>
          </div>
          <ul className="divide-y divide-slate-100">
            {history.map((it, i) => (
              <li key={i} className="px-5 py-4 space-y-3 group relative">
                <button
                  onClick={() =>
                    setHistory((prev) => prev.filter((_, j) => j !== i))
                  }
                  className="absolute top-3 right-3 p-1 rounded text-slate-300 hover:text-rose-600 hover:bg-rose-50 opacity-0 group-hover:opacity-100 transition-opacity"
                  title="删除这条问答"
                >
                  <X size={12} />
                </button>
                <div className="flex items-start gap-2.5">
                  <div className="w-7 h-7 rounded-full bg-slate-100 text-slate-600 flex items-center justify-center shrink-0">
                    <User size={13} />
                  </div>
                  <div className="flex-1 min-w-0 pr-6">
                    <div className="text-[10.5px] uppercase tracking-wider text-slate-400 mb-1">
                      你
                      {it.reasoning_used && (
                        <span className="ml-2 text-violet-600 normal-case tracking-normal">
                          · 深度思考
                        </span>
                      )}
                    </div>
                    <p className="text-[14px] text-slate-900 leading-6 font-medium">{it.q}</p>
                  </div>
                </div>

                {it.reasoning && (
                  <ReasoningBlock text={it.reasoning} streaming={false} />
                )}

                <div className="flex items-start gap-2.5 pl-1">
                  <div className="w-7 h-7 rounded-full bg-brand-50 text-brand-600 flex items-center justify-center shrink-0">
                    <Bot size={13} />
                  </div>
                  <div className="flex-1 min-w-0 bg-brand-50/40 border border-brand-100 rounded-md px-3 py-2">
                    <div className="text-[10.5px] uppercase tracking-wider text-brand-600 mb-1">
                      {it.model || "DeepSeek"}
                    </div>
                    <Markdown className="text-[13.5px] text-slate-800">
                      {it.a}
                    </Markdown>
                  </div>
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

// =====================================================
// Reasoning block — collapsible chain-of-thought display
// =====================================================

function ReasoningBlock({
  text,
  streaming,
  defaultOpen = false,
}: {
  text: string;
  streaming: boolean;
  defaultOpen?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const trimmed = (text || "").trim();
  const showSpinner = streaming && trimmed.length === 0;
  if (!showSpinner && !trimmed) return null;
  return (
    <div className="pl-1">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="inline-flex items-center gap-1.5 text-[11px] uppercase tracking-wider text-violet-600 hover:text-violet-700 transition-colors"
        aria-expanded={open}
      >
        {open ? (
          <ChevronDown size={11} />
        ) : (
          <ChevronRight size={11} />
        )}
        <Brain size={11} />
        思考过程
        {streaming && (
          <Loader2 size={10} className="animate-spin text-violet-500" />
        )}
        {!streaming && trimmed && (
          <span className="text-slate-400 normal-case tracking-normal">
            ({trimmed.length} 字)
          </span>
        )}
      </button>
      {open && (
        <div className="mt-1.5 ml-0.5 border-l-2 border-violet-200 pl-3 py-1">
          {trimmed ? (
            <p className="text-[12.5px] leading-6 text-slate-500 italic whitespace-pre-wrap">
              {trimmed}
              {streaming && (
                <span className="inline-block w-1 h-3 bg-violet-300 align-middle ml-0.5 animate-pulse" />
              )}
            </p>
          ) : (
            <p className="text-[12px] text-slate-400 italic">
              正在内部推理…
            </p>
          )}
        </div>
      )}
    </div>
  );
}
