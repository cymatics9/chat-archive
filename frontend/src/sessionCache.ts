/**
 * In-memory session cache for conversation messages, senders, sync health,
 * reports, and media object URLs. Lives for the lifetime of the desktop window
 * so switching conversations and tabs is instantaneous (zero reload) unless
 * new data arrives or a refresh/invalidation is explicitly triggered.
 */

class LruMap<V> {
  private map = new Map<string, V>();
  constructor(
    private readonly maxSize: number,
    private readonly onEvict?: (val: V, key: string) => void
  ) {}

  get(key: string): V | undefined {
    const val = this.map.get(key);
    if (val === undefined) return undefined;
    this.map.delete(key);
    this.map.set(key, val);
    return val;
  }

  set(key: string, val: V): void {
    if (this.map.has(key)) {
      this.map.delete(key);
    }
    this.map.set(key, val);
    while (this.map.size > this.maxSize) {
      const oldestKey = this.map.keys().next().value;
      if (oldestKey === undefined) break;
      const oldestVal = this.map.get(oldestKey);
      this.map.delete(oldestKey);
      if (oldestVal !== undefined && this.onEvict) {
        this.onEvict(oldestVal, oldestKey);
      }
    }
  }

  delete(key: string): void {
    const val = this.map.get(key);
    if (val !== undefined) {
      this.map.delete(key);
      if (this.onEvict) this.onEvict(val, key);
    }
  }

  deleteByPrefix(prefix: string): void {
    for (const k of Array.from(this.map.keys())) {
      if (k.startsWith(prefix)) {
        this.delete(k);
      }
    }
  }

  clear(): void {
    if (this.onEvict) {
      for (const [k, v] of this.map.entries()) {
        this.onEvict(v, k);
      }
    }
    this.map.clear();
  }
}

export interface FingerprintableConversation {
  id: number;
  title?: string;
  message_count?: number;
  last_message_ms?: number;
  coverage_end_ms?: number | null;
  last_success_sync_at?: string | null;
  sync_health?: {
    sync_status?: string;
    gap_count?: number;
    ready_media_count?: number;
    recovered_media_count?: number;
    pending_media_count?: number;
    missing_local_media_count?: number;
    failed_media_count?: number;
  };
}

export interface CachedMessagesPage<M = any> {
  total: number;
  items: M[];
}

const convFingerprints = new Map<number, string>();
const messagesCache = new LruMap<CachedMessagesPage>(80);
const sendersCache = new LruMap<any[]>(120);
const syncHealthCache = new LruMap<any>(120);
const reportCache = new LruMap<any>(36);
const reportMediaCache = new LruMap<any[]>(64);
const personalReportCache = new LruMap<any>(16);
let collectorPanelCache: any = null;
let schedulerPanelCache: any = null;
let dataBackupPanelCache: any = null;
let crossPlatformPanelCache: any = null;
const personReportCache = new LruMap<any>(16);
let aiPanelMetaCache: any = null;
const mediaUrlCache = new LruMap<string>(250, (url) => {
  try {
    URL.revokeObjectURL(url);
  } catch {
    // ignore revoke errors
  }
});

export function buildConvFingerprint(c: FingerprintableConversation): string {
  const sh = c.sync_health;
  return [
    c.message_count ?? 0,
    c.last_message_ms ?? 0,
    c.coverage_end_ms ?? 0,
    c.last_success_sync_at ?? "",
    c.title ?? "",
    sh?.sync_status ?? "",
    sh?.gap_count ?? 0,
    sh?.ready_media_count ?? 0,
    sh?.recovered_media_count ?? 0,
    sh?.pending_media_count ?? 0,
    sh?.missing_local_media_count ?? 0,
    sh?.failed_media_count ?? 0,
  ].join("|");
}

/**
 * Reconcile fresh /conversations list against previous fingerprints.
 * Only conversations whose counts/timestamps/media/title actually changed are evicted;
 * untouched conversations remain hot in memory.
 */
export function syncConversationsCache(convs: FingerprintableConversation[]): {
  changedIds: number[];
  anyChanged: boolean;
} {
  const nextIds = new Set<number>();
  const changedIds: number[] = [];
  let anyChanged = false;

  for (const c of convs) {
    nextIds.add(c.id);
    const fp = buildConvFingerprint(c);
    const prev = convFingerprints.get(c.id);
    if (prev !== undefined && prev !== fp) {
      changedIds.push(c.id);
      invalidateConversationCache(c.id, false);
      anyChanged = true;
    } else if (prev === undefined && convFingerprints.size > 0) {
      anyChanged = true;
    }
    convFingerprints.set(c.id, fp);
  }

  for (const oldId of Array.from(convFingerprints.keys())) {
    if (!nextIds.has(oldId)) {
      convFingerprints.delete(oldId);
      invalidateConversationCache(oldId, false);
      anyChanged = true;
    }
  }

  if (anyChanged) {
    personalReportCache.clear();
  }
  return { changedIds, anyChanged };
}

export function invalidateConversationCache(cid?: number, clearPersonal = true): void {
  if (cid === undefined) {
    messagesCache.clear();
    sendersCache.clear();
    syncHealthCache.clear();
    reportCache.clear();
    reportMediaCache.clear();
  } else {
    const prefix = `${cid}::`;
    messagesCache.deleteByPrefix(prefix);
    sendersCache.delete(String(cid));
    syncHealthCache.delete(String(cid));
    reportCache.deleteByPrefix(prefix);
    reportMediaCache.delete(String(cid));
  }
  if (clearPersonal) {
    personalReportCache.clear();
  }
}

export function invalidateReportCaches(): void {
  reportCache.clear();
  personalReportCache.clear();
}

export function clearAllSessionCache(): void {
  convFingerprints.clear();
  messagesCache.clear();
  sendersCache.clear();
  syncHealthCache.clear();
  reportCache.clear();
  reportMediaCache.clear();
  personalReportCache.clear();
  collectorPanelCache = null;
  schedulerPanelCache = null;
  dataBackupPanelCache = null;
  crossPlatformPanelCache = null;
  personReportCache.clear();
  aiPanelMetaCache = null;
  mediaUrlCache.clear();
}

export function getCachedCrossPlatformState<T = any>(): T | null {
  return crossPlatformPanelCache as T | null;
}

export function setCachedCrossPlatformState<T = any>(state: T | null): void {
  crossPlatformPanelCache = state;
}

export function getCachedPersonReport<R = any>(personId: number, suffix: string): R | undefined {
  return personReportCache.get(`${personId}::${suffix}`) as R | undefined;
}

export function setCachedPersonReport<R = any>(personId: number, suffix: string, data: R): void {
  personReportCache.set(`${personId}::${suffix}`, data);
}

export function invalidatePersonCaches(): void {
  crossPlatformPanelCache = null;
  personReportCache.clear();
  aiPanelMetaCache = null;
}

export function getCachedAiMeta<T = any>(): T | null {
  return aiPanelMetaCache as T | null;
}

export function setCachedAiMeta<T = any>(state: T | null): void {
  aiPanelMetaCache = state;
}

export function getCachedCollectorState<T = any>(): T | null {
  return collectorPanelCache as T | null;
}

export function setCachedCollectorState<T = any>(state: T | null): void {
  collectorPanelCache = state;
}

export function getCachedSchedulerState<T = any>(): T | null {
  return schedulerPanelCache as T | null;
}

export function setCachedSchedulerState<T = any>(state: T | null): void {
  schedulerPanelCache = state;
}

export function getCachedDataBackupState<T = any>(): T | null {
  return dataBackupPanelCache as T | null;
}

export function setCachedDataBackupState<T = any>(state: T | null): void {
  dataBackupPanelCache = state;
}

export function getCachedMessages<M = any>(cid: number, queryString: string): CachedMessagesPage<M> | undefined {
  return messagesCache.get(`${cid}::${queryString}`) as CachedMessagesPage<M> | undefined;
}

export function setCachedMessages<M = any>(cid: number, queryString: string, page: CachedMessagesPage<M>): void {
  messagesCache.set(`${cid}::${queryString}`, page);
}

export function getCachedSenders<S = any>(cid: number): S[] | undefined {
  return sendersCache.get(String(cid)) as S[] | undefined;
}

export function setCachedSenders<S = any>(cid: number, items: S[]): void {
  sendersCache.set(String(cid), items);
}

export function getCachedSyncHealth<H = any>(cid: number): H | undefined {
  return syncHealthCache.get(String(cid)) as H | undefined;
}

export function setCachedSyncHealth<H = any>(cid: number, detail: H): void {
  syncHealthCache.set(String(cid), detail);
}

export function getCachedReport<R = any>(
  cid: number,
  rangeQs: string,
  mergeVariants: boolean,
  variantRev: number
): R | undefined {
  return reportCache.get(`${cid}::${rangeQs}::${mergeVariants ? 1 : 0}::${variantRev}`) as R | undefined;
}

export function setCachedReport<R = any>(
  cid: number,
  rangeQs: string,
  mergeVariants: boolean,
  variantRev: number,
  data: R
): void {
  reportCache.set(`${cid}::${rangeQs}::${mergeVariants ? 1 : 0}::${variantRev}`, data);
}

export function getCachedReportMedia<M = any>(cid: number): M[] | undefined {
  return reportMediaCache.get(String(cid)) as M[] | undefined;
}

export function setCachedReportMedia<M = any>(cid: number, items: M[]): void {
  reportMediaCache.set(String(cid), items);
}

export function getCachedPersonalReport<R = any>(qs: string, variantRev: number): R | undefined {
  return personalReportCache.get(`${qs}::${variantRev}`) as R | undefined;
}

export function setCachedPersonalReport<R = any>(qs: string, variantRev: number, data: R): void {
  personalReportCache.set(`${qs}::${variantRev}`, data);
}

export function getCachedMediaUrl(relPath: string): string | undefined {
  return mediaUrlCache.get(relPath);
}

export function setCachedMediaUrl(relPath: string, objectUrl: string): void {
  mediaUrlCache.set(relPath, objectUrl);
}
