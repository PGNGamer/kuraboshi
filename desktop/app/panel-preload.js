// The server's page gets one thing from the app: a way to say that it was signed out.
'use strict';
const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('KuraDesktop', { postMessage: () => ipcRenderer.send('signed-out') });
