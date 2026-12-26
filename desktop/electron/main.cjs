"use strict";

const {
  app,
  BrowserWindow,
  Tray,
  Menu,
  Notification,
  dialog,
  ipcMain,
  nativeImage,
  shell,
} = require("electron");
const { spawn } = require("child_process");
const fs = require("fs");
const path = require("path");
const {
  httpGetJson,
  httpPostJson,
  resolveIconPath,
  createInFlightGuard,
  sendIpcWhenReady,
  terminateChild,
} = require("./helpers.cjs");

const API_HOST = "127.0.0.1";
const API_PORT = Number(process.env.WOMBAT_WATCHER_PORT || 8765);
const API_BASE = `http://${API_HOST}:${API_PORT}`;
const DEV_URL = process.env.WOMBAT_DEV_URL || "";

app.setName("Wombat Watcher");

let mainWindow = null;
let tray = null;
let backendProc = null;
let alertTimer = null;
let trayTimer = null;
let isQuitting = false;
let currentLocale = "en";

const TRAY_STRINGS = {
  en: {
    header: "Wombat Watcher (Read-Only Sentinel)",
    loadingSignals: "Loading recent signals...",
    noSignals: "No high-impact signals yet",
    connecting: "Connecting to local backend...",
    openWorkbench: "Open Workbench",
    scanNow: "Scan News & Quotes Now",
    quit: "Quit Wombat Watcher",
    tooltip: "Wombat Watcher — Market Sentinel",
    startupFailTitle: "Wombat Watcher Startup Failed",
    startupFailPrefix: "Failed to start local backend: ",
    logHintPrefix: "\nLog file: ",
    exitedEarly: "Backend process exited early",
    timeoutPrefix: "Timed out waiting for ",
  },
  zh: {
    header: "Wombat Watcher（只读研究哨兵）",
    loadingSignals: "正在读取最近信号...",
    noSignals: "暂无高权重信号",
    connecting: "后端连接中...",
    openWorkbench: "打开主工作台",
    scanNow: "立即扫描新闻与行情",
    quit: "退出 Wombat Watcher",
    tooltip: "Wombat Watcher — 市场基本面哨兵",
    startupFailTitle: "Wombat Watcher 启动失败",
    startupFailPrefix: "本地后端启动失败：",
    logHintPrefix: "\n日志位置：",
    exitedEarly: "后端进程提前退出",
    timeoutPrefix: "等待超时：",
  },
};

function trayText(key) {
  return (TRAY_STRINGS[currentLocale] || TRAY_STRINGS.en)[key];
}

function openBackendLogStream(repoRoot) {
  const envHome = (process.env.WOMBAT_WATCHER_HOME || "").trim();
  const candidates = [
    envHome ? path.resolve(envHome) : path.join(repoRoot, "data"),
  ];
  try {
    candidates.push(app.getPath("userData"));
  } catch {
    // ignore if app path unavailable
  }
  for (const dir of candidates) {
    try {
      fs.mkdirSync(dir, { recursive: true });
      const logPath = path.join(dir, "backend.log");
      const fd = fs.openSync(logPath, "a");
      return { fd, logPath };
    } catch {
      // try next candidate
    }
  }
  return { fd: null, logPath: null };
}

async function waitForBackend(maxTries = 40, shouldStop = () => false) {
  for (let i = 0; i < maxTries; i += 1) {
    if (shouldStop()) return false;
    try {
      const h = await httpGetJson(API_BASE, "/healthz");
      if (h && h.status === "ok") return true;
    } catch {
      // retry
    }
    await new Promise((r) => setTimeout(r, 350));
  }
  return false;
}

async function ensureBackendRunning() {
  const alreadyUp = await waitForBackend(2, () => isQuitting);
  if (alreadyUp) return { ok: true, logPath: null };
  if (isQuitting) return { ok: false, error: "quitting", logPath: null };

  const repoRoot = path.resolve(__dirname, "..", "..");
  const backendDir = path.join(repoRoot, "backend");
  const venvUvicorn = path.join(backendDir, ".venv", "bin", "uvicorn");
  const cmd = fs.existsSync(venvUvicorn) ? venvUvicorn : "uvicorn";

  const { fd: logFd, logPath } = openBackendLogStream(repoRoot);
  const stdio = logFd !== null ? ["ignore", logFd, logFd] : "ignore";
  let spawnError = null;
  let exitedEarly = false;

  try {
    backendProc = spawn(
      cmd,
      ["app.main:app", "--host", API_HOST, "--port", String(API_PORT)],
      {
        cwd: backendDir,
        stdio,
        env: { ...process.env },
      }
    );
  } catch (err) {
    spawnError = err;
    backendProc = null;
  } finally {
    if (logFd !== null) {
      try {
        fs.closeSync(logFd);
      } catch {
        // ignore
      }
    }
  }

  if (spawnError || !backendProc) {
    return {
      ok: false,
      error: `Unable to spawn backend (${cmd}): ${spawnError ? spawnError.message : "unknown error"}`,
      logPath,
    };
  }

  backendProc.on("error", (err) => {
    spawnError = err;
    console.error("[wombat-electron] backend process error:", err);
    backendProc = null;
  });
  backendProc.on("exit", (code, signal) => {
    exitedEarly = true;
    if (!isQuitting && (code !== 0 || signal)) {
      console.error(`[wombat-electron] backend exited (code=${code}, signal=${signal})`);
    }
    backendProc = null;
  });

  const ready = await waitForBackend(45, () => isQuitting || exitedEarly || Boolean(spawnError));
  if (!ready) {
    const detail = spawnError
      ? spawnError.message
      : exitedEarly
      ? trayText("exitedEarly")
      : `${trayText("timeoutPrefix")}${API_BASE}/healthz`;
    return { ok: false, error: detail, logPath };
  }
  return { ok: true, logPath };
}

function getIconPath() {
  return resolveIconPath(__dirname);
}

function createWindow() {
  const iconPath = getIconPath();
  mainWindow = new BrowserWindow({
    width: 1420,
    height: 880,
    minWidth: 1080,
    minHeight: 680,
    backgroundColor: "#F7F6F2",
    title: "Wombat Watcher",
    titleBarStyle: "default",
    icon: iconPath || undefined,
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:\/\//i.test(url)) {
      shell.openExternal(url);
    }
    return { action: "deny" };
  });

  if (DEV_URL) {
    mainWindow.loadURL(DEV_URL);
  } else {
    const distHtml = path.resolve(__dirname, "..", "dist", "index.html");
    mainWindow.loadFile(distHtml);
  }

  mainWindow.on("close", (event) => {
    if (process.platform === "darwin" && !isQuitting) {
      event.preventDefault();
      mainWindow.hide();
    }
  });
}

function showWindowAndFocus(symbol) {
  if (!mainWindow) {
    createWindow();
  }
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();
  if (symbol) {
    sendIpcWhenReady(mainWindow, "wombat:focus-symbol", symbol);
  }
}

const rebuildTrayMenu = createInFlightGuard(async () => {
  if (!tray || isQuitting) return;
  let signalItems = [{ label: trayText("loadingSignals"), enabled: false }];
  try {
    const signals = await httpGetJson(API_BASE, "/api/signals?min_impact=6&limit=3");
    if (Array.isArray(signals) && signals.length > 0) {
      signalItems = signals.map((s) => ({
        label: `[${s.symbol} · ${s.impact_score}/10] ${(s.summary || "").slice(0, 28)}`,
        click: () => showWindowAndFocus(s.symbol),
      }));
    } else {
      signalItems = [{ label: trayText("noSignals"), enabled: false }];
    }
  } catch {
    signalItems = [{ label: trayText("connecting"), enabled: false }];
  }

  if (!tray || isQuitting) return;
  tray.setToolTip(trayText("tooltip"));
  const menu = Menu.buildFromTemplate([
    { label: trayText("header"), enabled: false },
    { type: "separator" },
    ...signalItems,
    { type: "separator" },
    {
      label: trayText("openWorkbench"),
      click: () => showWindowAndFocus(null),
    },
    {
      label: trayText("scanNow"),
      click: async () => {
        try {
          await httpPostJson(API_BASE, "/api/signals/scan?drain_now=true");
          await httpPostJson(API_BASE, "/api/watchlist/refresh-quotes");
          await rebuildTrayMenu();
        } catch (err) {
          console.error("[wombat-electron] tray scan failed:", err);
        }
      },
    },
    { type: "separator" },
    {
      label: trayText("quit"),
      click: () => {
        isQuitting = true;
        app.quit();
      },
    },
  ]);
  tray.setContextMenu(menu);
});

function setupTray() {
  const iconPath = getIconPath();
  const img = iconPath
    ? nativeImage.createFromPath(iconPath).resize({ width: 18, height: 18 })
    : nativeImage.createEmpty();
  tray = new Tray(img);
  tray.setToolTip(trayText("tooltip"));
  void rebuildTrayMenu();
  trayTimer = setInterval(() => {
    void rebuildTrayMenu();
  }, 30000);
}

const pollDesktopAlerts = createInFlightGuard(async () => {
  if (isQuitting || !Notification.isSupported()) return;
  try {
    const alerts = await httpGetJson(API_BASE, "/api/plugins/desktop-alerts");
    if (!Array.isArray(alerts)) return;
    for (const a of alerts) {
      try {
        const n = new Notification({
          title: a.title || "Wombat Watcher",
          body: a.body || "",
          silent: a.severity === "info",
        });
        n.on("click", () => showWindowAndFocus(a.symbol || null));
        n.show();
      } catch (err) {
        console.error("[wombat-electron] notification display failed:", err);
      }
    }
    if (alerts.length > 0) {
      void rebuildTrayMenu();
    }
  } catch {
    // backend might be restarting
  }
});

function startNotificationPolling() {
  alertTimer = setInterval(() => {
    void pollDesktopAlerts();
  }, 4000);
}

ipcMain.handle("wombat:get-api-base", () => API_BASE);
ipcMain.handle("wombat:set-locale", (_evt, next) => {
  if (next === "en" || next === "zh") {
    currentLocale = next;
    void rebuildTrayMenu();
  }
});

function setupApplicationMenu() {
  if (process.platform !== "darwin") return;
  app.setAboutPanelOptions({
    applicationName: "Wombat Watcher",
    applicationVersion: app.getVersion(),
  });
  const appMenu = Menu.buildFromTemplate([
    {
      label: "Wombat Watcher",
      submenu: [
        { role: "about" },
        { type: "separator" },
        { role: "hide" },
        { role: "hideOthers" },
        { role: "unhide" },
        { type: "separator" },
        { role: "quit" },
      ],
    },
    { role: "editMenu" },
    { role: "viewMenu" },
    { role: "windowMenu" },
  ]);
  Menu.setApplicationMenu(appMenu);
}

app.whenReady().then(async () => {
  setupApplicationMenu();
  if (process.platform === "darwin" && app.dock) {
    const dockIconPath = getIconPath();
    if (dockIconPath) {
      const dockImg = nativeImage.createFromPath(dockIconPath);
      if (!dockImg.isEmpty()) {
        app.dock.setIcon(dockImg);
      }
    }
  }

  const backend = await ensureBackendRunning();
  if (isQuitting) return;
  if (!backend.ok) {
    const logHint = backend.logPath ? `${trayText("logHintPrefix")}${backend.logPath}` : "";
    const msg = `${trayText("startupFailPrefix")}${backend.error}${logHint}`;
    console.error("[wombat-electron]", msg);
    dialog.showErrorBox(trayText("startupFailTitle"), msg);
    isQuitting = true;
    app.quit();
    return;
  }

  createWindow();
  setupTray();
  startNotificationPolling();

  app.on("activate", () => {
    showWindowAndFocus(null);
  });
});

app.on("before-quit", () => {
  isQuitting = true;
  if (alertTimer) {
    clearInterval(alertTimer);
    alertTimer = null;
  }
  if (trayTimer) {
    clearInterval(trayTimer);
    trayTimer = null;
  }
  if (backendProc) {
    const proc = backendProc;
    backendProc = null;
    terminateChild(proc, { signal: "SIGTERM", forceAfterMs: 2000 });
  }
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") {
    app.quit();
  }
});
