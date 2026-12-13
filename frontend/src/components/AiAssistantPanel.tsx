import { ChoiceMenu } from "./ChoiceMenu";
import { useEffect, useState } from "react";
import { apiFetch } from "../api";
import { getCachedAiMeta, setCachedAiMeta } from "../sessionCache";
import { DateControl } from "./DateControl";
import { Reveal } from "./Reveal";
import { StatusIndicator } from "./UiPrimitives";

interface AiConfig {
  enabled: boolean;
  provider_mode: "local" | "cloud";
  local_base_url: string;
  local_model: string;
  cloud_base_url: string;
  cloud_model: string;
  has_cloud_api_key: boolean;
  cloud_api_key_masked: string;
  temperature: number;
  max_context_messages: number;
}

interface CitationItem {
  message_id: number;
  conversation_id: number;
  conversation_title: string;
  platform: string;
  sender_name: string;
  timestamp_local: string;
  content_text: string;
}

interface PreviewPayload {
  ai_enabled: boolean;
  provider_mode: string;
  endpoint_url: string;
  model: string;
  task_type: string;
  requires_confirmation: boolean;
  confirm_token: string | null;
  message_count: number;
  char_count: number;
  prompt_preview: string;
}

export interface AiPanelState {
  taskType: "daily_digest" | "annual_summary" | "semantic_qa";
  scopeKind: "conv" | "person" | "all";
  convId: number;
  personId: number;
  dateStr: string;
  year: number | "";
  question: string;
  result: {
    answer: string;
    model: string;
    provider_mode: string;
    elapsed_ms: number;
    citations: CitationItem[];
  } | null;
  contextModal: {
    target_message_id?: number;
    conversation_title: string;
    platform: string;
    conversation_id: number;
    items: Array<{ id: number; sender_name_snapshot: string; timestamp_ms: number; content_text: string; is_target: boolean }>;
  } | null;
}

interface Props {
  conversations: Array<{
    id: number;
    platform: string;
    chat_type: string;
    title: string;
    available_years?: number[];
  }>;
  onJumpConversation: (conversationId: number) => void;
  onJumpMessage?: (hit: { id: number; conversation_id: number }) => void;
  initialState?: AiPanelState | null;
  onStateChange?: (state: AiPanelState) => void;
}

export function AiAssistantPanel({ conversations, onJumpConversation, onJumpMessage, initialState, onStateChange }: Props) {
  const cachedMeta = getCachedAiMeta<{ cfg: AiConfig | null; persons: Array<{ id: number; display_name: string }>; loaded: boolean }>();
  const [configOpen,setConfigOpen]=useState(false);
  const [cfg, setCfg] = useState<AiConfig | null>(cachedMeta?.cfg ?? null);
  const [cloudApiKeyInput, setCloudApiKeyInput] = useState("");
  const [localHealth, setLocalHealth] = useState<{ reachable: boolean; models: string[]; error?: string | null } | null>(null);
  const [persons, setPersons] = useState<Array<{ id: number; display_name: string }>>(cachedMeta?.persons ?? []);

  const [taskType, setTaskType] = useState<"daily_digest" | "annual_summary" | "semantic_qa">(initialState?.taskType ?? "semantic_qa");
  const [scopeKind, setScopeKind] = useState<"conv" | "person" | "all">(initialState?.scopeKind ?? "conv");
  const [convId, setConvId] = useState<number>(initialState?.convId ?? (conversations[0]?.id || 1));
  const [personId, setPersonId] = useState<number>(initialState?.personId ?? (cachedMeta?.persons?.[0]?.id || 1));
  const [dateStr, setDateStr] = useState(
    initialState?.dateStr ?? new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10)
  );
  const [year, setYear] = useState<number | "">(initialState?.year ?? "");
  const [question, setQuestion] = useState(initialState?.question ?? "");

  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [result, setResult] = useState<AiPanelState["result"]>(initialState?.result ?? null);

  const [pendingConfirm, setPendingConfirm] = useState<{
    preview: PreviewPayload;
    task_type: string;
    params: Record<string, any>;
  } | null>(null);

  const [contextModal, setContextModal] = useState<AiPanelState["contextModal"]>(initialState?.contextModal ?? null);

  useEffect(() => {
    onStateChange?.({ taskType, scopeKind, convId, personId, dateStr, year, question, result, contextModal });
  }, [taskType, scopeKind, convId, personId, dateStr, year, question, result, contextModal, onStateChange]);

  async function loadAll() {
    try {
      const [cRes, pRes] = await Promise.all([
        apiFetch<{ config: AiConfig }>("/ai/config"),
        apiFetch<{ items: Array<{ id: number; display_name: string }> }>("/persons"),
      ]);
      setCfg(cRes.config);
      setPersons(pRes.items);
      setCachedAiMeta({ cfg: cRes.config, persons: pRes.items, loaded: true });
      if (pRes.items.length > 0) {
        setPersonId((prev) => (pRes.items.some((p) => p.id === prev) ? prev : pRes.items[0].id));
      }
    } catch (err) {
      setNotice(`加载 AI 配置失败: ${String(err)}`);
    }
  }

  useEffect(() => {
    if (cachedMeta?.loaded) return;
    loadAll();
  }, []);

  useEffect(() => {
    if (conversations.length > 0 && !conversations.some((c) => c.id === convId)) {
      setConvId(conversations[0].id);
    }
  }, [conversations, convId]);

  async function handleSaveConfig(e: React.FormEvent) {
    e.preventDefault();
    if (!cfg) return;
    setNotice(null);
    try {
      const res = await apiFetch<{ config: AiConfig }>("/ai/config", {
        method: "PUT",
        body: JSON.stringify({
          enabled: cfg.enabled,
          provider_mode: cfg.provider_mode,
          local_base_url: cfg.local_base_url,
          local_model: cfg.local_model,
          cloud_base_url: cfg.cloud_base_url,
          cloud_model: cfg.cloud_model,
          cloud_api_key: cloudApiKeyInput.trim() || undefined,
          max_context_messages: cfg.max_context_messages,
        }),
      });
      setCfg(res.config);
      setCachedAiMeta({ cfg: res.config, persons, loaded: true });
      setCloudApiKeyInput("");
      setNotice("AI 设置已保存。");
    } catch (err) {
      setNotice(`保存设置失败: ${String(err)}`);
    }
  }

  async function handleProbeLocal() {
    try {
      const res = await apiFetch<{ reachable: boolean; models: string[]; error?: string | null }>("/ai/local-health");
      setLocalHealth(res);
    } catch (err) {
      setLocalHealth({ reachable: false, models: [], error: String(err) });
    }
  }

  function buildTaskParams(): Record<string, any> {
    if (taskType === "daily_digest") {
      return { conversation_id: convId, date: dateStr };
    }
    const base: Record<string, any> = {};
    if (scopeKind === "conv") base.conversation_id = convId;
    else if (scopeKind === "person") base.person_id = personId;
    if (year !== "") base.year = Number(year);
    if (taskType === "semantic_qa") base.question = question.trim();
    return base;
  }

  async function handleRunTask(e: React.FormEvent) {
    e.preventDefault();
    if (taskType === "semantic_qa" && !question.trim()) {
      setNotice("请输入问题。");
      return;
    }
    if (!cfg?.enabled) {
      setNotice("AI 当前处于关闭状态（归档、搜索和基础统计仍可正常使用）。如需使用请先勾选开启 AI 并保存设置。");
      return;
    }
    setNotice(null);
    setBusy(true);
    const params = buildTaskParams();
    try {
      const preview = await apiFetch<PreviewPayload>("/ai/preview", {
        method: "POST",
        body: JSON.stringify({ task_type: taskType, params }),
      });
      if (preview.requires_confirmation) {
        setPendingConfirm({ preview, task_type: taskType, params });
        setBusy(false);
        return;
      }
      const res = await apiFetch<any>("/ai/execute", {
        method: "POST",
        body: JSON.stringify({ task_type: taskType, params }),
      });
      setResult(res);
    } catch (err) {
      setNotice(`执行失败: ${String(err)}`);
    } finally {
      setBusy(false);
    }
  }

  async function handleConfirmCloudSend() {
    if (!pendingConfirm) return;
    setBusy(true);
    setNotice(null);
    try {
      const res = await apiFetch<any>("/ai/execute", {
        method: "POST",
        body: JSON.stringify({
          task_type: pendingConfirm.task_type,
          params: pendingConfirm.params,
          confirm_token: pendingConfirm.preview.confirm_token,
          user_confirmed: true,
        }),
      });
      setPendingConfirm(null);
      setResult(res);
    } catch (err) {
      setPendingConfirm(null);
      setNotice(`云端请求失败: ${String(err)}`);
    } finally {
      setBusy(false);
    }
  }

  async function openCitationContext(msgId: number) {
    try {
      const ctx = await apiFetch<any>(`/messages/${msgId}/context?window=4`);
      setContextModal(ctx);
    } catch (err) {
      setNotice(`定位原消息上下文失败: ${String(err)}`);
    }
  }

  return (
    <div className="ca-settings-block space-y-6">
      <div>
        <div className="ca-section-header ca-ai-header">
          <h3>{!cfg ? "AI" : cfg.enabled ? (cfg.provider_mode==="local"?"本地问答":"云端问答") : "AI 未启用"}</h3>
          {cfg?.enabled && <small className="min-w-0 truncate">{cfg.provider_mode==="local"?cfg.local_model:cfg.cloud_model}</small>}
          <button className="ca-btn ml-auto px-3 py-2 text-sm" type="button" data-testid="ai-config-toggle" disabled={!cfg} aria-expanded={configOpen} onClick={()=>setConfigOpen(v=>!v)}>{configOpen?"收起设置":"模型设置"}</button>
        </div>
        <Reveal open={configOpen}>
        {cfg && (
        <form onSubmit={handleSaveConfig} className="ca-section space-y-3.5 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <label className="inline-flex cursor-pointer items-center gap-2 text-sm font-semibold text-[var(--text-primary)]">
              <input
                type="checkbox"
                checked={cfg.enabled}
                onChange={(e) => setCfg({ ...cfg, enabled: e.target.checked })}
              />
              启用 AI 洞察与问答
            </label>
            <div className="flex items-center gap-2">
            {cfg.provider_mode==="local" && <button type="button" onClick={handleProbeLocal} className="ca-btn px-3 py-1.5 text-xs">测试连接</button>}
              <button type="submit" className="ca-btn-primary px-3.5 py-1.5 text-xs">
                保存 AI 配置
              </button>
            </div>
          </div>

          {localHealth && (
            <StatusIndicator dot={localHealth.reachable ? "ok" : "warn"}>
              {localHealth.reachable
                ? `本地服务在线 · 可用模型: ${localHealth.models.join(", ") || "已连接"}`
                : `本地服务未连接: ${localHealth.error}`}
            </StatusIndicator>
          )}

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <label className="block">
              <span className="font-medium text-[var(--text-secondary)]">推理模式</span>
              <ChoiceMenu
                value={cfg.provider_mode}
                onValueChange={v => setCfg({ ...cfg, provider_mode: v as "local" | "cloud" })}
                className="mt-1 w-full"
                label="推理模式" items={[{value:"local",label:"本地模型（仅限 127.0.0.1 / localhost）"},{value:"cloud",label:"云端模型（发送实际聊天前每次确认）"}]}
              />
            </label>

            {cfg.provider_mode === "local" ? (
              <div key="local" className="contents">
                <label className="block ca-panel-enter">
                  <span className="font-medium text-[var(--text-secondary)]">本地接口地址</span>
                  <input
                    type="text"
                    value={cfg.local_base_url}
                    onChange={(e) => setCfg({ ...cfg, local_base_url: e.target.value })}
                    className="ca-input mt-1 w-full px-2.5 py-1.5 text-xs"
                  />
                </label>
                <label className="block ca-panel-enter">
                  <span className="font-medium text-[var(--text-secondary)]">本地模型名</span>
                  <input
                    type="text"
                    value={cfg.local_model}
                    onChange={(e) => setCfg({ ...cfg, local_model: e.target.value })}
                    className="ca-input mt-1 w-full px-2.5 py-1.5 text-xs"
                  />
                </label>
              </div>
            ) : (
              <div key="cloud" className="contents">
                <label className="block ca-panel-enter">
                  <span className="font-medium text-[var(--text-secondary)]">云端 Base URL</span>
                  <input
                    type="text"
                    value={cfg.cloud_base_url}
                    onChange={(e) => setCfg({ ...cfg, cloud_base_url: e.target.value })}
                    className="ca-input mt-1 w-full px-2.5 py-1.5 text-xs"
                  />
                </label>
                <label className="block ca-panel-enter">
                  <span className="font-medium text-[var(--text-secondary)]">
                    云端模型 & API Key ({cfg.has_cloud_api_key ? `已存 ${cfg.cloud_api_key_masked}` : "未配置"})
                  </span>
                  <div className="mt-1 flex gap-1.5">
                    <input
                      type="text"
                      value={cfg.cloud_model}
                      onChange={(e) => setCfg({ ...cfg, cloud_model: e.target.value })}
                      aria-label="云端模型名"
                      placeholder="模型名"
                      className="ca-input w-1/2 px-2 py-1.5 text-xs"
                    />
                    <input
                      type="password"
                      value={cloudApiKeyInput}
                      onChange={(e) => setCloudApiKeyInput(e.target.value)}
                      aria-label="云端 API Key（留空保留原有配置）"
                      placeholder="API Key"
                      className="ca-input w-1/2 px-2 py-1.5 text-xs"
                    />
                  </div>
                </label>
              </div>
            )}
          </div>
        </form>
        )}
        </Reveal>
      </div>

      {/* Task Runner */}
      <form onSubmit={handleRunTask} className="ca-section space-y-3.5 text-xs">
        {conversations.length === 0 && (
          <StatusIndicator dot="warn">
            归档会话后即可提问和总结。
          </StatusIndicator>
        )}

        <div className="flex flex-wrap items-center gap-1.5">
          {(["semantic_qa", "daily_digest", "annual_summary"] as const).map((t) => (
            <button
              key={t}
              type="button"
              onClick={() => {
                if (t === "annual_summary" && scopeKind === "all") setScopeKind("conv");
                setTaskType(t);
              }}
              className={`rounded-lg px-3 py-1.5 font-medium transition-colors ${
                taskType === t
                  ? "bg-[var(--surface-selected)] font-semibold text-[var(--text-primary)]"
                  : "text-[var(--text-secondary)] hover:bg-[var(--surface-hover)] hover:text-[var(--text-primary)]"
              }`}
            >
              {t === "semantic_qa" && "语义问答"}
              {t === "daily_digest" && "会话日报"}
              {t === "annual_summary" && "年度总结"}
            </button>
          ))}
        </div>

        <div key={taskType} className="ca-panel-enter ca-ai-options flex flex-wrap items-center gap-2">
          {taskType !== "daily_digest" && (
            <ChoiceMenu
              value={scopeKind}
              onValueChange={v => setScopeKind(v as "conv" | "person" | "all")}
              label="分析范围" items={[{value:"conv",label:"指定会话"}, ...(persons.length?[{value:"person",label:"跨平台合并好友"}]:[]), ...(taskType==="semantic_qa"?[{value:"all",label:"全部归档会话"}]:[])]}
            />
          )}

          {(taskType === "daily_digest" || scopeKind === "conv") && (
            <ChoiceMenu
              value={convId}
              onValueChange={v => setConvId(Number(v))}
              label="指定会话" items={conversations.map(c=>({value:c.id,label:(c.platform==="wechat"?"微信 · ":"QQ · ")+c.title}))}
            />
          )}

          {taskType !== "daily_digest" && scopeKind === "person" && (
            <ChoiceMenu
              value={personId}
              onValueChange={v => setPersonId(Number(v))}
              label="跨平台合并好友" items={persons.map(p=>({value:p.id,label:p.display_name}))}
            />
          )}

          {taskType === "daily_digest" ? (
            <DateControl value={dateStr} onChange={setDateStr} label="日报日期" shortLabel="日期" />
          ) : (
            <input
              type="number"
              aria-label="年份（可选）"
              placeholder="年份"
              value={year}
              onChange={(e) => setYear(e.target.value ? Number(e.target.value) : "")}
              className="ca-input w-28 px-2.5 py-1.5 text-xs"
            />
          )}
        </div>

        <Reveal open={taskType === "semantic_qa"}>
          <input
            type="text"
            aria-required="true"
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            aria-label="问题"
            placeholder="提问"
            className="ca-input w-full px-3 py-2 text-sm"
          />
        </Reveal>

        <button
          type="submit"
          disabled={
            busy ||
            (conversations.length === 0 &&
              (taskType === "daily_digest" || scopeKind === "conv" || scopeKind === "all"))
          }
          className="ca-btn-primary px-4 py-2 text-xs"
        >
          {busy
            ? "推理生成中..."
            : conversations.length === 0 &&
              (taskType === "daily_digest" || scopeKind === "conv" || scopeKind === "all")
            ? "请先导入聊天记录后再执行"
            : "生成带原消息引用的分析结果"}
        </button>
      </form>

      <Reveal open={Boolean(notice)}>
        <div role="status" className="rounded-xl bg-[var(--surface-sidebar)] px-4 py-2.5 text-xs text-[var(--text-primary)]">
          {notice}
        </div>
      </Reveal>

      {/* Cloud Confirmation Panel */}
      {pendingConfirm && (
        <div className="rounded-xl bg-[var(--surface-elevated)] p-4 text-xs shadow-md">
          <StatusIndicator dot="warn">
            <span className="text-sm font-semibold text-[var(--text-primary)]">
              云端模型外发前确认（防误发实际聊天内容）
            </span>
          </StatusIndicator>
          <p className="mt-2 text-[var(--text-secondary)]">
            即将向 <strong className="text-[var(--text-primary)]">{pendingConfirm.preview.endpoint_url}</strong>（模型{" "}
            <code>{pendingConfirm.preview.model}</code>）发送{" "}
            <strong className="text-[var(--text-primary)]">{pendingConfirm.preview.message_count}</strong> 条聊天记录（共{" "}
            <strong className="text-[var(--text-primary)]">{pendingConfirm.preview.char_count}</strong> 字符）。
          </p>
          <pre className="mt-2 max-h-40 overflow-y-auto whitespace-pre-wrap rounded-lg bg-[var(--surface-sidebar)] p-3 text-[11px] text-[var(--text-secondary)]">
            {pendingConfirm.preview.prompt_preview}
          </pre>
          <div className="mt-3 flex gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={handleConfirmCloudSend}
              className="ca-btn-primary px-4 py-1.5 text-xs"
            >
              确认本次发送给云端模型
            </button>
            <button
              type="button"
              onClick={() => setPendingConfirm(null)}
              className="ca-btn px-4 py-1.5 text-xs"
            >
              取消
            </button>
          </div>
        </div>
      )}

      {/* Grounded Result + Citations */}
      {result && (
        <div className="ca-section space-y-3.5">
          <div className="flex items-center justify-between text-xs text-[var(--text-muted)]">
            <span>
              模型: <strong className="text-[var(--text-primary)]">{result.model}</strong> ({result.provider_mode}) · 耗时 {result.elapsed_ms} ms
            </span>
            <span>已核验引用原文 {result.citations.length} 条</span>
          </div>
          <div className="whitespace-pre-wrap text-sm leading-relaxed text-[var(--text-primary)]">
            {result.answer}
          </div>

          {result.citations.length > 0 && (
            <div className="pt-2">
              <div className="mb-2 text-xs font-semibold text-[var(--text-secondary)]">
                引用的原始消息（点击查看前后上下文）
              </div>
              <div className="space-y-1.5">
                {result.citations.map((cit) => (
                  <button
                    key={cit.message_id}
                    type="button"
                    onClick={() => openCitationContext(cit.message_id)}
                    className="block w-full rounded-lg bg-[var(--surface-canvas)] p-2.5 text-left text-xs transition-colors hover:bg-[var(--surface-hover)]"
                  >
                    <div className="flex justify-between font-semibold text-[var(--text-primary)]">
                      <span>
                        [M{cit.message_id}] {cit.sender_name} · {cit.conversation_title}
                      </span>
                      <span className="font-mono text-[var(--text-muted)]">{cit.timestamp_local}</span>
                    </div>
                    <div className="mt-0.5 text-[var(--text-secondary)]">{cit.content_text}</div>
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {/* Surrounding Context Modal */}
      {contextModal && (
        <div className="rounded-xl bg-[var(--surface-elevated)] p-4 shadow-lg">
          <div className="mb-2.5 flex items-center justify-between">
            <div className="text-xs font-semibold text-[var(--text-primary)]">
              原始消息上下文 · {contextModal.conversation_title}
            </div>
            <div className="flex gap-2 text-xs">
              <button
                type="button"
                onClick={() => {
                  const cid = contextModal.conversation_id;
                  const targetId = contextModal.target_message_id ?? contextModal.items.find((it) => it.is_target)?.id;
                  if (onJumpMessage && targetId) {
                    onJumpMessage({ id: targetId, conversation_id: cid });
                  } else {
                    setContextModal(null);
                    onJumpConversation(cid);
                  }
                }}
                className="ca-btn-primary px-2.5 py-1 text-xs"
              >
                定位原文
              </button>
              <button
                type="button"
                onClick={() => setContextModal(null)}
                className="ca-btn px-2.5 py-1 text-xs"
              >
                关闭
              </button>
            </div>
          </div>
          <div className="space-y-1.5 text-xs">
            {contextModal.items.map((item) => (
              <div
                key={item.id}
                className={`rounded-lg p-2.5 ${
                  item.is_target
                    ? "bg-[var(--surface-selected)] font-medium text-[var(--text-primary)]"
                    : "bg-[var(--surface-sidebar)] text-[var(--text-secondary)]"
                }`}
              >
                <span className="font-mono text-[11px] text-[var(--text-muted)]">[M{item.id}] </span>
                <strong className="text-[var(--text-primary)]">{item.sender_name_snapshot}:</strong> {item.content_text}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
