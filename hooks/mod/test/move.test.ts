import { test, expect } from 'claude-code/testing'
import { world, begin, never, HANDOVER } from './world'

// The command that moves a session by its own word (#12348, design addendum 2026-12-15, the owner's ruling of
// 2026-12-16): `/rehome background` and `/rehome foreground`, the module's own command, typed by the person
// and sent through move.py on the session's token. Neither is Claude Code's own background sessions.

const HELD = { lines: [], code: 0 as const, hold: never }
const PRESENTATION = { isFullscreen: false, columns: 80 }
const MOVING = "Moving this conversation to a 2mw2lt pane (not Claude Code's background sessions)."
const BRINGING = 'Bringing this conversation back from its 2mw2lt pane to a VS Code tab.'

type World = ReturnType<typeof world>
const moves = (w: World) => w.runs.filter(argv => String(argv[1]).endsWith('/move.py'))
const typed = ($: any, command: string, origin: unknown = { kind: 'composer' }, args = '') =>
  $.command.run({ command, args, origin, presentation: PRESENTATION }) as Promise<{ text?: string }>
const rehome = ($: any, form: string) => typed($, 'rehome', undefined, form)
const first = (r: { text?: string }) => r.text!.split('\n')[0]

async function started($: any, on: any, over: Parameters<typeof world>[1] = {}) {
  const w = world(on, { agent: true, commandList: true, rounds: [HELD], polls: [{ watch: false, cursor: 'c1' }], ...over })
  await begin($)
  await w.clock.settle()
  return w
}

test('the session start registers rehome alone', async ($, on) => {
  const w = await started($, on)
  expect(w.commands).toEqual(['rehome'])
  expect(w.toasts).toEqual([])
})

// /background is Claude Code's own: the module neither registers it nor hears it, nor /foreground.
test('/background and /foreground pass to the engine', async ($, on) => {
  const engine: string[] = []
  on('command.run', async (_$: unknown, run: { command: string }) => { engine.push(run.command); return { text: 'the built-in ran' } })
  const w = await started($, on)
  for (const name of ['background', 'foreground']) expect((await typed($, name)).text).toBe('the built-in ran')
  expect(engine).toEqual(['background', 'foreground'])
  expect(moves(w)).toEqual([])
})

// The refusal is said where the person sees it and where the agent keeps the module's log.
test('a refused registration is said in a toast and the agent\'s log', async ($, on) => {
  const w = world(on, { agent: true, commandList: true, rounds: [HELD], polls: [{ watch: false, cursor: 'c1' }] })
  w.refusedCommands.add('rehome')
  await begin($)
  await w.clock.settle()
  expect(w.commands).toEqual([])
  expect(w.toasts.map(t => t.text)).toEqual([expect.stringContaining('rehome was not registered')])
  expect(w.moduleLog.map(l => l.line)).toContainEqual(expect.stringContaining('rehome was not registered'))
})

// The module's own command, as a reload finds it in the list, is the module's to register again.
test('a name this plugin already lists is registered again', async ($, on) => {
  const w = world(on, { agent: true, commandList: true, rounds: [HELD], polls: [{ watch: false, cursor: 'c1' }] })
  w.listed.push({ name: 'rehome', description: '', source: 'plugin', plugin: '2mw2lt' })
  await begin($)
  await w.clock.settle()
  expect(w.commands).toEqual(['rehome'])
  expect(w.toasts).toEqual([])
})

// Slice 1 sends the surface moves alone: an account, machine, model or effort term, or a rehome naming no
// surface, is answered not yet and reads and sends nothing.
test('a rehome with a term, or with no surface, sends nothing and says not yet', async ($, on) => {
  const w = await started($, on)
  const before = w.fetches.length
  for (const args of ['4', '', 'machine studio', 'background 4', 'foreground model opus', 'background effort high']) {
    const r = await rehome($, args)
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
    for (const args of ['background', 'foreground']) {
      const r = await typed($, 'rehome', origin, args)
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
  const r = await rehome($, 'background')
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
  const r = await rehome($, 'foreground')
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
  const r = await rehome($, 'foreground')
  expect(r.text).toContain('  Open: VS Code on /ws/checkout (no code command here: no code on PATH)\n')
  expect(r.text).toContain('Resume ps-1 in VS Code:')
  expect(moves(w).length).toBe(1)
})

test('foreground moves nothing when the hand-over cannot be read', async ($, on) => {
  const w = await started($, on)
  w.handover = { status: 404, text: '{"refused":"no such session"}' }
  const r = await rehome($, 'foreground')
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
  const r = await rehome($, 'background')
  expect(first(r)).toBe('Not moved to a 2mw2lt pane:')
  expect(r.text).toContain(refused)
  expect(r.text).not.toContain('The move was asked for')
  w.moveOut.push({ code: 1, stdout: refused + '\n', stderr: '' })
  const t = await rehome($, 'foreground')
  expect(first(t)).toBe('Not brought back from its 2mw2lt pane:')
  expect(t.text).toContain(refused)
  expect(t.text).not.toContain(HANDOVER.command)
})

// Claude Code's own /background holds the name, so the module's registration of it is refused, and a hook
// matched on it still hears every /background typed (measured on 2.1.346): a name that did not register is
// passed on, and the engine's command runs as if the module were not there.
test('a registered rehome answers itself, and the engine runs nothing', async ($, on) => {
  const engine: string[] = []
  on('command.run', async (_$: unknown, run: { command: string }) => { engine.push(run.command); return { text: 'the built-in ran' } })
  const w = await started($, on)
  const r = await rehome($, 'background')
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
  w.listed.push({ name: 'rehome', description: 'Moves a job.', source: 'plugin', plugin: 'jobs' })
  await begin($)
  await w.clock.settle()
  expect(w.commands).toEqual([])
  expect(w.toasts.map(t => t.text)).toEqual(["2mw2lt's rehome was not registered: /rehome is already the jobs plugin's"])
  const r = await rehome($, 'foreground')
  expect(engine).toEqual(['rehome'])
  expect(r.text).toBe('the other plugin ran')
  expect(moves(w)).toEqual([])
})

// The module's own command, as a reload finds it in the list, is the module's to register again.
// Another plugin that registers a name after the module did replaces its spec: the module's hook reads the
// list again at the run, finds the name no longer its own, and passes the run on.
test('a name another plugin takes over after the start passes its runs on', async ($, on) => {
  const engine: string[] = []
  on('command.run', async (_$: unknown, run: { command: string }) => { engine.push(run.command); return { text: 'the other plugin ran' } })
  const w = await started($, on)
  w.listed.push({ name: 'rehome', description: 'Moves a job.', source: 'plugin', plugin: 'jobs' })
  const r = await rehome($, 'foreground')
  expect(engine).toEqual(['rehome'])
  expect(r.text).toBe('the other plugin ran')
  expect(moves(w)).toEqual([])
})

// The door's answer lost on the first send and on its resend leaves the act perhaps registered, which the
// machine may still perform: the answer says it is not known, never that nothing moved.
test('an answer lost twice says the move may have been asked for', async ($, on) => {
  const w = await started($, on)
  const lost = 'not sent: no answer\nif it may have been registered, resend with --retry=0123\n'
  w.moveOut.push({ code: 3, stdout: lost, stderr: 'id 0123\n' }, { code: 3, stdout: lost, stderr: 'id 0123\n' })
  const r = await rehome($, 'background')
  expect(moves(w).length).toBe(2)
  expect(moves(w)[1]).toContain('--retry=0123')
  expect(first(r)).toBe("Not known whether it moves: the door's answer was lost, so the move may have been asked for.")
  expect(r.text).not.toContain('Not moved')
})

// A built-in is listed at every start: the module leaves its name to it and says so in the agent's log
// alone, never in a toast the person meets each time.
test('a name the engine\'s built-in holds is logged, not toasted', async ($, on) => {
  const w = world(on, { agent: true, commandList: true, rounds: [HELD], polls: [{ watch: false, cursor: 'c1' }] })
  w.listed.push({ name: 'rehome', description: '', source: 'builtin' })
  await begin($)
  await w.clock.settle()
  expect(w.commands).toEqual([])
  expect(w.toasts).toEqual([])
  expect(w.moduleLog.map(l => l.line)).toContainEqual(expect.stringContaining("rehome was not registered: /rehome is already Claude Code's own"))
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
