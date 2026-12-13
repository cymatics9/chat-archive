import { useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import { ChevronDown, ChevronRight, RefreshCw } from "lucide-react";

export interface SyncHealthDetail {
  conversation_id: number;
  sync_status: "idle" | "ok" | "degraded" | "failed" | "auth_expired";
  last_success_sync_at: string | null;
  scanned_intervals: Array<{ start_ms: number; end_ms: number; start_local: string; end_local: string }>;
  gaps: Array<{ gap_start_local: string; gap_end_local: string; duration_ms: number }>;
  gap_count: number;
  ready_media_count?: number;
  recovered_media_count?: number;
  pending_media_count: number;
  failed_media_count: number;
  missing_local_media_count?: number;
  media_failure_reasons?: Record<string, number>;
  warnings: Array<{ code: string; severity: string; message: string }>;
}

interface SyncStatusBarProps {
  detail: SyncHealthDetail;
  recovering: boolean;
  recoverNotice?: string | null;
  onRecoverMedia: (conversationId: number) => void;
  defaultExpanded?: boolean;
}

export function SyncStatusBar({
  detail,
  recovering,
  recoverNotice,
  onRecoverMedia,
  defaultExpanded = false,
}: SyncStatusBarProps) {
  const [expanded, setExpanded] = useState(defaultExpanded);

  const missingLocal = detail.missing_local_media_count ?? 0;
  const readyCnt = detail.ready_media_count ?? 0;
  const recoveredCnt = detail.recovered_media_count ?? 0;
  const hasMediaBacklog = detail.pending_media_count > 0 || detail.failed_media_count > 0;
  const hasAlerts = detail.gap_count > 0 || detail.warnings.length > 0 || detail.sync_status !== "ok";

  const dotColor =
    detail.sync_status === "idle" ? "bg-[var(--text-muted)]" :
    detail.sync_status === "ok" && !hasMediaBacklog
      ? "bg-[var(--dot-ok)]"
      : detail.sync_status === "degraded" || hasMediaBacklog
      ? "bg-[var(--dot-warn)]"
      : "bg-[var(--dot-danger)]";

  return (
    <div
      data-testid="sync-status-bar"
      className="rounded-xl bg-[var(--surface-sidebar)] text-xs text-[var(--text-secondary)]"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5">
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          aria-expanded={expanded}
          className="flex min-w-0 flex-1 flex-wrap items-center gap-1.5 text-left transition-colors hover:text-[var(--text-primary)]"
        >
          {expanded ? (
            <ChevronDown className="h-3.5 w-3.5 shrink-0 text-[var(--text-muted)]" />
          ) : (
            <ChevronRight className="h-3.5 w-3.5 shrink-0 text-[var(--text-muted)]" />
          )}
          <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${dotColor}`} />
          <span className="font-medium text-[var(--text-primary)]">
            {{ok:"同步正常",idle:"尚未同步",degraded:"同步不完整",failed:"同步失败",auth_expired:"需要重新登录"}[detail.sync_status]}
          </span>
          <span className="text-[var(--text-muted)]">·</span>
          <span>已扫 {detail.scanned_intervals.length} 段</span>
          {detail.gap_count > 0 && (
            <span className="inline-flex items-center gap-1 text-[var(--text-warn)]">
              <span>·</span>
              <span>缺口 {detail.gap_count} 段</span>
            </span>
          )}
          <span className="text-[var(--text-muted)]">·</span>
          <span>
            附件：就绪 {readyCnt}
            {recoveredCnt > 0 ? `（已恢复 ${recoveredCnt}）` : ""}
            {detail.pending_media_count > 0 ? ` · 待重试 ${detail.pending_media_count}` : ""}
            {missingLocal > 0 ? ` · 本地未缓存 ${missingLocal}` : ""}
            {detail.failed_media_count > missingLocal
              ? ` · 失败 ${detail.failed_media_count - missingLocal}`
              : ""}
          </span>
          {detail.last_success_sync_at && (
            <span className="hidden text-[var(--text-muted)] sm:inline">
              · 最近 {new Date(detail.last_success_sync_at).toLocaleString("zh-CN")}
            </span>
          )}
        </button>

        <div className="flex items-center gap-2">
          {(hasMediaBacklog || hasAlerts) && (
            <button
              type="button"
              data-testid="sync-recover-media-btn"
              disabled={recovering}
              onClick={() => onRecoverMedia(detail.conversation_id)}
              className="ca-btn inline-flex items-center gap-1.5 px-2.5 py-1 text-[11px]"
            >
              <RefreshCw className={`h-3 w-3 ${recovering ? "animate-spin" : ""}`} />
              {recovering ? "刷新重试中..." : "刷新索引并重试附件"}
            </button>
          )}
        </div>
      </div>

      {recoverNotice && (
        <div
          data-testid="sync-recover-notice"
          className="bg-[var(--surface-subtle)] px-3.5 py-1.5 text-[11px] text-[var(--text-primary)]"
        >
          {recoverNotice}
        </div>
      )}

      <AnimatePresence initial={false}>
        {expanded && (
          <motion.div
            key="sync-detail-expand"
            initial={{ opacity: 0, height: 0 }}
            animate={{ opacity: 1, height: "auto" }}
            exit={{ opacity: 0, height: 0 }}
            transition={{ duration: 0.18 }}
            className="overflow-hidden"
          >
            <div className="space-y-2 px-3.5 pt-1 pb-3 text-[11px]">
              {detail.scanned_intervals.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {detail.scanned_intervals.slice(0, 6).map((iv, i) => (
                    <span
                      key={i}
                      className="rounded-md bg-[var(--surface-canvas)] px-2 py-0.5 font-mono text-[var(--text-secondary)]"
                    >
                      {iv.start_local} ~ {iv.end_local}
                    </span>
                  ))}
                  {detail.scanned_intervals.length > 6 && (
                    <span className="text-[var(--text-muted)]">等共 {detail.scanned_intervals.length} 段</span>
                  )}
                </div>
              )}

              {detail.media_failure_reasons &&
                Object.keys(detail.media_failure_reasons).length > 0 && (
                  <div className="flex flex-wrap items-center gap-1.5 text-[var(--text-secondary)]">
                    <span className="font-medium text-[var(--text-primary)]">附件缺失原因：</span>
                    {Object.entries(detail.media_failure_reasons).map(([code, cnt]) => (
                      <span
                        key={code}
                        className="rounded-md bg-[var(--surface-canvas)] px-2 py-0.5 font-mono"
                      >
                        {code}: {cnt}
                      </span>
                    ))}
                  </div>
                )}

              {detail.warnings.length > 0 && (
                <div className="space-y-1 text-[var(--text-warn)]">
                  {detail.warnings.map((w, idx) => (
                    <div key={`${w.code}-${idx}`}>
                      <span className="mr-1 font-semibold">[{w.code}]</span>
                      {w.message}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
