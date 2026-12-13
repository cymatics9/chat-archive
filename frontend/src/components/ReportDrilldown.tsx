import { ChartPaint } from "./AppearancePanel";
import { ChoiceMenu } from "./ChoiceMenu";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { ArrowUpRight, Maximize2, Plus, Search, Sparkles, X } from "lucide-react";
import { apiFetch } from "../api";
import { IconActionButton } from "./UiPrimitives";
import { Portrait } from "./Portrait";
import "./report-detail.css";

export interface JumpContext { label: string }

export type Jump = (hit: { id: number; conversation_id: number }, ctx?: JumpContext) => void;
export type Range = { year?: number | null; start_date?: string | null; end_date?: string | null };
export function dates(r: Range) {
  return r.year ? {year:r.year} : {start_date:r.start_date, end_date:r.end_date};
}
export function stamp(ts: number) {
  return ts > 0 ? new Date(ts + 8 * 3600000).toISOString().slice(0,16).replace("T"," ") : "时间未知";
}

export function Sheet({title, subtitle, children, close}: {
  title:string; subtitle?:string; children:ReactNode; close:()=>void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const el = dialog.current!;
    el.showModal();
    return () => el.close();
  }, []);
  return <dialog ref={dialog} data-testid="report-detail" className="ca-drill" aria-label={title}
    onKeyDownCapture={e => {if(e.key==="Escape"){e.preventDefault();e.stopPropagation();close()}}}
    onCancel={e => {e.preventDefault(); close();}}
    onClick={e => {if(e.target===dialog.current) close();}}>
    <div>
      <header><div><h3>{title}</h3>{subtitle && <small>{subtitle}</small>}</div>
        <button type="button" data-testid="detail-close" title="关闭" aria-label="关闭" className="grid size-8 shrink-0 place-items-center rounded-lg" onClick={close}><X size={18}/></button>
      </header>
      {children}
    </div>
  </dialog>;
}

// Tie results (including later pages) to the exact slice that requested them.
export function usePage<T>(path: string, params: object, rev = 0) {
  const key = JSON.stringify(params);
  const [page, setPage] = useState({key, offset:0});
  const offset = page.key === key ? page.offset : 0;
  const [result,setResult] = useState<{key:string;offset:number;rev:number;data:T}>();
  const [error,setError] = useState("");
  const [retry,setRetry] = useState(0);
  useEffect(() => {
    const ctrl = new AbortController();
    setPage(p=>p.key===key?p:{key,offset:0});
    setError("");
    apiFetch<T>(path, {method:"POST",body:JSON.stringify({...JSON.parse(key),offset}), signal:ctrl.signal})
      .then(data => { if (!ctrl.signal.aborted) setResult({key,offset,rev,data}); })
      .catch((err) => {
        if (!ctrl.signal.aborted) {
          const msg = err instanceof Error ? err.message : String(err || "");
          setError(msg ? `加载失败（${msg.slice(0, 80)}）` : "加载失败");
        }
      });
    return ()=>ctrl.abort();
  }, [path,key,offset,retry,rev]);
  const data = result?.key === key && result.offset===offset && result.rev===rev ? result.data : undefined;
  const status = error ? <button className="ca-btn" onClick={()=>setRetry(i=>i+1)}>{error}，重试</button>
    : !data ? <p role="status" className="ca-detail-wait">正在整理…</p> : null;
  const pager = (total:number) => total>40 && <footer className="ca-pager">
    <button disabled={!offset} onClick={()=>setPage({key,offset:offset-40})}>上一页</button>
    <span>{offset+1}–{Math.min(total,offset+40)} / {total}</span>
    <button disabled={offset+40>=total} onClick={()=>setPage({key,offset:offset+40})}>下一页</button>
  </footer>;
  return {data,status,pager,offset,previous: result?.data};
}

type Filter = Range & { conversation_ids?: number[]; platform?:string; scope?:"all"|"self" };
type Person = {sender_uid:string; account_id:number; name:string; conversation_id:number; count:number; messages:number;platform:string};
type VariantStat = {word:string;count:number};
type Usage = {count:number; messages:number; matched:number; merged?:boolean; variants?:VariantStat[]; senders:Person[]; items:Array<{
  id:number;timestamp_ms:number;conversation_id:number;conversation:string;name:string;pieces:string[];count:number;
}>};
type Ranking = {word:string;count:number;variants?:VariantStat[]}[];

function WordDetails({word, filter, mergeVariants, onJump, onVariantsChanged, close}: {
  word:string;
  filter:Filter;
  mergeVariants: boolean;
  onJump: (item: { id: number; conversation_id: number }) => void;
  onVariantsChanged: () => void;
  close:()=>void;
}) {
  const [selectedKey,setSelectedKey] = useState<{ account_id: number; sender_uid: string } | undefined>();
  const [activeVariant, setActiveVariant] = useState<string>("");
  const [ruleRev, setRuleRev] = useState(0);
  const [adding, setAdding] = useState(false);
  const [addInput, setAddInput] = useState("");
  const [ruleBusy, setRuleBusy] = useState(false);
  const [ruleErr, setRuleErr] = useState("");

  const {data,status,pager,offset,previous}=usePage<Usage>("/reports/word-usage",{
    ...filter,
    word,
    merge_variants: mergeVariants,
    variant: mergeVariants && activeVariant ? activeVariant : undefined,
    sender_uid:selectedKey?.sender_uid,
    account_id:selectedKey?.account_id,
  }, ruleRev);

  async function handleMergeVariant(e: React.FormEvent) {
    e.preventDefault();
    const next = addInput.trim();
    if (!next || ruleBusy) return;
    setRuleBusy(true);
    setRuleErr("");
    try {
      const existing = (totals?.variants || []).map(v => v.word);
      const variants = Array.from(new Set([word, ...existing, next]));
      await apiFetch("/reports/word-variants/merge", {
        method: "POST",
        body: JSON.stringify({ canonical: word, variants }),
      });
      setAddInput("");
      setAdding(false);
      setActiveVariant("");
      setRuleRev(r => r + 1);
      onVariantsChanged();
    } catch (err) {
      setRuleErr(String(err));
    } finally {
      setRuleBusy(false);
    }
  }

  async function handleSplitVariant(vWord: string) {
    if (ruleBusy) return;
    setRuleBusy(true);
    setRuleErr("");
    try {
      await apiFetch("/reports/word-variants/split", {
        method: "POST",
        body: JSON.stringify({ variant: vWord }),
      });
      if (activeVariant === vWord) setActiveVariant("");
      setRuleRev(r => r + 1);
      onVariantsChanged();
    } catch (err) {
      setRuleErr(String(err));
    } finally {
      setRuleBusy(false);
    }
  }

  // Keep the left list and its scroll position while the filtered page is loading.
  const totals = data || previous;
  const variants = totals?.variants || [];
  const person = selectedKey
    ? totals?.senders.find(p => p.account_id === selectedKey.account_id && p.sender_uid === selectedKey.sender_uid)
    : undefined;
  const subtitle = person ? person.name+" · "+person.count+" 次 · "+person.messages+" 条消息"
    : totals ? totals.count+" 次 · "+totals.messages+" 条消息 · "+totals.senders.length+" 人" + (mergeVariants && variants.length > 1 ? ` · 含 ${variants.length} 种写法` : "") : "正文词频";
  return <Sheet title={"“"+word+"”"} subtitle={subtitle} close={close}>
    {mergeVariants && totals && (
      <div className="ca-variant-bar" data-testid="word-variant-bar">
        {variants.length > 1 && (
          <>
            <button type="button" className="ca-var-chip" aria-pressed={!activeVariant}
              onClick={() => setActiveVariant("")}>
              全部写法 <small>{variants.reduce((s, v) => s + v.count, 0)}</small>
            </button>
            {variants.map(v => (
              <span key={v.word} className="ca-var-chip" data-testid="word-variant-chip"
                aria-pressed={activeVariant === v.word}>
                <button type="button" onClick={() => setActiveVariant(activeVariant === v.word ? "" : v.word)}>
                  {v.word} <small>{v.count}</small>
                </button>
                <button type="button" className="ca-var-split" data-testid={`split-variant-${v.word}`}
                  title={`从该组拆出「${v.word}」`} aria-label={`拆出 ${v.word}`}
                  disabled={ruleBusy} onClick={() => handleSplitVariant(v.word)}>
                  <X size={12}/>
                </button>
              </span>
            ))}
          </>
        )}
        {adding ? (
          <form className="ca-var-add-form" onSubmit={handleMergeVariant}>
            <input autoFocus data-testid="add-variant-input" placeholder="输入同义词或表情"
              value={addInput} onChange={e => setAddInput(e.target.value)}
              onKeyDown={e => { if (e.key === "Escape") { e.stopPropagation(); setAdding(false); } }}/>
            <button type="submit" className="ca-var-chip" disabled={ruleBusy || !addInput.trim()}>合并</button>
            <button type="button" className="ca-var-chip" onClick={() => setAdding(false)}>取消</button>
          </form>
        ) : (
          <button type="button" className="ca-var-chip" data-testid="add-variant-btn"
            title="把谐音词、缩写或表情合并到当前热词" onClick={() => setAdding(true)}>
            <Plus size={12}/> 合并词
          </button>
        )}
        {ruleErr && <small className="text-[var(--text-danger)]">{ruleErr}</small>}
      </div>
    )}
    {!totals && status}
    {totals && (totals.count===0 ? <p className="ca-detail-wait">没有匹配的正文分词</p> :
      <div className="ca-word-grid">
        <aside aria-label="按发言人查看">
          <button aria-pressed={!selectedKey} onClick={()=>setSelectedKey(undefined)}>全部发言人<span>{totals.count} 次</span></button>
          {totals.senders.map(p=><button key={JSON.stringify([p.account_id,p.sender_uid])}
            data-testid="word-sender" aria-pressed={selectedKey?.account_id===p.account_id&&selectedKey.sender_uid===p.sender_uid}
            onClick={()=>setSelectedKey({account_id:p.account_id,sender_uid:p.sender_uid})}>
            <Portrait conversationId={p.conversation_id} senderUid={p.sender_uid} size={30}/>
            <strong title={p.name}>{p.name}<small>{p.platform==="qq"?"QQ":"微信"} · {p.messages} 条</small></strong>
            <span>{p.count} 次</span>
          </button>)}
        </aside>
        <section key={JSON.stringify([offset,selectedKey?.account_id,selectedKey?.sender_uid,activeVariant,ruleRev])}>
          {status}
          {data && <div className="ca-records">{data.items.map(item=><button key={item.id}
            data-testid="word-example" data-message-id={item.id} title="查看原文与上下文" onClick={()=>onJump(item)}>
            <small>{item.name} · {filter.conversation_ids?.length===1?"":item.conversation+" · "}{stamp(item.timestamp_ms)} · {item.count} 次 <ArrowUpRight size={14}/></small>
            <div>{item.pieces.map((t,i)=>
              i%2 ? <mark key={i}>{t}</mark> : t)}</div>
          </button>)}</div>}
          {data && pager(data.matched)}
        </section>
      </div>)}
  </Sheet>;
}

export function WordBars({words,filter,jump,mergeVariants=true,onToggleMergeVariants,onVariantsUpdated}:{
  words:Ranking;
  filter:Filter;
  jump:Jump;
  mergeVariants?: boolean;
  onToggleMergeVariants?: (next: boolean) => void;
  onVariantsUpdated?: () => void;
}) {
  const [limit,setLimit] = useState(20);
  const [expanded,setExpanded] = useState(false);
  const [word,setWord] = useState("");
  const [search,setSearch] = useState(false);
  const [query,setQuery] = useState("");
  const [aiAvailable, setAiAvailable] = useState(false);
  const [aiOpen, setAiOpen] = useState(false);
  const [aiBusy, setAiBusy] = useState(false);
  const [aiErr, setAiErr] = useState("");
  const [aiConfirm, setAiConfirm] = useState<{ confirm_token: string; word_count: number; preview_words: string[]; model: string } | null>(null);
  const [aiGroups, setAiGroups] = useState<Array<{ canonical: string; variants: string[]; reason?: string; checked: boolean }>>([]);
  const list = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let alive = true;
    apiFetch<{ ai_available?: boolean }>("/reports/word-variants")
      .then(res => { if (alive) setAiAvailable(Boolean(res.ai_available)); })
      .catch(() => {});
    return () => { alive = false; };
  }, []);

  const openWord = setWord;

  async function requestAiSuggestions(confirmToken?: string) {
    setAiBusy(true);
    setAiErr("");
    try {
      const res = await apiFetch<{
        needs_confirmation?: boolean;
        confirm_token?: string;
        word_count?: number;
        preview_words?: string[];
        model?: string;
        suggestions?: Array<{ canonical: string; variants: string[]; reason?: string }>;
      }>("/reports/word-variants/ai-suggest", {
        method: "POST",
        body: JSON.stringify({
          words: words.map(w => w.word),
          confirm_token: confirmToken || null,
        }),
      });
      if (res.needs_confirmation && res.confirm_token) {
        setAiConfirm({
          confirm_token: res.confirm_token,
          word_count: res.word_count || words.length,
          preview_words: res.preview_words || [],
          model: res.model || "",
        });
        setAiGroups([]);
      } else {
        setAiConfirm(null);
        setAiGroups((res.suggestions || []).map(g => ({ ...g, checked: true })));
      }
    } catch (err) {
      setAiErr(String(err));
    } finally {
      setAiBusy(false);
    }
  }

  async function applyAiSuggestions() {
    const picked = aiGroups.filter(g => g.checked).map(({ canonical, variants }) => ({ canonical, variants }));
    if (!picked.length) { setAiOpen(false); return; }
    setAiBusy(true);
    setAiErr("");
    try {
      await apiFetch("/reports/word-variants/apply", {
        method: "POST",
        body: JSON.stringify({ groups: picked }),
      });
      setAiOpen(false);
      onVariantsUpdated?.();
    } catch (err) {
      setAiErr(String(err));
    } finally {
      setAiBusy(false);
    }
  }

  function bar(entry:Ranking[number],i:number){
    const varTitle = entry.variants && entry.variants.length > 1
      ? `（合并：${entry.variants.map(v => `${v.word} ${v.count}`).join(" / ")}）`
      : "";
    return <button key={entry.word} data-testid="word-bar" type="button"
      title={entry.word + varTitle + " · 查看使用者和原文"} onClick={()=>openWord(entry.word)}>
      <small>{i+1}</small>
      <span>
        {entry.word}
        {entry.variants && entry.variants.length > 1 && <em className="ca-word-var-tag">等{entry.variants.length}种</em>}
      </span>
      <i><b style={{width:100*entry.count/words[0].count+"%"}}/></i>
      <strong>{entry.count}</strong>
    </button>;
  }
  return <section className="ca-section ca-word-bars">
    <header>
      {search ? <form onSubmit={e=>{e.preventDefault(); if(query.trim()) openWord(query.trim());}}>
        <input autoFocus aria-label="查正文分词" placeholder="查词、谐音或表情" maxLength={100}
          value={query} onKeyDown={e=>{if(e.key==="Escape")setSearch(false)}} onChange={e=>setQuery(e.target.value)}/>
        <IconActionButton type="submit" label="查看词频"><Search size={16}/></IconActionButton>
      </form> : <><h3 title="只统计发言正文，自动发现高频新词与表情，排除分享标题、系统提示与 @ 称呼">高频词 <ChartPaint chart="words"/></h3>
        <ChoiceMenu value={limit} label="高频词排行数量" onValueChange={v =>{setLimit(Number(v));list.current?.scrollTo(0,0)}}
          items={[20,50,100].map(n=>({value:n,label:"前 "+n}))}
        />
        {onToggleMergeVariants && (
          <button
            type="button"
            data-testid="word-merge-toggle"
            aria-pressed={mergeVariants}
            title="自动合并谐音、缩写、常见梗通假与表情变体（如 寄吧 / 坤吧 / 困吧 / jb / 🐔8️⃣）"
            className="ca-word-merge-btn"
            onClick={() => onToggleMergeVariants(!mergeVariants)}
          >
            合并变体
          </button>
        )}
      </>}
      <div className="ca-word-actions">
        {!search && aiAvailable && mergeVariants && words.length > 1 && (
          <IconActionButton data-testid="word-ai-cluster" label="AI 归类本群同义词（仅发词表）"
            onClick={() => { setAiOpen(true); setAiConfirm(null); setAiGroups([]); requestAiSuggestions(); }}>
            <Sparkles size={15}/>
          </IconActionButton>
        )}
        <IconActionButton data-testid="word-search" label={search?"收起":"查正文分词"} onClick={()=>setSearch(!search)}>
          {search?<X size={16}/>:<Search size={16}/>}
        </IconActionButton>
        {!search && words.length>0 && <IconActionButton data-testid="word-expand" label="展开完整排行"
          onClick={()=>setExpanded(true)}><Maximize2 size={15}/></IconActionButton>}
      </div>
    </header>
    <div className="ca-word-list" ref={list}>
      {words.slice(0,limit).map(bar)}
      {!words.length && <small>暂无可统计的发言</small>}
    </div>
    {expanded && <Sheet title="高频词排行" subtitle={"前 "+words.length+" 个词 · 仅统计发言正文" + (mergeVariants ? " · 已合并同义变体" : "")}
      close={()=>setExpanded(false)}>
      <div className="ca-word-list ca-words-all" data-testid="word-full-list">{words.map(bar)}</div>
    </Sheet>}
    {aiOpen && <Sheet title="AI 归类本群同义词" subtitle="仅发送高频词表，不发送任何聊天原文" close={()=>setAiOpen(false)}>
      {aiErr && <p className="text-xs text-[var(--text-danger)]">{aiErr}</p>}
      {aiBusy && <p role="status" className="ca-detail-wait">正在整理同义分组…</p>}
      {!aiBusy && aiConfirm && (
        <div className="space-y-3 text-xs text-[var(--text-secondary)]">
          <p>将把当前前 <strong>{aiConfirm.word_count}</strong> 个高频词发送给云端模型（{aiConfirm.model || "已配置模型"}）识别本群专属谐音与梗通假，不包含任何聊天消息正文。</p>
          <div className="rounded-lg bg-[var(--soft)] p-2.5 text-[12px] text-[var(--ink)]">
            {aiConfirm.preview_words.join("、")}{aiConfirm.word_count > aiConfirm.preview_words.length ? " …" : ""}
          </div>
          <div className="flex justify-end gap-2">
            <button type="button" className="ca-btn px-3 py-1.5" onClick={()=>setAiOpen(false)}>取消</button>
            <button type="button" className="ca-btn-primary px-3 py-1.5" onClick={()=>requestAiSuggestions(aiConfirm.confirm_token)}>确认发送</button>
          </div>
        </div>
      )}
      {!aiBusy && !aiConfirm && (
        <div className="space-y-3">
          {!aiGroups.length ? (
            <p className="ca-detail-wait">当前词表没有发现需要新增合并的同义分组</p>
          ) : (
            <>
              <div className="ca-ai-group-list">
                {aiGroups.map((g, idx) => (
                  <label key={g.canonical + idx} className="ca-ai-group-item">
                    <input type="checkbox" checked={g.checked} onChange={e => {
                      const checked = e.target.checked;
                      setAiGroups(prev => prev.map((it, i) => i === idx ? { ...it, checked } : it));
                    }}/>
                    <div className="min-w-0">
                      <div className="font-semibold text-[var(--ink)]">{g.canonical} ← {g.variants.join(" / ")}</div>
                      {g.reason && <small>{g.reason}</small>}
                    </div>
                  </label>
                ))}
              </div>
              <div className="flex justify-end gap-2 text-xs">
                <button type="button" className="ca-btn px-3 py-1.5" onClick={()=>setAiOpen(false)}>取消</button>
                <button type="button" className="ca-btn-primary px-3 py-1.5" onClick={applyAiSuggestions}>应用所选</button>
              </div>
            </>
          )}
        </div>
      )}
    </Sheet>}
    {word && <WordDetails
      key={JSON.stringify([word,filter,mergeVariants])}
      word={word}
      filter={filter}
      mergeVariants={mergeVariants}
      onVariantsChanged={() => onVariantsUpdated?.()}
      close={()=>setWord("")}
      onJump={item => jump(item, {label: `返回“${word}”明细`})}
    />}
  </section>;
}
