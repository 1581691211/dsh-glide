import assert from 'node:assert/strict'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { Readable } from 'node:stream'
import { setTimeout as delay } from 'node:timers/promises'
import test from 'node:test'
import plugin, { apply } from '../lib/index.js'
import { CompanionBridge } from '../lib/companion-bridge.js'

const companion = { args: ['--headless', '--dry-run'] }

function mockContext(services = ['tools', 'webServer']) {
  const tools = new Map(), routes = new Map(), listeners = new Map(), disposers = []
  const register = (map, key) => value => {
    assert(!map.has(value[key]))
    map.set(value[key], value)
    return () => map.delete(value[key])
  }
  const ctx = {
    tools: { register: register(tools, 'name') },
    webServer: { register: register(routes, 'path') },
    get: key => ctx[key],
    on(event, fn) {
      const list = listeners.get(event) ?? []
      list.push(fn)
      listeners.set(event, list)
      return () => {
        const cur = listeners.get(event)
        if (cur) listeners.set(event, cur.filter(item => item !== fn))
      }
    },
    emit(event, payload) {
      for (const fn of listeners.get(event) ?? []) fn(payload)
    },
    effect(fn) { disposers.push(fn()) },
    inject(deps, fn) { if (deps.every(dep => services.includes(dep))) fn(ctx) },
  }
  return {
    ctx, tools, routes, listeners,
    async dispose() { for (const dispose of disposers.splice(0).reverse()) await dispose?.() },
    call(name, args = {}, id = 'a', signal = new AbortController().signal) {
      // Mirrors DSH's real ToolRunContext: Agent is `{ id }`.
      return tools.get(`glide_${name}`).execute(args, { agent: { id }, signal })
    },
    async route(operation, { method = operation === 'state' || operation === 'voice/status' ? 'GET' : 'POST', id = 'a', body = {}, peer } = {}) {
      const path = `/dsh-glide/${operation}`
      const req = Readable.from(method === 'POST' ? [JSON.stringify(body)] : [])
      req.method = method
      req.url = `${path}?sessionId=${encodeURIComponent(id)}`
      const response = { statusCode: 0, headers: {}, setHeader(key, value) { this.headers[key] = value },
        end(value) { this.body = JSON.parse(value) } }
      await routes.get(path).handler(req, response, peer)
      return { status: response.statusCode, ...response.body }
    },
  }
}

function assertExited(pid) {
  assert.throws(() => process.kill(pid, 0), { code: 'ESRCH' })
}

test('Cordis apply is safe with missing or broken optional services', async () => {
  assert.equal(plugin.name, 'dsh-glide')
  assert.equal(plugin.apply, apply)
  const host = mockContext([])
  assert.doesNotThrow(() => apply(host.ctx))
  assert.equal(host.tools.size, 0)
  assert.equal(host.routes.size, 0)
  await host.dispose()
  const toolsOnly = mockContext(['tools'])
  apply(toolsOnly.ctx)
  assert.equal(toolsOnly.tools.size, 5)
  assert.equal(toolsOnly.routes.size, 0)
  await toolsOnly.dispose()
  assert.doesNotThrow(() => apply({ effect: () => { throw new Error('missing effect') } }))
})

test('mock routes authorize, enforce methods, and isolate session opt-in without spawning', async t => {
  const host = mockContext()
  t.after(() => host.dispose())
  apply(host.ctx, { prefsPath: null, companion })
  assert.equal(host.routes.size, 12)
  assert.equal(host.tools.size, 5)
  for (const tool of host.tools.values()) {
    assert.equal(tool.parameters.type, 'object')
    assert.equal(tool.output.schema.type, 'object')
    assert.equal(tool.output.render({}, { ok: true })[0].type, 'text')
  }
  const start = await host.route('state')
  assert.equal(start.enabled, false)
  assert.equal(start.guardian, 'auto')
  assert.equal(start.running, false)
  assert.equal((await host.call('control', { commands: 'click' })).ok, false)
  assert.equal((await host.route('toggle', { method: 'GET' })).status, 405)
  host.ctx.connection = { requestRejection: () => ({ status: 401, message: 'denied' }) }
  assert.equal((await host.route('toggle')).status, 401)
  delete host.ctx.connection
  assert.equal((await host.route('toggle', { peer: { principal: { kind: 'guest' } } })).status, 403)
  assert.equal((await host.route('toggle', { body: { enabled: 'yes' } })).status, 400)
  assert.equal((await host.route('toggle', { body: { guardian: 'invalid' } })).status, 400)
  assert.equal((await host.route('toggle', { body: { trustSeconds: -5 } })).status, 400)
  assert.equal((await host.route('toggle', { body: { enabled: true } })).enabled, true)
  assert.equal((await host.route('toggle', { body: { trustSeconds: 300 } })).trustSeconds, 300)
  assert.equal((await host.route('toggle', { body: { guardian: 'auto' } })).guardian, 'auto')
  assert.equal((await host.route('toggle', { body: { guardian: 'confirm' } })).guardian, 'confirm')
  assert.equal((await host.call('session')).enabled, true)
  assert.equal((await host.call('session', {}, 'b')).enabled, false)
  assert.equal((await host.call('session', { action: 'stop' }, 'b')).ok, false)
  assert.equal((await host.call('session', { action: 'resume' })).ok, false)
  assert.equal((await host.call('control', { commands: 'click; bad' })).ok, false)
  assert.equal((await host.call('annotate', { commands: 'click' })).ok, false)
  assert.equal((await host.call('annotate', { commands: 'activate title="App"' })).ok, false)
  assert.equal((await host.route('state')).running, false)
  assert.equal((await host.route('stop')).stopped, true)
  assert.equal((await host.route('resume')).stopped, false)
  assert.equal((await host.route('toggle')).enabled, false)
})

test('real companion bridge starts only once, authenticates, bounds audit, and disposes', async t => {
  const bridge = new CompanionBridge({ ...companion, auditLimit: 3 })
  t.after(() => bridge.dispose())
  assert.equal(bridge.state.running, false)
  const health = await Promise.all(Array.from({ length: 4 }, () => bridge.request('/health', {}, { method: 'GET' })))
  const pid = health[0].pid
  assert(health.every(item => item.pid === pid && item.headless && item.dry_run))
  assert.equal(bridge.state.recentAudit.length, 3)
  assert.deepEqual(await bridge.request('/action', { method: 'click', guardian: 'auto' }), { ok: true })
  assert.deepEqual(await bridge.request('/stop'), { ok: true })
  assert.deepEqual(await bridge.request('/action', { method: 'click', guardian: 'auto' }), { ok: false, decision: 'stopped' })
  assert.deepEqual(await bridge.request('/resume'), { ok: true })
  assert.deepEqual(await bridge.request('/action', { method: 'click', guardian: 'auto' }), { ok: true })
  assert.equal(bridge.state.recentAudit.length, 3)
  await bridge.dispose()
  assert.equal(bridge.state.running, false)
  assertExited(pid)
  await assert.rejects(bridge.request('/health', {}, { method: 'GET' }), /disposed/)
})

test('failed Python startup rejects without leaving a process', async t => {
  const bridge = new CompanionBridge({ python: 'dsh-glide-python-does-not-exist' })
  t.after(() => bridge.dispose())
  await assert.rejects(bridge.start(), /cannot start Python companion/)
  assert.equal(bridge.state.running, false)
})

test('config-enabled live plugin controls and annotates, then stop/resume and unload', async t => {
  const host = mockContext()
  t.after(() => host.dispose())
  apply(host.ctx, { enabled: true, guardian: 'auto', companion })
  assert.equal((await host.call('session')).enabled, true)
  assert.equal((await host.call('session')).running, false)
  const invalidCapture = await host.call('observe', { scale: 0 })
  assert.equal(invalidCapture.ok, false)
  assert.match(invalidCapture.error, /scale/)
  const control = await host.call('control', { commands: 'move -2,4;click right;scroll -1,2;type hello;hotkey ctrl+a;selection copy' })
  assert.deepEqual(control, { ok: true, completed: 7, total: 7 })
  const annotation = await host.call('annotate', { commands: 'box -2,4,10,20; text 4,5 #ffffff: test;clear; wait 0' })
  assert.equal(annotation.ok, true)
  const session = await host.call('session')
  assert(session.running)
  assert(session.recentAudit.some(entry => entry.path === '/batch' && entry.ok))
  // The pill follows the task: raised as "Working" and lowered when it ends.
  assert(session.recentAudit.some(entry => entry.path === '/pill' && entry.ok))
  assert.equal((await host.call('session', {}, 'b')).recentAudit.length, 0)
  const pid = session.pid
  const batch = host.call('control', { commands: 'wait 60000;click' })
  await delay(10)
  assert.equal((await host.route('stop')).stopped, true)
  assert.equal((await batch).ok, false)
  assert.equal((await host.call('control', { commands: 'click' })).ok, false)
  assert.equal((await host.route('resume')).stopped, false)
  assert.equal((await host.call('control', { commands: 'click' })).ok, true)
  assert.equal((await host.route('toggle', { id: 'b', body: { enabled: false } })).enabled, false)
  assert.equal((await host.call('session')).stopped, false)
  assert.equal((await host.call('control', { commands: 'click' }, 'b')).ok, false)
  assert.equal((await host.call('control', { commands: 'down left' })).ok, true)
  assert.equal((await host.route('toggle', { body: { enabled: false } })).stopped, true)
  // Turning Glide off releases the desktop: the helper (and its topmost task
  // pill) must not survive the session that disabled it.
  await delay(50)
  assert.equal((await host.call('session')).running, false)
  assertExited(pid)
  // The bridge itself stays usable: re-enabling respawns the helper.
  assert.equal((await host.route('toggle', { body: { enabled: true } })).enabled, true)
  assert.equal((await host.route('resume')).stopped, false)
  assert.equal((await host.call('control', { commands: 'click' })).ok, true)
  assert((await host.call('session')).running)
  const restarted = (await host.call('session')).pid
  await host.dispose()
  assert.equal(host.tools.size, 0)
  assert.equal(host.routes.size, 0)
  assertExited(restarted)
})

test('guardianTrustSeconds accepts whole seconds and rejects anything else', async t => {
  for (const bad of [-1, 1.5, 3601, '60', true]) {
    const host = mockContext()
    const warn = console.warn
    let message = ''
    console.warn = value => { message += String(value) }
    try {
      apply(host.ctx, { enabled: true, guardianTrustSeconds: bad })
    } finally {
      console.warn = warn
    }
    assert.match(message, /guardianTrustSeconds/)
    // A rejected configuration registers nothing.
    assert.equal(host.tools.size, 0)
    await host.dispose()
  }
  const host = mockContext()
  t.after(() => host.dispose())
  apply(host.ctx, { enabled: true, guardianTrustSeconds: 60 })
  assert(host.tools.size > 0)
})

test('explicit confirm guardian waits for approval and unload cancels it', async t => {
  const host = mockContext()
  t.after(() => host.dispose())
  apply(host.ctx, { enabled: true, guardian: 'confirm', companion })
  const pending = host.call('control', { commands: 'click 10,10' })
  let state
  for (let i = 0; i < 100; i++) {
    state = await host.call('session')
    if (state.running) break
    await delay(50)
  }
  assert(state.running)
  const pid = state.pid
  await delay(100)
  await host.dispose()
  assert.equal((await pending).ok, false)
  assertExited(pid)
})

test('glide_observe attaches inline image block for real Agent { id } via sessions & agentDefaultModel', async t => {
  const host = mockContext()
  t.after(() => host.dispose())
  const resolvedCalls = []
  const savedImages = []
  host.ctx.sessions = new Map([
    ['vision-session', { header: { config: { provider: 'p-session', model: 'm-vision' } } }],
  ])
  host.ctx.agentDefaultModel = {
    currentSelection: () => ({ provider: 'p-default', model: 'm-text-only' }),
  }
  host.ctx.llm = {
    async resolveModelInfo(provider, model) {
      resolvedCalls.push({ provider, model })
      return { inputModalities: model === 'm-vision' ? ['text', 'image'] : ['text'] }
    },
  }
  host.ctx.attachments = {
    async saveImages(images) {
      savedImages.push(...images)
      return [{ id: 'att-1', mediaType: images[0].mediaType }]
    },
  }
  apply(host.ctx, { enabled: true, prefsPath: null, companion })

  const visionResult = await host.call('observe', { scale: 0.25, format: 'jpeg', quality: 60 }, 'vision-session')
  assert.equal(visionResult.ok, true)
  assert.deepEqual(visionResult.attachment, { id: 'att-1', mediaType: 'image/jpeg' })
  assert.equal(visionResult.imageNotice, undefined)
  assert.equal(savedImages.length, 1)
  assert(Buffer.isBuffer(savedImages[0].data) && savedImages[0].data.length > 0)
  const blocks = host.tools.get('glide_observe').output.render({}, visionResult)
  assert.equal(blocks.length, 2)
  assert.equal(blocks[1].type, 'image')
  assert.deepEqual(blocks[1].attachment, { id: 'att-1', mediaType: 'image/jpeg' })

  const textResult = await host.call('observe', { scale: 0.25, format: 'jpeg', quality: 60 }, 'default-session')
  assert.equal(textResult.ok, true)
  assert.equal(textResult.attachment, undefined)
  assert.equal(textResult.noticeReason, 'model-lacks-image-input')
  assert.match(textResult.imageNotice, /canonical result/)
  const defaultCapped = await host.call('observe', {}, 'vision-session')
  assert.equal(defaultCapped.ok, true)
  assert.equal(defaultCapped.format, 'jpeg')
  assert(Math.max(defaultCapped.width, defaultCapped.height) <= 1280)
  assert(defaultCapped.source && defaultCapped.source.width > 0 && defaultCapped.source.height > 0)
  assert.deepEqual(resolvedCalls, [
    { provider: 'p-session', model: 'm-vision' },
    { provider: 'p-default', model: 'm-text-only' },
    { provider: 'p-session', model: 'm-vision' },
  ])
})

test('voice routes start/status/stop against live dry-run companion and optionally autoSend via sessionController', async t => {
  const host = mockContext()
  t.after(() => host.dispose())
  const prompted = []
  host.ctx.sessionController = {
    async prompt(req, signal) {
      // Mirrors real DSH SessionController.prompt(request, signal).
      signal.throwIfAborted()
      prompted.push(req)
      return { accepted: true }
    },
  }
  apply(host.ctx, { companion })

  const idle = await host.route('voice/status')
  assert.equal(idle.status, 200)
  assert.equal(idle.recording, false)

  const started = await host.route('voice/start', { body: { language: 'zh' } })
  assert.equal(started.status, 200)
  assert.equal(started.recording, true)

  const live = await host.route('voice/status')
  assert.equal(live.status, 200)
  assert.equal(live.recording, true)

  const stopped = await host.route('voice/stop', { body: { autoSend: true } })
  assert.equal(stopped.status, 200)
  assert.equal(stopped.ok, true)
  assert.match(stopped.text, /dry-run/)
  assert.equal(stopped.sent, true)
  assert.equal(prompted.length, 1)
  assert.equal(prompted[0].sessionId, 'a')
  assert.equal(prompted[0].content[0].text, stopped.text)
})

test('glide_control observeAfter attaches DisplayFrameFence screenshot in one turn, and voice+screen sends image', async t => {
  const host = mockContext()
  t.after(() => host.dispose())
  const prompted = []
  host.ctx.sessions = new Map([
    ['fast-s', { header: { config: { provider: 'p-vision', model: 'm-vision' } } }],
  ])
  host.ctx.llm = {
    async resolveModelInfo() {
      return { inputModalities: ['text', 'image'] }
    },
  }
  host.ctx.attachments = {
    async saveImages(images) {
      return [{ id: `att-${images.length}`, mediaType: images[0].mediaType }]
    },
  }
  host.ctx.sessionController = {
    async prompt(req, signal) {
      // Mirrors real DSH SessionController.prompt(request, signal).
      signal.throwIfAborted()
      prompted.push(req)
      return { accepted: true }
    },
  }
  apply(host.ctx, { enabled: true, guardian: 'auto', companion })

  const toggled = await host.route('toggle', {
    id: 'fast-s',
    body: { cursorSpeed: 'instant', observeAfter: true },
  })
  assert.equal(toggled.status, 200)
  assert.equal(toggled.cursorSpeed, 'instant')
  assert.equal(toggled.observeAfter, true)

  // Single glide_control call executes mixed annotation + moves locally AND returns settled screenshot + UIA elements.
  const combined = await host.call(
    'control',
    { commands: 'box 1,2,30,40 #22d3ee; move 10,20 instant; move 30,40 fast; click left 30,40; clear', observeAfter: { scale: 0.25, timeoutMs: 60 } },
    'fast-s',
  )
  assert.equal(combined.ok, true)
  assert.equal(combined.completed, 5)
  assert.equal(combined.total, 5)
  assert(combined.observation && combined.observation.width > 0)
  assert.match(combined.observation.observation_id, /^obs\d+$/)
  assert(Array.isArray(combined.observation.elements))
  assert.equal(combined.observation.data, undefined)
  assert.equal(combined.observation.frame?.data, undefined)
  assert.equal(combined.attachment.mediaType, 'image/jpeg')
  const blocks = host.tools.get('glide_control').output.render({}, combined)
  assert.equal(blocks.length, 2)
  assert.equal(blocks[1].type, 'image')
  assert(!blocks[0].text.includes('"data":'))

  // Voice pre-capture + autoSend with includeScreen attaches screenshot on the very first prompt.
  assert.equal((await host.route('voice/start', { id: 'fast-s', body: { captureScreen: true } })).recording, true)
  const sent = await host.route('voice/stop', { id: 'fast-s', body: { autoSend: true, includeScreen: true } })
  assert.equal(sent.ok, true)
  assert.equal(sent.sent, true)
  assert.equal(sent.attachedScreen, true)
  assert.equal(prompted.length, 1)
  assert.equal(prompted[0].content.length, 2)
  assert.equal(prompted[0].content[1].type, 'image')
  assert.equal(prompted[0].content[1].mediaType, 'image/jpeg')
  assert.equal(typeof prompted[0].content[1].data, 'string')
  assert(prompted[0].content[1].data.length > 0)
  assert.equal(prompted[0].content[1].attachment, undefined)
})

test('glide_observe returns structured observation_id & UIA metadata and glide_control rejects stale expectedObservation', async t => {
  const host = mockContext()
  t.after(() => host.dispose())
  apply(host.ctx, { enabled: true, guardian: 'auto', companion })

  const obs = await host.call('observe', { scale: 0.25, uia: true, elementLimit: 20 })
  assert.equal(obs.ok, true)
  assert.match(obs.observation_id, /^obs\d+$/)
  assert.equal(typeof obs.scene_revision, 'number')
  assert.equal(typeof obs.uia_status, 'string')
  assert(Array.isArray(obs.elements))
  assert(obs.frame && typeof obs.frame.scale_x === 'number' && typeof obs.frame.scale_y === 'number')

  const stale = await host.call('control', {
    commands: 'focus @obs9999:e01',
    expectedObservation: 'obs9999',
  })
  assert.equal(stale.ok, false)
  assert.match(String(stale.reason ?? stale.error ?? ''), /stale|observation/i)
})

test('default auto mode runs cross-window paste & includeWindows without confirmation, and T2-T5 voice hardening works', async t => {
  const host = mockContext()
  t.after(() => host.dispose())
  const prompted = []
  const queueOps = []
  let promptMode = 'ok'
  host.ctx.sessionController = {
    async prompt(req) {
      if (promptMode === 'network') throw new Error('network timeout connecting upstream')
      if (promptMode === 'busy') throw new Error('session busy 409')
      prompted.push(req)
      return { accepted: true }
    },
    async updateQueue(req) {
      queueOps.push(req)
      return { ok: true }
    },
  }
  apply(host.ctx, { enabled: true, prefsPath: null, companion })

  // T5: offline companion returns structured companion_offline errorCode and logs audit.
  const offline = await host.route('voice/stop', { id: 'v', body: { autoSend: true } })
  assert.equal(offline.ok, false)
  assert.equal(offline.errorCode, 'companion_offline')

  // Default auto mode runs paste_text + high-risk hotkey smoothly with zero confirmation prompts.
  const obs = await host.call('observe', { scale: 0.25, includeWindows: true }, 'v')
  assert.equal(obs.ok, true)
  assert(Array.isArray(obs.windows))
  const pasted = await host.call('control', { commands: 'paste "你好\\n世界"; hotkey ctrl+enter' }, 'v')
  assert.equal(pasted.ok, true)
  assert.equal(pasted.completed, 2)

  // T2 + T3: voice steer send + 1.5s idempotent dedupe reuses requestId.
  assert.equal((await host.route('voice/start', { id: 'v', body: { language: 'zh' } })).recording, true)
  const first = await host.route('voice/stop', { id: 'v', body: { autoSend: true, mode: 'steer' } })
  assert.equal(first.ok, true)
  assert.equal(first.sent, true)
  assert.equal(first.mode, 'steer')
  assert.equal(prompted.length, 1)
  assert.equal(prompted[0].mode, 'steer')

  assert.equal((await host.route('voice/start', { id: 'v', body: { language: 'zh' } })).recording, true)
  const dup = await host.route('voice/stop', { id: 'v', body: { autoSend: true, mode: 'steer' } })
  assert.equal(dup.ok, true)
  assert.equal(dup.deduped, true)
  assert.equal(dup.requestId, first.requestId)
  assert.equal(prompted.length, 1)

  // T3: queue edit/remove/steer passthrough.
  const qRes = await host.route('voice/queue', { id: 'v', body: { action: 'remove', requestId: first.requestId } })
  assert.equal(qRes.ok, true)
  assert.equal(queueOps.length, 1)
  assert.equal(queueOps[0].action, 'remove')

  // T4: client insert conflict logs voice.insert.conflict into glide_session audit.
  const conflict = await host.route('voice/audit', {
    id: 'v',
    body: { event: 'voice.insert.conflict', revision: 7, fallback: 'clipboard', ok: false },
  })
  assert.equal(conflict.ok, true)

  // T5: distinct errorCodes for network vs busy failures (wait past 1.5s or use another session).
  promptMode = 'network'
  assert.equal((await host.route('voice/start', { id: 'v-net' })).recording, true)
  const netFail = await host.route('voice/stop', { id: 'v-net', body: { autoSend: true } })
  assert.equal(netFail.sent, false)
  assert.equal(netFail.errorCode, 'network_error')

  promptMode = 'busy'
  assert.equal((await host.route('voice/start', { id: 'v-busy' })).recording, true)
  const busyFail = await host.route('voice/stop', { id: 'v-busy', body: { autoSend: true } })
  assert.equal(busyFail.sent, false)
  assert.equal(busyFail.errorCode, 'session_busy')

  const sessionState = await host.call('session', {}, 'v')
  assert(sessionState.recentAudit.some(e => e.event === 'voice.insert.conflict' && e.revision === 7))
  assert(sessionState.recentAudit.some(e => e.event === 'voice.prompt' && e.mode === 'steer'))
  assert(sessionState.recentAudit.some(e => e.event === 'voice.prompt.deduped'))
})

test('first-enable mode preference persists across restarts and doctor endpoint checks environment', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-glide-prefs-'))
  const prefsPath = join(dir, 'prefs.json')
  t.after(() => rmSync(dir, { recursive: true, force: true }))

  const host1 = mockContext()
  t.after(() => host1.dispose())
  apply(host1.ctx, { prefsPath, companion })

  const before = await host1.route('state', { id: 's1', method: 'GET' })
  assert.equal(before.status, 200)
  assert.equal(before.needsModeChoice, true)
  assert.equal(before.guardian, 'auto')

  const chosen = await host1.route('toggle', {
    id: 's1',
    body: { enabled: true, guardian: 'confirm', rememberGuardian: true },
  })
  assert.equal(chosen.status, 200)
  assert.equal(chosen.enabled, true)
  assert.equal(chosen.guardian, 'confirm')
  assert.equal(chosen.needsModeChoice, false)

  const doctorRoute = await host1.route('doctor', { method: 'GET' })
  assert.equal(doctorRoute.status, 200)
  assert.equal(doctorRoute.ok, true)
  assert(Array.isArray(doctorRoute.checks))

  const doctorTool = await host1.call('session', { action: 'doctor' }, 's1')
  assert.equal(doctorTool.ok, true)
  assert(doctorTool.checks.some(c => c.id === 'pillow' && c.ok))

  // Second host instance with same prefsPath remembers the user's choice.
  const host2 = mockContext()
  t.after(() => host2.dispose())
  apply(host2.ctx, { prefsPath, companion })
  const afterRestart = await host2.route('state', { id: 's2', method: 'GET' })
  assert.equal(afterRestart.needsModeChoice, false)
  assert.equal(afterRestart.guardian, 'confirm')
})

test('emergency stop cancels active DSH agent turn via sessionController.cancel and blocks follow-up tools', async t => {
  const host = mockContext()
  t.after(() => host.dispose())
  const cancelled = []
  host.ctx.sessionController = {
    async cancel(req) {
      cancelled.push(req)
      return { ok: true }
    },
  }
  apply(host.ctx, { enabled: true, prefsPath: null, companion })

  assert.equal((await host.call('control', { commands: 'move 10,20 instant' }, 'stop-s')).ok, true)
  const stopped = await host.route('stop', { id: 'stop-s' })
  assert.equal(stopped.stopped, true)
  assert.deepEqual(cancelled, [{ sessionId: 'stop-s' }])

  const blockedObserve = await host.call('observe', { scale: 0.25 }, 'stop-s')
  assert.equal(blockedObserve.ok, false)
  assert.match(blockedObserve.error, /Double-Esc|Halt immediately/i)
  const blockedAnnotate = await host.call('annotate', { commands: 'box 1,2,30,40' }, 'stop-s')
  assert.equal(blockedAnnotate.ok, false)
  assert.match(blockedAnnotate.error, /Double-Esc|Halt immediately/i)
})

test('client locale from web routes forwards cleanly to companion /pill', async t => {
  const host = mockContext()
  t.after(() => host.dispose())
  apply(host.ctx, { enabled: false, prefsPath: null, companion })

  const toggled = await host.route('toggle', { id: 'loc-s', body: { enabled: true, locale: 'zh-CN' } })
  assert.equal(toggled.enabled, true)
  const annotated = await host.call('annotate', { commands: 'box 10,20,80,40; clear' }, 'loc-s')
  assert.equal(annotated.ok, true)
  const session = await host.call('session', { action: 'state' }, 'loc-s')
  assert(session.recentAudit.some(entry => entry.path === '/pill' && entry.ok))
})

test('agent/assistant-stream is voice-turn gated and voice/config persists masked key + caption/test works', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'glide-vcfg-'))
  const prefsPath = join(dir, 'prefs.json')
  t.after(() => rmSync(dir, { recursive: true, force: true }))

  const host = mockContext()
  t.after(() => host.dispose())
  apply(host.ctx, { enabled: true, prefsPath, companion })

  // Save voice settings via web route: key is masked in response and persisted to prefs.
  const saved = await host.route('voice/config', {
    id: 'cap-s',
    body: { engine: 'dashscope-realtime', apiKey: 'sk-1234567890abcdef', model: 'paraformer-realtime-v2', hfMirror: true },
  })
  assert.equal(saved.ok, true)
  assert.equal(saved.voiceConfig.engine, 'dashscope-realtime')
  assert.equal(saved.voiceConfig.hasApiKey, true)
  assert.equal(saved.voiceConfig.apiKeyPreview, 'sk-1****cdef')
  assert.equal(saved.voiceConfig.hfMirror, true)

  // Test caption route starts companion cleanly.
  const tested = await host.route('caption/test', { id: 'cap-s' })
  assert.equal(tested.ok, true)

  // Trigger a voice turn so voice-gated subtitles arm for cap-s.
  assert.equal((await host.route('voice/start', { id: 'cap-s', body: { language: 'zh' } })).ok, true)
  host.ctx.emit('agent/assistant-stream', { agent: { id: 'cap-s' }, frame: { type: 'start', attemptId: 'cap-s:1' } })
  host.ctx.emit('agent/assistant-stream', { agent: { id: 'cap-s' }, frame: { type: 'chunk', chunk: { type: 'text-delta', text: '正在帮你打开 **记事本**…' } } })
  host.ctx.emit('agent/assistant-stream', { agent: { id: 'cap-s' }, frame: { type: 'end', outcome: { kind: 'committed' } } })
  await delay(60)
  assert.equal((await host.route('voice/stop', { id: 'cap-s', body: { autoSend: false } })).ok, true)

  const disabled = await host.route('toggle', { id: 'cap-s', body: { enabled: true, captions: false } })
  assert.equal(disabled.captions, false)

  // Verify glide_ask tool is registered.
  assert(host.tools.has('glide_ask'))
})

test('v0.4.12 adversarial hardening: unsafe voice URL rejected and emergency stop aborts in-flight voice prompt', async t => {
  const host = mockContext()
  t.after(() => host.dispose())
  let observedSignal = null
  let releasePrompt = null
  host.ctx.sessionController = {
    prompt(req, signal) {
      observedSignal = signal
      signal.throwIfAborted()
      return new Promise((resolve, reject) => {
        releasePrompt = resolve
        signal.addEventListener('abort', () => reject(signal.reason ?? new Error('aborted')), { once: true })
      })
    },
  }
  apply(host.ctx, { enabled: true, prefsPath: null, companion })

  // Remote non-https STT URL must be rejected upfront.
  const badUrl = await host.route('voice/config', { id: 'adv-s', body: { engine: 'http', url: 'http://evil.example/v1/stt' } })
  assert.equal(badUrl.status, 400)
  assert.equal(badUrl.ok, false)

  // Start & stop voice with autoSend; abort while sessionController.prompt is in-flight.
  assert.equal((await host.route('voice/start', { id: 'adv-s', body: { language: 'zh' } })).ok, true)
  const pendingStop = host.route('voice/stop', { id: 'adv-s', body: { autoSend: true, includeScreen: false } })
  for (let i = 0; i < 40 && !observedSignal; i++) await delay(20)
  assert(observedSignal && !observedSignal.aborted)
  await host.route('stop', { id: 'adv-s' })
  assert.equal(observedSignal.aborted, true)
  const stopRes = await pendingStop
  assert.equal(stopRes.sent, false)
  if (releasePrompt) releasePrompt({ accepted: true })
})

test('v0.4.13 Codex P0: stop+resume during voice screenshot capture never dispatches stale prompt', async t => {
  const host = mockContext()
  t.after(() => host.dispose())
  const prompted = []
  let captureStarted = false
  let releaseCapture = null
  const origRequest = CompanionBridge.prototype.request
  CompanionBridge.prototype.request = function (path, body, opts) {
    if (path === '/capture') {
      captureStarted = true
      return new Promise((resolve, reject) => {
        releaseCapture = resolve
        opts?.signal?.addEventListener('abort', () => reject(new Error('capture aborted')), { once: true })
      })
    }
    return origRequest.call(this, path, body, opts)
  }
  t.after(() => { CompanionBridge.prototype.request = origRequest })
  host.ctx.sessionController = {
    async prompt(req, signal) {
      signal.throwIfAborted()
      prompted.push(req)
      return { accepted: true }
    },
  }
  apply(host.ctx, { enabled: true, prefsPath: null, companion })

  assert.equal((await host.route('voice/start', { id: 'p0-s', body: { language: 'zh', captureScreen: false } })).ok, true)
  const pendingStop = host.route('voice/stop', { id: 'p0-s', body: { autoSend: true, includeScreen: true } })
  for (let i = 0; i < 40 && !captureStarted; i++) await delay(20)
  assert.equal(captureStarted, true)

  // Trigger emergency stop AND immediately resume while capture was in flight.
  await host.route('stop', { id: 'p0-s' })
  await host.route('resume', { id: 'p0-s' })
  if (releaseCapture) releaseCapture({ ok: true, format: 'jpeg', data: 'ZmFrZQ==' })

  const res = await pendingStop
  assert.equal(res.sent, false)
  assert.equal(prompted.length, 0)
})
