const TOKEN_STORAGE_KEY = "chat_archive_bearer_token";

export interface DesktopBridgeInfo {
  isDesktop: boolean;
  version: string;
  port: number;
  dataDir: string;
  closeToTray: boolean;
  hideExcerpts?: boolean;
  themeMode?: "system" | "light" | "dark";
  appearance?: unknown;
  titleBarHeight?: number;
  token: string;
}

export interface DesktopBridge {
  getInfo: () => Promise<DesktopBridgeInfo>;
  pickDirectory: (title?: string) => Promise<string | null>;
  pickFile?: (title?: string) => Promise<string | null>;
  setDataDir: (dir: string) => Promise<{ ok: boolean; dataDir: string; port?: number }>;
  setCloseToTray: (enabled: boolean) => Promise<{ ok: boolean; closeToTray: boolean }>;
  setHideExcerpts?: (hidden: boolean) => Promise<void>;
  setTheme?: (mode: "system" | "light" | "dark", appearance: import("./appearance").Appearance, chrome: Record<"light"|"dark",string>) => Promise<{ ok: boolean; themeMode: string }>;
  getWindowState?: () => Promise<{ isMaximized: boolean; bounds: { x: number; y: number; width: number; height: number } | null; titleBarHeight: number }>;
  toggleMaximize?: () => Promise<{ isMaximized: boolean }>;
  openPath: (targetPath: string) => Promise<void>;
  onNavigateBack?: (listener: () => void) => () => void;
}

declare global {
  interface Window {
    desktopBridge?: DesktopBridge;
  }
}

let cachedDesktopToken = "";
let cachedDesktopBaseUrl = "";

export function isDesktopEnv(): boolean {
  return Boolean(window.desktopBridge);
}

export async function initDesktopAuth(): Promise<boolean> {
  if (!window.desktopBridge) {
    return Boolean(getStoredToken());
  }
  const info = await window.desktopBridge.getInfo();
  if (info?.token) {
    cachedDesktopToken = info.token.trim();
    if (info.port) {
      cachedDesktopBaseUrl = `http://127.0.0.1:${info.port}`;
    }
    return true;
  }
  return false;
}

export function getStoredToken(): string {
  return cachedDesktopToken || localStorage.getItem(TOKEN_STORAGE_KEY) || "";
}

export function setStoredToken(token: string): void {
  localStorage.setItem(TOKEN_STORAGE_KEY, token.trim());
}

function buildUrl(path: string): string {
  if (cachedDesktopBaseUrl) {
    return `${cachedDesktopBaseUrl}/api${path}`;
  }
  return `/api${path}`;
}

export async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  if (!cachedDesktopToken && window.desktopBridge) {
    await initDesktopAuth();
  }
  const token = getStoredToken();
  const headers = new Headers(init.headers || {});
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const res = await fetch(buildUrl(path), { ...init, headers });
  if (!res.ok) {
    const text = await res.text();
    let friendly = "";
    try {
      const parsed = JSON.parse(text);
      if (parsed && typeof parsed.detail === "string" && parsed.detail.trim()) {
        friendly = parsed.detail.trim();
      }
    } catch {
      // non-JSON response body
    }
    throw new Error(friendly || `${res.status} ${res.statusText}: ${text}`);
  }
  return res.json() as Promise<T>;
}

export async function fetchMediaObjectUrl(
  relPath: string,
  signal?: AbortSignal
): Promise<string> {
  if (!cachedDesktopToken && window.desktopBridge) {
    await initDesktopAuth();
  }
  const token = getStoredToken();
  const res = await fetch(buildUrl(`/media/${relPath}`), {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    signal,
  });
  if (!res.ok) {
    throw new Error(`Media load failed: ${res.status}`);
  }
  const blob = await res.blob();
  return URL.createObjectURL(blob);
}
