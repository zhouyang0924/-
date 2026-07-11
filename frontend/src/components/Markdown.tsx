// =============================================================================
// Tiny wrapper around react-markdown that:
//   - enables GitHub-flavoured markdown (tables, task lists, autolinks)
//   - applies the shared `.markdown-body` typography (defined in index.css)
//   - lets callers tweak the base font size / colour through className
//
// Used everywhere the backend / LLM streams free-form text that may contain
// **bold**, lists, code fences, etc. Keeps `whitespace-pre-wrap` semantics
// for plain paragraphs by letting react-markdown handle paragraph breaks.
// =============================================================================

import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { cls } from "../lib/utils";

interface MarkdownProps {
  children: string;
  className?: string;
}

export default function Markdown({ children, className }: MarkdownProps) {
  const text = (children ?? "").trim();
  if (!text) return null;
  return (
    <div className={cls("markdown-body", className)}>
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{text}</ReactMarkdown>
    </div>
  );
}
