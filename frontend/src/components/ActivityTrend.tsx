import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { CSSProperties } from "react";
import { useReducedMotion } from "motion/react";
import { TrendNavigator, type ZoomWindow } from "./Timelines";
import { createPortal } from "react-dom";
import type { ECharts } from "echarts";
import { Maximize2, Minimize2, RotateCcw } from "lucide-react";
import { useTheme } from "../theme";
import { ChartPaint } from "./AppearancePanel";
import { EChartBox } from "./EChartBox";
import type { HeatmapDrawerQuery } from "./HeatmapDetailDrawer";
import type { Range } from "./ReportDrilldown";
import { drawerPeriod, type OpenMessages } from "./ReportMoments";
import { IconActionButton } from "./UiPrimitives";
import "./activity-trend.css";

interface TrendProps {
  daily: {date:string; count:number}[];
  monthly: {month:string; count:number}[];
  range: Range;
  yearly: boolean;
  base: HeatmapDrawerQuery;
  open: OpenMessages;
}

const GRID = {top:16,left:48,right:35,bottom:28,containLabel:false};

type Point = TrendProps["daily"][number];

// Use local calendar keys throughout. Skipping silent days would give a week
// and a single day the same width, and distort the time slider.
function calendarDays(daily:Point[]):Point[] {
  if (daily.length < 2) return daily;
  const first = Date.parse(daily[0].date);
  const last = Date.parse(daily[daily.length-1].date);
  const count = (last-first)/86400000+1;
  if (!Number.isInteger(count) || count<=daily.length || count>50000) return daily;
  const points = new Map(daily.map(row=>[row.date,row]));
  return Array.from({length:count},(_,i)=>{
    const date = new Date(first+i*86400000).toISOString().slice(0,10);
    return points.get(date) ?? {date,count:0};
  });
}

export function ActivityTrend(props: TrendProps) {
  const {base, range, yearly, daily, monthly} = props;
  const rows = useMemo(() => yearly
    ? (monthly || []).map(r => ({date:r.month, count:r.count}))
    : calendarDays(daily || []), [yearly,monthly,daily]);
  // A changed report scope should start at its full extent. Opening a message
  // or changing the theme should leave the current date window intact.
  const scope = [base.sourceKind,base.conversationId,base.platform,base.scope,base.conversationIds,
    yearly,range.year,range.start_date,range.end_date,rows[0]?.date,rows[rows.length-1]?.date];
  return <section className="ca-section ca-trend">
    <TrendView key={JSON.stringify(scope)} {...props} rows={rows}/>
  </section>;
}

function TrendView({rows,yearly,range,base,open}: TrendProps & {rows:Point[]}) {
  const {palette} = useTheme();
  const last = rows.length - 1;
  const [expanded, setExpanded] = useState(false);
  const reduced = useReducedMotion();
  const [zoom, setZoom] = useState<ZoomWindow>([0,100]);
  const saved = useRef(zoom);
  const span = zoom.map(value=>Math.round(value/100*last));
  const animation = useRef(0);
  const chartRef = useRef<ECharts>();
  const expandButton = useRef<HTMLButtonElement>(null);
  const plot = useRef<HTMLDivElement>(null);
  const wasExpanded = useRef(false);
  const title = yearly ? "月度消息分布" : "日活跃趋势";
  const color = yearly ? palette.colors.monthly : palette.colors.daily;

  useEffect(() => {
    if (expanded || wasExpanded.current) expandButton.current?.focus({preventScroll:true});
    wasExpanded.current = expanded;
    if (!expanded) return;
    const escape = (ev:KeyboardEvent) => {
      if (ev.key === "Escape" && !ev.defaultPrevented &&
          !document.querySelector('dialog[open],[data-testid="heatmap-detail-drawer"]')) {
        ev.preventDefault();
        setExpanded(false);
      }
    };
    window.addEventListener("keydown",escape);
    return () => window.removeEventListener("keydown",escape);
  }, [expanded]);

  const cursor = useRef<number>();
  const selectDate = useRef<(index:number)=>void>(()=>{});
  selectDate.current = (index) => {
    const row = rows[index];
    if (!row) return;
    const period = yearly ? drawerPeriod(range,row.date) : {...drawerPeriod(range),date:row.date};
    open({...base,...period}, plot.current);
  };

  const applyZoom = useCallback((next:ZoomWindow, dispatch=true) => {
    if (next[0]===saved.current[0] && next[1]===saved.current[1]) return;
    saved.current = next;
    setZoom(next);
    if (dispatch) chartRef.current?.dispatchAction({type:"dataZoom", start:next[0], end:next[1]}, {silent:true});
  }, []);
  const changeRange = useCallback((next:ZoomWindow) => {
    cancelAnimationFrame(animation.current);
    animation.current = 0;
    applyZoom(next);
  }, [applyZoom]);

  // Listen on the plot grid so even a tiny value next to a peak can be opened.
  // ECharts maps through the active dataZoom, including after dragging the slider.
  const bind = useCallback((chart:ECharts) => {
    chartRef.current = chart;
    const zr = chart.getZr();
    type Pixel = {offsetX:number; offsetY:number};
    const inPlot = (p:Pixel) => chart.containPixel({gridIndex:0},[p.offsetX,p.offsetY]);
    const indexAt = (p:Pixel) => Math.round(chart.convertFromPixel({xAxisIndex:0},p.offsetX));
    const click = (p:Pixel) => {
      if (inPlot(p)) selectDate.current(indexAt(p));
    };
    const move = (p:Pixel) => {
      if (!inPlot(p)) return;
      cursor.current = indexAt(p);
      zr.setCursorStyle("pointer");
    };
    const el = chart.getDom();
    const stop = () => {
      cancelAnimationFrame(animation.current);
      animation.current=0;
    };
    // The chart handles panning. Keep the miniature range in sync without
    // asking ECharts to clone every series on each pointer movement.
    const update = (payload:unknown) => {
      type EventRange = {start:number;end:number};
      const event = payload as EventRange & {batch?:EventRange[]};
      const {start,end}=event.batch?.[0] ?? event;
      if (Number.isFinite(start) && Number.isFinite(end)) {
        stop();
        applyZoom([start,end],false);
      }
    };
    let goal = saved.current;
    const wheel = (e:WheelEvent) => {
      if (last<=2 || !e.deltaY) return;
      e.preventDefault();
      const rect=el.getBoundingClientRect();
      const x=e.clientX-rect.left, y=e.clientY-rect.top;
      const ratio=Math.max(0,Math.min(1,(x-GRID.left)/(rect.width-GRID.left-GRID.right)));
      const [a,b]=animation.current ? goal : saved.current;
      const delta=Math.min(.4,Math.max(-.4,e.deltaY*(e.deltaMode===0 ? .0024 : .09)));
      const width=Math.max(200/last,Math.min(100,(b-a)*Math.exp(delta)));
      const start=Math.max(0,Math.min(100-width,a+ratio*(b-a-width)));
      goal=[start,start+width];
      stop();
      const begin=performance.now(), origin=saved.current;
      const tick = (now:number) => {
        const t=reduced?1:Math.max(0,Math.min(1,(now-begin)/135));
        const rest=(1-t)**3;
        applyZoom([goal[0]+(origin[0]-goal[0])*rest,goal[1]+(origin[1]-goal[1])*rest]);
        if (inPlot({offsetX:x,offsetY:y})) {
          cursor.current = indexAt({offsetX:x,offsetY:y});
          chart.dispatchAction({type:"updateAxisPointer",x,y});
        }
        animation.current = t<1 ? requestAnimationFrame(tick) : 0;
      };
      animation.current=requestAnimationFrame(tick);
    };
    el.addEventListener("wheel",wheel,{passive:false,capture:true});
    el.addEventListener("pointerdown",stop);
    chart.on("datazoom",update);
    zr.on("click",click);
    zr.on("mousemove",move);
    return () => {
      stop();
      el.removeEventListener("pointerdown",stop);
      el.removeEventListener("wheel",wheel,true);
      chart.off("datazoom",update);
      zr.off("click",click);
      zr.off("mousemove",move);
      chartRef.current = undefined;
    };
  }, [last,applyZoom,reduced]);

  const option = useMemo(() => {
    const sameYear = rows[0]?.date.slice(0,4) === rows[last]?.date.slice(0,4);
    const counts = new Map(rows.map(row=>[row.date,row.count]));
    return {
      animation:false,
      grid:GRID,
      tooltip:{
        trigger:"axis",confine:true,transitionDuration:0,className:"ca-trend-tip",
        padding:[7,11],borderWidth:0,borderRadius:10,extraCssText:"box-shadow:0 2px 14px #0002",
        axisPointer:{lineStyle:{type:"solid",width:1,color:palette.axisLine}},
        // During wheel zoom the previous filtered series index can be stale.
        // Resolve the value from the underlying calendar key, just like drilldown.
        formatter:(points:{axisValue:string}[])=>{
          const date=points[0]?.axisValue;
          const count=counts.get(date);
          return count===undefined ? "" : date+"　"+count.toLocaleString()+" 条";
        },
      },
      xAxis:{
        type:"category",data:rows.map(r=>r.date),axisTick:{show:false},boundaryGap:yearly || rows.length===1,
        axisLabel:{color:palette.mutedText,hideOverlap:true,fontSize:11,
          formatter:(s:string)=>{
            if (yearly) return Number(s.slice(-2))+"月";
            const visible = (saved.current[1]-saved.current[0])*last/100;
            if (visible > 730) return s.slice(0,7).replace("-","/");
            return sameYear ? s.slice(5).replace("-","/") : s.replace(/-/g,"/");
          }},
      },
      yAxis:{type:"value",minInterval:1,splitNumber:4},
      dataZoom:[{
        type:"inside", xAxisIndex:0,start:saved.current[0],end:saved.current[1],
        minValueSpan:Math.min(2,Math.max(0,last)),throttle:16,
        zoomOnMouseWheel:false,moveOnMouseMove:true,moveOnMouseWheel:false,
      }],
      series:[{
        name:"消息", type:yearly?"bar":"line",showSymbol:rows.length<24,symbol:"circle",symbolSize:6,
        barMaxWidth:52,lineStyle:{color,width:1.8,cap:"round",join:"round"},
        itemStyle:{color,borderColor:palette.canvas,borderWidth:yearly?0:1.5},data:rows.map(r=>r.count),
      }],
    };
  }, [rows,yearly,expanded,color,palette,last]);

  if (!rows.length) return <><h3>{title}</h3><p className="ca-empty-tip">暂无消息</p></>;
  const zoomed = zoom[0] > 0 || zoom[1] < 100;
  const view = <div className="ca-trend-view" data-testid="activity-trend" style={{"--trend-color":color,"--grid-left":GRID.left+"px","--grid-right":GRID.right+"px"} as CSSProperties}
    data-first={rows[span[0]]?.date} data-last={rows[span[1]]?.date} data-expanded={expanded}>
    <div className="ca-trend-head">
      <h3>{title} {!expanded && <ChartPaint chart={yearly?"monthly":"daily"}/>}</h3>
      {zoomed && <IconActionButton label="重置时间范围" data-testid="trend-reset"
        onClick={()=>changeRange([0,100])}>
        <RotateCcw size={15}/>
      </IconActionButton>}
      <IconActionButton ref={expandButton} label={expanded?"收起趋势图":"放大趋势图"}
        data-testid="trend-expand" onClick={()=>setExpanded(v=>!v)}>
        {expanded ? <Minimize2 size={16}/> : <Maximize2 size={16}/>}
      </IconActionButton>
    </div>
    <div className="ca-trend-plot" ref={plot} tabIndex={0} role="group"
      aria-label={title+"，滚轮缩放，拖动平移，左右键选择，回车查看消息"}
      onKeyDown={e=>{
        if (e.altKey || !["ArrowLeft","ArrowRight","Home","End","Enter"].includes(e.key)) return;
        e.preventDefault();
        const [start,end] = span;
        let index = cursor.current ?? start;
        if (index < start || index > end) index = start;
        if (e.key==="Enter") { selectDate.current(index); return; }
        if (e.key==="Home") index = start;
        if (e.key==="End") index = end;
        if (e.key==="ArrowLeft") index = Math.max(start,index-1);
        if (e.key==="ArrowRight") index = Math.min(end,index+1);
        cursor.current = index;
        chartRef.current?.dispatchAction({type:"showTip",seriesIndex:0,dataIndex:index});
      }}>
      <EChartBox height="100%" testId="trend-plot" option={option} bindChart={bind}/>
    </div>
    <TrendNavigator rows={rows} window={zoom} change={changeRange}/>
  </div>;
  if (!expanded) return view;
  // Keep the date drawer and the original-message dialog above the enlarged plot.
  return createPortal(
    <div className="ca-trend-overlay" onClick={e=>{if(e.target===e.currentTarget)setExpanded(false);}}>
      <div role="dialog" aria-label={title} className="ca-trend-large">{view}</div>
    </div>,document.querySelector('[data-testid="app-root"]')!
  );
}
