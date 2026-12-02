"""A card's line grammar: what a declaration or an edge builds, and whether a card is valid (doc 32 §4)."""
from __future__ import annotations

from track_shape import bounded_text, valid_track
from ulids import new_ulid, valid_card_ref, valid_ulid
from wire_instants import is_instant, now


# Strongest first: the order settles a conflict between two trailers, and decides which
# anchored issue speaks for the card.
VERBS = ("resolves", "subsumes", "advances", "spawned", "ref")
ROLES = ("executor", "planned")

# A stage an engagement names (#6499), and the rarities a floor names.
STAGES = ("research", "spec", "critic", "plan", "build", "test", "review", "verify", "report",
          "verdict", "approve", "execute")
RARITIES = ("legendary", "epic", "rare", "uncommon")

# What a line that claims the verb and does not parse is refused with. A card write carries a
# credential, so a line the grammar did not match is refused rather than queued as a message
# for the standup — which reads as success and is how other verbs' malformed lines were lost.
USAGE_REFUSAL = "not a card verb"
# What conclude answers a wrong positional form with, naming its three arguments: the whole card
# usage that a bare USAGE_REFUSAL brings says everything but that (#9002).
CONCLUDE_FORM = "usage: conclude <card> <by> <evidence> [--branch-is-the-work]"
STATES = ("card-scoped", "card-branch", "card-unbranch", "card-session", "card-unsession",
          "card-concluded", "card-unconcluded", "card-retired",
          # The keeper's (doc 125 §3), written by the daemon alone.
          "card-observed", "card-pr",
          # A correction, with what it replaced (doc 125 §5).
          "card-reclassified", "card-reanchored",
          # What a card waits on or contributes to (doc 167).
          "card-link", "card-unlink",
          # What the work is for, and the daemon's reading of it (doc 185 §5).
          "card-outcome", "card-outcome-read",
          # A stage's floor raised (#6499).
          "card-retiered")
SIGNS = ("gate", "anchor")
FIELDS = ("track", "significance", "state", "priority", "major", "name")

# What a correction spells the card's weight in (doc 148 §5): major is the brain's declaration,
# which the knowledge stages' `owes-spec` reads.
MAJOR_AFTER = ("major", "ordinary")
SIGNIFICANCE = ("card", "minor")

# How soon a card's work is wanted (#2510), highest first; `normal` until a correction says else.
PRIORITY = ("high", "normal", "low")
EVIDENCE_MAX = 300

# A conclusion's word that a held branch with no merged pull request is still the work (doc 48 §8).
KEEP_BRANCH = "--branch-is-the-work"
NAME_MAX = 80

# An edge's kinds and how one ends (doc 167). `requires` is acyclic; `part-of` is not a wait.
LINKS = ("requires", "part-of")
ENDINGS = ("resolved", "withdrawn")

# An outcome's window (doc 185 §3.2): long enough to see use, short enough to end in a verdict.
OUTCOME_WINDOW_MAX = 30
OUTCOME_STARTS = ("merge", "rollout")
PHASES = ("baseline",)


def _text(v: object, limit: int = NAME_MAX) -> bool:
    return bounded_text(v, limit)


# A repository as an anchor or `repo:` names it (#11130): owner/name, lower-cased on the wire, held to
# Go's rule (admission.ValidRepository) whole, so nothing Go would refuse is sent.
_REPO = r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}"
_REPO_ISSUE = __import__("re").compile(rf"({_REPO})#([0-9]+)")

# The largest issue number Go admits, an int32's: zero padding is read through, as Go's parse does.
ISSUE_MAX = 2**31 - 1


def issue_number(digits: str) -> int | None:
    """An issue number written in ASCII digits, zero-padded or not, or None when it is none Go admits."""
    if not (digits.isascii() and digits.isdigit()) or len(digits.lstrip("0")) > len(str(ISSUE_MAX)):
        return None
    n = int(digits)
    return n if 0 < n <= ISSUE_MAX else None


def valid_repository(name: object) -> bool:
    """`owner/name` as Go admits one: the whole string, and neither part `.` or `..`."""
    if not isinstance(name, str) or not __import__("re").fullmatch(_REPO, name):
        return False
    return not {"..", "."} & set(name.split("/"))


def repo_issue(word: object):
    """`owner/name#n` as (repository, n), or None when it is not one Go admits."""
    m = _REPO_ISSUE.fullmatch(word) if isinstance(word, str) else None
    if not m or not valid_repository(m.group(1)) or (n := issue_number(m.group(2))) is None:
        return None
    return m.group(1), n


def _valid_item(n: object) -> bool:
    """An anchor's issue: a positive number in the checkout's repository, or `owner/name#n`."""
    if isinstance(n, str):
        return repo_issue(n) is not None
    return isinstance(n, int) and not isinstance(n, bool) and 0 < n <= ISSUE_MAX


def _valid_anchors(anch: object) -> bool:
    return isinstance(anch, dict) and not set(anch) - set(VERBS) and all(
        isinstance(v, list) and all(_valid_item(n) for n in v)
        for v in anch.values())


def bare(anchors: dict | None) -> bool:
    """Whether an anchor names its issue by number alone, so the checkout's repository places it."""
    return any(isinstance(n, int) for ns in (anchors or {}).values() for n in ns)


def anchor_triples(anchors: dict | None, default: str = "") -> list[tuple[str, str, int]]:
    """Each anchor as (verb, repository, number), the repository lower-cased: a bare number is in
    `default`, the checkout's repository, and is refused when there is none, naming both forms."""
    out = []
    for verb, ns in sorted((anchors or {}).items()):
        for n in ns:
            if isinstance(n, str):
                in_repo, number = repo_issue(n)
                out.append((verb, in_repo.lower(), number))
            elif default:
                out.append((verb, default.lower(), int(n)))
            else:
                raise ValueError(f"{verb}:{n} names an issue in this checkout's repository, and it names none: "
                                 f"name it as {verb}:<owner>/<name>#{n}, or run this in a checkout of that repository")
    return out


def validate(fact: dict) -> str | None:
    """The refusal, or None. The ledger is append-only, so a fact that reaches it is one every
    later fold has to survive."""
    state = fact.get("state")
    if state not in STATES:
        return f"unknown card state {state!r}"
    if state == "card-scoped":
        # A scope's card is the caller's own minted id, so it arrives complete: a prefix cannot name
        # a card that does not exist yet. Every other state names a card that does (#10543).
        if not valid_ulid(fact.get("card")):
            return "card must be a ULID"
    elif not valid_card_ref(fact.get("card")):
        return "card must be a card id, or a prefix of one"
    if state == "card-scoped":
        if not _text(fact.get("name")):
            return "name must be one line of at most 80 characters"
        # A session's declaration carries no track: placement is derived (doc 125 §4).
        if fact.get("track") is not None and not valid_track(fact.get("track")):
            return "track must name a lane"
        if fact.get("by") is not None and not _text(fact.get("by"), 120):
            return "by must name who declared it"
        if fact.get("executor") is not None and not _text(fact.get("executor"), 120):
            return "executor must name a session"
        units = fact.get("units")
        if units is not None and not (isinstance(units, list) and all(
                isinstance(u, list) and len(u) == 2 and u[0] in ("d", "s", "b") and _text(u[1], 120)
                for u in units)):
            return "units must be [state, text] pairs with state in d|s|b"
        anch = fact.get("anchors")
        if anch is not None:
            if not isinstance(anch, dict) or set(anch) - set(VERBS):
                return f"anchors must be keyed by {'|'.join(VERBS)}"
            if not _valid_anchors(anch):
                return "an anchor is a positive issue number, or <owner>/<name>#<n>"
        if fact.get("repo") is not None and not valid_repository(fact["repo"]):
            return "repo must name a repository as <owner>/<name>"
        if "major" in fact and not isinstance(fact["major"], bool):
            return "major is true or false"
        tri = fact.get("triage")
        if tri is not None and not (isinstance(tri, dict) and set(tri) == {"criticality", "size"}
                                    and tri["criticality"] in CRITICALITY and tri["size"] in SIZES):
            return f"triage is triage:<{'|'.join(CRITICALITY)}>,<{'|'.join(SIZES)}>"
        goal = fact.get("goal")
        if goal is not None and not (isinstance(goal, dict) and set(goal) <= {"id", "why", "source"}
                                     and _GOAL_ID.fullmatch(goal.get("id") or "")
                                     and _text(goal.get("why"), 1000)
                                     and ("source" not in goal or _text(goal["source"], 300))):
            return "a goal is --goal <uuid> --goal-why <reason> [--goal-source <where>]"
    elif state in ("card-branch", "card-unbranch"):
        if not _text(fact.get("repo"), 120) or not _text(fact.get("branch"), 200):
            return "repo and branch are required"
    elif state == "card-session":
        if not _text(fact.get("session"), 120):
            return "session is required"
        if fact.get("role") not in ROLES:
            return f"role must be one of {ROLES}"
        if "stage" in fact:
            if fact.get("role") != "executor" or fact.get("stage") not in STAGES:
                return "stage names a lifecycle stage an executor begins"
            if fact.get("why") is not None and not _text(fact.get("why"), 200):
                return "why says why the stage begins"
    elif state == "card-retiered":
        if fact.get("stage") not in STAGES:
            return f"stage must be one of {STAGES}"
        if fact.get("floor") not in RARITIES:
            return f"floor must be one of {RARITIES}"
        if not _text(fact.get("why"), 200):
            return "a raise says why"
    elif state == "card-concluded":
        if not _text(fact.get("by"), 120):
            return "by must name who concluded it"
        if not _text(fact.get("evidence"), EVIDENCE_MAX):
            return f"evidence must be one line of at most {EVIDENCE_MAX} characters"
        if "kept" in fact and fact["kept"] is not True:
            return "kept is true where the conclusion says its branch is the work"
    elif state == "card-unsession":
        if not _text(fact.get("session"), 120):
            return "session is required"
    elif state == "card-retired":
        if not _text(fact.get("why"), 200):
            return "a retirement says why"
        if fact.get("by") is not None and not _text(fact.get("by"), 120):
            return "by must name who retired it"
    elif state in ("card-reclassified", "card-reanchored"):
        if not _text(fact.get("why"), EVIDENCE_MAX):
            return f"a correction says why, in one line of at most {EVIDENCE_MAX} characters"
        if not _text(fact.get("by"), 120):
            return "by must name who corrected it"
        if not isinstance(fact.get("before"), dict):
            return "before must say what it replaced"
        if state == "card-reclassified":
            if fact.get("field") not in FIELDS:
                return f"field must be one of {FIELDS}"
            if fact["field"] == "track" and not valid_track(fact.get("after")):
                return "track must name a lane"
            if (wrong := correction_value_refusal(fact["field"], fact.get("after"))):
                return wrong
        elif not _valid_anchors(fact.get("after")):
            return f"anchors must be keyed by {'|'.join(VERBS)}, each a positive issue number or <owner>/<name>#<n>"
    elif state == "card-observed":
        if fact.get("sign") not in SIGNS:
            return f"sign must be one of {SIGNS}"
        if not _text(fact.get("repo"), 120) or not _text(fact.get("branch"), 200):
            return "repo and branch are required"
    elif state == "card-pr":
        if not _text(fact.get("repo"), 120):
            return "repo is required"
        if not (isinstance(fact.get("pr"), int) and not isinstance(fact.get("pr"), bool) and fact["pr"] > 0):
            return "pr is a positive number"
    elif state in ("card-link", "card-unlink"):
        return _edge_refusal(fact)
    elif state == "card-outcome":
        return _outcome_refusal(fact)
    elif state == "card-outcome-read":
        if fact.get("phase") not in PHASES:
            return f"phase must be one of {PHASES}"
        if not all(_count(fact.get(k)) for k in ("rev", "count", "per", "gaps")):
            return "rev, count, per and gaps are counts"
        if not (is_instant(fact.get("from")) and is_instant(fact.get("to"))):
            return "from and to are instants"
        halves = fact.get("halves")
        if not (isinstance(halves, list) and len(halves) == 2 and all(
                isinstance(h, dict) and set(h) == {"count", "per"} and _count(h["count"]) and _count(h["per"])
                for h in halves)):
            return "halves are the window's two halves, each a count and a per"
    return None


def _count(v: object, least: int = 0) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= least


def _valid_reading(r: object) -> bool:
    return isinstance(r, dict) and set(r) == {"count", "per"} and all(
        isinstance(side, dict) and _text(side.get("state"), 120)
        and set(side) in ({"state"}, {"state", "field", "value"})
        and all(_text(side[k], 120) for k in ("field", "value") if k in side)
        for side in r.values())


def _outcome_refusal(fact: dict) -> str | None:
    if not (_text(fact.get("need"), EVIDENCE_MAX) and _text(fact.get("target"), EVIDENCE_MAX)):
        return f"need and target are each one line of at most {EVIDENCE_MAX} characters"
    if not (_count(fact.get("window"), 1) and fact["window"] <= OUTCOME_WINDOW_MAX):
        return f"window is 1 to {OUTCOME_WINDOW_MAX} days"
    if "uses" in fact and not _count(fact["uses"], 1):
        return "uses is a positive count"
    if fact.get("starts") not in OUTCOME_STARTS:
        return f"starts must be one of {OUTCOME_STARTS}"
    reading, baseline = fact.get("reading"), fact.get("baseline")
    if reading is not None and not _valid_reading(reading):
        return "a reading is facts <state> [<field>=<value>] per <state> [<field>=<value>]"
    if baseline is not None and baseline != {"none": True} and not (
            isinstance(baseline, dict) and set(baseline) == {"stated"} and _text(baseline["stated"], EVIDENCE_MAX)):
        return "baseline is stated \"<value and how it was measured>\" or none"
    if reading is None and baseline is None:
        return "an outcome names a reading the daemon can take, or states its baseline"
    if "stop" in fact and not _text(fact["stop"], EVIDENCE_MAX):
        return f"stop is one line of at most {EVIDENCE_MAX} characters"
    if "rev" in fact and not _count(fact["rev"], 1):
        return "rev is a positive count"
    if fact.get("by") is not None and not _text(fact.get("by"), 120):
        return "by must name who wrote it"
    return None


def _edge_refusal(fact: dict) -> str | None:
    if fact.get("kind") not in LINKS:
        return f"kind must be one of {LINKS}"
    if sum(k in fact for k in ("to_card", "to_issue", "to_goal")) != 1:
        return "an edge names exactly one of to_card, to_issue or to_goal"
    # Go refuses the other pairings (work/links.go): a card waits on cards and issues, and serves goals.
    if (fact["kind"] == "part-of") != ("to_goal" in fact):
        return "part-of names a goal's id; requires names a card or an issue"
    if "to_goal" in fact:
        if not (isinstance(fact["to_goal"], str) and _GOAL_ID.fullmatch(fact["to_goal"])):
            return "to_goal must be a UUID"
    elif "to_card" in fact:
        if not valid_card_ref(fact["to_card"]):
            return "to_card must be a card id, or a prefix of one"
        # Go refuses a link a card draws to itself by the row it resolves to; a prefix equal to the
        # card's own id is caught here, and a shorter one is Go's to judge.
        if fact["to_card"] == fact["card"]:
            return "a card does not link to itself"
    else:
        i = fact["to_issue"]
        if not (isinstance(i, dict) and set(i) == {"repo", "n"} and _text(i["repo"], 120) and "/" in i["repo"]
                and isinstance(i["n"], int) and not isinstance(i["n"], bool) and i["n"] > 0):
            return "to_issue is {repo: owner/name, n: a positive issue number}"
    if not _text(fact.get("by"), 120):
        return "by must name who drew it"
    if not _text(fact.get("why"), EVIDENCE_MAX):
        return f"an edge says why, in one line of at most {EVIDENCE_MAX} characters"
    if fact["state"] == "card-link":
        if fact.get("provenance") != "declared":
            return "a written edge is declared; an observed one is the forge's and is never written"
        if fact.get("source") is not None and not _text(fact.get("source"), EVIDENCE_MAX):
            return f"source is one line of at most {EVIDENCE_MAX} characters"
    elif fact.get("how") not in ENDINGS:
        return f"how must be one of {ENDINGS}"
    return None


def scoped(name: str, track: str | None, units: list | None = None, card: str | None = None,
           anchors: dict | None = None, by: str | None = None, major: bool = False,
           triage: dict | None = None, goal: dict | None = None, executor: str | None = None,
           repo: str | None = None) -> dict:
    """A card, minted. `card` is the client's id for a new one, or an existing one's to re-scope.

    `units` is omitted rather than written empty: a card that has not said what its blocks are
    is not a card that has said it has none, and the fold falls back to the PR's task list for
    the first while the second would erase it. `major` is the brain's declaration (doc 148 §5),
    so it is written only when true: a session's `declare:` never passes it, and absence reads
    as ordinary. `goal` is the goal the card is born contributing to (#7005), written only when
    one is named, as the link's `part-of` would carry it. `executor` names the session that runs
    it where that is not the caller (#10516). `repo` is the repository a `repo:` word named for the
    card to launch in (#11130), written only when named.
    """
    fact = {"state": "card-scoped", "card": card or new_ulid(), "name": name}
    if executor is not None:
        fact["executor"] = executor
    if track is not None:
        fact["track"] = track
    if by is not None:
        fact["by"] = by
    if units is not None:
        fact["units"] = units
    if anchors is not None:
        fact["anchors"] = {v: list(anchors.get(v, [])) for v in VERBS if anchors.get(v)}
    if major:
        fact["major"] = True
    if triage is not None:
        fact["triage"] = triage
    if goal is not None:
        fact["goal"] = goal
    if repo is not None:
        fact["repo"] = repo
    return {**fact, "ts": now()}


def _anchors(args: list[str]) -> dict | None:
    """`resolves:398 ref:12,example-org/api#13` as the card's anchors, or None when the caller named
    none. A bare number is the checkout's repository's issue, kept as a number; one naming its
    repository is kept as `owner/name#n`, lower-cased, so the same number in two repositories stays
    two anchors (#11130)."""
    if not args:
        return None
    out: dict[str, list[int | str]] = {}
    for a in args:
        verb, _, ns = a.partition(":")
        if verb not in VERBS or not ns:
            raise ValueError(f"anchor must be <verb>:<n>[,<n>] or <verb>:<owner>/<name>#<n>, not {a!r}")
        for n in ns.split(","):
            if (number := issue_number(n)) is not None:
                out.setdefault(verb, []).append(number)
            elif (issue := repo_issue(n)):
                out.setdefault(verb, []).append(f"{issue[0].lower()}#{issue[1]}")
            else:
                raise ValueError(f"anchor must be <verb>:<n>[,<n>] or <verb>:<owner>/<name>#<n>, each a positive "
                                 f"issue number, not {a!r}")
    return out


def _repo(args: list[str]) -> tuple[str | None, list[str], str | None]:
    """The arguments with a `repo:<owner>/<name>` word pulled out of them, the repository it names,
    lower-cased, and the refusal one earned: the repository the card launches in (#11130)."""
    said = [a for a in args if a.strip().startswith("repo:")]
    if not said:
        return None, args, None
    if len(said) > 1:
        return None, [], "repo: names one repository; a card launches in one"
    # Recognised through any padding, validated as written: a padded one is refused, not trimmed.
    named = said[0][len("repo:"):] if said[0].startswith("repo:") else said[0]
    if not valid_repository(named):
        return None, [], f"repo: names a repository as <owner>/<name>, not {named!r}"
    return named.lower(), [a for a in args if a not in said], None


def _fact(state: str, card: str, **kw) -> dict:
    return {"state": state, "card": card, **kw, "ts": now()}


def declaration(session: str, card: str, words: list[str]) -> tuple[dict | None, str | None]:
    """Build the declaration's first fact without consulting the ledger."""
    # The goal flags come out first, their values with them: a why or a source may begin with
    # `triage:` or be `major`, and neither is the older keyword's to take.
    goal, words, wrong = _goal(words)
    if wrong:
        return None, wrong
    tri, words = _triage(words)
    tail = len(words)
    while tail and directive_word(words[tail - 1]):
        tail -= 1
    # An anchor or a repo: is a whole word after the name, never inside it: one placed among the
    # name's words, or followed by a word that is neither, is refused rather than kept as the name.
    if misplaced := next((w for w in words[:tail] if directive_word(w)), None):
        return None, (f"{misplaced!r} is an anchor or repo: word, and those follow the card's name, each one whole "
                      f"word such as resolves:<owner>/<name>#<n>")
    repo, named, wrong = _repo(words[tail:])
    if wrong:
        return None, wrong
    try:
        first = scoped(" ".join(words[:tail]), None, card=card,
                       anchors=_anchors(named), by=f"session {session}", triage=tri, goal=goal, repo=repo)
    except ValueError as e:
        return None, str(e)
    refusal = validate(first)
    return (None, refusal) if refusal else (first, None)


# A goal's id, as Go holds it: a UUID.
_GOAL_ID = __import__("re").compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

# The flags a birth's goal names (#7005): the goal, its reason, and where that reason rests.
_GOAL_FLAGS = ("--goal", "--goal-why", "--goal-source")


def _goal(args: list[str]) -> tuple[dict | None, list[str], str | None]:
    """The arguments with the goal flags pulled out of them, the goal they name, and the refusal
    one earned. A goal needs its why — Go refuses one without it, and the client does first — and
    an orphan why or source names nothing."""
    said = dict.fromkeys(_GOAL_FLAGS)
    rest = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in said:
            if i + 1 == len(args):
                return None, [], f"{arg} needs a value"
            if said[arg] is not None:
                return None, [], f"{arg} twice"
            said[arg] = args[i + 1]
            i += 2
            continue
        if arg.startswith("--goal"):
            return None, [], f"unknown goal option {arg!r}"
        rest.append(arg)
        i += 1
    if said["--goal"] is None:
        if said["--goal-why"] is not None or said["--goal-source"] is not None:
            return None, [], "--goal-why and --goal-source name a goal: --goal <uuid> is missing"
        return None, args, None
    if said["--goal-why"] is None:
        return None, [], "a goal needs its why: --goal-why <reason>"
    goal = {"id": said["--goal"], "why": said["--goal-why"]}
    if said["--goal-source"] is not None:
        goal["source"] = said["--goal-source"]
    return goal, rest, None


# The flag a birth's executor names (#10516): the session that runs it, where that is not the
# caller.
_EXECUTOR = "--executor"


def _executor(args: list[str]) -> tuple[str | None, list[str], str | None]:
    """The arguments with --executor pulled out of them, its value, and the refusal one earned."""
    rest, named = [], None
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == _EXECUTOR:
            if i + 1 == len(args):
                return None, [], f"{arg} needs a session"
            if named is not None:
                return None, [], f"{arg} twice"
            named = args[i + 1]
            i += 2
            continue
        if arg.startswith(_EXECUTOR):
            return None, [], f"unknown executor option {arg!r}"
        rest.append(arg)
        i += 1
    return named, rest, None


def correction_value_refusal(field: str, after: object) -> str | None:
    """Why `after` is not a value `field` takes, naming the values it does, or None. A track is not
    here: the lanes a workspace names are its own, so its door judges them."""
    if field == "significance" and after not in SIGNIFICANCE:
        return f"significance must be one of {SIGNIFICANCE}, not {after!r}"
    if field == "priority" and after not in PRIORITY:
        return f"priority must be one of {PRIORITY}, not {after!r}"
    if field == "major" and after not in MAJOR_AFTER:
        return f"a card's weight is {' or '.join(MAJOR_AFTER)}, not {after!r}"
    if field == "name" and (not _text(after) or any(c in after for c in "\r\x00")):
        return "a card's name is one line of at most 80 characters"
    if field == "state" and after != "live":
        return f"a state is corrected only to live, which undoes the keeper's retirement, not {after!r}"
    return None


def built(verb: str, rest: list[str]) -> tuple[list[dict], str | None]:
    """The fact a verb names, from the arguments alone, or the refusal its grammar earned.

    Separate from `facts` because the grammar can be judged without a ledger, and the CLI
    judges it before sending anything: a verb this file would refuse must not become a round
    trip that comes back refused in someone else's words.
    """
    try:
        if verb == "scope" and len(rest) >= 2 and rest[0] != "--card":
            return [], "scope names its new card with --card <ulid>, so a retry cannot mint a second"
        if verb == "scope" and len(rest) >= 4:
            if not valid_ulid(rest[1]):
                return [], "--card must be a ULID"
            # The goal flags come out first, their values with them: a why or a source may be
            # `major` or begin with `triage:`, and neither is the older keyword's to take.
            goal, tail, wrong = _goal(rest[4:])
            if wrong:
                return [], wrong
            executor, tail, wrong = _executor(tail)
            if wrong:
                return [], wrong
            weight, tail = _weight(tail)
            tri, tail = _triage(tail)
            repo, tail, wrong = _repo(tail)
            if wrong:
                return [], wrong
            made = scoped(rest[2], rest[3], card=rest[1], anchors=_anchors(tail), major=weight,
                          triage=tri, goal=goal, executor=executor, repo=repo)
            refusal = validate(made)
            return ([], refusal) if refusal else ([made], None)
        if verb == "rescope" and len(rest) >= 3:
            weight, tail = _weight(rest[3:])
            return [scoped(rest[1], rest[2], card=rest[0], anchors=_anchors(tail),
                           major=weight)], None
        if verb == "branch" and len(rest) == 3:
            return [_fact("card-branch", rest[0], repo=rest[1], branch=rest[2])], None
        if verb == "unbranch" and len(rest) in (3, 4):
            # An ending's why is the client's to carry: Go refuses an unbranch without one
            # (association-why-invalid) and an add with one, and the local ledger keeps the ending's
            # why as it keeps every ending's.
            return [_fact("card-unbranch", rest[0], repo=rest[1], branch=rest[2],
                          **({"why": rest[3]} if len(rest) == 4 else {}))], None
        if verb == "session" and len(rest) == 3:
            return [_fact("card-session", rest[0], session=rest[1], role=rest[2])], None
        if verb == "session" and len(rest) >= 5 and rest[3] == "stage":
            # An executor engagement names the lifecycle stage it begins (#6499), with why.
            if rest[2] != "executor" or rest[4] not in STAGES:
                return [], "stage names a lifecycle stage an executor begins"
            return [_fact("card-session", rest[0], session=rest[1], role=rest[2], stage=rest[4],
                          **({"why": " ".join(rest[5:])} if len(rest) > 5 else {}))], None
        if verb == "unsession" and len(rest) in (2, 3):
            return [_fact("card-unsession", rest[0], session=rest[1],
                          **({"why": rest[2]} if len(rest) == 3 else {}))], None
        if verb == "conclude":
            if len(rest) in (3, 4) and (len(rest) == 3 or rest[3] == KEEP_BRANCH):
                return [_fact("card-concluded", rest[0], by=rest[1], evidence=rest[2],
                              **({"kept": True} if len(rest) == 4 else {}))], None
            return [], CONCLUDE_FORM
        if verb == "unconclude" and len(rest) in (1, 2):
            return [_fact("card-unconcluded", rest[0], **({"why": rest[1]} if len(rest) == 2 else {}))], None
        if verb == "retire" and len(rest) == 2:
            return [_fact("card-retired", rest[0], why=rest[1])], None
        if verb == "retier" and len(rest) >= 4:
            if rest[1] not in STAGES:
                return [], f"stage must be one of {STAGES}"
            if rest[2] not in RARITIES:
                return [], f"floor must be one of {RARITIES}"
            return [_fact("card-retiered", rest[0], stage=rest[1], floor=rest[2],
                          why=" ".join(rest[3:]))], None
        if verb == "reclassify" and len(rest) >= 4 and rest[1] in FIELDS:
            if (wrong := correction_value_refusal(rest[1], rest[2])):
                return [], wrong
            return [_fact("card-reclassified", rest[0], field=rest[1], after=rest[2],
                          why=" ".join(rest[3:]))], None
        if verb == "link" and len(rest) >= 4:
            # What the edge rests on — a plan's document and sentence — rides before the reason.
            source = {"source": rest[4]} if rest[3] == "--source" and len(rest) >= 6 else {}
            return [_fact("card-link", rest[0], kind=rest[1], **_to(rest[2]), provenance="declared",
                          **source, why=" ".join(rest[5:] if source else rest[3:]))], None
        if verb == "unlink" and len(rest) >= 5:
            return [_fact("card-unlink", rest[0], kind=rest[1], **_to(rest[2]), how=rest[3],
                          why=" ".join(rest[4:]))], None
        if verb == "outcome" and rest:
            return [_outcome(rest)], None
        if verb == "reanchor" and len(rest) >= 2:
            # A reanchor replaces the card's whole anchor set, so a word meant as a directive and read
            # as the reason would end every anchor: each candidate, padded or not, is one, and a repo:
            # is refused outright, since a reanchor moves anchors and never where the card works.
            if said := next((a for a in rest[1:] if a.strip().startswith("repo:")), None):
                return [], f"reanchor takes no repo: word ({said.strip()!r}); a card's repository is its resolving anchor's"
            named = [a for a in rest[1:] if directive_word(a)]
            why = " ".join(a for a in rest[1:] if not directive_word(a))
            if why:
                return [_fact("card-reanchored", rest[0], after=_anchors(named) or {}, why=why)], None
    except (IndexError, ValueError) as e:
        return [], str(e) or USAGE_REFUSAL
    return [], USAGE_REFUSAL


def _side(words: list[str]) -> dict:
    """One side of a reading: a state, narrowed by at most one `field=value` (doc 185 §9.4)."""
    if len(words) not in (1, 2):
        raise ValueError("a reading's side is <state> [<field>=<value>]")
    side = {"state": words[0]}
    if len(words) == 2:
        field, eq, value = words[1].partition("=")
        if not (field and eq and value):
            raise ValueError(f"a reading narrows by <field>=<value>, not {words[1]!r}")
        side.update(field=field, value=value)
    return side


def _outcome(rest: list[str]) -> dict:
    """The brief, walked keyword by keyword. Every text field is one token, so a quote the shell
    or `speak.argv` broke leaves a stray word that is refused, never one moved to another field."""
    card, words, kw = rest[0], rest[1:], {}
    i = 0
    while i < len(words):
        key = words[i]
        if i + 1 == len(words):
            raise ValueError(f"outcome: {key} needs a value")
        if key in kw:
            raise ValueError(f"outcome: {key} twice")
        if key in ("need", "target", "stop"):
            kw[key] = words[i + 1]
            i += 2
        elif key == "reading":
            if words[i + 1] != "facts":
                raise ValueError("outcome: a reading is facts <state> ... per <state> ...")
            end = next((j for j in range(i + 2, len(words)) if words[j] in _OUTCOME_KEYS), len(words))
            body = words[i + 2:end]
            if body.count("per") != 1:
                raise ValueError("outcome: a reading is <state> [<field>=<value>] per <state> [<field>=<value>]")
            at = body.index("per")
            kw["reading"] = {"count": _side(body[:at]), "per": _side(body[at + 1:])}
            i = end
        elif key == "window":
            days = words[i + 1]
            if not (days.endswith("d") and days[:-1].isdigit()):
                raise ValueError(f"outcome: window is <n>d, not {days!r}")
            kw["window"] = int(days[:-1])
            i += 2
        elif key == "uses":
            kw["uses"] = int(words[i + 1])
            i += 2
        elif key == "starts":
            kw["starts"] = words[i + 1]
            i += 2
        elif key == "baseline":
            if words[i + 1] == "none":
                kw["baseline"] = {"none": True}
                i += 2
            elif words[i + 1] == "stated" and i + 2 < len(words):
                kw["baseline"] = {"stated": words[i + 2]}
                i += 3
            else:
                raise ValueError("outcome: baseline is stated \"<value>\" or none")
        else:
            raise ValueError(f"outcome: unexpected {key}")
    missing = [k for k in ("need", "target", "window", "starts") if k not in kw]
    if missing:
        raise ValueError(f"outcome: needs {', '.join(missing)}")
    fact = _fact("card-outcome", card, reading=kw.pop("reading", None), **kw)
    refusal = _outcome_refusal(fact)
    if refusal:
        raise ValueError(refusal)
    return fact


_OUTCOME_KEYS = ("need", "reading", "target", "window", "uses", "starts", "baseline", "stop")


def _to(word: str) -> dict:
    """An edge's target as its argument names it: a card's id or a unique prefix of one,
    `owner/name#n`, or a goal's id."""
    if valid_card_ref(word):
        return {"to_card": word}
    if _GOAL_ID.fullmatch(word):
        return {"to_goal": word}
    repo, hash_, n = word.rpartition("#")
    if not hash_ or "/" not in repo or not n.isdigit():
        raise ValueError(f"a target is a card's id, <owner>/<name>#<n> or a goal's id, not {word!r}")
    return {"to_issue": {"repo": repo, "n": int(n)}}


# Only the anchor verbs, so a reason's own `pr:123` stays in the reason.
# A word that begins with an anchor's verb and its colon is an anchor, whatever follows, whitespace
# included, recognised apart from being valid, so a malformed one is refused by `_anchors` before
# anything is written rather than kept in a name or a reason (#11130): a reanchor whose anchor was
# read as its reason ended every anchor the card had.
_ANCHOR_ARG = __import__("re").compile(rf"(?:{'|'.join(VERBS)}):", __import__("re").DOTALL)


def directive_word(word: str) -> bool:
    """Whether a word is an anchor or a `repo:`, recognised through the whitespace a quote can carry
    around it, so a padded one is a directive, validated as written and refused, never prose."""
    stripped = word.strip()
    return bool(_ANCHOR_ARG.match(stripped)) or stripped.startswith("repo:")


# Triage's answers (#6499), as a card's declaration and the brain's scope name them:
# `triage:<criticality>,<size>`. The floors they make are the team policy's, which Go applies.
CRITICALITY = ("critical", "major", "minor", "trivial")
SIZES = ("S", "M", "L", "XL")


def _triage(args: list[str]) -> tuple[dict | None, list[str]]:
    """The arguments with a `triage:<criticality>,<size>` word pulled out of them, and its answers.
    A malformed one is kept as an answer the fact's validation refuses, not passed on as a word."""
    said = [a for a in args if a.startswith("triage:")]
    if not said:
        return None, args
    crit, _, size = said[-1][len("triage:"):].partition(",")
    rest = [a for a in args if not a.startswith("triage:")]
    return ({"criticality": crit, "size": size} if len(said) == 1 else {"criticality": "", "size": ""}), rest


def _weight(args: list[str]) -> tuple[bool, list[str]]:
    """The trailing arguments with the `major` keyword pulled out of them, and whether it was
    there: everything else is still an anchor's to name, and one that is neither is refused by
    `_anchors` as before."""
    return "major" in args, [a for a in args if a != "major"]
