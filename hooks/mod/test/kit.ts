import { test as register } from 'claude-code/testing'
export { expect } from 'claude-code/testing'

// On a loaded runner even the first session in several files timed out at the
// engine's five-second default (#8409). Give each case a hang guard, including
// those with a policy plugin. The world's simulated clock is unchanged.
const timeoutMs = 30_000
export const test: typeof register = (name, optionsOrBody, body?) =>
  typeof optionsOrBody === 'function'
    ? register(name, { timeoutMs }, optionsOrBody)
    : register(name, { timeoutMs, ...optionsOrBody }, body!)
