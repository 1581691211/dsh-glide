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
    var DOCTOR_PATH = "/dsh-glide/doctor";
    var TOGGLE_PATH = "/dsh-glide/toggle";
    var STOP_PATH = "/dsh-glide/stop";
    var RESUME_PATH = "/dsh-glide/resume";
    var VOICE_START_PATH = "/dsh-glide/voice/start";
    var VOICE_STOP_PATH = "/dsh-glide/voice/stop";
    var VOICE_STATUS_PATH = "/dsh-glide/voice/status";
    var VOICE_CONFIG_PATH = "/dsh-glide/voice/config";
    var VOICE_AUDIT_PATH = "/dsh-glide/voice/audit";
    var CAPTION_TEST_PATH = "/dsh-glide/caption/test";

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
      "@keyframes dglide-rec{0%,100%{box-shadow:0 0 0 0 rgba(244,63,94,.42)}50%{box-shadow:0 0 0 5px rgba(244,63,94,0)}}",
      ".dglide-mic{display:inline-flex;align-items:center;justify-content:center;width:26px;height:26px;margin-left:2px;",
      "border:none;border-radius:999px;background:transparent;color:var(--dsw-alias-label-secondary);cursor:pointer;padding:0;",
      "transition:background-color .14s ease,color .14s ease}",
      "@media (hover:hover){.dglide-mic:hover:not([disabled]){background-color:var(--dsw-alias-interactive-bg-hover);color:var(--dsw-alias-label-primary)}}",
      ".dglide-mic[data-rec='1']{background:rgba(244,63,94,.16);color:#f43f5e;animation:dglide-rec 1.4s ease-in-out infinite}",
      ".dglide-mic[data-busy='1']{opacity:.6;cursor:progress}",
      ".dglide-toast{position:absolute;left:0;bottom:calc(100% + 6px);z-index:1210;padding:4px 9px;border-radius:8px;",
      "font-size:11px;white-space:nowrap;background:var(--dsw-alias-bg-layer-1,#1c2028);color:var(--dsw-alias-label-primary);",
      "border:1px solid var(--dsw-alias-border-l1,rgba(128,128,128,.24));box-shadow:0 8px 20px rgba(0,0,0,.22)}",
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
      ".dglide-choice{display:flex;flex-direction:column;gap:8px;margin-top:4px}",
      ".dglide-choice__btn{display:flex;flex-direction:column;align-items:flex-start;gap:2px;width:100%;padding:9px 10px;",
      "text-align:left;border-radius:9px;border:1px solid var(--dsw-alias-border-l1,rgba(128,128,128,.28));",
      "background:var(--dsw-alias-bg-layer-2,rgba(255,255,255,.03));color:var(--dsw-alias-label-primary);cursor:pointer;font:inherit}",
      ".dglide-choice__btn:hover:not([disabled]){border-color:var(--dsw-alias-brand-primary);background:color-mix(in srgb,var(--dsw-alias-brand-primary) 10%,transparent)}",
      ".dglide-choice__title{font-weight:600;font-size:12px}",
      ".dglide-choice__desc{font-size:11px;color:var(--dsw-alias-label-secondary);line-height:1.4}",
      ".dglide-doctor{margin-top:8px;padding:7px 9px;border-radius:8px;font-size:11px;line-height:1.45;",
      "border:1px solid var(--dsw-alias-border-l1,rgba(128,128,128,.22));background:var(--dsw-alias-bg-layer-2,rgba(255,255,255,.03))}",
      ".dglide-doctor--ok{border-color:rgba(52,211,153,.4)}",
      ".dglide-doctor--err{border-color:rgba(251,113,133,.5);background:rgba(251,113,133,.08)}",
      ".dglide-fix-cmd{display:block;margin-top:4px;padding:4px 6px;border-radius:5px;font-family:monospace;font-size:10.5px;",
      "background:rgba(0,0,0,.22);word-break:break-all;user-select:all}",
      ".dglide-vcfg{margin-top:8px;padding:8px 9px;border-radius:8px;display:flex;flex-direction:column;gap:6px;",
      "border:1px solid var(--dsw-alias-border-l1,rgba(128,128,128,.22));background:var(--dsw-alias-bg-layer-2,rgba(255,255,255,.03))}",
      ".dglide-field{display:flex;flex-direction:column;gap:3px;font-size:11px;color:var(--dsw-alias-label-secondary)}",
      ".dglide-input,.dglide-select{width:100%;box-sizing:border-box;height:26px;padding:0 8px;border-radius:6px;font:inherit;font-size:11.5px;",
      "border:1px solid var(--dsw-alias-border-l1,rgba(128,128,128,.3));background:var(--dsw-alias-bg-layer-1,#141821);color:var(--dsw-alias-label-primary)}",
      ".dglide-check{display:flex;align-items:center;gap:6px;font-size:11px;color:var(--dsw-alias-label-primary);cursor:pointer}",
      "@media (max-width:860px){.dglide-label{display:none}.dglide-pill{padding:0 5px}}",
    ].join("");

    var COPY = {
      zh: {
        pillLabel: "Glide 桌面",
        title: "DSH-Glide 透明标注与安全代操",
        on: "已开启",
        off: "未开启",
        paused: "已接管暂停",
        stopped: "已急停",
        error: "连接异常",
        guardian: "执行模式",
        modeConfirm: "弹窗确认",
        modeAuto: "自动直跑（双击Esc急停）",
        trustWindow: "信任窗口",
        trustPerStep: "逐条",
        trust1m: "1分钟",
        trust5m: "5分钟",
        trust10m: "10分钟",
        cursorSpeed: "操作速度",
        speedInstant: "瞬移",
        speedFast: "极速",
        speedNormal: "平滑",
        turboRow: "加速选项",
        autoObserve: "动作后回图",
        liveCaptions: "语音时字幕回复",
        voiceSendScreen: "语音带屏直发",
        voiceContinuous: "自动停顿发送",
        voiceSteer: "插话纠正",
        voiceSettingsBtn: "语音设置",
        voiceEngineLabel: "语音引擎",
        voiceEngineAuto: "自动检测",
        voiceEngineWhisper: "本地实时流式 (faster-whisper)",
        voiceEngineDashScope: "阿里云百炼实时 (DashScope)",
        voiceEngineGemini: "Gemini Live 纯字幕 (不出声)",
        voiceEngineHttp: "OpenAI 兼容 HTTP 接口",
        voiceKeyLabel: "API Key（仅存本机，不上传）",
        voiceKeySaved: "已保存：",
        voiceKeyPlaceholder: "粘贴 API Key（留空保持不变）",
        voiceUrlLabel: "接口地址 (URL)",
        voiceModelLabel: "模型名（可选）",
        voiceHfMirror: "启用 HF 国内镜像（加速本地模型下载）",
        voiceSaveBtn: "保存设置",
        voiceClearKeyBtn: "清除 Key",
        captionTestBtn: "测试字幕条",
        voiceSavedNotice: "语音设置已保存并立即生效",
        captionTestedNotice: "已在屏幕底部显示测试字幕条",
        micSent: "已直接发送给 AI 执行",
        micLiveEnded: "实时语音已关闭",
        micLiveReplied: "AI 实时字幕已显示",
        companion: "伴随覆层",
        uiaLabel: "UIA 语义",
        uiaReady: "就绪",
        uiaUnavailable: "不可用（降级截屏）",
        running: "运行中",
        standby: "待机（按需拉起）",
        enable: "开启 Glide",
        disable: "关闭 Glide",
        stop: "急停",
        resume: "恢复",
        switchMode: "切换确认模式",
        doctorBtn: "环境自检",
        doctorChecking: "正在检测 Python / Pillow / DPI…",
        doctorOk: "环境就绪",
        doctorFail: "检测到运行环境缺项",
        firstTitle: "首次开启 Glide：选择默认执行模式",
        firstHint: "选完会记住，之后可随时在右侧菜单切换。两种模式均支持随时双击 Esc 或点顶部 Stop 立即急停。",
        firstAutoTitle: "丝滑免确认（Auto）",
        firstAutoDesc: "跨窗口连续执行不弹确认窗，伴随虚拟光标滑行与点击涟漪，随时双击 Esc 急停。",
        firstConfirmTitle: "两阶段确认（Confirm）",
        firstConfirmDesc: "破坏性动作前在目标旁弹出本地确认条，支持会话信任窗口。",
        recentAudit: "最近操作",
        noAudit: "暂无桌面操作记录",
        tooltipOn: "DSH-Glide 已开启（点击关闭）· 透明画布标注 + 桌面代操",
        tooltipOff: "DSH-Glide 未开启（点击开启本会话的看屏、画布标注与安全代操）",
        tooltipStopped: "DSH-Glide 已处于急停状态 · 点击右侧菜单恢复",
        tooltipPaused: "检测到用户物理接管，DSH-Glide 已暂停 · 点击右侧菜单恢复",
        configNote: "基于透明点击穿透覆层、虚拟光标与双模式护栏的桌面协同插件。",
        micIdle: "实时语音代操（点一次开麦，说完停顿 1 秒自动发给 AI 执行，再点关闭）",
        micRecording: "实时聆听中（说完停顿即执行，点击关闭）",
        micTranscribing: "正在转写语音…",
        micCopied: "语音文本已复制到剪贴板（Ctrl+V 粘贴）",
        micEmpty: "未识别到语音内容",
      },
      en: {
        pillLabel: "Glide",
        title: "DSH-Glide Overlay & Guardian Control",
        on: "Active",
        off: "Off",
        paused: "Paused (Takeover)",
        stopped: "Stopped",
        error: "Error",
        guardian: "Execution Mode",
        modeConfirm: "Prompt Confirm",
        modeAuto: "Direct Auto (Double-Esc stop)",
        trustWindow: "Trust Window",
        trustPerStep: "Per-step",
        trust1m: "1m",
        trust5m: "5m",
        trust10m: "10m",
        cursorSpeed: "Glide Speed",
        speedInstant: "Instant",
        speedFast: "Fast",
        speedNormal: "Smooth",
        turboRow: "Speedups",
        autoObserve: "Auto-Observe",
        liveCaptions: "Voice-Reply Subtitles",
        voiceSendScreen: "Voice + Screen",
        voiceContinuous: "Auto-Send Pause",
        voiceSteer: "Steer Mode",
        voiceSettingsBtn: "Voice Setup",
        voiceEngineLabel: "Voice Engine",
        voiceEngineAuto: "Auto detect",
        voiceEngineWhisper: "Local Streaming (faster-whisper)",
        voiceEngineDashScope: "DashScope Realtime (WebSocket)",
        voiceEngineGemini: "Gemini Live Silent Subtitles",
        voiceEngineHttp: "OpenAI-Compatible HTTP",
        voiceKeyLabel: "API Key (stored locally only)",
        voiceKeySaved: "Saved: ",
        voiceKeyPlaceholder: "Paste API key (leave blank to keep)",
        voiceUrlLabel: "Endpoint URL",
        voiceModelLabel: "Model (optional)",
        voiceHfMirror: "Use HF Mirror (faster local download)",
        voiceSaveBtn: "Save",
        voiceClearKeyBtn: "Clear Key",
        captionTestBtn: "Test Subtitles",
        voiceSavedNotice: "Voice settings saved & applied",
        captionTestedNotice: "Test subtitle shown at screen bottom",
        micSent: "Sent straight to AI",
        micLiveEnded: "Live voice stopped",
        micLiveReplied: "AI live subtitles displayed",
        companion: "Overlay Companion",
        uiaLabel: "Windows UIA",
        uiaReady: "Ready",
        uiaUnavailable: "Unavailable (vision fallback)",
        running: "Running",
        standby: "Standby (lazy start)",
        enable: "Enable Glide",
        disable: "Disable Glide",
        stop: "Emergency Stop",
        resume: "Resume",
        switchMode: "Toggle Guardian",
        doctorBtn: "Doctor",
        doctorChecking: "Checking Python / Pillow / DPI...",
        doctorOk: "Environment ready",
        doctorFail: "Environment setup required",
        firstTitle: "First-time setup: Choose default execution mode",
        firstHint: "Remembered across sessions; switch anytime from the menu. Double-Esc or TaskPill Stop always stops immediately.",
        firstAutoTitle: "Smooth Auto",
        firstAutoDesc: "Runs confirmation-free with visible virtual cursor glide & click ripple; stop anytime via Double-Esc.",
        firstConfirmTitle: "Two-Phase Confirm",
        firstConfirmDesc: "Shows a local-hardware Confirm card beside targets before destructive input, with trust window.",
        recentAudit: "Recent Actions",
        noAudit: "No desktop actions recorded yet",
        tooltipOn: "DSH-Glide active (click to disable) — screen canvas + desktop control",
        tooltipOff: "DSH-Glide off (click to enable screen observe, canvas annotate & desktop control)",
        tooltipStopped: "DSH-Glide is stopped — open menu to resume",
        tooltipPaused: "User takeover detected — DSH-Glide paused; open menu to resume",
        configNote: "Transparent click-through annotation canvas, virtual cursor & dual-mode safe computer use.",
        micIdle: "Live hands-free voice (click once to speak — pauses auto-dispatch to AI, click again to stop)",
        micRecording: "Listening live (pause to run, click to stop)",
        micTranscribing: "Transcribing speech...",
        micCopied: "Transcript copied to clipboard (press Ctrl+V)",
        micEmpty: "No speech detected",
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

    function micIcon(recording) {
      return React.createElement(
        "svg",
        {
          className: "dglide-icon",
          viewBox: "0 0 20 20",
          fill: "none",
          stroke: "currentColor",
          strokeWidth: "1.6",
          strokeLinecap: "round",
          strokeLinejoin: "round",
          "aria-hidden": "true",
        },
        recording
          ? React.createElement("rect", { x: "6", y: "6", width: "8", height: "8", rx: "2", fill: "currentColor", stroke: "none" })
          : React.createElement(
              React.Fragment,
              null,
              React.createElement("rect", { x: "7.5", y: "3", width: "5", height: "9", rx: "2.5" }),
              React.createElement("path", { d: "M4.5 9.8a5.5 5.5 0 0 0 11 0" }),
              React.createElement("path", { d: "M10 15.3V17.8" }),
            ),
      );
    }

    function insertTranscriptIntoComposer(inputActions, text, span) {
      if (!text) return false;
      if (inputActions && typeof inputActions.insertText === "function") {
        try {
          if (span && inputActions.insertText(text, span)) return true;
          var fresh = typeof inputActions.captureInsertion === "function" ? inputActions.captureInsertion() : span;
          if (fresh && inputActions.insertText(text, fresh)) return true;
        } catch (e) {}
      }
      if (inputActions && typeof inputActions.setDraft === "function") {
        try {
          var current = "";
          if (inputActions.state && typeof inputActions.state.getSnapshot === "function") {
            var snap = inputActions.state.getSnapshot();
            if (snap && typeof snap.draft === "string") current = snap.draft;
          }
          var sep = current && !/\s$/.test(current) ? " " : "";
          inputActions.setDraft(current + sep + text);
          return true;
        } catch (e) {}
      }
      return false;
    }

    function useGlideState(sessionId) {
      var pair = React.useState({
        phase: "loading",
        enabled: false,
        guardian: "auto",
        needsModeChoice: false,
        trustSeconds: 300,
        cursorSpeed: "fast",
        observeAfter: false,
        captions: true,
        voiceConfig: { engine: "auto", hasApiKey: false, apiKeyPreview: "", url: "", model: "", hfMirror: false },
        stopped: false,
        paused: false,
        lastReason: null,
        uiaStatus: "standby",
        companionRunning: false,
        audit: [],
        busy: false,
        error: null,
      });
      var view = pair[0];
      var setView = pair[1];
      var busyRef = React.useRef(false);

      var query = (typeof sessionId === "string" && sessionId !== ""
        ? "?sessionId=" + encodeURIComponent(sessionId) + "&"
        : "?") + "locale=" + (isChinese() ? "zh" : "en");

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
                  guardian: data && data.guardian === "confirm" ? "confirm" : "auto",
                  needsModeChoice: data && data.needsModeChoice === true,
                  trustSeconds: typeof (data && data.trustSeconds) === "number" ? data.trustSeconds : 0,
                  cursorSpeed: (data && typeof data.cursorSpeed === "string" && data.cursorSpeed) || "fast",
                  observeAfter: data && data.observeAfter === true,
                  captions: !data || data.captions !== false,
                  voiceConfig: (data && data.voiceConfig && typeof data.voiceConfig === "object")
                    ? data.voiceConfig
                    : prev.voiceConfig,
                  stopped: data && data.stopped === true,
                  paused: data && data.paused === true,
                  lastReason: (data && data.lastReason) || null,
                  uiaStatus: (data && typeof data.uiaStatus === "string" && data.uiaStatus) || "standby",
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
            body: JSON.stringify(Object.assign({ sessionId: sessionId, locale: isChinese() ? "zh" : "en" }, payload || {})),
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
      var inputActions = (props && (props.inputActions || (props.standardProps && props.standardProps.inputActions))) || null;
      var state = useGlideState(sessionId);
      var view = state.view;
      var openPair = React.useState(false);
      var open = openPair[0];
      var setOpen = openPair[1];
      var chooserPair = React.useState(false);
      var choosingMode = chooserPair[0];
      var setChoosingMode = chooserPair[1];
      var doctorPair = React.useState({ loading: false, report: null });
      var doctor = doctorPair[0];
      var setDoctor = doctorPair[1];
      var voicePair = React.useState({ phase: "idle", notice: null });
      var voice = voicePair[0];
      var setVoice = voicePair[1];
      var voiceDirectPair = React.useState(true);
      var voiceSendWithScreen = voiceDirectPair[0];
      var setVoiceSendWithScreen = voiceDirectPair[1];
      var voiceContinuousPair = React.useState(true);
      var voiceContinuousMode = voiceContinuousPair[0];
      var setVoiceContinuousMode = voiceContinuousPair[1];
      var voiceSteerPair = React.useState(false);
      var voiceSteerMode = voiceSteerPair[0];
      var setVoiceSteerMode = voiceSteerPair[1];
      var voiceCfgOpenPair = React.useState(false);
      var voiceCfgOpen = voiceCfgOpenPair[0];
      var setVoiceCfgOpen = voiceCfgOpenPair[1];
      var voiceDraftPair = React.useState({
        engine: "auto",
        apiKey: "",
        url: "",
        model: "",
        hfMirror: false,
        saving: false,
      });
      var voiceDraft = voiceDraftPair[0];
      var setVoiceDraft = voiceDraftPair[1];
      var voiceLockRef = React.useRef(false);
      var spanRef = React.useRef(null);
      var toastTimerRef = React.useRef(null);
      var wrapRef = React.useRef(null);

      var showNotice = React.useCallback(function (msg) {
        if (toastTimerRef.current) clearTimeout(toastTimerRef.current);
        setVoice(function (prev) {
          return Object.assign({}, prev, { notice: msg });
        });
        toastTimerRef.current = setTimeout(function () {
          setVoice(function (prev) {
            return Object.assign({}, prev, { notice: null });
          });
        }, 3200);
      }, []);

      React.useEffect(
        function () {
          if (voice.phase !== "recording" || !sessionId) return;
          var active = true;
          var poll = function () {
            if (!active) return;
            fetch(apiUrl(VOICE_STATUS_PATH) + "?sessionId=" + encodeURIComponent(sessionId), {
              credentials: "same-origin",
            })
              .then(function (res) {
                return res.ok ? res.json() : null;
              })
              .then(function (st) {
                if (!active || !st) return;
                if (st.recording === false) {
                  setVoice({ phase: "idle", notice: null });
                  return;
                }
                var liveLine =
                  (typeof st.assistant_text === "string" && st.assistant_text.trim()) ||
                  (typeof st.partial_text === "string" && st.partial_text.trim()) ||
                  (typeof st.error === "string" && st.error.trim()) ||
                  "";
                if (liveLine) {
                  setVoice(function (prev) {
                    return prev.phase === "recording" ? Object.assign({}, prev, { notice: liveLine }) : prev;
                  });
                }
              })
              .catch(function () {});
          };
          var timer = setInterval(poll, 420);
          return function () {
            active = false;
            clearInterval(timer);
          };
        },
        [voice.phase, sessionId],
      );

      React.useEffect(function () {
        return function () {
          if (toastTimerRef.current) clearTimeout(toastTimerRef.current);
        };
      }, []);

      var reportVoiceAudit = function (payload) {
        if (!sessionId) return;
        try {
          fetch(apiUrl(VOICE_AUDIT_PATH), {
            method: "POST",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(Object.assign({ sessionId: sessionId, locale: isChinese() ? "zh" : "en" }, payload || {})),
          }).catch(function () {});
        } catch (e) {}
      };

      var openVoiceSettings = function () {
        if (!voiceCfgOpen) {
          var vc = view.voiceConfig || {};
          setVoiceDraft({
            engine: vc.engine || "auto",
            apiKey: "",
            url: vc.url || "",
            model: vc.model || "",
            hfMirror: vc.hfMirror === true,
            saving: false,
          });
        }
        setVoiceCfgOpen(function (v) {
          return !v;
        });
      };

      var saveVoiceSettings = function (clearKey) {
        if (!sessionId || voiceDraft.saving) return;
        setVoiceDraft(function (prev) {
          return Object.assign({}, prev, { saving: true });
        });
        fetch(apiUrl(VOICE_CONFIG_PATH), {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            sessionId: sessionId,
            locale: isChinese() ? "zh" : "en",
            engine: voiceDraft.engine,
            apiKey: voiceDraft.apiKey,
            clearApiKey: clearKey === true,
            url: voiceDraft.url,
            model: voiceDraft.model,
            hfMirror: voiceDraft.hfMirror === true,
          }),
        })
          .then(function (res) {
            return res.json().then(function (data) {
              if (!res.ok || (data && data.ok === false)) {
                throw new Error((data && data.error) || "HTTP " + res.status);
              }
              return data;
            });
          })
          .then(function () {
            setVoiceDraft(function (prev) {
              return Object.assign({}, prev, { apiKey: "", saving: false });
            });
            state.reload();
            showNotice(copy().voiceSavedNotice);
          })
          .catch(function (err) {
            setVoiceDraft(function (prev) {
              return Object.assign({}, prev, { saving: false });
            });
            showNotice(String(err && err.message ? err.message : err));
          });
      };

      var triggerCaptionTest = function () {
        if (!sessionId) return;
        fetch(apiUrl(CAPTION_TEST_PATH), {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ sessionId: sessionId, locale: isChinese() ? "zh" : "en" }),
        })
          .then(function (res) {
            if (!res.ok) throw new Error("HTTP " + res.status);
            showNotice(copy().captionTestedNotice);
          })
          .catch(function (err) {
            showNotice(String(err && err.message ? err.message : err));
          });
      };

      var onVoiceClick = function () {
        if (!sessionId || voice.phase === "transcribing" || voiceLockRef.current) return;
        var tNow = copy();
        if (voice.phase === "idle") {
          voiceLockRef.current = true;
          try {
            spanRef.current =
              inputActions && typeof inputActions.captureInsertion === "function"
                ? inputActions.captureInsertion()
                : null;
          } catch (e) {
            spanRef.current = null;
          }
          if (voiceSendWithScreen && !view.enabled && !view.needsModeChoice) {
            state.mutate(TOGGLE_PATH, { enabled: true });
          }
          setVoice({ phase: "recording", notice: null });
          fetch(apiUrl(VOICE_START_PATH), {
            method: "POST",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              sessionId: sessionId,
              locale: isChinese() ? "zh" : "en",
              language: isChinese() ? "zh" : "en",
              captureScreen: voiceSendWithScreen === true,
              continuous: voiceSendWithScreen === true && voiceContinuousMode === true,
              preferSteer: voiceSteerMode === true,
            }),
          })
            .then(function (res) {
              return res.json().then(function (data) {
                if (!res.ok || (data && data.ok === false)) {
                  throw new Error((data && data.error) || "HTTP " + res.status);
                }
              });
            })
            .then(function () {
              voiceLockRef.current = false;
            })
            .catch(function (err) {
              voiceLockRef.current = false;
              setVoice({ phase: "idle", notice: null });
              showNotice(String(err && err.message ? err.message : err));
            });
          return;
        }
        voiceLockRef.current = true;
        setVoice({ phase: "transcribing", notice: tNow.micTranscribing });
        fetch(apiUrl(VOICE_STOP_PATH), {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            sessionId: sessionId,
            autoSend: voiceSendWithScreen === true,
            includeScreen: voiceSendWithScreen === true,
            mode: voiceSteerMode ? "steer" : "queue",
          }),
        })
          .then(function (res) {
            return res.json().then(function (data) {
              if (!res.ok || (data && data.ok === false)) {
                throw new Error((data && data.error) || "HTTP " + res.status);
              }
              return data;
            });
          })
          .then(function (data) {
            voiceLockRef.current = false;
            var transcript = data && typeof data.text === "string" ? data.text.trim() : "";
            var liveReply = data && typeof data.assistant_text === "string" ? data.assistant_text.trim() : "";
            setVoice({ phase: "idle", notice: null });
            if (data && data.sent === true) {
              spanRef.current = null;
              showNotice(tNow.micSent);
              return;
            }
            if (data && data.sendError) {
              spanRef.current = null;
              showNotice(String(data.sendError));
              return;
            }
            if (liveReply && !transcript) {
              spanRef.current = null;
              showNotice(tNow.micLiveReplied);
              return;
            }
            if (voiceSendWithScreen) {
              spanRef.current = null;
              showNotice(transcript ? tNow.micSent : tNow.micLiveEnded);
              return;
            }
            if (!transcript) {
              showNotice(tNow.micEmpty);
              return;
            }
            var capturedSpan = spanRef.current;
            var inserted = insertTranscriptIntoComposer(inputActions, transcript, capturedSpan);
            spanRef.current = null;
            if (!inserted) {
              reportVoiceAudit({
                event: "voice.insert.conflict",
                revision: capturedSpan && capturedSpan.draftRev !== undefined ? capturedSpan.draftRev : null,
                fallback: "clipboard",
                ok: false,
              });
              try {
                if (typeof navigator !== "undefined" && navigator.clipboard && navigator.clipboard.writeText) {
                  navigator.clipboard.writeText(transcript).catch(function () {});
                }
              } catch (e) {}
              showNotice(tNow.micCopied);
            }
          })
          .catch(function (err) {
            voiceLockRef.current = false;
            setVoice({ phase: "idle", notice: null });
            showNotice(String(err && err.message ? err.message : err));
          });
      };

      React.useEffect(
        function () {
          if (!open) return;
          var onDocClick = function (ev) {
            if (wrapRef.current && !wrapRef.current.contains(ev.target)) {
              setOpen(false);
              setChoosingMode(false);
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
        view.phase === "error" ? "warn" : view.stopped ? "stopped" : view.paused ? "warn" : view.enabled ? "on" : "off";
      var tip = view.stopped
        ? t.tooltipStopped
        : view.paused
          ? t.tooltipPaused
          : view.enabled
            ? t.tooltipOn
            : t.tooltipOff;

      var runDoctor = React.useCallback(function () {
        setDoctor({ loading: true, report: null });
        fetch(apiUrl(DOCTOR_PATH), { credentials: "same-origin" })
          .then(function (res) {
            return res.json();
          })
          .then(function (report) {
            setDoctor({ loading: false, report: report });
          })
          .catch(function (err) {
            setDoctor({
              loading: false,
              report: {
                ok: false,
                issues: [{ id: "doctor", message: String(err && err.message ? err.message : err) }],
              },
            });
          });
      }, []);

      var onChooseInitialMode = function (chosenMode) {
        setChoosingMode(false);
        setOpen(false);
        state.mutate(TOGGLE_PATH, { enabled: true, guardian: chosenMode, rememberGuardian: true });
      };

      var onToggle = function () {
        if (view.phase === "error") {
          state.reload();
          return;
        }
        if (!view.enabled && view.needsModeChoice) {
          setChoosingMode(true);
          setOpen(true);
          return;
        }
        state.mutate(TOGGLE_PATH, { enabled: !view.enabled });
      };

      var onSwitchGuardian = function () {
        var next = view.guardian === "confirm" ? "auto" : "confirm";
        state.mutate(TOGGLE_PATH, { enabled: view.enabled, guardian: next, rememberGuardian: true });
      };

      var doctorBox = doctor.loading
        ? React.createElement("div", { className: "dglide-doctor" }, t.doctorChecking)
        : doctor.report
          ? React.createElement(
              "div",
              { className: "dglide-doctor " + (doctor.report.ok ? "dglide-doctor--ok" : "dglide-doctor--err") },
              React.createElement(
                "strong",
                null,
                doctor.report.ok
                  ? t.doctorOk + (doctor.report.python ? " · Python " + doctor.report.python.version : "")
                  : t.doctorFail,
              ),
              !doctor.report.ok && Array.isArray(doctor.report.issues)
                ? doctor.report.issues.map(function (issue, idx) {
                    return React.createElement(
                      "div",
                      { key: String(idx), style: { marginTop: "4px" } },
                      React.createElement("div", null, issue.message),
                      issue.fix ? React.createElement("code", { className: "dglide-fix-cmd" }, issue.fix) : null,
                    );
                  })
                : null,
            )
          : null;

      var popover = open
        ? choosingMode
          ? React.createElement(
              "div",
              { className: "dglide-pop", role: "dialog", "aria-label": t.firstTitle },
              React.createElement("div", { className: "dglide-pop__head" }, React.createElement("span", null, t.firstTitle)),
              React.createElement("p", { className: "dglide-note", style: { marginTop: 0 } }, t.firstHint),
              React.createElement(
                "div",
                { className: "dglide-choice" },
                React.createElement(
                  "button",
                  {
                    type: "button",
                    className: "dglide-choice__btn",
                    disabled: view.busy,
                    onClick: function () {
                      onChooseInitialMode("auto");
                    },
                  },
                  React.createElement("span", { className: "dglide-choice__title" }, t.firstAutoTitle),
                  React.createElement("span", { className: "dglide-choice__desc" }, t.firstAutoDesc),
                ),
                React.createElement(
                  "button",
                  {
                    type: "button",
                    className: "dglide-choice__btn",
                    disabled: view.busy,
                    onClick: function () {
                      onChooseInitialMode("confirm");
                    },
                  },
                  React.createElement("span", { className: "dglide-choice__title" }, t.firstConfirmTitle),
                  React.createElement("span", { className: "dglide-choice__desc" }, t.firstConfirmDesc),
                ),
              ),
            )
          : React.createElement(
              "div",
              { className: "dglide-pop", role: "dialog", "aria-label": t.title },
            React.createElement(
              "div",
              { className: "dglide-pop__head" },
              React.createElement("span", null, t.pillLabel),
              React.createElement(
                "span",
                { className: "dglide-badge" },
                view.stopped ? t.stopped : view.paused ? t.paused : view.enabled ? t.on : t.off,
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
              React.createElement("span", null, t.cursorSpeed),
              React.createElement(
                "div",
                { className: "dglide-chips" },
                [
                  ["instant", t.speedInstant],
                  ["fast", t.speedFast],
                  ["normal", t.speedNormal],
                ].map(function (pair) {
                  var sp = pair[0];
                  var lbl = pair[1];
                  return React.createElement(
                    "button",
                    {
                      key: sp,
                      type: "button",
                      className: "dglide-chip",
                      "data-active": view.cursorSpeed === sp ? "1" : "0",
                      disabled: view.busy,
                      onClick: function () {
                        state.mutate(TOGGLE_PATH, { enabled: view.enabled, cursorSpeed: sp });
                      },
                    },
                    lbl,
                  );
                }),
              ),
            ),
            React.createElement(
              "div",
              { className: "dglide-row" },
              React.createElement("span", null, t.turboRow),
              React.createElement(
                "div",
                { className: "dglide-chips" },
                React.createElement(
                  "button",
                  {
                    type: "button",
                    className: "dglide-chip",
                    "data-active": view.captions ? "1" : "0",
                    disabled: view.busy,
                    onClick: function () {
                      state.mutate(TOGGLE_PATH, { enabled: view.enabled, captions: !view.captions });
                    },
                  },
                  t.liveCaptions,
                ),
                React.createElement(
                  "button",
                  {
                    type: "button",
                    className: "dglide-chip",
                    "data-active": view.observeAfter ? "1" : "0",
                    disabled: view.busy,
                    onClick: function () {
                      state.mutate(TOGGLE_PATH, { enabled: view.enabled, observeAfter: !view.observeAfter });
                    },
                  },
                  t.autoObserve,
                ),
                React.createElement(
                  "button",
                  {
                    type: "button",
                    className: "dglide-chip",
                    "data-active": voiceSendWithScreen ? "1" : "0",
                    disabled: voice.phase !== "idle",
                    onClick: function () {
                      setVoiceSendWithScreen(function (v) {
                        return !v;
                      });
                    },
                  },
                  t.voiceSendScreen,
                ),
                voiceSendWithScreen
                  ? React.createElement(
                      "button",
                      {
                        type: "button",
                        className: "dglide-chip",
                        "data-active": voiceContinuousMode ? "1" : "0",
                        disabled: voice.phase !== "idle",
                        onClick: function () {
                          setVoiceContinuousMode(function (v) {
                            return !v;
                          });
                        },
                      },
                      t.voiceContinuous,
                    )
                  : null,
                voiceSendWithScreen
                  ? React.createElement(
                      "button",
                      {
                        type: "button",
                        className: "dglide-chip",
                        "data-active": voiceSteerMode ? "1" : "0",
                        disabled: voice.phase !== "idle",
                        onClick: function () {
                          setVoiceSteerMode(function (v) {
                            return !v;
                          });
                        },
                      },
                      t.voiceSteer,
                    )
                  : null,
              ),
            ),
            React.createElement(
              "div",
              { className: "dglide-row" },
              React.createElement("span", null, t.companion),
              React.createElement(
                "span",
                null,
                view.companionRunning
                  ? t.running + (view.uiaStatus === "ok" ? " · UIA" : "")
                  : t.standby,
              ),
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
              view.stopped || view.paused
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
              React.createElement(
                "button",
                {
                  type: "button",
                  className: "dglide-btn",
                  disabled: doctor.loading,
                  onClick: runDoctor,
                },
                t.doctorBtn,
              ),
              React.createElement(
                "button",
                {
                  type: "button",
                  className: "dglide-btn",
                  onClick: openVoiceSettings,
                },
                t.voiceSettingsBtn,
              ),
            ),
            voiceCfgOpen
              ? React.createElement(
                  "div",
                  { className: "dglide-vcfg" },
                  React.createElement(
                    "label",
                    { className: "dglide-field" },
                    React.createElement("span", null, t.voiceEngineLabel),
                    React.createElement(
                      "select",
                      {
                        className: "dglide-select",
                        value: voiceDraft.engine,
                        onChange: function (e) {
                          var val = e.target.value;
                          setVoiceDraft(function (prev) {
                            return Object.assign({}, prev, { engine: val });
                          });
                        },
                      },
                      React.createElement("option", { value: "auto" }, t.voiceEngineAuto),
                      React.createElement("option", { value: "faster-whisper" }, t.voiceEngineWhisper),
                      React.createElement("option", { value: "dashscope-realtime" }, t.voiceEngineDashScope),
                      React.createElement("option", { value: "gemini-live" }, t.voiceEngineGemini),
                      React.createElement("option", { value: "http" }, t.voiceEngineHttp),
                    ),
                  ),
                  voiceDraft.engine !== "faster-whisper"
                    ? React.createElement(
                        "label",
                        { className: "dglide-field" },
                        React.createElement(
                          "span",
                          null,
                          t.voiceKeyLabel +
                            (view.voiceConfig && view.voiceConfig.hasApiKey
                              ? " (" + t.voiceKeySaved + view.voiceConfig.apiKeyPreview + ")"
                              : ""),
                        ),
                        React.createElement("input", {
                          className: "dglide-input",
                          type: "password",
                          value: voiceDraft.apiKey,
                          placeholder: t.voiceKeyPlaceholder,
                          onChange: function (e) {
                            var val = e.target.value;
                            setVoiceDraft(function (prev) {
                              return Object.assign({}, prev, { apiKey: val });
                            });
                          },
                        }),
                      )
                    : null,
                  voiceDraft.engine === "http"
                    ? React.createElement(
                        "label",
                        { className: "dglide-field" },
                        React.createElement("span", null, t.voiceUrlLabel),
                        React.createElement("input", {
                          className: "dglide-input",
                          type: "text",
                          value: voiceDraft.url,
                          placeholder: "https://api.openai.com/v1/audio/transcriptions",
                          onChange: function (e) {
                            var val = e.target.value;
                            setVoiceDraft(function (prev) {
                              return Object.assign({}, prev, { url: val });
                            });
                          },
                        }),
                      )
                    : null,
                  React.createElement(
                    "label",
                    { className: "dglide-field" },
                    React.createElement("span", null, t.voiceModelLabel),
                    React.createElement("input", {
                      className: "dglide-input",
                      type: "text",
                      value: voiceDraft.model,
                      placeholder:
                        voiceDraft.engine === "dashscope-realtime"
                          ? "paraformer-realtime-v2"
                          : voiceDraft.engine === "gemini-live"
                            ? "models/gemini-2.0-flash-exp"
                            : "base / tiny",
                      onChange: function (e) {
                        var val = e.target.value;
                        setVoiceDraft(function (prev) {
                          return Object.assign({}, prev, { model: val });
                        });
                      },
                    }),
                  ),
                  voiceDraft.engine === "auto" || voiceDraft.engine === "faster-whisper"
                    ? React.createElement(
                        "label",
                        { className: "dglide-check" },
                        React.createElement("input", {
                          type: "checkbox",
                          checked: voiceDraft.hfMirror === true,
                          onChange: function (e) {
                            var checked = e.target.checked;
                            setVoiceDraft(function (prev) {
                              return Object.assign({}, prev, { hfMirror: checked });
                            });
                          },
                        }),
                        React.createElement("span", null, t.voiceHfMirror),
                      )
                    : null,
                  React.createElement(
                    "div",
                    { className: "dglide-actions" },
                    React.createElement(
                      "button",
                      {
                        type: "button",
                        className: "dglide-btn dglide-btn--primary",
                        disabled: voiceDraft.saving,
                        onClick: function () {
                          saveVoiceSettings(false);
                        },
                      },
                      t.voiceSaveBtn,
                    ),
                    view.voiceConfig && view.voiceConfig.hasApiKey
                      ? React.createElement(
                          "button",
                          {
                            type: "button",
                            className: "dglide-btn",
                            disabled: voiceDraft.saving,
                            onClick: function () {
                              saveVoiceSettings(true);
                            },
                          },
                          t.voiceClearKeyBtn,
                        )
                      : null,
                    React.createElement(
                      "button",
                      {
                        type: "button",
                        className: "dglide-btn",
                        onClick: triggerCaptionTest,
                      },
                      t.captionTestBtn,
                    ),
                  ),
                )
              : null,
            doctorBox,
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
            className: "dglide-mic",
            "data-rec": voice.phase === "recording" ? "1" : "0",
            "data-busy": voice.phase === "transcribing" ? "1" : "0",
            disabled: !sessionId || voice.phase === "transcribing",
            "aria-pressed": voice.phase === "recording",
            "aria-label": voice.phase === "recording" ? t.micRecording : t.micIdle,
            title:
              voice.phase === "transcribing"
                ? t.micTranscribing
                : voice.phase === "recording"
                  ? t.micRecording
                  : t.micIdle,
            onClick: onVoiceClick,
          },
          micIcon(voice.phase === "recording"),
        ),
        React.createElement(
          "button",
          {
            type: "button",
            className: "dglide-caret",
            "aria-expanded": open,
            "aria-label": t.title,
            onClick: function () {
              setChoosingMode(false);
              setOpen(function (v) {
                return !v;
              });
            },
          },
          open ? "\u25B4" : "\u25BE",
        ),
        voice.notice ? React.createElement("div", { className: "dglide-toast", role: "status" }, voice.notice) : null,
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
                state.mutate(view.stopped || view.paused ? RESUME_PATH : STOP_PATH, {});
              },
            },
            view.stopped || view.paused ? t.resume : t.stop,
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
              inject: function (sessionId, standardProps) {
                return {
                  sessionId: sessionId,
                  inputActions: standardProps && standardProps.inputActions ? standardProps.inputActions : undefined,
                };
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
