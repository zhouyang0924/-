// ============================================================================
// Login + register page (single screen, two tabs).
//
// Single page reduces friction: a user landing here for the first time
// shouldn't have to navigate to a separate /register URL — they flip a
// tab and submit the same form. The form auto-focuses the email field and
// supports submit-on-Enter for both tabs.
// ============================================================================

import { FormEvent, useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { AlertTriangle, FileSignature, Loader2 } from "lucide-react";
import { useAuth } from "../lib/auth";
import { cls, errMsg } from "../lib/utils";

type Mode = "login" | "register";

interface LocationState {
  from?: { pathname?: string };
  initialMode?: Mode;
}

export default function Login() {
  const nav = useNavigate();
  const location = useLocation();
  const state = (location.state || {}) as LocationState;
  const auth = useAuth();

  const [mode, setMode] = useState<Mode>(state.initialMode || "login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const emailRef = useRef<HTMLInputElement | null>(null);

  // Already logged in? Bounce straight to the original destination (or /).
  useEffect(() => {
    if (auth.ready && auth.authenticated) {
      const target = state.from?.pathname || "/";
      nav(target, { replace: true });
    }
  }, [auth.ready, auth.authenticated, nav, state.from]);

  // Autofocus email on mount + every mode switch.
  useEffect(() => {
    emailRef.current?.focus();
  }, [mode]);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    const e_ = email.trim();
    if (!e_) {
      setError("请输入邮箱");
      return;
    }
    if (!password) {
      setError("请输入密码");
      return;
    }
    if (mode === "register" && password.length < 8) {
      setError("密码至少 8 位");
      return;
    }
    setSubmitting(true);
    try {
      if (mode === "register") {
        await auth.register(e_, password, displayName.trim() || undefined);
      } else {
        await auth.login(e_, password);
      }
      const target = state.from?.pathname || "/";
      nav(target, { replace: true });
    } catch (err) {
      setError(errMsg(err) || (mode === "login" ? "登录失败" : "注册失败"));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="min-h-[calc(100vh-120px)] flex items-center justify-center px-4 py-10">
      <div className="w-full max-w-md">
        {/* Branding */}
        <div className="flex flex-col items-center mb-6 gap-3">
          <div className="h-12 w-12 rounded-xl bg-gradient-to-br from-brand-500 to-brand-700 flex items-center justify-center text-white shadow-md">
            <FileSignature size={22} />
          </div>
          <div className="text-center">
            <div className="text-[20px] font-semibold text-slate-900">验合同</div>
            <div className="text-[12px] text-slate-500 mt-0.5">
              AI 合同审查工作台 · 你的法务副驾驶
            </div>
          </div>
        </div>

        <div className="bg-white border border-slate-200 rounded-xl shadow-card overflow-hidden">
          {/* Mode tabs */}
          <div
            role="tablist"
            className="flex border-b border-slate-200 text-[13px] font-medium"
          >
            {(["login", "register"] as const).map((m) => (
              <button
                key={m}
                role="tab"
                aria-selected={mode === m}
                onClick={() => {
                  setMode(m);
                  setError(null);
                }}
                className={cls(
                  "flex-1 py-3 transition-colors",
                  mode === m
                    ? "text-brand-700 bg-brand-50/50 border-b-2 border-brand-500"
                    : "text-slate-500 hover:text-slate-700 border-b-2 border-transparent",
                )}
              >
                {m === "login" ? "登录" : "注册新账号"}
              </button>
            ))}
          </div>

          <form onSubmit={handleSubmit} className="p-6 space-y-4">
            <div>
              <label
                htmlFor="auth-email"
                className="block text-[12px] font-medium text-slate-700 mb-1"
              >
                邮箱
              </label>
              <input
                id="auth-email"
                ref={emailRef}
                type="email"
                autoComplete="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="you@example.com"
                className="w-full px-3 py-2 border border-slate-300 rounded-md focus:outline-none focus:ring-2 focus:ring-brand-500 focus:border-brand-500 text-[14px]"
                required
              />
            </div>

            <div>
              <label
                htmlFor="auth-password"
                className="block text-[12px] font-medium text-slate-700 mb-1"
              >
                密码 {mode === "register" && <span className="text-slate-400 font-normal">（至少 8 位）</span>}
              </label>
              <input
                id="auth-password"
                type="password"
                autoComplete={mode === "login" ? "current-password" : "new-password"}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder={mode === "register" ? "请使用一段较长的口令" : ""}
                className="w-full px-3 py-2 border border-slate-300 rounded-md focus:outline-none focus:ring-2 focus:ring-brand-500 focus:border-brand-500 text-[14px]"
                minLength={mode === "register" ? 8 : 1}
                required
              />
            </div>

            {mode === "register" && (
              <div>
                <label
                  htmlFor="auth-name"
                  className="block text-[12px] font-medium text-slate-700 mb-1"
                >
                  显示名称 <span className="text-slate-400 font-normal">（可选）</span>
                </label>
                <input
                  id="auth-name"
                  type="text"
                  autoComplete="name"
                  value={displayName}
                  onChange={(e) => setDisplayName(e.target.value)}
                  maxLength={64}
                  placeholder="例如：张三"
                  className="w-full px-3 py-2 border border-slate-300 rounded-md focus:outline-none focus:ring-2 focus:ring-brand-500 focus:border-brand-500 text-[14px]"
                />
              </div>
            )}

            {error && (
              <div className="flex items-start gap-2 px-3 py-2 bg-rose-50 border border-rose-200 rounded-md text-[13px] text-rose-700">
                <AlertTriangle size={14} className="mt-0.5 shrink-0" />
                <span>{error}</span>
              </div>
            )}

            <button
              type="submit"
              disabled={submitting}
              className="w-full inline-flex items-center justify-center gap-2 px-4 py-2.5 bg-brand-600 hover:bg-brand-700 text-white font-medium rounded-md shadow-sm disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
            >
              {submitting && <Loader2 size={14} className="animate-spin" />}
              {submitting
                ? mode === "login"
                  ? "登录中…"
                  : "注册中…"
                : mode === "login"
                ? "登录"
                : "创建账号"}
            </button>

            {mode === "login" ? (
              <div className="text-center text-[12.5px] text-slate-500">
                还没有账号？{" "}
                <button
                  type="button"
                  onClick={() => {
                    setMode("register");
                    setError(null);
                  }}
                  className="text-brand-600 hover:text-brand-700 hover:underline"
                >
                  注册新账号
                </button>
              </div>
            ) : (
              <div className="text-center text-[12.5px] text-slate-500">
                已经有账号？{" "}
                <button
                  type="button"
                  onClick={() => {
                    setMode("login");
                    setError(null);
                  }}
                  className="text-brand-600 hover:text-brand-700 hover:underline"
                >
                  返回登录
                </button>
              </div>
            )}
          </form>
        </div>

        <div className="mt-6 text-center text-[11.5px] text-slate-400">
          上传的合同仅你本人可见。
          <Link to="/" className="ml-1 text-slate-500 hover:text-brand-700 underline">
            了解更多
          </Link>
        </div>
      </div>
    </div>
  );
}
