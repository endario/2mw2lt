---
name: disconnect
description: Use when a session finishes or the brain releases it.
---

If you leave work unfinished, checkpoint at `exit` first (`/2mw2lt:checkpoint`). Using the id it
answered `checkpointed:` with and the session name connect printed:

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/disconnect.py" --handover <checkpoint id> <session>
```

With nothing to hand over:

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/disconnect.py" <session>
```

Keep the reach armed until `detached:` confirms the exit. Removing a worktree or stopping a
hold does not end the enrollment. Remove your worktree only after `detached:`, from the
checkout root and never from inside it: move the shell to the root first, in a command that
succeeds there, then `git -C <root> worktree remove …`, `<root>` being the checkout root, where
`.claude/worktrees/` stands. A shell whose directory was removed cannot run `disconnect.py`, and
a harness that starts the session's commands there cannot start the next one once it is gone:
ZCode's fails `spawn /bin/zsh ENOENT`. #14183 is the platform's side: a session woken in a
removed worktree is resumed in it made again, empty. Bare invocation and `--help` show usage
rather than leave:

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/disconnect.py" --help
```

Connect afterwards creates a fresh epoch. A still-running incarnation already bound under
another enrollment cannot be rebound under that name; restart it if the binding refuses.
