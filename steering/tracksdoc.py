"""A tracks document's shape, checked before a sync applies it (doc 126 §3.1).

A lane's `id` is declared in the document because only its author can say a lane was renamed
rather than removed and replaced. It is opaque: nothing parses it, and one seeded from a lane's
name keeps working after the lane is renamed.
"""
from __future__ import annotations

import json
import re

import knowledge_shape
import track_shape

# Where a repository's tracks document is drafted when none is committed (doc 129 §2.G).
DEFAULT_SOURCE = ".2mw2lt/tracks.json"

# No longer than a lane name a card may carry: a card stores its lane's id (`cards.admissible`).
ID = re.compile(rf"[A-Za-z0-9._-]{{1,{track_shape.TRACK_MAX}}}")
REPO = re.compile(r"[\w.-]+/[\w.-]+")
# A workflow file the `ci` block watches (#4283): a name in `.github/workflows`, not a path.
WORKFLOW = re.compile(r"[\w.-]+\.ya?ml")
# A name `ci.dispatch.jobs` lists: one word a workflow input carries in a comma-separated list.
DISPATCH_JOB = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def valid_dispatch(dispatch: object) -> bool:
    """Whether a `ci.dispatch` value is exactly a workflow file name and a non-empty list of
    distinct job names."""
    if not isinstance(dispatch, dict) or set(dispatch) != {"workflow", "jobs"}:
        return False
    file, jobs = dispatch["workflow"], dispatch["jobs"]
    return (isinstance(file, str) and bool(WORKFLOW.fullmatch(file)) and isinstance(jobs, list) and bool(jobs)
            and all(isinstance(j, str) and DISPATCH_JOB.fullmatch(j) for j in jobs) and len(set(jobs)) == len(jobs))


def former(doc: dict) -> tuple[str, ...]:
    """The names the repository had before its current one (#3700). A fact keeps the name it
    was written under, so a branch or pull request recorded before a rename is still this
    repository's under the old name."""
    return tuple(doc.get("former_repos") or ())


def validate(doc: object, repo: str | None) -> list[str]:
    """Every reason `doc` is refused as `repo`'s tracks document; empty when it is not."""
    if not isinstance(doc, dict):
        return ["the document is not a JSON object"]
    why = []
    if doc.get("repo") != repo:
        why.append(f"the document names repository {doc.get('repo')!r}, not {repo!r}")
    lanes = doc.get("lanes")
    if not isinstance(lanes, list) or not lanes:
        return why + ["`lanes` is not a non-empty list"]
    ids, names = set(), set()
    for i, lane in enumerate(lanes):
        if not isinstance(lane, dict):
            why.append(f"lane {i} is not an object")
            continue
        lid, name = lane.get("id"), lane.get("name")
        if not isinstance(lid, str) or not ID.fullmatch(lid):
            why.append(f"lane {i} has no id matching {ID.pattern}")
        elif lid in ids:
            why.append(f"lane id {lid!r} appears twice")
        elif lid == track_shape.OFF_TRACK:
            why.append(f"lane id {lid!r} is what a card corrected to no lane carries")
        else:
            ids.add(lid)
        if not isinstance(name, str) or not name.strip():
            why.append(f"lane {i} has no name")
        elif not track_shape.valid_track(name):
            why.append(f"lane {i}'s name is not one a card may carry")
        elif name.lower() == track_shape.OFF_TRACK:
            why.append(f"lane name {name!r} is what a card corrected to no lane carries")
        elif name in names:
            why.append(f"lane name {name!r} appears twice")
        else:
            names.add(name)
        # What the board's fold reads from every lane, so a document without them is refused
        # here rather than applied and failing each fold after it.
        if not isinstance(lane.get("hue"), str):
            why.append(f"lane {i} has no hue")
        prefixes = lane.get("prefixes")
        if not isinstance(prefixes, list) or not prefixes or not all(isinstance(p, str) for p in prefixes):
            why.append(f"lane {i}'s prefixes are not a non-empty list of strings")
    for key in ("index", "ownership"):
        if key in doc and not (isinstance(doc[key], str) and doc[key].strip()):
            why.append(f"`{key}` is not a path")
    former = doc.get("former_repos")
    if former is not None and not (isinstance(former, list) and all(
            isinstance(f, str) and REPO.fullmatch(f) and f != doc.get("repo") for f in former)):
        why.append("`former_repos` is not a list of other owner/name repositories")
    kn = doc.get("knowledge")
    if kn is not None:
        # The knowledge obligations' enforcement (doc 148 §5), per stage. A stage the block does
        # not name is `tracked`; a name it does, that nothing reads — a typo'd stage key — is
        # refused here rather than silently unenforced.
        if not isinstance(kn, dict):
            why.append("`knowledge` is not an object")
        else:
            for stage, level in kn.items():
                if stage not in knowledge_shape.STAGES:
                    why.append(f"`knowledge.{stage}` is not a stage; the stages are "
                               f"{', '.join(knowledge_shape.STAGES)}")
                elif level not in knowledge_shape.LEVELS:
                    why.append(f"`knowledge.{stage}` is {level!r}, not one of "
                               f"{', '.join(knowledge_shape.LEVELS)}")
    ci = doc.get("ci")
    if ci is not None:
        # The workflows whose red runs on the default branch wake the brain (#4283). Only the
        # default branch is watched: a run on a tag or another branch is not. `hourly` names those
        # of them the CI read runs there hourly (documentation/ci/15); `weekly` those scheduled weekly,
        # whose silence the read gives a week and a day before it is a row; `release` names the one that
        # cuts a release, which the reconciler dispatches when the cut rule holds and whose red runs
        # reach the seat as any watched workflow's do (doc 202 D9).
        files = ci.get("workflows") if isinstance(ci, dict) else None
        files = files if isinstance(files, list) else []
        hourly = ci.get("hourly") if isinstance(ci, dict) else None
        weekly = ci.get("weekly") if isinstance(ci, dict) else None
        release = ci.get("release") if isinstance(ci, dict) else None
        dispatch = ci.get("dispatch") if isinstance(ci, dict) else None
        if not isinstance(ci, dict) or not {"workflows", "dispatch"} & set(ci) \
                or not set(ci) <= {"workflows", "dispatch", "hourly", "weekly", "release"}:
            why.append("`ci` is not an object whose keys are `workflows`, `dispatch` or both and, optionally, "
                       "`hourly`, `weekly` and `release`")
        elif "workflows" in ci and not (isinstance(files, list) and files
                                        and all(isinstance(f, str) and WORKFLOW.fullmatch(f) for f in files)):
            why.append("`ci.workflows` is not a non-empty list of workflow file names such as `steering.yml`, "
                       "each watched on the default branch only")
        elif "hourly" in ci and not (isinstance(hourly, list) and hourly and all(f in files for f in hourly)):
            why.append("`ci.hourly` is not a non-empty list of workflows `ci.workflows` watches, "
                       "each run on the default branch hourly")
        elif "weekly" in ci and not (isinstance(weekly, list) and weekly and all(f in files for f in weekly)):
            why.append("`ci.weekly` is not a non-empty list of workflows `ci.workflows` watches, "
                       "each scheduled weekly on the default branch")
        elif "release" in ci and not (isinstance(release, str) and WORKFLOW.fullmatch(release) and release in files):
            why.append("`ci.release` is not a workflow file name `ci.workflows` watches — the one that cuts a "
                       "release, dispatched by the platform and watched for its red runs")
        elif "dispatch" in ci and not valid_dispatch(dispatch):
            # The workflow a session's `ci.py run --jobs` dispatches and the jobs it may name
            # (documentation/ci/workspace-dispatch); it need not be watched.
            why.append("`ci.dispatch` is not an object of `workflow`, a workflow file name such as `ci.yml`, and "
                       f"`jobs`, a non-empty list of distinct job names each matching {DISPATCH_JOB.pattern}")
    return why


def modules_text(doc: dict) -> str:
    """The tracks document as written: each module's patterns one per line, sorted, once.

    A pattern's place in its list means nothing to `modules_of`, so this form changes no
    classification, and two pull requests that each register a path touch different lines (#3442).
    """
    out = {**doc, "modules": {k: sorted(set(v)) for k, v in doc["modules"].items()}}
    return json.dumps(out, indent=2, ensure_ascii=False) + "\n"


def modules_of(files: set[str], mapping: dict[str, list[str]], *, partial: bool = False) -> list[str]:
    found: set[str] = set()
    for path in files:
        matches = []
        source = ("steering/" + path[len("steering/test/"):-len("_test.py")] + ".py"
                  if path.startswith("steering/test/") and path.endswith("_test.py") else None)
        for candidate in (path, source) if source else (path,):
            matches = [(len(pattern[:-2] if pattern.endswith("/**") else pattern), name)
                       for name, patterns in mapping.items() for pattern in patterns
                       if (candidate.startswith(pattern[:-2]) if pattern.endswith("/**")
                           else candidate == pattern)]
            if matches:
                break
        if matches:
            longest = max(length for length, _ in matches)
            found.update(name for length, name in matches if length == longest)
        elif not partial:
            found.add("unmapped")
    return sorted(found)
