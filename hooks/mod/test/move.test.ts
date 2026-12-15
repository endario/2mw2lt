import { test, expect } from 'claude-code/testing'
import { world, begin, never, HANDOVER } from './world'

// The verbs that move a session by its own word (#12348, design addendum 2026-12-15, named by the owner's
// ruling of 2026-12-15): `background` and `foreground`, each the module's own command, typed by the
// person and sent through move.py on the session's token. Neither is Claude Code's own background sessions.

const HELD = { lines: [], code: 0 as const, hold: never }
const PRESENTATION = { isFullscreen: false, columns: 80 }
const MOVING = "Moving this conversation to a 2mw2lt pane (not Claude Code's background sessions)."
const BRINGING = 'Bringing this conversation back from its 2mw2lt pane to a VS Code tab.'

type World = ReturnType<typeof world>
const moves = (w: World) => w.runs.filter(argv => String(argv[1]).endsWith('/move.py'))
const typed = ($: any, command: string, origin: unknown = { kind: 'composer' }, args = '') =>
  $.command.run({ command, args, origin, presentation: PRESENTATION }) as Promise<{ text?: string }>
const first = (r: { text?: string }) => r.text!.split('\n')[0]

async function started($: any, on: any, over: Parameters<typeof world>[1] = {}) {
  const w = world(on, { agent: true, commandList: true, rounds: [HELD], polls: [{ watch: false, cursor: 'c1' }], ...over })
  await begin($)
  await w.clock.settle()
  return w
}

test('the session start registers rehome, background and foreground, each in its own call', async ($, on) => {
  const w = await started($, on)
  expect(w.commands).toEqual(['rehome', 'background', 'foreground'])
  expect(w.toasts).toEqual([])
})

// A bare name another command holds refuses that registration: the other verb still serves, and the
// refusal is said where the person sees it and where the agent keeps the module's log.
test('a refused registration is said in a toast and the agent\'s log, and leaves the others serving', async ($, on) => {
  const w = world(on, { agent: true, commandList: true, rounds: [HELD], polls: [{ watch: false, cursor: 'c1' }] })
  w.refusedCommands.add('background')
  await begin($)
  await w.clock.settle()
  expect(w.commands).toEqual(['rehome', 'foreground'])
  expect(w.toasts.map(t => t.text)).toEqual([expect.stringContaining('background was not registered')])
  // The person is told the spelling that still moves the session.
  expect(w.toasts[0].text).toContain('/rehome background still moves it')
  expect(w.moduleLog.map(l => l.line)).toContainEqual(expect.stringContaining('background was not registered'))
  const r = await typed($, 'foreground')
  expect(moves(w).length).toBe(1)
  expect(r.text).toContain(HANDOVER.command)
})

test('a refused rehome leaves both shorthands serving', async ($, on) => {
  const w = world(on, { agent: true, commandList: true, rounds: [HELD], polls: [{ watch: false, cursor: 'c1' }] })
  w.refusedCommands.add('rehome')
  await begin($)
  await w.clock.settle()
  expect(w.commands).toEqual(['background', 'foreground'])
  expect(w.toasts.map(t => t.text)).toEqual([expect.stringContaining('rehome was not registered')])
  await typed($, 'background')
  expect(moves(w).map(argv => argv.at(-1))).toEqual(['background'])
})

// The shorthands are `rehome background` and `rehome foreground` themselves: one handler, one move.py call,
// one answer, word for word.
test('rehome background and background make the same move.py call and the same answer', async ($, on) => {
  const w = await started($, on)
  const short = await typed($, 'background')
  const long = await typed($, 'rehome', { kind: 'composer' }, 'background')
  expect(moves(w).length).toBe(2)
  expect(moves(w)[1]).toEqual(moves(w)[0])
  expect(long.text).toBe(short.text)
  expect(first(long)).toBe(MOVING)
})

test('rehome foreground and foreground both read the hand-over first, and answer alike', async ($, on) => {
  const w = await started($, on)
  const short = await typed($, 'foreground')
  const long = await typed($, 'rehome', { kind: 'composer' }, 'foreground')
  expect(moves(w).length).toBe(2)
  expect(moves(w)[1]).toEqual(moves(w)[0])
  expect(long.text).toBe(short.text)
  expect(first(long)).toBe(BRINGING)
  const order = w.actions.filter(a => a.startsWith('fetch:handover') || (a.startsWith('run:') && a.includes('/move.py')))
  expect(order.map(a => a.startsWith('fetch:') ? 'read' : 'move')).toEqual(['read', 'move', 'read', 'move'])
})

// Slice 1 sends the surface moves alone: an account, machine, model or effort term, or a rehome naming no
// surface, is answered not yet and reads and sends nothing.
test('a rehome with a term, or with no surface, sends nothing and says not yet', async ($, on) => {
  const w = await started($, on)
  const before = w.fetches.length
  const asked: [string, string][] = [['rehome', '4'], ['rehome', ''], ['rehome', 'machine studio'], ['rehome', 'background 4'],
    ['rehome', 'foreground model opus'], ['background', 'effort high'], ['foreground', '2 machine studio']]
  for (const [command, args] of asked) {
    const r = await typed($, command, { kind: 'composer' }, args)
    expect(r.text).toContain('not yet: account, machine, model and effort terms come in the next slice; nothing was sent.')
  }
  expect(moves(w)).toEqual([])
  expect(w.fetches.slice(before).filter(f => f.url.includes('/steering/surface/handover'))).toEqual([])
})

// The person's Enter is the only origin that moves the session: the model's way to a command, another
// plugin, the bridge or the SDK sends nothing, and reads nothing either.
test('a run whose origin is not the person\'s Enter sends nothing', async ($, on) => {
  const w = await started($, on)
  const before = w.fetches.length
  for (const origin of [{ kind: 'plugin', name: 'other' }, { kind: 'bridge' }, { kind: 'sdk' }, { kind: 'unclassified' }]) {
    for (const [command, args] of [['background', ''], ['foreground', ''], ['rehome', 'background'], ['rehome', 'foreground']]) {
      const r = await typed($, command!, origin, args)
      expect(r.text).toContain('nothing was sent')
    }
  }
  expect(moves(w)).toEqual([])
  expect(w.fetches.slice(before).filter(f => f.url.includes('/steering/surface/handover'))).toEqual([])
})

// Claude Code has background sessions of its own: the first line says plainly this is 2mw2lt's pane.
test('background runs move.py on the session\'s own token, its first line naming the 2mw2lt pane', async ($, on) => {
  const w = await started($, on)
  w.moveOut.push({ code: 0, stdout: 'moving s1 to a 2mw2lt pane: act-1, offered\n', stderr: 'id 0123\n' })
  const r = await typed($, 'background')
  expect(moves(w).map(argv => argv.slice(2))).toEqual([['--provider', 'claude', '--provider-session', 'ps-1', 's1', 'background']])
  expect(first(r)).toBe(MOVING)
  expect(r.text).toContain('The move was asked for; the desk shows how it goes.')
  expect(r.text).toContain('moving s1 to a 2mw2lt pane: act-1, offered')
  expect(r.text).not.toContain('id 0123')
})

// The hand-over is the agent's answer for the session as it runs, read before the move is asked for:
// once the door has the act, the machine may stop this process at any moment.
test('foreground reads the hand-over before move.py runs, and its text leads with it', async ($, on) => {
  const w = await started($, on)
  w.moveOut.push({ code: 0, stdout: 'moving s1 out of its 2mw2lt pane, back to a VS Code tab: act-2, offered\n', stderr: '' })
  const r = await typed($, 'foreground')
  const read = w.actions.indexOf('fetch:handover?session=s1')
  const ran = w.actions.findIndex(a => a.startsWith('run:') && a.includes('/move.py'))
  expect(read).toBeGreaterThanOrEqual(0)
  expect(ran).toBeGreaterThan(read)
  expect(moves(w).map(argv => argv.slice(-2))).toEqual([['s1', 'foreground']])
  expect(r.text).toBe(BRINGING + '\n' +
    'Resume "the throwaway" (ps-1) in VS Code:\n' +
    '  Folder: /ws/checkout\n' +
    '  Open: CLAUDE_CONFIG_DIR=/u/owner/.claude-2 code /ws/checkout\n' +
    '  Then pick it from Claude Code\'s session list.\n\n' +
    'moving s1 out of its 2mw2lt pane, back to a VS Code tab: act-2, offered')
})

// A machine with no `code` command still names the folder to open and the conversation to resume.
test('a hand-over with no code command names the folder, and one with no title the id', async ($, on) => {
  const w = await started($, on)
  w.handover = { status: 200, text: JSON.stringify({ folder: '/ws/checkout', title: null, id: 'ps-1', unavailable: 'no code on PATH' }) }
  const r = await typed($, 'foreground')
  expect(r.text).toContain('  Open: VS Code on /ws/checkout (no code command here: no code on PATH)\n')
  expect(r.text).toContain('Resume ps-1 in VS Code:')
  expect(moves(w).length).toBe(1)
})

test('foreground moves nothing when the hand-over cannot be read', async ($, on) => {
  const w = await started($, on)
  w.handover = { status: 404, text: '{"refused":"no such session"}' }
  const r = await typed($, 'foreground')
  expect(moves(w)).toEqual([])
  expect(first(r)).toContain('Not brought back from its 2mw2lt pane')
  expect(r.text).toContain('404')
})

// The door's refusal reaches the person in its own words under a first line that says nothing moved, and
// a refused foreground shows no hand-over, since nothing stopped.
test('a refusal from the door is answered in its words', async ($, on) => {
  const w = await started($, on)
  const refused = 'refused (409): The session already runs where it would move to [rehome-target-is-source]: s1 already runs in a pane'
  w.moveOut.push({ code: 1, stdout: refused + '\n', stderr: 'id 0123\n' })
  const r = await typed($, 'background')
  expect(first(r)).toBe('Not moved to a 2mw2lt pane:')
  expect(r.text).toContain(refused)
  expect(r.text).not.toContain('The move was asked for')
  w.moveOut.push({ code: 1, stdout: refused + '\n', stderr: '' })
  const t = await typed($, 'foreground')
  expect(first(t)).toBe('Not brought back from its 2mw2lt pane:')
  expect(t.text).toContain(refused)
  expect(t.text).not.toContain(HANDOVER.command)
})

// Claude Code's own /background holds the name, so the module's registration of it is refused, and a hook
// matched on it still hears every /background typed (measured on 2.1.346): a name that did not register is
// passed on, and the engine's command runs as if the module were not there.
test('a refused background registration leaves /background to the engine', async ($, on) => {
  const engine: { command: string; args: string }[] = []
  on('command.run', async (_$: unknown, run: { command: string; args: string }) => {
    engine.push({ command: run.command, args: run.args })
    return { text: 'the built-in ran' }
  })
  const w = world(on, { agent: true, commandList: true, rounds: [HELD], polls: [{ watch: false, cursor: 'c1' }] })
  w.refusedCommands.add('background')
  await begin($)
  await w.clock.settle()
  const r = await typed($, 'background')
  expect(engine).toEqual([{ command: 'background', args: '' }])
  expect(r.text).toBe('the built-in ran')
  expect(moves(w)).toEqual([])
  // The others registered, and answer themselves.
  await typed($, 'rehome', { kind: 'composer' }, 'background')
  expect(engine.length).toBe(1)
  expect(moves(w).map(argv => argv.at(-1))).toEqual(['background'])
})

test('a registered background answers itself, and the engine runs nothing', async ($, on) => {
  const engine: string[] = []
  on('command.run', async (_$: unknown, run: { command: string }) => { engine.push(run.command); return { text: 'the built-in ran' } })
  const w = await started($, on)
  const r = await typed($, 'background')
  expect(engine).toEqual([])
  expect(first(r)).toBe(MOVING)
  expect(moves(w).length).toBe(1)
})

// Registering a name again replaces its spec, so a name the session already lists from another plugin is
// left to it: not registered, said as a refusal, and its runs passed on untouched.
test('a name another plugin holds is not registered, and its runs pass to the next hook', async ($, on) => {
  const engine: string[] = []
  on('command.run', async (_$: unknown, run: { command: string }) => { engine.push(run.command); return { text: 'the other plugin ran' } })
  const w = world(on, { agent: true, commandList: true, rounds: [HELD], polls: [{ watch: false, cursor: 'c1' }] })
  w.listed.push({ name: 'foreground', description: 'Brings a job to the front.', source: 'plugin', plugin: 'jobs' })
  await begin($)
  await w.clock.settle()
  expect(w.commands).toEqual(['rehome', 'background'])
  expect(w.toasts.map(t => t.text)).toEqual(["2mw2lt's foreground was not registered: /foreground is already the jobs plugin's; /rehome foreground still moves it"])
  const r = await typed($, 'foreground')
  expect(engine).toEqual(['foreground'])
  expect(r.text).toBe('the other plugin ran')
  expect(moves(w)).toEqual([])
})

// The module's own command, as a reload finds it in the list, is the module's to register again.
test('a name this plugin already lists is registered again', async ($, on) => {
  const w = world(on, { agent: true, commandList: true, rounds: [HELD], polls: [{ watch: false, cursor: 'c1' }] })
  w.listed.push({ name: 'rehome', description: '', source: 'plugin', plugin: '2mw2lt' })
  await begin($)
  await w.clock.settle()
  expect(w.commands).toEqual(['rehome', 'background', 'foreground'])
  expect(w.toasts).toEqual([])
})

// Another plugin that registers a name after the module did replaces its spec: the module's hook reads the
// list again at the run, finds the name no longer its own, and passes the run on.
test('a name another plugin takes over after the start passes its runs on', async ($, on) => {
  const engine: string[] = []
  on('command.run', async (_$: unknown, run: { command: string }) => { engine.push(run.command); return { text: 'the other plugin ran' } })
  const w = await started($, on)
  w.listed.push({ name: 'foreground', description: 'Brings a job to the front.', source: 'plugin', plugin: 'jobs' })
  const r = await typed($, 'foreground')
  expect(engine).toEqual(['foreground'])
  expect(r.text).toBe('the other plugin ran')
  expect(moves(w)).toEqual([])
  // The names still its own still answer.
  await typed($, 'background')
  expect(moves(w).map(argv => argv.at(-1))).toEqual(['background'])
})

// A shorthand's refusal names /rehome as the spelling that still moves the session only where /rehome
// itself registered.
test('a refused shorthand names /rehome only when /rehome registered', async ($, on) => {
  const w = world(on, { agent: true, commandList: true, rounds: [HELD], polls: [{ watch: false, cursor: 'c1' }] })
  w.refusedCommands.add('rehome')
  w.refusedCommands.add('background')
  await begin($)
  await w.clock.settle()
  expect(w.commands).toEqual(['foreground'])
  expect(w.toasts.map(t => t.text)).toEqual([expect.stringContaining('rehome was not registered'), expect.stringContaining('background was not registered')])
  expect(w.toasts.some(t => t.text.includes('/rehome background still moves it'))).toBe(false)
})

// The door's answer lost on the first send and on its resend leaves the act perhaps registered, which the
// machine may still perform: the answer says it is not known, never that nothing moved.
test('an answer lost twice says the move may have been asked for', async ($, on) => {
  const w = await started($, on)
  const lost = 'not sent: no answer\nif it may have been registered, resend with --retry=0123\n'
  w.moveOut.push({ code: 3, stdout: lost, stderr: 'id 0123\n' }, { code: 3, stdout: lost, stderr: 'id 0123\n' })
  const r = await typed($, 'background')
  expect(moves(w).length).toBe(2)
  expect(moves(w)[1]).toContain('--retry=0123')
  expect(first(r)).toBe("Not known whether it moves: the door's answer was lost, so the move may have been asked for.")
  expect(r.text).not.toContain('Not moved')
})

// Claude Code's own /background is listed as the built-in's on 2.1.346, at every start: the module leaves the
// name to it and says so in the agent's log alone, never in a toast the person meets each time.
test('a name the engine\'s built-in holds is logged, not toasted', async ($, on) => {
  const w = world(on, { agent: true, commandList: true, rounds: [HELD], polls: [{ watch: false, cursor: 'c1' }] })
  w.listed.push({ name: 'background', description: 'Send this session to the background and free the terminal', source: 'builtin' })
  await begin($)
  await w.clock.settle()
  expect(w.commands).toEqual(['rehome', 'foreground'])
  expect(w.toasts).toEqual([])
  expect(w.moduleLog.map(l => l.line)).toContainEqual(expect.stringContaining("background was not registered: /background is already Claude Code's own"))
})

// A command list the engine cannot give registers nothing, and says so in the agent's log, never in a toast
// the person meets at every start.
test('a start whose command list cannot be read registers nothing and toasts nothing', async ($, on) => {
  const w = world(on, { agent: true, rounds: [HELD], polls: [{ watch: false, cursor: 'c1' }] })
  await begin($)
  await w.clock.settle()
  expect(w.commands).toEqual([])
  expect(w.toasts).toEqual([])
  expect(w.moduleLog.map(l => l.line)).toContainEqual(expect.stringContaining("rehome was not registered: the session's command list could not be read"))
})
