import { ChartPaint } from "./AppearancePanel";
import { ReportMoments, drawerPeriod } from "./ReportMoments";
import { ChoiceMenu } from "./ChoiceMenu";
import { Portrait } from "./Portrait";
import { useEffect, useRef, useState } from "react";
import { Check, X } from "lucide-react";
import { apiFetch } from "../api";
import {
  getCachedCrossPlatformState,
  getCachedPersonReport,
  invalidatePersonCaches,
  setCachedCrossPlatformState,
  setCachedPersonReport,
} from "../sessionCache";
import { useTheme } from "../theme";
import { ActivityHeatmaps } from "./ActivityHeatmaps";
import { DateRangeControl } from "./DateControl";
import { EChartBox } from "./EChartBox";
import { HeatmapDrawerQuery } from "./HeatmapDetailDrawer";
import { Reveal } from "./Reveal";

interface IdentityCandidate {
  conversation_id: number;
  platform: "wechat" | "qq";
  external_uid: string;
  display_name: string;
  message_count: number;
  identity_id: number | null;
  person_id: number | null;
  linked_person_name: string | null;
}

interface PersonIdentity {
  id: number;
  person_id: number;
  platform: "wechat" | "qq";
  external_uid: string;
  conversation_id: number | null;
  conversation_title: string | null;
  message_count: number;
}

interface MergedPerson {
  id: number;
  display_name: string;
  notes: string | null;
  created_at: string;
  identities: PersonIdentity[];
}

export interface CrossPlatformState {
  selectedPersonId: number | null;
  rangeMode: "all" | "year" | "custom";
  year: number | "";
  startDate: string;
  endDate: string;
}

interface CrossPlatformPanelProps {
  onOpenHeatmapDrawer?: (query: HeatmapDrawerQuery, triggerEl?: HTMLElement | null) => void;
  initialState?: CrossPlatformState | null;
  onStateChange?: (state: CrossPlatformState) => void;
}

export function CrossPlatformPanel({ onOpenHeatmapDrawer, initialState, onStateChange }: CrossPlatformPanelProps) {
  const { palette } = useTheme();
  const cachedList = getCachedCrossPlatformState<{
    candidates: IdentityCandidate[];
    persons: MergedPerson[];
    loaded: boolean;
  }>();

  const [candidates, setCandidates] = useState<IdentityCandidate[]>(cachedList?.candidates ?? []);
  const [persons, setPersons] = useState<MergedPerson[]>(cachedList?.persons ?? []);
  const [selectedPersonId, setSelectedPersonId] = useState<number | null>(
    initialState?.selectedPersonId ?? cachedList?.persons?.[0]?.id ?? null
  );
  const [personReport, setPersonReport] = useState<any>(null);

  const [displayName, setDisplayName] = useState("");
  const [filter,setFilter]=useState("");
  const [selectedCids, setSelectedCids] = useState<number[]>([]);
  const [rangeMode, setRangeMode] = useState<"all" | "year" | "custom">(initialState?.rangeMode ?? "all");
  const [year, setYear] = useState<number | "">(initialState?.year ?? "");
  const [startDate, setStartDate] = useState(initialState?.startDate ?? "");
  const [endDate, setEndDate] = useState(initialState?.endDate ?? "");
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    onStateChange?.({ selectedPersonId, rangeMode, year, startDate, endDate });
  }, [selectedPersonId, rangeMode, year, startDate, endDate, onStateChange]);

  async function refreshList() {
    try {
      const [cRes, pRes] = await Promise.all([
        apiFetch<{ items: IdentityCandidate[] }>("/identities/candidates"),
        apiFetch<{ items: MergedPerson[] }>("/persons"),
      ]);
      setCandidates(cRes.items);
      setPersons(pRes.items);
      setCachedCrossPlatformState({ candidates: cRes.items, persons: pRes.items, loaded: true });
      if (pRes.items.length > 0 && selectedPersonId === null) {
        setSelectedPersonId(pRes.items[0].id);
      }
    } catch (err) {
      setNotice(`加载跨平台好友失败: ${String(err)}`);
    }
  }

  useEffect(() => {
    if (cachedList?.loaded) return;
    refreshList();
  }, []);

  const reqSeqRef = useRef(0);

  useEffect(() => {
    if (selectedPersonId === null) {
      setPersonReport(null);
      return;
    }
    const controller = new AbortController();
    const seq = ++reqSeqRef.current;
    const qs = new URLSearchParams();
    if (rangeMode === "year" && year !== "") qs.set("year", String(year));
    if (rangeMode === "custom") {
      if (startDate) qs.set("start_date", startDate);
      if (endDate) qs.set("end_date", endDate);
    }
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    const cachedRep = getCachedPersonReport(selectedPersonId, suffix);
    if (cachedRep !== undefined) {
      setPersonReport(cachedRep);
      return () => controller.abort();
    }
    apiFetch<any>(`/reports/person/${selectedPersonId}${suffix}`, { signal: controller.signal })
      .then((res) => {
        if (controller.signal.aborted || seq !== reqSeqRef.current) return;
        setCachedPersonReport(selectedPersonId, suffix, res);
        setPersonReport(res);
      })
      .catch((err) => {
        if (controller.signal.aborted || seq !== reqSeqRef.current) return;
        setNotice(`加载跨平台报告失败: ${String(err)}`);
      });
    return () => controller.abort();
  }, [selectedPersonId, rangeMode, year, startDate, endDate]);

  function toggleCandidate(cid: number) {
    if (selectedCids.includes(cid)) {
      setSelectedCids(selectedCids.filter((x) => x !== cid));
    } else {
      setSelectedCids([...selectedCids, cid]);
    }
  }

  async function handleMerge(e: React.FormEvent) {
    e.preventDefault();
    setNotice(null);
    const chosen = candidates.filter((c) => selectedCids.includes(c.conversation_id));
    if (!displayName.trim() || chosen.length === 0) {
      setNotice("请填写合并好友名称，并至少勾选 1 个私聊身份");
      return;
    }
    try {
      const created = await apiFetch<MergedPerson>("/persons/merge", {
        method: "POST",
        body: JSON.stringify({
          display_name: displayName.trim(),
          identities: chosen.map((c) => ({ platform: c.platform, external_uid: c.external_uid })),
        }),
      });
      invalidatePersonCaches();
      setDisplayName("");
      setSelectedCids([]);
      setSelectedPersonId(created.id);
      setNotice(`已合并好友「${created.display_name}」`);
      await refreshList();
    } catch (err) {
      setNotice(`合并失败: ${String(err)}`);
    }
  }

  async function handleUnmerge(personId: number) {
    try {
      await apiFetch(`/persons/${personId}`, { method: "DELETE" });
      invalidatePersonCaches();
      if (selectedPersonId === personId) setSelectedPersonId(null);
      setNotice(`已撤销好友 #${personId} 的身份合并，原有微信与 QQ 视图保持完整独立。`);
      await refreshList();
    } catch (err) {
      setNotice(`撤销合并失败: ${String(err)}`);
    }
  }

  async function handleRemoveIdentity(personId: number, identityId: number) {
    try {
      await apiFetch(`/persons/${personId}/identities/${identityId}`, { method: "DELETE" });
      invalidatePersonCaches();
      await refreshList();
      if (selectedPersonId === personId) {
        const pRes = await apiFetch<{ items: MergedPerson[] }>("/persons");
        if (!pRes.items.some((p) => p.id === personId)) {
          setSelectedPersonId(pRes.items[0]?.id ?? null);
        } else {
          const rep = await apiFetch<any>(`/reports/person/${personId}`);
          setPersonReport(rep);
        }
      }
    } catch (err) {
      setNotice(`移除绑定失败: ${String(err)}`);
    }
  }

  const unlinkedCandidates = candidates.filter((c) => c.person_id === null);

  return (
    <div className="ca-settings-block space-y-6">
      {notice && (
        <div className="rounded-xl bg-[var(--surface-sidebar)] px-4 py-2.5 text-xs text-[var(--text-primary)]">
          {notice}
        </div>
      )}

      {/* Merge Form */}
      <form onSubmit={handleMerge} className="ca-section space-y-3.5">
        <div className="space-y-0.5">
          <h3 className="text-sm font-semibold text-[var(--text-primary)]">
            选择同一个人的账号
          </h3>
          <p className="text-xs text-[var(--text-muted)]">
            合并后可以一起查看消息，随时可撤销。
          </p>
        </div>

        {unlinkedCandidates.length>0 && <input type="search" aria-label="搜索联系人" placeholder="搜索" value={filter}
          onChange={e=>setFilter(e.target.value)} className="ca-input w-64 px-3 py-2 text-sm"/>}

        {unlinkedCandidates.length === 0 ? (
          <p className="text-xs text-[var(--text-muted)]">暂无可合并的私聊。</p>
        ) : (
          <div className="grid max-h-72 grid-cols-1 gap-1.5 overflow-auto sm:grid-cols-2">
            {unlinkedCandidates.filter(c=>(c.display_name+" "+c.external_uid).toLowerCase().includes(filter.trim().toLowerCase())).map((c) => {
              const checked = selectedCids.includes(c.conversation_id);
              return (
                <label
                  key={c.conversation_id}
                  className={`flex cursor-pointer items-center justify-between rounded-lg px-3 py-2 text-xs transition-colors ${
                    checked
                      ? "bg-[var(--surface-selected)] font-medium"
                      : "bg-[var(--surface-canvas)] hover:bg-[var(--surface-hover)]"
                  }`}
                >
                  <span className="flex min-w-0 items-center gap-2">
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleCandidate(c.conversation_id)}
                    />
                    <Portrait conversationId={c.conversation_id} size={32}/>
                    <span className="truncate font-medium text-[var(--text-primary)]">{c.display_name}</span>
                    <span className="shrink-0 text-[11px] text-[var(--text-muted)]">
                      {c.platform === "wechat" ? "微信" : "QQ"}
                    </span>
                  </span>
                  <span className="shrink-0 font-mono text-[11px] text-[var(--text-muted)]">{c.message_count} 条</span>
                </label>
              );
            })}
          </div>
        )}
        <Reveal open={selectedCids.length>0}>
          <div className="mb-3 flex flex-wrap items-center gap-2 text-sm">
            {unlinkedCandidates.filter(c=>selectedCids.includes(c.conversation_id)).map(c=>
              <button type="button" key={c.conversation_id} className="ca-btn px-2 py-1" onClick={()=>toggleCandidate(c.conversation_id)}>
                {c.display_name} · {c.platform==="wechat"?"微信":"QQ"} ×
              </button>)}
          </div>
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <input
            type="text"
            required
            value={displayName}
            onChange={(e) => setDisplayName(e.target.value)}
            aria-label="合并后的显示名"
            placeholder="显示名"
            className="ca-input w-64 px-3 py-1.5"
          />
          <button type="submit" className="ca-btn-primary px-4 py-1.5">
            合并所选身份 ({selectedCids.length})
          </button>
        </div>
        </Reveal>
      </form>

      {/* Merged Persons List */}
      {persons.length > 0 && (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          {persons.map((p) => {
            const active = p.id === selectedPersonId;
            return (
              <div
                key={p.id}
                onClick={() => setSelectedPersonId(p.id)}
                className={`cursor-pointer rounded-xl p-4 transition-colors ${
                  active
                    ? "bg-[var(--surface-selected)]"
                    : "bg-[var(--surface-sidebar)] hover:bg-[var(--surface-hover)]"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2 text-sm font-semibold text-[var(--text-primary)]">
                    {active && <Check className="h-3.5 w-3.5 shrink-0" />}
                    <span>{p.display_name}</span>
                    <span className="font-mono text-xs font-normal text-[var(--text-muted)]">#{p.id}</span>
                  </div>
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      handleUnmerge(p.id);
                    }}
                    className="ca-btn-danger px-2.5 py-1 text-xs"
                  >
                    撤销合并
                  </button>
                </div>
                <div className="mt-2.5 flex flex-wrap gap-1.5 text-xs">
                  {p.identities.map((idn) => (
                    <span
                      key={idn.id}
                      className="inline-flex items-center gap-1.5 rounded-md bg-[var(--surface-canvas)] px-2.5 py-1 text-[var(--text-primary)]"
                    >
                      <span className="text-[11px] text-[var(--text-muted)]">
                        {idn.platform === "wechat" ? "微信" : "QQ"}
                      </span>
                      <span>{idn.conversation_title || idn.external_uid}</span>
                      <span className="font-mono text-[11px] text-[var(--text-muted)]">({idn.message_count})</span>
                      <button
                        type="button"
                        title="解除此绑定"
                        onClick={(e) => {
                          e.stopPropagation();
                          handleRemoveIdentity(p.id, idn.id);
                        }}
                        className="ml-0.5 text-[var(--text-muted)] hover:text-[var(--text-danger)]"
                      >
                        <X className="h-3 w-3" />
                      </button>
                    </span>
                  ))}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Unified Cross-Platform Report */}
      {personReport && (
        <div className="space-y-5">
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl bg-[var(--surface-sidebar)] px-4 py-3">
            <div className="flex flex-wrap items-center gap-1.5 text-xs">
              <span className="mr-1 font-semibold text-[var(--text-primary)]">
                「{personReport.person.display_name}」跨平台报告：
              </span>
              {(["all", "year", "custom"] as const).map((m) => (
                <button
                  key={m}
                  type="button"
                  onClick={() => {
                    setRangeMode(m);
                    if (m === "year" && year === "" && personReport.available_years?.length > 0) {
                      setYear(personReport.available_years[personReport.available_years.length - 1]);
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
                  label="互动报告年份"
                  value={year}
                  onValueChange={v => setYear(v ? Number(v) : "")}
                  items={(personReport.available_years || []).map((y:number) => ({value:y,label:y+" 年"}))}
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
            <span className="text-xs text-[var(--text-muted)]">
              {personReport.time_range.label}
            </span>
          </div>

          <div className="ca-statline">
            <div className="rounded-xl bg-[var(--surface-sidebar)] p-4">
              <div className="text-xs text-[var(--text-muted)]">跨平台总消息</div>
              <div className="mt-1 text-2xl font-bold text-[var(--text-primary)]">{personReport.summary.total_messages}</div>
            </div>
            <div className="rounded-xl bg-[var(--surface-sidebar)] p-4">
              <div className="text-xs text-[var(--text-muted)]">微信 / QQ 消息占比</div>
              <div className="mt-1 text-lg font-semibold text-[var(--text-primary)]" title={`微信 ${personReport.summary.wechat_messages} 条 · QQ ${personReport.summary.qq_messages} 条`}>
                {personReport.summary.wechat_pct}% / {personReport.summary.qq_pct}%
              </div>
            </div>
            <div className="rounded-xl bg-[var(--surface-sidebar)] p-4">
              <div className="text-xs text-[var(--text-muted)]">共同活跃天数</div>
              <div className="mt-1 text-2xl font-bold text-[var(--text-primary)]">{personReport.summary.active_days}</div>
            </div>
            <div className="rounded-xl bg-[var(--surface-sidebar)] p-4">
              <div className="text-xs text-[var(--text-muted)]">跨平台总字数</div>
              <div className="mt-1 text-2xl font-bold text-[var(--text-primary)]">{personReport.summary.total_chars}</div>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div className="ca-section">
              <h4 className="mb-2 text-sm font-semibold text-[var(--text-primary)]">微信 vs QQ 月度消息分布 <ChartPaint chart="wxMonth"/></h4>
              <EChartBox
                option={{
                  tooltip: { trigger: "axis" },
                  legend: { data: ["微信", "QQ"], textStyle: { color: palette.text } },
                  xAxis: {
                    type: "category",
                    data: (personReport.monthly_distribution || []).map((m: any) => m.month),
                  },
                  yAxis: { type: "value" },
                  series: [
                    {
                      name: "微信",
                      type: "bar",
                      stack: "total",
                      data: (personReport.monthly_distribution || []).map((m: any) => m.wechat),
                      itemStyle: { color: palette.colors.wxMonth },
                    },
                    {
                      name: "QQ",
                      type: "bar",
                      stack: "total",
                      data: (personReport.monthly_distribution || []).map((m: any) => m.qq),
                      itemStyle: { color: palette.colors.qqMonth },
                    },
                  ],
                }}
              />
            </div>

            <div className="ca-section">
              <h4 className="mb-2 text-sm font-semibold text-[var(--text-primary)]">跨平台 24 小时活跃分布 <ChartPaint chart="wxHour"/></h4>
              <EChartBox
                option={{
                  tooltip: { trigger: "axis" },
                  legend: { data: ["微信", "QQ"], textStyle: { color: palette.text } },
                  xAxis: {
                    type: "category",
                    data: (personReport.hourly_distribution || []).map((h: any) => `${h.hour}h`),
                  },
                  yAxis: { type: "value" },
                  series: [
                    {
                      name: "微信",
                      type: "bar",
                      stack: "hr",
                      data: (personReport.hourly_distribution || []).map((h: any) => h.wechat),
                      itemStyle: { color: palette.colors.wxHour },
                    },
                    {
                      name: "QQ",
                      type: "bar",
                      stack: "hr",
                      data: (personReport.hourly_distribution || []).map((h: any) => h.qq),
                      itemStyle: { color: palette.colors.qqHour },
                    },
                  ],
                }}
              />
            </div>
          </div>

          <ActivityHeatmaps
            dailyHeatmap={personReport.daily_heatmap || []}
            weekdayHourMatrix={personReport.high_energy_analysis?.weekday_hour_matrix || []}
            selectedYear={rangeMode === "year" ? year : ""}
            onSelectDate={
              onOpenHeatmapDrawer
                ? (d, triggerEl) =>
                    onOpenHeatmapDrawer(
                      {
                        sourceKind: "person",
                        personId: personReport.person?.id ?? selectedPersonId,
                        title: `跨平台好友「${personReport.person?.display_name || "合并身份"}」`,
                        year: rangeMode === "year" ? year : "",
                        startDate: rangeMode === "custom" ? startDate : "",
                        endDate: rangeMode === "custom" ? endDate : "",
                        date: d,
                      },
                      triggerEl
                    )
                : undefined
            }
            onSelectWeekdayHour={
              onOpenHeatmapDrawer
                ? (wd, hr, triggerEl) =>
                    onOpenHeatmapDrawer(
                      {
                        sourceKind: "person",
                        personId: personReport.person?.id ?? selectedPersonId,
                        title: `跨平台好友「${personReport.person?.display_name || "合并身份"}」`,
                        year: rangeMode === "year" ? year : "",
                        startDate: rangeMode === "custom" ? startDate : "",
                        endDate: rangeMode === "custom" ? endDate : "",
                        weekday: wd,
                        hour: hr,
                      },
                      triggerEl
                    )
                : undefined
            }
          />

          {personReport.high_energy_analysis && onOpenHeatmapDrawer && (
            <ReportMoments data={personReport.high_energy_analysis} open={onOpenHeatmapDrawer}
              base={{sourceKind:"person", personId:personReport.person?.id ?? selectedPersonId,
                title:personReport.person?.display_name || "合并身份", ...drawerPeriod(personReport.time_range)}}/>
          )}
        </div>
      )}
    </div>
  );
}
