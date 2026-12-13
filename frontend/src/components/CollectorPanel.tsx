import { Portrait } from "./Portrait";
import { IconActionButton, StatusIndicator } from "./UiPrimitives";
import { useEffect, useMemo, useRef, useState } from "react";
import { Check, Search, RefreshCw } from "lucide-react";
import { apiFetch } from "../api";
import { getCachedCollectorState, setCachedCollectorState } from "../sessionCache";
import { DateRangeControl } from "./DateControl";
import { Reveal } from "./Reveal";

interface Snapshot {
  snapshot_state?: "current" | "stale" | "unavailable";
  snapshot_at_ms?: number | null;
}

interface PlatformStatus extends Snapshot {
  account_avatar_key?: string;
  platform: "wechat" | "qq";
  available: boolean;
  client_running: boolean;
  client_version: string | null;
  connected: boolean;
  account_masked?: string | null;
  self_uin_masked?: string | null;
  self_name?: string;
  private_count?: number;
  group_count?: number;
}

interface SessionList extends Snapshot { items: CollectorSession[]; account_avatar_key?: string }
interface CollectorSession {
  avatar_key?: string;
  platform: "wechat" | "qq";
  external_chat_id: string;
  peer_uin?: string;
  chat_type: "private" | "group";
  title: string;
  nickname?: string;
  remark?: string;
  message_count: number;
  last_time_ms: number;
  member_count?: number;
}

interface ArchiveTask {
  task_id: string;
  qq_snapshot_advanced?: boolean;
  status: "running" | "completed" | "partial" | "failed";
  total_targets: number;
  completed_targets: number;
  current_target: string;
  stage?: string;
  stage_detail?: string;
  progress_pct?: number;
  inserted_messages: number;
  matched_messages: number;
  changed_messages?: number;
  media_ready: number;
  media_missing: number;
  conversation_ids: number[];
  batches: Array<{batch_id:number; title:string; inserted_count:number; total_records:number; last_message_ms?:number | null}>;
  errors: Array<{ platform: string; external_chat_id: string; title?: string; error: string }>;
  created_job_ids: number[];
}

interface CollectorPanelProps {
  onArchivedSuccess: (conversationIds: number[]) => Promise<void> | void;
  onJumpMessages: (conversationId?: number) => void;
  onJumpReport: (conversationId?: number) => void;
  onJumpManualImport: () => void;
}

function sessionKey(s: CollectorSession): string {
  return `${s.platform}::${s.chat_type}::${s.external_chat_id}`;
}

function archiveFailure(error: unknown) {
  if(error instanceof Error){
    const raw=error.message;
    try {
      const detail=JSON.parse(raw.slice(raw.indexOf("{"))).detail;
      if(typeof detail==="string" && detail.length<160) return detail;
    } catch { /* Network errors have no structured detail. */ }
    if(!/^\d{3}|fetch/i.test(raw) && raw.length<140) return raw;
  }
  return "暂时无法完成请求，请稍后重试。";
}

function fmtDateShort(ms: number): string {
  if (!ms) return "-";
  return new Date(ms).toLocaleDateString("zh-CN");
}

function fmtThrough(ms: number) {
  return new Date(ms).toLocaleString("zh-CN", {timeZone:"Asia/Shanghai", year:"numeric", month:"2-digit",
    day:"2-digit", hour:"2-digit", minute:"2-digit", second:"2-digit", hour12:false});
}

export function CollectorPanel({
  onArchivedSuccess,
  onJumpMessages,
  onJumpReport,
  onJumpManualImport,
}: CollectorPanelProps) {
  const initial = getCachedCollectorState<{
    wxStatus: PlatformStatus | null;
    qqStatus: PlatformStatus | null;
    wxSessions: CollectorSession[];
    qqSessions: CollectorSession[];
    platformTab: "all" | "wechat" | "qq";
    typeFilter: "all" | "private" | "group";
    searchQuery: string;
    selectedMap: Record<string, CollectorSession>;
    rangeMode: "all" | "year" | "custom";
    yearVal: number;
    startDate: string;
    endDate: string;
    includeMedia: boolean;
    mediaTypes: Record<string, boolean>;
    createSchedule: boolean;
    intervalMinutes: number;
    activeTask: ArchiveTask | null;
    loaded: boolean;
  }>();

  const [wxStatus, setWxStatus] = useState<PlatformStatus | null>(initial?.wxStatus ?? null);
  const [qqStatus, setQqStatus] = useState<PlatformStatus | null>(initial?.qqStatus ?? null);
  const [wxSessions, setWxSessions] = useState<CollectorSession[]>(initial?.wxSessions ?? []);
  const [qqSessions, setQqSessions] = useState<CollectorSession[]>(initial?.qqSessions ?? []);

  const [connectingWx, setConnectingWx] = useState(false);
  const [connectingQq, setConnectingQq] = useState(false);
  const [statusError, setStatusError] = useState<string | null>(null);

  const [platformTab, setPlatformTab] = useState<"all" | "wechat" | "qq">(initial?.platformTab ?? "all");
  const [typeFilter, setTypeFilter] = useState<"all" | "private" | "group">(initial?.typeFilter ?? "all");
  const [searchQuery, setSearchQuery] = useState(initial?.searchQuery ?? "");
  const [selectedMap, setSelectedMap] = useState<Record<string, CollectorSession>>({});

  const [rangeMode, setRangeMode] = useState<"all" | "year" | "custom">(initial?.rangeMode ?? "all");
  const [yearVal, setYearVal] = useState<number>(initial?.yearVal ?? new Date().getFullYear());
  const [startDate, setStartDate] = useState(initial?.startDate ?? "");
  const [endDate, setEndDate] = useState(initial?.endDate ?? "");
  const [includeMedia, setIncludeMedia] = useState(initial?.includeMedia ?? true);
  const [mediaTypes, setMediaTypes] = useState<Record<string, boolean>>(
    initial?.mediaTypes ?? {
      image: true,
      video: true,
      voice: true,
      file: true,
    }
  );
  const [createSchedule, setCreateSchedule] = useState(initial?.createSchedule ?? false);
  const [intervalMinutes, setIntervalMinutes] = useState(initial?.intervalMinutes ?? 30);

  const [activeTask, setActiveTask] = useState<ArchiveTask | null>(initial?.activeTask ?? null);
  const feedback = useRef<HTMLDivElement>(null);
  const accountError = useRef<HTMLDivElement>(null);
  const [starting, setStarting] = useState(false);
  const [archiveError, setArchiveError] = useState("");
  const pending = useRef<AbortController | null>(null);
  useEffect(()=>()=>pending.current?.abort(),[]);
  const connected = Boolean(wxStatus?.connected || qqStatus?.connected);

  const [checking, setChecking] = useState(!(initial?.loaded));
  const [progressPaused, setProgressPaused] = useState(false);
  const [resume, setResume] = useState(0);
  const unavailable = starting || activeTask?.status === "running";
  // Only reveal transitions. Polling must not pull a reader back to the footer.
  useEffect(() => {
    const target = statusError ? accountError.current :
      (archiveError || activeTask || progressPaused) ? feedback.current : null;
    if (!target) return;
    const frame = requestAnimationFrame(() => target.scrollIntoView({
      block: "nearest",
      behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth",
    }));
    return () => cancelAnimationFrame(frame);
  }, [statusError, archiveError, activeTask?.task_id, activeTask?.status, progressPaused]);

  useEffect(() => {
    if (checking) return;
    setCachedCollectorState({
      wxStatus,
      qqStatus,
      wxSessions,
      qqSessions,
      platformTab,
      typeFilter,
      searchQuery,
      selectedMap: {},
      rangeMode,
      yearVal,
      startDate,
      endDate,
      includeMedia,
      mediaTypes,
      createSchedule,
      intervalMinutes,
      activeTask,
      loaded: true,
    });
  }, [
    checking,
    wxStatus,
    qqStatus,
    wxSessions,
    qqSessions,
    platformTab,
    typeFilter,
    searchQuery,
    rangeMode,
    yearVal,
    startDate,
    endDate,
    includeMedia,
    mediaTypes,
    createSchedule,
    intervalMinutes,
    activeTask,
  ]);

  async function refreshStatusAndCachedSessions() {
    try {
      const loading: Promise<void>[] = [];
      const res = await apiFetch<{ wechat: PlatformStatus; qq: PlatformStatus }>("/collectors/status");
      setWxStatus(res.wechat);
      setQqStatus(res.qq);
      if (res.wechat?.connected) {
        loading.push(apiFetch<SessionList>("/collectors/wechat/sessions")
          .then((r) => {
            setWxStatus(prev => prev && {...prev, account_avatar_key:r.account_avatar_key});
            setWxSessions(r.items || []);
          })
          .catch(() => setStatusError("微信会话加载失败，请刷新会话")));
      }
      if (res.qq?.connected) {
        loading.push(apiFetch<SessionList>("/collectors/qq/sessions")
          .then((r) => {
            setQqStatus(prev => prev && {...prev, account_avatar_key:r.account_avatar_key,
              snapshot_state:r.snapshot_state ?? prev.snapshot_state, snapshot_at_ms:r.snapshot_at_ms ?? prev.snapshot_at_ms});
            setQqSessions(r.items || []);
          })
          .catch(() => setStatusError("QQ会话加载失败，请刷新会话")));
      }
      await Promise.all(loading);
    } catch (e) {
      setStatusError(String(e));
    } finally {
      setChecking(false);
    }
  }

  useEffect(() => {
    if (initial?.loaded) return;
    refreshStatusAndCachedSessions();
  }, []);

  async function finishTask(task: ArchiveTask) {
    if(task.qq_snapshot_advanced) setQqStatus(prev=>prev && {...prev,snapshot_state:"stale"});
    if (task.errors.some(er => er.platform === "qq")) {
      await refreshStatusAndCachedSessions();
    }
    if(task.conversation_ids.length) await onArchivedSuccess(task.conversation_ids);
  }

  useEffect(() => {
    if (!activeTask || activeTask.status !== "running") return;
    const taskId = activeTask.task_id;
    let cancelled = false;
    let timer: number;
    async function checkTask() {
      try {
        const next = await apiFetch<ArchiveTask>("/collectors/tasks/" + taskId);
        if (cancelled) return;
        setActiveTask(next);
        if (next.status === "running") timer = window.setTimeout(checkTask, 650);
        else await finishTask(next);
      } catch {
        if (!cancelled) setProgressPaused(true);
      }
    }
    timer = window.setTimeout(checkTask, 650);
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [activeTask?.task_id, activeTask?.status, resume]);

  function clearPlatformSelection(platform: CollectorSession["platform"]) {
    setSelectedMap(prev => Object.fromEntries(Object.entries(prev).filter(([,s])=>s.platform !== platform)));
  }

  async function handleConnectWeChat(forceRefresh = false) {
    const owner = wxStatus?.account_avatar_key;
    const prior = Object.values(selectedMap).filter(s => s.platform === "wechat");
    setArchiveError("");
    setConnectingWx(true);
    setStatusError(null);
    try {
      const info = await apiFetch<any>("/collectors/wechat/connect", {
        method: "POST",
        body: JSON.stringify({ force_refresh: forceRefresh }),
      });
      const list = await apiFetch<SessionList>("/collectors/wechat/sessions");
      setWxStatus(prev => ({...prev, ...info, connected:true, account_avatar_key:list.account_avatar_key}));
      const items = list.items || [];
      setWxSessions(items);
      if (prior.length) {
        const byId = new Map(items.map(s => [sessionKey(s), s]));
        if (!owner || owner !== list.account_avatar_key || prior.some(s => !byId.has(sessionKey(s)))) {
          clearPlatformSelection("wechat");
          setStatusError("微信账号或会话列表已变化，请重新选择微信会话。");
        } else {
          setSelectedMap(prev => ({...prev, ...Object.fromEntries(prior.map(s => [sessionKey(s), byId.get(sessionKey(s))!]))}));
        }
      }
    } catch (e) {
      clearPlatformSelection("wechat");
      setWxSessions([]);
      setWxStatus(prev => prev && {...prev, connected:false});
      setStatusError(`微信连接失败：${archiveFailure(e)}`);
    } finally {
      setConnectingWx(false);
    }
  }

  async function handleConnectQQ(forceRefresh = false, archive?: AbortSignal) {
    const priorOwner=qqStatus?.account_avatar_key;
    const prior=Object.values(selectedMap).filter(s=>s.platform==="qq");
    setArchiveError("");
    setConnectingQq(true);
    setStatusError(null);
    try {
      const info = await apiFetch<PlatformStatus & {qq_refresh_id?:string}>("/collectors/qq/connect", {
        method: "POST",
        body: JSON.stringify({ force_refresh: forceRefresh, archive_after_refresh:Boolean(archive) }),
        signal:archive,
      });
      const sessRes = await apiFetch<SessionList>("/collectors/qq/sessions",{signal:archive});
      setQqStatus(prev => ({...prev,...info,connected:true,account_avatar_key:sessRes.account_avatar_key,
        snapshot_state:sessRes.snapshot_state,snapshot_at_ms:sessRes.snapshot_at_ms}));
      setQqSessions(sessRes.items || []);
      const byId=new Map(sessRes.items.filter(s=>s.platform==="qq").map(s=>[sessionKey(s),s]));
      if(prior.length && (!priorOwner || priorOwner!==sessRes.account_avatar_key)) {
        clearPlatformSelection("qq");
        setStatusError("QQ 账号已变化，请重新选择会话。本次未归档。");
        return;
      }
      const missing=prior.find(item=>!byId.has(sessionKey(item)));
      if(missing){
        clearPlatformSelection("qq");
        setStatusError("刷新后未找到「"+missing.title+"」，请重新选择会话。本次未归档。");
        return;
      }
      const refreshed=Object.values(selectedMap).map(s=>s.platform==="qq" ? byId.get(sessionKey(s))! : s);
      setSelectedMap(Object.fromEntries(refreshed.map(s=>[sessionKey(s),s])));
      if(archive && (!info.qq_refresh_id || sessRes.snapshot_state==="unavailable")){
        throw new Error("没有取得可验证的 QQ 数据，请重试。");
      }
      return {items:refreshed, id:info.qq_refresh_id, owner:sessRes.account_avatar_key};
    } catch (e) {
      if(archive) throw e;
      setStatusError(`QQ 连接失败：${archiveFailure(e)}`);
    } finally {
      setConnectingQq(false);
    }
  }

  const filteredSessions = useMemo(() => {
    const merged: CollectorSession[] = [];
    if (platformTab === "all" || platformTab === "wechat") merged.push(...wxSessions);
    if (platformTab === "all" || platformTab === "qq") merged.push(...qqSessions);
    const q = searchQuery.trim().toLowerCase();
    return merged
      .filter((s) => (typeFilter === "all" ? true : s.chat_type === typeFilter))
      .filter((s) => {
        if (!q) return true;
        return (
          s.title.toLowerCase().includes(q) ||
          s.external_chat_id.toLowerCase().includes(q) ||
          (s.peer_uin || "").toLowerCase().includes(q) ||
          (s.nickname || "").toLowerCase().includes(q) ||
          (s.remark || "").toLowerCase().includes(q)
        );
      })
      .sort((a, b) => (b.last_time_ms || 0) - (a.last_time_ms || 0) || b.message_count - a.message_count);
  }, [wxSessions, qqSessions, platformTab, typeFilter, searchQuery]);

  const selectedList = Object.values(selectedMap);
  const hasQQ = selectedList.some(s=>s.platform==="qq");

  function toggleSession(s: CollectorSession) {
    setArchiveError("");
    const k = sessionKey(s);
    setSelectedMap((prev) => {
      const next = { ...prev };
      if (next[k]) {
        delete next[k];
      } else {
        next[k] = s;
      }
      return next;
    });
  }

  function selectAllVisible() {
    setArchiveError("");
    setSelectedMap((prev) => {
      const next = { ...prev };
      for (const s of filteredSessions) {
        next[sessionKey(s)] = s;
      }
      return next;
    });
  }

  function clearAllSelected() {
    setArchiveError("");
    setSelectedMap({});
  }

  async function handleStartArchive() {
    if (!selectedList.length || pending.current || unavailable || connectingWx || connectingQq) return;
    if (rangeMode==="custom" && startDate && endDate && startDate>endDate) {
      setArchiveError("结束日期要晚于或等于开始日期"); return;
    }
    setStatusError(null);
    setArchiveError("");
    setActiveTask(null);
    const controller=new AbortController();
    pending.current=controller;
    const pickedMedia = Object.entries(mediaTypes)
      .filter(([, v]) => v)
      .map(([k]) => k);
    const body: Record<string, any> = {
      include_media: includeMedia && pickedMedia.length > 0,
      media_types: pickedMedia,
      create_schedule: createSchedule,
      interval_minutes: intervalMinutes,
    };
    if (rangeMode === "year") {
      body.year = yearVal;
    } else if (rangeMode === "custom") {
      if (startDate) body.start_date = startDate;
      if (endDate) body.end_date = endDate;
    }
    setStarting(true);
    setProgressPaused(false);
    try {
      // Refresh and validate QQ before submitting any part of a mixed selection.
      let items=selectedList;
      if(hasQQ) {
        const updated=await handleConnectQQ(false,controller.signal);
        if(!updated || controller.signal.aborted)return;
        items=updated.items;
        body.qq_refresh_id=updated.id;
        body.qq_account_key=updated.owner;
      }
      body.targets=items.map(({platform,external_chat_id,chat_type,title})=>
        ({platform,external_chat_id,chat_type,title}));
      const task = await apiFetch<ArchiveTask>("/collectors/archive-now", {
        method: "POST",
        body: JSON.stringify(body),
      });
      setActiveTask(task);
      if (task.status !== "running") await finishTask(task);
    } catch (e) {
      if(!controller.signal.aborted) setArchiveError(archiveFailure(e));
    } finally { pending.current=null; setStarting(false); }
  }

  const pct = activeTask
    ? activeTask.status !== "running"
      ? 100
      : typeof activeTask.progress_pct === "number"
      ? Math.max(0, Math.min(99, Math.round(activeTask.progress_pct)))
      : activeTask.total_targets > 0
      ? Math.round((activeTask.completed_targets * 100) / activeTask.total_targets)
      : 0
    : 0;

  return (
    <div className="ca-connect mx-auto max-w-3xl">
      <div className="ca-section-header">
        <h2>选择账号</h2>
        <button type="button" onClick={onJumpManualImport} className="ca-btn-ghost ml-auto px-3 py-2 text-xs">导入离线包</button>
      </div>
      <p className="text-[13px] text-[var(--text-muted)]">{connected?"可以同时选择微信和 QQ 会话。":"连接本机已登录的微信或 QQ，然后选择私聊和群聊。"}</p>

      {statusError && (
        <div role="alert" ref={accountError} className="rounded-xl bg-[var(--surface-danger-soft)] px-4 py-2.5 text-xs text-[var(--text-danger)]">
          {statusError}
        </div>
      )}

      {/* Dual Account Flat Blocks */}
      <div className="ca-accounts">
        {(["wechat","qq"] as const).map(platform=>{
          const wx = platform==="wechat";
          const status=wx?wxStatus:qqStatus, sessions=wx?wxSessions:qqSessions;
          const busy=wx?connectingWx:connectingQq, connect=wx?handleConnectWeChat:handleConnectQQ;
          const label=wx?"微信":"QQ";
          const who=status?.self_name || status?.account_masked || status?.self_uin_masked || label;
          const linked=status?.connected;
          const stale=!wx && linked && status.snapshot_state && status.snapshot_state!=="current";
          return <div className="ca-account" key={platform}>
            <Portrait sessionKey={linked ? status.account_avatar_key : undefined} size={42}/>
            <div className="min-w-0 flex-1">
              <h3 title={status?.client_version||""}>{label}</h3>
              <p className="truncate" data-testid={"status-"+platform}>{stale ?
                (status.snapshot_state==="stale"?"快照已过期":"快照未验证")+(status.snapshot_at_ms?" · "+fmtThrough(status.snapshot_at_ms):"")
                : linked ? "已连接 · "+who+" · "+sessions.length+" 个会话" :
                !status ? "正在检查" : status.available ? "可连接" : "请先登录电脑版"+label}</p>
            </div>
            {linked && <IconActionButton label="强制刷新缓存" disabled={connectingWx||connectingQq||unavailable||checking} onClick={()=>connect(true)}><RefreshCw size={16}/></IconActionButton>}
            <button type="button" data-testid={"connect-"+platform} disabled={connectingWx||connectingQq||unavailable||checking} aria-label={linked?"重新加载"+label+"会话":"连接"+label}
              className={(linked?"ca-btn":"ca-btn-primary")+" px-4 py-2 text-[13px]"} onClick={()=>connect(false)}>
              {busy?"连接中…":linked?"刷新会话":"连接"+label}
            </button>
          </div>
        })}
      </div>
      <Reveal open={connected}>
        <fieldset disabled={starting || connectingQq || connectingWx || checking} className="min-w-0">
        <div data-testid="session-picker">
        <h3>选择会话</h3>

      {/* Unified Searchable Plain Session Picker */}
        <div className="space-y-3 pt-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5">
            {([
              ["all", "全部平台"],
              ["wechat", "微信"],
              ["qq", "QQ"],
            ] as const).map(([val, label]) => (
              <button
                key={val}
                type="button"
                onClick={() => setPlatformTab(val)}
                className={`rounded-lg px-2.5 py-1 text-xs font-medium transition-colors ${
                  platformTab === val
                    ? "bg-[var(--surface-selected)] font-semibold text-[var(--text-primary)]"
                    : "text-[var(--text-secondary)] hover:bg-[var(--surface-hover)] hover:text-[var(--text-primary)]"
                }`}
              >
                {label}
              </button>
            ))}
            <span className="px-1 text-[var(--text-muted)]">·</span>
            {([
              ["all", "全部类型"],
              ["private", "私聊"],
              ["group", "群聊"],
            ] as const).map(([val, label]) => (
              <button
                key={val}
                type="button"
                onClick={() => setTypeFilter(val)}
                className={`rounded-lg px-2.5 py-1 text-xs font-medium transition-colors ${
                  typeFilter === val
                    ? "bg-[var(--surface-selected)] font-semibold text-[var(--text-primary)]"
                    : "text-[var(--text-secondary)] hover:bg-[var(--surface-hover)] hover:text-[var(--text-primary)]"
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="relative flex items-center">
              <Search className="pointer-events-none absolute left-2.5 h-3.5 w-3.5 text-[var(--text-muted)]" />
              <input
                type="search"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                aria-label="搜索会话"
                placeholder="搜索"
                className="ca-input w-64 py-1.5 pr-3 pl-8 text-xs"
              />
            </div>
            <button
              type="button"
              onClick={selectAllVisible}
              className="ca-btn px-2.5 py-1.5 text-xs"
            >
              全选当前 ({filteredSessions.length})
            </button>
            <button
              type="button"
              onClick={clearAllSelected}
              className="ca-btn px-2.5 py-1.5 text-xs"
            >
              清空已选 ({selectedList.length})
            </button>
          </div>
        </div>

        {/* Keep hidden checkbox focus and overflow inside the scrolling list. */}
        <div data-testid="session-scroll" className="relative max-h-72 space-y-0.5 overflow-y-auto rounded-xl bg-[var(--surface-canvas)] p-1.5">
          {filteredSessions.length === 0 ? (
            <div className="py-10 text-center text-xs text-[var(--text-muted)]">
              {wxSessions.length === 0 && qqSessions.length === 0
                  ? "还没有可用会话，请刷新会话列表"
                : "没有匹配的会话"}
            </div>
          ) : (
            filteredSessions.map((s) => {
              const checked = Boolean(selectedMap[sessionKey(s)]);
              return (
                <label
                  key={sessionKey(s)}
                  className={`relative flex cursor-pointer items-center justify-between rounded-lg px-3 py-2 text-xs transition-colors ${
                    checked
                      ? "bg-[var(--surface-selected)]"
                      : "hover:bg-[var(--surface-hover)]"
                  }`}
                >
                  <div className="flex min-w-0 items-center gap-2.5">
                    <span
                      aria-hidden="true"
                      className={`flex h-4 w-4 shrink-0 items-center justify-center rounded border transition-colors ${
                        checked
                          ? "border-[var(--btn-primary-bg)] bg-[var(--btn-primary-bg)] text-[var(--btn-primary-text)]"
                          : "border-[var(--border-control)] bg-[var(--surface-canvas)]"
                      }`}
                    >
                      {checked && <Check className="h-3 w-3" strokeWidth={2.5} />}
                    </span>
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleSession(s)}
                      className="sr-only left-3"
                    />
                    <Portrait sessionKey={s.avatar_key} group={s.chat_type==="group"} size={32}/>
                    <span className="truncate font-medium text-[var(--text-primary)]">{s.title}</span>
                    <span className="shrink-0 text-[11px] text-[var(--text-muted)]">
                      {s.platform === "wechat" ? "微信" : "QQ"} · {s.chat_type === "group" ? "群聊" : "私聊"}
                    </span>
                  </div>
                  <div className="flex shrink-0 items-center gap-3 text-[11px] text-[var(--text-muted)]">
                    <span>{s.message_count} 条</span>
                    <span>{fmtDateShort(s.last_time_ms)}</span>
                  </div>
                </label>
              );
            })
          )}
        </div>
      </div>

      {/* Archive Options & Action Bar */}
      <div className="pt-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            <span className="mr-1 font-medium text-[var(--text-secondary)]">归档日期</span>
            {(["all", "year", "custom"] as const).map((m) => (
              <button
                key={m}
                type="button"
                onClick={() => setRangeMode(m)}
                className={`rounded-lg px-2.5 py-1 font-medium transition-colors ${
                  rangeMode === m
                    ? "bg-[var(--surface-selected)] font-semibold text-[var(--text-primary)]"
                    : "text-[var(--text-secondary)] hover:bg-[var(--surface-hover)]"
                }`}
              >
                {m === "all" && "全部历史"}
                {m === "year" && "指定年份"}
                {m === "custom" && "自定义日期"}
              </button>
            ))}
            <Reveal inline open={rangeMode === "year"}>
              <input
                type="number"
                aria-label="归档年份"
                value={yearVal}
                min={2010}
                max={2099}
                onChange={(e) => setYearVal(Number(e.target.value) || new Date().getFullYear())}
                className="ca-input w-24 px-2 py-1 text-xs"
              />
            </Reveal>
            <Reveal inline open={rangeMode === "custom"}>
              <DateRangeControl
                start={startDate}
                end={endDate}
                onStartChange={setStartDate}
                onEndChange={setEndDate}
              />
            </Reveal>
          </div>

          <div className="flex flex-wrap items-center gap-3 text-xs">
            <label className="flex cursor-pointer items-center gap-1.5 font-medium text-[var(--text-primary)]">
              <input
                type="checkbox"
                aria-controls="collector-media-types"
                checked={includeMedia}
                onChange={(e) => setIncludeMedia(e.target.checked)}
              />
              采集附件
            </label>
            <Reveal inline open={includeMedia}>
              <div id="collector-media-types" className="flex flex-wrap items-center gap-2 text-[var(--text-secondary)]">
                {([
                  ["image", "图片"],
                  ["video", "视频"],
                  ["voice", "语音"],
                  ["file", "文件"],
                ] as const).map(([k, lbl]) => (
                  <label key={k} className="flex cursor-pointer items-center gap-1">
                    <input
                      type="checkbox"
                      checked={Boolean(mediaTypes[k])}
                      onChange={(e) =>
                        setMediaTypes((prev) => ({ ...prev, [k]: e.target.checked }))
                      }
                    />
                    {lbl}
                  </label>
                ))}
              </div>
            </Reveal>
          </div>
        </div>
      </div>
        <div className="ca-archive-actions flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2 text-xs text-[var(--text-secondary)]">
            <label className="flex cursor-pointer items-center gap-1.5">
              <input
                type="checkbox"
                checked={createSchedule}
                onChange={(e) => setCreateSchedule(e.target.checked)}
              />
              定时归档
            </label>
            <Reveal open={createSchedule} inline>
              每 <input
              type="number"
              min={5}
              max={1440}
              value={intervalMinutes}
              disabled={!createSchedule}
              onChange={(e) => setIntervalMinutes(Number(e.target.value) || 30)}
              className="ca-input w-16 px-2 py-1 text-center text-xs"
            />
            <span>分钟增量同步</span>
            </Reveal>
          </div>

          <button type="button" data-testid="confirm-archive" aria-busy={unavailable}
            className="ca-btn-primary inline-flex items-center gap-2 px-5 py-2 text-[13px]"
            disabled={!selectedList.length || unavailable || connectingWx || connectingQq} onClick={handleStartArchive}>
            {unavailable && <RefreshCw size={14} className="motion-safe:animate-spin"/>}
            {starting ? (connectingQq ? "正在刷新 QQ…" : "正在提交…") :
              activeTask?.status === "running" ? "归档中 "+pct+"%" :
              (hasQQ ? "刷新并归档" : "立即归档") + (selectedList.length ? " · "+selectedList.length : "")}
          </button>
        </div>
        </div>
        </fieldset>
      </Reveal>
      <div ref={feedback} className="scroll-mb-5 break-words" data-testid="archive-feedback" aria-live="polite">
        {archiveError && <p role="alert" className="mt-3 text-[13px] text-[var(--text-danger)]">{archiveError}</p>}
        {activeTask && (
          <div className="mt-4 space-y-2.5 rounded-xl bg-[var(--surface-canvas)] p-3.5 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <StatusIndicator
                dot={
                  activeTask.status === "failed"
                    ? "danger"
                    : activeTask.status === "completed"
                    ? "ok"
                    : "warn"
                }
              >
                <span className="font-semibold text-[var(--text-primary)]">
                  {activeTask.status === "running"
                    ? `正在归档：${activeTask.current_target}${activeTask.stage_detail ? ` · ${activeTask.stage_detail}` : ""}`
                    : activeTask.status === "completed"
                    ? activeTask.inserted_messages ? "归档完成" : "已核对，无新增消息"
                    : activeTask.status === "partial"
                    ? "部分完成"
                    : "归档失败"}
                </span>
              </StatusIndicator>
              <span className="font-mono text-[var(--text-muted)]">
                {activeTask.completed_targets}/{activeTask.total_targets} 会话 · 新增{" "}
                {activeTask.inserted_messages} 条 · 已有 {activeTask.matched_messages} 条
                {activeTask.changed_messages ? " · 变更 "+activeTask.changed_messages+" 条" : ""} · 媒体就绪{" "}
                {activeTask.media_ready}
              </span>
            </div>
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--surface-subtle)]">
              <div
                className={`h-full transition-all ${
                  activeTask.status === "failed"
                    ? "bg-[var(--dot-danger)]"
                    : "bg-[var(--text-primary)]"
                }`}
                style={{ width: `${pct}%` }}
              />
            </div>
            {activeTask.batches.length>0 && <div data-testid="archive-coverage" className="max-h-36 overflow-y-auto text-[var(--text-secondary)]">
              {activeTask.batches.map(b=><p key={b.batch_id}>
                {b.title} · 新增 {b.inserted_count} 条 · {b.last_message_ms ? "本次读到 "+fmtThrough(b.last_message_ms) :
                  b.total_records ? "消息时间未知" : "所选范围内没有消息"}
              </p>)}
            </div>}
            {activeTask.qq_snapshot_advanced && activeTask.batches.length>0 &&
              <p className="text-[var(--text-muted)]">刷新后 QQ 数据又有变化，后续消息将在下次归档时补入。</p>}
            {progressPaused && <p role="alert">
              暂时无法获取进度，任务可能仍在运行。
              <button type="button" className="ca-btn px-3 py-1" onClick={()=>{setProgressPaused(false);setResume(n=>n+1)}}>重新查询</button>
            </p>}
            {activeTask.errors.length > 0 && (
              <div role="alert" className="max-h-40 overflow-y-auto space-y-0.5 text-[var(--text-danger)]">
                {activeTask.errors.map((er, i) => (
                  <div key={i}>
                    {er.title || er.external_chat_id || "归档任务"} · {er.error}
                  </div>
                ))}
              </div>
            )}
            {activeTask.status !== "running" && activeTask.conversation_ids.length > 0 && (
              <div className="flex flex-wrap items-center gap-2 pt-1">
                <button
                  type="button"
                  onClick={() => onJumpMessages(activeTask.conversation_ids[0])}
                  className="ca-btn-primary px-3 py-1.5 text-xs"
                >
                  立即浏览已归档消息
                </button>
                <button
                  type="button"
                  onClick={() => onJumpReport(activeTask.conversation_ids[0])}
                  className="ca-btn px-3 py-1.5 text-xs"
                >
                  查看热力图与年度报告
                </button>
                {activeTask.created_job_ids.length > 0 && (
                  <span className="text-[var(--text-secondary)]">
                    已自动创建 {activeTask.created_job_ids.length} 个定时归档任务
                  </span>
                )}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
