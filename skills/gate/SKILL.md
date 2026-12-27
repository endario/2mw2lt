---
name: gate
description: Commission an independent review of your pull request, or a critique of your design, from steering. In a workspace 2mw2lt steers, this is the review and critic gate, not the personal runner.
---

Run it from the checkout on your branch, after pushing: steering reviews the commit at `origin`,
never your working tree. Use the session name connect printed. A session in a linked worktree
claims the branch before each gate: a session holds one branch at a time.

If connect needed explicit `--provider`/`--provider-session`, keep those flags immediately after
`taking.py` or `gate.py`, for every gate action. For Codex without session exports:

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/taking.py" --provider codex --provider-session <thread-id> <your session> branch
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/gate.py" --provider codex --provider-session <thread-id> <your session> review <pr number>
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/gate.py" --provider codex --provider-session <thread-id> <your session> status <commission id>
```

Replace `<thread-id>` with the thread id used to connect, and keep that prefix for `critic`,
`cancel`, `pr` and `carry` too. The [explicit-identity reference](../connect/stream-reference.md#explicit-speaker-identity)
shows the same rule for speech and holds.

For the client's forms and flag examples, without commissioning:

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/gate.py" --help
```

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/taking.py" <your session> branch
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/gate.py" <your session> review <pr number>
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/gate.py" <your session> critic <doc path>
```

`commissioned: <id> review round <n>, choosing a judge`: the round is recorded, and steering is choosing
a reviewer from a vendor that wrote none of the branch; there is no provider to pass. `status <id>`
says who has it. A refusal you can act on is answered instead, and records no round.

Every round has a priority: ask `--priority high` when someone is waiting on it (a fast judge) and
`--priority low` when nobody is (any judge, cheap ones first, slow included). Not stated, it takes its
card's, normal unless set, which takes any judge that is not slow. `--fast` is `high`.

`--floor <rarity> --why "<reason>"` holds the series' judge to a rung of the ladder (`uncommon`,
`rare`, `epic`, `legendary`): steering takes a judge at the floor, and one rung up only when none at
it can take the round; a final round puts a vendor no earlier round used before either. Raise the
floor for what breaks if the change is wrong and whether that can be undone, never for how much
changed. Name `epic` for custody, actuation, auth or secrets, concurrency, a migration, an attestation
property, or a new mechanism others will build on; the reason is recorded beside the floor, so say why
in a sentence. A large diff in one of those can still justify it; size alone never does. A large diff
of UI, docs, tests or mechanical moves stays at its triage floor: the reviewer reads more, not deeper.
A diff too big to review is split, not escalated. Never name a model for depth: the ladder decides which models stand at each rung. Later rounds keep the floor
unless they name one. When your change proves smaller or less risky than its triage, say so to the
brain with the evidence, proposing a lower floor: the seat sets it with `card.py --lease retier`, and
the rounds already judged keep the floor they ran at. The seat may also set the series' own floor,
any rung from `uncommon`, and a goal's steward may within its ceiling (#9792): then a round you ask
below it is refused `floor-below-seat`, a round you
ask above it stands, and a round you name no floor for runs at it. The floor holds at the merge too: a
pass from a round below the floor now governing its series, by this setting or the card's, admits no
merge or carry (`pass-below-floor`, naming both) and its `2mw2lt/review` is withdrawn until a round
at the floor passes or the floor is lowered. A floor no judge meets is refused
(`floor-unservable`). `--final` declares this
round the last: it is judged at the floor it asked for, never a rung above it — a higher floor is
asked for by name — from a
vendor no earlier round used where one can take it, and after its verdict steering refuses another round, as
at the ceiling. The round at the ceiling is final without asking. The review's run details say the
floor and how the final round ran.

`--judge <vendor>[/<model>][@<effort>]` asks for a named judge — for when the owner or the brain
wants one, as in `--judge openai/sol@medium`: a family word, a tier (`openai/epic`) or an id the
judge runs. The commission is refused when the catalog
holds no such judge at the floor (`judge-unknown`, naming the judges it serves there) or when the only judges matching it wrote the
change (`judge-authored`), and a busy pinned judge waits like any gate. Never use it to steer a
verdict: the choice of judge stays steering's otherwise.

A round runs at its floor's effort (`legendary` low, `epic` medium, `rare` high, `uncommon` max),
fitted to the judge's CLI: Codex takes no `max`, so it runs `xhigh`. `--effort <effort>` runs this
commission at another (`minimal`, `low`, `medium`, `high`, `xhigh`, `max`), and so does a pin's
`@effort`; when both are given they must agree. An effort picks no judge.

A round at a `rare` floor or below on a small diff, 50 changed lines unless the team's owner set
another limit, runs read-only: no shell, network or writes. A migration, workflow, authorization,
credential, isolation, release or gate path always runs full, and so does an `epic` or final round,
so `--floor epic` is not a way to get a reviewer that runs a small change: run it yourself and let
your own result stand in the pull request. Name it only when what breaks if the change is wrong is one
of the risks above. The team's owner turns this off, or changes the limit and the paths kept full, in the console's
Workspace settings, or Team settings for every workspace; no session can.

The reviewer holds its own full tool set — shell, network, builds and tests — in a clone with no
remote, under a cage that keeps the machine's credentials and every other checkout out of its
reach — all but the reviewing CLI's own sign-in, which only Codex keeps from its tools.
It reads the repository's own persona,
`.claude/agents/code-reviewer.md` (or the one `.claude/independent-gates.map` routes the change
to) or `architecture-critic.md`, from the base commit, so a change cannot rewrite its own
reviewer; the bundled persona is the fallback. The run details name the harness and the persona.

## Beside the personal runner

In a repository 2mw2lt steers this gate replaces `/independent-review` and `/independent-critic`.

| | this gate | the runner |
|---|---|---|
| reviewer | a vendor that wrote none of the branch, chosen by usage | routed by round and usage, away from the host |
| depth, final round | `--floor`, `--effort`, `--final`; the final round from a vendor no earlier round used | `--tier`, `--complement-of` |
| tools | full inside a cage that withholds every credential but the reviewer's own | full with the host's access; `--sandbox` |
| persona | the project's, read from the base commit | the project's, read from the checkout |
| record | a fact per round, published by `2mw2lt[bot]` with a status pinned to the commit | a local artifact, published as the user |
| rounds | capped centrally, lifted by the brain, briefed with earlier findings | counted by the caller |
| scope | a pushed commit | also a local branch or uncommitted work |

The result comes to you as a `say` frame `from: gate <id>` on the stream you hold: the verdict,
each finding as `severity file:line claim`, and the reviewer's report, in several frames when it is
long. A review is also published to the pull request by `2mw2lt[bot]`, pinned to the commit it
read, with a `2mw2lt/review` status on that commit, unless the pull request closed or that commit
left it first. A critique is on the stream only.

On a major card, a review is refused `critique-not-converged` until a critique on one of the card's
branches ends `build it`. Commission the critic on the design, or ask the brain to waive it: a
`lift` of the pull request's review series, which the card then shows with who gave it.

A harness that holds no stream, Codex, is never sent that frame. It asks instead, and gets the same
text, or `pending: …` while the run is out:

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/gate.py" <your session> status <commission id>
```

When every eligible reviewer is busy, the commission waits instead of being refused: `status` reads
`queued`, with whose turn it is, why it waits and what frees it, and it is offered, highest priority first and then the
oldest, as reviewers free.
Do not commission it again: a second commission on that series is refused while it waits. One
still queued after an hour is refused, and `cancel` withdraws a queued one.

On Go, a review commissioned at a head the server has not yet observed, sent a second after the
push, is `awaiting`, not refused: GitHub's delivery of that head queues it. Do not send it again. If
a later head is observed first, or none within a minute, you are told why from `gate <id>`; one
still not commissioned an hour after you asked is refused like a queued one, naming the check
its last try was refused on. `cancel` withdraws an awaiting one too.

A critique does not await. Sent before the mirror has fetched your push, it is refused
`head-not-observed`; send the same line again a few seconds later.

Fix what you verify, push, and commission again: the next round is briefed with every earlier
round's findings. A `ship it` closes the gate. At the ceiling steering refuses another round and
the owner hears it: build or decompose.

`main` merges only a head holding the App's `2mw2lt/review`, which a pass sets on the commit it
judged. After pushing the round's own fixes past `ship it`, carry the pass to the new head, from
the branch's worktree:

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/gate.py" <your session> carry <pr number>
```

After `ship it`, never rebase. To bring the branch up to date, merge `origin/main` into the passed
head, resolve any conflicts inside that merge commit, push, and carry. Your own commits after the
pass carry too, on your word, and the carry's status names them as unreviewed: keep them to the
round's own fixes, and commission a round for anything else. One carry takes them on both
sides of up to eight merges of `main`. A head refused `serial-not-served` takes another
round. Where a merge adapted the passed change beyond its conflicts,
`review <pr number> --resolution` commissions that round on the adaptation alone: its reviewer reads
only what the head changes beyond Git's replay of the pass, and a floor the series asked for steps
down a rung; sent before GitHub delivers the head it names, it is refused `head-not-observed`, so send
it again a few seconds later. Run `carry` rather than commissioning another round.

A head dominated by recorded data (eval results, LFS pointers) is reviewed with `review <pr number>
--without-recorded`: the workspace's owner names those paths in the `review.exclude` setting, and
the round's reviewer reads the diff without them, so it does not wait on a diff that large. The
round runs at the series' own rung and spends a round of its ceiling; its status names the mode,
and its published review says how many files it left out and under which paths, so the verdict is
not read as covering them. It is refused when the workspace names no such paths, when no changed file is under them, and
when all are. A path in both `review.exclude` and `review.light.full` is left out. It cannot be
combined with `--resolution`.

For new coordination migrations, follow the repository convention.
Resolve duplicate versions before the first round.
Commission another round when judgment warrants it. A docs-only
pull request needs a review too, since a critique sets no status. Remaining serial proof gaps are
tracked in #4287; a proof gap is not an
instruction to commission another round solely for the update.

When the answer is lost, the carry says it may have landed: send the same command again with the
`--retry=<id>` it printed, and the door answers from its record rather than carrying twice.

Discovered the artifact a round is running against is wrong before it answers? Withdraw it:

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/gate.py" <your session> cancel <commission id>
```

The same line withdraws a round its commissioner left behind, when that session has gone and you
now execute the card it was commissioned for (#11925). While that session is still enrolled you are
refused `gate-commissioner-present`: ask it instead.

Whether a pull request was ever gated, by any session on this workspace, and where each review
ended and was published (#1986):

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/gate.py" <your session> pr <pr number>
```

Opening your card's draft pull request, and editing or commenting on your own, is the owner's
standing authorization: no one is asked (connect's "Gate your work" has its scope). Keep the pull
request a draft through every round. Where a workspace's standing bulletin line from the seat says how checks or merging are done, it overrides these steps. Before each round and before merging, spot-run
the tests your change touches, by name, chosen with judgment. When a change is too wide to
spot-run, dispatch the parts that read it on the CI pool with
[connect's `ci.py`](../connect/SKILL.md#gate-your-work) — a dispatch names its parts and never the
whole suite, which is the nightly's and a release's, and the brain fixes forward what they turn red. A guard that fails is run once more, wherever it runs: a pass on the
rerun passes and the flake is recorded; one that fails twice is a defect to fix, never a flake to report past. Mark it ready only after
`ship it` and the dispatch below, and the platform lands it. Once per passed head, after `ship it` and never per round, dispatch the
named parts that hold the guards your changed paths read (`ci.py <session> run --shards … --chunks …`);
that run passes before the pull request is marked ready or merged (the owner, 2026-12-06).
`--merge-scope` names the parts running the changed Go and console packages' tests from your diff, the browser guards whose own specs read a changed path (each alone on its shard), runs the suite's
checks on your head merged onto `main`, and is refused on a head without a passed review; a
console path the head holds that no browser guard reads as its own (prose, unit tests and e2e files
aside) is named in its answer with the shards to dispatch for it, and steering's other
guards are not in it, so name their shard. A change no guard reads
owes no dispatch, and a pool that cannot take it now is said in your report,
the pull request then merging on your spot-runs. A passed review, your spot-runs and that run are the
merge gate; what they miss can land on `main`, which the nightly or the release finds, and the brain
fixes it forward.

For GitHub state reads and waiting, follow
[connect's interim GitHub rule](../connect/SKILL.md#interim-github-rule).

Mark it ready once its head holds `2mw2lt/review` and its base is `main`. That status is posted a
sweep after the verdict or the carry, and you are told when it lands: a `say` frame
`from: forge #<n>` reading `review status posted on <sha>; merge now`. From there the platform merges:
its reconciler queues the readied head, merges `origin/main` in and carries the pass where the head is
behind, and hands a conflict back to you. Ask no one to merge it.

```bash
gh pr ready -R <owner>/<name> <pr number>
```

It does not land a pull request whose pass serves no live card, nor, in a repository with a merge
queue, one that changes a workflow file, which the App may not queue. Send the brain the full head of
the second with `say.py --ask`. Merge the first yourself, as you do where your harness may not run
the command above, from the branch's worktree:

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/gate.py" <your session> merge <pr number> --head <head sha>
```

It marks a draft ready, joins the base's merge queue on exactly that head and reads the entry back
(`queued at position <p>`); with no queue it squash-merges that head (`merged as <sha>`). A required
check still to report on the head, as for minutes after a push, answers `not yet:` naming it: declare
the `wait … for at` it prints and merge again when told. A required check with no run at all a
quarter hour after the head first reported one is a run GitHub has not created, as in an Actions
incident: `not yet:` says so and gives the remedy in place of a wait (#11254). `not merged:` says why it will not. Not `gh
pr merge`: while a required check has not reported, it exits 0 without enqueuing (#8458). The pass
stays pinned to your head, so carry it to any head you push as before.

Not `--auto`. Never merge a pull request whose base is another branch: it would merge into that branch. Do
not poll GitHub to learn what happens next either. The pull request's moves come to you as a
`say` frame `from: forge #<n>`: it merged, closed, or its base moved to `main` (your cue to carry
the pass and mark it ready). A pull request you never
gated is told to the session whose `taking: branch` holds its branch. A `gh` loop that waits is the
failure mode: every session on a machine shares one person's GitHub limit (#4203).

To read where its gates stand now, ask the daemon. Go does not read a pull request's draft state
or checks.

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/rest.py" "/gates?repo=<owner>/<name>&pr=<pr number>" </dev/null
```

`REJECTED … does not hold <branch>` — claim it with `taking.py`, above. `unresolved: …` — no
reviewer could take it; report the blocker rather than reviewing your own work:

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/verb.py" blocked <your session> on access "<gate blocker>"
```
