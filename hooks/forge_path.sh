#!/bin/sh
# In a session the 2mw2lt agent launched to work as the 2mw2lt GitHub App, puts 2mw2lt's own gh first on the
# PATH of the session's commands. Any other session names no STEERING_FORGEBIN, and nothing is written.
[ -n "${STEERING_FORGEBIN:-}" ] && [ -n "${CLAUDE_ENV_FILE:-}" ] || exit 0
quoted=$(printf %s "$STEERING_FORGEBIN" | sed "s/'/'\\\\''/g")
printf "export PATH='%s':\"\$PATH\"\n" "$quoted" >> "$CLAUDE_ENV_FILE"
exit 0
