![2mw2lt: for the relentlessly ambitious](assets/social-preview.png)

# 2mw2lt

**Too Much Work, Too Little Time.** For people whose work has outgrown the attention they can
give its coordination.

You run several AI coding sessions at once, across tools, accounts and machines. They carry the
tasks. 2mw2lt steers the whole undertaking: it challenges the approach, has finished work
reviewed by another vendor's model, and carries each decision and lesson into what
happens next. Only the consequential calls come back to you.

Stay in the work. Hold the standard. Keep the thread.

This repository is the plugin that connects Claude Code, Codex, Antigravity and ZCode sessions to
your workspace, whether Claude, GPT, Gemini or GLM is doing the work.

## Install

You need macOS, a repository on GitHub, GitHub's CLI [`gh`](https://cli.github.com), signed in,
[uv](https://docs.astral.sh/uv/), and Python 3.12 or later, which the Mac's own is not:
[uv can install one](https://docs.astral.sh/uv/guides/install-python/).

```bash
# Claude Code
claude plugin marketplace add endario/2mw2lt && claude plugin install 2mw2lt@2mw2lt --scope user

# Codex
codex plugin marketplace add endario/2mw2lt --ref main && codex plugin add 2mw2lt@2mw2lt

# Antigravity (its agy CLI; the skills, hooks and typed tools load into the desktop app)
agy plugin install https://github.com/endario/2mw2lt

# ZCode (the official app's CLI; the plugin's frames server and hooks load by plugin)
zcode plugins marketplace add endario/2mw2lt && zcode plugins install 2mw2lt@2mw2lt
```

Then open Claude Code, Codex or ZCode in the repository and run `/2mw2lt:install` (in ZCode,
`/skill 2mw2lt:install`). Antigravity can join once one of them has set the repository up. It signs you in at
[console.2mw2lt.com](https://console.2mw2lt.com) with a one-time code, creates the
repository's workspace, admits this machine and starts the agent that serves it. If it pauses,
choose **Connect GitHub** on your desk. Run it again at any time to resume or check.

## In a session

In ZCode, put `/skill` in front and drop the slash: `/skill 2mw2lt:connect`.

| | |
| --- | --- |
| `/2mw2lt:connect` | Join the workspace and stay reachable |
| `/2mw2lt:brain` | Take the steering role, so your desk talks to this session |
| `/2mw2lt:gate` | Commission an independent review of a pull request, or a critique of a design |
| `/2mw2lt:tracks` | Place work in the workspace's lanes |
| `/2mw2lt:checkpoint` | Write down what this session knows before a compact, handover or exit |
| `/2mw2lt:disconnect` | Leave cleanly |
| `/2mw2lt:rotate` | Replace a credential that has been disclosed |

## What it does on your machine

This describes Claude Code; [the other apps](#in-codex-antigravity-and-zcode) differ. The plugin has
three parts: a mod, which runs inside the session; hooks, which run at set moments; and Python clients
in `steering/enroll/`, which the mod, the hooks and Claude run. They work with
[the 2mw2lt agent](#the-agent), a background service that `/2mw2lt:install` puts on the same machine.

**Your team can act in your session.** From the desk or the phone, a member of your team who may
write to its sessions can:

- type to it: their words arrive as a prompt, under a line saying who sent them;
- stop its turn, or run one of its slash commands;
- answer its permission dialogs and questions: allow the call, refuse it, or, where Claude offers a
  rule for a web domain, always allow it, which adds that rule to the project's local settings.

The steering session can allow one shell command, refuse a call or answer a question for you. It
cannot always allow. A turn can also be stopped by 2mw2lt, when it is stuck, and by a guest the team's
owner lets stop sessions.

**Your desk hears from the sessions in the workspace**, connected or not, once the hooks are active in
them: the session's events, with the name of the tool in use; each prompt and last reply of up to 480
bytes, a longer one being left out; what a permission or question asks, such as a command, a file path,
a web address or a question with its options, and why one was refused; and the session's model, branch
and token counts.

### The mod

- **Adds** tools named `mcp__2mw2lt__…`, for messages, checkpoints, timers and steering, and the
  `/rehome` command, which moves the conversation between a tab and a 2mw2lt pane.
- **Puts in the conversation**, besides your team's words: a note of a stop or a command from the desk;
  a line saying messages are waiting, which the `frames` tool returns; if the session's message stream
  is refused for good, why, and to reconnect or to disconnect and end; if another plugin keeps Claude
  from that tool, to run the plugin's client as a background Bash command and read and acknowledge the
  messages there; reminders, such as to write a checkpoint or update the plugin; the workspace's
  bulletin; for the steering session, its rulings; and, at a compaction, what to keep. Your team's
  words, the line and those two notices start a turn when the session is idle.
- **Runs** the clients, with `python3` or the interpreter `STEERING_PYTHON` names; `test`, to check that
  interpreter; and `mktemp` and `rm`, for a temporary file. It calls
  Claude's `Read` on a marker file of its own, to wake an idle session, and `TaskStop`, to end what a
  stop from the desk left running.
- **Sends** only to the agent, at `127.0.0.1`: the session's state, its list of slash commands, the
  mod's log lines and, while someone watches the session, the conversation, with what its tools read
  and wrote. With them goes the agent's key, read from the agent's file, or, in a session the
  agent launched, the credential made for that session.
- **Writes** a small file under the workspace's `.claude/`, saying the session can be reached; a
  checkpoint's lessons, in the temporary file; and, in a session launched for one model, which model
  answered.
- **Refuses** a subagent that would use the session's own connection, such as to connect, disconnect
  or send a message.

### The hooks

- They **send** the events above to your desk, through the agent or directly, and keep one that could
  not be sent to try again. At a permission dialog they also wait for an answer from the desk while
  yours stays open; the first answer counts.
- Before a shell command, they **refuse** a recursive delete they judge dangerous, a command matching
  their patterns for holding or printing a credential, a `pkill -f` by a broad pattern, starting
  2mw2lt's own deploy service, and a pull request merge they recognize as automatic, by an admin or
  sent through `gh api`. Some refused deletes can be allowed once, by the team's owner from the desk
  or the phone, or by a person typing in the session.
- They **allow without asking you**, in any session in an installed checkout and on that checkout's own
  repository, these `gh` commands: `pr create` as a draft, `pr edit` on the branch's own pull request,
  `pr comment`, `pr ready`, `issue create`, `issue comment`, `issue edit`, `issue close` and
  `issue view`; and, only in a session the agent launched, `pr merge` and `workflow run`. They also
  allow some of the plugin's clients, and the merge command a project has granted in writing.
- In a session the agent launched to work as the 2mw2lt GitHub App, they put 2mw2lt's own `gh` first on
  the `PATH`. The agent also points that session's `gh` and Git at the App's token over HTTPS, so
  neither uses your GitHub sign-in or SSH key for the workspace's repository.
- In the steering session they refuse question, plan and permission dialogs, since one left open would
  stall everyone else. If they cannot tell in time that it is that session, the dialog opens as in any
  other.
- They keep a connected session's turn from ending while it cannot be reached, put its short id in
  front of its title, and hand back its latest checkpoint after a compaction.

### The clients

- **Contact** your desk, directly or through the agent, and GitHub, with `gh` and `git`.
- **Use** the credentials 2mw2lt made for this machine and this session, kept in `~/.config/2mw2lt/`
  and the workspace's `.claude/`, which they send to your desk; and your own `gh` sign-in, or a token
  of the 2mw2lt GitHub App, for GitHub.
- **Run** other programs on your machine, such as `git`, `gh`, `ps` and `gitleaks`.
- **Keep** the session's messages, checkpoints, titles and connection in `steering-…` files under the
  workspace's `.claude/`.

### The install

These are the main places it and the agent write, not every file.

- **Writes** in the workspace: your desk's address in `.env`; the hooks that send events, wait for
  answers and refuse the steering session's permission dialogs, in `.claude/settings.local.json`; `steering-…` files, a launcher among them, in `.claude/`;
  and lines in `.git/info/exclude` that keep these out of your commits.
- **Writes** in your home: the agent and its tools, in `~/.local/share/2mw2lt-agent/`; its settings and
  credentials, in `~/.config/2mw2lt/`; its state and logs, in `~/.local/state/2mw2lt/` and, on a Mac,
  `~/Library/Logs/2mw2lt/`; and its service, in `~/Library/LaunchAgents/`, or `~/.config/systemd/user/`
  on Linux. An account added from the desk gets a folder of its own beside the app's, such as
  `~/.claude-<name>/`, and some need a small proxy that runs as a service too. Where the machine lacks a
  tool that sessions need, such as `jq`, it links its own into `~/.local/bin/`.
- **Changes Git's setup** in a repository that keeps files in Git LFS: where they are missing, it adds
  LFS's filters to your global Git configuration and its hooks to the clone.
- **Lets Codex**, when you install for Codex, run two of the plugin's commands without asking, one for
  pull requests and issues and one for checkpoints, by a rule file in `~/.codex/rules/`.
- **Sets Git to use your `gh` sign-in** for GitHub, when it clones the repository for you.
- **Reads** the sign-in files of Claude Code, Codex, ZCode, OpenCode and Devin, to suggest which of them
  this machine runs. Your desk is told the ones you choose, not what the files hold.

`/2mw2lt:install uninstall` takes the workspace off this machine. Add `--machine` to remove the agent
too.

### The agent

- **Runs** in the background from login, and starts again after a crash. It updates itself, this
  plugin and the copies of the AI tools it keeps.
- **Carries** events, messages and your team's answers between your sessions and your desk.
- **Reads**, on the machine, the sessions' own transcripts and records, as the hooks and clients do; the
  list of running processes; and the environment of some of them, to tell which session each belongs to.
  Of a conversation, your desk is sent the short texts above, what a watched session shows, and what
  the session itself writes to it. Its latest part can also be read by the foreman, if you gave it an
  OpenAI key, and then goes to OpenAI. A session your team moves to another machine travels sealed, so that
  your desk cannot read it: its conversation; the other files its AI tool keeps for it, which can
  hold its environment variables and copies of files it worked on; the names of its branch, commit and
  folder; and the credential it uses with the desk. An account travels sealed too, with its key and its provider's
  settings. Work a moved session has not pushed goes through your repository instead, on a branch whose
  name starts with `wip/rehome-`.
- **Reports** on the machine to your desk, every few minutes or sooner: its name, a one-way hash of its
  hardware identity, and the login it runs under; its model, processor, memory, operating system and
  measured speed; its load, disk and battery; its AI tools, the accounts signed in to them, and each
  account's plan and use of its limits; the sessions running and their folders; and each working copy's
  branch and commit, and whether it holds work not yet pushed. It also sends some of the machine's running
  processes: those left running in any linked worktree and, while the machine is overloaded, the
  busiest. Each goes with its process number, when it started or how much of the processor it uses, what
  it belongs to where the agent can tell, and the opening of its command line, with the credentials it
  recognizes removed. A busy process that belongs to none of the workspace's sessions or reviews goes
  with its program's name instead of its command line.
- **Launches** sessions your team or the steering session asks for on this machine, under the accounts
  signed in here. **By default these sessions run without asking permission for each action**; the
  hooks' refusals still apply. A setting of the machine can have Claude's own classifier judge the
  actions of its Claude sessions instead, but for those the launch allows in advance: reading the
  workspace and your home, the plugin's clients, and `git` and `gh` commands to commit, push, merge and
  the like.
- **Uses** those accounts' sign-ins to run the sessions, reviews and other model calls 2mw2lt asks for,
  and to read each account's limits from its provider. From the desk, your team can sign in, add and
  move accounts.
- **Changes Claude's settings** for those accounts, so that a launched session meets no dialog: it marks
  the workspace as trusted, answers Claude's first-run, auto-mode and Code Mode notices, turns off
  its plugin suggestions, and enables this plugin.
- **Keeps the workspace's checkout current**, except on a machine that sandboxes its sessions. It
  fetches and moves a clean `main` forward. **It removes a linked worktree** under the checkout's
  `.claude/worktrees/`, where sessions make theirs, once its work is on the main branch, it holds no
  uncommitted change and nothing is using it; files Git ignores there go with it. It removes none
  anywhere else.

### In Codex, Antigravity and ZCode

There is no mod. The plugin runs a small server beside the session instead, which gives it its messages
and some of the same tools. Which hooks run, and what your team can do from the desk, differ by app;
Codex runs none until you trust them. Installing for Codex writes no hooks in the workspace. To follow
a session, the hooks and the agent read the app's own records of it. The clients, the agent and what
your desk may receive are as above.

What becomes of what your desk receives is on the [privacy page](https://2mw2lt.com/privacy).

## License

Source-available under the [PolyForm Strict License 1.0.0](LICENSE): free for noncommercial
use; commercial use requires a paid license. Write to hello@2mw2lt.com.

[2mw2lt.com](https://2mw2lt.com) · made by [Endario Ltd](https://endario.dev)
