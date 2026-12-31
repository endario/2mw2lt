import type { Register, EngineInterface, Timer, HookStream, ProcessSpawnChunk, ProcessSpawnResult } from 'claude-code'
import { lines, atLeast, pick, lacking, unrecorded, invokes, retryDelay, lifecycle, tokensOf, due, owed, pointing, quiet, framesEntry, obsoleteSeatRefusal, nextSeat, asksSeat, seatCall, seatSchema, resendId, entryRefusal, checkpointCall, FRAMES_TOOL, CHECKPOINT_ENTRY, CHECKPOINT_TOOL, refusalTurn, bypassTurn, bypassSay, BYPASS_WHY, classicHold, unansweredFrames, framesCalls, stampFramesResult, capBulletin, moduleLine, sectionRevision, READ_KEPT, installs, behind, packsDiff, staleTurn, POINTER, CHECKPOINT, SEAT_SECTION, BULLETIN_SECTION, SEAT_TOOLS, TIMER_TOOLS, timerCall, timerSchema, TIMER_ENTRY } from './frames'
import type { Install, Line, SeatCall } from './frames'
import * as surface from './surface'
import { drawsNothing } from './silent'
import { ARRIVES_MS, MARKER, isWake, isWakeRow } from './wake'
import type { CommandReceipt } from './types'

// The plugin's hooks module (#3872): it holds a connected Claude session's steering stream, wakes
// the session with a fixed pointer, and hands the frames to the model only as the `frames` tool's
// result. The stream is held as polls on the agent's frames route (#7838), which hands the module
// hold.py's frame lines and records the frames itself; where the agent is older than that route, or
// the workspace names no agent, hold.py's `--wake plugin` child holds it as before. Every other wire
// action is the Python client's; this module owns timing and delivery. It is an enhancement: with
// it absent, connect finds no fresh holder claim and the session keeps the model-run recipe.

const BUSY = { plugin: '2mw2lt', key: 'busy' } as const
const PENDING = { plugin: '2mw2lt', key: 'pending' } as const
const INFORM = { plugin: '2mw2lt', key: 'inform' } as const
const READ = { plugin: '2mw2lt', key: 'read' } as const
const POINTED = { plugin: '2mw2lt', key: 'pointed' } as const
const APPENDED = { plugin: '2mw2lt', key: 'appended' } as const
const WARNED = { plugin: '2mw2lt', key: 'warned' } as const
const POINT = { plugin: '2mw2lt', key: 'point' } as const
const SESSION = { plugin: '2mw2lt', key: 'session' } as const
const SEAT = { plugin: '2mw2lt', key: 'seat' } as const
const BULLETIN = { plugin: '2mw2lt', key: 'bulletin' } as const
const BULLETINS = { plugin: '2mw2lt', key: 'bulletins' } as const
const UNSETTLED = { plugin: '2mw2lt', key: 'unsettled' } as const
const TURN = { plugin: '2mw2lt', key: 'turn' } as const
const WORKSPACE = { plugin: '2mw2lt', key: 'workspace' } as const

const TOOL = 'mcp__2mw2lt__frames'
const CHECKPOINT_CALL = 'mcp__2mw2lt__checkpoint'
// A plugin tool is claimed by the exact name the harness calls (#9751): one registration per
// tool, its matcher the whole string — the form the engine's own fallback message for an
// unclaimed call prescribes. A seated session's `relay` call reached no hook, and which of the
// issue's candidates did it — the matcher's form, or no handler registered in that process — is
// unproven without a seated reproduction; this is the form the engine itself names, whatever did.
const PLUGIN_TOOL = (name: string) => `mcp__2mw2lt__${name}` as const
const REFRESH_MS = 60_000
const REPOINT_MS = 1500
const STDERR_TAIL = 2000
// How many frames calls a receipt that did not arrive is sent again on before it is let go: the
// daemon keeps an unread frame and wakes the session for it, so a lost one is never silent.
const RECEIPT_TRIES = 3
// A hang guard for what the frames call keeps of its own — the pending cleanup — and for a session
// append. A client the call runs has the wait its chain of reads gives it (CLIENT_MS, PATH_MS), not
// this one.
const FRAMES_WAIT_MS = 30_000
// What the frames stream's clients are given, on a host where every local read is slow but answers
// (#13123): each read may wait LOCAL_READ_SECONDS, so a wait shorter than a client's chain cuts a
// healthy one, and the engine's own default of 30 s cut every client since. Sized from the chains
// steering/test/client_read_chains_test.py counts from the clients themselves, and holds these to.
// One workspace lookup: the file walk, then git where the files do not answer.
const LOOKUP_MS = 60_000
// A write with its resends: the resend budget, then the door read again at the last attempt and that
// attempt's own wait.
const WRITE_MS = 160_000
// The walk that names a Claude session, its process's forebears one read each: seventeen `ps` of a
// second where libproc does not answer them, as on Linux — native reads where it does.
const ANCESTRY_MS = 17_000
// hold.py --frame-path, --session-of and --claim-path: one lookup, and no write but the one word
// --frame-path and --took-through add of where the reader took the recording (#13367).
const PATH_MS = LOOKUP_MS
// ack.py, hold.py --read-say and lease.py: three lookups at most, the walk for lease.py, then the write.
const CLIENT_MS = 3 * LOOKUP_MS + ANCESTRY_MS + WRITE_MS
export const WAITS = { LOOKUP_MS, WRITE_MS, ANCESTRY_MS, PATH_MS, CLIENT_MS } as const

// A restricted ordinary launch publishes no acceptance until the agent has validated its
// effective-session evidence. Every model-visible ingress waits on that one marker, bounded by the
// same absolute deadline the agent used; a refusal never falls back to another delivery path.
async function proofRefusal($: EngineInterface): Promise<string | undefined> {
  const dir = await $.env.get('STEERING_MODEL_PROOF')
  if (!dir) return undefined
  const launch = await $.env.get('STEERING_MODEL_PROOF_LAUNCH')
  const deadline = Number(await $.env.get('STEERING_MODEL_PROOF_DEADLINE'))
  if (!launch || !Number.isFinite(deadline)) return 'the restricted launch has no valid model proof identity or deadline'
  while (true) {
    let raw: string | undefined
    try { raw = String(await $.fs.read(`${dir}/accepted.json`)) } catch { /* not accepted yet */ }
    if (raw !== undefined) {
      let held: unknown
      try { held = JSON.parse(raw) } catch { return 'the model proof acceptance is malformed' }
      const accepted = held as { launch?: unknown; model?: unknown }
      if (accepted.launch !== launch || typeof accepted.model !== 'string' || !accepted.model) return 'the model proof acceptance belongs to another launch or names no model'
      return undefined
    }
    const now = await $.clock.now()
    if (now >= deadline) return "the effective-session-model proof was not accepted before the launch's deadline"
    await $.clock.sleep(Math.min(25, deadline - now))
  }
}

// The compose call is evidence, not a turn. Its hook writes only while this launch-scoped call is
// in flight, before any restored hold or desk act can reach the spending wrappers above. The event
// a hook passes on may not change the model, and must carry a promptModel (2.1.328), so a compose
// with no model of its own cannot travel the chain: the engine's own effective-model report names
// the model here, and the composition is pinned to it.
let modelProofCompose: { dir: string; launch: string } | undefined
async function publishModelProof($: EngineInterface): Promise<void> {
  const dir = await $.env.get('STEERING_MODEL_PROOF')
  if (!dir) return
  const launch = await $.env.get('STEERING_MODEL_PROOF_LAUNCH')
  if (!launch) {
    debug($, '2mw2lt: model proof compose has no launch identity')
    return
  }
  let model: string | undefined
  try {
    const { context } = await $.session.usage({ breakdown: 'summary' })
    model = context.breakdown?.model
  } catch (err) {
    debug($, `2mw2lt: model proof compose could not read the engine's model report: ${String(err)}`)
  }
  modelProofCompose = { dir, launch }
  try {
    await $.prompt.compose(typeof model === 'string' && model
      ? { model, promptModel: model, surfaces: ['terminal'], tools: [], outputStyle: null, traits: [] }
      : {})                                   // an engine that names the model itself composes with it
  } catch (err) {
    debug($, `2mw2lt: model proof compose failed: ${String(err)}`)
  } finally { modelProofCompose = undefined }
}

// Always this plugin version's own clients, never the launcher: it resolves the recorded install,
// which may be an older hold.py that refuses `--wake plugin`.
function script($: EngineInterface, name: string): string {
  return `${$.plugin.root}/steering/enroll/${name}`
}

// Every row the module writes goes through here, and its text is one of the fixed texts in
// frames.ts, a desk prompt's words under the from: line naming who said them, or the note of a
// stop or a command from the desk under that line: a frame's own text reaches the model only as the `frames`
// tool's result. Its row is shown here, with the desk's act that landed it, since the module's hook
// passes its own appends by. A refused append (a plugin above, or a run no plugin may shape) is
// logged, the hold goes on, and the refusal is returned.
async function append($: EngineInterface, text: string, act?: string): Promise<string | undefined> {
  const timeout = $.clock.sleep(FRAMES_WAIT_MS).then(() => 'the session append timed out')
  const result = await Promise.race([appendToSession($, text, act), timeout])
  if (result === 'the session append timed out') debug($, `2mw2lt: ${result}`)
  return result
}

async function appendToSession($: EngineInterface, text: string, act?: string): Promise<string | undefined> {
  if (fenced) {
    debug($, `2mw2lt: withheld an append: ${FENCED}`)
    return FENCED
  }
  const refused = await proofRefusal($)
  if (refused) {
    debug($, `2mw2lt: model proof withheld an append: ${refused}`)
    return refused
  }
  debug($, `2mw2lt: appends "${text}"`)
  try {
    const stored = await $.session.append({ message: { type: 'user', content: [{ type: 'text', text }] } })
    const payload = stored.uuid === undefined ? undefined : surface.eventOf(surface.OWN_NOTE, stored, act)
    if (payload) show($, payload)
    return undefined
  } catch (err) {
    debug($, `2mw2lt: the append was refused: ${String(err)}`)
    return String(err)
  }
}

const versionOf = (manifest: string) => {
  try {
    const doc = JSON.parse(manifest) as { version?: unknown }
    return typeof doc.version === 'string' ? doc.version : ''
  } catch { return '' }
}
async function moduleVersion($: EngineInterface): Promise<string> {
  try { return versionOf(String(await $.fs.read(`${$.plugin.root}/.claude-plugin/plugin.json`))) } catch { return '' }
}

// Every child runs as this session: a process resumed from inside another session's environment
// inherits that session's CLAUDE_CODE_SESSION_ID, which the engine replaces for the Bash tool and
// not for a module's children (#7069).
const own = (ps: string) => ({ CLAUDE_CODE_SESSION_ID: ps })

// The interpreter the agent exports to this session, then python3 when it exports none (#10540):
// an inherited variable survives the login shell whose path_helper puts a system python3 first,
// which a PATH prepend does not. A variable naming nothing executable is treated as absent — the
// read every other resolution of the variable gives it — or a dead path would spawn-fail every
// python child it should have let fall back.
async function py($: EngineInterface): Promise<string> {
  const v = await $.env.get('STEERING_PYTHON')
  if (!v) return 'python3'
  const r = await $.process.run(['test', '-x', v], { cwd: (await here($)).cwd }).catch(() => undefined)
  return r?.exitCode === 0 ? v : 'python3'
}

// A steering client the frames stream runs is given its chain of reads as `timeoutMs`: the engine
// rejects a run still going at its timeout, 30 s when none is given, and each of a client's reads may
// wait that long on a loaded host (#13123). Anything else keeps the engine's default.
async function runOwn($: EngineInterface, argv: string[], stdin?: string, timeoutMs?: number) {
  const at = await here($)
  return $.process.run(argv, { cwd: at.cwd, env: { ...own(await $.session.id()), ...at.env },
    ...(stdin !== undefined ? { stdin } : {}), ...(timeoutMs !== undefined ? { timeoutMs } : {}) })
}

async function writeProofAtomic($: EngineInterface, path: string, raw: string): Promise<void> {
  const r = await runOwn($, [await py($), `${$.plugin.root}/steering/atomic_file.py`, path], raw)
  if (r.exitCode !== 0) throw new Error(`atomic model proof publication failed: ${r.stderr}`)
}

// hold.py names where a provider session's claim lives; the path is asked once per id, so the
// release at `session.end` spends none of its 1.5 s on a child.
async function claimPath($: EngineInterface, id: string): Promise<string> {
  if (claimed?.id === id) return claimed.path
  const r = await runOwn($, [await py($), script($, 'hold.py'), '--claim-path', id], undefined, PATH_MS)
  const path = r.exitCode === 0 ? r.stdout.trim() : ''
  if (path) claimed = { id, path }
  const workspace = workspaceOf()
  if (workspace) await $.state.set(WORKSPACE, workspace)
  return path
}

// `$.fs` has no delete: a released claim is written with `at: 0`, which no reader takes as fresh.
async function claim($: EngineInterface, live: boolean, ps?: string): Promise<boolean> {
  const id = ps ?? await $.session.id()
  const path = await claimPath($, id)
  if (!path) return false
  const at = live ? (await $.clock.now()) / 1000 : 0
  await $.fs.write(path, JSON.stringify({ provider_session: id, module: version, at, ...(hold ? { hold } : {}) }))
  return true
}

// connect.py records when it bound this session (holder.connect_path): the hold starts from that
// record, read after each command and on each refresh, since a command that names connect through a
// variable or an alias never matches `invokes`. A record newer than the last start, else 0.
let connectedAt = 0
async function connected($: EngineInterface): Promise<number> {
  const path = await claimPath($, await $.session.id())
  if (!path) return 0
  let at = 0
  try { at = Number(String(await $.fs.read(path.replace(/\.json$/, '.connect')))) } catch { return 0 }
  return at > connectedAt ? at : 0
}

// Start the hold for a connect, and only then spend its record: a lookup that failed leaves it
// for the next command or refresh.
async function startConnected($: EngineInterface, at: number, yields = false) {
  const session = await sessionOf($)
  if (!session) return
  if (at) connectedAt = Math.max(connectedAt, at)
  await start($, session, yields)
}

// Write the claim and keep it fresh from here on. Nothing where the project is no workspace: no
// path is named, and asking again every minute would only fail again. An install makes it one while
// the session runs, so each command of the session asks again until it is (#15587): a hold started
// with no refresh let its claim go stale, and the session was asked for a second one. Answers
// whether this call is the one that began it.
async function goLive($: EngineInterface): Promise<boolean> {
  if (refresh || !(await claim($, true)) || refresh) return false
  refresh = $.clock.every(REFRESH_MS, () => {
    void claim($, true).then(async () => {
      const at = await connected($)
      if (at) await startConnected($, at)
      // A frame still unread a minute on may be one the model asked for and this plugin never saw.
      if (((await $.state.get(PENDING)).value ?? []).length) await checkBypass($)
    }).catch(() => undefined)
  })
  connectedAt = Math.max(connectedAt, await connected($))   // a record from before this asks for no second
  return true
}

// What the summariser keeps: rebrief.py's line, or the session alone when it gives none.
async function keepLine($: EngineInterface, session: string): Promise<string> {
  const r = await runOwn($, [await py($), script($, 'rebrief.py'), '--keep', session]).catch(() => undefined)
  return (r?.exitCode === 0 && r.stdout.trim()) || `Keep verbatim: steering session ${session}.`
}

// PENDING and POINTED are read and then written by the hold loop and by the `frames` tool, each
// across awaits; every such change runs in turn through this one chain. The engine answers a
// dispatch's $.state.get from what it held at that dispatch's first read, renewed only by that
// dispatch's own writes, so each section first renews it: a set whose ifVersion cannot match writes
// nothing and renews it, as update() reads again after losing a race. Without it a frames call
// wrote back a pending list without the frame the hold loop had added meanwhile (#7516).
let chain: Promise<unknown> = Promise.resolve()
function locked<T>($: EngineInterface, work: () => Promise<T>): Promise<T> {
  const section = async () => {
    await $.state.set(PENDING, [], { ifVersion: Number.MAX_SAFE_INTEGER })
    return work()
  }
  const run = chain.then(section, section)
  chain = run.catch(() => undefined)
  return run
}

// Called with the chain held. A pointer the session will not take as a prompt is appended
// instead, so the frame still reaches the model at its next request, and the turn that request
// belongs to is owed a pointer again if it ends unread.
async function point($: EngineInterface) {
  if (bypassed) return                          // the frames tool cannot be answered: a pointer only fails again
  const { value: pointed = false } = await $.state.get(POINTED)
  if (pointed) return
  const { value: pending = [] } = await $.state.get(PENDING)
  const { value: inform = [] } = await $.state.get(INFORM)
  debug($, `2mw2lt: pointer covers ${inform.filter(id => pending.includes(id)).length} inform`)
  await $.state.set(POINTED, true)
  const appended = () => locked($, async () => {
    if ((await $.state.get(POINTED)).value) await $.state.set(APPENDED, true)
  })
  if (await quietly($)) return
  await $.state.set(APPENDED, await tell($, POINTER, appended))
}

// Whether a wake may start a turn without asking the engine, which refuses a prompt after the
// person's Stop but not a wake. True once the engine has taken a prompt, theirs or this module's;
// false after any aborted turn, and in a session just started, resumed or reloaded, which cannot know.
let mayWake = false

// The wake sent and not yet arrived, if any.
let sent: { timer: Timer } | undefined

// Called with the chain held. The pointer sent as a wake that draws no row, on an idle session that
// may be woken; whether it was. One that is refused or does not arrive is submitted as a prompt.
async function quietly($: EngineInterface): Promise<boolean> {
  if ((await $.state.get(BUSY)).value) return false       // appended to the running turn, which draws no prompt
  const why = fenced ? FENCED : !mayWake ? 'no prompt has been taken since the session started or was stopped' : await proofRefusal($)
  if (why) {
    debug($, `2mw2lt: no quiet wake: ${why}`)
    return false
  }
  const wake = { timer: $.clock.after(ARRIVES_MS, () => { void loudly($, wake, 'it did not arrive') }) }
  sent = wake
  void $.tool.call({ tool: 'Read', file_path: `${$.plugin.root}/${MARKER}` })
    .then(r => { if (r.deny !== undefined || r.isError) return loudly($, wake, 'its read was refused') })
    .catch(err => loudly($, wake, String(err)))
  return true
}

// A wake that will not start the turn: its pointer goes as a prompt, unless it was answered meanwhile
// or a turn is running, whose end offers it again.
async function loudly($: EngineInterface, wake: { timer: Timer }, why: string): Promise<void> {
  if (sent !== wake) return
  arrived()
  debug($, `2mw2lt: a quiet wake gave way to a prompt: ${why}`)
  await locked($, async () => {
    if (sent || !(await $.state.get(POINTED)).value) return
    if ((await $.state.get(BUSY)).value) return $.state.set(APPENDED, true).then(() => undefined)
    await $.state.set(APPENDED, await tell($, POINTER, () => locked($, async () => {
      if ((await $.state.get(POINTED)).value) await $.state.set(APPENDED, true)
    })))
  }).catch(err => debug($, `2mw2lt: the pointer could not be submitted: ${String(err)}`))
}

function arrived() {
  sent?.timer.cancel()
  sent = undefined
}

// This module's own wake as it reaches the session, judged again: a move, a Stop or an answer may
// have come since the read. Why it is dropped, or nothing where it goes on. One that comes after its
// pointer went as a prompt goes on too: the engine draws a row for a wake that is dropped, and none for
// the turn this one starts.
async function wakeRefusal($: EngineInterface, turnId: string | undefined): Promise<string | undefined> {
  const wake = sent
  if (fenced || !mayWake) {
    if (wake) void loudly($, wake, 'the session may no longer be woken')
    return fenced ? FENCED : 'the session was stopped'
  }
  arrived()
  // In a running turn the row costs nothing, and that turn's end offers the pointer again if it went unread.
  if (wake && turnId !== undefined) await $.state.set(APPENDED, true)
  return undefined
}

// A pointer appended into a running turn is read only if that turn makes another request, and a
// turn about to end does not: the row stays unread, POINTED stays set, and no pointer is ever sent
// again. So a turn that ended with its pointer unanswered gets one as a prompt of its own,
// once the session is idle.
async function repoint($: EngineInterface) {
  await locked($, async () => {
    const appended = (await $.state.get(APPENDED)).value
    const pointed = (await $.state.get(POINTED)).value
    if (!appended && !pointed) return
    if ((await $.state.get(BUSY)).value) return            // the next turn's end asks again
    await unpoint($)
    // Nothing is owed a pointer once the module no longer holds the stream.
    if ((await $.state.get(SESSION)).value && (await pointingNow($, (await $.state.get(PENDING)).value ?? [])).length) await point($)
  })
}

// Called with the chain held, so returned frames cannot overwrite a newly arrived inform.
async function pointingNow($: EngineInterface, pending: readonly string[]): Promise<string[]> {
  const { value: inform = [] } = await $.state.get(INFORM)
  const held = inform.filter(id => pending.includes(id))
  if (held.length !== inform.length) await $.state.set(INFORM, held)
  $.ui.status(quiet(held.length))
  return pointing(pending, held)
}

// The pointer is no longer outstanding: the model read the frames, or the session starts over.
async function unpoint($: EngineInterface) {
  await $.state.set(POINTED, false)
  await $.state.set(APPENDED, false)
}

// A frame arriving while a client call is outstanding was added to PENDING while its prior pointer
// still stood. A refusal keeps the original batch untouched, but re-points that genuinely new row.
async function refuseFrames($: EngineInterface, pending: readonly string[]) {
  await locked($, async () => {
    await unpoint($)
    const { value: now = [] } = await $.state.get(PENDING)
    if ((await pointingNow($, now)).some(id => !pending.includes(id))) await point($)
  })
}

// A returned seat notice identifies one generation. When that exact generation has gone stale,
// remembering its id as read prevents its replay from blocking the ordinary frames beside it.
async function retireStaleSeatFrame($: EngineInterface, seatFrameId: string) {
  await locked($, async () => {
    const { value: now = [] } = await $.state.get(PENDING)
    const left = now.filter(id => id !== seatFrameId)
    await $.state.set(PENDING, left)
    const { value: read = [] } = await $.state.get(READ)
    if (!read.includes(seatFrameId)) await $.state.set(READ, [...read, seatFrameId].slice(-READ_KEPT))
    await unpoint($)
    if ((await pointingNow($, left)).length) await point($)
  })
}

// A fixed text the model must read: a turn of its own on an idle session, a row in the running
// turn on a busy one. A prompt the session will not take is appended instead, to be read at its
// next request, and `appended` runs. Whether it went into a running turn.
async function tell($: EngineInterface, text: string, appended?: () => Promise<void>): Promise<boolean> {
  const { value: busy = false } = await $.state.get(BUSY)
  if (busy) {
    await append($, text)
    return true
  }
  // Never awaited: a hook the turn waits on hangs awaiting its own submit.
  void submit($, text)
    .then(l => 'landed' in l && l.landed === 'new-turn' ? undefined : appended?.())
    .catch(() => undefined)
  return false
}

// Words submitted as a turn of their own, and where they landed. The engine refuses by rejecting, or
// by resolving `drop`, as every submit does after the person's Esc until they type again (#7827):
// the words are then appended, to be read at the session's next request, and why is said. A desk
// prompt's words (its act) are submitted as the user's, so the model reads them from their from:
// line rather than under the engine's frame of a plugin's message (spike A); the terminal still
// labels the turn the plugin's. The submitted row is shown by the module's hook as it is stored,
// before the submit resolves, under the act its words were submitted with.
async function submit($: EngineInterface, text: string, act?: string): Promise<surface.Landing> {
  if (fenced) {
    debug($, `2mw2lt: withheld a prompt: ${FENCED}`)
    return { refused: FENCED }
  }
  const refused = await proofRefusal($)
  if (refused) {
    debug($, `2mw2lt: model proof withheld a prompt: ${refused}`)
    return { refused }
  }
  let why: string
  const waiting = act === undefined ? undefined : { text, act }
  if (waiting) submitted.push(waiting)
  try {
    const r = await $.prompt.submit(act === undefined ? { text } : { text, asUser: true })
    if (!(r && 'drop' in r)) { mayWake = true; return { landed: 'new-turn' } }
    why = String(r.drop)
  } catch (err) {
    why = String(err)
  } finally {
    // Its row is stored before the submit settles, so words still waiting now were never stored.
    if (waiting && submitted.includes(waiting)) submitted.splice(submitted.indexOf(waiting), 1)
  }
  debug($, `2mw2lt: the prompt was refused: ${why}`)
  const failed = await append($, text, act)
  return failed === undefined ? { landed: 'queued', why } : { refused: `the session took it neither as a prompt (${why}) nor as a row (${failed})` }
}

// The desk prompts submitted and not yet stored, oldest first: a submit names no row, so the row the
// hook sees stored with the same words is the one their act landed.
const submitted: { text: string; act: string }[] = []

// The act that submitted text, taken from those waiting.
function actOf(text: string): string | undefined {
  const at = submitted.findIndex(s => s.text === text)
  return at < 0 ? undefined : submitted.splice(at, 1)[0]!.act
}

// A desk prompt (#4823 unit 2.2), landed as the module's own pointer is — submitted on an idle
// session, appended to a running turn — and its landing reported to the agent, whose receipt
// settles the act. A prompt the agent could not hand over whole is refused, never guessed at.
async function land($: EngineInterface, session: string, body: unknown) {
  const p = surface.prompted(body)
  let landing: surface.Landing
  if ('refused' in p) landing = { refused: p.refused }
  else if ((await $.state.get(BUSY)).value) {
    const failed = await append($, p.text, p.id)
    landing = failed === undefined ? { landed: 'running-turn' } : { refused: `the running turn did not take it as a row (${failed})` }
  } else landing = await submit($, p.text, p.id)
  if (!p.id) {
    debug($, `2mw2lt: the agent's prompt was not taken, and names no id to say so under: ${'refused' in landing ? landing.refused : ''}`)
    return
  }
  await report($, 'landed', session, p.id, landing)
}

// What the module did with one of the agent's commands, told to the agent's route for its kind,
// whose receipt settles the desk's act.
async function report($: EngineInterface, route: string, session: string, id: string, outcome: object) {
  try {
    const at = agent
    if (!at) throw new Error('no agent to report to')
    const r = await $.http.fetch(`http://127.0.0.1:${at.port}/steering/surface/${route}`,
      { method: 'POST', headers: agentHeaders(at), body: JSON.stringify({ session, producer: await $.session.id(), id, ...outcome }) })
    if (!r.ok) throw new Error(`the agent answered ${r.status}: ${r.text.slice(0, 200)}`)
    return true
  } catch (err) {
    debug($, `2mw2lt: the desk's act ${id} was not reported ${route}: ${String(err)}`)
    return false
  }
}

// Unlike live-view batches, command receipts survive a failed send and a module reload.
const COMMAND_RECEIPTS = { plugin: '2mw2lt', key: 'commandReceipts' } as const
let commandSending: Promise<void> | undefined
let commandRetry: Timer | undefined

async function reportCommand($: EngineInterface, session: string, id: string, outcome: surface.Ran) {
  await locked($, async () => {
    const { value: pending = [] } = await $.state.get(COMMAND_RECEIPTS)
    await $.state.set(COMMAND_RECEIPTS, [...pending, { session, id, outcome }])
  })
  await sendCommandReceipts($)
}

function sendCommandReceipts($: EngineInterface): Promise<void> {
  if (commandSending) return commandSending
  commandSending = (async () => {
    const failed = new Set<string>()
    while (true) {
      const receipt: CommandReceipt | undefined = await locked($, async () =>
        (await $.state.get(COMMAND_RECEIPTS)).value?.find(r => !failed.has(r.id)))
      if (!receipt) return
      const workspace = workspaceOf()
      if (!agent && workspace) agent = await agentOf($, workspace)
      if (!await report($, 'ran', receipt.session, receipt.id, receipt.outcome)) {
        failed.add(receipt.id)
        continue
      }
      await locked($, async () => {
        const { value: pending = [] } = await $.state.get(COMMAND_RECEIPTS)
        const at = pending.findIndex(r => r.id === receipt.id)
        await $.state.set(COMMAND_RECEIPTS, [...pending.slice(0, at), ...pending.slice(at + 1)])
      })
    }
  })().finally(async () => {
    commandSending = undefined
    const pending = await locked($, async () => (await $.state.get(COMMAND_RECEIPTS)).value?.length)
    if (pending && !commandRetry) commandRetry = $.clock.after(RETRY_CAP_MS, () => {
      commandRetry = undefined
      void sendCommandReceipts($)
    })
  })
  return commandSending
}

// The agent is told the turn the session runs, by the engine's own id, at each start and end and as
// a poll begins: it is what a reading reports as turn_id, and an interrupt pressed against it carries
// it, which this module checks before it aborts anything (#10725). A tell that is lost leaves the
// agent an id that no longer matches, so a stop is refused rather than applied to another turn.
//
// Each tell reads the turn as it stands when it is sent, and carries an order that only grows, so a
// slow end's tell that arrives after the next turn's start is dropped by the agent, never kept.
let turnSaid = 0
// How many turn starts and ends this module has shown: a watch-opening snapshot read across one is
// stale (#10725).
let turnsShown = 0
async function tellTurn($: EngineInterface) {
  const at = agent
  if (!at || !watched) return
  turnSaid = Math.max(turnSaid + 1, Date.now() * 1000)
  const seq = turnSaid
  const { value: turn = '' } = await $.state.get(TURN)
  try {
    const r = await $.http.fetch(`http://127.0.0.1:${at.port}/steering/surface/turn`,
      { method: 'POST', headers: agentHeaders(at), body: JSON.stringify({ session: watched, producer: await $.session.id(), turn, seq }) })
    if (!r.ok) throw new Error(`the agent answered ${r.status}: ${r.text.slice(0, 200)}`)
  } catch (err) {
    debug($, `2mw2lt: the agent was not told the turn: ${String(err)}`)
  }
}

// The turn a desk interrupt is stopping: the background tasks its abort left running, gathered as
// their calls return, and its end, by which every call of it has.
let stopping: { turn: string; moved: string[]; ended: () => void } | undefined
// How long an interrupt waits for the aborted turn's end: measured at about 100 ms (#4823).
const STOP_WAIT_MS = 3000

// A desk interrupt (#4823 unit 2.3, design §6.1), reported to the agent, whose receipt settles the act.
async function interrupt($: EngineInterface, session: string, body: unknown) {
  const p = surface.interrupting(body)
  const { value: turn = '' } = await $.state.get(TURN)
  // A stop pressed against a turn stops that turn alone: checked here, where the abort is (#10725).
  const pressed = 'refused' in p ? '' : p.turn
  const outcome: surface.Stopping = 'refused' in p ? { refused: p.refused }
    : pressed && pressed !== turn ? { refused: 'superseded: the turn the stop was pressed against has ended', superseded: 'turn' }
    : !turn ? { refused: 'no turn of the session is running' }
    : stopping ? { refused: 'another interrupt is stopping the turn' }
    : await stopTurn($, turn, p.from)
  if (!p.id) {
    debug($, `2mw2lt: the agent's interrupt was not taken, and names no id to say so under: ${'refused' in outcome ? outcome.refused : ''}`)
    return
  }
  await report($, 'stopped', session, p.id, outcome)
}

// The running turn aborted; each command the abort moved to the background ended, as the person's
// Esc ends it and the abort does not; and the model told, since an abort leaves it no marker. A
// command the model ran in the background on purpose goes on, as it does past Esc.
async function stopTurn($: EngineInterface, turn: string, from: string): Promise<surface.Stopping> {
  const s = { turn, moved: [] as string[], ended: () => {} }
  let over = false
  const ended = new Promise<void>(resolve => { s.ended = () => { over = true; resolve() } })
  stopping = s
  try {
    await $.turn.abort({ turnId: turn })
    await Promise.race([ended, $.clock.sleep(STOP_WAIT_MS)])
  } catch (err) {
    return { refused: `the engine did not abort the turn: ${String(err)}` }
  } finally {
    if (stopping === s) stopping = undefined
  }
  const stopped: string[] = []
  const unstopped: string[] = []
  // A call still returning past the wait is not seen, so what it moved is not known to be ended.
  const unseen = !over
  for (const id of s.moved) {
    const why = await $.tool.call({ tool: 'TaskStop', task_id: id })
      .then(r => r.deny ?? (r.isError ? r.text ?? 'it failed' : undefined), err => String(err))
    if (why === undefined) stopped.push(id)
    else unstopped.push(`${id}: ${why}`)
  }
  const failed = await append($, surface.interruptNote(from, stopped.length, unstopped.length, unseen))
  return { interrupted: true, stopped, unstopped, unseen, told: failed === undefined }
}

// The desk's commands running (#8432), oldest first. Each holds its note until the engine dispatches
// its command, which this module's prompt.submit hook sees under its own origin: a note appended
// before the run is read by a busy session's running turn instead (U0, finding 3).
type Running = { act: string; session: string; name: string; note: string; fired: boolean }
const runs: Running[] = []
// The acts whose command was dispatched and whose echo row is not stored yet, oldest first.
const echoing: { act: string; session: string; name: string }[] = []
const ECHOING_KEPT = 8
// The act whose turn's rows are stored now: from its command's echo row to that turn's end.
let stamping: { act: string; session: string } | undefined
// Each command's class, as the agent was last told.
let classes = new Map<string, surface.Class>()

// A desk command (#8432), run through the engine's own command route and reported to the agent,
// whose receipt settles the act. A busy session queues the run until its turn ends, so that is
// reported at once. A prompt command resolves at dispatch, before its turn; a local one when it has
// run, with what it resolved to (U0, finding 1).
async function runCommand($: EngineInterface, session: string, body: unknown) {
  const r = surface.running(body)
  if ('refused' in r) {
    if (r.id) await reportCommand($, session, r.id, { refused: r.refused })
    else debug($, `2mw2lt: the agent's command was not taken, and names no id to say so under: ${r.refused}`)
    return
  }
  const refused = fenced ? FENCED : await proofRefusal($)
  if (refused) {
    await reportCommand($, session, r.id, { refused })
    return
  }
  const run: Running = { act: r.id, session, name: r.name, note: surface.commandNote(r.from, r.name, r.args), fired: false }
  runs.push(run)
  const busy = (await $.state.get(BUSY)).value === true
  if (busy) await reportCommand($, session, r.id, { landed: 'queued', why: 'the session is running a turn; the command runs when it ends' })
  let ran: surface.Ran
  try {
    const out = await $.command.run({ command: r.name, args: r.args })
    if (run.fired || classes.get(r.name) === 'prompt') ran = { landed: 'new-turn' }
    else {
      const result = surface.ranResult(out)
      ran = { landed: 'ran', ...(result === undefined ? {} : { result }) }
    }
  } catch (err) {
    ran = { refused: `the engine refused /${r.name}: ${String(err)}` }
  } finally {
    runs.splice(runs.indexOf(run), 1)       // a note its dispatch did not append is never read
  }
  await reportCommand($, session, r.id, ran)
}

// The live view's channel to this machine's agent (#4823, design §6.1): `$.http.fetch` alone, one
// ordered send queue out. While nobody watches, nothing is made or
// sent; rows leave whole, and the agent redacts them.
const SURFACE_SEQ = { plugin: '2mw2lt', key: 'surfaceSeq' } as const
const BATCH_MS = 5
const RETRY_MS = 250
const RETRY_CAP_MS = 5000
// A poll the agent refuses as a bearer no launch holds, this many times in a row, is retried once a
// minute instead: an ended launch's bearer never returns, and a restarting agent re-binds the
// bearers it adopts only after its start work, which can outlast any short bound.
const UNBOUND_LIMIT = 8
const UNBOUND_SLOW_MS = 60_000
const outbox = new surface.Outbox()
// A burst of thinking sent per chunk fell behind (spike A): a step's text and thinking leave at most
// this often, and at the step's end.
const STREAM_MS = 50
const streaming = new surface.Streaming()
let watching = false
// Whether a turn runs, as the turn hooks last said, before their awaits: a watch beginning reads it
// without one, so a turn starting meanwhile is not told over. Unknown until one says, after a reload.
let busyNow: boolean | undefined
let watched = ''                     // the session the channel follows: what its events are sent as
let sending: Promise<void> = Promise.resolve()
let agent: { port: string; key: string; workspace: string; bearer?: string; pid?: string } | undefined

// The harness process this module runs in, read once as the parent of a child it runs: the module
// spawns its children directly, as hold.py's plugin_pid relies on too. The hold names it, so the agent
// resolves this process's own registry row rather than another process's on the same conversation
// (#13468). '' when it cannot be read, so the hold names none, and it is read again for the next.
let ownPid: string | undefined
async function harnessPid($: EngineInterface): Promise<string> {
  if (ownPid) return ownPid
  const r = await runOwn($, [await py($), script($, 'hold.py'), '--harness-pid'], undefined, PATH_MS).catch(() => undefined)
  const said = r && r.exitCode === 0 ? String(r.stdout).trim() : ''
  if (/^[1-9][0-9]*$/.test(said)) ownPid = said
  return ownPid ?? ''
}
let following = 0
let surfaceSaid = ''
// The command list the agent was last told, as sent: told again when it changes. Owed once a poll
// stands, after a follow or a failed poll, since the agent may be a new one that keeps none.
let listSent = ''
let listOwed = true
let listing = false
let listSaid = ''

// A refusal on the channel is logged once until it changes or the channel recovers.
function surfaceRefused($: EngineInterface, why: string) {
  if (why === surfaceSaid) return
  surfaceSaid = why
  debug($, `2mw2lt: ${why}`)
}

// launchBearer is this launch's bearer as its agent keeps it now, '' for a session that is no launch,
// and null for a launch whose bearer file cannot be read, which is sent on nothing in its place.
async function launchBearer($: EngineInterface, env: (read: () => Promise<string | undefined>) => Promise<string | undefined>) {
  const file = await env(() => $.env.get('STEERING_LAUNCH_BEARER_FILE'))
  if (!file) return ''
  const held = await $.fs.read(file).then(t => String(t).trim(), () => '')
  if (held) return held
  debug($, `2mw2lt: this launch's bearer file ${file} could not be read`)
  return null
}

// bearerMoved is whether this launch's bearer file now holds another bearer than held.
async function bearerMoved($: EngineInterface, held: string) {
  const now = await launchBearer($, async read => read().catch(() => undefined))
  return !!now && now !== held
}

async function agentOf($: EngineInterface, workspace: string) {
  const record = await $.fs.read(`${workspace}/.env`).then(String, () => '')
  const env = async (read: () => Promise<string | undefined>) => read().catch(() => undefined)
  const home = await env(() => $.env.get('HOME')) ?? ''
  const { port, keyFiles } = surface.agentOf(record, {
    port: await env(() => $.env.get('STEERING_AGENT_PORT')),
    xdg: await env(() => $.env.get('XDG_CONFIG_HOME')),
    home,
  })
  // The port is written after the loopback address, so anything but digits could name another host,
  // and the key would go there.
  if (!/^[0-9]{1,5}$/.test(port)) return undefined
  const config = async () => await env(() => $.env.get('CLAUDE_CONFIG_DIR')) || (home ? `${home}/.claude` : '')
  // A sandboxed launch's cage is denied the agent's key (#10265): its hold rides the launch's
  // bearer, which the agent holds to this session alone, and never the key beside it. The agent
  // keeps it in a file the environment names, never the environment itself (#11546). It is cached with
  // the agent and read again after a refusal (bearerMoved), so a bearer the agent re-minted is the
  // next one sent.
  const bearer = await launchBearer($, env)
  if (bearer === null) return undefined
  if (bearer) return { port, key: '', bearer, workspace, config: await config(), cwd: await $.session.root() }
  for (const file of keyFiles) {
    const key = await $.fs.read(file).then(t => String(t).trim(), () => '')
    // The hold's poll rides this agent too (#7838), so it carries what its frames route asks
    // beyond the key: the harness's configuration directory, under which the agent reads the
    // session's own registry, and the project this session runs in, which a hand-over names.
    if (key) return { port, key, workspace, config: await config(), cwd: await $.session.root(), pid: await harnessPid($) }
  }
  return undefined
}

// A sandboxed launch's cage is denied the agent's key (#10265): its live view rides the launch's
// bearer, which the agent holds to this session alone, and never the key beside it.
const agentHeaders = (a: { key: string; bearer?: string; workspace: string }) =>
  ({ 'content-type': 'application/json',
    ...(a.bearer ? { Authorization: `Bearer ${a.bearer}` } : { 'X-Steering-Agent-Key': a.key }),
    'X-Steering-Workspace': surface.workspaceHeader(a.workspace) })

// The module's debug lines go to the harness's debug log as they always did, and to the agent's own
// log too, keyed by session (#10658): a launched session runs with debug logging off, so they went
// nowhere, and a sandbox's config dir, holding any debug log, goes with its image when the session
// is retired. The agent's is the copy that outlives the session.
function debug($: EngineInterface, text: string) {
  $.ui.log(text, { to: 'debug' })
  forwarding = forwarding.then(() => forward($, text))
}

// One line at a time, in the order the module wrote them: each is its own request, and two sent
// together can be kept the other way about. The chain rests on forward never rejecting: a line the
// agent did not take is dropped inside it, so the next is still sent.
let forwarding: Promise<void> = Promise.resolve()

// Whether a debug line asked for the agent and found none: it asks once a module life, for each
// ask pays the kit a round trip a line, and an agent that starts later is found by the hold and
// the live view, which install it here as they do.
let agentAbsent = false

// forward sends one debug line to the agent's log. It is debug: a line the agent did not take is
// dropped, and the session's work never waits on it. A refused credential is read again on the
// next line, as a restarted agent may hold a new key.
async function forward($: EngineInterface, text: string) {
  try {
    if (!agent) {
      const workspace = workspaceOf()
      if (agentAbsent || !workspace) return
      agent ??= await agentOf($, workspace)
      if (!agent) {
        agentAbsent = true
        return
      }
    }
    const { value: session = '' } = await $.state.get(SESSION)
    const r = await $.http.fetch(`http://127.0.0.1:${agent.port}/steering/module/log`, { method: 'POST', headers: agentHeaders(agent),
      body: JSON.stringify({ session, producer: await $.session.id(), line: moduleLine(text) }) })
    if (r.status === 401) agent = undefined
  } catch { /* dropped: it is debug */ }
}

function show($: EngineInterface, payload: surface.Payload) {
  if (!watching || !outbox.add(watched, payload)) return
  $.clock.after(BATCH_MS, () => { sendBatch($) })
}

// One batch at a time, in order, until the queue is empty. A batch the agent did not take is gone,
// and that session's next batch opens with a gap over it, an earlier gap's range included.
function sendBatch($: EngineInterface) {
  sending = sending.then(async () => {
    for (let batch = outbox.take(); batch.length; batch = outbox.take()) {
      const first = batch[0]!
      try {
        await $.state.set(SURFACE_SEQ, batch[batch.length - 1]!.seq)
        const at = agent
        if (!at) throw new Error('no agent to send to')
        // The producer is this conversation, whose state keeps the seq: another conversation of the
        // session's name numbers afresh, and the door tells the two numberings apart by it.
        const producer = await $.session.id()
        const r = await $.http.fetch(`http://127.0.0.1:${at.port}/steering/surface/events`,
          { method: 'POST', headers: agentHeaders(at), body: JSON.stringify({ session: first.session, producer, events: batch }) })
        if (!r.ok) throw new Error(`the agent answered ${r.status}: ${r.text.slice(0, 200)}`)
      } catch (err) {
        surfaceRefused($, `the live view's events were not taken: ${String(err)}`)
        outbox.failed(batch)
      }
    }
  }).catch(err => { surfaceRefused($, `the live view's send broke: ${String(err)}`) })
}

// Asks the agent whether anyone watches this session, until unfollowed.
async function pollSurface($: EngineInterface, workspace: string, session: string, gen: number) {
  let cursor = ''
  let wait = RETRY_MS
  let unbound = 0
  while (gen === following) {
    let refused = false   // this round's failure is the agent's refusal of the bearer
    try {
      // Restoring the sequence is part of connecting: a transient state read must retry too.
      if (outbox.seq === undefined) {
        const saved = (await $.state.get(SURFACE_SEQ)).value ?? 0
        if (gen !== following) return
        outbox.resume(saved)
      }
      // Resolved into a local and installed only while this poll still stands, so a follower made
      // obsolete while it asked installs nothing over a newer one's agent.
      const resolved = await agentOf($, workspace)
      if (gen !== following) return
      agent ??= resolved
      // An agent not yet started is retried as one that stopped: its key appears when it starts.
      if (!agent) throw new Error(`no key for the agent serving ${workspace}`)
      void sendCommandReceipts($)
      // A new agent, or one that missed a tell, learns the turn as each poll begins.
      void tellTurn($)
      // The producer, as the events name it: the agent advertises this session's rows only while
      // the conversation its hold pins is the one polling.
      const producer = await $.session.id()
      const r = await $.http.fetch(`http://127.0.0.1:${agent.port}/steering/surface/poll?session=${encodeURIComponent(session)}&producer=${encodeURIComponent(producer)}&after=${encodeURIComponent(cursor)}`,
        { headers: agentHeaders(agent) })
      if (gen !== following) return
      if (!r.ok) {
        refused = r.status === 401 && r.text.includes("bearer is no launch's")
        throw new Error(`the agent answered ${r.status}: ${r.text.slice(0, 200)}`)
      }
      unbound = 0
      const answer = JSON.parse(r.text) as { watch?: unknown; cursor?: unknown; commands?: unknown }
      const was = watching
      watching = answer.watch === true
      // A watch beginning has no word of the turn until the next one starts or ends: it is told
      // the turn as it stands.
      // A turn's own start or end shown while the snapshot was read is newer than it, so the snapshot
      // is dropped rather than shown after it: the view keeps the turn that runs, by its name (#10725).
      if (watching && !was) {
        const seen = turnsShown
        const stored = busyNow ?? (await $.state.get(BUSY)).value === true
        const named = (await $.state.get(TURN)).value ?? ''
        if (turnsShown === seen) show($, surface.turnNow(busyNow ?? stored, named))
      }
      if (typeof answer.cursor === 'string') cursor = answer.cursor
      if (listOwed) {
        listOwed = false
        void tellCommands($, session)
      }
      for (const c of Array.isArray(answer.commands) ? answer.commands as surface.Command[] : []) command($, session, c)
      wait = RETRY_MS
      surfaceSaid = ''
    } catch (err) {
      if (gen !== following) return
      unbound = refused ? unbound + 1 : 0
      surfaceRefused($, `the live view's poll failed: ${String(err)}`)
      listOwed = true
      if (watching && outbox.seq !== undefined) outbox.lost(session, outbox.seq)   // rows go unseen until it answers
      watching = false
      agent = undefined                  // read again: a restarted agent may hold a new key
      const pause = unbound >= UNBOUND_LIMIT ? UNBOUND_SLOW_MS : wait
      await new Promise<void>(resolve => { $.clock.after(pause, resolve) })
      wait = Math.min(wait * 2, RETRY_CAP_MS)
    }
  }
}

// The session's slash commands, classed, told the agent when they differ from what it was last told.
// A refusal is said once until it changes, and the next turn's end tries again.
async function tellCommands($: EngineInterface, session: string) {
  if (listing || !session) return
  listing = true
  try {
    const list = surface.classified(await $.command.list())
    classes = new Map(list.map(c => [c.name, c.class]))
    const text = JSON.stringify(list)
    if (text === listSent) return
    const at = agent
    if (!at) throw new Error('no agent to tell')
    const r = await $.http.fetch(`http://127.0.0.1:${at.port}/steering/surface/commands`,
      { method: 'POST', headers: agentHeaders(at), body: JSON.stringify({ session, producer: await $.session.id(), commands: list }) })
    if (!r.ok) throw new Error(`the agent answered ${r.status}: ${r.text.slice(0, 200)}`)
    listSent = text
    listSaid = ''
  } catch (err) {
    listSent = ''
    const why = `the session's commands were not told the agent: ${String(err)}`
    if (why !== listSaid) debug($, `2mw2lt: ${why}`)
    listSaid = why
  } finally {
    listing = false
  }
}

// One of the agent's commands, by its kind. A kind this module does not know is a newer agent's: it
// is ignored, and said.
function command($: EngineInterface, session: string, c: surface.Command) {
  switch (c?.kind) {
    case 'prompt':
      void land($, session, c.body).catch(err => debug($, `2mw2lt: the desk's prompt broke: ${String(err)}`))
      return
    case 'interrupt':
      void interrupt($, session, c.body).catch(err => debug($, `2mw2lt: the desk's interrupt broke: ${String(err)}`))
      return
    case 'command':
      void runCommand($, session, c.body).catch(err => debug($, `2mw2lt: the desk's command broke: ${String(err)}`))
      return
    case 'emit': {
      const payload = surface.emitted(c.body)
      if (typeof payload === 'string') debug($, `2mw2lt: the agent's emit was not taken: ${payload}`)
      else show($, payload)
      return
    }
    default:
      debug($, `2mw2lt: ignored the agent's command of kind ${String(JSON.stringify(c?.kind ?? null)).slice(0, 40)}, which this module does not know`)
  }
}

// Every change of the session's identity goes through here or `unfollow`: the old name's watch says
// nothing about the new one, so nothing is shown until the agent answers for the new name, from an
// empty cursor.
function follow($: EngineInterface, workspace: string, session: string) {
  const gen = ++following
  watching = false
  watched = session
  listSent = ''
  listOwed = true
  void pollSurface($, workspace, session, gen).catch(err => debug($, `2mw2lt: the live view's poll ended: ${String(err)}`))
}

function unfollow() {
  following++
  watching = false
  watched = ''
}

// The session is known by another name from now on, or by none. If its rows were being shown, what
// it makes before the new name is watched goes unseen, so the new name's first batch opens with a gap.
function rename($: EngineInterface, session: string) {
  if (!watched || session === watched) return
  if (!session || !workspaceOf()) { unfollow(); return }
  if (watching && outbox.seq !== undefined) outbox.lost(session, outbox.seq)
  follow($, workspaceOf()!, session)
}

// Every write of the session's name goes through here, so the live view moves with it at once.
async function setSession($: EngineInterface, session: string) {
  await $.state.set(SESSION, session)
  rename($, session)
}

// The live view follows the workspace the claim is in: the common root the agent serves.
const workspaceOf = () => claimed?.path.match(/^(.*)\/\.claude\/steering-holders\/[^/]+$/)?.[1]

// The token count the engine auto-compacts at, read from its own breakdown; the window where it
// has auto-compaction off. A model it does not know gets the engine's default window, and the log
// says so, since nothing here can tell what that model's real limit is.
async function compactionPoint($: EngineInterface): Promise<number | undefined> {
  const { context } = await $.session.usage({ breakdown: 'summary' })
  const b = context.breakdown
  if (!b) return undefined
  if (b.autocompactSource === 'unknown-model' && named !== b.model) {
    named = b.model
    debug($, `2mw2lt: the engine does not know the context window of ${b.model}; the checkpoint prompt follows its assumed auto-compact point of ${b.autoCompactThreshold ?? b.rawMaxTokens} tokens. Set CLAUDE_CODE_AUTO_COMPACT_WINDOW to the model's real window.`)
  }
  const point = b.autoCompactThreshold ?? b.rawMaxTokens
  await $.state.set(POINT, point)
  return point
}

// Once per window, to a connected session, when it is 85% of the way to compaction. The point is
// read afresh at a turn's end, where a setting or the model may have moved it, and from the last
// reading at a step, which is one model request and must not cost a breakdown.
async function checkpointIfDue($: EngineInterface, tokens: number | undefined, fresh: boolean) {
  // A step is one model request: an unconnected or already-warned session leaves before the lock.
  const owed = async () => (await $.state.get(WARNED)).value !== true && !!(await $.state.get(SESSION)).value
  if (!root || tokens === undefined || !(await owed())) return
  await locked($, async () => {
    if (!(await owed())) return
    const point = (fresh ? undefined : (await $.state.get(POINT)).value) ?? await compactionPoint($)
    if (!due(tokens, point)) return
    await $.state.set(WARNED, true)
    await append($, CHECKPOINT)
  })
}

// Whether this session holds the seat, and the rulings it then reads in its system prompt. Only a
// connected session asks: seat_section.py reads on its enrolment. `refresh` lets the text itself
// change; without it a holder keeps the bytes it had, and only taking or losing the seat moves them,
// so such an ask reads only whether it still holds (`--holds`), not the text it would throw away.
// Asks run one after another, so an older answer never lands over a newer one, and an answer that
// arrives after the session disconnected is dropped.
let seatChain: Promise<unknown> = Promise.resolve()
function refreshSeat($: EngineInterface, refresh: boolean): Promise<void> {
  const run = seatChain.then(async () => {
    if (!root || !(await $.state.get(SESSION)).value) return
    // The bulletin reads beside the seat's own run, not after it: the two write independent keys,
    // and a door that is down should cost the chain one retry budget, not two.
    const beside = refresh ? refreshBulletin($) : undefined
    const { value: had = '' } = await $.state.get(SEAT)
    const r = await runOwn($, [await py($), script($, 'seat_section.py'), ...(!refresh && had ? ['--holds'] : []),
      '--provider', 'claude', '--provider-session', await $.session.id()])
    if (r.exitCode !== 0 && r.exitCode !== 1) debug($, `2mw2lt: seat_section.py exited ${r.exitCode}: ${r.stderr.trim()}`)
    if (!(await $.state.get(SESSION)).value) return
    const { value: was = '' } = await $.state.get(SEAT)
    const next = nextSeat(was, r.exitCode, r.stdout, refresh)
    if (next !== was) await $.state.set(SEAT, next)
    if (beside) await beside
  })
  seatChain = run.catch(() => undefined)
  return run
}

async function refreshBulletin($: EngineInterface): Promise<void> {
  // A connected teammate renders no section, so its refresh must not mark one shown either: the
  // mark would keep the changes from every process on this enrolment (plan unit 7b).
  if (teammate) return
  const r = await runOwn($,
    [await py($), script($, 'bulletin.py'), '--provider', 'claude', '--provider-session', await $.session.id(), 'section'])
  if (r.exitCode !== 0 && r.exitCode !== 1) debug($, `2mw2lt: bulletin.py section exited ${r.exitCode}: ${r.stderr.trim()}`)
  // An answer that arrives after the session disconnected is dropped, as the seat's is; and any
  // exit but 0 and 1 keeps the bytes it had — a door that cannot tell, or a child that broke, is
  // never a reason to drop the lines.
  if (!(await $.state.get(SESSION)).value) return
  if (r.exitCode !== 0 && r.exitCode !== 1) return
  const { value: was = '' } = await $.state.get(BULLETIN)
  const next = r.exitCode === 0 ? r.stdout.trim() : ''
  if (next !== was) await $.state.set(BULLETIN, next)
  // The fresh section holds every change older than the head it was rendered at: appending them
  // again would bill the same changes twice over a render that already spent the cache.
  const rendered = r.exitCode === 0 ? sectionRevision(next) : undefined
  if (rendered !== undefined) await dropHeldBulletins($, rendered)
}

// A read over 4 MiB rejects, and the agent keeps every unread frame through the recording's trims,
// so a recording too large for one read is read by ranges (#11061). One that cannot be read answers
// undefined, which leaves its frames pending: unreadable is not empty (#13367). No record at all is
// an empty one: the hold has written none, so every pending frame is one the recording lacks.
// The range leaves room under the cap for its base64, and the count ends the loop whatever the
// engine answers.
const RANGE = 2 * 1024 * 1024
const RANGES = 64
async function readRecording($: EngineInterface, at: string): Promise<string | undefined> {
  if (await $.fs.exists(at).catch(() => true) === false) return ''
  try { return String(await $.fs.read(at)) } catch (whole) {
    try {
      const parts: Uint8Array[] = []
      let size = 0
      while (true) {
        if (parts.length === RANGES) throw new Error(`over ${RANGES} ranges`)
        const part = Uint8Array.fromBase64((await $.fs.read(at, { as: 'bytes', offset: size, length: RANGE })).base64)
        parts.push(part)
        size += part.length
        if (part.length < RANGE) break
      }
      const bytes = new Uint8Array(size)
      parts.reduce((offset, part) => { bytes.set(part, offset); return offset + part.length }, 0)
      return new TextDecoder().decode(bytes)
    } catch (ranged) {
      debug($, `2mw2lt: the frame recording at ${at} was not read: ${String(whole)}; by ranges: ${String(ranged)}`)
      return undefined
    }
  }
}

// The revision each pending bulletin frame was rendered at, read from the recording the frames
// tool reads. A frame the recording no longer holds answers nothing, so its caller keeps it.
async function bulletinRevisions($: EngineInterface): Promise<Map<string, number>> {
  const out = new Map<string, number>()
  const { value: session = '' } = await $.state.get(SESSION)
  if (!root || !session) return out
  const { at } = await framePath($, session)
  if (!at) return out
  const recording = (await readRecording($, at)) ?? ''
  for (const raw of recording.split('\n')) {
    if (!raw.startsWith('data: ')) continue
    let f: { kind?: unknown; id?: unknown; revision?: unknown }
    try { f = JSON.parse(raw.slice(6)) } catch { continue }
    if (f && f.kind === 'bulletin' && typeof f.id === 'string' && typeof f.revision === 'number' && Number.isSafeInteger(f.revision)) {
      out.set(f.id, f.revision)
    }
  }
  return out
}

async function dropHeldBulletins($: EngineInterface, rendered: number) {
  await locked($, async () => {
    const { value: ids = [] } = await $.state.get(BULLETINS)
    if (!ids.length) return
    const revisions = await bulletinRevisions($)
    const left = ids.filter(id => (revisions.get(id) ?? Number.POSITIVE_INFINITY) > rendered)
    if (left.length === ids.length) return
    await $.state.set(BULLETINS, left)
  })
}

function askSeat($: EngineInterface, refresh: boolean): void {
  refreshSeat($, refresh).catch(err => debug($, `2mw2lt: the seat check broke: ${String(err)}`))
}

// The bulletin's changes reach the model as one message appended into the turn that just started
// (plan unit 7b): an idle session is spent nothing, and a working one reads them at its next
// turn. What the recording still holds is read; an id it has lost stays pending, as a waking
// frame's does.
async function tellBulletins($: EngineInterface) {
  if (!root) return
  const { value: ids = [] } = await $.state.get(BULLETINS)
  if (!ids.length) return
  const { value: session = '' } = await $.state.get(SESSION)
  let recording = ''
  if (session) {
    const { at } = await framePath($, session)
    if (at) recording = (await readRecording($, at)) ?? ''
  }
  const { bulletins, found } = pick(recording, ids)
  if (bulletins.length) await append($, capBulletin(bulletins))
  await locked($, async () => {
    const { value: now = [] } = await $.state.get(BULLETINS)
    const left = now.filter(id => !found.includes(id))
    await $.state.set(BULLETINS, left)
    const { value: read = [] } = await $.state.get(READ)
    const added = found.filter(id => !read.includes(id))
    if (added.length) await $.state.set(READ, [...read, ...added].slice(-READ_KEPT))
  })
}

// A kick or a say asks only a holder: it is how the daemon tells one the seat was taken. A session
// that does not hold the seat is seated by a seat frame or promote.py, never by either.
async function askHolder($: EngineInterface) {
  if ((await $.state.get(SEAT)).value) askSeat($, false)
}

// One seat verb, through its Python client. A send whose
// answer was lost goes once more under the id the client printed. A client that did not answer
// with success is the call's error, in its own words. `timeoutMs` is what lease.py's run may take: a
// seat tool's own call and a frames call's foreground proof each give it the chain of its reads.
async function runSeatCall($: EngineInterface, call: SeatCall, timeoutMs?: number): Promise<{ result: string } | { deny: string }> {
  const speaker = ['--provider', 'claude', '--provider-session', await $.session.id()]
  if (call.client === 'card') return answer(await runOwn($, [await py($), script($, 'card.py'), '--lease', ...speaker, ...call.argv]))
  const argv = [await py($), script($, 'lease.py'), ...speaker,
    ...(call.client === 'say' ? ['say'] : call.client === 'reply' ? ['post', '/steering/brain/reply'] : ['post', call.path])]
  return answer(call.client === 'post' ? await runOwn($, argv, call.stdin, timeoutMs) : await resending($, argv, call.stdin, timeoutMs))
}

const answer = (r: { exitCode: number; stdout: string; stderr: string }): { result: string } | { deny: string } => {
  const words = [r.stdout.trim(), r.stderr.trim()].filter(Boolean).join('\n') || `the client exited ${r.exitCode} and said nothing`
  return r.exitCode === 0 ? { result: words } : { deny: words }
}

async function resending($: EngineInterface, argv: string[], stdin?: string, timeoutMs?: number) {
  const r = await runOwn($, argv, stdin, timeoutMs)
  const again = resendId(r.stdout)
  return again ? runOwn($, [...argv, `--retry=${again}`], stdin, timeoutMs) : r
}

// The checkpoint tool's call, through checkpoint.py: the text on stdin as the model gave it, and
// the lessons through a file of their own, since stdin is the text's. `$.fs` has no delete, so the
// file is made and removed by the host's own mktemp and rm.
async function runCheckpoint($: EngineInterface, args: Record<string, unknown>): Promise<{ result: string } | { deny: string }> {
  const call = checkpointCall(args)
  if ('refused' in call) return { deny: `refused: ${call.refused}` }
  const session = await sessionOf($)
  if (!session) return { deny: 'refused: this session is not connected to steering: run /2mw2lt:connect first.' }
  let learned = ''
  if (call.learned !== undefined) {
    const made = await runOwn($, ['mktemp'])
    learned = made.exitCode === 0 ? made.stdout.trim() : ''
    if (!learned) return { deny: `refused: no file could be made for the lessons: mktemp exited ${made.exitCode}: ${made.stderr.trim()}` }
  }
  try {
    if (learned) {
      const why = await $.fs.write(learned, call.learned!).then(() => null, (err: unknown) => String(err))
      if (why !== null) {
        debug($, `2mw2lt: the checkpoint's lessons file could not be written: ${why}`)
        return { deny: 'refused: the lessons could not be written to a file for checkpoint.py; nothing was sent.' }
      }
    }
    return answer(await resending($, [await py($), script($, 'checkpoint.py'), session, call.boundary,
      ...(learned ? ['--learned-file', learned] : []), ...(call.mirror !== undefined ? ['--mirror', call.mirror] : []),
      ...(call.card !== undefined ? ['--card', call.card] : [])], call.text))
  } finally {
    if (learned) await runOwn($, ['rm', '-f', learned]).catch(() => undefined)
  }
}

// The command that moves this session by its own word (#12348, design addendum 2026-12-15, and the owner's
// rulings of 2026-12-15 and 2026-12-16): `rehome [background|foreground] [<account>] [machine <name>] [model <m>] [effort <e>]`.
// `background` goes into a 2mw2lt pane on this machine, `foreground` out of one and back to its own home,
// for the person to resume in a VS Code tab; with neither it keeps the surface it is on. Neither is Claude
// Code's own background sessions, and every answer says so first. Neither word is a command of its own:
// /background is Claude Code's. This one is the module's own command, so typing it opens no turn and the
// model cannot run it as it runs a skill.
const REHOME_SAYS = 'Move this conversation: background to a 2mw2lt pane, foreground back to a VS Code tab.'
// The first line of each form's answer: what moving does, or that nothing moved.
const MOVES = {
  background: { moving: "Moving this conversation to a 2mw2lt pane (not Claude Code's background sessions).", unmoved: 'Not moved to a 2mw2lt pane' },
  foreground: { moving: 'Bringing this conversation back from its 2mw2lt pane to a VS Code tab.', unmoved: 'Not brought back from its 2mw2lt pane' },
} as const
type Move = keyof typeof MOVES
// The names this process registered. A module's command carries no plugin prefix, and a name another command
// holds is refused while a hook matched on it still hears it: the command answers only where its name
// registered, and passes every other run on.
// A name the session already lists from any other source is never registered over, since registering
// again replaces a spec: another plugin's command and a built-in keep theirs. This plugin's own, as a reload
// finds it, is registered again. A list that cannot be read registers nothing.
const registered = new Set<string>()
type Listed = { name: string; source: string; plugin?: string }
async function registerVerb($: EngineInterface, name: string, listed: Listed[] | Error, registering: () => Promise<unknown>) {
  registered.delete(name)
  const held = listed instanceof Error ? undefined : listed.find(c => c.name === name && !(c.source === 'plugin' && c.plugin === '2mw2lt'))
  let refused = listed instanceof Error ? `the session's command list could not be read (${String(listed)})`
    : held ? `/${name} is already ${held.source === 'builtin' ? "Claude Code's own" : held.plugin ? `the ${held.plugin} plugin's` : `a ${held.source} command`}`
    : ''
  if (!refused) {
    try {
      await registering()
      registered.add(name)
      return
    } catch (err) {
      refused = String(err)
    }
  }
  const why = `2mw2lt's ${name} was not registered: ${refused}`
  debug($, `2mw2lt: ${why}`)
  // A built-in the engine ships under the name, or a list the engine
  // cannot give, would meet the person at every start: the log has it.
  if (held?.source === 'builtin' || listed instanceof Error) return
  try { await $.ui.toast(why) } catch { /* the agent's log has it */ }
}

// Whether a run of name is this module's to answer: registered here, and listed now as 2mw2lt's alone. A
// later registration of the same name by another plugin replaces the spec, so the list is read again at
// every run; one that cannot be read passes the run on.
async function ours($: EngineInterface, name: string): Promise<boolean> {
  if (!registered.has(name)) return false
  const listed: Listed[] | Error = await $.command.list().then(list => list as Listed[], (err: unknown) => err instanceof Error ? err : new Error(String(err)))
  if (listed instanceof Error) {
    debug($, `2mw2lt: /${name} was passed on: the session's command list could not be read (${String(listed)})`)
    return false
  }
  const named = listed.filter(c => c.name === name)
  return named.length > 0 && named.every(c => c.source === 'plugin' && c.plugin === '2mw2lt')
}

// What a `rehome` answers, given what followed its name. Only the person's own Enter moves the session: a
// run another plugin, the bridge, the SDK or anything the engine cannot attest asked for sends nothing.
// Slice 1 sends the surface moves alone: an account, machine, model or effort term, or no surface, sends
// nothing yet.
// move.py's exit when the door's answer was lost, so the act may have been registered.
const UNSENT = 3
const NOT_YET = 'not yet: account, machine, model and effort terms come in the next slice; nothing was sent.'
async function rehomeBy($: EngineInterface, args: string, origin: { kind: string }): Promise<string> {
  const words = args.split(/\s+/).filter(Boolean)
  const form = words[0] === 'background' || words[0] === 'foreground' ? words.shift() as Move : undefined
  const unmoved = form ? MOVES[form].unmoved : 'Not moved'
  if (origin.kind !== 'composer') {
    debug($, `2mw2lt: rehome ${args} from ${origin.kind} was refused: only a person's Enter moves the session`)
    return `${unmoved}: this command moves the session only when typed in it; nothing was sent.`
  }
  if (!form || words.length) return `${unmoved}: ${NOT_YET}`
  const { moving } = MOVES[form]
  const session = await sessionOf($)
  if (!session) return `${unmoved}: this session is not connected to steering; run /2mw2lt:connect first.`
  // The hand-over is read while this process still runs: once the door has the act, the machine may
  // stop it at any moment, and a pane stopped with no instruction leaves the person nothing to resume by.
  let handover = ''
  if (form === 'foreground') {
    const read = await readHandover($, session)
    if ('refused' in read) return `${unmoved}: ${read.refused}.`
    handover = read.words
  }
  let r: { exitCode: number; stdout: string; stderr: string }
  try {
    r = await resending($, [await py($), script($, 'move.py'), '--provider', 'claude', '--provider-session', await $.session.id(),
      session, form], undefined, CLIENT_MS)
  } catch (err) {
    debug($, `2mw2lt: move.py ${form} did not finish: ${String(err)}`)
    return `${unmoved}, or not yet: move.py did not finish (${String(err)}), so the move may or may not have been asked for.`
  }
  // move.py prints the door's answer or refusal on stdout, and its id alone on stderr.
  const said = r.stdout.trim() || r.stderr.trim() || `move.py exited ${r.exitCode} and said nothing`
  if (r.exitCode === UNSENT) {
    // The door's answer was lost on the resend too: the act may stand, and the machine may still move it.
    debug($, `2mw2lt: move.py ${form} could not tell whether the door took the act: ${said}`)
    return `Not known whether it moves: the door's answer was lost, so the move may have been asked for.\n${said}`
  }
  if (r.exitCode !== 0) {
    debug($, `2mw2lt: move.py ${form} exited ${r.exitCode}: ${said}`)
    return `${unmoved}:\n${said}`
  }
  // The door has taken the act, and no more: whether the move lands is the machine's to say, on the desk.
  return form === 'foreground' ? `${moving}\n${handover}\n\n${said}`
    : `${moving}\nThe move was asked for; the desk shows how it goes.\n\n${said}`
}

// The hand-over `foreground` answers, the agent's for the session as it runs (machine/internal/agent/handover.go):
// the folder, the conversation's title and id, and the command that opens the right VS Code, or why this
// machine has no `code` command to name.
type Handover = { folder?: unknown; title?: unknown; id?: unknown; command?: unknown; unavailable?: unknown }
function handoverWords(over: Handover): string | undefined {
  if (typeof over.id !== 'string' || !over.id || typeof over.folder !== 'string' || !over.folder) return undefined
  const named = typeof over.title === 'string' && over.title ? `"${over.title}" (${over.id})` : over.id
  const open = typeof over.command === 'string' && over.command ? over.command
    : `VS Code on ${over.folder}${typeof over.unavailable === 'string' && over.unavailable ? ` (no code command here: ${over.unavailable})` : ''}`
  return `Resume ${named} in VS Code:\n  Folder: ${over.folder}\n  Open: ${open}\n  Then pick it from Claude Code's session list.`
}

async function readHandover($: EngineInterface, session: string): Promise<{ words: string } | { refused: string }> {
  const workspace = workspaceOf()
  if (!agent && workspace) agent = await agentOf($, workspace)
  const at = agent
  if (!at) return { refused: 'No agent serves this workspace, so the hand-over could not be read' }
  try {
    const r = await $.http.fetch(`http://127.0.0.1:${at.port}/steering/surface/handover?session=${encodeURIComponent(session)}`, { headers: agentHeaders(at) })
    if (!r.ok) return { refused: `The hand-over could not be read: the agent answered ${r.status}: ${r.text.slice(0, 200)}` }
    const words = handoverWords(JSON.parse(r.text) as Handover)
    return words ? { words } : { refused: `The agent's hand-over names no conversation or folder: ${r.text.slice(0, 200)}` }
  } catch (err) {
    return { refused: `The hand-over could not be read: ${String(err)}` }
  }
}

async function sessionOf($: EngineInterface, session?: string): Promise<string | null> {
  const r = await runOwn($, [await py($), script($, 'hold.py'), '--session-of', await $.session.id(), ...(session ? [session] : [])],
    undefined, PATH_MS)
  if (r.exitCode !== 0) {
    debug($, `2mw2lt: the enrolment lookup exited ${r.exitCode}: ${r.stderr.trim()}`)
    return null
  }
  return r.stdout.trim()
}

// Module variables start over on a reload, and so does everything they hold: the reload kills
// the child and drops the timers, and `session.start` runs again. Facts that must survive a
// reload are in `$.state`. `root` is the session's root, where every client runs while it stands so
// that Python resolves the workspace itself; it is set only above the version floor.
let root = ''
// Where the children run: the root, and once it is gone the workspace the claim is in, kept in
// `$.state` for a reload, which asks for the claim again. A child given a working directory that no
// longer exists fails before it runs, and the clients anchor on CLAUDE_PROJECT_DIR before their
// working directory, so a session that removed the worktree it stood in, as a finished card asks,
// read no frame again (#13075).
async function here($: EngineInterface): Promise<{ cwd: string; env?: Record<string, string> }> {
  if (await $.fs.exists(root).catch(() => true)) return { cwd: root }
  const workspace = workspaceOf() ?? (await $.state.get(WORKSPACE)).value
  return workspace ? { cwd: workspace, env: { CLAUDE_PROJECT_DIR: workspace } } : { cwd: root }
}
let claimed: { id: string; path: string } | undefined
let version = ''
let generation = 0
let refresh: Timer | undefined
let child: HookStream<ProcessSpawnChunk, ProcessSpawnResult> | undefined
// The plugin's own account of the hold, written into its claim for the session to read (#5641):
// holding only once coordination admitted it, retrying with the last refusal, or stopped.
let hold: Record<string, unknown> | undefined
// The model whose window the engine did not recognise, once named in the log.
let named = ''
// Whether the last prompt composition this process rendered was a teammate's. A connected
// teammate renders no bulletin section, so its refresh must not mark one shown either: the mark
// would keep the changes from every process on this enrolment (plan unit 7b). Unknown until the
// first render, and a module variable because the trait reaches only `prompt.compose`.
let teammate: boolean | undefined
// The hold the agent admitted to this module's polls, to let go of when the module stops holding.
let holdId = ''
let holdName = ''
// The agent's notice this module last drew for a refused hold, so a refusal repeated each retry is
// drawn once, and lifted once a hold is admitted (#13468).
let noticed = ''
// A fence notice is a toast, never a transcript line: that is an entry in the conversation's file, and
// one written by a process that is not the conversation's last writer leaves a branch a later resume
// can take, losing turns (#13468's live run). Not on the bar either, where it waits behind Claude
// Code's own notices, as a session just started has.
// Set while the agent holds this process off a conversation another process now writes (#13468):
// the stream closed as fenced, or a hold refused with a fence's notice, until a hold is admitted.
// The module then writes nothing to the conversation: append and submit withhold, and a desk
// command is refused.
let fenced = false
const FENCED = 'another process writes this conversation'
// The longest a toast stays.
const NOTICE_HELD_MS = 60_000
// Where the agent records the frames it hands this module, which the `frames` tool reads: named
// by the agent with the hold, else asked of hold.py for each read.
let framesPath = ''
// The last frame the last read returned of hold.py's recording, said to the hold through its
// client so its trim keeps what came after that the reader can be owed (#13367), and the frames
// asked for again already: each once.
let taken = ''
const askedAgain: string[] = []
// The frames calls the transcript held when this hold started: pre-history the bypass check does
// not judge. A stamped result after it is believed as this plugin's without an answered-call set,
// so a reload no longer convicts what an earlier process answered (#11390).
let framesBaseline: Set<string> | undefined
// Once a frames call answered past this plugin is seen the module holds this session's stream no
// more, and a later start holds nothing (#11390).
let bypassed = false

// What one arm of the hold ended with: the child's exit code, or the poll's own; whether a frame
// woke the session; the end of what was said about it; the refusal, if one ended it; and the
// session coordination admitted where the enrolment reconciled a retained name (#5661).
type Ended = { code: number | null; woke: boolean; said: string; refused?: Line; session?: string }

// Whether the loop yields the stream to another hold of its session (#12733): set when the agent says
// another hold of it there superseded this one, cleared when this one is admitted again. A yielding
// arm asks to be admitted only once that other hold has ended, so the two stop taking the stream from
// each other; an agent older than that admits it anyway, and the backoff keeps that trade slow.
type Yielding = { on: boolean }

// How long a yielding loop waits at most between asking: the agent answers it without the door.
const YIELD_WAIT_MAX = 15_000

// The poll's own codes, where the child's are hold.py's: a hold the agent could not serve just
// then is held again as a child that exited is.
const POLL_UNSERVED = 2
// Drawn when a hold refused with a notice is admitted after all. It claims nothing of the other
// process, which the admission does not say was ended.
const NOTICE_LIFTED = 'This one carries the conversation now.'

// Say the word now, through hold.py's own client, and not only with the next read's: before a
// recovery re-arm, and after one has ever been made. An older word already keeps what came after
// it that the reader can be owed, so the common read costs no second client. With `empty`, a read
// that returned no frame vouches for no line, and says so: every line it can be owed is kept. It
// has what the read's own client left of its wait (`until`, by the clock), so a call's two clients
// share one bound. Answers whether the hold was told: a word this call could not say, for want of
// time or of a client that answered, is said by the call that can.
async function sayTaken($: EngineInterface, session: string, until: number, empty = false): Promise<boolean> {
  if (!taken && !empty) return true
  const id = taken
  const left = until - await $.clock.now()
  if (left <= 0) {
    debug($, '2mw2lt: the word for the record was not said: this call had no time left')
    return false
  }
  // hold.py --took-through answers whether the hold was told: a lookup that carried the word says
  // nothing of that, and fails no read. With no id the word is the empty one.
  const said = await runOwn($, [await py($), script($, 'hold.py'), '--took-through', session, ...(id ? [id] : [])], undefined, left)
    .then(r => ({ code: r.exitCode, why: '' }), (err: unknown) => ({ code: -1, why: String(err) }))
  if (said.code === 0) return true
  const how = said.why ? 'broke: ' + said.why : 'exited ' + said.code
  debug($, `2mw2lt: hold.py --took-through ${session}${id ? ` ${id}` : ''} ${how}: the word was not said`)
  return false
}

// Stop the arm that holds, and answer the hold it held at the agent, for the caller to let go of.
function stop(): string {
  generation++
  unfollow()
  void child?.return(undefined as never).catch(() => undefined)
  child = undefined
  const held = holdId
  holdId = ''
  return held
}

// Where a session's frames are recorded: the path, '' when the client names none or did not answer.
// `unanswered` is why it did not — it exited otherwise than 0, or its run broke — in its own words,
// and is said in the log for every caller; the frames tool alone answers it to the model.
type Recording = { at: string; unanswered?: string }

async function framePath($: EngineInterface, session: string): Promise<Recording> {
  if (framesPath) return { at: framesPath }
  const what = 'hold.py --frame-path'
  const unanswered = (why: string): Recording => {
    debug($, `2mw2lt: the recording's path was not answered: ${why}`)
    return { at: '', unanswered: why }
  }
  const asked = await runOwn($, [await py($), script($, 'hold.py'), '--frame-path', session, ...(taken ? [taken] : [])],
    undefined, PATH_MS)
    .then(r => ({ r, broke: undefined }), (err: unknown) => ({ r: undefined, broke: String(err) }))
  if (asked.r === undefined) return unanswered(`${what} broke: ${asked.broke}`)
  if (asked.r.exitCode !== 0) {
    // A busy host's workspace lookup outlasts its wait, and the client exits saying so (#13088).
    // The tail is kept, as the hold child's is: a traceback's last line is its exception.
    const said = asked.r.stderr.trim().slice(-STDERR_TAIL)
    return unanswered(`${what} exited ${asked.r.exitCode}${said ? `: ${said}` : ''}`)
  }
  return { at: asked.r.stdout.trim() }
}

// The hold's poll rides the agent the live view's channel resolved (#7838), whose facts carry what
// the frames route asks beyond the key and workspace: the harness's configuration directory, where
// the agent reads the session's own registry, and the project this session runs in, which a
// hand-over's targeting names. The agent has no other way to know either.
const framesRoute = (session: string, held: string) =>
  `/steering/session/${encodeURIComponent(session)}/frames${held ? `?hold=${encodeURIComponent(held)}` : ''}`

const holdHeaders = (a: NonNullable<typeof agent>, ps: string) => ({
  ...(a.bearer ? { Authorization: `Bearer ${a.bearer}` } : { 'X-Steering-Agent-Key': a.key }),
  'X-Steering-Workspace': surface.workspaceHeader(a.workspace),
  'X-Steering-Provider': 'claude', 'X-Steering-Provider-Session': ps, 'X-Steering-Wake': 'plugin',
  ...(a.config ? { 'X-Steering-Config-Dir': encodeURIComponent(a.config) } : {}),
  ...(a.cwd ? { 'X-Steering-Project': encodeURIComponent(a.cwd) } : {}),
  ...(a.pid ? { 'X-Steering-Pid': a.pid } : {}),
})

// Let the agent go of a hold this module no longer polls: at the session's end, a disconnect, or a
// start that supersedes the arm. Without it the agent keeps the hold its grace long.
async function letGo($: EngineInterface, session: string, held: string) {
  const a = agent
  if (a && held) await releaseHold($, a, session, held)
}

async function releaseHold($: EngineInterface, a: NonNullable<typeof agent>, session: string, held: string) {
  try {
    const r = await $.http.fetch(`http://127.0.0.1:${a.port}${framesRoute(session, held)}`, { method: 'DELETE', headers: holdHeaders(a, await $.session.id()) })
    if (r.status !== 204) debug($, `2mw2lt: letting go of hold ${held} was answered ${r.status}`)
  } catch (err) {
    debug($, `2mw2lt: the hold ${held} was not let go: ${String(err)}`)
  }
}

// One frame line as hold.py prints it, from the child or from the agent's poll (#7838). Answers
// the session coordination admitted where a `held` line names another, else nothing.
async function onLine($: EngineInterface, l: Line, ps: string, session: string, arm: { woke: boolean; refused?: Line }): Promise<string | undefined> {
  if (l.kind === 'held') {
    fenced = false
    if (noticed) {
      noticed = ''
      $.ui.toast(NOTICE_LIFTED)
    }
    hold = { state: 'holding', hold: l.hold ?? null, since: (await $.clock.now()) / 1000 }
    await claim($, true, ps).catch(() => undefined)
    // A hold replacement can follow a pointer submission that never became a turn: the
    // engine then emits no `turn.complete`, so the normal repoint timer never runs. Reconcile
    // the pending pointer when the replacement is admitted; a busy turn still defers to its
    // completion, while an idle session gets the one prompt it missed.
    await repoint($)
    if (l.session && l.session !== session) await setSession($, l.session)   // admitted under this name: it is the session's from now
    return l.session && l.session !== session ? l.session : undefined
  }
  if (l.kind === 'refused') { arm.refused = l; return }
  if (l.kind === 'seat') askSeat($, true)
  else if (asksSeat(l.kind)) await askHolder($)
  if (l.kind === 'bulletin' && l.id) {
    // Recorded for the turn that next starts; it wakes nobody, so no pointer either.
    const fid = l.id
    await locked($, async () => {
      const { value: ids = [] } = await $.state.get(BULLETINS)
      const { value: read = [] } = await $.state.get(READ)
      if (!ids.includes(fid) && !read.includes(fid)) await $.state.set(BULLETINS, [...ids, fid])
    })
    return
  }
  if (!l.wakes || l.kind === 'closed') return
  await locked($, async () => {
    const { value: pending = [] } = await $.state.get(PENDING)
    const { value: read = [] } = await $.state.get(READ)
    if (!owed(l.id, pending, read)) {
      debug($, `2mw2lt: a ${l.kind} frame ${l.id ? `${l.id} is already pending or read` : 'carries no id'}; no pointer`)
      return
    }
    // Only a frame the session is newly owed woke it. The door writes every unacknowledged directive
    // to each new hold again, and counting that replay as a wake reset the backoff of two holders
    // trading the stream to its first rung, every time (#12733).
    arm.woke = true
    await $.state.set(PENDING, [...pending, l.id])
    if (l.inform) {
      const { value: inform = [] } = await $.state.get(INFORM)
      await $.state.set(INFORM, [...inform, l.id])
      await pointingNow($, [...pending, l.id])
      return
    }
    await point($)
  })
  return
}

// One arm of the hold: polls on the agent where the workspace names one and it serves the frames
// route, else hold.py's child. The agent is resolved with the live view's channel's own resolver,
// and again after an arm that could not reach it: a restarted agent may hold a new key.
async function holdOnce($: EngineInterface, ps: string, session: string, gen: number, yielding: Yielding = { on: false }): Promise<Ended> {
  const workspace = workspaceOf()
  if (workspace) {
    // Resolved into a local and installed only past the generation check, so an arm made obsolete
    // while it asked installs nothing over a newer arm's agent.
    const resolved = await agentOf($, workspace)
    if (gen !== generation) return { code: null, woke: false, said: '' }
    agent ??= resolved
    if (agent) {
      const polled = await holdPolled($, ps, session, gen, yielding)
      if (polled) return polled
      debug($, '2mw2lt: the agent serves no frames route; hold.py holds this arm')
    }
  }
  return holdChild($, ps, session, gen)
}

// The hold as polls (#7838): the first admits it at the door and names it back, with where the
// agent records the frames; each after answers the frames that came, as hold.py's lines, waiting
// for the first up to the agent's keepalive, within the engine's own 30 s on a fetch. A `closed`
// frame ends the arm as it ends a child: revoked is 3, and the rest hold again. A refusal of the
// hold is hold.py's `refused` line, and ends the arm with 1. Nothing when the agent serves no such
// route, for the child to hold this arm.
async function holdPolled($: EngineInterface, ps: string, session: string, gen: number, yielding: Yielding): Promise<Ended | undefined> {
  const a = agent!
  const arm: { woke: boolean; refused?: Line } = { woke: false }
  let admitted: string | undefined
  let held = ''
  // The highest delivery sequence this arm has processed. The agent keeps each frame until the
  // poll after it names the sequence, so a response the module did not process can be offered again.
  let through = 0
  while (gen === generation) {
    const { value: pending = [] } = await $.state.get(PENDING)
    const { value: bulletins = [] } = await $.state.get(BULLETINS)
    // A pid the agent was cached without is read again, so one failed read does not stand.
    if (!a.bearer && !a.pid) a.pid = await harnessPid($)
    const r = await $.http.fetch(`http://127.0.0.1:${a.port}${framesRoute(admitted ?? session, held)}`,
      { headers: { ...holdHeaders(a, ps), 'X-Steering-Frames-Delivery': '2', 'X-Steering-Frames-Through': String(through),
        'X-Steering-Frames-Pending': JSON.stringify([...new Set([...pending, ...bulletins])]),
        ...(yielding.on && !held ? { 'X-Steering-Hold-Yield': '1' } : {}) } })
    let body: { held?: Record<string, unknown>; frames?: Line[]; refused?: unknown; retry?: unknown; remedy?: unknown; serves?: unknown; notice?: unknown } = {}
    try { body = JSON.parse(r.text) } catch { /* not the agent's answer */ }
    if (gen !== generation) {
      // Superseded while the poll was out: what it answered stays in the agent's recording, and
      // the door replays what went unread. Whoever stopped the arm lets its hold go, and an
      // admission this late answer carries is this arm's own to release, no one else's.
      const late = body.held
      if (late && typeof late.hold_id === 'string') {
        const theirs = typeof late.session === 'string' ? late.session : session
        void releaseHold($, a, theirs, late.hold_id)
      }
      return { code: null, woke: arm.woke, said: '', refused: arm.refused, session: admitted }
    }
    if (r.status === 404 && typeof body.refused !== 'string') return undefined     // no such route: an older agent
    // A bearer the agent re-minted (rotate, #11546) is refused for good on the old one: the arm is
    // armed again, with the agent read afresh and the file's new bearer, never stopped as a refusal.
    if (r.status === 401 && a.bearer && await bearerMoved($, a.bearer)) {
      agent = undefined
      return { code: POLL_UNSERVED, woke: arm.woke, said: "this launch's bearer was re-minted: the hold is armed again on the new one", refused: arm.refused, session: admitted }
    }
    // A restarted agent has minted another key (#12410): the arm is armed again on the one its file
    // holds now. A key refused while the file still holds it is refused for good.
    if (r.status === 401 && !a.bearer && String(body.refused).includes("not this agent's")) {
      if ((await agentOf($, a.workspace))?.key !== a.key) {
        agent = undefined
        return { code: POLL_UNSERVED, woke: arm.woke, said: "the agent holds another key: the hold is armed again on it", refused: arm.refused, session: admitted }
      }
      body.retry = false
    }
    if (r.status !== 200) {
      // A refusal the person must see where they are, such as a second process on a conversation
      // that is about to be ended (#13468).
      if (typeof body.notice === 'string') {
        fenced = true
        if (body.notice !== noticed) $.ui.toast(body.notice, { timeoutMs: NOTICE_HELD_MS })
        noticed = body.notice
      }
      // An agent serving other workspaces than this session's is the enrolment's diagnosis, not a
      // moment's (#1073), as hold.py reads it; the door's refusals come decided by the agent.
      const elsewhere = r.status === 404 && Array.isArray(body.serves) && body.serves.length > 0
      if (typeof body.retry === 'boolean' || elsewhere) {
        const retry = typeof body.retry === 'boolean' ? body.retry : false
        arm.refused = { id: null, kind: 'refused', wakes: false, why: `${elsewhere ? `refused ${r.status}: ` : ''}${String(body.refused)}`, retry,
          ...(typeof body.remedy === 'string' ? { remedy: body.remedy } : retry ? {} : { remedy: 'run /2mw2lt:connect, which the plugin\'s hold follows' }) }
        return { code: 1, woke: arm.woke, said: arm.refused.why ?? '', refused: arm.refused, session: admitted }
      }
      return { code: POLL_UNSERVED, woke: arm.woke, said: `the agent answered ${r.status}: ${r.text.slice(0, STDERR_TAIL)}`, refused: arm.refused, session: admitted }
    }
    if (body.held) {
      held = String(body.held.hold_id ?? '')
      through = 0
      yielding.on = false
      holdId = held
      holdName = String(body.held.session ?? session)
      if (typeof body.held.frames === 'string') framesPath = body.held.frames
      const renamed = await onLine($, { id: null, kind: 'held', wakes: false, hold: held, session: holdName }, ps, session, arm)
      if (renamed) admitted = renamed
    }
    for (const l of body.frames ?? []) {
      await onLine($, l, ps, session, arm)
      if (typeof l.seq === 'number' && Number.isSafeInteger(l.seq) && l.seq > through) through = l.seq
      if (l.kind === 'closed') {
        holdId = ''
        if (l.why === 'fenced') fenced = true
        if (l.why === 'revoked' && l.superseded === true) yielding.on = true
        return { code: l.why === 'revoked' ? 3 : 0, woke: arm.woke, said: `the stream closed: ${l.why ?? ''}${yielding.on ? ', superseded by another hold of this session' : ''}`, refused: arm.refused, session: admitted }
      }
    }
  }
  return { code: null, woke: arm.woke, said: '', refused: arm.refused, session: admitted }
}

// One child, read to its end: its exit code, and whether a frame it gave woke the session. The
// child names the session coordination admitted where the enrolment reconciled a retained name
// (#5661), so the loop answers by the admitted name from the next arm on.
async function holdChild($: EngineInterface, ps: string, session: string, gen: number): Promise<Ended> {
  const at = await here($)
  const held = $.process.spawn({
    argv: [await py($), script($, 'hold.py'), '--wake', 'plugin', '--provider', 'claude', '--provider-session', ps, session],
    cwd: at.cwd,
    env: { ...own(ps), ...at.env },
  })
  child = held
  let buffer = ''
  let said = ''                                // the end of what it wrote to stderr: why it stopped
  const arm: { woke: boolean; refused?: Line } = { woke: false }
  let admitted: string | undefined
  for await (const { stream, text } of held) {
    if (gen !== generation) return { code: null, woke: arm.woke, said, refused: arm.refused, session: admitted }   // leaving the loop kills the child
    if (stream !== 'stdout') { said = (said + text).slice(-STDERR_TAIL); continue }
    const { complete, rest } = lines(buffer + text)
    buffer = rest
    for (const l of complete) {
      const renamed = await onLine($, l, ps, session, arm)
      if (renamed) admitted = renamed
    }
  }
  if (gen !== generation) return { code: null, woke: arm.woke, said, refused: arm.refused, session: admitted }
  return { code: (await held.result).code, woke: arm.woke, said, refused: arm.refused, session: admitted }
}

async function holdLoop($: EngineInterface, session: string, gen: number, yields: boolean) {
  const ps = await $.session.id()
  let wait = 1000
  let retry = false
  let attempt = 0
  let named = session
  const yielding: Yielding = { on: yields }
  while (gen === generation) {
    const began = await $.clock.now()
    let code: number | null = null
    let refused: Line | undefined
    let admitted: string | undefined
    try {
      // Sleep can expire the claim before its periodic refresh runs.
      if (retry) await claim($, true, ps)
      if (gen !== generation) return
      retry = true
      const ended = await holdOnce($, ps, named, gen, yielding)
      code = ended.code
      refused = ended.refused
      admitted = ended.session
      // A revoked or refused arm keeps backing off whatever it delivered, as below.
      if (ended.woke && code !== 1 && code !== 3) wait = 1000
      if (code !== 0) debug($, `2mw2lt: the hold exited ${code}: ${ended.said.trim()}`)
    } catch (err) {                            // a child that broke is held again, as one that exited
      debug($, `2mw2lt: the hold broke: ${String(err)}`)
      // A poll the agent did not answer: the agent may have moved, so it is asked of again. Only
      // the arm's own loop clears what it owns, never a superseded one's.
      if (gen === generation) {
        agent = undefined
        holdId = ''
      }
    }
    if (gen !== generation) return
    if (admitted && admitted !== named) {
      // Coordination admitted the hold under a reconciled name: the frames and the next arm
      // follow it (#5661). Past the generation check, a superseded loop writes nothing.
      named = admitted
      await setSession($, named)
    }
    // The plugin holds every session's stream, the seat's included, and never hands that to the
    // session (owner ruling, #5641): a revoked (3) or refused (1) hold is held again like any
    // other end, and the session is asked nothing. Those two keep backing off however long the
    // hold lasted. A refusal hold.py names as one no retry outlives stops the loop — and is the
    // one exception (#6308): nothing else will ever reach the session, so it is told, once, below.
    const now = await $.clock.now()
    // A yielding loop asks again within its own cap from its first ask, whatever rung it was on.
    if (yielding.on) wait = Math.min(wait, YIELD_WAIT_MAX)
    if (refused && refused.retry === false) {
      hold = { state: 'stopped', refusal: refused.why ?? `the hold exited ${code}`, remedy: refused.remedy ?? '', at: now / 1000 }
      await claim($, true, ps).catch(() => undefined)
      // The stopped claim alone reaches nobody: a turn of its own says the refusal, so the session
      // reconnects or exits (#6308). This loop is not re-armed, so the turn comes once.
      fenced = false
      await tell($, refusalTurn(refused.why, refused.remedy))
      return
    }
    if (code !== 1 && code !== 3 && now - began > 60_000) { wait = 1000; attempt = 0 }   // it held: this is no crash loop
    attempt++
    const delay = retryDelay(wait)
    hold = { state: 'retrying', attempt, at: now / 1000, next_at: (now + delay) / 1000,
      refusal: refused?.why ?? (code === 3 ? (yielding.on ? 'another hold of this session took its stream; this one is held again once that one ends' : 'another hold took this stream') : `the hold ended (${code ?? 'broke'})`) }
    await claim($, true, ps).catch(() => undefined)
    await new Promise<void>(resolve => { $.clock.after(delay, resolve) })
    wait = Math.min(wait * 2, yielding.on ? YIELD_WAIT_MAX : 60_000)
  }
}

async function start($: EngineInterface, session: string, yields = false) {
  void letGo($, holdName, stop())
  const gen = generation
  if (!bypassed) hold = { state: 'starting' }
  // The recording, and the word in memory, are asked of again for this start: they are the
  // session's. The word said to the hold stands on disk (#13367).
  framesPath = ''
  taken = ''
  await setSession($, session)
  askSeat($, true)
  framesBaseline = await framesNow($)
  if (!bypassed) void holdLoop($, session, gen, yields).catch(err => debug($, `2mw2lt: the hold loop ended: ${String(err)}`))
  const workspace = workspaceOf()
  if (workspace) follow($, workspace, session)
}

// The frames calls the main conversation holds now, or nothing where it cannot be read. It reads
// the same view checkBypass does, the whole conversation since its compaction: a window of the last
// messages would leave a call older than it outside the baseline, and a re-hold would read it as
// one answered past this plugin where its result predates the stamp (#12019).
async function framesNow($: EngineInterface): Promise<Set<string> | undefined> {
  try {
    const messages = await $.session.messages({ as: 'api' })
    return Array.isArray(messages) ? new Set(framesCalls(messages)) : undefined
  } catch (err) {
    debug($, `2mw2lt: the transcript could not be read for frames calls: ${String(err)}`)
    return undefined
  }
}

// Whether a frames call since the hold started has a result without the stamp that proves this
// plugin answered it; if so, the stream goes to a hold that needs no hook (#11390). Asked at each
// turn's end and on the refresh while frames wait; a transcript that cannot be read proves nothing.
async function checkBypass($: EngineInterface) {
  if (bypassed || !framesBaseline) return
  const { value: session = '' } = await $.state.get(SESSION)
  if (!session) return
  let missed: string[] = []
  try {
    // The whole conversation since its compaction: a turn may run many calls past its frames call.
    const messages = await $.session.messages({ as: 'api' })
    if (Array.isArray(messages)) missed = unansweredFrames(messages, framesBaseline)
  } catch {
    return
  }
  if (missed.length) await fallBack($, session, missed)
}

// The plugin cannot hand this session its frames: let the stream go, so a frame to it queues rather
// than reads as delivered, say why in the claim connect and --plugin-state read, tell the session to
// arm its own hold, and tell the brain. Once per process; a reload asks again.
async function fallBack($: EngineInterface, session: string, missed: string[]) {
  if (bypassed) return
  bypassed = true
  debug($, `2mw2lt: frames calls ${missed.join(', ')} were answered past this plugin; it lets go of ${session}'s stream`)
  await letGo($, holdName, stop())
  // What the plugin was handed and the model never read stays in the recording; the hold the
  // session arms prints only what comes after it, so the turn names where those lines are. The
  // pointer is spent: a repoint would only call the tool again into the same refusal.
  const pending = await locked($, async () => {
    await unpoint($)
    return (await $.state.get(PENDING)).value ?? []
  })
  const asked = pending.length ? await framePath($, session) : undefined
  const now = await $.clock.now()
  hold = { state: 'stopped', refusal: BYPASS_WHY, remedy: `arm the hold yourself, in the background: ${classicHold(session)}`, arm: true, at: now / 1000 }
  await claim($, true).catch(() => undefined)
  await tell($, bypassTurn(session, asked?.at ?? '', pending))
  const ps = await $.session.id()
  // --ask: a session that cannot read its frames is a blocker the brain owes a turn for, and a
  // say to the brain starts none by default.
  const said = await runOwn($, [await py($), script($, 'say.py'), '--provider', 'claude', '--provider-session', ps, '--ask', session, bypassSay(session, pending.length)])
    .catch(err => ({ exitCode: -1, stdout: '', stderr: String(err) }))
  if (said.exitCode !== 0) debug($, `2mw2lt: the seat was not told of the unread stream: ${said.stderr.trim()}`)
}

// The pack this process registered its tools from, against the installed one (#11894). A harness
// loads a plugin's module when the process starts: a release that lands while a long-lived session
// runs has left its tools at the version they began on, and the session went on not knowing
// (the seat, 2026-12-06: its `respond` tool offered deny, esc and answer, where the installed
// pack's allowed). Asked at each turn's start, since a session can outlive more than one release
// (one did that day, 0.9.108 to 0.9.110): what is kept is what each recorded install was found to
// be. The two packs' tools are read again each turn, and a read that fails is not kept: a pack
// caught before its tools.ts is unpacked is asked again next turn, not said unreadable for the
// process's life.
let staleTold = ''
let behindKnown = ''
const installFacts = new Map<string, { complete: boolean; version?: string }>()
// What a pack must carry to be run at all, as the stable launcher requires of one.
const REQUIRED = ['steering/enroll/observe.py', 'steering/enroll/readout.py']

// A complete install whose version was read is kept as it was found, being no less complete after.
// An incomplete one, and a complete one caught before its manifest or with it half-written, are
// asked again: kept versionless they would say nothing for the process's life, and an update writes
// its record before it unpacks.
async function facts($: EngineInterface, path: string): Promise<{ complete: boolean; version?: string }> {
  const known = installFacts.get(path)
  if (known?.complete) return known
  let complete = true
  for (const file of REQUIRED) {
    // One byte of each: a read answers a file and refuses all the rest.
    try { await $.fs.read(`${path}/${file}`, { as: 'bytes', offset: 0, length: 1 }) } catch { complete = false; break }
  }
  const manifest = complete ? await $.fs.read(`${path}/.claude-plugin/plugin.json`).then(String, () => '') : ''
  const found = { complete, version: versionOf(manifest) || undefined }
  if (complete && found.version !== undefined) installFacts.set(path, found)
  return found
}

// The installed pack this process's is behind, read as the stable launcher reads it
// (steering/enroll/launch.py): the record under the configuration directory the environment names,
// else `.claude` under the home. A run that says which install it means keeps it, as current.py
// does; a record that cannot be read says nothing.
async function stale($: EngineInterface): Promise<Install | undefined> {
  if (!version || !$.plugin.root || await $.env.get('STEERING_PLUGIN_PIN')) return undefined
  const home = await $.env.get('HOME')
  const config = await $.env.get('CLAUDE_CONFIG_DIR') || (home ? `${home}/.claude` : '')
  if (!config) return undefined
  let recorded: Install[]
  try { recorded = installs(JSON.parse(String(await $.fs.read(`${config}/plugins/installed_plugins.json`)))) } catch { return undefined }
  if (!recorded.length) return undefined
  const known = new Map<string, { complete: boolean; version?: string }>()
  for (const i of recorded) known.set(i.path, await facts($, i.path))
  const found = behind(version, $.plugin.root, recorded, path => known.get(path)!)
  if (!found) return undefined
  const said = `${found.version} at ${found.path}`
  if (said !== behindKnown) {
    behindKnown = said
    debug($, `2mw2lt: this process's tools are from plugin ${version}; ${found.version} is installed at ${found.path}`)
  }
  return found
}

// Told once a turn, at its start and before its first request: a tool the model is about to call is
// then known to be the old pack's, beside what to run instead.
async function tellStale($: EngineInterface, turn: string) {
  const installed = await stale($)
  if (!installed || staleTold === turn) return
  staleTold = turn
  const text = (path: string) => $.fs.read(`${path}/hooks/mod/tools.ts`).then(String, () => undefined)
  const [mine, theirs] = await Promise.all([text($.plugin.root), text(installed.path)])
  await append($, staleTurn(version, installed, mine !== undefined && theirs !== undefined ? packsDiff(mine, theirs) : undefined))
}

export const register: Register = on => {
  // A build that refuses a matcher loses that drawing alone, never the module: the engine draws its own rows.
  try {
    on('ui.render', { component: 'AssistantMessage' }, ($, e, next) => {
      if (!drawsNothing(e.props)) return next(e)
      const { Box } = $.ui.resolve(e)
      return Box({})
    })
  } catch { /* an older build */ }
  try {
    on('ui.render', { component: 'UserMessage' }, ($, e, next) => {
      if (!isWakeRow(e.props)) return next(e)
      const { Box } = $.ui.resolve(e)
      return Box({})
    })
  } catch { /* an older build */ }

  on('session.start', async ($, e, next) => {
    const started = await next(e)
    mayWake = false
    arrived()
    if (!atLeast((await $.session.version()).version)) return started
    root = await $.session.root()
    version = await moduleVersion($)
    refresh?.cancel()
    refresh = undefined
    await goLive($)
    await $.tool.register({ name: 'frames', ...FRAMES_TOOL })
    await $.tool.register({ name: 'checkpoint', ...CHECKPOINT_TOOL })
    for (const name of Object.keys(SEAT_TOOLS)) {
      await $.tool.register({ name, description: SEAT_TOOLS[name]!.description, inputSchema: seatSchema(name) })
    }
    for (const name of Object.keys(TIMER_TOOLS)) {
      await $.tool.register({ name, description: TIMER_TOOLS[name]!.description, inputSchema: timerSchema(name) })
    }
    const listed: Listed[] | Error = await $.command.list().then(list => list as Listed[], (err: unknown) => err instanceof Error ? err : new Error(String(err)))
    await registerVerb($, 'rehome', listed, () => $.command.register({ name: 'rehome', description: REHOME_SAYS, argumentHint: 'background|foreground' }))
    await publishModelProof($)
    const session = await sessionOf($)       // a resume or reload of a session already connected
    if (session) await start($, session)
    return started
  })

  on('command.run', { command: 'rehome' }, async ($, e, next) =>
    await ours($, 'rehome') ? { text: await rehomeBy($, e.args, e.origin) } : next(e))

  on('tool.describe', { tool: TOOL }, async ($, e, next) => ({ ...(await next(e)), isDeferred: false }))
  on('tool.describe', { tool: CHECKPOINT_CALL }, async ($, e, next) => ({ ...(await next(e)), isDeferred: false }))
  // The timer tools are every session's own — the seat's or a worker's — so they stand in front
  // for all, unlike the seat's verbs, which wait behind ToolSearch for a holder.
  for (const name of Object.keys(TIMER_TOOLS)) {
    on('tool.describe', { tool: PLUGIN_TOOL(name) }, async ($, e, next) => ({ ...(await next(e)), isDeferred: false }))
  }

  // The seat's verbs stay behind ToolSearch for a session that does not hold the seat; a holder
  // has them in its list. They move when the seat section does, so the prompt changes once.
  for (const name of Object.keys(SEAT_TOOLS)) {
    on('tool.describe', { tool: PLUGIN_TOOL(name) }, async ($, e, next) => {
      const described = await next(e)
      return (await $.state.get(SEAT)).value ? { ...described, isDeferred: false } : described
    })
  }

  // A plugin's tool is answered above the permission system (doc 175 §8): so this hook asks it.
  // These checks guard the tool's entry; the lease itself is the stored one any process under
  // this provider session could use through lease.py. One registration per name, each claimed by
  // its exact string (#9751).
  for (const name of Object.keys(SEAT_TOOLS)) {
    on('tool.call', { tool: PLUGIN_TOOL(name) }, async ($, e, next) => {
      const { tool, tool_use_id: _id, agentId, ...args } = e as unknown as Record<string, unknown> & { tool: string; agentId?: string }
      // Asked only of the model's own main-loop call: the other refusals need no question put.
      const checked = agentId === undefined && next.origin.plugin === 'engine'
        ? await $.tool.check({ tool, input: args }) : { decision: 'deny' as const }
      const refused = entryRefusal(agentId, next.origin.plugin, tool, checked)
      if (refused) return { deny: refused }
      const call = seatCall(name, args)
      if ('refused' in call) return { deny: `refused: ${call.refused}` }
      return runSeatCall($, call, CLIENT_MS)
    })
  }

  on('tool.call', { tool: CHECKPOINT_CALL }, async ($, e, next) => {
    const { tool, tool_use_id: _id, agentId, ...args } = e as unknown as Record<string, unknown> & { tool: string; agentId?: string }
    const checked = agentId === undefined && next.origin.plugin === 'engine'
      ? await $.tool.check({ tool, input: args }) : { decision: 'deny' as const }
    const refused = entryRefusal(agentId, next.origin.plugin, tool, checked, CHECKPOINT_ENTRY)
    if (refused) return { deny: refused }
    return runCheckpoint($, args)
  })

  // A timer verb goes on the session's own enrolment through timer.py — never lease.py, which a
  // worker must not borrow. A mutation whose answer was lost goes once more under the id the
  // client printed, as the seat verbs do. One registration per name (#9751).
  for (const name of Object.keys(TIMER_TOOLS)) {
    on('tool.call', { tool: PLUGIN_TOOL(name) }, async ($, e, next) => {
      const { tool, tool_use_id: _id, agentId, ...args } = e as unknown as Record<string, unknown> & { tool: string; agentId?: string }
      const checked = agentId === undefined && next.origin.plugin === 'engine'
        ? await $.tool.check({ tool, input: args }) : { decision: 'deny' as const }
      const refused = entryRefusal(agentId, next.origin.plugin, tool, checked, TIMER_ENTRY)
      if (refused) return { deny: refused }
      const call = timerCall(name, args)
      if ('refused' in call) return { deny: `refused: ${call.refused}` }
      const session = await sessionOf($)
      if (!session) return { deny: 'refused: this session is not connected to steering: run /2mw2lt:connect first.' }
      const argv = [await py($), script($, 'timer.py'), session, ...call.argv]
      return answer(call.stdin !== undefined ? await resending($, argv, call.stdin) : await runOwn($, argv))
    })
  }

  on('tool.call', { tool: TOOL }, async ($, e, next) => {
    const { agentId } = e as unknown as { agentId?: string }
    const stamped = (text: string) => $.session.id().then(claim => stampFramesResult(text, claim))
    if (!framesEntry(agentId, next.origin.plugin)) return { result: await stamped('Nothing is waiting.') }
    const expired = Symbol('frames deadline')
    // A hang guard for each client the call runs, armed again for each and sized from that client's
    // chain of reads (#13123): the longest a healthy one takes on a loaded host, so never a latency
    // target. One wait for the whole call cut every client once each read could wait 30 s.
    let waitMs = PATH_MS
    let deadline = $.clock.sleep(waitMs).then(() => expired)
    const bounded = <T>(promise: Promise<T>) => Promise.race([promise, deadline])
    const forClient = (ms: number) => {
      waitMs = ms
      deadline = $.clock.sleep(waitMs).then(() => expired)
    }
    const reason = (what: string) => {
      const why = `${what} timed out after ${waitMs}ms`
      debug($, `2mw2lt: ${why}`)
      return why
    }
    // A run the engine cut, or that broke, is a client that did not finish — said in the result like
    // one that timed out, never thrown out of the handler: a throw skips the hook, and the call is
    // answered by whatever stands beneath it, with the frames neither returned nor left owing.
    const unfinished = (what: string) => (err: unknown) => {
      const why = `${what} did not finish (${String(err)})`
      debug($, `2mw2lt: ${why}`)
      return why
    }
    // Cleanup has its own budget: a spent client deadline must not skip pointer maintenance.
    // If the lock itself is still held, leave the ordered cleanup queued to run when it opens.
    const cleanup = async (work: Promise<void>) => {
      const timedOut = await Promise.race([work.then(() => false), $.clock.sleep(FRAMES_WAIT_MS).then(() => true)])
      if (timedOut) debug($, `2mw2lt: pending cleanup timed out after ${FRAMES_WAIT_MS}ms`)
    }
    // A timed-out waiter must not later enter the critical section and change state.
    const boundedLock = async <T>(work: () => Promise<T>) => {
      let cancelled = false
      const result = await bounded(locked($, async () => cancelled ? expired : work()))
      if (result === expired) cancelled = true
      return result
    }
    const { value: session = '' } = await $.state.get(SESSION)
    const pending = await boundedLock(async () => (await $.state.get(PENDING)).value ?? [])
    if (pending === expired) {
      const why = reason('pending lock')
      await cleanup(refuseFrames($, []))
      return { result: await stamped(why) }
    }
    let recording = ''
    // When the read's own client must have answered: the word's client has what is left of that.
    let pathUntil = 0
    if (session && pending.length) {
      pathUntil = await $.clock.now() + PATH_MS
      const asked = await framePath($, session)
      if (asked.unanswered !== undefined) {
        // Nothing was read, so nothing may read as found: an empty recording would answer "Nothing
        // is waiting." over frames that wait still, and spend their pointer (#13123). They stay
        // pending, as on a refused read, and the session is asked to call again.
        const why = `The waiting frames could not be read (${asked.unanswered}); call frames again.`
        await cleanup(refuseFrames($, pending))
        return { result: await stamped(why) }
      }
      if (asked.at) {
        const whole = await readRecording($, asked.at)
        if (whole === undefined) {
          // Unreadable is not empty (#13367): nothing was read, so nothing is taken as offered, as
          // found or as lacking, and the frames stay pending for the next call.
          const why = 'The waiting frames could not be read (the recording was not read); call frames again.'
          await cleanup(refuseFrames($, pending))
          return { result: await stamped(why) }
        }
        recording = whole
      }
    }
    const { text, envelopes, says, found, read } = pick(recording, pending)
    if (read.directives.length || read.seatGeneration !== undefined) {
      forClient(CLIENT_MS)
      const proof = await bounded(runSeatCall($, { client: 'post', path: '/steering/seat/read',
        stdin: JSON.stringify({ directives: read.directives, ...(read.seatGeneration !== undefined ? { seat_generation: read.seatGeneration } : {}) }) },
        CLIENT_MS).then(p => p, (err: unknown) => ({ deny: unfinished('foreground frame read')(err) })))
      if (proof === expired) {
        const why = reason('foreground frame read')
        await cleanup(refuseFrames($, pending))
        return { result: await stamped(`${text || 'Nothing is waiting.'}\n2mw2lt: ${why}; frames remain pending for retry.`) }
      }
      if ('deny' in proof) {
        await cleanup(read.seatFrameId && obsoleteSeatRefusal(proof.deny)
          ? retireStaleSeatFrame($, read.seatFrameId) : refuseFrames($, pending))
        return { deny: await stamped(`refused: foreground frame read: ${proof.deny}`) }
      }
    }
    // Prove the selected envelope before its receipt lets the daemon stop replaying it: a refused
    // proof then remains recoverable even if this local recording later trims it. A say settles
    // when this tool returns it, not when the hold recorded it (#7136): the recording is the
    // plugin's hands, and a say still unsettled is what the platform wakes the session for.
    // A receipt that does not arrive withholds nothing: the frames are returned, and the receipt
    // is sent again on the next call. Refusing the call over it left the session reading nothing
    // while the daemon was slow to take receipts (#7396).
    const { value: owing = [] } = await $.state.get(UNSETTLED)
    const receipts = [...owing.filter(r => !envelopes.includes(r.ulid ?? '') && !says.includes(r.say ?? '')),
      ...envelopes.map(ulid => ({ ulid, tries: 0 })), ...says.map(say => ({ say, tries: 0 }))]
    const ackFailures: string[] = []
    const unsettled: typeof owing = []
    // Record the debt before starting a client, including those not reached before the deadline.
    if (receipts.length) await $.state.set(UNSETTLED, receipts)
    for (const [i, r] of receipts.entries()) {
      const what = r.ulid !== undefined ? `ack.py ${r.ulid}` : `hold.py --read-say ${r.say}`
      forClient(CLIENT_MS)
      const run = await bounded((async () => r.ulid !== undefined
        ? runOwn($, [await py($), script($, 'ack.py'), session, r.ulid], undefined, CLIENT_MS)
        : runOwn($, [await py($), script($, 'hold.py'), '--read-say', session, r.say ?? ''], undefined, CLIENT_MS))()
        .then(run => ({ run, why: '' }), (err: unknown) => ({ run: undefined, why: unfinished(what)(err) })))
      if (run === expired) {
        ackFailures.push(reason(what))
        if (r.tries + 1 < RECEIPT_TRIES) unsettled.push({ ...r, tries: r.tries + 1 })
        unsettled.push(...receipts.slice(i + 1))
        break
      }
      if (run.run === undefined) {
        ackFailures.push(run.why)
        if (r.tries + 1 < RECEIPT_TRIES) unsettled.push({ ...r, tries: r.tries + 1 })
        continue
      }
      if (run.run.exitCode === 0) continue
      ackFailures.push(`${what} exited ${run.run.exitCode}${run.run.stderr.trim() ? `: ${run.run.stderr.trim()}` : ''}`)
      debug($, `2mw2lt: ${what} exited ${run.run.exitCode}: ${run.run.stderr.trim()}`)
      if (r.tries + 1 < RECEIPT_TRIES) unsettled.push({ ...r, tries: r.tries + 1 })
    }
    if (receipts.length || owing.length) await $.state.set(UNSETTLED, unsettled)
    // Only what was returned leaves PENDING: an id the recording does not hold yet stays, and does
    // not wake the session again. A frame that arrived while this ran gets its own pointer.
    await cleanup(locked($, async () => {
      const { value: now = [] } = await $.state.get(PENDING)
      const readNow = found
      const left = now.filter(id => !readNow.includes(id))
      await $.state.set(PENDING, left)
      const { value: read = [] } = await $.state.get(READ)
      await $.state.set(READ, [...read, ...readNow].slice(-READ_KEPT))
      // What this read offered through, once it is a read that returned them: the last frame it
      // returned, said to hold.py so its trim keeps what came after it that the reader can be
      // owed (#13367). Never the record's last line: a frame recorded after the ledger was taken
      // above is in the record and not yet pending, so it was not offered. The agent's own
      // recording keeps what the module declares to it, and needs no word.
      if (!framesPath && readNow.length) taken = readNow[readNow.length - 1]
      await unpoint($)
      if ((await pointingNow($, left)).some(id => !pending.includes(id))) await point($)
    }))
    // A pending frame the recording does not hold (#13367) is said by name, never "Nothing is
    // waiting.", and asked for again once: the arm starts over as a reconnect starts it, so the
    // hold is a new one and the door hands again what is still unsettled. A hold the agent serves
    // as polls keeps what the module declares, and has nothing to ask; should its recording lack
    // a frame all the same, the arm starts over as any hold's does, and no word is told for it: the
    // word is hold.py's recording's, and that one is the agent's.
    const missing = lacking(pending, found)
    const fresh = missing.filter(id => !askedAgain.includes(id))
    // The word is said before the stream is held again, and not only with the next read's client:
    // the frames about to be handed to a new hold must land after it to be kept, and a burst before
    // the next read would trim them by age as it did the first time. A read that returned no frame
    // has none to vouch for and tells the empty word: every line it can be owed is kept. Once a
    // frame has been asked for, every read that returns says its word at once. The stream is held
    // again only once the word is told: a call that could not say it, for want of time or of a
    // client that answered, holds it again on no call, and the next read's client carries the word
    // for that call to say and ask. (A start over the hold asks the word of again, as it does the
    // recording.)
    const beforeAsk = fresh.length > 0
    const word = !framesPath && (beforeAsk || (askedAgain.length > 0 && taken))
    const told = word ? await sayTaken($, session, pathUntil, beforeAsk) : true
    const held = told || fresh.length === 0
    const untold = unrecorded(fresh, missing.filter(id => !fresh.includes(id)), held)
    if (fresh.length && held) {
      askedAgain.push(...fresh)
      debug($, `2mw2lt: ${fresh.join(', ')}: pending and not in the recording; the stream is held again`)
      void start($, session)
    } else if (fresh.length) {
      debug($, `2mw2lt: ${fresh.join(', ')}: pending and not in the recording; the word was not said, so the stream is held again on a call that says it`)
    }
    const shown = text ? (untold ? `${text}\n${untold}` : text) : untold || 'Nothing is waiting.'
    const unreported = ackFailures.length ? `\n2mw2lt: the read was not reported, and is sent again on the next frames call: ${ackFailures.join('; ')}` : ''
    return { result: await stamped(shown + unreported) }
  })

  // A subagent presents its parent's credential: the harness hands its provider session id down,
  // so its connect would mint nothing of its own and its disconnect would end the parent's
  // enrolment (#3342). The lifecycle verbs are refused to a subagent loop outright, as the seat
  // tools are (plans/3872 backlog §1.3). Only the guard's own evaluation is fail-closed: an error
  // past it propagates, as the observer's does, and is never mistaken for a refusal.
  on('tool.call', { tool: 'Bash' }, async ($, e, next) => {
    const { agentId } = e as unknown as { agentId?: string }
    if (agentId === undefined || !root) return next(e)
    let verb: string | null
    try {
      verb = lifecycle(e.command)
    } catch {
      return { deny: 'refused: the subagent lifecycle guard could not be evaluated, so the call is refused rather than passed (#3342)' }
    }
    if (!verb) return next(e)
    return { deny: `refused: the enrolment lifecycle is the session's own, never a subagent's (${verb} would act on its parent's credential). Ask the session to run it` }
  })

  on('tool.call', { tool: 'Bash' }, async ($, e, next) => {
    const { agentId } = e as unknown as { agentId?: string }
    // Before connect runs, so it finds the claim and tells the session to arm no hold.
    if (root && agentId === undefined && invokes(e.command, 'connect')) await goLive($).catch(() => undefined)
    const result = await next(e)
    const moved = result.deny === undefined && !result.isError ? result.result : undefined
    const aborted = agentId === undefined && moved?.backgroundedByTurnAbort === true
    if (aborted && moved?.backgroundTaskId) stopping?.moved.push(moved.backgroundTaskId)
    // The completed call is a trigger only; its output is never parsed (design D3). A command an
    // abort moved to the background has not completed, and the work below is aborted with it,
    // whose throw hid the task from every hook and the model (#4823). A subagent's command
    // is its own, never the session's: only the parent's loop moves its hold (#5688).
    if (!root || agentId !== undefined || result.deny !== undefined || result.isError || aborted) return result
    const began = await goLive($).catch(() => false)
    const at = refresh ? await connected($) : 0
    if (at || (began && !hold) || invokes(e.command, 'connect')) {
      // A connect from before the claim stood told the session to arm a hold: one it armed is let
      // end before this one is admitted.
      await startConnected($, at, began)
    } else if (invokes(e.command, 'promote', 'steering') || ((invokes(e.command, 'door') || invokes(e.command, 'lease')) && /\/steering\/brain\/(attach|detach)\b/.test(e.command))) {
      // Taking the seat, handing it on or handing it back: no frame tells the session that left it.
      askSeat($, true)
    } else if (invokes(e.command, 'disconnect')) {
      const gen = generation
      const { value: session = '' } = await $.state.get(SESSION)
      if (!session || await sessionOf($, session) !== '' || gen !== generation) return result
      // The claim stays, since the module is still live for a later connect.
      await letGo($, holdName, stop())
      hold = { state: 'stopped', refusal: 'this session disconnected', remedy: 'run /2mw2lt:connect', at: (await $.clock.now()) / 1000 }
      await claim($, true).catch(() => undefined)
      await setSession($, '')
      await $.state.set(SEAT, '')
      await $.state.set(BULLETIN, '')
      await $.state.set(BULLETINS, [])
    }
    return result
  }).catch(($, e, next) => next(e))

  on('turn.start', async ($, e, next) => {
    if (e.agentId === undefined) {
      turnsShown++
      show($, { kind: 'turn', turn: { state: 'started', id: e.turnId } })
    }
    // A subagent's turn starts inside ours, and the run is the outer turn's.
    busyNow = true
    await $.state.set(BUSY, true)
    if (e.agentId === undefined) {
      await $.state.set(TURN, e.turnId)
      void tellTurn($)
    }
    if (e.agentId === undefined) await tellBulletins($).catch(err => debug($, `2mw2lt: the bulletin turn broke: ${String(err)}`))
    if (e.agentId === undefined) await tellStale($, e.turnId).catch(err => debug($, `2mw2lt: the installed plugin could not be read: ${String(err)}`))
    return next(e)
  })

  on('turn.complete', async ($, e, next) => {
    if (e.agentId === undefined) {                                 // a subagent's turn ends inside ours
      const command = stamping
      stamping = undefined
      streaming.end()
      turnsShown++
      show($, { kind: 'turn', turn: { state: 'completed', reason: surface.turnReason(e.reason) } })
      busyNow = false
      if (e.reason === 'aborted') mayWake = false
      await $.state.set(BUSY, false)
      await $.state.set(TURN, '')
      // The command's receipt goes first: the turn's end is told after it, and a lost tell leaves
      // only an id no stop matches.
      const receipt = command ? reportCommand($, command.session, command.act, e.reason === 'answer'
        ? { landed: 'completed' } : { refused: `the command's turn ended: ${e.reason}` }) : Promise.resolve()
      void receipt.finally(() => tellTurn($))
      echoing.length = 0                                           // an echo that never came is not the next run's
      if (stopping?.turn === e.turnId) stopping.ended()
      // A plugin reloaded in the turn changes the list.
      void tellCommands($, watched)
      // A turn dead on an API error (a 429) did not read its pointer, and sending it into the
      // same refusal would only be refused again. The frames stay pending, and the next one to
      // arrive is pointed afresh, which a pointer left outstanding would have blocked for good.
      if (e.reason === 'error') {
        await locked($, () => unpoint($))
        return next(e)
      }
      if ((await $.state.get(APPENDED)).value) $.clock.after(REPOINT_MS, () => { void repoint($).catch(() => undefined) })
      void checkBypass($).catch(err => debug($, `2mw2lt: the frames check broke: ${String(err)}`))
    }
    return next(e)
  })

  on('session.measure', async ($, e, next) => {
    const out = await next(e)
    await checkpointIfDue($, e.context.tokens, true).catch(err => debug($, `2mw2lt: the checkpoint check broke: ${String(err)}`))
    return out
  })

  // One long turn can run from well short of the point to compaction with no turn's end between,
  // so each of the main thread's requests is measured as it is answered. While the session is
  // watched, the main thread's text and thinking stream to the live view (#8282): each chunk is
  // passed on as it came, and nothing the mirror does reaches the turn. A piece is taken before it
  // is passed on, so its block is open before the engine can store the block's row. Offsets let a
  // watch begun mid-step join later blocks without treating a suffix as a beginning.
  on('turn.step', async function* ($, e, next) {
    if (e.agentId === undefined) streaming.begin(e.turnId, e.index)
    let timer: Timer | undefined
    const send = (stopped = false) => {
      timer = undefined
      if (e.agentId !== undefined || !watching) return
      try { for (const p of streaming.send(stopped)) show($, p) }
      catch (err) { debug($, `2mw2lt: the live view's stream broke: ${String(err)}`) }
    }
    const stream = next(e)
    try {
      for await (const c of stream) {
        if (e.agentId === undefined && (c.kind === 'text' || c.kind === 'thinking')) {
          try { if (streaming.take(c, watching) && !timer) timer = $.clock.after(STREAM_MS, send) }
          catch (err) { debug($, `2mw2lt: the live view's stream broke: ${String(err)}`) }
        }
        yield c
      }
    } finally {
      timer?.cancel()
      send(true)
    }
    const r = await stream.result
    if (e.agentId === undefined && r.usage) {
      await checkpointIfDue($, tokensOf(r.usage), false).catch(err => debug($, `2mw2lt: the checkpoint check broke: ${String(err)}`))
    }
    return r
  })

  on('session.compact', async ($, e, next) => {
    if (!root || e.trigger === 'precompute' || e.agentId !== undefined) return next(e)
    const { value: session = '' } = await $.state.get(SESSION)
    await locked($, () => $.state.set(WARNED, false))   // ordered with a check still in flight
    if (!session) return next(e)
    // The conversation's cache is spent here anyway: the new text is in place before the next request.
    await refreshSeat($, true).catch(err => debug($, `2mw2lt: the seat check broke: ${String(err)}`))
    const keep = await keepLine($, session)
    const compacted = await next({ ...e, instructions: [e.instructions, keep].filter(Boolean).join('\n') })
    return compacted
  }).catch(($, e, next) => next(e))

  // Every row the main conversation keeps, as stored, for the live view, its compaction's summary
  // and the desk prompts this module submits among them; the module's own appends are shown where
  // they are made. A submitted prompt's act is taken whether or not anyone watches.
  on('session.append', async ($, e, next) => {
    const stored = await next(e)
    if (stored.uuid === undefined || surface.ownNote(e)) return stored
    // A response row takes its streamed block's place, matched whether or not it is shown, so the
    // rows after it find theirs.
    const replaces = e.door === 'response' && e.agentId === undefined ? streaming.replaces(stored.message.content) : undefined
    let act = e.door === 'prompt' && surface.ours(e.origin) ? actOf(surface.firstText(stored.message.content)) : undefined
    // A desk command's echo row begins its turn's rows, which carry its act until the turn ends: the
    // answer's rows are the model's, and only that turn tells them apart (U0, finding 2).
    if (e.agentId === undefined) {
      const line = e.door === 'command' && surface.ours(e.origin) ? surface.commandLine(surface.firstText(stored.message.content)) : undefined
      const at = line === undefined ? -1 : echoing.findIndex(c => `/${c.name}` === line.split(' ')[0])
      if (at >= 0) stamping = echoing.splice(at, 1)[0]!
      // A person's own prompt, typed while the turn runs, is theirs: never the desk speaker's.
      if (act === undefined && !surface.person(e.origin)) act = stamping?.act
    }
    const payload = watching ? surface.eventOf(e, stored, act) : undefined
    if (payload?.kind === 'row' && replaces) payload.row.replaces = replaces
    if (payload) show($, payload)
    return stored
  }).catch(($, e, next) => next(e))

  // A desk command's note joins its own turn: appended as the engine dispatches the command, under
  // this module's origin, never before the run, which a busy session's running turn would read.
  on('prompt.submit', async ($, e, next) => {
    const refused = await proofRefusal($)
    if (refused) return { drop: refused }
    if (surface.person(e.origin)) mayWake = true
    if (isWake(e.origin, e.text)) {
      const why = await wakeRefusal($, e.turnId)
      return why === undefined ? next(e) : { drop: why }
    }
    const run = e.command && surface.ours(e.origin) ? runs.find(r => !r.fired && r.name === e.command!.name) : undefined
    if (run) {
      run.fired = true
      echoing.push({ act: run.act, session: run.session, name: run.name })
      if (echoing.length > ECHOING_KEPT) echoing.shift()
      await append($, run.note, run.act)
    }
    return next(e)
  }).catch(($, e, next) => next(e))

  // /clear ends this session id without a `session.start` for the next: the hold goes with the old
  // id, and the new id gets its claim here. rebrief.py sends the model to connect again.
  on('classic.SessionStart', async ($, e, next) => {
    if (root && e.source === 'clear') {
      await locked($, async () => {
        await $.state.set(PENDING, [])
        await $.state.set(INFORM, [])
        $.ui.status(undefined)
        await $.state.set(READ, [])                  // a fresh context has read nothing
        await $.state.set(WARNED, false)             // a fresh context is owed its own prompt
        await unpoint($)
      })
      hold = undefined                             // the new id holds nothing until it connects
      await claim($, true, e.session_id)
      askSeat($, true)
    }
    return next(e)
  }).catch(($, e, next) => next(e))

  // The seat's rulings, last in the system prompt, after the cache boundary. A teammate renders its
  // lead's prompt and holds no seat.
  on('prompt.compose', async ($, e, next) => {
    const composed = await next(e)
    if (modelProofCompose) {
      const { dir, launch } = modelProofCompose
      if (typeof e.model === 'string' && e.model) {
        await writeProofAtomic($, `${dir}/prompt-compose.json`, JSON.stringify({ launch, session: await $.session.id(), model: e.model }))
      } else debug($, '2mw2lt: model proof compose supplied no effective model')
    }
    teammate = e.traits.includes('teammate')
    if (teammate) return composed
    const sections = [...composed.sections]
    let added = false
    const { value: seat = '' } = await $.state.get(SEAT)
    if (seat) { sections.push({ id: SEAT_SECTION, text: seat, scope: 'session' as const }); added = true }
    const { value: bulletin = '' } = await $.state.get(BULLETIN)
    if (bulletin) { sections.push({ id: BULLETIN_SECTION, text: bulletin, scope: 'session' as const }); added = true }
    return added ? { sections } : composed
  }).catch(($, e, next) => next(e))

  // Stop the loop before anything else: the engine ends the child before this runs, and a loop
  // left going would spawn another mid-shutdown. All of it shares a 1.5 s bound, so the local
  // cleanup runs first and the let-go at the agent last: a door the agent waits on cannot cost
  // the claim its release, and a let-go that misses the bound falls to the agent's grace.
  on('session.end', async ($, e, next) => {
    const held = stop()
    await $.state.set(APPENDED, false)   // a turn ending now has nothing to be pointed again for
    if (e.reason !== 'clear') refresh?.cancel()
    if (root) await claim($, false, e.sessionId)
    // Not awaited: the hook's own bound ends here, and a let-go that outlives it falls to the
    // agent's grace, which is what it is for.
    void letGo($, holdName, held)
    return next(e)
  })
}
