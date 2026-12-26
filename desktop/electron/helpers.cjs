"use strict";

const fs = require("fs");
const http = require("http");
const path = require("path");

function httpRequestJson(apiBase, method, urlPath, payload, timeoutMs) {
  return new Promise((resolve, reject) => {
    let settled = false;
    const done = (fn, val) => {
      if (settled) return;
      settled = true;
      fn(val);
    };

    let target;
    try {
      target = new URL(urlPath, apiBase);
    } catch (err) {
      done(reject, err);
      return;
    }

    const bodyStr = payload !== undefined ? JSON.stringify(payload) : null;
    const headers = {};
    if (bodyStr !== null) {
      headers["Content-Type"] = "application/json";
      headers["Content-Length"] = Buffer.byteLength(bodyStr);
    }

    const req = http.request(
      {
        hostname: target.hostname,
        port: target.port ? Number(target.port) : 80,
        path: `${target.pathname}${target.search}`,
        method,
        headers,
        timeout: timeoutMs,
      },
      (res) => {
        let body = "";
        res.on("data", (chunk) => {
          body += chunk;
        });
        res.on("end", () => {
          const status = res.statusCode || 0;
          if (status < 200 || status >= 300) {
            const snippet = body.trim().slice(0, 200);
            done(reject, new Error(snippet ? `HTTP ${status}: ${snippet}` : `HTTP ${status}`));
            return;
          }
          if (!body.trim()) {
            done(resolve, {});
            return;
          }
          try {
            done(resolve, JSON.parse(body));
          } catch (err) {
            done(reject, err);
          }
        });
      }
    );

    req.on("error", (err) => done(reject, err));
    req.on("timeout", () => {
      req.destroy(new Error("timeout"));
    });

    if (bodyStr !== null) {
      req.write(bodyStr);
    }
    req.end();
  });
}

function httpGetJson(apiBase, urlPath, timeoutMs = 2500) {
  return httpRequestJson(apiBase, "GET", urlPath, undefined, timeoutMs);
}

function httpPostJson(apiBase, urlPath, payload = {}, timeoutMs = 15000) {
  return httpRequestJson(apiBase, "POST", urlPath, payload, timeoutMs);
}

function resolveIconPath(electronDir, existsFn = fs.existsSync) {
  const candidates = [
    path.resolve(electronDir, "..", "public", "wombat-icon.png"),
    path.resolve(electronDir, "..", "dist", "wombat-icon.png"),
    path.resolve(electronDir, "..", "public", "wombat-icon.jpg"),
    path.resolve(electronDir, "..", "dist", "wombat-icon.jpg"),
  ];
  for (const candidate of candidates) {
    if (existsFn(candidate)) return candidate;
  }
  return null;
}

function createInFlightGuard(fn) {
  let inFlight = false;
  return async function guarded(...args) {
    if (inFlight) return { skipped: true };
    inFlight = true;
    try {
      const value = await fn(...args);
      return { skipped: false, value };
    } finally {
      inFlight = false;
    }
  };
}

function sendIpcWhenReady(win, channel, payload) {
  if (!win || win.isDestroyed() || !win.webContents) return false;
  const deliver = () => {
    if (!win.isDestroyed() && win.webContents) {
      if (payload === undefined) {
        win.webContents.send(channel);
      } else {
        win.webContents.send(channel, payload);
      }
    }
  };
  if (win.webContents.isLoading()) {
    win.webContents.once("did-finish-load", deliver);
    return true;
  }
  deliver();
  return true;
}

function terminateChild(proc, { signal = "SIGTERM", forceAfterMs = 2000 } = {}) {
  if (!proc) return;
  let exited = false;
  const timer = setTimeout(() => {
    if (!exited) {
      try {
        proc.kill("SIGKILL");
      } catch {
        // already dead
      }
    }
  }, forceAfterMs);
  if (typeof timer.unref === "function") timer.unref();

  if (typeof proc.once === "function") {
    proc.once("exit", () => {
      exited = true;
      clearTimeout(timer);
    });
  }

  try {
    proc.kill(signal);
  } catch {
    exited = true;
    clearTimeout(timer);
  }
}

module.exports = {
  httpGetJson,
  httpPostJson,
  resolveIconPath,
  createInFlightGuard,
  sendIpcWhenReady,
  terminateChild,
};
