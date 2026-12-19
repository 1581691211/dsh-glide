import { randomUUID } from 'node:crypto'
import { setTimeout as delay } from 'node:timers/promises'
import { CompanionBridge } from './companion-bridge.js'
import { parseDSL } from './dsl.js'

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

function render(_args, value) {
  const { data, attachment, ...summary } = value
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
    if (attachment) return { ...capture, attachment }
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
    ['glide_observe', 'Capture the desktop in physical pixels (defaults to JPEG quality 82 and maxDimension 1280 to cap token usage; reports effective scale and source dimensions). Requires Glide to be enabled for this session.', {
      type: 'object', additionalProperties: false, properties: {
        region: { type: 'object', required: ['x', 'y', 'width', 'height'], additionalProperties: false,
          properties: Object.fromEntries(['x', 'y', 'width', 'height'].map(key => [key, { type: 'integer' }])) },
        scale: { type: 'number', description: 'Scale from 0.25 to 1.' },
        maxDimension: { oneOf: [{ type: 'integer', description: 'Cap longest output side in pixels (64-8192, default 1280; pass 0 or null to disable).' }, { type: 'null' }] },
        grid: { oneOf: [{ type: 'boolean' }, { type: 'integer', description: 'Positive grid spacing in pixels.' }] },
        format: { type: 'string', enum: ['png', 'jpeg'] },
        quality: { type: 'integer', description: 'JPEG quality from 1 to 100.' },
      },
    }, handlers.observe],
    ['glide_annotate', 'Draw overlays using box X,Y,W,H [#RRGGBB], text X,Y [#RRGGBB]: TEXT (X,Y is top-left / nw anchor, ~24px tall; place above a box using Y - 28), clear, or wait MS.', dsl, handlers.annotate],
    ['glide_control', 'Control the desktop using move X,Y; click [left|right|middle] [X,Y]; double_click [X,Y]; down/up [left|right|middle] [X,Y]; scroll DY[,DX]; type TEXT; hotkey K1+K2; selection copy|cut|paste; wait MS. Guardian confirmation follows host configuration.', dsl, handlers.control],
    ['glide_session', 'Read Glide session state and recent audit, or stop desktop input. Enable and resume from the web client.', {
      type: 'object', additionalProperties: false, properties: { action: { type: 'string', enum: ['state', 'stop'] } },
    }, handlers.session],
  ]
  for (const [name, description, parameters, execute] of definitions) {
    ctx.effect(() => ctx.tools.register({ name, description, parameters, output: { schema: objectSchema, render }, execute }))
  }
}

function createHost(ctx, config) {
  const { enabled = false, guardian = 'confirm', guardianTrustSeconds = 0, companion = {} } = config
  if (typeof enabled !== 'boolean' || !['confirm', 'auto'].includes(guardian)) throw new Error('invalid enabled or guardian configuration')
  if (!Number.isInteger(guardianTrustSeconds) || guardianTrustSeconds < 0 || guardianTrustSeconds > 3600) throw new Error('invalid guardianTrustSeconds configuration')
  const bridge = new CompanionBridge(companion)
  const sessions = new Map()
  const sessionGuardians = new Map()
  const sessionTrustSeconds = new Map()
  const heldButtons = new Map()
  let stopped = false
  let disposed = false
  let active = null
  let transitions = Promise.resolve()

  const isEnabled = id => sessions.get(id) ?? enabled
  const guardianFor = id => sessionGuardians.get(id) ?? guardian
  const trustSecondsFor = id => sessionTrustSeconds.get(id) ?? guardianTrustSeconds
  const state = id => {
    const { running, pid, recentAudit } = bridge.state
    return { ok: true, sessionId: id, enabled: isEnabled(id), guardian: guardianFor(id),
      trustSeconds: trustSecondsFor(id), stopped, running, pid,
      recentAudit: recentAudit.filter(entry => entry.sessionId === id) }
  }

  function assertAvailable(id) {
    if (disposed) throw new Error('Glide plugin is disposed')
    if (!isEnabled(id)) throw new Error('Glide is disabled for this session')
    if (stopped) throw new Error('Glide is stopped; resume from the client')
  }

  function transition(fn) {
    const next = transitions.then(() => {
      if (disposed) throw new Error('Glide plugin is disposed')
      return fn()
    })
    transitions = next.catch(() => {})
    return next
  }

  /** Drive the companion's task pill; a pill failure never fails the batch. */
  function pill(id, body) {
    if (!bridge.state.running) return Promise.resolve()
    return bridge.request('/pill', body, { sessionId: id, timeout: 5000 }).catch(() => {})
  }

  async function stop(id) {
    stopped = true
    active?.controller.abort(new Error('Glide stopped'))
    if (bridge.state.running || active?.starting) await bridge.request('/stop', {}, { sessionId: id, timeout: 10000 })
    heldButtons.clear()
    return state(id)
  }

  async function resume(id) {
    // Never let an old batch continue after a resume.
    if (active && !stopped) throw new Error('cannot resume while a Glide command batch is running')
    await active?.done
    if (bridge.state.running) await bridge.request('/resume', {}, { sessionId: id, timeout: 10000 })
    stopped = false
    return state(id)
  }

  async function toggle(id, value, nextGuardian, nextTrustSeconds) {
    if (value !== undefined && typeof value !== 'boolean') throw new Error('enabled must be a boolean')
    if (nextGuardian !== undefined && !['confirm', 'auto'].includes(nextGuardian)) {
      throw new Error('guardian must be confirm or auto')
    }
    if (nextTrustSeconds !== undefined && (!Number.isInteger(nextTrustSeconds) || nextTrustSeconds < 0 || nextTrustSeconds > 3600)) {
      throw new Error('trustSeconds must be an integer between 0 and 3600')
    }
    const wasEnabled = isEnabled(id)
    const next = value ?? (nextGuardian !== undefined || nextTrustSeconds !== undefined ? wasEnabled : !wasEnabled)
    sessions.set(id, next)
    if (nextGuardian !== undefined) sessionGuardians.set(id, nextGuardian)
    if (nextTrustSeconds !== undefined) sessionTrustSeconds.set(id, nextTrustSeconds)
    if (bridge.state.running && ((wasEnabled && !next) || nextTrustSeconds === 0 || nextGuardian === 'confirm')) {
      await bridge.request('/trust/clear', { session: id }, { sessionId: id, timeout: 5000 }).catch(() => {})
    }
    if (wasEnabled && !next) {
      if (active?.id === id || [...heldButtons.values()].includes(id)) await stop(id)
      // Turning Glide off means "release my desktop": shut the helper down
      // instead of leaving its process and topmost task pill running.
      const shared = active !== null || [...sessions].some(([other, on]) => other !== id && on)
      if (!shared) await bridge.release()
    }
    return state(id)
  }

  async function batch(id, source, kind, signal) {
    assertAvailable(id)
    const commands = parseDSL(source)
    if (commands.some(command => command.kind !== 'wait' && (kind === 'annotate' ? command.kind === 'action' : command.kind !== 'action'))) {
      throw new Error(`command is not permitted in glide_${kind}`)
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
      // Raise the task pill for the whole batch, leading waits included.
      if (commands.some(command => command.kind !== 'wait')) {
        await bridge.start()
        await pill(id, { text: 'Working', visible: true, auto_hide: false })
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
          let result
          if (command.kind === 'action') {
            result = await bridge.request('/action', { method: command.method, arguments: command.arguments,
              guardian: guardianFor(id), session: id, trust_seconds: trustSecondsFor(id) }, { sessionId: id })
          } else {
            const path = command.kind === 'clear' ? '/annotate/clear' : '/annotate'
            result = await bridge.request(path, command.arguments ?? {}, { sessionId: id })
          }
          if (!result.ok) {
            if (result.decision === 'stopped') {
              stopped = true
              heldButtons.clear()
            } else if (!stopped && [...heldButtons.values()].includes(id)) {
              await stop(id)
            }
            return { ...result, completed, total: commands.length }
          }
          controller.signal.throwIfAborted()
          if (command.method === 'down' && !heldButtons.has(command.arguments.button)) heldButtons.set(command.arguments.button, id)
          if (command.method === 'up') heldButtons.delete(command.arguments.button)
        }
        completed++
      }
      signal?.throwIfAborted()
      controller.signal.throwIfAborted()
      return { ok: true, completed, total: commands.length }
    } catch (error) {
      if (!stopped && !disposed && [...heldButtons.values()].includes(id)) {
        await stop(id).catch(() => {})
      }
      signal?.throwIfAborted()
      return { ok: false, error: errorMessage(error), completed, total: commands.length }
    } finally {
      signal?.removeEventListener('abort', abort)
      active = null
      // A finished task takes its pill with it. An emergency stop is the one
      // status worth reading after the fact, so it lingers for its own timer.
      await pill(id, { text: stopped ? 'Stopped' : 'Ready', visible: stopped, auto_hide: true })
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
      await bridge.start()
      assertAvailable(id)
      const { maxDimension, ...rest } = args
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
      const capture = await bridge.request('/capture', payload, { sessionId: id, signal: exec.signal })
      assertAvailable(id)
      return attachScreenshot(ctx, id, exec, capture)
    }),
    annotate: tool((id, args, exec) => batch(id, args.commands, 'annotate', exec.signal)),
    control: tool((id, args, exec) => batch(id, args.commands, 'control', exec.signal)),
    session: tool((id, args) => {
      if (args.action === 'stop') {
        if (!isEnabled(id)) throw new Error('Glide is disabled for this session')
        return transition(() => stop(id))
      }
      if (args.action === undefined || args.action === 'state') return state(id)
      throw new Error('session action must be state or stop')
    }),
  }

  async function voiceStart(id, language) {
    if (language !== undefined && (typeof language !== 'string' || !language.trim())) {
      throw new Error('language must be a non-empty string')
    }
    await bridge.start()
    return bridge.request('/voice/start', language ? { language: language.trim() } : {}, { sessionId: id, timeout: 15000 })
  }

  async function voiceStop(id, { autoSend = false } = {}) {
    if (typeof autoSend !== 'boolean') throw new Error('autoSend must be a boolean')
    if (!bridge.state.running) return { ok: false, error: 'companion is not running' }
    const result = await bridge.request('/voice/stop', {}, { sessionId: id, timeout: 120000 })
    if (result?.ok && autoSend && typeof result.text === 'string' && result.text.trim()) {
      try {
        const controller = ctx.get?.('sessionController')
        if (typeof controller?.prompt === 'function') {
          const sent = await controller.prompt({
            requestId: randomUUID(),
            sessionId: id,
            mode: 'queue',
            content: [{ type: 'text', text: result.text.trim() }],
          })
          return { ...result, sent: Boolean(sent?.accepted ?? true) }
        }
      } catch (error) {
        return { ...result, sent: false, sendError: errorMessage(error) }
      }
    }
    return result
  }

  async function voiceStatus(id) {
    if (!bridge.state.running) return { ok: true, recording: false, level: 0, engine: null, duration_ms: 0 }
    return bridge.request('/voice/status', {}, { sessionId: id, timeout: 5000 })
  }

  function registerRoutes(scoped) {
    const routes = [
      ['state', 'GET', '/dsh-glide/state'],
      ['toggle', 'POST', '/dsh-glide/toggle'],
      ['stop', 'POST', '/dsh-glide/stop'],
      ['resume', 'POST', '/dsh-glide/resume'],
      ['voice-start', 'POST', '/dsh-glide/voice/start'],
      ['voice-stop', 'POST', '/dsh-glide/voice/stop'],
      ['voice-status', 'GET', '/dsh-glide/voice/status'],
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
            const id = sessionId(body.sessionId ?? query.get('sessionId'))
            if (disposed) return json(res, 503, { ok: false, error: 'Glide plugin is disposed' })
            if (operation === 'state') return json(res, 200, state(id))
            if (operation === 'voice-status') return json(res, 200, await voiceStatus(id))
            const result = await transition(() => {
              if (operation === 'toggle') return toggle(id, body.enabled, body.guardian, body.trustSeconds)
              if (operation === 'stop') return stop(id)
              if (operation === 'resume') return resume(id)
              if (operation === 'voice-start') return voiceStart(id, body.language)
              return voiceStop(id, { autoSend: body.autoSend === true })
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
    active?.controller.abort(new Error('Glide plugin disposed'))
    await bridge.dispose()
    await active?.done
    await transitions
  })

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
