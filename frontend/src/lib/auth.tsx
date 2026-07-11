// ============================================================================
// AuthProvider — global auth state for the SPA.
//
// Responsibilities:
//   - Hydrate the session on first mount: if a token sits in localStorage
//     we call /api/auth/me to confirm it's still valid and pull the user.
//   - Expose login / register / logout actions plus the current user.
//   - Listen for "session invalidated" events from authedFetch (via
//     onAuthInvalidated) and drop local state + redirect to /login when
//     the server starts rejecting the current token.
//   - Provide a route-guard helper component RequireAuth to gate the
//     authenticated routes (history / result / etc.).
// ============================================================================

import {
  ReactNode,
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { Navigate, useLocation } from "react-router-dom";
import {
  AuthResponse,
  UserPublic,
  getAuthToken,
  getMe,
  login as apiLogin,
  logout as apiLogout,
  logoutEverywhere as apiLogoutEverywhere,
  onAuthInvalidated,
  register as apiRegister,
  setAuthToken,
} from "./api";

interface AuthContextValue {
  /** ``null`` while we're still hydrating; ``undefined`` once we know the
   *  user isn't logged in. */
  user: UserPublic | null | undefined;
  /** Whether the initial /me hydration request has finished. */
  ready: boolean;
  /** Convenience flag — same as ``user != null``. */
  authenticated: boolean;
  login: (email: string, password: string) => Promise<UserPublic>;
  register: (
    email: string,
    password: string,
    displayName?: string,
  ) => Promise<UserPublic>;
  logout: () => Promise<void>;
  logoutEverywhere: () => Promise<void>;
  /** Update the cached user (e.g. after a profile edit elsewhere). */
  setUser: (u: UserPublic | undefined) => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside <AuthProvider>");
  }
  return ctx;
}

export function AuthProvider({ children }: { children: ReactNode }) {
  // ``null`` = still hydrating, ``undefined`` = confirmed logged-out,
  // ``UserPublic`` = logged-in. Splitting null from undefined avoids the
  // first-render flash where guarded routes would briefly redirect to
  // /login before the /me check finishes.
  const [user, setUserState] = useState<UserPublic | null | undefined>(null);
  const [ready, setReady] = useState(false);
  // Mount guard so the async hydration doesn't try to setState after
  // unmount during HMR / fast-refresh.
  const mountedRef = useRef(true);

  // ---- Initial hydration ---------------------------------------------------
  useEffect(() => {
    mountedRef.current = true;
    const tok = getAuthToken();
    if (!tok) {
      setUserState(undefined);
      setReady(true);
      return () => {
        mountedRef.current = false;
      };
    }
    let cancelled = false;
    getMe()
      .then((u) => {
        if (cancelled || !mountedRef.current) return;
        setUserState(u);
      })
      .catch(() => {
        // 401 already cleared the token via onAuthInvalidated; any other
        // failure (network error / 500) is treated the same — drop to
        // logged-out so the user can re-auth instead of seeing a stuck
        // loading screen.
        if (!cancelled && mountedRef.current) {
          setUserState(undefined);
        }
      })
      .finally(() => {
        if (!cancelled && mountedRef.current) setReady(true);
      });
    return () => {
      cancelled = true;
      mountedRef.current = false;
    };
  }, []);

  // ---- Server-driven invalidation -----------------------------------------
  useEffect(() => {
    onAuthInvalidated(() => {
      // Token is no longer accepted (revoked / expired / DB wiped). Clear
      // local state — guarded routes will Navigate to /login automatically.
      setAuthToken("");
      if (mountedRef.current) {
        setUserState(undefined);
      }
    });
    return () => onAuthInvalidated(null);
  }, []);

  // ---- Actions -------------------------------------------------------------
  const persistAuth = useCallback((resp: AuthResponse): UserPublic => {
    setAuthToken(resp.token);
    setUserState(resp.user);
    return resp.user;
  }, []);

  const login = useCallback(
    async (email: string, password: string): Promise<UserPublic> => {
      const resp = await apiLogin(email, password);
      return persistAuth(resp);
    },
    [persistAuth],
  );

  const register = useCallback(
    async (
      email: string,
      password: string,
      displayName?: string,
    ): Promise<UserPublic> => {
      const resp = await apiRegister(email, password, displayName);
      return persistAuth(resp);
    },
    [persistAuth],
  );

  const logout = useCallback(async () => {
    try {
      await apiLogout();
    } catch {
      // Network failure shouldn't keep the UI logged in — fall through to
      // local cleanup either way.
    }
    setAuthToken("");
    setUserState(undefined);
  }, []);

  const logoutEverywhere = useCallback(async () => {
    try {
      await apiLogoutEverywhere();
    } catch {
      /* fall through to local cleanup */
    }
    setAuthToken("");
    setUserState(undefined);
  }, []);

  const setUser = useCallback((u: UserPublic | undefined) => {
    setUserState(u);
  }, []);

  const value = useMemo<AuthContextValue>(
    () => ({
      user,
      ready,
      authenticated: !!user,
      login,
      register,
      logout,
      logoutEverywhere,
      setUser,
    }),
    [user, ready, login, register, logout, logoutEverywhere, setUser],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

/** Route guard: redirects to /login when the user isn't authenticated.
 *  Renders nothing while the initial /me hydration is still in flight to
 *  avoid the brief flash-of-redirect on page reload. */
export function RequireAuth({ children }: { children: ReactNode }) {
  const { user, ready } = useAuth();
  const location = useLocation();
  if (!ready) {
    return (
      <div className="max-w-3xl mx-auto p-12 text-center text-slate-400 text-sm">
        加载中…
      </div>
    );
  }
  if (!user) {
    // Stash the requested URL so /login can bounce back here on success.
    return <Navigate to="/login" state={{ from: location }} replace />;
  }
  return <>{children}</>;
}
