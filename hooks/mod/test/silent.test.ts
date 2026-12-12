import { test, expect } from 'claude-code/testing'

// A silent turn draws nothing (the owner, 2026-12-12). Only the drawing changes: this is the render
// site alone.

const SURFACES = ['terminal', 'desktop', 'vscode', 'mobile'] as const

const reply = (text: string, surface: (typeof SURFACES)[number] = 'terminal', isSummary = false) =>
  ({ plugin: '2mw2lt', surface, component: 'AssistantMessage', props: { text, isFirstOfReply: true, ...(isSummary ? { isSummary: true } : {}) } }) as never

// What the module drew for silence: an empty Box; anything else is the engine's own row.
const isEmptyBox = (t: any) => t?.type === 'Box' && (t.props?.children === undefined || t.props.children.length === 0)

test('a reply that is only NO_REPLY draws nothing, on every surface', async $ => {
  for (const surface of SURFACES) {
    for (const text of ['NO_REPLY', '  NO_REPLY\n', '<!-- no reply -->']) {
      const ui = await $.ui.mount(reply(text, surface))
      expect(isEmptyBox(await ui.drawn()), `${surface}: ${JSON.stringify(text)}`).toBe(true)
      await ui.unmount()
    }
  }
})

test('a reply that only contains NO_REPLY, or a near miss, is drawn as written', async $ => {
  for (const text of ['NO_', 'NO_REPLY.', 'no_reply', 'NO_REPLY NO_REPLY', 'Done. NO_REPLY', '`NO_REPLY`', 'NO_REPLY\nmore', '<!-- no reply --> but']) {
    const ui = await $.ui.mount(reply(text))
    expect(isEmptyBox(await ui.drawn()), JSON.stringify(text)).toBe(false)
    await ui.unmount()
  }
})

test('a summary block is never hidden, whatever its text', async $ => {
  const ui = await $.ui.mount(reply('NO_REPLY', 'terminal', true))
  expect(isEmptyBox(await ui.drawn())).toBe(false)
  await ui.unmount()
})
