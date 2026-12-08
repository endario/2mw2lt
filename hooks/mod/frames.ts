// What the module reads and writes as text: hold.py's frame lines, the frame recording, the
// fixed rows it may append, and the version floor. Nothing here touches `$`.

export type Line = { id: string | null; seq?: number; kind: string; wakes: boolean; inform?: boolean; hold?: string; session?: string; why?: string; retry?: boolean; remedy?: string }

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
// so the installed pack's definitions cannot be loaded as code; read as the text of its frames.ts,
// they still say which tools' own definitions differ. Every tool this pack registers is stated in
// that one file (a pack from before this change states its frames tool in register.ts, so nothing
// is claimed of that tool for it), each as its own text: a change made through a helper or a
// constant that entries share differs in no entry, and is not claimed.

export type ToolDiff = { changed: string[]; added: string[]; gone: string[]; alike?: boolean }
type Table = { whole: string; entries: Map<string, string> | undefined }
export type PackTools = { frames?: string; checkpoint?: string; seat?: Table; timer?: Table }
const TOOL_PREFIX = 'mcp__2mw2lt__'

// A const's object literal as the source wrote it: from its export line to the `}` that ends it at
// the margin, or the export line alone where it is written on one line. Nothing where there is none.
function blockOf(source: string, name: string): string | undefined {
  const lines = source.split('\n')
  const at = lines.findIndex(l => new RegExp(`^export const ${name}\\b`).test(l))
  if (at < 0) return undefined
  if (!lines[at]!.endsWith('{')) return lines[at]
  const end = lines.findIndex((l, i) => i > at && l.startsWith('}'))
  return end < 0 ? undefined : lines.slice(at, end + 1).join('\n')
}

// A table's entries by key: one begins at each line of the table's first indent that is `<key>: {`
// and nothing else, and runs to the next. Nothing where the table is not written so, and the whole
// table is compared in its place.
function entriesOf(whole: string): Map<string, string> | undefined {
  const lines = whole.split('\n').slice(1, -1)
  const unit = lines.find(l => l.trim() !== '')?.match(/^\s*/)?.[0]
  if (!unit) return undefined
  const out = new Map<string, string>()
  let key: string | undefined
  const held: string[] = []
  const start = (l: string) => {
    const rest = l.startsWith(unit) && !l.startsWith(`${unit} `) && !l.startsWith(`${unit}\t`) ? l.slice(unit.length) : ''
    const m = /^(\S.*):\s*\{\s*$/.exec(rest)
    if (!m) return undefined
    return m[1]!.replace(/^(['"])(.*)\1$/, '$2')
  }
  for (const l of lines) {
    const began = start(l)
    if (began !== undefined) {
      if (key !== undefined) out.set(key, held.join('\n'))
      key = began
      held.length = 0
    }
    if (key !== undefined) held.push(l)
  }
  if (key !== undefined) out.set(key, held.join('\n'))
  return out.size ? out : undefined
}

const tableOf = (source: string, name: string): Table | undefined => {
  const whole = blockOf(source, name)
  return whole === undefined ? undefined : { whole, entries: entriesOf(whole) }
}

// The tools a pack's frames.ts states: each tool's own definition, as the source wrote it.
export function packTools(source: string): PackTools {
  return { frames: blockOf(source, 'FRAMES_TOOL'), checkpoint: blockOf(source, 'CHECKPOINT_TOOL'),
           seat: tableOf(source, 'SEAT_TOOLS'), timer: tableOf(source, 'TIMER_TOOLS') }
}

// Which tools differ between the pack this process loaded (`mine`) and the installed one
// (`theirs`), by the names the model calls them. Only what both packs state in the same place is
// compared: a tool one pack's file does not hold where the other's does was moved, not added or
// gone, and is not claimed. A table that does not split into entries on both sides is compared
// whole, under its own name. Nothing read answers undefined.
export function toolDiff(mine: PackTools, theirs: PackTools): ToolDiff | undefined {
  const out: ToolDiff = { changed: [], added: [], gone: [] }
  let read = 0
  const both = (name: string, a: string | undefined, b: string | undefined) => {
    if (a === undefined || b === undefined) return
    read++
    if (a !== b) out.changed.push(name)
  }
  both(`${TOOL_PREFIX}frames`, mine.frames, theirs.frames)
  both(`${TOOL_PREFIX}checkpoint`, mine.checkpoint, theirs.checkpoint)
  for (const [table, label] of [['seat', "the seat's tools"], ['timer', "the timer's tools"]] as const) {
    const a = mine[table], b = theirs[table]
    if (!a || !b) continue
    if (!a.entries || !b.entries) { both(label, a.whole, b.whole); continue }
    for (const name of new Set([...a.entries.keys(), ...b.entries.keys()])) {
      const x = a.entries.get(name), y = b.entries.get(name)
      if (x === undefined) { read++; out.added.push(TOOL_PREFIX + name) }
      else if (y === undefined) { read++; out.gone.push(TOOL_PREFIX + name) }
      else both(TOOL_PREFIX + name, x, y)
    }
  }
  return read ? out : undefined
}

// What differs between two packs' frames.ts as written: the tools whose own definitions differ,
// and `alike` when the two files are the same text, in which case no definition stated there does.
// Nothing read answers undefined.
export function packsDiff(mine: string, theirs: string): ToolDiff | undefined {
  const tools = toolDiff(packTools(mine), packTools(theirs))
  return tools === undefined ? undefined : { ...tools, alike: mine === theirs }
}

// What a session whose typed tools predate the installed plugin is told, once a turn for as long as
// it runs. The clients are named rather than a skill: a skill's text is the loaded pack's too, so
// the installed pack's skills directory is where their current words are.
export function staleTurn(loaded: string, installed: Install, tools: ToolDiff | undefined): string {
  const file = `${installed.path}/hooks/mod/frames.ts`
  const list = (xs: readonly string[]) => xs.join(', ')
  const differing = tools === undefined
    ? `Which of them differ could not be read from ${file}.`
    : tools.alike
      ? `The installed pack's frames.ts, where this pack states its tools, is the same text as the loaded one's, so no definition stated there differs.`
      : !tools.changed.length && !tools.added.length && !tools.gone.length
        ? `No one tool's own definition differs, though the installed pack's frames.ts does: each entry is compared as its own text, so a change made through a helper or a constant that entries share shows in none. Read ${file} before trusting a schema.`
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
// Go's body gives it (#9362).
type Field = { type: 'string' | 'integer' | 'boolean' | 'array'; description: string; word?: boolean; lines?: boolean; enum?: string[]; max?: number }
type SeatTool = { description: string; fields: Record<string, Field>; required: string[]; oneOf?: string[]; refuse?: (a: Record<string, unknown>) => string | null; build: (a: Record<string, unknown>) => SeatCall }

const str = (a: Record<string, unknown>, k: string) => String(a[k] ?? '')
const word = (description: string): Field => ({ type: 'string', description, word: true })
const text = (description: string): Field => ({ type: 'string', description })
// A field that keeps its lines: the client reads stdin whole as one verb, so a newline is text.
const paragraphs = (description: string): Field => ({ type: 'string', description, lines: true })

export const SEAT_TOOLS: Record<string, SeatTool> = {
  relay: {
    description: 'The seat, or a goal\'s steward for a session its launches started: relay a directive to a session. The daemon frames the seat\'s as on the owner\'s behalf, and a steward\'s as its own, within the seat\'s bounds.',
    fields: { to: word('The session to direct.'), epoch: { type: 'integer', description: 'The session\'s enrolment epoch, when it must be that one.' }, checkpoint: word('A checkpoint\'s id, when the session takes over from it: the daemon hands it the checkpoint\'s text after the directive, so do not paste the text.'), text: paragraphs('The directive, naming the card. Paragraphs and lists keep their lines, and the session reads it as markdown.') },
    required: ['to', 'text'],
    build: a => ({ client: 'say', stdin: `relay: token @lease to ${str(a, 'to')}${a.epoch !== undefined ? `@${str(a, 'epoch')}` : ''}${a.checkpoint !== undefined ? ` checkpoint ${str(a, 'checkpoint')}` : ''} ${str(a, 'text')}` }),
  },
  dispose: {
    description: 'Seat only: close one of the brain\'s Needs You rows, with a reason the owner can read.',
    fields: { item: word('The row\'s id.'), reason: text('Why it is closed.') },
    required: ['item', 'reason'],
    build: a => ({ client: 'say', stdin: `dispose: token @lease ${str(a, 'item')} ${str(a, 'reason')}` }),
  },
  'out-of-band': {
    description: 'Seat only: record on one of the owner\'s Needs You rows the answer the owner gave somewhere else (#6325). The row closes as the owner\'s answer relayed by you — a ruling on their behalf, theirs to acknowledge or correct, never a seat dismissal — and the session that raised it is told, so it does not wait on a row nobody will answer. An ask is refused: the owner answers it in the desk.',
    fields: { item: word('The row\'s id.'), channel: text('Where the owner gave the answer, and when: such as "the owner\'s chat, 2026-10-13T13:20Z".'), words: text('The owner\'s decision as they gave it.') },
    required: ['item', 'channel', 'words'],
    build: a => ({ client: 'say', stdin: `out-of-band: token @lease ${str(a, 'item')} via ${str(a, 'channel')}: ${str(a, 'words')}` }),
  },
  retire: {
    description: 'The seat, or a goal\'s steward for a session its launches started: retire a session, ending its process and its enrolment. Refused while it has unpublished work. The line is the Go form, `retire: <session> because <reason>`, so the reason is required; the incumbent\'s `on <node>` form is not one this client sends.',
    fields: { worker: word('The worker\'s session.'), reason: text('Why it is retired.') },
    required: ['worker', 'reason'],
    build: a => ({ client: 'say', stdin: `retire: token @lease ${str(a, 'worker')} because ${str(a, 'reason')}` }),
  },
  wake: {
    description: 'The seat, or a goal\'s steward for a session its launches started: wake a session that has gone dark.',
    fields: { target: word('The session to wake.'), reason: text('Why.') },
    required: ['target', 'reason'],
    build: a => ({ client: 'say', stdin: `wake: token @lease ${str(a, 'target')} because ${str(a, 'reason')}` }),
  },
  respond: {
    description: 'Seat only: answer the dialog a session waits at, the one its Needs You row names (doc 212). allow lets a shell command run once, never always, given whole in command exactly as the dialog shows it: allow what the session\'s card plainly needs and least privilege covers; deny refuses the call with your reason as its message and the turn goes on; esc refuses it and ends the turn; answer chooses a question\'s drawn options, one label per question in the order asked. Promote what is the owner\'s to decide: irreversible, security-sensitive or outward-facing.',
    fields: { session: word('The session waiting at the dialog.'), need: word('The Needs You row\'s id that names the dialog.'),
              choice: { type: 'string', enum: ['allow', 'deny', 'esc', 'answer'], description: 'What you answer.' },
              labels: text('For answer: the chosen option labels as the question drew them, one per question in order, separated by "; ". A label carrying the sentence\'s own separators writes them percent-encoded: ";" as %3B, a space "because" touches as %20, "%" as %25.'),
              command: text('For allow: the shell command, byte for byte as the dialog shows it; the session\'s hook allows the call only when it runs exactly this. A space "because" touches writes %20, whitespace at either end %20, %09, %0A or %0D, and "%" writes %25.'),
              reason: text('Why: the session reads it with a deny, and the act keeps it with an allow for the owner to audit.') },
    required: ['session', 'need', 'choice', 'reason'],
    refuse: a => (a.choice === 'answer') !== (a.labels !== undefined && str(a, 'labels').trim() !== '') ? 'labels go with answer, and only with answer'
      : (a.choice === 'allow') !== (a.command !== undefined && str(a, 'command') !== '') ? 'a command goes with allow, and only with allow' : null,
    build: a => ({ client: 'say', stdin: `respond: token @lease ${str(a, 'session')} ${str(a, 'need')} ${str(a, 'choice')}${a.choice === 'answer' ? ` ${str(a, 'labels')}` : a.choice === 'allow' ? ` ${str(a, 'command')}` : ''} because ${str(a, 'reason')}` }),
  },
  rehome: {
    description: 'Seat only: move a stopped Claude Code session to another account on the same machine, keeping its conversation. Name the account as for a launch, by its number under its vendor (Anthropic when vendor is not given), and the model and effort it resumes on, in that vendor\'s own ids; without them it resumes on the launcher\'s defaults. compact runs /compact on the account it leaves first; without_checkpoint, only with compact, skips the checkpoint that compact otherwise requires.',
    fields: { session: word('The session to move.'), vendor: word('The account\'s vendor, such as zai; Anthropic when not given.'),
              account: word('The account to move it to: the team\'s number for it, or its id.'),
              model: word('The model it resumes on, in its vendor\'s own ids, such as glm-5.3.'),
              effort: { type: 'string', enum: ['low', 'medium', 'high', 'xhigh', 'max'], description: 'The effort it resumes at.' },
              compact: { type: 'boolean', description: 'Compact the session before it moves.' },
              without_checkpoint: { type: 'boolean', description: 'Compact without a current checkpoint.' }, reason: text('Why.') },
    required: ['session', 'account', 'reason'],
    refuse: a => a.without_checkpoint === true && a.compact !== true ? 'without_checkpoint is only with compact' : null,
    build: a => ({ client: 'say', stdin: `rehome: token @lease ${str(a, 'session')} to${a.vendor !== undefined ? ` vendor ${str(a, 'vendor')}` : ''} ${str(a, 'account')}${
      a.model !== undefined ? ` model ${str(a, 'model')}` : ''}${a.effort !== undefined ? ` effort ${str(a, 'effort')}` : ''}${a.compact === true
      ? (a.without_checkpoint === true ? ' compact without checkpoint' : ' compact') : ''} because ${str(a, 'reason')}` }),
  },
  park: {
    description: 'The seat, or a goal\'s steward for a session its launches started: park an idle Claude Code session: its process stops and frees its worker slot, its enrolment, cards and queued messages stay, and a wake resumes it with its conversation. Refused unless idle. The park stands an hour unless until says otherwise; then you are told it is over.',
    fields: { session: word('The session to park.'), until: word('When the park ends: a time (RFC 3339) or a duration such as 45m or 2h.'), reason: text('What needs its slot.') },
    required: ['session', 'reason'],
    build: a => ({ client: 'say', stdin: `park: token @lease ${str(a, 'session')}${a.until !== undefined ? ` until ${str(a, 'until')}` : ''} because ${str(a, 'reason')}` }),
  },
  keep: {
    description: 'The seat, or a goal\'s steward for a session its launches started: keep a finished session idle on purpose, because work in its territory is expected soon. Name the plan as the reason; the keep stands half an hour unless until says otherwise, and work placed on the session ends it.',
    fields: { session: word('The session to keep.'), until: word('When the keep ends: a time (RFC 3339) or a duration such as 45m or 2h.'), reason: text('The work expected in its territory, and when.') },
    required: ['session', 'reason'],
    build: a => ({ client: 'say', stdin: `keep: token @lease ${str(a, 'session')}${a.until !== undefined ? ` until ${str(a, 'until')}` : ''} because ${str(a, 'reason')}` }),
  },
  unkeep: {
    description: 'The seat, or a goal\'s steward for a session its launches started: clear the keep on a session.',
    fields: { session: word('The kept session.') },
    required: ['session'],
    build: a => ({ client: 'say', stdin: `unkeep: token @lease ${str(a, 'session')}` }),
  },
  series_floor: {
    description: 'Seat only: set the rung a gate series\'s rounds are held to — a review\'s by its pull request, a critique\'s by its branch — any rung from uncommon, over its card\'s floor and the asks made before it. A queued round takes it at its next offer without commissioning again; one offered or running keeps its floor. A card retier made later governs again.',
    fields: { kind: { type: 'string', description: 'The series: a review or a critique.', enum: ['review', 'critic'] }, repo: word('The repository, owner/name.'),
              pr: { type: 'integer', description: 'The pull request, for a review.' }, branch: word('The branch, for a critique.'),
              floor: { type: 'string', description: 'The rung.', enum: ['uncommon', 'rare', 'epic', 'legendary'] }, reason: text('Why the series stands there.') },
    required: ['kind', 'repo', 'floor', 'reason'],
    refuse: a => a.kind === 'review' ? (a.pr === undefined ? 'a review series names its pr' : null) : (a.branch === undefined ? 'a critique series names its branch' : null),
    build: a => ({ client: 'say', stdin: `floor: token @lease ${str(a, 'kind')} ${str(a, 'repo')} ${a.kind === 'review' ? `pr ${str(a, 'pr')}` : `branch ${str(a, 'branch')}`} ${str(a, 'floor')} ${str(a, 'reason')}` }),
  },
  gate_cancel: {
    description: 'Seat only: cancel a gate round in your workspace, whoever commissioned it, while it is queued, awaiting its head or running, with a reason the round keeps. A card\'s executor withdraws a round its departed commissioner left with gate.py cancel, without you.',
    fields: { gate: word('The commission\'s id.'), reason: { type: 'string', description: 'Why the round is cancelled.', max: 177 } },
    required: ['gate', 'reason'],
    build: a => ({ client: 'say', stdin: `gate-cancel: token @lease ${str(a, 'gate')} because ${str(a, 'reason')}` }),
  },
  card_reclassify: {
    description: 'Seat only: correct a card\'s name, track, significance, state, priority or major mark.',
    fields: { card: word('The card.'), field: { type: 'string', description: 'What to correct.', enum: ['name', 'track', 'significance', 'state', 'priority', 'major'] },
              value: text('The new value; for track a lane id or off-track.'), why: text('Why.') },
    required: ['card', 'field', 'value', 'why'],
    build: a => ({ client: 'card', argv: ['reclassify', str(a, 'card'), str(a, 'field'), str(a, 'value'), str(a, 'why')] }),
  },
  card_retire: {
    description: 'Seat only: retire a card that no longer describes real work.',
    fields: { card: word('The card.'), why: text('Why.') },
    required: ['card', 'why'],
    build: a => ({ client: 'card', argv: ['retire', str(a, 'card'), str(a, 'why')] }),
  },
  card_scope: {
    description: 'Seat only: make placed work a card. The card is yours to execute unless executor names another session.',
    fields: { name: text('The card\'s name.'), track: word('Its lane.'), anchors: { type: 'array', description: 'Anchors, as resolves:<n> or advances:<n>.' },
              major: { type: 'boolean', description: 'Declare the work major.' }, card: word('The card id to scope under, to retry one.'),
              executor: word('The session that runs it, when that is not you.'),
              criticality: { type: 'string', description: 'Triage: how much breaks if the work is wrong.', enum: ['critical', 'major', 'minor', 'trivial'] },
              size: { type: 'string', description: 'Triage: how large the work is.', enum: ['S', 'M', 'L', 'XL'] } },
    required: ['name', 'track'],
    build: a => ({ client: 'card', argv: ['scope', ...(a.card !== undefined ? ['--card', str(a, 'card')] : []), str(a, 'name'), str(a, 'track'),
                                         ...(a.executor !== undefined ? ['--executor', str(a, 'executor')] : []),
                                         ...((a.anchors as unknown[] | undefined) ?? []).map(String), ...(a.major === true ? ['major'] : []),
                                         ...(a.criticality !== undefined || a.size !== undefined ? [`triage:${str(a, 'criticality')},${str(a, 'size')}`] : [])] }),
  },
  card_session: {
    description: 'Seat only: name a session as a card\'s executor or planned one.',
    fields: { card: word('The card.'), session: word('The session.'), role: { type: 'string', description: 'Its role.', enum: ['executor', 'planned'] } },
    required: ['card', 'session', 'role'],
    build: a => ({ client: 'card', argv: ['session', str(a, 'card'), str(a, 'session'), str(a, 'role')] }),
  },
  answer: {
    description: 'Seat only: answer a snapshot or a regroup by its episode once you have reviewed it: acted, saying what you did, or considered, saying why nothing needed you. This is how a snapshot is answered, never by speaking to the owner.',
    fields: { episode: word('The episode the signal carries.'), verdict: { type: 'string', description: 'What you did with it.', enum: ['acted', 'considered'] },
              because: { type: 'string', description: 'What you did, or why nothing needed you, in at most 2000 characters.', max: 2000 } },
    required: ['episode', 'verdict', 'because'],
    build: a => ({ client: 'say', stdin: `answer: token @lease ${str(a, 'episode')} ${str(a, 'verdict')} because ${str(a, 'because')}` }),
  },
  say: {
    description: 'Seat only: speak to the owner on the Direct line, as the brain: first, again, or about a say they sent. Each call is one message. Never to acknowledge a frame: reading one did that, and a snapshot is answered with the answer tool. A say carrying a directive is a request, open until you name its id in request.',
    fields: { text: text('What you say.'), request: word('The id of the owner\'s say this is about, if it is about one.') },
    required: ['text'],
    build: a => ({ client: 'reply',
                   stdin: JSON.stringify({ lease_token: '@lease', text: str(a, 'text'), ...(a.request !== undefined ? { request: str(a, 'request') } : {}) }) }),
  },
}

export function seatSchema(name: string) {
  const t = SEAT_TOOLS[name]!
  return schemaOf(t)
}

const schemaOf = (t: { fields: Record<string, Field>; required: string[] }) => ({
  type: 'object' as const,
  properties: Object.fromEntries(Object.entries(t.fields).map(([k, f]) =>
    [k, { type: f.type, description: f.description, ...(f.enum ? { enum: f.enum } : {}), ...(f.max ? { maxLength: f.max } : {}),
          ...(f.type === 'array' ? { items: { type: 'string' } } : {}) }])),
  required: t.required, additionalProperties: false,
})

// What one call sends, or why it is refused. A control character could end the verb line and start
// another, and a word field with a space would shift every field after it. A field that keeps its
// lines is the verb's last, which lease.py reads to the end of stdin, so only a newline and a tab pass.
const CONTROL = /[\u0000-\u001f\u007f]/
const CONTROL_BUT_LINES = /[\u0000-\u0008\u000b-\u001f\u007f]/
type Judged = { fields: Record<string, Field>; required: string[]; oneOf?: string[]; refuse?: (a: Record<string, unknown>) => string | null }
function judge(name: string, t: Judged, args: Record<string, unknown>): true | { refused: string } {
  for (const k of t.required) if (args[k] === undefined || args[k] === '') return { refused: `${k} is required` }
  if (t.oneOf && t.oneOf.filter(k => args[k] !== undefined && args[k] !== '').length !== 1) return { refused: `${name} takes one of ${t.oneOf.join(' or ')}` }
  for (const [k, v] of Object.entries(args)) {
    const f = t.fields[k]
    if (!f) return { refused: `${name} takes no ${k}` }
    const values = Array.isArray(v) ? v : [v]
    for (const x of values) {
      const s = String(x)
      if (f.lines ? CONTROL_BUT_LINES.test(s) : CONTROL.test(s)) return { refused: f.lines ? `${k} carries a control character other than a newline or a tab` : `${k} carries a control character or a newline` }
      if ((f.word || f.type === 'array') && (/\s/.test(s) || s === '')) return { refused: `${k} is one word` }
      if (f.max && [...s].length > f.max) return { refused: `${k} is at most ${f.max} characters` }
    }
    if (f.enum && !f.enum.includes(String(v))) return { refused: `${k} is one of ${f.enum.join(', ')}` }
    if (f.type === 'integer' && !Number.isInteger(v)) return { refused: `${k} is a whole number` }
  }
  const why = t.refuse?.(args)
  if (why) return { refused: why }
  return true
}

export function seatCall(name: string, args: Record<string, unknown>): SeatCall | { refused: string } {
  const t = SEAT_TOOLS[name]
  if (!t) return { refused: `no seat tool ${name}` }
  const j = judge(name, t, args)
  if (j !== true) return j
  return t.build(args)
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

// The `frames` tool as this pack registers it, stated with the others so one file says every tool a
// pack registers (#11894).
export const FRAMES_TOOL = {
  description: 'Read the frames waiting for this session, each with its daemon-written from: line. Reading is the acknowledgement: what it returns is acknowledged, so a frame that needs nothing gets no reply and no further call.',
  inputSchema: { type: 'object', properties: {}, additionalProperties: false },
}

// The checkpoint tool (#6324): checkpoint.py's arguments, the text for its stdin and the lessons
// for its --learned-file, or why the call is refused. checkpoint.py judges the text and the lessons.
export const CHECKPOINT_BOUNDARIES = ['spec-settled', 'unit-done', 'context', 'handover', 'exit']
export const CHECKPOINT_TOOL = {
  description: "Hand this session's checkpoint to the platform, which scans and keeps its text (/2mw2lt:checkpoint says what goes in it). "
    + 'With mirror, the same text is posted as a comment on that pull request or issue once the platform has kept it.',
  inputSchema: {
    type: 'object',
    properties: {
      boundary: { type: 'string', enum: CHECKPOINT_BOUNDARIES, description: 'The boundary this checkpoint is written at.' },
      text: { type: 'string', maxLength: 8192, description: 'The note, as /2mw2lt:checkpoint lays it out: at most 8192 bytes.' },
      learned: { type: 'array', description: 'At most eight lessons: each one rule and the mistake it prevents, scoped to repository paths or "*".',
                 items: { type: 'object', properties: { text: { type: 'string' }, scope: { type: 'array', items: { type: 'string' } } },
                          required: ['text', 'scope'], additionalProperties: false } },
      mirror: { type: 'string', description: 'A GitHub pull request or issue URL to post the note on.' },
      card: { type: 'string', pattern: '^[0-9a-f]{1,24}$', description: "The card this checkpoint is of, by its wire id or a unique prefix of one; the session must execute the card. A handover naming its card is what a launch onto the card takes it over by." },
    },
    required: ['boundary', 'text'],
    additionalProperties: false,
  },
}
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
type TimerTool = { description: string; fields: Record<string, Field>; required: string[]; oneOf?: string[]; build: (a: Record<string, unknown>) => TimerCall }

const whenOf = (a: Record<string, unknown>) => a.at !== undefined ? { at: str(a, 'at') } : { after_seconds: a.after_seconds }
const fileArgv = (verb: string, a: Record<string, unknown>, ...before: string[]) => [verb, ...before, '--json-file', '-', ...(a.seat === true ? ['--seat'] : [])]

export const TIMER_TOOLS: Record<string, TimerTool> = {
  timer_list: {
    description: 'List this workspace\'s timers, with the cursor the next page takes.',
    fields: { limit: { type: 'integer', description: 'Rows to read.' }, next: word('The cursor the previous page named.') },
    required: [],
    build: a => ({ argv: ['list', ...(a.limit !== undefined ? ['--limit', String(a.limit)] : []), ...(a.next !== undefined ? ['--next', str(a, 'next')] : [])] }),
  },
  timer_read: {
    description: 'Read one timer by its id.',
    fields: { timer: word('The timer\'s id.') },
    required: ['timer'],
    build: a => ({ argv: ['read', str(a, 'timer')] }),
  },
  timer_lodge: {
    description: 'Lodge a timer that fires once, addressed to yourself, the seat, or a named session. The text is your own words for the moment it fires: receipt is the door\'s, and the answer is a frame when it does. This build takes at (RFC 3339) or after_seconds only — cron and conditions are not in it.',
    fields: {
      text: paragraphs('The timer\'s own words: what to do when it fires.'),
      target: { type: 'string', description: 'Who the firing addresses.', enum: ['self', 'seat', 'session'] },
      target_session: word('The session it addresses, when target is session.'),
      at: word('When it fires, as RFC 3339.'),
      after_seconds: { type: 'integer', description: 'Seconds from now until it fires.' },
      seat: { type: 'boolean', description: 'Send on the seat\'s route, at the generation this session holds; refused when it does not hold the seat.' },
    },
    required: ['text', 'target'],
    oneOf: ['at', 'after_seconds'],
    build: a => ({ argv: fileArgv('lodge', a), stdin: JSON.stringify({ text: str(a, 'text'),
      target: { kind: str(a, 'target'), ...(a.target_session !== undefined ? { session: str(a, 'target_session') } : {}) }, when: whenOf(a) }) }),
  },
  timer_cancel: {
    description: 'Cancel a timer, at the revision the read named.',
    fields: { timer: word('The timer\'s id.'), revision: { type: 'integer', description: 'The revision the read named.' },
              seat: { type: 'boolean', description: 'Send on the seat\'s route, at the generation this session holds.' } },
    required: ['timer', 'revision'],
    build: a => ({ argv: fileArgv('cancel', a, str(a, 'timer')), stdin: JSON.stringify({ revision: a.revision, action: 'cancel' }) }),
  },
  timer_snooze: {
    description: 'Snooze a timer to a later moment, at the revision the read named.',
    fields: { timer: word('The timer\'s id.'), revision: { type: 'integer', description: 'The revision the read named.' },
              at: word('When it fires next, as RFC 3339.'), after_seconds: { type: 'integer', description: 'Seconds from now until it fires next.' },
              seat: { type: 'boolean', description: 'Send on the seat\'s route, at the generation this session holds.' } },
    required: ['timer', 'revision'],
    oneOf: ['at', 'after_seconds'],
    build: a => ({ argv: fileArgv('snooze', a, str(a, 'timer')), stdin: JSON.stringify({ revision: a.revision, action: 'snooze', when: whenOf(a) }) }),
  },
  timer_answer: {
    description: 'Answer a timer that fired: acted, saying what you did, or considered, saying why nothing needed you. The delivery id is the history\'s, exact.',
    fields: { delivery: word('The delivery id the firing\'s history named.'), verdict: { type: 'string', description: 'What you did with it.', enum: ['acted', 'considered'] },
              because: paragraphs('What you did, or why nothing needed you.'), seat: { type: 'boolean', description: 'Send on the seat\'s route, at the generation this session holds.' } },
    required: ['delivery', 'verdict', 'because'],
    build: a => ({ argv: fileArgv('answer', a), stdin: JSON.stringify({ delivery: str(a, 'delivery'), verdict: str(a, 'verdict'), because: str(a, 'because') }) }),
  },
}

export function timerSchema(name: string) {
  return schemaOf(TIMER_TOOLS[name]!)
}

export function timerCall(name: string, args: Record<string, unknown>): TimerCall | { refused: string } {
  const t = TIMER_TOOLS[name]
  if (!t) return { refused: `no timer tool ${name}` }
  const j = judge(name, t, args)
  if (j !== true) return j
  return t.build(args)
}

export const TIMER_ENTRY: Entry = { own: "a timer verb is the session's own", verbs: 'the timer tools', client: 'timer.py' }
