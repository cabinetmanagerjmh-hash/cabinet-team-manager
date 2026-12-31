const { app, BrowserWindow, Tray, Menu, powerMonitor, ipcMain, shell } = require('electron');
const path = require('path');
const fs = require('fs');

const APP_URL = (process.env.ORBIT_URL || 'https://cabinet-team-manager.onrender.com').replace(/\/+$/, '');
const START_HIDDEN = process.argv.includes('--hidden') || process.argv.includes('--minimized');
const ICON_ICO = path.join(__dirname, 'assets', 'icon.ico');
const ICON_PNG = path.join(__dirname, 'assets', 'icon.png');
const PRELOAD = path.join(__dirname, 'preload.js');

let mainWindow = null;
let tray = null;
let isQuitting = false;
let hiddenNoticeShown = false;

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

function showMainWindow() {
    if (!mainWindow) {
        createWindow();
        return;
    }
    if (mainWindow.isMinimized()) { mainWindow.restore(); }
    mainWindow.show();
    mainWindow.focus();
}

function rebuildTrayMenu() {
    if (!tray) { return; }
    const menu = Menu.buildFromTemplate([
        { label: 'Ouvrir JMH Orbit', click: showMainWindow },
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

function createWindow() {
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

    mainWindow.loadURL(APP_URL);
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
