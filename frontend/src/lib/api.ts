// =============================================================================
// HTTP + SSE client for the contract-analyzer backend.
//
// Wire shapes mirror ``backend/app/schemas.py``. When adding fields, update
// both sides together — the React views depend on the TypeScript types
// here being accurate at runtime, not just at compile time.
// =============================================================================

export type TaskStatus =
  | "pending"
  | "processing"
  | "done"
  | "failed"
  | "cancelled";

// ---------------------------------------------------------------------------
// Contract review domain
// ---------------------------------------------------------------------------

/** One signer / counterparty. */
export interface Party {
  name?: string;          // "北京 XX 科技有限公司" / "张三"
  role?: string;          // 甲方 / 乙方 / 出租人 / 承租人 / 雇主 / 雇员 / ...
  nature?: string;        // 自然人 / 法人 / 个体户 / ...
  /** Whether the user identified this party as themself (for fairness framing). */
  is_user?: boolean;
}

/** Top-level facts about the contract — the at-a-glance card. */
export interface ContractOverview {
  contract_type?: string;          // 房屋租赁 / 劳动 / 借款 / 服务 / NDA / ...
  parties?: Party[];
  contract_value?: string;         // "月租 5000 元" / "总价 12 万元"
  contract_period?: string;        // "2025-01-01 至 2026-12-31"
  governing_law?: string;          // 默认 "中华人民共和国法律"
  jurisdiction?: string;           // 管辖法院 / 仲裁机构
  signing_date?: string;
  effective_date?: string;

  tldr?: string;                   // 一句话总评（含具体依据）
  overall_fairness?: string;       // 公平 / 略偏甲方 / 明显偏乙方 / ...
  risk_count_high?: number;
  risk_count_medium?: number;
  missing_count?: number;
}

export type RiskSeverity = "高" | "中" | "低" | "无";

/** A single clause-level finding. */
export interface ClauseAnalysis {
  clause_number?: string;          // "第 5 条" / "5.2"
  clause_title?: string;           // "违约责任"
  original_text?: string;          // 原文摘录

  /** 风险类型: 不公平 / 模糊 / 缺失 / 违法 / 违约不对等 / 无问题 */
  issue_type?: string;
  severity?: RiskSeverity;
  explanation?: string;            // 给非法律背景用户讲明白
  suggested_revision?: string;     // 建议改写文本（可直接复制）
  legal_basis?: string;            // 法律依据：民法典 第 X 条 / 劳动合同法 第 Y 条
}

/** A clause that this contract type *should* have but doesn't. */
export interface MissingClause {
  clause_name?: string;            // "押金退还期限" / "续租通知期"
  why_needed?: string;             // 为什么应该有
  suggested_text?: string;         // 建议补充原文
  severity?: RiskSeverity;
}

/** Full payload stored under ``Task.result_contract``. */
export interface ContractAnalysisResult {
  overview?: ContractOverview;
  clauses?: ClauseAnalysis[];
  missing_clauses?: MissingClause[];
  summary?: string;
}

// ---------------------------------------------------------------------------
// Figure / image attachments (floor plans, equipment lists, signature pages)
// ---------------------------------------------------------------------------

export interface FigureAnalysis {
  what_shows: string;
  relevance: string;
  key_insight: string;
  /** "核心" | "重要" | "辅助" */
  importance: string;
}

export interface FigureMeta {
  number: number;
  caption: string;
  page: number;
  file_name: string;
  width: number;
  height: number;
  /** True when the PNG was rasterised (vector fallback). */
  rendered: boolean;
  analysis?: FigureAnalysis;
}

// ---------------------------------------------------------------------------
// Task DTOs
// ---------------------------------------------------------------------------

export interface TaskBrief {
  id: string;
  filename: string;
  file_type: string;
  status: TaskStatus;
  created_at: string;
  updated_at: string;
  /** Detected contract type, mirrored from ``result_contract.overview``. */
  contract_type?: string | null;
  has_contract_review: boolean;
  risk_count_high: number;
  risk_count_medium: number;
  missing_count: number;
  tags: string[];
  starred: boolean;
}

export interface TaskDetail extends TaskBrief {
  original_text: string;
  error_msg: string;
  progress: Record<string, unknown>;
  result_figures: FigureMeta[];
  result_contract: ContractAnalysisResult;
}

// ---------------------------------------------------------------------------
// HTTP
// ---------------------------------------------------------------------------

const BASE = ""; // same-origin in production; vite dev proxy in dev

const AUTH_TOKEN_KEY = "contract-analyzer-token";

export function getAuthToken(): string {
  try {
    return localStorage.getItem(AUTH_TOKEN_KEY) || "";
  } catch {
    return "";
  }
}

export function setAuthToken(t: string): void {
  try {
    if (t.trim()) localStorage.setItem(AUTH_TOKEN_KEY, t.trim());
    else localStorage.removeItem(AUTH_TOKEN_KEY);
  } catch {
    /* ignore quota / private mode errors */
  }
}

/**
 * Subscribe to "auth was just invalidated by the server" events. Used by
 * ``AuthProvider`` to redirect the user to /login when an authenticated
 * call returns 401 (e.g. session was revoked elsewhere). The handler
 * receives the URL that triggered the 401 so callers can decide whether
 * to log it / show a toast.
 */
export type AuthInvalidatedHandler = (url: string) => void;
let _onAuthInvalidated: AuthInvalidatedHandler | null = null;
export function onAuthInvalidated(h: AuthInvalidatedHandler | null): void {
  _onAuthInvalidated = h;
}

/** fetch() wrapper that auto-injects ``X-Auth-Token``. On 401 it fires
 *  the ``onAuthInvalidated`` hook so AuthProvider can drop local state
 *  and redirect to /login — no more window.prompt. The returned
 *  Response is still passed through to the caller so handle() can
 *  surface the server's friendly error message. */
async function authedFetch(
  input: string,
  init: RequestInit = {}
): Promise<Response> {
  const tok = getAuthToken();
  const headers = new Headers(init.headers || {});
  if (tok) headers.set("X-Auth-Token", tok);
  const resp = await fetch(input, { ...init, headers });
  if (resp.status === 401) {
    // Don't fire on /api/auth/login or /register (those legitimately 401
    // on bad creds and the user is already on the auth pages).
    const url = typeof input === "string" ? input : "";
    if (!/\/api\/auth\/(login|register)\b/.test(url)) {
      try {
        _onAuthInvalidated?.(url);
      } catch {
        /* swallow handler errors */
      }
    }
  }
  return resp;
}

async function handle<T>(resp: Response): Promise<T> {
  if (!resp.ok) {
    let detail = `${resp.status} ${resp.statusText}`;
    try {
      const j = await resp.json();
      if (j?.detail) detail = j.detail;
    } catch {
      // ignore
    }
    throw new Error(detail);
  }
  return (await resp.json()) as T;
}

export interface CreateTaskResult {
  id: string;
  status: TaskStatus;
  /** True when the upload matched a previously-analysed task. */
  deduped: boolean;
}

export async function createTaskFromFile(
  file: File,
  opts: { force?: boolean; onProgress?: (loaded: number, total: number) => void } = {}
): Promise<CreateTaskResult> {
  const fd = new FormData();
  fd.append("file", file);
  if (opts.force) fd.append("force", "true");
  return new Promise<CreateTaskResult>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${BASE}/api/tasks`);
    const tok = getAuthToken();
    if (tok) xhr.setRequestHeader("X-Auth-Token", tok);
    if (opts.onProgress) {
      xhr.upload.onprogress = (e: ProgressEvent) => {
        if (e.lengthComputable) {
          opts.onProgress!(e.loaded, e.total);
        }
      };
    }
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          resolve(JSON.parse(xhr.responseText) as CreateTaskResult);
        } catch (err) {
          reject(err);
        }
      } else {
        let detail = `${xhr.status} ${xhr.statusText}`;
        try {
          const j = JSON.parse(xhr.responseText);
          if (j?.detail) detail = j.detail;
        } catch {
          /* ignore */
        }
        reject(new Error(detail));
      }
    };
    xhr.onerror = () => reject(new Error("上传网络错误"));
    xhr.onabort = () => reject(new Error("上传已取消"));
    xhr.send(fd);
  });
}

export async function createTaskFromText(
  text: string,
  opts: { force?: boolean } = {}
): Promise<CreateTaskResult> {
  const fd = new FormData();
  fd.append("text", text);
  if (opts.force) fd.append("force", "true");
  const resp = await authedFetch(`${BASE}/api/tasks`, { method: "POST", body: fd });
  return handle(resp);
}

export async function listTasks(limit = 50): Promise<TaskBrief[]> {
  const resp = await authedFetch(`${BASE}/api/tasks?limit=${limit}`);
  return handle<TaskBrief[]>(resp);
}

export interface PagedTasksResponse {
  items: TaskBrief[];
  total: number;
  offset: number;
  limit: number;
}

export async function listTasksPaged(opts: {
  offset?: number;
  limit?: number;
  q?: string;
  status?: string;
  fileType?: string;
  tag?: string;
  starred?: boolean;
}): Promise<PagedTasksResponse> {
  const p = new URLSearchParams();
  if (opts.offset != null) p.set("offset", String(opts.offset));
  if (opts.limit != null) p.set("limit", String(opts.limit));
  if (opts.q) p.set("q", opts.q);
  if (opts.status) p.set("status", opts.status);
  if (opts.fileType) p.set("file_type", opts.fileType);
  if (opts.tag) p.set("tag", opts.tag);
  if (opts.starred != null) p.set("starred", String(opts.starred));
  const resp = await authedFetch(`${BASE}/api/tasks/page?${p.toString()}`);
  return handle<PagedTasksResponse>(resp);
}

export interface TagInfo {
  tag: string;
  count: number;
}

export async function listAllTags(): Promise<TagInfo[]> {
  const resp = await authedFetch(`${BASE}/api/tasks/tags`);
  return handle<TagInfo[]>(resp);
}

export async function updateTaskTags(
  id: string,
  tags: string[],
): Promise<TaskBrief> {
  const resp = await authedFetch(`${BASE}/api/tasks/${id}/tags`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ tags }),
  });
  return handle<TaskBrief>(resp);
}

export async function setTaskStarred(
  id: string,
  starred: boolean,
): Promise<TaskBrief> {
  const resp = await authedFetch(`${BASE}/api/tasks/${id}/star`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ starred }),
  });
  return handle<TaskBrief>(resp);
}

/** Mark which contract party is the user (for perspective-aware summary).
 *
 * Pass ``null`` to clear the choice. The returned ``TaskDetail`` has
 * the updated ``result_contract.overview.parties[i].is_user`` flag.
 * The summary itself is **not** regenerated automatically — the caller
 * typically follows this with a ``rerunTask(id, { stages: ["contract_review"] })``
 * if they want the analysis to switch sides. */
export async function setTaskPerspective(
  id: string,
  partyIndex: number | null,
): Promise<TaskDetail> {
  const resp = await authedFetch(`${BASE}/api/tasks/${id}/perspective`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ party_index: partyIndex }),
  });
  return handle<TaskDetail>(resp);
}

// ---------------------------------------------------------------------------
// Public sharing
// ---------------------------------------------------------------------------

export interface ShareInfo {
  share_token: string | null;
}

export interface SharedTask {
  id: string;
  filename: string;
  file_type: string;
  created_at: string;
  contract_type?: string | null;
  has_contract_review: boolean;
  risk_count_high: number;
  risk_count_medium: number;
  missing_count: number;
  result_figures: FigureMeta[];
  result_contract: ContractAnalysisResult;
}

export async function createShare(id: string): Promise<ShareInfo> {
  const resp = await authedFetch(`${BASE}/api/tasks/${id}/share`, {
    method: "POST",
  });
  return handle<ShareInfo>(resp);
}

export async function revokeShare(id: string): Promise<ShareInfo> {
  const resp = await authedFetch(`${BASE}/api/tasks/${id}/share`, {
    method: "DELETE",
  });
  return handle<ShareInfo>(resp);
}

export async function fetchSharedTask(token: string): Promise<SharedTask> {
  // Bare fetch — share links should work in incognito tabs.
  const resp = await fetch(`${BASE}/api/share/${encodeURIComponent(token)}`);
  return handle<SharedTask>(resp);
}

export async function getTask(id: string): Promise<TaskDetail> {
  const resp = await authedFetch(`${BASE}/api/tasks/${id}`);
  return handle<TaskDetail>(resp);
}

/** Build the URL for a specific extracted attachment image. */
export function figureUrl(taskId: string, fileName: string): string {
  const tok = getAuthToken();
  const base = `${BASE}/api/tasks/${taskId}/figures/${encodeURIComponent(fileName)}`;
  return tok ? `${base}?token=${encodeURIComponent(tok)}` : base;
}

/** URL of the raw uploaded contract file — used by the side-by-side viewer. */
export function taskFileUrl(id: string): string {
  const tok = getAuthToken();
  return tok
    ? `${BASE}/api/tasks/${id}/file?token=${encodeURIComponent(tok)}`
    : `${BASE}/api/tasks/${id}/file`;
}

/**
 * Download the server-rendered analysis report in the requested format.
 *
 * Server returns the binary inline as ``Content-Disposition: attachment``
 * with a UTF-8-encoded filename, but we still need to consume the
 * response client-side so the auth token can be sent in the header
 * (a plain ``<a href>`` to the URL would skip it). We pull the blob,
 * synthesize a temporary anchor, and click it programmatically.
 *
 * Throws if the server returns a non-2xx (e.g. 409 when the task isn't
 * yet ``done``) so callers can surface a sensible error message.
 */
export async function downloadTaskReport(
  id: string,
  format: "docx" | "pdf",
  filenameHint?: string,
): Promise<void> {
  const resp = await authedFetch(`${BASE}/api/tasks/${id}/export/${format}`);
  if (!resp.ok) {
    throw new Error(await resp.text());
  }
  // Try to recover the server-suggested filename from
  // ``Content-Disposition``. Fall back to the caller's hint or a generic
  // one. Format precedence: ``filename*=UTF-8''<percent-encoded>`` over
  // ``filename="..."`` (RFC 5987).
  let filename = filenameHint
    ? `${filenameHint.replace(/\.[^.]*$/, "")}.${format}`
    : `contract-review.${format}`;
  const cd = resp.headers.get("content-disposition") || "";
  const utf8Match = cd.match(/filename\*=UTF-8''([^;]+)/i);
  const asciiMatch = cd.match(/filename="?([^";]+)"?/i);
  if (utf8Match) {
    try {
      filename = decodeURIComponent(utf8Match[1]);
    } catch {
      /* keep fallback */
    }
  } else if (asciiMatch) {
    filename = asciiMatch[1];
  }
  const blob = await resp.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  // Free the blob URL on next tick so the click handler's navigation
  // has a chance to start.
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function deleteTask(id: string): Promise<void> {
  const resp = await authedFetch(`${BASE}/api/tasks/${id}`, { method: "DELETE" });
  if (!resp.ok && resp.status !== 204) {
    throw new Error(await resp.text());
  }
}

/** Optional whitelist of pipeline stages to re-run. */
export type RerunStage = "figures" | "contract_review" | "figures_analysis";

export async function rerunTask(
  id: string,
  opts: { stages?: RerunStage[] } = {},
): Promise<{ id: string; status: TaskStatus }> {
  const qs =
    opts.stages && opts.stages.length > 0
      ? `?stage=${encodeURIComponent(opts.stages.join(","))}`
      : "";
  const resp = await authedFetch(`${BASE}/api/tasks/${id}/rerun${qs}`, {
    method: "POST",
  });
  return handle(resp);
}

export async function cancelTask(id: string): Promise<{ id: string; status: TaskStatus }> {
  const resp = await authedFetch(`${BASE}/api/tasks/${id}/cancel`, { method: "POST" });
  return handle(resp);
}

// ---------------------------------------------------------------------------
// Q&A
// ---------------------------------------------------------------------------

export interface AskStreamCallbacks {
  onStart?: (info: { model: string; reasoning: boolean }) => void;
  onReasoningDelta?: (chunk: string) => void;
  onDelta: (chunk: string) => void;
  onDone: (full: string) => void;
  onError: (msg: string) => void;
}

export interface AskStreamOptions {
  /** Use ``DEEPSEEK_REASONER_MODEL`` when true. */
  reasoning?: boolean;
}

export function askTaskStream(
  taskId: string,
  question: string,
  cbs: AskStreamCallbacks,
  opts: AskStreamOptions = {},
): () => void {
  const ctrl = new AbortController();
  const tok = getAuthToken();
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (tok) headers["X-Auth-Token"] = tok;
  const reasoning = !!opts.reasoning;

  (async () => {
    try {
      const resp = await fetch(`${BASE}/api/tasks/${taskId}/ask/stream`, {
        method: "POST",
        headers,
        body: JSON.stringify({ question, reasoning }),
        signal: ctrl.signal,
      });
      if (resp.status === 404) {
        // Transparent fallback to the non-stream endpoint.
        try {
          const fallback = await askTask(taskId, question, { reasoning });
          if (fallback.reasoning && cbs.onReasoningDelta) {
            cbs.onReasoningDelta(fallback.reasoning);
          }
          cbs.onDone((fallback.answer || "").trim());
        } catch (e) {
          cbs.onError((e as Error)?.message || "提问失败");
        }
        return;
      }
      if (!resp.ok || !resp.body) {
        let detail = `${resp.status}`;
        try {
          const j = await resp.json();
          if (j?.detail) detail = j.detail;
        } catch {
          /* ignore */
        }
        cbs.onError(detail);
        return;
      }
      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let full = "";
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() ?? "";
        for (const line of lines) {
          const t = line.trim();
          if (!t) continue;
          try {
            const obj = JSON.parse(t) as {
              start?: { model?: string; reasoning?: boolean };
              reasoning_delta?: string;
              delta?: string;
              done?: boolean;
              error?: string;
            };
            if (obj.error) {
              cbs.onError(obj.error);
              return;
            }
            if (obj.start && cbs.onStart) {
              cbs.onStart({
                model: obj.start.model ?? "",
                reasoning: !!obj.start.reasoning,
              });
            }
            if (obj.reasoning_delta && cbs.onReasoningDelta) {
              cbs.onReasoningDelta(obj.reasoning_delta);
            }
            if (obj.delta) {
              full += obj.delta;
              cbs.onDelta(obj.delta);
            }
            if (obj.done) {
              cbs.onDone(full);
              return;
            }
          } catch {
            // malformed frame — ignore and keep going
          }
        }
      }
      cbs.onDone(full);
    } catch (e) {
      if ((e as { name?: string })?.name === "AbortError") return;
      cbs.onError((e as Error)?.message || "网络错误");
    }
  })();

  return () => ctrl.abort();
}

export interface AskResponse {
  answer: string;
  reasoning: string;
  model: string;
}

export async function askTask(
  id: string,
  question: string,
  opts: { reasoning?: boolean } = {},
): Promise<AskResponse> {
  const resp = await authedFetch(`${BASE}/api/tasks/${id}/ask`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      question,
      reasoning: !!opts.reasoning,
    }),
  });
  const raw = await handle<{
    answer: string;
    reasoning?: string;
    model?: string;
  }>(resp);
  return {
    answer: raw.answer || "",
    reasoning: raw.reasoning || "",
    model: raw.model || "",
  };
}

export async function getHealth(): Promise<{
  status: string;
  deepseek_configured: boolean;
  version: string;
}> {
  const resp = await fetch(`${BASE}/api/health`);
  return handle(resp);
}

// ---------------------------------------------------------------------------
// SSE
// ---------------------------------------------------------------------------

/** Snapshot SSE event sent on initial connection / reconnect. */
export type StreamSnapshot = Partial<TaskDetail> & {
  event?: string;
  task_id?: string;
};

export interface StreamCallbacks {
  onSnapshot?: (data: StreamSnapshot) => void;
  onStageStart?: (stage: string, label: string) => void;
  onStageDone?: (stage: string, data: unknown) => void;
  onStageError?: (stage: string, message: string) => void;
  /** Fires when the contract overview is ready (parties / type / tldr). */
  onContractOverviewDone?: (data: ContractOverview) => void;
  /** Fires for each clause-level finding as the analyzer walks the contract. */
  onContractClauseDone?: (data: ClauseAnalysis) => void;
  /** Fires once the synthesised user-facing summary is ready. */
  onContractSummaryDone?: (data: { summary: string }) => void;
  onDone?: () => void;
  onFailed?: (message: string) => void;
  onError?: (err: Event) => void;
}

export function streamTask(taskId: string, cbs: StreamCallbacks): () => void {
  const tok = getAuthToken();
  const url = tok
    ? `${BASE}/api/tasks/${taskId}/stream?token=${encodeURIComponent(tok)}`
    : `${BASE}/api/tasks/${taskId}/stream`;
  const es = new EventSource(url);

  const safeParse = (raw: string): any => {
    try {
      return JSON.parse(raw);
    } catch {
      return {};
    }
  };

  es.addEventListener("snapshot", (e: MessageEvent) => {
    const d = safeParse(e.data);
    cbs.onSnapshot?.(d);
  });
  es.addEventListener("stage_start", (e: MessageEvent) => {
    const d = safeParse(e.data);
    cbs.onStageStart?.(d.stage, d.label);
  });
  es.addEventListener("stage_done", (e: MessageEvent) => {
    const d = safeParse(e.data);
    cbs.onStageDone?.(d.stage, d.data);
  });
  es.addEventListener("stage_error", (e: MessageEvent) => {
    const d = safeParse(e.data);
    cbs.onStageError?.(d.stage, d.message ?? "");
  });
  es.addEventListener("contract_overview_done", (e: MessageEvent) => {
    const d = safeParse(e.data);
    cbs.onContractOverviewDone?.(d.data ?? {});
  });
  es.addEventListener("contract_clause_done", (e: MessageEvent) => {
    const d = safeParse(e.data);
    cbs.onContractClauseDone?.(d.data ?? {});
  });
  es.addEventListener("contract_summary_done", (e: MessageEvent) => {
    const d = safeParse(e.data);
    cbs.onContractSummaryDone?.(d.data ?? { summary: "" });
  });
  es.addEventListener("done", () => cbs.onDone?.());
  es.addEventListener("failed", (e: MessageEvent) => {
    const d = safeParse(e.data);
    cbs.onFailed?.(d.message ?? "");
  });
  es.addEventListener("end", () => {
    es.close();
  });
  es.onerror = (e) => {
    cbs.onError?.(e);
    es.close();
  };

  return () => es.close();
}

// ============================================================================
// Auth (P0-1)
// ============================================================================

export interface UserPublic {
  id: string;
  email: string;
  display_name: string;
  is_active: boolean;
  created_at: string;
}

export interface AuthResponse {
  token: string;
  user: UserPublic;
}

/** Register a new account and immediately auto-login. Server returns a
 *  fresh session token plus the public user payload. The caller is
 *  responsible for ``setAuthToken(resp.token)`` and updating any
 *  in-memory auth state. */
export async function register(
  email: string,
  password: string,
  displayName?: string,
): Promise<AuthResponse> {
  const resp = await authedFetch(`${BASE}/api/auth/register`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      email,
      password,
      display_name: displayName ?? null,
    }),
  });
  return handle<AuthResponse>(resp);
}

/** Verify credentials, get a session token. Same response shape as
 *  ``register`` so the frontend's success path is identical. */
export async function login(
  email: string,
  password: string,
): Promise<AuthResponse> {
  const resp = await authedFetch(`${BASE}/api/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password }),
  });
  return handle<AuthResponse>(resp);
}

/** Revoke the current session. Backend returns 204; we resolve the
 *  promise either way so callers can safely ``await`` without
 *  branching on the body. */
export async function logout(): Promise<void> {
  const resp = await authedFetch(`${BASE}/api/auth/logout`, {
    method: "POST",
  });
  if (!resp.ok && resp.status !== 204) {
    throw new Error(await resp.text());
  }
}

/** Revoke every session this user owns (e.g. compromised laptop). */
export async function logoutEverywhere(): Promise<void> {
  const resp = await authedFetch(`${BASE}/api/auth/logout-all`, {
    method: "POST",
  });
  if (!resp.ok && resp.status !== 204) {
    throw new Error(await resp.text());
  }
}

/** Whoami — used by AuthProvider to rehydrate auth state on page reload
 *  (token lives in localStorage, but we still need to confirm it's
 *  valid + recover the email / display name). */
export async function getMe(): Promise<UserPublic> {
  const resp = await authedFetch(`${BASE}/api/auth/me`);
  return handle<UserPublic>(resp);
}

export async function changePassword(
  oldPassword: string,
  newPassword: string,
): Promise<void> {
  const resp = await authedFetch(`${BASE}/api/auth/change-password`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      old_password: oldPassword,
      new_password: newPassword,
    }),
  });
  if (!resp.ok && resp.status !== 204) {
    throw new Error(await resp.text());
  }
}
