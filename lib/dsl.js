// Parsed commands map directly to companion requests, except local waits.
const coordinate = '[+-]?\\d+'
const point = `(${coordinate})\\s*,\\s*(${coordinate})`
const dimensions = `${point}\\s*,\\s*(${coordinate})\\s*,\\s*(${coordinate})`
const color = '#[0-9a-fA-F]{6}'
const button = 'left|right|middle'
const moveSpeed = 'instant|fast|normal|slow'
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
    case 'box': {
      const [x, y, w, h, value] = match(rest, `${dimensions}(?:\\s+(${color}))?`, 'box X,Y,W,H [#RRGGBB]')
      const width = integer(w), height = integer(h)
      if (width <= 0 || height <= 0) throw new Error('box dimensions must be positive')
      return [{ kind: 'annotate', arguments: { kind: 'box', ...xy(x, y), width, height, ...(value && { color: value }) } }]
    }
    case 'text': {
      const [x, y, value, text] = match(rest, `${point}(?:\\s+(${color}))?\\s*:\\s*(.+)`, 'text X,Y [#RRGGBB]: TEXT')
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
  for (const [index, segment] of source.split(/\r\n|\r|\n|;/u).entries()) {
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
