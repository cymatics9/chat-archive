import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ArrowLeft, ArrowUp, ArrowDown, Bookmark, BookmarkCheck, Copy, Crosshair } from "lucide-react";
import { apiFetch } from "../api";
import { MediaThumb, type MediaItem } from "./MediaThumb";
import { Portrait } from "./Portrait";
import "./original-thread.css";

export type OriginalSource = { id: number; conversation_id: number; label: string };
type Direction = "both" | "before" | "after";
type Message = {
  id: number; sender_uid: string; sender_name_snapshot: string;
  timestamp_ms: number; msg_type: string; content_text: string; status: string; media: MediaItem[];
};
type Thread = {
  target_message_id: number; conversation_id: number; conversation_title: string;
  platform: string; has_before: boolean; has_after: boolean; items: Message[];
};
type Props = {
  source: OriginalSource;
  close: () => void;
  notice: string | null;
  bookmarks: Set<number>;
  bookmark: (id:number) => void;
  copy: (message: Message) => void;
};
const MAX_ROWS = 201;

function timestamp(ms: number) {
  return ms > 0 ? new Date(ms + 8 * 3600000).toISOString().slice(0,19).replace("T"," ") : "时间未知";
}

// Only keep the moving window. Reversing direction loads from the new edge ID.
function mergePage(current: Thread | undefined, page: Thread, direction: Direction): Thread {
  if (!current || direction === "both") return page;
  const seen = new Set(current.items.map(m => m.id));
  const extra = page.items.filter(m => !seen.has(m.id));
  const earlier = direction === "before";
  const rows = earlier ? [...extra, ...current.items] : [...current.items, ...extra];
  const trimmed = rows.length > MAX_ROWS;
  return {
    ...current,
    items: earlier ? rows.slice(0, MAX_ROWS) : rows.slice(-MAX_ROWS),
    has_before: earlier ? page.has_before : trimmed || current.has_before,
    has_after: earlier ? trimmed || current.has_after : page.has_after,
  };
}

// Keeping the calling sheet mounted also preserves nested dialogs, chart layout,
// the loaded word-usage page and its scroll position without replaying queries.
export function OriginalThread({source, close, bookmarks, bookmark, copy, notice}: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const request = useRef<AbortController | null>(null);
  const [thread, setThread] = useState<Thread>();
  const [loading, setLoading] = useState<Direction>();
  const [failed, setFailed] = useState<Direction>();
  const anchor = useRef<{id: number; top?: number} | null>(null);
  const lastScroll = useRef(0);

  function align() {
    const list = scroller.current;
    const pin = anchor.current;
    if (!list || !pin) return;
    const row = list.querySelector<HTMLElement>('[data-message-id="'+pin.id+'"]');
    if (!row) return;
    const top = pin.top ?? Math.max(12, (list.clientHeight - row.offsetHeight) / 2);
    list.scrollTop = row.offsetTop - top;
    lastScroll.current = list.scrollTop;
  }

  async function read(direction: Direction, reveal = false) {
    if (request.current && direction !== "both") return;
    request.current?.abort();
    const ctrl = new AbortController();
    request.current = ctrl;
    const cursor = direction === "both" || !thread ? source.id :
      thread.items[direction === "before" ? 0 : thread.items.length - 1].id;
    setLoading(direction);
    setFailed(undefined);
    try {
      const page = await apiFetch<Thread>("/messages/"+cursor+"/context?direction="+direction+
        "&include_media=true&window="+(direction === "both" ? 20 : 40), {signal:ctrl.signal});
      if (ctrl.signal.aborted) return;
      if (page.conversation_id !== source.conversation_id || page.target_message_id !== cursor ||
          (direction === "both" && !page.items.some(m => m.id === source.id))) {
        throw new Error("无法匹配原消息");
      }
      const list = scroller.current;
      if (direction === "both") {
        anchor.current = {id:source.id};
      } else if (list) {
        // Capture the first visible row at response time, not when the fetch started.
        // A slow response must not pull a reader back after they changed direction.
        const rows = list.querySelectorAll<HTMLElement>("[data-message-id]");
        const visible = Array.from(rows).find(el => el.offsetTop + el.offsetHeight > list.scrollTop);
        if (visible) {
          const id = Number(visible.dataset.messageId);
          const delta = reveal ? list.clientHeight * (direction === "before" ? .7 : -.7) : 0;
          const next = mergePage(thread, page, direction);
          if (!next.items.some(m => m.id === id)) return;
          anchor.current = {id, top:visible.offsetTop - list.scrollTop + delta};
          setThread(next);
          return;
        }
      }
      setThread(mergePage(thread, page, direction));
    } catch {
      if (!ctrl.signal.aborted) setFailed(direction);
    } finally {
      if (request.current === ctrl) {
        request.current = null;
        setLoading(undefined);
      }
    }
  }

  useLayoutEffect(() => {
    const el = dialog.current!;
    const origin = document.activeElement;
    el.showModal();
    void read("both");
    return () => {
      request.current?.abort();
      el.close();
      if (origin instanceof HTMLElement && origin.isConnected) origin.focus({preventScroll:true});
    };
  }, [source.id, source.conversation_id]);

  useLayoutEffect(() => {
    if (!thread) return;
    const list = scroller.current!;
    align();
    if (anchor.current?.top == null) list.focus({preventScroll:true});
    // Attachments can acquire their final height after the text has rendered.
    const observer = new ResizeObserver(align);
    observer.observe(list);
    observer.observe(list.firstElementChild!);
    return () => observer.disconnect();
  }, [thread]);

  useEffect(() => {
    const back = () => {
      const image = dialog.current?.querySelector<HTMLDialogElement>("dialog[open]");
      if (image) image.close();
      else close();
    };
    const onMouseBack = (e: MouseEvent) => {
      if (e.button === 3) { e.preventDefault(); back(); }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.altKey && e.key === "ArrowLeft") { e.preventDefault(); back(); }
    };
    const off = window.desktopBridge?.onNavigateBack?.(back);
    window.addEventListener("keydown", onKey);
    window.addEventListener("mouseup", onMouseBack);
    return () => {
      off?.();
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("mouseup", onMouseBack);
    };
  }, [close]);

  function trackScroll() {
    const list = scroller.current!;
    const change = list.scrollTop - lastScroll.current;
    lastScroll.current = list.scrollTop;
    if (!change || !thread) return;
    anchor.current = null;
    if (request.current || failed) return;
    if (change < 0 && list.scrollTop < 180 && thread.has_before) void read("before");
    if (change > 0 && list.scrollHeight - list.scrollTop - list.clientHeight < 180 && thread.has_after) void read("after");
  }

  function recenter() {
    if (request.current || !thread?.items.some(m=>m.id===source.id)) {
      void read("both");
      return;
    }
    setFailed(undefined);
    anchor.current = {id:source.id};
    align();
    scroller.current?.focus({preventScroll:true});
  }

  function edge(side: "before" | "after") {
    const earlier = side === "before";
    const more = earlier ? thread?.has_before : thread?.has_after;
    return <div className="ca-thread-edge">
      {more ? <button type="button" data-testid={"context-"+side} disabled={!!loading}
        onClick={() => void read(side,true)}>
        {loading === side ? "加载中…" : failed === side ? "加载失败，重试" : earlier ? "加载更早的消息" : "加载更新的消息"}
      </button> : <span>{earlier ? "已到最早的归档消息" : "已到最新的归档消息"}</span>}
    </div>;
  }

  function move(by: number) {
    const list = scroller.current!;
    const end = by < 0 ? list.scrollTop < 2 : list.scrollHeight-list.clientHeight-list.scrollTop < 2;
    const more = by < 0 ? thread?.has_before : thread?.has_after;
    if (end && more) void read(by < 0 ? "before":"after", true);
    else list.scrollBy({top:by * list.clientHeight * .75});
    list.focus({preventScroll:true});
  }

  return <dialog className="ca-original" ref={dialog} data-testid="original-thread" aria-label="原消息与上下文"
    onCancel={e=>{e.preventDefault(); close()}}
    onClick={e=>{if (e.target===dialog.current) close()}}>
    <div>
      <header>
        <button type="button" className="ca-back-btn" data-testid="nav-back-btn" onClick={close}
          title={source.label+"  Alt+←"} aria-label={source.label}><ArrowLeft/><span>{source.label}</span></button>
        <h2>{thread?.conversation_title || "原消息"}</h2>
        {thread && <nav aria-label="浏览原文">
          <button type="button" title="查看上文" aria-label="查看上文" onClick={()=>move(-1)}><ArrowUp size={16}/></button>
          <button type="button" title="回到原消息" aria-label="回到原消息" data-testid="context-recenter" onClick={recenter}><Crosshair size={16}/>原消息</button>
          <button type="button" title="查看下文" aria-label="查看下文" onClick={()=>move(1)}><ArrowDown size={16}/></button>
        </nav>}
      </header>
      {failed==="both" ? <button type="button" className="ca-detail-wait ca-btn" onClick={recenter}>原消息加载失败，点击重试</button>
        : !thread ? <p role="status" className="ca-detail-wait">正在定位原消息…</p> :
          <div className="ca-original-scroll" tabIndex={0} ref={scroller} onScroll={trackScroll} data-testid="context-scroll">
            <div>
              {edge("before")}
              {thread.items.map(m=>{
                const saved = bookmarks.has(m.id);
                const original = m.id === source.id;
                return <article key={m.id} data-message-id={m.id} id={"archive-message-"+m.id}
                  className={"ca-message"+(original?" located":"")} aria-current={original?"true":undefined}>
                  {m.msg_type !== "system" && <Portrait conversationId={source.conversation_id} senderUid={m.sender_uid}/>}
                  <div className="ca-msg-body">
                    <div className="ca-meta">
                      <span>{m.sender_name_snapshot || m.sender_uid}</span>
                      <time>{timestamp(m.timestamp_ms)}</time>
                      {original && <strong>原消息</strong>}
                      {saved && <Bookmark size={13} aria-label="已收藏"/>}
                    </div>
                    <div className="whitespace-pre-wrap">{m.content_text || (!m.media.length && "非文字消息")}</div>
                    {!!m.media.length && <div className="ca-attachments">{m.media.map((item,i)=>
                      <MediaThumb key={i} item={item}/>)}</div>}
                  </div>
                  <div className="ca-tools">
                    <button type="button" aria-label="复制消息" title="复制消息" onClick={()=>copy(m)}><Copy size={15}/></button>
                    <button type="button" aria-label={saved?"取消收藏":"收藏消息"} title={saved?"取消收藏":"收藏消息"}
                      onClick={()=>bookmark(m.id)}>{saved?<BookmarkCheck size={16}/>:<Bookmark size={16}/>}</button>
                  </div>
                </article>;
              })}
              {edge("after")}
            </div>
          </div>}
      {notice && <small role="status">{notice}</small>}
    </div>
  </dialog>;
}
