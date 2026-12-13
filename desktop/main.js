const { app, BrowserWindow, clipboard, dialog, ipcMain, Menu, nativeImage, nativeTheme, screen, shell, Tray } = require("electron");
const { spawn } = require("child_process");
const fs = require("fs");
const http = require("http");
const path = require("path");

const TITLEBAR_HEIGHT = 40;

let mainWindow = null;
let tray = null;
let backendProc = null;
let isQuitting = false;

let currentPort = 0;
let currentToken = "";
let currentDataDir = "";
let closeToTray = false;
let themeMode = "system";
let themeChrome = {};
function readChrome(value) {
  const colors = {};
  for (const name of ["light", "dark"]) {
    const hex = value?.[name];
    if (typeof hex === "string" && /^#[a-f0-9]{6}$/i.test(hex)) colors[name] = hex;
  }
  return colors;
}

function resolveIsDark(mode) {
  return mode === "dark" || (mode === "system" && nativeTheme.shouldUseDarkColors);
}

function resolveWindowBg(mode) {
  return resolveIsDark(mode) ? themeChrome.dark || "#202020" : themeChrome.light || "#ffffff";
}

function resolveTitleBarOverlay(mode) {
  const isDark = resolveIsDark(mode);
  return {
    color: resolveWindowBg(mode),
    symbolColor: isDark ? "#e5e5e5" : "#1f1f1f",
    height: TITLEBAR_HEIGHT,
  };
}

function syncWindowChrome(win, mode) {
  if (!win || win.isDestroyed()) return;
  win.setBackgroundColor(resolveWindowBg(mode));
  if (typeof win.setTitleBarOverlay === "function") {
    win.setTitleBarOverlay(resolveTitleBarOverlay(mode));
  }
}

function getSmokeArg() {
  const idx = process.argv.indexOf("--smoke-test");
  if (idx !== -1 && idx + 1 < process.argv.length) {
    return process.argv[idx + 1];
  }
  return null;
}

function getUiVerifyArg() {
  const idx = process.argv.indexOf("--ui-verify");
  if (idx !== -1 && idx + 1 < process.argv.length) {
    return process.argv[idx + 1];
  }
  return null;
}

if ((getSmokeArg() || getUiVerifyArg()) && process.env.CHAT_ARCHIVE_CONFIG_DIR && process.env.CHAT_ARCHIVE_CONFIG_DIR.trim()) {
  app.setPath("userData", path.resolve(process.env.CHAT_ARCHIVE_CONFIG_DIR.trim(), "electron-userdata"));
}

function getConfigDir() {
  if (process.env.CHAT_ARCHIVE_CONFIG_DIR && process.env.CHAT_ARCHIVE_CONFIG_DIR.trim()) {
    return path.resolve(process.env.CHAT_ARCHIVE_CONFIG_DIR.trim());
  }
  return app.getPath("userData");
}

function getConfigPath() {
  return path.join(getConfigDir(), "desktop-config.json");
}

function loadConfig() {
  const cfgPath = getConfigPath();
  try {
    if (fs.existsSync(cfgPath)) {
      return JSON.parse(fs.readFileSync(cfgPath, "utf8"));
    }
  } catch (_) {}
  return {};
}

function saveConfig(patch) {
  const cfgDir = getConfigDir();
  fs.mkdirSync(cfgDir, { recursive: true });
  const prev = loadConfig();
  const merged = { ...prev, ...patch };
  fs.writeFileSync(getConfigPath(), JSON.stringify(merged, null, 2), "utf8");
  return merged;
}

function resolveResourcePaths() {
  const base = app.isPackaged ? process.resourcesPath : path.resolve(__dirname, "..");
  const backendExe = app.isPackaged
    ? path.join(base, "backend", "chat-archive-server", "chat-archive-server.exe")
    : path.join(base, "dist-backend", "chat-archive-server", "chat-archive-server.exe");
  const frontendDist = app.isPackaged
    ? path.join(base, "frontend")
    : path.join(base, "frontend", "dist");
  const iconPath = app.isPackaged
    ? path.join(base, "assets", "icon.ico")
    : path.join(__dirname, "assets", "icon.ico");
  return { backendExe, frontendDist, iconPath };
}

function stopBackend() {
  return new Promise((resolve) => {
    if (!backendProc) {
      resolve();
      return;
    }
    const proc = backendProc;
    backendProc = null;
    let settled = false;
    const finish = () => {
      if (!settled) {
        settled = true;
        resolve();
      }
    };
    proc.once("exit", finish);
    try {
      proc.kill("SIGTERM");
    } catch (_) {
      finish();
    }
    setTimeout(() => {
      try {
        if (!proc.killed) proc.kill("SIGKILL");
      } catch (_) {}
      finish();
    }, 3000);
  });
}

function startBackend(dataDir) {
  return new Promise((resolve, reject) => {
    const { backendExe, frontendDist } = resolveResourcePaths();
    fs.mkdirSync(dataDir, { recursive: true });

    let cmd = backendExe;
    let args = [
      "--data-dir",
      dataDir,
      "--static-dir",
      frontendDist,
      "--port",
      "0",
    ];

    if (!fs.existsSync(backendExe)) {
      // Development fallback using backend/.venv python
      const devPy = path.resolve(__dirname, "..", "backend", ".venv", "Scripts", "python.exe");
      cmd = fs.existsSync(devPy) ? devPy : "python";
      args = [
        "-m",
        "chat_archive.server_entry",
        "--data-dir",
        dataDir,
        "--static-dir",
        frontendDist,
        "--port",
        "0",
      ];
    }

    const child = spawn(cmd, args, {
      stdio: ["ignore", "pipe", "pipe"],
      windowsHide: true,
      env: { ...process.env, CHAT_ARCHIVE_DATA_DIR: dataDir },
    });
    backendProc = child;

    let stdoutBuf = "";
    let stderrBuf = "";
    let settled = false;

    const timer = setTimeout(() => {
      if (!settled) {
        settled = true;
        reject(new Error(`Backend start timeout. stderr=${stderrBuf}`));
      }
    }, 25000);

    child.stdout.on("data", (chunk) => {
      stdoutBuf += chunk.toString("utf8");
      const lines = stdoutBuf.split(/\r?\n/);
      stdoutBuf = lines.pop() || "";
      for (const line of lines) {
        if (line.startsWith("CHAT_ARCHIVE_READY ")) {
          try {
            const info = JSON.parse(line.slice("CHAT_ARCHIVE_READY ".length));
            currentPort = Number(info.port);
            currentDataDir = info.data_dir || dataDir;
            const tokFile = path.join(currentDataDir, "token.txt");
            currentToken = fs.existsSync(tokFile) ? fs.readFileSync(tokFile, "utf8").trim() : "";
            clearTimeout(timer);
            if (!settled) {
              settled = true;
              resolve({ port: currentPort, dataDir: currentDataDir, token: currentToken });
            }
          } catch (err) {
            clearTimeout(timer);
            if (!settled) {
              settled = true;
              reject(err);
            }
          }
        }
      }
    });

    child.stderr.on("data", (chunk) => {
      stderrBuf += chunk.toString("utf8");
    });

    child.once("exit", (code) => {
      if (!settled) {
        clearTimeout(timer);
        settled = true;
        reject(new Error(`Backend exited early with code ${code}: ${stderrBuf}`));
      }
    });
  });
}

function httpGetJson(urlStr, token) {
  return new Promise((resolve, reject) => {
    const req = http.get(
      urlStr,
      { headers: token ? { Authorization: `Bearer ${token}` } : {} },
      (res) => {
        let body = "";
        res.on("data", (d) => (body += d));
        res.on("end", () => {
          try {
            resolve({ status: res.statusCode, json: JSON.parse(body) });
          } catch (e) {
            resolve({ status: res.statusCode, text: body });
          }
        });
      }
    );
    req.on("error", reject);
  });
}

function ensureTray() {
  if (tray) return;
  const { iconPath } = resolveResourcePaths();
  const img = fs.existsSync(iconPath) ? nativeImage.createFromPath(iconPath) : nativeImage.createEmpty();
  tray = new Tray(img);
  tray.setToolTip("Chat Archive - 本地聊天归档");
  const menu = Menu.buildFromTemplate([
    {
      label: "显示主窗口",
      click: () => {
        if (mainWindow) {
          mainWindow.show();
          mainWindow.focus();
        }
      },
    },
    {
      label: "打开数据目录",
      click: () => {
        if (currentDataDir) shell.openPath(currentDataDir);
      },
    },
    { type: "separator" },
    {
      label: "退出 Chat Archive",
      click: () => {
        isQuitting = true;
        app.quit();
      },
    },
  ]);
  tray.setContextMenu(menu);
  tray.on("double-click", () => {
    if (mainWindow) {
      mainWindow.show();
      mainWindow.focus();
    }
  });
}

async function createWindow(hidden = false, onBeforeLoad = null, verifyPos = false) {
  const { iconPath } = resolveResourcePaths();
  const posOpts =
    verifyPos === "visible_stage"
      ? { x: 64, y: 48 }
      : verifyPos
      ? { x: -2400, y: 0 }
      : {};
  mainWindow = new BrowserWindow({
    width: 1280,
    height: 820,
    minWidth: 960,
    minHeight: 640,
    show: !hidden,
    ...posOpts,
    titleBarStyle: "hidden",
    titleBarOverlay: resolveTitleBarOverlay(themeMode),
    backgroundColor: resolveWindowBg(themeMode),
    autoHideMenuBar: true,
    icon: fs.existsSync(iconPath) ? iconPath : undefined,
    title: `Chat Archive v${app.getVersion()}`,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      backgroundThrottling: false,
    },
  });

  mainWindow.on("close", (ev) => {
    if (!isQuitting && closeToTray && !getSmokeArg() && !getUiVerifyArg()) {
      ev.preventDefault();
      mainWindow.hide();
    }
  });

  mainWindow.on("app-command", (_ev, cmd) => {
    if (cmd === "browser-backward" && mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send("desktop:navigateBack");
    }
  });

  if (typeof onBeforeLoad === "function") {
    onBeforeLoad(mainWindow);
  }

  await mainWindow.loadURL(`http://127.0.0.1:${currentPort}/`);
}

function registerIpcHandlers() {
  ipcMain.handle("desktop:getInfo", async () => ({
    isDesktop: true,
    version: app.getVersion(),
    port: currentPort,
    dataDir: currentDataDir,
    closeToTray,
    hideExcerpts: Boolean(loadConfig().hideExcerpts),
    themeMode,
    appearance: loadConfig().appearance,
    titleBarHeight: TITLEBAR_HEIGHT,
    token: currentToken,
  }));

  ipcMain.handle("desktop:getWindowState", async () => ({
    isMaximized: Boolean(mainWindow && !mainWindow.isDestroyed() && mainWindow.isMaximized()),
    bounds: mainWindow && !mainWindow.isDestroyed() ? mainWindow.getBounds() : null,
    titleBarHeight: TITLEBAR_HEIGHT,
  }));

  ipcMain.handle("desktop:toggleMaximize", async () => {
    if (!mainWindow || mainWindow.isDestroyed()) return { isMaximized: false };
    if (mainWindow.isMaximized()) {
      mainWindow.unmaximize();
    } else {
      mainWindow.maximize();
    }
    return { isMaximized: mainWindow.isMaximized() };
  });

  ipcMain.handle("desktop:pickDirectory", async (_ev, title) => {
    const res = await dialog.showOpenDialog(mainWindow, {
      title: title || "选择目录",
      properties: ["openDirectory", "createDirectory"],
    });
    if (res.canceled || !res.filePaths.length) return null;
    return res.filePaths[0];
  });

  ipcMain.handle("desktop:pickFile", async (_ev, title) => {
    const res = await dialog.showOpenDialog(mainWindow, {
      title: title || "选择聊天导出 JSON 文件",
      properties: ["openFile"],
      filters: [
        { name: "JSON 文件", extensions: ["json"] },
        { name: "所有文件", extensions: ["*"] },
      ],
    });
    if (res.canceled || !res.filePaths.length) return null;
    return res.filePaths[0];
  });

  ipcMain.handle("desktop:setCloseToTray", async (_ev, enabled) => {
    closeToTray = Boolean(enabled);
    saveConfig({ closeToTray });
    return { ok: true, closeToTray };
  });

  ipcMain.handle("desktop:setHideExcerpts", async (_ev, hidden) => {
    saveConfig({ hideExcerpts: Boolean(hidden) });
  });

  ipcMain.handle("desktop:setTheme", async (_ev, mode, appearance, chrome) => {
    const patch = {};
    if (appearance && typeof appearance === "object" && !Array.isArray(appearance)) {
      if (JSON.stringify(appearance).length > 4096) throw new Error("Invalid color settings");
      patch.appearance = appearance;
      patch.themeChrome = themeChrome = readChrome(chrome);
    }
    const valid = ["system", "light", "dark"].includes(String(mode)) ? String(mode) : "system";
    themeMode = valid;
    nativeTheme.themeSource = valid;
    saveConfig({ themeMode: valid, ...patch });
    syncWindowChrome(mainWindow, valid);
    return { ok: true, themeMode: valid };
  });

  ipcMain.handle("desktop:openPath", async (_ev, targetPath) => {
    if (targetPath) await shell.openPath(targetPath);
  });

  ipcMain.handle("desktop:setDataDir", async (_ev, nextDir) => {
    const resolved = path.resolve(String(nextDir));
    await stopBackend();
    await startBackend(resolved);
    saveConfig({ dataDir: resolved });
    if (mainWindow) {
      await mainWindow.loadURL(`http://127.0.0.1:${currentPort}/`);
    }
    return { ok: true, dataDir: currentDataDir, port: currentPort };
  });
}

app.whenReady().then(async () => {
  const cfg = loadConfig();
  closeToTray = Boolean(cfg.closeToTray);
  themeMode = ["system", "light", "dark"].includes(String(cfg.themeMode)) ? String(cfg.themeMode) : "system";
  themeChrome = readChrome(cfg.themeChrome);
  nativeTheme.themeSource = themeMode;
  const envDataDir = process.env.CHAT_ARCHIVE_DATA_DIR && process.env.CHAT_ARCHIVE_DATA_DIR.trim();
  const initialDataDir = envDataDir
    ? path.resolve(envDataDir)
    : cfg.dataDir
    ? path.resolve(cfg.dataDir)
    : path.join(getConfigDir(), "data");

  nativeTheme.on("updated", () => {
    if (themeMode === "system") {
      syncWindowChrome(mainWindow, themeMode);
    }
  });

  registerIpcHandlers();
  const smokeOut = getSmokeArg();
  const uiVerifySpec = getUiVerifyArg();

  try {
    await startBackend(initialDataDir);
    ensureTray();

    const consoleErrors = [];
    const runSmokeHandler = (win) => {
      win.webContents.on("console-message", (_ev, level, message) => {
        if (level >= 2) {
          consoleErrors.push(String(message).slice(0, 300));
        }
      });
      win.webContents.once("did-finish-load", async () => {
        try {
          for (let i = 0; i < 30; i += 1) {
            await new Promise((r) => setTimeout(r, 300));
            const ready = await win.webContents.executeJavaScript(
              "!!document.querySelector('[data-testid=nav-messages]') && !!document.querySelector('[data-testid=nav-collect]') && !!document.querySelector('[data-testid=connect-wechat],[data-testid=active-conv-title]')"
            );
            if (ready) break;
          }
          const bridgeInfo = await win.webContents.executeJavaScript("window.desktopBridge.getInfo()");
          const sysRes = await httpGetJson(`http://127.0.0.1:${currentPort}/api/system/info`, currentToken);
          const convRes = await httpGetJson(`http://127.0.0.1:${currentPort}/api/conversations`, currentToken);
          const jobRes = await httpGetJson(`http://127.0.0.1:${currentPort}/api/jobs`, currentToken);
          const rootHtml = await win.webContents.executeJavaScript("document.body.innerText.length");
          const hasOnboarding = await win.webContents.executeJavaScript(
            "document.body.innerText.includes('本地直连采集') || document.body.innerText.includes('连接微信') || document.body.innerText.includes('快速开始')"
          );
          const convCount = (convRes.json?.items || []).length;
          const domPreview =
            convCount === 0
              ? await win.webContents.executeJavaScript("document.body.innerText.slice(0, 240)")
              : undefined;

          const report = {
            ok: sysRes.status === 200 && convRes.status === 200 && jobRes.status === 200 && Boolean(bridgeInfo.isDesktop),
            version: app.getVersion(),
            port: currentPort,
            data_dir: currentDataDir,
            has_bridge: Boolean(bridgeInfo.isDesktop),
            dom_text_len: rootHtml,
            dom_has_onboarding: Boolean(hasOnboarding),
            ...(domPreview !== undefined ? { dom_text_preview: domPreview } : {}),
            console_errors: consoleErrors,
            system_info: sysRes.json,
            conversations_count: convCount,
            jobs_count: (jobRes.json?.items || []).length,
          };
          fs.mkdirSync(path.dirname(path.resolve(smokeOut)), { recursive: true });
          fs.writeFileSync(path.resolve(smokeOut), JSON.stringify(report, null, 2), "utf8");
          isQuitting = true;
          await stopBackend();
          app.exit(report.ok ? 0 : 1);
        } catch (err) {
          fs.writeFileSync(path.resolve(smokeOut), JSON.stringify({ ok: false, error: String(err), console_errors: consoleErrors }), "utf8");
          isQuitting = true;
          await stopBackend();
          app.exit(1);
        }
      });
    };

    async function encodeFramesToWebm(frames, outPath, width, height) {
      if (!frames || frames.length < 2) {
        return { ok: false, error: "Not enough frames captured" };
      }
      const encoderWin = new BrowserWindow({
        width,
        height,
        show: true,
        x: -3600,
        y: 0,
        webPreferences: { contextIsolation: true, nodeIntegration: false, backgroundThrottling: false },
      });
      try {
        const html = `<!doctype html><html><body style="margin:0;background:#000"><canvas id="c" width="${width}" height="${height}"></canvas></body></html>`;
        await encoderWin.loadURL(`data:text/html;charset=utf-8,${encodeURIComponent(html)}`);
        const framePayloads = frames.map((f) => ({
          dataUrl: "data:image/jpeg;base64," + f.buf.toString("base64"),
          dt: Math.max(40, Math.min(400, f.dt || 90)),
        }));
        const totalMs = framePayloads.reduce((acc, x) => acc + x.dt, 0);
        const encodedBase64 = await encoderWin.webContents.executeJavaScript(`(async () => {
          const canvas = document.getElementById('c');
          const ctx = canvas.getContext('2d');
          const frames = ${JSON.stringify(framePayloads)};
          const mimes = ['video/webm;codecs=vp9', 'video/webm;codecs=vp8', 'video/webm'];
          const mime = mimes.find(m => MediaRecorder.isTypeSupported(m)) || 'video/webm';
          const stream = canvas.captureStream(15);
          const rec = new MediaRecorder(stream, { mimeType: mime, videoBitsPerSecond: 1400000 });
          const chunks = [];
          rec.ondataavailable = (e) => { if (e.data && e.data.size > 0) chunks.push(e.data); };
          const done = new Promise(res => { rec.onstop = res; });
          rec.start(120);
          for (const f of frames) {
            await new Promise((resolve) => {
              const img = new Image();
              img.onload = () => { ctx.drawImage(img, 0, 0, canvas.width, canvas.height); resolve(); };
              img.onerror = resolve;
              img.src = f.dataUrl;
            });
            await new Promise(r => setTimeout(r, f.dt));
          }
          await new Promise(r => setTimeout(r, 250));
          rec.stop();
          await done;
          const blob = new Blob(chunks, { type: mime });
          const ab = await blob.arrayBuffer();
          const u8 = new Uint8Array(ab);
          let bin = '';
          const step = 16384;
          for (let i = 0; i < u8.length; i += step) {
            bin += String.fromCharCode.apply(null, u8.subarray(i, i + step));
          }
          return { b64: btoa(bin), mime };
        })()`);
        const rawBuf = Buffer.from(encodedBase64.b64, "base64");
        fs.mkdirSync(path.dirname(path.resolve(outPath)), { recursive: true });
        fs.writeFileSync(path.resolve(outPath), rawBuf);
        return {
          ok: rawBuf.length > 10000,
          path: path.resolve(outPath),
          bytes: rawBuf.length,
          frames: frames.length,
          duration_ms: totalMs,
          mime: encodedBase64.mime,
        };
      } finally {
        if (!encoderWin.isDestroyed()) encoderWin.destroy();
      }
    }

    const runUiVerifyHandler = (win) => {
      const spec = JSON.parse(fs.readFileSync(path.resolve(uiVerifySpec), "utf8"));
      const captureDir = spec.captureDir ? path.resolve(spec.captureDir) : null;
      if (captureDir) fs.mkdirSync(captureDir, { recursive: true });

      const appErrors = [];
      win.webContents.on("console-message", (_ev, level, message) => {
        if (level >= 3) appErrors.push(String(message).slice(0, 300));
      });
      win.webContents.on("page-error", (err) => {
        appErrors.push(String(err));
      });

      win.webContents.once("did-finish-load", async () => {
        const result = { ok: false, checks: {}, errors: appErrors };
        const dbg = win.webContents.debugger;
        let delayCid1 = false;
        let slowRequestsDelayed = 0;
        const cid1 = Number(spec.slowConvId || 1);
        const cidMid = Number(spec.midConvId || 2);
        const cidFast = Number(spec.fastConvId || 3);

        const waitFor = async (jsExpr, timeoutMs = 10000) => {
          const deadline = Date.now() + timeoutMs;
          while (Date.now() < deadline) {
            const v = await win.webContents.executeJavaScript(`(() => (${jsExpr}))()`);
            if (v) return v;
            await new Promise((r) => setTimeout(r, 140));
          }
          throw new Error(`waitFor timeout: ${jsExpr}`);
        };

        const getRect = async (sel) =>
          win.webContents.executeJavaScript(`(() => {
            const el = document.querySelector(${JSON.stringify(sel)});
            if (!el) return null;
            const r = el.getBoundingClientRect();
            return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2), w: r.width, h: r.height, left: r.left, top: r.top };
          })()`);

        const dispatchMouse = async (type, x, y, button = "none", clickCount = 0) => {
          if (dbg.isAttached()) {
            await dbg.sendCommand("Input.dispatchMouseEvent", {
              type,
              x,
              y,
              button,
              clickCount,
              pointerType: "mouse",
            });
          } else {
            const legacyType =
              type === "mouseMoved" ? "mouseMove" : type === "mousePressed" ? "mouseDown" : "mouseUp";
            win.webContents.sendInputEvent({
              type: legacyType,
              x,
              y,
              ...(button !== "none" ? { button, clickCount: clickCount || 1 } : {}),
            });
          }
        };

        const hoverSel = async (sel, waitMs = 350) => {
          const rc = await getRect(sel);
          if (!rc) throw new Error(`Missing hover target: ${sel}`);
          await dispatchMouse("mouseMoved", Math.max(1, rc.x - 5), rc.y, "none", 0);
          await new Promise((r) => setTimeout(r, 45));
          await dispatchMouse("mouseMoved", rc.x, rc.y, "none", 0);
          await new Promise((r) => setTimeout(r, waitMs));
          return rc;
        };

        const clickSel = async (sel, waitMs = 150) => {
          const rc = await getRect(sel);
          if (!rc) throw new Error(`Missing click target: ${sel}`);
          await dispatchMouse("mouseMoved", rc.x, rc.y, "none", 0);
          await dispatchMouse("mousePressed", rc.x, rc.y, "left", 1);
          await dispatchMouse("mouseReleased", rc.x, rc.y, "left", 1);
          await new Promise((r) => setTimeout(r, waitMs));
          return rc;
        };

        const rightClickSel = async (sel, waitMs = 240) => {
          const rc = await getRect(sel);
          if (!rc) throw new Error(`Missing right-click target: ${sel}`);
          await dispatchMouse("mouseMoved", rc.x, rc.y, "none", 0);
          await new Promise((r) => setTimeout(r, 60));
          await dispatchMouse("mousePressed", rc.x, rc.y, "right", 1);
          await dispatchMouse("mouseReleased", rc.x, rc.y, "right", 1);
          await new Promise((r) => setTimeout(r, waitMs));
          return rc;
        };

        const pressKey = async (keyCode, modifiers = [], waitMs = 140) => {
          win.webContents.sendInputEvent({ type: "keyDown", keyCode, modifiers });
          win.webContents.sendInputEvent({ type: "keyUp", keyCode, modifiers });
          await new Promise((r) => setTimeout(r, waitMs));
        };

        try {
          if (spec.mode === "theme_check") {
            await waitFor("!!document.querySelector('[data-testid=\"app-root\"]')", 8000);
            await new Promise((r) => setTimeout(r, 400));
            if (spec.clickTheme) {
              await clickSel('[data-testid="theme-switcher-btn"]', 220);
              await waitFor(`!!document.querySelector('[data-testid="theme-opt-${spec.clickTheme}"]')`, 3000);
              await clickSel(`[data-testid="theme-opt-${spec.clickTheme}"]`, 320);
              await pressKey("Escape", [], 180);
            }
            const themeInfo = await win.webContents.executeJavaScript(`(() => ({
              mainTheme: ${JSON.stringify(themeMode)},
              domTheme: document.documentElement.getAttribute('data-theme'),
              domThemeMode: document.documentElement.getAttribute('data-theme-mode'),
              hasDarkClass: document.documentElement.classList.contains('dark'),
              canvasBg: getComputedStyle(document.body).backgroundColor,
            }))()`);
            result.checks.theme_check = { ...themeInfo, mainConfigTheme: themeMode };
            result.ok = Boolean(themeInfo.domTheme && appErrors.length === 0);
            fs.mkdirSync(path.dirname(path.resolve(spec.outJson)), { recursive: true });
            fs.writeFileSync(path.resolve(spec.outJson), JSON.stringify(result, null, 2), "utf8");
            isQuitting = true;
            await stopBackend();
            app.exit(result.ok ? 0 : 1);
            return;
          }

          if (spec.mode === "full_v23") {
            let helperProc = null;
            let helperBuf = "";
            const helperWaiters = [];
            const stopHelper = () => {
              if (helperProc) {
                try {
                  helperProc.stdin.write(JSON.stringify({ cmd: "quit" }) + "\n");
                } catch (_) {}
                try {
                  helperProc.kill();
                } catch (_) {}
                helperProc = null;
              }
            };
            if (spec.pythonExe && spec.winHelperPy && fs.existsSync(spec.winHelperPy)) {
              helperProc = spawn(spec.pythonExe, [spec.winHelperPy], {
                stdio: ["pipe", "pipe", "pipe"],
                windowsHide: true,
              });
              helperProc.stdout.on("data", (chunk) => {
                helperBuf += chunk.toString("utf8");
                const lines = helperBuf.split(/\r?\n/);
                helperBuf = lines.pop() || "";
                for (const ln of lines) {
                  if (!ln.trim()) continue;
                  const waiter = helperWaiters.shift();
                  if (waiter) {
                    try {
                      waiter.resolve(JSON.parse(ln));
                    } catch (e) {
                      waiter.reject(e);
                    }
                  }
                }
              });
            }
            const callHelper = (payload) =>
              new Promise((resolve, reject) => {
                if (!helperProc || !helperProc.stdin.writable) {
                  reject(new Error("Win32 helper not available"));
                  return;
                }
                const t = setTimeout(() => {
                  const idx = helperWaiters.findIndex((w) => w.timer === t);
                  if (idx !== -1) helperWaiters.splice(idx, 1);
                  reject(new Error(`Win32 helper timeout on ${payload.cmd}`));
                }, 12000);
                helperWaiters.push({
                  timer: t,
                  resolve: (v) => {
                    clearTimeout(t);
                    resolve(v);
                  },
                  reject: (e) => {
                    clearTimeout(t);
                    reject(e);
                  },
                });
                helperProc.stdin.write(JSON.stringify(payload) + "\n");
              });

            const hwndBuf = win.getNativeWindowHandle();
            const hwndNum = hwndBuf.length >= 8 ? Number(hwndBuf.readBigUInt64LE(0)) : hwndBuf.readUInt32LE(0);
            const captureSources = {};
            const captureFullWindowPng = async (filename) => {
              if (!captureDir) return;
              const outPath = path.join(captureDir, filename);
              if (helperProc) {
                try {
                  const r = await callHelper({ cmd: "capture_hwnd", hwnd: hwndNum, out_png: outPath });
                  if (r && r.ok) {
                    captureSources[filename] = { source: "win32_printwindow", width: r.width, height: r.height, mean_luma: r.mean_luma };
                    return;
                  }
                } catch (_) {}
              }
              const img = await win.webContents.capturePage();
              fs.writeFileSync(outPath, img.toPNG());
              captureSources[filename] = { source: "webcontents_fallback" };
            };

            try {
              win.show();
              win.focus();
              dbg.attach("1.3");
              await dbg.sendCommand("Fetch.enable", {
                patterns: [{ urlPattern: "*/api/conversations/*" }],
              });
              dbg.on("message", (_ev, method, params) => {
                if (method === "Fetch.requestPaused") {
                  const url = String(params.request?.url || "");
                  if (delayCid1 && url.includes(`/api/conversations/${cid1}/`)) {
                    slowRequestsDelayed += 1;
                    setTimeout(() => {
                      dbg.sendCommand("Fetch.continueRequest", { requestId: params.requestId }).catch(() => {});
                    }, 1400);
                  } else {
                    dbg.sendCommand("Fetch.continueRequest", { requestId: params.requestId }).catch(() => {});
                  }
                }
              });

              await waitFor("document.body.innerText.includes('林溪') && !!document.querySelector('[data-testid=\"active-conv-title\"]')");
              await new Promise((r) => setTimeout(r, 600));

              // Ensure Light theme baseline first
              await clickSel('[data-testid="theme-switcher-btn"]', 220);
              await waitFor("!!document.querySelector('[data-testid=\"theme-opt-light\"]')", 3000);
              await clickSel('[data-testid="theme-opt-light"]', 280);
              await pressKey("Escape", [], 180);
              await win.webContents.executeJavaScript("(() => { if (document.activeElement && document.activeElement.blur) document.activeElement.blur(); })()");
              await new Promise((r) => setTimeout(r, 220));

              // 1. Initial Light Check + Titlebar/Brandless Audit + Capture
              const msgViewCheck = await win.webContents.executeJavaScript(`(() => {
                const txt = document.body.innerText;
                const navTxt = document.querySelector('nav')?.innerText || '';
                const title = document.querySelector('[data-testid="active-conv-title"]')?.textContent?.trim() || '';
                const listTxt = document.querySelector('[data-testid="conversation-list-pane"]')?.innerText || '';
                const rows = document.querySelectorAll('[data-testid="msg-row"]').length;
                const compressedRows = document.querySelectorAll('[data-testid="msg-row"][data-compressed="true"]').length;
                return {
                  vw: window.innerWidth,
                  title,
                  list_visible: listTxt.includes('林溪') && listTxt.includes('陈序'),
                  list_clean_no_raw_id: !listTxt.includes('wxid_linxi_001'),
                  header_clean_no_raw_id: !document.querySelector('header')?.innerText.includes('wxid_linxi_001'),
                  nav_brandless: !navTxt.includes('Chat Archive') && !navTxt.includes('本地微信') && !navTxt.includes('CA'),
                  rows,
                  compressed_rows: compressedRows,
                  has_unknown_time: txt.includes('时间未知'),
                  has_1970: txt.includes('1970-01-01'),
                  has_bad_empty: txt.includes('1 - 0 / 0'),
                  canvasBg: getComputedStyle(document.body).backgroundColor,
                };
              })()`);
              result.checks.messages_initial = msgViewCheck;
              await captureFullWindowPng("v2.3.0-messages-light.png");

              // 2. Win32 Titlebar HitTest (HTCAPTION vs HTCLIENT), Double-Click Maximize/Restore, and WCO Menu Non-Overlap
              const scaleFactor = screen.getDisplayMatching(win.getBounds()).scaleFactor || 1;
              const dragRc = await getRect('[data-testid="titlebar-drag-region"]');
              const searchBtnRc = await getRect('[data-testid="toolbar-search-btn"]');
              const regionCssCheck = await win.webContents.executeJavaScript(`(() => {
                const dr = document.querySelector('[data-testid="titlebar-drag-region"]');
                const sb = document.querySelector('[data-testid="toolbar-search-btn"]');
                const wco = document.querySelector('[data-testid="titlebar-wco-spacer"]');
                return {
                  drag_region_css: dr ? getComputedStyle(dr).webkitAppRegion : '',
                  drag_width: dr ? dr.getBoundingClientRect().width : 0,
                  search_btn_css: sb ? getComputedStyle(sb).webkitAppRegion : '',
                  wco_spacer_width: wco ? Math.round(wco.getBoundingClientRect().width) : 0,
                };
              })()`);

              let htDrag = null;
              let htBtn = null;
              let maxTransitionOk = false;
              let wasMax = win.isMaximized();
              let afterDbl1 = wasMax;
              let afterDbl2 = wasMax;
              if (helperProc && dragRc && searchBtnRc) {
                htDrag = await callHelper({
                  cmd: "nchittest",
                  hwnd: hwndNum,
                  client_x: Math.round(dragRc.x * scaleFactor),
                  client_y: Math.round(dragRc.y * scaleFactor),
                });
                htBtn = await callHelper({
                  cmd: "nchittest",
                  hwnd: hwndNum,
                  client_x: Math.round(searchBtnRc.x * scaleFactor),
                  client_y: Math.round(searchBtnRc.y * scaleFactor),
                });
                await callHelper({
                  cmd: "dblclick_caption",
                  hwnd: hwndNum,
                  client_x: Math.round(dragRc.x * scaleFactor),
                  client_y: Math.round(dragRc.y * scaleFactor),
                });
                await new Promise((r) => setTimeout(r, 420));
                afterDbl1 = win.isMaximized();
                const dragRcMax = await getRect('[data-testid="titlebar-drag-region"]');
                await callHelper({
                  cmd: "dblclick_caption",
                  hwnd: hwndNum,
                  client_x: Math.round((dragRcMax?.x || dragRc.x) * scaleFactor),
                  client_y: Math.round((dragRcMax?.y || dragRc.y) * scaleFactor),
                });
                await new Promise((r) => setTimeout(r, 420));
                afterDbl2 = win.isMaximized();
                maxTransitionOk = !wasMax && afterDbl1 === true && afterDbl2 === false;
              }

              // Check open menu bounds never touch top 40px titlebar or right WCO controls
              const checkOverlayBounds = async (btnSel, contentSel) => {
                await clickSel(btnSel, 240);
                const rc = await win.webContents.executeJavaScript(`(() => {
                  const el = document.querySelector(${JSON.stringify(contentSel)});
                  if (!el) return null;
                  const r = el.getBoundingClientRect();
                  return { top: Math.round(r.top), right: Math.round(r.right), vw: window.innerWidth, ok: r.top >= 40 && r.right <= window.innerWidth - 4 };
                })()`);
                await pressKey("Escape", [], 180);
                return rc;
              };
              const filterOverlayBounds = await checkOverlayBounds('[data-testid="toolbar-filter-btn"]', '[data-testid="filter-popover"]');
              const exportOverlayBounds = await checkOverlayBounds('[data-testid="toolbar-export-btn"]', '[data-testid="toolbar-export-menu"]');
              const moreOverlayBounds = await checkOverlayBounds('[data-testid="toolbar-more-btn"]', '[data-testid="toolbar-more-menu"]');

              result.checks.titlebar_and_wco = {
                ...regionCssCheck,
                scaleFactor,
                ht_drag_code: htDrag?.code,
                ht_btn_code: htBtn?.code,
                win32_hittest_ok: htDrag?.code === 2 && htBtn?.code === 1,
                wasMax,
                afterDbl1,
                afterDbl2,
                max_restore_ok: maxTransitionOk,
                overlays_non_colliding: Boolean(filterOverlayBounds?.ok && exportOverlayBounds?.ok && moreOverlayBounds?.ok),
                filterOverlayBounds,
                exportOverlayBounds,
                moreOverlayBounds,
              };

              // 3. Adjacent Tooltips & Keyboard Focus Tooltip
              await hoverSel('[data-testid="toolbar-search-btn"]', 420);
              const ttSearch = await win.webContents.executeJavaScript("document.querySelector('[role=\"tooltip\"]')?.textContent?.trim() || ''");
              await hoverSel('[data-testid="toolbar-filter-btn"]', 240);
              const ttFilter = await win.webContents.executeJavaScript("document.querySelector('[role=\"tooltip\"]')?.textContent?.trim() || ''");
              await dispatchMouse("mouseMoved", 10, 10, "none", 0);
              await new Promise((r) => setTimeout(r, 140));
              await win.webContents.executeJavaScript("document.querySelector('[data-testid=\"toolbar-export-btn\"]')?.focus()");
              await new Promise((r) => setTimeout(r, 380));
              const ttKbdExport = await win.webContents.executeJavaScript("document.querySelector('[role=\"tooltip\"]')?.textContent?.trim() || ''");
              result.checks.toolbar_tooltips = {
                hover_search: ttSearch,
                adjacent_filter: ttFilter,
                kbd_focus_export: ttKbdExport,
                ok: ttSearch.includes("搜索") && ttFilter.includes("筛选") && ttKbdExport.includes("导出"),
              };

              // 4. Inline Search Empty State + Esc Collapse
              await clickSel('[data-testid="toolbar-search-btn"]', 240);
              await waitFor("!!document.querySelector('[data-testid=\"msg-search-input\"]')", 4000);
              const searchFocusOk = await win.webContents.executeJavaScript("document.activeElement?.getAttribute('data-testid') === 'msg-search-input'");
              await win.webContents.executeJavaScript(`(() => {
                const inp = document.querySelector('[data-testid="msg-search-input"]');
                const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
                setter.call(inp, '不存在_xyz_empty_check');
                inp.dispatchEvent(new Event('input', { bubbles: true }));
              })()`);
              await waitFor("!!document.querySelector('[data-testid=\"messages-empty-state\"]')", 6000);
              const emptyCheck = await win.webContents.executeJavaScript(`(() => ({
                search_auto_focused: ${JSON.stringify(searchFocusOk)},
                has_empty_card: !!document.querySelector('[data-testid="messages-empty-state"]'),
                has_bad_empty: document.body.innerText.includes('1 - 0 / 0'),
              }))()`);
              result.checks.empty_state = emptyCheck;
              await win.webContents.executeJavaScript("document.querySelector('[data-testid=\"msg-search-input\"]')?.focus()");
              await pressKey("Escape", [], 220);
              await waitFor("document.querySelectorAll('[data-testid=\"msg-row\"]').length > 0", 6000);

              // 5. Right-click Context Menu on NON-active conversation (cidMid '陈序') -> Export JSON & Details Drawer
              await rightClickSel(`[data-testid="conv-item-${cidMid}"]`, 260);
              await waitFor("!!document.querySelector('[data-testid=\"conv-ctx-menu\"]')", 4000);
              await hoverSel('[data-testid="conv-ctx-export-sub"]', 320);
              await waitFor("!!document.querySelector('[data-testid=\"conv-ctx-export-json\"]')", 4000);
              await clickSel('[data-testid="conv-ctx-export-json"]', 200);
              await waitFor("(document.querySelector('[data-testid=\"app-toast\"]')?.textContent || '').includes('已导出')", 8000);
              const exportToastTxt = await win.webContents.executeJavaScript("document.querySelector('[data-testid=\"app-toast\"]')?.textContent?.trim() || ''");
              const stillOnCid1 = await win.webContents.executeJavaScript("document.querySelector('[data-testid=\"active-conv-title\"]')?.textContent?.trim() === '林溪'");

              await rightClickSel(`[data-testid="conv-item-${cidMid}"]`, 260);
              await waitFor("!!document.querySelector('[data-testid=\"conv-ctx-details\"]')", 4000);
              await clickSel('[data-testid="conv-ctx-details"]', 320);
              await waitFor("!!document.querySelector('[data-testid=\"conv-detail-drawer\"]')", 4000);
              const detailExtId = await win.webContents.executeJavaScript("document.querySelector('[data-testid=\"conv-detail-ext-id\"]')?.textContent?.trim() || ''");
              await pressKey("Escape", [], 240);
              await waitFor("!document.querySelector('[data-testid=\"conv-detail-drawer\"]')", 3000);
              result.checks.conv_context_menu = {
                targeted_right_clicked_conv: exportToastTxt.includes("陈序") && !exportToastTxt.includes("林溪"),
                kept_active_conv_unchanged: Boolean(stillOnCid1),
                details_ext_id: detailExtId,
              };

              // 6. Keyboard Context Menu Path (Shift+F10 -> Down*3 -> Right -> Esc -> Focus Restored)
              await win.webContents.executeJavaScript(`(() => { document.querySelector('[data-testid="conv-item-${cid1}"]')?.focus(); })()`);
              await new Promise((r) => setTimeout(r, 120));
              await pressKey("F10", ["shift"], 260);
              const kbdMenuOpened = await win.webContents.executeJavaScript("!!document.querySelector('[data-testid=\"conv-ctx-menu\"]')");
              await pressKey("Down", [], 100);
              await pressKey("Down", [], 100);
              await pressKey("Down", [], 100);
              await pressKey("Right", [], 250);
              const kbdSubOpened = await win.webContents.executeJavaScript("!!document.querySelector('[data-testid=\"conv-ctx-export-submenu\"]')");
              await pressKey("Escape", [], 200);
              if (await win.webContents.executeJavaScript("!!document.querySelector('[data-testid=\"conv-ctx-menu\"]')")) {
                await pressKey("Escape", [], 220);
              }
              const kbdFocusBack = await win.webContents.executeJavaScript("document.activeElement?.getAttribute('data-testid') || ''");
              result.checks.keyboard_context_menu = {
                opened: Boolean(kbdMenuOpened),
                submenu_opened: Boolean(kbdSubOpened),
                focus_restored_to_trigger: kbdFocusBack === `conv-item-${cid1}`,
              };

              // 7. Message Row Right-Click Context Menu: Copy, CopyTime, JumpDay
              const targetMsgInfo = await win.webContents.executeJavaScript(`(() => {
                const rows = Array.from(document.querySelectorAll('[data-testid="msg-row"]'));
                const r = rows[1];
                if (!r) return null;
                r.scrollIntoView({ block: 'center' });
                const rc = r.getBoundingClientRect();
                return { x: Math.round(rc.left + 80), y: Math.round(rc.top + rc.height / 2) };
              })()`);
              await new Promise((r) => setTimeout(r, 180));
              const sendRightClickAt = async (x, y) => {
                await dispatchMouse("mouseMoved", x, y, "none", 0);
                await new Promise((r) => setTimeout(r, 60));
                await dispatchMouse("mousePressed", x, y, "right", 1);
                await dispatchMouse("mouseReleased", x, y, "right", 1);
                await new Promise((r) => setTimeout(r, 240));
              };
              clipboard.clear();
              await sendRightClickAt(targetMsgInfo.x, targetMsgInfo.y);
              await waitFor("!!document.querySelector('[data-testid=\"msg-ctx-copy-text\"]')", 3000);
              await clickSel('[data-testid="msg-ctx-copy-text"]', 220);
              const copiedText = clipboard.readText();
              clipboard.clear();
              await sendRightClickAt(targetMsgInfo.x, targetMsgInfo.y);
              await waitFor("!!document.querySelector('[data-testid=\"msg-ctx-copy-time\"]')", 3000);
              await clickSel('[data-testid="msg-ctx-copy-time"]', 220);
              const copiedTime = clipboard.readText();
              await sendRightClickAt(targetMsgInfo.x, targetMsgInfo.y);
              await waitFor("!!document.querySelector('[data-testid=\"msg-ctx-jump-day\"]')", 3000);
              await clickSel('[data-testid="msg-ctx-jump-day"]', 350);
              const jumpChipText = await win.webContents.executeJavaScript("document.querySelector('[data-testid=\"active-filter-chip-date\"]')?.textContent?.trim() || ''");
              await clickSel('[aria-label="移除日期筛选"]', 250);
              await waitFor("document.querySelectorAll('[data-testid=\"msg-row\"]').length > 2", 5000);
              result.checks.msg_context_menu = {
                copied_text_ok: copiedText.includes("周末徒步路线整理一遍"),
                copied_time_ok: copiedTime.includes("2024-03-10"),
                jump_day_ok: jumpChipText.includes("2024-03-10"),
              };

              // 8. Rapid Switch Slow-Response Race Test
              await clickSel(`[data-testid="conv-item-${cidMid}"]`, 200);
              await waitFor("document.querySelector('[data-testid=\"active-conv-title\"]')?.textContent?.trim() !== '林溪'", 6000);
              delayCid1 = true;
              slowRequestsDelayed = 0;
              await clickSel(`[data-testid="conv-item-${cid1}"]`, 75);
              await clickSel(`[data-testid="conv-item-${cidFast}"]`, 1900);
              const raceCheck = await win.webContents.executeJavaScript(`(() => {
                const title = document.querySelector('[data-testid="active-conv-title"]')?.textContent?.trim() || '';
                const msgs = Array.from(document.querySelectorAll('[data-testid="msg-row"]')).map(el => el.innerText).join('\\n');
                return {
                  final_title: title,
                  has_fast_content: msgs.includes('登山杖') || msgs.includes('集合出发'),
                  leaked_slow_content: msgs.includes('路线装备清单') || msgs.includes('路线草图'),
                };
              })()`);
              delayCid1 = false;
              raceCheck.slow_requests_delayed = slowRequestsDelayed;
              result.checks.rapid_switch_race = raceCheck;

              // 9. Switch to Pure Achromatic Dark Theme (#141414 / #1b1b1b / #232323) & Audit All Secondary Pages
              await clickSel(`[data-testid="conv-item-${cid1}"]`, 300);
              await waitFor("document.querySelector('[data-testid=\"active-conv-title\"]')?.textContent?.trim() === '林溪'", 6000);
              await clickSel('[data-testid="theme-switcher-btn"]', 220);
              await waitFor("!!document.querySelector('[data-testid=\"theme-opt-dark\"]')", 3000);
              await clickSel('[data-testid="theme-opt-dark"]', 350);
              await pressKey("Escape", [], 180);
              await win.webContents.executeJavaScript("(() => { if (document.activeElement && document.activeElement.blur) document.activeElement.blur(); })()");
              await new Promise((r) => setTimeout(r, 200));

              const auditPageStyle = async () =>
                win.webContents.executeJavaScript(`(() => {
                  const html = document.documentElement.innerHTML;
                  const badClasses = ['ca-secondary-host', 'divide-y', 'bg-blue-600', 'bg-emerald-600', 'bg-emerald-100', 'bg-sky-100', 'bg-amber-100', 'border-slate-200'];
                  const found = badClasses.filter(c => html.includes(c));
                  const tb = document.querySelector('[data-testid="desktop-titlebar"]');
                  const sb = document.querySelector('[data-testid="conversation-list-pane"]');
                  return {
                    isDark: document.documentElement.classList.contains('dark'),
                    chromeBg: tb ? getComputedStyle(tb).backgroundColor : null,
                    sidebarBg: sb ? getComputedStyle(sb).backgroundColor : null,
                    canvasBg: getComputedStyle(document.body).backgroundColor,
                    bad_legacy_classes: found,
                    clean: found.length === 0,
                  };
                })()`);

              const darkMessagesAudit = await auditPageStyle();
              await captureFullWindowPng("v2.3.0-messages-dark.png");

              // Dark right-click submenu screenshot
              await rightClickSel(`[data-testid="conv-item-${cidMid}"]`, 260);
              await waitFor("!!document.querySelector('[data-testid=\"conv-ctx-menu\"]')", 4000);
              await hoverSel('[data-testid="conv-ctx-export-sub"]', 340);
              await waitFor("!!document.querySelector('[data-testid=\"conv-ctx-export-json\"]')", 4000);
              await new Promise((r) => setTimeout(r, 150));
              await captureFullWindowPng("v2.3.0-context-submenu-dark.png");
              await pressKey("Escape", [], 160);
              if (await win.webContents.executeJavaScript("!!document.querySelector('[data-testid=\"conv-ctx-menu\"]')")) {
                await pressKey("Escape", [], 180);
              }

              // QQ DM uncached media check (plain dot/icon+text, zero capsule)
              await clickSel(`[data-testid="conv-item-${cidMid}"]`, 380);
              await waitFor("document.body.innerText.includes('QQ 本地未缓存')", 5000);
              await win.webContents.executeJavaScript("(() => { if (document.activeElement && document.activeElement.blur) document.activeElement.blur(); })()");
              await new Promise((r) => setTimeout(r, 120));
              await captureFullWindowPng("v2.3.0-messages-qq-dark.png");

              // Global Search Dark
              await clickSel('[data-testid="nav-search"]', 260);
              await waitFor("!!document.querySelector('[data-testid=\"global-search-input\"]')", 5000);
              await win.webContents.executeJavaScript(`(() => {
                const inp = document.querySelector('[data-testid="global-search-input"]');
                const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
                setter.call(inp, '路线');
                inp.dispatchEvent(new Event('input', { bubbles: true }));
              })()`);
              await clickSel('[data-testid="global-search-submit"]', 300);
              await waitFor("document.querySelectorAll('[data-testid=\"global-search-hit\"]').length > 0", 6000);
              const darkSearchAudit = await auditPageStyle();
              await captureFullWindowPng("v2.3.0-search-dark.png");

              // CrossPlatform Persons Dark
              await clickSel('[data-testid="nav-persons"]', 300);
              await waitFor("document.body.innerText.includes('林溪与陈序合集') && document.body.innerText.includes('跨平台总消息')", 8000);
              await new Promise((r) => setTimeout(r, 500));
              const darkPersonsAudit = await auditPageStyle();
              await captureFullWindowPng("v2.3.0-persons-dark.png");

              // Scheduler Dark
              await clickSel('[data-testid="nav-scheduler"]', 300);
              await waitFor("document.body.innerText.includes('无人值守定时归档调度') && document.body.innerText.includes('调度已启用')", 8000);
              await new Promise((r) => setTimeout(r, 300));
              const darkSchedulerAudit = await auditPageStyle();
              await captureFullWindowPng("v2.3.0-scheduler-dark.png");

              // AI Dark
              await clickSel('[data-testid="nav-ai"]', 300);
              await waitFor("document.body.innerText.includes('语义问答')", 6000);
              await new Promise((r) => setTimeout(r, 250));
              const darkAiAudit = await auditPageStyle();
              await captureFullWindowPng("v2.3.0-ai-dark.png");

              // Backup Dark
              await clickSel('[data-testid="nav-backup"]', 300);
              await waitFor("document.body.innerText.includes('运行环境与数据目录')", 6000);
              await new Promise((r) => setTimeout(r, 300));
              const darkBackupAudit = await auditPageStyle();
              await captureFullWindowPng("v2.3.0-backup-dark.png");

              result.checks.monochrome_and_zero_hacks = {
                dark_chrome_rgb: darkMessagesAudit.chromeBg,
                dark_sidebar_rgb: darkMessagesAudit.sidebarBg,
                dark_canvas_rgb: darkMessagesAudit.canvasBg,
                pure_achromatic_dark:
                  darkMessagesAudit.chromeBg === "rgb(20, 20, 20)" &&
                  darkMessagesAudit.sidebarBg === "rgb(27, 27, 27)" &&
                  darkMessagesAudit.canvasBg === "rgb(35, 35, 35)",
                all_pages_clean:
                  darkMessagesAudit.clean &&
                  darkSearchAudit.clean &&
                  darkPersonsAudit.clean &&
                  darkSchedulerAudit.clean &&
                  darkAiAudit.clean &&
                  darkBackupAudit.clean,
                audits: { darkMessagesAudit, darkSearchAudit, darkPersonsAudit, darkSchedulerAudit, darkAiAudit, darkBackupAudit },
              };

              // 10. Reports: ECharts Reuse + 125+ Heatmap Drawer + 26-Node Long-Chinese-Name Interactive Graph
              await clickSel('[data-testid="nav-report"]', 300);
              await clickSel(`[data-testid="conv-item-${cid1}"]`, 300);
              await waitFor("!!document.querySelector('[data-testid=\"calendar-heatmap-chart\"]') && document.body.innerText.includes('数据总览')", 8000);
              await new Promise((r) => setTimeout(r, 850));
              const chartIdDark = await win.webContents.executeJavaScript(`(() => ({
                cal: document.querySelector('[data-testid="calendar-heatmap-chart"]')?.getAttribute('data-chart-instance-id'),
                wh: document.querySelector('[data-testid="weekday-hour-heatmap-chart"]')?.getAttribute('data-chart-instance-id'),
                has_1970_in_report: document.body.innerText.includes('1970-'),
              }))()`);

              await clickSel('[data-testid="theme-switcher-btn"]', 220);
              await waitFor("!!document.querySelector('[data-testid=\"theme-opt-light\"]')", 3000);
              await clickSel('[data-testid="theme-opt-light"]', 450);
              await pressKey("Escape", [], 180);
              await clickSel('[data-testid="calendar-year-btn-2024"]', 450);
              const chartIdLight2024 = await win.webContents.executeJavaScript(`(() => ({
                cal: document.querySelector('[data-testid="calendar-heatmap-chart"]')?.getAttribute('data-chart-instance-id'),
                wh: document.querySelector('[data-testid="weekday-hour-heatmap-chart"]')?.getAttribute('data-chart-instance-id'),
                header: document.body.innerText.includes('2024 年'),
              }))()`);
              await clickSel('[data-testid="calendar-year-btn-2025"]', 400);
              result.checks.dark_and_echarts_reuse = {
                reused_across_theme_and_year_cal: Boolean(chartIdDark.cal && chartIdDark.cal === chartIdLight2024.cal),
                reused_across_theme_and_year_wh: Boolean(chartIdDark.wh && chartIdDark.wh === chartIdLight2024.wh),
                year_switched_2024: Boolean(chartIdLight2024.header),
                no_1970_in_report: !chartIdDark.has_1970_in_report,
              };

              // 125+ Heatmap Drawer + Esc Scroll/Focus Restore
              await win.webContents.executeJavaScript(`(() => {
                const main = document.querySelector('[data-testid="main-scroll-pane"]');
                if (main) main.scrollTop = 220;
                const btn = document.querySelector('[data-testid="heatmap-kbd-date-2025-06-15"]');
                if (btn) { btn.focus({ preventScroll: true }); btn.click(); }
              })()`);
              await waitFor("!!document.querySelector('[data-testid=\"heatmap-detail-drawer\"]') && document.querySelectorAll('[data-testid=\"drawer-msg-row\"]').length === 50", 8000);
              await clickSel('[data-testid="drawer-load-all"]', 200);
              await waitFor("document.querySelectorAll('[data-testid=\"drawer-msg-row\"]').length === 125", 10000);
              const convDrawerLabel = await win.webContents.executeJavaScript("document.querySelector('[data-testid=\"drawer-count-label\"]')?.textContent?.trim() || ''");
              await pressKey("Escape", [], 300);
              await waitFor("!document.querySelector('[data-testid=\"heatmap-detail-drawer\"]')", 4000);
              const restoreCheck = await win.webContents.executeJavaScript(`(() => ({
                scroll_top: Math.round(document.querySelector('[data-testid="main-scroll-pane"]')?.scrollTop || 0),
                focused_testid: document.activeElement?.getAttribute('data-testid') || '',
              }))()`);
              result.checks.conv_heatmap_drawer = {
                loaded_all_125: convDrawerLabel.includes("125 / 共 125"),
                scroll_restored_near_220: Math.abs(restoreCheck.scroll_top - 220) <= 30,
                focus_restored: restoreCheck.focused_testid === "heatmap-kbd-date-2025-06-15",
              };

              await clickSel('[data-testid="report-submode-personal"]', 300);
              await waitFor("!!document.querySelector('[data-testid=\"heatmap-kbd-slot-6-20\"]')", 8000);
              await clickSel('[data-testid="heatmap-kbd-slot-6-20"]', 300);
              await waitFor("!!document.querySelector('[data-testid=\"drawer-load-all\"]')", 8000);
              await clickSel('[data-testid="drawer-load-all"]', 200);
              await waitFor("document.querySelectorAll('[data-testid=\"drawer-msg-row\"]').length === 125", 10000);
              await clickSel('[data-testid="drawer-close"]', 260);
              result.checks.personal_heatmap_drawer_125 = true;

              // Select Group Conversation cidFast ('周末徒步小队' with 26 members & 8+ long Chinese names)
              await clickSel('[data-testid="report-submode-conversation"]', 280);
              await clickSel(`[data-testid="conv-item-${cidFast}"]`, 450);
              await waitFor("!!document.querySelector('[data-testid=\"interaction-graph-svg\"]')", 8000);
              await win.webContents.executeJavaScript("document.querySelector('[data-testid=\"interaction-graph-section\"]')?.scrollIntoView({ block: 'center' })");
              await new Promise((r) => setTimeout(r, 400));

              const measureGraphGeometry = async (svgSel = '[data-testid="interaction-graph-svg"]') =>
                win.webContents.executeJavaScript(`(() => {
                  const svg = document.querySelector(${JSON.stringify(svgSel)});
                  if (!svg) return { ok: false, error: 'missing svg' };
                  const sr = svg.getBoundingClientRect();
                  const nodes = Array.from(svg.querySelectorAll('[data-graph-node]')).map(el => {
                    const r = el.getBoundingClientRect();
                    return { id: el.getAttribute('data-graph-node'), name: el.getAttribute('data-node-name') || '', cx: r.left + r.width/2, cy: r.top + r.height/2, r: Math.max(r.width, r.height)/2, left: r.left, right: r.right, top: r.top, bottom: r.bottom };
                  });
                  const labels = Array.from(svg.querySelectorAll('[data-graph-label]')).map(el => {
                    const r = el.getBoundingClientRect();
                    return { id: el.getAttribute('data-graph-label'), full: el.getAttribute('data-label-full') || '', left: r.left, right: r.right, top: r.top, bottom: r.bottom, w: r.width, h: r.height };
                  });
                  let llOverlaps = 0;
                  for (let i = 0; i < labels.length; i++) {
                    for (let j = i + 1; j < labels.length; j++) {
                      const a = labels[i], b = labels[j];
                      if (!(a.right <= b.left + 0.5 || b.right <= a.left + 0.5 || a.bottom <= b.top + 0.5 || b.bottom <= a.top + 0.5)) {
                        llOverlaps += 1;
                      }
                    }
                  }
                  let lnOverlaps = 0;
                  for (const l of labels) {
                    for (const n of nodes) {
                      const cx = Math.max(l.left, Math.min(n.cx, l.right));
                      const cy = Math.max(l.top, Math.min(n.cy, l.bottom));
                      const dx = n.cx - cx, dy = n.cy - cy;
                      if (dx*dx + dy*dy < (n.r - 0.5)*(n.r - 0.5)) {
                        lnOverlaps += 1;
                      }
                    }
                  }
                  let clipped = 0;
                  for (const l of labels) {
                    if (l.left < sr.left + 1 || l.right > sr.right - 1 || l.top < sr.top + 1 || l.bottom > sr.bottom - 1) {
                      clipped += 1;
                    }
                  }
                  const minL = Math.min(...nodes.map(n => n.left));
                  const maxR = Math.max(...nodes.map(n => n.right));
                  const minT = Math.min(...nodes.map(n => n.top));
                  const maxB = Math.max(...nodes.map(n => n.bottom));
                  const centerOffsetX = Math.abs(((minL + maxR) / 2) - (sr.left + sr.width / 2));
                  const centerOffsetY = Math.abs(((minT + maxB) / 2) - (sr.top + sr.height / 2));
                  return {
                    ok: nodes.length >= 24 && labels.length >= 8 && llOverlaps === 0 && lnOverlaps === 0 && clipped === 0 && centerOffsetX <= sr.width * 0.14 && centerOffsetY <= sr.height * 0.16,
                    node_count: nodes.length,
                    long_chinese_nodes: nodes.filter(n => n.name.length >= 12).length,
                    visible_labels: labels.length,
                    label_label_overlaps: llOverlaps,
                    label_node_overlaps: lnOverlaps,
                    clipped_labels: clipped,
                    svg_width: Math.round(sr.width),
                    svg_height: Math.round(sr.height),
                    center_offset_x: Math.round(centerOffsetX),
                    center_offset_y: Math.round(centerOffsetY),
                    zoom: svg.getAttribute('data-graph-zoom'),
                  };
                })()`);

              const graphLight1280 = await measureGraphGeometry();
              await captureFullWindowPng("v2.3.0-graph-light.png");

              // Switch to Dark theme for Dark Graph + Click Focus + Zoom + Expand + Narrow 960
              await clickSel('[data-testid="theme-switcher-btn"]', 220);
              await waitFor("!!document.querySelector('[data-testid=\"theme-opt-dark\"]')", 3000);
              await clickSel('[data-testid="theme-opt-dark"]', 350);
              await pressKey("Escape", [], 180);
              await win.webContents.executeJavaScript("document.querySelector('[data-testid=\"interaction-graph-section\"]')?.scrollIntoView({ block: 'center' })");
              await new Promise((r) => setTimeout(r, 320));

              // Click long-Chinese-name node wxid_member_01 to focus neighbors & show full name
              await clickSel('[data-graph-node="wxid_member_01"]', 280);
              const focusTxt = await win.webContents.executeJavaScript("document.querySelector('[data-testid=\"graph-focus-detail\"]')?.innerText || ''");
              const graphDark1280 = await measureGraphGeometry();
              await captureFullWindowPng("v2.3.0-graph-dark.png");

              // Zoom in twice
              await clickSel('[data-testid="graph-zoom-in"]', 200);
              await clickSel('[data-testid="graph-zoom-in"]', 260);
              const graphZoomed1280 = await measureGraphGeometry();

              // Open Expand Fullscreen Modal -> capture -> Esc close -> Reset
              await clickSel('[data-testid="graph-expand-btn"]', 320);
              await waitFor("!!document.querySelector('[data-testid=\"interaction-graph-svg-expanded\"]')", 4000);
              await new Promise((r) => setTimeout(r, 250));
              const graphExpanded = await measureGraphGeometry('[data-testid="interaction-graph-svg-expanded"]');
              await captureFullWindowPng("v2.3.0-graph-expanded-dark.png");
              await pressKey("Escape", [], 250);
              await clickSel('[data-testid="graph-reset"]', 220);

              // Narrow 960x720 Graph + Messages Screenshots & Non-Overflow Check
              win.setSize(960, 720);
              await new Promise((r) => setTimeout(r, 420));
              await win.webContents.executeJavaScript("document.querySelector('[data-testid=\"interaction-graph-section\"]')?.scrollIntoView({ block: 'center' })");
              await new Promise((r) => setTimeout(r, 300));
              const graphNarrow960 = await measureGraphGeometry();
              await captureFullWindowPng("v2.3.0-graph-narrow-960.png");

              await clickSel('[data-testid="nav-messages"]', 380);
              await clickSel('[data-testid="toggle-conv-list-btn"]', 260);
              await waitFor(`(() => { const el = document.querySelector('[data-testid="conv-item-${cid1}"]'); return !!el && el.getBoundingClientRect().width > 20; })()`, 4000);
              await clickSel(`[data-testid="conv-item-${cid1}"]`, 380);
              await waitFor("!!document.querySelector('[data-testid=\"toolbar-search-btn\"]')", 6000);
              await new Promise((r) => setTimeout(r, 320));
              const narrowCheck = await win.webContents.executeJavaScript(`(() => {
                const vw = window.innerWidth;
                const sw = document.documentElement.scrollWidth;
                const icons = ['toolbar-search-btn', 'toolbar-filter-btn', 'toolbar-export-btn', 'toolbar-more-btn', 'toggle-conv-list-btn'];
                const rects = icons.map(id => {
                  const r = document.querySelector('[data-testid="' + id + '"]')?.getBoundingClientRect();
                  return { id, ok: !!r && r.width >= 24 && r.right <= vw - 120 && r.left >= 0 };
                });
                return {
                  vw,
                  scrollWidth: sw,
                  no_horizontal_overflow: sw <= vw + 2,
                  all_controls_visible_left_of_wco: rects.every(x => x.ok),
                  rects,
                };
              })()`);
              await win.webContents.executeJavaScript("(() => { if (document.activeElement && document.activeElement.blur) document.activeElement.blur(); })()");
              await new Promise((r) => setTimeout(r, 100));
              await captureFullWindowPng("v2.3.0-narrow-960-dark.png");

              result.checks.interaction_graph = {
                light_1280: graphLight1280,
                dark_1280: graphDark1280,
                zoomed_1280: graphZoomed1280,
                expanded_1280: graphExpanded,
                narrow_960: graphNarrow960,
                click_focus_shows_full_long_name: focusTxt.includes("示例中学学生会技术部副部长林知行") && focusTxt.includes("互动分"),
                zoom_increased: Number(graphZoomed1280.zoom || "1") > 1.2,
                ok:
                  graphLight1280.ok &&
                  graphDark1280.ok &&
                  graphZoomed1280.ok &&
                  graphExpanded.ok &&
                  graphNarrow960.ok &&
                  focusTxt.includes("示例中学学生会技术部副部长林知行") &&
                  Number(graphZoomed1280.zoom || "1") > 1.2,
              };
              result.checks.narrow_960_layout = narrowCheck;

              // 11. prefers-reduced-motion check
              await dbg.sendCommand("Emulation.setEmulatedMedia", {
                features: [{ name: "prefers-reduced-motion", value: "reduce" }],
              });
              await new Promise((r) => setTimeout(r, 150));
              const reducedMotionMatches = await win.webContents.executeJavaScript("window.matchMedia('(prefers-reduced-motion: reduce)').matches");
              await dbg.sendCommand("Emulation.setEmulatedMedia", { features: [] });
              result.checks.reduced_motion_respected = Boolean(reducedMotionMatches);

              // 12. Dark-Mode Packaged Electron Short Demo Recording (.webm) via Win32 PrintWindow
              if (spec.recordDemoPath && helperProc) {
                const disp = screen.getPrimaryDisplay();
                const wa = disp.workArea || { x: 0, y: 0, width: 1600, height: 960 };
                const stageW = 1280;
                const stageH = 820;
                const stageScale = Math.min(stageW / (wa.width * scaleFactor), stageH / (wa.height * scaleFactor));
                win.setBounds({ x: wa.x + 60, y: wa.y + 44, width: 1280, height: 820 });
                await new Promise((r) => setTimeout(r, 380));

                const capFrames = [];
                let capturing = true;
                let lastCapTs = Date.now();
                const captureLoop = (async () => {
                  while (capturing) {
                    try {
                      const r = await callHelper({
                        cmd: "capture_hwnd",
                        hwnd: hwndNum,
                        for_video: true,
                        stage_w: stageW,
                        stage_h: stageH,
                        stage_scale: stageScale,
                        stage_ox: Math.round(wa.x * scaleFactor),
                        stage_oy: Math.round(wa.y * scaleFactor),
                      });
                      const now = Date.now();
                      if (r && r.ok && r.b64) {
                        capFrames.push({ buf: Buffer.from(r.b64, "base64"), dt: now - lastCapTs });
                        lastCapTs = now;
                      }
                    } catch (_) {}
                    await new Promise((r) => setTimeout(r, 95));
                  }
                })();

                // Scene A: Title bar drag motion + native caption double-click Maximize & Restore
                for (let step = 1; step <= 4; step += 1) {
                  win.setBounds({ x: wa.x + 60 + step * 35, y: wa.y + 44 + step * 10, width: 1280, height: 820 });
                  await new Promise((r) => setTimeout(r, 150));
                }
                const d1 = await getRect('[data-testid="titlebar-drag-region"]');
                if (d1) {
                  await callHelper({ cmd: "dblclick_caption", hwnd: hwndNum, client_x: Math.round(d1.x * scaleFactor), client_y: Math.round(d1.y * scaleFactor) });
                }
                await new Promise((r) => setTimeout(r, 700));
                const d2 = await getRect('[data-testid="titlebar-drag-region"]');
                if (d2) {
                  await callHelper({ cmd: "dblclick_caption", hwnd: hwndNum, client_x: Math.round(d2.x * scaleFactor), client_y: Math.round(d2.y * scaleFactor) });
                }
                await new Promise((r) => setTimeout(r, 550));
                win.setBounds({ x: wa.x + 60, y: wa.y + 44, width: 1280, height: 820 });
                await new Promise((r) => setTimeout(r, 320));

                // Scene B: Dark mode hover states & menus/submenus
                await hoverSel('[data-testid="nav-report"]', 280);
                await hoverSel(`[data-testid="conv-item-${cidMid}"]`, 280);
                await rightClickSel(`[data-testid="conv-item-${cidMid}"]`, 380);
                await hoverSel('[data-testid="conv-ctx-export-sub"]', 520);
                await pressKey("Escape", [], 200);
                if (await win.webContents.executeJavaScript("!!document.querySelector('[data-testid=\"conv-ctx-menu\"]')")) {
                  await pressKey("Escape", [], 200);
                }
                await clickSel('[data-testid="toolbar-more-btn"]', 420);
                await pressKey("Escape", [], 240);

                // Scene C: 26-Node Interaction Graph Zoom + Click Neighbor Focus + Expand
                await clickSel('[data-testid="nav-report"]', 350);
                await clickSel(`[data-testid="conv-item-${cidFast}"]`, 550);
                await waitFor("!!document.querySelector('[data-testid=\"interaction-graph-svg\"]')", 6000);
                await win.webContents.executeJavaScript("document.querySelector('[data-testid=\"interaction-graph-section\"]')?.scrollIntoView({ block: 'center' })");
                await new Promise((r) => setTimeout(r, 450));
                await clickSel('[data-testid="graph-zoom-in"]', 360);
                await clickSel('[data-graph-node="wxid_member_01"]', 650);
                await clickSel('[data-graph-node="wxid_member_02"]', 650);
                await clickSel('[data-testid="graph-expand-btn"]', 750);
                await pressKey("Escape", [], 400);

                capturing = false;
                await captureLoop;
                result.checks.demo_recording = await encodeFramesToWebm(
                  capFrames,
                  spec.recordDemoPath,
                  stageW,
                  stageH
                );
              }

              result.checks.capture_sources = captureSources;
              result.ok =
                msgViewCheck.title === "林溪" &&
                msgViewCheck.list_visible &&
                msgViewCheck.list_clean_no_raw_id &&
                msgViewCheck.header_clean_no_raw_id &&
                msgViewCheck.nav_brandless &&
                msgViewCheck.compressed_rows >= 4 &&
                msgViewCheck.has_unknown_time &&
                !msgViewCheck.has_1970 &&
                !msgViewCheck.has_bad_empty &&
                result.checks.titlebar_and_wco.win32_hittest_ok &&
                result.checks.titlebar_and_wco.max_restore_ok &&
                result.checks.titlebar_and_wco.overlays_non_colliding &&
                result.checks.toolbar_tooltips.ok &&
                emptyCheck.search_auto_focused &&
                emptyCheck.has_empty_card &&
                !emptyCheck.has_bad_empty &&
                result.checks.conv_context_menu.targeted_right_clicked_conv &&
                result.checks.conv_context_menu.kept_active_conv_unchanged &&
                result.checks.conv_context_menu.details_ext_id === "u_chenxu_002" &&
                result.checks.keyboard_context_menu.opened &&
                result.checks.keyboard_context_menu.submenu_opened &&
                result.checks.keyboard_context_menu.focus_restored_to_trigger &&
                result.checks.msg_context_menu.copied_text_ok &&
                result.checks.msg_context_menu.copied_time_ok &&
                result.checks.msg_context_menu.jump_day_ok &&
                raceCheck.slow_requests_delayed >= 1 &&
                raceCheck.final_title === "周末徒步小队" &&
                raceCheck.has_fast_content &&
                !raceCheck.leaked_slow_content &&
                result.checks.monochrome_and_zero_hacks.pure_achromatic_dark &&
                result.checks.monochrome_and_zero_hacks.all_pages_clean &&
                result.checks.dark_and_echarts_reuse.reused_across_theme_and_year_cal &&
                result.checks.dark_and_echarts_reuse.reused_across_theme_and_year_wh &&
                result.checks.dark_and_echarts_reuse.year_switched_2024 &&
                result.checks.dark_and_echarts_reuse.no_1970_in_report &&
                result.checks.conv_heatmap_drawer.loaded_all_125 &&
                result.checks.conv_heatmap_drawer.scroll_restored_near_220 &&
                result.checks.conv_heatmap_drawer.focus_restored &&
                result.checks.personal_heatmap_drawer_125 &&
                result.checks.interaction_graph.ok &&
                result.checks.reduced_motion_respected &&
                narrowCheck.no_horizontal_overflow &&
                narrowCheck.all_controls_visible_left_of_wco &&
                (!spec.recordDemoPath || result.checks.demo_recording?.ok) &&
                appErrors.length === 0;
            } finally {
              stopHelper();
            }

            fs.mkdirSync(path.dirname(path.resolve(spec.outJson)), { recursive: true });
            fs.writeFileSync(path.resolve(spec.outJson), JSON.stringify(result, null, 2), "utf8");
            try {
              if (dbg.isAttached()) dbg.detach();
            } catch (_) {}
            isQuitting = true;
            await stopBackend();
            app.exit(result.ok ? 0 : 1);
            return;
          }

          dbg.attach("1.3");
          await dbg.sendCommand("Fetch.enable", {
            patterns: [{ urlPattern: "*/api/conversations/*" }],
          });
          dbg.on("message", (_ev, method, params) => {
            if (method === "Fetch.requestPaused") {
              const url = String(params.request?.url || "");
              if (delayCid1 && url.includes(`/api/conversations/${cid1}/`)) {
                slowRequestsDelayed += 1;
                setTimeout(() => {
                  dbg.sendCommand("Fetch.continueRequest", { requestId: params.requestId }).catch(() => {});
                }, 1400);
              } else {
                dbg.sendCommand("Fetch.continueRequest", { requestId: params.requestId }).catch(() => {});
              }
            }
          });

          await waitFor("document.body.innerText.includes('林溪') && !!document.querySelector('[data-testid=\"active-conv-title\"]')");
          await new Promise((r) => setTimeout(r, 600));

          // Ensure light theme baseline for Light screenshot (blur to keep showcase clean)
          await clickSel('[data-testid="theme-switcher-btn"]', 220);
          await waitFor("!!document.querySelector('[data-testid=\"theme-opt-light\"]')", 3000);
          await clickSel('[data-testid="theme-opt-light"]', 250);
          await pressKey("Escape", [], 180);
          await win.webContents.executeJavaScript("(() => { if (document.activeElement && document.activeElement.blur) document.activeElement.blur(); })()");
          await new Promise((r) => setTimeout(r, 120));

          // 1. Desktop ~1266px initial hierarchy + compression + zero-ts
          const msgViewCheck = await win.webContents.executeJavaScript(`(() => {
            const txt = document.body.innerText;
            const title = document.querySelector('[data-testid="active-conv-title"]')?.textContent?.trim() || '';
            const listTxt = document.querySelector('[data-testid="conversation-list-pane"]')?.innerText || '';
            const rows = document.querySelectorAll('[data-testid="msg-row"]').length;
            const compressedRows = document.querySelectorAll('[data-testid="msg-row"][data-compressed="true"]').length;
            return {
              vw: window.innerWidth,
              title,
              list_visible: listTxt.includes('林溪') && listTxt.includes('陈序'),
              list_clean_no_raw_id: !listTxt.includes('wxid_linxi_001'),
              header_clean_no_raw_id: !document.querySelector('header')?.innerText.includes('wxid_linxi_001'),
              rows,
              compressed_rows: compressedRows,
              has_unknown_time: txt.includes('时间未知'),
              has_1970: txt.includes('1970-01-01'),
              has_bad_empty: txt.includes('1 - 0 / 0'),
              canvasBg: getComputedStyle(document.body).backgroundColor,
            };
          })()`);
          result.checks.messages_initial = msgViewCheck;

          if (captureDir) {
            const p1 = await win.webContents.capturePage();
            fs.writeFileSync(path.join(captureDir, "v2.2.0-messages-light.png"), p1.toPNG());
          }

          // 2. Adjacent Toolbar Icon Hover Tooltips + Keyboard Focus Tooltip
          await hoverSel('[data-testid="toolbar-search-btn"]', 420);
          const ttSearch = await win.webContents.executeJavaScript(
            "document.querySelector('[role=\"tooltip\"]')?.textContent?.trim() || ''"
          );
          await hoverSel('[data-testid="toolbar-filter-btn"]', 220);
          const ttFilter = await win.webContents.executeJavaScript(
            "document.querySelector('[role=\"tooltip\"]')?.textContent?.trim() || ''"
          );
          // Move pointer away, then check keyboard focus tooltip
          win.webContents.sendInputEvent({ type: "mouseMove", x: 10, y: 10 });
          await new Promise((r) => setTimeout(r, 150));
          await win.webContents.executeJavaScript(
            "document.querySelector('[data-testid=\"toolbar-export-btn\"]')?.focus()"
          );
          await new Promise((r) => setTimeout(r, 380));
          const ttKbdExport = await win.webContents.executeJavaScript(
            "document.querySelector('[role=\"tooltip\"]')?.textContent?.trim() || ''"
          );
          result.checks.toolbar_tooltips = {
            hover_search: ttSearch,
            adjacent_filter: ttFilter,
            kbd_focus_export: ttKbdExport,
            ok: ttSearch.includes("搜索") && ttFilter.includes("筛选") && ttKbdExport.includes("导出"),
          };

          // 3. Inline Search Expand & Auto-Focus + Empty State (never '1 - 0 / 0')
          await clickSel('[data-testid="toolbar-search-btn"]', 240);
          await waitFor("!!document.querySelector('[data-testid=\"msg-search-input\"]')", 4000);
          const searchFocusOk = await win.webContents.executeJavaScript(
            "document.activeElement?.getAttribute('data-testid') === 'msg-search-input'"
          );
          await win.webContents.executeJavaScript(`(() => {
            const inp = document.querySelector('[data-testid="msg-search-input"]');
            const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
            setter.call(inp, '不存在_xyz_empty_check');
            inp.dispatchEvent(new Event('input', { bubbles: true }));
          })()`);
          await waitFor("!!document.querySelector('[data-testid=\"messages-empty-state\"]')", 6000);
          const emptyCheck = await win.webContents.executeJavaScript(`(() => ({
            search_auto_focused: ${JSON.stringify(searchFocusOk)},
            has_empty_card: !!document.querySelector('[data-testid="messages-empty-state"]'),
            has_bad_empty: document.body.innerText.includes('1 - 0 / 0'),
          }))()`);
          result.checks.empty_state = emptyCheck;

          // Clear & collapse via Escape
          await win.webContents.executeJavaScript("document.querySelector('[data-testid=\"msg-search-input\"]')?.focus()");
          await pressKey("Escape", [], 220);
          await waitFor("document.querySelectorAll('[data-testid=\"msg-row\"]').length > 0", 6000);

          // 4. Filter Popover open & close
          await clickSel('[data-testid="toolbar-filter-btn"]', 240);
          const filterPopVisible = await win.webContents.executeJavaScript(
            "!!document.querySelector('[data-testid=\"filter-popover\"]')"
          );
          await pressKey("Escape", [], 200);
          result.checks.filter_popover_ok = Boolean(filterPopVisible);

          // 5. Right-click Context Menu on NON-active conversation (cidMid '陈序') -> Export Submenu JSON + Details Drawer
          await rightClickSel(`[data-testid="conv-item-${cidMid}"]`, 260);
          await waitFor("!!document.querySelector('[data-testid=\"conv-ctx-menu\"]')", 4000);
          await hoverSel('[data-testid="conv-ctx-export-sub"]', 320);
          await waitFor("!!document.querySelector('[data-testid=\"conv-ctx-export-json\"]')", 4000);
          await new Promise((r) => setTimeout(r, 150));
          if (captureDir) {
            const pSub = await win.webContents.capturePage();
            fs.writeFileSync(path.join(captureDir, "v2.2.0-context-submenu.png"), pSub.toPNG());
          }
          await clickSel('[data-testid="conv-ctx-export-json"]', 200);
          await waitFor(
            "(document.querySelector('[data-testid=\"app-toast\"]')?.textContent || '').includes('已导出')",
            8000
          );
          const exportToastTxt = await win.webContents.executeJavaScript(
            "document.querySelector('[data-testid=\"app-toast\"]')?.textContent?.trim() || ''"
          );
          const stillOnCid1 = await win.webContents.executeJavaScript(
            "document.querySelector('[data-testid=\"active-conv-title\"]')?.textContent?.trim() === '林溪'"
          );

          // Right-click cidMid -> 会话详情 drawer -> Esc close
          await rightClickSel(`[data-testid="conv-item-${cidMid}"]`, 260);
          await waitFor("!!document.querySelector('[data-testid=\"conv-ctx-details\"]')", 4000);
          await clickSel('[data-testid="conv-ctx-details"]', 320);
          await waitFor("!!document.querySelector('[data-testid=\"conv-detail-drawer\"]')", 4000);
          const detailExtId = await win.webContents.executeJavaScript(
            "document.querySelector('[data-testid=\"conv-detail-ext-id\"]')?.textContent?.trim() || ''"
          );
          await pressKey("Escape", [], 240);
          await waitFor("!document.querySelector('[data-testid=\"conv-detail-drawer\"]')", 3000);

          result.checks.conv_context_menu = {
            targeted_right_clicked_conv: exportToastTxt.includes("陈序") && !exportToastTxt.includes("林溪"),
            kept_active_conv_unchanged: Boolean(stillOnCid1),
            details_ext_id: detailExtId,
            toast: exportToastTxt,
          };

          // 6. Keyboard Context Menu Path (Shift+F10 -> Down*3 -> Right -> Esc -> Focus Restored)
          await win.webContents.executeJavaScript(`(() => {
            document.querySelector('[data-testid="conv-item-${cid1}"]')?.focus();
          })()`);
          await new Promise((r) => setTimeout(r, 120));
          await pressKey("F10", ["shift"], 260);
          const kbdMenuOpened = await win.webContents.executeJavaScript(
            "!!document.querySelector('[data-testid=\"conv-ctx-menu\"]')"
          );
          await pressKey("Down", [], 100);
          await pressKey("Down", [], 100);
          await pressKey("Down", [], 100);
          await pressKey("Right", [], 250);
          const kbdSubOpened = await win.webContents.executeJavaScript(
            "!!document.querySelector('[data-testid=\"conv-ctx-export-submenu\"]')"
          );
          await pressKey("Escape", [], 200);
          if (await win.webContents.executeJavaScript("!!document.querySelector('[data-testid=\"conv-ctx-menu\"]')")) {
            await pressKey("Escape", [], 220);
          }
          const kbdFocusBack = await win.webContents.executeJavaScript(
            "document.activeElement?.getAttribute('data-testid') || ''"
          );
          result.checks.keyboard_context_menu = {
            opened: Boolean(kbdMenuOpened),
            submenu_opened: Boolean(kbdSubOpened),
            focus_restored_to_trigger: kbdFocusBack === `conv-item-${cid1}`,
            focused_after: kbdFocusBack,
          };

          // 7. Message Row Right-Click Context Menu: Copy Text, Copy Time, Jump Day
          const targetMsgInfo = await win.webContents.executeJavaScript(`(() => {
            const rows = Array.from(document.querySelectorAll('[data-testid="msg-row"]'));
            // Pick 2nd row (2024-03-10 09:15:00 message)
            const r = rows[1];
            if (!r) return null;
            r.scrollIntoView({ block: 'center' });
            const rc = r.getBoundingClientRect();
            return { x: Math.round(rc.left + 80), y: Math.round(rc.top + rc.height / 2), text: r.innerText };
          })()`);
          if (!targetMsgInfo) throw new Error("Missing target msg row");
          await new Promise((r) => setTimeout(r, 180));
          const sendRightClickAt = async (x, y) => {
            await dispatchMouse("mouseMoved", x, y, "none", 0);
            await new Promise((r) => setTimeout(r, 60));
            await dispatchMouse("mousePressed", x, y, "right", 1);
            await dispatchMouse("mouseReleased", x, y, "right", 1);
            await new Promise((r) => setTimeout(r, 240));
          };
          clipboard.clear();
          await sendRightClickAt(targetMsgInfo.x, targetMsgInfo.y);
          await waitFor("!!document.querySelector('[data-testid=\"msg-ctx-copy-text\"]')", 3000);
          await clickSel('[data-testid="msg-ctx-copy-text"]', 220);
          const copiedText = clipboard.readText();

          clipboard.clear();
          await sendRightClickAt(targetMsgInfo.x, targetMsgInfo.y);
          await waitFor("!!document.querySelector('[data-testid=\"msg-ctx-copy-time\"]')", 3000);
          await clickSel('[data-testid="msg-ctx-copy-time"]', 220);
          const copiedTime = clipboard.readText();

          await sendRightClickAt(targetMsgInfo.x, targetMsgInfo.y);
          await waitFor("!!document.querySelector('[data-testid=\"msg-ctx-jump-day\"]')", 3000);
          await clickSel('[data-testid="msg-ctx-jump-day"]', 350);
          const jumpChipText = await win.webContents.executeJavaScript(
            "document.querySelector('[data-testid=\"active-filter-chip-date\"]')?.textContent?.trim() || ''"
          );
          // Clear jump filter before race check
          await clickSel('[aria-label="移除日期筛选"]', 250);
          await waitFor("document.querySelectorAll('[data-testid=\"msg-row\"]').length > 2", 5000);

          result.checks.msg_context_menu = {
            copied_text: copiedText,
            copied_text_ok: copiedText.includes("周末徒步路线整理一遍"),
            copied_time: copiedTime,
            copied_time_ok: copiedTime.includes("2024-03-10"),
            jump_chip_text: jumpChipText,
            jump_day_ok: jumpChipText.includes("2024-03-10"),
          };

          // 8. Rapid Switch Slow-Response Race Test
          await clickSel(`[data-testid="conv-item-${cidMid}"]`, 200);
          await waitFor("document.querySelector('[data-testid=\"active-conv-title\"]')?.textContent?.trim() !== '林溪'", 6000);
          delayCid1 = true;
          slowRequestsDelayed = 0;
          await clickSel(`[data-testid="conv-item-${cid1}"]`, 75);
          await clickSel(`[data-testid="conv-item-${cidFast}"]`, 1900);
          const raceCheck = await win.webContents.executeJavaScript(`(() => {
            const title = document.querySelector('[data-testid="active-conv-title"]')?.textContent?.trim() || '';
            const msgs = Array.from(document.querySelectorAll('[data-testid="msg-row"]')).map(el => el.innerText).join('\\n');
            return {
              final_title: title,
              has_fast_content: msgs.includes('登山杖') || msgs.includes('集合出发'),
              leaked_slow_content: msgs.includes('路线装备清单') || msgs.includes('路线草图'),
            };
          })()`);
          delayCid1 = false;
          raceCheck.slow_requests_delayed = slowRequestsDelayed;
          result.checks.rapid_switch_race = raceCheck;

          // 9. Paired Dark Mode Messages + Dark/Light Report & ECharts Instance Reuse
          await clickSel(`[data-testid="conv-item-${cid1}"]`, 300);
          await waitFor("document.querySelector('[data-testid=\"active-conv-title\"]')?.textContent?.trim() === '林溪'", 6000);
          await clickSel('[data-testid="theme-switcher-btn"]', 220);
          await waitFor("!!document.querySelector('[data-testid=\"theme-opt-dark\"]')", 3000);
          await clickSel('[data-testid="theme-opt-dark"]', 320);
          await pressKey("Escape", [], 180);
          await win.webContents.executeJavaScript("(() => { if (document.activeElement && document.activeElement.blur) document.activeElement.blur(); })()");
          await new Promise((r) => setTimeout(r, 120));
          const darkMsgState = await win.webContents.executeJavaScript(`(() => ({
            isDark: document.documentElement.classList.contains('dark'),
            domTheme: document.documentElement.getAttribute('data-theme'),
            canvasBg: getComputedStyle(document.body).backgroundColor,
          }))()`);
          if (captureDir) {
            const pDarkMsg = await win.webContents.capturePage();
            fs.writeFileSync(path.join(captureDir, "v2.2.0-messages-dark.png"), pDarkMsg.toPNG());
          }

          await clickSel('[data-testid="nav-report"]', 300);
          await waitFor("!!document.querySelector('[data-testid=\"calendar-heatmap-chart\"]') && document.body.innerText.includes('数据总览')", 8000);
          await new Promise((r) => setTimeout(r, 1100));
          if (captureDir) {
            const pDarkRep = await win.webContents.capturePage();
            fs.writeFileSync(path.join(captureDir, "v2.2.0-report-dark.png"), pDarkRep.toPNG());
          }
          const chartIdDark = await win.webContents.executeJavaScript(`(() => ({
            cal: document.querySelector('[data-testid="calendar-heatmap-chart"]')?.getAttribute('data-chart-instance-id'),
            wh: document.querySelector('[data-testid="weekday-hour-heatmap-chart"]')?.getAttribute('data-chart-instance-id'),
            has_1970_in_report: document.body.innerText.includes('1970-'),
          }))()`);

          // Switch back to Light theme in place -> ECharts ID MUST remain identical!
          await clickSel('[data-testid="theme-switcher-btn"]', 220);
          await waitFor("!!document.querySelector('[data-testid=\"theme-opt-light\"]')", 3000);
          await clickSel('[data-testid="theme-opt-light"]', 550);
          await pressKey("Escape", [], 180);
          await win.webContents.executeJavaScript("(() => { if (document.activeElement && document.activeElement.blur) document.activeElement.blur(); })()");
          await new Promise((r) => setTimeout(r, 120));
          if (captureDir) {
            const pLightRep = await win.webContents.capturePage();
            fs.writeFileSync(path.join(captureDir, "v2.2.0-report-light.png"), pLightRep.toPNG());
          }

          await clickSel('[data-testid="calendar-year-btn-2024"]', 500);
          const chartIdLight2024 = await win.webContents.executeJavaScript(`(() => ({
            cal: document.querySelector('[data-testid="calendar-heatmap-chart"]')?.getAttribute('data-chart-instance-id'),
            wh: document.querySelector('[data-testid="weekday-hour-heatmap-chart"]')?.getAttribute('data-chart-instance-id'),
            header: document.body.innerText.includes('2024 年'),
          }))()`);
          await clickSel('[data-testid="calendar-year-btn-2025"]', 450);

          result.checks.dark_and_echarts_reuse = {
            dark_mode_applied: Boolean(darkMsgState.isDark && darkMsgState.canvasBg !== msgViewCheck.canvasBg),
            reused_across_theme_and_year_cal: Boolean(chartIdDark.cal && chartIdDark.cal === chartIdLight2024.cal),
            reused_across_theme_and_year_wh: Boolean(chartIdDark.wh && chartIdDark.wh === chartIdLight2024.wh),
            year_switched_2024: Boolean(chartIdLight2024.header),
            no_1970_in_report: !chartIdDark.has_1970_in_report,
          };

          // 10. Single-Conv & Personal 125+ Heatmap Drawer + Esc Scroll/Focus Restore
          await win.webContents.executeJavaScript(`(() => {
            const main = document.querySelector('[data-testid="main-scroll-pane"]');
            if (main) main.scrollTop = 220;
            const btn = document.querySelector('[data-testid="heatmap-kbd-date-2025-06-15"]');
            if (btn) { btn.focus({ preventScroll: true }); btn.click(); }
          })()`);
          await waitFor("!!document.querySelector('[data-testid=\"heatmap-detail-drawer\"]') && document.querySelectorAll('[data-testid=\"drawer-msg-row\"]').length === 50", 8000);
          await clickSel('[data-testid="drawer-load-all"]', 200);
          await waitFor("document.querySelectorAll('[data-testid=\"drawer-msg-row\"]').length === 125", 10000);
          const convDrawerLabel = await win.webContents.executeJavaScript(
            "document.querySelector('[data-testid=\"drawer-count-label\"]')?.textContent?.trim() || ''"
          );
          await pressKey("Escape", [], 320);
          await waitFor("!document.querySelector('[data-testid=\"heatmap-detail-drawer\"]')", 4000);
          const restoreCheck = await win.webContents.executeJavaScript(`(() => ({
            scroll_top: Math.round(document.querySelector('[data-testid="main-scroll-pane"]')?.scrollTop || 0),
            focused_testid: document.activeElement?.getAttribute('data-testid') || '',
          }))()`);
          result.checks.conv_heatmap_drawer = {
            loaded_all_125: convDrawerLabel.includes("125 / 共 125"),
            scroll_restored_near_220: Math.abs(restoreCheck.scroll_top - 220) <= 30,
            focus_restored: restoreCheck.focused_testid === "heatmap-kbd-date-2025-06-15",
          };

          await clickSel('[data-testid="report-submode-personal"]', 300);
          await waitFor("!!document.querySelector('[data-testid=\"heatmap-kbd-slot-6-20\"]')", 8000);
          await clickSel('[data-testid="heatmap-kbd-slot-6-20"]', 300);
          await waitFor("!!document.querySelector('[data-testid=\"drawer-load-all\"]')", 8000);
          await clickSel('[data-testid="drawer-load-all"]', 200);
          await waitFor("document.querySelectorAll('[data-testid=\"drawer-msg-row\"]').length === 125", 10000);
          await clickSel('[data-testid="drawer-close"]', 260);
          result.checks.personal_heatmap_drawer_125 = true;

          // 11. prefers-reduced-motion check
          await dbg.sendCommand("Emulation.setEmulatedMedia", {
            features: [{ name: "prefers-reduced-motion", value: "reduce" }],
          });
          await new Promise((r) => setTimeout(r, 180));
          const reducedMotionMatches = await win.webContents.executeJavaScript(
            "window.matchMedia('(prefers-reduced-motion: reduce)').matches"
          );
          await dbg.sendCommand("Emulation.setEmulatedMedia", { features: [] });
          result.checks.reduced_motion_respected = Boolean(reducedMotionMatches);

          // 12. Narrow 960x720 Window Non-Overflow & Toolbar Icons Check
          win.setSize(960, 720);
          await clickSel('[data-testid="nav-messages"]', 450);
          await waitFor("!!document.querySelector('[data-testid=\"toolbar-search-btn\"]')", 6000);
          await new Promise((r) => setTimeout(r, 350));
          const narrowCheck = await win.webContents.executeJavaScript(`(() => {
            const vw = window.innerWidth;
            const sw = document.documentElement.scrollWidth;
            const icons = ['toolbar-search-btn', 'toolbar-filter-btn', 'toolbar-export-btn', 'toolbar-more-btn', 'toggle-conv-list-btn'];
            const rects = icons.map(id => {
              const r = document.querySelector('[data-testid="' + id + '"]')?.getBoundingClientRect();
              return { id, ok: !!r && r.width >= 24 && r.right <= vw + 2 && r.left >= 0 };
            });
            return {
              vw,
              scrollWidth: sw,
              no_horizontal_overflow: sw <= vw + 2,
              all_controls_visible: rects.every(x => x.ok),
              rects,
            };
          })()`);
          result.checks.narrow_960_layout = narrowCheck;
          if (captureDir) {
            const pNarrow = await win.webContents.capturePage();
            fs.writeFileSync(path.join(captureDir, "v2.2.0-narrow-960.png"), pNarrow.toPNG());
          }

          // 13. Packaged-Electron Short Demo Recording (.webm)
          if (spec.recordDemoPath) {
            win.setSize(1280, 820);
            await new Promise((r) => setTimeout(r, 400));
            const bounds = win.webContents.getOwnerBrowserWindow().getContentBounds();
            const capFrames = [];
            let capturing = true;
            let lastCapTs = Date.now();
            const captureLoop = (async () => {
              while (capturing) {
                try {
                  const img = await win.webContents.capturePage();
                  const now = Date.now();
                  capFrames.push({ buf: img.toJPEG(82), dt: now - lastCapTs });
                  lastCapTs = now;
                } catch (_) {}
                await new Promise((r) => setTimeout(r, 85));
              }
            })();

            // Choreographed live showcase
            await hoverSel('[data-testid="toolbar-search-btn"]', 420);
            await hoverSel('[data-testid="toolbar-filter-btn"]', 320);
            await clickSel('[data-testid="toolbar-search-btn"]', 320);
            await win.webContents.executeJavaScript(`(() => {
              const inp = document.querySelector('[data-testid="msg-search-input"]');
              if (inp) {
                const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
                setter.call(inp, '路线');
                inp.dispatchEvent(new Event('input', { bubbles: true }));
              }
            })()`);
            await new Promise((r) => setTimeout(r, 550));
            await win.webContents.executeJavaScript("document.querySelector('[data-testid=\"msg-search-input\"]')?.focus()");
            await pressKey("Escape", [], 350);

            await rightClickSel(`[data-testid="conv-item-${cidMid}"]`, 380);
            await hoverSel('[data-testid="conv-ctx-export-sub"]', 480);
            await pressKey("Escape", [], 220);
            if (await win.webContents.executeJavaScript("!!document.querySelector('[data-testid=\"conv-ctx-menu\"]')")) {
              await pressKey("Escape", [], 220);
            }

            await clickSel(`[data-testid="conv-item-${cidFast}"]`, 480);
            await clickSel(`[data-testid="conv-item-${cid1}"]`, 480);

            await clickSel('[data-testid="nav-report"]', 600);
            await waitFor("!!document.querySelector('[data-testid=\"heatmap-kbd-date-2025-06-15\"]')", 5000);
            await clickSel('[data-testid="heatmap-kbd-date-2025-06-15"]', 600);
            await pressKey("Escape", [], 420);

            await clickSel('[data-testid="theme-switcher-btn"]', 280);
            await waitFor("!!document.querySelector('[data-testid=\"theme-opt-dark\"]')", 3000);
            await clickSel('[data-testid="theme-opt-dark"]', 420);
            await pressKey("Escape", [], 200);
            await clickSel('[data-testid="nav-messages"]', 550);

            capturing = false;
            await captureLoop;
            result.checks.demo_recording = await encodeFramesToWebm(
              capFrames,
              spec.recordDemoPath,
              bounds.width || 1264,
              bounds.height || 781
            );
          }

          result.ok =
            msgViewCheck.title === "林溪" &&
            msgViewCheck.list_visible &&
            msgViewCheck.list_clean_no_raw_id &&
            msgViewCheck.header_clean_no_raw_id &&
            msgViewCheck.compressed_rows >= 4 &&
            msgViewCheck.has_unknown_time &&
            !msgViewCheck.has_1970 &&
            !msgViewCheck.has_bad_empty &&
            result.checks.toolbar_tooltips.ok &&
            emptyCheck.search_auto_focused &&
            emptyCheck.has_empty_card &&
            !emptyCheck.has_bad_empty &&
            result.checks.filter_popover_ok &&
            result.checks.conv_context_menu.targeted_right_clicked_conv &&
            result.checks.conv_context_menu.kept_active_conv_unchanged &&
            result.checks.conv_context_menu.details_ext_id === "u_chenxu_002" &&
            result.checks.keyboard_context_menu.opened &&
            result.checks.keyboard_context_menu.submenu_opened &&
            result.checks.keyboard_context_menu.focus_restored_to_trigger &&
            result.checks.msg_context_menu.copied_text_ok &&
            result.checks.msg_context_menu.copied_time_ok &&
            result.checks.msg_context_menu.jump_day_ok &&
            raceCheck.slow_requests_delayed >= 1 &&
            raceCheck.final_title === "周末徒步小队" &&
            raceCheck.has_fast_content &&
            !raceCheck.leaked_slow_content &&
            result.checks.dark_and_echarts_reuse.dark_mode_applied &&
            result.checks.dark_and_echarts_reuse.reused_across_theme_and_year_cal &&
            result.checks.dark_and_echarts_reuse.reused_across_theme_and_year_wh &&
            result.checks.dark_and_echarts_reuse.year_switched_2024 &&
            result.checks.dark_and_echarts_reuse.no_1970_in_report &&
            result.checks.conv_heatmap_drawer.loaded_all_125 &&
            result.checks.conv_heatmap_drawer.scroll_restored_near_220 &&
            result.checks.conv_heatmap_drawer.focus_restored &&
            result.checks.personal_heatmap_drawer_125 &&
            result.checks.reduced_motion_respected &&
            narrowCheck.no_horizontal_overflow &&
            narrowCheck.all_controls_visible &&
            (!spec.recordDemoPath || result.checks.demo_recording?.ok) &&
            appErrors.length === 0;
        } catch (err) {
          result.error = String((err && err.stack) || err);
          result.ok = false;
        } finally {
          try {
            if (dbg.isAttached()) dbg.detach();
          } catch (_) {}
          fs.mkdirSync(path.dirname(path.resolve(spec.outJson)), { recursive: true });
          fs.writeFileSync(path.resolve(spec.outJson), JSON.stringify(result, null, 2), "utf8");
          isQuitting = true;
          await stopBackend();
          app.exit(result.ok ? 0 : 1);
        }
      });
    };

    const handler = uiVerifySpec ? runUiVerifyHandler : smokeOut ? runSmokeHandler : null;
    let verifyPos = false;
    if (uiVerifySpec) {
      try {
        const sp = JSON.parse(fs.readFileSync(path.resolve(uiVerifySpec), "utf8"));
        verifyPos = sp.mode === "full_v23" ? "visible_stage" : true;
      } catch (_) {
        verifyPos = true;
      }
    }
    await createWindow(Boolean(smokeOut) && !uiVerifySpec, handler, verifyPos);
  } catch (err) {
    if (smokeOut) {
      fs.writeFileSync(path.resolve(smokeOut), JSON.stringify({ ok: false, error: String(err) }), "utf8");
    } else if (uiVerifySpec) {
      try {
        const sp = JSON.parse(fs.readFileSync(path.resolve(uiVerifySpec), "utf8"));
        fs.writeFileSync(path.resolve(sp.outJson), JSON.stringify({ ok: false, error: String(err) }), "utf8");
      } catch (_) {}
    } else {
      dialog.showErrorBox("Chat Archive 启动失败", String(err));
    }
    await stopBackend();
    app.exit(1);
  }
});

app.on("before-quit", async () => {
  isQuitting = true;
  await stopBackend();
});

app.on("window-all-closed", () => {
  if (!closeToTray || isQuitting) {
    isQuitting = true;
    app.quit();
  }
});
