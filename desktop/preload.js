const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('orbitDesktop', {
    isDesktop: true,
    platform: process.platform,
    getIdleSeconds: () => ipcRenderer.invoke('orbit:idle-seconds')
});
