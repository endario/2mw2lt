import { test, expect } from './kit'
import { POINTER } from '../frames'
import { ARRIVES_MS, MARKER, SUMMARY, isWake } from '../wake'
import { eventOf } from '../surface'
import { world, line, begin, never, WAKE, TOOL } from './world'
import type { HoldPoll } from './world'

// The quiet wake: an idle session is woken by reading the marker, and by a prompt whenever that may
// not start a turn (documentation/steering/plans/quiet-wake/design.md §3).

// The same wake from an engine that ignores the two wording fields.
const BARE = `<task-notification>\n<summary>Stop hook feedback</summary>\n</task-notification>\n<system-reminder>\nStop hook blocking error from command "PostToolUse:Read": ${POINTER}\n\n</system-reminder>`
const OTHER = '<task-notification>\n<task-id>b1</task-id>\n<status>completed</status>\n<summary>Background command "x" completed (exit code 0)</summary>\n</task-notification>'
const NOTICE = { kind: 'task-notification' }

const typed = ($: any, text = 'hello') => $.prompt.submit({ text, origin: { kind: 'composer' } } as never)
const arrives = ($: any, text = WAKE, turnId?: string) => $.prompt.submit({ text, origin: NOTICE, ...(turnId ? { turnId } : {}) } as never)

// A session a person has typed into, then a frame.
async function framed($: any, on: any, before: (w: ReturnType<typeof world>) => unknown = () => undefined, options: object = {}, first: (w: ReturnType<typeof world>) => unknown = () => undefined) {
  let send!: () => void
  const w = world(on, { rounds: [{ lines: [new Promise<void>(r => { send = r }), line('f1', 'say', true)], code: 0, hold: never }], wakeArrives: false, ...options })
  first(w)
  await begin($)
  await w.clock.settle()
  await typed($)
  w.submits.length = 0
  await before(w)
  send()
  await w.clock.settle()
  return w
}

test('an idle session a person has typed into is woken by the marker, and by no prompt', async ($, on) => {
  const w = await framed($, on)
  expect(w.reads.map(p => p.endsWith(`/${MARKER}`))).toEqual([true])
  expect(await arrives($)).not.toHaveProperty('drop')
  await w.clock.advance(60_000)
  expect(w.submits).toEqual([POINTER])                   // the wake itself, and no prompt after it
  expect(w.reads.length).toBe(1)
})

test('a session nobody has prompted since the module loaded is woken by a prompt', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [line('f1', 'say', true)], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER])
  expect(w.reads).toEqual([])
})

test('after an aborted turn the pointer goes as a prompt, which the engine may refuse', async ($, on) => {
  const w = await framed($, on, async w => {
    await $.turn.start({ text: 'x', turnId: 't-1' } as never)
    await $.turn.complete({ turnId: 't-1', text: '', reason: 'aborted' } as never)
    w.submitDrops = true
  })
  expect(w.reads).toEqual([])
  expect(w.submits).toEqual([POINTER])
  expect(w.appends).toEqual([POINTER])
})

test('a Stop between the read and the wake drops the wake', async ($, on) => {
  const w = await framed($, on)
  await $.turn.complete({ turnId: 't-1', text: '', reason: 'aborted' } as never)
  expect(await arrives($)).toHaveProperty('drop')
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER])
})

test('after a dropped wake the frame is offered again once a person speaks', async ($, on) => {
  const w = await framed($, on)
  await $.turn.complete({ turnId: 't-1', text: '', reason: 'aborted' } as never)
  w.submitDrops = true
  expect(await arrives($)).toHaveProperty('drop')
  await w.clock.settle()
  expect(w.appends).toEqual([POINTER])
  w.submitDrops = false
  await typed($)
  await $.turn.start({ text: 'hello', turnId: 't-2' } as never)
  await $.turn.complete({ turnId: 't-2', text: '', reason: 'answer' } as never)
  await w.clock.advance(2_000)
  expect(w.reads.length).toBe(2)
})

test('a wake the engine holds for 17 seconds starts the turn, and no prompt is submitted', async ($, on) => {
  const w = await framed($, on)
  await w.clock.advance(17_000)
  expect(w.submits).toEqual([])
  expect(await arrives($)).not.toHaveProperty('drop')
  await w.clock.advance(2 * ARRIVES_MS)
  expect(w.submits).toEqual([POINTER])                   // the wake itself
})

test('a wake that never arrives gives way to one prompt', async ($, on) => {
  const w = await framed($, on)
  await w.clock.advance(ARRIVES_MS - 1_000)
  expect(w.submits).toEqual([])
  await w.clock.advance(3 * ARRIVES_MS)
  expect(w.submits).toEqual([POINTER])
})

// The engine draws a row for a wake that is dropped.
test('a wake that arrives after its prompt is not dropped, before the frame is read or after', async ($, on) => {
  const w = await framed($, on, () => undefined, { recording: `data: ${JSON.stringify({ kind: 'say', id: 'f1', text: 'one' })}\n` })
  await w.clock.advance(ARRIVES_MS + 1_000)
  expect(w.submits).toEqual([POINTER])
  expect(await arrives($)).not.toHaveProperty('drop')
  await $.turn.start({ text: 'woken', turnId: 't-1' } as never)
  await $.tool.call({ tool: TOOL } as never)
  await $.turn.complete({ turnId: 't-1', text: '', reason: 'answer' } as never)
  expect(await arrives($)).not.toHaveProperty('drop')
  await w.clock.advance(2 * ARRIVES_MS)
  expect([w.submits, w.reads.length]).toEqual([[POINTER, POINTER, POINTER], 1])  // the prompt and the two wakes
})

test('a refused read gives way to a prompt at once', async ($, on) => {
  const w = await framed($, on, w => { w.readDeny = 'no' })
  expect(w.submits).toEqual([POINTER])
})

test('a wake that does not arrive while a turn began waits for that turn to end', async ($, on) => {
  const w = await framed($, on)
  await $.turn.start({ text: 'x', turnId: 't-1' } as never)
  await w.clock.advance(ARRIVES_MS + 1_000)
  expect(w.submits).toEqual([])
  await $.turn.complete({ turnId: 't-1', text: '', reason: 'answer' } as never)
  await w.clock.advance(2_000)
  expect(w.reads.length).toBe(2)
})

test('a wake that lands in a running turn goes on, and is offered again if it went unread', async ($, on) => {
  const w = await framed($, on)
  await $.turn.start({ text: 'x', turnId: 't-1' } as never)
  expect(await arrives($, WAKE, 't-1')).not.toHaveProperty('drop')
  await $.turn.complete({ turnId: 't-1', text: '', reason: 'answer' } as never)
  await w.clock.advance(2_000)
  expect(w.reads.length).toBe(2)
})

test('a prompt the engine took from the module lets the next frame wake quietly', async ($, on) => {
  let send!: () => void
  const w = world(on, { wakeArrives: false, rounds: [{ lines: [line('f1', 'say', true), new Promise<void>(r => { send = r }), line('f2', 'say', true)], code: 0, hold: never }],
    recording: `data: ${JSON.stringify({ kind: 'say', id: 'f1', text: 'one' })}\n` })
  await begin($)
  await w.clock.settle()
  expect([w.submits, w.reads.length]).toEqual([[POINTER], 0])
  await $.turn.start({ text: 'woken', turnId: 't-1' } as never)
  await $.tool.call({ tool: TOOL } as never)
  await $.turn.complete({ turnId: 't-1', text: '', reason: 'answer' } as never)
  send()
  await w.clock.settle()
  expect([w.submits, w.reads.length]).toEqual([[POINTER], 1])
})

// A session whose agent hands it a frame, then says another process now writes the conversation.
const held: HoldPoll = { status: 200, text: JSON.stringify({ held: { hold_id: 'h-1', session: 's1', provider_session: 'ps-1', runtime: 'claude:n:r', frames: '/ws/f' }, frames: [] }) }
const frames = (f: unknown): HoldPoll => ({ status: 200, text: JSON.stringify({ frames: [f] }) })
async function fencing($: any, on: any) {
  let frame!: (p: HoldPoll) => void, fence!: (p: HoldPoll) => void
  const w = world(on, { agent: true, holdRoute: true, wakeArrives: false,
    holdPolls: [held, new Promise<HoldPoll>(r => { frame = r }), new Promise<HoldPoll>(r => { fence = r }), new Promise<HoldPoll>(() => {})] })
  await begin($)
  await w.clock.settle()
  await typed($)
  w.submits.length = 0
  return { w, frame: () => frame(frames({ id: 'f1', kind: 'say', wakes: true })), fence: () => fence(frames({ id: null, kind: 'closed', wakes: true, why: 'fenced' })) }
}

test('a fence raised between the read and the wake stops the wake, and nothing is written', async ($, on) => {
  const { w, frame, fence } = await fencing($, on)
  frame()
  await w.clock.settle()
  expect(w.reads.length).toBe(1)
  fence()
  await w.clock.settle()
  expect(await arrives($)).toHaveProperty('drop')
  await w.clock.advance(2 * ARRIVES_MS)
  expect([w.submits, w.appends]).toEqual([[], []])
})

test('a fenced session is not woken for the pointer its turn still owes', async ($, on) => {
  const { w, frame, fence } = await fencing($, on)
  await $.turn.start({ text: 'busy', turnId: 't-1' } as never)
  frame()
  await w.clock.settle()
  fence()
  await w.clock.settle()
  await $.turn.complete({ turnId: 't-1', text: '', reason: 'answer' } as never)
  await w.clock.advance(3_000)
  expect(w.reads).toEqual([])
})

test('a session whose model proof is refused is not woken', async ($, on) => {
  const accepted = (launch: string) => JSON.stringify({ launch, model: 'claude-test' })
  const w = await framed($, on, w => { w.files.set('/proof/accepted.json', accepted('another')) }, {
    proofEnv: { STEERING_MODEL_PROOF: '/proof', STEERING_MODEL_PROOF_LAUNCH: 'launch-1', STEERING_MODEL_PROOF_DEADLINE: '2000000' },
  }, w => { w.files.set('/proof/accepted.json', accepted('launch-1')) })
  expect([w.reads, w.submits]).toEqual([[], []])
  expect(w.logs.some(l => l.includes('no quiet wake: the model proof'))).toBe(true)
})

test('a wake a reload cut off is offered again when the hold is next admitted', async ($, on) => {
  let send!: () => void
  const admitted = JSON.stringify({ id: null, kind: 'held', wakes: false, hold: 'h1' }) + '\n'
  const w = world(on, { wakeArrives: false, rounds: [
    { lines: [admitted, new Promise<void>(r => { send = r }), line('f1', 'say', true)], code: 0, hold: never },
    { lines: [admitted], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  await typed($)
  w.submits.length = 0
  send()
  await w.clock.settle()
  expect([w.reads.length, w.submits]).toEqual([1, []])
  await begin($)
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER])
})

test('the live view draws the wake as the plugin\'s pointer, and another notification as the engine\'s', async () => {
  const at = (text: string) => eventOf({ door: 'prompt', origin: NOTICE } as never, { uuid: 'u1', message: { type: 'user', content: [{ type: 'text', text }] } } as never) as any
  expect(at(WAKE).row).toEqual({ id: 'u1', role: 'user', origin: 'plugin', blocks: [{ type: 'text', text: POINTER }] })
  expect(at(OTHER).row.origin).toBe('engine')
})

test('only the module\'s own wake is one, with the engine\'s wording or its own', async () => {
  expect(isWake(NOTICE, WAKE)).toBe(true)
  expect(isWake(NOTICE, BARE)).toBe(true)
  expect(isWake(NOTICE, OTHER)).toBe(false)
  expect(isWake(NOTICE, `${OTHER}\n${POINTER}`)).toBe(false)
  expect(isWake({ kind: 'composer' }, WAKE)).toBe(false)
})

test('another task\'s notification is never dropped', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(await arrives($, OTHER)).not.toHaveProperty('drop')
})

const row = (text: string, kind = 'task-notification', surface = 'terminal') =>
  ({ plugin: '2mw2lt', surface, component: 'UserMessage', props: { text, origin: { kind }, isExpanded: false } }) as never
const isEmptyBox = (t: any) => t?.type === 'Box' && (t.props?.children === undefined || t.props.children.length === 0)

test('the wake\'s line draws nothing, and every other row is drawn', async $ => {
  for (const [at, hidden] of [[row(SUMMARY), true], [row(SUMMARY, 'task-notification', 'vscode'), true], [row(SUMMARY, 'composer'), false],
    [row('Background command "x" completed (exit code 0)'), false], [row(`${SUMMARY} and more`), false]] as const) {
    const ui = await $.ui.mount(at)
    expect(isEmptyBox(await ui.drawn())).toBe(hidden)
    await ui.unmount()
  }
})
