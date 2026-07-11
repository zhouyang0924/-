/**
 * PdfReaderView — pdfjs-dist 自渲染的 PDF viewer，支持段落联动。
 *
 * 设计：
 *   - 用 pdfjs-dist 把每一页渲染为 canvas + 透明 textLayer，每个 textLayer
 *     span 通过 fuzzy align 打上 `data-pid="<paragraph_index>"`。
 *   - 用户点击 PDF 上某段任意一个 span → 触发 `onParagraphClick(pid)`，
 *     由父组件回灌 `activeParagraphId` 实现联动高亮 + 滚动。
 *   - 父组件改 `activeParagraphId` → 本组件给该段所有 spans 加
 *     `.pdf-active-para` 高亮，并 `scrollIntoView` 到第一个 span。
 *
 * 段落对齐策略：
 *   后端 `original_text.split("\n\n")` 给的英文段落字符串和 pdfjs 提取的
 *   textLayer 文字会因为换行、连字符、ligature 等差异不能精确字符级匹配。
 *   做法：双方都按 NFKD normalize 后只保留 [a-zA-Z0-9]，再用前 60 个字符
 *   做 indexOf 锚定；找不到时回退到 30 字符再试一次；仍找不到就跳过这段。
 *   cursor 单调推进保证不会回头乱匹配。
 */
import { useEffect, useRef, useState } from "react";
import * as pdfjsLib from "pdfjs-dist";
// Vite ?url 把 worker mjs 当成静态资源，拿到最终 URL；pdfjs 内部用它
// new Worker(url, { type: "module" })。
import workerSrc from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { Loader2 } from "lucide-react";

// One-time worker config (idempotent for HMR / multiple mounts).
if (pdfjsLib.GlobalWorkerOptions.workerSrc !== workerSrc) {
  pdfjsLib.GlobalWorkerOptions.workerSrc = workerSrc;
}

type Props = {
  pdfUrl: string;
  enParagraphs: string[];
  activeParagraphId: number | null;
  onParagraphClick: (id: number) => void;
  /**
   * Free-form search query for "locate this string in the PDF". Combined
   * with ``searchNonce`` to retrigger highlighting even when the same
   * query is requested again (e.g. clicking the same Fig.4 link twice).
   */
  searchQuery?: string | null;
  searchNonce?: number;
  /** Optional report after each paragraph-alignment pass. Lets the parent
   *  warn the user when too many paragraphs failed to map onto the PDF. */
  onAlignReport?: (matched: number, total: number) => void;
  /** Optional report after a free-form search attempt; ``hit`` is false
   *  when the query could not be located inside the PDF. */
  onSearchResult?: (hit: boolean, query: string) => void;
  /** Render scale; 1.6 ≈ 154 dpi — readable on retina, modest memory cost. */
  scale?: number;
};

function strip(s: string): string {
  return s.normalize("NFKD").replace(/[^a-zA-Z0-9]/g, "").toLowerCase();
}

export default function PdfReaderView({
  pdfUrl,
  enParagraphs,
  activeParagraphId,
  onParagraphClick,
  searchQuery,
  searchNonce,
  onAlignReport,
  onSearchResult,
  scale = 1.6,
}: Props) {
  const containerRef = useRef<HTMLDivElement>(null);
  const spansRef = useRef<HTMLElement[]>([]);
  const paraToSpansRef = useRef<Map<number, HTMLElement[]>>(new Map());
  // Stripped text stream (letters/digits only) + reverse map back to span
  // index. Built once in Effect 2; reused by Effect 4 (string search).
  const stripStateRef = useRef<{ flat: string; stripToSpan: number[] } | null>(
    null
  );
  // Wrap callbacks in refs so we don't re-bind / re-trigger effects on
  // every parent re-render.
  const onClickRef = useRef(onParagraphClick);
  onClickRef.current = onParagraphClick;
  const onAlignReportRef = useRef(onAlignReport);
  onAlignReportRef.current = onAlignReport;
  const onSearchResultRef = useRef(onSearchResult);
  onSearchResultRef.current = onSearchResult;

  const [renderVersion, setRenderVersion] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // -------------------------------------------------------------------
  // Effect 1: load + render the PDF (once per pdfUrl / scale).
  // -------------------------------------------------------------------
  useEffect(() => {
    let cancelled = false;
    let loadingTask: ReturnType<typeof pdfjsLib.getDocument> | null = null;

    setLoading(true);
    setError(null);
    spansRef.current = [];
    paraToSpansRef.current = new Map();

    (async () => {
      try {
        loadingTask = pdfjsLib.getDocument({ url: pdfUrl });
        const pdf = await loadingTask.promise;
        if (cancelled) {
          pdf.destroy();
          return;
        }
        const container = containerRef.current;
        if (!container) return;
        container.innerHTML = "";
        const allSpans: HTMLElement[] = [];

        for (let p = 1; p <= pdf.numPages; p++) {
          if (cancelled) return;
          const page = await pdf.getPage(p);
          const viewport = page.getViewport({ scale });

          const pageDiv = document.createElement("div");
          pageDiv.className = "pdf-page";
          pageDiv.style.width = `${viewport.width}px`;
          pageDiv.style.height = `${viewport.height}px`;

          const canvas = document.createElement("canvas");
          canvas.width = viewport.width;
          canvas.height = viewport.height;
          pageDiv.appendChild(canvas);

          const textLayerDiv = document.createElement("div");
          textLayerDiv.className = "textLayer";
          textLayerDiv.style.width = `${viewport.width}px`;
          textLayerDiv.style.height = `${viewport.height}px`;
          textLayerDiv.style.setProperty("--scale-factor", String(scale));
          pageDiv.appendChild(textLayerDiv);

          container.appendChild(pageDiv);

          const ctx = canvas.getContext("2d");
          if (!ctx) throw new Error("Canvas 2D not supported");
          await page.render({ canvasContext: ctx, viewport }).promise;
          if (cancelled) return;

          const textContent = await page.getTextContent();
          if (cancelled) return;

          // pdfjs v4 exposes the new TextLayer class; renderTextLayer is gone.
          const TextLayerCtor = (pdfjsLib as unknown as {
            TextLayer: new (opts: {
              textContentSource: unknown;
              container: HTMLElement;
              viewport: unknown;
            }) => { render: () => Promise<void> };
          }).TextLayer;
          const textLayer = new TextLayerCtor({
            textContentSource: textContent,
            container: textLayerDiv,
            viewport,
          });
          await textLayer.render();
          if (cancelled) return;

          const pageSpans = Array.from(
            textLayerDiv.querySelectorAll<HTMLElement>("span")
          );
          allSpans.push(...pageSpans);
        }

        if (cancelled) return;
        spansRef.current = allSpans;
        setLoading(false);
        setRenderVersion((v) => v + 1);
      } catch (e: unknown) {
        if (cancelled) return;
        const msg = e instanceof Error ? e.message : String(e);
        setError(msg);
        setLoading(false);
      }
    })();

    return () => {
      cancelled = true;
      if (loadingTask) {
        try {
          loadingTask.destroy();
        } catch {
          /* ignore */
        }
      }
    };
  }, [pdfUrl, scale]);

  // -------------------------------------------------------------------
  // Effect 2: align enParagraphs ↔ textLayer spans whenever paragraphs
  // or the render itself changed.
  // -------------------------------------------------------------------
  useEffect(() => {
    if (renderVersion === 0) return;
    const spans = spansRef.current;
    if (spans.length === 0) return;

    // Reset any prior tagging from a previous alignment pass.
    spans.forEach((s) => {
      s.removeAttribute("data-pid");
      s.classList.remove("pdf-active-para");
    });

    // Build a stripped char stream (letters / digits only) and a
    // reverse map back to the originating span index.
    const stripChars: string[] = [];
    const stripToSpan: number[] = [];
    for (let i = 0; i < spans.length; i++) {
      const t = spans[i].textContent || "";
      const norm = t.normalize("NFKD");
      for (let j = 0; j < norm.length; j++) {
        const c = norm[j];
        if (!/[a-zA-Z0-9]/.test(c)) continue;
        stripChars.push(c.toLowerCase());
        stripToSpan.push(i);
      }
    }
    const flat = stripChars.join("");
    stripStateRef.current = { flat, stripToSpan };

    const map = new Map<number, HTMLElement[]>();
    let cursor = 0;
    enParagraphs.forEach((para, pid) => {
      const stripped = strip(para);
      if (stripped.length < 20) return; // skip too-short entries (e.g. fragments)
      // Anchor on first 60 stripped chars; fall back to 30 if not found.
      let probe = stripped.slice(0, Math.min(60, stripped.length));
      let idx = flat.indexOf(probe, cursor);
      if (idx < 0 && stripped.length > 30) {
        probe = stripped.slice(0, 30);
        idx = flat.indexOf(probe, cursor);
      }
      if (idx < 0) return; // give up on this paragraph
      const startSpan = stripToSpan[idx];
      const endStripIdx = Math.min(
        idx + stripped.length - 1,
        flat.length - 1
      );
      const endSpan = stripToSpan[endStripIdx];
      const list: HTMLElement[] = [];
      for (let si = startSpan; si <= endSpan; si++) {
        spans[si].setAttribute("data-pid", String(pid));
        list.push(spans[si]);
      }
      map.set(pid, list);
      cursor = endStripIdx + 1;
    });
    paraToSpansRef.current = map;

    // Report alignment quality back to the parent so it can warn when
    // too many paragraphs are missing.
    if (onAlignReportRef.current) {
      try {
        onAlignReportRef.current(map.size, enParagraphs.length);
      } catch {
        /* ignore */
      }
    }

    // Single delegated click handler on the container.
    const container = containerRef.current;
    if (!container) return;
    const handler = (e: MouseEvent) => {
      // If the user is actively selecting text (e.g. to copy), don't
      // misinterpret the mouseup as a paragraph click.
      const sel = window.getSelection();
      if (sel && sel.toString().trim().length > 0) return;
      const target = e.target as HTMLElement | null;
      if (!target || typeof target.getAttribute !== "function") return;
      const pidAttr = target.getAttribute("data-pid");
      if (pidAttr === null) return;
      onClickRef.current(Number(pidAttr));
    };
    container.addEventListener("click", handler);
    return () => {
      container.removeEventListener("click", handler);
    };
  }, [renderVersion, enParagraphs]);

  // -------------------------------------------------------------------
  // Effect 3: highlight + scroll on activeParagraphId change.
  // -------------------------------------------------------------------
  useEffect(() => {
    spansRef.current.forEach((s) => s.classList.remove("pdf-active-para"));
    if (activeParagraphId == null) return;
    const list = paraToSpansRef.current.get(activeParagraphId);
    if (!list || list.length === 0) return;
    list.forEach((s) => s.classList.add("pdf-active-para"));
    list[0].scrollIntoView({ behavior: "smooth", block: "center" });
  }, [activeParagraphId, renderVersion]);

  // -------------------------------------------------------------------
  // Effect 4: free-form string search — used for "jump to Fig. 4" /
  // "jump to a key term's first mention" links from the analysis tabs.
  // -------------------------------------------------------------------
  useEffect(() => {
    if (renderVersion === 0) return;
    // Always clear stale search highlight first so consecutive searches
    // (or empty query) don't pile up.
    spansRef.current.forEach((s) => s.classList.remove("pdf-search-hit"));
    const q = (searchQuery || "").trim();
    if (!q) return;
    const state = stripStateRef.current;
    if (!state) return;
    const probe = strip(q);
    if (probe.length < 2) {
      onSearchResultRef.current?.(false, q);
      return;
    }
    const idx = state.flat.indexOf(probe);
    if (idx < 0) {
      onSearchResultRef.current?.(false, q);
      return;
    }
    onSearchResultRef.current?.(true, q);
    const startSpan = state.stripToSpan[idx];
    const endStripIdx = Math.min(
      idx + probe.length - 1,
      state.flat.length - 1
    );
    const endSpan = state.stripToSpan[endStripIdx];
    for (let si = startSpan; si <= endSpan; si++) {
      spansRef.current[si]?.classList.add("pdf-search-hit");
    }
    spansRef.current[startSpan]?.scrollIntoView({
      behavior: "smooth",
      block: "center",
    });
  }, [searchQuery, searchNonce, renderVersion]);

  return (
    <div className="h-full overflow-auto bg-slate-100 relative">
      {loading && (
        <div className="absolute inset-x-0 top-0 z-10 bg-white/85 backdrop-blur border-b border-slate-200 px-4 py-2 text-[12.5px] text-slate-600 flex items-center gap-2">
          <Loader2 size={13} className="animate-spin text-brand-500" />
          PDF 渲染中…
        </div>
      )}
      {error && (
        <div className="p-4">
          <div className="bg-rose-50 border border-rose-200 rounded-md px-3 py-2 text-[13px] text-rose-700">
            PDF 加载失败：{error}
          </div>
        </div>
      )}
      <div ref={containerRef} className="py-3" />
    </div>
  );
}
