import { test, expect } from 'claude-code/testing'
import { seatCall, timerCall, SEAT_TOOLS, TIMER_TOOLS } from '../frames'
import { CASES } from './tool-cases'

// The table is data, and these cases are what the module made of it before it was: each tool's
// command, its body, or the refusal its arguments earn.
test('each typed tool builds and refuses its arguments as its cases say', async () => {
  for (const c of CASES) {
    const got = c.table === 'seat' ? seatCall(c.tool, c.args as never) : timerCall(c.tool, c.args)
    expect({ tool: c.tool, args: c.args, got }).toEqual({ tool: c.tool, args: c.args, got: c.expect })
  }
})

test('every tool in the table has a case that builds it', async () => {
  const built = (table: string) => new Set(CASES.filter(c => c.table === table && !('refused' in c.expect)).map(c => c.tool))
  for (const name of Object.keys(SEAT_TOOLS)) expect({ seat: name, built: built('seat').has(name) }).toEqual({ seat: name, built: true })
  for (const name of Object.keys(TIMER_TOOLS)) expect({ timer: name, built: built('timer').has(name) }).toEqual({ timer: name, built: true })
})
