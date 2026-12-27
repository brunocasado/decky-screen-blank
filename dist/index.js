const manifest = { name: "ScreenBlank" };
const API_VERSION = 2;
const internalAPIConnection = window.__DECKY_SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED_deckyLoaderAPIInit;
if (!internalAPIConnection) {
    throw new Error('[@decky/api]: Failed to connect to the loader as the loader API was not initialized.');
}
let api;
try {
    api = internalAPIConnection.connect(API_VERSION, manifest.name);
} catch (e) {
    api = internalAPIConnection.connect(1, manifest.name);
    console.warn('[@decky/api] Requested API version ' + API_VERSION + ' but the running loader only supports version 1.');
}
const callable = api.callable;
const addEventListener = api.addEventListener;
const removeEventListener = api.removeEventListener;
const toaster = api.toaster;
const definePlugin = (fn) => (...args) => fn(...args);

const blank = callable("blank");
const unblank = callable("unblank");
const status = callable("status");
const getSettings = callable("get_settings");
const setSetting = callable("set_setting");

let settings = null;
const settingsListeners = new Set();
function applySettings(s) {
    settings = s;
    settingsListeners.forEach((l) => l(s));
}

// ---- Power double press ------------------------------------------------------------------------
// A short power press reaches Steam as a suspend request (SuspendResumeStore.InitiateSleep). Hold that
// request for one double-press window; if the backend reports a double press in time, drop the sleep.
const POWER_DOUBLE_WINDOW_MS = 400;
const POWER_DOUBLE_SUPPRESS_MS = 1500;
let pendingSleep = null;
let suppressSleepUntil = 0;

function installSleepHook() {
    const store = window.SuspendResumeStore;
    const proto = store && Object.getPrototypeOf(store);
    if (!store || typeof proto?.InitiateSleep !== "function") {
        console.warn("[screenblank] SuspendResumeStore.InitiateSleep not found; power double press disabled");
        return () => {};
    }
    const original = proto.InitiateSleep;
    store.InitiateSleep = function (arg) {
        if (Date.now() < suppressSleepUntil) {
            return undefined;
        }
        if (!settings?.power_double_tap) {
            return original.call(store, arg);
        }
        if (pendingSleep) {
            return undefined;
        }
        pendingSleep = setTimeout(() => {
            pendingSleep = null;
            original.call(store, arg);
        }, POWER_DOUBLE_WINDOW_MS);
        return undefined;
    };
    return () => {
        if (pendingSleep) {
            clearTimeout(pendingSleep);
            pendingSleep = null;
            original.call(store);
        }
        delete store.InitiateSleep;
    };
}

function onPowerDouble(action) {
    suppressSleepUntil = Date.now() + POWER_DOUBLE_SUPPRESS_MS;
    if (pendingSleep) {
        clearTimeout(pendingSleep);
        pendingSleep = null;
    }
    if (action === "blank") {
        screenOff();
    }
}

async function screenOff() {
    let res;
    try {
        res = await blank();
    } catch (e) {
        res = { ok: false, msg: String(e) };
    }
    if (!res.ok) {
        toaster.toast({ title: "ScreenBlank", body: "Could not turn the screen off: " + (res.msg ?? "unknown error") });
    }
}

// ---- Icon --------------------------------------------------------------------------------------
const ICON_PATH = "M400 54.1c63 45 104 118.6 104 201.9 0 136.8-110.8 247.7-247.5 248C120 504.3 8.2 393 8 256.4 7.9 173.1 48.9 99.3 111.8 54.2c11.7-8.3 28-4.8 35 7.7L162.6 90c5.9 10.5 3.1 23.8-6.6 31-41.5 30.8-68 79.6-68 134.9-.1 92.3 74.5 168.1 168 168.1 91.6 0 168.6-74.2 168-169.1-.3-51.8-24.7-101.8-68.1-134-9.7-7.2-12.4-20.5-6.5-30.9l15.8-28.1c7-12.4 23.2-16.1 34.8-7.8zM296 264V24c0-13.3-10.7-24-24-24h-32c-13.3 0-24 10.7-24 24v240c0 13.3 10.7 24 24 24h32c13.3 0 24-10.7 24-24z";
function ScreenBlankIcon() {
    return SP_JSX.jsx("svg", {
        viewBox: "0 0 512 512", width: "1em", height: "1em", fill: "currentColor",
        children: SP_JSX.jsx("path", { d: ICON_PATH }),
    });
}

// ---- Panel -------------------------------------------------------------------------------------
const TOGGLES = [
    {
        key: "power_double_tap",
        label: "Double-press power to toggle",
        description: "Double press turns the screen off, and on again.",
    },
    { key: "wake_face", label: "A / B / X / Y", description: "Face buttons." },
    { key: "wake_dpad", label: "D-pad", description: "Directional pad." },
    { key: "wake_shoulders", label: "L1 / R1", description: "Shoulder bumpers." },
    { key: "wake_back", label: "L4 / L5 / R4 / R5", description: "Back buttons." },
    { key: "wake_menu", label: "View / Menu", description: "Small menu buttons." },
    { key: "wake_steam", label: "Steam / QAM", description: "Steam and Quick Access buttons." },
    { key: "wake_stick_clicks", label: "L3 / R3", description: "Stick clicks." },
    { key: "wake_analog", label: "Sticks and triggers", description: "Moving a stick or pulling a trigger." },
    { key: "wake_touchpads", label: "Trackpads", description: "Touching or clicking either trackpad." },
];

function Content() {
    const [st, setSt] = SP_REACT.useState(null);
    const [cfg, setCfg] = SP_REACT.useState(settings);
    const [busy, setBusy] = SP_REACT.useState(false);
    const refresh = SP_REACT.useCallback(() => {
        status().then(setSt).catch(() => {});
    }, []);
    SP_REACT.useEffect(() => {
        refresh();
        settingsListeners.add(setCfg);
        getSettings().then(applySettings).catch(() => {});
        const timer = setInterval(refresh, 2000);
        const woke = addEventListener("sb_woke", () => refresh());
        return () => {
            clearInterval(timer);
            removeEventListener("sb_woke", woke);
            settingsListeners.delete(setCfg);
        };
    }, []);
    const off = st !== null && st.dpms === "Off";
    return SP_JSX.jsxs(SP_JSX.Fragment, { children: [
        SP_JSX.jsxs(DFL.PanelSection, { children: [
            SP_JSX.jsx(DFL.PanelSectionRow, { children: SP_JSX.jsx(DFL.ButtonItem, {
                layout: "below",
                disabled: busy || off,
                onClick: async () => {
                    setBusy(true);
                    try { await screenOff(); } finally { setBusy(false); refresh(); }
                },
                children: "Turn screen off",
            }) }),
            off && SP_JSX.jsx(DFL.PanelSectionRow, { children: SP_JSX.jsx(DFL.ButtonItem, {
                layout: "below",
                onClick: async () => { await unblank(); refresh(); },
                children: "Turn screen on",
            }) }),
        ] }),
        SP_JSX.jsx(DFL.PanelSection, { title: "Wake inputs", children: TOGGLES.map((t) => (
            SP_JSX.jsx(DFL.PanelSectionRow, { children: SP_JSX.jsx(DFL.ToggleField, {
                label: t.label,
                description: t.description,
                checked: cfg?.[t.key] ?? false,
                disabled: !cfg,
                onChange: async (value) => applySettings(await setSetting(t.key, value)),
            }) }, t.key)
        )) }),
    ] });
}

var index = definePlugin(() => {
    getSettings().then(applySettings).catch((e) => console.error("[screenblank] get_settings failed", e));
    const removeSleepHook = installSleepHook();
    const powerDouble = addEventListener("sb_power_double", onPowerDouble);
    const woke = addEventListener("sb_woke", (reason, ok) => {
        console.log("[screenblank] woke:", reason, ok);
        if (!ok) {
            toaster.toast({ title: "ScreenBlank", body: "The screen may not have turned back on. Try again." });
        }
    });
    return {
        name: "ScreenBlank",
        titleView: SP_JSX.jsx("div", { className: DFL.staticClasses.Title, children: "ScreenBlank" }),
        content: SP_JSX.jsx(Content, {}),
        icon: SP_JSX.jsx(ScreenBlankIcon, {}),
        onDismount() {
            removeEventListener("sb_woke", woke);
            removeEventListener("sb_power_double", powerDouble);
            removeSleepHook();
        },
    };
});

export { index as default };
