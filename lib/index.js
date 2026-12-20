import { randomUUID } from 'node:crypto'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, join } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { CompanionBridge } from './companion-bridge.js'
import { parseDSL } from './dsl.js'

const defaultPrefsPath = () => join(homedir(), '.dsh', 'dsh-glide-prefs.json')

function loadPrefs(prefsPath) {
  if (!prefsPath) return {}
  try {
    const raw = JSON.parse(readFileSync(prefsPath, 'utf8'))
    return raw && typeof raw === 'object' ? raw : {}
  } catch {
    return {}
  }
}

function savePrefs(prefsPath, prefs) {
  if (!prefsPath) return
  try {
    mkdirSync(dirname(prefsPath), { recursive: true })
    writeFileSync(prefsPath, JSON.stringify(prefs, null, 2), 'utf8')
  } catch { /* Non-fatal if home dir is read-only. */ }
}

const name = 'dsh-glide'
const objectSchema = { type: 'object', additionalProperties: true }
const errorMessage = error => error instanceof Error ? error.message : String(error)

function object(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('expected a JSON object')
  return value
}

function sessionId(value) {
  if (typeof value !== 'string' || !value.trim()) throw new Error('sessionId is required')
  return value
}

// DSH hands a ToolRunContext whose Agent is `{ id }` (SessionId brand); older
// shapes carried the id on the agent or the run context itself.
function execSessionId(exec) {
  return exec?.agent?.id ?? exec?.agent?.sessionId ?? exec?.sessionId
}

function json(res, status, value) {
  res.statusCode = status
  res.setHeader('Content-Type', 'application/json; charset=utf-8')
  res.end(JSON.stringify(value))
}

async function readBody(req) {
  let size = 0
  const chunks = []
  for await (const chunk of req) {
    const buffer = Buffer.from(chunk)
    size += buffer.length
    if (size > 16384) throw new Error('request body exceeds 16 KiB')
    chunks.push(buffer)
  }
  return size ? object(JSON.parse(Buffer.concat(chunks).toString('utf8'))) : {}
}

function stripFrameData(obj) {
  if (!obj || typeof obj !== 'object') return obj
  const { data: _top, ...rest } = obj
  if (rest.frame && typeof rest.frame === 'object' && 'data' in rest.frame) {
    const { data: _nested, ...cleanFrame } = rest.frame
    rest.frame = cleanFrame
  }
  if (rest.observation && typeof rest.observation === 'object') {
    rest.observation = stripFrameData(rest.observation)
  }
  return rest
}

function render(_args, value) {
  const { attachment, ...rest } = value
  const summary = stripFrameData(rest)
  const content = [{ type: 'text', text: JSON.stringify(summary) }]
  if (attachment) content.push({ type: 'image', attachment })
  return content
}

function resolveModelRoute(ctx, id, exec) {
  try {
    const session = ctx.get?.('sessions')?.get?.(id)
    const headerConfig = session?.header?.config ?? session?.requestHeader?.()?.config
    if (headerConfig?.provider && headerConfig?.model) {
      return { provider: headerConfig.provider, model: headerConfig.model }
    }
  } catch {}
  try {
    const legacy = exec?.agent?.session?.requestHeader?.()?.config
    if (legacy?.provider && legacy?.model) {
      return { provider: legacy.provider, model: legacy.model }
    }
  } catch {}
  if (exec?.agent?.options?.provider && exec?.agent?.options?.model) {
    return { provider: exec.agent.options.provider, model: exec.agent.options.model }
  }
  try {
    const selected = ctx.get?.('agentDefaultModel')?.currentSelection?.()
    if (selected?.provider && selected?.model) {
      return { provider: selected.provider, model: selected.model }
    }
  } catch {}
  return null
}

const DEFAULT_MAX_DIMENSION = 1280
const DEFAULT_OBSERVE_FORMAT = 'jpeg'
const DEFAULT_OBSERVE_QUALITY = 82

async function attachScreenshot(ctx, id, exec, capture) {
  // DSH's native image blocks require a durable attachment and a vision route.
  const fallback = (noticeReason, detail) => ({
    ...capture,
    noticeReason,
    imageNotice: `${detail} Image bytes are available in the canonical result data field.`,
  })
  try {
    const attachments = ctx.get?.('attachments')
    if (!attachments) return fallback('missing-attachments-service', 'Host attachments service is unavailable.')
    const llm = ctx.get?.('llm')
    if (!llm) return fallback('missing-llm-service', 'Host llm service is unavailable.')
    const route = resolveModelRoute(ctx, id, exec)
    if (!route?.provider || !route?.model) {
      return fallback('unresolved-model-route', 'Could not resolve the active provider/model for this session.')
    }
    const info = await llm.resolveModelInfo(route.provider, route.model, exec.signal)
    if (!info?.inputModalities?.includes('image')) {
      return fallback(
        'model-lacks-image-input',
        `Active model ${route.provider}/${route.model} does not declare image input modality.`,
      )
    }
    exec.signal?.throwIfAborted()
    const [attachment] = await attachments.saveImages([{
      data: Buffer.from(capture.data, 'base64'), mediaType: `image/${capture.format}`,
    }])
    if (attachment) return { ...stripFrameData(capture), attachment }
    return fallback('attachment-save-failed', 'Host attachments service did not return an attachment handle.')
  } catch (error) {
    exec.signal?.throwIfAborted()
    return fallback('attachment-save-failed', `Failed to save image attachment: ${errorMessage(error)}.`)
  }
}

function registerTools(ctx, handlers) {
  const dsl = {
    type: 'object', required: ['commands'], additionalProperties: false,
    properties: { commands: { type: 'string', description: 'Newline or semicolon separated DSL commands.' } },
  }
  const definitions = [
    ['glide_observe', 'Capture the desktop or active window in physical pixels together with Windows UIA semantic elements (returns observation_id, window, elements with @obsN:eM ids, effective scale & source dimensions; defaults to JPEG quality 82, maxDimension 1280, uia=true, grid="auto" which overlays a subtle 100px ruler grid on low-UIA Electron/Chromium apps). Pass includeWindows: true to list all visible top-level windows for activate.', {
      type: 'object', additionalProperties: false, properties: {
        scope: { type: 'string', enum: ['desktop', 'active_window'], description: 'Capture scope (desktop or active_window; default desktop).' },
        region: { type: 'object', required: ['x', 'y', 'width', 'height'], additionalProperties: false,
          properties: Object.fromEntries(['x', 'y', 'width', 'height'].map(key => [key, { type: 'integer' }])) },
        scale: { type: 'number', description: 'Scale from 0.25 to 1.' },
        maxDimension: { oneOf: [{ type: 'integer', description: 'Cap longest output side in pixels (64-8192, default 1280; pass 0 or null to disable).' }, { type: 'null' }] },
        grid: { oneOf: [{ type: 'boolean' }, { type: 'integer', description: 'Positive grid spacing in pixels.' }, { type: 'string', enum: ['auto'] }] },
        format: { type: 'string', enum: ['png', 'jpeg'] },
        quality: { type: 'integer', description: 'JPEG quality from 1 to 100.' },
        uia: { type: 'boolean', description: 'Include Windows UIA interactive elements for semantic targeting (default true).' },
        elementLimit: { type: 'integer', description: 'Max UIA elements to return (1-200, default 80).' },
        includeWindows: { type: 'boolean', description: 'Include list of visible top-level desktop windows for activate.' },
      },
    }, handlers.observe],
    ['glide_annotate', 'Draw pixel-accurate overlays on the transparent click-through canvas. Prefer UIA element IDs from glide_observe (box @obsN:eM [#RRGGBB]; text @obsN:eM [#RRGGBB]: LABEL — automatically snaps to the exact element rect_px and places labels above/below without clipping), or explicit physical coordinates: box X,Y,W,H [#RRGGBB], text X,Y [#RRGGBB]: TEXT (top-left anchor, ~24px tall), clear, or wait MS. Never guess coordinates when glide_observe(scope="active_window") can provide exact UIA elements.', dsl, handlers.annotate],
    ['glide_control', 'Control the desktop in a single fast local pipeline (runs smoothly confirmation-free by default; interrupt anytime via Double-Esc or TaskPill Stop). MINIMIZE LLM TURNS: (1) Skip glide_observe(includeWindows) when you already know the app title/process — call glide_control(\'activate title="Notepad"\', { observeAfter: true }) directly, which activates AND returns both the settled screenshot AND UIA @obsN:eM elements in 1 turn; (2) Combine annotations (box/text/clear) and actions (focus/invoke/click/paste/hotkey/wait) in ONE glide_control batch instead of splitting into separate glide_annotate + glide_control turns; (3) For simple tasks without annotations, chain activate + focus/set_value + paste in 1 single turn. Prefer mouse-free Windows UIA commands whenever UIA elements exist (invoke @obsN:eM | invoke role=button name="Save"; focus @obsN:eM; set_value @obsN:eM value="text"); coordinate click/double_click/scroll automatically restore the user\'s hardware pointer afterward. Prefer paste "text" over type for Chinese/multi-line text. Commands: activate title/process/hwnd; box/text (@obsN:eM | X,Y,...); clear; invoke/focus/set_value; click/double_click/scroll/move/down/up; paste/type/hotkey/selection; wait MS.', {
      type: 'object', required: ['commands'], additionalProperties: false, properties: {
        commands: { type: 'string', description: 'Newline or semicolon separated DSL commands (may freely mix activate, box/text/clear annotations, UIA actions, clicks, paste, and waits in one fast batch).' },
        speed: { type: 'string', enum: ['instant', 'fast', 'normal', 'slow'], description: 'Default cursor glide speed for this batch (defaults to session cursorSpeed).' },
        expectedObservation: { type: 'string', description: 'Optional observation_id guard (e.g. "obs12") to reject stale scene batches.' },
        observeAfter: {
          oneOf: [
            { type: 'boolean', description: 'Capture settled post-action screen + UIA @obsN:eM elements via DisplayFrameFence and attach in the same turn.' },
            {
              type: 'object', additionalProperties: false, properties: {
                scope: { type: 'string', enum: ['desktop', 'active_window'] },
                uia: { type: 'boolean' },
                scale: { type: 'number' },
                maxDimension: { oneOf: [{ type: 'integer' }, { type: 'null' }] },
                grid: { oneOf: [{ type: 'boolean' }, { type: 'integer' }, { type: 'string', enum: ['auto'] }] },
                format: { type: 'string', enum: ['png', 'jpeg'] },
                quality: { type: 'integer' },
                timeoutMs: { type: 'integer' },
              },
            },
          ],
        },
      },
    }, handlers.control],
    ['glide_ask', 'Ask the user a brief clarifying question directly on the floating desktop subtitle card with 1-4 clickable option buttons (ideal when a spoken voice command is ambiguous so the user can click an option without switching back to DSH).', {
      type: 'object', required: ['question', 'options'], additionalProperties: false, properties: {
        question: { type: 'string', description: 'Short clarifying question shown on the desktop subtitle card.' },
        options: {
          type: 'array', minItems: 1, maxItems: 4,
          items: { type: 'string' },
          description: '1 to 4 concise clickable option labels (e.g. ["保存到桌面", "覆盖原文件", "取消"]).',
        },
        timeoutSeconds: { type: 'number', description: 'Seconds to wait for user click (default 45, max 180).' },
      },
    }, handlers.ask],
    ['glide_session', 'Read Glide session state and recent audit, run environment doctor, or stop desktop input. Enable and resume from the web client.', {
      type: 'object', additionalProperties: false, properties: { action: { type: 'string', enum: ['state', 'stop', 'doctor'] } },
    }, handlers.session],
  ]
  for (const [name, description, parameters, execute] of definitions) {
    ctx.effect(() => ctx.tools.register({ name, description, parameters, output: { schema: objectSchema, render }, execute }))
  }
}

function cleanCaptionText(raw) {
  if (typeof raw !== 'string') return ''
  const cleaned = raw
    .replace(/```[\s\S]*?```/g, ' [code] ')
    .replace(/`([^`]+)`/g, '$1')
    .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
    .replace(/[*_~#>]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
  return cleaned.length > 260 ? cleaned.slice(-260) : cleaned
}

function maskApiKey(key) {
  if (typeof key !== 'string' || !key.trim()) return ''
  const trimmed = key.trim()
  if (trimmed.length <= 8) return '****'
  return `${trimmed.slice(0, 4)}****${trimmed.slice(-4)}`
}

function normalizeVoicePrefs(raw) {
  const src = raw && typeof raw === 'object' ? raw : {}
  const validEngines = ['auto', 'faster-whisper', 'dashscope-realtime', 'gemini-live', 'http']
  return {
    engine: validEngines.includes(src.engine) ? src.engine : 'auto',
    apiKey: typeof src.apiKey === 'string' ? src.apiKey.trim() : '',
    url: typeof src.url === 'string' ? src.url.trim() : '',
    model: typeof src.model === 'string' ? src.model.trim() : '',
    hfMirror: src.hfMirror === true,
  }
}

function createHost(ctx, config) {
  const explicitGuardian = config.guardian !== undefined
  const prefsPath = config.prefsPath !== undefined ? config.prefsPath : defaultPrefsPath()
  const savedPrefs = loadPrefs(prefsPath)
  const voiceConfig = normalizeVoicePrefs(savedPrefs.voice)
  const {
    enabled = false,
    guardian = savedPrefs.guardian === 'confirm' || savedPrefs.guardian === 'auto' ? savedPrefs.guardian : 'auto',
    guardianTrustSeconds = 300,
    cursorSpeed = 'fast',
    observeAfter = false,
    captions = true,
    companion = {},
  } = config
  const validSpeeds = ['instant', 'fast', 'normal', 'slow']
  if (typeof enabled !== 'boolean' || !['confirm', 'auto'].includes(guardian)) throw new Error('invalid enabled or guardian configuration')
  if (!Number.isInteger(guardianTrustSeconds) || guardianTrustSeconds < 0 || guardianTrustSeconds > 3600) throw new Error('invalid guardianTrustSeconds configuration')
  if (!validSpeeds.includes(cursorSpeed)) throw new Error('invalid cursorSpeed configuration')
  if (typeof observeAfter !== 'boolean') throw new Error('invalid observeAfter configuration')
  let defaultGuardian = guardian
  let guardianChosen = explicitGuardian || savedPrefs.guardianChosen === true
  const bridge = new CompanionBridge(companion)
  const sessions = new Map()
  const sessionGuardians = new Map()
  const sessionTrustSeconds = new Map()
  const sessionSpeeds = new Map()
  const sessionObserveAfter = new Map()
  const sessionCaptions = new Map()
  const sessionLocales = new Map()
  const assistantCaptions = new Map()
  const voiceSubtitleSessions = new Set()
  const lastCaptureSha = new Map()
  const pendingVoiceCaptures = new Map()
  const recentVoicePrompts = new Map()
  const heldButtons = new Map()
  let stopped = false
  let stopEpoch = 0
  let paused = false
  let lastActiveSessionId = null
  let lastLocale = null
  let companionAuthority = { state: 'ready', generation: 0, lastReason: null, hooksActive: false, uiaStatus: 'unknown' }
  let disposed = false
  let active = null
  let transitions = Promise.resolve()
  const activeVoicePrompts = new Set()
  let stopWatcher = null
  let stopWatcherBusy = false
  let liveVoiceLoop = null
  let liveVoiceBusy = false
  let liveVoiceAck = 0
  let liveVoiceSessionTag = ''

  function cancelAgentTurns(extraSessionId = null, reason = 'stop') {
    const controller = ctx.get?.('sessionController')
    if (typeof controller?.cancel !== 'function') return
    const targets = new Set()
    if (active?.id) targets.add(active.id)
    if (extraSessionId) targets.add(extraSessionId)
    if (!targets.size && lastActiveSessionId) targets.add(lastActiveSessionId)
    for (const sid of targets) {
      try {
        const res = controller.cancel({ sessionId: sid })
        if (res && typeof res.then === 'function') {
          res.then(
            () => bridge.recordAudit({ path: '/stop', sessionId: sid, event: 'stop.cancel_turn', reason, ok: true }),
            err => bridge.recordAudit({ path: '/stop', sessionId: sid, event: 'stop.cancel_turn', reason, error: errorMessage(err), ok: false }),
          )
        } else {
          bridge.recordAudit({ path: '/stop', sessionId: sid, event: 'stop.cancel_turn', reason, ok: true })
        }
      } catch (err) {
        bridge.recordAudit({ path: '/stop', sessionId: sid, event: 'stop.cancel_turn', reason, error: errorMessage(err), ok: false })
      }
    }
  }

  function abortActiveVoicePrompts() {
    for (const ctrl of [...activeVoicePrompts]) {
      try { ctrl.abort(new Error('Glide stopped')) } catch {}
    }
    activeVoicePrompts.clear()
  }

  function stopLiveVoiceLoop() {
    if (liveVoiceLoop) {
      clearInterval(liveVoiceLoop)
      liveVoiceLoop = null
    }
    liveVoiceBusy = false
    liveVoiceAck = 0
    liveVoiceSessionTag = ''
  }

  function handleCompanionStopped(triggerSessionId = null, reason = null) {
    const firstStop = !stopped
    stopped = true
    stopEpoch += 1
    paused = false
    heldButtons.clear()
    voiceSubtitleSessions.clear()
    stopLiveVoiceLoop()
    abortActiveVoicePrompts()
    active?.controller.abort(new Error('Glide stopped'))
    if (firstStop) {
      const effectiveReason = reason ?? companionAuthority.lastReason ?? 'stop'
      cancelAgentTurns(triggerSessionId, effectiveReason)
    }
  }

  function stopStopWatcher() {
    if (stopWatcher) {
      clearInterval(stopWatcher)
      stopWatcher = null
    }
  }

  function ensureStopWatcher() {
    if (stopWatcher || disposed) return
    stopWatcher = setInterval(async () => {
      if (disposed || stopped || stopWatcherBusy || !bridge.state.running) return
      stopWatcherBusy = true
      try {
        const live = await bridge.request('/status', {}, { timeout: 1500, audit: false })
        if (live && live.ok) {
          const liveState = typeof live.state === 'string' ? live.state : 'ready'
          companionAuthority = {
            state: liveState,
            generation: typeof live.generation === 'number' ? live.generation : companionAuthority.generation,
            lastReason: live.last_reason ?? null,
            hooksActive: Boolean(live.hooks_active),
            uiaStatus: typeof live.uia_status === 'string' ? live.uia_status : 'unknown',
          }
          if (liveState === 'stopped') {
            handleCompanionStopped(active?.id ?? null, live.last_reason ?? 'double_esc')
          } else if (liveState === 'paused') {
            paused = true
          }
        }
      } catch {} finally {
        stopWatcherBusy = false
      }
    }, 250)
    stopWatcher.unref?.()
  }

  const isEnabled = id => sessions.get(id) ?? enabled
  const guardianFor = id => sessionGuardians.get(id) ?? defaultGuardian
  const trustSecondsFor = id => sessionTrustSeconds.get(id) ?? guardianTrustSeconds
  const speedFor = id => sessionSpeeds.get(id) ?? cursorSpeed
  const observeAfterFor = id => sessionObserveAfter.get(id) ?? observeAfter
  const captionsFor = id => sessionCaptions.get(id) ?? (captions !== false)
  const publicVoiceConfig = () => ({
    engine: voiceConfig.engine,
    hasApiKey: Boolean(voiceConfig.apiKey),
    apiKeyPreview: maskApiKey(voiceConfig.apiKey),
    url: voiceConfig.url,
    model: voiceConfig.model,
    hfMirror: voiceConfig.hfMirror,
  })
  const state = id => {
    const { running, pid, recentAudit } = bridge.state
    return {
      ok: true, sessionId: id, enabled: isEnabled(id), guardian: guardianFor(id),
      needsModeChoice: !guardianChosen,
      trustSeconds: trustSecondsFor(id), cursorSpeed: speedFor(id), observeAfter: observeAfterFor(id),
      captions: captionsFor(id),
      voiceConfig: publicVoiceConfig(),
      stopped, paused,
      companionState: running ? companionAuthority.state : 'standby',
      generation: companionAuthority.generation,
      lastReason: companionAuthority.lastReason,
      hooksActive: running ? companionAuthority.hooksActive : false,
      uiaStatus: running ? companionAuthority.uiaStatus : 'standby',
      running, pid,
      recentAudit: recentAudit.filter(entry => entry.sessionId === id),
    }
  }

  async function syncCompanionState(id) {
    if (!bridge.state.running) {
      paused = false
      companionAuthority = { state: 'standby', generation: companionAuthority.generation, lastReason: companionAuthority.lastReason, hooksActive: false, uiaStatus: 'standby' }
      return state(id)
    }
    const epochAtStart = stopEpoch
    try {
      const live = await bridge.request('/status', {}, { sessionId: id, timeout: 2500, audit: false })
      if (live && live.ok) {
        const liveState = typeof live.state === 'string' ? live.state : 'ready'
        if (stopEpoch !== epochAtStart && liveState !== 'stopped') {
          return state(id)
        }
        companionAuthority = {
          state: liveState,
          generation: typeof live.generation === 'number' ? live.generation : companionAuthority.generation,
          lastReason: live.last_reason ?? null,
          hooksActive: Boolean(live.hooks_active),
          uiaStatus: typeof live.uia_status === 'string' ? live.uia_status : 'unknown',
        }
        if (liveState === 'stopped') {
          handleCompanionStopped(id, live.last_reason ?? 'double_esc')
        } else if (liveState === 'paused') {
          paused = true
          if (stopEpoch === epochAtStart) stopped = false
        } else if (liveState === 'ready' || liveState === 'executing' || liveState === 'reviewing') {
          if (!stopped) paused = false
        }
      }
    } catch {}
    return state(id)
  }

  function assertAvailable(id) {
    if (disposed) throw new Error('Glide plugin is disposed')
    if (!isEnabled(id)) throw new Error('Glide is disabled for this session')
    if (stopped) {
      throw new Error('Glide was stopped by the user (Double-Esc / Stop button). Halt immediately — do NOT retry or use shell/PowerShell workarounds; wait for the user to resume.')
    }
    if (paused) throw new Error('Glide is paused after user takeover; resume from the client')
  }

  function transition(fn) {
    const next = transitions.then(() => {
      if (disposed) throw new Error('Glide plugin is disposed')
      return fn()
    })
    transitions = next.catch(() => {})
    return next
  }

  function rememberLocale(id, raw) {
    if (typeof raw !== 'string' || !raw.trim()) return
    const normalized = raw.trim().toLowerCase().startsWith('zh') ? 'zh' : 'en'
    sessionLocales.set(id, normalized)
    lastLocale = normalized
  }

  function localeFor(id) {
    return sessionLocales.get(id) ?? lastLocale
  }

  /** Drive the companion's task pill; a pill failure never fails the batch. */
  function pill(id, body) {
    if (!bridge.state.running) return Promise.resolve()
    const locale = localeFor(id)
    const payload = locale && body.locale === undefined ? { ...body, locale } : body
    return bridge.request('/pill', payload, { sessionId: id, timeout: 5000 }).catch(() => {})
  }

  /** Push live desktop subtitles (user speech or streaming AI reply); never throws. */
  function caption(id, body) {
    if (!bridge.state.running) return Promise.resolve()
    const locale = localeFor(id)
    const payload = locale && body.locale === undefined ? { ...body, locale } : body
    return bridge.request('/caption', payload, { sessionId: id, timeout: 3000, audit: false }).catch(() => {})
  }

  function clearAssistantCaptionBuffer(id) {
    const entry = assistantCaptions.get(id)
    if (entry?.timer) clearTimeout(entry.timer)
    assistantCaptions.delete(id)
  }

  function flushAssistantCaption(id, partial) {
    const entry = assistantCaptions.get(id)
    if (!entry) return
    if (entry.timer) {
      clearTimeout(entry.timer)
      entry.timer = null
    }
    const text = cleanCaptionText(entry.text)
    if (!text || disposed || stopped || !isEnabled(id) || !captionsFor(id)) return
    entry.lastSentAt = Date.now()
    void caption(id, {
      text,
      speaker: 'assistant',
      visible: true,
      partial,
      auto_hide_ms: partial ? 0 : 5500,
    })
  }

  function onAssistantStream(payload) {
    const sid = payload?.agent?.session?.id ?? payload?.agent?.id
    const frame = payload?.frame
    // Voice-turn gated: only project AI streaming replies onto the desktop
    // CaptionBar when the turn was initiated by voice (never interrupt typed chat).
    if (!sid || !frame || disposed || stopped || !captionsFor(sid) || !voiceSubtitleSessions.has(sid)) return
    if (frame.type === 'start') {
      clearAssistantCaptionBuffer(sid)
      assistantCaptions.set(sid, { text: '', timer: null, lastSentAt: 0 })
      return
    }
    if (frame.type === 'chunk') {
      const chunk = frame.chunk
      if (chunk?.type !== 'text-delta' || typeof chunk.text !== 'string' || !chunk.text) return
      let entry = assistantCaptions.get(sid)
      if (!entry) {
        entry = { text: '', timer: null, lastSentAt: 0 }
        assistantCaptions.set(sid, entry)
      }
      entry.text = (entry.text + chunk.text).slice(-900)
      if (!bridge.state.running) return
      const elapsed = Date.now() - entry.lastSentAt
      if (elapsed >= 85) {
        flushAssistantCaption(sid, true)
      } else if (!entry.timer) {
        entry.timer = setTimeout(() => flushAssistantCaption(sid, true), 85 - elapsed)
        entry.timer.unref?.()
      }
      return
    }
    if (frame.type === 'end') {
      const entry = assistantCaptions.get(sid)
      const hadText = Boolean(entry && cleanCaptionText(entry.text))
      if (bridge.state.running && hadText) flushAssistantCaption(sid, false)
      clearAssistantCaptionBuffer(sid)
      // Keep voice subtitle mode armed across tool-call-only steps until the
      // model actually finishes delivering a text answer to the user.
      if (hadText) voiceSubtitleSessions.delete(sid)
    }
  }

  async function stop(id) {
    handleCompanionStopped(id, 'stop')
    if (bridge.state.running || active?.starting) await bridge.request('/stop', {}, { sessionId: id, timeout: 10000 })
    heldButtons.clear()
    return syncCompanionState(id)
  }

  async function resume(id) {
    // Never let an old batch continue after a resume.
    if (active && !stopped && !paused) throw new Error('cannot resume while a Glide command batch is running')
    await active?.done
    if (bridge.state.running) await bridge.request('/resume', {}, { sessionId: id, timeout: 10000 })
    stopped = false
    paused = false
    return syncCompanionState(id)
  }

  async function toggle(id, value, nextGuardian, nextTrustSeconds, nextSpeed, nextObserveAfter, rememberGuardian = false, nextCaptions = undefined) {
    if (value !== undefined && typeof value !== 'boolean') throw new Error('enabled must be a boolean')
    if (nextGuardian !== undefined && !['confirm', 'auto'].includes(nextGuardian)) {
      throw new Error('guardian must be confirm or auto')
    }
    if (nextTrustSeconds !== undefined && (!Number.isInteger(nextTrustSeconds) || nextTrustSeconds < 0 || nextTrustSeconds > 3600)) {
      throw new Error('trustSeconds must be an integer between 0 and 3600')
    }
    if (nextSpeed !== undefined && !validSpeeds.includes(nextSpeed)) {
      throw new Error('cursorSpeed must be instant, fast, normal, or slow')
    }
    if (nextObserveAfter !== undefined && typeof nextObserveAfter !== 'boolean') {
      throw new Error('observeAfter must be a boolean')
    }
    if (nextCaptions !== undefined && typeof nextCaptions !== 'boolean') {
      throw new Error('captions must be a boolean')
    }
    if (typeof rememberGuardian !== 'boolean') {
      throw new Error('rememberGuardian must be a boolean')
    }
    const wasEnabled = isEnabled(id)
    const hasSettingUpdate =
      nextGuardian !== undefined ||
      nextTrustSeconds !== undefined ||
      nextSpeed !== undefined ||
      nextObserveAfter !== undefined ||
      nextCaptions !== undefined
    const next = value ?? (hasSettingUpdate ? wasEnabled : !wasEnabled)
    sessions.set(id, next)
    if (nextGuardian !== undefined) {
      sessionGuardians.set(id, nextGuardian)
      if (rememberGuardian) {
        defaultGuardian = nextGuardian
        guardianChosen = true
        savePrefs(prefsPath, { ...loadPrefs(prefsPath), guardian: nextGuardian, guardianChosen: true })
      }
    }
    if (nextTrustSeconds !== undefined) sessionTrustSeconds.set(id, nextTrustSeconds)
    if (nextSpeed !== undefined) sessionSpeeds.set(id, nextSpeed)
    if (nextObserveAfter !== undefined) sessionObserveAfter.set(id, nextObserveAfter)
    if (nextCaptions !== undefined) {
      sessionCaptions.set(id, nextCaptions)
      if (!nextCaptions) {
        clearAssistantCaptionBuffer(id)
        await caption(id, { visible: false })
      }
    }
    if (bridge.state.running && ((wasEnabled && !next) || nextTrustSeconds === 0 || nextGuardian === 'confirm')) {
      await bridge.request('/trust/clear', { session: id }, { sessionId: id, timeout: 5000 }).catch(() => {})
    }
    if (wasEnabled && !next) {
      if (active?.id === id || [...heldButtons.values()].includes(id)) await stop(id)
      // Turning Glide off means "release my desktop": shut the helper down
      // instead of leaving its process and topmost task pill running.
      const shared = active !== null || [...sessions].some(([other, on]) => other !== id && on)
      if (!shared) {
        stopStopWatcher()
        await bridge.release()
      }
    }
    return state(id)
  }

  function buildObserveOptions(id, raw) {
    if (!raw) return false
    const opts = raw === true ? {} : object(raw)
    const payload = {
      format: opts.format ?? DEFAULT_OBSERVE_FORMAT,
      quality: opts.quality ?? DEFAULT_OBSERVE_QUALITY,
      uia: opts.uia !== false,
      scope: opts.scope ?? 'active_window',
    }
    if (opts.scale !== undefined) payload.scale = opts.scale
    if (opts.grid !== undefined) payload.grid = opts.grid
    if (opts.maxDimension === undefined) {
      payload.max_dimension = DEFAULT_MAX_DIMENSION
    } else if (opts.maxDimension !== null && opts.maxDimension !== 0) {
      payload.max_dimension = opts.maxDimension
    }
    if (opts.timeoutMs !== undefined) payload.timeout_ms = opts.timeoutMs
    const prevSha = lastCaptureSha.get(id)
    if (prevSha) payload.previous_sha256 = prevSha
    return payload
  }

  function serializeForCompanionBatch(commands) {
    return commands.map(command => {
      if (command.kind === 'action' || command.kind === 'element_action' || command.kind === 'window_action') {
        return { kind: command.kind, method: command.method, arguments: command.arguments }
      }
      if (command.kind === 'wait') return { kind: 'wait', ms: command.ms }
      if (command.kind === 'clear') return { kind: 'clear' }
      const { kind: annKind, ...annArgs } = command.arguments
      return { kind: annKind, ...annArgs }
    })
  }

  async function batch(id, source, kind, signal, options = {}, exec = {}) {
    assertAvailable(id)
    const commands = parseDSL(source)
    const isControlCmd = c => c.kind === 'action' || c.kind === 'element_action' || c.kind === 'window_action'
    // glide_annotate stays strictly read-only (no input/window actions);
    // glide_control may freely mix annotations + control commands in one fast batch.
    if (kind === 'annotate' && commands.some(command => command.kind !== 'wait' && isControlCmd(command))) {
      throw new Error('command is not permitted in glide_annotate')
    }
    if (options.speed !== undefined && !validSpeeds.includes(options.speed)) {
      throw new Error('speed must be instant, fast, normal, or slow')
    }
    if (options.expectedObservation !== undefined && (typeof options.expectedObservation !== 'string' || !options.expectedObservation.trim())) {
      throw new Error('expectedObservation must be a non-empty string')
    }
    if (active) throw new Error('another Glide command batch is running')
    const controller = new AbortController()
    let finish
    const current = { id, controller, starting: false, done: new Promise(resolve => { finish = resolve }) }
    active = current
    const abort = () => {
      controller.abort(signal.reason)
      void transition(() => stop(id)).catch(() => {})
    }
    signal?.addEventListener('abort', abort, { once: true })
    let completed = 0
    try {
      const hasNonWait = commands.some(command => command.kind !== 'wait')
      const resolvedObserve = kind === 'control'
        ? buildObserveOptions(id, options.observeAfter !== undefined ? options.observeAfter : observeAfterFor(id))
        : false

      if (hasNonWait) {
        lastActiveSessionId = id
        current.starting = true
        await bridge.start()
        ensureStopWatcher()
        await syncCompanionState(id)
        assertAvailable(id)
        await pill(id, { text: 'Working', visible: true, auto_hide: false })
      }

      if (kind === 'control' && hasNonWait) {
        // Fast single-HTTP local pipeline in the companion (Skydive DesktopCommandRunner style).
        signal?.throwIfAborted()
        controller.signal.throwIfAborted()
        assertAvailable(id)
        const waitTotalMs = commands.reduce((sum, cmd) => sum + (cmd.kind === 'wait' ? cmd.ms : 0), 0)
        const timeout = Math.min(300000, Math.max(120000, waitTotalMs + 35000))
        const result = await bridge.request('/batch', {
          command_id: randomUUID(),
          commands: serializeForCompanionBatch(commands),
          guardian: guardianFor(id),
          session: id,
          trust_seconds: trustSecondsFor(id),
          cursor_speed: options.speed ?? speedFor(id),
          observe_after: resolvedObserve,
          deadline_ms: timeout,
          ...(options.expectedObservation ? { expected_observation: options.expectedObservation.trim() } : {}),
        }, { sessionId: id, signal: controller.signal, timeout })
        completed = typeof result.completed === 'number' ? result.completed : (result.ok ? commands.length : 0)
        if (!result.ok) {
          if (result.decision === 'stopped') {
            handleCompanionStopped(id, result.reason ?? 'double_esc')
          } else if (result.decision === 'paused') {
            paused = true
            heldButtons.clear()
          } else if (!stopped && [...heldButtons.values()].includes(id)) {
            await stop(id)
          }
          return { ...result, completed, total: commands.length }
        }
        // Track held buttons across the completed batch for safe disable-time release.
        for (const command of commands.slice(0, completed)) {
          if (command.method === 'down' && !heldButtons.has(command.arguments.button)) heldButtons.set(command.arguments.button, id)
          if (command.method === 'up') heldButtons.delete(command.arguments.button)
        }
        signal?.throwIfAborted()
        controller.signal.throwIfAborted()
        if (result.observation) {
          if (result.observation.sha256) lastCaptureSha.set(id, result.observation.sha256)
          const enriched = await attachScreenshot(ctx, id, exec, result.observation)
          const { attachment, imageNotice, noticeReason, ...rawObsMeta } = enriched
          const obsMeta = stripFrameData(rawObsMeta)
          return {
            ok: true,
            completed,
            total: commands.length,
            observation: obsMeta,
            ...(attachment ? { attachment } : {}),
            ...(imageNotice ? { imageNotice, noticeReason } : {}),
          }
        }
        return { ok: true, completed, total: commands.length }
      }

      for (const command of commands) {
        signal?.throwIfAborted()
        controller.signal.throwIfAborted()
        assertAvailable(id)
        if (command.kind === 'wait') {
          await delay(command.ms, undefined, { signal: controller.signal })
        } else {
          current.starting = true
          await bridge.start()
          controller.signal.throwIfAborted()
          assertAvailable(id)
          const path = command.kind === 'clear' ? '/annotate/clear' : '/annotate'
          const result = await bridge.request(path, command.arguments ?? {}, { sessionId: id })
          if (!result.ok) {
            if (result.decision === 'stopped') {
              handleCompanionStopped(id, 'double_esc')
            }
            return { ...result, completed, total: commands.length }
          }
          controller.signal.throwIfAborted()
        }
        completed++
      }
      signal?.throwIfAborted()
      controller.signal.throwIfAborted()
      return { ok: true, completed, total: commands.length }
    } catch (error) {
      const msg = errorMessage(error).toLowerCase()
      const timedOutOrAborted = error?.name === 'TimeoutError' || error?.name === 'AbortError' || msg.includes('timeout') || msg.includes('abort')
      if (!stopped && !disposed && (timedOutOrAborted || [...heldButtons.values()].includes(id))) {
        await stop(id).catch(() => {})
      }
      signal?.throwIfAborted()
      return { ok: false, error: errorMessage(error), completed, total: commands.length }
    } finally {
      signal?.removeEventListener('abort', abort)
      active = null
      // A finished task takes its pill with it. When emergency-stopped, preserve
      // the companion's "Stopped · Double-Esc" banner rather than overwriting it.
      if (!stopped) {
        await pill(id, { text: 'Ready', visible: false, auto_hide: true })
      }
      finish()
    }
  }

  function tool(fn) {
    return async (args, exec = {}) => {
      try {
        exec.signal?.throwIfAborted()
        const id = sessionId(execSessionId(exec))
        return await fn(id, object(args), exec)
      } catch (error) {
        exec.signal?.throwIfAborted()
        return { ok: false, error: errorMessage(error) }
      }
    }
  }

  const handlers = {
    observe: tool(async (id, args, exec) => {
      assertAvailable(id)
      lastActiveSessionId = id
      await bridge.start()
      ensureStopWatcher()
      await syncCompanionState(id)
      assertAvailable(id)
      const { maxDimension, elementLimit, includeWindows, ...rest } = args
      const payload = { ...rest }
      if (payload.format === undefined) {
        payload.format = DEFAULT_OBSERVE_FORMAT
        if (payload.quality === undefined) payload.quality = DEFAULT_OBSERVE_QUALITY
      }
      if (maxDimension === undefined) {
        payload.max_dimension = DEFAULT_MAX_DIMENSION
      } else if (maxDimension !== null && maxDimension !== 0) {
        payload.max_dimension = maxDimension
      }
      if (elementLimit !== undefined) payload.element_limit = elementLimit
      if (includeWindows === true) payload.include_windows = true
      if (payload.uia === undefined) payload.uia = true
      if (payload.scope === undefined) payload.scope = 'desktop'
      if (payload.grid === undefined) payload.grid = 'auto'
      const capture = await bridge.request('/observe', payload, { sessionId: id, signal: exec.signal })
      assertAvailable(id)
      if (capture?.sha256) lastCaptureSha.set(id, capture.sha256)
      return attachScreenshot(ctx, id, exec, capture)
    }),
    annotate: tool((id, args, exec) => batch(id, args.commands, 'annotate', exec.signal, {}, exec)),
    control: tool((id, args, exec) => batch(id, args.commands, 'control', exec.signal, {
      speed: args.speed,
      observeAfter: args.observeAfter,
      expectedObservation: args.expectedObservation,
    }, exec)),
    ask: tool(async (id, args, exec) => {
      assertAvailable(id)
      const question = typeof args.question === 'string' ? args.question.trim() : ''
      if (!question) throw new Error('question must be a non-empty string')
      if (!Array.isArray(args.options) || args.options.length < 1 || args.options.length > 4 ||
          args.options.some(opt => typeof opt !== 'string' || !opt.trim())) {
        throw new Error('options must be an array of 1 to 4 non-empty strings')
      }
      const timeout = args.timeoutSeconds !== undefined ? Number(args.timeoutSeconds) : 45
      if (!Number.isFinite(timeout) || timeout < 1 || timeout > 180) {
        throw new Error('timeoutSeconds must be between 1 and 180')
      }
      lastActiveSessionId = id
      await bridge.start()
      ensureStopWatcher()
      await syncCompanionState(id)
      assertAvailable(id)
      const locale = localeFor(id)
      if (locale) await pill(id, { locale })
      const res = await bridge.request('/ask', {
        question,
        options: args.options.map(opt => opt.trim()),
        timeout,
      }, { sessionId: id, signal: exec.signal, timeout: Math.ceil((timeout + 10) * 1000) })
      if (res?.ok && captionsFor(id)) voiceSubtitleSessions.add(id)
      return res
    }),
    session: tool((id, args) => {
      if (args.action === 'stop') {
        if (!isEnabled(id)) throw new Error('Glide is disabled for this session')
        return stop(id)
      }
      if (args.action === 'doctor') return bridge.doctor()
      if (args.action === undefined || args.action === 'state') return syncCompanionState(id)
      throw new Error('session action must be state, stop, or doctor')
    }),
  }

  async function syncVoiceConfig(id) {
    if (!bridge.state.running) return
    await bridge.request('/voice/config', {
      engine: voiceConfig.engine,
      api_key: voiceConfig.apiKey,
      url: voiceConfig.url,
      model: voiceConfig.model,
      hf_endpoint: voiceConfig.hfMirror ? 'https://hf-mirror.com' : '',
    }, { sessionId: id, timeout: 5000, audit: false }).catch(() => {})
  }

  async function setVoiceConfig(id, body) {
    const validEngines = ['auto', 'faster-whisper', 'dashscope-realtime', 'gemini-live', 'http']
    if (body.engine !== undefined && !validEngines.includes(body.engine)) {
      throw new Error(`engine must be one of ${validEngines.join(', ')}`)
    }
    if (body.engine !== undefined) voiceConfig.engine = body.engine
    if (typeof body.apiKey === 'string') {
      // Empty string keeps existing key unless clearApiKey is explicitly set.
      if (body.clearApiKey === true) voiceConfig.apiKey = ''
      else if (body.apiKey.trim()) voiceConfig.apiKey = body.apiKey.trim()
    } else if (body.clearApiKey === true) {
      voiceConfig.apiKey = ''
    }
    if (typeof body.url === 'string') {
      const candidate = body.url.trim()
      if (candidate) {
        let parsed
        try { parsed = new URL(candidate) } catch { throw new Error('url must be a valid https:// or loopback http:// URL') }
        const host = parsed.hostname.toLowerCase()
        const isLoopback = host === '127.0.0.1' || host === 'localhost' || host === '[::1]' || host === '::1'
        if (!(parsed.protocol === 'https:' || (parsed.protocol === 'http:' && isLoopback))) {
          throw new Error('url must use https:// (or http://127.0.0.1 / localhost)')
        }
      }
      voiceConfig.url = candidate
    }
    if (typeof body.model === 'string') voiceConfig.model = body.model.trim()
    if (typeof body.hfMirror === 'boolean') voiceConfig.hfMirror = body.hfMirror
    savePrefs(prefsPath, { ...loadPrefs(prefsPath), voice: { ...voiceConfig } })
    await syncVoiceConfig(id)
    bridge.recordAudit({ path: '/dsh-glide/voice/config', sessionId: id, event: 'voice.config', engine: voiceConfig.engine, ok: true })
    return { ok: true, voiceConfig: publicVoiceConfig() }
  }

  async function testCaption(id) {
    await bridge.start()
    ensureStopWatcher()
    const isZh = (localeFor(id) ?? 'zh') === 'zh'
    const text = isZh
      ? 'DSH-Glide 实时字幕条就绪 ✓（开语音说话后，AI 回答与追问选项会显示在这里）'
      : 'DSH-Glide live subtitle bar ready ✓ (Voice replies & options appear here)'
    await caption(id, { text, speaker: 'assistant', visible: true, partial: false, auto_hide_ms: 4000 })
    return { ok: true }
  }

  async function dispatchVoicePrompt(id, trimmed, { includeScreen = false, mode = 'queue', requestId, prewarm = null, expectedEpoch = stopEpoch } = {}) {
    const promptController = new AbortController()
    activeVoicePrompts.add(promptController)
    const isStaleOrStopped = () =>
      stopped || paused || disposed || promptController.signal.aborted || stopEpoch !== expectedEpoch
    const rid = requestId ? requestId.trim() : randomUUID()
    try {
      await syncCompanionState(id)
      if (isStaleOrStopped()) {
        bridge.recordAudit({ path: '/dsh-glide/voice/stop', sessionId: id, event: 'voice.error', errorCode: 'guardian_denied', ok: false })
        return { sent: false, errorCode: 'guardian_denied', error: 'Glide is stopped' }
      }
      const now = Date.now()
      const prev = recentVoicePrompts.get(id)
      // T2: 1.5s idempotent debounce — rapid duplicate sends reuse the prior requestId.
      if (prev && now - prev.at < 1500 && (prev.text === trimmed || (requestId && prev.requestId === requestId))) {
        bridge.recordAudit({
          path: '/dsh-glide/voice/stop', sessionId: id, event: 'voice.prompt.deduped',
          mode: prev.mode, requestId: prev.requestId, ok: true,
        })
        return { sent: true, deduped: true, requestId: prev.requestId, mode: prev.mode, attachedScreen: prev.attachedScreen }
      }
      const controller = ctx.get?.('sessionController')
      if (typeof controller?.prompt === 'function') {
        const content = [{ type: 'text', text: trimmed }]
        let attachedScreen = false
        if (includeScreen) {
          const validPrewarm = prewarm && prewarm.epoch === expectedEpoch ? prewarm.promise : null
          const snap = (await validPrewarm) || await bridge.request('/capture', {
            format: DEFAULT_OBSERVE_FORMAT,
            quality: DEFAULT_OBSERVE_QUALITY,
            max_dimension: DEFAULT_MAX_DIMENSION,
          }, { sessionId: id, signal: promptController.signal, timeout: 8000 }).catch(() => null)
          if (isStaleOrStopped()) {
            bridge.recordAudit({ path: '/dsh-glide/voice/stop', sessionId: id, event: 'voice.error', mode, requestId: rid, errorCode: 'guardian_denied', ok: false })
            return { sent: false, requestId: rid, mode, errorCode: 'guardian_denied', error: 'Glide is stopped' }
          }
          if (snap?.ok && typeof snap.data === 'string' && snap.data) {
            if (snap.sha256) lastCaptureSha.set(id, snap.sha256)
            const isPng = snap.format === 'png'
            content.push({
              type: 'image',
              mediaType: isPng ? 'image/png' : 'image/jpeg',
              data: snap.data,
              name: isPng ? 'glide-screen.png' : 'glide-screen.jpg',
            })
            attachedScreen = true
          }
        }
        if (isStaleOrStopped()) {
          bridge.recordAudit({ path: '/dsh-glide/voice/stop', sessionId: id, event: 'voice.error', mode, requestId: rid, errorCode: 'guardian_denied', ok: false })
          return { sent: false, requestId: rid, mode, errorCode: 'guardian_denied', error: 'Glide is stopped' }
        }
        let sent
        try {
          // DSH SessionController.prompt(request, signal) requires an AbortSignal
          // as the second argument (its first line calls signal.throwIfAborted()).
          sent = await controller.prompt({
            requestId: rid,
            sessionId: id,
            mode,
            content,
          }, promptController.signal)
        } catch (promptErr) {
          // If the active model rejects inline images, retry text-only so the
          // user's spoken instruction still executes instead of dropping to clipboard.
          if (attachedScreen && !isStaleOrStopped()) {
            attachedScreen = false
            sent = await controller.prompt({
              requestId: rid,
              sessionId: id,
              mode,
              content: [{ type: 'text', text: trimmed }],
            }, promptController.signal)
          } else {
            throw promptErr
          }
        }
        const accepted = Boolean(sent?.accepted ?? true)
        if (accepted && captionsFor(id) && !isStaleOrStopped()) voiceSubtitleSessions.add(id)
        recentVoicePrompts.set(id, { text: trimmed, requestId: rid, mode, attachedScreen, at: now })
        bridge.recordAudit({
          path: '/dsh-glide/voice/stop', sessionId: id, event: 'voice.prompt',
          mode, requestId: rid, attachedScreen, ok: accepted,
        })
        return { sent: accepted, requestId: rid, mode, attachedScreen }
      }
      bridge.recordAudit({
        path: '/dsh-glide/voice/stop', sessionId: id, event: 'voice.error',
        errorCode: 'prompt_failed', ok: false,
      })
      return { sent: false, errorCode: 'prompt_failed', sendError: 'sessionController.prompt is unavailable' }
    } catch (error) {
      const errorCode = classifyVoiceError(error)
      bridge.recordAudit({
        path: '/dsh-glide/voice/stop', sessionId: id, event: 'voice.error',
        mode, requestId: rid, errorCode, ok: false,
      })
      return { sent: false, requestId: rid, mode, errorCode, sendError: errorMessage(error) }
    } finally {
      activeVoicePrompts.delete(promptController)
    }
  }

  function startLiveVoiceLoop(id, { includeScreen = true, preferSteer = false } = {}) {
    stopLiveVoiceLoop()
    liveVoiceSessionTag = randomUUID().slice(0, 8)
    const sessionTag = liveVoiceSessionTag
    const loopEpoch = stopEpoch
    liveVoiceLoop = setInterval(async () => {
      if (liveVoiceBusy || disposed || stopped || stopEpoch !== loopEpoch || !bridge.state.running) return
      liveVoiceBusy = true
      try {
        const st = await bridge.request('/voice/status', liveVoiceAck ? { ack_seq: liveVoiceAck } : {}, {
          sessionId: id, timeout: 3000, audit: false,
        })
        if (!st || !st.recording || stopEpoch !== loopEpoch) {
          stopLiveVoiceLoop()
          return
        }
        const utterances = Array.isArray(st.utterances) ? st.utterances : []
        for (const item of utterances) {
          if (stopped || disposed || stopEpoch !== loopEpoch) break
          const seq = typeof item?.seq === 'number' ? item.seq : 0
          if (seq <= liveVoiceAck) continue
          liveVoiceAck = seq
          const text = typeof item?.text === 'string' ? item.text.trim() : ''
          if (!text) continue
          const mode = (preferSteer || active !== null) ? 'steer' : 'queue'
          const requestId = `glide-voice-${sessionTag}-${seq}`
          await dispatchVoicePrompt(id, text, { includeScreen, mode, requestId, expectedEpoch: loopEpoch })
        }
      } catch {} finally {
        liveVoiceBusy = false
      }
    }, 250)
    liveVoiceLoop.unref?.()
  }

  async function voiceStart(id, language, { captureScreen = false, continuous = false, preferSteer = false } = {}) {
    if (language !== undefined && (typeof language !== 'string' || !language.trim())) {
      throw new Error('language must be a non-empty string')
    }
    await bridge.start()
    lastActiveSessionId = id
    ensureStopWatcher()
    await syncVoiceConfig(id)
    const locale = localeFor(id)
    if (locale) await pill(id, { locale })
    const startEpoch = stopEpoch
    const startPayload = {
      ...(language ? { language: language.trim() } : {}),
      ...(continuous ? { continuous: true } : {}),
    }
    const started = await bridge.request('/voice/start', startPayload, { sessionId: id, timeout: 15000 })
    if (started?.ok && captionsFor(id)) voiceSubtitleSessions.add(id)
    if (started?.ok && continuous) {
      startLiveVoiceLoop(id, { includeScreen: captureScreen, preferSteer })
    }
    if (started?.ok && captureScreen) {
      // Pre-warm a screen snapshot in parallel while the user speaks so the first
      // prompt can attach the desktop immediately without a separate observe turn.
      const prewarmCtrl = new AbortController()
      activeVoicePrompts.add(prewarmCtrl)
      const promise = bridge.request('/capture', {
        format: DEFAULT_OBSERVE_FORMAT,
        quality: DEFAULT_OBSERVE_QUALITY,
        max_dimension: DEFAULT_MAX_DIMENSION,
      }, { sessionId: id, signal: prewarmCtrl.signal, timeout: 8000 })
        .catch(() => null)
        .finally(() => activeVoicePrompts.delete(prewarmCtrl))
      pendingVoiceCaptures.set(id, { promise, epoch: startEpoch })
    } else {
      pendingVoiceCaptures.delete(id)
    }
    return started
  }

  function classifyVoiceError(error) {
    const msg = errorMessage(error).toLowerCase()
    if (msg.includes('network') || msg.includes('fetch') || msg.includes('econn') || msg.includes('timeout')) return 'network_error'
    if (msg.includes('guardian') || msg.includes('denied') || msg.includes('cancel') || msg.includes('403')) return 'guardian_denied'
    if (msg.includes('busy') || msg.includes('in progress') || msg.includes('409')) return 'session_busy'
    if (msg.includes('not running') || msg.includes('disposed')) return 'companion_offline'
    return 'prompt_failed'
  }

  async function voiceStop(id, { autoSend = false, includeScreen = false, mode = 'queue', requestId } = {}) {
    if (typeof autoSend !== 'boolean') throw new Error('autoSend must be a boolean')
    if (typeof includeScreen !== 'boolean') throw new Error('includeScreen must be a boolean')
    if (!['queue', 'steer'].includes(mode)) throw new Error('mode must be queue or steer')
    if (requestId !== undefined && (typeof requestId !== 'string' || !requestId.trim())) {
      throw new Error('requestId must be a non-empty string')
    }
    stopLiveVoiceLoop()
    if (!bridge.state.running) {
      bridge.recordAudit({ path: '/dsh-glide/voice/stop', sessionId: id, event: 'voice.error', errorCode: 'companion_offline', ok: false })
      return { ok: false, errorCode: 'companion_offline', error: 'companion is not running' }
    }
    const prewarm = pendingVoiceCaptures.get(id)
    pendingVoiceCaptures.delete(id)
    let result
    try {
      result = await bridge.request('/voice/stop', {}, { sessionId: id, timeout: 120000 })
    } catch (error) {
      voiceSubtitleSessions.delete(id)
      const errorCode = classifyVoiceError(error)
      bridge.recordAudit({ path: '/dsh-glide/voice/stop', sessionId: id, event: 'voice.error', errorCode, ok: false })
      return { ok: false, errorCode, error: errorMessage(error) }
    }
    if (!result?.ok || (!result.text?.trim() && !result.assistant_text?.trim())) {
      voiceSubtitleSessions.delete(id)
    }
    if (result?.ok && autoSend && typeof result.text === 'string' && result.text.trim()) {
      const dispatch = await dispatchVoicePrompt(id, result.text.trim(), {
        includeScreen, mode, requestId, prewarm,
      })
      return { ...result, ...dispatch }
    }
    return result
  }

  async function voiceQueue(id, body) {
    const action = body.action
    if (!['edit', 'remove', 'steer'].includes(action)) throw new Error('action must be edit, remove, or steer')
    const controller = ctx.get?.('sessionController')
    if (typeof controller?.updateQueue !== 'function') {
      bridge.recordAudit({ path: '/dsh-glide/voice/queue', sessionId: id, event: 'voice.queue', action, errorCode: 'prompt_failed', ok: false })
      return { ok: false, errorCode: 'prompt_failed', error: 'sessionController.updateQueue is unavailable' }
    }
    try {
      const payload = { sessionId: id, action, ...(body.requestId ? { requestId: body.requestId } : {}), ...(body.text !== undefined ? { text: body.text } : {}) }
      const updated = await controller.updateQueue(payload)
      bridge.recordAudit({ path: '/dsh-glide/voice/queue', sessionId: id, event: 'voice.queue', action, ok: true })
      return { ok: true, action, result: updated ?? null }
    } catch (error) {
      const errorCode = classifyVoiceError(error)
      bridge.recordAudit({ path: '/dsh-glide/voice/queue', sessionId: id, event: 'voice.queue', action, errorCode, ok: false })
      return { ok: false, action, errorCode, error: errorMessage(error) }
    }
  }

  function voiceAudit(id, body) {
    const event = typeof body.event === 'string' && body.event.trim() ? body.event.trim() : 'voice.client'
    const entry = {
      path: '/dsh-glide/voice/audit',
      sessionId: id,
      event,
      ...(body.revision !== undefined && { revision: body.revision }),
      ...(body.fallback !== undefined && { fallback: body.fallback }),
      ...(body.errorCode !== undefined && { errorCode: body.errorCode }),
      ok: body.ok === true,
    }
    bridge.recordAudit(entry)
    return { ok: true, recorded: entry }
  }

  async function voiceStatus(id) {
    if (!bridge.state.running) return { ok: true, recording: false, level: 0, engine: null, duration_ms: 0 }
    return bridge.request('/voice/status', {}, { sessionId: id, timeout: 5000 })
  }

  function registerRoutes(scoped) {
    const routes = [
      ['state', 'GET', '/dsh-glide/state'],
      ['doctor', 'GET', '/dsh-glide/doctor'],
      ['toggle', 'POST', '/dsh-glide/toggle'],
      ['stop', 'POST', '/dsh-glide/stop'],
      ['resume', 'POST', '/dsh-glide/resume'],
      ['voice-start', 'POST', '/dsh-glide/voice/start'],
      ['voice-stop', 'POST', '/dsh-glide/voice/stop'],
      ['voice-status', 'GET', '/dsh-glide/voice/status'],
      ['voice-config', 'POST', '/dsh-glide/voice/config'],
      ['voice-queue', 'POST', '/dsh-glide/voice/queue'],
      ['voice-audit', 'POST', '/dsh-glide/voice/audit'],
      ['caption-test', 'POST', '/dsh-glide/caption/test'],
    ]
    for (const [operation, method, path] of routes) {
      scoped.effect(() => scoped.webServer.register({
        kind: 'exact', path,
        async handler(req, res, peer) {
          try {
            const rejection = await ctx.get?.('connection')?.requestRejection?.(req)
            if (rejection) {
              const status = typeof rejection === 'number' ? rejection : rejection.status ?? rejection.statusCode ?? 403
              return json(res, status, { ok: false, error: rejection.message ?? 'request rejected' })
            }
            if (peer && peer.principal?.kind !== 'owner') return json(res, 403, { ok: false, error: 'owner access required' })
            if (req.method !== method) {
              res.setHeader('Allow', method)
              return json(res, 405, { ok: false, error: `expected ${method}` })
            }
            const query = new URL(req.url, 'http://localhost').searchParams
            const body = method === 'POST' ? await readBody(req) : {}
            if (disposed) return json(res, 503, { ok: false, error: 'Glide plugin is disposed' })
            if (operation === 'doctor') return json(res, 200, await bridge.doctor())
            const id = sessionId(body.sessionId ?? query.get('sessionId'))
            rememberLocale(id, body.locale ?? query.get('locale'))
            if (operation === 'state') return json(res, 200, await syncCompanionState(id))
            if (operation === 'stop') return json(res, 200, await stop(id))
            if (operation === 'voice-status') return json(res, 200, await voiceStatus(id))
            if (operation === 'voice-audit') return json(res, 200, voiceAudit(id, body))
            const result = await transition(() => {
              if (operation === 'toggle') {
                return toggle(
                  id,
                  body.enabled,
                  body.guardian,
                  body.trustSeconds,
                  body.cursorSpeed,
                  body.observeAfter,
                  body.rememberGuardian === true,
                  body.captions,
                )
              }
              if (operation === 'resume') return resume(id)
              if (operation === 'voice-config') return setVoiceConfig(id, body)
              if (operation === 'caption-test') return testCaption(id)
              if (operation === 'voice-start') {
                return voiceStart(id, body.language, {
                  captureScreen: body.captureScreen === true,
                  continuous: body.continuous === true,
                  preferSteer: body.preferSteer === true,
                })
              }
              if (operation === 'voice-queue') return voiceQueue(id, body)
              return voiceStop(id, {
                autoSend: body.autoSend === true,
                includeScreen: body.includeScreen === true,
                mode: body.mode ?? 'queue',
                requestId: body.requestId,
              })
            })
            return json(res, 200, result)
          } catch (error) {
            return json(res, 400, { ok: false, error: errorMessage(error) })
          }
        },
      }))
    }
  }

  ctx.effect(() => async () => {
    disposed = true
    stopped = true
    stopStopWatcher()
    stopLiveVoiceLoop()
    abortActiveVoicePrompts()
    for (const sid of [...assistantCaptions.keys()]) clearAssistantCaptionBuffer(sid)
    active?.controller.abort(new Error('Glide plugin disposed'))
    await bridge.dispose()
    await active?.done
    await transitions
  })

  // Stream live assistant replies from DSH onto the click-through desktop CaptionBar
  // ONLY during voice-initiated turns (voiceSubtitleSessions).
  if (typeof ctx.on === 'function') {
    try {
      ctx.on('agent/assistant-stream', onAssistantStream, { global: true })
      ctx.on('agent/disposed', ({ agent }) => {
        const sid = agent?.session?.id ?? agent?.id
        if (sid) {
          clearAssistantCaptionBuffer(sid)
          voiceSubtitleSessions.delete(sid)
        }
      }, { global: true })
    } catch (error) { console.warn(`${name}: ${errorMessage(error)}`) }
  }

  // Service injection is independently optional; a headless DSH host can use
  // the tools with config enabled even when no web server is mounted.
  function inject(service, register) {
    try {
      ctx.inject([service], scoped => {
        try { register(scoped) } catch (error) { console.warn(`${name}: ${errorMessage(error)}`) }
      })
    } catch (error) { console.warn(`${name}: ${errorMessage(error)}`) }
  }
  inject('tools', scoped => registerTools(scoped, handlers))
  inject('webServer', registerRoutes)
}

export function apply(ctx, config = {}) {
  try { createHost(ctx, object(config)) } catch (error) { console.warn(`${name}: ${errorMessage(error)}`) }
}

export default { name, apply }
