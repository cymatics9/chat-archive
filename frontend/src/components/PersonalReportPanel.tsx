import { ChartPaint } from "./AppearancePanel";
import { pieColor } from "../appearance";
import { ReportMoments, drawerPeriod } from "./ReportMoments";
import { ActivityTrend } from "./ActivityTrend";
import { ChoiceMenu } from "./ChoiceMenu";
import { WordBars, dates, type Jump } from "./ReportDrilldown";
import { ChevronDown, MessagesSquare } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { motion } from "motion/react";
import { apiFetch } from "../api";
import { getCachedPersonalReport, setCachedPersonalReport } from "../sessionCache";
import { ActivityHeatmaps } from "./ActivityHeatmaps";
import { DateRangeControl } from "./DateControl";
import { EChartBox } from "./EChartBox";
import { HeatmapDrawerQuery } from "./HeatmapDetailDrawer";
import { Reveal } from "./Reveal";
import { useTheme } from "../theme";

type RangeMode = "all" | "year" | "custom";

export interface PersonalReportState {
  platformFilter: "" | "wechat" | "qq";
  scope: "self" | "all";
  ids: number[];
  rangeMode: RangeMode;
  selectedYear: number | "";
  startDate: string;
  endDate: string;
}

interface PersonalReportPanelProps {
  jump: Jump;
  modeSelector: React.ReactNode;
  conversations: Array<{ id: number; title: string; platform: string; chat_type: string }>;
  onOpenHeatmapDrawer: (query: HeatmapDrawerQuery, triggerEl?: HTMLElement | null) => void;
  onOpenConversation: (conversationId: number) => void;
  initialState?: PersonalReportState | null;
  onStateChange?: (state: PersonalReportState) => void;
  mergeVariants?: boolean;
  onToggleMergeVariants?: (next: boolean) => void;
  variantRev?: number;
  dataRev?: number;
  onVariantsUpdated?: () => void;
}

const MSG_TYPE_LABELS: Record<string, string> = {
  text: "文本",
  image: "图片",
  voice: "语音",
  video: "视频",
  sticker: "表情",
  file: "文件",
  link: "链接/卡片",
  forward: "合并转发",
  system: "系统/通知",
  other: "其他",
};

export function PersonalReportPanel({
  modeSelector, conversations, jump,
  onOpenHeatmapDrawer,
  onOpenConversation,
  initialState,
  onStateChange,
  mergeVariants = true,
  onToggleMergeVariants,
  variantRev = 0,
  dataRev = 0,
  onVariantsUpdated,
}: PersonalReportPanelProps) {
  const [platformFilter, setPlatformFilter] = useState<"" | "wechat" | "qq">(initialState?.platformFilter ?? "");
  const [scope, setScope] = useState<"self" | "all">(initialState?.scope ?? "self");
  const [ids, setIds] = useState<number[]>(initialState?.ids ?? []);
  const [draft, setDraft] = useState<number[]>(initialState?.ids ?? []);
  const [keyword, setKeyword] = useState("");
  const [picking, setPicking] = useState(false);
  const onlyChat = ids.length === 1 ? conversations.find(c => c.id === ids[0]) : undefined;
  const matching = conversations.filter(c => c.title.toLowerCase().includes(keyword.trim().toLowerCase()));
  const [rangeMode, setRangeMode] = useState<RangeMode>(initialState?.rangeMode ?? "all");
  const [selectedYear, setSelectedYear] = useState<number | "">(initialState?.selectedYear ?? "");
  const [startDate, setStartDate] = useState(initialState?.startDate ?? "");
  const [endDate, setEndDate] = useState(initialState?.endDate ?? "");
  const [data, setData] = useState<any>(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    onStateChange?.({ platformFilter, scope, ids, rangeMode, selectedYear, startDate, endDate });
  }, [platformFilter, scope, ids, rangeMode, selectedYear, startDate, endDate, onStateChange]);

  const reqSeqRef = useRef(0);

  useEffect(() => {
    const controller = new AbortController();
    const seq = ++reqSeqRef.current;
    setErr(null);

    const params = new URLSearchParams({scope});
    if (mergeVariants) params.set("merge_variants", "true");
    ids.forEach(id => params.append("conversation_ids", String(id)));
    if (platformFilter) params.set("platform", platformFilter);
    if (rangeMode === "year" && selectedYear !== "") {
      params.set("year", String(selectedYear));
    } else if (rangeMode === "custom") {
      if (startDate) params.set("start_date", startDate);
      if (endDate) params.set("end_date", endDate);
    }
    const qs = params.toString();
    const cached = getCachedPersonalReport(qs, variantRev);
    if (cached !== undefined) {
      setData(cached);
      setLoading(false);
      return () => controller.abort();
    }

    setLoading(true);
    apiFetch<any>(`/reports/personal${qs ? `?${qs}` : ""}`, { signal: controller.signal })
      .then((res) => {
        if (controller.signal.aborted || seq !== reqSeqRef.current) return;
        setCachedPersonalReport(qs, variantRev, res);
        setData(res);
      })
      .catch((e) => {
        if (controller.signal.aborted || seq !== reqSeqRef.current) return;
        setErr(String(e));
      })
      .finally(() => {
        if (!controller.signal.aborted && seq === reqSeqRef.current) {
          setLoading(false);
        }
      });

    return () => controller.abort();
  }, [scope, ids, platformFilter, rangeMode, selectedYear, startDate, endDate, mergeVariants, variantRev, dataRev]);

  const { palette } = useTheme();

  const msgTypesEntries = Object.entries(data?.summary?.msg_type_distribution || {}).map(
    ([k, v]) => ({ itemStyle:{color:pieColor(palette.colors,k)}, name: MSG_TYPE_LABELS[k] || k, value: Number(v || 0) })
  );

  const scopeLabel = [
    scope === "self" ? "我发出的" : "全部消息",
    platformFilter === "wechat" ? "微信" : platformFilter === "qq" ? "QQ" : "全平台",
    ids.length ? `${ids.length} 个会话` : "全部会话",
  ].join(" · ");

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        {modeSelector}
        <div className="ca-report-scope">
        <div role="group" aria-label="统计范围">
          {(["self", "all"] as const).map(v => <button key={v} type="button"
            aria-pressed={scope === v} data-testid={"personal-" + v} onClick={() => setScope(v)}>
            {v === "self" ? "只看我发的" : "全部消息"}
          </button>)}
        </div>
        <button type="button" aria-expanded={picking} data-testid="choose-chats"
          onClick={() => { setDraft(ids); setKeyword(""); setPicking(!picking); }}
          className="inline-flex items-center gap-2">
          <MessagesSquare size={16}/>
          <span className="max-w-40 truncate">{onlyChat?.title || (ids.length ? "已选 " + ids.length + " 个会话" : "全部会话")}</span>
          <ChevronDown size={14} className={picking ? "rotate-180 transition-transform" : "transition-transform"}/>
        </button>
        </div>
      </div>
      <Reveal open={picking}>
        <section className="ca-section space-y-2" onKeyDown={e => { if (e.key === "Escape") setPicking(false); }}>
          <div className="flex items-center gap-2 text-xs">
            <input className="ca-input min-w-0 flex-1 px-3 py-1.5" aria-label="筛选会话" placeholder="搜索会话"
              value={keyword} onChange={e => setKeyword(e.target.value)}/>
            <button type="button" className="ca-btn px-3 py-1.5" onClick={() => {
              setIds([]); setPicking(false);
            }}>全部会话</button>
            <button type="button" className="ca-btn-primary px-3 py-1.5" data-testid="apply-chats"
              disabled={!draft.length} onClick={() => { setIds(draft); if (platformFilter && !conversations.some(c => draft.includes(c.id) && c.platform === platformFilter)) setPlatformFilter(""); setPicking(false); }}>应用{draft.length ? " · " + draft.length : ""}</button>
          </div>
          <div className="ca-chat-picker">
            {matching.map(c => <label key={c.id}>
              <input type="checkbox" checked={draft.includes(c.id)} onChange={e => {
                const add = e.target.checked;
                setDraft(prev => add ? [...prev, c.id] : prev.filter(id => id !== c.id));
              }}/>
              <span className="truncate">{c.title}</span>
              <small>{c.platform === "wechat" ? "微信" : "QQ"} · {c.chat_type === "group" ? "群聊" : "私聊"}</small>
            </label>)}
            {!matching.length && <small>没有匹配的会话</small>}
          </div>
        </section>
      </Reveal>

      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl bg-[var(--surface-sidebar)] px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-1">
          {([
            ["", "全部平台"],
            ["wechat", "微信"],
            ["qq", "QQ"],
          ] as const).map(([val, label]) => {
            const active = platformFilter === val;
            return (
              <button
                key={val || "all"}
                type="button"
                onClick={() => {
                  setPlatformFilter(val);
                }}
                className={`relative rounded-lg px-3 py-1 text-xs font-medium transition-colors ${
                  active
                    ? "font-semibold text-[var(--text-primary)]"
                    : "text-[var(--text-secondary)] hover:bg-[var(--surface-hover)] hover:text-[var(--text-primary)]"
                }`}
              >
                {active && (
                  <motion.span
                    layoutId="personal-plat-pill"
                    className="absolute inset-0 rounded-lg bg-[var(--surface-selected)]"
                    transition={{ type: "spring", bounce: 0.2, duration: 0.24 }}
                  />
                )}
                <span className="relative z-10">{label}</span>
              </button>
            );
          })}
        </div>

        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          {(["all", "year", "custom"] as RangeMode[]).map((m) => (
            <button
              key={m}
              type="button"
              onClick={() => {
                setRangeMode(m);
                if (m === "year" && selectedYear === "") {
                  setSelectedYear(data?.available_years?.at(-1) ?? new Date().getFullYear());
                }
              }}
              className={`rounded-lg px-2.5 py-1 font-medium transition-colors ${
                rangeMode === m
                  ? "bg-[var(--surface-selected)] font-semibold text-[var(--text-primary)]"
                  : "text-[var(--text-secondary)] hover:bg-[var(--surface-hover)]"
              }`}
            >
              {m === "all" && "全时段"}
              {m === "year" && "按年份"}
              {m === "custom" && "自定义日期"}
            </button>
          ))}
          <Reveal inline open={rangeMode === "year"}>
            <ChoiceMenu
              label="个人报告年份"
              value={selectedYear}
              onValueChange={v => setSelectedYear(v ? Number(v) : "")}
              items={Array.from(new Set<number>([...(data?.available_years || []), ...(selectedYear ? [selectedYear] : [])])).sort().map((y:number) => ({value:y,label:y+" 年"}))}
            />
          </Reveal>
          <Reveal inline open={rangeMode === "custom"}>
            <DateRangeControl
              start={startDate}
              end={endDate}
              onStartChange={setStartDate}
              onEndChange={setEndDate}
            />
          </Reveal>
        </div>
      </div>

      {err && (
        <div className="rounded-xl bg-[var(--surface-danger-soft)] px-4 py-2 text-xs text-[var(--text-danger)]">
          {err}
        </div>
      )}
      {!data && loading && <div role="status" className="text-xs text-[var(--text-muted)]">统计中…</div>}
      {!loading && !err && data?.summary.total_messages === 0 && (
        <div className="py-12 text-center text-sm text-[var(--text-muted)]">
          {scope === "self" ? "当前范围内没有我发出的消息" : "当前范围内没有消息"}
        </div>
      )}
      {data && data.summary.total_messages > 0 && !err && (
        <div aria-busy={loading} ref={node => { if (node) node.inert = loading; }}
          className={`space-y-5 transition-opacity ${loading ? "opacity-40" : ""}`}>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
            <div className="rounded-xl bg-[var(--surface-sidebar)] px-4 py-3.5">
              <div className="text-xs text-[var(--text-muted)]">{data.scope === "self" ? "我发出的消息" : "全部消息"}</div>
              <div data-testid="personal-total" className="mt-1 text-2xl font-bold text-[var(--text-primary)]">{data.summary.total_messages}</div>
              {(data.summary.unknown_time_messages ?? 0) > 0 && (
                <div className="mt-0.5 text-[11px] text-[var(--text-muted)]">
                  含时间未知 {data.summary.unknown_time_messages} 条
                </div>
              )}
            </div>
            <div className="rounded-xl bg-[var(--surface-sidebar)] px-4 py-3.5">
              <div className="text-xs text-[var(--text-muted)]">{data.scope === "self" ? "发出字数" : "我发出的 / 占比"}</div>
              <div className="mt-1 text-xl font-bold text-[var(--text-primary)]">
                {data.scope === "self" ? data.summary.total_chars : <>
                  {data.summary.self_messages} <span className="text-xs font-normal text-[var(--text-muted)]">({data.summary.self_pct}%)</span>
                </>}
              </div>
            </div>
            <div className="rounded-xl bg-[var(--surface-sidebar)] px-4 py-3.5">
              <div className="text-xs text-[var(--text-muted)]">活跃天数</div>
              <div className="mt-1 text-2xl font-bold text-[var(--text-primary)]">{data.summary.active_days}</div>
            </div>
            <div className="rounded-xl bg-[var(--surface-sidebar)] px-4 py-3.5">
              <div className="text-xs text-[var(--text-muted)]">会话 (私 / 群)</div>
              <div className="mt-1 text-xl font-bold text-[var(--text-primary)]">
                {data.summary.conversation_count}{" "}
                <span className="text-xs font-normal text-[var(--text-muted)]">
                  ({data.summary.private_conversation_count}/{data.summary.group_conversation_count})
                </span>
              </div>
            </div>
            <div className="rounded-xl bg-[var(--surface-sidebar)] px-4 py-3.5">
              <div className="text-xs text-[var(--text-muted)]">媒体附件</div>
              <div className="mt-1 text-2xl font-bold text-[var(--text-primary)]">{data.summary.media_attachments}</div>
            </div>
          </div>

          <ActivityHeatmaps
            dailyHeatmap={data.daily_heatmap || []}
            weekdayHourMatrix={data.high_energy_analysis?.weekday_hour_matrix || []}
            selectedYear={rangeMode === "year" ? selectedYear : ""}
            onSelectDate={(dateStr, triggerEl) =>
              onOpenHeatmapDrawer(
                {
                  sourceKind: "personal",
                  title: `个人报告 · ${scopeLabel}`,
                  platform: platformFilter, scope, conversationIds: ids,
                  year: rangeMode === "year" ? selectedYear : "",
                  startDate: rangeMode === "custom" ? startDate : "",
                  endDate: rangeMode === "custom" ? endDate : "",
                  date: dateStr,
                },
                triggerEl
              )
            }
            onSelectWeekdayHour={(wd, hr, triggerEl) =>
              onOpenHeatmapDrawer(
                {
                  sourceKind: "personal",
                  title: `个人报告 · ${scopeLabel}`,
                  platform: platformFilter, scope, conversationIds: ids,
                  year: rangeMode === "year" ? selectedYear : "",
                  startDate: rangeMode === "custom" ? startDate : "",
                  endDate: rangeMode === "custom" ? endDate : "",
                  weekday: wd,
                  hour: hr,
                },
                triggerEl
              )
            }
          />

          {data.high_energy_analysis && <ReportMoments data={data.high_energy_analysis} open={onOpenHeatmapDrawer}
            base={{sourceKind:"personal", title:data.scope==="self"?"我的发言":"全部发言",
              platform:platformFilter, scope:data.scope, conversationIds:ids, ...drawerPeriod(data.time_range)}}/>}


          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
            <ActivityTrend daily={data.daily_heatmap} monthly={data.monthly_distribution}
              range={data.time_range} yearly={rangeMode === "year"} open={onOpenHeatmapDrawer}
              base={{sourceKind:"personal", title:data.scope==="self"?"我的发言":"全部发言",
                platform:platformFilter, scope:data.scope, conversationIds:ids}}/>

            <div className="ca-section">
              <h3 className="mb-2 text-sm font-semibold text-[var(--text-primary)]">消息类型分布 <ChartPaint chart="text"/></h3>
              <EChartBox
                option={{
                  tooltip: { trigger: "item" },
                  series: [
                    {
                      type: "pie",
                      radius: ["40%", "70%"],
                      label: { color: palette.text },
                      data: msgTypesEntries,
                    },
                  ],
                }}
              />
            </div>

            <WordBars words={data.top_words || []} filter={{
              ...dates(data.time_range), scope:data.scope, platform:platformFilter, conversation_ids:ids.length?ids:undefined
            }} jump={jump}
              mergeVariants={mergeVariants} onToggleMergeVariants={onToggleMergeVariants} onVariantsUpdated={onVariantsUpdated}/>
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div className="ca-section">
              <h3 className="mb-3 text-sm font-semibold text-[var(--text-primary)]">常联系的好友</h3>
              <div className="max-h-64 overflow-y-auto text-xs">
                {(data.top_private_chats || []).length === 0 ? (
                  <div className="text-[var(--text-muted)]">暂无私聊记录</div>
                ) : (
                  <table className="w-full text-left">
                    <thead className="text-[var(--text-muted)]">
                      <tr>
                        <th className="px-2 py-1.5 font-medium">好友</th>
                        <th className="px-2 py-1.5 font-medium">平台</th>
                        <th className="px-2 py-1.5 font-medium">{data.scope === "self" ? "我发出的" : "全部消息"}</th>
                        <th className="px-2 py-1.5 font-medium">我/对方</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(data.top_private_chats || []).map((c: any) => (
                        <tr
                          key={c.conversation_id}
                          onClick={() => onOpenConversation(c.conversation_id)}
                          className="cursor-pointer transition-colors hover:bg-[var(--surface-hover)]"
                        >
                          <td className="rounded-l-lg px-2 py-2 font-medium text-[var(--text-primary)]">{c.title}</td>
                          <td className="px-2 py-2 text-[var(--text-secondary)]">{c.platform === "wechat" ? "微信" : "QQ"}</td>
                          <td className="px-2 py-2 font-mono text-[var(--text-primary)]">{c.message_count}</td>
                          {data.scope === "all" && <td className="rounded-r-lg px-2 py-2 font-mono text-[var(--text-muted)]">
                            {c.self_messages}/{c.peer_messages}
                          </td>}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            </div>

            <div className="ca-section">
              <h3 className="mb-3 text-sm font-semibold text-[var(--text-primary)]">活跃群聊</h3>
              <div className="max-h-64 overflow-y-auto text-xs">
                {(data.top_group_chats || []).length === 0 ? (
                  <div className="text-[var(--text-muted)]">暂无群聊记录</div>
                ) : (
                  <table className="w-full text-left">
                    <thead className="text-[var(--text-muted)]">
                      <tr>
                        <th className="px-2 py-1.5 font-medium">群聊名称</th>
                        <th className="px-2 py-1.5 font-medium">平台</th>
                        <th className="px-2 py-1.5 font-medium">{data.scope === "self" ? "我发出的" : "全部消息"}</th>
                        <th className="px-2 py-1.5 font-medium">我发言</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(data.top_group_chats || []).map((c: any) => (
                        <tr
                          key={c.conversation_id}
                          onClick={() => onOpenConversation(c.conversation_id)}
                          className="cursor-pointer transition-colors hover:bg-[var(--surface-hover)]"
                        >
                          <td className="rounded-l-lg px-2 py-2 font-medium text-[var(--text-primary)]">{c.title}</td>
                          <td className="px-2 py-2 text-[var(--text-secondary)]">{c.platform === "wechat" ? "微信" : "QQ"}</td>
                          <td className="px-2 py-2 font-mono text-[var(--text-primary)]">{c.message_count}</td>
                          {data.scope === "all" && <td className="rounded-r-lg px-2 py-2 font-mono text-[var(--text-muted)]">{c.self_messages}</td>}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
