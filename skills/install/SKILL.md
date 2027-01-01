---
name: install
description: Install 2mw2lt in this repository, or on a folder of repositories as one workspace - sign in, create its workspace, admit this machine, give the App the repositories, start the agent and wire the hooks. Run it in the repository or the folder; run it again to resume, to check, or to add what is new in the folder. With --tracks it also drafts the workspace's lanes.
---

Supplied arguments: `$ARGUMENTS`.

The workspace is the supplied path, or `.` when none was supplied: a repository's checkout, or
[a folder that holds several](#a-folder-of-repositories), which become one workspace. In Codex, use the plugin
root shown for this loaded skill wherever commands name `${CLAUDE_PLUGIN_ROOT}`. In ZCode,
use the loaded skill’s “Base directory”: its parent’s parent is the plugin root. Replace
`${CLAUDE_PLUGIN_ROOT}` in each command with that absolute path; ZCode does not set it in the shell.

When the first argument is `uninstall`, this is not an install: go to [Uninstall](#uninstall) with
the arguments after it.

## 1. Run the engine

With no supplied arguments, execute on the current workspace explicitly:

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/install.py" .
```

Install drafts no lanes unless asked: pass `--tracks` through to the engine when it was supplied,
on a first install or on one already finished, and add none of your own. Without it, skip
[Draft the lanes](#2-draft-the-lanes-only-when-tracks_asked-is-true) and ask the person nothing about them.

When arguments were supplied, replace `.` with that path and its flags; quote a path containing
spaces. For example:

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/install.py" "<repository-path>" --tracks
```

An invitation code (`2MW-` and four groups of four) is passed through as given, beside the path or
alone: the engine takes it as the code, and the sign-in carries it to GitHub. It admits the GitHub
account it was made for, by login or by verified email, once. A code is optional: the sign-in also
carries the workspace's GitHub login, and an invite waiting for the account that signs in admits it.
Without a code, the approval page offers Approve only to the workspace's GitHub login: the account
that signs in decides which team the workspace lands in. When the person means to sign in as another
GitHub account, pass `--login <login>`.

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/install.py" . 2MW-7KQ4-XN2D-9HTB-M3PC
```

Bare invocation and `--help` show usage without installing:

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/install.py" --help
```

It needs Python 3.12 or later and GitHub's CLI, `gh`. Under an older `python3` it uses the newest Python
uv has installed, and where there is none it stops at once with a line saying so: the person
installs one, [with uv](https://docs.astral.sh/uv/guides/install-python/) or Homebrew, then run it again.

Its pauses outlast a foreground command: it waits up to 30 minutes for the sign-in and 15 for the
grant. In Claude Code and ZCode, run it with Bash `run_in_background: true` and
read its output as it goes; you are told when it exits. In Codex, give the command a timeout of
at least 60 minutes, or poll its running session for output until it exits. The person acts only
where it pauses:

- **`sign in`**: it prints a console address and a code, and opens the page; over SSH it opens
  nothing and prints the page for the person to open in their own browser. The person signs in
  there and approves. After approving, that browser carries on by itself: it waits for the
  workspace, then opens GitHub's page for the 2mw2lt App.
- **`github`**: the person installs the App on GitHub's page, which the browser has opened, or
  authorizes the existing installation. GitHub then sends them to a page that says whether it
  connected; when it did, they return to the terminal. Only the team's owner, signed in with GitHub,
  can do this; anyone else asks the owner. From another browser, the desk's **Connect GitHub** in
  the account menu is the same step, and the engine prints that address. A team that already holds an
  installation is not asked: the engine prints GitHub's page where the owner adds the repository.

A team new to the platform is created on the spot, from the team the operator gave the person's
GitHub account. A line `the platform is at its … cap; waiting to create your team (…)` is
progress, not a stop: tell the person, and keep waiting. A line ending `; retrying` is a console or
door that did not answer; the engine asks again on its own.

At each pause, tell the person in one line what to click, then keep waiting. The engine polls on
its own and carries on once the grant lands. Do not ask the person to confirm they have done it.

While a background run waits, when `--tracks` was supplied and the repository has no tracks
document yet (the path the `tracks` skill names), do
[Draft the lanes](#2-draft-the-lanes-only-when-tracks_asked-is-true)'s reading now: the README, the top-level layout and the open issues. Show the person nothing until
the engine ends. A run in the foreground, as in Codex, drafts them after it ends.

A run on a finished install signs nobody in and opens no page, except when the checkout's door is
the incumbent's and the platform now serves coordination. Then it prints `platform … moving` and
signs in once to move the checkout there, and its `sessions` line asks each session on the checkout
to connect again; tell the person that line. A run stopped after `machine` resumes at
the grant, with no second sign-in. A `github` line saying the engine passed a login over, or kept
the workspace's account, means `gh` could not read that token in this session; tell the person
that line: the account stands, and the Mac's screen offers the login.

Its last line is a JSON object: `{workspace, door, port, tracks, tracks_missing, tracks_asked, readiness}`.
`readiness` is whether a worker can start on this machine, said above it as `ready`, `not ready`, `waits` or `not known`, with
`kept off` for the reviews its owner keeps off. Give the person those lines and the ones under them as they stand, each with
its link, and add nothing about what will run here.
`tracks_asked` says whether `--tracks` was passed. A folder's also has `root`, `repositories`, `waiting`
(those the App does not read yet) and `charter`, the checkout its lanes are read from.

When it stops, its last line names the step and the remedy. Do what that line says, then run the
engine again. These are the stops that need a person:

- **`coordination would not create your team (…)`** or **`coordination would not install <repo> (…)`**:
  the platform refused the team or the workspace, and the line names why. Tell the person the
  line, and stop: the operator settles it.
- **`sign-in ended: That invitation code …`** or **`sign-in ended: The console does not know that invitation code …`**: the line says whether the code is unknown, used,
  lapsed or for a different GitHub account or address, and what to do. Tell the person that line; a
  code for a different account runs again with the same code once they are signed in to GitHub as
  the right one, and the others need a new code from whoever sent it.
- **`sign-in ended: GitHub signed you in as a different account than the one this machine uses …`**:
  an invite waits for the login the line names, and the browser's GitHub account is another that
  nothing waits for. Tell the person to sign in to GitHub as the named login in the browser, then
  run again.
- **`only the team's owner installs a repository`**: the person who signed in does not own the
  team. Someone who does must run the install.
- **`you are in no team`**: the account that signed in belongs to no team. Tell the person,
  and stop: they sign in with the account that owns the team, or the operator settles it.
- **`you are not a member of team <id>`**: `--team` named a team the person is not in. Run again
  with the team's address, or an id from the engine's `--team` line, or without `--team`.
- **`… you own several; name the one to install it in with --team: …`** or **`… a team you own or
  in the team of your own an operator gave you; name one with --team: …`**: the line lists each
  team's name and id; the second also lists the new team of the person's own. Ask the person which
  team the repository belongs to — a repository of another organization usually belongs in its own
  team — then run the engine again with `--team <id>`.
- **`several GitHub logins can read <repository>; name one with --gh-account: …`**: this
  machine's `gh` is signed in as more than one login that can read the repository. Ask the
  person which login the workspace's workers act as, then run the engine again with
  `--gh-account <login>`. The choice is recorded, so later runs need no flag.
- **`gh could not read the token for <login> (…)`**: `gh` is signed in to the login, but cannot
  read its token in this session, as over SSH on a Mac, whose login keychain is closed to a session
  away from its screen. The login is signed in and working: never `gh auth logout`, and never
  `gh auth login`. Tell the person to run the install at the Mac's screen, or to unlock the login
  keychain in this shell (`security unlock-keychain`), then run again. Where the line opens
  `GitHub refused <repository> to <login> (…)` and goes on with this, each cause has its remedy.

Other stops, and what to do; one not listed here names its own remedy:

- **`has no GitHub origin`**: the checkout names no `origin` on GitHub. Add it, then run again.
- **`install the GitHub CLI (gh)`**: install `gh`, then run again.
- **`gh is signed in to no GitHub account`**: run `gh auth login`, then run again.
- **`no gh account can read <repository>`**: run `gh auth login` as a login that can.
- **`<login> cannot read <repository>; name one of …`**: `--gh-account` named a login that cannot
  read the repository. Run again with one of the logins the line names.
- **`<checkout> is bound to <workspace>, which serves …`**: the checkout's origin moved away from
  the repository its workspace serves. Run `install.py uninstall` here, then install again.
- **`this machine serves <repository> from <root>, where <n> sessions are live (…)… run install
  again with --move-root`**: this is a second clone of a repository this machine already serves
  from another checkout, and sessions are working there. Installing would move the machine's
  served root to this clone and strand them. Let those sessions end first, or — only if the move
  is wanted — run the engine again with `--move-root`, which strands them; their holders then run
  `/2mw2lt:connect` again from this checkout.
- **`GitHub refused <repository> to <login> (…)`**: no signed-in login reads the repository, and
  GitHub refused the logins the line names, such as for an organization's SAML single sign-on,
  saying why for each. Settle that login's access to the organization, or run `gh auth login` as a
  login that can read the repository, then run again; a line that goes on to a token `gh` could not
  read needs a person, as above.
- **`gh could not check whether <login> reads <repository> (…)`**: GitHub gave no answer about the
  login, such as a rate limit, a server error or no network. Run the `gh api` the line names to see
  it, settle it, then run again.
- **`<the console or door> at <address> did not answer (…)`**: the network or the platform is
  down. Check the network, then run again.
- **`the device token is not a live session`**: the sign-in lapsed mid-run. Run again.
- **`sign-in ended: …`** or **`the sign-in code expired`**: the person denied the sign-in, or took
  over 30 minutes. Run again for a fresh code.
- **`coordination would not admit this machine: …`**: enrolling the machine failed. Run again; if
  it repeats, give the operator the line.
- **`the workspace's door answered <status> …`**: the door is up and erring. Run again; if it
  repeats, give the operator the line.
- **`the App does not reach <repository> yet`**: the grant took over 15 minutes. Run again once
  the owner has chosen Connect GitHub or added the repository.
- **`the workspace's door states no agent release`**: the operator deploys one.
- **`the agent release could not be installed: …`** or **`the agent release's installer
  failed: …`**: fetching, building or installing the agent failed, and the rest of the line says
  why. For `the agent needs uv`, install uv; otherwise read the error.
- **`127.0.0.1:<port> answers, but not as this machine's 2mw2lt agent`**: another program holds
  the agent's port. Stop it, then run again.
- **`the agent did not answer on 127.0.0.1:<port>`**: the machine's agent did not serve the
  workspace within a minute. Read `~/Library/Logs/2mw2lt/`; the workspace's `.env` must name the
  door its entry in `~/.config/2mw2lt/workspaces/` names.
- **`stopped at <step>…`**: the run was interrupted, or a local file could not be written. Settle
  what the line names, then run again: it resumes.

If the `/device` page says `Invalid user code`, run the engine again for a fresh code. If it says
`Too many requests`, wait a minute.

### A folder of repositories

Run on a parent folder, the engine makes one workspace of the GitHub checkouts up to three levels below
it. The person does nothing by hand in any of them. A folder's brain is Claude's.

- **Before the sign-in** it prints each repository it takes, by GitHub account, and each it leaves out
  with why. Tell the person both. `--with <owner/name>` takes in a fork or an archived one, and
  `--skip <owner/name>` leaves one out; each may be given several times. A login other than the one its
  `github` line names is chosen with `--gh-account <login>`.
- **At `sign in`** the page lists the same repositories. After the person approves, the page
  goes on to GitHub an account at a time, and says what to press for each.
- **`lanes`** says which repository's lanes the workspace uses and why. `--charter <owner/name>` chooses
  another on the first run; later it is changed in Workspace settings.
- **At the end** its `github` lines name each repository the App does not read yet and whose act is
  next. Where an organization's owner must approve, give the person the link the line carries, to send.
  The install is finished all the same: a later grant needs no second run.

Run it again after cloning another repository into the folder: it asks for that one alone. Where the App is
on its account already, the page links the App's settings on GitHub, and the person ticks it there. A second
run with nothing new signs nobody in. In the steps below, the repository is `charter`'s: draft and commit
there, and run `install.py lanes <charter>`. A null `charter` has no checkout in this folder: draft none.

**Where one of the checkouts is installed already**, its workspace takes in the others, and the `workspace` line
says so before the sign-in. Nothing of that workspace's is moved: its sessions, cards, rooms and history stay.
What its brain can read is on the `brain` line, and the report has no `charter`: draft no lanes. A folder
that holds several installed checkouts stops, naming each with its door: ask the person which one takes in the
other repositories, and run it again with `--door <that one's>`. The rest keep the workspaces they have.

## 2. Draft the lanes, only when `tracks_asked` is true

The workspace works without lanes, and install does not make anyone set them up: the owner's
ruling of 2026-12-13.
When `tracks_asked` is false, skip this section. When `tracks_missing` is false the repository
already holds a tracks document, which is kept as it is: skip it as well. Otherwise the person
asked for lanes with `--tracks`; give the workspace lanes now.

1. Read the track principles in the `tracks` skill, the repository's
   README, its top-level layout and its open issues (`gh issue list -R <repo> --limit 50`, `<repo>` being the repository the engine printed).
2. Draft a tracks document at the path in `tracks`. It needs at least:
   - `repo`: the workspace's repository;
   - `lanes`: 3 to 7 product capabilities.

   Each lane is `{id, name, hue, prefixes, outcome}`:
   - `id` is stable and never changes, even if the lane is renamed.
   - `outcome` includes its "Not:" boundary.
   - `prefixes` are the branch prefixes of the work that belongs in the lane.

   Repository upkeep is not a lane.
3. Validate it:

   ```bash
   python3 -c 'import json,sys; sys.path.insert(0,sys.argv[1]); import tracksdoc; e=tracksdoc.validate(json.load(open(sys.argv[2])), sys.argv[3]); print("\n".join(e) or "valid"); sys.exit(bool(e))' "${CLAUDE_PLUGIN_ROOT}/steering" <path> <owner/name>
   ```

4. Show the person the lanes in a few lines each: the name, the outcome and the Not boundary.
   Then ask with your question tool: accept, say what to change, or not now. Revise until they
   accept. On not now, delete the drafted document, commit nothing, and go on to
   [Connect](#3-connect): the workspace goes on without lanes, and a later run with `--tracks`
   drafts them again.
5. Give the repository a home for its knowledge when it has none: somewhere its decisions and lessons live. Set
   `index` in the tracks document to the repository's documentation index, or to
   `.2mw2lt/README.md` beside the tracks document when it has none. Unless the index already
   links a `decisions/` and a `lessons/` index, add `decisions/README.md` and
   `lessons/README.md` in the index's directory, each a title and nothing else, since git keeps
   no empty directory, and link both from the index. Run the guard the plugin ships, which checks
   every unit the index reaches:

   ```bash
   "${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/knowledge_units.py" --index <index> .
   ```

6. Commit it all on a branch `2mw2lt/tracks`, push it, and open a pull request with
   `gh pr create -R <repo> --body-file <file>`, its body the lanes accepted, written to that file first. The person accepting the lanes was the review, so offer to merge it
   now. Ask the engine how it would merge:

   ```bash
   "${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/install.py" lanes .
   ```

   Its last line is `{pr, url, head, method, auto}`. Ask with your question tool: *merge #<pr>
   now by <method>, so the board has its lanes before install ends*, or *not yet*. On merge:

   ```bash
   "${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/install.py" lanes . --merge
   ```

   It merges as the workspace's GitHub login, never past a branch rule, then waits up to two
   minutes for the board to hold the lanes; give the command at least ten. Its last line is
   `{pr, url, merged, reason?, queued?, synced?}`:
   - `synced` true: the board shows the lanes.
   - `merged` true and `synced` false: the lanes are merged and the board shows them once the
     daemon syncs the repository. A `reason` says why the board does not show them: the merged
     document was refused, and the reason says what to fix; or the board's lanes could not be
     read from this machine, and the reason names the refusal.
   - `merged` false: tell the person the `reason` in one line. `queued` means it merges itself
     once its checks pass.

   On not yet or a refused merge, the desk's **Adopt your lanes** step links the pull request
   until it merges. Do not retry the merge or ask the person to.

## The sign-ins left to the person

When the engine ends, give the person this list, to run in their own terminal for each harness they
want this machine to run and are not signed in to. Run none yourself. Where their shell has no such
command, they install that vendor's CLI first.

- `claude`: `claude auth login`
- `codex`: `codex login`, with `--device-auth` over ssh
- `opencode`: `opencode auth login`
- `devin`: `devin auth login`, with `--force-manual-token-flow` over ssh
- `antigravity`: sign in to the Antigravity app, or over ssh `agy login --no-browser`
- `zcode`: their Z.ai key, pasted when this asks for it:

  ```bash
  ~/.local/share/2mw2lt-agent/current/bin/"$(uname -s | tr A-Z a-z)-$(uname -m | sed 's/x86_64/amd64/;s/aarch64/arm64/')"/2mw2lt account add zai
  ```

## 3. Connect

Run `/2mw2lt:connect` in this session. It enrols this session, binds it and holds its stream. That
proves the door answers on this machine's credential, that a hook reached the platform, and that a
directive can reach the session. If it refuses, its line names the step to repeat.

## 4. Take the seat

This step is for a session running in the checkout it installed. When the engine ran on another
path, skip it: tell the person to open a session in that checkout and run `/2mw2lt:brain` there,
because connect enrolled this session in its own checkout, and the seat it took would be that
workspace's.

Read the seat on this session's own enrolment:

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/rest.py" /seat </dev/null
```

- **`holder` is null**: nobody steers the workspace. Ask with your question tool, once:
  *Seat this session as the workspace's brain?* Offer **Seat it**, recommended (the desk talks to
  this session, and it runs the board from now on), and **Not now** (the desk keeps its brain
  step; `/2mw2lt:brain` seats a session later). On **Seat it**, load `/2mw2lt:brain` and take up
  the role's first step, `promote.py`, without `--take-over`: the person approved a vacant seat,
  not moving a held one. Once seated, record why, open the desk (below), and only then carry on as
  the brain:

  ```bash
  "${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/verb.py" announce <session> as <account> doing "brain, seated at install on the person's approval in this session"
  ```

  `<session>` and `<account>` are the ones connect printed. If `promote.py` refuses because someone
  took the seat in the meantime, treat it as held, below.
- **`holder` is this session**: load `/2mw2lt:brain`; ask nothing.
- **`holder` is another session**: tell the person who holds it, and that the desk hands the seat
  on. Take nothing. If they want this session to steer, they type `/2mw2lt:brain` themselves.

## 5. Open the desk

Last, so the person's first view shows the seat:

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/install.py" desk .
```

Replace `.` with the workspace path the engine ran on in [Run the engine](#1-run-the-engine), when
one was supplied. It opens that workspace's own desk, `<console>/<team>/<workspace>`, in this
machine's browser. Its
last line is `{desk, opened, why?}`. When `opened` is false, give the person the address and the
`why` in one line.

When `tracks_asked` was false and `tracks_missing` true, the closing summary says in one line that
`/2mw2lt:install --tracks` drafts lanes whenever they want them; when lanes were drafted and not yet
merged, it names the pull request. It then points at the Codex hook-trust choice, which is the person's and never the
install's to make. Where a Codex CLI or ChatGPT.app is present and this machine has 2mw2lt.app,
point them at its **Keep Codex hooks trusted** onboarding step, or at the menu bar's Codex-hooks row
when that step is already answered. Where the app is absent and Codex is present, point them at
`2mw2lt codex-hooks keep` in their own terminal. Never run that command for them.

## ZCode on this machine

The agent installs ZCode's CLI and its 2mw2lt plugin, and keeps both at the release's version, from
its own clone of the plugin's mirror. Run nothing for them. The one step that stays a person's is
the key: ZCode launches only on a login holding a Z.ai key in `~/.config/claude-glm*.env`, or an
OpenCode Go account. Until then, and whenever a step the agent runs stops, the seat's kick names
what is missing on which machine.

The agent's own login also gets `zcode` in its `~/.local/bin`, where that folder holds none of its
own: the CLI the agent keeps current, on a key that login holds, or a `zcode` of the person's own
where their PATH has one. Another login on the machine gets none, and no key is copied to it.

A plugin skill is not a slash command in ZCode: connect a ZCode session with
`/skill 2mw2lt:connect`.

## Another machine, over ssh

When the person asks to make another machine a workstation, run every step there over ssh, as the
login whose workers it will run; nothing is copied from this machine. Check each step before the
next, in one pass:

1. **Python.** `python3 -c "import sys, ssl; assert sys.version_info >= (3, 12)"` must succeed.
   When it fails, as it does where Homebrew belongs to another login on the Mac, install Python 3.13
   with uv as that login's default, following uv's own instructions for
   [uv](https://docs.astral.sh/uv/getting-started/installation/) where it is missing and for
   [Python](https://docs.astral.sh/uv/guides/install-python/). Put `~/.local/bin` first on `PATH` for
   the steps below, and check again.
2. **GitHub.** Run `gh auth login -h github.com -p https -w` in the background. It prints a
   one-time code for <https://github.com/login/device>; give the person the code and say which
   account to sign in as. Over ssh, `gh` cannot reach the macOS keychain
   and stores the token in plain text; tell the person, and that `gh auth login` again at the
   machine's own screen moves it into the keychain.
3. **The plugin**, at user scope:
   `claude plugin marketplace add endario/2mw2lt`, then
   `claude plugin install 2mw2lt@2mw2lt --scope user`.
4. **The checkout and the engine**, in one run of the engine from the plugin installed there, with
   no `.`. An ssh shell has no `CLAUDE_PLUGIN_ROOT`, so read the root from that machine's
   `claude`:

   ```bash
   root=$(claude plugin list --json | python3 -c '
   import json, sys
   try:
       found = [p["installPath"] for p in json.load(sys.stdin) if (p["id"], p["scope"]) == ("2mw2lt@2mw2lt", "user")]
   except (ValueError, KeyError, TypeError):
       sys.exit("claude plugin list gave no readable list: run it by hand for why, or update the Claude CLI")
   if not found:
       sys.exit("2mw2lt is not installed at user scope on this machine: do step 3 again")
   print(found[0])') &&
   "${STEERING_PYTHON:-python3}" "$root/steering/enroll/install.py" --clone <owner/name>
   ```

   It clones the workspace's repository into `./<name>` (a path given after it is used instead),
   leaving the documentation's images out of the working tree, installs there, and, where the
   repository tracks files in LFS, sets git-lfs up and fetches them. Run the same command again to
   resume. Its sign-in prints a code, and the page for
   the person's own browser: give them the page. Where it also offers `verb.py join`, and you are
   enrolled in the workspace that machine joins, ask the person's phone first instead, with the code as printed:

   ```bash
   "${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/verb.py" join <your session> <code>
   ```

   It says how long the request stands, and the install carries on once they approve. Ask only for a code from
   an install you are running for that person. When it is refused, do what the refusal says.

On macOS the agent is loaded into the login's background session when nobody of that login is at
the screen, so it keeps running with nobody logged in.

## A fleet Mac, as its service user

When the person joins a Mac to the fleet,
the agent runs as the hidden service user `_2mw2lt`, and every launch on the machine is sandboxed.
Nothing is put in the home of the login that runs it, and no GitHub login or checkout is used. One command,
from any machine that reaches the Mac over ssh as an admin there:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/steering/host/darwin/fleet_mac.py" --host <admin@mac> join <owner/name>
```

On the Mac itself it is `sudo python3 …/fleet_mac.py join <owner/name>`. It makes `_2mw2lt`, proves that
user cannot enter that login's home, installs uv, Python, the Claude CLI and the plugin into
its home, runs the machine-only install as that user, and writes the boot job. It then lays the CI kit
as root, dormant until CI is turned on at the console: its own user `_2mw2lt_cihost`, a
`2mw2lt-ci` directory in the Mac's shared folder and the `com.2mw2lt.ci-host` LaunchDaemon.
Hand-back removes the kit with the current release's remover once the platform lets the Mac go, and keeps it while another login's agent still uses it. A run again resumes. Two things stay the person's:

- the console page and code the install prints: give them to the team's owner, who approves at
  their own desk;
- a Claude account: a 0600 `~/.config/claude-token-<name>.env` in the service home, owned by
  `_2mw2lt`.

Its own stops: **`… only a Mac …`**, **`… runs as root`**, **`… SUDO_USER …`** (run it with `sudo`
from the login whose home is to be kept), **`_2mw2lt exists and is not the account this makes`**, **`… can reach
into <home>`** (closing it is an ACL on that login's home, its person's call) and **`… no
Python until its Command Line Tools …`**. The machine-only install's own: **`HOME is …`**,
**`<root> names <repository> as its origin`** or **`<root> exists and is not a repository`** (move
it aside), and **`… does not turn sandboxing on`** (set `enabled = true` in the `agent.toml` it
names). Every other stop is the ordinary install's.

To hand the machine back:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/steering/host/darwin/fleet_mac.py" --host <admin@mac> hand-back
```

It asks the platform to take the machine back now, waits while its sessions retire and its
admission is revoked, then disposes of the kept images and removes the boot job and `_2mw2lt` with
its home. Work in an image that was never pushed goes with it. Until the platform has let go,
nothing is removed: **`still-leaving`** says what still runs, and a run again picks up.

## The foreman's key

The foreman works as installed, answering on the fleet: sessions' machines. To run it on a hosted
model instead, the workspace needs one thing — the owner's key. The team's owner sets an OpenAI API
key in the console's workspace settings, under **Foreman**. The key is write-only: the desk shows
only its last four characters and when it was set, and a key OpenAI refuses reads on the desk as
failed or revoked, with the vendor's status. One workspace's key pays for that workspace's calls
and nothing else. With the key standing, the seat benches a managed route; until a bench passes,
the foreman keeps answering on the fleet.

## Uninstall

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/install.py" uninstall
```

Add the arguments that followed `uninstall`: a workspace path, or `--machine`.

It removes what the install added on this machine:
- the hooks;
- the `.env` lines;
- the workspace's id file and its launcher;
- its entry in the machine agent's registry;
- this workspace's credential.

On a folder it does this for the folder and takes its hooks out of each checkout in it. Inside one of them it
says to use the folder.

Where a checkout's own workspace took in the others, the folder's uninstall leaves that checkout and its workspace
installed, one inside another checkout unwires that one alone, and one inside the workspace's own checkout removes all.

That is the whole of leaving: removing this machine from a workspace is a plain `uninstall`, with
no flag, and the workspace keeps serving its other machines.

With `--machine`, it then takes the machine's agent down by running the active release's own
`2mw2lt uninstall`, the act the app's Uninstall runs too, and relays what it says. The plugin goes too from
each harness the agent installed it in. That verb
refuses while the agent still serves another workspace: uninstall that one's checkout first. What
it keeps, such as a credential whose revocation failed or a served root holding work that exists
only there, it names with the remedy, and the run fails. While its release stands, deal with that
and run it again; once it has taken its release down, each is dealt with by hand: a later
`--machine` refuses by the `uninstalled` marker it left in the agent's data home, relays what the
marker lists, and says to remove that data home when each is done. A machine with no agent release
and no marker, or one whose release predates the verb, is refused by name: let the agent follow the
current release, which it can while it still serves this workspace, then run it again. Each of these
refusals comes before anything is removed. A plain `uninstall` that leaves the machine's agent serving
nothing says when `--machine` is the next step.

Two things on a Mac stay, and it says so with the command that removes each: an agent an admin set to
start at boot, such as a fleet Mac's service login, and the plugin a person added to their own Claude Code.

## Uninstall vs delete

`install` and `uninstall` act on this machine; `create` and `delete` act on the platform: a
workspace by its `<team>/<workspace>` address — never a path, an id, or a checkout's binding.

Removing a machine is `uninstall`. `delete` is only for when the person explicitly asks to delete
the workspace itself: it stops the workspace on every machine, and its name can never be reused.
After one sign-in the platform retires it and keeps its state — retiring, not erasing — so a
re-run answers that it is retired already. What an install added on this machine is still
`uninstall`'s to remove.

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/install.py" delete <team>/<workspace>
```

A team's last workspace is refused (`last-workspace`): what ends it is retiring the team, which
erases its records and is its owner's act in the desk alone — Team settings in the account menu,
then Retire. `delete <team>` retires nothing; it names that place and exits non-zero.

`create` makes the workspace on the platform at that address — the repository
`<team>/<workspace>` in the team `<team>` — and joins no machine to it:

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/install.py" create <team>/<workspace>
```

A plain `install` in a repository creates its workspace the same way when it is missing, then
admits the machine it runs on.

Install the plugin itself at user scope, from a directory that is not your home. From `~`,
`--scope project` writes into `~/.claude/settings.json`, which every repository under it then
inherits.
