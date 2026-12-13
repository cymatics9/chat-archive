import { clearPortraitCache } from "./Portrait";
import { useEffect, useState } from "react";
import { Check, ChevronRight } from "lucide-react";
import { Reveal } from "./Reveal";
import { apiFetch, DesktopBridgeInfo, initDesktopAuth, isDesktopEnv } from "../api";
import { getCachedDataBackupState, setCachedDataBackupState } from "../sessionCache";
import { ThemeMode, useTheme } from "../theme";

interface SystemInfo {
  version: string;
  schema_version: number;
  database_bytes: number;
  media_bytes: number;
  default_backup_modified_at: string | null;
  data_dir: string;
  db_path: string;
  media_root: string;
  export_root: string;
  backup_root: string;
  counts: {
    conversations: number;
    messages: number;
    media_assets: number;
    sync_jobs: number;
  };
}

interface Props {
  onDataUpdated: () => Promise<void>;
}

export function DataBackupPanel({ onDataUpdated }: Props) {
  const cached = getCachedDataBackupState<{
    sysInfo: SystemInfo | null;
    desktopInfo: DesktopBridgeInfo | null;
    avatarNetwork: boolean | null;
    loaded: boolean;
  }>();
  const { themeMode, setThemeMode, customize } = useTheme();
  const [storageOpen, setStorageOpen] = useState(false);
  const [restoreOpen, setRestoreOpen] = useState(false);
  const [sysInfo, setSysInfo] = useState<SystemInfo | null>(cached?.sysInfo ?? null);
  const [desktopInfo, setDesktopInfo] = useState<DesktopBridgeInfo | null>(cached?.desktopInfo ?? null);
  const [newDataDir, setNewDataDir] = useState(cached?.sysInfo?.data_dir ?? "");
  const [backupOutDir, setBackupOutDir] = useState("");
  const [restoreBackupDir, setRestoreBackupDir] = useState("");
  const [restoreTargetDir, setRestoreTargetDir] = useState("");
  const [restoreOverwrite, setRestoreOverwrite] = useState(false);
  const [avatarNetwork, setAvatarNetwork] = useState<boolean | null>(cached?.avatarNetwork ?? null);
  const [savingAvatar, setSavingAvatar] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function refreshInfo() {
    try {
      const info = await apiFetch<SystemInfo>("/system/info");
      setSysInfo(info);
      setNewDataDir(info.data_dir);
      let dInfo: DesktopBridgeInfo | null = null;
      if (window.desktopBridge) {
        dInfo = await window.desktopBridge.getInfo();
        setDesktopInfo(dInfo);
      }
      const prev = getCachedDataBackupState<any>();
      setCachedDataBackupState({
        sysInfo: info,
        desktopInfo: dInfo ?? prev?.desktopInfo ?? null,
        avatarNetwork: prev?.avatarNetwork ?? avatarNetwork,
        loaded: true,
      });
    } catch (err) {
      setNotice(`获取系统信息失败: ${String(err)}`);
    }
  }

  useEffect(() => {
    if (cached?.loaded) return;
    refreshInfo();
    refreshAvatarSetting();
  }, []);

  function refreshAvatarSetting() {
    setAvatarNetwork(null);
    return apiFetch<{settings: {avatar_network?: boolean}}>("/settings")
      .then(r => {
        const val = r.settings.avatar_network ?? true;
        setAvatarNetwork(val);
        const prev = getCachedDataBackupState<any>();
        setCachedDataBackupState({
          sysInfo: prev?.sysInfo ?? sysInfo,
          desktopInfo: prev?.desktopInfo ?? desktopInfo,
          avatarNetwork: val,
          loaded: true,
        });
      })
      .catch(() => setNotice("读取头像设置失败"));
  }

  async function toggleAvatars(enabled: boolean) {
    setSavingAvatar(true);
    try {
      await apiFetch("/settings", {method:"PUT", body:JSON.stringify({settings:{avatar_network:enabled}})});
      clearPortraitCache();
      setAvatarNetwork(enabled);
      const prev = getCachedDataBackupState<any>();
      if (prev) setCachedDataBackupState({ ...prev, avatarNetwork: enabled });
    } catch {
      setNotice("保存头像设置失败");
    } finally { setSavingAvatar(false); }
  }

  async function handlePick(setter: (v: string) => void, title: string) {
    if (!window.desktopBridge) return;
    const picked = await window.desktopBridge.pickDirectory(title);
    if (picked) setter(picked);
  }

  async function handleSwitchDataDir() {
    if (!window.desktopBridge || !newDataDir.trim()) return;
    setBusy(true);
    setNotice("正在切换数据目录并重启本地核心服务...");
    try {
      const res = await window.desktopBridge.setDataDir(newDataDir.trim());
      if (res.ok) {
        clearPortraitCache();
        await initDesktopAuth();
        await refreshAvatarSetting();
        await refreshInfo();
        await onDataUpdated();
        setNotice(`已切换数据目录至 ${res.dataDir}`);
      }
    } catch (err) {
      setNotice(`切换目录失败: ${String(err)}`);
    } finally {
      setBusy(false);
    }
  }

  async function handleToggleCloseToTray(nextVal: boolean) {
    try {
      await apiFetch("/settings", {
        method: "PUT",
        body: JSON.stringify({ settings: { close_to_tray: nextVal } }),
      });
      if (window.desktopBridge) {
        await window.desktopBridge.setCloseToTray(nextVal);
        setDesktopInfo(await window.desktopBridge.getInfo());
      }
      setNotice(nextVal ? "已设置关闭窗口时最小化到系统托盘继续后台归档" : "已设置关闭窗口时直接退出程序");
    } catch (err) {
      setNotice(`保存窗口设置失败: ${String(err)}`);
    }
  }

  async function handleCreateBackup(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setNotice("正在执行 WAL 一致性备份与 SHA256 清单校验...");
    try {
      const res = await apiFetch<{
        backup_dir: string;
        media_count: number;
        counts: Record<string, number>;
        integrity_ok: boolean;
      }>("/backup/create", {
        method: "POST",
        body: JSON.stringify({ output_dir: backupOutDir.trim() || null }),
      });
      setRestoreBackupDir(res.backup_dir);
      await refreshInfo();
      setNotice(
        `备份完成（完整性校验 ${res.integrity_ok ? "通过" : "异常"}）：${res.backup_dir}（${
          res.counts.messages ?? 0
        } 条消息，${res.media_count} 个媒体文件）`
      );
    } catch (err) {
      setNotice(`备份失败: ${String(err)}`);
    } finally {
      setBusy(false);
    }
  }

  async function handleVerifyBackup() {
    if (!restoreBackupDir.trim()) return;
    setBusy(true);
    try {
      const res = await apiFetch<{
        ok: boolean;
        media_count: number;
        counts: Record<string, number>;
        issues: string[];
      }>("/backup/verify", {
        method: "POST",
        body: JSON.stringify({ backup_dir: restoreBackupDir.trim() }),
      });
      if (res.ok) {
        setNotice(
          `备份校验通过：共 ${res.counts.messages ?? 0} 条消息，${res.media_count} 个媒体文件均与 SHA256 一致。`
        );
      } else {
        setNotice(`备份校验发现问题: ${res.issues.join("; ")}`);
      }
    } catch (err) {
      setNotice(`校验失败: ${String(err)}`);
    } finally {
      setBusy(false);
    }
  }

  async function handleRestoreBackup(e: React.FormEvent) {
    e.preventDefault();
    if (!restoreBackupDir.trim() || !restoreTargetDir.trim()) return;
    if (restoreOverwrite && !window.confirm("恢复将覆盖目标目录中已有的数据库，确认继续？\n" + restoreTargetDir.trim())) return;
    setBusy(true);
    setNotice("正在校验并还原备份到目标目录...");
    try {
      const res = await apiFetch<{
        ok: boolean;
        target_data_dir: string;
        media_files_restored: number;
        counts: Record<string, number>;
      }>("/backup/restore", {
        method: "POST",
        body: JSON.stringify({
          backup_dir: restoreBackupDir.trim(),
          target_data_dir: restoreTargetDir.trim(),
          overwrite: restoreOverwrite,
        }),
      });
      setNewDataDir(res.target_data_dir);
      setNotice(
        `已恢复到 ${res.target_data_dir}（${res.counts.messages ?? 0} 条消息，${res.media_files_restored} 个媒体文件）。可在上方直接切换到该目录使用。`
      );
    } catch (err) {
      setNotice(`还原失败: ${String(err)}`);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="ca-settings-block space-y-6">
      {notice && (
        <div className="rounded-xl bg-[var(--surface-sidebar)] px-4 py-2.5 text-xs text-[var(--text-primary)]">
          {notice}
        </div>
      )}

      {/* Runtime & Data Directory Info */}
      <div className="ca-section space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold text-[var(--text-primary)]">
            本地存储 {desktopInfo && <span className="ml-1 text-xs font-normal text-[var(--text-muted)]">v{desktopInfo.version}</span>}
          </h3>
          {sysInfo && isDesktopEnv() && (
            <div className="flex gap-2 text-xs">
              <button
                type="button"
                onClick={() => window.desktopBridge?.openPath(sysInfo.data_dir)}
                className="ca-btn px-2.5 py-1 text-xs"
              >
                打开数据目录
              </button>
              <button
                type="button"
                onClick={() => window.desktopBridge?.openPath(sysInfo.export_root)}
                className="ca-btn px-2.5 py-1 text-xs"
              >
                打开导出目录
              </button>
            </div>
          )}
        </div>

        {sysInfo && (
          <div className="space-y-1.5 break-all text-sm">
            <div>{sysInfo.data_dir}</div>
            <p className="text-xs text-[var(--text-secondary)]">{sysInfo.counts.messages.toLocaleString()} 条消息 · 数据库 {(sysInfo.database_bytes / 1048576).toFixed(1)} MiB · 已归档附件 {(sysInfo.media_bytes / 1048576).toFixed(1)} MiB</p>
          </div>
        )}
        <button type="button" className="ca-disclose" aria-expanded={storageOpen} onClick={()=>setStorageOpen(!storageOpen)}>
          <ChevronRight size={16}/> 存储详情与切换目录
        </button>
        <Reveal open={storageOpen}>
        {sysInfo && (
          <div className="grid grid-cols-1 gap-2.5 break-all py-3 text-xs text-[var(--text-secondary)] sm:grid-cols-2">
            <div>
              SQLite 数据库 (Schema v{sysInfo.schema_version}):{" "}
              <span className="font-mono text-[var(--text-primary)]">{sysInfo.db_path}</span>
            </div>
            <div>
              媒体内容仓库: <span className="font-mono text-[var(--text-primary)]">{sysInfo.media_root}</span>
            </div>
            <div>
              默认导出目录 <span className="font-mono text-[var(--text-primary)]">{sysInfo.export_root}</span>
            </div>
            <div>
              默认备份目录 <span className="font-mono text-[var(--text-primary)]">{sysInfo.backup_root}</span>
            </div>
            <div className="text-[var(--text-muted)] sm:col-span-2">
              当前统计: {sysInfo.counts.conversations} 会话 · {sysInfo.counts.messages} 条消息 ·{" "}
              {sysInfo.counts.media_assets} 条媒体记录 · {sysInfo.counts.sync_jobs} 个定时任务
            </div>
          </div>
        )}

        {isDesktopEnv() && (
          <div className="space-y-3 pt-1 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <label htmlFor="switch-data-dir">切换数据目录</label>
              <input
                id="switch-data-dir"
                type="text"
                value={newDataDir}
                onChange={(e) => setNewDataDir(e.target.value)}
                className="ca-input min-w-[260px] flex-1 px-2.5 py-1.5 text-xs"
              />
              <button
                type="button"
                onClick={() => handlePick(setNewDataDir, "选择新的数据目录")}
                className="ca-btn px-3 py-1.5 text-xs"
              >
                浏览...
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={handleSwitchDataDir}
                className="ca-btn-primary px-3.5 py-1.5 text-xs"
              >
                应用并重启后端
              </button>
            </div>
          </div>
        )}
        </Reveal>
        <label className="flex cursor-pointer items-center gap-2 text-sm text-[var(--text-secondary)]">
          <input type="checkbox" disabled={avatarNetwork === null || savingAvatar} checked={avatarNetwork === true}
            onChange={e => toggleAvatars(e.target.checked)}/>
          从腾讯更新微信和 QQ 头像
          <small className="text-[var(--text-muted)]">关闭后仅用本地缓存</small>
        </label>
        {isDesktopEnv() && (
          <div className="text-sm">
            <label className="inline-flex cursor-pointer items-center gap-2 text-[var(--text-secondary)]">
              <input
                type="checkbox"
                checked={Boolean(desktopInfo?.closeToTray)}
                onChange={(e) => handleToggleCloseToTray(e.target.checked)}
              />
              关闭窗口后留在托盘，继续定时归档
            </label>
          </div>
        )}
      </div>

      {/* Appearance Theme Setting */}
      <div className="ca-section space-y-2.5">
        <h3 className="text-sm font-semibold">外观</h3>
        <div className="flex flex-wrap gap-2 text-xs">
          {([
            ["system", "跟随系统"],
            ["light", "浅色主题"],
            ["dark", "深色主题"],
          ] as Array<[ThemeMode, string]>).map(([mode, lbl]) => {
            const active = themeMode === mode;
            return (
              <button
                key={mode}
                type="button"
                onClick={() => setThemeMode(mode)}
                className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 font-medium transition-colors ${
                  active
                    ? "bg-[var(--surface-selected)] font-semibold text-[var(--text-primary)]"
                    : "bg-[var(--surface-canvas)] text-[var(--text-secondary)] hover:bg-[var(--surface-hover)] hover:text-[var(--text-primary)]"
                }`}
              >
                {active && <Check className="h-3.5 w-3.5" />}
                <span>{lbl}</span>
              </button>
            );
          })}
          <button type="button" className="ca-btn-secondary px-3.5 py-1.5 text-xs" data-testid="settings-appearance"
            onClick={()=>customize({tab:"themes"})}>自定义外观</button>
        </div>
      </div>

      {/* Consistent Backup */}
      <form onSubmit={handleCreateBackup} className="ca-section space-y-3">
        <h3 className="text-sm font-semibold text-[var(--text-primary)]">
          备份消息与附件
        </h3>
        {sysInfo && <p className="text-xs text-[var(--text-secondary)]">{sysInfo.default_backup_modified_at
          ? "默认目录最近备份清单更新于 " + new Date(sysInfo.default_backup_modified_at).toLocaleString("zh-CN")
          : "默认目录暂无备份记录"}</p>}
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <input
            type="text"
            value={backupOutDir}
            onChange={(e) => setBackupOutDir(e.target.value)}
            aria-label="备份目录（可选）"
            placeholder="备份目录"
            className="ca-input min-w-[280px] flex-1 px-3 py-1.5 text-xs"
          />
          {isDesktopEnv() && (
            <button
              type="button"
              onClick={() => handlePick(setBackupOutDir, "选择备份输出目录")}
              className="ca-btn px-3 py-1.5 text-xs"
            >
              浏览...
            </button>
          )}
          <button type="submit" disabled={busy} className="ca-btn-primary px-4 py-1.5 text-xs">
            创建备份
          </button>
        </div>
      </form>

      {/* Verify & Restore */}
      <div>
        <button type="button" className="ca-disclose" aria-expanded={restoreOpen} onClick={()=>setRestoreOpen(!restoreOpen)}>
          <ChevronRight size={16}/> 校验与恢复
        </button>
        <Reveal open={restoreOpen}>
        <form onSubmit={handleRestoreBackup} className="ca-section space-y-3.5">
        <div className="grid grid-cols-1 gap-3 text-xs sm:grid-cols-2">
          <div className="flex items-center gap-1.5">
            <input
              type="text"
              required
              value={restoreBackupDir}
              onChange={(e) => setRestoreBackupDir(e.target.value)}
              aria-label="来源目录"
              placeholder="来源目录"
              className="ca-input w-full px-3 py-1.5 text-xs"
            />
            {isDesktopEnv() && (
              <button
                type="button"
                onClick={() => handlePick(setRestoreBackupDir, "选择要恢复的备份目录")}
                className="ca-btn shrink-0 px-3 py-1.5 text-xs"
              >
                浏览
              </button>
            )}
          </div>
          <div className="flex items-center gap-1.5">
            <input
              type="text"
              required
              value={restoreTargetDir}
              onChange={(e) => setRestoreTargetDir(e.target.value)}
              aria-label="恢复目录"
              placeholder="恢复目录"
              className="ca-input w-full px-3 py-1.5 text-xs"
            />
            {isDesktopEnv() && (
              <button
                type="button"
                onClick={() => handlePick(setRestoreTargetDir, "选择还原目标数据目录")}
                className="ca-btn shrink-0 px-3 py-1.5 text-xs"
              >
                浏览
              </button>
            )}
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
          <label className="inline-flex cursor-pointer items-center gap-2 text-[var(--text-secondary)]">
            <input
              type="checkbox"
              checked={restoreOverwrite}
              onChange={(e) => setRestoreOverwrite(e.target.checked)}
            />
            若目标目录已存在数据库则允许覆盖
          </label>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={busy || !restoreBackupDir.trim()}
              onClick={handleVerifyBackup}
              className="ca-btn px-3 py-1.5 text-xs"
            >
              仅校验备份完整性
            </button>
            <button type="submit" disabled={busy} className="ca-btn-primary px-4 py-1.5 text-xs">
              校验并恢复到目标目录
            </button>
          </div>
        </div>
      </form>
        </Reveal>
      </div>
    </div>
  );
}
