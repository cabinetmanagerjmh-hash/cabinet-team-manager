const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('orbitDesktop', {
    isDesktop: true,
    platform: process.platform,
    getIdleSeconds: () => ipcRenderer.invoke('orbit:idle-seconds'),
    notify: (payload) => ipcRenderer.invoke('orbit:notify', payload || {}),
    openWidget: (widgetId) => ipcRenderer.invoke('orbit:widget-open', String(widgetId || '')),
    closeWidget: (widgetId) => ipcRenderer.invoke('orbit:widget-close', String(widgetId || '')),
    toggleWidgetPin: (widgetId) => ipcRenderer.invoke('orbit:widget-toggle-pin', String(widgetId || '')),
    getWidgetState: (widgetId) => ipcRenderer.invoke('orbit:widget-state', String(widgetId || '')),
    openMain: (url) => ipcRenderer.invoke('orbit:open-main', String(url || '')),
    notifyMain: (payload) => ipcRenderer.invoke('orbit:widget-notify-main', payload || {}),
    onWidgetEvent: (handler) => {
        if (typeof handler !== 'function') { return function () {}; }
        const listener = (_event, payload) => {
            try { handler(payload || {}); } catch (e) {}
        };
        ipcRenderer.on('orbit:widget-event', listener);
        return () => ipcRenderer.removeListener('orbit:widget-event', listener);
    }
});
