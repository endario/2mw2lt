"""`ci.py <your session> run …`: dispatch the parts of your pushed head's guards that read your
change to the CI pool, and be told the verdict on your stream (documentation/ci/14). In a repository
without the pool, `run --workflow` dispatches one of its own workflows, with the same verdict and the
same `status` and `log` (documentation/ci/workspace-dispatch/runs-github-starts.md §3.6); what follows on
parts, the merge scope and releases is the pool's.

A merge to `main` runs the merge tier its paths select — the steering job and the Go parts one
table names — and a push runs scope only, the queue's group standing for it; the whole suite is
the full run's, and a release's tier is nearly all of it (documentation/ci/18, 31). A dispatch names its parts — shards, chunks,
the conformance, serve's fence on a real systemd — and never the whole suite, so `--all` and `all`
are refused. The tests your
change touches you spot-run where you sit (a test file, a `-run` pattern, one guard); the pool
takes the parts too wide for that and the guards your OS cannot run. `run --merge-scope` reads
the branch's change from `main` and dispatches what the queue's own table names of the merge tier,
with the parts that run the changed packages' nightly tests, the browser guards whose own specs read
the change (each alone on its shard, #13319), and the merge group's checks on the head merged onto
`main` (documentation/ci/14 §7); it is refused
on a head without a passed 2mw2lt/review. Once per passed head,
after `ship it` and never per round, the session dispatches the named parts that hold the
guards its changed paths read, and that run passes before ready or merge (the owner, 2026-12-06;
documentation/ci/14 §7). `status` reads a run once; `log` prints a failed
run's output, cut to one guard's when `--guard` names it. Each goes through
`gh` on this machine's own credential.

In the pool a release's jobs go first (documentation/ci/14 §5). A dispatch made while one runs is not refused:
the parts a CI box can run go to the boxes, which take no runner the release waits for. The mac shard
and the conformance, which a box cannot run, and the go-1 and go-2 chunks, whose tests overrun their
bounds on a box, wait for the release to end. The answer says which went and which wait. The boxes
are asked for only where the workspace's CI boxes answer to their lane (`unserved_box_lane`): where
none does, nothing is dispatched, every part waits for the release to end and then goes to the
hosts, and the answer says so (#14492). A run dispatched before a release began is never cancelled
by it: one that has started finishes where it is, and one whose scope had not run takes the boxes
when it does, holding the same parts.

A `run` whose wait registration's answer was lost is sent again under the id it printed, and the
retry answers from the record: no second dispatch, the wait bound to the run the first send made
(#9528).
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))
import json
import os
import re
import subprocess
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import atomic_file  # noqa: E402
import requestlog  # noqa: E402
from bind import Refused  # noqa: E402
from connect import branch, head, speaker_flags, speaking_as  # noqa: E402
from door import display_reply, occurrence, record, retry_args  # noqa: E402
from local_workspace import (CheckoutUnnamed, LocalReadTimeout, checkout_repository, local_read, placed_repository_id,  # noqa: E402
                             required_workspace_root)
from verb_help import error, help_requested, script_help  # noqa: E402

WORKFLOW = "steering.yml"
# The merge tier's parts, as merge-scope.sh names them (documentation/ci/18 §6) and the merge
# chunk runs: the vocabulary a --merge-scope dispatch may carry as its `parts` input.
MERGE_PARTS = ("httpapi", "coordination", "credentialscan", "machine", "console", "scripts")
# A failed job's annotations name the guards that failed; GitHub's own line on a failed step names none.
EXIT_LINE = "Process completed with exit code"
# A workflow's file name, and an input's name as GitHub takes one.
WORKFLOW_FILE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*\.ya?ml")
INPUT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ")
# The suite colours its output; a log is read as text.
ESCAPE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def gh(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["gh", *args], capture_output=True, text=True, timeout=60)


def gh_json(path: str):
    p = gh("api", path)
    if p.returncode != 0:
        raise OSError(f"gh api {path.split('?')[0]}: {p.stderr.strip() or p.returncode}")
    return json.loads(p.stdout)


def release_running(repo: str, failed=None) -> dict | None:
    """The release run live on `repo` — queued, running or waiting — or None. The pool offers its runners to queued
    jobs roughly in the order their runs were made, so a dispatch made while a release runs would take
    runners its later jobs wait for (release 44497747633, documentation/ci/14 §5): one found sends the
    dispatch to the boxes instead (`on_boxes`). A read that fails is no evidence of a release, and the
    dispatch goes on as any other: its scope reads again when it starts (late-boxes.py), which passes
    `failed` to be told why a read failed."""
    # Every live state, not queued and in_progress alone: a run also stands waiting, requested or
    # pending. Releases are cut by hand, so the newest few hold any that is live.
    try:
        runs = gh_json(f"repos/{repo}/actions/workflows/release.yml/runs?per_page=5")
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        if failed is not None:
            failed(e)
        return None
    found = runs.get("workflow_runs") if isinstance(runs, dict) else None
    for r in found or []:
        if isinstance(r, dict) and isinstance(r.get("id"), int) and r.get("status") != "completed":
            return r
    return None


# BOX_SLOW_CHUNKS are the coordination chunks a box runs past a guard's bound: go-1's credentialscan
# package hit its 600 s timeout on both box runs of 2026-12-12 (48943989398, 48950002488), and go-2's
# execution package failed in both attempts of run 49026743149, 38 minutes in all.
BOX_SLOW_CHUNKS = ("go-1", "go-2")


def on_boxes(picked: dict) -> tuple[dict, list[str]]:
    """A dispatch's parts as a release running beside it asks for them: what a CI box can run, set
    on the boxes, and the parts held for the release's end, in words. A box runs no mac shard, which
    takes the one Mac the release's own mac shard waits for, no conformance, whose fixture maps
    more memory than a box has (#12591), and neither go chunk, which it runs past a guard's
    bound (BOX_SLOW_CHUNKS). Every other part goes to the boxes, whose set carries
    ci-box and no host runner does, so none of its jobs takes a runner the release waits for
    (documentation/ci/14 §5), and the release leaves such a run alone. Serve's fence is the hosted
    runner's and goes as it was asked; its pair and the Relay contract's jobs take 2mw2lt-4c-8g-own, the
    rung a release's parts wait for, so they join the held."""
    kept, held = dict(picked), []
    asked = [n for n in picked.get("shards", "").split(",") if n]
    if "mac" in asked:
        kept["shards"] = ",".join(n for n in asked if n != "mac") or "none"
        held.append("the mac shard")
    chunks = [n for n in picked.get("chunks", "").split(",") if n]
    slow = [n for n in chunks if n in BOX_SLOW_CHUNKS]
    if slow:
        kept["chunks"] = ",".join(n for n in chunks if n not in slow) or "none"
        held.extend(f"the {n} chunk" for n in slow)
    if picked.get("conformance") == "true":
        kept["conformance"] = "false"
        held.append("the conformance")
    if picked.get("systemd") == "true":
        held.append("serve's pair")  # the workflow leaves it out of a run on the boxes
    if picked.get("relay") == "true":
        kept.pop("relay", None)
        held.append("the Relay contract")
    kept["boxes"] = "true"
    return kept, held


def waits_for_release(held: list[str]) -> str:
    """The parts held for a release's end, and what the session does about them; nothing when none."""
    if not held:
        return ""
    if len(held) == 1:
        return f"{held[0]} is held off the boxes and waits for the release: dispatch it again when it ends"
    return f"{', '.join(held[:-1])} and {held[-1]} are held off the boxes and wait for the release: dispatch them again when it ends"


# BOX_LANE is what steering.yml asks of a run on the boxes (documentation/ci/14 §5), as its lanes
# spell them: a job is offered to a runner carrying every one.
BOX_LANE = ("self-hosted", "Linux", "ci-box")
# BOX_LABELS is the setting naming the labels the workspace's CI boxes answer to; empty leaves its
# CI boxes asleep (coordination/internal/settings).
BOX_LABELS = "ci.labels.box"
# BOX_LANE_INPUT is the dispatch input that carries a lane read unserved to the run's scope, which has
# GitHub's token alone and cannot read the setting (late-boxes.py).
BOX_LANE_INPUT = "box-lane"


def unserved_box_lane(token: str) -> str:
    """Why no runner set serves the boxes' lane, or "" where one does. The labels the CI boxes answer
    to are the workspace's BOX_LABELS setting, read on the session's own enrolment; `ci-box` is the
    box class's own label, which the platform strips from any other set's, so only the box set can
    take the lane, and only where it holds every label of BOX_LANE, as GitHub matches them, without
    case (#14492: four dispatches of 2026-12-22 sat 17 to 45 minutes on a label no set served). A set
    that answers to the lane may still have no box to take a job: that wait is the wait's notice's.
    Raises `Refused` or `Unsent` as the door's reads do."""
    import session_routes

    answer = session_routes.get("/settings", token)
    rows = answer.get("settings") if isinstance(answer, dict) else None
    held = next((s.get("value") for s in rows or [] if isinstance(s, dict) and s.get("key") == BOX_LABELS), None)
    if not isinstance(held, list):
        raise session_routes.Unsent(f"coordination's settings hold no list of labels for {BOX_LABELS}")
    serve = {str(x).lower() for x in held}
    missing = [l for l in BOX_LANE if l.lower() not in serve]
    if not missing:
        return ""
    served = ", ".join(str(x) for x in held) or "no label"
    # Only ci-box is the box class's own: a set lacking Linux or self-hosted is the workspace's
    # wording, which another set may well carry.
    alone = ", which no other set may carry" if [m.lower() for m in missing] == ["ci-box"] else ""
    return f"the workspace's CI boxes answer to {served} ({BOX_LABELS}), which holds no {' or '.join(missing)}{alone}"


def known_parts(root: Path) -> tuple[list[str], list[str]]:
    """The steering shards and coordination chunks this checkout's workflow knows, as the
    workflow's own scope reads them."""
    scope = (root / ".github/scripts/steering-scope.sh").read_text()
    m = re.search(r"^ALL='\[(.*)\]'$", scope, re.M)
    shards = [s.strip('"') for s in m[1].split(",")] if m else []
    p = subprocess.run(["bash", str(root / ".github/scripts/coordination-chunk.sh"), "--list"],
                       capture_output=True, text=True, timeout=30)
    chunks = p.stdout.split() if p.returncode == 0 else []
    # The merge tier is a shard and a chunk a run may name, which `all` never holds (documentation/ci/18);
    # a workflow from before it refuses the name itself.
    return shards + ["merge"] * bool(shards), chunks + ["merge"] * bool(chunks)


def pushed_head(here: Path, on: str) -> str:
    """The commit this checkout last saw its branch pushed to, or ""."""
    return local_read(["git", "-C", str(here), "rev-parse", "-q", "--verify", f"refs/remotes/origin/{on}"],
                      f"git rev-parse origin/{on} in {here}", capture_output=True, text=True).stdout.strip()


def worktree(cwd: Path) -> Path:
    """The root of the checkout `cwd` is in: whether a repository carries the pool is its root's to say,
    from whichever directory of it the command runs. `cwd` itself where Git names no worktree."""
    top = local_read(["git", "-C", str(cwd), "rev-parse", "--show-toplevel"], f"git rev-parse --show-toplevel in {cwd}",
                     capture_output=True, text=True)
    return Path(top.stdout.rstrip("\n")) if top.returncode == 0 and top.stdout.strip() else cwd


OWN_RUN = """query($owner:String!,$name:String!,$ref:String!){repository(owner:$owner,name:$name){
databaseId defaultBranchRef{name} ref(qualifiedName:$ref){target{oid}}}}"""


def own_source(repo: str, pinned: int | None, on: str, at: str, narrowed: bool, token: str) -> tuple[int, str] | str:
    """The repository a workflow of its own is dispatched in, by GitHub's id and the name this workspace reads
    it under, which its wait is registered by: a checkout cloned before a rename still names the old one, which
    GitHub follows and no CI read answers. Or why none is dispatched on `on` at `at`. GitHub runs the
    branch as it stands there, not as this checkout last saw it; a run on the default branch is read as
    that branch's CI, which one an input may have narrowed would misstate; a name GitHub has given to another
    repository than the checkout's, `pinned` where a machine placed it, is not this one; and a verdict comes
    only of a repository this workspace reads."""
    import session_routes
    owner, _, name = repo.partition("/")
    try:
        p = gh("api", "graphql", "-f", f"query={OWN_RUN}", "-f", f"owner={owner}", "-f", f"name={name}", "-f", f"ref=refs/heads/{on}")
    except subprocess.TimeoutExpired:
        return f"GitHub did not say within 60 s where {on} stands"
    try:
        read = json.loads(p.stdout)["data"]["repository"] if p.returncode == 0 else None
        ident, default = read["databaseId"], (read["defaultBranchRef"] or {}).get("name")
        tip = ((read["ref"] or {}).get("target") or {}).get("oid")
    except (ValueError, KeyError, TypeError):
        return f"GitHub did not say where {on} stands: {p.stderr.strip() or 'its answer names no repository'}"
    if pinned is not None and ident != pinned:
        return f"GitHub's {repo} is repository {ident}, and this checkout is of {pinned}"
    if tip != at:
        return f"GitHub has {on} at {tip[:12] if tip else 'nothing'}, not {at[:12]}: fetch, and push what you mean to run"
    if on == default and narrowed:
        return (f"{on} is the default branch, whose runs are read as its CI, and an input may narrow this one: "
                "run it without --input, or from a branch")
    try:
        return ident, session_routes.source_name(ident, token)
    except (session_routes.Refused, session_routes.Unsent) as e:
        return f"this workspace did not read {repo} as a repository of its own, so no verdict would reach you: {e}"


def own_dispatch_refused(workflow: str, inputs: dict, said: str) -> str:
    """Why GitHub started no run of a repository's own workflow. GitHub's words quote an input's value, which
    is the caller's and may be a secret, so with inputs given only its status and the names it speaks of are said."""
    status = re.search(r"HTTP (\d{3})", said)
    if inputs:
        over = ", ".join(name for name in inputs if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", said))
        why = ("GitHub refused it" + (f" (HTTP {status[1]})" if status else "") + (f", naming input {over}" if over else "")
               + f": read what {workflow} takes under workflow_dispatch")
    else:
        why = said or "GitHub refused it without saying why"
    if status and status[1] == "404":
        why += f". GitHub dispatches a workflow only once its file is on the default branch: is {workflow} there?"
    return why


REVIEW = "2mw2lt/review"


def review_passed(repo: str, at: str) -> str | None:
    """None when `at` holds a passed 2mw2lt/review, as a commit status (the App's carrier) or a check
    run, or else what it holds, in words. A merge-scope dispatch is made only after
    `ship it` (the owner, 2026-12-04, 2026-12-06): dispatched every round it took half the session pool
    (documentation/ci/14 §7). This is a gate on the pool's load, not on authority: main
    still merges only on the App's own check (documentation/steering/162). Only `success` passes: the
    gate's claim is a passed review, not GitHub's looser required-check rule."""
    try:
        runs = gh("api", f"repos/{repo}/commits/{at}/check-runs?check_name={REVIEW.replace('/', '%2F')}&filter=latest")
        status = gh("api", f"repos/{repo}/commits/{at}/status")
    except subprocess.TimeoutExpired:
        return f"GitHub did not answer for its {REVIEW} within 60 seconds"
    held, unread = [], []
    for name, read, rows, key, field in (("check runs", runs, "check_runs", "name", "conclusion"),
                                          ("statuses", status, "statuses", "context", "state")):
        if read.returncode != 0:
            unread.append(f"its {name} ({read.stderr.strip()[:160]})")
            continue
        try:
            entries = json.loads(read.stdout).get(rows) or []
        except (ValueError, AttributeError):
            unread.append(f"its {name} (an answer that could not be read)")
            continue
        for e in entries:
            if not isinstance(e, dict) or e.get(key) != REVIEW:
                continue
            if e.get(field) == "success" and (key == "context" or e.get("status") == "completed"):
                return None
            held.append(e.get(field) or e.get("status") or "pending")
    if unread:
        return f"GitHub did not answer for {' or '.join(unread)}"
    return f"its {REVIEW} is {held[0]}" if held else f"it holds no {REVIEW}"


def scoped(script: Path, here: Path, at: str) -> subprocess.CompletedProcess:
    """A scope script's answer for this head's change from its merge-base with `origin/main`."""
    base = local_read(["git", "-C", str(here), "merge-base", at, "refs/remotes/origin/main"],
                      f"git merge-base {at[:12]} origin/main in {here}", capture_output=True, text=True)
    if base.returncode != 0 or not base.stdout.strip():
        raise ValueError("origin/main is not here to scope the change from: fetch it, then run")
    try:
        p = subprocess.run(["bash", str(script), base.stdout.strip(), at],
                           capture_output=True, text=True, timeout=60, cwd=str(here))
    except subprocess.TimeoutExpired:
        raise ValueError(f"{script.name} did not answer within 60 s") from None
    if p.returncode != 0:
        raise ValueError(f"{script.name} did not answer: {(p.stderr.strip() or p.stdout.strip())[:200]}")
    return p


def dispatch_scope(here: Path, at: str) -> tuple[list[str], list[str], bool, list[str], list[str], str, bool]:
    """The shards, chunks and conformance that run the nightly tests of the packages this head
    touches, which the merge tier skips: dispatch-scope.sh (documentation/ci/14 §7). Beside them, the
    browser guards the change can break, as `shard|label` (each runs alone on its shard), and the
    console paths no browser guard reads as its own, which it cannot judge, with the shards those guards
    stand on (#13319); and whether the change reads what the Relay contract's jobs read, the visual
    surfaces' tests only the nightly ran, which the dispatch then runs inside itself (documentation/ci/18
    §5, #13378). A checkout from before it owes none."""
    script = here / ".github/scripts/dispatch-scope.sh"
    if not script.is_file():
        return [], [], False, [], [], "", False
    said: dict[str, str] = {}
    guards: list[str] = []
    unread: list[str] = []
    drawn = ""
    for line in scoped(script, here, at).stdout.splitlines():
        key, _, value = line.partition("=")
        if key == "guard":
            guards.append(value)
        elif key == "unread":
            unread.append(value)
        elif key == "drawn":
            drawn = value
        else:
            said[key] = value
    if said.get("conformance") not in ("true", "false") or "shards" not in said or "chunks" not in said:
        raise ValueError("dispatch-scope.sh answered without its shards, chunks and conformance")
    return ([n for n in said["shards"].split(",") if n], [n for n in said["chunks"].split(",") if n],
            said["conformance"] == "true", guards, unread, drawn, said.get("relay") == "true")


def merge_scope(here: Path, at: str) -> tuple[bool, str]:
    """What the merge tier runs for this head's change from `main`, as the queue's own group will
    read it: merge-scope.sh, the one table a merge group reads (documentation/ci/18 §6), run here
    on the same checkout over the branch's diff from its merge-base with `origin/main`. Raises
    ValueError with the refusal's words; a scope that names nothing is (False, "") — a change the
    suite never reads, which the queue's group answers with the checks alone."""
    script = here / ".github/scripts/merge-scope.sh"
    if not script.is_file():
        raise ValueError("this checkout has no .github/scripts/merge-scope.sh; --merge-scope needs the merge tier's own table")
    p = scoped(script, here, at)
    steering = parts = None
    for line in p.stdout.splitlines():
        if line.startswith("steering="):
            flag = line.partition("=")[2]
            if flag not in ("true", "false"):
                raise ValueError(f"merge-scope.sh answered steering={flag}, not true or false")
            steering = flag == "true"
        elif line.startswith("parts="):
            parts = line.partition("=")[2].split()
    if steering is None or parts is None:
        raise ValueError("merge-scope.sh answered without its steering flag and parts")
    unknown = [name for name in parts if name not in MERGE_PARTS]
    if unknown:
        raise ValueError(f"merge-scope.sh named no part of the merge tier: {', '.join(unknown)}")
    return steering, " ".join(parts)


def takes(here: Path, at: str, *names: str) -> bool:
    """Whether the pushed head's workflow, which the run takes, declares each input named: GitHub
    refuses a dispatch carrying an input its workflow does not take."""
    p = local_read(["git", "-C", str(here), "show", f"{at}:.github/workflows/{WORKFLOW}"],
                   f"git show {at[:12]}:.github/workflows/{WORKFLOW} in {here}", capture_output=True, text=True)
    return p.returncode == 0 and all(re.search(rf"^      {re.escape(n)}:$", p.stdout, re.M) is not None for n in names)


def takes_checks(here: Path, at: str) -> bool:
    """Whether the pushed head's workflow, which the run takes, declares the `checks` input."""
    return takes(here, at, "checks")


def merge_refusal(here: Path, at: str) -> str | None:
    """Why the checks job would refuse this head merged onto main, or None. merge-main.sh, the step
    that job runs, answers it in --judge mode against a just-fetched main, so the dispatch and the job
    share one judgment and a run the job would refuse never waits on the pool (#13096). The script is
    main's, so a head branched before --judge is judged too. What the script could not judge, or a
    git that does not answer, is left for the job's own refusal."""
    try:
        subprocess.run(["git", "-C", str(here), "fetch", "--quiet", "origin",
                        "+refs/heads/main:refs/remotes/origin/main"],
                       capture_output=True, text=True, timeout=60)
        script = subprocess.run(["git", "-C", str(here), "show", "refs/remotes/origin/main:.github/scripts/merge-main.sh"],
                                capture_output=True, text=True, timeout=10)
        if script.returncode != 0:
            return None
        judged = subprocess.run(["bash", "-s", "--", "--judge", at, "refs/remotes/origin/main"], input=script.stdout,
                                cwd=here, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return None
    if judged.returncode != 1:
        return None
    said = [line.split("::", 2)[2] for line in judged.stdout.splitlines() if line.startswith("::error ") and line.count("::") >= 2]
    return "; ".join(said) or "merge-main.sh refused it"


# A keyed send's dispatch record outlives its answer by a week: long enough for every retry, short
# enough that a busy workspace keeps no unbounded pile (#9528).
DISPATCH_KEEP = 7 * 86400


def dispatch_record(ws: Path, key: str) -> Path:
    """One keyed send's dispatch record, named by its key's digest — the key itself is a bearer
    secret, so what is written down is the digest, greppable across client and log (#1867)."""
    return ws / ".claude" / "ci-dispatches" / f"{requestlog.of_key(key)}.json"


def dispatched(ws: Path, key: str) -> dict | None:
    """What the send under `key` dispatched, or None when no record of it stands. None means no
    record, not that nothing was dispatched: the record follows the dispatch, so a crash between
    the two, a swallowed write, a corrupt record or one past its week leaves the retry
    dispatching afresh — #9528's known window, a run's width."""
    try:
        got = json.loads(dispatch_record(ws, key).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(got, dict) or not (isinstance(got.get("run"), int) and not isinstance(got["run"], bool)
                                         and got["run"] >= 1):
        return None
    for field in ("head", "branch", "repo", "named"):
        if not isinstance(got.get(field), str) or not got[field]:
            return None
    return got


def write_dispatch_record(ws: Path, key: str, record: dict) -> None:
    """Publish what a send dispatched, before its wait is registered: a retry reads this instead
    of dispatching again. Never raises — the send stands without its record; only its retry would
    dispatch afresh, as it had to before the record was written (#9528)."""
    try:
        path = dispatch_record(ws, key)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_file.write_atomic(path, json.dumps(record), 0o600)
        for old in path.parent.glob("*.json"):
            try:
                if old != path and time.time() - old.stat().st_mtime > DISPATCH_KEEP:
                    old.unlink()
            except OSError:
                pass
    except OSError:
        pass


def parse_run(argv: list[str]) -> dict | str:
    """`run`'s flags as the dispatch's inputs, or why they are malformed. A list is names
    separated by commas or `none`; the whole suite — `--all`, or `all` among the names — is the
    nightly's and a release's, never a dispatch's, whose parts it names (documentation/ci/14).
    `--merge-scope` takes no other part flag: it asks the merge tier's own table what the change
    reads, and the dispatch is whatever that names. `--systemd` runs serve's fence on a real systemd
    on GitHub's hosted runner, and its pair on our CI hosts (documentation/ci/29).
    `--workflow` names a workflow file of the repository's own, and each `--input` one of its inputs."""
    SCOPE_ONLY = "--merge-scope names its own parts: give it no other part flag"
    OWN_ONLY = "--workflow runs a workflow of the repository's own: beside it goes only --input <name>=<value>"
    picked: dict = {}
    it = iter(argv)
    for a in it:
        flag, _, value = a.partition("=")
        if flag == "--workflow":
            if picked:
                return OWN_ONLY
            value = value or next(it, "")
            if not WORKFLOW_FILE.fullmatch(value):
                return "--workflow takes a workflow's file name, such as ci.yml"
            picked.update(workflow=value, inputs={})
        elif flag == "--input":
            if "workflow" not in picked:
                return "--input is an input of the workflow named before it: --workflow <file> --input <name>=<value>"
            name, given, value = (value or next(it, "")).partition("=")
            if not given or not INPUT_NAME.fullmatch(name) or name in picked["inputs"]:
                return "--input takes <name>=<value>, each name once"
            picked["inputs"][name] = value
        elif "workflow" in picked:
            return OWN_ONLY
        elif a == "--all":
            return "the whole suite is the full run's: name the parts your change reads"
        elif a == "--merge-scope":
            if picked:
                return SCOPE_ONLY
            picked["merge_scope"] = True
        elif a in ("--conformance", "--no-conformance"):
            if picked.get("merge_scope"):
                return SCOPE_ONLY
            picked["conformance"] = "true" if a == "--conformance" else "false"
        elif a == "--systemd":
            if picked.get("merge_scope"):
                return SCOPE_ONLY
            picked["systemd"] = "true"
        elif a in ("--shards", "--chunks") or a.startswith(("--shards=", "--chunks=")):
            if picked.get("merge_scope"):
                return SCOPE_ONLY
            name, _, value = a.partition("=")
            value = value or next(it, "")
            names = value.split(",")
            if not re.fullmatch(r"[a-z0-9-]+(,[a-z0-9-]+)*", value) or name[2:] in picked \
                    or len(names) > 1 and ("all" in names or "none" in names):
                return f"{name} takes names separated by commas, or none"
            if "all" in names:
                return f"{name} all is the whole suite: name the {name[2:]} your change reads, or none"
            picked[name[2:]] = value
        else:
            return f"run does not take {a}"
    if not picked:
        return ("run needs the parts your change reads: --shards, --chunks, --conformance, --systemd or --merge-scope, "
                "or --workflow <file> in a repository without the pool")
    return picked


def dispatch_inputs(picked: dict, at: str, session: str, known: tuple[list[str], list[str]], merge_parts: str) -> tuple[dict, list[str]]:
    """The workflow's inputs for a dispatch's parts, and the parts its answer names: an omitted part is
    none. A shard or chunk this checkout's workflow does not know raises ValueError saying so."""
    inputs, named = {"head": at, "session": session}, []
    for part, names in zip(("shards", "chunks"), known):
        asked = picked.get(part, "none")
        unknown = [n for n in asked.split(",") if n not in ("all", "none") and n not in names]
        if unknown:
            raise ValueError(f"no such {part[:-1]}: {', '.join(unknown)}; this checkout's are {', '.join(names)}")
        inputs[part], named = asked, named + [f"{part} {asked}"]
    if merge_parts:
        inputs["parts"], named = merge_parts, named + [f"parts {merge_parts}"]
    inputs["conformance"] = "true" if picked.get("conformance") == "true" else "false"
    if picked.get("conformance") == "true":
        named.append("conformance")
    if picked.get("systemd") == "true":
        inputs["systemd"], named = "true", named + ["serve's fence and pair on a real systemd"]
    if picked.get("checks") == "true":
        inputs["checks"], named = "true", named + ["the checks on its merge with main"]
    if picked.get("relay") == "true":
        inputs["relay"], named = "true", named + ["the Relay contract"]
    if picked.get("guards"):
        # The browser guards a merge scope picked run alone on their shards (#13319).
        count = len(picked["guards"].splitlines())
        inputs["guards"] = picked["guards"]
        named.append(f"{count} browser guard{'s' * (count != 1)} alone")
    return inputs, named


def nothing_to_run(picked: dict) -> bool:
    """Whether a dispatch's parts name nothing the workflow would run."""
    return (picked.get("shards", "none") == "none" and picked.get("chunks", "none") == "none"
            and picked.get("conformance", "false") != "true" and picked.get("systemd") != "true"
            and picked.get("checks") != "true" and picked.get("relay") != "true")


def main(argv: list[str]) -> int:
    if help_requested("ci", argv):
        print(script_help("ci", topic=argv[0] if len(argv) == 2 else None))
        return 0
    try:
        argv, retry_id = retry_args(argv)
    except ValueError as why:
        return error("ci", str(why))
    parsed = speaker_flags(argv)
    if parsed is None or len(parsed[1]) < 2 or parsed[1][1] not in ("run", "status", "log"):
        return error("ci", "ci requires a session and run, status or log")
    flags, (session, kind, *rest) = parsed
    if not session or session.startswith("-") or re.search(r"\s", session):
        return error("ci", "ci requires a session name")
    if retry_id is not None and kind != "run":
        return error("ci", f"ci {kind} does not take --retry=<id>")
    here = Path.cwd()
    try:
        repo = checkout_repository(here)
    except CheckoutUnnamed as why:
        print(f"this checkout names no repository to run on: {why}", file=sys.stderr)
        return 1
    if kind == "run":
        picked = parse_run(rest)
        if isinstance(picked, str):
            return error("ci", picked)
        ws = required_workspace_root(Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()))
        return run(ws, here, repo, session, flags, picked, retry_id)
    if not rest or not re.fullmatch(r"[0-9]+", rest[0]):
        return error("ci", f"ci {kind} requires a run id")
    run_id = int(rest[0])
    import session_routes
    try:
        if placed_repository_id(here) is not None:
            # The name a placed clone recorded may since be another's, where the same id is no run of this one.
            ws = required_workspace_root(Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()))
            repo = session_routes.current_repository(here, repo, speaking_as(ws, session, flags)[1])
    except (Refused, CheckoutUnnamed, session_routes.Refused, session_routes.Unsent) as e:
        print(f"run {run_id} was not read: this checkout's repository was not: {e}", file=sys.stderr)
        return 1
    if kind == "status" and len(rest) == 1:
        return status(repo, run_id)
    if kind == "log" and (len(rest) == 1 or len(rest) == 3 and rest[1] == "--guard" and rest[2]):
        return log(repo, run_id, rest[2] if len(rest) == 3 else None)
    return error("ci", f"ci {kind} takes a run id" + (" and --guard <label>" if kind == "log" else ""))


def run(ws: Path, here: Path, repo: str, session: str, flags, picked: dict, retry_id: str | None) -> int:
    """Dispatch the run on this checkout's pushed head and register its wait. A retry under the
    id a send printed is answered from the record: it dispatches nothing again, and its wait
    binds to the run the first send made, which the door replays under the same key (#9528)."""
    import refusal
    import session_routes
    here = worktree(here)
    key = retry_id or occurrence()
    prior = dispatched(ws, key) if retry_id is not None else None
    if prior is not None:
        try:
            session, token = speaking_as(ws, session, flags)
        except Refused as why:
            print(str(why), file=sys.stderr)
            return 1
        run_id, read_as = prior["run"], prior["repo"]
        if "source" in prior:
            # The repository may have been renamed since the first send, and a wait is read by its name now.
            try:
                read_as = session_routes.source_name(prior["source"], token)
            except (session_routes.Refused, session_routes.Unsent) as e:
                print(f"its wait was not registered: this run's repository was not read: {e}", file=sys.stderr)
                return 1
        url = f"https://github.com/{prior['repo']}/actions/runs/{prior['run']}"
        said = (f"dispatched {prior['run']} on {prior['head'][:12]} by that id: {prior['named']} {url}"
                f"{prior.get('note', '')}")
        body = {"kind": "run", "repo": read_as, "run": prior["run"],
                "head": prior["head"], "branch": prior["branch"]}
    else:
        pool, own = (here / ".github/scripts/steering-scope.sh").is_file(), picked.get("workflow")
        if pool and own is not None:
            print("--workflow is for a repository without the pool; this one dispatches the pool's parts: "
                  "--shards, --chunks, --conformance, --systemd or --merge-scope", file=sys.stderr)
            return 1
        if not pool and own is None:
            # A tenant's repository runs its own CI, so the refusal says how its guards run instead of
            # leaving the worker to ask the seat off the record (#13560).
            reason = ("no pool here: this repository carries no .github/scripts/steering-scope.sh, the steering "
                      "workflow that defines the pool's parts. Its CI is its own workflows: one "
                      "that takes workflow_dispatch runs by name: "
                      f"ci.py {session} run --workflow <file> [--input <name>=<value>]. Otherwise run the guards "
                      "your change touches as the repository's own instructions say. A guard that no workflow runs and "
                      "this machine cannot, such as one that needs a container runtime or a database it lacks, is the seat's to run: "
                      f"after ship it, ask for it on the record with verb.py blocked {session} on access "
                      "\"<the guards and the command that runs them>\". While your own round, run or merge is in "
                      "flight a block is held as that wait and files nothing, so file it again with verb.py blocked once that settles")
            record("ci", reason, ws)
            return 1
        on, at = branch(here), head(here)
        if not on or not at:
            print("this checkout is on no branch, or no commit", file=sys.stderr)
            return 1
        pushed = pushed_head(here, on)
        if pushed != at:
            print(f"{at[:12]} is not pushed: origin/{on} is at {pushed[:12] or 'nothing'}. "
                  "The run is of what the branch holds; push, then run", file=sys.stderr)
            return 1
        workflow, read_as = WORKFLOW, repo
        if own is not None:
            # A workflow of the repository's own (documentation/ci/workspace-dispatch/runs-github-starts.md
            # §3.6): its inputs are GitHub's to check, and it has no merge scope and no release to yield to.
            try:
                session, token = speaking_as(ws, session, flags)
            except Refused as why:
                print(str(why), file=sys.stderr)
                return 1
            workflow, inputs, note = own, picked["inputs"], ""
            # A clone the machine placed is named by its repository's id: the name it recorded may since
            # be another's.
            try:
                repo = session_routes.current_repository(here, repo, token)
                found = own_source(repo, placed_repository_id(here), on, at, bool(inputs), token)
            except (CheckoutUnnamed, session_routes.Refused, session_routes.Unsent) as e:
                found = f"this checkout's repository was not read: {e}"
            if isinstance(found, str):
                print(f"not dispatched: {found}", file=sys.stderr)
                return 1
            source, read_as = found
            # Its inputs by name alone: a value is the caller's, and this line is printed and kept.
            named = [own + (f" with {', '.join(inputs)}" if inputs else "")]
        else:
            merge_parts = ""
            if picked.get("merge_scope"):
                if on == "main":
                    print("the merge scope is a branch's change from main; this checkout is on main", file=sys.stderr)
                    return 1
                try:
                    steering, merge_parts = merge_scope(here, at)
                    shards_owed, chunks_owed, conformance, guards, unread, stand, relay = dispatch_scope(here, at)
                except ValueError as why:
                    print(str(why), file=sys.stderr)
                    return 1
                shards_owed = ["merge"] * steering + shards_owed
                chunks_owed = ["merge"] * bool(merge_parts) + chunks_owed
                # A merge group runs the checks on every entry, so the merge scope does too (#12665), and a
                # branch that cannot is told so rather than passed without them.
                if not takes_checks(here, at):
                    print(f"not dispatched: {at[:12]}'s {WORKFLOW} predates the checks a merge scope runs: merge "
                          "origin/main into the branch, push, carry the pass to that head, then dispatch", file=sys.stderr)
                    return 1
                refused = merge_refusal(here, at)
                if refused is not None:
                    print(f"not dispatched: {at[:12]}'s checks would refuse it merged onto main — {refused}. Merge "
                          "origin/main into the branch, push, carry the pass to that head, then dispatch", file=sys.stderr)
                    return 1
                held = review_passed(repo, at)
                if held is not None:
                    print(f"not dispatched: no passed {REVIEW} is established on {at[:12]} — {held}. The merge scope is "
                          "dispatched only after ship it, on a head holding a passed review (documentation/ci/14 §7). It runs "
                          f"once a round passes this head, or once `gate.py <session> carry <pr>` carries a pass "
                          "to it. Until then, spot-run what you touch",
                          file=sys.stderr)
                    return 1
                picked = {"shards": ",".join(shards_owed) or "none",
                          "chunks": ",".join(chunks_owed) or "none",
                          "conformance": "true" if conformance else "false", "checks": "true"}
                if relay:
                    picked["relay"] = "true"
                if guards:
                    picked["guards"] = "\n".join(guards)
                if unread:
                    # Every browser guard draws these and none reads one as its own, so which can break
                    # is not known here: said, with where those guards stand (#13319).
                    print(f"browser guards: none reads {', '.join(unread)} as its own, though every one draws "
                          f"{'it' if len(unread) == 1 else 'them'}; which can break is not known here. If you expect "
                          "one to, dispatch the shards they stand on: "
                          f"ci.py <session> run --shards {stand or 'browser1,browser2,browser3,browser5,browser6,console'}",
                          file=sys.stderr)
            shards, chunks = known_parts(here)
            try:
                inputs, named = dispatch_inputs(picked, at, session, (shards, chunks), merge_parts)
            except ValueError as why:
                print(str(why), file=sys.stderr)
                return 1
            if nothing_to_run(picked):
                print("nothing is selected: no shard, no chunk, no conformance and no systemd", file=sys.stderr)
                return 1
            try:
                session, token = speaking_as(ws, session, flags)
            except Refused as why:
                print(str(why), file=sys.stderr)
                return 1
            # A release's jobs go first (documentation/ci/14 §5). One running beside this dispatch
            # refuses none of it: what a box can run goes to the boxes, which take no runner the release
            # waits for, and the rest wait for the release to end. A read that fails is no evidence of
            # one, and the dispatch goes as it was asked. The boxes are asked for only where the
            # workspace's CI boxes answer to their lane: where none does, or the setting cannot be read,
            # nothing is dispatched and every part waits for the release (#14492).
            release, waiting, note = release_running(repo), [], ""
            if release is not None:
                where = release.get("html_url") or f"https://github.com/{repo}/actions/runs/{release['id']}"
                try:
                    unserved = unserved_box_lane(token)
                    held = f"no runner set serves the boxes' lane: {unserved}" if unserved else ""
                except (session_routes.Refused, session_routes.Unsent) as e:
                    # A read that failed says what it could not learn, and no more.
                    held = f"whether a runner set serves the boxes' lane could not be read ({e})"
                if held:
                    print(f"not dispatched: release {release['id']} is running, a release's jobs go first "
                          f"(documentation/ci/14 §5), and {held}. "
                          "Every part is held until the release ends and then goes to the hosts: dispatch again "
                          f"when it ends: {where}", file=sys.stderr)
                    return 1
                picked, waiting = on_boxes(picked)
                inputs, named = dispatch_inputs(picked, at, session, (shards, chunks), merge_parts)
                if nothing_to_run(picked):
                    print(f"not dispatched: release {release['id']} is running, and a release's jobs go first "
                          f"(documentation/ci/14 §5); {waits_for_release(waiting)}: {where}", file=sys.stderr)
                    return 1
                inputs["boxes"] = "true"
                # The answer says which parts went to the boxes and which wait, as the run's verdict will.
                note = (f" — on the boxes, since release {release['id']} is running: a box takes no runner the "
                        "release waits for, nor does a Mac CI host, which takes the parts the overflow lane lists "
                        "and holds them while none hosts CI: cancel and dispatch again after the release if they "
                        "have not started; "
                        "a box is three to six times slower than a host on the long shards, "
                        "so the verdict takes longer")
                if waiting:
                    note += f"; {waits_for_release(waiting)}"
            elif takes(here, at, BOX_LANE_INPUT):
                # No release live, one may begin before this run's scope runs, and the scope cannot read the
                # lane for itself: a lane read unserved here goes with the dispatch, so a scope that finds a
                # release begun keeps the run on its lane (#14492). A lane served or unreadable sends nothing,
                # and the scope yields the slots as it did. A head whose workflow takes no such input is
                # sent none: GitHub refuses a dispatch carrying one.
                try:
                    if unserved_box_lane(token):
                        inputs[BOX_LANE_INPUT] = "false"
                        note = (" — no runner set serves the boxes' lane, so a release that begins before this "
                                "run's scope runs leaves it on the hosts' lane")
                except (session_routes.Refused, session_routes.Unsent) as e:
                    # Said, since the dispatch goes without the reading and the scope will not know.
                    print(f"the boxes' lane could not be read ({e}): a release that begins before this run's scope "
                          "runs may send it to the boxes' lane", file=sys.stderr)
        fields = ["-f", f"ref={on}", "-F", "return_run_details=true"]
        for k, v in inputs.items():
            fields += ["-f", f"inputs[{k}]={v}"]
        try:
            p = gh("api", "-X", "POST", f"repos/{repo}/actions/workflows/{workflow}/dispatches", *fields)
        except subprocess.TimeoutExpired:
            # Not raised: the error would print the command, its inputs' values among it.
            print(f"GitHub did not answer the dispatch of {workflow} within 60 s, so it may have started a run: "
                  f"look for one on {on} before dispatching again", file=sys.stderr)
            return 1
        try:
            answer = json.loads(p.stdout) if p.returncode == 0 else {}
        except ValueError:
            answer = {}
        run_id = answer.get("workflow_run_id")
        if not isinstance(run_id, int) or run_id < 1:
            if own is not None and p.returncode != 0:
                why = own_dispatch_refused(own, inputs, p.stderr.strip())
            else:
                why = ("" if own is not None else p.stderr.strip()) or "GitHub answered the dispatch without naming its run"
            print(f"not dispatched: {why}", file=sys.stderr)
            return 1
        # The note rides the record too, so a retry's answer says the same.
        sent = {"run": run_id, "head": at, "branch": on, "repo": read_as, "named": ", ".join(named)}
        if own is not None:
            sent["source"] = source
        if note:
            sent["note"] = note
        write_dispatch_record(ws, key, sent)
        said = f"dispatched {run_id} on {at[:12]}: {', '.join(named)} {answer.get('html_url') or ''}{note}".rstrip()
        body = {"kind": "run", "repo": read_as, "run": run_id, "head": at, "branch": on}
    print(f"id {key}", file=sys.stderr)
    try:
        try:
            answer = session_routes.wait(session, token, key, body)
        except session_routes.Refused as e:
            if prior is None or prior["repo"] == body["repo"] or e.code != "idempotency-key-reused":
                raise
            # The first send did register, before the rename: its own words answer the wait that stands.
            answer = session_routes.wait(session, token, key, {**body, "repo": prior["repo"]})
        print(f"{said}\nregistered: wait {session} {answer['id']}, told on your stream when it ends")
        return 0
    except (session_routes.Refused, session_routes.Unsent) as e:
        print(said)
        relayed = session_routes.unrepairable(e, session) if isinstance(e, session_routes.Refused) else None
        print(display_reply(relayed or refusal.retry(f"its wait was not registered ({e}); read its verdict with ci.py {session} status {run_id}")))
        return 1


def failures(repo: str, jobs: list[dict]) -> list[str]:
    """Each failed job, with the guards its annotations name."""
    lines = []
    for job in jobs:
        if job.get("conclusion") not in ("failure", "timed_out"):
            continue
        try:
            notes = gh_json(f"repos/{repo}/check-runs/{job['id']}/annotations?per_page=50")
        except (OSError, ValueError):
            notes = []
        guards = [n["title"].strip() for n in notes if n.get("annotation_level") == "failure" and (n.get("title") or "").strip()
                  and not n["title"].startswith(EXIT_LINE)]
        lines.append(f"- {job.get('name')}" + (f": {', '.join(guards)}" if guards else ""))
    return lines


def status(repo: str, run_id: int) -> int:
    """The run read once: where it stands, which jobs run or wait, or its verdict with what failed."""
    try:
        r = gh_json(f"repos/{repo}/actions/runs/{run_id}")
        jobs = gh_json(f"repos/{repo}/actions/runs/{run_id}/jobs?filter=latest&per_page=100").get("jobs") or []
    except (OSError, ValueError) as e:
        print(f"run {run_id} was not read: {e}", file=sys.stderr)
        return 1
    said = f"run {run_id} on {str(r.get('head_sha') or '')[:12]}: "
    if r.get("status") != "completed":
        running = [j["name"] for j in jobs if j.get("status") == "in_progress"]
        waiting = [j["name"] for j in jobs if j.get("status") in ("queued", "waiting", "pending")]
        said += r.get("status") or "unknown"
        said += f"; running {', '.join(running)}" if running else ""
        said += f"; queued {', '.join(waiting)}" if waiting else ""
        print(f"{said} {r.get('html_url') or ''}".rstrip())
        return 0
    print(f"{said}{r.get('conclusion')} {r.get('html_url') or ''}".rstrip())
    for line in failures(repo, jobs):
        print(line)
    return 0


def guard_section(text: str, guard: str) -> list[str]:
    """The suite's output for one failed guard: its `FAIL <label>:` line and the lines it indented."""
    out, inside = [], False
    for raw in text.splitlines():
        line = TIMESTAMP.sub("", raw)
        if inside and line.startswith("     "):
            out.append(line)
            continue
        inside = line == f"FAIL {guard}:"
        if inside:
            out.append(line)
    return out


def log(repo: str, run_id: int, guard: str | None) -> int:
    """Each failed job's log, or the named guard's section of it."""
    try:
        jobs = gh_json(f"repos/{repo}/actions/runs/{run_id}/jobs?filter=latest&per_page=100").get("jobs") or []
    except (OSError, ValueError) as e:
        print(f"run {run_id} was not read: {e}", file=sys.stderr)
        return 1
    failed = [j for j in jobs if j.get("conclusion") in ("failure", "timed_out")]
    if not failed:
        print(f"run {run_id} has no failed job", file=sys.stderr)
        return 1
    found = False
    for job in failed:
        # gh refuses a body holding terminal escapes unless it is told to pass them (gh 2.99).
        p = gh("api", "--allow-escape-sequences", f"repos/{repo}/actions/jobs/{job['id']}/logs")
        if p.returncode != 0 and "unknown flag" in p.stderr:
            p = gh("api", f"repos/{repo}/actions/jobs/{job['id']}/logs")
        if p.returncode != 0:
            print(f"{job.get('name')}: its log was not read: {p.stderr.strip()}", file=sys.stderr)
            continue
        text = ESCAPE.sub("", p.stdout)
        lines = guard_section(text, guard) if guard else [TIMESTAMP.sub("", l) for l in text.splitlines()]
        if lines:
            found = True
            print(f"== {job.get('name')}")
            print("\n".join(lines))
    if guard and not found:
        print(f"no failed job's log holds the guard {guard!r}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except LocalReadTimeout as e:
        # A read that waited on a busy machine is said as that, never a traceback or an empty answer.
        raise SystemExit(str(e)) from None
