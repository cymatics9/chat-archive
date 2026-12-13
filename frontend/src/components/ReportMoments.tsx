import { ChartPaint } from "./AppearancePanel";
import { ChevronRight } from "lucide-react";
import type { HeatmapDrawerQuery } from "./HeatmapDetailDrawer";
import type { Range } from "./ReportDrilldown";
import { Portrait } from "./Portrait";
import "./moments.css";

type Peak = {hour:number;count:number;pct:number};
type Burst = {
  window_start_ms:number; window_end_ms:number;
  window_start_local:string; window_end_local:string;
  message_count:number; participants:number; preview:string[];
};
type Speaker = {sender_uid:string; display_name:string; message_count:number};
export type OpenMessages = (query:HeatmapDrawerQuery, trigger?:HTMLElement | null) => void;

// Use the range that produced the visible report, including a partial first/last month.
export function drawerPeriod(range:Range, month?:string) {
  if (!month) return range.year ? {year:range.year} :
    {startDate:range.start_date || undefined, endDate:range.end_date || undefined};
  const [year, m] = month.split("-").map(Number);
  const start = month + "-01";
  const end = new Date(Date.UTC(year,m,0)).toISOString().slice(0,10);
  return {startDate:range.start_date && range.start_date>start ? range.start_date : start,
          endDate:range.end_date && range.end_date<end ? range.end_date : end};
}

export function ReportMoments({data,base,open}:{
  data:{peak_hours:Peak[];burst_windows:Burst[]};base:HeatmapDrawerQuery;open:OpenMessages;
}) {
  const peaks = data.peak_hours || [];
  const bursts = data.burst_windows || [];
  if (!peaks.length && !bursts.length) return null;
  return <section className="ca-section ca-moments min-w-0">
    <h3>活跃时段</h3>
    <div className="ca-peaks">
      {peaks.map(p=><button type="button" key={p.hour} data-testid="peak-hour" data-count={p.count}
        title={"查看每天 "+p.hour+" 点的消息 · 占 "+p.pct+"%"}
        onClick={e=>open({...base,hour:p.hour},e.currentTarget)}>
        <strong>{String(p.hour).padStart(2,"0")}:00</strong>
        <small>{p.count.toLocaleString()} 条</small>
      </button>)}
    </div>
    <h4>消息最密集的时段</h4>
    <div className="ca-bursts">
      {bursts.map(b=><button key={b.window_start_ms} type="button" data-testid="burst-window"
        data-count={b.message_count} title="查看这段时间的消息"
        onClick={e=>open({...base,windowStartMs:b.window_start_ms,windowEndMs:b.window_end_ms},e.currentTarget)}>
        <span>
          <strong>{b.window_start_local}–{b.window_end_local.slice(11)}</strong>
          {b.preview.length>0 && <small>{b.preview.join("　")}</small>}
        </span>
        <span className="ca-moment-total">{b.message_count.toLocaleString()} 条
          {!!b.participants && <small>{b.participants} 人</small>}
        </span>
        <ChevronRight size={15} aria-hidden/>
      </button>)}
    </div>
  </section>;
}

export function SpeakerRanking({speakers,base,open}:{
  speakers:Speaker[];base:HeatmapDrawerQuery;open:OpenMessages;
}) {
  if (!speakers?.length) return null;
  return <section className="ca-section ca-moments min-w-0">
    <h3>发言排行 <ChartPaint chart="speakers"/></h3>
    <div className="ca-speakers">
      {speakers.map(s=><button key={s.sender_uid} type="button" data-testid="rank-speaker"
        data-count={s.message_count} title={"查看"+s.display_name+"的发言"}
        onClick={e=>open({...base,senderUid:s.sender_uid,title:s.display_name+" · "+base.title},e.currentTarget)}>
        <Portrait conversationId={base.conversationId!} senderUid={s.sender_uid} size={28}/>
        <span className="ca-speaker-name">{s.display_name}</span>
        <span className="ca-speaker-meter" aria-hidden><i style={{width:(100*s.message_count/speakers[0].message_count)+"%"}}/></span>
        <span className="ca-moment-total">{s.message_count.toLocaleString()}</span>
        <ChevronRight size={15} aria-hidden/>
      </button>)}
    </div>
  </section>;
}
