import { useEffect, useRef, useState } from "react";
import { AlertCircle, Clock, FileText, ImageOff } from "lucide-react";
import { fetchMediaObjectUrl } from "../api";
import { getCachedMediaUrl, setCachedMediaUrl } from "../sessionCache";

export interface MediaItem {
  asset_id: number;
  media_type: string;
  local_path: string | null;
  download_status: string;
  display_status?: string;
  retry_count?: number;
  last_error: string | null;
  file_size?: number;
  source_url_or_path?: string | null;
}

const LOCAL_MISSING_CODES = new Set([
  "QQ_LOCAL_MEDIA_NOT_CACHED",
  "WECHAT_LOCAL_MEDIA_MISSING",
  "MEDIA_SOURCE_MISSING",
  "MEDIA_MISSING",
  "QQ_NT_DATA_DIR_UNAVAILABLE",
]);

function fmtBytes(sz?: number): string {
  if (!sz || sz <= 0) return "";
  if (sz < 1024) return `${sz} B`;
  if (sz < 1024 * 1024) return `${(sz / 1024).toFixed(1)} KB`;
  return `${(sz / (1024 * 1024)).toFixed(2)} MB`;
}

function failureLabel(item: MediaItem): string {
  const ds =
    item.display_status ||
    (item.last_error && LOCAL_MISSING_CODES.has(item.last_error) ? "missing_local" : item.download_status);
  if (ds === "pending") return "附件待重试";
  if (item.last_error === "QQ_LOCAL_MEDIA_NOT_CACHED") {
    return "QQ 本地未缓存";
  }
  if (item.last_error === "QQ_NT_DATA_DIR_UNAVAILABLE") {
    return "QQ 数据目录未就绪";
  }
  if (ds === "missing_local" || (item.last_error && LOCAL_MISSING_CODES.has(item.last_error))) {
    return "附件未在本机找到";
  }
  return "附件加载失败";
}

export function MediaThumb({ item }: { item: MediaItem }) {
  const [url, setUrl] = useState<string | null>(() =>
    item.download_status === "ready" && item.local_path ? getCachedMediaUrl(item.local_path) ?? null : null
  );
  const [err, setErr] = useState<string | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    setErr(null);

    if (item.download_status === "ready" && item.local_path) {
      const cached = getCachedMediaUrl(item.local_path);
      if (cached) {
        setUrl(cached);
        return () => controller.abort();
      }
      setUrl(null);
      const relPath = item.local_path;
      fetchMediaObjectUrl(relPath, controller.signal)
        .then((u) => {
          const existing = getCachedMediaUrl(relPath);
          if (existing) {
            URL.revokeObjectURL(u);
            if (!controller.signal.aborted) setUrl(existing);
            return;
          }
          setCachedMediaUrl(relPath, u);
          if (!controller.signal.aborted) setUrl(u);
        })
        .catch((e) => {
          if (!controller.signal.aborted) setErr(String(e));
        });
    } else {
      setUrl(null);
    }
    return () => {
      controller.abort();
    };
  }, [item.asset_id, item.download_status, item.local_path]);

  if (item.download_status !== "ready" || !item.local_path) {
    const isPending = item.display_status === "pending" || item.download_status === "pending";
    const isMissingLocal =
      item.display_status === "missing_local" ||
      Boolean(item.last_error && LOCAL_MISSING_CODES.has(item.last_error));
    return (
      <span
        data-testid={`media-status-${item.display_status || item.download_status}`}
        className={`inline-flex items-center gap-1.5 text-[11px] ${
          isPending || isMissingLocal ? "text-[var(--text-muted)]" : "text-[var(--text-danger)]"
        }`}
        title={item.last_error || item.download_status}
      >
        {isPending ? (
          <Clock className="h-3.5 w-3.5 shrink-0 text-[var(--dot-warn)]" strokeWidth={1.75} />
        ) : isMissingLocal ? (
          <ImageOff className="h-3.5 w-3.5 shrink-0 text-[var(--text-muted)]" strokeWidth={1.75} />
        ) : (
          <AlertCircle className="h-3.5 w-3.5 shrink-0 text-[var(--dot-danger)]" strokeWidth={1.75} />
        )}
        <span>{failureLabel(item)}</span>
      </span>
    );
  }

  if (err) {
    return <span className="text-xs text-[var(--text-danger)]">媒体加载失败</span>;
  }
  if (!url) {
    return <span className="text-xs text-[var(--text-muted)]">加载媒体中...</span>;
  }

  const mtype = (item.media_type || "").toLowerCase();
  const fname = item.local_path.split(/[\\/]/).pop() || "attachment";
  const sourceName = (item.source_url_or_path || "").split(/[?#]/)[0].split(/[\\/]/).pop();
  const displayName = sourceName && !/^[0-9a-f]{32,}(\.|$)/i.test(sourceName)
    ? sourceName : "附件" + (fname.match(/\.[a-z0-9]{1,8}$/i)?.[0] || "");
  const isRecovered = item.display_status === "recovered" || (item.retry_count ?? 0) > 0;

  const recoveredNote = isRecovered ? (
    <span className="inline-flex items-center gap-1 text-[10px] text-[var(--text-muted)]">
      <span className="h-1.5 w-1.5 rounded-full bg-[var(--dot-ok)]" />
      已恢复
    </span>
  ) : null;

  if (mtype === "video") {
    return (
      <div className="inline-flex flex-col items-start gap-1">
        <video
          src={url}
          controls
          preload="metadata"
          className="max-h-64 max-w-sm rounded-xl bg-black"
        />
        {recoveredNote}
      </div>
    );
  }

  if (mtype === "voice") {
    return (
      <div className="inline-flex items-center gap-2 rounded-xl bg-[var(--surface-subtle)] px-3 py-1.5">
        <audio src={url} controls preload="metadata" className="h-8 max-w-xs" />
        <a
          href={url}
          download={fname}
          className="text-xs font-medium text-[var(--text-primary)] underline-offset-2 hover:underline"
        >
          下载语音
        </a>
        {recoveredNote}
      </div>
    );
  }

  if (mtype === "file") {
    return (
      <div className="inline-flex items-center gap-2">
        <a
          href={url}
          download={fname}
          className="inline-flex items-center gap-2 rounded-xl bg-[var(--surface-subtle)] px-3 py-2 text-xs text-[var(--text-primary)] transition-colors hover:bg-[var(--surface-hover)]"
        >
          <FileText size={18} />
          <span className="max-w-[220px] truncate text-[var(--text-secondary)]" title={displayName}>{displayName}</span>
          {item.file_size ? <span className="text-[var(--text-muted)]">({fmtBytes(item.file_size)})</span> : null}
        </a>
        {recoveredNote}
      </div>
    );
  }

  return (
    <>
      <div className="inline-flex flex-col items-start gap-1">
        <button type="button" aria-label="放大图片" onClick={() => dialog.current?.showModal()}>
        <img
          src={url}
          alt={item.media_type}
          title="点击查看大图"
          className="max-h-56 max-w-xs cursor-zoom-in rounded-xl bg-[var(--surface-subtle)] object-contain transition-transform duration-150 hover:scale-[1.01]"
        />
        </button>
        {recoveredNote}
      </div>
      <dialog ref={dialog} className="ca-picture" aria-label="图片预览" onClick={event => {
        event.stopPropagation();
        dialog.current?.close();
      }}>
        <img src={url} alt="图片预览" className="max-h-[90vh] max-w-[90vw] rounded-xl shadow-2xl" />
      </dialog>
    </>
  );
}
