import { useTheme } from "../theme";
import { ChartPaint } from "./AppearancePanel";
import { ChoiceMenu } from "./ChoiceMenu";
import { useEffect, useMemo, useState } from "react";
import type { KeyboardEvent } from "react";

export interface DailyHeatmapPoint {
  date: string;
  count: number;
}

const WEEKDAY_LABELS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];

interface ActivityHeatmapsProps {
  dailyHeatmap: DailyHeatmapPoint[];
  weekdayHourMatrix: number[][];
  selectedYear?: number | "";
  onSelectDate?: (dateStr: string, triggerEl?: HTMLElement | null) => void;
  onSelectWeekdayHour?: (weekday: number, hour: number, triggerEl?: HTMLElement | null) => void;
}

export function ActivityHeatmaps({
  dailyHeatmap,
  weekdayHourMatrix,
  selectedYear,
  onSelectDate,
  onSelectWeekdayHour,
}: ActivityHeatmapsProps) {
  const validDaily = useMemo(
    () => dailyHeatmap.filter((d) => d.date && !String(d.date).startsWith("1970-")),
    [dailyHeatmap]
  );

  const availableCalendarYears = useMemo(() => {
    const yrs = new Set<number>();
    for (const d of validDaily) {
      const y = Number(String(d.date || "").slice(0, 4));
      if (y >= 1971 && y <= 2100) yrs.add(y);
    }
    return Array.from(yrs).sort((a, b) => a - b);
  }, [validDaily]);

  const [localYear, setLocalYear] = useState<number>(new Date().getFullYear());

  useEffect(() => {
    if (typeof selectedYear === "number" && selectedYear > 0) {
      setLocalYear(selectedYear);
    } else if (availableCalendarYears.length > 0 && !availableCalendarYears.includes(localYear)) {
      setLocalYear(availableCalendarYears[availableCalendarYears.length - 1]);
    }
  }, [selectedYear, availableCalendarYears, localYear]);

  const activeCalYear =
    typeof selectedYear === "number" && selectedYear > 0
      ? selectedYear
      : availableCalendarYears.includes(localYear)
      ? localYear
      : availableCalendarYears[availableCalendarYears.length - 1] || new Date().getFullYear();

  const yearDailyData = useMemo(() => {
    const prefix = `${activeCalYear}-`;
    return validDaily
      .filter((d) => d.date.startsWith(prefix))
      .map((d) => [d.date, d.count] as [string, number]);
  }, [validDaily, activeCalYear]);

  const [hourly, setHourly] = useState(false);
  const [hover, setHover] = useState("");
  const {panel}=useTheme();
  useEffect(()=>{
    if(panel?.key==="week" || panel?.key==="calendar"){
      setHourly(panel.key==="week");
      setHover("");
    }
  },[panel?.key]);
  const grid = useMemo(() => {
    const counts = new Map(yearDailyData);
    const slots = new Map(weekdayHourMatrix.map(([w,h,n])=>[w*24+h,n]));
    const jan = Date.UTC(activeCalYear,0,1);
    const dow = (new Date(jan).getUTCDay()+6)%7;
    const days = (Date.UTC(activeCalYear+1,0,1)-jan)/86400000;
    const columns = hourly ? 24 : Math.ceil((days+dow)/7);
    const cells = Array.from({length:hourly?168:days}, (_,i) => {
      const dt = new Date(jan+i*86400000);
      const date = dt.toISOString().slice(0,10);
      const row = hourly ? Math.floor(i/24) : (i+dow)%7;
      const col = hourly ? i%24 : Math.floor((i+dow)/7);
      const count = Number((hourly ? slots.get(i) : counts.get(date)) || 0);
      const label = (hourly ? WEEKDAY_LABELS[row]+" "+col+" 时" : date+" "+WEEKDAY_LABELS[row])+" · "+count+" 条";
      return {row,col,date,count,label,axis:hourly ? (!row && !(col%3) ? col+":00":"") : dt.getUTCDate()===1 ? (dt.getUTCMonth()+1)+"月":""};
    });
    const peak = Math.max(1,...cells.map(c=>c.count));
    return {cells,columns,peak,first:cells.find(c=>c.count===peak)};
  }, [yearDailyData,weekdayHourMatrix,hourly,activeCalYear]);

  function move(e:KeyboardEvent<HTMLButtonElement>) {
    const delta = ({ArrowLeft:[0,-1],ArrowRight:[0,1],ArrowUp:[-1,0],ArrowDown:[1,0]} as Record<string,number[]>)[e.key];
    if (!delta) return;
    e.preventDefault();
    const button=e.currentTarget;
    const row=Number(button.dataset.row),col=Number(button.dataset.col);
    for(let i=1;i<grid.columns;i++){
      const next=button.parentElement?.querySelector<HTMLButtonElement>(`button[data-row="${row+delta[0]*i}"][data-col="${col+delta[1]*i}"]:enabled`);
      if(next){button.tabIndex=-1;next.tabIndex=0;next.focus();break}
    }
  }
  return (
    <section className="ca-activity" data-heat={hourly?"week":"calendar"}>
      <div className="ca-section-header">
        <h3>聊天频率 <ChartPaint chart={hourly?"week":"calendar"}/></h3>
        {!hourly && (availableCalendarYears.length>1 && !selectedYear ?
          <ChoiceMenu  label="日历年份" value={activeCalYear} onValueChange={v =>setLocalYear(Number(v))}
            items={availableCalendarYears.map((y:number) => ({value:y,label:y+" 年"}))}
          /> : <small>{activeCalYear} 年</small>)}
        <div className="ca-segments">
          {["按日","按时段"].map((lbl,i)=><button key={lbl} type="button" data-testid={i?"heatmap-hours":"heatmap-days"} aria-pressed={!!i===hourly} onClick={()=>{setHourly(!!i);setHover("")}}>{lbl}</button>)}
        </div>
      </div>
      <div key={hourly?"hour":activeCalYear} className={"ca-grid ca-panel-enter"+(hourly?" hourly":"")} role="group"
        aria-label="消息热力图，方向键切换有消息的日期或时段，回车查看消息" data-testid={hourly?"weekday-hour-heatmap-chart":"calendar-heatmap-chart"}
        style={{gridTemplateColumns:"31px repeat("+grid.columns+", minmax(0,1fr))"}}>
        {WEEKDAY_LABELS.map((label,i)=>i%2===0 && <small key={i} style={{gridRow:i+2,gridColumn:1}}>{label}</small>)}
        {grid.cells.map(c=>c.axis && <small key={c.axis} style={{gridColumn:c.col+2,gridRow:1}}>{c.axis}</small>)}
        {grid.cells.map(c=>{
          const level = Math.ceil(Math.sqrt(c.count/grid.peak)*5);
          return <button type="button" key={hourly?c.row*24+c.col:c.date}
            aria-label={c.label} data-row={c.row} data-col={c.col}
            data-testid={hourly?"heatmap-kbd-slot-"+c.row+"-"+c.col:"heatmap-kbd-date-"+c.date}
            disabled={!c.count} tabIndex={c===grid.first?0:-1}
            style={{gridRow:c.row+2,gridColumn:c.col+2,background:`color-mix(in srgb,var(--heat) ${level*20}%,var(--chart-empty))`}}
            onMouseEnter={()=>setHover(c.label)} onMouseLeave={()=>setHover("")} onFocus={()=>setHover(c.label)} onBlur={()=>setHover("")}
            onKeyDown={move} onClick={e=>hourly?onSelectWeekdayHour?.(c.row,c.col,e.currentTarget):onSelectDate?.(c.date,e.currentTarget)} />;
        })}
      </div>
      <div className="ca-legend"><span>{hover || (!grid.first ? "这段时间没有消息":"")}</span>少
        {[0,20,40,60,80,100].map(n=><i key={n} style={{background:`color-mix(in srgb,var(--heat) ${n}%,var(--chart-empty))`}}/>)}多
      </div>
    </section>
  );
}
