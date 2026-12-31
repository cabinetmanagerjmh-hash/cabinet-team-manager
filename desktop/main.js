const { app, BrowserWindow, Tray, Menu, powerMonitor, ipcMain, shell, Notification: ElectronNotification, screen } = require('electron');
const path = require('path');
const fs = require('fs');

const APP_URL = (process.env.ORBIT_URL || 'https://cabinet-team-manager.onrender.com').replace(/\/+$/, '');
const START_HIDDEN = process.argv.includes('--hidden') || process.argv.includes('--minimized');
const ICON_ICO = path.join(__dirname, 'assets', 'icon.ico');
const ICON_PNG = path.join(__dirname, 'assets', 'icon.png');
const PRELOAD = path.join(__dirname, 'preload.js');
const WIDGETS = {
    chrono: { title: 'Chrono', path: '/widget/chrono', width: 340, height: 300, minWidth: 300, minHeight: 240 },
    taches: { title: 'Tâches du jour', path: '/widget/taches', width: 390, height: 480, minWidth: 320, minHeight: 300 }
};

let mainWindow = null;
let tray = null;
let isQuitting = false;
let hiddenNoticeShown = false;
let widgetStateCache = null;
const activeNotifications = new Set();
const widgetWindows = new Map();

app.setName('JMH Orbit');
if (process.env.ORBIT_USER_DATA) {
    try {
        fs.mkdirSync(process.env.ORBIT_USER_DATA, { recursive: true });
        app.setPath('userData', process.env.ORBIT_USER_DATA);
    } catch (e) {}
}
if (process.platform === 'win32') {
    app.setAppUserModelId('com.cabinetjmh.orbit');
}
app.commandLine.appendSwitch('disable-renderer-backgrounding');
app.commandLine.appendSwitch('disable-background-timer-throttling');

function iconPath() {
    return process.platform === 'win32' ? ICON_ICO : ICON_PNG;
}

function isPortable() {
    return !!process.env.PORTABLE_EXECUTABLE_FILE;
}

function loginExePath() {
    return process.env.PORTABLE_EXECUTABLE_FILE || app.getPath('exe');
}

function getAutoStart() {
    try {
        return !!app.getLoginItemSettings({ path: loginExePath(), args: ['--hidden'] }).openAtLogin;
    } catch (e) {
        return false;
    }
}

function setAutoStart(enabled) {
    try {
        app.setLoginItemSettings({
            openAtLogin: !!enabled,
            path: loginExePath(),
            args: ['--hidden']
        });
    } catch (e) {}
}

function ensureDefaultAutoStart() {
    if (!app.isPackaged || isPortable()) { return; }
    if (process.env.ORBIT_NO_AUTOSTART === '1' || process.argv.includes('--no-autostart')) { return; }
    try {
        const marker = path.join(app.getPath('userData'), 'autostart-initialized');
        if (!fs.existsSync(marker)) {
            setAutoStart(true);
            fs.writeFileSync(marker, '1');
        }
    } catch (e) {}
}

function isSameAppUrl(url) {
    try {
        const base = new URL(APP_URL);
        const target = new URL(url);
        return target.origin === base.origin;
    } catch (e) {
        return false;
    }
}

function openExternal(url) {
    try {
        const parsed = new URL(url);
        if (parsed.protocol === 'http:' || parsed.protocol === 'https:' || parsed.protocol === 'mailto:') {
            shell.openExternal(url);
        }
    } catch (e) {}
}

function notificationTargetUrl(raw) {
    try {
        const base = new URL(APP_URL);
        const target = raw ? new URL(raw, base.origin + '/') : new URL('/notifications', base.origin);
        if (target.origin === base.origin) { return target.toString(); }
    } catch (e) {}
    return APP_URL + '/notifications';
}

function showNativeNotification(payload) {
    try {
        if (!ElectronNotification.isSupported()) { return false; }
        const data = payload || {};
        const title = String(data.title || 'JMH Orbit').trim().slice(0, 80) || 'JMH Orbit';
        const body = String(data.body || '').trim().slice(0, 400);
        if (!body) { return false; }
        const targetUrl = notificationTargetUrl(data.url);
        const notif = new ElectronNotification({
            title: title,
            body: body,
            icon: ICON_PNG,
            silent: true
        });
        const cleanup = function () { activeNotifications.delete(notif); };
        notif.on('click', function () {
            cleanup();
            showMainWindow();
            try {
                if (mainWindow && mainWindow.webContents) { mainWindow.webContents.loadURL(targetUrl); }
            } catch (e) {}
        });
        notif.on('close', cleanup);
        notif.on('failed', cleanup);
        if (activeNotifications.size >= 5) {
            const oldest = activeNotifications.values().next().value;
            cleanup();
            try { oldest.close(); } catch (e) {}
        }
        activeNotifications.add(notif);
        notif.show();
        return true;
    } catch (e) {
        return false;
    }
}

function widgetStatePath() {
    return path.join(app.getPath('userData'), 'widgets-state.json');
}

function loadWidgetState() {
    if (widgetStateCache) { return widgetStateCache; }
    widgetStateCache = {};
    try {
        const parsed = JSON.parse(fs.readFileSync(widgetStatePath(), 'utf8'));
        if (parsed && typeof parsed === 'object') { widgetStateCache = parsed; }
    } catch (e) {}
    return widgetStateCache;
}

function saveWidgetState() {
    try {
        fs.writeFileSync(widgetStatePath(), JSON.stringify(widgetStateCache || {}, null, 2));
    } catch (e) {}
}

function widgetEntry(widgetId) {
    const state = loadWidgetState();
    if (!state[widgetId] || typeof state[widgetId] !== 'object') { state[widgetId] = {}; }
    if (typeof state[widgetId].pinned !== 'boolean') { state[widgetId].pinned = true; }
    return state[widgetId];
}

function widgetBoundsVisible(bounds, meta) {
    if (!bounds || typeof bounds.x !== 'number' || typeof bounds.y !== 'number') { return null; }
    const width = Math.max(meta.minWidth, Number(bounds.width) || meta.width);
    const height = Math.max(meta.minHeight, Number(bounds.height) || meta.height);
    const displays = screen.getAllDisplays();
    for (const display of displays) {
        const area = display.workArea;
        const ix = Math.min(bounds.x + width, area.x + area.width) - Math.max(bounds.x, area.x);
        const iy = Math.min(bounds.y + height, area.y + area.height) - Math.max(bounds.y, area.y);
        if (ix >= 80 && iy >= 40) {
            return { x: bounds.x, y: bounds.y, width: width, height: height };
        }
    }
    return null;
}

function defaultWidgetBounds(widgetId, meta) {
    const area = screen.getPrimaryDisplay().workArea;
    const margin = 20;
    let x = area.x + area.width - meta.width - margin;
    let y = area.y + area.height - meta.height - margin;
    if (widgetId === 'taches' && widgetWindows.has('chrono')) {
        x -= (WIDGETS.chrono.width + 14);
    } else if (widgetId === 'chrono' && widgetWindows.has('taches')) {
        y -= (WIDGETS.taches.height + 14);
    }
    x = Math.max(area.x + margin, Math.min(x, area.x + area.width - meta.width - margin));
    y = Math.max(area.y + margin, Math.min(y, area.y + area.height - meta.height - margin));
    return { x: x, y: y, width: meta.width, height: meta.height };
}

function openWidgetWindow(widgetId) {
    const meta = WIDGETS[widgetId];
    if (!meta) { return false; }
    const existing = widgetWindows.get(widgetId);
    if (existing && !existing.isDestroyed()) {
        const entry = widgetEntry(widgetId);
        existing.setAlwaysOnTop(entry.pinned !== false);
        existing.show();
        existing.focus();
        return true;
    }
    const entry = widgetEntry(widgetId);
    let bounds = widgetBoundsVisible(entry.bounds, meta) || defaultWidgetBounds(widgetId, meta);
    const win = new BrowserWindow({
        x: bounds.x,
        y: bounds.y,
        width: bounds.width,
        height: bounds.height,
        minWidth: meta.minWidth,
        minHeight: meta.minHeight,
        title: meta.title + ' · JMH Orbit',
        icon: iconPath(),
        frame: false,
        resizable: true,
        movable: true,
        minimizable: false,
        maximizable: false,
        fullscreenable: false,
        skipTaskbar: false,
        alwaysOnTop: entry.pinned !== false,
        show: false,
        backgroundColor: '#101010',
        autoHideMenuBar: true,
        webPreferences: {
            preload: PRELOAD,
            contextIsolation: true,
            nodeIntegration: false,
            sandbox: false,
            backgroundThrottling: false,
            spellcheck: false
        }
    });
    widgetWindows.set(widgetId, win);
    if (entry.pinned !== false) { win.setAlwaysOnTop(true); }

    let persistTimer = null;
    function persistBounds() {
        try {
            if (win.isDestroyed()) { return; }
            const b = win.getBounds();
            entry.bounds = { x: b.x, y: b.y, width: b.width, height: b.height };
            saveWidgetState();
        } catch (e) {}
    }
    function schedulePersist() {
        clearTimeout(persistTimer);
        persistTimer = setTimeout(persistBounds, 300);
    }

    win.once('ready-to-show', function () {
        if (win.isDestroyed()) { return; }
        if (entry.pinned !== false) { win.setAlwaysOnTop(true); }
        win.show();
    });
    win.on('move', schedulePersist);
    win.on('resize', schedulePersist);
    win.on('close', function () { clearTimeout(persistTimer); persistBounds(); });
    win.on('closed', function () {
        if (widgetWindows.get(widgetId) === win) { widgetWindows.delete(widgetId); }
        rebuildTrayMenu();
    });
    win.webContents.setWindowOpenHandler(function (details) {
        const url = details.url || '';
        if (isSameAppUrl(url)) { openMainUrl(url); } else { openExternal(url); }
        return { action: 'deny' };
    });
    win.webContents.on('will-navigate', function (event, url) {
        if (isSameAppUrl(url) || url.startsWith('file://')) { return; }
        if (/^(https?:|mailto:)/i.test(url)) {
            event.preventDefault();
            openExternal(url);
        }
    });
    win.loadURL(APP_URL + meta.path);
    rebuildTrayMenu();
    return true;
}

function widgetForSender(event, widgetId) {
    const win = widgetWindows.get(widgetId);
    if (!win || win.isDestroyed()) { return null; }
    if (event && event.sender && event.sender !== win.webContents) { return null; }
    return win;
}

function mainTargetUrl(raw) {
    try {
        const base = new URL(APP_URL);
        const target = new URL(raw || '/', base.origin + '/');
        if (target.origin === base.origin) { return target.toString(); }
    } catch (e) {}
    return APP_URL;
}

function showMainWindow() {
    if (!mainWindow || mainWindow.isDestroyed()) {
        createWindow();
        if (mainWindow) {
            mainWindow.once('ready-to-show', function () {
                if (mainWindow) { mainWindow.show(); mainWindow.focus(); }
            });
        }
        return;
    }
    if (mainWindow.isMinimized()) { mainWindow.restore(); }
    mainWindow.show();
    mainWindow.focus();
}

function openMainUrl(raw) {
    const url = mainTargetUrl(raw);
    if (!mainWindow || mainWindow.isDestroyed()) {
        createWindow(url);
        if (mainWindow) {
            mainWindow.once('ready-to-show', function () {
                if (mainWindow) { mainWindow.show(); mainWindow.focus(); }
            });
        }
        return;
    }
    if (mainWindow.isMinimized()) { mainWindow.restore(); }
    mainWindow.show();
    mainWindow.focus();
    try {
        if (mainWindow.webContents.getURL() !== url) { mainWindow.webContents.loadURL(url); }
    } catch (e) {}
}

function rebuildTrayMenu() {
    if (!tray) { return; }
    const menu = Menu.buildFromTemplate([
        { label: 'Ouvrir JMH Orbit', click: showMainWindow },
        { type: 'separator' },
        {
            label: 'Fenêtres ancrées',
            submenu: [
                { label: 'Chrono', click: function () { openWidgetWindow('chrono'); } },
                { label: 'Tâches du jour', click: function () { openWidgetWindow('taches'); } }
            ]
        },
        { type: 'separator' },
        {
            label: 'Démarrer avec Windows (en arrière-plan)',
            type: 'checkbox',
            checked: getAutoStart(),
            click: function (item) {
                setAutoStart(item.checked);
                rebuildTrayMenu();
            }
        },
        { type: 'separator' },
        {
            label: 'Quitter JMH Orbit',
            click: function () {
                isQuitting = true;
                app.quit();
            }
        }
    ]);
    tray.setContextMenu(menu);
}

function createTray() {
    try {
        tray = new Tray(iconPath());
        tray.setToolTip('JMH Orbit — chrono en arrière-plan');
        tray.on('click', showMainWindow);
        tray.on('double-click', showMainWindow);
        rebuildTrayMenu();
    } catch (e) {
        tray = null;
    }
}

function createWindow(initialUrl) {
    mainWindow = new BrowserWindow({
        width: 1440,
        height: 900,
        minWidth: 1024,
        minHeight: 700,
        title: 'JMH Orbit',
        icon: iconPath(),
        autoHideMenuBar: true,
        show: false,
        backgroundColor: '#0f1115',
        webPreferences: {
            preload: PRELOAD,
            contextIsolation: true,
            nodeIntegration: false,
            sandbox: false,
            backgroundThrottling: false,
            spellcheck: false
        }
    });

    Menu.setApplicationMenu(null);

    mainWindow.once('ready-to-show', function () {
        if (!START_HIDDEN) {
            mainWindow.show();
        }
    });

    mainWindow.on('close', function (event) {
        if (isQuitting) { return; }
        event.preventDefault();
        mainWindow.hide();
        if (!hiddenNoticeShown && process.platform === 'win32' && tray) {
            hiddenNoticeShown = true;
            try {
                tray.displayBalloon({
                    iconType: 'info',
                    title: 'JMH Orbit continue en arrière-plan',
                    content: 'Le chrono reste actif. Cliquez sur l\'icône dans la barre système pour rouvrir la fenêtre.'
                });
            } catch (e) {}
        }
    });

    mainWindow.webContents.setWindowOpenHandler(function (details) {
        const url = details.url || '';
        if (isSameAppUrl(url)) {
            mainWindow.loadURL(url);
        } else {
            openExternal(url);
        }
        return { action: 'deny' };
    });

    mainWindow.webContents.on('will-navigate', function (event, url) {
        if (isSameAppUrl(url) || url.startsWith('file://')) { return; }
        if (/^(https?:|mailto:)/i.test(url)) {
            event.preventDefault();
            openExternal(url);
        }
    });

    mainWindow.loadURL(initialUrl || APP_URL);
    mainWindow.on('closed', function () {
        mainWindow = null;
    });
}

function onReady() {
    ipcMain.handle('orbit:idle-seconds', function () {
        try {
            return powerMonitor.getSystemIdleTime();
        } catch (e) {
            return 0;
        }
    });

    ipcMain.handle('orbit:notify', function (_event, payload) {
        return showNativeNotification(payload);
    });

    ipcMain.handle('orbit:widget-open', function (_event, widgetId) {
        return openWidgetWindow(String(widgetId || ''));
    });

    ipcMain.handle('orbit:widget-close', function (event, widgetId) {
        const win = widgetForSender(event, String(widgetId || ''));
        if (!win) { return false; }
        win.close();
        return true;
    });

    ipcMain.handle('orbit:widget-toggle-pin', function (event, widgetId) {
        const id = String(widgetId || '');
        const win = widgetForSender(event, id);
        if (!win) { return null; }
        const entry = widgetEntry(id);
        const next = entry.pinned === false;
        win.setAlwaysOnTop(next);
        entry.pinned = next;
        saveWidgetState();
        return next;
    });

    ipcMain.handle('orbit:widget-state', function (_event, widgetId) {
        const id = String(widgetId || '');
        if (!WIDGETS[id]) { return { pinned: false }; }
        return { pinned: widgetEntry(id).pinned !== false };
    });

    ipcMain.handle('orbit:widget-notify-main', function (_event, payload) {
        try {
            if (mainWindow && !mainWindow.isDestroyed() && mainWindow.webContents) {
                mainWindow.webContents.send('orbit:widget-event', payload || {});
            }
        } catch (e) {}
        return true;
    });

    ipcMain.handle('orbit:open-main', function (_event, rawUrl) {
        openMainUrl(rawUrl);
        return true;
    });

    ensureDefaultAutoStart();
    createTray();
    createWindow();

    if (START_HIDDEN) {
        hiddenNoticeShown = true;
    }
}

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
    app.quit();
} else {
    app.on('second-instance', function () {
        showMainWindow();
    });
    app.on('before-quit', function () {
        isQuitting = true;
    });
    app.on('will-quit', function () {
        try { if (tray) { tray.destroy(); } } catch (e) {}
    });
    app.on('activate', function () {
        showMainWindow();
    });
    app.whenReady().then(onReady);
}
