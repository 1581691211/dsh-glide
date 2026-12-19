import { execFile, spawn } from 'node:child_process'
import { createInterface } from 'node:readline'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../', import.meta.url))

function friendlySpawnHint(stderrText, code) {
  const low = String(stderrText || '').toLowerCase()
  if (low.includes("no module named 'pil'") || low.includes('no module named "pil"')) {
    return 'Missing Python Pillow. Run: pip install Pillow'
  }
  if (low.includes("no module named '_tkinter'") || low.includes("no module named 'tkinter'")) {
    return 'Python tkinter is unavailable. Reinstall Python from python.org with tcl/tk enabled.'
  }
  if (code === 9009 || low.includes('microsoft store') || low.includes('windowsapps')) {
    return 'Windows Store Python stub detected. Install Python 3.10+ from https://www.python.org/downloads/ and run: pip install Pillow'
  }
  return ''
}

function runExec(cmd, args, cwd, timeout = 8000) {
  return new Promise(resolve => {
    execFile(cmd, args, { cwd, windowsHide: true, timeout, maxBuffer: 256 * 1024 }, (error, stdout, stderr) => {
      resolve({ error, stdout: String(stdout || ''), stderr: String(stderr || '') })
    })
  })
}

export class CompanionBridge {
  #process = null
  #starting = null
  #disposing = null
  #ready = null
  #closed = null
  #audit = []

  constructor({ python = 'python', args = [], cwd = root, startupTimeout = 10000, auditLimit = 100 } = {}) {
    if (typeof python !== 'string' || !python || !Array.isArray(args) || args.some(arg => typeof arg !== 'string')) {
      throw new TypeError('python must be an executable and args must be an array of strings')
    }
    if (!Number.isInteger(auditLimit) || auditLimit < 1 || !Number.isInteger(startupTimeout) || startupTimeout < 1 || startupTimeout > 2147483647) {
      throw new TypeError('auditLimit and startupTimeout must be positive integers in range')
    }
    this.python = python
    this.args = [...args]
    this.cwd = cwd
    this.startupTimeout = startupTimeout
    this.auditLimit = auditLimit
  }

  get state() {
    return { running: this.#ready !== null, pid: this.#ready?.pid ?? null,
      recentAudit: this.#audit.map(entry => ({ ...entry })) }
  }

  #record(entry) {
    this.#audit.push({ time: new Date().toISOString(), ...entry })
    if (this.#audit.length > this.auditLimit) this.#audit.shift()
  }

  recordAudit(entry) {
    if (entry && typeof entry === 'object') this.#record(entry)
  }

  async start() {
    if (this.#disposing) throw new Error('companion bridge is disposed')
    if (this.#starting) return this.#starting
    if (this.#ready) return
    this.#starting = this.#spawn()
    try {
      await this.#starting
    } finally {
      this.#starting = null
    }
  }

  async #spawn() {
    // A prior process may have exited while its stdio was still draining.
    if (this.#closed) await this.#closed
    const child = spawn(this.python, ['-m', 'companion.main', ...this.args], {
      cwd: this.cwd, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'],
    })
    this.#process = child
    let stderrTail = ''
    child.stderr.on('data', chunk => {
      stderrTail = (stderrTail + chunk.toString('utf8')).slice(-1200)
    })
    const lines = createInterface({ input: child.stdout })
    const closed = this.#closed = new Promise(resolve => child.once('close', resolve))
    child.once('exit', () => { this.#ready = null })
    child.once('close', () => {
      this.#ready = null
      this.#process = null
      lines.close()
    })
    try {
      this.#ready = await new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error('companion startup timed out')), this.startupTimeout)
        const fail = error => { clearTimeout(timer); reject(error) }
        child.once('error', error => {
          const extra = error.code === 'ENOENT'
            ? ' (Install Python 3.10+ from https://www.python.org/downloads/ and run: pip install Pillow)'
            : ''
          fail(new Error(`cannot start Python companion: ${error.message}${extra}`))
        })
        child.once('close', code => {
          const hint = friendlySpawnHint(stderrTail, code)
          fail(new Error(hint ? `companion exited before ready (code ${code}): ${hint}` : `companion exited before ready (code ${code})`))
        })
        lines.once('line', line => {
          clearTimeout(timer)
          try {
            const ready = JSON.parse(line)
            if (ready.ready !== true || ready.pid !== child.pid || !Number.isInteger(ready.port) ||
                ready.port < 1 || ready.port > 65535 || typeof ready.token !== 'string' || !/^[!-~]+$/.test(ready.token)) {
              throw new Error('invalid ready fields')
            }
            resolve(ready)
          } catch {
            reject(new Error('invalid companion ready message'))
          }
        })
      })
      if (child.exitCode !== null || child.signalCode !== null) throw new Error('companion exited during startup')
    } catch (error) {
      this.#ready = null
      child.kill('SIGKILL')
      await closed
      throw error
    }
  }

  async #send(path, body, { method = 'POST', timeout = 315000, signal } = {}) {
    const ready = this.#ready
    if (!ready) throw new Error('companion is not running')
    const deadline = AbortSignal.timeout(timeout)
    const response = await fetch(`http://127.0.0.1:${ready.port}${path}`, {
      method, redirect: 'error', signal: signal ? AbortSignal.any([signal, deadline]) : deadline,
      headers: { Authorization: `Bearer ${ready.token}`, 'Content-Type': 'application/json' },
      ...(method !== 'GET' && { body: JSON.stringify(body) }),
    })
    const result = await response.json()
    if (!response.ok) throw new Error(`companion ${path}: ${result.error ?? `HTTP ${response.status}`}`)
    return result
  }

  async request(path, body = {}, options = {}) {
    if (typeof path !== 'string' || !/^\/[a-z]+(?:\/[a-z]+)*$/.test(path)) throw new Error('invalid companion path')
    const entry = { path, ...(options.sessionId && { sessionId: options.sessionId }),
      ...(path === '/action' && { action: body.method }) }
    try {
      options.signal?.throwIfAborted()
      await this.start()
      if (this.#disposing) throw new Error('companion bridge is disposed')
      const result = await this.#send(path, body, options)
      if (options.audit !== false) {
        this.#record({ ...entry, ok: result.ok === true, ...(result.decision && { decision: result.decision }) })
      }
      return result
    } catch (error) {
      if (options.audit !== false) this.#record({ ...entry, ok: false })
      throw error
    }
  }

  async doctor() {
    const candidates = this.python === 'python'
      ? [['python', ['-m', 'companion.doctor']], ['py', ['-3', '-m', 'companion.doctor']]]
      : [[this.python, ['-m', 'companion.doctor']]]
    let lastError = null
    for (const [cmd, args] of candidates) {
      const { error, stdout, stderr } = await runExec(cmd, args, this.cwd, 8000)
      if (stdout.trim()) {
        try {
          const parsed = JSON.parse(stdout)
          if (parsed && typeof parsed === 'object' && Array.isArray(parsed.checks)) {
            if (cmd === 'py' && parsed.python?.executable && this.python === 'python') {
              this.python = parsed.python.executable
            }
            return parsed
          }
        } catch { /* fall through */ }
      }
      lastError = friendlySpawnHint(stderr, error?.code) || error?.message || stderr.trim() || 'Python not found'
    }
    return {
      ok: false,
      platform: process.platform,
      python: null,
      display: null,
      checks: [{ id: 'python', ok: false, severity: 'error', detail: lastError,
        fix: 'Install Python 3.10+ from https://www.python.org/downloads/ (check Add to PATH) and run: pip install Pillow' }],
      issues: [{ id: 'python', severity: 'error', message: lastError,
        fix: 'Install Python 3.10+ from https://www.python.org/downloads/ (check Add to PATH) and run: pip install Pillow' }],
    }
  }

  dispose() {
    if (!this.#disposing) this.#disposing = this.#shutdown()
    return this.#disposing
  }

  /**
   * Stop the helper without terminating the bridge: a later request respawns
   * it. A session that turns Glide off must not leave a running Python process
   * (and its topmost task pill) behind on the user's desktop.
   */
  async release() {
    if (this.#disposing) return this.#disposing
    try { await this.#starting } catch { /* A failed startup cleaned itself up. */ }
    const child = this.#process
    if (!child) return
    const closed = this.#closed
    try {
      if (this.#ready) await this.#send('/shutdown', {}, { timeout: 5000 })
    } catch { /* Fall back to terminating the child if the API is unavailable. */ }
    const timer = setTimeout(() => child.kill('SIGKILL'), 5000)
    try { await closed } finally { clearTimeout(timer) }
  }

  async #shutdown() {
    try { await this.#starting } catch { /* Failed startup already cleaned up. */ }
    const child = this.#process
    if (!child) return
    const closed = this.#closed
    try {
      if (this.#ready) await this.#send('/shutdown', {}, { timeout: 5000 })
    } catch { /* Fall back to terminating the child if the API is unavailable. */ }
    const timer = setTimeout(() => child.kill('SIGKILL'), 5000)
    try { await closed } finally { clearTimeout(timer) }
  }
}
