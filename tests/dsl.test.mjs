import assert from 'node:assert/strict'
import test from 'node:test'
import { parseDSL } from '../lib/dsl.js'

const action = (method, args) => ({ kind: 'action', method, arguments: args })
const elementAction = (method, args) => ({ kind: 'element_action', method, arguments: args })
const windowAction = (method, args) => ({ kind: 'window_action', method, arguments: args })

test('desktop actions parse into companion arguments', () => {
  assert.deepEqual(parseDSL('move -10, 20; click; click right -5,+7\r\ndouble_click 0,1\n' +
    'down middle; up 3,4; scroll -2, 3; type 你好 world!; hotkey Ctrl+Shift+F12; selection paste'), [
    action('move', { x: -10, y: 20 }),
    action('click', { button: 'left' }),
    action('click', { button: 'right', x: -5, y: 7 }),
    action('double_click', { x: 0, y: 1 }),
    action('down', { button: 'middle' }),
    action('up', { button: 'left', x: 3, y: 4 }),
    action('scroll', { amount: -2, horizontal: false }),
    action('scroll', { amount: 3, horizontal: true }),
    action('type_text', { text: '你好 world!' }),
    action('hotkey', { keys: ['ctrl', 'shift', 'f12'] }),
    action('selection', { operation: 'paste' }),
  ])
  assert.deepEqual(parseDSL('double_click; scroll 0; down; up right; selection copy; selection cut'), [
    action('double_click', {}), action('scroll', { amount: 0, horizontal: false }),
    action('down', { button: 'left' }), action('up', { button: 'right' }),
    action('selection', { operation: 'copy' }), action('selection', { operation: 'cut' }),
  ])
  assert.deepEqual(parseDSL('move 100,200 fast; move 300,400 instant; move 500,600 slow'), [
    action('move', { x: 100, y: 200, speed: 'fast' }),
    action('move', { x: 300, y: 400, speed: 'instant' }),
    action('move', { x: 500, y: 600, speed: 'slow' }),
  ])
})

test('semantic UIA element commands parse element refs, selectors, and quoted semicolons', () => {
  assert.deepEqual(parseDSL(
    'invoke @obs288:e07; focus @obs288:e02\n' +
    'set_value @obs288:e02 value="a;b \\"quoted\\""; ' +
    'set_value field="File name" value="report.xlsx"; ' +
    'invoke role=button name="保存 (Save)"; focus role=edit automation_id=SearchBox',
  ), [
    elementAction('invoke', { element_id: 'obs288:e07' }),
    elementAction('focus', { element_id: 'obs288:e02' }),
    elementAction('set_value', { element_id: 'obs288:e02', value: 'a;b "quoted"' }),
    elementAction('set_value', { selector: { name: 'File name' }, value: 'report.xlsx' }),
    elementAction('invoke', { selector: { role: 'button', name: '保存 (Save)' } }),
    elementAction('focus', { selector: { role: 'edit', automation_id: 'SearchBox' } }),
  ])
})

test('cross-window activate and atomic paste commands parse cleanly', () => {
  assert.deepEqual(parseDSL(
    'activate title="Antigravity"; activate process="Code.exe"; activate hwnd=12345\n' +
    'paste "第一行\\n第二行; 保留分号"; paste plain hello',
  ), [
    windowAction('activate', { title: 'Antigravity' }),
    windowAction('activate', { process: 'Code.exe' }),
    windowAction('activate', { hwnd: 12345 }),
    action('paste_text', { text: '第一行\n第二行; 保留分号' }),
    action('paste_text', { text: 'plain hello' }),
  ])
})

test('annotation, clear, and wait commands', () => {
  assert.deepEqual(parseDSL('\n box -100,0,40,20 #aB01Ff; text 1,2: label: 中文\nclear; wait 0; wait 10;'), [
    { kind: 'annotate', arguments: { kind: 'box', x: -100, y: 0, width: 40, height: 20, color: '#aB01Ff' } },
    { kind: 'annotate', arguments: { kind: 'text', x: 1, y: 2, text: 'label: 中文' } },
    { kind: 'clear' }, { kind: 'wait', ms: 0 }, { kind: 'wait', ms: 10 },
  ])
  assert.deepEqual(parseDSL('text 0,0 #ff0000: Note;box 1,2,3,4'), [
    { kind: 'annotate', arguments: { kind: 'text', x: 0, y: 0, color: '#ff0000', text: 'Note' } },
    { kind: 'annotate', arguments: { kind: 'box', x: 1, y: 2, width: 3, height: 4 } },
  ])
})

test('strict grammar rejects malformed commands with a segment number', () => {
  for (const invalid of [
    'move', 'move 1.5,2', 'move 1,2,3', 'move 1,2 warp', 'move 9007199254740992,0', 'click x1', 'click right 1',
    'click left1,2', 'down right junk', 'up 1,2 extra', 'double_click right', 'scroll 1.5', 'scroll 1,2,3',
    'scroll 19000000', 'type', 'hotkey Ctrl++A', 'hotkey Ctrl+F25', 'hotkey xpto', 'selection delete',
    'box 1,2,0,3', 'box 1,2,3,-1', 'box 1,2,3,4 red', 'text 1,2: ', 'text 1,2 label',
    'text 1,2 #xyzxyz: label', 'clear extra', 'wait -1', 'wait 1.2', 'wait 2147483648', 'launch app',
    'invoke', 'invoke @bad:id', 'invoke @obs1:e1 extra=1', 'invoke role=spaceship name="Go"',
    'focus name=""', 'set_value @obs1:e1', 'set_value field="File" name="Dup" value="x"',
    'set_value field="File" value="unterminated',
    'activate', 'activate hwnd=0', 'activate title=""', 'paste', 'paste ""',
  ]) {
    assert.throws(() => parseDSL(`wait 0;${invalid}`), /DSL command 2:/, invalid)
  }
  assert.throws(() => parseDSL(' ;\n '), /no commands/)
  assert.throws(() => parseDSL(null), /must be a string/)
})

test('semantic box and text annotation commands target UIA element refs', () => {
  assert.deepEqual(parseDSL('box @obs3:e05 #22d3ee; text @obs3:e05 #22d3ee: 记事本编辑区'), [
    { kind: 'annotate', arguments: { kind: 'box', element_id: 'obs3:e05', color: '#22d3ee' } },
    { kind: 'annotate', arguments: { kind: 'text', element_id: 'obs3:e05', color: '#22d3ee', text: '记事本编辑区' } },
  ])
})
