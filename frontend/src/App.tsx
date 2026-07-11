import { Link, NavLink, Route, Routes, useNavigate } from "react-router-dom";
import {
  FileSignature,
  History as HistoryIcon,
  LogOut,
  Upload as UploadIcon,
  User as UserIcon,
} from "lucide-react";
import { useState } from "react";
import Upload from "./pages/Upload";
import Result from "./pages/Result";
import History from "./pages/History";
import Share from "./pages/Share";
import Login from "./pages/Login";
import { AuthProvider, RequireAuth, useAuth } from "./lib/auth";
import { cls } from "./lib/utils";

export default function App() {
  return (
    <AuthProvider>
      <Shell />
    </AuthProvider>
  );
}

function Shell() {
  return (
    <div className="min-h-screen flex flex-col bg-slate-50">
      <Header />

      <main className="flex-1">
        <Routes>
          {/* Public auth route */}
          <Route path="/login" element={<Login />} />

          {/* Public share view (read-only, separate token-based auth) */}
          <Route path="/share/:token" element={<Share />} />

          {/* Authenticated routes */}
          <Route
            path="/"
            element={
              <RequireAuth>
                <Upload />
              </RequireAuth>
            }
          />
          <Route
            path="/tasks/:id"
            element={
              <RequireAuth>
                <Result />
              </RequireAuth>
            }
          />
          <Route
            path="/history"
            element={
              <RequireAuth>
                <History />
              </RequireAuth>
            }
          />

          <Route
            path="*"
            element={
              <div className="max-w-3xl mx-auto p-12 text-center text-slate-500">
                页面不存在 ·{" "}
                <Link to="/" className="text-brand-600 hover:text-brand-700 underline">
                  返回首页
                </Link>
              </div>
            }
          />
        </Routes>
      </main>

      <footer className="border-t border-slate-200 bg-white py-4 text-center text-[11px] text-slate-400 tracking-wide">
        Powered by DeepSeek · FastAPI · React · Tesseract OCR
      </footer>
    </div>
  );
}

function Header() {
  const { user, authenticated } = useAuth();
  return (
    <header className="bg-white border-b border-slate-200 sticky top-0 z-40">
      <div className="max-w-[1440px] mx-auto px-6 py-3 flex items-center gap-6">
        <Link to="/" className="flex items-center gap-2.5 group" aria-label="返回首页">
          <div className="h-8 w-8 rounded-lg bg-gradient-to-br from-brand-500 to-brand-700 flex items-center justify-center text-white shadow-sm">
            <FileSignature size={17} />
          </div>
          <div className="leading-tight">
            <div className="text-[15px] font-semibold text-slate-900 group-hover:text-brand-700 transition-colors">
              验合同
            </div>
            <div className="text-[10px] tracking-wider text-slate-400 uppercase">
              Contract Review
            </div>
          </div>
        </Link>

        {authenticated && (
          <nav className="flex items-center gap-1 ml-4">
            <NavTab to="/" end icon={<UploadIcon size={14} />} label="上传" />
            <NavTab to="/history" icon={<HistoryIcon size={14} />} label="历史" />
          </nav>
        )}

        <div className="flex-1" />

        <a
          href="/docs"
          target="_blank"
          rel="noreferrer"
          className="text-[12px] text-slate-500 hover:text-brand-700 transition-colors"
        >
          API 文档 ↗
        </a>

        {authenticated && user ? <UserMenu /> : <SignedOutLinks />}
      </div>
    </header>
  );
}

function SignedOutLinks() {
  return (
    <div className="flex items-center gap-3 text-[12.5px]">
      <Link
        to="/login"
        className="text-slate-600 hover:text-brand-700 transition-colors"
      >
        登录
      </Link>
      <Link
        to="/login"
        state={{ initialMode: "register" }}
        className="px-3 py-1.5 rounded-md bg-brand-600 hover:bg-brand-700 text-white font-medium shadow-sm transition-colors"
      >
        注册
      </Link>
    </div>
  );
}

function UserMenu() {
  const { user, logout } = useAuth();
  const nav = useNavigate();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  if (!user) return null;
  const label =
    (user.display_name || "").trim() ||
    user.email.split("@")[0] ||
    user.email;

  async function handleLogout() {
    setBusy(true);
    try {
      await logout();
    } finally {
      setBusy(false);
      setOpen(false);
      nav("/login", { replace: true });
    }
  }

  return (
    <div className="relative">
      <button
        onClick={() => setOpen((v) => !v)}
        onBlur={() => {
          // Defer close so click events on menu items still fire.
          window.setTimeout(() => setOpen(false), 150);
        }}
        className={cls(
          "inline-flex items-center gap-1.5 px-2 py-1 rounded-md text-[12.5px] transition-colors",
          open
            ? "bg-brand-50 text-brand-700"
            : "text-slate-600 hover:bg-slate-100 hover:text-slate-900",
        )}
        aria-haspopup="menu"
        aria-expanded={open}
      >
        <span className="h-6 w-6 rounded-full bg-brand-100 text-brand-700 flex items-center justify-center text-[11px] font-semibold">
          {label.charAt(0).toUpperCase()}
        </span>
        <span className="max-w-[140px] truncate">{label}</span>
      </button>
      {open && (
        <div
          role="menu"
          className="absolute right-0 mt-1 w-56 bg-white border border-slate-200 rounded-md shadow-lg overflow-hidden z-50"
          onMouseDown={(e) => e.preventDefault()} // keep button focused so blur->close happens after click
        >
          <div className="px-3 py-2.5 border-b border-slate-100 text-[12.5px]">
            <div className="text-slate-900 font-medium truncate flex items-center gap-1.5">
              <UserIcon size={12} className="text-slate-400" />
              {label}
            </div>
            <div className="text-[11.5px] text-slate-500 truncate mt-0.5">
              {user.email}
            </div>
          </div>
          <button
            onClick={handleLogout}
            disabled={busy}
            className="w-full text-left px-3 py-2 text-[12.5px] text-slate-700 hover:bg-slate-50 disabled:opacity-50 inline-flex items-center gap-1.5"
          >
            <LogOut size={12} />
            {busy ? "登出中…" : "登出"}
          </button>
        </div>
      )}
    </div>
  );
}

function NavTab({
  to,
  end,
  icon,
  label,
}: {
  to: string;
  end?: boolean;
  icon: React.ReactNode;
  label: string;
}) {
  return (
    <NavLink
      to={to}
      end={end}
      className={({ isActive }) =>
        cls(
          "flex items-center gap-1.5 px-3 py-1.5 rounded-md text-[13px] transition-colors",
          isActive
            ? "bg-brand-50 text-brand-700 font-medium"
            : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
        )
      }
    >
      {icon}
      {label}
    </NavLink>
  );
}
