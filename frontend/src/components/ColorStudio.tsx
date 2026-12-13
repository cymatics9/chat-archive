import { useState, type KeyboardEvent, type PointerEvent } from "react";
import { Check, RotateCcw } from "lucide-react";
import { ink, rgb, toHex, validHex } from "../appearance";

type HSV = {h:number;s:number;v:number};
function hsv(hex:string):HSV {
  const [r,g,b]=rgb(hex).map(n=>n/255);
  const v=Math.max(r,g,b), range=v-Math.min(r,g,b);
  const part=range===0?0:v===r?(g-b)/range:v===g?2+(b-r)/range:4+(r-g)/range;
  return {h:(part*60+360)%360,s:v===0?0:range/v,v};
}
function hex({h,s,v}:HSV){
  const channel=(n:number)=>{
    const k=(n+h/60)%6;
    return 255*v*(1-s*Math.max(0,Math.min(k,4-k,1)));
  };
  return toHex([channel(5),channel(3),channel(1)]);
}
const samples=["#3668dc","#5d49cf","#9752c4","#ce4b80","#d95348","#e7802f","#d8a424",
  "#1784b2","#0b918b","#278354","#79943b","#996548","#747980","#242424"];
const clamp=(n:number)=>Math.min(1,Math.max(0,n));

export function ColorStudio({initial,onPreview,apply,back}:{
  initial:string; onPreview:(color:string)=>void; apply:(color:string)=>void; back:()=>void;
}) {
  const [point,setPoint]=useState(()=>hsv(initial));
  const [text,setText]=useState(initial.toUpperCase());
  const value=hex(point);
  const valid=validHex(text);
  function change(next:HSV) {
    setPoint(next);
    const color=hex(next);
    setText(color.toUpperCase());
    onPreview(color);
  }
  function move(e:PointerEvent<HTMLDivElement>){
    const box=e.currentTarget.getBoundingClientRect();
    change({...point,s:clamp((e.clientX-box.left)/box.width),v:1-clamp((e.clientY-box.top)/box.height)});
  }
  function key(e:KeyboardEvent){
    const step=e.shiftKey ? .1 : .01;
    if(e.key==="ArrowRight" || e.key==="ArrowLeft")
      change({...point,s:clamp(point.s+(e.key==="ArrowLeft"?-step:step))});
    else if(e.key==="ArrowDown" || e.key==="ArrowUp")
      change({...point,v:clamp(point.v+(e.key==="ArrowDown"?-step:step))});
    else return;
    e.preventDefault();
  }
  const saturation=Math.round(point.s*100), brightness=Math.round(point.v*100);
  return <div className="ca-color-studio" data-testid="color-studio">
    <div className="ca-color-plane" data-testid="color-plane" tabIndex={0} role="group"
      aria-label={"饱和度 "+saturation+"%，亮度 "+brightness+"%。用左右键调节饱和度，上下键调节亮度。"}
      onKeyDown={key} onPointerDown={e=>{
        if(e.button!==0)return;
        e.currentTarget.setPointerCapture(e.pointerId);move(e);
      }}
      onPointerMove={e=>{if(e.currentTarget.hasPointerCapture(e.pointerId))move(e)}}
      style={{backgroundColor:"hsl("+point.h+" 100% 50%)"}}>
      <i style={{left:saturation+"%",top:100-brightness+"%",background:value}}/>
    </div>
    <input type="range" className="ca-hue" min={0} max={360} value={point.h} aria-label="色相"
      onChange={e=>change({...point,h:Number(e.target.value)})}/>
    <div className="ca-hex">
      <button type="button" aria-label="恢复修改前的颜色" title="恢复修改前的颜色" className="ca-color-compare"
        onClick={()=>change(hsv(initial))} style={{background:"linear-gradient(90deg,"+initial+" 50%,"+value+" 50%)"}}/>
      <label>HEX
        <input aria-label="颜色代码" data-testid="color-hex" spellCheck={false}
          aria-invalid={!valid} value={text} onFocus={e=>e.target.select()}
          onKeyDown={e=>{if(e.key==="Enter" && valid)apply(value)}}
          onChange={e=>{
            const entry=e.target.value.trim().replace(/^#?/,"#").toUpperCase();
            setText(entry);
            if(validHex(entry)) {setPoint(hsv(entry));onPreview(entry.toLowerCase());}
          }}/>
      </label>
      <button type="button" className="ca-quiet" onClick={()=>change(hsv(initial))}
        title="撤销此次修改" aria-label="撤销此次修改"><RotateCcw size={16}/></button>
    </div>
    {!valid && <p className="ca-hex-error" role="alert">请输入 6 位十六进制颜色，如 #4675D0</p>}
    <div className="ca-color-samples" role="group" aria-label="常用颜色">
      {samples.map(c=><button key={c} type="button" style={{background:c,color:ink(c)}} onClick={()=>change(hsv(c))}
        title={c.toUpperCase()} aria-label={c.toUpperCase()} aria-pressed={value===c}>
        {value===c && <Check size={15}/>}
      </button>)}
    </div>
    <div className="ca-color-actions">
      <button className="ca-btn-ghost" onClick={back} type="button">取消</button>
      <button className="ca-btn-primary" onClick={()=>apply(value)} type="button" disabled={!valid} data-testid="color-apply">应用</button>
    </div>
  </div>;
}
