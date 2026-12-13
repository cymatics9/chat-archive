import { useEffect } from "react";
import { AnimatePresence, motion } from "motion/react";
import { BarChart3, Copy, Download, X } from "lucide-react";
import { SyncHealthDetail, SyncStatusBar } from "./SyncStatusBar";

export interface ConversationDrawerInfo {
  id: number;
  platform: "wechat" | "qq";
  external_chat_id: string;
  peer_uin?: string;
  contact_remark?: string;
  contact_nickname?: string;
  title_source?: string;
  chat_type: "private" | "group";
  title: string;
  member_count: number;
  message_count: number;
  coverage_start_ms: number | null;
  coverage_end_ms: number | null;
  last_success_sync_at: string | null;
}

interface ConversationDetailDrawerProps {
  open: boolean;
  conversation: ConversationDrawerInfo | null;
  syncHealth: SyncHealthDetail | null;
  recoveringMedia: boolean;
  recoverNotice?: string | null;
  onClose: () => void;
  onRecoverMedia: (conversationId: number) => void;
  onOpenReport: (conversationId: number) => void;
  onExport: (conversationId: number, fmt: "html" | "json" | "markdown" | "excel") => void;
  onCopyText: (label: string, value: string) => void;
}

function fmtDateTimeLocal(ms: number | null): string {
  if (!ms || ms <= 0) return "暂无有效时间范围";
  const d = new Date(ms + 8 * 3600 * 1000);
  const y = d.getUTCFullYear();
  const m = String(d.getUTCMonth() + 1).padStart(2, "0");
  const day = String(d.getUTCDate()).padStart(2, "0");
  const hh = String(d.getUTCHours()).padStart(2, "0");
  const mm = String(d.getUTCMinutes()).padStart(2, "0");
  return `${y}-${m}-${day} ${hh}:${mm}`;
}

export function ConversationDetailDrawer({
  open,
  conversation,
  syncHealth,
  recoveringMedia,
  recoverNotice,
  onClose,
  onRecoverMedia,
  onOpenReport,
  onExport,
  onCopyText,
}: ConversationDetailDrawerProps) {
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        ev.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  return (
    <AnimatePresence>
      {open && conversation && (
        <motion.aside
          key="conv-detail-drawer"
          data-testid="conv-detail-drawer"
          aria-label="会话详情"
          initial={{ opacity: 0, x: 24 }}
          animate={{ opacity: 1, x: 0 }}
          exit={{ opacity: 0, x: 24 }}
          transition={{ duration: 0.18, ease: "easeOut" }}
          className="fixed top-[40px] right-0 bottom-0 z-40 flex w-full max-w-[390px] flex-col bg-[var(--surface-sidebar)] shadow-2xl"
        >
          <div className="flex items-start justify-between gap-2 px-4 pt-4 pb-3">
            <div className="min-w-0">
              <div className="flex items-center gap-1.5 text-[11px] font-medium text-[var(--text-muted)]">
                <span>{conversation.platform === "wechat" ? "微信" : "QQ"}</span>
                <span>·</span>
                <span>{conversation.chat_type === "group" ? `群聊 (${conversation.member_count})` : "私聊"}</span>
              </div>
              <h3 className="mt-1 truncate text-base font-semibold text-[var(--text-primary)]">
                {conversation.title}
              </h3>
            </div>
            <button
              type="button"
              data-testid="conv-detail-close"
              onClick={onClose}
              aria-label="关闭会话详情"
              className="rounded-lg p-1.5 text-[var(--text-muted)] transition-colors hover:bg-[var(--surface-hover)] hover:text-[var(--text-primary)]"
            >
              <X className="h-4 w-4" />
            </button>
          </div>

          <div className="min-h-0 flex-1 space-y-5 overflow-y-auto px-4 pb-5 text-xs">
            {/* Stable IDs & Dedup Summary */}
            <section className="space-y-2">
              <h4 className="text-[11px] font-semibold tracking-wide text-[var(--text-muted)] uppercase">
                身份与归档统计
              </h4>
              <div className="space-y-2.5 rounded-xl bg-[var(--surface-canvas)] p-3.5">
                {conversation.contact_remark && (
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[var(--text-muted)]">备注名称</span>
                    <span className="font-medium text-[var(--text-primary)]">{conversation.contact_remark}</span>
                  </div>
                )}
                {conversation.contact_nickname && (
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[var(--text-muted)]">原始昵称</span>
                    <span className="text-[var(--text-primary)]">{conversation.contact_nickname}</span>
                  </div>
                )}
                {conversation.peer_uin && (
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[var(--text-muted)]">账号/群号</span>
                    <button
                      type="button"
                      onClick={() => onCopyText("账号/群号", conversation.peer_uin!)}
                      className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 font-mono text-[11px] text-[var(--text-secondary)] hover:bg-[var(--surface-hover)]"
                      title="复制"
                    >
                      {conversation.peer_uin}
                      <Copy className="h-3 w-3 opacity-70" />
                    </button>
                  </div>
                )}
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[var(--text-muted)]">稳定外部 ID</span>
                  <button
                    type="button"
                    data-testid="conv-detail-ext-id"
                    onClick={() => onCopyText("外部 ID", conversation.external_chat_id)}
                    className="inline-flex max-w-[200px] items-center gap-1 truncate rounded px-1.5 py-0.5 font-mono text-[11px] text-[var(--text-secondary)] hover:bg-[var(--surface-hover)]"
                    title={conversation.external_chat_id}
                  >
                    <span className="truncate">{conversation.external_chat_id}</span>
                    <Copy className="h-3 w-3 shrink-0 opacity-70" />
                  </button>
                </div>
                <div className="flex items-center justify-between gap-2 pt-1">
                  <span className="text-[var(--text-muted)]">去重消息总数</span>
                  <span className="font-mono font-semibold text-[var(--text-primary)]">
                    {conversation.message_count} 条
                  </span>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[var(--text-muted)]">有效覆盖区间</span>
                  <span className="text-right font-mono text-[11px] text-[var(--text-secondary)]">
                    {fmtDateTimeLocal(conversation.coverage_start_ms)} ~{" "}
                    {fmtDateTimeLocal(conversation.coverage_end_ms)}
                  </span>
                </div>
              </div>
            </section>

            {/* Sync & Media Status */}
            {syncHealth && syncHealth.conversation_id === conversation.id && (
              <section className="space-y-2">
                <h4 className="text-[11px] font-semibold tracking-wide text-[var(--text-muted)] uppercase">
                  同步水位与附件状态
                </h4>
                <div className="rounded-xl bg-[var(--surface-canvas)] p-1">
                  <SyncStatusBar
                    detail={syncHealth}
                    recovering={recoveringMedia}
                    recoverNotice={recoverNotice}
                    onRecoverMedia={onRecoverMedia}
                    defaultExpanded
                  />
                </div>
              </section>
            )}

            {/* Quick Actions */}
            <section className="space-y-2">
              <h4 className="text-[11px] font-semibold tracking-wide text-[var(--text-muted)] uppercase">
                快捷操作
              </h4>
              <div className="grid grid-cols-2 gap-2">
                <button
                  type="button"
                  onClick={() => onOpenReport(conversation.id)}
                  className="inline-flex items-center justify-center gap-1.5 rounded-xl bg-[var(--surface-canvas)] px-3 py-2 font-medium text-[var(--text-primary)] transition-colors hover:bg-[var(--surface-hover)]"
                >
                  <BarChart3 className="h-3.5 w-3.5 text-[var(--text-secondary)]" />
                  查看年度报告
                </button>
                <button
                  type="button"
                  onClick={() => onExport(conversation.id, "html")}
                  className="inline-flex items-center justify-center gap-1.5 rounded-xl bg-[var(--surface-canvas)] px-3 py-2 font-medium text-[var(--text-primary)] transition-colors hover:bg-[var(--surface-hover)]"
                >
                  <Download className="h-3.5 w-3.5 text-[var(--text-secondary)]" />
                  导出离线 HTML
                </button>
              </div>
            </section>
          </div>
        </motion.aside>
      )}
    </AnimatePresence>
  );
}
