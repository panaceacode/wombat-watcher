"use strict";

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("wombatDesktop", {
  getApiBase: () => ipcRenderer.invoke("wombat:get-api-base"),
  setLocale: (locale) => ipcRenderer.invoke("wombat:set-locale", locale),
  onFocusSymbol: (cb) => {
    const handler = (_evt, symbol) => cb(symbol);
    ipcRenderer.on("wombat:focus-symbol", handler);
    return () => ipcRenderer.removeListener("wombat:focus-symbol", handler);
  },
});
