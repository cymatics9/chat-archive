import { useEffect, useRef, useState, type SVGProps } from "react";
import { UserRound, UsersRound } from "lucide-react";
import { apiFetch } from "../api";

type Source = { conversationId?: number; senderUid?: string; sessionKey?: string };
type Entry = { image: string | null; expires: number };
const cache = new Map<string, Entry>();
const pending = new Map<string, Set<(image: string | null) => void>>();
const queue = new Set<string>();
let running = 0;

function drain() {
  while (running < 4 && queue.size) {
    const key = queue.values().next().value!;
    queue.delete(key);
    const listeners = pending.get(key)!;
    if (!listeners.size) {
      pending.delete(key);
      continue;
    }
    running++;
    apiFetch<{ image: string | null }>("/avatars/resolve", { method: "POST", body: key })
      .then(res => res.image)
      .catch(() => null)
      .then(image => {
        if (pending.get(key) !== listeners) return;
        cache.set(key, { image, expires: Date.now() + (image ? 900000 : 30000) });
        if (cache.size > 256) cache.delete(cache.keys().next().value!);
        for (const callback of listeners) callback(image);
      })
      .finally(() => {
        if (pending.get(key) === listeners) pending.delete(key);
        running--;
        drain();
      });
  }
}

export function clearPortraitCache() {
  cache.clear();
  pending.clear();
  queue.clear();
}

// Only visible rows subscribe. Repeated authors and graph nodes share a single request.
function usePortrait<T extends Element>({ conversationId, senderUid, sessionKey }: Source) {
  const element = useRef<T>(null);
  const key = conversationId || sessionKey
    ? JSON.stringify({ conversation_id: conversationId, sender_uid: senderUid, session_key: sessionKey })
    : "";
  const [loaded, setLoaded] = useState<{ key: string; image: string | null } | undefined>(() => {
    if (!key) return undefined;
    const entry = cache.get(key);
    return entry && entry.expires > Date.now() ? { key, image: entry.image } : undefined;
  });
  useEffect(() => {
    if (!element.current || !key) return;
    const hit = cache.get(key);
    if (hit && hit.expires > Date.now()) {
      setLoaded({ key, image: hit.image });
      return;
    }
    let live = true;
    const update = (image: string | null) => { if (live) setLoaded({ key, image }); };
    const observer = new IntersectionObserver(entries => {
      if (!live || !entries.some(entry => entry.isIntersecting)) return;
      observer.disconnect();
      const entry = cache.get(key);
      if (entry && entry.expires > Date.now()) return update(entry.image);
      if (!pending.has(key)) {
        pending.set(key, new Set());
        queue.add(key);
      }
      pending.get(key)!.add(update);
      drain();
    }, { rootMargin: "90px" });
    observer.observe(element.current);
    return () => { live = false; observer.disconnect(); pending.get(key)?.delete(update); };
  }, [key]);
  return { element, image: loaded?.key === key ? loaded.image : null };
}

export function Portrait({group = false, size = 38, ...source}: Source & {group?: boolean; size?: number}) {
  const {element, image} = usePortrait<HTMLSpanElement>(source);
  const Icon = group ? UsersRound : UserRound;
  return <span ref={element} className="ca-portrait" aria-hidden="true" style={{width:size, height:size, borderRadius:group ? "30%" : "50%"}}>
    {image ? <img src={image} data-avatar="real" alt="" draggable={false} width={size} height={size}/>
           : <Icon size={Math.round(size*.52)} strokeWidth={1.65}/>}
  </span>;
}

export function GraphPortrait({conversationId, senderUid, ...props}: Source & SVGProps<SVGImageElement>) {
  const {element, image} = usePortrait<SVGImageElement>({conversationId, senderUid});
  return <image {...props} ref={element} href={image || undefined} data-avatar={image ? "real" : undefined} preserveAspectRatio="xMidYMid slice"/>;
}
