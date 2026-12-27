const manifest = { name: "ScreenBlank" };
const API_VERSION = 2;
const internalAPIConnection = window.__DECKY_SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED_deckyLoaderAPIInit;
if (!internalAPIConnection) {
    throw new Error('[@decky/api]: Failed to connect to the loader as the loader API was not initialized.');
}
let api;
try {
    api = internalAPIConnection.connect(API_VERSION, manifest.name);
} catch {
    api = internalAPIConnection.connect(1, manifest.name);
}
const callable = api.callable;
const addEventListener = api.addEventListener;
const removeEventListener = api.removeEventListener;
const definePlugin = (fn) => (...args) => fn(...args);

const blank = callable("blank");
const unblank = callable("unblank");
const status = callable("status");

const ICON_PATH = "M400 54.1c63 45 104 118.6 104 201.9 0 136.8-110.8 247.7-247.5 248C120 504.3 8.2 393 8 256.4 7.9 173.1 48.9 99.3 111.8 54.2c11.7-8.3 28-4.8 35 7.7L162.6 90c5.9 10.5 3.1 23.8-6.6 31-41.5 30.8-68 79.6-68 134.9-.1 92.3 74.5 168.1 168 168.1 91.6 0 168.6-74.2 168-169.1-.3-51.8-24.7-101.8-68.1-134-9.7-7.2-12.4-20.5-6.5-30.9l15.8-28.1c7-12.4 23.2-16.1 34.8-7.8zM296 264V24c0-13.3-10.7-24-24-24h-32c-13.3 0-24 10.7-24 24v240c0 13.3 10.7 24 24 24h32c13.3 0 24-10.7 24-24z";
function ScreenBlankIcon() {
    return SP_JSX.jsx("svg", {
        viewBox: "0 0 512 512", width: "1em", height: "1em", fill: "currentColor",
        children: SP_JSX.jsx("path", { d: ICON_PATH }),
    });
}

function Content() {
    const [st, setSt] = SP_REACT.useState(null);
    const [busy, setBusy] = SP_REACT.useState(false);
    const refresh = SP_REACT.useCallback(() => {
        status().then(setSt).catch(() => {});
    }, []);
    SP_REACT.useEffect(() => {
        refresh();
        const timer = setInterval(refresh, 2000);
        const woke = addEventListener("sb_woke", () => refresh());
        return () => { clearInterval(timer); removeEventListener("sb_woke", woke); };
    }, []);
    const off = st !== null && st.dpms === "Off";
    return SP_JSX.jsxs(SP_JSX.Fragment, { children: [
        SP_JSX.jsxs(DFL.PanelSection, { children: [
            SP_JSX.jsx(DFL.PanelSectionRow, { children: SP_JSX.jsx(DFL.ButtonItem, {
                layout: "below",
                disabled: busy || off,
                onClick: async () => {
                    setBusy(true);
                    try { await blank(); } finally { setBusy(false); refresh(); }
                },
                children: "Turn screen off",
            }) }),
            off && SP_JSX.jsx(DFL.PanelSectionRow, { children: SP_JSX.jsx(DFL.ButtonItem, {
                layout: "below",
                onClick: async () => { await unblank(); refresh(); },
                children: "Turn screen on",
            }) }),
        ]}),
    ]});
}

var index = definePlugin(() => {
    return {
        name: "ScreenBlank",
        titleView: SP_JSX.jsx("div", { className: DFL.staticClasses.Title, children: "ScreenBlank" }),
        content: SP_JSX.jsx(Content, {}),
        icon: SP_JSX.jsx(ScreenBlankIcon, {}),
        onDismount() {},
    };
});

export { index as default };
