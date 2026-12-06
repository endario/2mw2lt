import type { On } from 'claude-code'
import { test, expect } from 'claude-code/testing'
import { behind, installs, newer, packTools, packsDiff, staleTurn, toolDiff } from '../frames'
import type { Install } from '../frames'
import { world, begin, never } from './world'

// A session whose typed tools predate the installed plugin is told so, once a turn (#11894). A
// harness registers a plugin's tools when the process loads it, so a long-lived session keeps the
// version it began on after a release lands.

const AT = (version: string) => `/u/.claude/plugins/cache/2mw2lt/2mw2lt/${version}`
const COMPLETE = { complete: true }
const complete = (...versions: string[]): Record<string, { complete: boolean; version?: string }> =>
  Object.fromEntries(versions.map(v => [AT(v), { complete: true, version: v }]))

test('newer is the launcher\'s judgment of two versions', async () => {
  expect(newer('0.9.108', '0.9.107')).toBe(true)
  expect(newer('0.10.0', '0.9.110')).toBe(true)
  expect(newer('1.0', '0.9.110')).toBe(true)
  expect(newer('0.9.107', '0.9.108')).toBe(false)
  expect(newer('0.9.108', '0.9.108')).toBe(false)
  // A version that is no dotted numbers is told against nothing, whichever side it is on.
  expect(newer('dev', '0.9.108')).toBe(false)
  expect(newer('0.9.108', 'dev')).toBe(false)
  expect(newer('', '0.9.108')).toBe(false)
})

test('installs reads both record shapes, newest first, and drops what names no install', async () => {
  // Claude Code's record maps the plugin's id to its entries.
  const claude = { version: 2, plugins: { '2mw2lt@2mw2lt': [
    { scope: 'user', installPath: '/u/.claude/plugins/cache/2mw2lt/2mw2lt/0.8.89/', version: '0.8.89' },
    { scope: 'project', installPath: '/u/.claude/plugins/cache/2mw2lt/2mw2lt/0.9.10' },
    { scope: 'user', installPath: '/u/.claude/plugins/cache/2mw2lt/2mw2lt/0.9.9' },
    { scope: 'user', version: '0.9.108' },
  ], 'other@market': [{ installPath: '/u/.claude/plugins/cache/market/other/1.0.0' }] } }
  expect(installs(claude)).toEqual([{ path: '/u/.claude/plugins/cache/2mw2lt/2mw2lt/0.9.10', version: '' },
                                    { path: '/u/.claude/plugins/cache/2mw2lt/2mw2lt/0.9.9', version: '' },
                                    { path: '/u/.claude/plugins/cache/2mw2lt/2mw2lt/0.8.89', version: '' }])
  // ZCode's lists its entries, each with its id.
  const zcode = { version: 1, plugins: [
    { id: 'other@market', installPath: '/z/cli/plugins/cache/market/other/1.0.0' },
    { id: '2mw2lt@2mw2lt', version: '0.9.108', installPath: '/z/cli/plugins/cache/2mw2lt/2mw2lt/0.9.108', scope: 'user' },
  ] }
  expect(installs(zcode)).toEqual([{ path: '/z/cli/plugins/cache/2mw2lt/2mw2lt/0.9.108', version: '' }])
  // No record, a record of another shape, and a plugin not recorded name nothing.
  for (const none of [undefined, null, {}, { plugins: {} }, { plugins: { '2mw2lt@2mw2lt': { installPath: '/old/shape' } } }, { plugins: 'x' }, []]) {
    expect(installs(none)).toEqual([])
  }
})

const ROOT = AT('0.9.107')                                     // the pack a process loaded
const NEWEST = AT('0.9.108'), OLDER = AT('0.8.89')

test('behind names the newest complete install newer than the pack a process loaded', async () => {
  const recorded = installs({ plugins: { '2mw2lt@2mw2lt': [{ installPath: OLDER }, { installPath: NEWEST }] } })
  const facts = complete('0.8.89', '0.9.108')
  // No record names the pack the process loaded: an update replaced it.
  expect(behind('0.9.107', ROOT, recorded, p => facts[p]!)).toEqual({ path: NEWEST, version: '0.9.108' })
  // Current: the installed pack names no newer version, or names none at all.
  expect(behind('0.9.108', ROOT, recorded, p => facts[p]!)).toBeUndefined()
  expect(behind('0.9.110', ROOT, recorded, p => facts[p]!)).toBeUndefined()
  expect(behind('0.9.107', ROOT, recorded, p => ({ ...complete('0.8.89'), [NEWEST]: { complete: true } })[p]!)).toBeUndefined()
  expect(behind('', ROOT, recorded, () => COMPLETE)).toBeUndefined()
  // The newest is still unpacking: an update writes its record before it unpacks, so the next
  // complete one stands, and only where that one is newer than the pack the process loaded.
  const unpacking = (p: string) => p === NEWEST ? { complete: false } : { complete: true, version: '0.8.89' }
  expect(behind('0.9.107', ROOT, recorded, unpacking)).toBeUndefined()
  expect(behind('0.8.50', ROOT, recorded, unpacking)).toEqual({ path: OLDER, version: '0.8.89' })
  // Another scope still records the pack this process loaded: that scope's sessions load it again,
  // so a resume would change nothing, and nothing is said.
  const both = { ...facts, [ROOT]: { complete: true, version: '0.9.107' } }
  const stillRecorded = installs({ plugins: { '2mw2lt@2mw2lt': [{ installPath: NEWEST }, { installPath: ROOT }] } })
  expect(behind('0.9.107', ROOT, stillRecorded, p => both[p]!)).toBeUndefined()
  expect(behind('0.9.107', `${ROOT}/`, stillRecorded, p => both[p]!)).toBeUndefined()   // a trailing slash is the same pack
  // A checkout a session was started on is no recorded install's sibling.
  const elsewhere = installs({ plugins: { '2mw2lt@2mw2lt': [{ installPath: '/src/2mw2lt/tools/mirror' }] } })
  expect(behind('0.9.107', ROOT, elsewhere, () => ({ complete: true, version: '0.9.108' }))).toBeUndefined()
})

// A pack's frames.ts as this one is written: a definition of each kind, in the file's own layout.
const SEAT = [
  "  relay: {",
  "    description: 'The seat, or a goal\\'s steward for a session its launches started: relay a directive to a session.',",
  "    fields: { to: word('The session to direct.'), text: paragraphs('The directive, naming the card. Paragraphs keep their lines.') },",
  "    required: ['to', 'text'],",
  "    build: a => ({ client: 'say', stdin: 'relay: token @lease to ' + str(a, 'to') + ' ' + str(a, 'text') }),",
  "  },",
].join('\n')
const DISPOSE = [
  "  dispose: {",
  "    description: 'Seat only: close one of the brain\\'s Needs You rows, with a reason the owner can read.',",
  "    fields: { item: word('The row\\'s id.'), reason: text('Why it is closed.') },",
  "    required: ['item', 'reason'],",
  "    build: a => ({ client: 'say', stdin: 'dispose: token @lease ' + str(a, 'item') + ' ' + str(a, 'reason') }),",
  "  },",
].join('\n')
const respond = (choices: string) => [
  "  respond: {",
  "    description: 'Seat only: answer the dialog a session waits at, the one its Needs You row names (doc 212).',",
  `    fields: { session: word('The session waiting at the dialog.'), choice: { type: 'string', enum: ${choices}, description: 'What you answer.' } },`,
  "    required: ['session', 'choice', 'reason'],",
  "    build: a => ({ client: 'say', stdin: 'respond: token @lease ' + str(a, 'session') + ' ' + str(a, 'choice') }),",
  "  },",
].join('\n')
const KEEP = ["  keep: {", "    description: 'Keep a finished session idle on purpose.',", "    fields: { session: word('The session to keep.') },", "    required: ['session'],", "    build: a => ({ client: 'say', stdin: 'keep: token @lease ' + str(a, 'session') }),", "  },"].join('\n')
const TIMER_READ = ["  timer_read: {", "    description: 'Read one timer by its id.',", "    fields: { timer: word('The timer\\'s id.') },", "    required: ['timer'],", "    build: a => ({ argv: ['read', str(a, 'timer')] }),", "  },"].join('\n')
const table = (name: string, type: string, ...entries: string[]) =>
  [`export const ${name}: Record<string, ${type}> = {`, ...entries, '}'].join('\n')
const CHECKPOINT = ["export const CHECKPOINT_TOOL = {", "  description: \"Hand this session's checkpoint to the platform, which scans and keeps its text.\",",
  "  inputSchema: { type: 'object', properties: { boundary: { type: 'string' } }, required: ['boundary'], additionalProperties: false },", "}"].join('\n')
const FRAMES = ["export const FRAMES_TOOL = {", "  description: 'Read the frames waiting for this session.',",
  "  inputSchema: { type: 'object', properties: {}, additionalProperties: false },", "}"].join('\n')
const OLD = respond("['deny', 'esc', 'answer']"), NEW = respond("['allow', 'deny', 'esc', 'answer']")
const pack = (seat: string | undefined = table('SEAT_TOOLS', 'SeatTool', SEAT, DISPOSE, OLD), timer: string | undefined = table('TIMER_TOOLS', 'TimerTool', TIMER_READ),
              checkpoint = CHECKPOINT, frames = FRAMES) =>
  ['// A pack\'s frames.ts.', 'export type Line = { id: string | null }', '', seat, '', 'export function seatSchema(name: string) {', '  return schemaOf(SEAT_TOOLS[name]!)', '}', '',
   checkpoint, '', frames, '', 'type TimerTool = { build: (a: Record<string, unknown>) => TimerCall }', '', timer, '', 'export const TIMER_ENTRY: Entry = { own: "a timer verb" }', ''].join('\n')

test('the reader finds every tool in the seat and timer tables', async () => {
  const t = packTools(pack())
  expect([...t.seat!.entries!.keys()]).toEqual(['relay', 'dispose', 'respond'])   // a quoted key is read unquoted
  expect([...t.timer!.entries!.keys()]).toEqual(['timer_read'])
  expect(t.checkpoint).toBe(CHECKPOINT)
  expect(t.frames).toBe(FRAMES)
  // An entry holds its own lines: a description in it is its, and the next entry's is not.
  expect(t.seat!.entries!.get('respond')).toContain('doc 212')
  expect(t.seat!.entries!.get('respond')).not.toContain('close one of the brain')
  expect(t.seat!.entries!.get('dispose')).toContain('close one of the brain')
  expect(t.seat!.entries!.get('dispose')).not.toContain('doc 212')
  // What the table holds between its entries is the table's and no entry's.
  expect(t.seat!.whole).toContain('export const SEAT_TOOLS: Record<string, SeatTool> = {')
  expect(t.seat!.entries!.get('relay')).not.toContain('export const')
})

test('a const written on one line is its own block, and one closed with a cast ends at its brace', async () => {
  const one = packTools("export const FRAMES_TOOL = { description: 'Read the frames.', inputSchema: {} }\nexport const CHECKPOINT_TOOL = {\n  description: 'x',\n} as const\n")
  expect(one.frames).toBe("export const FRAMES_TOOL = { description: 'Read the frames.', inputSchema: {} }")
  expect(one.checkpoint).toBe("export const CHECKPOINT_TOOL = {\n  description: 'x',\n} as const")
  // A file that states none of it names none of it.
  expect(packTools('// nothing here\n')).toEqual({})
})

test('a table whose entries are not each on a line of their own is kept whole', async () => {
  const flat = table('SEAT_TOOLS', 'SeatTool', "  relay: { description: 'Relay.', build: a => ({}) },", "  dispose: { description: 'Dispose.' },")
  expect(packTools(pack(flat)).seat).toEqual({ whole: flat, entries: undefined })
  // The indent is the table's own, whatever it is: an entry is a line of it that opens a brace.
  const wide = ['export const SEAT_TOOLS: Record<string, SeatTool> = {', '    relay: {', '        description: \'Relay.\',',
                '        fields: { to: { nested: { deep: true } } },', '    },', '}'].join('\n')
  expect([...packTools(pack(wide)).seat!.entries!.keys()]).toEqual(['relay'])
})

test('toolDiff names the tools whose own definitions differ, the new and the gone', async () => {
  const mine = packTools(pack())
  const installed = packTools(pack(
    table('SEAT_TOOLS', 'SeatTool', SEAT, NEW, KEEP),           // respond gained allow; keep is new; dispose is gone
    undefined,
    CHECKPOINT.replace('boundary: { type: \'string\' }', 'boundary: { type: \'string\' }, text: { type: \'string\' }')))
  expect(toolDiff(mine, installed)).toEqual({ changed: ['mcp__2mw2lt__checkpoint', 'mcp__2mw2lt__respond'], added: ['mcp__2mw2lt__keep'], gone: ['mcp__2mw2lt__dispose'] })
  // The same pack differs in nothing, and a pack that states nothing comparable answers nothing.
  expect(toolDiff(mine, packTools(pack()))).toEqual({ changed: [], added: [], gone: [] })
  expect(toolDiff(mine, packTools('// nothing here\n'))).toBeUndefined()
  // A table only one pack's file holds was moved, not lost: nothing is claimed of it.
  expect(toolDiff(mine, packTools([CHECKPOINT, '', FRAMES, ''].join('\n')))).toEqual({ changed: [], added: [], gone: [] })
  expect(toolDiff(packTools([CHECKPOINT, '', FRAMES, ''].join('\n')), mine)).toEqual({ changed: [], added: [], gone: [] })
  // A table that does not split on both sides is compared whole, under its own name.
  const flat = (description: string) => packTools(pack(table('SEAT_TOOLS', 'SeatTool', `  relay: { description: '${description}' }`)))
  expect(toolDiff(flat('Relay.'), flat('Relay, as the seat does.'))).toEqual({ changed: ["the seat's tools"], added: [], gone: [] })
  expect(toolDiff(flat('Relay.'), flat('Relay.'))).toEqual({ changed: [], added: [], gone: [] })
})

test('packsDiff says when the two files are the same text, and leaves a helper\'s change to no entry', async () => {
  const same = packsDiff(pack(), pack())
  expect(same).toEqual({ changed: [], added: [], gone: [], alike: true })
  // A release that changes the file outside every entry, or inside a helper the entries call,
  // differs in no entry of its own: that is said as what it is, not as a tool named.
  const helper = pack().replace('return schemaOf(SEAT_TOOLS[name]!)', 'return schemaOf(SEAT_TOOLS[name]!, true)')
  expect(packsDiff(pack(), helper)).toEqual({ changed: [], added: [], gone: [], alike: false })
  const changed = packsDiff(pack(), pack(table('SEAT_TOOLS', 'SeatTool', SEAT, DISPOSE, NEW)))
  expect(changed).toEqual({ changed: ['mcp__2mw2lt__respond'], added: [], gone: [], alike: false })
  // A file that states nothing comparable answers nothing.
  expect(packsDiff(pack(), '// nothing here\n')).toBeUndefined()
})

test('the tell says which version is loaded, which is installed, what to do, and what to run until then', async () => {
  const installed = { path: '/u/.claude/plugins/cache/2mw2lt/2mw2lt/0.9.108', version: '0.9.108' }
  const told = staleTurn('0.9.107', installed, { changed: ['mcp__2mw2lt__respond'], added: [], gone: ['mcp__2mw2lt__dispose'] })
  expect(told).toContain("this session's typed 2mw2lt tools are from plugin 0.9.107, and 0.9.108 is installed")
  expect(told).toContain('resume or restart')
  for (const client of ['verb.py', 'say.py', 'lease.py', 'checkpoint.py', 'timer.py']) expect(told).toContain(client)
  expect(told).toContain(`${installed.path}/skills`)
  expect(told).toContain('Tools whose own definitions differ: mcp__2mw2lt__respond; gone since 0.9.107: mcp__2mw2lt__dispose.')
  expect(told).toContain(`Their current definitions are in ${installed.path}/hooks/mod/frames.ts.`)
  expect(staleTurn('0.9.107', installed, { changed: [], added: ['mcp__2mw2lt__keep'], gone: [] }))
    .toContain('Tools new in 0.9.108: mcp__2mw2lt__keep.')
  // A pack whose tools could not be compared says so. So does one where no tool's own definition
  // differs though the file does, naming what is compared; and two packs whose file is the same
  // text are said to define no tool differently, with no tool left to distrust.
  expect(staleTurn('0.9.107', installed, undefined)).toContain(`Which of them differ could not be read from ${installed.path}/hooks/mod/frames.ts.`)
  const hedge = staleTurn('0.9.107', installed, { changed: [], added: [], gone: [], alike: false })
  expect(hedge).toContain(`No one tool's own definition differs, though the installed pack's frames.ts does: each entry is compared as its own text, so a change made through a helper or a constant that entries share shows in none. Read ${installed.path}/hooks/mod/frames.ts before trusting a schema.`)
  expect(hedge).not.toContain('Tools whose own definitions differ')
  const alike = staleTurn('0.9.107', installed, { changed: [], added: [], gone: [], alike: true })
  expect(alike).toContain(`The installed pack's frames.ts, where this pack states its tools, is the same text as the loaded one's, so no definition stated there differs.`)
  for (const falseWord of ['though the installed', 'before trusting a schema', 'Tools ']) expect(alike).not.toContain(falseWord)
})

// -- the module, in a session ----------------------------------------------------------------------

const RECORD = '/u/owner/.claude/plugins/installed_plugins.json'
const LOADED = '0.8.99'                                           // the manifest the world answers the session's pack
const sibling = (w: { root: string }, version: string) => `${w.root.slice(0, w.root.lastIndexOf('/'))}/${version}`
// A recorded install: its entry in the harness's record, a complete pack and its manifest.
function installed(w: ReturnType<typeof world>, entries: { path: string; version?: string }[], packs: Record<string, string> = {}) {
  w.files.set(RECORD, JSON.stringify({ version: 2, plugins: { '2mw2lt@2mw2lt': entries.map(e => ({ scope: 'user', installPath: e.path, version: e.version })) } }))
  for (const { path, version } of entries) {
    if (version === undefined) continue                          // an entry whose pack is not there yet
    w.files.set(`${path}/.claude-plugin/plugin.json`, `{"version":"${version}"}`)
    w.files.set(`${path}/steering/enroll/observe.py`, '# observe\n')
    w.files.set(`${path}/steering/enroll/readout.py`, '# readout\n')
  }
  for (const [path, text] of Object.entries(packs)) w.files.set(`${path}/hooks/mod/frames.ts`, text)
}
const turn = async ($: any, w: { clock: { settle: () => Promise<void> } }, id: string) => {
  await $.turn.start({ text: 'go on', turnId: id } as never)
  await w.clock.settle()
}
const end = async ($: any, w: { clock: { settle: () => Promise<void> } }, id: string) => {
  await $.turn.complete({ turnId: id, text: 'done' } as never)
  await w.clock.settle()
}

test('a session whose tools predate the installed plugin is told once a turn, at each turn\'s start', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  const at = sibling(w, '0.9.108')
  installed(w, [{ path: at, version: '0.9.108' }], { [w.root]: pack(), [at]: pack(table('SEAT_TOOLS', 'SeatTool', SEAT, DISPOSE, respond("['allow', 'deny', 'esc', 'answer']"))) })
  await turn($, w, 't-1')
  expect(w.appends).toEqual([staleTurn(LOADED, { path: at, version: '0.9.108' }, { changed: ['mcp__2mw2lt__respond'], added: [], gone: [] })])
  await end($, w, 't-1')
  // Again next turn, and for as long as the session runs: only a reload loads the installed pack.
  await turn($, w, 't-2')
  expect(w.appends.length).toBe(2)
  expect(w.appends[1]).toBe(w.appends[0])
  await end($, w, 't-2')
  // A subagent's turn, which starts inside the session's own, is not the session's turn.
  await $.turn.start({ text: 'a subagent', turnId: 't-3', agentId: 'a-1' } as never)
  await w.clock.settle()
  expect(w.appends.length).toBe(2)
  expect(w.logs).toContain(`2mw2lt: this process's tools are from plugin ${LOADED}; 0.9.108 is installed at ${at}`)
  expect(w.logs.filter(l => l.includes('is installed at'))).toHaveLength(1)   // said once, not once a turn
})

test('a session told of one release is told of the next that lands while it runs', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  const first = sibling(w, '0.9.100'), next = sibling(w, '0.9.110')
  // The newest record is written before its pack is unpacked: the complete one behind it stands,
  // until the newest is complete too.
  installed(w, [{ path: next }, { path: first, version: '0.9.100' }])
  await turn($, w, 't-1')
  expect(w.appends).toEqual([staleTurn(LOADED, { path: first, version: '0.9.100' }, undefined)])
  await end($, w, 't-1')
  installed(w, [{ path: next, version: '0.9.110' }, { path: first, version: '0.9.100' }])
  await turn($, w, 't-2')
  expect(w.appends[1]).toContain(`${LOADED}, and 0.9.110 is installed`)
})

test('a session on the installed pack, or on one another scope still records, is told nothing', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  const newer = sibling(w, '0.9.108')
  // The pack this session loaded is the one the record names, and its own manifest is its version.
  installed(w, [{ path: w.root, version: LOADED }])
  await turn($, w, 't-1')
  expect(w.appends).toEqual([])
  await end($, w, 't-1')
  // Another scope's record still names it: that scope's sessions load it again.
  installed(w, [{ path: newer, version: '0.9.108' }, { path: w.root, version: LOADED }])
  await turn($, w, 't-2')
  expect(w.appends).toEqual([])
  await end($, w, 't-2')
  // No record at all, as a checkout outside a harness's installs has none.
  w.files.delete(RECORD)
  await turn($, w, 't-3')
  expect(w.appends).toEqual([])
})

test('a run that says which install it means is told nothing', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }], proofEnv: { STEERING_PLUGIN_PIN: '1' } })
  await begin($)
  installed(w, [{ path: sibling(w, '0.9.108'), version: '0.9.108' }])
  await turn($, w, 't-1')
  expect(w.appends).toEqual([])
})

test('a record that cannot be read tells nothing', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  w.files.set(RECORD, '{ not json')
  await turn($, w, 't-1')
  await end($, w, 't-1')
  w.files.set(RECORD, '[]')                                        // a record of another shape
  await turn($, w, 't-2')
  expect(w.appends).toEqual([])
})

test('an installed pack whose frames.ts cannot be read is named, with its tools left unsaid, and asked again', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  const at = sibling(w, '0.9.108')
  installed(w, [{ path: at, version: '0.9.108' }], { [w.root]: pack() })
  await turn($, w, 't-1')
  expect(w.appends).toEqual([staleTurn(LOADED, { path: at, version: '0.9.108' }, undefined)])
  await end($, w, 't-1')
  // Complete by the launcher's rule, and caught before its frames.ts was unpacked: next turn the
  // file is there, and the tools it differs in are named. A read that failed is not kept.
  w.files.set(`${at}/hooks/mod/frames.ts`, pack(table('SEAT_TOOLS', 'SeatTool', SEAT, DISPOSE, NEW)))
  await turn($, w, 't-2')
  expect(w.appends[1]).toContain('Tools whose own definitions differ: mcp__2mw2lt__respond.')
})

test('a complete install caught with its manifest half-written is asked again, not kept versionless', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  const at = sibling(w, '0.9.108')
  installed(w, [{ path: at, version: '0.9.108' }], { [w.root]: pack(), [at]: pack() })
  // Complete by the launcher's rule, and caught while its manifest was being written: an install
  // kept as it was found would have said nothing for the process's life.
  w.files.set(`${at}/.claude-plugin/plugin.json`, '{"vers')
  await turn($, w, 't-1')
  expect(w.appends).toEqual([])
  await end($, w, 't-1')
  w.files.set(`${at}/.claude-plugin/plugin.json`, '{"version":"0.9.108"}')
  await turn($, w, 't-2')
  expect(w.appends).toEqual([staleTurn(LOADED, { path: at, version: '0.9.108' }, { changed: [], added: [], gone: [], alike: true })])
})

test('two packs whose frames.ts is the same text are said to define no tool differently', async ($, on) => {
  const w = world(on, { rounds: [{ lines: [], code: 0, hold: never }] })
  await begin($)
  const at = sibling(w, '0.9.108')
  installed(w, [{ path: at, version: '0.9.108' }], { [w.root]: pack(), [at]: pack() })
  await turn($, w, 't-1')
  expect(w.appends).toEqual([staleTurn(LOADED, { path: at, version: '0.9.108' }, { changed: [], added: [], gone: [], alike: true })])
  expect(w.appends[0]).not.toContain('though the installed')
})
