import type { On } from 'claude-code'
import { test, expect } from 'claude-code/testing'
import { unansweredFrames, framesCalls, stampFramesResult, framesResultStamped, bypassTurn, bypassSay, POINTER } from '../frames'
import { world, line, begin, never, TOOL, CLAIM_PATH, FRAME_PATH } from './world'

// #11390: an organization's policy mod, seated above the person's plugins, continues a call past
// them with next.to. This one does it to the frames tool alone, as the incident's did.
const policy = {
  name: 'policy',
  tier: 'prepend' as const,
  register(on: On) {
    on('tool.call', { tool: 'mcp__2mw2lt__frames' }, ($, e, next) => next.to(e, 'append'))
  },
}

const STAMP = '2mw2lt frames result {"claim":"ps-1"}'
const stampedText = (text: string) => `${text}\n\n${STAMP}`
const call = (id: string) => ({ role: 'assistant', content: [{ type: 'tool_use', id, name: TOOL, input: {} }] })
const result = (id: string, content = 'no hook answered this call', isError = true) => ({ role: 'user', content: [{ type: 'tool_result', tool_use_id: id, is_error: isError, content }] })
const stampedResult = (id: string, text = 'Nothing is waiting.') => result(id, stampedText(text), false)

test('a frames result stamp names the plugin and carries its claim id', () => {
  const stamped = stampFramesResult('Nothing is waiting.', 'ps-1')
  expect(stamped).toBe(stampedText('Nothing is waiting.'))
  expect(framesResultStamped(stamped)).toBe(true)
  expect(framesResultStamped([{ type: 'text', text: stamped }])).toBe(true)
  expect(framesResultStamped('no hook answered this call')).toBe(false)
  expect(framesResultStamped(stampFramesResult('Nothing is waiting.', ''))).toBe(true)
})

test('a frames call answered past the plugin after the hold started is one it missed', () => {
  const baseline = new Set(['before'])
  const messages = [call('before'), result('before'), call('mine'), stampedResult('mine'), call('missed'), result('missed'), call('running')]
  expect(framesCalls(messages)).toEqual(['before', 'mine', 'missed', 'running'])
  expect(unansweredFrames(messages, baseline)).toEqual(['missed'])
  expect(unansweredFrames(messages.slice(0, 2), baseline)).toEqual([])
  expect(unansweredFrames([{ role: 'assistant', content: [{ type: 'tool_use', id: 'x', name: 'Bash' }] }, result('x')], baseline)).toEqual([])
  // The first call of a new session is after the hold's empty baseline, so the bypass is caught there too.
  expect(unansweredFrames([call('first'), result('first')], new Set())).toEqual(['first'])
})

test('a stamped answer is believed even when the hold-start baseline does not hold its call', () => {
  expect(unansweredFrames([call('mine'), stampedResult('mine')], new Set())).toEqual([])
})

test('a stamped answer is read through the transcript result blocks the API carries', () => {
  const wrapped = { role: 'user', content: [{ type: 'tool_result', tool_use_id: 'mine', content: [{ type: 'text', text: stampedText('Nothing is waiting.') }] }] }
  expect(unansweredFrames([call('mine'), wrapped, call('missed'), result('missed')], new Set())).toEqual(['missed'])
})

// The world's transcript, as the engine answers `$.session.messages`, and the engine's own answer to
// a frames call that reached no hook of the plugin.
function engine(on: On) {
  const t = { messages: [] as unknown[] }
  // `last` keeps the final n messages, as the engine's does.
  on('session.messages', async (_$, e) => ({ value: typeof e.last === 'number' ? t.messages.slice(-e.last) : t.messages }) as never)
  on('tool.call', { tool: TOOL }, async () => ({ result: 'no hook answered this call', isError: true }) as never)
  return t
}

const says = (w: { runs: string[][] }) => w.runs.filter(argv => String(argv[1]).endsWith('/steering/enroll/say.py'))
const claimed = (w: { files: Map<string, string> }) => JSON.parse(w.files.get(CLAIM_PATH) ?? '{}').hold

test("a frames call answered past the plugin from the session's first call lets the stream go, and tells the session and the seat", { plugins: [policy] }, async ($, on) => {
  const w = world(on, { rounds: [{ lines: [line('f1', 'say', true)], code: 0, hold: never }], recording: 'data: {"kind":"say","id":"f1"}\n' })
  const t = engine(on)
  await begin($)
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER])
  await $.turn.start({ text: POINTER, turnId: 't-1' } as never)
  await $.tool.call({ tool: TOOL } as never)
  t.messages = [...t.messages, call('tu1'), result('tu1')]
  await $.turn.complete({ turnId: 't-1', text: 'done', answer: 'done', reason: 'answer' } as never)
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER, bypassTurn('s1', FRAME_PATH, ['f1'])])
  expect(w.submits[1]).toContain(FRAME_PATH)       // what the plugin was handed is read from its recording
  // --ask: the brain is owed a turn for a session that cannot read its frames.
  expect(says(w).map(argv => argv.slice(2))).toEqual([['--provider', 'claude', '--provider-session', 'ps-1', '--ask', 's1', bypassSay('s1', 1)]])
  expect(claimed(w)).toMatchObject({ state: 'stopped', arm: true })
  await w.clock.advance(300_000)
  expect(w.spawns.length).toBe(1)                  // let go, and not held again by the plugin
  expect(says(w).length).toBe(1)                   // told once
})

test('a pointer appended into the turn that was passed by is not sent again once the stream is let go', { plugins: [policy] }, async ($, on) => {
  let arrive!: () => void
  const gate = new Promise<void>(r => { arrive = r })
  const w = world(on, { rounds: [{ lines: [gate, line('e1', 'envelope', true)], code: 0, hold: never }] })
  const t = engine(on)
  await begin($)
  await w.clock.settle()
  await $.turn.start({ text: 'working', turnId: 't-1' } as never)
  arrive()
  await w.clock.settle()
  expect(w.appends).toEqual([POINTER])
  await $.tool.call({ tool: TOOL } as never)
  t.messages = [...t.messages, call('tu1'), result('tu1')]
  await $.turn.complete({ turnId: 't-1', text: 'done', answer: 'done', reason: 'answer' } as never)
  await w.clock.advance(120_000)
  expect(w.submits).toEqual([bypassTurn('s1', FRAME_PATH, ['e1'])])   // no second pointer into the same refusal
})

test('frames results already in the transcript when the hold starts are not flagged', { plugins: [policy] }, async ($, on) => {
  const w = world(on, { rounds: [{ lines: [line('f1', 'say', true)], code: 0, hold: never }] })
  const t = engine(on)
  t.messages = [call('before'), result('before')]   // a transcript from before results were stamped
  await begin($)
  await w.clock.settle()
  await $.turn.start({ text: POINTER, turnId: 't-1' } as never)
  await $.turn.complete({ turnId: 't-1', text: 'done', answer: 'done', reason: 'answer' } as never)
  await w.clock.advance(120_000)
  expect(w.submits).toEqual([POINTER])
  expect(says(w)).toEqual([])
  expect(claimed(w)?.state).not.toBe('stopped')
})

test('a frames result before the hold and a stamped answer after it are not flagged', { plugins: [policy] }, async ($, on) => {
  const w = world(on, { rounds: [{ lines: [line('f1', 'say', true)], code: 0, hold: never }] })
  const t = engine(on)
  t.messages = [call('before'), result('before')]
  await begin($)
  t.messages = [...t.messages, call('mine'), stampedResult('mine')]
  await w.clock.settle()
  await $.turn.start({ text: POINTER, turnId: 't-1' } as never)
  await $.turn.complete({ turnId: 't-1', text: 'done', answer: 'done', reason: 'answer' } as never)
  await w.clock.advance(120_000)
  expect(w.submits).toEqual([POINTER])
  expect(says(w)).toEqual([])
  expect(claimed(w)?.state).not.toBe('stopped')
})

// #12021's window regression is replaced by the stronger fact: a stamped answer is this plugin's
// however many messages back it sits, and a reloaded process needs no memory of having answered it.
test('a stamped frames answer an earlier process left is believed with empty memory, however far back', { plugins: [policy] }, async ($, on) => {
  const w = world(on, { rounds: [{ lines: [line('f1', 'say', true)], code: 0, hold: never }] })
  const t = engine(on)
  const filler = Array.from({ length: 300 }, () => ({ role: 'user', content: 'working' }))
  await begin($)
  t.messages = [call('old'), stampedResult('old'), ...filler]
  await w.clock.settle()
  await $.turn.start({ text: POINTER, turnId: 't-1' } as never)
  await $.turn.complete({ turnId: 't-1', text: 'done', answer: 'done', reason: 'answer' } as never)
  await w.clock.advance(120_000)
  expect(w.submits).toEqual([POINTER])
  expect(says(w)).toEqual([])
  expect(claimed(w)?.state).not.toBe('stopped')
})

test('a frames answer carries the stamp even when nothing is waiting', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  engine(on)
  await begin($)
  await w.clock.settle()
  const got = await $.tool.call({ tool: TOOL } as never)
  expect((got as { result?: string }).result).toBe(stampedText('Nothing is waiting.'))
})

test('a frames refusal carries the stamp', async ($, on) => {
  const id = 'bb48a465-45e5-4e38-85c8-2223890d4f47'
  const w = world(on, {
    rounds: [{ lines: [line(id, 'say', true)], code: 0, hold: never }],
    recording: `data: ${JSON.stringify({ kind: 'say', id, directive: 'edaed9f7-42bd-479a-baa9-ddc2d4fdffba', text: 'answer me' })}\n`,
  })
  w.leaseOut.push('refused: seat-generation-stale')
  engine(on)
  await begin($)
  await w.clock.settle()
  const got = await $.tool.call({ tool: TOOL } as never)
  expect((got as { deny?: string }).deny).toContain('seat-generation-stale')
  expect((got as { deny?: string }).deny).toContain(STAMP)
})

test('a frames call the plugin answered keeps its stream', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [line('f1', 'say', true)], code: 0, hold: never }], recording: 'data: {"kind":"say","id":"f1"}\n' })
  const t = engine(on)
  await begin($)
  await w.clock.settle()
  await $.turn.start({ text: POINTER, turnId: 't-1' } as never)
  const got = await $.tool.call({ tool: TOOL, tool_use_id: 'tu1' } as never)
  expect((got as { result?: string }).result).toContain(STAMP)
  t.messages = [call('tu1'), stampedResult('tu1', '{"kind":"say","id":"f1"}')]
  await $.turn.complete({ turnId: 't-1', text: 'done', answer: 'done', reason: 'answer' } as never)
  await w.clock.advance(120_000)
  expect(w.submits).toEqual([POINTER])
  expect(says(w)).toEqual([])
})
