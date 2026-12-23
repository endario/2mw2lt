import type { On } from 'claude-code'
import { mock } from 'claude-code/testing'
import { POINTER } from '../frames'
import { MARKER, SUMMARY, isWake } from '../wake'

// The behaviour tests fake the engine beneath the plugin: the session, the clock, the files,
// host commands and hold.py's child. Kit gap (2.1.290): a plugin's own `$.session.append` never
// reaches a test's hook beneath it ("no implementation for session.append"), whatever the test
// registers, so a row is observed through the debug line the module writes as it appends.

// A round is one child: what its start is handed (`enter`: a scripted door hands a new hold what is
// still unsettled, #13367), its lines in order (a promise in among them holds it there), then its
// exit code, or a throw.
export type Round = { enter?: () => void; lines: (string | Promise<void> | { stderr: string })[]; code: number | null | 'throw'; hold?: Promise<void>; holdMs?: number }

export const TOOL = 'mcp__2mw2lt__frames'
export const FRAME_PATH = '/ws/.claude/steering-frames/s1.ndjson'
export const CLAIM_PATH = '/ws/.claude/steering-holders/ps-1.json'
export const ROOT = '/ws/checkout'
export const line = (id: string | null, kind: string, wakes: boolean) => JSON.stringify({ id, kind, wakes }) + '\n'
// What the agent's hand-over route answers for a session by default (#12348), as rehome.EditorHandover
// builds it.
export const HANDOVER = { folder: '/ws/checkout', title: 'the throwaway', id: 'ps-1', command: 'CLAUDE_CONFIG_DIR=/u/owner/.claude-2 code /ws/checkout' }
// The machine agent the workspace records, and what its surface poll answers, in turn; a poll past
// the last answer is held, as the agent holds one with nothing to say. An answer may itself be held.
export const AGENT = { port: '9991', keyFile: '/keys/9991.key', key: 'agent-key' }
export type Poll = { watch: boolean; cursor?: string; commands?: unknown[] } | { status: number; text: string }
// What the agent's frames route answers one of the hold's polls with (#7838), in turn; a poll past
// the last answer is held, and 'throw' is one the agent did not answer at all. An answer may be
// held. What a DELETE is answered with needs no scripting: 204, or a hang while deleteHangs.
export type HoldPoll = { status: number; text: string; hold?: Promise<void> } | 'throw'

// A file as the engine reads it: an answer over 4 MiB is refused, and a range answers bytes.
function ranged(text: string, e: { as?: string; offset?: number; length?: number }) {
  const bytes = new TextEncoder().encode(text)
  const part = bytes.subarray(e.offset ?? 0, e.length === undefined ? undefined : (e.offset ?? 0) + e.length)
  if (part.length > 4 * 1024 * 1024) throw new Error('the answer would be over 4 MiB')
  return e.as === 'bytes' ? { base64: part.toBase64() } : text
}

export function world(on: On, { version = '2.1.290', rounds = [] as Round[], recording = '', keep = 'Keep verbatim: steering session s1; branch b; checkpoint https://github.com/example-org/example-repo/pull/1.\n',
                         agent = false, polls = [] as (Poll | Promise<Poll>)[], posts = [] as (number | Promise<number>)[], holdPolls = [] as (HoldPoll | Promise<HoldPoll>)[], deleteHangs = false, holdRoute = false, enrolled = true, submitRejects = false, submitDrops = false, wakeArrives = true, storesSubmits = false, ackFails = false, readFails = false, usageFails = false, engineState = false,
                         proofEnv = {} as Record<string, string>, pyX = true,
                         // Whether the world answers the session's command list, the module's own commands in it.
                         commandList = false,
                         // Whether a run outlasting the timeout it was given is rejected, as the engine does (#13123).
                         engineCuts = false,
                         // What the agent answers each debug line the module keeps in its log (#10658): a status, or `throw`.
                         moduleLogStatus = 202 as number | 'throw',
                         // Held before the first debug line is answered: a test lets it go to see the rest wait their turn.
                         moduleLogGate = undefined as Promise<void> | undefined,
                         // The engine's own answer to `$.session.usage({ breakdown })`: the window it measures
                         // against, the token count it auto-compacts at, and who settled the window.
                         context = { point: 167_000 as number | undefined, raw: 200_000, source: 'auto', model: 'claude-test' } } = {}) {
  const w = {
    clock: mock.clock(on, { now: 1_000_000 }),
    ackFails,
    readFails,
    // The engine's own usage report refuses to answer, so the model-proof compose cannot read it.
    usageFails,
    // The engine's refusal after the person's Esc: a submit resolves `drop` until they type (#7827).
    submitDrops,
    root: '',
    writes: [] as { path: string; text: string }[],
    files: new Map<string, string>(),
    actions: [] as string[],
    composes: [] as (string | undefined)[],
    tools: [] as string[],
    runs: [] as string[][],
    cwds: [] as (string | undefined)[],
    // Directories removed under the session: a child given one as its working directory fails
    // before it runs, as the engine's does.
    gone: new Set<string>(),
    spawns: [] as string[][],
    // The environment each child was given over the host process's own, runs and spawns alike.
    envs: [] as (Record<string, string> | undefined)[],
    // The session id the host process carries in its environment when it differs from its own
    // (#7069); a lease client then refuses as the Python one does, unless the child is told otherwise.
    inherited: undefined as string | undefined,
    claimsAtSpawn: [] as number[],
    submits: [] as string[],
    // The files the module read through the Read tool, and what refuses such a read, if anything.
    reads: [] as string[],
    readDeny: undefined as string | undefined,
    // Releases a submit held for its row to be stored (storesSubmits).
    stored: undefined as (() => void) | undefined,
    // Whether each submit asked to be the user's, unframed.
    asUser: [] as boolean[],
    appends: [] as string[],
    logs: [] as string[],
    shown: [] as string[],               // the lines drawn in the transcript, not the debug log's
    statuses: [] as (string | undefined)[],
    toasts: [] as { text: string }[],
    psession: 'ps-1',
    claimFails: false,
    compacts: [] as { trigger: string; instructions?: string }[],
    recording,
    enrolled,
    // What connect.py last wrote to the session's connect record; empty while it has written none.
    connected: '',
    bashThrows: false,
    // What a Bash call answers: a command an abort moved to the background carries its task's id.
    bash: { stdout: '', stderr: '', interrupted: false } as Record<string, unknown>,
    // Whether a process the module runs is aborted, as a call's is under `$.turn.abort` (#4823), and
    // how many were.
    runAborted: false,
    // The timeout each process run was given, in order.
    timeouts: [] as (number | undefined)[],
    engineCuts,
    abortedRuns: 0,
    // The turns the module aborted, and the background tasks it stopped; a TaskStop the engine
    // refuses answers taskStopDeny.
    aborts: [] as string[],
    taskStops: [] as string[],
    taskStopDeny: undefined as string | undefined,
    sessionLookupCode: 0,
    retainedName: '',
    // What `hold.py --frame-path` answers: 0 with the recording's path, or its own code with its
    // reason on stderr, as a busy host's unanswered workspace lookup exits (#13123).
    framePath: { code: 0, stderr: '' } as { code: number; stderr: string },
    // How long hold.py --frame-path takes, in ms of the clock, as a loaded host's lookup can (#13367).
    pathTakes: 0,
    // How many runs of hold.py --took-through are still to exit 1, with the reason the real client
    // gives where the word cannot be written (steering/test/hold_record_test.py), or a loaded host's
    // own where it answers late (#13367): the first `wordFails` of them. A test here cannot run the
    // real client: a module test imports its own files and the kit, nothing else.
    wordFails: 0,
    holdNextLookup: undefined as Promise<void> | undefined,
    readGate: undefined as Promise<void> | undefined,
    recordingUnreadable: false,                       // the recording's read fails, as a damaged file's does
    recordingMissing: false,                          // no recording was ever written
    state: new Map<string, unknown>(),
    failSurfaceRestore: false,
    // The next read of this key is answered with what it held when asked, once `release` runs.
    // The next read of key waits for release, after skip reads of it go by.
    holdNextGet: undefined as { key: string; release: Promise<void>; skip?: number } | undefined,
    context,
    usageCalls: 0,
    stepUsage: 0,
    // The chunks each step streams, in turn; past the last, a step streams none.
    steps: [] as unknown[][],
    // What seat_section.py answers: 0 with the rulings, 1 for a session that does not hold the seat.
    seat: { code: 1, stdout: '' },
    // What bulletin.py section answers: 0 with the snapshot, 1 for an empty bulletin, 3 for a door
    // that cannot tell.
    bulletin: { code: 1, stdout: '' },
    // Held until released: a seat_section.py run still out.
    seatGate: undefined as Promise<void> | undefined,
    // Held until released: a lease or acknowledgement client still out.
    wireGate: undefined as Promise<void> | undefined,
    wireStarted: undefined as (() => void) | undefined,
    // What each lease client was handed on stdin, and what it answers in turn.
    stdins: [] as (string | undefined)[],
    leaseOut: [] as string[],
    // What checkpoint.py answers each run, in turn; past the last, the checkpoint is kept.
    checkpointOut: [] as { code: number; stdout: string; stderr: string }[],
    // What timer.py answers each run, in turn; past the last, it answers an empty object.
    timerOut: [] as { code: number; stdout: string; stderr: string }[],
    // What move.py answers each run, in turn; past the last, the door offered the move.
    moveOut: [] as { code: number; stdout: string; stderr: string }[],
    // What the agent's hand-over route answers (#12348).
    handover: { status: 200, text: JSON.stringify(HANDOVER) },
    // The commands the module registered, in order, and the names the engine refuses it.
    commands: [] as string[],
    refusedCommands: new Set<string>(),
    // What the session's command list holds beside the module's own: another plugin's command or a
    // built-in the module must not register over.
    listed: [] as { name: string; description: string; source: string; plugin?: string }[],
    check: { decision: 'allow' } as { decision: 'allow' | 'ask' | 'deny'; reason?: string },
    polls,
    // What the agent answers each events post, in turn (202 past the last); a promise holds it.
    posts,
    // What it answers each of the hold's polls, in turn; and whether a let-go is never answered.
    holdPolls,
    deleteHangs,
    // Whether this agent serves the frames route at all (#7838); without it a frames GET answers
    // the plain 404 of an agent older than the route, and the hold arm falls to the child.
    holdRoute,
    // The key the agent's key file holds; unset, the file is not there yet.
    agentKey: agent ? AGENT.key : undefined as string | undefined,
    // Every request the module sent the agent, polls and posts alike.
    fetches: [] as { url: string; method: string; headers: Record<string, string>; body?: string }[],
    // Each debug line the module sent the agent's log (#10658), as it sent it.
    moduleLog: [] as { session: string; producer: string; line: string }[],
    moduleLogStatus,
    moduleLogGate,
    envReads: 0,
  }
  const versions = new Map<string, number>()
  if (!engineState) on('state.get', async ($, e) => {
    if (e.key === 'surfaceSeq' && w.failSurfaceRestore) {
      w.failSurfaceRestore = false
      return { deny: 'state temporarily unavailable' } as never
    }
    const value = w.state.get(e.key)
    const version = versions.get(e.key) ?? 0
    const held = w.holdNextGet
    if (held?.key === e.key && held.skip) held.skip--
    else if (held?.key === e.key) { w.holdNextGet = undefined; await held.release }
    return { value: { value, version } } as never
  })
  // A set whose ifVersion is not the key's version writes nothing, as the engine's does.
  if (!engineState) on('state.set', async ($, e) => {
    const version = versions.get(e.key) ?? 0
    if (e.ifVersion !== undefined && e.ifVersion !== version) return { value: { isSet: false, version } } as never
    w.state.set(e.key, e.value)
    versions.set(e.key, version + 1)
    return { value: { isSet: true, version: version + 1 } } as never
  })
  on('session.start', async ($, e) => ({ cwd: e.cwd }))
  on('session.version', async () => ({ value: { version } }))
  on('session.root', async () => ({ value: ROOT }))
  on('session.id', async () => ({ value: w.psession }))
  on('turn.start', async ($, e) => ({ turnId: e.turnId }))
  on('turn.complete', async ($, e) => ({ text: e.answer ?? e.text }))
  on('fs.read', async ($, e) => {
    if (e.path.endsWith('/.claude-plugin/plugin.json')) {
      // The first manifest read is the pack the session loaded (session.start); any other pack's —
      // an installed one's among them — a test names in `files`.
      if (!w.root) w.root = e.path.slice(0, -'/.claude-plugin/plugin.json'.length)
      if (w.files.has(e.path)) return { value: w.files.get(e.path)! }
      return { value: '{"version":"0.8.99"}' }
    }
    if (e.path === FRAME_PATH) {
      if (w.recordingMissing) throw Object.assign(new Error(`ENOENT: no such file or directory, open '${FRAME_PATH}'`), { code: 'ENOENT' })
      if (w.recordingUnreadable) throw Object.assign(new Error(`EIO: i/o error, read '${FRAME_PATH}'`), { code: 'EIO' })
      if (w.readGate) await w.readGate
      return { value: ranged(w.recording, e) }
    }
    if (e.path === CLAIM_PATH.replace(/\.json$/, '.connect') && w.connected) return { value: w.connected }
    // How many times the workspace's .env was read: each ask for the agent reads it once.
    if (e.path === '/ws/.env') w.envReads++
    if (agent && e.path === '/ws/.env') return { value: `OTHER=1\nSTEERING_AGENT_PORT=${AGENT.port}\nSTEERING_AGENT_KEY_FILE=${AGENT.keyFile}\n` }
    if (agent && e.path === AGENT.keyFile && w.agentKey) return { value: `${w.agentKey}\n` }
    if (w.files.has(e.path)) return { value: w.files.get(e.path)! }
    throw new Error('ENOENT')
  })
  mock.env(on, { HOME: '/u/owner', ...proofEnv })
  on('http.fetch', async ($, e) => {
    const method = e.init?.method ?? 'GET'
    w.fetches.push({ url: e.url, method, headers: { ...e.init?.headers }, body: e.init?.body })
    // The turn the agent is told (#10725) is answered at once: the statuses a test queues are its
    // live-view batches' and receipts'.
    if (method === 'POST' && e.url.endsWith('/steering/surface/turn')) return { value: { status: 200, ok: true, headers: {}, text: '{}' } }
    // A debug line the module keeps in the agent's log (#10658) is answered at once too.
    if (method === 'POST' && e.url.endsWith('/steering/module/log')) {
      // A line is recorded as the agent keeps it, once it is answered.
      if (w.moduleLogGate) { const gate = w.moduleLogGate; w.moduleLogGate = undefined; await gate }
      w.moduleLog.push(JSON.parse(String(e.init?.body)))
      if (w.moduleLogStatus === 'throw') throw new Error('fetch failed: connection refused')
      const status = w.moduleLogStatus
      return { value: { status, ok: status >= 200 && status < 300, headers: {}, text: status < 300 ? '{"ok":true}' : '{"refused":"no"}' } }
    }
    // The hand-over `foreground` reads before it moves the session (#12348), answered at once.
    if (method === 'GET' && e.url.includes('/steering/surface/handover')) {
      w.actions.push(`fetch:handover${e.url.slice(e.url.indexOf('?'))}`)
      const r = w.handover
      return { value: { status: r.status, ok: r.status >= 200 && r.status < 300, headers: {}, text: r.text } }
    }
    if (method === 'POST') {
      const status = await (w.posts.shift() ?? 202)
      return { value: { status, ok: status >= 200 && status < 300, headers: {}, text: status < 300 ? '{}' : '{"refused":"no"}' } }
    }
    // The hold's polls are the frames route's, answered from their own queue; a let-go is answered
    // at once, or hung while deleteHangs, to prove the module's own cleanup outlives it.
    if (e.url.includes('/frames')) {
      if (!w.holdRoute) return { value: { status: 404, ok: false, headers: {}, text: '404 page not found\n' } }
      if (method === 'DELETE') {
        if (w.deleteHangs) await never
        return { value: { status: 204, ok: true, headers: {}, text: '' } }
      }
      const held = w.holdPolls.shift()
      if (!held) await never
      if (held === 'throw') throw new Error('fetch failed: connection refused')
      const answer = await held
      if (answer.hold) await answer.hold
      return { value: { status: answer.status, ok: answer.status >= 200 && answer.status < 300, headers: {}, text: answer.text } }
    }
    const held = w.polls.shift()
    if (!held) await never
    const answer = await held!
    const r = 'status' in answer ? answer : { status: 200, text: JSON.stringify({ commands: [], cursor: '', ...answer }) }
    return { value: { status: r.status, ok: r.status >= 200 && r.status < 300, headers: {}, text: r.text } }
  })
  on('fs.write', async ($, e) => {
    w.writes.push(e)
    w.files.set(e.path, e.text)
    w.actions.push(`write:${e.path}`)
    return { value: undefined }
  })
  on('tool.register', async ($, e) => { w.tools.push(e.name); return { value: { tool: `mcp__2mw2lt__${e.name}` } } })
  if (commandList) on('command.list', async () => ({ value: [...w.listed, ...w.commands.map(name => ({ name, description: '', source: 'plugin', plugin: '2mw2lt' }))] }) as never)
  // A name another command holds refuses that registration, as the engine's does.
  on('command.register', async ($, e) => {
    if (w.refusedCommands.has(e.name)) throw new Error(`/${e.name} is another command's name`)
    w.commands.push(e.name)
    return { value: { command: e.name } } as never
  })
  const runAnswer = async ($: unknown, e: { argv: string[]; init?: { cwd?: string; env?: Record<string, string>; stdin?: string; timeoutMs?: number } }) => {
    if (w.runAborted) {
      w.abortedRuns++
      throw new Error(`2mw2lt: $.process.run(${e.argv[0]}) aborted, the call interrupted`)
    }
    if (w.gone.has(e.init?.cwd ?? '')) throw new Error(`spawn ${e.argv[0]} ENOENT`)
    w.runs.push([...e.argv])
    w.actions.push(`run:${e.argv.join(' ')}`)
    w.cwds.push(e.init?.cwd)
    w.envs.push(e.init?.env)
    if (e.argv[1] === '-c' && e.argv[2]?.includes('atomic_file')) {
      const path = e.argv[4]!
      w.files.set(path, e.init?.stdin ?? '')
      w.actions.push(`write:${path}`)
      return { value: { exitCode: 0, stdout: '', stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
    }
    if (/\/(lease|card)\.py$/.test(String(e.argv[1]))) {
      w.wireStarted?.()
      if (w.wireGate) await w.wireGate
      w.stdins.push(e.init?.stdin)
      const own = e.init?.env?.CLAUDE_CODE_SESSION_ID ?? w.inherited
      const named = e.argv[e.argv.indexOf('--provider-session') + 1]
      if (own && own !== named) {
        return { value: { exitCode: 1, stdout: '', stderr: `refused: this harness is session ${own}, not ${named}: a session speaks only as itself`, isStdoutTruncated: false, isStderrTruncated: false } }
      }
      const out = w.leaseOut.shift() ?? 'relayed: 01AB to amber'
      return { value: { exitCode: /^(REJECTED|refused)/.test(out) ? 1 : 0, stdout: out, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
    }
    // py()'s executability probe of the interpreter STEERING_PYTHON names (#10540): a dead
    // answer makes the python children fall back to python3.
    // harnessPid's read of the process the module runs in, the parent of a child it runs (#13468).
    if (e.argv[0] === '/bin/sh' && e.argv[1] === '-c' && e.argv[2] === 'echo $PPID') {
      return { value: { exitCode: 0, stdout: '4242\n', stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
    }
    if (e.argv[0] === '/bin/sh' && e.argv[1] === '-c' && e.argv[2] === 'test -x "$1"') {
      return { value: { exitCode: pyX ? 0 : 1, stdout: '', stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
    }
    if (e.argv[0] === 'mktemp') {
      return { value: { exitCode: 0, stdout: '/tmp/tmp.lessons\n', stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
    }
    if (String(e.argv[1]).endsWith('/timer.py')) {
      w.stdins.push(e.init?.stdin)
      const out = w.timerOut.shift() ?? { code: 0, stdout: '{}\n', stderr: '' }
      return { value: { exitCode: out.code, stdout: out.stdout, stderr: out.stderr, isStdoutTruncated: false, isStderrTruncated: false } }
    }
    if (String(e.argv[1]).endsWith('/move.py')) {
      const out = w.moveOut.shift() ?? { code: 0, stdout: 'moving s1 to a 2mw2lt pane: act-1, offered\n', stderr: 'id 0123456789abcdef0123456789abcdef\n' }
      return { value: { exitCode: out.code, stdout: out.stdout, stderr: out.stderr, isStdoutTruncated: false, isStderrTruncated: false } }
    }
    if (String(e.argv[1]).endsWith('/checkpoint.py')) {
      w.stdins.push(e.init?.stdin)
      const out = w.checkpointOut.shift() ?? { code: 0, stdout: 'checkpointed: 7d1c0f2e-0000-4000-8000-000000000001 context\n', stderr: 'id 0123456789abcdef0123\n' }
      return { value: { exitCode: out.code, stdout: out.stdout, stderr: out.stderr, isStdoutTruncated: false, isStderrTruncated: false } }
    }
    if (e.argv.some(a => a.endsWith('/ack.py'))) {
      w.wireStarted?.()
      if (w.wireGate) await w.wireGate
    }
    if (String(e.argv[1]).endsWith('/seat_section.py')) {
      if (w.seatGate) await w.seatGate
      return { value: { exitCode: w.seat.code, stdout: w.seat.stdout, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
    }
    if (String(e.argv[1]).endsWith('/bulletin.py')) {
      return { value: { exitCode: w.bulletin.code, stdout: w.bulletin.stdout, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
    }
    const out = e.argv.includes('--session-of') ? (w.enrolled ? 's1\n' : e.argv[4] === undefined ? w.retainedName : '')
      : e.argv.includes('--claim-path') ? (w.claimFails ? '' : `/ws/.claude/steering-holders/${e.argv[3]}.json\n`)
      : e.argv.includes('--frame-path') ? `${FRAME_PATH}\n`
      : e.argv.includes('--keep') ? keep : ''
    if (e.argv.includes('--session-of') && w.holdNextLookup) {
      const gate = w.holdNextLookup
      w.holdNextLookup = undefined
      await gate
    }
    const asked = e.argv.includes('--frame-path')
    if (asked && w.pathTakes) await w.clock.advance(w.pathTakes)
    const word = e.argv.includes('--took-through')
    if (word && w.wordFails > 0) {
      w.wordFails--
      return { value: { exitCode: 1, stdout: '', stderr: "cannot say the record was taken through " + (e.argv[5] ?? 'an empty record') + ": [Errno 21] Is a directory", isStdoutTruncated: false, isStderrTruncated: false } }
    }
    const exitCode = e.argv.includes('--session-of') ? w.sessionLookupCode
      : asked ? w.framePath.code
      : (e.argv.includes('--claim-path') && w.claimFails) || (e.argv.some(a => a.endsWith('/ack.py')) && w.ackFails)
        || (e.argv.includes('--read-say') && w.readFails) ? 1 : 0
    return { value: { exitCode, stdout: out, stderr: asked ? w.framePath.stderr : '', isStdoutTruncated: false, isStderrTruncated: false } }
  }
  // What each run was given as its timeout, in order; with `engineCuts` a run still going at it is
  // rejected as the engine's is.
  on('process.run', async ($, e) => {
    w.timeouts.push(e.init?.timeoutMs)
    const answer = runAnswer($, e)
    if (!w.engineCuts || e.init?.timeoutMs === undefined) return answer
    // A millisecond ahead of a caller's own guard of the same length, as the engine's timer, started
    // first, would be: the rejection is what a test sets this for. The kit reports a handler's
    // rejection in its own words, so the reason here never reaches the module.
    return Promise.race([answer, w.clock.sleep(e.init.timeoutMs - 1)
      .then(() => Promise.reject(new Error(`the command was still running at its ${e.init?.timeoutMs}ms timeout`)))])
  })
  on('fs.exists', async ($, e) => ({ value: e.path === FRAME_PATH && w.recordingMissing ? false : !w.gone.has(e.path) }))
  on('process.spawn', async function* ($, e) {
    if (w.gone.has(e.cwd ?? '')) throw new Error(`spawn ${e.argv[0]} ENOENT`)
    w.spawns.push([...e.argv])
    w.actions.push(`spawn:${e.argv.join(' ')}`)
    w.envs.push(e.env)
    w.claimsAtSpawn.push(w.writes.filter(write => JSON.parse(write.text).at > 0).length)
    w.cwds.push(e.cwd)
    const round = rounds.shift()
    if (!round) throw new Error('no more children')
    round.enter?.()
    for (const text of round.lines) {
      if (typeof text === 'string') yield { stream: 'stdout' as const, text }
      else if ('stderr' in text) yield { stream: 'stderr' as const, text: text.stderr }
      else await text
    }
    if (round.hold) await round.hold
    if (round.holdMs) await w.clock.sleep(round.holdMs)
    if (round.code === 'throw') throw new Error('the child broke')
    return { value: { code: round.code, signal: null } }
  })
  on('prompt.submit', async ($, e) => {
    w.submits.push(isWake(e.origin, e.text) ? POINTER : e.text)
    w.asUser.push((e.origin as { asUser?: boolean } | undefined)?.asUser === true)
    if (submitRejects) throw new Error('the prompt was refused')
    if (w.submitDrops) return { drop: 'the session was stopped and nobody has sent input since' } as never
    // A submit 2.1.306 takes stores its row, passing session.append, before it resolves; a test
    // that stores the row itself holds the submit until it has.
    if (storesSubmits) await new Promise<void>(r => { w.stored = r })
    return { text: e.text }
  })
  on('tool.call', { tool: 'Read' }, (async ($: unknown, e: { file_path: string }) => {
    if (w.readDeny) return { deny: w.readDeny }
    w.reads.push(e.file_path)
    // The engine's `asyncRewake` hook on the marker: the wake reaches the session as a task notification.
    if (wakeArrives && e.file_path.endsWith(`/${MARKER}`)) void engine.prompt.submit({ text: WAKE, origin: { kind: 'task-notification' } })
    return { result: { type: 'text' } }
  }) as never)
  on('tool.call', { tool: 'Bash' }, (async () => {
    if (w.bashThrows) throw new Error('the engine broke')
    return { result: w.bash }
  }) as never)
  on('turn.abort', async ($, e) => { w.aborts.push(e.turnId); return { value: undefined } })
  on('tool.call', { tool: 'TaskStop' }, (async ($: unknown, e: { task_id: string }) => {
    if (w.taskStopDeny) return { deny: w.taskStopDeny }
    w.taskStops.push(e.task_id)
    return { result: { message: `Successfully stopped task: ${e.task_id}`, task_id: e.task_id, task_type: 'local_bash' } }
  }) as never)
  on('ui.status', async ($, e) => {
    w.statuses.push(e.text)
    return { value: undefined }
  })
  on('ui.toast', async ($, e) => {
    w.toasts.push({ text: e.text })
    return { value: undefined }
  })
  on('ui.log', async ($, e) => {
    w.logs.push(e.text)
    if (e.to === 'transcript') w.shown.push(e.text)
    const appended = /^2mw2lt: appends "(.*)"$/s.exec(e.text)
    if (appended) w.appends.push(appended[1] ?? '')
    return { value: undefined }
  })
  on('session.compact', async ($, e) => {
    w.compacts.push({ trigger: e.trigger, instructions: e.instructions })
    return { messages: [MESSAGE] }
  })
  on('session.measure', async ($, e) => ({ changed: e.changed }))
  on('session.usage', async () => {
    if (w.usageFails) throw new Error('usage is unavailable')
    w.usageCalls++
    const c = w.context
    return { value: { startedAt: 0, context: { window: 1_000_000, breakdown: {
      autoCompactThreshold: c.point, isAutoCompactEnabled: c.point !== undefined, rawMaxTokens: c.raw,
      autocompactSource: c.source, model: c.model } } } } as never
  })
  on('turn.step', async function* ($, e) { for (const c of w.steps.shift() ?? []) yield c as never; return { turnId: e.turnId, index: e.index, answer: '', toolUses: [], stopReason: 'tool_use', usage: { model: 'claude-test', input_tokens: 1, output_tokens: 1, cache_read_input_tokens: w.stepUsage - 1, cache_creation_input_tokens: 0 } } as never })
  on('session.end', async ($, e) => ({ sessionId: e.sessionId }))
  on('classic.SessionStart', async () => ({}) as never)
  // The compose event is pinned (2.1.328): what travels the chain carries a promptModel, and a
  // bare one is refused where it is passed on, so the engine stub answers a pinned composition
  // and refuses a bare event the way the engine's own validation does.
  on('prompt.compose', async ($, e) => {
    if (typeof (e as any).promptModel !== 'string') throw new Error('next() passed an argument with no { promptModel } (a model id)')
    w.composes.push((e as any).model)
    w.actions.push(`compose:${(e as any).model}`)
    return { sections: [{ id: 'intro', text: 'engine', scope: 'shared' as const }] }
  })
  on('tool.check', async () => w.check as never)
  return w
}

export const MESSAGE = { role: 'user' as const, text: 'hello', toolUses: [] }
export const never = new Promise<void>(() => {})
// The module's wake as the engine words it.
export const WAKE = `<task-notification>\n<summary>${SUMMARY}</summary>\n</task-notification>\n<system-reminder>\n2mw2lt: ${POINTER}\n\n</system-reminder>`
// The engine's own calls, for what it sends the module of itself.
let engine: any
export const begin = async ($: any) => (engine = $).session.start({ cwd: '/ws/checkout', surface: 'terminal', isInteractive: true })
