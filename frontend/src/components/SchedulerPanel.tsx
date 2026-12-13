import { ChoiceMenu } from "./ChoiceMenu";
import { useEffect, useState } from "react";
import { ChevronRight, X } from "lucide-react";
import { apiFetch } from "../api";
import { getCachedSchedulerState, setCachedSchedulerState } from "../sessionCache";
import { StatusIndicator } from "./UiPrimitives";
import { Reveal } from "./Reveal";
function localTime(value?: string|null) {
  return value ? new Date(value).toLocaleString("zh-CN", {hour12:false}) : "暂无";
}
function jobLabel(value: string) {
  return ({manual:"手动",scheduled:"定时",startup:"启动",recovery:"补跑",ok:"成功",success:"成功",completed:"已完成",failed:"失败",partial:"部分完成",idle:"等待中",running:"运行中",pending:"待执行",skipped:"已跳过",auth_expired:"登录已过期",never:"尚未执行"} as Record<string,string>)[value] || value;
}

interface SyncJob {
  id: number;
  name: string;
  job_type: "wechat_direct" | "qq_direct" | "weflow_dir" | "qce_api";
  enabled: boolean;
  paused: boolean;
  interval_minutes: number;
  overlap_minutes: number;
  watch_dir: string | null;
  qce_base_url: string | null;
  whitelist: Array<{
    platform?: string;
    chat_type?: number | string;
    peer_uid?: string;
    external_chat_id?: string;
    title?: string;
  }>;
  auto_export_enabled: boolean;
  auto_export_dir: string | null;
  auto_export_formats: string[];
  config: Record<string, any>;
  next_run_at: string | null;
  last_run_at: string | null;
  last_success_at: string | null;
  last_status: string;
  last_error: string | null;
}

interface SyncJobRun {
  id: number;
  job_id: number;
  job_name?: string;
  job_type?: string;
  trigger_mode: string;
  status: string;
  started_at: string;
  finished_at: string | null;
  targets_total: number;
  targets_succeeded: number;
  targets_failed: number;
  inserted_messages: number;
  matched_messages: number;
  media_recovered: number;
  exports_generated: number;
  error_message: string | null;
}

interface SchedulerStatus {
  thread_running: boolean;
  scheduler_enabled: boolean;
  active_job_ids: number[];
  last_tick_at: string | null;
}

interface QceTargetItem {
  chat_type: number;
  peer_uid: string;
  title: string;
  uin?: string;
  member_count?: number;
}

interface QceTargetsResponse {
  online: boolean;
  auth_expired: boolean;
  friends: QceTargetItem[];
  groups: QceTargetItem[];
  error: string | null;
}

interface Props {
  conversations: Array<{
    id: number;
    platform: "wechat" | "qq";
    chat_type: "private" | "group";
    title: string;
    external_chat_id: string;
  }>;
  onDataUpdated: () => Promise<void>;
}

function statusDotTone(st: string): "ok" | "warn" | "danger" | "neutral" {
  if (st === "ok") return "ok";
  if (st === "running" || st === "partial" || st === "interrupted") return "warn";
  if (st === "auth_expired" || st === "failed") return "danger";
  return "neutral";
}

function jobTypeLabel(jt: SyncJob["job_type"]): string {
  if (jt === "wechat_direct") return "微信直连";
  if (jt === "qq_direct") return "QQ 直连";
  if (jt === "weflow_dir") return "WeFlow 目录";
  return "QCE API";
}

export function SchedulerPanel({ conversations, onDataUpdated }: Props) {
  const cached = getCachedSchedulerState<{
    status: SchedulerStatus | null;
    jobs: SyncJob[];
    runs: SyncJobRun[];
    qceTargets: QceTargetsResponse | null;
    loaded: boolean;
  }>();
  const [status, setStatus] = useState<SchedulerStatus | null>(cached?.status ?? null);
  const [jobs, setJobs] = useState<SyncJob[]>(cached?.jobs ?? []);
  const [runs, setRuns] = useState<SyncJobRun[]>(cached?.runs ?? []);
  const [qceTargets, setQceTargets] = useState<QceTargetsResponse | null>(cached?.qceTargets ?? null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const [openRun,setOpenRun] = useState<number | null>(null);
  const [formOpen,setFormOpen]=useState(false);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [name, setName] = useState("");
  const [jobType, setJobType] = useState<"wechat_direct" | "qq_direct" | "weflow_dir" | "qce_api">("wechat_direct");
  const [intervalMinutes, setIntervalMinutes] = useState(30);
  const [overlapMinutes, setOverlapMinutes] = useState(60);
  const [watchDir, setWatchDir] = useState("");
  const [qceBaseUrl, setQceBaseUrl] = useState("http://127.0.0.1:40653");
  const [allowAllWeflow, setAllowAllWeflow] = useState(false);
  const [directSessions, setDirectSessions] = useState<QceTargetItem[]>([]);
  const [selectedTargets, setSelectedTargets] = useState<
    Array<{ platform: string; chat_type: number; peer_uid: string; external_chat_id: string; title: string }>
  >([]);
  const [manualIdInput, setManualIdInput] = useState("");
  const [manualChatType, setManualChatType] = useState<1 | 2>(1);
  const [autoExportEnabled, setAutoExportEnabled] = useState(false);
  const [autoExportDir, setAutoExportDir] = useState("");
  const [autoExportFormats, setAutoExportFormats] = useState<string[]>(["html"]);
  const [whitelistSearch, setWhitelistSearch] = useState("");

  async function refreshAll() {
    try {
      const [sRes, jRes, rRes] = await Promise.all([
        apiFetch<SchedulerStatus>("/scheduler/status"),
        apiFetch<{ items: SyncJob[] }>("/jobs"),
        apiFetch<{ items: SyncJobRun[] }>("/jobs/runs?limit=30"),
      ]);
      setStatus(sRes);
      setJobs(jRes.items);
      setRuns(rRes.items);
      setCachedSchedulerState({
        status: sRes,
        jobs: jRes.items,
        runs: rRes.items,
        qceTargets: getCachedSchedulerState<any>()?.qceTargets ?? null,
        loaded: true,
      });
    } catch (err) {
      setNotice(`加载调度状态失败: ${String(err)}`);
    }
  }

  async function refreshQceTargets() {
    try {
      const qs = qceBaseUrl ? `?base_url=${encodeURIComponent(qceBaseUrl)}` : "";
      const res = await apiFetch<QceTargetsResponse>(`/qce/targets${qs}`);
      setQceTargets(res);
      const prev = getCachedSchedulerState<any>();
      if (prev) setCachedSchedulerState({ ...prev, qceTargets: res });
    } catch (err) {
      setNotice(`刷新 QCE 会话列表失败: ${String(err)}`);
    }
  }

  async function refreshDirectSessions(plat: "wechat" | "qq") {
    try {
      const res = await apiFetch<{ items: any[] }>(`/collectors/${plat}/sessions`);
      setDirectSessions(
        (res.items || []).map((s) => ({
          chat_type: s.chat_type === "group" ? 2 : 1,
          peer_uid: s.external_chat_id,
          title: s.title,
          uin: s.peer_uin,
        }))
      );
    } catch {
      try {
        await apiFetch(`/collectors/${plat}/connect`, { method: "POST", body: JSON.stringify({}) });
        const res = await apiFetch<{ items: any[] }>(`/collectors/${plat}/sessions`);
        setDirectSessions(
          (res.items || []).map((s) => ({
            chat_type: s.chat_type === "group" ? 2 : 1,
            peer_uid: s.external_chat_id,
            title: s.title,
            uin: s.peer_uin,
          }))
        );
      } catch (err) {
        setNotice(`加载${plat === "wechat" ? "微信" : "QQ"}会话失败: ${String(err)}`);
      }
    }
  }

  useEffect(() => {
    if (cached?.loaded) return;
    refreshAll();
    refreshQceTargets();
  }, []);

  function resetForm() {
    setFormOpen(false);
    setEditingId(null);
    setName("");
    setJobType("wechat_direct");
    setIntervalMinutes(30);
    setOverlapMinutes(60);
    setWatchDir("");
    setQceBaseUrl("http://127.0.0.1:40653");
    setAllowAllWeflow(false);
    setSelectedTargets([]);
    setManualIdInput("");
    setAutoExportEnabled(false);
    setAutoExportDir("");
    setAutoExportFormats(["html"]);
  }

  function startEdit(job: SyncJob) {
    setFormOpen(true);
    window.setTimeout(()=>document.getElementById("job-editor")?.scrollIntoView({block:"start"}),210);
    setEditingId(job.id);
    setName(job.name);
    setJobType(job.job_type);
    setIntervalMinutes(job.interval_minutes);
    setOverlapMinutes(job.overlap_minutes);
    setWatchDir(job.watch_dir || "");
    setQceBaseUrl(job.qce_base_url || "http://127.0.0.1:40653");
    setAllowAllWeflow(Boolean(job.config?.allow_all_chats));
    setSelectedTargets(
      (job.whitelist || []).map((w) => ({
        platform: String(w.platform || (job.job_type === "weflow_dir" || job.job_type === "wechat_direct" ? "wechat" : "qq")),
        chat_type: w.chat_type === 2 || w.chat_type === "group" ? 2 : 1,
        peer_uid: String(w.peer_uid || w.external_chat_id || ""),
        external_chat_id: String(w.external_chat_id || w.peer_uid || ""),
        title: String(w.title || w.peer_uid || w.external_chat_id || ""),
      }))
    );
    setAutoExportEnabled(job.auto_export_enabled);
    setAutoExportDir(job.auto_export_dir || "");
    setAutoExportFormats(job.auto_export_formats?.length ? job.auto_export_formats : ["html"]);
  }

  function toggleTarget(item: {
    platform: string;
    chat_type: number;
    peer_uid: string;
    external_chat_id: string;
    title: string;
  }) {
    const exists = selectedTargets.some((t) => t.peer_uid === item.peer_uid && t.chat_type === item.chat_type);
    if (exists) {
      setSelectedTargets(selectedTargets.filter((t) => !(t.peer_uid === item.peer_uid && t.chat_type === item.chat_type)));
    } else {
      setSelectedTargets([...selectedTargets, item]);
    }
  }

  function addManualTarget() {
    const uid = manualIdInput.trim();
    if (!uid) return;
    if (!selectedTargets.some((t) => t.peer_uid === uid)) {
      setSelectedTargets([
        ...selectedTargets,
        {
          platform: jobType === "weflow_dir" || jobType === "wechat_direct" ? "wechat" : "qq",
          chat_type: manualChatType,
          peer_uid: uid,
          external_chat_id: uid,
          title: uid,
        },
      ]);
    }
    setManualIdInput("");
  }

  async function handleSaveJob(e: React.FormEvent) {
    e.preventDefault();
    setNotice(null);
    const payload = {
      name: name.trim(),
      job_type: jobType,
      interval_minutes: intervalMinutes,
      overlap_minutes: overlapMinutes,
      watch_dir: jobType === "weflow_dir" ? watchDir.trim() : null,
      qce_base_url: jobType === "qce_api" ? qceBaseUrl.trim() : null,
      whitelist: selectedTargets,
      auto_export_enabled: autoExportEnabled,
      auto_export_dir: autoExportDir.trim() || null,
      auto_export_formats: autoExportFormats.length > 0 ? autoExportFormats : ["html"],
      config: jobType === "weflow_dir" ? { allow_all_chats: allowAllWeflow } : {},
    };
    try {
      if (editingId !== null) {
        await apiFetch(`/jobs/${editingId}`, {
          method: "PUT",
          body: JSON.stringify(payload),
        });
        setNotice(`已更新定时任务 #${editingId}`);
      } else {
        const created = await apiFetch<SyncJob>("/jobs", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        setNotice(`已创建定时任务 #${created.id}`);
      }
      resetForm();
      await refreshAll();
    } catch (err) {
      setNotice(`保存失败: ${String(err)}`);
    }
  }

  async function handleToggleScheduler() {
    if (!status) return;
    try {
      const next = !status.scheduler_enabled;
      const res = await apiFetch<SchedulerStatus>("/scheduler/toggle", {
        method: "POST",
        body: JSON.stringify({ enabled: next }),
      });
      setStatus(res);
      setNotice(next ? "已开启后台定时归档调度" : "已暂停后台定时归档调度");
    } catch (err) {
      setNotice(`切换调度失败: ${String(err)}`);
    }
  }

  async function handleRecoverAll() {
    setBusy(true);
    try {
      const res = await apiFetch<{ interrupted_runs: number; reset_jobs: number; media_recovery: { recovered_batches: number } }>(
        "/scheduler/recover",
        { method: "POST" }
      );
      setNotice(
        `已恢复 ${res.interrupted_runs} 条中断任务，重置 ${res.reset_jobs} 个状态，重试媒体批次 ${res.media_recovery?.recovered_batches ?? 0} 个`
      );
      await refreshAll();
      await onDataUpdated();
    } catch (err) {
      setNotice(`恢复操作失败: ${String(err)}`);
    } finally {
      setBusy(false);
    }
  }

  async function handleRunNow(jobId: number) {
    setBusy(true);
    setNotice(`正在执行任务 #${jobId}...`);
    try {
      const run = await apiFetch<SyncJobRun>(`/jobs/${jobId}/run`, { method: "POST" });
      setNotice(
        `任务 #${jobId} 执行完成（${run.status}）：新增 ${run.inserted_messages} 条，匹配 ${run.matched_messages} 条，自动导出 ${run.exports_generated} 份`
      );
      await refreshAll();
      await onDataUpdated();
    } catch (err) {
      setNotice(`立即执行失败: ${String(err)}`);
    } finally {
      setBusy(false);
    }
  }

  async function handleTogglePauseJob(job: SyncJob) {
    try {
      await apiFetch(`/jobs/${job.id}/pause`, {
        method: "POST",
        body: JSON.stringify({ paused: !job.paused }),
      });
      await refreshAll();
    } catch (err) {
      setNotice(`操作失败: ${String(err)}`);
    }
  }

  async function handleDeleteJob(jobId: number) {
    try {
      await apiFetch(`/jobs/${jobId}`, { method: "DELETE" });
      await refreshAll();
    } catch (err) {
      setNotice(`删除失败: ${String(err)}`);
    }
  }

  const archivedChoices = conversations
    .filter((c) =>
      jobType === "weflow_dir" || jobType === "wechat_direct" ? c.platform === "wechat" : c.platform === "qq"
    )
    .map((c) => ({
      platform: c.platform,
      chat_type: c.chat_type === "group" ? 2 : 1,
      peer_uid: c.external_chat_id,
      external_chat_id: c.external_chat_id,
      title: `${c.title} (已归档)`,
    }));

  return (
    <div className="ca-settings-block space-y-6">
      {/* Top Status & Control Bar */}
      <div className="ca-section flex flex-wrap items-center justify-between gap-3">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-3">
            <span className="text-base font-semibold">自动归档</span>
            <StatusIndicator dot={status?.scheduler_enabled ? "ok" : "warn"}>
              {status?.scheduler_enabled ? "已开启" : "已暂停"}
            </StatusIndicator>
          </div>
          <div className="text-xs text-[var(--text-muted)]">
            <span title={status?.last_tick_at || undefined}>上次检查　{localTime(status?.last_tick_at)}</span>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={handleToggleScheduler}
            className="ca-btn-primary px-3 py-1.5 text-xs"
          >
            {status?.scheduler_enabled ? "全部暂停" : "启用调度"}
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={handleRecoverAll}
            className="ca-btn px-3 py-1.5 text-xs"
          >
            恢复未完成任务
          </button>
          <button
            type="button"
            onClick={() => {
              refreshAll();
              refreshQceTargets();
            }}
            className="ca-btn px-3 py-1.5 text-xs"
          >
            刷新状态
          </button>
        </div>
      </div>

      {notice && (
        <div className="rounded-xl bg-[var(--surface-sidebar)] px-4 py-2.5 text-xs text-[var(--text-primary)]">
          {notice}
        </div>
      )}

      <button type="button" className="ca-btn px-4 py-2 text-sm" aria-expanded={formOpen} data-testid="job-new" onClick={()=>formOpen ? resetForm() : setFormOpen(true)}>{formOpen?"取消编辑":"＋ 新建任务"}</button>
      <Reveal open={formOpen}><div id="job-editor">
      <form onSubmit={handleSaveJob} className="ca-section space-y-4">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-semibold text-[var(--text-primary)]">
            {editingId !== null ? `编辑定时任务 #${editingId}` : "新建定时归档任务"}
          </h3>
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-4">
          <label className="block text-xs">
            <span className="font-medium text-[var(--text-secondary)]">任务名称</span>
            <input
              type="text"
              required
              value={name}
              onChange={(e) => setName(e.target.value)}
              className="ca-input mt-1 w-full px-2.5 py-1.5 text-xs"
            />
          </label>
          <label className="block text-xs">
            <span className="font-medium text-[var(--text-secondary)]">采集源类型</span>
            <ChoiceMenu
              value={jobType}
              disabled={editingId !== null}
              onValueChange={v => {
                const jt = v as SyncJob["job_type"];
                setJobType(jt);
                setSelectedTargets([]);
                setDirectSessions([]);
              }}
              className="mt-1 w-full"
              label="任务类型" items={[{value:"wechat_direct",label:"微信直连增量同步（推荐）"},{value:"qq_direct",label:"QQ 直连增量同步（推荐）"},{value:"weflow_dir",label:"微信（兼容 WeFlow 导出目录）"},{value:"qce_api",label:"QQ（兼容外部 QCE HTTP API）"}]}
            />
          </label>
          <label className="block text-xs">
            <span className="font-medium text-[var(--text-secondary)]">执行周期（分钟）</span>
            <input
              type="number"
              min={1}
              value={intervalMinutes}
              onChange={(e) => setIntervalMinutes(Number(e.target.value) || 30)}
              className="ca-input mt-1 w-full px-2.5 py-1.5 text-xs"
            />
          </label>
          <label className="block text-xs">
            <span className="font-medium text-[var(--text-secondary)]">重叠回拉窗口（分钟）</span>
            <input
              type="number"
              min={0}
              value={overlapMinutes}
              onChange={(e) => setOverlapMinutes(Number(e.target.value) || 0)}
              className="ca-input mt-1 w-full px-2.5 py-1.5 text-xs"
            />
          </label>
        </div>

        {(jobType === "wechat_direct" || jobType === "qq_direct") ? (
          <div key={jobType} className="ca-panel-enter flex flex-wrap items-center justify-between gap-2 rounded-xl bg-[var(--surface-canvas)] px-3.5 py-2.5 text-xs">
            <span className="text-[var(--text-secondary)]">
              直连模式直接读取本机已登录的{jobType === "wechat_direct" ? "电脑版微信" : "电脑版 QQ"}，无需第三方导出工具。
            </span>
            <button
              type="button"
              onClick={() => refreshDirectSessions(jobType === "wechat_direct" ? "wechat" : "qq")}
              className="ca-btn px-3 py-1.5 text-xs"
            >
              加载本机{jobType === "wechat_direct" ? "微信" : "QQ"}会话列表 ({directSessions.length})
            </button>
          </div>
        ) : jobType === "weflow_dir" ? (
          <div key={jobType} className="ca-panel-enter space-y-2">
            <label className="block text-xs">
              <span className="font-medium text-[var(--text-secondary)]">WeFlow 导出监视目录</span>
              <div className="mt-1 flex gap-2">
                <input
                  type="text"
                  required
                  value={watchDir}
                  onChange={(e) => setWatchDir(e.target.value)}
                  className="ca-input flex-1 px-2.5 py-1.5 text-xs"
                />
                {window.desktopBridge?.pickDirectory && (
                  <button
                    type="button"
                    onClick={async () => {
                      const picked = await window.desktopBridge?.pickDirectory("选择 WeFlow 导出监视目录");
                      if (picked) setWatchDir(picked);
                    }}
                    className="ca-btn px-3 py-1.5 text-xs"
                  >
                    选择目录
                  </button>
                )}
              </div>
            </label>
            <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-[var(--text-secondary)]">
              <input
                type="checkbox"
                checked={allowAllWeflow}
                onChange={(e) => setAllowAllWeflow(e.target.checked)}
              />
              允许消费该目录下的全部微信导出会话（不限制白名单）
            </label>
          </div>
        ) : (
          <div key={jobType} className="ca-panel-enter flex flex-wrap items-end gap-3">
            <label className="min-w-[240px] flex-1 text-xs">
              <span className="font-medium text-[var(--text-secondary)]">本机 QCE 服务地址（仅限 127.0.0.1 / localhost）</span>
              <input
                type="text"
                value={qceBaseUrl}
                onChange={(e) => setQceBaseUrl(e.target.value)}
                className="ca-input mt-1 w-full px-2.5 py-1.5 text-xs"
              />
            </label>
            <div className="pb-1.5">
              <StatusIndicator
                dot={qceTargets?.online ? "ok" : qceTargets?.auth_expired ? "danger" : "neutral"}
              >
                {qceTargets?.online
                  ? `QCE 在线 (${qceTargets.friends.length} 好友 / ${qceTargets.groups.length} 群)`
                  : qceTargets?.auth_expired
                  ? "QCE 令牌/登录失效"
                  : `QCE 离线${qceTargets?.error ? `: ${qceTargets.error}` : ""}`}
              </StatusIndicator>
            </div>
          </div>
        )}

        {/* Whitelist selector */}
        <Reveal open={!(jobType === "weflow_dir" && allowAllWeflow)}>
          <div className="space-y-2.5 rounded-xl bg-[var(--surface-canvas)] p-3.5">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div className="flex items-center gap-2">
                <span className="font-semibold text-[var(--text-primary)]">
                  会话白名单（已选 {selectedTargets.length} 个）
                </span>
                <input
                  type="search"
                  value={whitelistSearch}
                  onChange={(e) => setWhitelistSearch(e.target.value)}
                  aria-label="搜索会话"
                  placeholder="搜索会话"
                  className="ca-input w-44 px-2 py-1 text-xs"
                />
              </div>
              <div className="flex items-center gap-1.5">
                {jobType === "qce_api" && (
                  <ChoiceMenu
                    value={manualChatType}
                    onValueChange={v => setManualChatType(Number(v) as 1 | 2)}
                    label="会话类型" items={[{value:1,label:"私聊"},{value:2,label:"群聊"}]}
                  />
                )}
                <input
                  type="text"
                  value={manualIdInput}
                  onChange={(e) => setManualIdInput(e.target.value)}
                  aria-label="会话 ID"
                  placeholder="会话 ID"
                  className="ca-input w-48 px-2 py-1 text-xs"
                />
                <button type="button" onClick={addManualTarget} className="ca-btn px-2.5 py-1 text-xs">
                  添加
                </button>
              </div>
            </div>

            <div className="max-h-40 space-y-0.5 overflow-y-auto text-xs">
              {archivedChoices
                .filter((c) => {
                  const kw = whitelistSearch.trim().toLowerCase();
                  return !kw || c.title.toLowerCase().includes(kw) || c.peer_uid.toLowerCase().includes(kw);
                })
                .map((c) => {
                  const checked = selectedTargets.some((t) => t.peer_uid === c.peer_uid);
                  return (
                    <label
                      key={`arch-${c.peer_uid}`}
                      className={`flex cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 transition-colors ${
                        checked ? "bg-[var(--surface-selected)] font-medium" : "hover:bg-[var(--surface-hover)]"
                      }`}
                    >
                      <span className="flex min-w-0 items-center gap-2">
                        <input type="checkbox" checked={checked} onChange={() => toggleTarget(c)} />
                        <span className="truncate text-[var(--text-primary)]">{c.title}</span>
                      </span>
                      <span className="shrink-0 font-mono text-[11px] text-[var(--text-muted)]">{c.peer_uid}</span>
                    </label>
                  );
                })}

              {(jobType === "wechat_direct" || jobType === "qq_direct") &&
                directSessions
                  .filter((t) => {
                    const kw = whitelistSearch.trim().toLowerCase();
                    return (
                      !kw ||
                      t.title.toLowerCase().includes(kw) ||
                      t.peer_uid.toLowerCase().includes(kw) ||
                      String(t.uin || "").toLowerCase().includes(kw)
                    );
                  })
                  .map((t) => {
                    const plat = jobType === "wechat_direct" ? "wechat" : "qq";
                    const item = {
                      platform: plat,
                      chat_type: t.chat_type,
                      peer_uid: t.peer_uid,
                      external_chat_id: t.peer_uid,
                      title: t.title,
                    };
                    const checked = selectedTargets.some((s) => s.peer_uid === item.peer_uid);
                    return (
                      <label
                        key={`direct-${plat}-${t.peer_uid}`}
                        className={`flex cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 transition-colors ${
                          checked ? "bg-[var(--surface-selected)] font-medium" : "hover:bg-[var(--surface-hover)]"
                        }`}
                      >
                        <span className="flex min-w-0 items-center gap-2">
                          <input type="checkbox" checked={checked} onChange={() => toggleTarget(item)} />
                          <span className="truncate text-[var(--text-primary)]">{t.title}</span>
                          <span className="text-[11px] text-[var(--text-muted)]">{t.chat_type === 2 ? "群聊" : "私聊"}</span>
                        </span>
                        <span className="shrink-0 font-mono text-[11px] text-[var(--text-muted)]">{t.peer_uid}</span>
                      </label>
                    );
                  })}

              {jobType === "qce_api" &&
                qceTargets?.online &&
                [...qceTargets.friends, ...qceTargets.groups]
                  .filter((t) => {
                    const kw = whitelistSearch.trim().toLowerCase();
                    return (
                      !kw ||
                      t.title.toLowerCase().includes(kw) ||
                      t.peer_uid.toLowerCase().includes(kw) ||
                      String(t.uin || "").toLowerCase().includes(kw)
                    );
                  })
                  .map((t) => {
                    const item = {
                      platform: "qq",
                      chat_type: t.chat_type,
                      peer_uid: t.peer_uid,
                      external_chat_id: t.peer_uid,
                      title: t.title,
                    };
                    const checked = selectedTargets.some(
                      (s) => s.peer_uid === item.peer_uid && s.chat_type === item.chat_type
                    );
                    return (
                      <label
                        key={`qce-${t.chat_type}-${t.peer_uid}`}
                        className={`flex cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 transition-colors ${
                          checked ? "bg-[var(--surface-selected)] font-medium" : "hover:bg-[var(--surface-hover)]"
                        }`}
                      >
                        <span className="flex min-w-0 items-center gap-2">
                          <input type="checkbox" checked={checked} onChange={() => toggleTarget(item)} />
                          <span className="truncate text-[var(--text-primary)]">{t.title}</span>
                          <span className="text-[11px] text-[var(--text-muted)]">{t.chat_type === 2 ? "群聊" : "私聊"}</span>
                        </span>
                        <span className="shrink-0 font-mono text-[11px] text-[var(--text-muted)]">{t.peer_uid}</span>
                      </label>
                    );
                  })}
            </div>

            <Reveal open={selectedTargets.length > 0}>
              <div className="flex flex-wrap gap-1.5 pt-1">
                {selectedTargets.map((t) => (
                  <span
                    key={`sel-${t.chat_type}-${t.peer_uid}`}
                    className="inline-flex items-center gap-1 rounded-md bg-[var(--surface-subtle)] px-2.5 py-1 text-[11px] font-medium text-[var(--text-primary)]"
                  >
                    {t.title}
                    <button
                      type="button"
                      onClick={() => toggleTarget(t)}
                      className="text-[var(--text-muted)] hover:text-[var(--text-danger)]"
                    >
                      <X className="h-3 w-3" />
                    </button>
                  </span>
                ))}
              </div>
            </Reveal>
          </div>
        </Reveal>

        {/* Auto-export settings */}
        <div className="space-y-2 rounded-xl bg-[var(--surface-canvas)] p-3.5 text-xs">
          <div className="flex flex-wrap items-center gap-3">
            <label className="inline-flex cursor-pointer items-center gap-2 font-medium text-[var(--text-primary)]">
              <input
                type="checkbox"
                checked={autoExportEnabled}
                onChange={(e) => setAutoExportEnabled(e.target.checked)}
              />
              新消息入库后自动生成归档导出
            </label>
          </div>
          <Reveal open={autoExportEnabled}>
            <div className="space-y-2 pt-1">
              <div className="flex min-w-0 gap-2">
                <input
                  type="text"
                  value={autoExportDir}
                  onChange={(e) => setAutoExportDir(e.target.value)}
                  aria-label="导出目录（可选）"
                  placeholder="导出目录"
                  className="ca-input flex-1 px-2.5 py-1 text-xs"
                />
                {window.desktopBridge?.pickDirectory && (
                  <button
                    type="button"
                    onClick={async () => {
                      const picked = await window.desktopBridge?.pickDirectory("选择自动导出目标目录");
                      if (picked) setAutoExportDir(picked);
                    }}
                    className="ca-btn px-2.5 py-1 text-xs"
                  >
                    选择目录
                  </button>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-3 text-[var(--text-secondary)]">
                <span>导出格式</span>
                {(["html", "json", "markdown", "excel"] as const).map((fmt) => {
                  const checked = autoExportFormats.includes(fmt);
                  return (
                    <label key={fmt} className="inline-flex cursor-pointer items-center gap-1">
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() =>
                          setAutoExportFormats(
                            checked
                              ? autoExportFormats.filter((x) => x !== fmt)
                              : [...autoExportFormats, fmt]
                          )
                        }
                      />
                      {fmt.toUpperCase()}
                    </label>
                  );
                })}
              </div>
            </div>
          </Reveal>
        </div>

        <button type="submit" className="ca-btn-primary px-4 py-2 text-xs">
          {editingId !== null ? "保存任务修改" : "保存并创建任务"}
        </button>
      </form>
      </div></Reveal>
      {/* Jobs list */}
      <div className="space-y-3">
        <h3 className="text-sm font-semibold text-[var(--text-primary)]">已配置定时任务 ({jobs.length})</h3>
        {jobs.length === 0 ? (
          <div className="ca-section py-8 text-center text-xs text-[var(--text-muted)]">
            暂无定时任务
          </div>
        ) : (
          jobs.map((job) => (
            <div key={job.id} className="ca-section space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2.5">
                  <span className="font-mono text-xs text-[var(--text-muted)]">#{job.id}</span>
                  <span className="text-sm font-semibold text-[var(--text-primary)]">{job.name}</span>
                  <span className="text-xs text-[var(--text-muted)]">· {jobTypeLabel(job.job_type)}</span>
                  <StatusIndicator dot={statusDotTone(job.last_status)}>{jobLabel(job.last_status)}</StatusIndicator>
                  {job.paused && <StatusIndicator dot="warn">已暂停</StatusIndicator>}
                </div>

                <div className="flex flex-wrap items-center gap-1.5 text-xs">
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => handleRunNow(job.id)}
                    className="ca-btn-primary px-2.5 py-1 text-xs"
                  >
                    立即运行
                  </button>
                  <button
                    type="button"
                    onClick={() => handleTogglePauseJob(job)}
                    className="ca-btn px-2.5 py-1 text-xs"
                  >
                    {job.paused ? "恢复" : "暂停"}
                  </button>
                  <button
                    type="button"
                    onClick={() => startEdit(job)}
                    className="ca-btn px-2.5 py-1 text-xs"
                  >
                    编辑
                  </button>
                  <button
                    type="button"
                    onClick={() => handleDeleteJob(job.id)}
                    className="ca-btn-danger px-2.5 py-1 text-xs"
                  >
                    删除
                  </button>
                </div>
              </div>

              <div className="grid grid-cols-1 gap-1 text-xs text-[var(--text-muted)] sm:grid-cols-3">
                <div>
                  周期: 每 {job.interval_minutes} 分钟（重叠 {job.overlap_minutes} 分钟）· 白名单{" "}
                  {job.config?.allow_all_chats ? "全部" : `${job.whitelist.length} 个`}
                </div>
                <div title={job.last_success_at||undefined}>上次成功　{localTime(job.last_success_at)}</div>
                <div title={job.next_run_at||undefined}>下次执行　{localTime(job.next_run_at)}</div>
              </div>
              {job.watch_dir && (
                <div className="text-xs text-[var(--text-muted)]">监视目录: {job.watch_dir}</div>
              )}
              {job.auto_export_enabled && (
                <div className="text-xs text-[var(--text-secondary)]">
                  自动导出已开启 → {job.auto_export_dir || "exports/auto"}
                </div>
              )}
              {job.last_error && (
                <div className="rounded-lg bg-[var(--surface-danger-soft)] px-2.5 py-1 text-xs text-[var(--text-danger)]">
                  最近错误: {job.last_error}
                </div>
              )}
            </div>
          ))
        )}
      </div>

      {runs.length > 0 && <div className="ca-section ca-run-list">
        <h3 className="mb-3 text-sm font-semibold">最近执行记录</h3>
        {runs.map(r=><div key={r.id}>
          <button type="button" className="ca-run" aria-expanded={openRun===r.id}
              onClick={()=>setOpenRun(openRun===r.id ? null : r.id)}>
            <span className="truncate" title={r.job_name}>{r.job_name || `任务 #${r.job_id}`}</span>
            <StatusIndicator dot={statusDotTone(r.status)}>{jobLabel(r.status)}</StatusIndicator>
            <span>新增 {r.inserted_messages} 条</span>
            <time title={r.started_at}>{localTime(r.started_at)}</time>
            <ChevronRight size={15}/>
          </button>
          <Reveal open={openRun===r.id}>
            <div className="break-words px-3 py-2 text-xs leading-6 text-[var(--text-secondary)]">
              <p>第 {r.id} 次记录 · {jobLabel(r.trigger_mode)}触发　成功 {r.targets_succeeded}　失败 {r.targets_failed}</p>
              <p>匹配已有消息 {r.matched_messages} 条　恢复附件 {r.media_recovered} 个　生成导出 {r.exports_generated} 份</p>
              {r.error_message && <p className="text-[var(--text-danger)]">{r.error_message}</p>}
            </div>
          </Reveal>
        </div>)}
      </div>}
    </div>
  );
}
