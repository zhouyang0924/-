import { useState } from "react";
import { Check, Copy, Loader2 } from "lucide-react";

export function CopyBtn({ text, label = "复制" }: { text: string; label?: string }) {
  const [ok, setOk] = useState(false);
  if (!text) return null;
  return (
    <button
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
        } catch {
          /* ignore */
        }
        setOk(true);
        setTimeout(() => setOk(false), 1500);
      }}
      className="inline-flex items-center gap-1 text-[12px] text-slate-500 hover:text-brand-700 px-2 py-1 rounded transition-colors"
    >
      {ok ? <Check size={12} /> : <Copy size={12} />}
      {ok ? "已复制" : label}
    </button>
  );
}

export function Pending({ label }: { label: string }) {
  return (
    <div className="flex items-center gap-2 text-slate-500 text-sm">
      <Loader2 size={13} className="animate-spin text-brand-500" />
      {label}
    </div>
  );
}

/** Used for in-paragraph highlight of search matches. */
export function Highlight({ text, query }: { text: string; query: string }) {
  if (!query.trim()) return <>{text}</>;
  const q = query.trim();
  const parts = text.split(new RegExp(`(${escapeRegExp(q)})`, "ig"));
  return (
    <>
      {parts.map((p, i) =>
        p.toLowerCase() === q.toLowerCase() ? (
          <mark key={i} className="bg-amber-200 text-slate-900 rounded px-0.5">
            {p}
          </mark>
        ) : (
          <span key={i}>{p}</span>
        )
      )}
    </>
  );
}

function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** Section card wrapper — primary container for dashboard layout. */
export function Card({
  children,
  className = "",
  padding = "p-5",
}: {
  children: React.ReactNode;
  className?: string;
  padding?: string;
}) {
  return (
    <div
      className={`bg-white rounded-lg border border-slate-200 shadow-card ${padding} ${className}`}
    >
      {children}
    </div>
  );
}

/** Card header line with optional icon, title, subtitle, right slot. */
export function CardHeader({
  icon,
  title,
  subtitle,
  right,
}: {
  icon?: React.ReactNode;
  title: React.ReactNode;
  subtitle?: React.ReactNode;
  right?: React.ReactNode;
}) {
  return (
    <div className="flex items-start justify-between gap-3 mb-3">
      <div className="flex items-start gap-2.5 min-w-0">
        {icon && (
          <div className="shrink-0 w-7 h-7 rounded-md bg-brand-50 text-brand-600 flex items-center justify-center mt-0.5">
            {icon}
          </div>
        )}
        <div className="min-w-0">
          <div className="text-[14px] font-semibold text-slate-900 leading-tight">
            {title}
          </div>
          {subtitle && (
            <div className="text-[11.5px] text-slate-500 mt-0.5 leading-snug">
              {subtitle}
            </div>
          )}
        </div>
      </div>
      {right && <div className="shrink-0">{right}</div>}
    </div>
  );
}

/** A tinted badge / chip. */
export function Chip({
  children,
  tone = "neutral",
  size = "sm",
}: {
  children: React.ReactNode;
  tone?: "neutral" | "brand" | "emerald" | "amber" | "rose";
  size?: "sm" | "xs";
}) {
  const tones: Record<string, string> = {
    neutral: "bg-slate-100 text-slate-700 border-slate-200",
    brand: "bg-brand-50 text-brand-700 border-brand-200",
    emerald: "bg-emerald-50 text-emerald-700 border-emerald-200",
    amber: "bg-amber-50 text-amber-800 border-amber-200",
    rose: "bg-rose-50 text-rose-700 border-rose-200",
  };
  const sizes: Record<string, string> = {
    sm: "px-2 py-0.5 text-[12px]",
    xs: "px-1.5 py-0.5 text-[11px]",
  };
  return (
    <span
      className={`inline-flex items-center rounded-full border ${tones[tone]} ${sizes[size]}`}
    >
      {children}
    </span>
  );
}

/** Document-style section heading — uppercase tracking, no icon, no
 *  border. Pairs with ``<Divider />`` to separate sections inside a
 *  single white "document" container. */
export function SectionTitle({ children }: { children: React.ReactNode }) {
  return (
    <h2 className="text-[11.5px] uppercase tracking-[0.14em] font-semibold text-slate-500 mb-3">
      {children}
    </h2>
  );
}

/** Section separator used inside the document-style container. */
export function Divider({ className = "" }: { className?: string }) {
  return <div className={`my-9 border-t border-slate-200/80 ${className}`} />;
}

/** Small grey uppercase eyebrow above a value. */
export function Eyebrow({
  children,
  className = "",
}: {
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <div
      className={`text-[10.5px] uppercase tracking-wider text-slate-500 font-medium ${className}`}
    >
      {children}
    </div>
  );
}
