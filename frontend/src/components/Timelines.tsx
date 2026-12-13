import { useRef, useState } from "react";
import type { KeyboardEvent, PointerEvent } from "react";
import "./timelines.css";

const clamp = (x:number, min:number, max:number) => Math.min(max,Math.max(min,x));
const pct = (ratio:number) => (ratio*100)+"%";

export function MonthScrubber({months,counts,index,seek,label}:{
  months:string[]; counts:number[]; index:number; seek:(i:number)=>void; label:(m?:string)=>string;
}) {
  const [position,setPosition] = useState<number>();
  const [hover,setHover] = useState<number>();
  const drag = useRef<number>();
  const size = months.length;
  const peak = Math.max(1,...counts);
  if (!size) return null;
  // Month i occupies [i, i+1). The pointer, preview and bar share this center.
  const center = (i:number) => pct((i+.5)/size);
  const read = (e:PointerEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    return clamp((e.clientX-rect.left)/rect.width*size-.5,0,size-1);
  };
  function follow(e:PointerEvent<HTMLDivElement>) {
    const x = read(e);
    const month = Math.round(x);
    setHover(month);
    if (drag.current!==e.pointerId) return;
    setPosition(x);
    if (month!==index) seek(month);
  }
  function key(e:KeyboardEvent) {
    const from = index<0 ? size-1 : index;
    const target:Record<string,number> = {Home:0,End:size-1,ArrowLeft:from-1,ArrowRight:from+1,
      ArrowDown:from-1,ArrowUp:from+1,PageDown:from-12,PageUp:from+12};
    if (e.altKey || target[e.key]===undefined) return;
    e.preventDefault();
    setHover(undefined);
    seek(clamp(target[e.key],0,size-1));
  }
  const active = position ?? index;
  return <div className="ca-month-scrub" data-testid="star-slider" role="slider" tabIndex={0}
    aria-label="按月查看互动" aria-valuemin={0} aria-valuemax={size-1}
    aria-valuenow={index<0?size-1:index} aria-valuetext={label(months[index])}
    data-drag={position!==undefined} onKeyDown={key}
    onPointerDown={e=>{
      if (e.button!==0 || drag.current!==undefined) return;
      drag.current=e.pointerId;
      e.currentTarget.setPointerCapture(e.pointerId);
      const x=read(e);
      setPosition(x);
      setHover(Math.round(x));
      seek(Math.round(x));
    }}
    onPointerMove={follow}
    onPointerLeave={()=>{if(drag.current===undefined)setHover(undefined)}}
    onPointerUp={e=>{if(drag.current===e.pointerId)e.currentTarget.releasePointerCapture(e.pointerId)}}
    onLostPointerCapture={()=>{drag.current=undefined;setPosition(undefined);setHover(undefined)}}>
    <div className="ca-month-bars" aria-hidden="true">
      {counts.map((v,i)=><div key={months[i]} data-active={index===i} data-over={hover===i} data-empty={!v}>
        <i style={{height:v ? Math.max(7,Math.sqrt(v/peak)*23) : 3}}/>
      </div>)}
    </div>
    <div className="ca-month-rail" style={{left:center(0),right:center(0)}}/>
    {active>=0 && <div className="ca-month-thumb" aria-hidden="true" style={{left:center(active)}}/>}
    {hover!==undefined && hover<size && <div className="ca-month-preview" aria-hidden="true" style={{left:center(hover)}}>
      {label(months[hover])}<span>{counts[hover].toLocaleString()} 条</span>
    </div>}
  </div>;
}

export type ZoomWindow = [number,number];
type DragMode = "start" | "end" | "pan";

// The chart works in percentages. Keep sub-day precision while dragging even
// when several pixels correspond to the same date.
export function TrendNavigator({rows,window,change}:{
  rows:{date:string;count:number}[]; window:ZoomWindow; change:(span:ZoomWindow)=>void;
}) {
  const [from,to] = window;
  const last = rows.length-1;
  const step = 100/Math.max(1,last);
  const minimum = Math.min(100,step*2);
  const drag = useRef<{id:number; mode:DragMode; x:number; start:number; end:number; width:number}>();
  const [mode,setMode] = useState<DragMode>();
  if (last<3) return null;

  // Reserve space for a grabbable center even at maximum zoom.
  const gap=28;
  const inset=(percent:number)=>"calc("+percent+"% - "+gap*percent/100+"px)";

  function adjust(part:DragMode, start:number, end:number, dx:number):ZoomWindow {
    if (part==="start") return [clamp(start+dx,0,end-minimum),end];
    if (part==="end") return [start,clamp(end+dx,start+minimum,100)];
    const shift=clamp(dx,-start,100-end);
    return [start+shift,end+shift];
  }
  function begin(e:PointerEvent<HTMLDivElement>) {
    if (e.button!==0 || drag.current) return;
    const box=e.currentTarget.getBoundingClientRect();
    const width=Math.max(1,box.width-gap);
    const hit=(e.target as Element).closest<HTMLElement>("[data-part]")?.dataset.part as DragMode|undefined;
    const [start,end] = hit ? window : adjust("pan",from,to,100*(e.clientX-box.left-gap/2)/width-(from+to)/2);
    if (!hit) change([start,end]);
    drag.current={id:e.pointerId,mode:hit || "pan",x:e.clientX,start,end,width};
    setMode(drag.current.mode);
    e.currentTarget.setPointerCapture(e.pointerId);
  }
  function handle(part:"start"|"end", val:number) {
    const current=Math.round(val/step);
    return <div role="slider" tabIndex={0} data-part={part} className="ca-range-handle"
      aria-label={part==="start"?"开始日期":"结束日期"} aria-valuenow={current}
      aria-valuemin={part==="start"?0:Math.round(from/step)+2}
      aria-valuemax={part==="start"?Math.round(to/step)-2:last}
      aria-valuetext={rows[current]?.date}
      onKeyDown={e=>{
        const dx:Record<string,number>={ArrowLeft:-step,ArrowRight:step,ArrowDown:-step,ArrowUp:step,Home:-100,End:100};
        if (e.altKey || dx[e.key]===undefined) return;
        e.preventDefault();
        change(adjust(part,from,to,dx[e.key]));
      }}><span>{rows[current]?.date}</span></div>
  }
  return <div className="ca-range-wrap">
    <div className="ca-range" data-testid="trend-track" data-drag={mode} onPointerDown={begin}
      onPointerMove={e=>{
        const d=drag.current;
        if (d?.id===e.pointerId) change(adjust(d.mode,d.start,d.end,100*(e.clientX-d.x)/d.width));
      }}
      onLostPointerCapture={()=>{drag.current=undefined;setMode(undefined)}}>
      <div className="ca-range-window" data-part="pan" style={{left:inset(from),right:inset(100-to)}}>
        {handle("start",from)}
        {handle("end",to)}
      </div>
    </div>
  </div>;
}
