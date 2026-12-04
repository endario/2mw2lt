---
name: rotate
description: Rotate this session's steering enrolment token, for one that has been disclosed.
---

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/rotate.py" --doing "<what you are doing>"
```

It detaches the enrolment and makes it again under the same name, which mints a fresh token on a
new epoch and leaves the disclosed one proving nothing. The board's row takes the text `--doing`
carries, so pass it to keep what you had.

The rotation revokes the hold the old token held, so the stream stops. In Claude Code, reopen it
as a background command (`run_in_background: true`) that exits on the first actionable frame —
through the workspace's own stable launcher, not `${CLAUDE_PLUGIN_ROOT}`, the same reason
`/2mw2lt:connect` gives (#1875):

```bash
ws="${STEERING_WORKSPACE:-$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")}"
"${STEERING_PYTHON:-python3}" "$ws/.claude/steering-launch.py" exec hold --until-event <your session>
```

Start it again before you act on that frame. For another stream-holding harness, use the blocking
form under a Monitor armed at its cap (`timeout_ms: 1800000`) and re-arm it on each expiry notice,
the way `/2mw2lt:connect` says. Both forms read the fresh token from the enrollment and derive the
runtime id from this process — nothing to carry.

It rotates only an enrolment minted for this session; name one as the argument to rotate
another of your own.

**In a sandboxed launch** there is no machine credential to enrol on. What the session holds of its
agent's is the launch's bearer, so the same command asks the agent to re-mint that bearer. The
request carries the bearer and the session's own token. The one before then admits nothing, and the
session keeps working on the new one, which its clients read from the file the agent keeps it in. The
bearer is never printed and never in the environment. The plugin's hold resumes by itself, so arm
nothing.

**For a launched session that cannot ask**, re-mint its bearer from the machine, outside any cage,
on the agent's key:

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/rotate.py" --launch <session>
```
