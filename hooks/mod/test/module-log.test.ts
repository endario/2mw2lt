import type { On } from 'claude-code'
import { test, expect } from 'claude-code/testing'
import { moduleLine, MODULE_LINE_MAX, POINTER } from '../frames'
import { world, line, begin, never } from './world'

// The module's debug lines are kept in the agent's own log, keyed by session (#10658): a launched
// session runs with debug logging off, so they went nowhere, and a sandbox's config dir, holding any
// debug log, goes with its image when the session is retired.

const inform = (id: string) => JSON.stringify({ id, kind: 'say', wakes: true, inform: true }) + '\n'
const told = (w: { fetches: { url: string; method: string; headers: Record<string, string> }[] }) =>
  w.fetches.filter(f => f.url.endsWith('/steering/module/log'))

test('a module line is sent whole where it is short, and cut where it is not', async () => {
  expect(moduleLine('2mw2lt: pointer covers 1 inform')).toBe('2mw2lt: pointer covers 1 inform')
  const long = `2mw2lt: appends "${'x'.repeat(9000)}"`
  const sent = moduleLine(long)
  expect(sent.length).toBe(MODULE_LINE_MAX + 1)
  expect(sent.endsWith('…')).toBe(true)
  expect(long.startsWith(sent.slice(0, -1))).toBe(true)
})

const pointed = (w: { logs: string[]; moduleLog: { line: string }[] }) => w.moduleLog.find(m => m.line === '2mw2lt: pointer covers 1 inform')

test('every debug line is kept by the agent, keyed by the session and its harness session', async ($, on) => {
  const w = world(on, { agent: true, rounds: [{ lines: [inform('q1'), line('f1', 'say', true), line('f2', 'say', true)], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER])
  expect(w.logs.filter(text => text.startsWith('2mw2lt: pointer covers'))).toEqual(['2mw2lt: pointer covers 1 inform'])
  // Each line the module wrote to its debug log was sent, as it wrote it.
  expect(w.moduleLog.map(m => m.line)).toEqual(w.logs)
  expect(pointed(w)?.session).toBe('s1')
  expect(pointed(w)?.producer).toBe('ps-1')
  // On the agent's key, as its other posts are.
  expect(told(w).length).toBe(w.logs.length)
  expect(told(w).every(f => f.method === 'POST' && f.headers['X-Steering-Agent-Key'] === 'agent-key')).toBe(true)
})

// A sandboxed launch's cage is denied the agent's key (#10265): its lines ride the bearer its agent
// minted for this launch, as its hold does, and never send a key beside it.
test('a sandboxed launch keeps its lines on its bearer, with no agent key', async ($, on) => {
  const bearer = 'launch-bearer-stand-in'
  const file = '/agent/launch-frames/0123/bearer'   // its agent keeps it there, never the environment (#11546)
  const w = world(on, { agent: true, proofEnv: { STEERING_LAUNCH_BEARER_FILE: file }, rounds: [{ lines: [line('f1', 'say', true)], code: 0, hold: never }] })
  w.files.set(file, bearer + '\n')
  w.agentKey = undefined
  await begin($)
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER])
  expect(w.moduleLog.length).toBeGreaterThan(0)
  expect(told(w).every(f => f.headers['Authorization'] === `Bearer ${bearer}` && f.headers['X-Steering-Agent-Key'] === undefined)).toBe(true)
})

// The pointer went in, the lines reached the debug log, and each was sent for the agent to refuse.
async function droppedButCarriedOn($: any, on: On, answer: number | 'throw') {
  const w = world(on, { agent: true, moduleLogStatus: answer, rounds: [{ lines: [line('f1', 'say', true)], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER])
  expect(w.logs.length).toBeGreaterThan(0)
  expect(w.moduleLog.length).toBe(w.logs.length)
}

// Each line is its own request, and two sent together can be kept the other way about: the module
// sends them one at a time, in the order it wrote them.
test('lines are sent one at a time, in the order the module wrote them', async ($, on) => {
  const w = world(on, { agent: true, rounds: [{ lines: [inform('q1'), line('f1', 'say', true), line('f2', 'say', true)], code: 0, hold: never }] })
  let release!: () => void
  w.moduleLogGate = new Promise<void>(resolve => { release = resolve })
  await begin($)
  await w.clock.settle()
  expect(w.logs.length).toBeGreaterThan(1)
  // The first line's request is out and unanswered, and no second is sent beside it.
  expect(told(w).length).toBe(1)
  expect(w.moduleLog).toEqual([])
  release()
  await w.clock.settle()
  expect(w.moduleLog.map(m => m.line)).toEqual(w.logs)
})

test('a line the agent could not be reached for is dropped, and the session goes on', async ($, on) => {
  await droppedButCarriedOn($, on, 'throw')
})

test('a line an agent older than the route answers 404 is dropped, and the session goes on', async ($, on) => {
  await droppedButCarriedOn($, on, 404)
})

test('a line the agent answers 500 is dropped, and the session goes on', async ($, on) => {
  await droppedButCarriedOn($, on, 500)
})

// A refused credential is not read as no agent, and is read again: the next line is sent on the key
// as it stands then. The session holds no stream here, so only its debug lines ask for the agent,
// and no other path's reading can stand in for this one.
test('after a refused credential the next line is sent on the agent as it is read again', async ($, on) => {
  const w = world(on, { agent: true, commandList: true, enrolled: false, moduleLogStatus: 401, rounds: [{ lines: [], code: 0, hold: never }] })
  let release!: () => void
  w.moduleLogGate = new Promise<void>(resolve => { release = resolve })
  await begin($)
  await w.clock.settle()
  const lines = () => w.logs.filter(l => l.startsWith('2mw2lt: the enrolment lookup exited 4')).length
  w.sessionLookupCode = 4
  w.connected = '1791854530.9'
  await $.tool.call({ tool: 'Bash', command: 'ls' } as never)
  await w.clock.settle()
  // The first line's request is out on the key as the file held it, and the agent was asked for once.
  expect(lines()).toBe(1)
  expect(told(w).length).toBe(1)
  expect(told(w)[0].headers['X-Steering-Agent-Key']).toBe('agent-key')
  expect(w.envReads).toBe(1)
  w.agentKey = 'agent-key-rotated'
  release()
  await w.clock.settle()
  // The request was answered 401: the agent is read again for the next line, which goes on the new key.
  await $.tool.call({ tool: 'Bash', command: 'ls' } as never)
  await w.clock.settle()
  expect(lines()).toBe(2)
  expect(told(w).length).toBe(2)
  expect(w.envReads).toBe(2)
  expect(told(w)[1].headers['X-Steering-Agent-Key']).toBe('agent-key-rotated')
})

test('with no agent to reach, a line is sent nowhere, and the agent is asked for once', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  const lines = w.logs.length
  expect(lines).toBeGreaterThan(0)
  expect(w.moduleLog).toEqual([])
  const asked = w.envReads
  // More lines, each from the enrolment lookup failing on a connect record the session reads.
  w.sessionLookupCode = 4
  w.connected = '1791854530.9'
  for (let n = 0; n < 3; n++) {
    await $.tool.call({ tool: 'Bash', command: 'ls' } as never)
    await w.clock.settle()
  }
  expect(w.logs.filter(l => l.startsWith('2mw2lt: the enrolment lookup exited 4')).length).toBe(3)
  expect(w.moduleLog).toEqual([])
  expect(w.envReads).toBe(asked)
})
