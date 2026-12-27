import { POINTER } from './frames'

// The quiet wake (documentation/steering/plans/quiet-wake/design.md): the module reads MARKER,
// mods.json's `asyncRewake` hook on that read exits 2, and the engine starts a turn whose row is a
// task notification, which this module may hide. A prompt the module submits always draws a row, and
// the engine never asks the module's own render hook about it.

// The file the module reads, under the plugin's root. mods.json names the same path.
export const MARKER = 'hooks/wake/2mw2lt-frames'

// mods.json's `rewakeSummary`: the whole line a surface draws for the wake.
export const SUMMARY = '2mw2lt · frames'

// How long a wake may take to arrive before the pointer is submitted as a prompt instead, which draws a
// row. The engine has held a queued wake for 17 s, so only a lost one should reach this.
export const ARRIVES_MS = 60_000

// The wake as the engine words it, whatever stands before the pointer on its line. A background
// task's notification opens with its <task-id> and never matches.
const WAKE = new RegExp(`^\\s*<task-notification>\\s*<summary>[^<]*</summary>\\s*</task-notification>\\s*<system-reminder>\\s*[^\\n]*${POINTER.replaceAll('.', '\\.')}\\s*</system-reminder>\\s*$`)

export const isWake = (origin: { kind: string } | undefined, text: string) => origin?.kind === 'task-notification' && WAKE.test(text)

// Whether a user row is the wake's own line, which is drawn as nothing.
export function isWakeRow(props: unknown): boolean {
  const p = props as { text?: unknown; origin?: { kind?: string } } | undefined
  return p?.origin?.kind === 'task-notification' && p.text === SUMMARY
}
