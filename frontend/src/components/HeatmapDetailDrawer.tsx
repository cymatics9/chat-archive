import { useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import { ArrowUpRight, X } from "lucide-react";
import { apiFetch } from "../api";
import { MediaItem, MediaThumb } from "./MediaThumb";

const WEEKDAY_NAMES = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];

export interface HeatmapDrawerQuery {
  sourceKind: "conversation" | "personal" | "person";
  title: string;
  conversationId?: number | null;
  personId?: number | null;
  scope?: "self" | "all";
  conversationIds?: number[];
  platform?: "" | "wechat" | "qq";
  year?: number | "";
  startDate?: string;
  endDate?: string;
  date?: string;
  weekday?: number | null;
  hour?: number | null;
  senderUid?: string;
  windowStartMs?: number;
  windowEndMs?: number;
}

interface DrawerMessageItem {
  id: number;
  conversation_id?: number;
  conversation_title?: string;
  platform?: string;
  sender_uid: string;
  sender_name_snapshot: string;
  timestamp_ms: number;
  msg_type: string;
  content_text: string;
  media?: MediaItem[];
}

interface HeatmapDetailDrawerProps {
  query: HeatmapDrawerQuery | null;
  onClose: () => void;
  onJumpMessage: (hit: {id: number; conversation_id: number}) => void;
}

function fmtLocalDateKey(tsMs: number): string {
  if (!tsMs || tsMs <= 0) return "时间未知";
  const d = new Date(tsMs + 8 * 3600 * 1000);
  const y = d.getUTCFullYear();
  const m = String(d.getUTCMonth() + 1).padStart(2, "0");
  const day = String(d.getUTCDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function fmtLocalClock(tsMs: number): string {
  if (!tsMs || tsMs <= 0) return "时间未知";
  const d = new Date(tsMs + 8 * 3600 * 1000);
  return `${String(d.getUTCHours()).padStart(2, "0")}:${String(d.getUTCMinutes()).padStart(2, "0")}:${String(d.getUTCSeconds()).padStart(2, "0")}`;
}

function buildDrawerEndpoint(q: HeatmapDrawerQuery, offset: number, limit = 50): string {
  const params = new URLSearchParams({
    limit: String(limit),
    offset: String(offset),
  });
  if (q.year !== "" && q.year !== undefined) {
    params.set("year", String(q.year));
  } else {
    if (q.startDate) params.set("start_date", q.startDate);
    if (q.endDate) params.set("end_date", q.endDate);
  }
  params.set("order", "asc");
  if (q.senderUid) params.set("sender_uid", q.senderUid);
  if (q.windowStartMs != null && q.windowEndMs != null) {
    params.set("window_start_ms", String(q.windowStartMs));
    params.set("window_end_ms", String(q.windowEndMs));
  }
  if (q.date) params.set("date", q.date);
  if (q.weekday !== null && q.weekday !== undefined) params.set("weekday", String(q.weekday));
  if (q.hour !== null && q.hour !== undefined) params.set("hour", String(q.hour));

  if (q.sourceKind === "conversation" && q.conversationId) {

    return `/conversations/${q.conversationId}/messages?${params.toString()}`;
  }
  if (q.sourceKind === "person" && q.personId) {
    params.set("person_id", String(q.personId));
  }
  if (q.sourceKind === "personal") {
    if (q.scope) params.set("scope", q.scope);
    q.conversationIds?.forEach(id => params.append("conversation_ids", String(id)));
  }
  if (q.platform) {
    params.set("platform", q.platform);
  }
  return `/search?${params.toString()}`;
}

export function HeatmapDetailDrawer({
  query,
  onClose,
  onJumpMessage,
}: HeatmapDetailDrawerProps) {
  const [items, setItems] = useState<DrawerMessageItem[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const scroll = useRef<HTMLDivElement>(null);
  const reqSeqRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    if (!query) return;
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape" && !ev.defaultPrevented && !document.querySelector("dialog[open]")) {
        ev.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [query, onClose]);

  useEffect(() => {
    scroll.current?.scrollTo(0,0);
    setLoadingMore(false);
    if (abortRef.current) abortRef.current.abort();
    if (!query) {
      setItems([]);
      setTotal(0);
      setErr(null);
      return;
    }

    const controller = new AbortController();
    abortRef.current = controller;
    const seq = ++reqSeqRef.current;

    setItems([]);
    setTotal(0);
    setErr(null);
    setLoading(true);

    (async () => {
      try {
        const res = await apiFetch<{ total: number; items: DrawerMessageItem[] }>(
          buildDrawerEndpoint(query, 0), {signal: controller.signal}
        );
        if (controller.signal.aborted || seq !== reqSeqRef.current) return;
        setItems(res.items || []);
        setTotal(Number(res.total || 0));
      } catch (e) {
        if (controller.signal.aborted || seq !== reqSeqRef.current) return;
        setErr(String(e));
      } finally {
        if (!controller.signal.aborted && seq === reqSeqRef.current) {
          setLoading(false);
        }
      }
    })();

    return () => controller.abort();
  }, [query]);

  async function loadNextPage(loadAll: boolean) {
    if (!query || loading || loadingMore || items.length >= total) return;
    const seq = reqSeqRef.current;
    const controller = abortRef.current;
    setLoadingMore(true);
    try {
      let currentItems = [...items];
      let targetTotal = total;
      do {
        const res = await apiFetch<{ total: number; items: DrawerMessageItem[] }>(
          buildDrawerEndpoint(query, currentItems.length, 50),
          { signal: controller?.signal }
        );
        if (controller?.signal.aborted || seq !== reqSeqRef.current) return;
        const pageItems = res.items || [];
        targetTotal = Number(res.total || targetTotal);
        if (pageItems.length === 0) break;
        const before = currentItems.length;
        const seen = new Set(currentItems.map((x) => x.id));
        for (const it of pageItems) {
          if (!seen.has(it.id)) {
            seen.add(it.id);
            currentItems.push(it);
          }
        }
        setItems([...currentItems]);
        setTotal(targetTotal);
        if (!loadAll || currentItems.length === before) break;
      } while (currentItems.length < targetTotal);
    } catch (e: any) {
      if (!controller?.signal.aborted && seq === reqSeqRef.current) {
        setErr(String(e));
      }
    } finally {
      if (seq === reqSeqRef.current) {
        setLoadingMore(false);
      }
    }
  }

  const groupedByDate = useMemo(() => {
    const groups: Array<{ dateKey: string; rows: DrawerMessageItem[] }> = [];
    for (const m of items) {
      const dk = fmtLocalDateKey(m.timestamp_ms);
      const last = groups[groups.length - 1];
      if (!last || last.dateKey !== dk) {
        groups.push({ dateKey: dk, rows: [m] });
      } else {
        last.rows.push(m);
      }
    }
    return groups;
  }, [items]);

  const filterBadge = useMemo(() => {
    if (!query) return "";
    if (query.date) return `日期 ${query.date}`;
    if (query.weekday !== null && query.weekday !== undefined && query.hour !== null && query.hour !== undefined) {
      return `${WEEKDAY_NAMES[query.weekday]} ${String(query.hour).padStart(2, "0")}:00–59`;
    }
    if (query.hour != null) {
      const hr = String(query.hour).padStart(2,"0");
      return hr + ":00–" + hr + ":59";
    }
    if (query.windowStartMs != null && query.windowEndMs != null) {
      return fmtLocalDateKey(query.windowStartMs)+"  "+fmtLocalClock(query.windowStartMs).slice(0,5)+"–"+fmtLocalClock(query.windowEndMs).slice(0,5);
    }
    return query.senderUid ? "成员发言" : "时间明细";
  }, [query]);

  return (
    <AnimatePresence>
      {query && (
        <motion.aside
          key="heatmap-detail-drawer"
          data-testid="heatmap-detail-drawer"
          aria-label="消息明细"
          initial={{ opacity: 0, x: 24 }}
          animate={{ opacity: 1, x: 0 }}
          exit={{ opacity: 0, x: 24 }}
          transition={{ duration: 0.18, ease: "easeOut" }}
          className="fixed top-[40px] right-0 bottom-0 z-40 flex w-full max-w-[420px] flex-col bg-[var(--surface-sidebar)] shadow-2xl"
        >
          <div className="flex items-start justify-between gap-2 px-4 pt-4 pb-2.5">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-1.5 text-[11px] font-medium text-[var(--text-secondary)]">
                <span className="rounded-md bg-[var(--surface-subtle)] px-2 py-0.5 text-[var(--text-primary)]">
                  {filterBadge}
                </span>
                {query.year !== "" && query.year !== undefined && (
                  <span className="text-[var(--text-muted)]">· {query.year} 年</span>
                )}
                {!query.windowStartMs && !query.date && query.startDate && query.endDate && (
                  <span>{query.startDate} 至 {query.endDate}</span>
                )}
              </div>
              <h3 className="mt-1.5 truncate text-sm font-semibold text-[var(--text-primary)]">{query.title}</h3>
              <p data-testid="drawer-count-label" className="mt-0.5 text-[11px] text-[var(--text-muted)]">
                {loading
                  ? "正在加载明细..."
                  : total === 0
                  ? "共 0 条匹配消息"
                  : `已加载 ${items.length} / 共 ${total} 条`}
              </p>
            </div>
            <button
              type="button"
              data-testid="drawer-close"
              onClick={onClose}
              aria-label="关闭明细抽屉"
              className="rounded-lg p-1.5 text-[var(--text-muted)] transition-colors hover:bg-[var(--surface-hover)] hover:text-[var(--text-primary)]"
            >
              <X className="h-4 w-4" />
            </button>
          </div>

          <div ref={scroll} className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-3 py-2">
            {err && (
              <div className="rounded-lg bg-[var(--surface-danger-soft)] px-3 py-2 text-xs text-[var(--text-danger)]">
                {err}
              </div>
            )}

            {!loading && !err && total === 0 && (
              <div className="py-10 text-center text-xs text-[var(--text-muted)]">
                该时间条件暂无归档消息。
              </div>
            )}

            <div className="space-y-4">
              {groupedByDate.map((grp) => (
                <div key={grp.dateKey}>
                  <div className="sticky top-0 z-10 mb-1 bg-[var(--surface-sidebar)]/95 px-1.5 py-1 text-[11px] font-semibold text-[var(--text-muted)] backdrop-blur-sm">
                    {grp.dateKey}
                  </div>
                  <div className="space-y-0.5">
                    {grp.rows.map((m) => (
                      <div
                        key={m.id}
                        data-testid="drawer-msg-row"
                        className="rounded-lg px-2 py-2 text-xs transition-colors hover:bg-[var(--surface-hover)]"
                      >
                        <div className="mb-1 flex items-center justify-between gap-2 text-[11px] text-[var(--text-muted)]">
                          <span className="truncate font-semibold text-[var(--text-primary)]">
                            {m.sender_name_snapshot || m.sender_uid}
                            {m.conversation_title && (
                              <span className="ml-1.5 font-normal text-[var(--text-muted)]">
                                · {m.conversation_title}
                              </span>
                            )}
                          </span>
                          <div className="flex shrink-0 items-center gap-1.5">
                            <span className="font-mono text-[var(--text-muted)]">
                              {fmtLocalClock(m.timestamp_ms)}
                            </span>
                            {(m.conversation_id || query.conversationId) && (
                              <button type="button" title="定位到原消息" aria-label="定位到原消息" data-testid="drawer-locate"
                                onClick={() => onJumpMessage({id:m.id, conversation_id:m.conversation_id || query.conversationId!})}
                                className="rounded-md p-1.5 text-[var(--text-secondary)] hover:bg-[var(--surface-selected)] hover:text-[var(--text-primary)]">
                                <ArrowUpRight size={15}/>
                              </button>
                            )}
                          </div>
                        </div>
                        {!m.content_text && !m.media?.length && <small>无可显示内容</small>}
                        {m.content_text && (
                          <div className="select-text whitespace-pre-wrap break-words text-[13px] leading-relaxed text-[var(--text-primary)]">
                            {m.content_text}
                          </div>
                        )}
                        {m.media && m.media.length > 0 && (
                          <div className="mt-1.5 flex flex-wrap gap-1.5">
                            {m.media.map((med, idx) => (
                              <MediaThumb key={`${m.id}-${idx}`} item={med} />
                            ))}
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          </div>

          {items.length < total && (
            <div className="flex items-center justify-between gap-2 bg-[var(--surface-sidebar)] px-4 py-3 text-xs">
              <button
                type="button"
                data-testid="drawer-load-more"
                disabled={loadingMore}
                onClick={() => loadNextPage(false)}
                className="ca-btn flex-1 px-3 py-1.5"
              >
                {loadingMore ? "加载中..." : `加载更多 (+${Math.min(50, total - items.length)})`}
              </button>
              <button
                type="button"
                data-testid="drawer-load-all"
                disabled={loadingMore}
                onClick={() => loadNextPage(true)}
                className="ca-btn-primary px-3 py-1.5"
              >
                加载全部 ({total})
              </button>
            </div>
          )}
        </motion.aside>
      )}
    </AnimatePresence>
  );
}
