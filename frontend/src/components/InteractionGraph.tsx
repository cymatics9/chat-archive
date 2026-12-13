import { useTheme } from "../theme";
import { ChartPaint } from "./AppearancePanel";
import { drawerPeriod, type OpenMessages } from "./ReportMoments";
import { ChoiceMenu } from "./ChoiceMenu";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useReducedMotion } from "motion/react";
import { Maximize2, Minimize2, RotateCcw, ZoomIn, ZoomOut, Play, Pause, ChevronLeft, ChevronRight, ArrowUpRight } from "lucide-react";
import { Reveal } from "./Reveal";
import { IconActionButton } from "./UiPrimitives";
import { Portrait, GraphPortrait } from "./Portrait";
import { Sheet, stamp, usePage, type Range, type Jump } from "./ReportDrilldown";
import { combine, involves, other, layout, placedLabels, type Frame, type Pair, type Point, type ScreenNode, type Timeline } from "./starLayout";
import { MonthScrubber } from "./Timelines";
import "./InteractionGraph.css";

const number = new Intl.NumberFormat("zh-CN");
const empty:Frame={nodes:[], edges:[]};
type Names=Timeline["names"];
type Duo={source:string;target:string};
type Props={
  showMessages:OpenMessages;
  conversationId:number; timeline:Timeline; range:Range; jump:Jump;
  ranking:(Duo & {source_name:string;target_name:string;replies:number;mentions:number})[];
};
function label(month?:string) {
  return month ? month.slice(0,4)+"年"+Number(month.slice(5))+"月" : "整个时段";
}

type Records={total:number;items:(Duo & {
  id:number; timestamp_ms:number; kind:"reply"|"mention"|"turn"; text:string; original:string|null
})[]};

function PairDetail({conversationId,names,pair,month,turns,range,onJump,close}:{
  conversationId:number;names:Names;pair:Duo;month?:string;turns:boolean;range:Range;
  onJump:(hit:{conversation_id:number;id:number})=>void;close:()=>void;
}) {
  const {data,status,pager,offset}=usePage<Records>("/reports/"+conversationId+"/interactions",{
    ...range,source:pair.source,target:pair.target,month,include_turns:turns
  });
  return <Sheet title={names[pair.source]+" 与 "+names[pair.target]} close={close}
    subtitle={label(month)+(data?" · "+data.total+" 次":"")+(turns?" · 包含两分钟内的相邻发言":" · 回复和 @")}>
    {status}
    {data && <div className="ca-drill-stream">
      <div className="ca-records" key={offset}>
        {!data.total && <p className="ca-detail-wait">该时段暂无互动</p>}
        {data.items.map((item,i)=><button data-testid="interaction-example" key={item.id+"-"+item.kind+"-"+item.target+"-"+i}
          onClick={()=>onJump({conversation_id:conversationId,id:item.id})} title="定位原文">
          <small>{stamp(item.timestamp_ms)}　{names[item.source]} {{reply:"回复",mention:"@",turn:"紧接上一位发言人"}[item.kind]} {names[item.target]} <ArrowUpRight size={14}/></small>
          {item.original && <blockquote>{item.original}</blockquote>}{item.text || "非文字消息"}
        </button>)}
      </div>
      {pager(data.total)}
    </div>}
  </Sheet>;
}

function MemberDetail({conversationId,names,frame,uid,month,pairs,turns,open,close,read}:{
  read:(hour?:number)=>void;
  conversationId:number;names:Names;frame:Frame;uid:string;month?:string;pairs:Pair[];turns:boolean;open:(p:Duo)=>void;close:()=>void;
}) {
  const m=frame.nodes.find(n=>n.id===uid)!;
  const peak=Math.max(1,...m.hours);
  const peers=pairs.filter(p=>involves(p,uid));
  let outgoing=0,incoming=0;
  for(const e of frame.edges){
    if(e.source===uid) outgoing+=e.mention+e.reply;
    if(e.target===uid) incoming+=e.mention+e.reply;
  }
  return <Sheet title={names[uid]} subtitle={label(month)+" · 群内个人报告"} close={close}>
    <div className="ca-member-report" data-testid="star-member-report">
      <div className="ca-member-metrics">
        <Portrait conversationId={conversationId} senderUid={uid} size={52}/>
        {[[m.messages,"条发言"],[m.days,"个活跃日"],[m.chars,"字"],[outgoing,"发出回复或 @"],[incoming,"收到回复或 @"]].map(([n,t])=>
          <div key={t}><strong>{Number(n).toLocaleString()}</strong><small>{t}</small></div>)}
      </div>
      <div className="ca-star-bars" aria-label="每小时发言量">{m.hours.map((v,i)=>
        <button type="button" key={i} title={i+" 点 · "+v+" 条"} aria-label={i+" 点 · "+v+" 条"}
          disabled={!v} data-count={v} onClick={()=>read(i)}>
          <i style={{height:Math.max(2,100*v/peak)+"%"}}/>
        </button>)}</div>
      <div className="ca-star-axis"><small>0 时</small><small>6 时</small><small>12 时</small><small>18 时</small><small>23 时</small></div>
      <button type="button" data-testid="member-messages" data-count={m.messages} onClick={()=>read()}>
        查看全部发言 <span>{m.messages.toLocaleString()} 条　›</span>
      </button>
      <h4>{turns?"互动与相邻发言":"回复和 @"}</h4>
      {!peers.length && <small>暂无记录</small>}
      {peers.map(p=>{
        const id=other(p,uid);
        return <button key={p.id} onClick={()=>open(p)}>
          <Portrait conversationId={conversationId} senderUid={id} size={30}/>
          <strong>{names[id]}</strong><span>{p.replies} 回复　{p.mentions} @{turns?"　"+p.turns+" 相邻发言":""}</span>
        </button>
      })}
    </div>
  </Sheet>;
}

function useGraphZoom(target: number) {
  const reduced = useReducedMotion();
  const [value, setValue] = useState(target);
  const current = useRef(target);
  useEffect(() => {
    const from = current.current;
    if (reduced || from === target) {
      current.current = target;
      setValue(target);
      return;
    }
    const start = performance.now();
    let frame: number;
    const tick = (time: number) => {
      const remaining = Math.max(0, Math.min(1, 1 - (time - start) / 165));
      current.current = target + (from - target) * remaining ** 3;
      setValue(current.current);
      if (remaining) frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [target, reduced]);
  return reduced ? target : value;
}


// Interpolate only coordinates. Endpoints and photos share the same position
// on every frame, and an interrupted seek resumes from the visible coordinates.
function usePositions(target:ScreenNode[]){
  const reduced=useReducedMotion();
  const last=useRef(target);
  const [positions,setPositions]=useState(target);
  useEffect(()=>{
    const prev = new Map(last.current.map(n=>[n.id,n]));
    if(reduced || !prev.size || !target.length || last.current===target) {
      last.current=target;setPositions(target);return;
    }
    let raf:number;
    const start=performance.now();
    function tick(t:number){
      const left=Math.max(0,Math.min(1,1-(t-start)/450))**3;
      last.current=left ? target.map(n=>{
        const old=prev.get(n.id);
        return old?{...n,x:n.x+(old.x-n.x)*left,y:n.y+(old.y-n.y)*left}:n;
      }) : target;
      setPositions(last.current);
      if(left)raf=requestAnimationFrame(tick);
    }
    raf=requestAnimationFrame(tick);
    return ()=>cancelAnimationFrame(raf);
  },[target,reduced]);
  return positions;
}

function Sky({frame,names,pairs,selected,select,zoom,onZoom,pan,onPan,expanded,conversationId,open,inspect,pause}:{
  frame:Frame; names:Names; pairs:Pair[]; selected:string|null; select:(id:string|null)=>void;
  zoom:number;onZoom:(z:number)=>void;pan:Point;onPan:(p:Point)=>void;expanded:boolean;
  conversationId:number;open:(p:Duo)=>void;inspect:(id:string)=>void;pause:()=>void;
}){
  const [hover,setHover]=useState<string|null>(null);
  const [line,setLine]=useState<string|null>(null);
  useEffect(()=>{setHover(null);setLine(null)},[frame]);
  const wrap = useRef<HTMLDivElement>(null);
  const svg = useRef<SVGSVGElement>(null);
  const drag = useRef<{ start: Point; offset: Point } | null>(null);
  const [size, setSize] = useState({ w: 720, h: 340 });
  useEffect(() => {
    if (!wrap.current) return;
    const el = wrap.current;
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      if (width > 0 && height > 0) setSize({ w: width, h: Math.max(80,height-34) });
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const el = svg.current;
    if (!el) return;
    const handleWheel = (event: WheelEvent) => {
      if (!expanded && !event.ctrlKey) return;
      event.preventDefault();
      onZoom(zoom * (event.deltaY < 0 ? 1.14 : 1 / 1.14));
    };
    el.addEventListener("wheel", handleWheel, { passive: false });
    return () => el.removeEventListener("wheel", handleWheel);
  }, [expanded, onZoom, zoom]);

  const scale = useGraphZoom(zoom);

  const pin=frame.nodes.length>Math.min(72,Math.max(28,Math.floor(size.w*size.h/6200)))?selected:null;
  const dest=useMemo(()=>layout(frame,names,pairs,size.w,size.h,pin),[frame,names,pairs,size,pin]);
  const positions=usePositions(dest);
  const coords=new Map(positions.map(n=>[n.id,n]));
  const byId=useMemo(()=>new Map(dest.map(n=>[n.id,n])),[dest]);
  const active=hover||selected;
  const links=useMemo(()=>pairs.filter(p=>byId.has(p.source)&&byId.has(p.target)),[byId,pairs]);
  const shown=useMemo(()=>active?links.filter(p=>involves(p,active)):links.slice(0,32),[active,links]);
  const visible=useMemo(()=>placedLabels(dest,size.w,size.h,active,shown),[active,dest,shown,size]);
  const labels=new Map(visible.map(l=>[l.id,l]));
  const related=new Set(shown.flatMap(p=>[p.source,p.target]));
  const highlighted=shown.find(p=>p.id===line);
  const max=Math.log1p(links[0]?.score||1);
  const cx=size.w/2,cy=size.h/2;
  const point=(id:string)=>coords.get(id)||byId.get(id)!;
  return <div ref={wrap} className="ca-sky">
    <svg ref={svg} width="100%" height={size.h} data-testid={expanded?"interaction-graph-svg-expanded":"interaction-graph-svg"}
      role="group" aria-label="动态社交星图，双击头像查看个人报告，点击连线查看记录"
      onPointerDown={e=>{
        if(e.target!==svg.current||e.button!==0)return;
        pause();e.currentTarget.setPointerCapture(e.pointerId);
        drag.current={start:{x:e.clientX,y:e.clientY},offset:pan};
      }}
      onPointerMove={e=>{
        const d=drag.current;
        if(d)onPan({x:d.offset.x+e.clientX-d.start.x,y:d.offset.y+e.clientY-d.start.y});
      }}
      onPointerUp={e=>{
        const d=drag.current;
        if(d&&Math.hypot(e.clientX-d.start.x,e.clientY-d.start.y)<4)select(null);
        drag.current=null;
      }} onLostPointerCapture={()=>{drag.current=null}}>
      <g transform={"translate("+(cx+pan.x)+" "+(cy+pan.y)+") scale("+scale+") translate("+(-cx)+" "+(-cy)+")"}>
        {shown.map(p=>{
          const a=point(p.source),b=point(p.target);
          const strength=Math.log1p(p.score)/max;
          const title=names[p.source]+" ↔ "+names[p.target]+" · "+p.score+" 次";
          const path="M "+a.x+" "+a.y+" L "+b.x+" "+b.y;
          return <g key={p.id} data-graph-edge={p.score} role="button" tabIndex={0} aria-label={title}
            onPointerEnter={()=>setLine(p.id)} onPointerLeave={()=>setLine(null)}
            onFocus={()=>setLine(p.id)} onBlur={()=>setLine(null)}
            onClick={()=>open(p)} onKeyDown={e=>{if(e.key==="Enter")open(p)}}>
            <title>{title}</title>
            <path d={path} stroke="var(--chart-links)" strokeWidth={line===p.id?3:1+strength*1.6}
              opacity={line===p.id?.9:highlighted?.08:.16+strength*.32} pointerEvents="none" />
            <path d={path} stroke="transparent" strokeWidth={13} pointerEvents="stroke"/>
          </g>
        })}
        {dest.map(n=>{
          const {id,r}=n;
          const {x,y}=point(id),l=labels.get(id);
          const dim=highlighted?!involves(highlighted,id):active&&active!==id&&!related.has(id);
          return <g key={id} data-graph-node={id} tabIndex={0} role="button" aria-label={n.name+" · 群内个人报告"}
            transform={"translate("+x+" "+y+")"} opacity={dim?.22:1}
            onPointerEnter={()=>setHover(id)} onPointerLeave={()=>setHover(null)}
            onClick={()=>{pause();select(id===selected?null:id)}} onDoubleClick={()=>inspect(id)}
            onKeyDown={e=>{if(e.key==="Enter")inspect(id)}}>
            <title>{n.name+" · 双击查看个人报告"}</title>
            <circle r={r+3} fill="var(--base)" stroke={active===id?"var(--chart-links)":"none"}/>
            <circle r={r} fill="var(--sel)"/>
            <text textAnchor="middle" y="5" fontSize="14" fill="var(--ink)">{Array.from(n.name)[0]}</text>
            <GraphPortrait conversationId={conversationId} senderUid={id} x={-r} y={-r} width={2*r} height={2*r}
              pointerEvents="none" style={{clipPath:"circle(50%) fill-box"}}/>
            {l&&<text x={l.x+l.w/2-n.x} y={l.y+13-n.y} textAnchor="middle"
              className="ca-star-name" fill="var(--ink)" fontSize={12}>{l.text}</text>}
          </g>
        })}
      </g>
    </svg>
    {!dest.length ? <div className="ca-starnote">本月没有发言</div> :
      <div className="ca-starnote">{highlighted?names[highlighted.source]+" ↔ "+names[highlighted.target]+" · "+highlighted.score+" 次":
        hover?names[hover]+" · 双击头像查看个人报告":
        (frame.nodes.length>dest.length?("展示 "+dest.length+" / "+frame.nodes.length+" 人 · "):"")+
        (shown.length<links.length&&!active?"显示最频繁的 32 对 · ":"")+
        (pairs.length?"点连线看记录，双击头像看个人报告":"暂无连线，可开启相邻发言")}</div>}
  </div>
}

export function InteractionGraph({conversationId,ranking=[],timeline,range,jump,showMessages}:Props){
  const {months,names}=timeline;
  const [graph,setGraph]=useState(!ranking.length);
  const [moreRanks,setMoreRanks]=useState(false);
  const [detail,setDetail]=useState(-1);
  const [index,setIndex]=useState(-1);
  const [playing,setPlaying]=useState(false);
  const [turns,setTurns]=useState(false);
  const [selected,select]=useState<string|null>(null);
  const [pair,setPair]=useState<Duo|undefined>();
  const [member,setMember]=useState<string>();
  const [zoom,setZoom]=useState(1);
  const [pan,setPan]=useState({x:0,y:0});
  const [expanded,setExpanded]=useState(false);
  const dialog=useRef<HTMLDialogElement>(null);

  useEffect(() => {
    if (expanded && dialog.current && !dialog.current.open) {
      dialog.current.showModal();
    }
  }, [expanded]);
  const month=graph?months[index]:undefined;
  const frame=month ? timeline.frames[month]||empty : timeline.total;
  const pairs=useMemo(()=>combine(frame,graph&&turns),[frame,turns,graph]);
  const counts=useMemo(()=>months.map(m=>timeline.frames[m]?.nodes.reduce((a,b)=>a+b.messages,0)||0),[timeline,months]);
  const current=frame.nodes.find(n=>n.id===selected);
  const first=Math.max(0,months.length-12),last=months.length-1;
  useEffect(()=>{
    if(!playing)return;
    const timer=window.setTimeout(()=>{
      if(index>=last)setPlaying(false);
      else setIndex(index+1);
    },1250);
    return ()=>clearTimeout(timer);
  },[playing,index,last]);
  const {panel}=useTheme();
  useEffect(()=>{
    if (panel?.key==="links" || panel?.key==="timeline")setGraph(true);
    if (panel?.key==="ranking"){setPlaying(false);setGraph(false);}
  },[panel?.key]);
  const pause=()=>setPlaying(false);
  const seek=(i:number)=>{pause();setIndex(i)};
  const open=(p:Duo)=>{pause();setPair(p)};
  const inspect=(id:string)=>{pause();setMember(id)};
  const zoomTo=useCallback((v:number)=>setZoom(Math.min(3,Math.max(.65,v))),[]);
  const reset=()=>{setZoom(1);setPan({x:0,y:0});select(null)};
  const body=(full:boolean)=><div className="ca-star-body">
    <div className="ca-star-tools">
      <ChoiceMenu data-testid="graph-member-picker" label="按成员聚焦" value={current?.id||""}
        onValueChange={v =>{pause();select(v||null);setPan({x:0,y:0});setZoom(1)}}
        conversationId={conversationId} items={[{value:"",label:"全部成员",count:frame.nodes.length}, ...[...frame.nodes].sort((a,b)=>b.messages-a.messages).map(n=>({value:n.id,label:names[n.id],count:n.messages}))]}
      />
      <button className="ca-star-chip" aria-pressed={turns} title="额外计入两分钟内不同人的相邻发言，可能没有直接关系"
        onClick={()=>setTurns(!turns)}>{turns?"含相邻发言":"仅回复和 @"}</button>
      <span style={{flex:1}}/>
      <IconActionButton label="放大" data-testid="graph-zoom-in" onClick={()=>zoomTo(zoom*1.25)}><ZoomIn size={16}/></IconActionButton>
      <IconActionButton label="缩小" data-testid="graph-zoom-out" onClick={()=>zoomTo(zoom/1.25)}><ZoomOut size={16}/></IconActionButton>
      <IconActionButton label="重置视图" data-testid="graph-reset" onClick={reset}><RotateCcw size={16}/></IconActionButton>
      {full?<IconActionButton label="退出展开" data-testid="graph-expand-close" onClick={()=>dialog.current?.close()}><Minimize2 size={16}/></IconActionButton>
       :<IconActionButton label="展开星图" data-testid="graph-expand-btn" onClick={()=>{setExpanded(true);dialog.current?.showModal()}}><Maximize2 size={16}/></IconActionButton>}
    </div>
    <Sky {...{frame,names,pairs,select,zoom,pan,conversationId,open,inspect,pause}} selected={current?.id||null}
      onPan={setPan} onZoom={zoomTo} expanded={full}/>
    <div className="ca-star-controls">
      <IconActionButton label={playing?"暂停":"播放最近 "+Math.min(12,months.length)+" 个月"} side="top" data-testid="star-play" active={playing}
        disabled={months.length<2} onClick={()=>{
          if(!playing&&(index<first||index>=last))setIndex(first);
          setPlaying(!playing);
        }}>{playing?<Pause size={16}/>:<Play size={16}/>}</IconActionButton>
      <IconActionButton label="上个月" side="top" disabled={index===0} onClick={()=>seek(index<0?last:index-1)}><ChevronLeft size={15}/></IconActionButton>
      <output data-testid="star-month" aria-live="polite">{label(month)}</output>
      <IconActionButton label="下个月" side="top" disabled={index>=last} onClick={()=>seek(index+1)}><ChevronRight size={15}/></IconActionButton>
      <MonthScrubber months={months} counts={counts} index={index} seek={seek} label={label}/>
      <button className="ca-star-chip" aria-pressed={!month} onClick={()=>seek(-1)}>全部</button>
    </div>
    {current&&<div className="ca-star-focus" data-testid="graph-focus-detail">
      <button onClick={()=>inspect(current.id)}>{names[current.id]} · {current.messages} 条发言 ↗</button>
      {pairs.filter(p=>involves(p,current.id)).slice(0,6).map(p=>
        <button key={p.id} onClick={()=>open(p)}>{names[other(p,current.id)]} · {p.score} 次</button>)}
    </div>}
  </div>;
  return <section data-testid="interaction-graph-section" className="ca-section ca-relationship">
    <div className="ca-section-header">
      <h3>群聊互动 <ChartPaint chart={graph?"links":"ranking"}/></h3>
      <div className="ca-segments">
        <button type="button" aria-pressed={!graph} onClick={()=>{pause();setGraph(false)}}>排行</button>
        <button type="button" data-testid="show-network" aria-pressed={graph} onClick={()=>setGraph(true)}>动态星图</button>
      </div>
    </div>
    {graph ? <div className="ca-panel-enter">{expanded?<div className="ca-star-placeholder"/>:body(false)}</div> :
        <div className="ca-ranking ca-panel-enter">
          <p>{ranking.length?"按双方回复和 @ 的总次数排序，最多显示前 30 对":"暂无明确回复或 @ 记录，可切到动态星图查看相邻发言。"}</p>
          {ranking.slice(0,moreRanks?30:5).map((p,i)=>(
            <div key={JSON.stringify([p.source,p.target])}>
              <button className="ca-pair" type="button" data-testid="direct-pair" aria-expanded={detail===i}
                onClick={()=>setDetail(i===detail?-1:i)}>
                <span className="ca-duo"><Portrait conversationId={conversationId} senderUid={p.source} size={25}/><Portrait conversationId={conversationId} senderUid={p.target} size={25}/></span>
                <span className="ca-names" title={p.source_name+" 与 "+p.target_name}>
                  <span data-short={p.source_name.length<=4}>{p.source_name}</span><small>与</small><span data-short={p.target_name.length<=4}>{p.target_name}</span>
                </span>
                <span className="ca-meter"><i style={{width:100*(p.replies+p.mentions)/(ranking[0].replies+ranking[0].mentions)+"%"}}/></span>
                <strong>{number.format(p.replies+p.mentions)}</strong>
              </button>
              <Reveal open={detail===i}><div className="ca-pair-detail">
                <p className="break-words">{p.source_name} 与 {p.target_name}</p>回复 {number.format(p.replies)} 次　@ {number.format(p.mentions)} 次
                <button type="button" onClick={()=>open(p)}>查看记录</button>
                <button type="button" onClick={()=>{seek(-1);reset();setTurns(false);select(p.source);setGraph(true)}}>查看相关连线</button>
              </div></Reveal>
            </div>
          ))}
          {ranking.length>5 && <button type="button" className="ca-btn-ghost px-3 py-2 text-xs" onClick={()=>setMoreRanks(v=>!v)}>{moreRanks?"收起":"更多组合"}</button>}
        </div>}

    <dialog ref={dialog} data-testid={expanded?"graph-expand-modal":undefined} aria-label="展开动态星图" className="ca-stars-modal"
      onCancel={e=>{if(dialog.current?.querySelector(".ca-options"))e.preventDefault()}}
      onClose={()=>setExpanded(false)}>{expanded&&body(true)}</dialog>
    {pair&&<PairDetail
      key={JSON.stringify([pair.source,pair.target,month,turns&&graph])}
      {...{conversationId,names,pair,month,range}}
      turns={turns&&graph}
      onJump={hit => jump(hit, {label: "返回互动记录"})}
      close={()=>setPair(undefined)}
    />}
    {member&&<MemberDetail {...{conversationId,names,frame,month,pairs,turns,open}} uid={member} close={()=>setMember(undefined)}
      read={hour=>{
        setMember(undefined);
        if (dialog.current?.open) dialog.current.close();
        showMessages({sourceKind:"conversation",conversationId,senderUid:member,hour,
          title:names[member]+" · 群内发言",...drawerPeriod(range,month)});
      }}/>}
  </section>
}
