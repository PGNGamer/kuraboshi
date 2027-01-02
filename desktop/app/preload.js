'use strict';
const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('kura', {
  ask: (what, x) => ipcRenderer.invoke('ask', what, x),
  onState: (fn) => ipcRenderer.on('state', (e, s) => fn(s)),
  onGo: (fn) => ipcRenderer.on('go', (e, page) => fn(page)),
});
