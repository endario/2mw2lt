// What the module reads and writes as text: hold.py's frame lines, the frame recording, the
// fixed rows it may append, and the version floor. Nothing here touches `$`.

// Spelled with its extension: the console's tests load this file under Node, which resolves no bare import.
import { TOOLS } from './tools.ts'

export type Line = { id: string | null; seq?: number; kind: string; wakes: boolean; inform?: boolean; hold?: string; session?: string; why?: string; retry?: boolean; remedy?: string; superseded?: boolean }

export const POINTER_TOOL = 'mcp__2mw2lt__frames'
export const POINTER = `Call ${POINTER_TOOL}.`
export const CHECKPOINT = 'Compaction is near. Write your checkpoint with mcp__2mw2lt__checkpoint now.'
export const FLOOR = [2, 1, 289] as const

// What a hold that no retry outlives tells the session in a turn of its own (#6308): the refusal
// and its remedy, and the retire that may stand behind it, so the session exits or reconnects
// instead of going deaf until somebody types into it. The refusal a plugin hold re-arms for stays
// the module's alone (#5641).
export const refusalTurn = (why?: string, remedy?: string) =>
  `2mw2lt: this session's steering stream was refused for good${why ? `: ${why}` : ''}. ` +
  `If the seat retired this session, post any checkpoint due, run /2mw2lt:disconnect, and end the session; ` +
  `otherwise ${remedy || 'run /2mw2lt:connect'}.`

// The hold a session arms itself where the module cannot read its frames: Claude Code's own, as
// /2mw2lt:connect gives it for a session the plugin's module does not hold.
export const classicHold = (session: string) =>
  'ws="${STEERING_WORKSPACE:-$(dirname "$(git -C "${CLAUDE_PROJECT_DIR:-.}" rev-parse --path-format=absolute --git-common-dir)")}"; ' +
  `"\${STEERING_PYTHON:-python3}" "$ws/.claude/steering-launch.py" exec hold --until-event ${session}`

// Why the module stops holding a stream whose frames it cannot hand over (#11390): the model called
// the frames tool and no hook of this plugin answered it. A plugin seated above the person's (an
// organization's policy mod) continues the call past them, and nothing in a person's plugin can
// stand in front of it, so the stream goes to a hold that needs no hook.
export const BYPASS_WHY = 'the frames tool went unanswered: a plugin seated above this one passes its hooks by'

// What the session is told, in a turn of its own: its stream is let go, and the hold it arms itself.
export const bypassTurn = (session: string, recording = '', pending: readonly string[] = []) =>
  `2mw2lt: this session's frames cannot be read through mcp__2mw2lt__frames here: ${BYPASS_WHY}. ` +
  `The plugin has let go of the stream, so frames sent from now queue until you hold it. ` +
  (pending.length
    ? `Frames already handed to the plugin and still unread (${pending.join(', ')}) are lines of ${recording || 'its recording (hold.py --frame-path ' + session + ' names it)'}: read them there first, and acknowledge each envelope among them with ack.py. `
    : '') +
  `Arm the hold yourself with Bash run_in_background: true: ${classicHold(session)} ` +
  `When it exits, read every frame it printed, acknowledge each envelope with ack.py, and arm it again, as /2mw2lt:connect says for Claude Code without the plugin's module.`

// What the seat is told of it, by the session's own say.
export const bypassSay = (session: string, pending = 0) =>
  `2mw2lt: ${session} cannot read its frames through the plugin: ${BYPASS_WHY}. ` +
  `Its stream was let go, so frames sent to it from now queue rather than read as delivered; it was told to arm its own hold` +
  (pending ? `, and to read the ${pending} frame${pending === 1 ? '' : 's'} the plugin already held from its recording` : '') + '. (#11390)'

type ApiBlock = { type?: string; id?: string; name?: string; tool_use_id?: string; content?: unknown; text?: unknown }
type ApiMessage = { role?: string; content?: unknown }

// The provenance stamp every frames answer of this plugin carries. The claim id is the provider
// session's own, no credential: a process reading the transcript later needs no memory of the calls
// it answered, and a result from before results were stamped carries no such line.
export const FRAMES_RESULT_STAMP = '2mw2lt frames result'

export function stampFramesResult(text: string, claim: string): string {
  const stamp = `${FRAMES_RESULT_STAMP} ${JSON.stringify({ claim })}`
  return text ? `${text}\n\n${stamp}` : stamp
}

function resultText(content: unknown): string {
  if (typeof content === 'string') return content
  if (Array.isArray(content)) return content.map(resultText).filter(Boolean).join('\n')
  if (content && typeof content === 'object') {
    const block = content as { text?: unknown; content?: unknown }
    if (typeof block.text === 'string') return block.text
    if (block.content !== undefined) return resultText(block.content)
  }
  return ''
}

// Whether one frames tool_result carries this plugin's stamp, through the text shapes the API gives
// a result's content.
export function framesResultStamped(content: unknown): boolean {
  return resultText(content).split('\n').some(line => {
    const trimmed = line.trim()
    if (!trimmed.startsWith(`${FRAMES_RESULT_STAMP} `)) return false
    try {
      const stamp = JSON.parse(trimmed.slice(FRAMES_RESULT_STAMP.length + 1)) as { claim?: unknown }
      return typeof stamp.claim === 'string'
    } catch {
      return false
    }
  })
}

// The frames calls whose own results say they were answered past this plugin. The baseline is the
// calls already in the transcript when this hold started: pre-history it does not judge. After it,
// a result carrying the stamp was this plugin's, whichever process answered it and whether the
// baseline holds its call or not; one without the stamp was answered past the plugin.
export function unansweredFrames(messages: readonly ApiMessage[], baseline: ReadonlySet<string>, tool = POINTER_TOOL): string[] {
  const blocks = (m: ApiMessage): ApiBlock[] => Array.isArray(m.content) ? m.content as ApiBlock[] : []
  const results = new Map(messages.flatMap(m => blocks(m)
    .filter(b => b.type === 'tool_result' && b.tool_use_id)
    .map(b => [b.tool_use_id!, b.content] as const)))
  return messages.flatMap(m => m.role === 'assistant' ? blocks(m) : [])
    .filter(b => b.type === 'tool_use' && b.name === tool && b.id && !baseline.has(b.id) && results.has(b.id) && !framesResultStamped(results.get(b.id!)))
    .map(b => b.id!)
}

// The ids of every frames call the messages hold: the baseline a hold starts from.
export function framesCalls(messages: readonly ApiMessage[], tool = POINTER_TOOL): string[] {
  return messages.flatMap(m => m.role === 'assistant' && Array.isArray(m.content) ? m.content as ApiBlock[] : [])
    .filter(b => b.type === 'tool_use' && b.name === tool && b.id).map(b => b.id!)
}

// The checkpoint prompt goes this far along the way to the engine's auto-compact point, which its
// settings, the account and the model decide. It is not a share of the window: a session set to
// compact at 500k on a 1M model compacts at 47% of it. The window stands in only with auto-compaction off.
export const CHECKPOINT_AT = 0.85

// What a response was answered over: uncached, cache-written and cache-read input together, the
// figure the status line reports as the context's tokens.
export function tokensOf(u: { input_tokens?: number; cache_read_input_tokens?: number; cache_creation_input_tokens?: number }): number {
  return (u.input_tokens ?? 0) + (u.cache_read_input_tokens ?? 0) + (u.cache_creation_input_tokens ?? 0)
}

export function due(tokens: number | undefined, point: number | undefined): boolean {
  return tokens !== undefined && point !== undefined && point > 0 && tokens >= point * CHECKPOINT_AT
}

export function lines(buffer: string): { complete: Line[]; rest: string } {
  const parts = buffer.split('\n')
  const rest = parts.pop() ?? ''
  const complete: Line[] = []
  for (const raw of parts) {
    try {
      const l = JSON.parse(raw)
      if (l && typeof l.kind === 'string') complete.push(l)
    } catch { /* not a frame line */ }
  }
  return { complete, rest }
}

export function atLeast(version: string, floor: readonly number[] = FLOOR): boolean {
  const v = version.split(/[.\s-]/).slice(0, 3).map(Number)
  for (let i = 0; i < 3; i++) {
    const have = v[i] ?? 0, want = floor[i] ?? 0
    if (have !== want) return have > want
  }
  return true
}

// A version as dotted numbers, or null where it is not one: nothing is told against such a version,
// as current.py's `newer` reads none.
export function keyed(version: string): number[] | null {
  const parts = version.split('.')
  return parts.length && parts.every(p => /^\d+$/.test(p)) ? parts.map(Number) : null
}

// Whether `a` is newer than `b`: the same judgment current.py's `newer` makes.
export function newer(a: string, b: string): boolean {
  const x = keyed(a), y = keyed(b)
  if (!x || !y) return false
  for (let i = 0; i < Math.max(x.length, y.length); i++) {
    const have = x[i] ?? 0, want = y[i] ?? 0
    if (have !== want) return have > want
  }
  return false
}

// ---------------------------------------------------------------------------
// The installed plugin, against the one this process registered its tools from. A harness loads a
// plugin's module when the process starts and registers its tools then; a release that lands
// while a long-lived session runs has left them at the version they began on, and nothing said so
// (#11894). What is installed is read as the stable launcher reads it (steering/enroll/launch.py):
// the newest complete install the harness records.

// The id the harness records this plugin under.
export const PLUGIN_ID = '2mw2lt@2mw2lt'
export type Install = { path: string; version: string }

const bare = (path: string) => path.replace(/\/+$/, '')
const nameOf = (path: string) => bare(path).slice(bare(path).lastIndexOf('/') + 1)
const parentOf = (path: string) => bare(path).slice(0, bare(path).lastIndexOf('/'))
// How the launcher orders recorded installs: by the version each directory names, a part that is
// not a number sorting first.
const byDirectory = (a: Install, b: Install) => {
  const parts = (path: string) => nameOf(path).split('.').map(p => /^\d+$/.test(p) ? Number(p) : -1)
  const x = parts(a.path), y = parts(b.path)
  for (let i = 0; i < Math.max(x.length, y.length); i++) if (x[i] !== y[i]) return (y[i] ?? 0) - (x[i] ?? 0)
  return 0
}

// The installs the harness records for this plugin, newest first. Claude Code's record maps the id
// to its entries; ZCode's lists them, each with an `id`. An entry naming no install path is no
// install, and a record of another shape names none.
export function installs(doc: unknown): Install[] {
  const plugins = (doc as { plugins?: unknown } | null)?.plugins
  const entries = Array.isArray(plugins)
    ? plugins.filter(e => (e as { id?: unknown } | null)?.id === PLUGIN_ID)
    : plugins && typeof plugins === 'object' ? (plugins as Record<string, unknown>)[PLUGIN_ID] : undefined
  if (!Array.isArray(entries)) return []
  const found: Install[] = []
  for (const entry of entries as { installPath?: unknown }[]) {
    if (typeof entry?.installPath === 'string' && entry.installPath) found.push({ path: bare(entry.installPath), version: '' })
  }
  return found.sort(byDirectory)
}

// The install this process's pack is behind, if any: the newest complete recorded one whose
// manifest names a version newer than `loaded`. Nothing where the pack is still one a complete
// record names — another scope records it, and that scope's sessions load it again — and nothing
// where it is no recorded install's sibling: a checkout a session was started on is not moved by
// an install, and resuming it would load the same files.
export function behind(loaded: string, root: string, recorded: readonly Install[],
                       facts: (path: string) => { complete: boolean; version?: string }): Install | undefined {
  if (!loaded) return undefined
  const complete = recorded.filter(i => facts(i.path).complete)
  const newest = complete[0]
  if (!newest) return undefined
  const version = facts(newest.path).version
  if (!version || !newer(version, loaded)) return undefined
  const pack = bare(root)
  if (complete.some(i => i.path === pack)) return undefined
  if (!complete.some(i => parentOf(i.path) === parentOf(pack))) return undefined
  return { path: newest.path, version }
}

// ---------------------------------------------------------------------------
// Which tools differ between two packs. The engine lets a hooks module import only its own files,
// so the installed pack's definitions cannot be loaded as code; but its tools.ts holds every tool
// this pack registers as JSON after its export line (#12043), so it is read as data, and each tool
// is compared as its own whole definition. A pack from before tools.ts holds none to read.

export type ToolDiff = { changed: string[]; added: string[]; gone: string[]; alike?: boolean }
export type PackTools = { frames: string; checkpoint: string; seat: Map<string, string>; timer: Map<string, string> }
const TOOL_PREFIX = 'mcp__2mw2lt__'

// The tools a pack's tools.ts states, each as its definition's JSON; nothing where it states none.
export function packTools(source: string): PackTools | undefined {
  const at = /^export const TOOLS\b[^=\n]*= /m.exec(source)
  if (!at) return undefined
  let t: Record<string, unknown>
  try { t = JSON.parse(source.slice(at.index + at[0].length)) } catch { return undefined }
  const table = (v: unknown) => v !== null && typeof v === 'object' && !Array.isArray(v)
    ? new Map(Object.entries(v as Record<string, unknown>).map(([k, d]) => [k, JSON.stringify(d)])) : undefined
  const seat = table(t.seat), timer = table(t.timer)
  if (t.frames === undefined || t.checkpoint === undefined || !seat || !timer) return undefined
  return { frames: JSON.stringify(t.frames), checkpoint: JSON.stringify(t.checkpoint), seat, timer }
}

// Which tools differ between the pack this process loaded (`mine`) and the installed one
// (`theirs`), by the names the model calls them. Nothing read answers undefined.
export function toolDiff(mine: PackTools | undefined, theirs: PackTools | undefined): ToolDiff | undefined {
  if (!mine || !theirs) return undefined
  const out: ToolDiff = { changed: [], added: [], gone: [] }
  if (mine.frames !== theirs.frames) out.changed.push(`${TOOL_PREFIX}frames`)
  if (mine.checkpoint !== theirs.checkpoint) out.changed.push(`${TOOL_PREFIX}checkpoint`)
  for (const table of ['seat', 'timer'] as const) {
    const a = mine[table], b = theirs[table]
    for (const name of new Set([...a.keys(), ...b.keys()])) {
      const x = a.get(name), y = b.get(name)
      if (x === undefined) out.added.push(TOOL_PREFIX + name)
      else if (y === undefined) out.gone.push(TOOL_PREFIX + name)
      else if (x !== y) out.changed.push(TOOL_PREFIX + name)
    }
  }
  return out
}

// What differs between two packs' tools.ts as written: the tools whose definitions differ, and
// `alike` when the two files are the same text. Nothing read answers undefined.
export function packsDiff(mine: string, theirs: string): ToolDiff | undefined {
  const tools = toolDiff(packTools(mine), packTools(theirs))
  return tools === undefined ? undefined : { ...tools, alike: mine === theirs }
}

// What a session whose typed tools predate the installed plugin is told, once a turn for as long as
// it runs. The clients are named rather than a skill: a skill's text is the loaded pack's too, so
// the installed pack's skills directory is where their current words are.
export function staleTurn(loaded: string, installed: Install, tools: ToolDiff | undefined): string {
  const file = `${installed.path}/hooks/mod/tools.ts`
  const list = (xs: readonly string[]) => xs.join(', ')
  const differing = tools === undefined
    ? `Which of them differ could not be read from ${file}.`
    : tools.alike || (!tools.changed.length && !tools.added.length && !tools.gone.length)
      ? `The installed pack's tools.ts, where this pack states its tools, defines each of them as the loaded one's does.`
      : `Tools ${[tools.changed.length ? `whose own definitions differ: ${list(tools.changed)}` : '',
                          tools.added.length ? `new in ${installed.version}: ${list(tools.added)}` : '',
                          tools.gone.length ? `gone since ${loaded}: ${list(tools.gone)}` : ''].filter(Boolean).join('; ')}. `
        + `Their current definitions are in ${file}.`
  return `2mw2lt: this session's typed 2mw2lt tools are from plugin ${loaded}, and ${installed.version} is installed. `
    + `Claude Code registers a plugin's tools when a process loads it, so they stay ${loaded}'s until the session loads its plugins again: resume or restart it. `
    + `Until then, run the current verbs through the Python clients in Bash (verb.py, say.py, lease.py, checkpoint.py and timer.py under steering/enroll), `
    + `which take the installed plugin's code; their current words are in ${installed.path}/skills. `
    + differing
}

// The recording holds `data: {json}` lines. Every frame carries the daemon's `id`, which hold.py
// prints; return the pending ones verbatim and in order, with each envelope's ulid for ack.py and
// each say's id for hold.py --read-say, which settles it as this tool returns it (#7136). A
// `bulletin` frame's text is collected separately: it reaches the model as one appended message
// at a turn's start, never as the `frames` tool's result.
export function pick(recording: string, pending: readonly string[]): { text: string; envelopes: string[]; envelopeIds: string[]; says: string[]; bulletins: string[]; found: string[]; read: { directives: string[]; seatGeneration?: number; seatFrameId?: string } } {
  const want = new Set(pending)
  const out: string[] = []
  const envelopes: string[] = []
  const envelopeIds: string[] = []
  const says: string[] = []
  const bulletins: string[] = []
  const found: string[] = []
  const directives: string[] = []
  let seatGeneration: number | undefined
  let seatFrameId: string | undefined
  for (const raw of recording.split('\n')) {
    if (!raw.startsWith('data: ')) continue
    let f: { kind?: unknown; ulid?: unknown; id?: unknown; directive?: unknown; generation?: unknown; text?: unknown }
    try { f = JSON.parse(raw.slice(6)) } catch { continue }
    if (!f || typeof f.id !== 'string' || !want.has(f.id)) continue
    want.delete(f.id)
    found.push(f.id)
    out.push(raw.slice(6))
    if (f.kind === 'envelope' && typeof f.ulid === 'string') { envelopes.push(f.ulid); envelopeIds.push(f.id); directives.push(f.ulid) }
    // A seat relay of a member's request carries its own directive id and stays the seat read's,
    // as it always was; a plain say settles under its frame id, which is its directive row's, when
    // this tool returns it (#7136).
    if (f.kind === 'say' && typeof f.directive === 'string') directives.push(f.directive)
    if (f.kind === 'say' && typeof f.directive !== 'string') says.push(f.id)
    if (f.kind === 'bulletin' && typeof f.text === 'string') bulletins.push(f.text)
    if (f.kind === 'seat' && typeof f.generation === 'number' && Number.isSafeInteger(f.generation)) {
      seatGeneration = f.generation
      seatFrameId = f.id
    }
  }
  return { text: out.join('\n'), envelopes, envelopeIds, says, bulletins, found, read: { directives, ...(seatGeneration !== undefined ? { seatGeneration, seatFrameId } : {}) } }
}

// The bulletin changes one turn appends stay within the same 1024-byte budget a change frame is
// rendered under (the bulletin design §5): whole lines in order while they fit beside the
// overflow line they may need, counted in UTF-8 bytes as Go's capLines counts them.
export const BULLETIN_TURN_MAX = 1024
const utf8 = new TextEncoder()
export function capBulletin(texts: readonly string[], max = BULLETIN_TURN_MAX): string {
  const rows = texts.join('\n').split('\n')
  for (let n = rows.length; n >= 0; n--) {
    const parts = rows.slice(0, n)
    const rest = rows.length - n
    if (rest > 0) parts.push(`+${rest} more: bulletin.py read`)
    const out = parts.join('\n')
    if (utf8.encode(out).length <= max) return out
  }
  return ''
}

// A module line is sent to the agent's log in at most this many characters: the agent redacts what
// it is sent whole, and its scanner is paid by the byte (#10658).
export const MODULE_LINE_MAX = 8192
// moduleLine is a debug line as it is sent to the agent's log: whole where it is short, and its
// first MODULE_LINE_MAX characters and an ellipsis where it is not.
export function moduleLine(text: string): string {
  return text.length > MODULE_LINE_MAX ? `${text.slice(0, MODULE_LINE_MAX)}…` : text
}

// The section's first line names the head it was rendered at ("Bulletin r42: …"): the revision a
// fresh section holds every older change frame against.
export function sectionRevision(section: string): number | undefined {
  const m = /^Bulletin r(\d+):/.exec(section)
  return m ? Number(m[1]) : undefined
}

// How many ids of frames the model has read are kept to recognise a replay by.
export const READ_KEPT = 256

// Whether a frame that wakes the session earns a pointer: only one the `frames` tool can hand over
// (it finds frames by id) and that the session has neither been pointed at nor read. The stream
// reopens and the daemon replays frames it holds, so the same id arrives again and again.
export function owed(id: string | null, pending: readonly string[], read: readonly string[]): id is string {
  return id !== null && !pending.includes(id) && !read.includes(id)
}

export function pointing(pending: readonly string[], inform: readonly string[]): string[] {
  return pending.filter(id => !inform.includes(id))
}

// The frames a read holds pending that its recording does not: the ledger and the recording
// disagree, and the pointer at one wakes the session for what it cannot be shown (#13367).
export const lacking = (pending: readonly string[], found: readonly string[]): string[] =>
  pending.filter(id => !found.includes(id))

// What the frames tool says of them, in place of "Nothing is waiting.": those asked for again now,
// those not asked for on a call with no time to say where it took the record, and those still
// missing after one ask.
export function unrecorded(fresh: readonly string[], stale: readonly string[], held = true): string {
  const out: string[] = []
  const one = (ids: readonly string[]) => ids.length === 1
  if (fresh.length) {
    out.push(`${fresh.length} frame${one(fresh) ? '' : 's'} the plugin holds pending ${one(fresh) ? 'is' : 'are'} not in its recording (${fresh.join(', ')}): ` +
      'the ledger and the recording disagree. ' + (held
        ? 'The stream is held again, so that what is still unsettled is sent again: call frames again.'
        : `This call could not say where it took the record, so the stream is not held again yet: call frames again, and that call holds ${one(fresh) ? 'it' : 'them'} again.`))
  }
  if (stale.length) {
    const them = one(stale) ? 'it' : 'them'
    out.push(`Still not in its recording after being asked for again (${stale.join(', ')}): the new hold may not have been handed ${them} yet, and nothing here can show ${them}.`)
  }
  return out.join('\n')
}

export function quiet(n: number): string | undefined {
  return n > 0 ? `2mw2lt · ${n} quiet updates` : undefined
}

export function framesEntry(agentId: string | undefined, origin: string): boolean {
  return agentId === undefined && origin === 'engine'
}

// lease.py preserves a superseded generation inside its holder wrapper, but reports an expired one
// as the Refused form itself. Only those native forms make their returned seat notice obsolete.
export function obsoleteSeatRefusal(deny: string): boolean {
  return /^(?:refused: this session does not hold the seat \(refused \(\d+\): seat-generation-stale(?: \[[^\]\r\n]+\])?(?: request [^\s)\r\n]+)?\)|refused: refused \(\d+\): seat-lapsed(?: \[[^\]\r\n]+\])?(?: request [^\s\r\n]+)?)$/.test(deny)
}

// That a Bash command runs the named client: an interpreter on a path ending <dir>/<name>.py,
// steering/enroll by default, or through the workspace's stable launcher (`steering-launch.py exec
// <name>`, which runs steering/enroll/<name>.py), and not for its help. The interpreter is python,
// python3 or python3.N, bare or by an absolute path, or the STEERING_PYTHON the skills print
// (#10540). A read of the file (cat, grep) is not a run.
export function invokes(command: string, name: string, dir = 'steering/enroll'): boolean {
  const py = 'python(?:3(?:\\.\\d+)?)?'
  const interpreter = `(?:"[^"\\n]*/${py}"|(?:[^\\s"';&|()]*/)?${py}|"?\\$\\{STEERING_PYTHON(?::-[^}\\n]*)?\\}"?|"?\\$STEERING_PYTHON\\b"?)`
  // A path is a bare word, or a double-quoted argument that may hold spaces and a quoted
  // command substitution of its own ("$(dirname "$x")/steering/enroll/connect.py").
  const at = (file: string) => `(?:"[^\\n]*?${file}"|[^\\s";&|]*${file})`
  const launched = dir === 'steering/enroll' ? `|${at('/\\.claude/steering-launch\\.py')}\\s+exec\\s+${name}` : ''
  const run = new RegExp(`(?:^|[\\s;&|(])${interpreter}\\s+(?:${at(`${dir}/${name}\\.py`)}${launched})(?=[\\s;&|)]|$)([^;&|\\n]*)`, 'g')
  for (const m of command.matchAll(run)) if (!/(^|\s)(--help|-h)(\s|$)/.test(m[1] ?? '')) return true
  return false
}

// The enrolment lifecycle verbs (#3342): a subagent presents its parent's credential — the harness
// hands its provider session id down — so its connect would mint nothing of its own and its
// disconnect would end the parent's enrolment. Which verb a command runs, or None: announce rides
// verb.py, and the other verb.py subcommands move the board, not the enrolment.
export function lifecycle(command: string): string | null {
  for (const name of ['connect', 'disconnect', 'checkpoint', 'ack', 'say'])
    if (invokes(command, name)) return name
  if (invokes(command, 'verb') && /(?:\bverb\.py"?|\bexec\s+verb)\s+announce\b/.test(command)) return 'announce'
  return null
}

// The seat's section (#4551 step 3): the knowledge's standing rulings, which seat_section.py composes for a
// session that holds the seat. It is a `session` section: after the boundary shared across
// organizations, and still in this session's own cached prefix, so it changes only when the seat does,
// or where the module may refresh it (`refresh`): the text from 0, nothing from 1, and what the
// session already had from anything else, a door that did not answer included.
export const SEAT_SECTION = '2mw2lt:seat'
export const BULLETIN_SECTION = '2mw2lt:bulletin'
export function nextSeat(was: string, code: number, stdout: string, refresh: boolean): string {
  if (code === 1) return ''
  if (code !== 0) return was
  return refresh || !was ? stdout.trim() : was
}

// The hold lines that may mean the seat changed hands: the seat frame itself, and for a holder a
// kick (only the holder is kicked) or a say (how the daemon tells a holder the seat was taken).
export function asksSeat(kind: string): boolean {
  return kind === 'seat' || kind === 'kick' || kind === 'say'
}

// The seat's lease verbs as typed tools (#4551 step 2). Each is a thin wrapper over the Python
// client: a `say` line or a body for lease.py, or card.py's argv, with `@lease` where the token
// goes. The module never holds the token; the client fills it from the store.
export type SeatCall = { client: 'say'; stdin: string } | { client: 'reply'; stdin: string } | { client: 'post'; path: string; stdin: string } | { client: 'card'; argv: string[] }
// `max` is the bound the door's own validation holds the field to, told here in characters so a
// call over it is refused at the tool, naming the field the model wrote, never the wire name
// Go's body gives it (#9362); `maxBytes` is the same for a door that bounds the field's UTF-8 bytes.
type Field = { type: 'string' | 'integer' | 'boolean' | 'array'; description: string; word?: boolean; lines?: boolean; encode?: 'verbatim' | 'labels'; enum?: string[]; max?: number; maxBytes?: number }

// Every tool is data in tools.ts (#12043), which the Codex plugin's frames server reads too, so a
// call is built and refused by reading it rather than by code of its own. A condition is a field's
// name, true when the field is given and not blank; `{ any: [...] }`, when one of them is; or an
// object whose fields must hold exactly those values. A piece is literal text, a field's value
// ('' when absent), `$if` with what follows when its condition holds or fails, `$join` of pieces
// as one, `$spread` of a list field's items, or `$lines`: each non-blank line of a field after
// its prefix. A verb line is its pieces joined; an argv is its pieces as they stand. A JSON body
// is its template with each `$field` filled, as text where the field is a string, and a key whose
// field is absent left out.
export type Cond = string | { any: string[] } | { [field: string]: string | number | boolean }
export type Piece = string | { $field: string } | { $if: Cond; then: Piece[]; else?: Piece[] } | { $join: Piece[] }
  | { $spread: string } | { $lines: string; prefix: string }
type Template = string | number | boolean | null | Template[] | { [key: string]: Template }
// A rule refuses a call whose `when` holds (always, when it names none), whose `need` fails (as it does
// when it names none) and whose `forbid` names a field the call carries at all, blank or not (as it does
// when it names none): a field the rule forbids is refused, never dropped from the call.
type Rule = { when?: Cond; need?: Cond; forbid?: Cond; refused: string }
// `readOnly` marks a tool that changes nothing, which Codex's approval lets through unasked.
type Fields = { description: string; fields: Record<string, Field>; required: string[]; oneOf?: string[]; rules?: Rule[]; readOnly?: boolean }
type SeatTool = Fields & { call: { client: 'say'; line: Piece[] } | { client: 'reply'; json: Template } | { client: 'card'; argv: Piece[] } }
type TimerTool = Fields & { call: { argv: Piece[]; json?: Template } }
type Schema = { type: 'object'; properties: Record<string, unknown>; required?: string[]; additionalProperties: boolean }
export type ToolTable = { frames: { description: string; inputSchema: Schema }; checkpoint: { description: string; inputSchema: Schema };
                          seat: Record<string, SeatTool>; timer: Record<string, TimerTool> }

export const SEAT_TOOLS = TOOLS.seat
export const TIMER_TOOLS = TOOLS.timer
// The `frames` tool and the checkpoint tool, as this pack registers them.
export const FRAMES_TOOL = TOOLS.frames
export const CHECKPOINT_TOOL = TOOLS.checkpoint

type Args = Record<string, unknown>
const given = (a: Args, k: string) => a[k] !== undefined && a[k] !== null
const present = (a: Args, k: string) => given(a, k) && String(a[k]).trim() !== ''

// Whether the call carries a field c names, by key alone: a blank value is carried, and refused, too.
function carries(c: Cond, a: Args): boolean {
  if (typeof c === 'string') return a[c] !== undefined
  if (Array.isArray(c.any)) return c.any.some(k => a[k] !== undefined)
  return holds(c, a)
}

export function holds(c: Cond, a: Args): boolean {
  if (typeof c === 'string') return present(a, c)
  if (Array.isArray(c.any)) return c.any.some(k => present(a, k))
  return Object.entries(c).every(([k, v]) => a[k] === v)
}

export function pieces(ps: Piece[], a: Args): string[] {
  return ps.flatMap((p): string[] => typeof p === 'string' ? [p]
    : '$field' in p ? [given(a, p.$field) ? String(a[p.$field]) : '']
    : '$if' in p ? pieces(holds(p.$if, a) ? p.then : p.else ?? [], a)
    : '$join' in p ? [pieces(p.$join, a).join('')]
    : '$spread' in p ? ((a[p.$spread] as unknown[] | undefined) ?? []).map(String)
    : String(a[p.$lines] ?? '').split('\n').filter(Boolean).map(l => p.prefix + l))
}

function filled(t: Template, a: Args, fields: Record<string, Field>): Template | undefined {
  if (Array.isArray(t)) return t.map(x => filled(x, a, fields)).filter((x): x is Template => x !== undefined)
  if (t === null || typeof t !== 'object') return t
  if (typeof t.$field === 'string') {
    const k = t.$field
    return !given(a, k) ? undefined : fields[k]?.type === 'string' ? String(a[k]) : a[k] as Template
  }
  const out: { [key: string]: Template } = {}
  for (const [k, v] of Object.entries(t)) {
    const x = filled(v, a, fields)
    if (x !== undefined) out[k] = x
  }
  return out
}

export function seatSchema(name: string) {
  const t = SEAT_TOOLS[name]!
  return schemaOf(t)
}

const schemaOf = (t: { fields: Record<string, Field>; required: string[] }) => ({
  type: 'object' as const,
  properties: Object.fromEntries(Object.entries(t.fields).map(([k, f]) =>
    [k, { type: f.type, description: f.description, ...(f.enum ? { enum: f.enum } : {}), ...(f.max ?? f.maxBytes ? { maxLength: f.max ?? f.maxBytes } : {}),
          ...(f.type === 'array' ? { items: { type: 'string' } } : {}) }])),
  required: t.required, additionalProperties: false,
})

// What one call sends, or why it is refused. A control character could end the verb line and start
// another, and a word field with a space would shift every field after it. A field that keeps its
// lines is one a line inside can move nothing after: the verb's last, which lease.py reads to the
// end of stdin, or one carried in a JSON body, which escapes it (#12479). There only a newline and
// a tab pass.
const CONTROL = /[\u0000-\u001f\u007f]/
const CONTROL_BUT_LINES = /[\u0000-\u0008\u000b-\u001f\u007f]/
const CONTROL_UNENCODABLE = /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/
// Half a UTF-16 pair, which a JSON string can carry and no UTF-8 can.
const LONE_SURROGATE = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/
function judge(name: string, t: Fields, args: Args): true | { refused: string } {
  for (const k of t.required) if (args[k] === undefined || args[k] === '') return { refused: `${k} is required` }
  if (t.oneOf && t.oneOf.filter(k => args[k] !== undefined && args[k] !== '').length !== 1) return { refused: `${name} takes one of ${t.oneOf.join(' or ')}` }
  for (const [k, v] of Object.entries(args)) {
    const f = t.fields[k]
    if (!f) return { refused: `${name} takes no ${k}` }
    const values = Array.isArray(v) ? v : [v]
    for (const x of values) {
      const s = String(x)
      if (LONE_SURROGATE.test(s)) return { refused: `${k} is not well-formed text` }
      if (f.encode && CONTROL_UNENCODABLE.test(s)) return { refused: `${k} carries a control character other than a newline, a tab or a carriage return` }
      if (!f.encode && (f.lines ? CONTROL_BUT_LINES : CONTROL).test(s)) return { refused: f.lines ? `${k} carries a control character other than a newline or a tab` : `${k} carries a control character or a newline` }
      if ((f.word || f.type === 'array') && (/\s/.test(s) || s === '')) return { refused: `${k} is one word` }
      if (f.max && [...s].length > f.max) return { refused: `${k} is at most ${f.max} characters` }
      if (f.maxBytes && utf8.encode(s).length > f.maxBytes) return { refused: `${k} is at most ${f.maxBytes} bytes` }
    }
    if (f.enum && !f.enum.includes(String(v))) return { refused: `${k} is one of ${f.enum.join(', ')}` }
    if (f.type === 'integer' && !Number.isInteger(v)) return { refused: `${k} is a whole number` }
  }
  for (const r of t.rules ?? []) {
    if ((r.when === undefined || holds(r.when, args)) && (r.need === undefined || !holds(r.need, args))
      && (r.forbid === undefined || carries(r.forbid, args))) return { refused: r.refused }
  }
  return true
}

// A field pasted into the middle of a sentence, percent-encoded as lease.py decodes it: its line
// breaks, tabs and the spaces `because` touches, and for a verbatim one its own % and end spaces too.
const broken = (s: string) => s.replace(/\r/g, '%0D').replace(/\n/g, '%0A').replace(/\t/g, '%09').replace(/ (?=because)|(?<=because) /g, '%20')
function encoded(s: string, how: 'verbatim' | 'labels'): string {
  if (how === 'verbatim') return broken(s.replace(/%/g, '%25')).replace(/^ +| +$/g, m => '%20'.repeat(m.length))
  // Each label apart, its % standing since its writer encodes the separators; no space stands before
  // one that opens with `because`, where the sentence would end the labels.
  return s.split(';').map(l => broken(l.trim())).map((l, i) => i === 0 ? l : (l.startsWith('because') ? ';' : '; ') + l).join('')
}

export function seatCall(name: string, args: Args): SeatCall | { refused: string } {
  const t = SEAT_TOOLS[name]
  if (!t) return { refused: `no seat tool ${name}` }
  const j = judge(name, t, args)
  if (j !== true) return j
  const c = t.call
  const sent = () => Object.fromEntries(Object.entries(args).map(([k, v]) => {
    const how = t.fields[k]?.encode
    return [k, how ? encoded(String(v), how) : v]
  })) as Args
  return c.client === 'say' ? { client: 'say', stdin: pieces(c.line, sent()).join('') }
    : c.client === 'reply' ? { client: 'reply', stdin: JSON.stringify(filled(c.json, args, t.fields)) }
    : { client: 'card', argv: pieces(c.argv, args) }
}

// lease.py prints this as its last line when a send may have been registered: the same line goes
// again under the id, and the door answers it from its record.
export function resendId(stdout: string): string | null {
  const m = /resend with --retry=([A-Za-z0-9-]+)\s*$/.exec(stdout)
  return m ? m[1]! : null
}

// Why a seat tool's call, or the checkpoint tool's, is refused at its entry, or null to send it. A subagent's call, another
// plugin's, and one the session's permission settings do not allow outright are refused: the
// plugin answers above the permission system and cannot show its dialog (doc 175 §8).
export type Entry = { own: string; verbs: string; client: string }
export const SEAT_ENTRY: Entry = { own: "a seat verb is the brain's own", verbs: "the seat's verbs", client: 'lease.py' }
export const CHECKPOINT_ENTRY: Entry = { own: "a checkpoint is the session's own", verbs: 'the checkpoint tool', client: 'checkpoint.py' }
export function entryRefusal(agentId: string | undefined, origin: string, tool: string,
                             check: { decision: 'allow' | 'ask' | 'deny'; reason?: string }, entry: Entry = SEAT_ENTRY): string | null {
  if (agentId !== undefined) return `refused: ${entry.own}, never a subagent's.`
  if (origin !== 'engine') return `refused: ${origin} may not call ${entry.verbs}.`
  if (check.decision === 'allow') return null
  return `refused: ${check.reason ?? `this session's permission settings ${check.decision === 'ask' ? 'ask before' : 'deny'} ${tool}`}. `
    + `The plugin cannot show the permission dialog; run the same verb through ${entry.client} in Bash, where it applies.`
}

// The checkpoint tool (#6324): checkpoint.py's arguments, the text for its stdin and the lessons
// for its --learned-file, or why the call is refused. checkpoint.py judges the text and the lessons.
export const CHECKPOINT_BOUNDARIES = (CHECKPOINT_TOOL.inputSchema.properties.boundary as { enum: string[] }).enum
export function checkpointCall(args: Record<string, unknown>): { boundary: string; text: string; learned?: string; mirror?: string; card?: string } | { refused: string } {
  for (const k of Object.keys(args)) if (!['boundary', 'text', 'learned', 'mirror', 'card'].includes(k)) return { refused: `checkpoint takes no ${k}` }
  const { boundary, text, learned, mirror, card } = args
  if (typeof boundary !== 'string' || !CHECKPOINT_BOUNDARIES.includes(boundary)) return { refused: `boundary is one of ${CHECKPOINT_BOUNDARIES.join(', ')}` }
  if (typeof text !== 'string' || text === '') return { refused: 'text is required' }
  if (learned !== undefined && !Array.isArray(learned)) return { refused: 'learned is a list' }
  if (mirror !== undefined && (typeof mirror !== 'string' || mirror === '')) return { refused: 'mirror is a URL' }
  if (card !== undefined && (typeof card !== 'string' || !/^[0-9a-f]{1,24}$/.test(card))) return { refused: 'card is the wire id of the card the checkpoint names, or a unique prefix of one' }
  return { boundary, text, ...(learned !== undefined ? { learned: JSON.stringify(learned) } : {}), ...(mirror !== undefined ? { mirror } : {}), ...(card !== undefined ? { card } : {}) }
}

// The brain's timers as typed tools (#8143): every session's own — the seat's or a worker's — over
// the same timer.py the CLI is, on the enrolment's own credential. A tool builds the JSON the CLI's
// --json-file takes and carries it on stdin, so a timer's text never touches a shell; timer.py
// judges the shape again at the door, and refuses here first only what needs no send to see. This
// build has at and after timers only — cron, conditions, move and re-address are not implemented.
export type TimerCall = { argv: string[]; stdin?: string }

export function timerSchema(name: string) {
  return schemaOf(TIMER_TOOLS[name]!)
}

export function timerCall(name: string, args: Record<string, unknown>): TimerCall | { refused: string } {
  const t = TIMER_TOOLS[name]
  if (!t) return { refused: `no timer tool ${name}` }
  const j = judge(name, t, args)
  if (j !== true) return j
  return { argv: pieces(t.call.argv, args), ...(t.call.json !== undefined ? { stdin: JSON.stringify(filled(t.call.json, args, t.fields)) } : {}) }
}

export const TIMER_ENTRY: Entry = { own: "a timer verb is the session's own", verbs: 'the timer tools', client: 'timer.py' }

// A hold's retry wait: full jitter over the rung, so a fleet whose holds ended together returns spread
// across it, and never zero, so a retry never runs within the turn of the end it answers (#13080).
export const retryDelay = (wait: number, random: () => number = Math.random) => 1 + Math.floor(random() * wait)
