/**
 * dsh-glide — client half for DeepSeek Harness (DSH).
 *
 * Mounts:
 *   1. A compact composer pill in `conversation.input.left` to toggle Glide,
 *      inspect Guardian mode (Confirm vs Auto), and trigger emergency Stop/Resume.
 *   2. A bundle configuration card in `plugins.bundle.config` for Settings -> Plugins.
 *
 * Disciplines:
 *   - Fail open: never break the DSH composer on unexpected host state.
 *   - Theme tokens only (`--dsw-*`) so light/dark modes stay native.
 *   - Bilingual (zh/en) synced with host language.
 */
window.__ModuleLoader__.load({
  id: "dsh-glide",
  factory: function (require) {
    var module = { exports: {} };
    var exports = module.exports;

    var React = require("react");

    var PACKAGE_ID = "dsh-glide";
    var SLOT_NAME = "conversation.input.left";
    var ENTRY_ID = "dsh-glide-pill";
    var ENTRY_ORDER = 25;
    var STYLE_ID = PACKAGE_ID + "-styles";

    var STATE_PATH = "/dsh-glide/state";
    var TOGGLE_PATH = "/dsh-glide/toggle";
    var STOP_PATH = "/dsh-glide/stop";
    var RESUME_PATH = "/dsh-glide/resume";

    var inject = ["slots"];
    var hostContext = null;

    var CSS = [
      ".dglide-wrap{position:relative;display:inline-flex;align-items:center}",
      ".dglide-pill{display:inline-flex;align-items:center;gap:6px;height:28px;padding:0 8px;",
      "border:none;border-radius:var(--dsw-radius-sm,8px);background-color:transparent;",
      "color:var(--dsw-alias-label-secondary);font:inherit;font-size:13px;font-weight:500;line-height:20px;",
      "cursor:pointer;white-space:nowrap;user-select:none;",
      "transition:background-color .1s ease,opacity .14s ease}",
      "@media (hover:hover){.dglide-pill:hover:not([disabled]){background-color:var(--dsw-alias-interactive-bg-hover)}}",
      ".dglide-pill:active{transform:translateY(.5px)}",
      ".dglide-pill:focus-visible{outline:2px solid color-mix(in srgb,var(--dsw-alias-brand-primary) 45%,transparent);outline-offset:1px}",
      ".dglide-pill[data-busy='1']{opacity:.65;cursor:progress}",
      ".dglide-dot{width:6px;height:6px;border-radius:999px;flex:none;background:var(--dsw-alias-state-idle-primary);",
      "transition:background-color .18s ease,box-shadow .18s ease}",
      ".dglide-pill[data-state='on'] .dglide-dot{background:var(--dsw-alias-state-success-primary);",
      "box-shadow:0 0 0 3px color-mix(in srgb,var(--dsw-alias-state-success-primary) 22%,transparent)}",
      ".dglide-pill[data-state='stopped'] .dglide-dot{background:var(--dsw-alias-state-error-primary);",
      "box-shadow:0 0 0 3px color-mix(in srgb,var(--dsw-alias-state-error-primary) 22%,transparent)}",
      ".dglide-pill[data-state='warn'] .dglide-dot{background:var(--dsw-alias-state-warn-primary);",
      "box-shadow:0 0 0 3px color-mix(in srgb,var(--dsw-alias-state-warn-primary) 20%,transparent)}",
      "@keyframes dglide-breathe{0%,100%{transform:scale(1);opacity:.92}50%{transform:scale(1.08);opacity:1}}",
      ".dglide-icon{width:15px;height:15px;flex:none;display:block;transition:transform .2s ease,color .2s ease}",
      ".dglide-pill[data-state='on'] .dglide-icon{color:var(--dsw-alias-brand-primary);animation:dglide-breathe 2.6s ease-in-out infinite}",
      ".dglide-chips{display:flex;flex-wrap:wrap;gap:4px}",
      ".dglide-chip{height:22px;padding:0 8px;border-radius:999px;font:inherit;font-size:11px;cursor:pointer;",
      "border:1px solid var(--dsw-alias-border-l1,rgba(128,128,128,.26));background:transparent;color:var(--dsw-alias-label-secondary)}",
      ".dglide-chip:hover:not([disabled]){background:var(--dsw-alias-interactive-bg-hover);color:var(--dsw-alias-label-primary)}",
      ".dglide-chip[data-active='1']{border-color:color-mix(in srgb,var(--dsw-alias-brand-primary) 55%,transparent);",
      "background:color-mix(in srgb,var(--dsw-alias-brand-primary) 14%,transparent);color:var(--dsw-alias-brand-primary);font-weight:600}",
      ".dglide-caret{display:inline-flex;align-items:center;justify-content:center;width:20px;height:28px;",
      "border:none;border-radius:var(--dsw-radius-sm,8px);background:transparent;",
      "color:var(--dsw-alias-label-secondary);cursor:pointer;padding:0}",
      "@media (hover:hover){.dglide-caret:hover{background-color:var(--dsw-alias-interactive-bg-hover);color:var(--dsw-alias-label-primary)}}",
      ".dglide-pop{position:absolute;left:0;bottom:calc(100% + 8px);z-index:1200;min-width:268px;max-width:320px;",
      "padding:12px;border-radius:12px;background:var(--dsw-alias-bg-layer-1,#1c2028);",
      "border:1px solid var(--dsw-alias-border-l1,rgba(128,128,128,.24));",
      "box-shadow:0 12px 32px rgba(0,0,0,.28);color:var(--dsw-alias-label-primary);font-size:12px;line-height:1.5}",
      ".dglide-pop__head{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;font-weight:600;font-size:13px}",
      ".dglide-badge{display:inline-flex;align-items:center;padding:1px 7px;border-radius:999px;font-size:11px;font-weight:500;",
      "background:var(--dsw-alias-bg-layer-2);color:var(--dsw-alias-label-secondary)}",
      ".dglide-row{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 0;",
      "border-top:1px solid var(--dsw-alias-border-l1,rgba(128,128,128,.16))}",
      ".dglide-actions{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}",
      ".dglide-btn{display:inline-flex;align-items:center;gap:5px;height:26px;padding:0 10px;font:inherit;font-size:12px;",
      "border-radius:7px;border:1px solid var(--dsw-alias-border-l1,rgba(128,128,128,.28));background:transparent;",
      "color:var(--dsw-alias-label-primary);cursor:pointer}",
      ".dglide-btn:hover:not([disabled]){background:var(--dsw-alias-interactive-bg-hover)}",
      ".dglide-btn--primary{border-color:color-mix(in srgb,var(--dsw-alias-brand-primary) 50%,transparent);color:var(--dsw-alias-brand-primary)}",
      ".dglide-btn--danger{border-color:color-mix(in srgb,var(--dsw-alias-state-error-primary) 50%,transparent);color:var(--dsw-alias-state-error-primary)}",
      ".dglide-btn:disabled{opacity:.5;cursor:not-allowed}",
      ".dglide-note{margin:6px 0 0;font-size:11px;color:var(--dsw-alias-label-secondary)}",
      ".dglide-panel{display:flex;flex-direction:column;gap:10px;font-size:13px;line-height:1.55;color:var(--dsw-alias-label-primary)}",
      ".dglide-panel__head{display:flex;align-items:center;gap:8px;font-weight:600}",
      ".dglide-audit{margin:6px 0 0;padding:0;list-style:none;max-height:110px;overflow:auto;font-family:monospace;font-size:11px;color:var(--dsw-alias-label-secondary)}",
      ".dglide-audit li{padding:2px 0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
      "@media (max-width:860px){.dglide-label{display:none}.dglide-pill{padding:0 5px}}",
    ].join("");

    var COPY = {
      zh: {
        pillLabel: "Glide 桌面",
        title: "DSH-Glide 透明标注与安全代操",
        on: "已开启",
        off: "未开启",
        stopped: "已急停",
        error: "连接异常",
        guardian: "Guardian 确认",
        modeConfirm: "两阶段确认",
        modeAuto: "自动放行",
        trustWindow: "信任窗口",
        trustPerStep: "逐条",
        trust1m: "1分钟",
        trust5m: "5分钟",
        trust10m: "10分钟",
        companion: "伴随覆层",
        running: "运行中",
        standby: "待机（按需拉起）",
        enable: "开启 Glide",
        disable: "关闭 Glide",
        stop: "急停",
        resume: "恢复",
        switchMode: "切换确认模式",
        recentAudit: "最近操作",
        noAudit: "暂无桌面操作记录",
        tooltipOn: "DSH-Glide 已开启（点击关闭）· 透明画布标注 + Guardian 两阶段确认",
        tooltipOff: "DSH-Glide 未开启（点击开启本会话的看屏、画布标注与安全代操）",
        tooltipStopped: "DSH-Glide 已处于急停状态 · 点击右侧菜单恢复",
        configNote: "基于透明点击穿透覆层、虚拟光标与 Guardian 两阶段确认的桌面协同插件。",
      },
      en: {
        pillLabel: "Glide",
        title: "DSH-Glide Overlay & Guardian Control",
        on: "Active",
        off: "Off",
        stopped: "Stopped",
        error: "Error",
        guardian: "Guardian Mode",
        modeConfirm: "Two-Phase Confirm",
        modeAuto: "Auto Execute",
        trustWindow: "Trust Window",
        trustPerStep: "Per-step",
        trust1m: "1m",
        trust5m: "5m",
        trust10m: "10m",
        companion: "Overlay Companion",
        running: "Running",
        standby: "Standby (lazy start)",
        enable: "Enable Glide",
        disable: "Disable Glide",
        stop: "Emergency Stop",
        resume: "Resume",
        switchMode: "Toggle Guardian",
        recentAudit: "Recent Actions",
        noAudit: "No desktop actions recorded yet",
        tooltipOn: "DSH-Glide active (click to disable) — screen canvas + Guardian protection",
        tooltipOff: "DSH-Glide off (click to enable screen observe, canvas annotate & Guardian control)",
        tooltipStopped: "DSH-Glide is stopped — open menu to resume",
        configNote: "Transparent click-through annotation canvas, virtual cursor & Guardian two-phase computer use.",
      },
    };

    function isChinese() {
      try {
        var lang =
          (hostContext && typeof hostContext.get === "function" && hostContext.get("locale") && hostContext.get("locale").current) ||
          (typeof navigator !== "undefined" && navigator.language) ||
          "en";
        return String(lang).toLowerCase().indexOf("zh") === 0;
      } catch (e) {
        return false;
      }
    }

    function copy() {
      return isChinese() ? COPY.zh : COPY.en;
    }

    function apiUrl(path) {
      var relative = String(path).replace(/^\/+/, "");
      try {
        if (typeof document === "undefined") return "/" + relative;
        return new URL(relative, document.baseURI).pathname;
      } catch (e) {
        return "/" + relative;
      }
    }

    function installStyles() {
      try {
        if (typeof document === "undefined") return;
        var el = document.getElementById(STYLE_ID);
        if (!el) {
          el = document.createElement("style");
          el.id = STYLE_ID;
          document.head.appendChild(el);
        }
        if (el.textContent !== CSS) el.textContent = CSS;
      } catch (e) {
        /* cosmetic only */
      }
    }

    function glideIcon() {
      // Skydive-inspired blossom orbit emblem: 4-petal core + luminous halo ring.
      return React.createElement(
        "svg",
        {
          className: "dglide-icon",
          viewBox: "0 0 20 20",
          fill: "none",
          "aria-hidden": "true",
        },
        React.createElement("circle", {
          cx: "10",
          cy: "10",
          r: "8.2",
          stroke: "currentColor",
          strokeWidth: "1.2",
          strokeOpacity: "0.42",
          strokeDasharray: "10 4",
        }),
        React.createElement("path", {
          d: "M10 2.8C11.1 6.7 13.3 8.9 17.2 10C13.3 11.1 11.1 13.3 10 17.2C8.9 13.3 6.7 11.1 2.8 10C6.7 8.9 8.9 6.7 10 2.8Z",
          fill: "currentColor",
          fillOpacity: "0.9",
        }),
        React.createElement("circle", {
          cx: "10",
          cy: "10",
          r: "1.8",
          fill: "var(--dsw-alias-bg-layer-1,#0f131a)",
        }),
      );
    }

    function useGlideState(sessionId) {
      var pair = React.useState({
        phase: "loading",
        enabled: false,
        guardian: "confirm",
        trustSeconds: 0,
        stopped: false,
        companionRunning: false,
        audit: [],
        busy: false,
        error: null,
      });
      var view = pair[0];
      var setView = pair[1];
      var busyRef = React.useRef(false);

      var query = typeof sessionId === "string" && sessionId !== "" ? "?sessionId=" + encodeURIComponent(sessionId) : "";

      var load = React.useCallback(
        function () {
          if (busyRef.current) return;
          fetch(apiUrl(STATE_PATH) + query, { credentials: "same-origin" })
            .then(function (res) {
              if (!res.ok) throw new Error("HTTP " + res.status);
              return res.json();
            })
            .then(function (data) {
              setView(function (prev) {
                return Object.assign({}, prev, {
                  phase: "ready",
                  enabled: data && data.enabled === true,
                  guardian: data && data.guardian === "auto" ? "auto" : "confirm",
                  trustSeconds: typeof (data && data.trustSeconds) === "number" ? data.trustSeconds : 0,
                  stopped: data && data.stopped === true,
                  companionRunning: Boolean(data && (data.running || data.companionRunning || (data.companion && data.companion.running))),
                  audit: Array.isArray(data && data.recentAudit)
                    ? data.recentAudit
                    : Array.isArray(data && data.audit)
                      ? data.audit
                      : [],
                  error: null,
                });
              });
            })
            .catch(function (err) {
              setView(function (prev) {
                return Object.assign({}, prev, { phase: "error", error: String(err && err.message ? err.message : err) });
              });
            });
        },
        [query],
      );

      React.useEffect(
        function () {
          load();
          var timer = setInterval(load, 4000);
          return function () {
            clearInterval(timer);
          };
        },
        [load],
      );

      var mutate = React.useCallback(
        function (path, payload) {
          busyRef.current = true;
          setView(function (prev) {
            return Object.assign({}, prev, { busy: true });
          });
          return fetch(apiUrl(path), {
            method: "POST",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(Object.assign({ sessionId: sessionId }, payload || {})),
          })
            .then(function (res) {
              if (!res.ok) throw new Error("HTTP " + res.status);
              return res.json();
            })
            .then(function () {
              busyRef.current = false;
              setView(function (prev) {
                return Object.assign({}, prev, { busy: false });
              });
              load();
            })
            .catch(function (err) {
              busyRef.current = false;
              setView(function (prev) {
                return Object.assign({}, prev, {
                  busy: false,
                  phase: "error",
                  error: String(err && err.message ? err.message : err),
                });
              });
            });
        },
        [sessionId, load],
      );

      return { view: view, reload: load, mutate: mutate };
    }

    function GlideComposerPill(props) {
      var sessionId = props && props.sessionId ? props.sessionId : undefined;
      var state = useGlideState(sessionId);
      var view = state.view;
      var openPair = React.useState(false);
      var open = openPair[0];
      var setOpen = openPair[1];
      var wrapRef = React.useRef(null);

      React.useEffect(
        function () {
          if (!open) return;
          var onDocClick = function (ev) {
            if (wrapRef.current && !wrapRef.current.contains(ev.target)) {
              setOpen(false);
            }
          };
          document.addEventListener("mousedown", onDocClick);
          return function () {
            document.removeEventListener("mousedown", onDocClick);
          };
        },
        [open],
      );

      var t = copy();
      var pillState =
        view.phase === "error" ? "warn" : view.stopped ? "stopped" : view.enabled ? "on" : "off";
      var tip = view.stopped ? t.tooltipStopped : view.enabled ? t.tooltipOn : t.tooltipOff;

      var onToggle = function () {
        if (view.phase === "error") {
          state.reload();
          return;
        }
        state.mutate(TOGGLE_PATH, { enabled: !view.enabled });
      };

      var onSwitchGuardian = function () {
        var next = view.guardian === "confirm" ? "auto" : "confirm";
        state.mutate(TOGGLE_PATH, { enabled: view.enabled, guardian: next });
      };

      var popover = open
        ? React.createElement(
            "div",
            { className: "dglide-pop", role: "dialog", "aria-label": t.title },
            React.createElement(
              "div",
              { className: "dglide-pop__head" },
              React.createElement("span", null, t.pillLabel),
              React.createElement(
                "span",
                { className: "dglide-badge" },
                view.stopped ? t.stopped : view.enabled ? t.on : t.off,
              ),
            ),
            React.createElement(
              "div",
              { className: "dglide-row" },
              React.createElement("span", null, t.guardian),
              React.createElement(
                "strong",
                null,
                view.guardian === "auto" ? t.modeAuto : t.modeConfirm,
              ),
            ),
            view.guardian === "confirm"
              ? React.createElement(
                  "div",
                  { className: "dglide-row" },
                  React.createElement("span", null, t.trustWindow),
                  React.createElement(
                    "div",
                    { className: "dglide-chips" },
                    [
                      [0, t.trustPerStep],
                      [60, t.trust1m],
                      [300, t.trust5m],
                      [600, t.trust10m],
                    ].map(function (pair) {
                      var sec = pair[0];
                      var lbl = pair[1];
                      return React.createElement(
                        "button",
                        {
                          key: String(sec),
                          type: "button",
                          className: "dglide-chip",
                          "data-active": view.trustSeconds === sec ? "1" : "0",
                          disabled: view.busy,
                          onClick: function () {
                            state.mutate(TOGGLE_PATH, { enabled: view.enabled, trustSeconds: sec });
                          },
                        },
                        lbl,
                      );
                    }),
                  ),
                )
              : null,
            React.createElement(
              "div",
              { className: "dglide-row" },
              React.createElement("span", null, t.companion),
              React.createElement("span", null, view.companionRunning ? t.running : t.standby),
            ),
            React.createElement(
              "div",
              { className: "dglide-actions" },
              React.createElement(
                "button",
                {
                  type: "button",
                  className: "dglide-btn dglide-btn--primary",
                  disabled: view.busy,
                  onClick: onSwitchGuardian,
                },
                t.switchMode,
              ),
              view.stopped
                ? React.createElement(
                    "button",
                    {
                      type: "button",
                      className: "dglide-btn",
                      disabled: view.busy,
                      onClick: function () {
                        state.mutate(RESUME_PATH, {});
                      },
                    },
                    t.resume,
                  )
                : React.createElement(
                    "button",
                    {
                      type: "button",
                      className: "dglide-btn dglide-btn--danger",
                      disabled: view.busy,
                      onClick: function () {
                        state.mutate(STOP_PATH, {});
                      },
                    },
                    t.stop,
                  ),
            ),
            view.audit.length > 0
              ? React.createElement(
                  "ul",
                  { className: "dglide-audit" },
                  view.audit.slice(-4).reverse().map(function (item, idx) {
                    var label =
                      typeof item === "string"
                        ? item
                        : item && item.path
                          ? item.path + (item.ok === false ? " (err)" : " (ok)")
                          : (item && (item.action || item.endpoint || item.method || JSON.stringify(item))) || "";
                    return React.createElement("li", { key: String(idx) }, label);
                  }),
                )
              : React.createElement("p", { className: "dglide-note" }, t.noAudit),
          )
        : null;

      return React.createElement(
        "div",
        { className: "dglide-wrap", ref: wrapRef },
        React.createElement(
          "button",
          {
            type: "button",
            className: "dglide-pill",
            "data-state": pillState,
            "data-busy": view.busy ? "1" : "0",
            role: "switch",
            "aria-checked": view.enabled === true,
            "aria-label": t.pillLabel,
            title: tip,
            onClick: onToggle,
          },
          React.createElement("span", { className: "dglide-dot" }),
          glideIcon(),
          React.createElement("span", { className: "dglide-label" }, t.pillLabel),
        ),
        React.createElement(
          "button",
          {
            type: "button",
            className: "dglide-caret",
            "aria-expanded": open,
            "aria-label": t.title,
            onClick: function () {
              setOpen(function (v) {
                return !v;
              });
            },
          },
          open ? "\u25B4" : "\u25BE",
        ),
        popover,
      );
    }

    function GlideBundleConfigPanel() {
      var state = useGlideState("default");
      var view = state.view;
      var t = copy();
      return React.createElement(
        "div",
        { className: "dglide-panel" },
        React.createElement(
          "div",
          { className: "dglide-panel__head" },
          glideIcon(),
          React.createElement("span", null, t.title),
        ),
        React.createElement("p", { className: "dglide-note" }, t.configNote),
        React.createElement(
          "div",
          { className: "dglide-actions" },
          React.createElement(
            "button",
            {
              type: "button",
              className: "dglide-btn dglide-btn--primary",
              disabled: view.busy,
              onClick: function () {
                state.mutate(TOGGLE_PATH, { enabled: !view.enabled });
              },
            },
            view.enabled ? t.disable : t.enable,
          ),
          React.createElement(
            "button",
            {
              type: "button",
              className: "dglide-btn",
              disabled: view.busy,
              onClick: function () {
                state.mutate(TOGGLE_PATH, {
                  enabled: view.enabled,
                  guardian: view.guardian === "confirm" ? "auto" : "confirm",
                });
              },
            },
            t.guardian + ": " + (view.guardian === "auto" ? t.modeAuto : t.modeConfirm),
          ),
          React.createElement(
            "button",
            {
              type: "button",
              className: "dglide-btn dglide-btn--danger",
              disabled: view.busy,
              onClick: function () {
                state.mutate(view.stopped ? RESUME_PATH : STOP_PATH, {});
              },
            },
            view.stopped ? t.resume : t.stop,
          ),
        ),
      );
    }

    function apply(ctx) {
      hostContext = ctx;
      installStyles();
      try {
        ctx.slots.inject(SLOT_NAME, function () {
          return ctx.slots.register(
            {
              name: SLOT_NAME,
              id: ENTRY_ID,
              order: ENTRY_ORDER,
              label: function () {
                return copy().pillLabel;
              },
              inject: function (sessionId) {
                return { sessionId: sessionId };
              },
            },
            function SlotComponent(props) {
              return React.createElement(GlideComposerPill, props);
            },
          );
        });
      } catch (error) {
        try {
          console.error("[" + PACKAGE_ID + "] composer pill registration failed:", error);
        } catch (ignored) {}
      }
      try {
        ctx.slots.inject("plugins.bundle.config", function () {
          return ctx.slots.register(
            { name: "plugins.bundle.config", key: PACKAGE_ID },
            GlideBundleConfigPanel,
          );
        });
      } catch (error) {
        /* optional slot */
      }
    }

    exports.inject = inject;
    exports.apply = apply;
    return module.exports;
  },
});
