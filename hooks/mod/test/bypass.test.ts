import type { On } from 'claude-code'
import { test, expect } from 'claude-code/testing'
import { unansweredFrames, framesCalls, bypassTurn, bypassSay, POINTER } from '../frames'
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

const call = (id: string) => ({ role: 'assistant', content: [{ type: 'tool_use', id, name: TOOL, input: {} }] })
const result = (id: string) => ({ role: 'user', content: [{ type: 'tool_result', tool_use_id: id, is_error: true, content: 'no hook answered this call' }] })

test('a frames call with a result that no hook of the plugin answered is one it missed', () => {
  const messages = [call('old'), result('old'), call('mine'), result('mine'), call('missed'), result('missed'), call('running')]
  expect(unansweredFrames(messages, new Set(['old']), new Set(['mine']))).toEqual(['missed'])
  expect(framesCalls(messages)).toEqual(['old', 'mine', 'missed', 'running'])
  expect(unansweredFrames([{ role: 'assistant', content: [{ type: 'tool_use', id: 'x', name: 'Bash' }] }, result('x')], new Set(), new Set())).toEqual([])
})

// The world's transcript, as the engine answers `$.session.messages`, and the engine's own answer to
// a frames call that reached no hook of the plugin.
function engine(on: On) {
  const t = { messages: [] as unknown[] }
  on('session.messages', async () => ({ value: t.messages }) as never)
  on('tool.call', { tool: TOOL }, async () => ({ result: 'no hook answered this call', isError: true }) as never)
  return t
}

const says = (w: { runs: string[][] }) => w.runs.filter(argv => String(argv[1]).endsWith('/steering/enroll/say.py'))
const claimed = (w: { files: Map<string, string> }) => JSON.parse(w.files.get(CLAIM_PATH) ?? '{}').hold

test('a frames call answered past the plugin lets the stream go, and tells the session and the seat', { plugins: [policy] }, async ($, on) => {
  const w = world(on, { rounds: [{ lines: [line('f1', 'say', true)], code: 0, hold: never }], recording: 'data: {"kind":"say","id":"f1"}\n' })
  const t = engine(on)
  await begin($)
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER])
  await $.turn.start({ text: POINTER, turnId: 't-1' } as never)
  await $.tool.call({ tool: TOOL } as never)
  t.messages = [call('tu1'), result('tu1')]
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
  t.messages = [call('tu1'), result('tu1')]
  await $.turn.complete({ turnId: 't-1', text: 'done', answer: 'done', reason: 'answer' } as never)
  await w.clock.advance(120_000)
  expect(w.submits).toEqual([bypassTurn('s1', FRAME_PATH, ['e1'])])   // no second pointer into the same refusal
})

test('a frames call the transcript held before the hold started is not one the plugin missed', { plugins: [policy] }, async ($, on) => {
  const w = world(on, { rounds: [{ lines: [line('f1', 'say', true)], code: 0, hold: never }] })
  const t = engine(on)
  t.messages = [call('before'), result('before')]   // a resumed transcript: another process answered it
  await begin($)
  await w.clock.settle()
  await $.turn.start({ text: POINTER, turnId: 't-1' } as never)
  await $.turn.complete({ turnId: 't-1', text: 'done', answer: 'done', reason: 'answer' } as never)
  await w.clock.advance(120_000)
  expect(w.submits).toEqual([POINTER])
  expect(says(w)).toEqual([])
  expect(claimed(w)?.state).not.toBe('stopped')
})

test('a frames call the plugin answered keeps its stream', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [line('f1', 'say', true)], code: 0, hold: never }], recording: 'data: {"kind":"say","id":"f1"}\n' })
  const t = engine(on)
  await begin($)
  await w.clock.settle()
  await $.turn.start({ text: POINTER, turnId: 't-1' } as never)
  await $.tool.call({ tool: TOOL, tool_use_id: 'tu1' } as never)
  t.messages = [call('tu1'), result('tu1')]
  await $.turn.complete({ turnId: 't-1', text: 'done', answer: 'done', reason: 'answer' } as never)
  await w.clock.advance(120_000)
  expect(w.submits).toEqual([POINTER])
  expect(says(w)).toEqual([])
})
