import { ReportMoments, SpeakerRanking, drawerPeriod } from "./components/ReportMoments";
import { ActivityTrend } from "./components/ActivityTrend";
import { ChoiceMenu } from "./components/ChoiceMenu";
import { WordBars, dates, type JumpContext } from "./components/ReportDrilldown";
import { OriginalThread, type OriginalSource } from "./components/OriginalThread";
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, MotionConfig, motion, useReducedMotion } from "motion/react";
import {
  ArrowLeft,
  Bookmark, BookmarkCheck, PanelLeft, MessageCircle, Settings, Eye, EyeOff, ArrowDown,
  Archive,
  BarChart3,
  ChevronRight,
  Clock,
  Copy,
  Crosshair,
  Database,
  Download,
  FileSpreadsheet,
  FileText,
  Info,
  Menu,
  MessageSquare,
  Palette,
  Moon,
  MoreHorizontal,
  Plus,
  RefreshCw,
  Search,
  SlidersHorizontal,
  Sparkles,
  Sun,
  Users,
  X,
} from "lucide-react";
import { apiFetch, getStoredToken, initDesktopAuth, isDesktopEnv, setStoredToken } from "./api";
import {
  clearAllSessionCache,
  getCachedMessages,
  getCachedReport,
  getCachedReportMedia,
  getCachedSenders,
  getCachedSyncHealth,
  invalidateConversationCache,
  invalidateReportCaches,
  setCachedMessages,
  setCachedReport,
  setCachedReportMedia,
  setCachedSenders,
  setCachedSyncHealth,
  syncConversationsCache,
} from "./sessionCache";
import { Portrait } from "./components/Portrait";
import "./reader.css";
import { ActivityHeatmaps } from "./components/ActivityHeatmaps";
import { AiAssistantPanel, type AiPanelState } from "./components/AiAssistantPanel";
import { CollectorPanel } from "./components/CollectorPanel";
import {
  ConversationDetailDrawer,
  ConversationDrawerInfo,
} from "./components/ConversationDetailDrawer";
import { CrossPlatformPanel, type CrossPlatformState } from "./components/CrossPlatformPanel";
import { DataBackupPanel } from "./components/DataBackupPanel";
import { DateRangeControl } from "./components/DateControl";
import { EChartBox } from "./components/EChartBox";
import {
  HeatmapDetailDrawer,
  type HeatmapDrawerQuery,
} from "./components/HeatmapDetailDrawer";
import { MediaItem, MediaThumb } from "./components/MediaThumb";
import { PersonalReportPanel, type PersonalReportState } from "./components/PersonalReportPanel";
import { Reveal } from "./components/Reveal";
import { SchedulerPanel } from "./components/SchedulerPanel";
import { SyncHealthDetail, SyncStatusBar } from "./components/SyncStatusBar";
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
  ContextMenuSub,
  ContextMenuSubContent,
  ContextMenuSubTrigger,
  ContextMenuTrigger,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
  IconActionButton,
  Popover,
  PopoverContent,
  PopoverTrigger,
  StatusIndicator,
  TooltipProvider,
} from "./components/UiPrimitives";
import { ThemeProvider, useTheme } from "./theme";
import { pieColor } from "./appearance";
import { AppearancePanel, ChartPaint } from "./components/AppearancePanel";

const InteractionGraph = lazy(async () => {
  const { InteractionGraph } = await import("./components/InteractionGraph");
  return { default: InteractionGraph };
});

interface SyncHealthSummary {
  sync_status: "idle" | "ok" | "degraded" | "failed" | "auth_expired";
  gap_count: number;
  ready_media_count?: number;
  recovered_media_count?: number;
  pending_media_count: number;
  missing_local_media_count?: number;
  failed_media_count: number;
  warnings: Array<{ code: string; severity: string; message: string }>;
}

interface Conversation extends ConversationDrawerInfo {
  last_message?: string;
  last_message_ms?: number;
  available_years?: number[];
  sync_health?: SyncHealthSummary;
}

interface MessageItem {
  id: number;
  sender_uid: string;
  sender_name_snapshot: string;
  timestamp_ms: number;
  msg_type: string;
  content_text: string;
  status: string;
  media: MediaItem[];
}

interface BatchItem {
  id: number;
  platform: string | null;
  conversation_title: string | null;
  source_type: string;
  source_uri: string;
  is_repeat_package: number;
  total_records: number;
  inserted_count: number;
  matched_existing_count: number;
  changed_existing_count: number;
  ambiguous_count: number;
  media_referenced: number;
  media_ready: number;
  media_missing: number;
  media_pending?: number;
  media_orphan_files: number;
  error_message?: string | null;
  status: string;
  text_status?: string;
  media_status?: string;
  scan_complete?: number;
  created_at: string;
}

interface SearchHit {
  sender_uid: string;
  id: number;
  conversation_id: number;
  platform: string;
  conversation_title: string;
  sender_name_snapshot: string;
  timestamp_ms: number;
  msg_type: string;
  content_text: string;
  media?: MediaItem[];
}

const WEEKDAY_NAMES = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
const MSG_TYPE_OPTIONS: Array<[string, string]> = [
  ["", "全部类型"],
  ["text", "文本"],
  ["image", "图片"],
  ["voice", "语音"],
  ["video", "视频"],
  ["sticker", "表情"],
  ["file", "文件"],
  ["link", "链接/卡片"],
  ["forward", "合并转发"],
  ["system", "系统通知"],
];

type TabKey =
  | "bookmarks"
  | "messages"
  | "report"
  | "collect"
  | "search"
  | "persons"
  | "scheduler"
  | "ai"
  | "batches"
  | "backup";
type RangeMode = "all" | "year" | "custom";
type ExportFormat = "html" | "json" | "markdown" | "excel";

const TAB_TITLES: Record<TabKey, string> = {
  messages: "会话",
  bookmarks: "收藏",
  report: "统计与年度报告",
  collect: "直连同步",
  search: "全局检索",
  persons: "联系人合并",
  scheduler: "定时归档",
  ai: "AI 洞察与问答",
  batches: "归档记录",
  backup: "设置与备份",
};

function fmtCompactDate(ms: number | null): string {
  if (!ms || ms <= 0) return "";
  const today = fmtLocalYmd(Date.now());
  const date = fmtLocalYmd(ms);
  if (date === today) return fmtClockOrUnknown(ms).slice(0, 5);
  if (date === fmtLocalYmd(Date.now() - 86400000)) return "昨天";
  return date.slice(0, 4) === today.slice(0, 4) ? date.slice(5).replace("-", "/") : date.slice(2).replace(/-/g, "/");
}

function fmtLocalYmd(ms: number): string {
  const d = new Date(ms + 8 * 3600 * 1000);
  const y = d.getUTCFullYear();
  const m = String(d.getUTCMonth() + 1).padStart(2, "0");
  const day = String(d.getUTCDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function fmtLocalDateGroup(ms: number): string {
  if (!ms || ms <= 0) return "时间未知";
  const d = new Date(ms + 8 * 3600 * 1000);
  const y = d.getUTCFullYear();
  const m = String(d.getUTCMonth() + 1).padStart(2, "0");
  const day = String(d.getUTCDate()).padStart(2, "0");
  const wd = (d.getUTCDay() + 6) % 7;
  return `${y}-${m}-${day} · ${WEEKDAY_NAMES[wd]}`;
}

function fmtClockOrUnknown(ms: number): string {
  if (!ms || ms <= 0) return "时间未知";
  const d = new Date(ms + 8 * 3600 * 1000);
  return `${String(d.getUTCHours()).padStart(2, "0")}:${String(d.getUTCMinutes()).padStart(2, "0")}:${String(d.getUTCSeconds()).padStart(2, "0")}`;
}

function fmtDateTimeOrUnknown(ms: number): string {
  if (!ms || ms <= 0) return "时间未知";
  return `${fmtLocalYmd(ms)} ${fmtClockOrUnknown(ms)}`;
}

async function copyToClipboardSafe(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // fallback below
  }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}

const PRIMARY_NAV: Array<{ key: TabKey; label: string; Icon: any }> = [
  { key: "messages", label: "会话", Icon: MessageCircle },
  { key: "report", label: "报告", Icon: BarChart3 },
  { key: "collect", label: "同步", Icon: RefreshCw },
];

const SECONDARY_NAV: Array<{ key: TabKey; label: string; Icon: any }> = [
  { key: "search", label: "全局搜索", Icon: Search },
  { key: "bookmarks", label: "收藏", Icon: Bookmark },
  { key: "persons", label: "联系人合并", Icon: Users },
  { key: "scheduler", label: "定时任务", Icon: Clock },
  { key: "ai", label: "AI 问答", Icon: Sparkles },
  { key: "batches", label: "归档记录", Icon: Archive },
  { key: "backup", label: "设置与备份", Icon: Settings },
];

const CONSECUTIVE_GAP_MS = 5 * 60 * 1000;

function ChatArchiveShell() {
  const reduceMotion = useReducedMotion();
  const { panel, customize, resolvedTheme, setThemeMode, palette } = useTheme();

  const [tokenInput, setTokenInput] = useState(getStoredToken());
  const [authed, setAuthed] = useState(Boolean(getStoredToken()));
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [toastMsg, setToastMsg] = useState<string | null>(null);

  const [tab, setTab] = useState<TabKey>("collect");
  const [reportSubMode, setReportSubMode] = useState<"conversation" | "personal">("conversation");
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [selectedConvId, setSelectedConvId] = useState<number | null>(null);
  const [convSearch, setConvSearch] = useState("");
  const [convPlatformFilter, setConvPlatformFilter] = useState<"" | "wechat" | "qq">("");
  const [mobileConvOpen, setMobileConvOpen] = useState(false);
  const [compact, setCompact] = useState(() => window.innerWidth < 920);
  const [collapsed, setCollapsed] = useState(false);
  const [privateList, setPrivateList] = useState(() => localStorage.getItem("ca-hide-excerpts") === "1");
  const [bookmarks, setBookmarks] = useState<SearchHit[]>([]);
  const savedIds = useMemo(() => new Set(bookmarks.map(b => b.id)), [bookmarks]);
  const saving = useRef(new Set<number>());
  const [original, setOriginal] = useState<OriginalSource | null>(null);
  const closeOriginal = useCallback(() => setOriginal(null), []);
  const [returnStack, setReturnStack] = useState<Array<{
    label: string;
    tab: TabKey;
    reportSubMode: "conversation" | "personal";
    selectedConvId: number | null;
    range: { rangeMode: RangeMode; selectedYear: number | ""; startDate: string; endDate: string };
    scrollTop: number;
    personalState?: PersonalReportState | null;
    crossPlatformState?: CrossPlatformState | null;
    aiState?: AiPanelState | null;
  }>>([]);
  const [personalRestoreSeed, setPersonalRestoreSeed] = useState<PersonalReportState | null>(null);
  const [crossPlatformRestoreSeed, setCrossPlatformRestoreSeed] = useState<CrossPlatformState | null>(null);
  const [aiRestoreSeed, setAiRestoreSeed] = useState<AiPanelState | null>(null);
  const personalStateRef = useRef<PersonalReportState | null>(null);
  const crossPlatformStateRef = useRef<CrossPlatformState | null>(null);
  const aiStateRef = useRef<AiPanelState | null>(null);
  const skipScrollResetRef = useRef(false);
  const previousTab = useRef(tab);
  const pendingScrollRestoreRef = useRef<number | null>(null);
  const [advancedSearch, setAdvancedSearch] = useState(false);
  const [recent, setRecent] = useState<string[]>([]);
  const convInput = useRef<HTMLInputElement>(null);
  const bookmarkSeq = useRef(0);
  const dock = Boolean(panel && (tab === "report" || tab === "persons"));
  const paneOpen = compact ? mobileConvOpen : !collapsed;


  const [convLoading, setConvLoading] = useState(false);
  const [messages, setMessages] = useState<MessageItem[]>([]);
  const [msgTotal, setMsgTotal] = useState(0);
  const [msgOffset, setMsgOffset] = useState(0);
  const [msgSenders, setMsgSenders] = useState<
    Array<{ sender_uid: string; display_name: string; message_count: number }>
  >([]);
  const [msgQuery, setMsgQuery] = useState("");
  const [searchExpanded, setSearchExpanded] = useState(false);

  const [filterPopoverOpen, setFilterPopoverOpen] = useState(false);
  const [msgSenderUid, setMsgSenderUid] = useState("");
  const [msgTypeFilter, setMsgTypeFilter] = useState("");
  const [msgStartDate, setMsgStartDate] = useState("");
  const [msgEndDate, setMsgEndDate] = useState("");
  const [msgExactDate, setMsgExactDate] = useState("");
  const [msgWeekday, setMsgWeekday] = useState<number | null>(null);
  const [msgHour, setMsgHour] = useState<number | null>(null);
  const [msgYearFilter, setMsgYearFilter] = useState<number | "">("");
  const [msgHasMedia, setMsgHasMedia] = useState(false);

  const [batches, setBatches] = useState<BatchItem[]>([]);
  const [importPath, setImportPath] = useState("");
  const [importNotice, setImportNotice] = useState<string | null>(null);

  const [searchQuery, setSearchQuery] = useState("");
  const [searchPlatform, setSearchPlatform] = useState<"" | "wechat" | "qq">("");
  const [searchMsgType, setSearchMsgType] = useState("");
  const [searchYear, setSearchYear] = useState<number | "">("");
  const [searchStartDate, setSearchStartDate] = useState("");
  const [searchEndDate, setSearchEndDate] = useState("");
  const [searchDate, setSearchDate] = useState("");
  const [searchWeekday, setSearchWeekday] = useState<number | null>(null);
  const [searchHour, setSearchHour] = useState<number | null>(null);
  const [searchOffset, setSearchOffset] = useState(0);
  const [searchLoading, setSearchLoading] = useState(false);
  const [searchHits, setSearchHits] = useState<SearchHit[]>([]);
  const [searchMeta, setSearchMeta] = useState<{ total: number; elapsed_ms: number } | null>(null);

  const [reportData, setReportData] = useState<any>(null);
  const [reportMediaPreview, setReportMediaPreview] = useState<MediaItem[]>([]);
  const [mergeVariants, setMergeVariants] = useState<boolean>(() => localStorage.getItem("ca-merge-variants") !== "0");
  const [variantRev, setVariantRev] = useState(0);
  const [dataRev, setDataRev] = useState(0);
  const [exportMsg, setExportMsg] = useState<string | null>(null);

  const [rangeMode, setRangeMode] = useState<RangeMode>("all");
  const [selectedYear, setSelectedYear] = useState<number | "">("");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [exportFormat, setExportFormat] = useState<ExportFormat>("html");

  const [syncHealthDetail, setSyncHealthDetail] = useState<SyncHealthDetail | null>(null);
  const [recoveringMedia, setRecoveringMedia] = useState(false);
  const [recoverNotice, setRecoverNotice] = useState<string | null>(null);

  // Right-side Drawers (HeatmapDetail + ConversationDetail)
  const [drawerQuery, setDrawerQuery] = useState<HeatmapDrawerQuery | null>(null);
  const [convDetailConv, setConvDetailConv] = useState<Conversation | null>(null);
  const [convDetailHealth, setConvDetailHealth] = useState<SyncHealthDetail | null>(null);

  const jumpLast = useRef(false);
  const mainScrollRef = useRef<HTMLElement | null>(null);
  const msgSearchInputRef = useRef<HTMLInputElement | null>(null);
  const savedScrollAndFocusRef = useRef<{ scrollTop: number; triggerEl: HTMLElement | null }>({
    scrollTop: 0,
    triggerEl: null,
  });
  const detailTriggerRef = useRef<HTMLElement | null>(null);
  const toastTimerRef = useRef<number | null>(null);

  // Strict race protection refs
  const activeConvIdRef = useRef<number | null>(selectedConvId);
  activeConvIdRef.current = selectedConvId;
  const loadedConvIdRef = useRef<number | null>(null);
  const convReqSeqRef = useRef(0);
  const searchReqSeqRef = useRef(0);
  const searchAbortRef = useRef<AbortController | null>(null);

  const showToast = useCallback((msg: string) => {
    setToastMsg(msg);
    if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current);
    toastTimerRef.current = window.setTimeout(() => {
      setToastMsg(null);
    }, 3200);
  }, []);

  async function refreshBookmarks() {
    const seq = ++bookmarkSeq.current;
    try {
      const data = await apiFetch<{items: SearchHit[]}>("/bookmarks");
      if (seq === bookmarkSeq.current) setBookmarks(data.items);
    } catch {
      if (seq === bookmarkSeq.current) showToast("暂时无法读取收藏");
    }
  }

  async function toggleBookmark(id: number) {
    if (saving.current.has(id)) return;
    saving.current.add(id);
    try {
      const result = await apiFetch<{saved: boolean}>("/bookmarks/" + id, {method: savedIds.has(id) ? "DELETE" : "POST"});
      showToast(result.saved ? "已收藏" : "已取消收藏");
      await refreshBookmarks();
    } catch { showToast("收藏未更新，请重试"); }
    finally { saving.current.delete(id); }
  }

  function buildReturnEntry(labelOverride?: string) {
    const defaultLabel = tab === "search"
      ? "返回全局搜索"
      : tab === "bookmarks"
      ? "返回收藏"
      : tab === "report"
      ? reportSubMode === "personal"
        ? "返回个人报告"
        : "返回年度报告"
      : tab === "persons"
      ? "返回同人合并"
      : tab === "ai"
      ? "返回 AI 洞察"
      : tab === "collect"
      ? "返回同步"
      : "返回上一级";

    return {
      label: labelOverride || defaultLabel,
      tab,
      reportSubMode,
      selectedConvId,
      range: { rangeMode, selectedYear, startDate, endDate },
      scrollTop: mainScrollRef.current?.scrollTop ?? 0,
      personalState: tab === "report" && reportSubMode === "personal" ? personalStateRef.current : null,
      crossPlatformState: tab === "persons" ? crossPlatformStateRef.current : null,
      aiState: tab === "ai" ? aiStateRef.current : null,
    };
  }

  function pushReturnEntry(labelOverride?: string) {
    const entry = buildReturnEntry(labelOverride);
    setReturnStack((prev) => [...prev.slice(-11), entry]);
  }

  const goBack = useCallback(() => {
    if (returnStack.length === 0) return;
    const entry = returnStack[returnStack.length - 1];
    setReturnStack((prev) => prev.slice(0, -1));
    skipScrollResetRef.current = true;
    pendingScrollRestoreRef.current = entry.scrollTop;

    if (entry.selectedConvId !== null && entry.selectedConvId !== selectedConvId) {
      activeConvIdRef.current = entry.selectedConvId;
      loadedConvIdRef.current = null;
      setSelectedConvId(entry.selectedConvId);
    }
    setRangeMode(entry.range.rangeMode);
    setSelectedYear(entry.range.selectedYear);
    setStartDate(entry.range.startDate);
    setEndDate(entry.range.endDate);
    setReportSubMode(entry.reportSubMode);
    if (entry.personalState) {
      personalStateRef.current = entry.personalState;
      setPersonalRestoreSeed(entry.personalState);
    }
    if (entry.crossPlatformState) {
      crossPlatformStateRef.current = entry.crossPlatformState;
      setCrossPlatformRestoreSeed(entry.crossPlatformState);
    }
    if (entry.aiState) {
      aiStateRef.current = entry.aiState;
      setAiRestoreSeed(entry.aiState);
    }
    setDrawerQuery(null);
    setTab(entry.tab);
  }, [returnStack, selectedConvId]);

  const goBackRef = useRef(goBack);
  goBackRef.current = goBack;
  const hasReturnRef = useRef(false);
  hasReturnRef.current = returnStack.length > 0;

  function locateMessage(hit: Pick<SearchHit, "id" | "conversation_id">, ctx?: JumpContext) {
    // Do not switch tabs or clear any filters: the reader overlays its source.
    const label = ctx?.label || (tab === "bookmarks" ? "返回收藏" : tab === "search" ? "返回全局搜索" : "返回上一级");
    setOriginal({id: hit.id, conversation_id: hit.conversation_id, label});
  }

  useEffect(() => {
    if (pendingScrollRestoreRef.current === null) return;
    if (convLoading) return;
    if (tab === "report" && reportSubMode === "conversation" && !reportData) return;
    const targetTop = pendingScrollRestoreRef.current;
    const apply = () => {
      if (mainScrollRef.current) {
        mainScrollRef.current.scrollTop = targetTop;
      }
    };
    const r1 = requestAnimationFrame(() => requestAnimationFrame(apply));
    const t1 = window.setTimeout(() => {
      apply();
      if (pendingScrollRestoreRef.current === targetTop) {
        pendingScrollRestoreRef.current = null;
      }
    }, 220);
    return () => {
      cancelAnimationFrame(r1);
      clearTimeout(t1);
    };
  }, [tab, reportSubMode, convLoading, reportData, searchHits, bookmarks]);

  useEffect(() => {
    const offIpc = window.desktopBridge?.onNavigateBack?.(() => {
      if (!hasReturnRef.current || document.querySelector("dialog[open]")) return;
      goBackRef.current();
    });
    const onMouseBack = (e: MouseEvent) => {
      if (e.button === 3 && hasReturnRef.current && !document.querySelector("dialog[open]")) {
        e.preventDefault();
        goBackRef.current();
      }
    };
    window.addEventListener("mouseup", onMouseBack);
    return () => {
      offIpc?.();
      window.removeEventListener("mouseup", onMouseBack);
    };
  }, []);

  useEffect(() => {
    const resize = () => setCompact(window.innerWidth < (dock ? 1220 : 920));
    resize();
    window.addEventListener("resize", resize);
    return () => window.removeEventListener("resize", resize);
  }, [dock]);
  useEffect(() => {
    setMobileConvOpen(false);
    const stayOnSync = tab === "collect" && previousTab.current === tab;
    previousTab.current = tab;
    if (skipScrollResetRef.current) {
      skipScrollResetRef.current = false;
      return;
    }
    if (!stayOnSync) mainScrollRef.current?.scrollTo(0, 0);
  }, [tab, selectedConvId, msgOffset]);

  useEffect(() => {
    function shortcut(e: KeyboardEvent) {
      if (!authed || e.isComposing) return;
      if (e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey && e.key === "ArrowLeft") {
        if (hasReturnRef.current && !document.querySelector('dialog[open],[role="dialog"],[role="menu"]')) {
          e.preventDefault();
          goBackRef.current();
          return;
        }
      }
      if (drawerQuery || convDetailConv || document.querySelector('dialog[open],[role="dialog"],[role="menu"]')) return;
      if (e.key === "Escape") setMobileConvOpen(false);
      if (!e.ctrlKey && !e.metaKey) return;
      if (e.key.toLowerCase() === "k") {
        e.preventDefault();
        if (tab !== "report" || reportSubMode !== "conversation") setTab("messages");
        setCollapsed(false);
        window.setTimeout(() => { setMobileConvOpen(compact); requestAnimationFrame(() => convInput.current?.select()); }, 30);
      }
      if (e.key.toLowerCase() === "f" && tab === "messages" && selectedConvId) {
        e.preventDefault();
        openSearchAndFocus();
      }
    }
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  }, [tab, compact, reportSubMode, authed, selectedConvId, drawerQuery, convDetailConv]);

  async function toggleExcerpts() {
    const hidden = !privateList;
    setPrivateList(hidden);
    try {
      if (window.desktopBridge?.setHideExcerpts) await window.desktopBridge.setHideExcerpts(hidden);
      else localStorage.setItem("ca-hide-excerpts", hidden ? "1" : "0");
    } catch {
      showToast("摘要偏好仅在本次打开时生效");
    }
  }

  async function loadInitial(keepCurrentView = false) {
    setErrorMsg(null);
    try {
      const [cRes, bRes] = await Promise.all([
        apiFetch<{ items: Conversation[] }>("/conversations"),
        apiFetch<{ items: BatchItem[] }>("/batches"),
      ]);
      cRes.items.sort((a,b) => (b.last_message_ms ?? b.coverage_end_ms ?? 0) - (a.last_message_ms ?? a.coverage_end_ms ?? 0));
      const { anyChanged } = syncConversationsCache(cRes.items);
      if (anyChanged) {
        setDataRev((v) => v + 1);
      }
      setConversations(cRes.items);
      void refreshBookmarks();
      setBatches(bRes.items);
      setAuthed(true);
      if (cRes.items.length === 0) {
        setSelectedConvId(null);
        if (!keepCurrentView) setTab("collect");
      } else {
        setSelectedConvId((prev) =>
          prev === null || !cRes.items.some((c) => c.id === prev) ? cRes.items[0].id : prev
        );
        if (!keepCurrentView) setTab((prevTab) => (prevTab === "collect" ? "messages" : prevTab));
      }
    } catch (e) {
      setAuthed(false);
      setErrorMsg(String(e));
    }
  }

  useEffect(() => {
    initDesktopAuth().then(async (hasTok) => {
      if (hasTok) {
        if (window.desktopBridge) {
          try { setPrivateList(Boolean((await window.desktopBridge.getInfo()).hideExcerpts)); }
          catch { setPrivateList(true); }
        }
        loadInitial();
      }
    });
  }, []);

  function buildRangeQueryFor(
    mode: RangeMode,
    yr: number | "",
    sDate: string,
    eDate: string
  ): string {
    const params = new URLSearchParams();
    if (mode === "year" && yr !== "") {
      params.set("year", String(yr));
    } else if (mode === "custom") {
      if (sDate) params.set("start_date", sDate);
      if (eDate) params.set("end_date", eDate);
    }
    const qs = params.toString();
    return qs ? `?${qs}` : "";
  }

  function buildRangeQuery(): string {
    return buildRangeQueryFor(rangeMode, selectedYear, startDate, endDate);
  }

  function buildRangeBody(): Record<string, unknown> {
    if (rangeMode === "year" && selectedYear !== "") {
      return { year: selectedYear };
    }
    if (rangeMode === "custom") {
      return {
        start_date: startDate || null,
        end_date: endDate || null,
      };
    }
    return {};
  }

  function clearMessageFilters() {
    setMsgQuery("");
    setMsgSenderUid("");
    setMsgTypeFilter("");
    setMsgStartDate("");
    setMsgEndDate("");
    setMsgExactDate("");
    setMsgWeekday(null);
    setMsgHour(null);
    setMsgYearFilter("");
    setMsgHasMedia(false);
    setMsgOffset(0);
  }

  function handleSelectConversation(c: Conversation) {
    if (c.id !== selectedConvId) {
      activeConvIdRef.current = c.id;
      const yrs = c.available_years || [];
      let nextYear = selectedYear;
      if (rangeMode === "year" && yrs.length > 0 && !yrs.includes(Number(selectedYear))) {
        nextYear = yrs[yrs.length - 1];
        setSelectedYear(nextYear);
      }
      const defaultMsgQs = "limit=50&offset=0&order=asc";
      const nextRangeQs = buildRangeQueryFor(rangeMode, nextYear, startDate, endDate);
      const cachedPage = getCachedMessages<MessageItem>(c.id, defaultMsgQs);
      const cachedSenders = getCachedSenders<typeof msgSenders[number]>(c.id);
      const cachedHealth = getCachedSyncHealth<SyncHealthDetail>(c.id);
      const cachedReport = getCachedReport(c.id, nextRangeQs, mergeVariants, variantRev);
      const cachedMedia = getCachedReportMedia<MediaItem>(c.id);

      loadedConvIdRef.current = cachedPage || cachedReport ? c.id : null;
      setSelectedConvId(c.id);
      setMessages(cachedPage ? cachedPage.items : []);
      setMsgTotal(cachedPage ? cachedPage.total : 0);
      setMsgSenders(cachedSenders ?? []);
      setSyncHealthDetail(cachedHealth ?? null);
      setReportData(cachedReport ?? null);
      setReportMediaPreview(cachedMedia ?? []);
      setRecoverNotice(null);
      setExportMsg(null);
      clearMessageFilters();
      setSearchExpanded(false);
    }
    if (tab !== "messages" && tab !== "report") {
      setTab("messages");
    }
    setMobileConvOpen(false);
  }

  const openHeatmapDrawer = useCallback((query: HeatmapDrawerQuery, triggerEl?: HTMLElement | null) => {
    setConvDetailConv(null);
    savedScrollAndFocusRef.current = {
      scrollTop: mainScrollRef.current?.scrollTop ?? 0,
      triggerEl:
        triggerEl ?? (document.activeElement instanceof HTMLElement ? document.activeElement : null),
    };
    customize(null);
    setDrawerQuery(query);
  }, [customize]);

  const closeHeatmapDrawer = useCallback(() => {
    setDrawerQuery(null);
    const { scrollTop, triggerEl } = savedScrollAndFocusRef.current;
    const restore = () => {
      if (mainScrollRef.current) {
        mainScrollRef.current.scrollTop = scrollTop;
      }
      if (triggerEl && typeof triggerEl.focus === "function" && document.contains(triggerEl)) {
        triggerEl.focus({ preventScroll: true });
      }
    };
    requestAnimationFrame(() => {
      requestAnimationFrame(restore);
    });
    window.setTimeout(restore, 210);
  }, []);

  useEffect(()=>{
    if(panel) { setDrawerQuery(null); setConvDetailConv(null); }
  },[panel]);

  const openDetailsForConv = useCallback(
    async (c: Conversation, triggerEl?: HTMLElement | null) => {
      setDrawerQuery(null);
      detailTriggerRef.current =
        triggerEl ?? (document.activeElement instanceof HTMLElement ? document.activeElement : null);
      setConvDetailConv(c);
      const cachedHealth =
        (syncHealthDetail && syncHealthDetail.conversation_id === c.id ? syncHealthDetail : null) ??
        getCachedSyncHealth<SyncHealthDetail>(c.id) ??
        null;
      setConvDetailHealth(cachedHealth);
      if (cachedHealth) return;
      try {
        const sh = await apiFetch<SyncHealthDetail>(`/conversations/${c.id}/sync-health`);
        setCachedSyncHealth(c.id, sh);
        setConvDetailHealth(sh);
      } catch {
        // leave null
      }
    },
    [syncHealthDetail]
  );

  const closeDetailsDrawer = useCallback(() => {
    setConvDetailConv(null);
    const triggerEl = detailTriggerRef.current;
    requestAnimationFrame(() => {
      if (triggerEl && typeof triggerEl.focus === "function" && document.contains(triggerEl)) {
        triggerEl.focus({ preventScroll: true });
      }
    });
  }, []);

  useEffect(() => {
    if (tab !== "report" && tab !== "persons" && drawerQuery) {
      setDrawerQuery(null);
    }
    if (tab !== "messages" && tab !== "report" && convDetailConv) {
      setConvDetailConv(null);
    }
  }, [tab, drawerQuery, convDetailConv]);

  const selectedConv = conversations.find((c) => c.id === selectedConvId) || null;
  // This list describes the conversation, independent of keywords and pagination.
  useEffect(() => {
    if (!authed || !selectedConvId || tab !== "messages") return;
    const cached = getCachedSenders<typeof msgSenders[number]>(selectedConvId);
    if (cached !== undefined) {
      setMsgSenders(cached);
      return;
    }
    const controller = new AbortController();
    apiFetch<{ items: typeof msgSenders }>(`/conversations/${selectedConvId}/senders`, {signal:controller.signal})
      .then(res=>{
        if(!controller.signal.aborted) {
          const items = res.items || [];
          setCachedSenders(selectedConvId, items);
          setMsgSenders(items);
        }
      })
      .catch(()=>{if(!controller.signal.aborted) setMsgSenders([])});
    return ()=>controller.abort();
  }, [authed, selectedConvId, tab, selectedConv?.message_count, dataRev]);

  useEffect(() => {
    if (!authed || selectedConvId === null) {
      setSyncHealthDetail(null);
      setMsgSenders([]);
      setMessages([]);
      setMsgTotal(0);
      setReportData(null);
      setReportMediaPreview([]);
      setConvLoading(false);
      return;
    }

    const controller = new AbortController();
    const seq = ++convReqSeqRef.current;
    const targetCid = selectedConvId;

    const isFreshGuard = () =>
      !controller.signal.aborted &&
      seq === convReqSeqRef.current &&
      activeConvIdRef.current === targetCid;

    if (tab === "messages" || (tab === "report" && reportSubMode === "conversation")) {
      const cachedHealth = getCachedSyncHealth<SyncHealthDetail>(targetCid);
      if (cachedHealth !== undefined) {
        setSyncHealthDetail(cachedHealth);
      } else {
        apiFetch<SyncHealthDetail>(`/conversations/${targetCid}/sync-health`, {
          signal: controller.signal,
        })
          .then((res) => {
            if (isFreshGuard()) {
              setCachedSyncHealth(targetCid, res);
              setSyncHealthDetail(res);
            }
          })
          .catch(() => {
            if (isFreshGuard()) setSyncHealthDetail(null);
          });
      }
    }

    if (tab === "messages") {
      const params = new URLSearchParams({
        limit: "50",
        offset: String(msgOffset),
        order: "asc",
      });
      if (msgQuery.trim()) params.set("q", msgQuery.trim());
      if (msgSenderUid) params.set("sender_uid", msgSenderUid);
      if (msgTypeFilter) params.set("msg_type", msgTypeFilter);
      if (msgYearFilter !== "") {
        params.set("year", String(msgYearFilter));
      } else {
        if (msgStartDate) params.set("start_date", msgStartDate);
        if (msgEndDate) params.set("end_date", msgEndDate);
      }
      if (msgExactDate) params.set("date", msgExactDate);
      if (msgWeekday !== null) params.set("weekday", String(msgWeekday));
      if (msgHour !== null) params.set("hour", String(msgHour));
      if (msgHasMedia) params.set("has_media", "true");

      const msgQs = params.toString();
      const cachedPage = getCachedMessages<MessageItem>(targetCid, msgQs);
      if (cachedPage !== undefined) {
        loadedConvIdRef.current = targetCid;
        setMessages(cachedPage.items);
        setMsgTotal(cachedPage.total);
        setConvLoading(false);
        if (jumpLast.current) {
          jumpLast.current = false;
          requestAnimationFrame(()=>mainScrollRef.current?.scrollTo({top:mainScrollRef.current.scrollHeight}));
        }
      } else {
        if (loadedConvIdRef.current !== targetCid) {
          setMessages([]);
          setMsgTotal(0);
        }
        setConvLoading(true);
        apiFetch<{ conversation_id: number; total: number; items: MessageItem[] }>(
          `/conversations/${targetCid}/messages?${msgQs}`,
          { signal: controller.signal }
        )
          .then((res) => {
            if (!isFreshGuard()) return;
            if (res.conversation_id !== undefined && Number(res.conversation_id) !== targetCid) return;
            loadedConvIdRef.current = targetCid;
            const page = { items: res.items || [], total: Number(res.total || 0) };
            setCachedMessages(targetCid, msgQs, page);
            setMessages(page.items);
            setMsgTotal(page.total);
            if (jumpLast.current) {
              jumpLast.current = false;
              requestAnimationFrame(()=>mainScrollRef.current?.scrollTo({top:mainScrollRef.current.scrollHeight}));
            }
          })
          .catch((e) => {
            if (isFreshGuard()) setErrorMsg(String(e));
          })
          .finally(() => {
            if (isFreshGuard()) setConvLoading(false);
          });
      }
    } else if (tab === "report" && reportSubMode === "conversation") {
      setErrorMsg(null);
      const rQs = buildRangeQuery();
      const cachedReport = getCachedReport(targetCid, rQs, mergeVariants, variantRev);
      if (cachedReport !== undefined) {
        loadedConvIdRef.current = targetCid;
        setReportData(cachedReport);
        setConvLoading(false);
      } else {
        if (loadedConvIdRef.current !== targetCid) {
          setReportData(null);
        }
        setConvLoading(true);
        const mergeQs = mergeVariants ? `${rQs ? "&" : "?"}merge_variants=true` : "";
        apiFetch<any>(`/reports/${targetCid}${rQs}${mergeQs}`, { signal: controller.signal })
          .then((res) => {
            if (!isFreshGuard()) return;
            if (res?.conversation?.id !== undefined && Number(res.conversation.id) !== targetCid)
              return;
            loadedConvIdRef.current = targetCid;
            setCachedReport(targetCid, rQs, mergeVariants, variantRev, res);
            setReportData(res);
          })
          .catch((e) => {
            if (isFreshGuard()) setErrorMsg(String(e));
          })
          .finally(() => {
            if (isFreshGuard()) setConvLoading(false);
          });
      }

      const cachedMedia = getCachedReportMedia<MediaItem>(targetCid);
      if (cachedMedia !== undefined) {
        setReportMediaPreview(cachedMedia);
      } else {
        apiFetch<{ items: MessageItem[] }>(
          `/conversations/${targetCid}/messages?has_media=true&limit=12&order=desc`,
          { signal: controller.signal }
        )
          .then((res) => {
            if (!isFreshGuard()) return;
            const items: MediaItem[] = [];
            for (const msg of res.items || []) {
              for (const med of msg.media || []) {
                if (med.download_status === "ready" && med.local_path) {
                  items.push(med);
                  if (items.length >= 8) break;
                }
              }
              if (items.length >= 8) break;
            }
            setCachedReportMedia(targetCid, items);
            setReportMediaPreview(items);
          })
          .catch(() => {
            if (isFreshGuard()) setReportMediaPreview([]);
          });
      }
    } else {
      setConvLoading(false);
    }

    return () => {
      controller.abort();
    };
  }, [
    authed,
    selectedConvId,
    tab,
    reportSubMode,
    msgOffset,
    msgQuery,
    msgSenderUid,
    msgTypeFilter,
    msgYearFilter,
    msgStartDate,
    msgEndDate,
    msgExactDate,
    msgWeekday,
    msgHour,
    msgHasMedia,
    rangeMode,
    selectedYear,
    startDate,
    endDate,
    mergeVariants,
    variantRev,
    dataRev,
  ]);

  function handleSaveToken(e: React.FormEvent) {
    e.preventDefault();
    clearAllSessionCache();
    setStoredToken(tokenInput);
    loadInitial();
  }

  async function runFilteredSearch(
    offsetOverride = 0,
    overrides?: {
      q?: string;
      platform?: "" | "wechat" | "qq";
      msgType?: string;
      year?: number | "";
      startDate?: string;
      endDate?: string;
      date?: string;
      weekday?: number | null;
      hour?: number | null;
    }
  ) {
    const qVal = overrides?.q !== undefined ? overrides.q : searchQuery;
    const platVal = overrides?.platform !== undefined ? overrides.platform : searchPlatform;
    const mtVal = overrides?.msgType !== undefined ? overrides.msgType : searchMsgType;
    const yrVal = overrides?.year !== undefined ? overrides.year : searchYear;
    const sdVal = overrides?.startDate !== undefined ? overrides.startDate : searchStartDate;
    const edVal = overrides?.endDate !== undefined ? overrides.endDate : searchEndDate;
    const dVal = overrides?.date !== undefined ? overrides.date : searchDate;
    const wdVal = overrides?.weekday !== undefined ? overrides.weekday : searchWeekday;
    const hrVal = overrides?.hour !== undefined ? overrides.hour : searchHour;

    const params = new URLSearchParams({ limit: "50", offset: String(offsetOverride) });
    if (qVal.trim()) params.set("q", qVal.trim());
    if (platVal) params.set("platform", platVal);
    if (mtVal) params.set("msg_type", mtVal);
    if (yrVal !== "") {
      params.set("year", String(yrVal));
    } else {
      if (sdVal) params.set("start_date", sdVal);
      if (edVal) params.set("end_date", edVal);
    }
    if (dVal) params.set("date", dVal);
    if (wdVal !== null && wdVal !== undefined) params.set("weekday", String(wdVal));
    if (hrVal !== null && hrVal !== undefined) params.set("hour", String(hrVal));

    if ([...params.keys()].length <= 2) return;

    if (searchAbortRef.current) searchAbortRef.current.abort();
    const controller = new AbortController();
    searchAbortRef.current = controller;
    const seq = ++searchReqSeqRef.current;

    setSearchLoading(true);
    setSearchOffset(offsetOverride);
    try {
      const res = await apiFetch<{ total: number; elapsed_ms: number; items: SearchHit[] }>(
        `/search?${params.toString()}`,
        { signal: controller.signal }
      );
      if (controller.signal.aborted || seq !== searchReqSeqRef.current) return;
      setSearchHits(res.items || []);
      setSearchMeta({ total: Number(res.total || 0), elapsed_ms: Number(res.elapsed_ms || 0) });
    } catch (err) {
      if (!controller.signal.aborted && seq === searchReqSeqRef.current) {
        setErrorMsg(String(err));
      }
    } finally {
      if (!controller.signal.aborted && seq === searchReqSeqRef.current) {
        setSearchLoading(false);
      }
    }
  }

  async function handleSearch(e: React.FormEvent) {
    e.preventDefault();
    if (searchQuery.trim()) setRecent(prev => [searchQuery.trim(), ...prev.filter(q => q !== searchQuery.trim())].slice(0, 5));
    await runFilteredSearch(0);
  }

  async function handlePickImportDir() {
    if (!window.desktopBridge?.pickDirectory) return;
    const picked = await window.desktopBridge.pickDirectory("选择 WeFlow / QCE 导出目录");
    if (picked) setImportPath(picked);
  }

  async function handlePickImportFile() {
    if (!window.desktopBridge?.pickFile) return;
    const picked = await window.desktopBridge.pickFile("选择 ChatLab / QCE 导出 JSON 文件");
    if (picked) setImportPath(picked);
  }

  async function handleImport(e: React.FormEvent) {
    e.preventDefault();
    if (!importPath.trim()) return;
    setImportNotice("导入对账中...");
    try {
      const res = await apiFetch<{ batches: any[] }>("/import", {
        method: "POST",
        body: JSON.stringify({ path: importPath.trim() }),
      });
      setImportNotice(`成功导入 ${res.batches.length} 个批次`);
      for (const b of res.batches || []) {
        if (b?.conversation_id) invalidateConversationCache(Number(b.conversation_id));
      }
      setDataRev((v) => v + 1);
      await loadInitial();
    } catch (err) {
      setImportNotice(`导入失败: ${String(err)}`);
    }
  }

  async function handleRecoverMedia(convId?: number, batchId?: number) {
    setRecoveringMedia(true);
    setImportNotice("正在刷新本地索引并重试未完成媒体...");
    setRecoverNotice("正在刷新本地索引并重试未完成媒体...");
    try {
      const qs = batchId ? `?batch_id=${batchId}` : convId ? `?conversation_id=${convId}` : "";
      const res = await apiFetch<{
        recovered_batches: number;
        recovered_assets?: number;
        still_missing_assets?: number;
        summary_message?: string;
      }>(`/media/recover${qs}`, {
        method: "POST",
      });
      const msg = res.summary_message || `已处理 ${res.recovered_batches} 个批次`;
      setImportNotice(msg);
      setRecoverNotice(msg);
      showToast(msg);
      invalidateConversationCache(convId);
      setDataRev((v) => v + 1);
      await loadInitial();
      if (convId) {
        const sh = await apiFetch<SyncHealthDetail>(`/conversations/${convId}/sync-health`);
        setCachedSyncHealth(convId, sh);
        if (convId === activeConvIdRef.current) setSyncHealthDetail(sh);
        if (convDetailConv && convDetailConv.id === convId) setConvDetailHealth(sh);
        if (convId === activeConvIdRef.current && tab === "messages") {
          const msgQs = `limit=50&offset=${msgOffset}&order=asc`;
          const refreshed = await apiFetch<{ total: number; items: MessageItem[] }>(
            `/conversations/${convId}/messages?${msgQs}`
          );
          const page = { items: refreshed.items || [], total: Number(refreshed.total || 0) };
          setCachedMessages(convId, msgQs, page);
          if (convId === activeConvIdRef.current) {
            setMessages(page.items);
            setMsgTotal(page.total);
          }
        }
      }
    } catch (err) {
      const eTxt = `媒体恢复失败: ${String(err)}`;
      setImportNotice(eTxt);
      setRecoverNotice(eTxt);
      showToast(eTxt);
    } finally {
      setRecoveringMedia(false);
    }
  }

  async function handleExportForConv(targetConv: Conversation, fmt: ExportFormat) {
    const cid = targetConv.id;
    const noticeStart = `正在导出「${targetConv.title}」[${fmt.toUpperCase()}]...`;
    setExportMsg(noticeStart);
    showToast(noticeStart);
    try {
      const body = cid === selectedConvId ? { format: fmt, ...buildRangeBody() } : { format: fmt };
      const res = await apiFetch<{
        format?: string;
        output_dir: string;
        copied_media_files: number;
        message_count: number;
        time_range?: { label?: string };
      }>(`/export/${cid}`, {
        method: "POST",
        body: JSON.stringify(body),
      });
      const label = res.time_range?.label || "全时段";
      const okMsg = `已导出「${targetConv.title}」${fmt.toUpperCase()} [${label}] 到 ${res.output_dir}（${res.message_count} 条消息）`;
      setExportMsg(okMsg);
      showToast(okMsg);
    } catch (err) {
      const failMsg = `导出「${targetConv.title}」失败: ${String(err)}`;
      setExportMsg(failMsg);
      showToast(failMsg);
    }
  }

  async function handleExport(fmt: ExportFormat = exportFormat) {
    if (!selectedConv) return;
    await handleExportForConv(selectedConv, fmt);
  }

  async function handleCopyMessageText(m: MessageItem) {
    const text = m.content_text || "[媒体或非文本消息]";
    const ok = await copyToClipboardSafe(text);
    showToast(ok ? "已复制消息正文" : "复制失败");
  }

  async function handleCopyMessageTime(m: MessageItem) {
    const text = fmtDateTimeOrUnknown(m.timestamp_ms);
    const ok = await copyToClipboardSafe(text);
    showToast(ok ? `已复制时间：${text}` : "复制时间失败");
  }

  function handleJumpToMessageDay(m: MessageItem) {
    if (!m.timestamp_ms || m.timestamp_ms <= 0) return;
    const ymd = fmtLocalYmd(m.timestamp_ms);
    setMsgQuery("");
    setMsgTypeFilter("");
    setMsgSenderUid("");
    setMsgYearFilter("");
    setMsgStartDate("");
    setMsgEndDate("");
    setMsgWeekday(null);
    setMsgHour(null);
    setMsgHasMedia(false);
    setMsgExactDate(ymd);
    setMsgOffset(0);
    setSearchExpanded(false);
    if (mainScrollRef.current) {
      mainScrollRef.current.scrollTop = 0;
    }
    showToast(`已定位到 ${ymd} 当天消息`);
  }

  function openSearchAndFocus() {
    setSearchExpanded(true);
    requestAnimationFrame(() => {
      msgSearchInputRef.current?.focus();
    });
  }

  function renderImportForm(submitLabel: string) {
    return (
      <form
        onSubmit={handleImport}
        className="ca-section flex flex-wrap items-center gap-2"
      >
        <input
          type="text"
          value={importPath}
          onChange={(e) => setImportPath(e.target.value)}
          placeholder="归档包路径"
          className="ca-input min-w-[240px] flex-1 px-3 py-1.5 text-sm"
        />
        {window.desktopBridge?.pickDirectory && (
          <button
            type="button"
            onClick={handlePickImportDir}
            className="ca-btn px-3 py-1.5 text-xs"
          >
            选择文件夹
          </button>
        )}
        {window.desktopBridge?.pickFile && (
          <button
            type="button"
            onClick={handlePickImportFile}
            className="ca-btn px-3 py-1.5 text-xs"
          >
            选择 JSON
          </button>
        )}
        <button type="submit" className="ca-btn-primary px-4 py-1.5 text-xs">
          {submitLabel}
        </button>
        {batches.some(b => b.text_status === "committed" && (b.media_pending || b.media_missing || ["partial_failed","failed"].includes(b.media_status || ""))) && <button
          type="button"
          disabled={recoveringMedia}
          onClick={() => handleRecoverMedia()}
          className="ca-btn px-3 py-1.5 text-xs"
        >
          {recoveringMedia ? "恢复中…" : "重试未完成附件"}
        </button>}
        {importNotice && (
          <span className="w-full text-xs text-[var(--text-secondary)]">{importNotice}</span>
        )}
      </form>
    );
  }


  const filteredConversations = useMemo(() => {
    const q = convSearch.trim().toLowerCase();
    return conversations
      .filter((c) => (!convPlatformFilter ? true : c.platform === convPlatformFilter))
      .filter((c) => {
        if (!q) return true;
        return (
          (!privateList && c.last_message?.toLowerCase().includes(q)) ||
          c.title.toLowerCase().includes(q) ||
          c.external_chat_id.toLowerCase().includes(q) ||
          (c.peer_uin || "").toLowerCase().includes(q) ||
          (c.contact_remark || "").toLowerCase().includes(q) ||
          (c.contact_nickname || "").toLowerCase().includes(q)
        );
      });
  }, [conversations, convSearch, convPlatformFilter, privateList]);

  const groupedMessages = useMemo(() => {
    const groups: Array<{
      dateLabel: string;
      rows: Array<{ item: MessageItem; compressed: boolean }>;
    }> = [];
    for (const m of messages) {
      const label = fmtLocalDateGroup(m.timestamp_ms);
      let grp = groups[groups.length - 1];
      if (!grp || grp.dateLabel !== label) {
        grp = { dateLabel: label, rows: [] };
        groups.push(grp);
      }
      const prevEntry = grp.rows[grp.rows.length - 1];
      const prev = prevEntry?.item;
      const sameAuthorClose =
        Boolean(prev) &&
        prev!.msg_type !== "system" &&
        m.msg_type !== "system" &&
        prev!.sender_uid === m.sender_uid &&
        prev!.sender_name_snapshot === m.sender_name_snapshot &&
        prev!.timestamp_ms > 0 &&
        m.timestamp_ms > 0 &&
        Math.abs(m.timestamp_ms - prev!.timestamp_ms) <= CONSECUTIVE_GAP_MS;
      grp.rows.push({ item: m, compressed: sameAuthorClose });
    }
    return groups;
  }, [messages]);

  const activeFilterCount = useMemo(() => {
    let n = 0;
    if (msgSenderUid) n += 1;
    if (msgTypeFilter) n += 1;
    if (msgStartDate || msgEndDate) n += 1;
    if (msgExactDate) n += 1;
    if (msgWeekday !== null || msgHour !== null) n += 1;
    if (msgYearFilter !== "") n += 1;
    if (msgHasMedia) n += 1;
    return n;
  }, [
    msgSenderUid,
    msgTypeFilter,
    msgStartDate,
    msgEndDate,
    msgExactDate,
    msgWeekday,
    msgHour,
    msgYearFilter,
    msgHasMedia,
  ]);

  const hasActiveMsgFilters = Boolean(msgQuery.trim() || activeFilterCount > 0);

  const hourlyChartOption = useMemo(() => {
    if (!reportData?.hourly_distribution) return null;
    return {
      tooltip: { trigger: "axis" },
      xAxis: {
        type: "category",
        data: reportData.hourly_distribution.map((x: any) => `${x.hour}h`),
      },
      yAxis: { type: "value" },
      series: [
        {
          type: "bar",
          data: reportData.hourly_distribution.map((x: any) => x.count),
          itemStyle: { color: palette.colors.hours },
        },
      ],
    };
  }, [reportData, palette]);

  const msgTypePieOption = useMemo(() => {
    const dist = reportData?.summary?.msg_type_distribution;
    if (!dist) return null;
    return {
      tooltip: { trigger: "item" },
      series: [
        {
          type: "pie",
          radius: ["40%", "70%"],
          label: { color: palette.text },
          data: Object.entries(dist).map(([k, v]) => ({
            itemStyle: {color:pieColor(palette.colors,k)},
            name: MSG_TYPE_OPTIONS.find((o) => o[0] === k)?.[1] || "其他",
            value: Number(v || 0),
          })),
        },
      ],
    };
  }, [reportData, palette]);

  const handlePersonalStateChange = useCallback((st: PersonalReportState) => {
    personalStateRef.current = st;
  }, []);
  const handleCrossPlatformStateChange = useCallback((st: CrossPlatformState) => {
    crossPlatformStateRef.current = st;
  }, []);
  const handleAiStateChange = useCallback((st: AiPanelState) => {
    aiStateRef.current = st;
  }, []);
  const handleToggleMergeVariants = useCallback((next: boolean) => {
    setMergeVariants(next);
    try { localStorage.setItem("ca-merge-variants", next ? "1" : "0"); } catch {}
  }, []);
  const handleVariantsUpdated = useCallback(() => {
    invalidateReportCaches();
    setVariantRev((v) => v + 1);
  }, []);

  if (!authed) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[var(--surface-canvas)] p-4">
        <form
          onSubmit={handleSaveToken}
          className="ca-section w-full max-w-md space-y-3"
        >
          <h1 className="text-base font-semibold text-[var(--text-primary)]">本地服务鉴权</h1>
          <p className="text-xs text-[var(--text-secondary)]">
            请粘贴后端启动时生成的 Bearer Token（位于{" "}
            <code className="rounded bg-[var(--surface-canvas)] px-1.5 py-0.5">data/token.txt</code>）。
          </p>
          <input
            type="password"
            value={tokenInput}
            onChange={(e) => setTokenInput(e.target.value)}
            placeholder="Bearer Token"
            className="ca-input w-full px-3 py-2 text-sm"
          />
          {errorMsg && <p className="text-xs text-[var(--text-danger)]">{errorMsg}</p>}
          <button type="submit" className="ca-btn-primary w-full py-2 text-xs">
            连接本地归档服务
          </button>
        </form>
      </div>
    );
  }

  const reportModeSelector = (
    <div className="flex items-center gap-1 rounded-xl bg-[var(--surface-sidebar)] p-1">
      {(["conversation", "personal"] as const).map((sub) => {
        const active = reportSubMode === sub;
        return (
          <button
            key={sub}
            type="button"
            data-testid={`report-submode-${sub}`}
            onClick={() => setReportSubMode(sub)}
            className={`relative rounded-lg px-3 py-1.5 text-xs transition-colors ${
              active
                ? "font-semibold text-[var(--text-primary)]"
                : "font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
            }`}
          >
            {active && (
              <motion.span
                layoutId="report-submode-pill"
                className="absolute inset-0 rounded-lg bg-[var(--surface-selected)]"
                transition={{ type: "spring", bounce: 0.2, duration: 0.24 }}
              />
            )}
            <span className="relative z-10">
            {sub === "conversation" ? "会话报告" : "个人报告"}
            </span>
          </button>
        );
      })}
    </div>
  );
  const showConvPane = tab === "messages" || (tab === "report" && reportSubMode === "conversation");
  const currentHasSyncAlert = Boolean(
    syncHealthDetail &&
      syncHealthDetail.conversation_id === selectedConv?.id &&
      (syncHealthDetail.sync_status !== "ok" ||
        syncHealthDetail.gap_count > 0 ||
        syncHealthDetail.pending_media_count > 0 ||
        syncHealthDetail.failed_media_count > 0)
  );

  const topReturn = returnStack.length > 0 ? returnStack[returnStack.length - 1] : null;

  const wcoReserveWidth = isDesktopEnv()
    ? "max(144px, calc(100vw - env(titlebar-area-width, calc(100vw - 144px))))"
    : "12px";

  return (
    <MotionConfig reducedMotion="user">
      <TooltipProvider>
        <div
          data-testid="app-root"
          data-appearance={panel ? (dock?"dock":"overlay") : undefined}
          data-list={showConvPane && paneOpen && !compact ? "shown" : "hidden"}
          onClickCapture={e => {
            // The dock stays interactive for live chart colour previews.
            if (!dock || !(e.target instanceof Element) || !e.currentTarget.contains(e.target)) return;
            if (e.target.closest('.ca-customize, [data-chart-paint], [data-testid="chart-colors"], dialog, [role="menu"]')) return;
            e.preventDefault();
            e.stopPropagation();
            customize(null);
          }}
          className="flex h-screen flex-col overflow-hidden bg-[var(--surface-canvas)] text-[var(--text-primary)]"
        >
          {/* Seamless Windows 11 Desktop Top Command Bar (Custom Titlebar + Native Windows Controls Overlay) */}
          <header
            data-testid="desktop-titlebar"
            className="ca-titlebar-drag ca-reader-title flex shrink-0 items-center"
          >
            <div className="ca-rail-head">
              {showConvPane && <IconActionButton
                label={paneOpen ? "收起会话列表" : "展开会话列表"}
                data-testid="toggle-conv-list-btn" aria-expanded={paneOpen}
                onClick={() => compact ? setMobileConvOpen(v => !v) : setCollapsed(v => !v)}>
                <PanelLeft size={20} strokeWidth={1.65}/>
              </IconActionButton>}
            </div>
            {showConvPane && !compact && <div className="ca-list-head" ref={el => { if(el) el.inert = !paneOpen; }}>
              <h2>会话</h2>
              <IconActionButton label={privateList ? "显示消息摘要" : "隐藏消息摘要"} data-testid="toggle-excerpts"
                onClick={toggleExcerpts}>
                {privateList ? <EyeOff size={16}/> : <Eye size={16}/>}
              </IconActionButton>
              <IconActionButton label="添加会话" onClick={() => setTab("collect")}><Plus size={18}/></IconActionButton>
            </div>}
            <div className="ca-head-context flex min-w-0 items-center gap-2">
              {topReturn && !original && (
                <button
                  type="button"
                  data-testid="nav-back-btn"
                  title={`${topReturn.label}  Alt+←`}
                  aria-label={topReturn.label}
                  onClick={goBack}
                  className="ca-titlebar-no-drag ca-back-btn"
                >
                  <ArrowLeft size={15} strokeWidth={1.9} />
                  <span>{topReturn.label}</span>
                </button>
              )}
              {tab === "messages" && selectedConv ? (
                <button type="button" onClick={() => openDetailsForConv(selectedConv)} className="ca-titlebar-no-drag flex min-w-0 items-baseline gap-2">
                  <h1
                    data-testid="active-conv-title"
                    className="truncate text-[13px] font-semibold text-[var(--text-primary)]"
                  >
                    {selectedConv.title}
                  </h1>
                  <span className="hidden shrink-0 text-[11px] text-[var(--text-muted)] sm:inline">
                    {selectedConv.platform === "wechat" ? "微信" : "QQ"} ·{" "}
                    {selectedConv.chat_type === "group" ? "群聊" : "私聊"}
                  </span>
                </button>
              ) : (
                <div className="flex min-w-0 items-baseline gap-2">
                  <span className="truncate text-[13px] font-semibold text-[var(--text-primary)]">
                    {tab === "report"
                      ? reportSubMode === "personal"
                        ? "个人报告"
                        : `报告 · ${selectedConv?.title || "年度分析"}`
                      : TAB_TITLES[tab]}
                  </span>
                </div>
              )}
            </div>

            {/* Clean Drag Region */}
            <div
              data-testid="titlebar-drag-region"
              className="ca-titlebar-drag h-full min-w-[48px] flex-1"
            />

            {(tab==="report" || tab==="persons") && <div className="ca-titlebar-no-drag pr-2">
              <IconActionButton label="图表配色" data-testid="chart-colors" onClick={()=>customize({tab:"charts"})}>
                <Palette size={18}/>
              </IconActionButton>
            </div>}

            {/* Right Interactive Command Actions (Messages view) */}
            {tab === "messages" && selectedConv && (
              <div className="ca-titlebar-no-drag flex shrink-0 items-center gap-1 pr-2">
                <AnimatePresence initial={false}>
                  {searchExpanded && (
                    <motion.div
                      key="inline-search-box"
                      initial={{ opacity: 0, width: 0 }}
                      animate={{ opacity: 1, width: 204 }}
                      exit={{ opacity: 0, width: 0 }}
                      transition={{ duration: 0.16, ease: "easeOut" }}
                      className="overflow-hidden"
                    >
                      <div className="ca-input flex h-[28px] items-center px-2.5">
                        <input
                          ref={msgSearchInputRef}
                          type="text" role="searchbox"
                          data-testid="msg-search-input"
                          value={msgQuery}
                          onChange={(e) => {
                            setMsgQuery(e.target.value);
                            setMsgOffset(0);
                          }}
                          onKeyDown={(e) => {
                            if (e.key === "Escape") {
                              e.preventDefault();
                              setMsgQuery("");
                              setMsgOffset(0);
                              setSearchExpanded(false);
                            }
                          }}
                          placeholder="搜索消息"
                          className="min-w-0 flex-1 bg-transparent text-xs text-[var(--text-primary)] outline-none placeholder:text-[var(--text-muted)]"
                        />
                        {msgQuery && (
                          <button
                            type="button"
                            aria-label="清除搜索"
                            onClick={() => {
                              setMsgQuery("");
                              setMsgOffset(0);
                              msgSearchInputRef.current?.focus();
                            }}
                            className="ml-1 text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                          >
                            <X className="h-3.5 w-3.5" />
                          </button>
                        )}
                      </div>
                    </motion.div>
                  )}
                </AnimatePresence>

                <IconActionButton
                  label={searchExpanded ? "收起会话搜索" : "查找消息  Ctrl F"}
                  data-testid="toolbar-search-btn"
                  active={searchExpanded || Boolean(msgQuery)}
                  onClick={() => {
                    if (searchExpanded && !msgQuery) {
                      setSearchExpanded(false);
                    } else {
                      openSearchAndFocus();
                    }
                  }}
                >
                  <Search className="h-[16px] w-[16px]" strokeWidth={1.75} />
                </IconActionButton>

                {/* Filter Popover */}
                <Popover open={filterPopoverOpen} onOpenChange={setFilterPopoverOpen}>
                  <PopoverTrigger asChild>
                    <IconActionButton
                      label="筛选消息"
                      data-testid="toolbar-filter-btn"
                      active={filterPopoverOpen || activeFilterCount > 0}
                      dot={activeFilterCount > 0}
                    >
                      <SlidersHorizontal className="h-[16px] w-[16px]" strokeWidth={1.75} />
                    </IconActionButton>
                  </PopoverTrigger>
                  <PopoverContent
                    data-testid="filter-popover"
                    align="end"
                    className="ca-msg-filter w-[300px] space-y-3 p-3.5 text-xs"
                  >
                    <div className="ca-filter-heading flex items-center justify-between">
                      <span className="font-semibold text-[var(--text-primary)]">筛选消息</span>
                      {hasActiveMsgFilters && (
                        <button
                          type="button"
                          onClick={clearMessageFilters}
                          className="text-[11px] font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                        >
                          清空全部
                        </button>
                      )}
                    </div>

                    <div className="space-y-1">
                      <label className="text-[11px] text-[var(--text-muted)]">发送者</label>
                      <ChoiceMenu
                        label="发送者过滤" flyout
                        value={msgSenderUid}
                        onValueChange={v => {
                          setMsgSenderUid(v);
                          setMsgOffset(0);
                        }}
                        className="w-full"
                        conversationId={selectedConvId ?? undefined} items={[{value:"", label:"全部发送者", count:msgSenders.length}, ...msgSenders.map(s=>({value:s.sender_uid,label:s.display_name,count:s.message_count}))]}
                      />
                    </div>

                    <div className="space-y-1">
                      <label className="text-[11px] text-[var(--text-muted)]">消息类型</label>
                      <ChoiceMenu
                        label="消息类型过滤" flyout
                        value={msgTypeFilter}
                        onValueChange={v => {
                          setMsgTypeFilter(v);
                          setMsgOffset(0);
                        }}
                        className="w-full"
                        items={MSG_TYPE_OPTIONS.map(([value,label]) => ({value,label}))}
                      />
                    </div>

                    <div className="space-y-1">
                      <label className="text-[11px] text-[var(--text-muted)]">日期范围</label>
                      <DateRangeControl
                        start={msgStartDate}
                        end={msgEndDate}
                        onStartChange={(date) => {
                          setMsgStartDate(date);
                          setMsgYearFilter("");
                          setMsgExactDate("");
                          setMsgOffset(0);
                        }}
                        onEndChange={(date) => {
                          setMsgEndDate(date);
                          setMsgYearFilter("");
                          setMsgExactDate("");
                          setMsgOffset(0);
                        }}
                      />
                    </div>

                    <label className="ca-attachment-toggle">
                      仅含附件
                      <input
                        type="checkbox"
                        checked={msgHasMedia}
                        onChange={(e) => {
                          setMsgHasMedia(e.target.checked);
                          setMsgOffset(0);
                        }}
                      />
                    </label>
                  </PopoverContent>
                </Popover>

                {/* Export Dropdown */}
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <IconActionButton label="导出会话" data-testid="toolbar-export-btn">
                      <Download className="h-[16px] w-[16px]" strokeWidth={1.75} />
                    </IconActionButton>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent data-testid="toolbar-export-menu" align="end">
                    <DropdownMenuItem onSelect={() => handleExport("html")}>
                      <FileText className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                      <span>导出离线 HTML（含媒体）</span>
                    </DropdownMenuItem>
                    <DropdownMenuItem onSelect={() => handleExport("json")}>
                      <FileText className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                      <span>导出 JSON 数据</span>
                    </DropdownMenuItem>
                    <DropdownMenuItem onSelect={() => handleExport("markdown")}>
                      <FileText className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                      <span>导出 Markdown 文档</span>
                    </DropdownMenuItem>
                    <DropdownMenuItem onSelect={() => handleExport("excel")}>
                      <FileSpreadsheet className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                      <span>导出 Excel 表格 (.xlsx)</span>
                    </DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>

                {/* More Menu */}
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <IconActionButton label="更多操作" data-testid="toolbar-more-btn">
                      <MoreHorizontal className="h-[16px] w-[16px]" strokeWidth={1.75} />
                    </IconActionButton>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent data-testid="toolbar-more-menu" align="end">
                    <DropdownMenuItem
                      data-testid="toolbar-more-details"
                      onSelect={() => openDetailsForConv(selectedConv)}
                    >
                      <Info className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                      <span>会话详情与 ID 统计</span>
                    </DropdownMenuItem>
                    <DropdownMenuItem
                      data-testid="toolbar-more-report"
                      onSelect={() => {
                        setReportSubMode("conversation");
                        setTab("report");
                      }}
                    >
                      <BarChart3 className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                      <span>查看年度分析报告</span>
                    </DropdownMenuItem>
                    {currentHasSyncAlert && (
                      <DropdownMenuItem onSelect={() => handleRecoverMedia(selectedConv.id)}>
                        <RefreshCw className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                        <span>刷新索引并重试附件</span>
                      </DropdownMenuItem>
                    )}
                    <DropdownMenuSeparator />
                    <DropdownMenuSub>
                      <DropdownMenuSubTrigger>
                        <span className="inline-flex items-center gap-2">
                          {resolvedTheme === "dark" ? (
                            <Moon className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                          ) : (
                            <Sun className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                          )}
                          <span>外观主题</span>
                        </span>
                        <ChevronRight className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                      </DropdownMenuSubTrigger>
                      <DropdownMenuSubContent>
                        <DropdownMenuItem onSelect={() => setThemeMode("system")}>
                          <span>跟随系统</span>
                        </DropdownMenuItem>
                        <DropdownMenuItem onSelect={() => setThemeMode("light")}>
                          <span>浅色主题</span>
                        </DropdownMenuItem>
                        <DropdownMenuItem onSelect={() => setThemeMode("dark")}>
                          <span>深色主题</span>
                        </DropdownMenuItem>
                        <DropdownMenuItem onSelect={()=>customize({tab:"themes"})}>自定义外观</DropdownMenuItem>
                      </DropdownMenuSubContent>
                    </DropdownMenuSub>
                  </DropdownMenuContent>
                </DropdownMenu>
              </div>
            )}

            {/* Native Windows 10/11 Controls Overlay Safe Clearance */}
            <div
              data-testid="titlebar-wco-spacer"
              className="h-full shrink-0"
              style={{ width: wcoReserveWidth }}
            />
          </header>

          {/* Main 3-Tier Workspace Below Command Bar */}
          <div className="ca-workspace flex min-h-0 flex-1 overflow-hidden">
            {/* Tier 1: Compact Monochrome Navigation Rail (NO brand badge / NO app title / NO divider line) */}
            <nav
              aria-label="主导航"
              className="ca-rail"
            >
              {[PRIMARY_NAV, SECONDARY_NAV].map((group, i) => (
                <div className="ca-rail-group" key={i}>
                  {group.map(({ key, label, Icon }) => (
                    <IconActionButton key={key} data-testid={`nav-${key}`} label={label} side="right"
                      aria-current={tab === key ? "page" : undefined} onClick={() => {
                        setReturnStack([]);
                        setTab(key);
                      }}>
                      {tab === key && <motion.span layoutId="rail-active-pill" className="absolute inset-0 rounded-xl bg-[var(--surface-selected)]"
                        transition={{ type: "spring", bounce: 0.12, duration: .23 }} />}
                      <Icon className="relative z-10" size={i ? 19 : 21} strokeWidth={1.65}/>
                    </IconActionButton>
                  ))}
                </div>
              ))}

              {/* Bottom Theme Switcher */}
              <div className="ca-rail-bottom">
                <IconActionButton data-testid="theme-switcher-btn" label="自定义外观" side="right"
                  aria-expanded={!!panel} onClick={()=>customize(panel?null:{tab:"themes"})}>
                  <Palette size={20} strokeWidth={1.65}/>
                </IconActionButton>
              </div>
            </nav>

            {/* Tier 2: Plain Borderless Conversation List */}
            {showConvPane && (
              <aside
                data-testid="conversation-list-pane"
                ref={el => { if (el) el.inert = !paneOpen; }}
                className={`ca-conv-pane ${compact ? "compact" : ""} ${paneOpen ? "open" : ""}`}
              >
                <div className="ca-conv-inner">
                <div className="space-y-3 px-4 pt-2 pb-3">
                  {compact && <div className="flex items-center justify-between">
                    <strong>会话</strong>
                    <IconActionButton label={privateList ? "显示消息摘要" : "隐藏消息摘要"}
                      onClick={toggleExcerpts}>
                      {privateList?<EyeOff size={16}/>:<Eye size={16}/>}
                    </IconActionButton>
                    <IconActionButton label="添加会话" onClick={() => setTab("collect")}><Plus size={17}/></IconActionButton>
                  </div>}
                  <label className="ca-list-search">
                    <Search size={16} strokeWidth={1.65}/>
                    <input ref={convInput} aria-label="搜索会话" onKeyDown={e => {
                      if (e.key === "Enter" && !e.nativeEvent.isComposing && filteredConversations.length) handleSelectConversation(filteredConversations[0]);
                    }}
                    type="search"
                    value={convSearch}
                    onChange={(e) => setConvSearch(e.target.value)}
                    placeholder="搜索会话"
                      className="min-w-0 flex-1"
                    />
                    {!convSearch && <kbd>Ctrl K</kbd>}
                  </label>
                  <div className="ca-platform flex items-center gap-1 text-xs">
                    {([
                      ["", "全部"],
                      ["wechat", "微信"],
                      ["qq", "QQ"],
                    ] as const).map(([v, lbl]) => (
                      <button
                        key={v || "all"}
                        type="button"
                        onClick={() => setConvPlatformFilter(v)}
                        aria-pressed={convPlatformFilter === v}
                        className="rounded-lg px-3 py-1.5 transition-colors"
                      >
                        {lbl}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="min-h-0 flex-1 space-y-0.5 overflow-y-auto px-2 pb-3">
                  {filteredConversations.length === 0 ? (
                    <div className="px-3 py-6 text-center text-xs text-[var(--text-muted)]">
                      {conversations.length === 0
                        ? "暂无已归档会话，请在「同步」页直连微信或 QQ。"
                        : "无匹配会话"}
                    </div>
                  ) : (
                    filteredConversations.map((c) => {
                      const active = c.id === selectedConvId;
                      const compactDate = fmtCompactDate(c.last_message_ms ?? c.coverage_end_ms);
                      const hasWarn = c.sync_health && !["ok", "idle"].includes(c.sync_health.sync_status);
                      const source = (c.platform === "wechat" ? "微信" : "QQ") + " · " + (c.chat_type === "group" ? "群聊" : "私聊");
                      return (
                        <ContextMenu key={c.id}>
                          <ContextMenuTrigger asChild>
                            <button
                              type="button"
                              data-testid={`conv-item-${c.id}`}
                              onClick={() => handleSelectConversation(c)}
                              title={c.title + " · " + source}
                              aria-current={active ? "true" : undefined}
                              className="ca-chat-item"
                            >
                              <Portrait conversationId={c.id} group={c.chat_type === "group"} size={41}/>
                              <span className="min-w-0 flex-1">
                                <span className="flex items-baseline justify-between gap-2">
                                  <strong className="truncate">{c.title}</strong>
                                  <time className="shrink-0">{compactDate}</time>
                                </span>
                                <span className="ca-excerpt">
                                  <span className="truncate">{privateList || !c.last_message ? source : c.last_message}</span>
                                  {hasWarn && <span className="ml-auto h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--dot-warn)]" title="同步需要关注"/>}
                                </span>
                              </span>
                            </button>
                          </ContextMenuTrigger>

                          <ContextMenuContent data-testid="conv-ctx-menu">
                            <ContextMenuItem
                              data-testid="conv-ctx-open"
                              onSelect={() => {
                                handleSelectConversation(c);
                                setTab("messages");
                              }}
                            >
                              <span>打开会话消息</span>
                            </ContextMenuItem>
                            <ContextMenuItem
                              data-testid="conv-ctx-report"
                              onSelect={() => {
                                handleSelectConversation(c);
                                setReportSubMode("conversation");
                                setTab("report");
                              }}
                            >
                              <span>查看年度报告</span>
                            </ContextMenuItem>
                            <ContextMenuItem
                              data-testid="conv-ctx-details"
                              onSelect={() => openDetailsForConv(c)}
                            >
                              <span>会话详情</span>
                            </ContextMenuItem>
                            <ContextMenuSeparator />
                            <ContextMenuSub>
                              <ContextMenuSubTrigger data-testid="conv-ctx-export-sub">
                                <span>导出归档</span>
                                <ChevronRight className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                              </ContextMenuSubTrigger>
                              <ContextMenuSubContent data-testid="conv-ctx-export-submenu">
                                <ContextMenuItem
                                  data-testid="conv-ctx-export-html"
                                  onSelect={() => handleExportForConv(c, "html")}
                                >
                                  <span>离线 HTML（含媒体）</span>
                                </ContextMenuItem>
                                <ContextMenuItem
                                  data-testid="conv-ctx-export-json"
                                  onSelect={() => handleExportForConv(c, "json")}
                                >
                                  <span>JSON 数据</span>
                                </ContextMenuItem>
                                <ContextMenuItem
                                  data-testid="conv-ctx-export-markdown"
                                  onSelect={() => handleExportForConv(c, "markdown")}
                                >
                                  <span>Markdown 文档</span>
                                </ContextMenuItem>
                                <ContextMenuItem
                                  data-testid="conv-ctx-export-excel"
                                  onSelect={() => handleExportForConv(c, "excel")}
                                >
                                  <span>Excel 表格 (.xlsx)</span>
                                </ContextMenuItem>
                              </ContextMenuSubContent>
                            </ContextMenuSub>
                          </ContextMenuContent>
                        </ContextMenu>
                      );
                    })
                  )}
                </div>
                </div>
              </aside>
            )}

            {/* Tier 3: Main Monochrome Canvas */}
            {compact && mobileConvOpen && showConvPane && <button type="button" className="ca-list-shade" aria-label="收起会话列表" onClick={()=>setMobileConvOpen(false)} />}
            <div className="relative flex min-w-0 flex-1 overflow-hidden">
              <div className="flex min-w-0 flex-1 flex-col">
                {/* Active Filters / Subtle Dot Alert Strip (ZERO border-b / ZERO colored capsule) */}
                <Reveal open={Boolean(tab === "messages" && selectedConv && (hasActiveMsgFilters || currentHasSyncAlert))}>
                  <div className="flex flex-wrap items-center justify-between gap-2 bg-[var(--surface-canvas)] px-4 pt-2.5 pb-1 text-[11px] sm:px-7">
                    <div className="flex flex-wrap items-center gap-1.5">
                      {msgQuery.trim() && (
                        <span className="inline-flex items-center gap-1 rounded-md bg-[var(--surface-subtle)] px-2.5 py-0.5 text-[var(--text-primary)]">
                          关键词：{msgQuery}
                          <button
                            type="button"
                            aria-label="移除关键词筛选"
                            onClick={() => setMsgQuery("")}
                            className="text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                          >
                            <X className="h-3 w-3" />
                          </button>
                        </span>
                      )}
                      {msgExactDate && (
                        <span
                          data-testid="active-filter-chip-date"
                          className="inline-flex items-center gap-1 rounded-md bg-[var(--surface-selected)] px-2.5 py-0.5 font-medium text-[var(--text-primary)]"
                        >
                          日期：{msgExactDate}
                          <button
                            type="button"
                            aria-label="移除日期筛选"
                            onClick={() => setMsgExactDate("")}
                          >
                            <X className="h-3 w-3" />
                          </button>
                        </span>
                      )}
                      {msgSenderUid && (
                        <span className="inline-flex items-center gap-1 rounded-md bg-[var(--surface-subtle)] px-2.5 py-0.5 text-[var(--text-primary)]">
                          发送者：{msgSenders.find((s) => s.sender_uid === msgSenderUid)?.display_name || msgSenderUid}
                          <button type="button" onClick={() => setMsgSenderUid("")}>
                            <X className="h-3 w-3" />
                          </button>
                        </span>
                      )}
                      {msgTypeFilter && (
                        <span className="inline-flex items-center gap-1 rounded-md bg-[var(--surface-subtle)] px-2.5 py-0.5 text-[var(--text-primary)]">
                          类型：{MSG_TYPE_OPTIONS.find((o) => o[0] === msgTypeFilter)?.[1] || msgTypeFilter}
                          <button type="button" onClick={() => setMsgTypeFilter("")}>
                            <X className="h-3 w-3" />
                          </button>
                        </span>
                      )}
                      {(msgStartDate || msgEndDate) && (
                        <span className="inline-flex items-center gap-1 rounded-md bg-[var(--surface-subtle)] px-2.5 py-0.5 text-[var(--text-primary)]">
                          范围：{msgStartDate || "最早"} ~ {msgEndDate || "最新"}
                          <button
                            type="button"
                            onClick={() => {
                              setMsgStartDate("");
                              setMsgEndDate("");
                            }}
                          >
                            <X className="h-3 w-3" />
                          </button>
                        </span>
                      )}
                      {msgHasMedia && (
                        <span className="inline-flex items-center gap-1 rounded-md bg-[var(--surface-subtle)] px-2.5 py-0.5 text-[var(--text-primary)]">
                          仅含媒体
                          <button type="button" onClick={() => setMsgHasMedia(false)}>
                            <X className="h-3 w-3" />
                          </button>
                        </span>
                      )}
                      {hasActiveMsgFilters && (
                        <button
                          type="button"
                          onClick={clearMessageFilters}
                          className="px-1.5 text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                        >
                          清空
                        </button>
                      )}
                    </div>

                    {currentHasSyncAlert && syncHealthDetail && selectedConv && (
                      <button
                        type="button"
                        onClick={() => openDetailsForConv(selectedConv)}
                        className="rounded-md px-2 py-0.5 transition-colors hover:bg-[var(--surface-hover)]"
                      >
                        <StatusIndicator dot="warn">
                          同步提示：
                          {syncHealthDetail.sync_status === "auth_expired" ? "需要重新登录"
                            : syncHealthDetail.sync_status === "failed" ? "同步失败"
                            : syncHealthDetail.pending_media_count > 0
                            ? `待重试 ${syncHealthDetail.pending_media_count}`
                            : syncHealthDetail.missing_local_media_count
                            ? `未缓存附件 ${syncHealthDetail.missing_local_media_count}`
                            : syncHealthDetail.failed_media_count ? `附件失败 ${syncHealthDetail.failed_media_count}`
                            : syncHealthDetail.gap_count ? `缺口 ${syncHealthDetail.gap_count}`
                            : syncHealthDetail.sync_status === "idle" ? "尚未同步" : "查看详情"}
                        </StatusIndicator>
                      </button>
                    )}
                  </div>
                </Reveal>

                {/* Scrollable Main Content */}
                <main
                  ref={mainScrollRef}
                  data-testid="main-scroll-pane"
                  className="min-w-0 flex-1 overflow-y-auto px-4 py-5 sm:px-7"
                >
                  <Reveal open={Boolean(errorMsg)}>
                    <div className="mb-4 rounded-xl bg-[var(--surface-danger-soft)] px-4 py-2.5 text-xs text-[var(--text-danger)]" role="alert">
                      {errorMsg}
                    </div>
                  </Reveal>

                  <AnimatePresence initial={false} mode="wait">
                    <motion.div
                      key={tab}
                      data-testid="workspace-view"
                      data-view={tab}
                      initial={reduceMotion ? false : { opacity: 0, y: 6 }}
                      animate={{ opacity: 1, y: 0 }}
                      exit={reduceMotion ? undefined : { opacity: 0, pointerEvents: "none", transition: { duration: 0.08 } }}
                      transition={{ duration: reduceMotion ? 0 : 0.18, ease: "easeOut" }}
                    >
                  {tab === "bookmarks" && (
                    <section className="ca-saved mx-auto max-w-3xl">
                      {!bookmarks.length && <p className="ca-empty-tip">右键一条消息，选择「收藏消息」后就能在这里找到它。</p>}
                      {bookmarks.map(hit => (
                        <div key={hit.id} className="ca-saved-row">
                          <button type="button" data-testid={`bookmark-${hit.id}`} className="flex min-w-0 flex-1 items-center gap-4 text-left" onClick={()=>locateMessage(hit)}>
                            <Portrait conversationId={hit.conversation_id} senderUid={hit.sender_uid}/>
                            <div className="min-w-0">
                              <div className="flex items-baseline gap-3"><strong className="truncate">{hit.conversation_title}</strong>
                                <small>{hit.platform === "wechat" ? "微信" : "QQ"} · {fmtDateTimeOrUnknown(hit.timestamp_ms)}</small>
                              </div>
                              <div className="truncate">{hit.sender_name_snapshot}　{hit.content_text}</div>
                            </div>
                          </button>
                          <IconActionButton label="取消收藏" onClick={()=>toggleBookmark(hit.id)}><BookmarkCheck size={17}/></IconActionButton>
                        </div>
                      ))}
                    </section>
                  )}
                  {tab === "collect" && (
                    <CollectorPanel
                      onArchivedSuccess={async (cids) => {
                        for (const cid of cids) invalidateConversationCache(cid);
                        setDataRev((v) => v + 1);
                        await loadInitial(true);
                        if (cids.length > 0) setSelectedConvId(cids[0]);
                      }}
                      onJumpMessages={(cid) => {
                        pushReturnEntry("返回同步");
                        if (cid) setSelectedConvId(cid);
                        clearMessageFilters();
                        const count=conversations.find(c=>c.id===cid)?.message_count || 0;
                        if(count>0){
                          setMsgOffset(Math.floor((count-1)/50)*50);
                          jumpLast.current=true;
                        }
                        setTab("messages");
                      }}
                      onJumpReport={(cid) => {
                        pushReturnEntry("返回同步");
                        if (cid) setSelectedConvId(cid);
                        setReportSubMode("conversation");
                        setTab("report");
                      }}
                      onJumpManualImport={() => setTab("batches")}
                    />
                  )}

                  {tab === "messages" && !selectedConv && (
                    <div className="ca-section mx-auto max-w-xl space-y-3 p-8 text-center">
                      <h2 className="text-base font-semibold text-[var(--text-primary)]">
                        尚未选择或归档任何会话
                      </h2>
                      <p className="text-xs text-[var(--text-secondary)]">
                        前往「同步」连接已登录的电脑版微信与 QQ，勾选会话即可归档与浏览记录。
                      </p>
                      <div className="flex justify-center gap-2 pt-1">
                        <button
                          type="button"
                          onClick={() => setTab("collect")}
                          className="ca-btn-primary px-4 py-1.5 text-xs"
                        >
                          前往直连同步
                        </button>
                        <button
                          type="button"
                          onClick={() => setTab("batches")}
                          className="ca-btn px-4 py-1.5 text-xs"
                        >
                          手动导入导出包
                        </button>
                      </div>
                    </div>
                  )}

                  {tab === "messages" && selectedConv && (
                    <motion.div
                      key={`msg-view-${selectedConv.id}`}
                      initial={{ opacity: 0 }}
                      animate={{ opacity: 1 }}
                      transition={{ duration: 0.14 }}
                      className="ca-thread mx-auto max-w-[860px] space-y-3"
                    >
                      {!convLoading && msgTotal === 0 ? (
                        <div
                          data-testid="messages-empty-state"
                          className="ca-section py-14 text-center text-xs text-[var(--text-muted)]"
                        >
                          <div>
                            {hasActiveMsgFilters
                              ? "当前筛选条件下没有匹配的消息（共 0 条）。"
                              : "该会话暂无消息记录（共 0 条）。"}
                          </div>
                          {hasActiveMsgFilters && (
                            <button
                              type="button"
                              onClick={clearMessageFilters}
                              className="ca-btn mt-3 px-3.5 py-1.5 text-xs"
                            >
                              清空所有筛选条件
                            </button>
                          )}
                        </div>
                      ) : (
                        <div className="ca-message-list space-y-6">
                          {groupedMessages.map((grp) => (
                            <section key={grp.dateLabel} className="space-y-0.5">
                              <div className="ca-day">
                                {grp.dateLabel}
                              </div>

                              <div>
                                {grp.rows.map(({ item: m, compressed }) => (
                                  <ContextMenu key={m.id}>
                                    <ContextMenuTrigger asChild>
                                      <article
                                        tabIndex={0}
                                        data-testid="msg-row"
                                        data-compressed={compressed ? "true" : "false"}
                                    id={`archive-message-${m.id}`}
                                    className={`ca-message ${compressed?"compact":""} ${m.msg_type==="system"?"notice":""}`}
                                  >
                                    {m.msg_type === "system" ? (
                                      <div>{m.timestamp_ms>0 && <time>{fmtClockOrUnknown(m.timestamp_ms)}　</time>}{m.content_text}</div>
                                    ) : (
                                      <>
                                        {!compressed && <Portrait conversationId={selectedConv.id} senderUid={m.sender_uid}/>}
                                        <div className="ca-msg-body">
                                          {!compressed && <div className="ca-meta">
                                            <span>{m.sender_name_snapshot || "未知成员"}</span>
                                            {m.timestamp_ms>0 && <time title={fmtClockOrUnknown(m.timestamp_ms)}>{fmtClockOrUnknown(m.timestamp_ms).slice(0,5)}</time>}
                                            {savedIds.has(m.id) && <Bookmark size={13} aria-label="已收藏"/>}
                                          </div>}
                                          {m.content_text && <div className="whitespace-pre-wrap">{m.content_text}</div>}
                                          {m.media.length > 0 && <div className="ca-attachments">
                                            {m.media.map((med, idx) => <MediaThumb key={m.id + "-" + idx} item={med}/>)}
                                          </div>}
                                        </div>
                                      </>
                                    )}
                                    {compressed && savedIds.has(m.id) && <Bookmark size={13} className="self-center" aria-label="已收藏"/>}
                                    <div className="ca-tools">
                                      {compressed && <time>{fmtClockOrUnknown(m.timestamp_ms)}</time>}
                                      <IconActionButton label="复制消息" onClick={()=>handleCopyMessageText(m)}><Copy size={15}/></IconActionButton>
                                      <IconActionButton label={savedIds.has(m.id) ? "取消收藏" : "收藏消息"} onClick={()=>toggleBookmark(m.id)}>
                                        {savedIds.has(m.id) ? <BookmarkCheck size={16}/> : <Bookmark size={16}/>}
                                      </IconActionButton>
                                    </div>
                                      </article>
                                    </ContextMenuTrigger>

                                    <ContextMenuContent data-testid="msg-ctx-menu">
                                      <ContextMenuItem
                                        data-testid="msg-ctx-copy-text"
                                        onSelect={() => handleCopyMessageText(m)}
                                      >
                                        <span className="inline-flex items-center gap-2">
                                          <Copy className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                                          <span>复制消息</span>
                                        </span>
                                      </ContextMenuItem>
                                      <ContextMenuItem
                                        data-testid="msg-ctx-copy-time"
                                        onSelect={() => handleCopyMessageTime(m)}
                                      >
                                        <span className="inline-flex items-center gap-2">
                                          <Clock className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                                          <span>复制时间</span>
                                        </span>
                                      </ContextMenuItem>
                                      <ContextMenuItem data-testid="msg-ctx-bookmark" onSelect={()=>toggleBookmark(m.id)}>
                                        <Bookmark size={15}/>{savedIds.has(m.id) ? "取消收藏" : "收藏消息"}
                                      </ContextMenuItem>
                                      <ContextMenuSeparator />
                                      <ContextMenuItem
                                        data-testid="msg-ctx-jump-day"
                                        disabled={!m.timestamp_ms || m.timestamp_ms <= 0}
                                        onSelect={() => handleJumpToMessageDay(m)}
                                      >
                                        <span className="inline-flex items-center gap-2">
                                          <Crosshair className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                                          <span>定位当天</span>
                                        </span>
                                      </ContextMenuItem>
                                    </ContextMenuContent>
                                  </ContextMenu>
                                ))}
                              </div>
                            </section>
                          ))}
                        </div>
                      )}

                      {msgTotal > 50 && (
                        <div className="flex items-center justify-between pt-4 pb-2 text-xs text-[var(--text-muted)]">
                          <button
                            type="button"
                            disabled={msgOffset === 0}
                            onClick={() => setMsgOffset(Math.max(0, msgOffset - 50))}
                            className="ca-btn px-3 py-1.5 text-xs"
                          >
                            上一页
                          </button>
                          <span data-testid="messages-pager-label">
                            显示 {msgOffset + 1} – {Math.min(msgTotal, msgOffset + 50)} / 共 {msgTotal} 条
                          </span>
                          <button
                            type="button"
                            disabled={msgOffset + 50 >= msgTotal}
                            onClick={() => setMsgOffset(msgOffset + 50)}
                            className="ca-btn px-3 py-1.5 text-xs"
                          >
                            下一页
                          </button>
                          <IconActionButton label="跳到最后一条" onClick={() => {
                            setMsgOffset(Math.floor((msgTotal - 1) / 50) * 50);
                            jumpLast.current = true;
                            if (msgOffset + 50 >= msgTotal) {mainScrollRef.current?.scrollTo({top:mainScrollRef.current.scrollHeight, behavior:reduceMotion?"auto":"smooth"});jumpLast.current=false;}
                          }}><ArrowDown size={16}/></IconActionButton>
                        </div>
                      )}
                    </motion.div>
                  )}

                  {tab === "report" && (
                    <div className="ca-report mx-auto max-w-5xl space-y-5">
                      {reportSubMode === "conversation" && <div className="flex flex-wrap items-center justify-between gap-2 pb-1">
                        {reportModeSelector}

                        {reportSubMode === "conversation" && selectedConv && (
                          <div className="flex flex-wrap items-center gap-1.5 text-xs">
                            {(["all", "year", "custom"] as RangeMode[]).map((m) => (
                              <button
                                key={m}
                                type="button"
                                onClick={() => {
                                  setRangeMode(m);
                                  if (m === "year" && selectedYear === "") {
                                    const yrs =
                                      selectedConv.available_years || reportData?.available_years || [];
                                    if (yrs.length > 0) setSelectedYear(yrs[yrs.length - 1]);
                                  }
                                }}
                                className={`rounded-lg px-2.5 py-1 font-medium transition-colors ${
                                  rangeMode === m
                                    ? "bg-[var(--surface-selected)] font-semibold text-[var(--text-primary)]"
                                    : "bg-[var(--surface-sidebar)] text-[var(--text-secondary)] hover:bg-[var(--surface-hover)]"
                                }`}
                              >
                                {m === "all" && "全时段"}
                                {m === "year" && "按年份"}
                                {m === "custom" && "自定义"}
                              </button>
                            ))}
                            <DropdownMenu>
                              <DropdownMenuTrigger asChild><IconActionButton label="导出报告"><Download size={17}/></IconActionButton></DropdownMenuTrigger>
                              <DropdownMenuContent align="end">
                                {(["html","json","markdown","excel"] as ExportFormat[]).map(fmt=>
                                  <DropdownMenuItem key={fmt} onSelect={()=>{setExportFormat(fmt);handleExport(fmt);}}>
                                    {{html:"离线 HTML",json:"JSON",markdown:"Markdown",excel:"Excel"}[fmt]}
                                  </DropdownMenuItem>)}
                              </DropdownMenuContent>
                            </DropdownMenu>
                          </div>
                        )}
                      </div>}

                      <Reveal
                        open={reportSubMode === "conversation" && !!selectedConv && rangeMode === "year"}
                      >
                        <ChoiceMenu
                          label="报告年份"
                          value={selectedYear}
                          onValueChange={v => setSelectedYear(v ? Number(v) : "")}
                          items={(selectedConv?.available_years || reportData?.available_years || []).map((y:number) => ({value:y,label:y+" 年"}))}
                        />
                      </Reveal>
                      <Reveal
                        open={reportSubMode === "conversation" && !!selectedConv && rangeMode === "custom"}
                      >
                        <DateRangeControl
                          start={startDate}
                          end={endDate}
                          onStartChange={setStartDate}
                          onEndChange={setEndDate}
                        />
                      </Reveal>

                      {reportSubMode === "personal" ? (
                        <PersonalReportPanel
                          jump={locateMessage}
                          modeSelector={reportModeSelector}
                          conversations={conversations}
                          initialState={personalRestoreSeed}
                          onStateChange={handlePersonalStateChange}
                          mergeVariants={mergeVariants}
                          onToggleMergeVariants={handleToggleMergeVariants}
                          variantRev={variantRev}
                          dataRev={dataRev}
                          onVariantsUpdated={handleVariantsUpdated}
                          onOpenHeatmapDrawer={openHeatmapDrawer}
                          onOpenConversation={(cid) => {
                            pushReturnEntry("返回个人报告");
                            setSelectedConvId(cid);
                            clearMessageFilters();
                            setTab("messages");
                          }}
                        />
                      ) : !selectedConv ? (
                        <div className="ca-section p-6 text-xs text-[var(--text-muted)]">
                          请先从左侧选择一个已归档会话，或切换上方「个人报告」。
                        </div>
                      ) : (
                        <div className="space-y-5">
                          {exportMsg && (
                            <div className="rounded-xl bg-[var(--surface-sidebar)] px-4 py-2 text-xs text-[var(--text-primary)]">
                              {exportMsg}
                            </div>
                          )}

                          {currentHasSyncAlert && syncHealthDetail && syncHealthDetail.conversation_id === selectedConv.id && (
                            <SyncStatusBar
                              detail={syncHealthDetail}
                              recovering={recoveringMedia}
                              recoverNotice={recoverNotice}
                              onRecoverMedia={handleRecoverMedia}
                            />
                          )}

                          {reportData && (
                            <>
                              <div>
                                <div className="flex flex-wrap items-baseline justify-between gap-2">
                                  <h2 className="text-lg font-bold text-[var(--text-primary)]">
                                    数据总览
                                  </h2>
                                  <span className="text-xs text-[var(--text-muted)]">
                                    {reportData.time_range?.label || "全时段"}
                                  </span>
                                </div>
                                <div className="ca-statline">
                                  <div className="rounded-xl bg-[var(--surface-sidebar)] px-4 py-3.5">
                                    <div className="text-xs text-[var(--text-muted)]">消息总数</div>
                                    <div className="mt-1 text-2xl font-bold text-[var(--text-primary)]">
                                      {Number(reportData.summary.total_messages).toLocaleString()}
                                    </div>
                                    {(reportData.summary.unknown_time_messages ?? 0) > 0 && (
                                      <div className="mt-0.5 text-[11px] text-[var(--text-muted)]">
                                        含时间未知 {reportData.summary.unknown_time_messages} 条
                                      </div>
                                    )}
                                  </div>
                                  <div className="rounded-xl bg-[var(--surface-sidebar)] px-4 py-3.5">
                                    <div className="text-xs text-[var(--text-muted)]">活跃天数</div>
                                    <div className="mt-1 text-2xl font-bold text-[var(--text-primary)]">
                                      {reportData.summary.active_days}
                                    </div>
                                  </div>
                                  <div className="rounded-xl bg-[var(--surface-sidebar)] px-4 py-3.5">
                                    <div className="text-xs text-[var(--text-muted)]">总字符数</div>
                                    <div className="mt-1 text-2xl font-bold text-[var(--text-primary)]">
                                      {Number(reportData.summary.total_chars).toLocaleString()}
                                    </div>
                                  </div>
                                  <div className="rounded-xl bg-[var(--surface-sidebar)] px-4 py-3.5">
                                    <div className="text-xs text-[var(--text-muted)]">
                                      {reportData.bidirectional_stats ? "我方 / 对方" : "参与人 / 媒体"}
                                    </div>
                                    <div className="mt-1 text-xl font-bold text-[var(--text-primary)]">
                                      {reportData.bidirectional_stats
                                        ? `${reportData.bidirectional_stats.self_messages} / ${reportData.bidirectional_stats.peer_messages}`
                                        : `${reportData.summary.participant_count} / ${reportData.summary.media_attachments}`}
                                    </div>
                                  </div>
                                </div>
                              </div>

                              <ActivityHeatmaps
                                dailyHeatmap={reportData.daily_heatmap || []}
                                weekdayHourMatrix={
                                  reportData.high_energy_analysis?.weekday_hour_matrix || []
                                }
                                selectedYear={rangeMode === "year" ? selectedYear : ""}
                                onSelectDate={(dateStr, triggerEl) =>
                                  openHeatmapDrawer(
                                    {
                                      sourceKind: "conversation",
                                      conversationId: selectedConv.id,
                                      title: selectedConv.title,
                                      year: rangeMode === "year" ? selectedYear : "",
                                      startDate: rangeMode === "custom" ? startDate : "",
                                      endDate: rangeMode === "custom" ? endDate : "",
                                      date: dateStr,
                                    },
                                    triggerEl
                                  )
                                }
                                onSelectWeekdayHour={(wd, hr, triggerEl) =>
                                  openHeatmapDrawer(
                                    {
                                      sourceKind: "conversation",
                                      conversationId: selectedConv.id,
                                      title: selectedConv.title,
                                      year: rangeMode === "year" ? selectedYear : "",
                                      startDate: rangeMode === "custom" ? startDate : "",
                                      endDate: rangeMode === "custom" ? endDate : "",
                                      weekday: wd,
                                      hour: hr,
                                    },
                                    triggerEl
                                  )
                                }
                              />

                              {reportData?.interaction_graph?.timeline?.total?.nodes?.length > 0 && (
                                <Suspense fallback={<div className="ca-section py-8 text-sm text-[var(--text-muted)]" role="status">正在加载关系图</div>}>
                                  <InteractionGraph conversationId={selectedConv.id}
                                    key={JSON.stringify([selectedConv.id,reportData.time_range])}
                                    ranking={reportData.interaction_graph.direct_ranking}
                                    timeline={reportData.interaction_graph.timeline}
                                    range={dates(reportData.time_range)}
                                    jump={locateMessage}
                                    showMessages={openHeatmapDrawer}
                                  />
                                </Suspense>
                              )}
                              {reportMediaPreview.length > 0 && (
                                <section className="ca-section">
                                  <div className="mb-3 flex items-center justify-between">
                                    <h3 className="text-sm font-semibold text-[var(--text-primary)]">
                                      会话归档媒体浏览
                                    </h3>
                                    <button
                                      type="button"
                                      onClick={() => {
                                        pushReturnEntry("返回年度报告");
                                        setMsgHasMedia(true);
                                        setTab("messages");
                                      }}
                                      className="text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:underline"
                                    >
                                      在会话中查看全部媒体 →
                                    </button>
                                  </div>
                                  <div className="flex flex-wrap gap-3">
                                    {reportMediaPreview.map((med, i) => (
                                      <MediaThumb key={`rep-med-${med.asset_id}-${i}`} item={med} />
                                    ))}
                                  </div>
                                </section>
                              )}


                              <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                                {hourlyChartOption && (
                                  <div className="ca-section">
                                    <h3 className="mb-2 text-sm font-semibold text-[var(--text-primary)]">
                                      24 小时活跃分布 <ChartPaint chart="hours"/>
                                    </h3>
                                    <EChartBox option={hourlyChartOption} />
                                  </div>
                                )}
                                <ActivityTrend daily={reportData.daily_heatmap} monthly={reportData.monthly_distribution}
                                  range={reportData.time_range} yearly={rangeMode === "year"}
                                  base={{sourceKind:"conversation", conversationId:selectedConv.id, title:selectedConv.title}}
                                  open={openHeatmapDrawer}/>
                                <WordBars words={reportData.top_words || []}
                                  filter={{conversation_ids:[selectedConv.id], ...dates(reportData.time_range)}}
                                  jump={locateMessage}
                                  mergeVariants={mergeVariants}
                                  onToggleMergeVariants={handleToggleMergeVariants}
                                  onVariantsUpdated={handleVariantsUpdated}
                                />
                                <SpeakerRanking speakers={reportData.rankings?.dragon_king}
                                  base={{sourceKind:"conversation",conversationId:selectedConv.id,
                                    title:selectedConv.title, ...drawerPeriod(reportData.time_range)}} open={openHeatmapDrawer}/>
                              </div>

                              {msgTypePieOption && reportData.high_energy_analysis && (
                                <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                                  <div className="ca-section">
                                    <h3 className="mb-2 text-sm font-semibold text-[var(--text-primary)]">
                                      消息类型分布 <ChartPaint chart="text"/>
                                    </h3>
                                    <EChartBox option={msgTypePieOption} />
                                  </div>
                                  <ReportMoments data={reportData.high_energy_analysis}
                                    base={{sourceKind:"conversation",conversationId:selectedConv.id,
                                    title:selectedConv.title, ...drawerPeriod(reportData.time_range)}} open={openHeatmapDrawer}/>
                                </div>
                              )}
                            </>
                          )}
                        </div>
                      )}
                    </div>
                  )}

                  {tab === "persons" && (
                    <CrossPlatformPanel
                      onOpenHeatmapDrawer={openHeatmapDrawer}
                      initialState={crossPlatformRestoreSeed}
                      onStateChange={handleCrossPlatformStateChange}
                    />
                  )}

                  {tab === "ai" && (
                    <AiAssistantPanel
                      conversations={conversations}
                      initialState={aiRestoreSeed}
                      onStateChange={handleAiStateChange}
                      onJumpMessage={(hit) => locateMessage(hit, { label: "返回 AI 洞察" })}
                      onJumpConversation={(cid) => {
                        pushReturnEntry("返回 AI 洞察");
                        setSelectedConvId(cid);
                        clearMessageFilters();
                        setTab("messages");
                      }}
                    />
                  )}

                  {tab === "scheduler" && (
                    <SchedulerPanel
                      conversations={conversations}
                      onDataUpdated={async () => {
                        await loadInitial(true);
                      }}
                    />
                  )}

                  {tab === "backup" && (
                    <DataBackupPanel
                      onDataUpdated={async () => {
                        clearAllSessionCache();
                        setDataRev((v) => v + 1);
                        await loadInitial();
                      }}
                    />
                  )}

                  {tab === "batches" && (
                    <div className="mx-auto max-w-5xl space-y-5">
                      {renderImportForm("导入并逐条对账")}

                      <section aria-label="归档记录">
                        {batches.length === 0 && <p className="ca-empty-tip">暂无归档记录</p>}
                        {batches.map(b => {
                          const status = b.text_status || b.status;
                          const text = ({committed:"文字已归档", success:"文字已归档", running:"归档中", pending:"待归档", failed:"文字归档失败", needs_review:"需要核对"} as Record<string,string>)[status] || "待核对";
                          const missing = b.media_missing ?? 0;
                          const pending = b.media_pending ?? 0;
                          const media = [missing ? missing+" 个附件缺失" : "", pending ? pending+" 个附件待重试" : "",
                            !missing && !pending && ["partial_failed","failed"].includes(b.media_status || "") ? "部分附件处理失败" : ""].filter(Boolean);
                          const source = ({qq_direct:"QQ 直连",wechat_direct:"微信直连",qce_api:"QQ 同步",qce_file:"QQ 导入",weflow_file:"微信导入"} as Record<string,string>)[b.source_type] || "本地归档";
                          return <details key={b.id} className="ca-batch">
                            <summary>
                              <span><b>{b.conversation_title || source}</b><small>{source}　{new Date(b.created_at).toLocaleString("zh-CN")}</small></span>
                              <span>{text}{media.length ? "，"+media.join("，") : b.media_ready ? "，"+b.media_ready+" 个附件已保存" : ""}</span>
                              <ChevronRight size={16}/>
                            </summary>
                            <div>
                              <p>第 {b.id} 批{b.is_repeat_package ? " · 重复导入" : ""}　共 {b.total_records} 条　新增 {b.inserted_count}　匹配 {b.matched_existing_count}　变更 {b.changed_existing_count}　待核对 {b.ambiguous_count}</p>
                              <p>附件 {b.media_referenced} 个　就绪 {b.media_ready}　待处理 {pending}　缺失 {missing}　未关联文件 {b.media_orphan_files}</p>
                              {b.error_message && <p className="break-all text-[var(--text-danger)]">{b.error_message}</p>}
                              {b.text_status==="committed" && (pending>0 || missing>0 || ["partial_failed","failed"].includes(b.media_status||"")) &&
                                <button type="button" className="ca-btn mt-2 px-3 py-1" disabled={recoveringMedia}
                                  onClick={()=>handleRecoverMedia(undefined,b.id)}>重试本批附件</button>}
                            </div>
                          </details>
                        })}
                      </section>
                    </div>
                  )}

                  {tab === "search" && (
                    <div className="mx-auto max-w-4xl space-y-5">
                      <form onSubmit={handleSearch} className="ca-section space-y-2 text-xs">
                        <div className="flex flex-wrap items-center gap-2">
                          <input
                            type="search"
                            data-testid="global-search-input"
                            value={searchQuery}
                            onChange={(e) => setSearchQuery(e.target.value)}
                            aria-label="搜索消息"
                            placeholder="搜索消息"
                            className="ca-input min-w-[180px] flex-1 px-3 py-1.5 text-sm"
                          />
                          <button
                            type="submit"
                            data-testid="global-search-submit"
                            className="ca-btn-primary px-4 py-1.5 text-xs"
                          >
                            搜索
                          </button>
                          <IconActionButton label="筛选" active={advancedSearch} data-testid="search-options" dot={!!(searchPlatform||searchMsgType||searchStartDate||searchEndDate)}
                            aria-expanded={advancedSearch} onClick={()=>setAdvancedSearch(v=>!v)}><SlidersHorizontal size={16}/></IconActionButton>
                          <button
                            type="button"
                            onClick={() => {
                              searchAbortRef.current?.abort();
                              setSearchLoading(false);
                              setSearchQuery("");
                              setSearchPlatform("");
                              setSearchMsgType("");
                              setSearchYear("");
                              setSearchStartDate("");
                              setSearchEndDate("");
                              setSearchDate("");
                              setSearchWeekday(null);
                              setSearchHour(null);
                              setSearchOffset(0);
                              setSearchHits([]);
                              setSearchMeta(null);
                            }}
                            className="ca-btn px-3 py-1.5 text-xs"
                          >
                            重置
                          </button>
                        </div>
                        <Reveal open={advancedSearch}>
                          <div className="flex flex-wrap items-center gap-2 pt-2">
                          <ChoiceMenu
                            label="检索平台"
                            value={searchPlatform}
                            onValueChange={v =>
                              setSearchPlatform(v as "" | "wechat" | "qq")
                            }
                            items={[{value:"",label:"全部平台"},{value:"wechat",label:"仅微信"},{value:"qq",label:"仅 QQ"}]}
                          />
                          <ChoiceMenu
                            label="检索类型"
                            value={searchMsgType}
                            onValueChange={v => setSearchMsgType(v)}
                            items={MSG_TYPE_OPTIONS.map(([value,label]) => ({value,label}))}
                          />
                          <DateRangeControl
                            start={searchStartDate}
                            end={searchEndDate}
                            onStartChange={(date) => {
                              setSearchStartDate(date);
                              setSearchYear("");
                            }}
                            onEndChange={(date) => {
                              setSearchEndDate(date);
                              setSearchYear("");
                            }}
                          />
                          </div>
                        </Reveal>
                      </form>
                      {!searchMeta && recent.length>0 && <div className="flex items-center gap-2 flex-wrap text-sm">
                        <small>最近搜索</small>{recent.map(q=><button key={q} className="ca-btn px-3 py-1 max-w-xs truncate" onClick={()=>setSearchQuery(q)}>{q}</button>)}
                        <button className="ca-btn-ghost px-3 py-1" onClick={()=>setRecent([])}>清空</button>
                      </div>}

                      {searchMeta && (
                        <div className="px-1 text-xs text-[var(--text-muted)]">
                          {searchLoading
                            ? "正在检索..."
                            : searchMeta.total === 0
                            ? `命中 0 条 · 耗时 ${searchMeta.elapsed_ms} ms`
                            : `显示 ${searchOffset + 1} – ${Math.min(searchMeta.total, searchOffset + 50)} / 共 ${searchMeta.total} 条 · 耗时 ${searchMeta.elapsed_ms} ms`}
                        </div>
                      )}

                      {searchMeta && !searchLoading && searchMeta.total === 0 ? (
                        <div className="ca-section py-10 text-center text-xs text-[var(--text-muted)]">
                          没有匹配该条件的记录（共 0 条）。
                        </div>
                      ) : (
                        <div className="space-y-2">
                          {searchHits.map((hit) => (
                            <div
                              key={hit.id}
                              data-testid="global-search-hit"
                              className="rounded-xl bg-[var(--surface-sidebar)] px-4 py-3 transition-colors hover:bg-[var(--surface-hover)]"
                            >
                              <div className="mb-1 flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--text-muted)]">
                                <span>
                                  <strong className="text-[var(--text-primary)]">
                                    {hit.conversation_title}
                                  </strong>{" "}
                                  · {hit.platform === "wechat" ? "微信" : "QQ"} ·{" "}
                                  {hit.sender_name_snapshot} · <span>{MSG_TYPE_OPTIONS.find(([key])=>key===hit.msg_type)?.[1] || "其他"}</span>
                                </span>
                                <div className="flex items-center gap-2">
                                  <span className="font-mono text-[11px]">
                                    {fmtDateTimeOrUnknown(hit.timestamp_ms)}
                                  </span>
                                  <button
                                    type="button"
                                    onClick={() => locateMessage(hit)}
                                    className="ca-btn px-2 py-0.5 text-[11px]"
                                  >
                                    定位原文
                                  </button>
                                </div>
                              </div>
                              {hit.content_text && (
                                <div className="whitespace-pre-wrap text-sm text-[var(--text-primary)]">
                                  {hit.content_text}
                                </div>
                              )}
                              {hit.media && hit.media.length > 0 && (
                                <div className="mt-2 flex flex-wrap gap-2">
                                  {hit.media.map((med, idx) => (
                                    <MediaThumb key={`${hit.id}-m-${idx}`} item={med} />
                                  ))}
                                </div>
                              )}
                            </div>
                          ))}
                        </div>
                      )}

                      {searchMeta && searchMeta.total > 50 && (
                        <div className="flex items-center justify-between pt-1 text-xs text-[var(--text-muted)]">
                          <button
                            type="button"
                            disabled={searchOffset === 0}
                            onClick={() => runFilteredSearch(Math.max(0, searchOffset - 50))}
                            className="ca-btn px-3 py-1.5 text-xs"
                          >
                            上一页
                          </button>
                          <span>
                            显示 {searchOffset + 1} – {Math.min(searchMeta.total, searchOffset + 50)} /
                            共 {searchMeta.total} 条
                          </span>
                          <button
                            type="button"
                            disabled={searchOffset + 50 >= searchMeta.total}
                            onClick={() => runFilteredSearch(searchOffset + 50)}
                            className="ca-btn px-3 py-1.5 text-xs"
                          >
                            下一页
                          </button>
                        </div>
                      )}
                    </div>
                  )}
                    </motion.div>
                  </AnimatePresence>
                </main>
              </div>

              {(drawerQuery || convDetailConv) && (
                <div aria-hidden="true" className="ca-drawer-shade" data-testid="detail-dismiss"
                  onClick={convDetailConv ? closeDetailsDrawer : closeHeatmapDrawer} />
              )}
              {/* On-demand Right-Side Conversation Detail Drawer */}
              <ConversationDetailDrawer
                open={Boolean(convDetailConv)}
                conversation={convDetailConv}
                syncHealth={convDetailHealth}
                recoveringMedia={recoveringMedia}
                recoverNotice={recoverNotice}
                onClose={closeDetailsDrawer}
                onRecoverMedia={(cid) => handleRecoverMedia(cid)}
                onOpenReport={(cid) => {
                  const c = conversations.find((x) => x.id === cid);
                  if (c) handleSelectConversation(c);
                  closeDetailsDrawer();
                  setReportSubMode("conversation");
                  setTab("report");
                }}
                onExport={(cid, fmt) => {
                  const c = conversations.find((x) => x.id === cid);
                  if (c) handleExportForConv(c, fmt);
                }}
                onCopyText={async (lbl, val) => {
                  const ok = await copyToClipboardSafe(val);
                  showToast(ok ? `已复制${lbl}：${val}` : `复制${lbl}失败`);
                }}
              />

              {/* Right-Side Heatmap Detail Drawer */}
              <HeatmapDetailDrawer
                query={drawerQuery}
                onClose={closeHeatmapDrawer}
                onJumpMessage={hit => locateMessage(hit, { label: "返回消息明细" })}
              />

              {original && <OriginalThread source={original} close={closeOriginal}
                bookmarks={savedIds} bookmark={toggleBookmark} copy={handleCopyMessageText} notice={toastMsg}/>}

              {/* Floating Non-Intrusive Action Toast */}
              <AnimatePresence>
                {toastMsg && !original && (
                  <motion.div
                    key="app-toast"
                    data-testid="app-toast"
                    initial={{ opacity: 0, y: 12 }}
                    animate={{ opacity: 1, y: 0 }}
                    exit={{ opacity: 0, y: 12 }}
                    transition={{ duration: 0.16 }}
                    className="pointer-events-none fixed right-5 bottom-5 z-50 max-w-sm rounded-xl bg-[var(--tooltip-bg)] px-3.5 py-2 text-xs font-medium text-[var(--tooltip-text)] shadow-xl"
                  >
                    {toastMsg}
                  </motion.div>
                )}
              </AnimatePresence>
            </div>
          </div>
          {panel && !dock && (
            <div aria-hidden="true" className="ca-drawer-shade ca-appearance-shade" data-testid="appearance-dismiss"
              onClick={() => customize(null)} />
          )}
          <AppearancePanel />
        </div>
      </TooltipProvider>
    </MotionConfig>
  );
}

export default function App() {
  return (
    <ThemeProvider>
      <ChatArchiveShell />
    </ThemeProvider>
  );
}
