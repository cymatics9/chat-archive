import { useEffect, useLayoutEffect, useRef } from "react";
import { AnimatePresence, motion } from "motion/react";
import { ArrowLeft, Check, ChevronRight, Monitor, Moon, Paintbrush, RotateCcw, Sun, X } from "lucide-react";
import { chartLabels, editColor, ink, makePalette, mix, pieNames, presets, seedKeys, seedLabels, seeds,
  type ChartKey, type ColorKey, type Seeds } from "../appearance";
import { useTheme } from "../theme";
import { ColorStudio } from "./ColorStudio";
import "./appearance.css";

const groups: [string, ChartKey[]][] = [
  ["活跃度",["calendar","week","hours","daily","monthly"]],
  ["成员与互动",["words","speakers","ranking","links","timeline","member"]],
  ["消息类型分布",Object.keys(pieNames) as ChartKey[]],
  ["跨平台对比",["wxMonth","qqMonth","wxHour","qqHour"]]
];
const labels = {...seedLabels,...chartLabels};
const modes = [["light","浅色",Sun],["dark","深色",Moon],["system","跟随系统",Monitor]] as const;

export function ChartPaint({chart}:{chart:ChartKey}) {
  const {customize}=useTheme();
  const grouped=chart in pieNames || chart==="wxMonth" || chart==="wxHour";
  const label=chart in pieNames?"消息类型配色":grouped?"微信和 QQ 配色":chartLabels[chart]+"配色";
  return <button type="button" aria-label={label} title={label} className="ca-chart-paint"
    data-chart-paint={chart} data-testid={"paint-"+chart}
    onClick={()=>customize(grouped ? {tab:"charts",reveal:chart} : {tab:"charts",key:chart})}>
    <Paintbrush size={14} strokeWidth={1.7}/>
  </button>;
}

function Disc({colors,checked}:{colors:Seeds;checked:boolean}){
  const {primary,secondary,tint}=colors;
  return <span className="ca-scheme-disc" style={{background:"conic-gradient(from -90deg,"+primary+" 50%,"+
    secondary+" 50% 75%,"+mix(tint,"#ffffff",.46)+" 75%)"}}>
    {checked && <i style={{background:primary, color:ink(primary)}}><Check size={12} strokeWidth={3}/></i>}
  </span>;
}

// Each row offers a small preview of the actual mark used in the report.
function Sample({slot,color}:{slot:ColorKey;color:string}){
  if(slot==="calendar"||slot==="week")return <span className="ca-preview-heat" aria-hidden>
    {[.15,.6,.3,.9,.55,.3,.85,.4,1,.22].map((opacity,i)=><i key={i} style={{background:color,opacity}}/>)}
  </span>;
  if(slot==="daily"||slot==="links")return <svg width="50" height="22" aria-hidden>
    <path d={slot==="daily"?"M1,16 L10,9 18,13 29,4 38,10 48,3":"M6,6 L22,15 34,5 44,16 M6,6 34,5 M22,15 44,16"}
      strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" stroke={color} fill="none"/>
  </svg>;
  if(slot in seedLabels||slot in pieNames)return <i className="ca-sample-dot" style={{background:color}}/>;
  return <span className="ca-preview-bars" aria-hidden>
    {[6,12,9,16,11,19,14,8].map((n,i)=><i key={i} style={{height:n,background:color}}/>)}
  </span>;
}

function PanelBody(){
  const {appearance:a,palette,themeMode,resolvedTheme:mode,panel,customize,commit,preview,setThemeMode,saveError}=useTheme();
  const scroll=useRef<HTMLDivElement>(null);
  const previousScroll=useRef(0);
  const returning=useRef<ColorKey | null>(null);
  const closeButton=useRef<HTMLButtonElement>(null);
  const activeTab=panel?.tab ?? "themes";
  const key=panel?.key;
  const colors=seeds(a);
  const active=presets.find(p=>p.id===a.preset);
  const editingChart=key && key in chartLabels;
  const current={...colors,...makePalette(a,mode).colors};
  function back(){
    if (!key) return;
    returning.current=key;
    customize({tab:activeTab});
  }
  const close=()=>customize(null);
  useEffect(()=>{
    const before=document.activeElement;
    closeButton.current?.focus({preventScroll:true});
    return ()=>{ if(before instanceof HTMLElement && before.isConnected) before.focus({preventScroll:true}); };
  },[]);
  useEffect(()=>{
    function escape(e:KeyboardEvent){
      if(e.key!=="Escape" || e.defaultPrevented || document.querySelector('dialog[open],.ca-menu-panel[data-state=open],.ca-date-popover[data-state=open]')) return;
      e.preventDefault();
      if(key)back();else close();
    }
    window.addEventListener("keydown",escape);
    return ()=>window.removeEventListener("keydown",escape);
  });
  // A multi-series chart opens at its own group. Keep the list in place after Apply or Back.
  useLayoutEffect(()=>{
    const list=scroll.current;
    if(!list)return;
    const last=returning.current;
    returning.current=null;
    list.scrollTop=last ? previousScroll.current : 0;
    const target=last || panel?.reveal;
    if(!target)return;
    const row=list.querySelector<HTMLButtonElement>('[data-color-key="'+target+'"]');
    if(!row)return;
    if(last)row.focus({preventScroll:true});
    const {top,bottom}=row.getBoundingClientRect();
    const bounds=list.getBoundingClientRect();
    if(!last || top<bounds.top || bottom>bounds.bottom)list.scrollTop+=top-bounds.top-42;
  },[panel]);

  // Docking changes the report from two columns to one. Reposition once, never during a drag.
  const selected=key || panel?.reveal;
  useEffect(()=>{
    if(!selected || !(selected in chartLabels))return;
    const anchor=selected in pieNames ? "text" : selected==="qqMonth" ? "wxMonth" :
      selected==="qqHour" ? "wxHour" : selected==="timeline" ? "links" : selected;
    const align=()=>{
      const main=document.querySelector('[data-appearance="dock"] main');
      const section=main?.querySelector('[data-chart-paint="'+anchor+'"]')?.closest('.ca-section,.ca-activity');
      if(!section || !main)return;
      const subject=selected==="timeline" ? section.querySelector(".ca-star-controls") || section : section;
      const box=subject.getBoundingClientRect(), view=main.getBoundingClientRect();
      if(box.top>=view.top && box.bottom<=view.bottom)return;
      const offset=Math.max(12,(view.height-box.height)/2);
      main.scrollTop+=box.top-view.top-offset;
    };
    const timer=window.setTimeout(align,220);
    return ()=>window.clearTimeout(timer);
  },[selected]);
  function row(slot:ColorKey){
    const chosen=slot in a[mode];
    return <button type="button" className="ca-color-row" key={slot} data-color-key={slot}
      onClick={()=>{
        previousScroll.current=scroll.current?.scrollTop || 0;
        customize({tab:activeTab,key:slot});
      }}>
      <span>{labels[slot]}</span>
      {chosen && <small>自定</small>}
      <Sample slot={slot} color={current[slot]}/>
      <ChevronRight size={15}/>
    </button>;
  }

  return <motion.aside role="dialog" aria-label="自定义外观" data-testid="appearance-panel" className="ca-customize"
    initial={{x:28, opacity:0}} animate={{x:0,opacity:1}} exit={{x:28,opacity:0}}
    transition={{duration:.18,ease:"easeOut"}}>
    <header>
      {key && <button type="button" className="ca-quiet" onClick={back} aria-label="返回配色设置"><ArrowLeft size={18}/></button>}
      <h2>{key ? labels[key] : "自定义外观"}</h2>
      {editingChart && <Sample slot={key} color={palette.colors[key as ChartKey]}/>}
      <button ref={closeButton} className="ca-quiet" type="button" onClick={close} aria-label="关闭外观设置" data-testid="appearance-close"><X size={18}/></button>
    </header>
    {saveError && <p role="alert" className="ca-hex-error">保存失败，请检查设置目录权限。</p>}
    {!key && <div className="ca-style-tabs">
      {(["themes","charts"] as const).map(tab=><button key={tab} data-testid={"appearance-"+tab} type="button"
        aria-pressed={tab===activeTab} onClick={()=>customize({tab})}>
        {tab==="themes"?"主题":"图表配色"}
        {tab===activeTab && <motion.span layoutId="appearance-line" transition={{duration:.19}}/>}
      </button>)}
    </div>}
    <div ref={scroll} className="ca-customize-scroll">
      <div key={key || activeTab} className="ca-panel-enter">
        {key ? <>
          <ColorStudio key={key+mode} initial={current[key]} back={back}
            onPreview={hex=>preview(editColor(a,mode,key,hex))}
            apply={hex=>{commit(editColor(a,mode,key,hex));back()}}/>
          {editingChart && <button type="button" className="ca-reset-colors" data-testid="reset-one"
            onClick={()=>{
              const copy={...a[mode]};
              delete copy[key as ChartKey];
              commit({...a,[mode]:copy});back();
            }}><RotateCcw size={14}/>跟随主题色</button>}
        </> : <>
          <div className="ca-mode-pills" role="group" aria-label="明暗模式">
            {modes.map(([id,label,Icon])=><button key={id} type="button" aria-pressed={themeMode===id}
              data-testid={"theme-opt-"+id} onClick={()=>setThemeMode(id)}>
              <Icon size={15}/>{label}
            </button>)}
          </div>
          {activeTab==="themes" ? <>
            <h3>配色方案 <small>{active?.name || "我的配色"}</small></h3>
            <div className="ca-scheme-grid" role="group" aria-label="配色方案">
              {presets.map(p=><button type="button" key={p.id} title={p.name} aria-label={p.name}
                aria-pressed={a.preset===p.id} data-testid={"scheme-"+p.id} onClick={()=>commit({...a,preset:p.id})}>
                <Disc colors={p} checked={a.preset===p.id}/>
              </button>)}
            </div>
            {a.custom && <button type="button" className="ca-saved-colors" data-testid="scheme-custom" aria-pressed={a.preset==="custom"}
              onClick={()=>commit({...a,preset:"custom"})}>
              <Disc colors={a.custom} checked={false}/>我的配色{a.preset==="custom" && <Check size={16}/>}
            </button>}
            <h3>自定义</h3>
            <section className="ca-color-block">{seedKeys.map(row)}</section>
          </> : <>
            <p className="ca-chart-mode">正在调整{mode==="dark"?"深色":"浅色"}模式下的图表</p>
            {groups.map(([title,items])=><div key={title}>
              <h3>{title}</h3>
              <section className="ca-color-block">{items.map(row)}</section>
            </div>)}
            <button type="button" className="ca-reset-colors" data-testid="reset-charts"
              disabled={!Object.keys(a[mode]).length} onClick={()=>commit({...a,[mode]:{}})}>
              <RotateCcw size={14}/>恢复本模式的图表配色
            </button>
          </>}
        </>}
      </div>
    </div>
  </motion.aside>;
}

export function AppearancePanel(){
  const {panel}=useTheme();
  return <AnimatePresence>{panel && <PanelBody/>}</AnimatePresence>;
}
