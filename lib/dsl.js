// Parsed commands map directly to companion requests, except local waits.
const coordinate = '[+-]?\\d+'
const point = `(${coordinate})\\s*,\\s*(${coordinate})`
const dimensions = `${point}\\s*,\\s*(${coordinate})\\s*,\\s*(${coordinate})`
const color = '#[0-9a-fA-F]{6}'
const button = 'left|right|middle'
const moveSpeed = 'instant|fast|normal|slow'
const elementRef = /^@(obs\d+:e\d+)$/u
const selectorRoles = new Set([
  'button', 'edit', 'menuitem', 'menu', 'listitem', 'list', 'tabitem', 'tab',
  'checkbox', 'radiobutton', 'combobox', 'hyperlink', 'link', 'treeitem',
  'document', 'text', 'window', 'pane', 'slider', 'spinner',
])
const keyNames = new Set(('backspace tab enter return shift ctrl control alt pause capslock esc escape space ' +
  'pageup pagedown end home left up right down printscreen insert delete win windows lwin rwin ' +
  'lshift rshift lctrl rctrl lalt ralt').split(' '))

function integer(value) {
  const result = Number(value)
  if (!Number.isSafeInteger(result)) throw new Error('expected a safe integer')
  return result
}

function match(value, pattern, usage) {
  const result = value.match(new RegExp(`^${pattern}$`, 'u'))
  if (!result) throw new Error(`expected ${usage}`)
  return result.slice(1)
}

function xy(x, y) {
  return x === undefined ? {} : { x: integer(x), y: integer(y) }
}

function action(method, args) {
  return { kind: 'action', method, arguments: args }
}

function elementAction(method, args) {
  return { kind: 'element_action', method, arguments: args }
}

function windowAction(method, args) {
  return { kind: 'window_action', method, arguments: args }
}

function unquoteText(raw) {
  const trimmed = raw.trim()
  if (trimmed.length >= 2 && trimmed.startsWith('"') && trimmed.endsWith('"')) {
    let out = ''
    for (let i = 1; i < trimmed.length - 1; i++) {
      const ch = trimmed[i]
      if (ch === '\\' && i + 1 < trimmed.length - 1) {
        const esc = trimmed[++i]
        out += esc === 'n' ? '\n' : esc === 't' ? '\t' : esc === 'r' ? '\r' : esc
      } else {
        out += ch
      }
    }
    return out
  }
  return raw
}

function parseKeyValues(input, allowedKeys, usage) {
  const result = {}
  let i = 0
  const n = input.length
  while (i < n) {
    while (i < n && /\s/u.test(input[i])) i++
    if (i >= n) break
    const keyStart = i
    while (i < n && /[a-zA-Z0-9_]/u.test(input[i])) i++
    const key = input.slice(keyStart, i)
    if (!key || i >= n || input[i] !== '=') throw new Error(`expected ${usage}`)
    if (!allowedKeys.has(key)) throw new Error(`unknown parameter ${JSON.stringify(key)} in ${usage}`)
    if (Object.hasOwn(result, key)) throw new Error(`duplicate parameter ${JSON.stringify(key)}`)
    i++ // skip '='
    let value = ''
    if (i < n && input[i] === '"') {
      i++
      let closed = false
      while (i < n) {
        const ch = input[i++]
        if (ch === '\\') {
          if (i >= n) throw new Error(`unterminated escape in ${key}`)
          const esc = input[i++]
          value += esc === 'n' ? '\n' : esc === 't' ? '\t' : esc
        } else if (ch === '"') {
          closed = true
          break
        } else {
          value += ch
        }
      }
      if (!closed) throw new Error(`unterminated quoted string for ${key}`)
    } else {
      const valStart = i
      while (i < n && !/\s/u.test(input[i])) i++
      value = input.slice(valStart, i)
      if (!value) throw new Error(`empty value for ${key}`)
    }
    result[key] = value
  }
  return result
}

function parseTargetAndParams(rest, allowedKeys, usage) {
  const trimmed = rest.trim()
  if (!trimmed) throw new Error(`expected ${usage}`)
  const firstToken = trimmed.match(/^(\S+)(?:\s+([\s\S]*))?$/u)
  const refMatch = firstToken[1].match(elementRef)
  if (refMatch) {
    const tail = (firstToken[2] ?? '').trim()
    const params = tail ? parseKeyValues(tail, allowedKeys, usage) : {}
    return { element_id: refMatch[1], params }
  }
  const params = parseKeyValues(trimmed, allowedKeys, usage)
  const selector = {}
  if (params.role !== undefined) {
    const role = params.role.toLowerCase()
    if (!selectorRoles.has(role)) throw new Error(`unknown selector role ${JSON.stringify(params.role)}`)
    selector.role = role
  }
  const name = params.name ?? params.field
  if (params.name !== undefined && params.field !== undefined) {
    throw new Error('specify either name or field, not both')
  }
  if (name !== undefined) {
    if (!name.trim()) throw new Error('selector name must not be empty')
    selector.name = name
  }
  if (params.automation_id !== undefined) {
    if (!params.automation_id.trim()) throw new Error('automation_id must not be empty')
    selector.automation_id = params.automation_id
  }
  if (!Object.keys(selector).length) throw new Error(`expected ${usage}`)
  return { selector, params }
}

function splitSegments(source) {
  const segments = []
  let current = ''
  let inQuotes = false
  let escape = false
  for (let i = 0; i < source.length; i++) {
    const ch = source[i]
    if (escape) {
      current += ch
      escape = false
      continue
    }
    if (inQuotes && ch === '\\') {
      current += ch
      escape = true
      continue
    }
    if (ch === '"') {
      inQuotes = !inQuotes
      current += ch
      continue
    }
    if (ch === '\r' || ch === '\n' || (!inQuotes && ch === ';')) {
      if (ch === '\r' && source[i + 1] === '\n') i++
      segments.push(current)
      current = ''
      inQuotes = false
      continue
    }
    current += ch
  }
  segments.push(current)
  return segments
}

function parseCommand(command) {
  const [, name, rest = ''] = command.match(/^(\S+)(?:\s+([\s\S]*))?$/u)
  switch (name) {
    case 'move': {
      const [x, y, speed] = match(rest, `${point}(?:\\s+(${moveSpeed}))?`, 'move X,Y [instant|fast|normal|slow]')
      return [action(name, { ...xy(x, y), ...(speed ? { speed } : {}) })]
    }
    case 'click':
    case 'down':
    case 'up': {
      const [mouseButton, x, y] = match(rest, `(?:(${button})(?:\\s+|$))?(?:${point})?`,
        `${name} [left|right|middle] [X,Y]`)
      return [action(name, { button: mouseButton ?? 'left', ...xy(x, y) })]
    }
    case 'double_click':
      return [action(name, rest ? xy(...match(rest, point, 'double_click [X,Y]')) : {})]
    case 'scroll': {
      const values = match(rest, `(${coordinate})(?:\\s*,\\s*(${coordinate}))?`, 'scroll DY[,DX]')
      const scroll = (value, horizontal) => {
        const amount = integer(value)
        if (amount * 120 < -2147483648 || amount * 120 > 2147483647) throw new Error('scroll amount is out of range')
        return action('scroll', { amount, horizontal })
      }
      return values[1] === undefined ? [scroll(values[0], false)] : [scroll(values[0], false), scroll(values[1], true)]
    }
    case 'type':
      if (!rest) throw new Error('expected type TEXT')
      return [action('type_text', { text: rest })]
    case 'paste': {
      if (!rest) throw new Error('expected paste TEXT')
      const text = unquoteText(rest)
      if (!text) throw new Error('expected paste TEXT')
      return [action('paste_text', { text })]
    }
    case 'activate': {
      const usage = 'activate title="TITLE" | process="PROC" | hwnd=HWND'
      const params = parseKeyValues(rest.trim(), new Set(['title', 'process', 'hwnd']), usage)
      const args = {}
      if (params.title !== undefined) {
        if (!params.title.trim()) throw new Error('activate title must not be empty')
        args.title = params.title
      }
      if (params.process !== undefined) {
        if (!params.process.trim()) throw new Error('activate process must not be empty')
        args.process = params.process
      }
      if (params.hwnd !== undefined) {
        const h = integer(params.hwnd)
        if (h <= 0) throw new Error('activate hwnd must be positive')
        args.hwnd = h
      }
      if (!Object.keys(args).length) throw new Error(`expected ${usage}`)
      return [windowAction('activate', args)]
    }
    case 'hotkey': {
      const keys = rest.split('+').map(key => key.trim().toLowerCase())
      for (const key of keys) {
        if (!keyNames.has(key) && !/^(?:[a-z0-9]|f(?:[1-9]|1\d|2[0-4]))$/.test(key)) {
          throw new Error(`unknown hotkey key ${JSON.stringify(key)}`)
        }
      }
      return [action(name, { keys })]
    }
    case 'selection':
      return [action(name, { operation: match(rest, '(copy|cut|paste)', 'selection copy|cut|paste')[0] })]
    case 'invoke':
    case 'focus': {
      const usage = `${name} @obsN:eM | role=ROLE name="NAME"`
      const target = parseTargetAndParams(rest, new Set(['role', 'name', 'field', 'automation_id']), usage)
      if (target.element_id && Object.keys(target.params).length) {
        throw new Error(`unexpected extra parameters for ${name} @${target.element_id}`)
      }
      return [elementAction(name, target.element_id ? { element_id: target.element_id } : { selector: target.selector })]
    }
    case 'set_value': {
      const usage = 'set_value (@obsN:eM | field="NAME" | role=edit name="NAME") value="TEXT"'
      const target = parseTargetAndParams(rest, new Set(['role', 'name', 'field', 'automation_id', 'value']), usage)
      if (target.params.value === undefined) throw new Error(`expected value in ${usage}`)
      if (target.element_id) {
        const extra = Object.keys(target.params).filter(k => k !== 'value')
        if (extra.length) throw new Error(`unexpected parameter ${extra[0]} with @${target.element_id}`)
        return [elementAction('set_value', { element_id: target.element_id, value: target.params.value })]
      }
      return [elementAction('set_value', { selector: target.selector, value: target.params.value })]
    }
    case 'box': {
      const refMatch = rest.match(new RegExp(`^@(obs\\d+:e\\d+)(?:\\s+(${color}))?$`, 'u'))
      if (refMatch) {
        const [, element_id, value] = refMatch
        return [{ kind: 'annotate', arguments: { kind: 'box', element_id, ...(value && { color: value }) } }]
      }
      const [x, y, w, h, value] = match(rest, `${dimensions}(?:\\s+(${color}))?`, 'box (@obsN:eM | X,Y,W,H) [#RRGGBB]')
      const width = integer(w), height = integer(h)
      if (width <= 0 || height <= 0) throw new Error('box dimensions must be positive')
      return [{ kind: 'annotate', arguments: { kind: 'box', ...xy(x, y), width, height, ...(value && { color: value }) } }]
    }
    case 'text': {
      const refMatch = rest.match(new RegExp(`^@(obs\\d+:e\\d+)(?:\\s+(${color}))?\\s*:\\s*(.+)$`, 'u'))
      if (refMatch) {
        const [, element_id, value, text] = refMatch
        return [{ kind: 'annotate', arguments: { kind: 'text', element_id, text, ...(value && { color: value }) } }]
      }
      const [x, y, value, text] = match(rest, `${point}(?:\\s+(${color}))?\\s*:\\s*(.+)`, 'text (@obsN:eM | X,Y) [#RRGGBB]: TEXT')
      return [{ kind: 'annotate', arguments: { kind: 'text', ...xy(x, y), text, ...(value && { color: value }) } }]
    }
    case 'clear':
      match(rest, '', 'clear')
      return [{ kind: 'clear' }]
    case 'wait': {
      const ms = integer(match(rest, '(\\d+)', 'wait MS')[0])
      if (ms > 2147483647) throw new Error('wait duration is out of range')
      return [{ kind: 'wait', ms }]
    }
    default:
      throw new Error(`unknown command ${JSON.stringify(name)}`)
  }
}

export function parseDSL(source) {
  if (typeof source !== 'string') throw new TypeError('DSL must be a string')
  const commands = []
  for (const [index, segment] of splitSegments(source).entries()) {
    const command = segment.trim()
    if (!command) continue
    try {
      commands.push(...parseCommand(command))
    } catch (error) {
      throw new Error(`DSL command ${index + 1}: ${error.message}`, { cause: error })
    }
  }
  if (!commands.length) throw new Error('DSL contains no commands')
  return commands
}
