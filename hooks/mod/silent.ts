import type { On } from 'claude-code'

// A silent turn draws nothing (the owner, 2026-12-12). A brain or worker with nothing to say ends
// its turn with only NO_REPLY, or Antigravity's markdown comment, where its harness must end a turn
// with text. Such a block is drawn here as nothing, in every Claude Code surface that raises the
// render site: only the drawing changes, never the stored row, what the model reads or what the
// platform records. A build that never raises the site never asks.
//
// The module's own frames wake is not drawn here: the engine skips a module's ui.render hook on the
// row its own submit made (the re-entry rule, doc 225 §5), so no hook of this plugin is asked to draw it.

// The whole of a turn's text that says nothing, as the desk reads it (console/src/desk/live-messages.ts).
export const SILENT: readonly string[] = ['NO_REPLY', '<!-- no reply -->']

// A block whose whole trimmed text is a silent line. A block that only holds one among other words
// is speech. The render site says nothing of whether a block is still streaming, so a prefix
// ("NO_") is never hidden: it could be a finished message.
export const silent = (text: unknown): boolean => typeof text === 'string' && SILENT.includes(text.trim())

export function registerSilent(on: On): void {
  // A build that refuses the matcher loses this drawing alone, never the module.
  try {
    on('ui.render', { component: 'AssistantMessage' }, ($, e, next) => {
      const props = e.props as { text?: unknown; isSummary?: true } | undefined
      if (!props || props.isSummary || !silent(props.text)) return next(e)
      const { Box } = $.ui.resolve(e)
      return Box({})
    })
  } catch { /* an older build: the engine draws its own rows */ }
}
