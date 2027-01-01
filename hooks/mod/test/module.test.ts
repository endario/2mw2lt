import type { On } from 'claude-code'
import { register, WAITS } from '../register'
import { test, expect } from './kit'
import { lines, atLeast, pick, lacking, unrecorded, invokes, retryDelay, lifecycle, nextSeat, asksSeat, seatCall, seatSchema, entryRefusal, framesEntry, obsoleteSeatRefusal, resendId, capBulletin, sectionRevision, stampFramesResult, POINTER, CHECKPOINT, SEAT_SECTION, BULLETIN_SECTION } from '../frames'
import { world, line, begin, never, MESSAGE, TOOL, FRAME_PATH, CLAIM_PATH, ROOT, AGENT } from './world'
import type { HoldPoll } from './world'

test('lines are whole only once their newline arrives', async () => {
  const a = lines('{"id":"f1","kind":"say","wakes":true}\n{"id":"f2","ki')
  expect(a.complete).toEqual([{ id: 'f1', kind: 'say', wakes: true }])
  const b = lines(a.rest + 'nd":"usage","wakes":false}\nnot json\n')
  expect(b.complete).toEqual([{ id: 'f2', kind: 'usage', wakes: false }])
  expect(b.rest).toBe('')
})

test('the floor admits 2.1.289 and later, and nothing older', async () => {
  expect(atLeast('2.1.289')).toBe(true)
  expect(atLeast('2.1.290')).toBe(true)
  expect(atLeast('2.2.0')).toBe(true)
  expect(atLeast('2.1.242')).toBe(false)
  expect(atLeast('2.0.999')).toBe(false)
})

test('the frames pointer is one line that names the tool and nothing else', async () => {
  expect(POINTER).toBe('Call mcp__2mw2lt__frames.')
})

const ENVELOPE = '{"kind":"envelope","id":"e1","ulid":"01JENV","from":"from: the seat","text":"do it"}'
const SAY = '{"kind":"say","id":"f1","from":"session peer","text":"hello"}'
const USAGE = '{"kind":"usage","id":"u1","account":1}'
const SEAT = '{"kind":"seat","id":"s9","name":"new"}'
const RECORDING = [USAGE, SAY, ENVELOPE, SEAT, '{"kind":"say","id":"f2","text":"not pending"}']
  .map(f => `data: ${f}`).join('\n') + '\n'

// The frames tool's own answers carry the provenance stamp the bypass check reads (#11390).
const stamped = (text: string) => stampFramesResult(text, 'ps-1')

test('pick returns the pending frames verbatim, in recording order', async () => {
  const { text, envelopes, says } = pick(RECORDING, ['s9', 'e1', 'f1'])
  expect(text).toBe([SAY, ENVELOPE, SEAT].join('\n'))
  expect(envelopes).toEqual(['01JENV'])
  expect(says).toEqual(['f1'])                       // a say without a directive settles under its frame id
  expect(pick(RECORDING, ['s9', 'e1', 'gone']).found).toEqual(['e1', 's9'])
})

test('a frame of any kind is picked by its id, and only an envelope is acked', async () => {
  const { text, envelopes } = pick(RECORDING, ['s9'])
  expect(text).toBe(SEAT)
  expect(envelopes).toEqual([])
  expect(pick(RECORDING, ['01JENV']).text).toBe('')
  expect(pick(RECORDING, ['nothing-recorded']).text).toBe('')
})

test('pick records only returned frames as foreground semantic identities', async () => {
  const request = 'e20adafc-2cda-48c9-bae2-7bae3d4bfcbd'
  const directive = 'edaed9f7-42bd-479a-baa9-ddc2d4fdffba'
  const ordinary = 'bb48a465-45e5-4e38-85c8-2223890d4f47'
  const envelope = '86340b22-765e-4b5c-93b2-ddc8653052b2'
  const raw = [
    JSON.stringify({ kind: 'say', id: request, directive, text: 'answer me' }),
    JSON.stringify({ kind: 'say', id: ordinary, text: 'ordinary' }),
    JSON.stringify({ kind: 'envelope', id: 'envelope-frame', ulid: envelope }),
    JSON.stringify({ kind: 'seat', id: 'seat:4', generation: 4 }),
    JSON.stringify({ kind: 'unknown', id: 'unknown-frame' }),
  ].map(frame => `data: ${frame}`).join('\n')
  const got = pick(raw, [request, ordinary, 'envelope-frame', 'seat:4', 'unknown-frame'])
  expect(got.read).toEqual({ directives: [directive, envelope], seatGeneration: 4, seatFrameId: 'seat:4' })
  expect(got.says).toEqual([ordinary])   // a plain say alone settles under its frame id, by the tool's receipt (#7136)
  const relay = pick(`data: ${JSON.stringify({kind:'say', id:request, directive, text:'answer me'})}\n`, [request])
  expect(relay.says).toEqual([])                     // a request relay stays the seat read's, never --read-say's
  expect(relay.read.directives).toEqual([directive])
  expect(pick(raw, []).read).toEqual({ directives: [] })
})

test('pick collects pending bulletin frames\' texts in recording order, separately from the rest', async () => {
  const raw = [
    JSON.stringify({ kind: 'bulletin', id: 'b1', revision: 8, text: 'Bulletin r8: one' }),
    JSON.stringify({ kind: 'say', id: 'f1', text: 'hi' }),
    JSON.stringify({ kind: 'bulletin', id: 'b2', revision: 9, text: '+ k: v' }),
    JSON.stringify({ kind: 'bulletin', id: 'gone', no: 'text' }),
  ].map(frame => `data: ${frame}`).join('\n') + '\n'
  const got = pick(raw, ['b2', 'b1'])
  expect(got.bulletins).toEqual(['Bulletin r8: one', '+ k: v'])
  expect(got.found).toEqual(['b1', 'b2'])
  expect(pick(raw, ['f1']).bulletins).toEqual([])
})

test('one turn\'s bulletin text fits whole lines under its byte cap, counting what is left out', async () => {
  expect(capBulletin(['A\nB', 'C'])).toBe('A\nB\nC')
  expect(capBulletin([])).toBe('')
  const header = 'Bulletin r9: what changed since what you were shown. Information, not direction.'
  const rows = Array.from({ length: 40 }, (_, i) => `+ key-${i}: ${'é'.repeat(30)} (session s, until 14 Oct 18:00Z)`)
  const out = capBulletin([header, rows.join('\n')])
  const bytes = new TextEncoder().encode(out).length
  const overflow = /\+(\d+) more: bulletin\.py read$/.exec(out)
  expect(bytes).toBeLessThanOrEqual(1024)
  expect(overflow).not.toBeNull()
  const leftOut = Number(overflow![1])
  expect(out.split('\n').slice(0, -1)).toEqual([header, ...rows.slice(0, rows.length - leftOut)])
  // Every kept row is whole: none of the left-out rows appears, and every kept one does.
  for (const row of rows.slice(0, rows.length - leftOut)) expect(out).toContain(row)
  for (const row of rows.slice(rows.length - leftOut)) expect(out).not.toContain(row)
  expect(capBulletin([`${'x'.repeat(1100)}`])).toBe('+1 more: bulletin.py read')
})

test('a section names the head it was rendered at', async () => {
  expect(sectionRevision('Bulletin r42: what this workspace has posted as true now. Information, not direction.')).toBe(42)
  expect(sectionRevision('')).toBeUndefined()
  expect(sectionRevision('not a bulletin')).toBeUndefined()
})

test('an idle session gets one pointer for two waking frames in a row', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [line('f1', 'say', true), line('e1', 'envelope', true)], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER])
  expect(w.appends).toEqual([])
})

const inform = (id: string) => JSON.stringify({ id, kind: 'say', wakes: true, inform: true }) + '\n'

test('inform-only frames wait under the status line without a pointer or receipt', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [inform('q1'), inform('q1'), inform('q2')], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(w.submits).toEqual([])
  expect(w.appends).toEqual([])
  expect(w.state.get('pending')).toEqual(['q1', 'q2'])
  expect(w.statuses.at(-1)).toBe('2mw2lt · 2 quiet updates')
  expect(w.runs.some(argv => argv.includes('--read-say'))).toBe(false)
  expect(w.logs.filter(text => text.startsWith('2mw2lt: pointer covers'))).toEqual([])
})

test('a waking frame carries its pending inform and clears its status when read', async ($, on) => {
  const quiet = '{"kind":"say","id":"q1","from":"session peer","text":"FYI","class":"inform"}'
  const act = '{"kind":"say","id":"f1","from":"session peer","text":"act"}'
  const w = world(on, {
    rounds: [{ lines: [inform('q1'), line('f1', 'say', true), line('f2', 'say', true)], code: 0, hold: never }],
    recording: `data: ${quiet}\ndata: ${act}\ndata: {"kind":"say","id":"f2","text":"act again"}\n`,
  })
  await begin($)
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER])
  expect(w.statuses).toContain('2mw2lt · 1 quiet updates')
  expect(w.logs.filter(text => text.startsWith('2mw2lt: pointer covers'))).toEqual(['2mw2lt: pointer covers 1 inform'])
  const got = await $.tool.call({ tool: TOOL } as never)
  expect((got as { result: string }).result).toContain(`${quiet}\n${act}`)
  expect(w.state.get('pending')).toEqual([])
  expect(w.state.get('inform')).toEqual([])
  expect(w.statuses.at(-1)).toBeUndefined()
})

test('an inform arriving during a frames read stays quiet for the next act', async ($, on) => {
  let arrive!: () => void
  const w = world(on, {
    rounds: [{ lines: [line('f1', 'say', true), new Promise<void>(r => { arrive = r }), inform('q1')], code: 0, hold: never }],
    recording: `data: ${SAY}\n`,
  })
  await begin($)
  await w.clock.settle()
  let release!: () => void
  w.readGate = new Promise<void>(r => { release = r })
  const reading = $.tool.call({ tool: TOOL } as never)
  await w.clock.settle()
  arrive()
  await w.clock.settle()
  release()
  await reading
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER])
  expect(w.state.get('pending')).toEqual(['q1'])
  expect(w.statuses.at(-1)).toBe('2mw2lt · 1 quiet updates')
})

test('a frame that does not wake submits nothing', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [line(null, 'usage', false), line('f9', 'say', false)], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(w.spawns.length).toBe(1)
  expect(w.submits).toEqual([])
  expect(w.appends).toEqual([])
})

test('presence, fleet and usage frames alone submit no pointer', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [line('p1', 'presence', false), line('g1', 'fleet', false), line('u1', 'usage', false), line('u2', 'usage', false)], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(w.submits).toEqual([])
  expect(w.appends).toEqual([])
  expect(w.state.get('pending') ?? []).toEqual([])
})

test('a waking frame with no id submits nothing: the tool finds frames by id and would answer empty', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [line(null, 'say', true)], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(w.submits).toEqual([])
  expect(w.state.get('pending') ?? []).toEqual([])
})

// The stream reopens and the daemon replays the frames it still holds, so one id arrives again.
async function replays($: any, on: On, first: string, opts: { ackFails?: boolean } = {}) {
  let again!: () => void
  const w = world(on, {
    ...opts,
    rounds: [{ lines: [line('f1', first, true), new Promise<void>(r => { again = r }), line('f1', first, true)], code: 0, hold: never }],
    recording: `data: {"kind":"${first}","id":"f1","ulid":"U1"}\n`,
  })
  await begin($)
  await w.clock.settle()
  const read = await $.tool.call({ tool: TOOL } as never)
  again()
  await w.clock.settle()
  return { w, read: (read as { result: unknown }).result }
}

test('a frame replayed after the model read it submits no pointer', async ($, on) => {
  const { w, read } = await replays($, on, 'say')
  expect(read).toBe(stamped('{"kind":"say","id":"f1","ulid":"U1"}'))
  expect(w.submits).toEqual([POINTER])
  expect(w.state.get('pending')).toEqual([])
})

test('an envelope whose ack failed is read, and its replay submits no pointer', async ($, on) => {
  const { w, read } = await replays($, on, 'envelope', { ackFails: true })
  expect(read).toContain('{"kind":"envelope","id":"f1","ulid":"U1"}')
  expect(w.submits).toEqual([POINTER])
  expect(w.state.get('pending')).toEqual([])
  expect(w.state.get('unsettled')).toEqual([{ ulid: 'U1', tries: 1 }])
})

// Every python child the module starts runs the interpreter STEERING_PYTHON names — the agent's
// bundled one, which a login shell's path_helper cannot reorder away (#10540) — and plain
// `python3` where the variable is not set.
test('python children run the interpreter the environment names', async ($, on) => {
  const w = world(on, {
    proofEnv: { STEERING_PYTHON: '/agent/python/cpython-3.14.7/bin/python3' },
    rounds: [{ lines: [line('e1', 'envelope', true)], code: 0, hold: never }],
    recording: 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\n',
  })
  await begin($)
  await w.clock.settle()
  await $.tool.call({ tool: TOOL } as never)
  const ack = w.runs.find(argv => String(argv[1]).endsWith('/ack.py'))
  expect(ack?.[0]).toBe('/agent/python/cpython-3.14.7/bin/python3')
})

// A variable naming nothing executable is read as absent — the same read workerpy.Exported and
// launch.py's _steered give it — or a dead path after the export would spawn-fail every child.
test('python children fall back to python3 when the named interpreter is not executable', async ($, on) => {
  const w = world(on, {
    proofEnv: { STEERING_PYTHON: '/agent/python/deleted/bin/python3' },
    pyX: false,
    rounds: [{ lines: [line('e1', 'envelope', true)], code: 0, hold: never }],
    recording: 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\n',
  })
  await begin($)
  await w.clock.settle()
  await $.tool.call({ tool: TOOL } as never)
  const ack = w.runs.find(argv => String(argv[1]).endsWith('/ack.py'))
  expect(ack?.[0]).toBe('python3')
})

// A receipt that does not arrive withholds nothing: the session reads the frame, and the receipt
// goes again on the next call, where a refused call left it reading nothing while the daemon was
// slow to take receipts (#7396).
test('a failed envelope acknowledgement still returns the envelope, and is sent again', async ($, on) => {
  const w = world(on, {
    ackFails: true,
    rounds: [{ lines: [line('e1', 'envelope', true)], code: 0, hold: never }],
    recording: 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\n',
  })
  await begin($)
  await w.clock.settle()
  const got = await $.tool.call({ tool: TOOL } as never)
  expect((got as { result?: string }).result).toContain('{"kind":"envelope","id":"e1","ulid":"01JENV"}')
  expect((got as { result?: string }).result).toContain('ack.py 01JENV exited 1')
  expect(w.state.get('pending')).toEqual([])
  expect(w.stdins).toEqual([JSON.stringify({ directives: ['01JENV'] })])
  w.ackFails = false
  const again = await $.tool.call({ tool: TOOL } as never)
  expect((again as { result?: string }).result).toBe(stamped('Nothing is waiting.'))
  expect(w.runs.filter(argv => String(argv[1]).endsWith('/ack.py'))).toEqual([
    ['python3', `${w.root}/steering/enroll/ack.py`, 's1', '01JENV'], ['python3', `${w.root}/steering/enroll/ack.py`, 's1', '01JENV']])
  expect(w.state.get('unsettled')).toEqual([])
})

// Each wait a frames call keeps is its client's chain of reads, armed for that client alone (#13123):
// a world that advances past it carries its agent, or the surface poll's retries cost the advance.
test('a stalled receipt returns its frame and remains owed', async ($, on) => {
  let emit!: () => void
  const w = world(on, {
    rounds: [{ lines: [line('e1', 'envelope', true), new Promise<void>(r => { emit = r }), line('e2', 'say', true)], code: 0, hold: never }],
    recording: 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\n',
    agent: true,
  })
  await begin($)
  await w.clock.settle()
  let release!: () => void
  let started!: () => void
  const entered = new Promise<void>(r => { started = r })
  w.wireStarted = () => {
    w.wireStarted = () => { w.wireGate = new Promise<void>(r => { release = r }); started() }
  }
  const call = $.tool.call({ tool: TOOL } as never)
  await entered
  await w.clock.advance(WAITS.CLIENT_MS - 1)
  // One millisecond inside its wait: the debt is recorded and nothing let go, as before the guard fires.
  expect(w.state.get('unsettled')).toEqual([{ ulid: '01JENV', tries: 0 }])
  await w.clock.advance(2)
  const got = await call
  expect((got as { result: string }).result).toContain('01JENV')
  expect((got as { result: string }).result).toContain(`ack.py 01JENV timed out after ${WAITS.CLIENT_MS}ms`)
  expect(w.state.get('unsettled')).toEqual([{ ulid: '01JENV', tries: 1 }])
  expect(w.state.get('pending')).toEqual([])
  expect(w.state.get('pointed')).toBe(false)
  emit()
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER, POINTER])
  release()
})

test('a stalled foreground proof returns frames and keeps them pending', async ($, on) => {
  const w = world(on, {
    rounds: [{ lines: [line('e1', 'envelope', true)], code: 0, hold: never }],
    recording: 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\n',
    agent: true,
  })
  await begin($)
  await w.clock.settle()
  let release!: () => void
  let started!: () => void
  const entered = new Promise<void>(r => { started = r })
  w.wireGate = new Promise<void>(r => { release = r })
  w.wireStarted = started
  const call = $.tool.call({ tool: TOOL } as never)
  await entered
  await w.clock.advance(WAITS.CLIENT_MS + 1)
  const got = await call
  expect((got as { result: string }).result).toContain('01JENV')
  expect((got as { result: string }).result).toContain(`foreground frame read timed out after ${WAITS.CLIENT_MS}ms`)
  expect(w.state.get('pending')).toEqual(['e1'])
  expect(w.state.get('pointed')).toBe(false)
  expect(ack(w)).toEqual([])
  release()
})

// The engine rejects a run still going at the timeout it was given, 30 s when none is (#13123): each
// client of the frames stream is given its chain of reads instead.
// An envelope and a say, so that both receipts are asked for: ack.py for the one, hold.py --read-say
// for the other.
test('each client the frames call runs is given its chain of reads as its timeout', async ($, on) => {
  const w = world(on, {
    rounds: [{ lines: [line('e1', 'envelope', true), line('f1', 'say', true)], code: 0, hold: never }],
    recording: 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\ndata: {"kind":"say","id":"f1"}\n',
  })
  await begin($)
  await w.clock.settle()
  await $.tool.call({ tool: TOOL } as never)
  const given = (client: (argv: string[]) => boolean) => w.runs.filter(client).map(argv => w.timeouts[w.runs.indexOf(argv)])
  expect(given(argv => argv.includes('--frame-path'))).toEqual([WAITS.PATH_MS])
  expect(given(argv => argv.includes('--session-of'))).toEqual([WAITS.PATH_MS])
  expect(given(argv => argv.includes('--claim-path'))).toEqual([WAITS.PATH_MS])
  expect(given(argv => argv.some(a => a.endsWith('/lease.py')))).toEqual([WAITS.CLIENT_MS])
  expect(given(argv => argv.some(a => a.endsWith('/ack.py')))).toEqual([WAITS.CLIENT_MS])
  expect(given(argv => argv.includes('--read-say'))).toEqual([WAITS.CLIENT_MS])
})

// A run that did not finish carries the engine's reason after it: its words for a rejection are the
// engine's own (the kit's test engine says only that no implementation answered).

// A run the engine cut is said like one that timed out, and what it was sent for is sent again: it is
// never thrown out of the handler, which would leave the call to whatever stands beneath the hook.
test('a receipt the engine cut is reported, and is sent again on the next call', async ($, on) => {
  const w = world(on, {
    engineCuts: true,
    rounds: [{ lines: [line('e1', 'envelope', true)], code: 0, hold: never }],
    recording: 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\n',
    agent: true,
  })
  await begin($)
  await w.clock.settle()
  let started!: () => void
  const entered = new Promise<void>(r => { started = r })
  w.wireStarted = () => {                 // the foreground proof passes; the receipt is the run held
    w.wireStarted = () => { w.wireGate = new Promise<void>(() => {}); started() }
  }
  const call = $.tool.call({ tool: TOOL } as never)
  await entered
  await w.clock.advance(WAITS.CLIENT_MS + 1)
  const got = (await call as { result: string }).result
  expect(got).toContain('{"kind":"envelope","id":"e1","ulid":"01JENV"}')
  expect(got).toMatch(/ack\.py 01JENV did not finish \([^\n]+\)/)
  expect(w.state.get('unsettled')).toEqual([{ ulid: '01JENV', tries: 1 }])
  expect(w.state.get('pending')).toEqual([])
  expect(w.state.get('pointed')).toBe(false)
  w.wireStarted = w.wireGate = undefined        // the next call's receipt runs free
  const again = await $.tool.call({ tool: TOOL } as never)
  expect(w.state.get('unsettled')).toEqual([])
  expect(ack(w)).toEqual(['01JENV', '01JENV'])
  expect((again as { result: string }).result).toBe(stamped('Nothing is waiting.'))
})

test('a foreground proof the engine cut keeps the frames pending, and the call is answered', async ($, on) => {
  const w = world(on, {
    engineCuts: true,
    rounds: [{ lines: [line('e1', 'envelope', true)], code: 0, hold: never }],
    recording: 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\n',
    agent: true,
  })
  await begin($)
  await w.clock.settle()
  let started!: () => void
  const entered = new Promise<void>(r => { started = r })
  w.wireGate = new Promise<void>(() => {})
  w.wireStarted = started
  const call = $.tool.call({ tool: TOOL } as never)
  await entered
  await w.clock.advance(WAITS.CLIENT_MS + 1)
  const got = await call
  expect((got as { deny?: string }).deny).toMatch(/^refused: foreground frame read: foreground frame read did not finish \([^\n]+\)\n\n2mw2lt frames result \{"claim":"ps-1"\}$/)
  expect(w.state.get('pending')).toEqual(['e1'])
  expect(w.state.get('pointed')).toBe(false)
  expect(ack(w)).toEqual([])
})

test('a frames call returns when the pending lock stalls', async ($, on) => {
  let emit!: () => void
  const w = world(on, {
    rounds: [{ lines: [new Promise<void>(r => { emit = r }), line('e1', 'envelope', true)], code: 0, hold: never }],
    recording: 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\n',
  })
  await begin($)
  await w.clock.settle()
  let release!: () => void
  w.holdNextGet = { key: 'pending', release: new Promise<void>(r => { release = r }) }
  emit()
  await w.clock.settle()
  const call = $.tool.call({ tool: TOOL } as never)
  await w.clock.settle()
  await w.clock.advance(WAITS.PATH_MS + 1)
  await w.clock.settle()
  await w.clock.advance(30_001)               // the cleanup keeps a budget of its own
  expect((await call as { result: string }).result).toContain(`pending lock timed out after ${WAITS.PATH_MS}ms`)
  release()
  await w.clock.settle()
  expect(w.state.get('pending')).toEqual(['e1'])
})

test('a repeatedly stalled receipt is let go after its tries', async ($, on) => {
  const w = world(on, {
    rounds: [{ lines: [line('e1', 'envelope', true)], code: 0, hold: never }],
    recording: 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\n',
    agent: true,
  })
  await begin($)
  await w.clock.settle()
  for (let i = 0; i < 3; i++) {
    let release!: () => void
    let started!: () => void
    const entered = new Promise<void>(r => { started = r })
    w.wireStarted = () => {
      if (i === 0) w.wireStarted = () => { w.wireGate = new Promise<void>(r => { release = r }); started() }
      else { w.wireGate = new Promise<void>(r => { release = r }); started() }
    }
    const call = $.tool.call({ tool: TOOL } as never)
    await entered
    await w.clock.advance(WAITS.CLIENT_MS + 1)
    await call
    release()
    w.wireGate = undefined
  }
  expect(w.state.get('unsettled')).toEqual([])
  await $.tool.call({ tool: TOOL } as never)
  expect(ack(w)).toEqual(['01JENV', '01JENV', '01JENV'])
})

test('a receipt that never arrives is let go after its tries', async ($, on) => {
  const w = world(on, {
    ackFails: true,
    rounds: [{ lines: [line('e1', 'envelope', true)], code: 0, hold: never }],
    recording: 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\n',
  })
  await begin($)
  await w.clock.settle()
  for (let i = 0; i < 4; i++) await $.tool.call({ tool: TOOL } as never)
  expect(w.runs.filter(argv => String(argv[1]).endsWith('/ack.py')).length).toBe(3)
  expect(w.state.get('unsettled')).toEqual([])
})

test('an envelope replayed after its ack landed submits no pointer', async ($, on) => {
  const { w } = await replays($, on, 'envelope')
  expect(w.submits).toEqual([POINTER])
})

test('a frame replayed while it is still pending is added once and pointed once', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [line('f1', 'say', true), line('f1', 'say', true)], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  await $.tool.call({ tool: TOOL } as never)       // the recording does not hold it yet: unpointed, still pending
  await w.clock.settle()
  expect(w.state.get('pending')).toEqual(['f1'])
  expect(w.submits).toEqual([POINTER])
})

test('a kick wakes the session', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [line('k1', 'kick', true)], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER])
})

test('envelopes are acked only after the frames tool, once each, and the tool returns them verbatim', async ($, on) => {
  const ENV = '{"kind":"envelope","id":"e1","ulid":"01JENV","text":"from: the seat, session brain, on the owner\'s behalf\\nship it"}'
  const SAID = '{"kind":"say","id":"f1","from":"session peer","text":"from: session peer\\nhello"}'
  const w = world(on, {
    rounds: [{ lines: [line('e1', 'envelope', true), line('f1', 'say', true)], code: 0, hold: never }],
    recording: `data: ${ENV}\ndata: ${SAID}\n`,
    // The world carries its agent (#8530): without one the surface poll retries from the 250ms
    // backoff to its 5s cap, and each retry pays real kit IPC — the .env read that ENOENTs and
    // three env.gets — so the 600s advance below fires it ~120 times, ~500 round-trips whose wall
    // clock under a loaded machine took this test past the kit's 5000ms. With the agent the one
    // poll holds, as it does against a real one, and the advance pays only the claim refresh's
    // own 60s cadence. A test that means to advance minutes of a world with no agent pays the
    // same per-retry round-trips and wants its own answer to this.
    agent: true,
  })
  const acks = () => w.runs.filter(argv => String(argv[1]).endsWith('/steering/enroll/ack.py'))
  await begin($)
  await w.clock.settle()
  await w.clock.advance(600_000)
  expect(acks()).toEqual([])
  const answered = await $.tool.call({ tool: TOOL } as never)
  expect(acks()).toEqual([['python3', `${w.root}/steering/enroll/ack.py`, 's1', '01JENV']])
  expect((answered as { result: unknown }).result).toBe(stamped(`${ENV}\n${SAID}`))
})

test('the main frames tool proves exactly its returned native frames', async ($, on) => {
  const request = 'e20adafc-2cda-48c9-bae2-7bae3d4bfcbd'
  const directive = 'edaed9f7-42bd-479a-baa9-ddc2d4fdffba'
  const ordinary = 'bb48a465-45e5-4e38-85c8-2223890d4f47'
  const w = world(on, {
    rounds: [{ lines: [line(request, 'say', true), line(ordinary, 'say', true), line('seat:4', 'seat', true)], code: 0, hold: never }],
    recording: [
      { kind: 'say', id: request, directive, text: 'answer me' },
      { kind: 'say', id: ordinary, text: 'ordinary' },
      { kind: 'seat', id: 'seat:4', generation: 4 },
    ].map(frame => `data: ${JSON.stringify(frame)}`).join('\n') + '\n',
  })
  await begin($)
  await w.clock.settle()
  await $.tool.call({ tool: TOOL } as never)
  expect(w.stdins).toContain(JSON.stringify({ directives: [directive], seat_generation: 4 }))
  expect(w.runs).toContainEqual(['python3', `${w.root}/steering/enroll/hold.py`, '--read-say', 's1', ordinary])
})

// A session resumed from inside another session's environment inherits its CLAUDE_CODE_SESSION_ID:
// the engine sets the session's own for the Bash tool, not for a module's children (#7069).
test('a session resumed inside another session\'s environment reads its own frames', async ($, on) => {
  const SAID = { kind: 'say', id: 'bb48a465-45e5-4e38-85c8-2223890d4f47', directive: 'edaed9f7-42bd-479a-baa9-ddc2d4fdffba', text: 'answer me' }
  const w = world(on, {
    rounds: [{ lines: [line(SAID.id, 'say', true)], code: 0, hold: never }],
    recording: `data: ${JSON.stringify(SAID)}\n`,
  })
  w.inherited = 'ps-seat'
  await begin($)
  await w.clock.settle()
  const answered = await $.tool.call({ tool: TOOL } as never)
  expect((answered as { result?: unknown }).result).toBe(stamped(JSON.stringify(SAID)))
  expect(w.stdins).toContain(JSON.stringify({ directives: [SAID.directive] }))
  expect(w.envs.length).toBeGreaterThan(0)
  expect(w.envs.filter(env => env?.CLAUDE_CODE_SESSION_ID !== w.psession)).toEqual([])
})

test('a stale seat frame is retired without discarding the ordinary frame beside it', async ($, on) => {
  const ordinary = 'bb48a465-45e5-4e38-85c8-2223890d4f47'
  const w = world(on, {
    rounds: [{ lines: [line('seat:4', 'seat', true), line(ordinary, 'say', true)], code: 0, hold: never }],
    recording: [
      { kind: 'seat', id: 'seat:4', generation: 4 },
      { kind: 'say', id: ordinary, text: 'ordinary' },
    ].map(frame => `data: ${JSON.stringify(frame)}`).join('\n') + '\n',
  })
  w.leaseOut.push('refused: this session does not hold the seat (refused (409): seat-generation-stale)')
  await begin($)
  await w.clock.settle()
  await $.turn.start({ text: 'woken', turnId: 't-1' } as never)   // the model reads its frames in a turn
  const first = await $.tool.call({ tool: TOOL } as never)
  expect((first as { deny?: string }).deny).toContain('seat-generation-stale')
  expect(w.state.get('pending')).toEqual([ordinary])
  expect(w.state.get('read')).toEqual(['seat:4'])
  expect(w.submits).toEqual([POINTER])
  expect(w.appends).toEqual([POINTER])
  const second = await $.tool.call({ tool: TOOL } as never)
  expect((second as { result?: string }).result).toBe(stamped(JSON.stringify({ kind: 'say', id: ordinary, text: 'ordinary' })))
  expect(w.stdins).toEqual([JSON.stringify({ directives: [], seat_generation: 4 })])
  expect(w.runs).toContainEqual(['python3', `${w.root}/steering/enroll/hold.py`, '--read-say', 's1', ordinary])
  expect(w.state.get('pending')).toEqual([])
})

test('a lapsed seat frame is retired without claiming a replacement seat', async ($, on) => {
  const ordinary = 'bb48a465-45e5-4e38-85c8-2223890d4f47'
  const w = world(on, {
    rounds: [{ lines: [line('seat:4', 'seat', true), line(ordinary, 'say', true)], code: 0, hold: never }],
    recording: [
      { kind: 'seat', id: 'seat:4', generation: 4 },
      { kind: 'say', id: ordinary, text: 'ordinary' },
    ].map(frame => `data: ${JSON.stringify(frame)}`).join('\n') + '\n',
  })
  w.leaseOut.push('refused: refused (409): seat-lapsed')
  await begin($)
  await w.clock.settle()
  const first = await $.tool.call({ tool: TOOL } as never)
  expect((first as { deny?: string }).deny).toContain('seat-lapsed')
  expect(w.state.get('pending')).toEqual([ordinary])
  const second = await $.tool.call({ tool: TOOL } as never)
  expect((second as { result?: string }).result).toBe(stamped(JSON.stringify({ kind: 'say', id: ordinary, text: 'ordinary' })))
  expect(w.stdins).toEqual([JSON.stringify({ directives: [], seat_generation: 4 })])
  expect(w.runs).toContainEqual(['python3', `${w.root}/steering/enroll/hold.py`, '--read-say', 's1', ordinary])
})

test('a failed foreground proof keeps returned frames pending', async ($, on) => {
  const id = 'bb48a465-45e5-4e38-85c8-2223890d4f47'
  const directive = 'edaed9f7-42bd-479a-baa9-ddc2d4fdffba'
  const w = world(on, {
    rounds: [{ lines: [line(id, 'say', true)], code: 0, hold: never }],
    recording: `data: ${JSON.stringify({ kind: 'say', id, directive, text: 'answer me' })}\n`,
  })
  w.leaseOut.push('refused: seat-generation-stale')
  await begin($)
  await w.clock.settle()
  const got = await $.tool.call({ tool: TOOL } as never)
  expect((got as { deny?: string }).deny).toContain('seat-generation-stale')
  expect(w.state.get('pending')).toEqual([id])
})

// A plain say settles by the tool's own receipt under its frame id, not the seat read (#7136):
// a refused receipt still returns the say, and the receipt alone goes again.
test('a refused say receipt still returns the say, and is sent again', async ($, on) => {
  const id = 'bb48a465-45e5-4e38-85c8-2223890d4f47'
  const w = world(on, {
    readFails: true,
    rounds: [{ lines: [line(id, 'say', true)], code: 0, hold: never }],
    recording: `data: ${JSON.stringify({ kind: 'say', id, text: 'ordinary' })}\n`,
  })
  await begin($)
  await w.clock.settle()
  const got = await $.tool.call({ tool: TOOL } as never)
  expect((got as { result?: string }).result).toContain('ordinary')
  expect((got as { result?: string }).result).toContain(`hold.py --read-say ${id} exited 1`)
  expect(w.state.get('pending')).toEqual([])
  w.readFails = false
  const again = await $.tool.call({ tool: TOOL } as never)
  expect((again as { result?: string }).result).toBe(stamped('Nothing is waiting.'))
  expect(w.runs.filter(argv => argv.includes('--read-say'))).toEqual([
    ['python3', `${w.root}/steering/enroll/hold.py`, '--read-say', 's1', id], ['python3', `${w.root}/steering/enroll/hold.py`, '--read-say', 's1', id]])
  expect(w.state.get('unsettled')).toEqual([])
})

async function refusalLeavesRoomForTheNextPointer($: any, on: On, kind: 'say' | 'envelope') {
  const id = kind === 'say' ? 'bb48a465-45e5-4e38-85c8-2223890d4f47' : 'e1'
  const next = 'cc48a465-45e5-4e38-85c8-2223890d4f47'
  let arrive!: () => void
  const w = world(on, {
    ackFails: kind === 'envelope',
    rounds: [{ lines: [line(id, kind, true), new Promise<void>(resolve => { arrive = resolve }), line(next, 'say', true)], code: 0, hold: never }],
    recording: kind === 'envelope'
      ? `data: ${JSON.stringify({ kind, id, ulid: '86340b22-765e-4b5c-93b2-ddc8653052b2' })}\n`
      : `data: ${JSON.stringify({ kind: 'say', id, directive: 'edaed9f7-42bd-479a-baa9-ddc2d4fdffba', text: 'answer me' })}\n`,
  })
  if (kind === 'say') w.leaseOut.push('refused: seat-generation-stale')
  await begin($)
  await w.clock.settle()
  const result = await $.tool.call({ tool: TOOL } as never)
  arrive()
  await w.clock.settle()
  return { w, result }
}

test('a proof refusal clears its outstanding pointer for a new arrival', async ($, on) => {
  const { w, result } = await refusalLeavesRoomForTheNextPointer($, on, 'say')
  expect((result as { deny?: string }).deny).toContain('foreground frame read')
  expect(w.state.get('pending')).toEqual(['bb48a465-45e5-4e38-85c8-2223890d4f47', 'cc48a465-45e5-4e38-85c8-2223890d4f47'])
  expect(w.submits).toEqual([POINTER, POINTER])
})

test('a failed acknowledgement clears its outstanding pointer for a new arrival', async ($, on) => {
  const { w, result } = await refusalLeavesRoomForTheNextPointer($, on, 'envelope')
  expect((result as { result?: string }).result).toContain('was not reported')
  expect(w.state.get('pending')).toEqual(['cc48a465-45e5-4e38-85c8-2223890d4f47'])
  expect(w.submits).toEqual([POINTER, POINTER])
})

async function arrivalDuringRefusal($: any, on: On, kind: 'say' | 'envelope') {
  const id = kind === 'say' ? 'bb48a465-45e5-4e38-85c8-2223890d4f47' : 'e1'
  const next = 'cc48a465-45e5-4e38-85c8-2223890d4f47'
  let arrive!: () => void
  let release!: () => void
  let started!: () => void
  const clientStarted = new Promise<void>(resolve => { started = resolve })
  const w = world(on, {
    ackFails: kind === 'envelope',
    rounds: [{ lines: [line(id, kind, true), new Promise<void>(resolve => { arrive = resolve }), line(next, 'say', true)], code: 0, hold: never }],
    recording: kind === 'envelope'
      ? `data: ${JSON.stringify({ kind, id, ulid: '86340b22-765e-4b5c-93b2-ddc8653052b2' })}\n`
      : `data: ${JSON.stringify({ kind: 'say', id, directive: 'edaed9f7-42bd-479a-baa9-ddc2d4fdffba', text: 'answer me' })}\n`,
  })
  if (kind === 'say') w.leaseOut.push('refused: unavailable')
  w.wireGate = new Promise<void>(resolve => { release = resolve })
  w.wireStarted = started
  await begin($)
  await w.clock.settle()
  await $.turn.start({ text: 'woken', turnId: 't-1' } as never)   // the model reads its frames in a turn
  const reading = $.tool.call({ tool: TOOL } as never)
  await clientStarted
  arrive()
  await w.clock.settle()
  release()
  const result = await reading
  await w.clock.settle()
  return { w, result, id, next }
}

test('a proof refusal re-wakes for an arrival during its client call', async ($, on) => {
  const { w, result, id, next } = await arrivalDuringRefusal($, on, 'say')
  expect((result as { deny?: string }).deny).toContain('foreground frame read')
  expect(w.state.get('pending')).toEqual([id, next])
  expect(w.submits).toEqual([POINTER])
  expect(w.appends).toEqual([POINTER])
})

test('a failed acknowledgement re-wakes for an arrival during its client call', async ($, on) => {
  const { w, result, next } = await arrivalDuringRefusal($, on, 'envelope')
  expect((result as { result?: string }).result).toContain('was not reported')
  expect(w.state.get('pending')).toEqual([next])
  expect(w.submits).toEqual([POINTER])
  expect(w.appends).toEqual([POINTER])
})

test('a failed proof is never preceded by an envelope acknowledgement', async ($, on) => {
  const w = world(on, {
    rounds: [{ lines: [line('e1', 'envelope', true)], code: 0, hold: never }],
    recording: `data: ${JSON.stringify({ kind: 'envelope', id: 'e1', ulid: '86340b22-765e-4b5c-93b2-ddc8653052b2' })}\n`,
  })
  w.leaseOut.push('refused: seat-generation-stale')
  await begin($)
  await w.clock.settle()
  const result = await $.tool.call({ tool: TOOL } as never)
  expect((result as { deny?: string }).deny).toContain('foreground frame read')
  expect(w.runs.filter(argv => String(argv[1]).endsWith('/ack.py'))).toEqual([])
})

test('a subagent frames call does not consume the main loop\'s pending frames', async ($, on) => {
  const id = 'bb48a465-45e5-4e38-85c8-2223890d4f47'
  const w = world(on, {
    rounds: [{ lines: [line(id, 'say', true)], code: 0, hold: never }],
    recording: `data: ${JSON.stringify({ kind: 'say', id, text: 'ordinary' })}\n`,
  })
  await begin($)
  await w.clock.settle()
  const got = await $.tool.call({ tool: TOOL, agentId: 'subagent-1' } as never)
  expect((got as { result?: string }).result).toBe(stamped('Nothing is waiting.'))
  expect(w.state.get('pending')).toEqual([id])
  expect(w.runs.filter(argv => argv.some(arg => String(arg).endsWith('/ack.py') || String(arg).endsWith('/lease.py')))).toEqual([])
})

test('the actual frames tool hook leaves pending frames untouched for another plugin', async ($, on) => {
  const id = 'bb48a465-45e5-4e38-85c8-2223890d4f47'
  const w = world(on)
  const recording = `data: ${JSON.stringify({ kind: 'say', id, text: 'ordinary' })}\n`
  w.state.set('session', 's1')
  w.state.set('pending', [id])
  let frames: ((...args: any[]) => Promise<unknown>) | undefined
  register(((event: string, matcher: { tool?: string }, handler: unknown) => {
    if (event === 'tool.call' && matcher.tool === TOOL) frames = handler as typeof frames
    return { catch: () => undefined }
  }) as never)
  const engine = {
    plugin: { root: '/plugin' },
    session: { id: async () => 'ps-1' },
    state: {
      get: async (ref: { key: string }) => ({ value: w.state.get(ref.key) }),
      set: async (ref: { key: string }, value: unknown) => { w.state.set(ref.key, value) },
    },
    fs: { read: async () => recording },
    process: {
      run: async (argv: string[]) => {
        w.runs.push([...argv])
        return { exitCode: 0, stdout: argv.includes('--frame-path') ? `${FRAME_PATH}\n` : 'read: frames', stderr: '' }
      },
    },
    ui: { log: () => undefined },
  }
  const got = await frames!(engine, { tool: TOOL }, { origin: { plugin: 'other-plugin' } }) as { result?: string }
  expect(got.result).toBe(stamped('Nothing is waiting.'))
  expect(w.state.get('pending')).toEqual([id])
  expect(w.runs).toEqual([])
})

test('only the engine main loop may consume the frames tool', async () => {
  expect(framesEntry(undefined, 'engine')).toBe(true)
  expect(framesEntry('subagent-1', 'engine')).toBe(false)
  expect(framesEntry(undefined, 'other-plugin')).toBe(false)
})

test('only explicit stale or lapsed seat refusals retire a seat notice', async () => {
  expect(obsoleteSeatRefusal('refused: this session does not hold the seat (refused (409): seat-generation-stale)')).toBe(true)
  expect(obsoleteSeatRefusal('refused: refused (409): seat-lapsed [generation] request abc')).toBe(true)
  expect(obsoleteSeatRefusal('refused: unavailable: seat-lapsed')).toBe(false)
  expect(obsoleteSeatRefusal('refused: this session does not hold the seat (seat-lapsed)')).toBe(false)
})

test('every child and client the module runs is its own version\'s, never the launcher', async ($, on) => {
  const w = world(on, {
    rounds: [{ lines: [line('e1', 'envelope', true)], code: 0 }, { lines: [], code: 0, hold: never }],
    recording: 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\n',
  })
  await begin($)
  await w.clock.settle()
  await w.clock.advance(5_000)
  await $.tool.call({ tool: TOOL } as never)
  expect(w.root).not.toBe('')
  expect(w.spawns.length).toBe(2)
  for (const argv of w.spawns) expect(argv.slice(0, 4)).toEqual(['python3', `${w.root}/steering/enroll/hold.py`, '--wake', 'plugin'])
  expect(w.runs.length).toBeGreaterThan(0)
  for (const argv of w.runs) expect(argv[0]).toBe('python3')
  for (const argv of w.runs) expect([`${w.root}/steering/enroll/hold.py`, `${w.root}/steering/enroll/ack.py`, `${w.root}/steering/enroll/seat_section.py`, `${w.root}/steering/enroll/bulletin.py`, `${w.root}/steering/enroll/lease.py`, `${w.root}/steering/enroll/card.py`]).toContain(argv[1])
  // Python finds the workspace itself, STEERING_WORKSPACE included: every client runs in the session's root.
  for (const cwd of w.cwds) expect(cwd).toBe(ROOT)
})

// What the session below keeps for a reload: the next test is a fresh module instance, a reload's
// own state, that starts from it.
let kept: unknown
test('a session whose worktree was removed still reads its frames, its children run from the workspace', async ($, on) => {
  const w = world(on, {
    rounds: [{ lines: [line('e1', 'envelope', true)], code: 0 }, { lines: [], code: 0, hold: never }],
    recording: 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\n',
  })
  await begin($)
  await w.clock.settle()
  await w.clock.advance(5_000)
  expect(w.cwds).toContain(ROOT)                          // while it stands, the root is where they run
  kept = w.state.get('workspace')
  expect(kept).toBe('/ws')                                // and the workspace is kept for a reload
  const [runs, cwds, envs] = [w.runs.length, w.cwds.length, w.envs.length]
  w.gone.add(ROOT)
  const got = await $.tool.call({ tool: TOOL } as never) as { result?: string }
  expect(got.result).toContain('"ulid":"01JENV"')
  expect(got.result).not.toContain('was not reported')
  expect(w.runs.slice(runs)).toContainEqual(['python3', `${w.root}/steering/enroll/ack.py`, 's1', '01JENV'])
  expect(w.cwds.length).toBeGreaterThan(cwds)
  for (const cwd of w.cwds.slice(cwds)) expect(cwd).toBe('/ws')
  // The clients anchor on CLAUDE_PROJECT_DIR before their working directory: it names the workspace too.
  for (const env of w.envs.slice(envs)) expect(env?.CLAUDE_PROJECT_DIR).toBe('/ws')
})

test('a reload after the worktree was removed finds its claim from the workspace it kept', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  w.state.set('workspace', kept)
  w.gone.add(ROOT)
  await begin($)
  await w.clock.settle()
  expect(w.runs[0]).toEqual(['python3', `${w.root}/steering/enroll/hold.py`, '--claim-path', 'ps-1'])
  expect(w.writes.map(x => x.path)).toContain(CLAIM_PATH)
  expect(w.spawns.map(argv => argv.slice(1, 3))).toEqual([[`${w.root}/steering/enroll/hold.py`, '--wake']])
  for (const cwd of w.cwds) expect(cwd).toBe('/ws')
  for (const env of w.envs) expect(env?.CLAUDE_PROJECT_DIR).toBe('/ws')
})

test('below the version floor nothing registers', async ($, on) => {
  const w = world(on, { version: '2.1.242', rounds: [{ lines: [line('f1', 'say', true)], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  await w.clock.advance(120_000)
  expect(w.writes).toEqual([])
  expect(w.tools).toEqual([])
  expect(w.spawns).toEqual([])
})

test('the claim is written where hold.py says it lives', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(w.runs).toContainEqual(['python3', `${w.root}/steering/enroll/hold.py`, '--claim-path', 'ps-1'])
  expect(w.writes.map(x => x.path)).toEqual([CLAIM_PATH])
  expect(JSON.parse(w.writes[0]?.text ?? '{}')).toEqual({ provider_session: 'ps-1', module: '0.8.99', at: 1000 })
})

test('a compaction keeps the line rebrief.py gives it, and a precompute passes through', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  await $.session.compact({ trigger: 'manual', messages: [MESSAGE], instructions: 'the plan' } as never)
  await $.session.compact({ trigger: 'precompute', messages: [MESSAGE], instructions: 'the plan' } as never)
  expect(w.runs).toContainEqual(['python3', `${w.root}/steering/enroll/rebrief.py`, '--keep', 's1'])
  expect(w.compacts[0]?.instructions).toBe('the plan\nKeep verbatim: steering session s1; branch b; checkpoint https://github.com/example-org/example-repo/pull/1.')
  expect(w.compacts[1]).toEqual({ trigger: 'precompute', instructions: 'the plan' })
})

test('a compaction with no keep line from rebrief.py still keeps the session', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }], keep: '' })
  await begin($)
  await w.clock.settle()
  await $.session.compact({ trigger: 'manual', messages: [MESSAGE] } as never)
  expect(w.compacts[0]?.instructions).toBe('Keep verbatim: steering session s1.')
})

// The plugin holds every session's stream, the seat's included; a session is never asked to arm or
// reconnect one (owner ruling, 2026-10-11, #5641). Today a session told its stream was down armed
// its own hold, which revoked the plugin's, and the plugin then asked it to connect again.
test('a revoked stream is held again by the plugin, and the session is asked nothing', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [line(null, 'closed', true)], code: 3 }, { lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  await w.clock.advance(120_000)
  expect(w.spawns.length).toBe(2)
  expect(w.submits).toEqual([])
  expect(w.appends).toEqual([])
})

// Measured 2026-10-13 (#6308): a retired session's hold was refused for good, the module stopped
// it and said nothing, and the session went deaf — it could neither reconnect nor exit, and the
// owner found out only by typing into it. A refusal no retry outlives now starts one turn that
// says the refusal, the remedy, and the retire that may stand behind it.
test('a hold refused for good starts one turn saying the refusal, the remedy and the exit path', async ($, on) => {
  const refused = JSON.stringify({ id: null, kind: 'refused', wakes: false,
    why: 'refused 401: session-token-locator-read.', retry: false,
    remedy: 'run /2mw2lt:connect, which the plugin\'s hold follows' }) + '\n'
  const w = world(on, { rounds: [{ lines: [refused], code: 1 }, { lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(w.spawns.length).toBe(1)
  expect(w.submits.length).toBe(1)
  expect(w.submits[0]).toContain('refused 401: session-token-locator-read')
  expect(w.submits[0]).toContain('/2mw2lt:disconnect')
  expect(w.submits[0]).toContain('run /2mw2lt:connect, which the plugin\'s hold follows')
  await w.clock.advance(120_000)
  expect(w.spawns.length).toBe(1)                          // the loop stopped; the turn is not repeated
  expect(w.submits.length).toBe(1)
})

// How many holds the two loops over the backoff's rungs take (this one and the one that reads each
// wait it was shown, below). The first needs a wait past the first rung's second; the second needs
// draws enough that one value cannot pass for many: eight over a second are all equal one run in 10^21.
// Neither asserts the schedule or its cap, which the waits are drawn under: a hold past the eighth
// would show nothing either checks.
// A loop here is paid in real time. Each turn of the fake clock costs some — about 5 ms on a quiet
// host, with nothing pending — and the kit ends every test at five seconds, a bound it lets no test
// state. At thirty holds each of these took 1.1 s, and one crossed the bound on a loaded runner (#8409).
const HOLDS = 8

test('a contested stream keeps backing off however long each hold lasted, so two holders do not trade it every second', async ($, on) => {
  const holds = Array.from({ length: HOLDS }, () => ({ lines: [], code: 3, holdMs: 61_000 }))
  const w = world(on, { agent: true, rounds: [...holds, { lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  const waits: number[] = []
  for (let i = 0; i < holds.length; i++) {
    await w.clock.advance(61_000)
    await w.clock.settle()
    const shown = lastHold(w)
    const waitMs = Math.round((shown.next_at - shown.at) * 1000)
    waits.push(waitMs)
    await w.clock.advance(waitMs)
    await w.clock.settle()
  }
  expect(w.spawns.length).toBe(holds.length + 1)
  // Each wait is drawn over a rung that doubles past the first; a reset to the first rung never waits
  // past it. Seven draws above that rung all fall within a second one run in a hundred million.
  expect(waits.slice(1).some(ms => ms > 1000)).toBe(true)
})

// Measured 2026-12-11 (#12733): after an agent's uplink reopened, two holds of one session traded its
// stream about every second. The door writes every directive the session has not acknowledged to
// each new hold again, and each arm counted that replay as a wake, which put its backoff back on the
// first rung.
test('a contested hold handed again what the session is already owed keeps backing off', async ($, on) => {
  const n = 8
  const holdPolls = Array.from({ length: n }, (_, i) => [admitted(`h-${i + 1}`, 's1', [{ id: 'e1', kind: 'envelope', wakes: true }]),
    framesOf({ id: null, kind: 'closed', wakes: true, why: 'revoked' })]).flat()
  const w = world(on, { agent: true, holdRoute: true, holdPolls })
  await begin($)
  await w.clock.settle()
  const waits: number[] = []
  for (let i = 0; i < n; i++) {
    const shown = lastHold(w)
    expect(shown?.state).toBe('retrying')
    const waitMs = Math.round((shown.next_at - shown.at) * 1000)
    waits.push(waitMs)
    await w.clock.advance(waitMs)
    await w.clock.settle()
  }
  expect(framesFetches(w).filter(f => !f.url.includes('?hold=')).length).toBe(n + 1)
  expect(waits.slice(1).some(ms => ms > 1000)).toBe(true)
})

// The agent says when another hold of the session there took its stream (#12733): this hold then
// asks to be admitted only once that one ends, rather than taking the stream back and having it
// taken back in turn, and holds as before once admitted.
// A loop that yields asks again within 15 s from its first ask, though it was on a higher rung when
// another hold superseded it (#12733 review). The wait is a draw over the rung: each first ask after a
// supersession is drawn here from the 60 s rung, which an uncapped draw passes 15 s on three in four.
test('a yielding hold asks again within its cap from its first ask, whatever rung it was on', async ($, on) => {
  let n = 0
  const arm = (why: 'revoked', superseded = false) =>
    [admitted(`h-${++n}`), framesOf({ id: null, kind: 'closed', wakes: false, why, ...(superseded ? { superseded } : {}) })]
  const climb = Array.from({ length: 7 }, () => arm('revoked')).flat()
  const cycles = Array.from({ length: 6 }, () => [...arm('revoked'), ...arm('revoked'), ...arm('revoked', true)]).flat()
  const w = world(on, { agent: true, holdRoute: true, holdPolls: [...climb, ...cycles, admitted('h-last')] })
  await begin($)
  await w.clock.settle()
  const yielded: number[] = []
  for (let i = 0; i < 7 + 18; i++) {
    const shown = lastHold(w)
    expect(shown?.state).toBe('retrying')
    const waitMs = Math.round((shown.next_at - shown.at) * 1000)
    if (String(shown.refusal).includes('held again once that one ends')) yielded.push(waitMs)
    await w.clock.advance(waitMs)
    await w.clock.settle()
  }
  expect(yielded.length).toBe(6)
  expect(yielded.every(ms => ms <= 15_000)).toBe(true)
  expect(lastHold(w).hold).toBe('h-last')
})

test('a hold another of its session superseded yields until that one ends, and stops yielding once admitted', async ($, on) => {
  const w = world(on, { agent: true, holdRoute: true, holdPolls: [admitted(),
    framesOf({ id: null, kind: 'closed', wakes: true, why: 'revoked', superseded: true }),
    poll(409, { refused: 'another hold of this session stands on this machine; this one is held again once that one ends', retry: true }),
    admitted('h-2'), framesOf({ id: null, kind: 'closed', wakes: false, why: 'uplink' }), admitted('h-3')] })
  await begin($)
  await w.clock.settle()
  for (let i = 0; i < 12; i++) await w.clock.advance(1_000)
  const fetches = framesFetches(w).filter(f => f.method !== 'DELETE')
  expect(fetches.map(f => f.url.split('/frames')[1])).toEqual(['', '?hold=h-1', '', '', '?hold=h-2', '', '?hold=h-3'])
  expect(fetches.map(f => f.headers['X-Steering-Hold-Yield'] ?? '')).toEqual(['', '', '1', '1', '', '', ''])
  expect(w.logs.some(l => l.includes('the hold exited 3: the stream closed: revoked, superseded by another hold of this session'))).toBe(true)
  expect(w.submits).toEqual([])                          // the session is asked nothing
  expect(lastHold(w).hold).toBe('h-3')
})

test('a hold that ends badly says why in the debug log, and one that broke its recording is held again', async ($, on) => {
  const w = world(on, { enrolled: false, rounds: [
    { lines: [{ stderr: 'cannot record stream frames at /ws/x: disk full\n' }], code: 4 },
    { lines: [{ stderr: 'refused: no fresh holder claim for ps-1; the plugin\'s module starts this hold\n' }], code: 1 },
    { lines: [], code: 0, hold: never },
  ] })
  await begin($)
  await w.clock.settle()
  w.enrolled = true
  await $.tool.call({ tool: 'Bash', command: 'python3 /p/steering/enroll/connect.py --current' } as never)
  await w.clock.settle()
  await w.clock.advance(5_000)
  expect(w.spawns.length).toBe(3)
  expect(w.logs.some(l => /exited 4/.test(l) && l.includes('disk full'))).toBe(true)
  expect(w.logs.some(l => /exited 1/.test(l) && l.includes('no fresh holder claim'))).toBe(true)
})

// Measured 2026-10-13: a session ran connect as `python3 $E/connect.py`, which `invokes` cannot see,
// and held no stream for its whole life while connect said the plugin held it.
test('a connect the command does not name still starts the hold, from the record connect wrote', async ($, on) => {
  const w = world(on, { enrolled: false, rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(w.spawns.length).toBe(0)
  w.enrolled = true
  w.connected = '1791854530.9'
  await $.tool.call({ tool: 'Bash', command: 'python3 $E/connect.py --current' } as never)
  await w.clock.settle()
  expect(w.spawns.length).toBe(1)
  await $.tool.call({ tool: 'Bash', command: 'ls' } as never)
  await w.clock.settle()
  expect(w.spawns.length).toBe(1)                       // one record asks for one start
})

test('a connect run where no command of this session shows it starts the hold within a refresh', async ($, on) => {
  const w = world(on, { enrolled: false, rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  w.enrolled = true
  w.connected = '1791854530.9'
  await w.clock.advance(60_000)
  await w.clock.settle()
  expect(w.spawns.length).toBe(1)
})

test('a connect whose enrolment lookup failed keeps its record for the next refresh', async ($, on) => {
  const w = world(on, { enrolled: false, rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  w.enrolled = true
  w.sessionLookupCode = 1
  w.connected = '1791854530.9'
  await $.tool.call({ tool: 'Bash', command: 'python3 $E/connect.py --current' } as never)
  await w.clock.settle()
  expect(w.spawns.length).toBe(0)
  w.sessionLookupCode = 0
  await w.clock.advance(60_000)
  await w.clock.settle()
  expect(w.spawns.length).toBe(1)
})

test('a connect record from before the session started asks for no second start', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  w.connected = '1791854530.9'
  await begin($)
  await w.clock.settle()
  await w.clock.advance(60_000)
  await $.tool.call({ tool: 'Bash', command: 'ls' } as never)
  await w.clock.settle()
  expect(w.spawns.length).toBe(1)
})

// Measured 2026-12-31 (#15587): a session installed its folder, connected and took the seat in one
// process. Its claim was written once and never refreshed, so the Stop hook asked it for a second hold.
test('a session that installs its workspace, connects and takes the seat keeps one claim fresh', async ($, on) => {
  const w = world(on, { enrolled: false, rounds: [{ lines: ['{"kind":"held","hold":"h1","wakes":false}\n'], code: 0, hold: never }] })
  w.claimFails = true                                   // the folder is no workspace yet
  await begin($)
  await w.clock.settle()
  expect(w.writes).toEqual([])
  w.claimFails = false                                  // the install, run in the background, made it one
  let claimedAtConnect = 0
  const answered = w.bash
  Object.defineProperty(w, 'bash', { get: () => {
    claimedAtConnect = w.writes.filter(at => at.path === CLAIM_PATH).length
    w.enrolled = true
    w.connected = '1791854530.9'
    return answered
  } })
  await $.tool.call({ tool: 'Bash', command: 'python3 /p/steering/enroll/connect.py --current' } as never)
  await w.clock.settle()
  expect(claimedAtConnect).toBe(1)                      // so connect finds the claim, and says to arm no hold
  expect(w.spawns.length).toBe(1)
  await $.tool.call({ tool: 'Bash', command: 'python3 /p/steering/promote.py' } as never)
  for (let i = 0; i < 10; i++) {
    await w.clock.advance(60_000)
    await w.clock.settle()
    const last = JSON.parse(w.writes.filter(at => at.path === CLAIM_PATH).at(-1)!.text)
    expect(last.at).toBe((1_000_000 + (i + 1) * 60_000) / 1000)
    expect(last.hold.state).toBe('holding')
  }
  expect(w.spawns.length).toBe(1)
})

test('a connect run in the command that installs starts the hold, and yields to one the session armed', async ($, on) => {
  const w = world(on, { enrolled: false, agent: true, holdRoute: true, holdPolls: [admitted()] })
  w.claimFails = true
  await begin($)
  await w.clock.settle()
  const answered = w.bash
  Object.defineProperty(w, 'bash', { get: () => { w.claimFails = false; w.enrolled = true; return answered } })
  await $.tool.call({ tool: 'Bash', command: 'sh setup.sh' } as never)
  await w.clock.settle()
  const polls = framesFetches(w).filter(f => f.method !== 'DELETE')
  expect(polls.map(f => f.headers['X-Steering-Hold-Yield'] ?? '')).toEqual(['1', ''])
  expect(lastHold(w).state).toBe('holding')
})

test('a project with no workspace is not asked for a claim path every minute', async ($, on) => {
  const w = world(on, { enrolled: false })
  w.claimFails = true
  await begin($)
  await w.clock.settle()
  await w.clock.advance(300_000)
  expect(w.runs.filter(argv => argv.includes('--claim-path')).length).toBe(1)
  expect(w.writes).toEqual([])
})

test('exit releases the claim and holds nothing more', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0 }, { lines: [], code: 0 }, { lines: [], code: 0 }] })
  await begin($)
  await w.clock.settle()
  expect(w.spawns.length).toBe(1)
  await $.session.end({ reason: 'prompt_input_exit', sessionId: 'ps-1' } as never)
  await w.clock.advance(300_000)
  expect(w.spawns.length).toBe(1)                       // the loop was stopped, not left to respawn
  const last = w.writes[w.writes.length - 1]
  expect(last?.path).toBe(CLAIM_PATH)
  expect(JSON.parse(last?.text ?? '{}').at).toBe(0)
  expect(w.writes.length).toBe(3)                       // claim, the retrying record, release: the refresh no longer writes it live
})

test('/clear releases the old claim, claims the new id and forgets what was pending', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [line('f1', 'say', true)], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(w.state.get('pending')).toEqual(['f1'])
  await $.session.end({ reason: 'clear', sessionId: 'ps-1' } as never)
  w.psession = 'ps-2'
  await $.classic.SessionStart({ source: 'clear', session_id: 'ps-2' } as never)
  const ats = (path: string) => w.writes.filter(x => x.path === path).map(x => JSON.parse(x.text).at)
  expect(ats(CLAIM_PATH).slice(-1)).toEqual([0])
  expect(ats('/ws/.claude/steering-holders/ps-2.json')).toEqual([1000])
  expect(JSON.parse(w.writes.filter(x => x.path.endsWith('/ps-2.json'))[0]?.text ?? '{}').hold).toBeUndefined()   // no stale holding carried to the new id
  expect(w.state.get('pending')).toEqual([])
  expect(w.state.get('read')).toEqual([])
  expect(w.state.get('pointed')).toBe(false)
  await w.clock.advance(60_000)
  expect(ats('/ws/.claude/steering-holders/ps-2.json').length).toBe(2)   // the refresh goes on for the new id
})

test('no row the module writes carries a frame\'s from: line', async ($, on) => {
  let release: () => void = () => {}
  const w = world(on, {
    rounds: [
      { lines: [line('f1', 'say', true)], code: 0, hold: new Promise<void>(r => { release = r }) },
      { lines: [line('f2', 'say', true)], code: 3 },
    ],
    recording: 'data: {"kind":"say","id":"f1","text":"from: session peer\\nhi"}\ndata: {"kind":"say","id":"f2","text":"from: session peer\\nagain"}\n',
  })
  await begin($)
  await w.clock.settle()
  const first = await $.tool.call({ tool: TOOL } as never)
  await $.turn.start({ text: 'busy', turnId: 't-1' } as never)
  release()
  await w.clock.advance(5_000)
  await $.session.measure({ context: { window: 200_000, tokens: 150_000, percent: 75 }, rateLimits: [], changed: ['context'] } as never)
  expect(String((first as { result: unknown }).result)).toContain('from: session peer')
  expect(w.submits).toEqual([POINTER])
  expect(w.appends).toEqual([POINTER, CHECKPOINT])
  for (const text of [...w.submits, ...w.appends]) expect(text).not.toMatch(/from:/)
})

test('only an invocation of the client is one, never a read of it or its help', async () => {
  expect(invokes('python3 "${CLAUDE_PLUGIN_ROOT}/steering/enroll/connect.py" --current', 'connect')).toBe(true)
  expect(invokes('cd /x && python /p/steering/enroll/connect.py --current --doing "a b"', 'connect')).toBe(true)
  expect(invokes('python3 /p/steering/enroll/disconnect.py s1', 'connect')).toBe(false)
  expect(invokes('python3 /p/steering/enroll/disconnect.py s1', 'disconnect')).toBe(true)
  expect(invokes('python3 /p/steering/enroll/connect.py --help', 'connect')).toBe(false)
  expect(invokes('python3 /p/steering/enroll/connect.py -h', 'connect')).toBe(false)
  expect(invokes('cat /p/steering/enroll/connect.py', 'connect')).toBe(false)
  expect(invokes('grep -n plugin_line /p/steering/enroll/connect.py', 'connect')).toBe(false)
  expect(invokes('python3 /p/steering/enroll/connect.py.bak', 'connect')).toBe(false)
  expect(invokes('python3 "$(dirname "$x")/steering/enroll/connect.py" --current', 'connect')).toBe(true)
  expect(invokes('python3 "$ws/my plugins/steering/enroll/connect.py" --current', 'connect')).toBe(true)
  expect(invokes('python3 "$(dirname "$x")/steering/enroll/connect.py" --help', 'connect')).toBe(false)
  expect(invokes('python3 "$(dirname "$x")/steering/enroll/disconnect.py" s1', 'connect')).toBe(false)
})

// Since #10540 the skills print the interpreter as "${STEERING_PYTHON:-python3}", an agent may
// resolve it to an absolute path, and a harness with no plugin root runs a client through the
// workspace's stable launcher. A matcher blind to these lets a subagent's lifecycle verb through
// (#3342) and never stops the hold after a disconnect.
test('the interpreter forms the skills print and resolve are runs, and still never a read', async () => {
  const p = '/p/steering/enroll'
  expect(invokes(`"\${STEERING_PYTHON:-python3}" "${p}/connect.py" --current`, 'connect')).toBe(true)
  expect(invokes(`\${STEERING_PYTHON:-python3} ${p}/connect.py --current`, 'connect')).toBe(true)
  expect(invokes(`"$STEERING_PYTHON" ${p}/connect.py --current`, 'connect')).toBe(true)
  expect(invokes(`"\${STEERING_PYTHON:-python3}" "${p}/disconnect.py" s1`, 'disconnect')).toBe(true)
  expect(invokes(`"\${STEERING_PYTHON:-python3}" "${p}/disconnect.py" s1`, 'connect')).toBe(false)
  expect(invokes(`"\${STEERING_PYTHON:-python3}" "${p}/connect.py" --help`, 'connect')).toBe(false)
  expect(invokes(`/opt/agent/python/bin/python3.12 ${p}/connect.py --current`, 'connect')).toBe(true)
  expect(invokes(`"/opt/my tools/py/bin/python3" "${p}/connect.py" --current`, 'connect')).toBe(true)
  expect(invokes(`/usr/bin/python3 ${p}/connect.py -h`, 'connect')).toBe(false)
  expect(invokes(`python3.12 ${p}/connect.py --current`, 'connect')).toBe(true)
  expect(invokes(`cat "${p}/connect.py"`, 'connect')).toBe(false)
  expect(invokes(`grep -n STEERING_PYTHON "${p}/connect.py"`, 'connect')).toBe(false)
  expect(invokes(`"\${STEERING_PYTHON:-python3}" "${p}/connect.py.bak"`, 'connect')).toBe(false)
  expect(invokes(`/x/mypython3 ${p}/connect.py`, 'connect')).toBe(false)
  expect(invokes(`"\${STEERING_PYTHON:-python3}" "/p/steering/promote.py"`, 'promote', 'steering')).toBe(true)
})

// The launcher's `exec <name>` runs the current install's steering/enroll/<name>.py with the rest of
// the argv (steering/enroll/launch.py), so it is that client's run.
test('the stable launcher\'s exec form runs the client it names', async () => {
  const run = (rest: string) => `"\${STEERING_PYTHON:-python3}" "$ws/.claude/steering-launch.py" exec ${rest}`
  expect(invokes(run('checkpoint s1 handover --text-file n.md'), 'checkpoint')).toBe(true)
  expect(invokes(`"\${STEERING_PYTHON:-python3}" /w/.claude/steering-launch.py exec checkpoint s1 exit --text-file n`, 'checkpoint')).toBe(true)
  expect(invokes(run('checkpoint --help'), 'checkpoint')).toBe(false)
  expect(invokes(run('hold --until-event s1'), 'hold')).toBe(true)
  expect(invokes(run('hold --until-event s1'), 'connect')).toBe(false)
  expect(invokes(run('checkpoints s1'), 'checkpoint')).toBe(false)
  expect(invokes(`f=$(${run('hold --frame-path s1')})`, 'hold')).toBe(true)
  // Only for the enroll clients the launcher serves; a client elsewhere is never reached through it.
  expect(invokes(run('promote'), 'promote', 'steering')).toBe(false)
  expect(invokes(`cat "$ws/.claude/steering-launch.py"`, 'checkpoint')).toBe(false)
  expect(invokes(`grep -n exec "$ws/.claude/steering-launch.py"`, 'hold')).toBe(false)
  expect(lifecycle(run('checkpoint s1 handover --text-file n.md'))).toBe('checkpoint')
  expect(lifecycle(run('verb announce s1 as acct on b doing "w"'))).toBe('announce')
  expect(lifecycle(run('verb done s1 "r"'))).toBe(null)
  expect(lifecycle(run('hold --until-event s1'))).toBe(null)
  expect(lifecycle(`"\${STEERING_PYTHON:-python3}" "/p/steering/enroll/disconnect.py" s1`)).toBe('disconnect')
  expect(lifecycle(`"\${STEERING_PYTHON:-python3}" "/p/steering/enroll/verb.py" announce s1 as a on b doing "w"`)).toBe('announce')
})

test('lifecycle names the enrolment verb a command runs, or none', () => {
  expect(lifecycle('python3 /p/steering/enroll/connect.py --current')).toBe('connect')
  expect(lifecycle('python3 "/p/steering/enroll/disconnect.py" s1')).toBe('disconnect')
  expect(lifecycle('python3 /p/steering/enroll/checkpoint.py s1 handover https://github.com/example-org/example-repo/pull/1')).toBe('checkpoint')
  expect(lifecycle('python3 /p/steering/enroll/ack.py s1 01JENV')).toBe('ack')
  expect(lifecycle('python3 /p/steering/enroll/say.py --to peer s1 hello')).toBe('say')
  expect(lifecycle('python3 /p/steering/enroll/verb.py announce s1 as acct on b doing "w"')).toBe('announce')
  expect(lifecycle('python3 "$ws/my plugins/steering/enroll/verb.py" announce s1 x')).toBe('announce')
  // The board's verbs and a read of a client are not the enrolment lifecycle.
  expect(lifecycle('python3 /p/steering/enroll/verb.py wait s1 for checks 1')).toBe(null)
  expect(lifecycle('python3 /p/steering/enroll/verb.py done s1')).toBe(null)
  expect(lifecycle('python3 /p/steering/enroll/taking.py s1 branch')).toBe(null)
  expect(lifecycle('cat /p/steering/enroll/say.py')).toBe(null)
  expect(lifecycle('grep -n say /p/steering/enroll/say.py')).toBe(null)
  expect(lifecycle('python3 /p/steering/enroll/connect.py --help')).toBe(null)
  expect(lifecycle('python3 /p/steering/enroll/say.py -h')).toBe(null)
  expect(lifecycle('printf hi')).toBe(null)
})

const ack = (w: ReturnType<typeof world>) => w.runs.filter(argv => String(argv[1]).endsWith('/steering/enroll/ack.py')).map(argv => argv[3])

test('a frame delivered while the tool runs is acked once, never re-added', async ($, on) => {
  let emit: () => void = () => {}
  const w = world(on, {
    rounds: [{ lines: [line('e1', 'envelope', true), new Promise<void>(r => { emit = r }), line('e2', 'envelope', true)], code: 0, hold: never }],
    recording: 'data: {"kind":"envelope","id":"e1","ulid":"U1"}\ndata: {"kind":"envelope","id":"e2","ulid":"U2"}\n',
  })
  await begin($)
  await w.clock.settle()
  let release: () => void = () => {}
  w.holdNextGet = { key: 'pending', release: new Promise<void>(r => { release = r }) }
  emit()
  await w.clock.settle()                       // the loop has read pending and waits there
  const first = $.tool.call({ tool: TOOL } as never)
  await w.clock.settle()
  release()
  await first
  await w.clock.settle()
  await $.tool.call({ tool: TOOL } as never)
  expect(ack(w).filter(u => u === 'U1')).toEqual(['U1'])
  expect(ack(w).filter(u => u === 'U2')).toEqual(['U2'])
})

// The engine's own state, not the stand-in: a dispatch reads what it held at its first read until
// it writes (#7516). The frames call and the hold loop are two dispatches, so a frame the loop adds
// while a call runs must survive the call's write-back with a pointer of its own, and a frame a
// call returned must not come back with the loop's next one.
test('under the engine state, a frame that arrives mid-call is pointed and returned once', async ($, on) => {
  let second: () => void = () => {}
  let third: () => void = () => {}
  const w = world(on, {
    engineState: true,
    rounds: [{ lines: [line('f1', 'say', true), new Promise<void>(r => { second = r }), line('f2', 'say', true),
      new Promise<void>(r => { third = r }), line('f3', 'say', true)], code: 0, hold: never }],
    recording: ['f1', 'f2', 'f3'].map(id => `data: {"kind":"say","id":"${id}"}\n`).join(''),
  })
  await begin($)
  await w.clock.settle()
  await $.turn.start({ text: 'the pointer', turnId: 't-1' } as never)
  let open: () => void = () => {}
  w.readGate = new Promise<void>(r => { open = r })
  const reading = $.tool.call({ tool: TOOL } as never)
  await w.clock.settle()
  second()
  await w.clock.settle()
  open()
  expect(await reading).toEqual({ result: stamped('{"kind":"say","id":"f1"}') })
  await w.clock.settle()
  expect(w.appends).toEqual([POINTER])                // f2 is owed a pointer of its own
  third()
  await w.clock.settle()
  expect(await $.tool.call({ tool: TOOL } as never)).toEqual({ result: stamped('{"kind":"say","id":"f2"}\n{"kind":"say","id":"f3"}') })
})

test('a frame that arrives while the tool runs gets its own pointer', async ($, on) => {
  let emit: () => void = () => {}
  const w = world(on, {
    rounds: [{ lines: [line('f1', 'say', true), new Promise<void>(r => { emit = r }), line('f2', 'say', true)], code: 0, hold: never }],
    recording: 'data: {"kind":"say","id":"f1"}\n',
  })
  await begin($)
  await w.clock.settle()
  await $.turn.start({ text: 'the pointer', turnId: 't-1' } as never)   // the model calls the tool in a turn
  let open: () => void = () => {}
  w.readGate = new Promise<void>(r => { open = r })
  const reading = $.tool.call({ tool: TOOL } as never)
  await w.clock.settle()
  emit()
  await w.clock.settle()
  open()
  await reading
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER])
  expect(w.appends).toEqual([POINTER])
})

// A frame arrives in a turn that is running, and the pointer is appended to it.
async function arrivesInTurn($: any, on: On, recording = '') {
  let arrive!: () => void
  const gate = new Promise<void>(r => { arrive = r })
  const w = world(on, { rounds: [{ lines: [gate, line('e1', 'envelope', true)], code: 0, hold: never }], recording })
  await begin($)
  await w.clock.settle()
  await $.turn.start({ text: 'connecting', turnId: 't-1' } as never)
  arrive()
  await w.clock.settle()
  return w
}

test('a pointer appended into a turn that ends without reading it is sent again as a prompt, once', async ($, on) => {
  const w = await arrivesInTurn($, on)
  expect(w.appends).toEqual([POINTER])
  await $.turn.complete({ turnId: 't-1', text: 'done' } as never)
  await w.clock.advance(2_000)
  expect(w.submits).toEqual([POINTER])
  await $.turn.start({ text: 'the pointer', turnId: 't-2' } as never)   // the model ignores this one too
  await $.turn.complete({ turnId: 't-2', text: 'done' } as never)
  await w.clock.advance(2_000)
  expect(w.submits).toEqual([POINTER])
})

test('a pointer is sent again only once the session is idle, and not after the session disconnected', async ($, on) => {
  const w = await arrivesInTurn($, on)
  await $.turn.complete({ turnId: 't-1', text: 'done' } as never)
  await $.turn.start({ text: 'the person typed', turnId: 't-2' } as never)   // a turn starts inside the window
  await w.clock.advance(2_000)
  expect(w.submits).toEqual([])
  expect(w.appends).toEqual([POINTER])   // nothing new is put into the turn that began
  await $.turn.complete({ turnId: 't-2', text: 'done' } as never)
  await w.clock.advance(2_000)
  expect(w.submits).toEqual([POINTER])
})

test('a pointer appended into a turn is not sent again after the session disconnected', async ($, on) => {
  const w = await arrivesInTurn($, on)
  w.enrolled = false
  await $.tool.call({ tool: 'Bash', command: 'python3 "/p/steering/enroll/disconnect.py" s1' } as never)
  await $.turn.complete({ turnId: 't-1', text: 'done' } as never)
  await w.clock.advance(2_000)
  expect(w.submits).toEqual([])
})

test('a turn that read its appended pointer sends nothing more', async ($, on) => {
  const w = await arrivesInTurn($, on, 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\n')
  await $.tool.call({ tool: TOOL } as never)
  await $.turn.complete({ turnId: 't-1', text: 'done' } as never)
  await w.clock.advance(2_000)
  expect(w.submits).toEqual([])
})

test('a pointer submitted as a prompt is not sent again by the turn it started', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [line('e1', 'envelope', true)], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER])
  await $.turn.start({ text: POINTER, turnId: 't-1' } as never)
  await $.turn.complete({ turnId: 't-1', text: 'done' } as never)
  await w.clock.advance(2_000)
  expect(w.submits).toEqual([POINTER])
})

// A pointer sent as a prompt whose turn dies on an API error (a 429) was never read. It must not
// stand in the way of the next one, and must not be sent again into the same refusal.
test('a pointer whose turn ended on an API error does not block the next frame, and is not sent again', async ($, on) => {
  let next!: () => void
  const gate = new Promise<void>(r => { next = r })
  const w = world(on, { rounds: [{ lines: [line('e1', 'envelope', true), gate, line('f2', 'say', true)], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER])
  await $.turn.start({ text: POINTER, turnId: 't-1' } as never)
  await $.turn.complete({ turnId: 't-1', text: '', reason: 'error' } as never)
  await w.clock.advance(60_000)
  expect(w.submits).toEqual([POINTER])
  next()
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER, POINTER])
})

test('a pending frame the recording does not hold yet is said so and stays pending', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [line('f1', 'say', true)], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  const early = await $.tool.call({ tool: TOOL } as never)
  w.recording = 'data: {"kind":"say","id":"f1","text":"hi"}\n'
  const later = await $.tool.call({ tool: TOOL } as never)
  // Said by name, never "Nothing is waiting." (#13367): the ledger and the recording disagree.
  expect((early as { result: unknown }).result).toBe(stamped(unrecorded(['f1'], [])))
  expect((later as { result: unknown }).result).toBe(stamped('{"kind":"say","id":"f1","text":"hi"}'))
  expect(w.submits).toEqual([POINTER])          // a frame still missing does not wake the session again
})

// The recording's path is a local read too, and a busy host may not answer it (#13123). Read as an
// empty recording, it had the tool say "Nothing is waiting." over frames still pending and spend
// their pointer. The client's words go with the frames instead, and nothing is read or acknowledged.
test('a recording path the host did not answer is said so, and the frames stay pending', async ($, on) => {
  const w = world(on, {
    rounds: [{ lines: [line('e1', 'envelope', true)], code: 0, hold: never }],
    // Read, this recording would be acknowledged and proved: neither may happen.
    recording: 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\n',
  })
  const busy = 'the workspace lookup from /ws/checkout took longer than 30s; the machine is busy, so run it again'
  w.framePath = { code: 1, stderr: `${busy}\n` }
  await begin($)
  await w.clock.settle()
  const got = await $.tool.call({ tool: TOOL } as never)
  expect((got as { result: string }).result).toBe(stamped(`The waiting frames could not be read (hold.py --frame-path exited 1: ${busy}); call frames again.`))
  expect(w.state.get('pending')).toEqual(['e1'])
  expect(w.state.get('read')).toBeUndefined()
  expect(ack(w)).toEqual([])
  expect(w.stdins).toEqual([])
  expect(w.state.get('pointed')).toBe(false)
  await w.clock.advance(2_000)
  expect(w.submits).toEqual([POINTER])          // not sent again into the same unanswered read
  w.framePath = { code: 0, stderr: '' }
  const again = await $.tool.call({ tool: TOOL } as never)
  expect((again as { result: string }).result).toBe(stamped('{"kind":"envelope","id":"e1","ulid":"01JENV"}'))
  expect(ack(w)).toEqual(['01JENV'])
  expect(w.state.get('pending')).toEqual([])
})

test('a recording path read that said nothing, or whose client broke, is an unanswered read too', async ($, on) => {
  const w = world(on, {
    rounds: [{ lines: [line('f1', 'say', true)], code: 0, hold: never }],
    // Read, the say would be receipted: it must not be.
    recording: 'data: {"kind":"say","id":"f1"}\n',
  })
  await begin($)
  await w.clock.settle()
  const said = async () => ((await $.tool.call({ tool: TOOL } as never)) as { result: string }).result
  w.framePath = { code: 1, stderr: '  \n' }
  expect(await said()).toBe(stamped('The waiting frames could not be read (hold.py --frame-path exited 1); call frames again.'))
  // A run the engine broke carries the kit's own words for it, which are not this module's to pin.
  w.runAborted = true
  expect(await said()).toMatch(/^The waiting frames could not be read \(hold\.py --frame-path broke: [^\n]+\); call frames again\.\n\n2mw2lt frames result \{"claim":"ps-1"\}$/)
  w.runAborted = false
  expect(w.state.get('pending')).toEqual(['f1'])
  expect(w.runs.filter(argv => argv.includes('--read-say'))).toEqual([])
})

// A subagent's command is its own: a connect or a disconnect it runs never stops, restarts or clears the
// parent's hold, which only the parent's own loop controls (#5688).
test('a subagent\'s connect or disconnect leaves the parent\'s hold, session and seat as they were', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }, { lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(w.spawns.length).toBe(1)
  w.state.set('seat', 'the rulings')
  await $.tool.call({ tool: 'Bash', command: 'python3 "/p/steering/enroll/disconnect.py" s1', agentId: 'sub-1' } as never)
  await $.tool.call({ tool: 'Bash', command: 'python3 /p/steering/enroll/connect.py --current', agentId: 'sub-1' } as never)
  await w.clock.settle()
  await w.clock.advance(120_000)
  expect(w.spawns.length).toBe(1)                       // neither stopped nor restarted
  expect(w.state.get('session')).toBe('s1')
  expect(w.state.get('seat')).toBe('the rulings')
})

// A subagent presents its parent's credential: its provider session id is inherited, so its
// lifecycle verbs are refused before they run — the seat tools' own refusal's shape (#3342).
test('a subagent\'s lifecycle verbs are refused, and the parent\'s enrolment never learns of them', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  for (const [command, verb] of [
    ['python3 /p/steering/enroll/connect.py --current', 'connect'],
    ['python3 "/p/steering/enroll/disconnect.py" s1', 'disconnect'],
    ['python3 /p/steering/enroll/checkpoint.py s1 handover https://github.com/example-org/example-repo/pull/1', 'checkpoint'],
    ['python3 /p/steering/enroll/ack.py s1 01JENV', 'ack'],
    ['python3 /p/steering/enroll/say.py --to peer s1 hello', 'say'],
    ['python3 /p/steering/enroll/verb.py announce s1 as acct on b doing "w"', 'announce'],
    // The forms the skills print (#10540) and the stable launcher's.
    ['"${STEERING_PYTHON:-python3}" "/p/steering/enroll/disconnect.py" s1', 'disconnect'],
    ['"${STEERING_PYTHON:-python3}" "$ws/.claude/steering-launch.py" exec checkpoint s1 handover --text-file n.md', 'checkpoint'],
    ['"${STEERING_PYTHON:-python3}" "$ws/.claude/steering-launch.py" exec verb announce s1 as acct on b doing "w"', 'announce'],
  ] as const) {
    const got = await $.tool.call({ tool: 'Bash', command, agentId: 'sub-1' } as never)
    expect(String((got as { deny?: string }).deny)).toContain(`refused: the enrolment lifecycle is the session's own, never a subagent's (${verb}`)
  }
  // A read, a help and the session's own loop are not runs to refuse: the verb is refused by who
  // runs it, not by what it is.
  for (const command of ['cat /p/steering/enroll/connect.py', 'python3 /p/steering/enroll/connect.py --help']) {
    const got = await $.tool.call({ tool: 'Bash', command } as never)
    expect((got as { deny?: string }).deny).toBeUndefined()
  }
  const own = await $.tool.call({ tool: 'Bash', command: 'python3 /p/steering/enroll/say.py s1 hello' } as never)
  expect((own as { deny?: string }).deny).toBeUndefined()
  expect(w.spawns.length).toBe(1)                       // the parent's hold was never stopped or restarted
})

// Only the guard's own evaluation is fail-closed: a chain that breaks past it is the engine's
// error, however the harness answers it, never a refusal blaming the guard (#6208 round 1).
test('an error past the lifecycle guard propagates, and a refusal still refuses', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  w.bashThrows = true
  await begin($)
  await w.clock.settle()
  const denied = await $.tool.call({ tool: 'Bash', command: 'python3 /p/steering/enroll/connect.py --current', agentId: 'sub-1' } as never)
  expect(String((denied as { deny?: string }).deny)).toContain("the enrolment lifecycle is the session's own")
  let refused = false
  let broke = false
  try {
    const got = await $.tool.call({ tool: 'Bash', command: 'python3 /p/steering/enroll/say.py s1 hello', agentId: 'sub-1' } as never)
    refused = String((got as { deny?: string }).deny ?? '') !== ''
  } catch {
    broke = true
  }
  expect(refused || broke).toBe(true)
})

for (const [name, command] of [
  ['a refused disconnect masked by a successful shell command', 'python3 /p/steering/enroll/disconnect.py other-session; printf "finished"'],
  ['a disconnect sent as text to another pane', 'tmux send-keys -t %2 \'cd /work && python3 /p/steering/enroll/disconnect.py other-session\' Enter'],
]) test(`${name} keeps this session reachable`, async ($, on) => {
  let arrive!: () => void
  const w = world(on, { rounds: [{ lines: [new Promise<void>(resolve => { arrive = resolve }), line('after', 'say', true)], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  w.state.set('seat', 'the rulings')
  await $.tool.call({ tool: 'Bash', command } as never)
  expect(w.state.get('session')).toBe('s1')
  expect(w.state.get('seat')).toBe('the rulings')
  arrive()
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER])
  expect(w.spawns.length).toBe(1)
})

// A detached name's record can outlive it beside the one its next connect wrote (#5661): the
// lookup hands the module whichever record sorted first, and the hold keeps the enrolment Go
// admits. The admitted name is the session's from then on — its frames, its next arm — so the
// stream it holds and the name it answers by cannot drift apart.
test('a hold admitted under a reconciled name makes that name the session\'s', async ($, on) => {
  const held = JSON.stringify({ id: null, kind: 'held', wakes: false, hold: 'h7', session: 's2' }) + '\n'
  const w = world(on, {
    rounds: [{ lines: [held, line('e1', 'envelope', true)], code: 0 }, { lines: [], code: 0, hold: never }],
    recording: 'data: {"kind":"envelope","id":"e1","ulid":"01JHELD"}\n',
  })
  await begin($)
  await w.clock.settle()
  expect(w.state.get('session')).toBe('s2')
  await $.tool.call({ tool: TOOL } as never)
  await w.clock.settle()
  expect(w.runs).toContainEqual(['python3', `${w.root}/steering/enroll/hold.py`, '--frame-path', 's2'])
  await w.clock.advance(2_000)
  expect(w.spawns[1]?.slice(-1)).toEqual(['s2'])
})

test('a failed enrolment lookup after disconnect text does not mean this session left', async ($, on) => {
  let arrive!: () => void
  const w = world(on, { rounds: [{ lines: [new Promise<void>(resolve => { arrive = resolve }), line('after', 'say', true)], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  w.state.set('seat', 'the rulings')
  w.enrolled = false
  w.sessionLookupCode = 1
  await $.tool.call({ tool: 'Bash', command: 'python3 /p/steering/enroll/disconnect.py other-session; printf "finished"' } as never)
  expect(w.state.get('session')).toBe('s1')
  expect(w.state.get('seat')).toBe('the rulings')
  arrive()
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER])
})

test('disconnect ends the held enrolment even when an older name remains stored', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  w.state.set('seat', 'the rulings')
  w.enrolled = false
  w.retainedName = 'old-name\n'
  await $.tool.call({ tool: 'Bash', command: 'python3 /p/steering/enroll/disconnect.py s1' } as never)
  expect(w.state.get('session')).toBe('')
  expect(w.state.get('seat')).toBe('')
  expect(w.runs).toContainEqual(['python3', `${w.root}/steering/enroll/hold.py`, '--session-of', 'ps-1', 's1'])
})

test('a disconnect run as the skills print it ends the held enrolment', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  w.enrolled = false
  await $.tool.call({ tool: 'Bash', command: '"${STEERING_PYTHON:-python3}" "/p/steering/enroll/disconnect.py" s1' } as never)
  expect(w.state.get('session')).toBe('')
})

test('a disconnect lookup that lands after reconnect does not stop the new hold', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }, { lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  let release!: () => void
  w.enrolled = false
  w.holdNextLookup = new Promise<void>(resolve => { release = resolve })
  const leaving = $.tool.call({ tool: 'Bash', command: 'python3 /p/steering/enroll/disconnect.py s1' } as never)
  await w.clock.settle()
  w.enrolled = true
  await $.tool.call({ tool: 'Bash', command: 'python3 /p/steering/enroll/connect.py --current' } as never)
  await w.clock.settle()
  release()
  await leaving
  expect(w.state.get('session')).toBe('s1')
  expect(w.spawns.length).toBe(2)
})

test('a session that disconnects is held no more, and a later refusal adds no row', async ($, on) => {
  let end: () => void = () => {}
  const w = world(on, { enrolled: false, rounds: [{ lines: [], code: 1, hold: new Promise<void>(r => { end = r }) }] })
  await begin($)
  await w.clock.settle()
  w.enrolled = true
  await $.tool.call({ tool: 'Bash', command: 'python3 "/p/steering/enroll/connect.py" --current' } as never)
  await w.clock.settle()
  expect(w.spawns.length).toBe(1)
  w.enrolled = false
  await $.tool.call({ tool: 'Bash', command: 'python3 "/p/steering/enroll/disconnect.py" s1' } as never)
  end()
  await w.clock.settle()
  await w.clock.advance(120_000)
  expect(w.appends).toEqual([])
  expect(w.spawns.length).toBe(1)
  expect(w.state.get('session')).toBe('')
  expect(w.writes.map(x => JSON.parse(x.text).at).every(at => at > 0)).toBe(true)   // the claim stays live
})

test('a replacement hold re-points a frame whose submitted turn never started', async ($, on) => {
  const w = world(on, { rounds: [
    { lines: [line('f1', 'say', true)], code: 0 },
    { lines: [line(null, 'held', false)], code: 0, hold: never },
  ] })
  await begin($)
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER])
  await w.clock.advance(1_000)
  expect(w.spawns.length).toBe(2)
  expect(w.submits).toEqual([POINTER, POINTER])
})

test('a sleep-expired claim is refreshed before the replacement hold delivers its replay', async ($, on) => {
  const w = world(on, { recording: RECORDING, rounds: [
    { lines: [], code: 4 },
    { lines: [line('e1', 'envelope', true)], code: 0, hold: never },
  ] })
  await begin($)
  await w.clock.settle()
  await w.clock.advance(1_000)
  expect(w.spawns.length).toBe(2)
  expect(w.claimsAtSpawn).toEqual([1, 3])   // the retrying record, then the refresh before the spawn
  expect(w.submits).toEqual([POINTER])
  expect(w.state.get('pending')).toEqual(['e1'])
})

test('a child that breaks is held again after a backoff, not given up', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 'throw' }, { lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  await w.clock.advance(5_000)
  expect(w.spawns.length).toBe(2)
})

test('the checkpoint prompt goes only to a connected session', async ($, on) => {
  const w = world(on, { enrolled: false })
  await begin($)
  await w.clock.settle()
  await $.session.measure({ context: { window: 200_000, tokens: 150_000, percent: 75 }, rateLimits: [], changed: ['context'] } as never)
  expect(w.appends).toEqual([])
})

test('only an invocation of connect.py starts a hold', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  w.enrolled = false
  await begin($)
  await w.clock.settle()
  w.enrolled = true
  for (const command of ['cat /p/steering/enroll/connect.py', 'python3 /p/steering/enroll/connect.py --help', 'grep -n x /p/steering/enroll/connect.py'])
    await $.tool.call({ tool: 'Bash', command } as never)
  await w.clock.settle()
  expect(w.spawns.length).toBe(0)
  await $.tool.call({ tool: 'Bash', command: 'python3 "/p/steering/enroll/connect.py" --current' } as never)
  await w.clock.settle()
  expect(w.spawns.length).toBe(1)
})

test('a child that held for over a minute is followed at once, not after the grown backoff', async ($, on) => {
  const w = world(on, { rounds: [
    { lines: [], code: 0 }, { lines: [], code: 0 }, { lines: [], code: 0 },
    { lines: [], code: 0, holdMs: 61_000 }, { lines: [], code: 0, hold: never },
  ] })
  await begin($)
  await w.clock.settle()
  await w.clock.advance(1_000)
  await w.clock.advance(2_000)
  await w.clock.advance(4_000)
  expect(w.spawns.length).toBe(4)
  await w.clock.advance(61_000)
  await w.clock.advance(1_000)
  expect(w.spawns.length).toBe(5)
})

test('a pointer the session refused to take as a prompt is appended instead', async ($, on) => {
  const w = world(on, { submitRejects: true, rounds: [{ lines: [line('f1', 'say', true), line('f2', 'say', true)], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER])
  expect(w.appends).toEqual([POINTER])
  expect(w.state.get('pointed')).toBe(true)
})

test('a pointer dropped after the person stopped the session is appended, and offered again once they speak', async ($, on) => {
  const w = world(on, { submitDrops: true, rounds: [{ lines: [line('f1', 'say', true), line('f2', 'say', true)], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(w.submits).toEqual([POINTER])
  expect(w.appends).toEqual([POINTER])
  expect(w.logs.some(l => l.includes('the session was stopped and nobody has sent input since'))).toBe(true)
  w.submitDrops = false
  await $.turn.start({ text: 'the person typed', turnId: 't-1' } as never)   // the model ignores the row
  await $.turn.complete({ turnId: 't-1', text: 'done' } as never)
  await w.clock.advance(2_000)
  expect(w.submits).toEqual([POINTER, POINTER])
})

// The session reads the plugin's state from its claim (#5641): holding only once coordination
// admitted the hold, retrying with the refusal that stopped it, or stopped with the remedy.
const lastHold = (w: { writes: { path: string; text: string }[] }) =>
  JSON.parse([...w.writes].reverse().find(x => x.path === CLAIM_PATH)?.text ?? '{}').hold

test('a hold coordination admitted is recorded as holding, with its id and since when', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [JSON.stringify({ id: null, kind: 'held', wakes: false, hold: 'h1' }) + '\n'], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(lastHold(w)).toEqual({ state: 'holding', hold: 'h1', since: 1000 })
})

test('a refusal a retry can outlive is recorded as retrying, with the attempt, the refusal and the next try', async ($, on) => {
  const w = world(on, { rounds: [
    { lines: [JSON.stringify({ id: null, kind: 'refused', wakes: false, why: 'refused 403: incarnation-unobserved', retry: true }) + '\n'], code: 1 },
    { lines: [], code: 0, hold: never },
  ] })
  await begin($)
  await w.clock.settle()
  expect(lastHold(w)).toMatchObject({ state: 'retrying', attempt: 1, refusal: 'refused 403: incarnation-unobserved', at: 1000 })
  expect(lastHold(w).next_at).toBeGreaterThanOrEqual(1000)
  expect(lastHold(w).next_at).toBeLessThanOrEqual(1001)
  await w.clock.advance(1_000)
  expect(w.spawns.length).toBe(2)
})

test('a retry sleeps the wait it shows the person, and each wait is drawn anew, so holds that ended together do not return together', async ($, on) => {
  // A clean hold of over a minute resets the rung to its first step, 1 s, so each retry here is drawn over (0, 1 s].
  const holds = Array.from({ length: HOLDS }, () => ({ lines: [], code: 0, holdMs: 61_000 }))
  const w = world(on, { agent: true, rounds: [...holds, { lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  const waits: number[] = []
  for (let i = 0; i < holds.length; i++) {
    await w.clock.advance(61_000)
    await w.clock.settle()
    const shown = lastHold(w)
    const waitMs = Math.round((shown.next_at - shown.at) * 1000)
    expect(waitMs).toBeGreaterThanOrEqual(1)
    expect(waitMs).toBeLessThanOrEqual(1000)
    waits.push(waitMs)
    await w.clock.advance(waitMs - 1)
    expect(w.spawns.length).toBe(i + 1)
    await w.clock.advance(1)
    expect(w.spawns.length).toBe(i + 2)
  }
  // A fixed wait hands every retry the same instant; eight draws over a second are not one value.
  expect(new Set(waits).size).toBeGreaterThan(1)
})

test('a retry waits at least a millisecond and at most its rung, however the draw falls', () => {
  expect(retryDelay(1000, () => 0)).toBe(1)
  expect(retryDelay(1000, () => 1 - Number.EPSILON)).toBe(1000)
})

test('a refusal no retry outlives stops the loop, records its remedy and tells the session once', async ($, on) => {
  const w = world(on, { rounds: [
    { lines: [JSON.stringify({ id: null, kind: 'refused', wakes: false, why: 'refused 403: session-not-enrolled', retry: false, remedy: 'run /2mw2lt:connect' }) + '\n'], code: 1 },
    { lines: [], code: 0, hold: never },
  ] })
  await begin($)
  await w.clock.settle()
  await w.clock.advance(300_000)
  expect(w.spawns.length).toBe(1)
  expect(lastHold(w)).toEqual({ state: 'stopped', refusal: 'refused 403: session-not-enrolled', remedy: 'run /2mw2lt:connect', at: 1000 })
  expect(w.submits.length).toBe(1)
  expect(w.submits[0]).toContain('refused 403: session-not-enrolled')
  expect(w.submits[0]).toContain('run /2mw2lt:connect')
})

test('a hold refused after a connect is held again by the plugin, its claim kept live, and the session is asked nothing', async ($, on) => {
  const w = world(on, { enrolled: false, rounds: [
    { lines: [{ stderr: 'refused 403: a Claude stream must declare event\n' }], code: 1 },
    { lines: [], code: 1 },
    { lines: [], code: 0, hold: never },
  ] })
  await begin($)
  await w.clock.settle()
  w.enrolled = true
  await $.tool.call({ tool: 'Bash', command: 'python3 /p/steering/enroll/connect.py --current' } as never)
  await w.clock.settle()
  await w.clock.advance(300_000)
  expect(w.spawns.length).toBe(3)
  expect(w.submits).toEqual([])
  expect(w.appends).toEqual([])
  expect(JSON.parse(w.writes[w.writes.length - 1]?.text ?? '{}').at).toBeGreaterThan(0)   // connect still finds the plugin holding
})

// The checkpoint prompt is keyed to the engine's own auto-compact point, not to the window: an
// account that sets CLAUDE_CODE_AUTO_COMPACT_WINDOW=500000 on a 1M model compacts at 47% of the
// window, and a prompt at 85% of the window never came first (three compactions with no
// checkpoint, 2026-10-07).
const HELD = { lines: [], code: 0 as const, hold: never }
const measure = ($: any, tokens: number, window = 1_000_000) =>
  $.session.measure({ context: { window, tokens, percent: Math.round(tokens / window * 100) }, rateLimits: [], changed: ['context'] } as never)
const stepped = async ($: any, w: { stepUsage: number }, tokens: number, agentId?: string) => {
  w.stepUsage = tokens
  const input = { turnId: 't-1', index: 0, model: 'claude-test', messageCount: 3, ...(agentId ? { agentId } : {}) }
  for await (const _ of $.turn.step(input as never)) { void _ }
}

test('a session that compacts far below its window is asked to checkpoint at 85% of the way to compaction', async ($, on) => {
  const w = world(on, { rounds: [HELD], context: { point: 467_000, raw: 500_000, source: 'env', model: 'claude-opus' } })
  await begin($)
  await w.clock.settle()
  await measure($, 300_000)                  // 30% of the window, 64% of the way
  expect(w.appends).toEqual([])
  await measure($, 400_000)                  // 40% of the window, 86% of the way
  expect(w.appends).toEqual([CHECKPOINT])
})

test('the prompt goes once per window and again after a compaction', async ($, on) => {
  const w = world(on, { rounds: [HELD], context: { point: 467_000, raw: 500_000, source: 'env', model: 'claude-opus' } })
  await begin($)
  await w.clock.settle()
  await measure($, 400_000)
  await measure($, 420_000)
  expect(w.appends).toEqual([CHECKPOINT])
  await $.session.compact({ trigger: 'auto' } as never)
  await measure($, 400_000)
  expect(w.appends).toEqual([CHECKPOINT, CHECKPOINT])
})

test('with auto-compaction off the window itself is the point', async ($, on) => {
  const w = world(on, { rounds: [HELD], context: { point: undefined, raw: 200_000, source: 'auto', model: 'claude-opus' } })
  await begin($)
  await w.clock.settle()
  await measure($, 160_000, 200_000)
  expect(w.appends).toEqual([])
  await measure($, 175_000, 200_000)
  expect(w.appends).toEqual([CHECKPOINT])
})

test('a model the engine does not know is named in the log, and the engine\'s point still governs', async ($, on) => {
  const w = world(on, { rounds: [HELD], context: { point: 967_000, raw: 1_000_000, source: 'unknown-model', model: 'glm-9' } })
  await begin($)
  await w.clock.settle()
  await measure($, 100_000)
  await measure($, 120_000)
  const said = w.logs.filter(l => l.includes('glm-9'))
  expect(said.length).toBe(1)
  expect(said[0]).toContain('CLAUDE_CODE_AUTO_COMPACT_WINDOW')
  expect(w.appends).toEqual([])
})

test('one long turn that passes 85% of the way is caught at its step, not at its end', async ($, on) => {
  const w = world(on, { rounds: [HELD] })
  await begin($)
  await w.clock.settle()
  await $.turn.start({ text: 'long', turnId: 't-1' } as never)
  await stepped($, w, 100_000)
  expect(w.appends).toEqual([])
  await stepped($, w, 150_000)
  expect(w.appends).toEqual([CHECKPOINT])
  await stepped($, w, 160_000)
  expect(w.appends).toEqual([CHECKPOINT])
})

test('a subagent\'s step is not the session\'s context', async ($, on) => {
  const w = world(on, { rounds: [HELD] })
  await begin($)
  await w.clock.settle()
  await stepped($, w, 150_000, 'agent-1')
  expect(w.appends).toEqual([])
})

test('a step does not ask the engine for the breakdown once the point is known', async ($, on) => {
  const w = world(on, { rounds: [HELD] })
  await begin($)
  await w.clock.settle()
  await measure($, 10_000)
  const asked = w.usageCalls
  for (let i = 0; i < 5; i++) await stepped($, w, 20_000)
  expect(w.usageCalls).toBe(asked)
})

test('a /clear gives the fresh context its own checkpoint prompt', async ($, on) => {
  const w = world(on, { rounds: [HELD] })
  await begin($)
  await w.clock.settle()
  await measure($, 900_000)
  expect(w.appends).toEqual([CHECKPOINT])
  await $.classic.SessionStart({ source: 'clear', session_id: 'ps-2' } as never)
  await measure($, 900_000)
  expect(w.appends).toEqual([CHECKPOINT, CHECKPOINT])
})

// #4551 step 3: a seated session reads the knowledge's rulings in its system prompt.
const FACTS = { model: 'claude-test', promptModel: 'claude-test', surfaces: [], tools: [], outputStyle: null, traits: [] }
const seatSection = async ($: any) => ((await $.prompt.compose(FACTS)).sections as { id: string; text: string; scope: string }[])
  .find(x => x.id === SEAT_SECTION)
const seatRuns = (w: { runs: string[][] }) => w.runs.filter(argv => String(argv[1]).endsWith('/seat_section.py'))
const bulletinSection = async ($: any) => ((await $.prompt.compose(FACTS)).sections as { id: string; text: string; scope: string }[])
  .find(x => x.id === BULLETIN_SECTION)
const bulletinRuns = (w: { runs: string[][] }) => w.runs.filter(argv => String(argv[1]).endsWith('/bulletin.py'))

// #6473 unit 6: every connected session keeps the bulletin in its system prompt, moved only where
// the conversation's cache is spent anyway.
test('a session that holds no seat still reads the bulletin, after the seat section', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  w.seat = { code: 1, stdout: '' }
  w.bulletin = { code: 0, stdout: 'Bulletin r1: a line\n' }
  await begin($)
  await w.clock.settle()
  const sections = (await $.prompt.compose(FACTS)).sections as { id: string }[]
  expect(sections[sections.length - 1]).toEqual({ id: BULLETIN_SECTION, text: 'Bulletin r1: a line', scope: 'session' })
  expect(bulletinRuns(w)[0]?.slice(2)).toEqual(['--provider', 'claude', '--provider-session', 'ps-1', 'section'])
})

test('the bulletin moves on compaction and not on an ordinary turn', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  w.bulletin = { code: 0, stdout: 'A\n' }
  await begin($)
  await w.clock.settle()
  expect((await bulletinSection($))?.text).toBe('A')
  await $.turn.complete({ turnId: 't-1', text: 'done' } as never)
  await w.clock.settle()
  expect(bulletinRuns(w).length).toBe(1)                      // an ordinary turn asks nothing
  w.bulletin = { code: 0, stdout: 'B\n' }
  await $.session.compact({ trigger: 'manual', messages: [MESSAGE] } as never)
  await w.clock.settle()
  expect((await bulletinSection($))?.text).toBe('B')
})

test('a door that cannot tell keeps the bulletin it had; an empty bulletin clears it', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  w.bulletin = { code: 0, stdout: 'A\n' }
  await begin($)
  await w.clock.settle()
  w.bulletin = { code: 3, stdout: '' }
  await $.session.compact({ trigger: 'manual', messages: [MESSAGE] } as never)
  await w.clock.settle()
  expect((await bulletinSection($))?.text).toBe('A')
  w.bulletin = { code: 1, stdout: '' }
  await $.session.compact({ trigger: 'manual', messages: [MESSAGE] } as never)
  await w.clock.settle()
  expect(await bulletinSection($)).toBeUndefined()
})

test('a teammate rendering its lead\'s prompt carries no bulletin section', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  w.bulletin = { code: 0, stdout: 'A\n' }
  await begin($)
  await w.clock.settle()
  const sections = (await $.prompt.compose({ ...FACTS, traits: ['teammate'] })).sections as { id: string }[]
  expect(sections.some(x => x.id === BULLETIN_SECTION)).toBe(false)
})

// #6473 unit 7b: the changes a `bulletin` frame carries reach the model as one message appended
// into the turn that next starts, never as a wake, and never twice.
test('a bulletin frame wakes nothing and is appended, whole, at the next turn', async ($, on) => {
  const w = world(on, {
    rounds: [{ lines: [line('b1', 'bulletin', false), line('b2', 'bulletin', false)], code: 0, hold: never }],
    recording: 'data: {"kind":"bulletin","id":"b1","revision":8,"text":"Bulletin r8: one"}\n'
      + 'data: {"kind":"bulletin","id":"b2","revision":9,"text":"+ k: v (session s)"}\n',
  })
  await begin($)
  await w.clock.settle()
  expect(w.state.get('bulletins')).toEqual(['b1', 'b2'])          // collected, not pointed at
  expect(w.submits).toEqual([])                                   // an idle session is spent nothing
  expect(w.appends).toEqual([])
  await $.turn.start({ text: 'the person typed', turnId: 't-1' } as never)
  await w.clock.settle()
  expect(w.appends).toEqual(['Bulletin r8: one\n+ k: v (session s)'])   // two frames, one turn
  expect(w.state.get('bulletins')).toEqual([])
  expect(w.state.get('read')).toEqual(['b1', 'b2'])
  await $.turn.start({ text: 'again', turnId: 't-2' } as never)
  await w.clock.settle()
  expect(w.appends.length).toBe(1)                                // told once
  const again = $.tool.call({ tool: TOOL } as never)              // and the frames tool shows nothing
  expect(String((await again as { result: unknown }).result)).toBe(stamped('Nothing is waiting.'))
})

test('a compaction drops the bulletin frames the fresh section holds and keeps the newer one', async ($, on) => {
  const w = world(on, {
    rounds: [{ lines: [line('b1', 'bulletin', false), line('b2', 'bulletin', false)], code: 0, hold: never }],
    recording: 'data: {"kind":"bulletin","id":"b1","revision":5,"text":"+ old: gone"}\n'
      + 'data: {"kind":"bulletin","id":"b2","revision":9,"text":"+ new: come"}\n',
  })
  await begin($)
  await w.clock.settle()
  expect(w.state.get('bulletins')).toEqual(['b1', 'b2'])          // an empty section holds nothing
  w.bulletin = { code: 0, stdout: 'Bulletin r7: fresh\n' }
  await $.session.compact({ trigger: 'manual', messages: [MESSAGE] } as never)
  await w.clock.settle()
  expect(w.state.get('bulletins')).toEqual(['b2'])                // r5 is held by the r7 section; r9 is not
  await $.turn.start({ text: 'the person typed', turnId: 't-1' } as never)
  await w.clock.settle()
  expect(w.appends).toEqual(['+ new: come'])
})

test('a process whose last render was a teammate\'s runs no bulletin refresh, so marks nothing shown', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  w.bulletin = { code: 0, stdout: 'A\n' }
  await begin($)
  await w.clock.settle()
  const before = bulletinRuns(w).length
  await $.prompt.compose({ ...FACTS, traits: ['teammate'] })
  w.bulletin = { code: 0, stdout: 'B\n' }
  await $.session.compact({ trigger: 'manual', messages: [MESSAGE] } as never)
  await w.clock.settle()
  expect(bulletinRuns(w).length).toBe(before)                     // no run, so no mark
  expect((await bulletinSection($))?.text).toBe('A')              // and the bytes it had
  await $.prompt.compose(FACTS)                                   // a render that is no teammate's resumes it
  await $.session.compact({ trigger: 'manual', messages: [MESSAGE] } as never)
  await w.clock.settle()
  expect(bulletinRuns(w).length).toBe(before + 1)
  expect((await bulletinSection($))?.text).toBe('B')
})

test('a session that holds the seat reads its rulings last in its system prompt, after the cache boundary', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  w.seat = { code: 0, stdout: '# Rulings\n- A (a)\n' }
  await begin($)
  await w.clock.settle()
  const sections = (await $.prompt.compose(FACTS)).sections
  expect(sections[sections.length - 1]).toEqual({ id: SEAT_SECTION, text: '# Rulings\n- A (a)', scope: 'session' })
  expect(seatRuns(w)[0]?.slice(2)).toEqual(['--provider', 'claude', '--provider-session', 'ps-1'])
})

test('a session that does not hold the seat, or is not connected, reads no section', async ($, on) => {
  const w = world(on, { enrolled: false })
  w.seat = { code: 0, stdout: '# Rulings\n' }
  await begin($)
  await w.clock.settle()
  expect(seatRuns(w)).toEqual([])
  expect(await seatSection($)).toBeUndefined()
})

test('renders between seat changes give the same bytes, and a kick does not swap a holder\'s text', async ($, on) => {
  let kick!: () => void
  const later = new Promise<void>(resolve => { kick = resolve })
  const w = world(on, { rounds: [{ lines: [later, line('k1', 'kick', true)], code: 0, hold: never }] })
  w.seat = { code: 0, stdout: 'A' }
  await begin($)
  await w.clock.settle()
  const first = await seatSection($)
  w.seat = { code: 0, stdout: 'B' }
  kick()
  await w.clock.settle()
  expect(seatRuns(w).length).toBe(2)
  expect(await seatSection($)).toEqual(first)
  expect(first?.text).toBe('A')
  // The kick's ask keeps the bytes whatever the text, so it reads only whether the seat is still held.
  expect(seatRuns(w).map(argv => argv.includes('--holds'))).toEqual([false, true])
})

test('the seat taken from a session drops its section; a door that did not answer keeps it', async ($, on) => {
  let gone!: () => void, dark!: () => void
  const lost = new Promise<void>(resolve => { gone = resolve })
  const unanswered = new Promise<void>(resolve => { dark = resolve })
  const w = world(on, { rounds: [{ lines: [unanswered, line('s2', 'seat', true), lost, line('s3', 'seat', true)], code: 0, hold: never }] })
  w.seat = { code: 0, stdout: 'A' }
  await begin($)
  await w.clock.settle()
  w.seat = { code: 3, stdout: '' }
  dark()
  await w.clock.settle()
  expect((await seatSection($))?.text).toBe('A')
  w.seat = { code: 1, stdout: '' }
  gone()
  await w.clock.settle()
  expect(await seatSection($)).toBeUndefined()
})

test('taking the seat by promote.py asks at once, and a compaction may refresh the text', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(await seatSection($)).toBeUndefined()
  w.seat = { code: 0, stdout: 'A' }
  await $.tool.call({ tool: 'Bash', command: 'python3 "${CLAUDE_PLUGIN_ROOT}/steering/promote.py"' } as never)
  await w.clock.settle()
  expect((await seatSection($))?.text).toBe('A')
  w.seat = { code: 0, stdout: 'B' }
  await $.session.compact({ trigger: 'manual', messages: [MESSAGE] } as never)
  await w.clock.settle()
  expect((await seatSection($))?.text).toBe('B')
})

test('a teammate rendering its lead\'s prompt carries no seat section', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  w.seat = { code: 0, stdout: 'A' }
  await begin($)
  await w.clock.settle()
  const sections = (await $.prompt.compose({ ...FACTS, traits: ['teammate'] })).sections as { id: string }[]
  expect(sections.some(x => x.id === SEAT_SECTION)).toBe(false)
})

test('nextSeat: 0 sets, 1 clears, anything else keeps; a holder keeps its bytes unless refreshed', async () => {
  expect(nextSeat('', 0, 'A\n', false)).toBe('A')
  expect(nextSeat('A', 0, 'B', false)).toBe('A')
  expect(nextSeat('A', 0, 'B', true)).toBe('B')
  expect(nextSeat('A', 1, '', false)).toBe('')
  expect(nextSeat('A', 3, '', true)).toBe('A')
  expect(nextSeat('A', 2, '', true)).toBe('A')
  expect(asksSeat('seat') && asksSeat('kick') && asksSeat('say')).toBe(true)
  expect(asksSeat('presence') || asksSeat('envelope') || asksSeat('usage')).toBe(false)
  expect(invokes('python3 /p/steering/promote.py', 'promote', 'steering')).toBe(true)
  expect(invokes('python3 /p/steering/enroll/promote.py', 'promote', 'steering')).toBe(false)
})

test('a kick or a say asks nothing of a session that does not hold the seat', async ($, on) => {
  let frames!: () => void
  const later = new Promise<void>(resolve => { frames = resolve })
  const w = world(on, { rounds: [{ lines: [later, line('k1', 'kick', true), line('f1', 'say', true)], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  const asked = seatRuns(w).length
  frames()
  await w.clock.settle()
  expect(seatRuns(w).length).toBe(asked)
})

test('handing the seat back through the door asks at once, and drops the section', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  w.seat = { code: 0, stdout: 'A' }
  await begin($)
  await w.clock.settle()
  w.seat = { code: 1, stdout: '' }
  await $.tool.call({ tool: 'Bash', command: `printf '%s' "$B" | python3 "/p/steering/enroll/door.py" --post /steering/brain/detach` } as never)
  await w.clock.settle()
  expect(await seatSection($)).toBeUndefined()
})

test('an answer that lands after disconnect is dropped', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  let answer!: () => void
  w.seatGate = new Promise<void>(resolve => { answer = resolve })
  w.seat = { code: 0, stdout: 'A' }
  await $.tool.call({ tool: 'Bash', command: 'python3 /p/steering/promote.py' } as never)
  w.enrolled = false
  await $.tool.call({ tool: 'Bash', command: 'python3 /p/steering/enroll/disconnect.py s1' } as never)
  answer()
  await w.clock.settle()
  expect(await seatSection($)).toBeUndefined()
})

// #4551 step 2: the seat's lease verbs are typed tools over lease.py and card.py. The module never
// holds the token: what it hands a client carries `@lease` where the token goes.
const leaseRuns = (w: { runs: string[][] }) => w.runs.filter(argv => /\/(lease|card)\.py$/.test(String(argv[1])))

test('a relay goes to lease.py on stdin with @lease in the token slot, and returns its words', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  const r = await $.tool.call({ tool: 'mcp__2mw2lt__relay', to: 'amber', text: 'take #12' } as never)
  expect((r as { result: unknown }).result).toBe('relayed: 01AB to amber')
  expect(leaseRuns(w)[0]?.slice(1)).toEqual([`${w.root}/steering/enroll/lease.py`, '--provider', 'claude', '--provider-session', 'ps-1', 'say'])
  expect(w.stdins).toEqual(['relay: token @lease to amber take #12'])
})

test('a card write goes to card.py --lease as argv, and the reply to the brain reply route', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  await $.tool.call({ tool: 'mcp__2mw2lt__card_retire', card: '01CARD', why: 'duplicate of 01OTHER' } as never)
  await $.tool.call({ tool: 'mcp__2mw2lt__say', text: 'on it', request: 'k1' } as never)
  const [card, said] = leaseRuns(w)
  expect(card?.slice(2)).toEqual(['--lease', '--provider', 'claude', '--provider-session', 'ps-1', 'retire', '01CARD', 'duplicate of 01OTHER'])
  expect(said?.slice(6, 8)).toEqual(['post', '/steering/brain/reply'])
  expect(JSON.parse(w.stdins[1] ?? '{}')).toEqual({ lease_token: '@lease', text: 'on it', request: 'k1' })
})

// #5555: the brain speaks to the owner first and goes on speaking, each call its own message.
test('the brain speaks to the owner about no say, and a reply whose answer was lost goes once more as itself', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  w.leaseOut = ['REJECTED the door never answered\nif this reply may have been registered, resend with --retry=0123456789abcdef0123', 'replied: r1']
  await begin($)
  await w.clock.settle()
  const r = await $.tool.call({ tool: 'mcp__2mw2lt__say', text: 'the deploy is out' } as never)
  const runs = leaseRuns(w)
  expect(runs.length).toBe(2)
  expect(runs[0]?.slice(6)).toEqual(['post', '/steering/brain/reply'])
  expect(runs[1]?.slice(6)).toEqual(['post', '/steering/brain/reply', '--retry=0123456789abcdef0123'])
  expect(JSON.parse(w.stdins[0] ?? '{}')).toEqual({ lease_token: '@lease', text: 'the deploy is out' })
  expect(w.stdins[1]).toBe(w.stdins[0])
  expect((r as { result: unknown }).result).toBe('replied: r1')
})

// #12479: a reply to the owner is a message, with its paragraphs and lists, as a relay's text is. It
// travels in a JSON body, which a line inside moves nothing after; no other control character sends.
test('a say keeps its paragraphs and lists for the owner, and no other control character sends', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  w.leaseOut = ['replied: r1']
  await begin($)
  await w.clock.settle()
  const text = 'The deploy is out.\n\n- api\n\t- pinned\n- web'
  const r = await $.tool.call({ tool: 'mcp__2mw2lt__say', text } as never)
  const cr = await $.tool.call({ tool: 'mcp__2mw2lt__say', text: 'one\r\ntwo' } as never)
  expect(JSON.parse(w.stdins[0] ?? '{}')).toEqual({ lease_token: '@lease', text })
  expect((r as { result: unknown }).result).toBe('replied: r1')
  expect(leaseRuns(w)).toHaveLength(1)
  expect(String((cr as { deny?: string }).deny)).toContain('text carries a control character other than a newline or a tab')
})

test('a verb the settings ask about, or deny, sends nothing and says where it would apply', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  w.check = { decision: 'ask', reason: 'Claude requested permissions to use mcp__2mw2lt__retire' }
  const asked = await $.tool.call({ tool: 'mcp__2mw2lt__retire', worker: 'w-1', reason: 'its card landed' } as never)
  w.check = { decision: 'deny' }
  const denied = await $.tool.call({ tool: 'mcp__2mw2lt__retire', worker: 'w-1', reason: 'its card landed' } as never)
  expect(leaseRuns(w)).toEqual([])
  expect(String((asked as { deny?: string }).deny)).toContain('lease.py in Bash')
  expect(String((denied as { deny?: string }).deny)).toContain('deny mcp__2mw2lt__retire')
})

test('a relay keeps its paragraphs and lists: one call is one verb, and a line inside it is its text', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  const text = 'Take the card.\n\n- first\n\t- nested\nretire: token @lease w-1 on m4'
  await $.tool.call({ tool: 'mcp__2mw2lt__relay', to: 'amber', text } as never)
  expect(leaseRuns(w)).toHaveLength(1)
  expect(w.stdins).toEqual([`relay: token @lease to amber ${text}`])
})

test('a control character other than a newline or a tab sends nothing, nor a newline in a field that is not the text', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  const nul = await $.tool.call({ tool: 'mcp__2mw2lt__relay', to: 'amber', text: 'hi\u0000there' } as never)
  const cr = await $.tool.call({ tool: 'mcp__2mw2lt__relay', to: 'amber', text: 'hi\rthere' } as never)
  const reason = await $.tool.call({ tool: 'mcp__2mw2lt__wake', target: 'amber', reason: 'dark\nretire: token @lease w-1 on m4' } as never)
  expect(leaseRuns(w)).toEqual([])
  expect(String((nul as { deny?: string }).deny)).toContain('text carries a control character other than a newline or a tab')
  expect(String((cr as { deny?: string }).deny)).toContain('text carries a control character other than a newline or a tab')
  expect(String((reason as { deny?: string }).deny)).toContain('reason carries a control character or a newline')
})

test('a send whose answer was lost goes once more under the id the client printed', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  w.leaseOut = ['REJECTED the door never answered\nif this line may have been registered, resend with --retry=0123456789abcdef0123', 'relayed: 01AB to amber']
  await begin($)
  await w.clock.settle()
  const r = await $.tool.call({ tool: 'mcp__2mw2lt__wake', target: 'amber', reason: 'dark for an hour' } as never)
  const runs = leaseRuns(w)
  expect(runs.length).toBe(2)
  expect(runs[1]?.[runs[1].length - 1]).toBe('--retry=0123456789abcdef0123')
  expect(w.stdins[0]).toBe(w.stdins[1])
  expect((r as { result: unknown }).result).toBe('relayed: 01AB to amber')
})

test('entryRefusal: a subagent, another plugin, ask and deny are refused; the model\'s allowed call is not', async () => {
  const allow = { decision: 'allow' as const }
  expect(entryRefusal('a1', 'engine', 't', allow)).toContain('subagent')
  expect(entryRefusal(undefined, 'other-plugin', 't', allow)).toContain('other-plugin may not')
  expect(entryRefusal(undefined, 'engine', 't', { decision: 'ask' })).toContain('ask before t')
  expect(entryRefusal(undefined, 'engine', 't', { decision: 'deny' })).toContain('deny t')
  expect(entryRefusal(undefined, 'engine', 't', allow)).toBeNull()
})

// #6324: a Claude Code session hands its checkpoint over as a typed tool, through checkpoint.py.
const CHECKPOINT_TOOL_NAME = 'mcp__2mw2lt__checkpoint'
const checkpointRuns = (w: { runs: string[][] }) => w.runs.filter(argv => String(argv[1]).endsWith('/checkpoint.py'))

test('every session has the checkpoint tool in front, the seat or none', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  on('tool.describe', async ($, e) => ({ description: e.description, ...(e.isDeferred ? { isDeferred: e.isDeferred } : {}) }))
  await begin($)
  await w.clock.settle()
  expect(w.state.get('seat') ?? '').toBe('')
  expect(w.tools).toContain('checkpoint')
  const described = await $.tool.describe({ tool: CHECKPOINT_TOOL_NAME, description: 'd', isDeferred: true, provider: { plugin: '2mw2lt', tier: 'user' } } as never)
  expect((described as { isDeferred?: boolean }).isDeferred).toBe(false)
  const seatVerb = await $.tool.describe({ tool: 'mcp__2mw2lt__relay', description: 'd', isDeferred: true, provider: { plugin: '2mw2lt', tier: 'user' } } as never)
  expect((seatVerb as { isDeferred?: boolean }).isDeferred).toBe(true)
})

test('a subagent\'s checkpoint is refused before checkpoint.py runs: the checkpoint is the session\'s own', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  const r = await $.tool.call({ tool: CHECKPOINT_TOOL_NAME, agentId: 'subagent-1', boundary: 'context', text: 'note' } as never)
  expect(String((r as { deny?: string }).deny)).toContain('never a subagent\'s')
  expect(checkpointRuns(w)).toEqual([])
})

test('the checkpoint\'s text reaches checkpoint.py byte for byte on stdin, the lessons through a file it removes after', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  const text = '## Checkpoint\n\nBoundary: `context` — session s1.\n\n**Next.**\n1. `rm -rf "$x"`; ünïcode, trailing spaces   \n\n'
  const learned = [{ text: 'Read the plan first.', scope: ['steering/'] }]
  const r = await $.tool.call({ tool: CHECKPOINT_TOOL_NAME, boundary: 'context', text, learned, mirror: 'https://github.com/example-org/example-repo/pull/1', card: '1b6f6a8e3c1d4f7e9a2b5d4c' } as never)
  expect((r as { result?: string }).result).toBe('checkpointed: 7d1c0f2e-0000-4000-8000-000000000001 context\nid 0123456789abcdef0123')
  expect(checkpointRuns(w)).toEqual([['python3', `${w.root}/steering/enroll/checkpoint.py`, 's1', 'context',
    '--learned-file', '/tmp/tmp.lessons', '--mirror', 'https://github.com/example-org/example-repo/pull/1', '--card', '1b6f6a8e3c1d4f7e9a2b5d4c']])
  expect(w.stdins).toEqual([text])
  expect(w.writes).toContainEqual({ path: '/tmp/tmp.lessons', text: JSON.stringify(learned) })
  const at = (argv: string[]) => w.runs.findIndex(run => run.join(' ') === argv.join(' '))
  expect(at(['rm', '-f', '/tmp/tmp.lessons'])).toBeGreaterThan(at(checkpointRuns(w)[0]!))
})

test('a checkpoint whose answer was lost goes once more under its id, with the same text, and no more', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  const lost = { code: 1, stdout: 'unavailable: the door did not answer\nif it may have been recorded, resend with --retry=0123456789abcdef0123\n', stderr: 'id 0123456789abcdef0123\n' }
  w.checkpointOut = [lost, lost]
  await begin($)
  await w.clock.settle()
  const r = await $.tool.call({ tool: CHECKPOINT_TOOL_NAME, boundary: 'handover', text: 'the note' } as never)
  const runs = checkpointRuns(w)
  expect(runs.length).toBe(2)
  expect(runs[0]?.slice(2)).toEqual(['s1', 'handover'])
  expect(runs[1]?.slice(2)).toEqual(['s1', 'handover', '--retry=0123456789abcdef0123'])
  expect(w.stdins).toEqual(['the note', 'the note'])
  expect(String((r as { deny?: string }).deny)).toContain('resend with --retry=0123456789abcdef0123')
})

test('a checkpoint from a session not connected, or at no known boundary, runs nothing', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  const odd = await $.tool.call({ tool: CHECKPOINT_TOOL_NAME, boundary: '--retry=x', text: 'note' } as never)
  expect(String((odd as { deny?: string }).deny)).toContain('boundary is one of')
  const badCard = await $.tool.call({ tool: CHECKPOINT_TOOL_NAME, boundary: 'exit', text: 'note', card: 'card-9295' } as never)
  expect(String((badCard as { deny?: string }).deny)).toContain('card is the wire id of the card the checkpoint names')
  w.enrolled = false
  const unconnected = await $.tool.call({ tool: CHECKPOINT_TOOL_NAME, boundary: 'exit', text: 'note' } as never)
  expect(String((unconnected as { deny?: string }).deny)).toContain('/2mw2lt:connect')
  expect(checkpointRuns(w)).toEqual([])
})

// #8143 unit 3: the timer tools are every connected session's own — the seat's or a worker's —
// over timer.py, never behind the seat-only dispatcher, with the same JSON DTOs the CLI takes.
const TIMER_TOOLS = ['timer_list', 'timer_read', 'timer_lodge', 'timer_cancel', 'timer_snooze', 'timer_answer']
const timerRuns = (w: { runs: string[][] }) => w.runs.filter(argv => String(argv[1]).endsWith('/timer.py'))

test('every session has the timer tools in front, the seat or none', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  on('tool.describe', async ($, e) => ({ description: e.description, ...(e.isDeferred ? { isDeferred: e.isDeferred } : {}) }))
  await begin($)
  await w.clock.settle()
  expect(w.state.get('seat') ?? '').toBe('')
  for (const name of TIMER_TOOLS) expect(w.tools).toContain(name)
  const described = await $.tool.describe({ tool: 'mcp__2mw2lt__timer_read', description: 'd', isDeferred: true, provider: { plugin: '2mw2lt', tier: 'user' } } as never)
  expect((described as { isDeferred?: boolean }).isDeferred).toBe(false)
})

test('a worker reads and lodges timers through timer.py on its own credential, never lease.py', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  w.timerOut = [{ code: 0, stdout: '{"timers": [], "next": ""}\n', stderr: '' },
                { code: 0, stdout: '{"id": "1b6f6a8e-3c1d-4f7e-9a2b-5d4c3b2a1f00"}\n', stderr: '' }]
  await begin($)
  await w.clock.settle()
  const read = await $.tool.call({ tool: 'mcp__2mw2lt__timer_read', timer: '1b6f6a8e-3c1d-4f7e-9a2b-5d4c3b2a1f00' } as never)
  expect(String((read as { result?: string }).result)).toContain('"timers": []')
  const lodge = await $.tool.call({ tool: 'mcp__2mw2lt__timer_lodge', text: 'ship the release notes', target: 'self', at: '2026-11-01T09:00:00Z' } as never)
  expect(String((lodge as { result?: string }).result)).toContain('1b6f6a8e')
  const runs = timerRuns(w)
  expect(runs[0]?.slice(1)).toEqual([`${w.root}/steering/enroll/timer.py`, 's1', 'read', '1b6f6a8e-3c1d-4f7e-9a2b-5d4c3b2a1f00'])
  expect(runs[1]?.slice(1)).toEqual([`${w.root}/steering/enroll/timer.py`, 's1', 'lodge', '--json-file', '-'])
  expect(JSON.parse(w.stdins[1] ?? '{}')).toEqual({ text: 'ship the release notes', target: { kind: 'self' }, when: { at: '2026-11-01T09:00:00Z' } })
  expect(leaseRuns(w)).toEqual([])
})

test('a timer call that asks for the seat conveys it, but borrows no lease authority', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  w.timerOut = [{ code: 1, stdout: '', stderr: 'refused: this session does not hold the seat (nobody holds the seat)' }]
  await begin($)
  await w.clock.settle()
  const r = await $.tool.call({ tool: 'mcp__2mw2lt__timer_lodge', seat: true, text: 'brief the owner', target: 'seat', after_seconds: 3600 } as never)
  expect(String((r as { deny?: string }).deny)).toContain('does not hold the seat')
  expect(timerRuns(w)[0]?.slice(2)).toEqual(['s1', 'lodge', '--json-file', '-', '--seat'])
  expect(JSON.parse(w.stdins[0] ?? '{}')).toEqual({ text: 'brief the owner', target: { kind: 'seat' }, when: { after_seconds: 3600 } })
  expect(leaseRuns(w)).toEqual([])
})

test('a subagent cannot borrow the main loop\'s identity for a timer verb', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  const r = await $.tool.call({ tool: 'mcp__2mw2lt__timer_list', agentId: 'subagent-1' } as never)
  expect(String((r as { deny?: string }).deny)).toContain('never a subagent\'s')
  expect(timerRuns(w)).toEqual([])
})

test('a timer shape the door would refuse is refused at the tool, before the client runs', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  const both = await $.tool.call({ tool: 'mcp__2mw2lt__timer_lodge', text: 'x', target: 'self', at: '2026-11-01T09:00:00Z', cron: '0 9 * * 1' } as never)
  const neither = await $.tool.call({ tool: 'mcp__2mw2lt__timer_lodge', text: 'x', target: 'self' } as never)
  const verdict = await $.tool.call({ tool: 'mcp__2mw2lt__timer_answer', delivery: '2c8e7b9d-4e2f-4a90-8b1c-6d5e4f3a2b10', verdict: 'done', because: 'x' } as never)
  expect(String((both as { deny?: string }).deny)).toContain('one of at or after_seconds or cron')
  expect(String((neither as { deny?: string }).deny)).toContain('one of at or after_seconds')
  expect(String((verdict as { deny?: string }).deny)).toContain('verdict is one of acted, considered')
  expect(timerRuns(w)).toEqual([])
})

test('a timer mutation whose answer was lost goes once more under the id the client printed', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  const lost = { code: 1, stdout: 'if it may have been registered, resend with --retry=0123456789abcdef0123\n', stderr: 'id 0123456789abcdef0123\n' }
  w.timerOut = [lost, { code: 0, stdout: '{"id": "1b6f6a8e-3c1d-4f7e-9a2b-5d4c3b2a1f00", "state": "cancelled"}\n', stderr: '' }]
  await begin($)
  await w.clock.settle()
  const r = await $.tool.call({ tool: 'mcp__2mw2lt__timer_cancel', timer: '1b6f6a8e-3c1d-4f7e-9a2b-5d4c3b2a1f00', revision: 2 } as never)
  const runs = timerRuns(w)
  expect(runs.length).toBe(2)
  expect(runs[1]?.[runs[1].length - 1]).toBe('--retry=0123456789abcdef0123')
  expect(w.stdins[0]).toBe(w.stdins[1])
  expect(String((r as { result?: string }).result)).toContain('cancelled')
})

test('seatCall: word fields are one word, enums hold, and unknown fields are refused', async () => {
  expect(seatCall('retire', { worker: 'w 1', reason: 'done' })).toEqual({ refused: 'worker is one word' })
  expect(seatCall('retire', { worker: 'teal', reason: 'the card landed' })).toEqual({ client: 'say', stdin: 'retire: token @lease teal because the card landed' })
  expect(seatCall('retire', { worker: 'teal' })).toEqual({ refused: 'reason is required' })
  expect(seatCall('retire', { worker: 'teal', node: 'm4', reason: 'done' })).toEqual({ refused: 'retire takes no node' })
  expect(seatCall('card_session', { card: 'c', session: 's', role: 'boss' })).toEqual({ refused: 'role is one of executor, planned' })
  expect(seatCall('dispose', { item: 'i', reason: 'r', token: 'x' })).toEqual({ refused: 'dispose takes no token' })
  expect(seatCall('relay', { to: 'amber', epoch: 3, text: 'go' })).toEqual({ client: 'say', stdin: 'relay: token @lease to amber@3 go' })
  expect(seatCall('relay', { to: 'amber', checkpoint: '0b5f3c1e-4a2d-4c8e-9f10-2a3b4c5d6e7f', text: 'take over' }))
    .toEqual({ client: 'say', stdin: 'relay: token @lease to amber checkpoint 0b5f3c1e-4a2d-4c8e-9f10-2a3b4c5d6e7f take over' })
  expect(seatCall('card_scope', { name: 'The work', track: 'rt', anchors: ['resolves:12'], major: true })).toEqual(
    { client: 'card', argv: ['scope', 'The work', 'rt', 'resolves:12', 'major'] })
  expect(seatCall('card_scope', { name: 'The work', track: 'rt', criticality: 'major', size: 'L' })).toEqual(
    { client: 'card', argv: ['scope', 'The work', 'rt', 'triage:major,L'] })
  expect(seatCall('card_scope', { name: 'The work', track: 'rt', executor: 'violet' })).toEqual(
    { client: 'card', argv: ['scope', 'The work', 'rt', '--executor', 'violet'] })
  expect(resendId('done')).toBeNull()
})

// A snapshot is answered by its episode, never by speaking to the owner (the owner's ruling, 2026-10-22).
// The why is bounded at the tool, at the 2000 characters the door's own validation holds, so a call
// over it is refused here naming because, never sent to come back as the wire's disposition (#9362,
// re-tested: 500 refused the seat's real review paragraph).
test('seatCall: a snapshot is answered by its episode, acted or considered, with why', async () => {
  expect(seatCall('answer', { episode: '0b5f3c1e-4a2d-4c8e-9f10-2a3b4c5d6e7f', verdict: 'considered', because: 'nothing moved' }))
    .toEqual({ client: 'say', stdin: 'answer: token @lease 0b5f3c1e-4a2d-4c8e-9f10-2a3b4c5d6e7f considered because nothing moved' })
  expect(seatCall('answer', { episode: 'e1', verdict: 'noop', because: 'x' })).toEqual({ refused: 'verdict is one of acted, considered' })
  expect(seatCall('answer', { episode: 'e1', verdict: 'acted' })).toEqual({ refused: 'because is required' })
  expect(seatCall('answer', { episode: 'e1', verdict: 'acted', because: 'x'.repeat(2000) }).stdin)
    .toBe('answer: token @lease e1 acted because ' + 'x'.repeat(2000))
  expect(seatCall('answer', { episode: 'e1', verdict: 'acted', because: 'x'.repeat(2001) }))
    .toEqual({ refused: 'because is at most 2000 characters' })
  expect(seatSchema('answer').properties.because).toMatchObject({ maxLength: 2000 })
})

test('seatCall: an answer to an ask sends each choice on its own line, then the words', async () => {
  expect(seatCall('answer-ask', { item: 'i1', choices: 'Friday\nWatched', words: 'after the release' }))
    .toEqual({ client: 'say', stdin: 'answer-ask: token @lease i1\nchoose Friday\nchoose Watched\nafter the release' })
  expect(seatCall('answer-ask', { item: 'i1' })).toEqual({ refused: 'choices or words is required' })
})

test('seatCall: an out-of-band answer names the row, where it was given, and the words', async () => {
  expect(seatCall('out-of-band', { item: 'i1', channel: "the owner's chat, 13:20Z", words: 'ship it Friday' }))
    .toEqual({ client: 'say', stdin: `out-of-band: token @lease i1 via the owner's chat, 13:20Z: ship it Friday` })
  expect(seatCall('out-of-band', { item: 'i1', channel: 'chat' })).toEqual({ refused: 'words is required' })
  expect(seatCall('out-of-band', { item: 'i1', words: 'ship it Friday' })).toEqual({ refused: 'channel is required' })
  expect(seatCall('out-of-band', { channel: 'chat', words: 'ship it Friday' })).toEqual({ refused: 'item is required' })
})

test('seatCall: a close proposal sends one line per row under the verb', async () => {
  expect(seatCall('propose-close', { rows: 'i1 superseded by #12\ni2 already answered' }))
    .toEqual({ client: 'say', stdin: 'propose-close: token @lease\ni1 superseded by #12\ni2 already answered' })
  expect(seatCall('propose-close', {})).toEqual({ refused: 'rows is required' })
})

test('seatCall: a park names its until only when given, and needs a reason', async () => {
  expect(seatCall('park', { session: 'teal', reason: 'a critic needs its slot' }))
    .toEqual({ client: 'say', stdin: 'park: token @lease teal because a critic needs its slot' })
  expect(seatCall('park', { session: 'teal', until: '2h', reason: 'a critic needs its slot' }))
    .toEqual({ client: 'say', stdin: 'park: token @lease teal until 2h because a critic needs its slot' })
  expect(seatCall('park', { session: 'teal' })).toEqual({ refused: 'reason is required' })
})

test('seatCall: a rehome names the account, and compacts first only when asked', async () => {
  const line = (a: Record<string, unknown>) => seatCall('rehome', { session: 'teal', account: '3', reason: 'account 2 is spent', ...a })
  expect(line({})).toEqual({ client: 'say', stdin: 'rehome: token @lease teal to 3 because account 2 is spent' })
  expect(line({ compact: true })).toEqual({ client: 'say', stdin: 'rehome: token @lease teal to 3 compact because account 2 is spent' })
  expect(line({ compact: true, without_checkpoint: true })).toEqual(
    { client: 'say', stdin: 'rehome: token @lease teal to 3 compact without checkpoint because account 2 is spent' })
  expect(line({ compact: false, without_checkpoint: true })).toEqual({ refused: 'without_checkpoint is only with compact' })
  expect(line({ account: 'acct 3' })).toEqual({ refused: 'account is one word' })
  expect(seatCall('rehome', { session: 'teal', reason: 'r' })).toEqual({ refused: 'account is required without vendor' })
})

test('seatCall: a rehome into another vendor names it, and the model and effort the session resumes on', async () => {
  const line = (a: Record<string, unknown>) => seatCall('rehome', { session: 'teal', account: '4', reason: 'build on GLM', ...a })
  expect(line({ vendor: 'zai', model: 'glm-5.3-flash', effort: 'high' })).toEqual(
    { client: 'say', stdin: 'rehome: token @lease teal to vendor zai 4 model glm-5.3-flash effort high because build on GLM' })
  expect(line({ vendor: 'zai', model: 'glm-5.3', compact: true })).toEqual(
    { client: 'say', stdin: 'rehome: token @lease teal to vendor zai 4 model glm-5.3 compact because build on GLM' })
  expect(line({ effort: 'extreme' })).toEqual({ refused: 'effort is one of low, medium, high, xhigh, max' })
  // A floor in place of the model, which the destination chooses at it.
  expect(line({ vendor: 'zai', floor: 'rare', effort: 'high' })).toEqual(
    { client: 'say', stdin: 'rehome: token @lease teal to vendor zai 4 floor rare effort high because build on GLM' })
  expect(line({ floor: 'mythic' })).toEqual({ refused: 'floor is one of uncommon, rare, epic, legendary' })
})

test('seatCall: a keep carries its reason, and its until only when given; an unkeep names the session alone', async () => {
  expect(seatCall('keep', { session: 'teal', reason: 'the review on #5536' }))
    .toEqual({ client: 'say', stdin: 'keep: token @lease teal because the review on #5536' })
  expect(seatCall('keep', { session: 'teal', until: '45m', reason: 'the review on #5536' }))
    .toEqual({ client: 'say', stdin: 'keep: token @lease teal until 45m because the review on #5536' })
  expect(seatCall('keep', { session: 'teal', until: '45m' })).toEqual({ refused: 'reason is required' })
  expect(seatCall('keep', { session: 'teal', until: 'in an hour', reason: 'r' })).toEqual({ refused: 'until is one word' })
  expect(seatCall('unkeep', { session: 'teal' })).toEqual({ client: 'say', stdin: 'unkeep: token @lease teal' })
})

test('a client that refused is the call\'s error, in its words, never a result', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  w.leaseOut = ['refused: this session no longer holds the seat (refused: this token does not hold the lease); its stored lease is removed.']
  await begin($)
  await w.clock.settle()
  const r = await $.tool.call({ tool: 'mcp__2mw2lt__dispose', item: 'i1', reason: 'settled' } as never)
  expect(String((r as { deny?: string }).deny)).toContain('no longer holds the seat')
})

test('handing the seat on through lease.py asks at once, and drops the section', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  w.seat = { code: 0, stdout: 'A' }
  await begin($)
  await w.clock.settle()
  w.seat = { code: 1, stdout: '' }
  await $.tool.call({ tool: 'Bash', command: `python3 "/p/steering/enroll/lease.py" post /steering/brain/attach <<'JSON'\n{"lease_token":"@lease","session":"amber"}\nJSON` } as never)
  await w.clock.settle()
  expect(await seatSection($)).toBeUndefined()
})

// The hold as polls on the agent's frames route (#7838): no child holds it where the agent serves
// the route, each poll carries the agent's key and the harness session, and the lines the agent
// answers are handled as the child's were.
const poll = (status: number, body: unknown): HoldPoll => ({ status, text: typeof body === 'string' ? body : JSON.stringify(body) })
const admitted = (id = 'h-1', session = 's1', frames: unknown[] = []) =>
  poll(200, { held: { hold_id: id, session, provider_session: 'ps-1', runtime: 'claude:n:r', frames: FRAME_PATH }, frames })
const framesOf = (...lines: unknown[]) => poll(200, { frames: lines })
// Only the hold's own requests: the live view's channel polls the same agent beside it.
const framesFetches = (w: { fetches: { url: string; method: string; headers: Record<string, string>; body?: string }[] }) =>
  w.fetches.filter(f => f.url.includes('/frames'))
const holdsLetGo = (w: Parameters<typeof framesFetches>[0]) => framesFetches(w).filter(f => f.method === 'DELETE').map(f => f.url.split('/frames')[1])

// A sandboxed launch's cage is denied the agent's key (#10265): the hold rides the bearer its agent
// minted for this launch, and never sends a key beside it.
// Its agent keeps the bearer in a file the environment names, never the environment itself (#11546).
const BEARER_FILE = '/agent/launch-frames/0123/bearer'

test('a sandboxed launch holds on its bearer, with no agent key', async ($, on) => {
  const bearer = 'launch-bearer-stand-in'
  const w = world(on, { agent: true, holdRoute: true, proofEnv: { STEERING_LAUNCH_BEARER_FILE: BEARER_FILE }, holdPolls: [admitted()] })
  w.files.set(BEARER_FILE, bearer + '\n')
  w.agentKey = undefined
  await begin($)
  await w.clock.settle()
  const mine = framesFetches(w)
  expect(mine.length).toBeGreaterThan(0)
  expect(mine[0]?.url).toBe(`http://127.0.0.1:${AGENT.port}/steering/session/s1/frames`)
  expect(mine.every(f => f.headers.Authorization === `Bearer ${bearer}`)).toBe(true)
  expect(mine.some(f => 'X-Steering-Agent-Key' in f.headers)).toBe(false)
})

// Its live view is asked on the same bearer, never the key it does not hold (design §6, step 2), and
// the session's end lets the hold go at once, on the bearer.
test("a sandboxed launch's live view and hold ride its bearer, and its hold is let go at its end", async ($, on) => {
  const bearer = 'launch-bearer-stand-in'
  const w = world(on, { agent: true, holdRoute: true, proofEnv: { STEERING_LAUNCH_BEARER_FILE: BEARER_FILE }, holdPolls: [admitted()] })
  w.files.set(BEARER_FILE, bearer + '\n')
  w.agentKey = undefined
  await begin($)
  await w.clock.settle()
  const polls = w.fetches.filter(f => f.url.includes('/steering/surface/poll'))
  expect(polls.length).toBeGreaterThan(0)
  expect(polls.every(f => f.headers.Authorization === `Bearer ${bearer}` && !('X-Steering-Agent-Key' in f.headers))).toBe(true)
  await $.session.end({ sessionId: 'ps-1', reason: 'exit' } as never)
  const gone = framesFetches(w).filter(f => f.method === 'DELETE')
  expect(gone.length).toBe(1)
  expect(gone[0]?.headers.Authorization).toBe(`Bearer ${bearer}`)
})

// A bearer re-minted mid-hold (rotate, #11546): the old one's poll is refused for good, and the arm
// is held again on the file's new bearer, with no refusal turn and no reconnect asked.
test("a re-minted bearer's refusal arms the hold again on the new one", async ($, on) => {
  let refuse: (p: HoldPoll) => void = () => {}
  const refused = new Promise<HoldPoll>(resolve => { refuse = resolve })
  const w = world(on, { agent: true, holdRoute: true, proofEnv: { STEERING_LAUNCH_BEARER_FILE: BEARER_FILE },
    holdPolls: [admitted(), refused, admitted('h-2')] })
  w.files.set(BEARER_FILE, 'old-bearer\n')
  w.agentKey = undefined
  await begin($)
  await w.clock.settle()
  w.files.set(BEARER_FILE, 'new-bearer\n')
  refuse(poll(401, { refused: "the relay needs a launch's bearer: this bearer is no launch's", retry: false }))
  await w.clock.settle()
  await w.clock.advance(5_000)
  const mine = framesFetches(w).filter(f => f.method !== 'DELETE')
  expect(mine[0]?.headers.Authorization).toBe('Bearer old-bearer')
  expect(mine.at(-1)?.headers.Authorization).toBe('Bearer new-bearer')
  expect(w.submits).toEqual([])
})

// A restarted agent refuses the key the arm holds (#12410): one before it says for good, and the
// module still reads the file again and holds on the key the new agent wrote there.
test('an agent restarted under a held stream is held again on its new key', async ($, on) => {
  let refuse: (p: HoldPoll) => void = () => {}
  const refused = new Promise<HoldPoll>(resolve => { refuse = resolve })
  const w = world(on, { agent: true, holdRoute: true, holdPolls: [admitted(), refused, admitted('h-2')] })
  await begin($)
  await w.clock.settle()
  w.agentKey = 'restarted-agent-key'
  refuse(poll(401, { refused: "the agent's key it carries is not this agent's", retry: false }))
  await w.clock.settle()
  await w.clock.advance(1_000)
  const mine = framesFetches(w)
  expect(mine.map(f => f.headers['X-Steering-Agent-Key'])).toEqual([AGENT.key, AGENT.key, 'restarted-agent-key', 'restarted-agent-key'])
  expect(mine[2]?.url.split('/frames')[1]).toBe('')   // admitted anew
  expect(w.submits).toEqual([])
})

test('a key refused while its file still holds it stops the hold and tells the session', async ($, on) => {
  const w = world(on, { agent: true, holdRoute: true, holdPolls: [poll(401, { refused: "the agent's key it carries is not this agent's", retry: true })] })
  await begin($)
  await w.clock.settle()
  await w.clock.advance(120_000)
  expect(framesFetches(w).length).toBe(1)
  expect(w.submits.length).toBe(1)
  expect(w.submits[0]).toContain("is not this agent's")
})

// A launch whose bearer file cannot be read sends nothing: never a key, never a guess.
test('a sandboxed launch whose bearer file is unread asks its agent nothing', async ($, on) => {
  const w = world(on, { agent: true, holdRoute: true, proofEnv: { STEERING_LAUNCH_BEARER_FILE: BEARER_FILE }, holdPolls: [admitted()] })
  w.agentKey = undefined
  await begin($)
  await w.clock.settle()
  expect(framesFetches(w)).toEqual([])
  expect(w.fetches.some(f => 'Authorization' in f.headers || 'X-Steering-Agent-Key' in f.headers)).toBe(false)
})

// The port follows the loopback address in each URL, so one that is not digits could name another host
// for the key to go to: such a session asks no agent.
test('a port that is not digits is sent nothing', async ($, on) => {
  const w = world(on, { agent: true, holdRoute: true, holdPolls: [admitted()],
    proofEnv: { STEERING_AGENT_PORT: '1@example.com', STEERING_LAUNCH_BEARER_FILE: BEARER_FILE } })
  w.files.set(BEARER_FILE, 'launch-bearer-stand-in\n')   // readable, so the port alone withholds it
  await begin($)
  await w.clock.settle()
  expect(w.fetches).toEqual([])
})

test('a workspace naming an agent is held as polls: the first admits, and a waking frame points', async ($, on) => {
  const w = world(on, { agent: true, holdRoute: true, holdPolls: [admitted(), framesOf({ id: 'u1', kind: 'usage', wakes: false }, { id: 'f1', kind: 'say', wakes: true })] })
  await begin($)
  await w.clock.settle()
  expect(w.spawns).toEqual([])
  expect(w.submits).toEqual([POINTER])
  const mine = framesFetches(w)
  expect(mine.length).toBe(3)                            // admitted, the frames, and the poll out now
  expect(mine[0]?.url).toBe(`http://127.0.0.1:${AGENT.port}/steering/session/s1/frames`)
  expect(mine[1]?.url).toBe(`http://127.0.0.1:${AGENT.port}/steering/session/s1/frames?hold=h-1`)
  expect(mine[0]?.headers).toEqual({ 'X-Steering-Agent-Key': AGENT.key, 'X-Steering-Workspace': '/ws', 'X-Steering-Provider': 'claude',
    'X-Steering-Provider-Session': 'ps-1', 'X-Steering-Wake': 'plugin',
    // The configuration the engine moved its home to, and the session's project: where the agent
    // reads its registry of live sessions, and what a hand-over's targeting names.
    'X-Steering-Config-Dir': encodeURIComponent('/u/owner/.claude'), 'X-Steering-Project': encodeURIComponent(ROOT),
    // The process it runs in, so the agent reads that process's own registry row (#13468).
    'X-Steering-Pid': '4242',
    'X-Steering-Frames-Delivery': '2', 'X-Steering-Frames-Through': '0', 'X-Steering-Frames-Pending': '[]' })
  const claim = JSON.parse(w.writes.filter(x => x.path === CLAIM_PATH).at(-1)!.text)
  expect(claim.hold.state).toBe('holding')
  expect(claim.hold.hold).toBe('h-1')
  // The frames tool reads the recording where the agent said it is, asking hold.py for no path.
  w.recording = 'data: {"kind":"say","id":"f1","from":"session peer","text":"hello"}\n'
  const r = await $.tool.call({ tool: TOOL }) as { result: string }
  expect(r.result).toContain('"id":"f1"')
  expect(w.runs.filter(r => r.includes('--frame-path'))).toEqual([])
})

test('a polled frame advances the delivery acknowledgement', async ($, on) => {
  const w = world(on, { agent: true, holdRoute: true, holdPolls: [admitted(), framesOf({ id: 'f1', seq: 1, kind: 'say', wakes: true })] })
  await begin($)
  await w.clock.settle()
  const mine = framesFetches(w)
  expect(mine.length).toBe(3)
  expect(mine[0]?.headers['X-Steering-Frames-Delivery']).toBe('2')
  expect(mine[0]?.headers['X-Steering-Frames-Through']).toBe('0')
  expect(mine[1]?.headers['X-Steering-Frames-Through']).toBe('0')
  expect(mine[2]?.headers['X-Steering-Frames-Through']).toBe('1')
  expect(JSON.parse(mine[2]?.headers['X-Steering-Frames-Pending'] ?? '[]')).toContain('f1')
})

test('a polled bulletin is named pending, so the agent keeps it through a trim', async ($, on) => {
  const w = world(on, { agent: true, holdRoute: true, holdPolls: [admitted(), framesOf({ id: 'b1', seq: 1, kind: 'bulletin', wakes: false })] })
  await begin($)
  await w.clock.settle()
  expect(JSON.parse(framesFetches(w)[2]?.headers['X-Steering-Frames-Pending'] ?? '[]')).toContain('b1')
})

test('a recording too large for one read is read by ranges, and its pending frame is handed over', async ($, on) => {
  const w = world(on, { agent: true, holdRoute: true, holdPolls: [admitted(), framesOf({ id: 'f1', seq: 1, kind: 'say', wakes: true })] })
  await begin($)
  await w.clock.settle()
  // The pending frame's two-byte character starts on the last byte of the first 2 MiB range.
  const head = 'data: {"kind":"say","id":"f1","from":"session peer","text":"h'
  const wrap = ['data: {"kind":"usage","id":"u","pad":"', '"}\n'] as const
  const pad = 2 * 1024 * 1024 - 1 - head.length - wrap[0].length - wrap[1].length
  const filler = `${wrap[0]}${'x'.repeat(1000)}${wrap[1]}`
  w.recording = `${wrap[0]}${'x'.repeat(pad)}${wrap[1]}${head}éllo"}\n` + filler.repeat(2500)
  const r = await $.tool.call({ tool: TOOL }) as { result: string }
  expect(r.result).toContain('"text":"héllo"')
})

test('a hold admitted anew starts its delivery acknowledgement over', async ($, on) => {
  const w = world(on, { agent: true, holdRoute: true, holdPolls: [admitted('h-1'), framesOf({ id: 'f1', seq: 3, kind: 'say', wakes: true }), admitted('h-2'), framesOf({ id: 'f2', seq: 1, kind: 'say', wakes: true })] })
  await begin($)
  await w.clock.settle()
  const mine = framesFetches(w)
  expect(mine.length).toBe(5)
  expect(mine[2]?.headers['X-Steering-Frames-Through']).toBe('3')
  expect(mine[3]?.headers['X-Steering-Frames-Through']).toBe('0')
  expect(mine[4]?.headers['X-Steering-Frames-Through']).toBe('1')
})

test('an agent that serves no frames route hands the arm to hold.py, and the next arm probes it again', async ($, on) => {
  const w = world(on, { agent: true, holdRoute: true, holdPolls: [poll(404, '404 page not found\n'), poll(404, '404 page not found\n')],
    rounds: [{ lines: [line('f1', 'say', true)], code: 0 }, { lines: [], code: 0, hold: never }] })
  await begin($)
  await w.clock.settle()
  expect(w.spawns.length).toBe(1)
  expect(w.submits).toEqual([POINTER])
  await w.clock.advance(1_000)
  expect(framesFetches(w).length).toBe(2)                // each arm probes the route first
  expect(w.spawns.length).toBe(2)
})

test('a poll refused for good stops the loop and tells the session; a curable one holds again', async ($, on) => {
  const w = world(on, { agent: true, holdRoute: true, holdPolls: [
    poll(403, { refused: 'refused 403: uplink-stale.', retry: true }),
    poll(403, { refused: 'refused 403: session-retired. The agent serves [/ws].', retry: false, remedy: 'run /2mw2lt:connect, which the plugin\'s hold follows' })] })
  await begin($)
  await w.clock.settle()
  expect(framesFetches(w).length).toBe(1)
  let claim = JSON.parse(w.writes.filter(x => x.path === CLAIM_PATH).at(-1)!.text)
  expect(claim.hold.state).toBe('retrying')
  expect(claim.hold.refusal).toBe('refused 403: uplink-stale.')
  await w.clock.advance(1_000)
  expect(framesFetches(w).length).toBe(2)
  expect(w.submits.length).toBe(1)
  expect(w.submits[0]).toContain('refused 403: session-retired')
  expect(w.submits[0]).toContain('run /2mw2lt:connect, which the plugin\'s hold follows')
  claim = JSON.parse(w.writes.filter(x => x.path === CLAIM_PATH).at(-1)!.text)
  expect(claim.hold.state).toBe('stopped')
  await w.clock.advance(120_000)
  expect(framesFetches(w).length).toBe(2)                // the loop stopped
})

// A second process on a conversation another runs is about to be ended (#13468): the person there
// must read why, and neither a turn nor a transcript line may carry it, since each writes the
// conversation's file: a line the older process wrote left a branch a later resume took, losing turns.
test('a refused hold\'s notice is drawn once as a toast, never in the transcript, and its lifting once the hold is admitted', async ($, on) => {
  const notice = 'This conversation is open in a VS Code tab, and only one process may write it: this one ends in a moment unless that one has stopped. Carry on there.'
  const elsewhere = { refused: "hold-conversation-elsewhere: s1's conversation runs in a VS Code tab", retry: true, notice }
  const w = world(on, { agent: true, commandList: true, holdRoute: true, holdPolls: [poll(403, elsewhere), poll(403, elsewhere), admitted()] })
  await begin($)
  await w.clock.settle()
  await w.clock.advance(3_000)
  expect(framesFetches(w).length).toBeGreaterThanOrEqual(3) // both refusals, then the admission
  expect(w.toasts.map(t => t.text)).toEqual([notice, 'This one carries the conversation now.'])
  expect(w.shown).toEqual([])
  expect(w.submits).toEqual([])
})

// The older of two processes on one conversation is ended once the newest has resumed it (#13468): a
// row it writes past that point is a branch the newest never reads, and a later resume can take it,
// losing the newest's turns. So once the agent fences it off, it writes nothing, not even the pointer
// its turn still owes when it ends.
test('a process the agent fenced off its conversation writes nothing more to it, the pointer its turn still owes included', async ($, on) => {
  const notice = 'This conversation was opened again in pid 2000, and only one process may write it: this one stops in a moment.'
  const ending = { refused: "hold-conversation-ending: s1's conversation was opened again", retry: true, notice }
  let arrive!: (p: HoldPoll) => void
  const frame = new Promise<HoldPoll>(r => { arrive = r })
  const w = world(on, { agent: true, holdRoute: true,
    holdPolls: [admitted(), frame, framesOf({ id: null, kind: 'closed', wakes: true, why: 'fenced' }), poll(403, ending), poll(403, ending)] })
  await begin($)
  await w.clock.settle()
  await $.turn.start({ text: 'busy', turnId: 't-1' } as never)
  arrive(framesOf({ id: 'f1', kind: 'say', wakes: true }))
  await w.clock.settle()
  expect(w.appends).toEqual([POINTER])                   // into the running turn, while it held the stream
  await w.clock.advance(3_000)
  expect(w.toasts.map(t => t.text)).toContain(notice)
  await $.turn.complete({ turnId: 't-1', text: 'done' } as never)   // its pointer went unread
  await w.clock.advance(3_000)
  expect(w.submits).toEqual([])
  expect(w.appends).toEqual([POINTER])
  expect(w.shown).toEqual([])
})

// The close alone fences: the end-of-turn pointer is held back before any refusal has come.
test('a stream closed as fenced holds back the pointer its turn still owes, with no refusal yet', async ($, on) => {
  let arrive!: (p: HoldPoll) => void
  const frame = new Promise<HoldPoll>(r => { arrive = r })
  const w = world(on, { agent: true, holdRoute: true,
    holdPolls: [admitted(), frame, framesOf({ id: null, kind: 'closed', wakes: true, why: 'fenced' }), new Promise<HoldPoll>(() => {})] })
  await begin($)
  await w.clock.settle()
  await $.turn.start({ text: 'busy', turnId: 't-1' } as never)
  arrive(framesOf({ id: 'f1', kind: 'say', wakes: true }))
  await w.clock.settle()
  expect(w.appends).toEqual([POINTER])
  await w.clock.advance(3_000)
  await $.turn.complete({ turnId: 't-1', text: 'done' } as never)
  await w.clock.advance(3_000)
  expect(w.submits).toEqual([])
})

// What the desk sends a fenced process is refused back to the desk, never written into the
// conversation or run there.
test('a fenced process refuses the desk\'s prompt and command rather than landing them', async ($, on) => {
  const notice = 'This conversation was opened again in pid 2000, and only one process may write it: this one stops in a moment.'
  const ending = { refused: "hold-conversation-ending: s1's conversation was opened again", retry: true, notice }
  let second!: (p: unknown) => void
  const w = world(on, { agent: true, holdRoute: true,
    holdPolls: [admitted(), framesOf({ id: null, kind: 'closed', wakes: true, why: 'fenced' }), poll(403, ending), new Promise<HoldPoll>(() => {})],
    polls: [{ watch: true, cursor: 'c1' }, new Promise(r => { second = r }) as never] })
  const runs: string[] = []
  on('command.run', (async (_$: unknown, run: { command: string }) => { runs.push(run.command); return { value: undefined } }) as never)
  await begin($)
  await w.clock.settle()
  await w.clock.advance(3_000)
  await $.turn.start({ text: 'busy', turnId: 't-1' } as never)
  const from = 'console user alice, member of the team'
  second({ watch: true, cursor: 'c1', commands: [
    { kind: 'prompt', body: { id: 'prompt-1', text: `from: ${from}\n\nlist the files`, from } },
    { kind: 'command', body: { id: 'cmd-1', name: 'compact', args: '', from } }] })
  await w.clock.settle()
  await w.clock.advance(50)
  const posted = (route: string) => w.fetches.filter(f => f.method === 'POST' && f.url.endsWith(`/steering/surface/${route}`)).map(f => JSON.parse(f.body!))
  expect(w.appends).toEqual([])
  expect(w.submits).toEqual([])
  expect(runs).toEqual([])
  expect(posted('landed').map(l => l.id)).toEqual(['prompt-1'])
  expect(posted('landed')[0].refused).toContain('another process writes this conversation')
  expect(posted('ran').map(l => [l.id, l.refused])).toEqual([['cmd-1', 'another process writes this conversation']])
})

test('an agent serving another workspace is a refusal for good, as hold.py reads a 404 naming what it serves', async ($, on) => {
  const w = world(on, { agent: true, holdRoute: true, holdPolls: [poll(404, { refused: 'this agent does not serve /ws', serves: ['/elsewhere'] })] })
  await begin($)
  await w.clock.settle()
  expect(w.submits.length).toBe(1)
  expect(w.submits[0]).toContain('refused 404: this agent does not serve /ws')
  await w.clock.advance(120_000)
  expect(framesFetches(w).length).toBe(1)
})

test('a closed stream ends the arm and the next poll admits anew; a revoked one backs off like a child exiting 3', async ($, on) => {
  const w = world(on, { agent: true, holdRoute: true, holdPolls: [admitted(), framesOf({ id: null, kind: 'closed', wakes: false, why: 'uplink' }),
    admitted('h-2'), framesOf({ id: null, kind: 'closed', wakes: true, why: 'revoked' }), admitted('h-3')] })
  await begin($)
  await w.clock.settle()
  await w.clock.advance(1_000)
  await w.clock.advance(2_000)
  expect(framesFetches(w).map(f => f.url.split('/frames')[1])).toEqual(['', '?hold=h-1', '', '?hold=h-2', '', '?hold=h-3'])
  expect(w.submits).toEqual([])                          // a closed frame is no pointer
  const claim = JSON.parse(w.writes.filter(x => x.path === CLAIM_PATH).at(-1)!.text)
  expect(claim.hold.hold).toBe('h-3')
})

test('a poll the agent did not answer is held again after the backoff', async ($, on) => {
  const w = world(on, { agent: true, holdRoute: true, holdPolls: ['throw', admitted()] })
  await begin($)
  await w.clock.settle()
  expect(w.logs.some(l => l.startsWith('2mw2lt: the hold broke: '))).toBe(true)
  await w.clock.advance(1_000)
  expect(framesFetches(w).length).toBe(3)
})

test('an agent answering 503 is held again after the backoff, and the agent it resolved is kept', async ($, on) => {
  const w = world(on, { agent: true, holdRoute: true, holdPolls: [poll(503, { refused: 'no uplink' }), admitted()] })
  await begin($)
  await w.clock.settle()
  expect(w.logs.some(l => l.includes('the hold exited 2: the agent answered 503'))).toBe(true)
  await w.clock.advance(1_000)
  expect(framesFetches(w).length).toBe(3)
})

test('the admitted session is published at once, so the frames tool receipts under the name coordination admits', async ($, on) => {
  const w = world(on, { agent: true, holdRoute: true, holdPolls: [admitted('h-1', 's1-kept'), framesOf({ id: 'f1', kind: 'say', wakes: true })] })
  await begin($)
  await w.clock.settle()
  w.recording = 'data: {"kind":"say","id":"f1","from":"session peer","text":"hello"}\n'
  const r = await $.tool.call({ tool: TOOL }) as { result: string }
  expect(r.result).toContain('"id":"f1"')
  // The receipt names the admitted session, not the one the module first asked for (#5661).
  expect(w.runs.some(argv => argv.includes('--read-say') && argv.includes('s1-kept') && argv.includes('f1'))).toBe(true)
})

test("the session's end finishes its local cleanup whatever the agent's pace", async ($, on) => {
  const w = world(on, { agent: true, holdRoute: true, holdPolls: [admitted()], deleteHangs: true })
  await begin($)
  await w.clock.settle()
  await $.session.end({ sessionId: 'ps-1', reason: 'exit' } as never)
  const claim = JSON.parse(w.writes.filter(x => x.path === CLAIM_PATH).at(-1)!.text)
  expect(claim.at).toBe(0)                        // released, though the let-go still hangs
  expect(holdsLetGo(w).length).toBe(1)
})

test('the session ending, a disconnect, or a connect that starts over lets the agent go of the hold', async ($, on) => {
  // The first arm's third poll is the one out when connect starts over; the fresh arm's admits h-2.
  const hung: HoldPoll = { status: 0, text: '', hold: never }
  const w = world(on, { agent: true, holdRoute: true, holdPolls: [admitted(), framesOf({ id: 'f1', kind: 'say', wakes: true }), hung, admitted('h-2')] })
  await begin($)
  await w.clock.settle()
  expect(holdsLetGo(w)).toEqual([])
  await $.tool.call({ tool: 'Bash', command: 'python3 /p/steering/enroll/connect.py --current' } as never)
  await w.clock.settle()
  expect(holdsLetGo(w)).toEqual(['?hold=h-1'])                          // the superseded arm's hold
  expect(framesFetches(w).filter(f => f.method !== 'DELETE').length).toBe(5)   // a fresh admit, and the poll out now
  await $.session.end({ sessionId: 'ps-1', reason: 'exit' } as never)
  await w.clock.settle()
  expect(holdsLetGo(w)).toEqual(['?hold=h-1', '?hold=h-2'])
  const claim = JSON.parse(w.writes.filter(x => x.path === CLAIM_PATH).at(-1)!.text)
  expect(claim.at).toBe(0)
})

// -- a pending frame the recording does not hold is said, asked for again, and read back (#13367) --
// Measured 2026-12-13 on a ZCode session reading this same hold.py recording: trimmed at the cap
// with four frames pending, the tool said nothing waited, and the pointer woke the session at every
// turn's end. The agent's own recording of these polls keeps what the module declares; the child
// hold's keeps what the module says it returned.

test('lacking is what the recording holds none of, and unrecorded says so, claiming no cause', async () => {
  expect(lacking(['f1', 'lost-9', 's9'], ['f1', 's9'])).toEqual(['lost-9'])
  expect(unrecorded(['lost-9'], [])).toBe('1 frame the plugin holds pending is not in its recording (lost-9): the ledger and the recording disagree. The stream is held again, so that what is still unsettled is sent again: call frames again.')
  expect(unrecorded(['lost-9'], ['lost-8'])).toContain('Still not in its recording after being asked for again (lost-8): the new hold may not have been handed it yet, and nothing here can show it.')
  expect(unrecorded([], ['lost-8', 'lost-9'])).toContain('the new hold may not have been handed them yet, and nothing here can show them.')
  expect(unrecorded(['lost-8', 'lost-9'], [])).toContain('2 frames the plugin holds pending are not in its recording (lost-8, lost-9)')
  expect(unrecorded([], ['lost-9'])).toContain('Still not in its recording after being asked for again (lost-9)')
  expect(unrecorded([], [])).toBe('')
})

// Hold.py's own trim and recording are steering's to guard (steering/test/hold_record_test.py,
// zcode/frames_server_test.py); here the recording stands for them. A frame is recorded, and the
// trim of the time drops it; the door hands it again only to a new hold, and only once the old one
// has ended.
test('a recorded frame a trim drops is asked for again, handed to the new hold once the old is ended, and read back', async ($, on) => {
  const lost = 'data: {"kind":"say","id":"lost-9","text":"sent again"}\n'
  const kept = 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\n'
  let after!: () => void
  const ended = new Promise<void>(resolve => { after = resolve })    // what the old hold would say after the ask
  // hold.py's clients for the record, in order: the lookup, and the telling of the word.
  const clients = () => w.runs.filter(r => r.includes('--frame-path') || r.includes('--took-through')).map(r => [r[2], ...r.slice(4)])
  const door = { unsettled: ['lost-9'] as string[], handed: [] as string[][], wordAtHand: [] as (string[] | undefined)[] }
  const w = world(on, {
    rounds: [
      { lines: [line('lost-9', 'say', true), line('e1', 'envelope', true), ended, line('ghost-1', 'say', true)], code: 0, hold: never },
      // The door's hand to a new hold as it starts: what is still unsettled, which the hold records.
      { enter: () => { door.wordAtHand.push(clients().at(-1)); const handed = [...door.unsettled]; door.handed.push(handed); for (const _id of handed) w.recording += lost }, lines: [], code: 0, hold: never },
    ],
    recording: lost + kept,
  })
  await begin($)
  await w.clock.settle()
  expect(await w.state.get('pending')).toEqual(['lost-9', 'e1'])
  // The trim at the cap as it was: the newest frames that fit, by age, whatever the reader was owed.
  w.recording = kept
  const got = String((await $.tool.call({ tool: TOOL } as never) as { result?: string }).result)
  expect(got).toContain('{"kind":"envelope","id":"e1","ulid":"01JENV"}')
  expect(got).toContain('1 frame the plugin holds pending is not in its recording (lost-9)')
  expect(got).toContain('The stream is held again')
  expect(got).not.toContain('Nothing is waiting.')
  expect(await w.state.get('pending')).toEqual(['lost-9'])
  // The read that returned e1 and found lost-9 missing said its word at once, through hold.py's own
  // client: the stream is held again only after it, so the frame the door hands again lands after
  // the word. The re-arm clears what the module remembers; the word stands on disk.
  expect(clients()).toEqual([['--frame-path'], ['--took-through', 'e1']])
  await w.clock.settle()
  const holds = () => w.spawns.filter(argv => argv.includes('--wake')).length
  expect(holds()).toBe(2)                       // the arm started over: a new hold
  expect(door.wordAtHand).toEqual([['--took-through', 'e1']])   // the word was told before the new hold was handed its frame
  expect(door.handed).toEqual([['lost-9']])     // handed to the new hold, which recorded it
  expect(w.recording).toContain(lost)
  // The old hold is ended: were it still followed, what it says now would be pending.
  after()
  await w.clock.settle()
  expect(await w.state.get('pending')).toEqual(['lost-9'])
  const again = String((await $.tool.call({ tool: TOOL } as never) as { result?: string }).result)
  expect(again).toBe(stamped('{"kind":"say","id":"lost-9","text":"sent again"}'))
  expect(await w.state.get('pending')).toEqual([])
  // The read after an ask carries no word of the re-arm's, and tells its own at once.
  expect(clients()).toEqual([['--frame-path'], ['--took-through', 'e1'], ['--frame-path'], ['--took-through', 'lost-9']])
})

// A client that fails to say the word, as one on a loaded host can: the stream is held again on no
// call, the frame stays unasked, and the word stays in memory. The next read's own client carries
// the word, that read says it again before the ask, and only then is the stream held again.
test('a client that fails to say the word holds the stream again on no call; the next read says it and holds it again', async ($, on) => {
  const lost = 'data: {"kind":"say","id":"lost-9","text":"sent again"}\n'
  const kept = 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\n'
  const clients = () => w.runs.filter(r => r.includes('--frame-path') || r.includes('--took-through')).map(r => [r[2], ...r.slice(4)])
  const door = { unsettled: ['lost-9'] as string[], handed: [] as string[][], wordAtHand: [] as (string[] | undefined)[] }
  const w = world(on, {
    rounds: [
      { lines: [line('lost-9', 'say', true), line('e1', 'envelope', true)], code: 0, hold: never },
      { enter: () => { door.wordAtHand.push(clients().at(-1)); const handed = [...door.unsettled]; door.handed.push(handed); for (const _id of handed) w.recording += lost }, lines: [], code: 0, hold: never },
    ],
    recording: kept,
  })
  w.wordFails = 1
  await begin($)
  await w.clock.settle()
  const said = async () => String((await $.tool.call({ tool: TOOL } as never) as { result?: string }).result)
  expect(await said()).toBe(stamped(`{"kind":"envelope","id":"e1","ulid":"01JENV"}\n${unrecorded(['lost-9'], [], false)}`))
  expect(clients()).toEqual([['--frame-path'], ['--took-through', 'e1']])   // the word's client ran, and answered that it was not told
  await w.clock.settle()
  expect(w.spawns.filter(argv => argv.includes('--wake')).length).toBe(1)     // the stream was not held again
  expect(door.handed).toEqual([])
  expect(await said()).toBe(stamped(unrecorded(['lost-9'], [])))
  expect(clients()).toEqual([['--frame-path'], ['--took-through', 'e1'], ['--frame-path', 'e1'], ['--took-through', 'e1']])
  // not told, then told: again by the word's client on the read after, before the ask
  await w.clock.settle()
  expect(door.handed).toEqual([['lost-9']])
  expect(door.wordAtHand).toEqual([['--took-through', 'e1']])
  expect(await said()).toBe(stamped('{"kind":"say","id":"lost-9","text":"sent again"}'))
})

// A read that returned no frame has no line to vouch for, and before it asks tells the empty word,
// through the client that answers whether the hold was told: the hold then keeps every line the
// reader can be owed, and the frame the door hands again is kept. A client that cannot write it
// holds the stream again on no call, and the frame's one ask is not spent. The exit it gives is the
// real client's, written where the word cannot be (steering/test/hold_record_test.py): a test here
// cannot run that client, and scripts the answer it gives.
test('before the stream is held again the hold is told, with the empty word where the read returned no frame; a client that cannot say it holds the stream again on no call', async ($, on) => {
  const lost = 'data: {"kind":"say","id":"lost-5","text":"sent again"}\n'
  // hold.py's clients for the record, in order: the lookup, and the telling of the word.
  const clients = () => w.runs.filter(r => r.includes('--frame-path') || r.includes('--took-through')).map(r => [r[2], ...r.slice(4)])
  const door = { unsettled: ['lost-5'] as string[], handed: [] as string[][], wordAtHand: [] as (string[] | undefined)[] }
  const w = world(on, {
    // The door's hand to each hold as it starts: what is still unsettled, which the hold records.
    rounds: [
      { enter: () => { door.wordAtHand.push(clients().at(-1)); door.handed.push([...door.unsettled]) }, lines: [line('lost-5', 'say', true)], code: 0, hold: never },
      { enter: () => { door.wordAtHand.push(clients().at(-1)); door.handed.push([...door.unsettled]); w.recording += lost }, lines: [line('lost-5', 'say', true)], code: 0, hold: never },
    ],
    // e1 was read before this, and stands in the record: nothing the read returns is pending.
    recording: 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\n',
  })
  const said = async () => String((await $.tool.call({ tool: TOOL } as never) as { result?: string }).result)
  const holds = () => w.spawns.filter(argv => argv.includes('--wake')).length
  w.wordFails = 1
  await begin($)
  await w.clock.settle()
  expect(await said()).toBe(stamped(unrecorded(['lost-5'], [], false)))
  expect(clients()).toEqual([['--frame-path'], ['--took-through']])   // the lookup, then the empty word: not written
  await w.clock.settle()
  expect(holds()).toBe(1)                                             // not held again, so nothing asked for
  expect(door.handed).toEqual([['lost-5']])
  expect(await said()).toBe(stamped(unrecorded(['lost-5'], [])))
  expect(clients()).toEqual([['--frame-path'], ['--took-through'], ['--frame-path'], ['--took-through']])   // written this time
  await w.clock.settle()
  expect(holds()).toBe(2)
  expect(door.handed).toEqual([['lost-5'], ['lost-5']])
  expect(door.wordAtHand).toEqual([undefined, ['--took-through']])            // the empty word as the new hold was handed its frame
  expect(await said()).toBe(stamped('{"kind":"say","id":"lost-5","text":"sent again"}'))
})

// The word's client has what the read's own client left of its wait, never the whole wait again:
// a call's two clients share one bound. A read's client that used all of it leaves the word unsaid,
// and the stream is not held again until a call says it.
test('the word\'s client has the time the read\'s own client left, and with none left the stream is not held again yet', async ($, on) => {
  const kept = 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\n'
  const w = world(on, {
    rounds: [{ lines: [line('lost-9', 'say', true), line('e1', 'envelope', true)], code: 0, hold: never }, { lines: [], code: 0, hold: never }],
    recording: kept,
  })
  const said = async () => String((await $.tool.call({ tool: TOOL } as never) as { result?: string }).result)
  // Each client the frames read ran, with the wait it was given.
  const waits = () => w.runs.flatMap((r, i) => r.includes('--frame-path') || r.includes('--took-through') ? [[[r[2], ...r.slice(4)], w.timeouts[i]] as [string[], number | undefined]] : [])
  const holds = () => w.spawns.filter(argv => argv.includes('--wake')).length
  w.pathTakes = WAITS.PATH_MS - 5_000
  await begin($)
  await w.clock.settle()
  expect(await said()).toBe(stamped(`{"kind":"envelope","id":"e1","ulid":"01JENV"}\n${unrecorded(['lost-9'], [])}`))
  expect(waits()).toEqual([[['--frame-path'], WAITS.PATH_MS], [['--took-through', 'e1'], 5_000]])     // the second has what the first left
  await w.clock.settle()
  expect(holds()).toBe(2)                                             // said in the time left: the stream is held again
})

test('a read\'s client that used the whole wait leaves the word unsaid, and the stream is held again on a call that says it', async ($, on) => {
  const kept = 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\n'
  const w = world(on, {
    rounds: [{ lines: [line('lost-9', 'say', true), line('e1', 'envelope', true)], code: 0, hold: never }, { lines: [], code: 0, hold: never }],
    recording: kept,
  })
  const said = async () => String((await $.tool.call({ tool: TOOL } as never) as { result?: string }).result)
  const waits = () => w.runs.flatMap((r, i) => r.includes('--frame-path') || r.includes('--took-through') ? [[[r[2], ...r.slice(4)], w.timeouts[i]] as [string[], number | undefined]] : [])
  const holds = () => w.spawns.filter(argv => argv.includes('--wake')).length
  w.pathTakes = WAITS.PATH_MS
  await begin($)
  await w.clock.settle()
  expect(await said()).toBe(stamped(`{"kind":"envelope","id":"e1","ulid":"01JENV"}\n${unrecorded(['lost-9'], [], false)}`))
  expect(waits()).toEqual([[['--frame-path'], WAITS.PATH_MS]])         // the word's client was not run with no time for it
  await w.clock.settle()
  expect(holds()).toBe(1)                                             // not held again before the word is said
  w.pathTakes = 0
  expect(await said()).toBe(stamped(unrecorded(['lost-9'], [])))
  expect(waits()).toEqual([[['--frame-path'], WAITS.PATH_MS], [['--frame-path', 'e1'], WAITS.PATH_MS], [['--took-through', 'e1'], WAITS.PATH_MS]])
  await w.clock.settle()
  expect(holds()).toBe(2)
})

// The word is the last frame a read returned, said by the next read's client, and no later line: a
// frame recorded before that read took its ledger and noted after it was not offered, and said
// taken, the hold's trim could drop it before any read returned it.
test('a read says where it took the record with the next read\'s client: the last frame it returned, never a later line', async ($, on) => {
  let arrive!: () => void
  const later = new Promise<void>(resolve => { arrive = resolve })    // the second frame's note
  const w = world(on, {
    rounds: [{ lines: [line('e1', 'envelope', true), later, line('f9', 'say', true)], code: 0, hold: never }],
    // f9 is in the recording before the first read, and noted as pending only after it.
    recording: 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\ndata: {"kind":"say","id":"f9","text":"late"}\n',
  })
  await begin($)
  await w.clock.settle()
  const said = async () => String((await $.tool.call({ tool: TOOL } as never) as { result?: string }).result)
  expect(await said()).toBe(stamped('{"kind":"envelope","id":"e1","ulid":"01JENV"}'))
  expect(await w.state.get('pending')).toEqual([])
  arrive()
  await w.clock.settle()
  expect(await said()).toBe(stamped('{"kind":"say","id":"f9","text":"late"}'))
  expect(w.runs.filter(r => r.includes('--frame-path'))).toEqual([
    ['python3', `${w.root}/steering/enroll/hold.py`, '--frame-path', 's1'],
    ['python3', `${w.root}/steering/enroll/hold.py`, '--frame-path', 's1', 'e1']])
})

// A read the foreground seat read refuses offers nothing: the frames stay pending for retry, and
// the word is not said for them. The read after it carries none, and the one after that carries the
// last frame that read returned.
test('a read the foreground seat read refuses says no word; the next client carries what that read returned last', async ($, on) => {
  let second!: () => void, third!: () => void
  const later = new Promise<void>(resolve => { second = resolve })
  const laterStill = new Promise<void>(resolve => { third = resolve })
  const w = world(on, {
    rounds: [{ lines: [line('e1', 'envelope', true), later, line('f9', 'say', true), laterStill, line('f10', 'say', true)], code: 0, hold: never }],
    recording: ['{"kind":"envelope","id":"e1","ulid":"01JENV"}', '{"kind":"say","id":"f9","text":"nine"}', '{"kind":"say","id":"f10","text":"ten"}']
      .map(f => `data: ${f}\n`).join(''),
  })
  await begin($)
  await w.clock.settle()
  const said = async () => String((await $.tool.call({ tool: TOOL } as never) as { result?: string }).result)
  w.leaseOut.push('refused: seat-generation-stale')
  const refused = await $.tool.call({ tool: TOOL } as never)
  expect((refused as { deny?: string }).deny).toContain('foreground frame read')
  expect(await w.state.get('pending')).toEqual(['e1'])
  second()
  await w.clock.settle()
  expect(await said()).toBe(stamped('{"kind":"envelope","id":"e1","ulid":"01JENV"}\n{"kind":"say","id":"f9","text":"nine"}'))
  third()
  await w.clock.settle()
  expect(await said()).toBe(stamped('{"kind":"say","id":"f10","text":"ten"}'))
  const clients = () => w.runs.filter(r => r.includes('--frame-path')).map(r => r.slice(4))
  expect(clients()).toEqual([[], [], ['f9']])
})

test('a frame still lacking after one ask is said, and not asked for again', async ($, on) => {
  const w = world(on, {
    rounds: [{ lines: [line('lost-8', 'say', true)], code: 0, hold: never }, { lines: [], code: 0, hold: never }],
    recording: '',
  })
  // hold.py's clients for the record, in order: the lookup, and the telling of the word.
  const clients = () => w.runs.filter(r => r.includes('--frame-path') || r.includes('--took-through')).map(r => [r[2], ...r.slice(4)])
  await begin($)
  await w.clock.settle()
  const first = String((await $.tool.call({ tool: TOOL } as never) as { result?: string }).result)
  expect(first).toContain('not in its recording (lost-8)')
  expect(clients()).toEqual([['--frame-path'], ['--took-through']])   // no frame was returned: the empty word, told before the ask
  await w.clock.settle()
  const second = String((await $.tool.call({ tool: TOOL } as never) as { result?: string }).result)
  expect(second).toBe(stamped('Still not in its recording after being asked for again (lost-8): the new hold may not have been handed it yet, and nothing here can show it.'))
  expect(clients()).toEqual([['--frame-path'], ['--took-through'], ['--frame-path']])   // a read that returns none, and only follows an ask, tells no word
  await w.clock.settle()
  expect(w.spawns.filter(argv => argv.includes('--wake')).length).toBe(2)
  expect(await w.state.get('pending')).toEqual(['lost-8'])
})

// The module runs hold.py's client with no id when it has no word to give; on a record that holds
// no line, that client says so itself (steering/test/hold_record_test.py), so the hold keeps what
// comes. A record that was never written is one that lacks every pending frame, said and asked for.
test('no record at all is a recording that lacks every pending frame: said, and asked for again', async ($, on) => {
  const w = world(on, {
    rounds: [{ lines: [line('lost-6', 'say', true)], code: 0, hold: never }, { lines: [], code: 0, hold: never }],
    recording: '',
  })
  w.recordingMissing = true
  await begin($)
  await w.clock.settle()
  const got = String((await $.tool.call({ tool: TOOL } as never) as { result?: string }).result)
  expect(got).toBe(stamped(unrecorded(['lost-6'], [])))
  expect(w.runs.filter(r => r.includes('--frame-path'))).toEqual([['python3', `${w.root}/steering/enroll/hold.py`, '--frame-path', 's1']])
  // No frame was returned, so the word is the empty one, and it is told through the client that
  // answers whether the hold was told, before the stream is held again.
  expect(w.runs.filter(r => r.includes('--took-through'))).toEqual([['python3', `${w.root}/steering/enroll/hold.py`, '--took-through', 's1']])
  expect(await w.state.get('pending')).toEqual(['lost-6'])
  await w.clock.settle()
  expect(w.spawns.filter(argv => argv.includes('--wake')).length).toBe(2)
})

test('a recording that cannot be read is a refused read, not one that lacks the frames', async ($, on) => {
  const w = world(on, {
    rounds: [{ lines: [line('e1', 'envelope', true), line('lost-7', 'say', true)], code: 0, hold: never }],
    recording: 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\n',
  })
  w.recordingUnreadable = true
  await begin($)
  await w.clock.settle()
  const got = String((await $.tool.call({ tool: TOOL } as never) as { result?: string }).result)
  expect(got).toBe(stamped('The waiting frames could not be read (the recording was not read); call frames again.'))
  expect(await w.state.get('pending')).toEqual(['e1', 'lost-7'])
  expect(w.runs.filter(r => r.includes('--frame-path'))).toEqual([['python3', `${w.root}/steering/enroll/hold.py`, '--frame-path', 's1']])
  expect(w.spawns.filter(argv => argv.includes('--wake')).length).toBe(1)
})

// A hold the agent serves as polls reads the agent's recording, which keeps what the module
// declares. Should it lack a frame all the same, the arm starts over as any hold's does, and no
// word is told for it: the word is hold.py's recording's, which this hold never reads. Telling it
// ran a client for nothing, and one that failed held the stream again for good.
test("a hold the agent serves as polls asks for a frame its recording lacks with no word told: no client of hold.py's runs", async ($, on) => {
  const lost = 'data: {"kind":"say","id":"lost-3","text":"sent again"}\n'
  const w = world(on, {
    agent: true, holdRoute: true,
    // The poll out when the frame is noted is never answered, so the arm asks nothing more before
    // the read; the admission the arm makes as it starts over is answered after it.
    holdPolls: [admitted('h-1'), framesOf({ id: 'lost-3', kind: 'say', wakes: true }), new Promise<HoldPoll>(() => {}), admitted('h-2')],
    // e1 was read before this, and stands in the agent's recording.
    recording: 'data: {"kind":"envelope","id":"e1","ulid":"01JENV"}\n',
  })
  const said = async () => String((await $.tool.call({ tool: TOOL } as never) as { result?: string }).result)
  const clients = () => w.runs.filter(r => r.includes('--frame-path') || r.includes('--took-through'))
  await begin($)
  await w.clock.settle()
  expect(await said()).toBe(stamped(unrecorded(['lost-3'], [])))
  expect(clients()).toEqual([])                             // no path asked of hold.py, and no word told to it
  await w.clock.settle()
  expect(holdsLetGo(w)).toEqual(['?hold=h-1'])               // the arm started over: the old hold let go, a new one admitted
  expect(framesFetches(w).some(f => f.url.includes('hold=h-2'))).toBe(true)
  w.recording += lost                                       // the agent's recording, as it hands the frame again
  expect(await said()).toBe(stamped('{"kind":"say","id":"lost-3","text":"sent again"}'))
  expect(clients()).toEqual([])
})
