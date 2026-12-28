"""Static help contract shared by worker entrypoints and door refusals.

Rendering this module never reads configuration, credentials, the workspace, or the network.
"""
from __future__ import annotations

import shlex
import sys
from pathlib import Path


# Each grammar is copied from DOOR.md. The ordered forms are the wire contract; client-specific
# callers add their own usage form to the matching entry as they migrate.
_RAW_FORMS = {
    "announce": ["announce: <session> token <t> as <harness>/<account> [on <branch>] doing <text>"],
    "blocked": ["blocked: <session> token <t> on <what>"],
    "wait": ["wait: <session> token <t> for <kind> <on> [recheck <seconds>]"],
    "done": ["done: <session> token <t> [<what>]"],
    "recommend": ["recommend: <session> token <t> <text>"],
    "ask": ["ask: <session> token <t> <question>", "ask: <session> token <t> json <object>"],
    "claim": ["claim: <resource> as <claimant> token <t>"],
    "taking": ["taking: <issue> token <t>", "taking: branch <name> token <t>"],
    "declare": ["declare: <session> token <t> card <ulid> <name> [<verb>:<n>[,<n>] …] [--goal <uuid> --goal-why <reason> [--goal-source <source>]]",
                "declare: <session> token <t> link <card> requires <card>|requires <owner>/<name>#<n>|part-of <goal> [--source <where>] <why>",
                "declare: <session> token <t> unlink <card> requires <card>|requires <owner>/<name>#<n>|part-of <goal> resolved|withdrawn <why>"],
    "checkpoint": ["checkpoint: <session> token <t> json {\"id\", \"boundary\", \"card\"?, \"note\", \"note_sha256\", \"learned\"?}",
                   "checkpoint: <session> token <t> json {\"id\", \"boundary\", \"card\"?, \"text\", \"learned\"?}"],
    "holds": ["holds: <branch> token <t>", "holds: issue <n> token <t>"],
    "enroll": ["enroll: <session> as <harness>/<account> workspace <abs path> transcript <abs path or -> [on <branch>] [doing <text>]"],
    "bind": ["bind: <session> provider-session <id> runtime <runtime_id> token <t>"],
    "ack": ["ack: <ulid> token <t>"],
    "say": ["say: <session> [to <target>] token <t> <text>"],
    "note": ["note: token <lease token> <text>"],
    "launch": ["launch: token <lease token> [on <node>] [vendor <vendor>] floor <rarity> [thinking <level>] [effort <level>] [fast] [window] [card <card>|resolves <owner>/<name>#<n>] [notify <session>] [harness <harness>] because <reason> [<newline> brief: [checkpoint <checkpoint id>] <directive>]",
               "launch: token <lease token> [<harness>] [on <node>] [vendor <vendor>] [account <n>] model <model> [thinking <level>] [effort <level>] [fast] [window] [card <card>|resolves <owner>/<name>#<n>] [notify <session>] because <reason> [<newline> brief: [checkpoint <checkpoint id>] <directive>]"],
    "withdraw": ["withdraw: token <lease token> <launch id>"],
    "cancel": ["cancel: token <lease token> <action id>"],
    "relay": ["relay: token <lease token> to <session>[@<epoch>] [checkpoint <checkpoint id>] <text>"],
    "retire": ["retire: token <lease token> <session> [to <successor>] [working] because <reason>"],
    "card": ["card: token <lease token> <verb> <args…>"],
    "effort": ["effort: token <lease token> <item> <level>"],
    "wake": ["wake: token <lease token> <session> because <reason>"],
    "control": ["control: token <lease token> <session> effort <level> because <reason>", "control: token <lease token> <session> model <model> because <reason>", "control: token <lease token> <session> compact [without checkpoint] because <reason>"],
    "rehome": ["rehome: token <lease token> <session> to (vendor <vendor> [<account>]|<account>) [machine <name>] [harness <harness>] [model <model>|floor <rung>] [effort <level>] [carry transcript|checkpoint] [compact [without checkpoint]] [by hand] [working] because <reason>"],
    "interrupt": ["interrupt: token <lease token> <session> [working] because <reason>"],
    "respond": ["respond: token <lease token> <session> <need> allow <command> because <reason>", "respond: token <lease token> <session> <need> deny because <reason>", "respond: token <lease token> <session> <need> esc because <reason>", "respond: token <lease token> <session> <need> answer <option label>[; <option label>...] because <reason>"],
    "park": ["park: token <lease token> <session> [until <time or duration>] because <reason>"],
    "keep": ["keep: token <lease token> <session> [until <time or duration>] because <reason>"],
    "unkeep": ["unkeep: token <lease token> <session>"],
    "peak-override": ["peak-override: token <lease token> <vendor> for builds|gates|both [until <time or duration>] because <why>"],
    "peak-override-end": ["peak-override-end: token <lease token> <vendor> [because <why>]"],
    "burn": ["burn: token <lease token> <vendor> <account> [workspace|team|everywhere] via <where and when>: <their words>"],
    "burn-stop": ["burn-stop: token <lease token> <vendor> <account> via <where and when>: <their words>"],
    "spend-mode": ["spend-mode: token <lease token> <vendor> <account> normal|conservative|reserve via <where and when>: <their words>"],
    "answer": ["answer: token <lease token> <episode> acted because <why>", "answer: token <lease token> <episode> considered because <why>"],
    "regroup": ["regroup: token <lease token> because <why reconsider now>"],
    "intervened": ["intervened: token <lease token> <card> <cause> <why>"],
    "production": ["production: token <lease token> hold <why>", "production: token <lease token> release", "production: token <lease token> retry <attempt>"],
    "roster": ["roster: token <lease token> [with gone]"],
    "gate": ["gate: review <repo> <branch> pr <n> [head <sha>] [tier <tier>] [harness <harness>] [exclude <vendor>[,<vendor>]] [final] token <t>", "gate: critic <repo> <branch> doc <path> [head <sha>] [tier <tier>] [harness <harness>] [exclude <vendor>[,<vendor>]] [final] token <t>", "gate: status <commission> token <t>", "gate: cancel <commission> token <t>", "gate: pr <n> token <t>", "gate: carry <n> head <sha> [equivalent] token <t>"],
    "aim": ["aim: token <lease token> review <repo> pr <n> on <machine> because <why>"],
    "floor": ["floor: token <lease token> review <repo> pr <n> <rung> <reason>", "floor: token <lease token> critic <repo> branch <branch> <rung> <reason>"],
    "gate-cancel": ["gate-cancel: token <lease token> <commission id> because <reason>"],
    "lift": ["lift: token <lease token> review <repo> pr <n> <reason>", "lift: token <lease token> critic <repo> branch <branch> <reason>", "lift: token <lease token> bench <vendor> <model> <reason>"],
    "authorship": ["authorship: token <lease token> establish <session> epoch <n> model <model> because <evidence>", "authorship: token <lease token> abandon <session> epoch <n> because <reason>"],
    "dispose": ["dispose: token <lease token> <item id> <reason>"],
    "promote": ["promote: token <lease token> <item id> <reason>"],
    "answer-ask": ["answer-ask: token <lease token> <item id> <words>", "answer-ask: token <lease token> <item id> choose <label>"],
    "out-of-band": ["out-of-band: token <lease token> <item id> via <channel>: <the owner's words>"],
    "close": ["close: token <lease token> <item id> answered, then one line per choice: choose <label> (a JSON string when it holds a newline or opens with a quote), then a line via <channel>, then the owner's words, exactly as given, on the lines after it", "close: token <lease token> <item id> done|overtaken|retracted <why>"],
    "propose-close": ["propose-close: token <lease token> then one line per row: <item id> <why>"],
    "hand-back": ["hand-back: token <lease token> [because <why>]"],
    "backlog": ["backlog: token <lease token>"],
    "detach": ["detach: <session> token <t> [handover <checkpoint id> or abandon <reason>]"],
    "rebind": ["rebind: <session> machine_id <stable id>"],
    "supersede": ["supersede: <wrong session> to <right session> provider-session <id> runtime <runtime_id>"],
}

_AUDIENCE = {
    **{verb: "session" for verb in ("announce", "blocked", "wait", "done", "recommend", "ask", "claim", "taking", "declare", "checkpoint", "holds", "enroll", "bind", "ack", "say", "detach", "gate")},
    **{verb: "seat" for verb in ("aim", "note", "launch", "withdraw", "relay", "retire", "card", "effort", "wake", "control", "rehome", "park", "interrupt", "respond", "cancel", "keep", "unkeep", "peak-override", "peak-override-end", "burn", "burn-stop", "spend-mode", "answer", "regroup", "intervened", "production", "roster", "lift", "floor", "gate-cancel", "authorship", "dispose", "promote", "answer-ask", "out-of-band", "close", "propose-close", "hand-back", "backlog")},
    "rebind": "operator",
    "supersede": "operator",
}

_EXAMPLE_RUNTIME = "claude:" + "0" * 32 + ":" + "0" * 64
_EXAMPLES = {
    "announce": ["announce: violet token <t> as claude-code/main on feat/help doing add help"],
    "blocked": ["blocked: violet token <t> on decision which migration number the schema takes"],
    "wait": ["wait: violet token <t> for merged 4391 recheck 1800"],
    "done": ["done: violet token <t> help contract"],
    "recommend": ["recommend: violet token <t> approve the release"],
    "ask": ["ask: violet token <t> should this deploy?", 'ask: violet token <t> json {"question":"deploy?"}'],
    "claim": ["claim: migration/42 as violet token <t>"],
    "taking": ["taking: 3384 token <t>", "taking: branch feat/help token <t>"],
    "declare": ["declare: violet token <t> card 010101010101010101010101 verb-help resolves:3384",
                "declare: violet token <t> link 010101010101010101010101 requires endario/repo#3384 the schema lands first",
                "declare: violet token <t> unlink 010101010101010101010101 requires endario/repo#3384 resolved it landed"],
    "checkpoint": ['checkpoint: violet token <t> json {"id":"010101010101010101010101","boundary":"unit-done","note":"https://github.com/example/repo/pull/1#issuecomment-1","note_sha256":"0000000000000000000000000000000000000000000000000000000000000000"}',
                   'checkpoint: violet token <t> json {"id":"010101010101010101010101","boundary":"unit-done","text":"## Checkpoint\\n\\nBoundary: unit-done"}'],
    "holds": ["holds: feat/help token <t>", "holds: issue 3384 token <t>"],
    "enroll": ["enroll: violet as claude-code/main workspace /work/repo transcript - on feat/help doing add help"],
    "bind": [f"bind: violet provider-session provider-1 runtime {_EXAMPLE_RUNTIME} token <t>"],
    "ack": ["ack: 010101010101010101010101 token <t>"],
    "say": ["say: violet to amber token <t> please review this"],
    "note": ["note: token <lease token> review is waiting"],
    "launch": ["launch: token <lease token> floor rare because a contained fix",
               "launch: token <lease token> vendor anthropic account 2 model opus effort high because a hard design needs more than epic's medium"],
    "withdraw": ["withdraw: token <lease token> 00000000-0000-4000-8000-000000000001"],
    "cancel": ["cancel: token <lease token> 00000000-0000-4000-8000-000000000001"],
    "relay": ["relay: token <lease token> to violet@1 review the branch"],
    "retire": ["retire: token <lease token> violet to amber because amber took its card"],
    "card": ["card: token <lease token> reclassify 010101010101010101010101 state live"],
    "effort": ["effort: token <lease token> 3384 high"],
    "wake": ["wake: token <lease token> violet because review arrived"],
    "control": ["control: token <lease token> violet effort high because review", "control: token <lease token> violet model opus because review", "control: token <lease token> violet compact without checkpoint because context full"],
    "rehome": ["rehome: token <lease token> violet to vendor zai 4 floor rare effort high compact because account 2 is spent"],
    "interrupt": ["interrupt: token <lease token> violet working because the plan changed"],
    "respond": ["respond: token <lease token> violet 07595200-1740-53dd-9fdf-b1ede1b7b027 allow go test ./internal/actions/ because the card's test run needs it", "respond: token <lease token> violet 07595200-1740-53dd-9fdf-b1ede1b7b027 deny because the removal's target is a variable", "respond: token <lease token> violet 07595200-1740-53dd-9fdf-b1ede1b7b027 esc because the session should wait for the owner", "respond: token <lease token> violet 07595200-1740-53dd-9fdf-b1ede1b7b027 answer Latest mover because the plan settled it"],
    "park": ["park: token <lease token> violet until 2h because a critic needs its slot"],
    "keep": ["keep: token <lease token> violet until 45m because the review on #5536 lands within the hour"],
    "unkeep": ["unkeep: token <lease token> violet"],
    "peak-override": ["peak-override: token <lease token> zai for gates until 2h because the release review needs a GLM judge"],
    "peak-override-end": ["peak-override-end: token <lease token> zai because the review landed"],
    "burn": ["burn: token <lease token> openai 3 workspace via phone, 2026-12-19 06:10Z: burn 3 here"],
    "burn-stop": ["burn-stop: token <lease token> openai 3 via phone, 2026-12-19 06:15Z: stop burning 3"],
    "spend-mode": ["spend-mode: token <lease token> anthropic 3 reserve via the desk's Direct line, 2026-12-10 14:20Z: keep account 3 for when the others run short"],
    "answer": ["answer: token <lease token> <episode from the snapshot> acted because I relaunched the stalled worker",
               "answer: token <lease token> <episode from the snapshot> considered because nothing in it needed me"],
    "regroup": ["regroup: token <lease token> because the owner moved the release to Friday"],
    "intervened": ["intervened: token <lease token> 010101010101010101010101 unheard typed the launch brief into the pane"],
    "production": ["production: token <lease token> hold the release's contracting migration needs the owner watching",
                   "production: token <lease token> release",
                   "production: token <lease token> retry 20261210T030000Z-abcdef012345-4242"],
    "roster": ["roster: token <lease token> with gone"],
    "gate": ["gate: review endario/repo feat/help pr 1 token <t>", "gate: critic endario/repo feat/help doc documentation/plan.md token <t>", "gate: status 010101010101010101010101 token <t>", "gate: cancel 010101010101010101010101 token <t>", "gate: pr 1 token <t>", "gate: carry 1 head abababababababababababababababababababab token <t>"],
    "aim": ["aim: token <lease token> review endario/repo pr 1 on builder-2 because its first review proves the machine"],
    "floor": ["floor: token <lease token> review endario/repo pr 1 uncommon a docs-only change", "floor: token <lease token> critic endario/repo branch feat/help epic it moves a trust boundary"],
    "gate-cancel": ["gate-cancel: token <lease token> 00000000-0000-4000-8000-000000000001 because its commissioner left mid-round"],
    "lift": ["lift: token <lease token> review endario/repo pr 1 needs another round", "lift: token <lease token> critic endario/repo branch feat/help needs another round", "lift: token <lease token> bench anthropic opus-5.5 retry it"],
    "authorship": ["authorship: token <lease token> establish violet epoch 1 model opus-5.5 because its transcript names the model", "authorship: token <lease token> abandon violet epoch 1 because no transcript or launch record names its model"],
    "dispose": ["dispose: token <lease token> 010101010101010101010101 handled"],
    "promote": ["promote: token <lease token> 010101010101010101010101 owner decision needed"],
    "answer-ask": ["answer-ask: token <lease token> 010101010101010101010101 hold it until the release is out", "answer-ask: token <lease token> 010101010101010101010101 choose Friday"],
    "out-of-band": ["out-of-band: token <lease token> 010101010101010101010101 via the owner's chat: ship it Friday, watched"],
    "close": ["close: token <lease token> 00000000-0000-4000-8000-000000000001 answered\nchoose Merge\nvia the owner's chat, 2026-12-16T09:00Z\nmerge it as is", "close: token <lease token> 00000000-0000-4000-8000-000000000001 done the release it names shipped"],
    "propose-close": ["propose-close: token <lease token>\n00000000-0000-4000-8000-000000000001 the release it names shipped"],
    "hand-back": ["hand-back: token <lease token>", "hand-back: token <lease token> because the owner asked for the seat to go dark tonight"],
    "backlog": ["backlog: token <lease token>"],
    "detach": ["detach: violet token <t> handover 0b5f3c1e-4a2d-4c8e-9f10-2a3b4c5d6e7f"],
    "rebind": ["rebind: violet machine_id macbook"],
    "supersede": [f"supersede: wrong to right provider-session provider-1 runtime {_EXAMPLE_RUNTIME}"],
}

VERBS = {
    verb: {"audience": _AUDIENCE[verb], "forms": [
        {"grammar": grammar, "example": _EXAMPLES[verb][index]}
        for index, grammar in enumerate(forms)
    ]}
    for verb, forms in _RAW_FORMS.items()
}

# Runnable entrypoints own client syntax once; wire forms reference these by script and topic.
_SPEAKER_USAGE = "[--provider <harness>] [--provider-session <id>]"
_COMMISSION_USAGE = "[--floor uncommon|rare|epic|legendary --why <reason>] [--judge <vendor>[/<model>][@<effort>] | --judge <vendor>/<model>[@<effort>]...] [--effort <effort>] [--priority high|normal|low] [--fast] [--final] [--retry=<id>]"
TOOLS = {
    "ack": {"verb": "ack", "forms": [
        {"topic": "send", "usage": "<session> <directive id>", "example": "ack violet 1b6f6a8e-3c1d-4f7e-9a2b-5d4c3b2a1f00"},
        {"topic": "store", "usage": "--store <session> [--provider-session <id>] < <token-file>", "example": "ack --store violet < token.txt"},
    ]},
    "accounts": {"forms": [
        {"topic": "access", "usage": _SPEAKER_USAGE + " access", "example": "accounts access"},
        {"topic": "list", "usage": _SPEAKER_USAGE + " list [vendor]", "example": "accounts list anthropic"},
        {"topic": "carry", "usage": _SPEAKER_USAGE + " carry <vendor> <legacy number> <qualified number> [--dry-run]", "example": "accounts carry anthropic 1 7"},
        {"topic": "remove", "usage": _SPEAKER_USAGE + " remove <vendor> <number> [--dry-run]", "example": "accounts remove anthropic 4"},
        {"topic": "restore", "usage": _SPEAKER_USAGE + " restore <vendor> <number> [--dry-run]", "example": "accounts restore anthropic 4"},
        {"topic": "number", "usage": _SPEAKER_USAGE + " number <vendor> <number> <to> [--dry-run]", "example": "accounts number anthropic 5 4"},
    ]},
    "bind": {"verb": "bind", "current": True, "forms": [
        {"topic": None, "usage": "[--provider <provider>] [--provider-session <id>] [--pid <pid>] [session]", "example": "bind --current"},
    ]},
    "bulletin": {"forms": [
        {"topic": "read", "usage": _SPEAKER_USAGE + " <session> read [--all]", "example": "bulletin violet read"},
        {"topic": "post", "usage": _SPEAKER_USAGE + " <session> post <key> \"<text>\" [--until <UTC time | +2h>] [--standing] [--seat]",
         "example": "bulletin violet post deploy-hold \"deploys held for a perf window\" --until +2h"},
        {"topic": "retract", "usage": _SPEAKER_USAGE + " <session> retract <key> \"<reason>\"", "example": "bulletin violet retract deploy-hold \"the window closed\""},
        {"topic": "history", "usage": _SPEAKER_USAGE + " <session> history [--since <UTC time | -24h>]", "example": "bulletin violet history --since -24h"},
        {"topic": "section", "usage": _SPEAKER_USAGE + " section", "example": "bulletin --provider claude --provider-session 9a77 section"},
    ]},
    "card": {"verb": "card", "bare": False, "forms": [
        {"topic": None, "usage": "--lease <verb> <args…>", "example": "card --lease retire 1b6f6a8e-3c1d-4f7e-9a2b-5d4c3b2a1f00 settled"},
        {"topic": "session", "usage": "--lease session <card> <session> executor|planned [stage <stage> [<why>]]", "example": "card --lease session 1b6f6a8e… violet executor stage build the design landed"},
        {"topic": "retier", "usage": "--lease retier <card> <stage> <floor> <why>", "example": "card --lease retier 1b6f6a8e… build epic the ledger shape moved"},
    ]},
    "checkpoint": {"verb": "checkpoint", "forms": [
        {"topic": None, "usage": "<session> <boundary> [--card <wire id>] [--text-file <file> | < <file>] [--learned-file <json-file>] [--mirror <pull-request-or-issue-url>] [--retry=<id>]",
         "example": "checkpoint violet handover --card 1b6f6a8e3c1d4f7e9a2b5d4c --text-file checkpoint.md"},
        {"topic": "read", "usage": "<session> read [latest | <checkpoint id>]", "example": "checkpoint violet read latest"},
        {"topic": "note", "usage": "<session> <boundary> [--card <wire id>] <note-url> [--learned-file <json-file>] [--retry=<id>]", "example": "checkpoint violet unit-done https://github.com/example/repo/pull/1#issuecomment-1"},
    ]},
    "connect": {"current": True, "forms": [
        {"topic": None, "usage": "[--as <harness/account>] [--doing <text>] [--provider <provider>] [--provider-session <id>] [--pid <pid>] [session]", "example": "connect --current"},
    ]},
    "declare": {"verb": "declare", "forms": [
        {"topic": None, "usage": "<session> [--card <ulid>] <name> [resolves:<n> advances:<owner>/<name>#<n> ...] [repo:<owner>/<name>] [triage:<criticality>,<size>] [--goal <uuid> --goal-why <reason> [--goal-source <source>]]", "example": "declare violet verb-help triage:minor,S"},
    ]},
    "edge": {"verb": "declare", "forms": [
        {"topic": "link", "usage": "<session> link <card> requires <card>|requires <owner>/<name>#<n>|part-of <goal> [--source <where>] <why>",
         "example": "edge violet link 010101010101010101010101 requires endario/repo#3384 the schema lands first"},
        {"topic": "unlink", "usage": "<session> unlink <card> requires <card>|requires <owner>/<name>#<n>|part-of <goal> resolved|withdrawn <why>",
         "example": "edge violet unlink 010101010101010101010101 requires endario/repo#3384 resolved it landed"},
    ]},
    "disconnect": {"verb": "detach", "current": True, "forms": [
        {"topic": None, "usage": "[--handover <checkpoint id>] [session]", "example": "disconnect --current"},
    ]},
    "door": {"forms": [
        {"topic": "say", "usage": "--say [--retry=<id>]", "example": "door --say < request.txt"},
        {"topic": "get", "usage": "--get <target>", "example": "door --get /steering/work"},
        {"topic": "post", "usage": "--post <target>", "example": "door --post /steering/door < request.json"},
        {"topic": "--url", "usage": "--url", "example": "door --url"},
        {"topic": "workspace", "usage": "<workspace>", "example": "door ."},
    ]},
    "gate": {"verb": "gate", "forms": [
        {"topic": "review", "usage": _SPEAKER_USAGE + " " + _COMMISSION_USAGE + " [--resolution | --without-recorded] <session> review <pr>", "example": "gate violet review 1"},
        {"topic": "critic", "usage": _SPEAKER_USAGE + " " + _COMMISSION_USAGE + " <session> critic <doc>", "example": "gate violet critic documentation/plan.md"},
        {"topic": "status", "usage": _SPEAKER_USAGE + " <session> status <commission>", "example": "gate violet status 010101010101010101010101"},
        {"topic": "cancel", "usage": _SPEAKER_USAGE + " <session> cancel <commission> [--seat <reason>]", "example": "gate violet cancel 010101010101010101010101"},
        {"topic": "pr", "usage": _SPEAKER_USAGE + " <session> pr <pr>", "example": "gate violet pr 1"},
        {"topic": "carry", "usage": _SPEAKER_USAGE + " <session> carry <pr> [--retry=<id>]", "example": "gate violet carry 1"},
        {"topic": "merge", "usage": _SPEAKER_USAGE + " <session> merge <pr> [--head <sha>] [--retry=<id>]", "example": "gate violet merge 1"},
    ]},
    "ci": {"forms": [
        {"topic": "run", "usage": _SPEAKER_USAGE + " <session> run [--merge-scope | (--shards <names>|none) [--chunks <names>|none] [--conformance] [--systemd] | --workflow <file> [--input <name>=<value>]…] [--retry=<id>]", "example": "ci violet run --merge-scope"},
        {"topic": "status", "usage": _SPEAKER_USAGE + " <session> status <run>", "example": "ci violet status 39384922516"},
        {"topic": "log", "usage": _SPEAKER_USAGE + " <session> log <run> [--guard <label>]", "example": "ci violet log 39384922516 --guard lint_test"},
    ]},
    "goal": {"bare": False, "forms": [
        {"topic": "open", "usage": "--lease open \"<the goal, one everyday sentence>\" --said \"<the owner's words>\" [--issue [<owner>/<name>#]<n>]... [--card <id>]... [--size S|M|L|XL] [--day <YYYY-MM-DD>] [--zone <Area/City>] [--park <goal>] [--retry=<id>]",
         "example": "goal --lease open \"Search answers before you finish typing\" --said \"search should answer before I finish typing\" --issue 5900"},
        {"topic": "propose", "usage": "--lease propose \"<the goal>\" [--issue [<owner>/<name>#]<n>]... [--card <id>]... [--size S|M|L|XL] [--day <YYYY-MM-DD>] [--zone <Area/City>] [--retry=<id>]",
         "example": "goal --lease propose \"Search answers before you finish typing\" --size M"},
        {"topic": "mark", "usage": "--lease start <goal> --said \"<the owner's words>\" [--day <YYYY-MM-DD>] | park|resume|drop|done|not-yet <goal> --said \"<the owner's words>\" | day <goal> <YYYY-MM-DD> --said \"<the owner's words>\" | show <goal> <url> [\"<what to try>\"] | reason <goal> \"<why it is late>\"",
         "example": "goal --lease day 6600d79c 2027-01-08 --said \"take until next Friday\""},
        {"topic": "prepare", "usage": "--lease prepare plan <goal> --policy <unit> --decision <file> | prepare judge <goal> <criterion>|goal <verdict: a goal accepted, rejected, undetermined or withdrawn; a criterion accepted, rejected, undetermined or dismissed> [--evidence card:<id>|pull:<owner>/<name>#<n>]... because <why> | prepare import <goal> --source <source> --revision <revision> --rows <file>",
         "example": "goal --lease prepare judge 6600d79c-9e3e-4ebc-99ad-e383e40446c7 0f620e92-9564-43a0-90bb-bd35d4d888ef accepted --evidence pull:example-org/example-repo#12 because the merged change logs every refusal"},
        {"topic": "withdraw", "usage": "prepare judge <goal> goal withdrawn because <why the owner dropped it>",
         "example": "goal --lease prepare judge 6600d79c-9e3e-4ebc-99ad-e383e40446c7 goal withdrawn because the owner ended the pricing experiment on 13 Nov"},
        {"topic": "submit", "usage": "--lease submit <prepared file>", "example": "goal --lease submit .claude/goal-commands/5f0c6a1e2b3d4c5e6f7a8b9c0d1e2f3a.json"},
    ]},
    "hold": {"current": True, "forms": [
        {"topic": "--frame-path", "usage": "--frame-path <session> [<id>]", "example": "hold --frame-path violet"},
        {"topic": "--took-through", "usage": "--took-through <session> [<id>]", "example": "hold --took-through violet 0b1c2d3e-4f50-6172-8394-a5b6c7d8e9f0"},
        {"topic": "--harness-pid", "usage": "--harness-pid", "example": "hold --harness-pid"},
        {"topic": "--claim-path", "usage": "--claim-path <provider-session>", "example": "hold --claim-path 0b1c2d3e-4f50-6172-8394-a5b6c7d8e9f0"},
        {"topic": "--session-of", "usage": "--session-of <provider-session> [session]", "example": "hold --session-of 0b1c2d3e-4f50-6172-8394-a5b6c7d8e9f0 violet"},
        {"topic": "--plugin-state", "usage": "--plugin-state <provider-session>", "example": "hold --plugin-state 0b1c2d3e-4f50-6172-8394-a5b6c7d8e9f0"},
        {"topic": "stream", "usage": "[--until-event|--service|--wake plugin|plugin-frames] [--provider <provider>] [--provider-session <id>] [--pid <pid>] [session]", "example": "hold --current"},
    ]},
    "holds": {"verb": "holds", "forms": [
        {"topic": "branch", "usage": _SPEAKER_USAGE + " <session> <branch>", "example": "holds violet feat/help"},
        {"topic": "issue", "usage": _SPEAKER_USAGE + " <session> issue <n>", "example": "holds violet issue 3384"},
    ]},
    "hooks": {"forms": [
        {"topic": "uninstall", "usage": "uninstall [workspace]", "example": "hooks uninstall ."},
        {"topic": "show", "usage": "show [workspace]", "example": "hooks show"},
    ]},
    "install": {"forms": [
        {"topic": "install", "usage": "[workspace] [invite-code] [--codex] [--team <id>] [--gh-account <login>] [--login <login>] [--door <door>] [--tracks] [--harnesses <names|none>]", "example": "install . 2MW-7KQ4-XN2D-9HTB-M3PC"},
        {"topic": "folder", "usage": "<folder of repositories> [--with <owner>/<repo>]... [--skip <owner>/<repo>]... [--name <name>] [--charter <owner>/<repo>]", "example": "install ~/work --skip example-org/example-repo"},
        {"topic": "--harnesses", "usage": "[workspace] --harnesses <names|none>", "example": "install . --harnesses claude,zcode"},
        {"topic": "harnesses", "usage": "harnesses", "example": "install harnesses"},
        {"topic": "--tracks", "usage": "[workspace] --tracks", "example": "install . --tracks"},
        {"topic": "--clone", "usage": "--clone <owner>/<repo> [path] [invite-code]", "example": "install --clone example-org/example-repo"},
        {"topic": "--machine-only", "usage": "--machine-only <owner>/<repo> [invite-code] [--team <id>] [--login <login>] [--door <door>] [--harnesses <names|none>]", "example": "install --machine-only example-org/example-repo"},
        {"topic": "lanes", "usage": "lanes [workspace] [--merge] [--gh-account <login>]", "example": "install lanes . --merge"},
        {"topic": "desk", "usage": "desk [workspace]", "example": "install desk ."},
        {"topic": "uninstall", "usage": "uninstall [workspace] [--machine]", "example": "install uninstall ."},
        {"topic": "create", "usage": "create <team>/<workspace>", "example": "install create example-org/example-repo"},
        {"topic": "delete", "usage": "delete <team>[/<workspace>]", "example": "install delete example-org/example-repo"},
    ]},
    "mail": {"forms": [
        {"topic": "send", "usage": _SPEAKER_USAGE + " <session> send [--to <login or address>] --subject \"<line>\" [--text-file <file | ->] [--file <path>]... [--retry=<id>]",
         "example": "mail violet send --subject \"Tonight's report\" --file report.pdf"},
        {"topic": "status", "usage": _SPEAKER_USAGE + " <session> status <mail>", "example": "mail violet status 1b6f6a8e-3c1d-4f7e-9a2b-5d4c3b2a1f00"},
        {"topic": "read", "usage": _SPEAKER_USAGE + " <session> read [<mail> [--file <file id>] | --cursor <cursor>]", "example": "mail violet read 1b6f6a8e-3c1d-4f7e-9a2b-5d4c3b2a1f00"},
    ]},
    "rest": {"forms": [
        {"topic": None, "usage": _SPEAKER_USAGE + " [--lease] [--root] [--delegated [--workspace <team>/<workspace>]] [--post [--json <body>] [--key <key>] | --put --json <body> --key <key> | --delete --key <key>] <api-v1-path> [--all]", "example": "rest /openapi.json"},
    ]},
    "deployment": {"bare": False, "forms": [
        {"topic": None, "usage": _SPEAKER_USAGE + " <sha> <environment> pending|success|failure [<deployment id>]", "example": "deployment 3f9a2c1e0b7d4a5f6e8c9b0a1d2e3f4a5b6c7d8e cloud-1/coordination success 42"},
    ]},
    "lease": {"forms": [
        {"topic": "say", "usage": "say " + _SPEAKER_USAGE + " [--retry=<id>]", "example": "lease say < line.txt"},
        {"topic": "post", "usage": "post <path> " + _SPEAKER_USAGE + " [--retry=<id>, a reply only]", "example": "lease post /steering/brain/reply < body.json"},
        {"topic": "pool-box", "usage": "pool-box enter <machine id> [--purpose review|ci] " + _SPEAKER_USAGE + " [--retry=<id>] | pool-box remove <machine id> " + _SPEAKER_USAGE + " [--retry=<id>], entering reads the InstaBox key from stdin", "example": "lease pool-box enter m_agq62qx3l4lnhwmsefuqjixeme --purpose ci < key.txt"},
    ]},
    "seat_section": {"bare": False, "forms": [
        {"topic": None, "usage": "[--holds] " + _SPEAKER_USAGE, "example": "seat_section --provider claude --provider-session 9a77"},
    ]},
    "rotate": {"current": True, "forms": [
        {"topic": None, "usage": "[--as <harness/account>] [--doing <text>] [--provider <provider>] [--provider-session <id>] [--pid <pid>] [session]", "example": "rotate --current"},
        {"topic": "--launch", "usage": "--launch <session>", "example": "rotate --launch amber"},
    ]},
    "move": {"forms": [
        {"topic": None, "usage": _SPEAKER_USAGE + " <session> background|foreground [--retry=<id>]", "example": "move violet background"},
    ]},
    "say": {"verb": "say", "forms": [
        {"topic": None, "usage": "[--ask | --inform] [--to <peer>] " + _SPEAKER_USAGE + " <session> <text|-> [--retry=<id>]", "example": "say --to amber violet please-review"},
        {"topic": "--ask", "usage": "--ask " + _SPEAKER_USAGE + " <session> <text|-> [--retry=<id>]", "example": "say --ask violet which branch do I take"},
        {"topic": "--inform", "usage": "--inform [--to <peer>] " + _SPEAKER_USAGE + " <session> <text|-> [--retry=<id>]", "example": "say --inform violet the pull request is open"},
    ]},
    "taking": {"verb": "taking", "forms": [
        {"topic": "issue", "usage": _SPEAKER_USAGE + " <session> <issue>|<owner>/<name>#<issue>", "example": "taking violet 3384"},
        {"topic": "branch", "usage": _SPEAKER_USAGE + " <session> branch [name [in <owner>/<name>]]", "example": "taking violet branch feat/help"},
    ]},
    "verb": {"forms": [
        {"topic": "announce", "usage": "announce <session> as <harness/account> on <branch> [in <owner>/<name>] doing <what> [--retry=<id>]", "example": "verb announce violet as claude-code/main on feat/help doing add-help"},
        {"topic": "blocked", "usage": "blocked <session> on person|decision|access|card <what> [--retry=<id>]", "example": "verb blocked violet on decision which migration number the schema takes"},
        {"topic": "wait", "usage": "wait <session> [--card <id>] for merged|verdict <pr> [recheck <seconds>] [--retry=<id>]", "example": "verb wait violet for merged 4391"},
        {"topic": "wait-at", "usage": "wait <session> [--card <id>] for at <YYYY-MM-DDTHH:MMZ> [recheck <seconds>] [--retry=<id>], for the card named, the pull request's, or the one card held", "example": "verb wait violet --card 0123456789abcdef01234567 for at 2026-10-17T09:00Z"},
        {"topic": "wait-cancel", "usage": "wait <session> cancel <wait id>, which ends one of its own open waits [--retry=<id>]", "example": "verb wait violet cancel 323d6c8a-2be5-4685-b088-df6e5fdfbe9f"},
        {"topic": "done", "usage": "done <session> [--card <id>] <what> [--retry=<id>]", "example": "verb done violet help"},
        {"topic": "join", "usage": "join <session> <code> [--retry=<id>], which asks your person's phone to approve the install that printed the code", "example": "verb join violet ABCD-WXYZ"},
        {"topic": "recommend", "usage": "recommend <session> <what> [--retry=<id>]", "example": "verb recommend violet approve"},
        {"topic": "ask", "usage": "ask <session> <question> [--retry=<id>]", "example": "verb ask violet should-we-deploy"},
        {"topic": "ask-json", "usage": "ask <session> json <object> [--retry=<id>]", "example": "verb ask violet json '{\"question\":\"deploy?\"}'"},
    ]},
    "launch": {"bare": False, "forms": [
        {"topic": "observe", "usage": "observe", "example": "steering-launch.py observe"},
        {"topic": "readout", "usage": "readout", "example": "steering-launch.py readout"},
        {"topic": "armed", "usage": "armed", "example": "steering-launch.py armed"},
        {"topic": "rebrief", "usage": "rebrief", "example": "steering-launch.py rebrief"},
        {"topic": "decide", "usage": "decide", "example": "steering-launch.py decide"},
        {"topic": "hold", "usage": "hold", "example": "steering-launch.py hold"},
        {"topic": "exec", "usage": "exec hold|forge [args...]", "example": "steering-launch.py exec hold --current"},
    ]},
    "armed": {"bare": False, "forms": [{"topic": None, "usage": "[--help]", "example": "armed --help"}]},
    "codex_observe": {"bare": False, "forms": [{"topic": None, "usage": "[--help]", "example": "codex_observe --help"}]},
    "codex_pending": {"bare": False, "forms": [{"topic": None, "usage": "[--help]", "example": "codex_pending --help"}]},
    "container_guard": {"bare": False, "forms": [{"topic": None, "usage": "[--help]", "example": "container_guard --help"}]},
    "decide": {"bare": False, "forms": [{"topic": None, "usage": "[--help]", "example": "decide --help"}]},
    "delete_guard": {"bare": False, "forms": [{"topic": None, "usage": "[--help]", "example": "delete_guard --help"}]},
    "delete_yes": {"bare": False, "forms": [{"topic": None, "usage": "[--help]", "example": "delete_yes --help"}]},
    "delete_ask": {"forms": [{"topic": None, "usage": '<session> --json-file <file | ->, a file of {"path", "why"} and, for a path ssh reaches on another host, "host"',
                              "example": "delete_ask violet --json-file delete.json"}]},
    "question_guard": {"bare": False, "forms": [{"topic": None, "usage": "[--help]", "example": "question_guard --help"}]},
    "trap_guard": {"bare": False, "forms": [
        {"topic": None, "usage": "[--help]", "example": "trap_guard --help"},
        {"topic": "--merge-grant", "usage": "--merge-grant <owner/repo>", "example": "trap_guard --merge-grant example/repo"},
    ]},
    "forge": {"forms": [{"topic": None, "usage": "pr create|edit|comment -R <owner/repo> ... | issue create|comment -R <owner/repo> ...",
                         "example": "forge pr create -R example-org/example-repo --draft --head feat/help --title t --body-file body.md"}]},
    "ghtoken": {"bare": False, "forms": [{"topic": None, "usage": "[--help]", "example": "ghtoken --help"}]},
    "observe": {"bare": False, "forms": [{"topic": None, "usage": "[--provider zcode] [--help]", "example": "observe --help"}]},
    "readout": {"bare": False, "forms": [{"topic": None, "usage": "[--help]", "example": "readout --help"}]},
    "rebrief": {"bare": False, "forms": [{"topic": None, "usage": "[--help]", "example": "rebrief --help"},
                                         {"topic": "--keep", "usage": "--keep <session>", "example": "rebrief --keep violet"}]},
    "load": {"forms": [
        {"topic": "run", "usage": "run [--cpus <n>] [--seconds <s>] [--pidfile <file>] -- <command> [args...]",
         "example": "load run --cpus 2 --seconds 120 -- go test -run TestX ./pkg/"},
        {"topic": "reap", "usage": "reap <pidfile>", "example": "load reap load.pids"},
    ]},
    "models": {"forms": [
        {"topic": "show", "usage": _SPEAKER_USAGE + " <session> show [--json]", "example": "models violet show"},
    ]},
    "timer": {"bare": False, "forms": [
        {"topic": "list", "usage": "<session> list [--limit <rows>] [--next <cursor>]", "example": "timer violet list"},
        {"topic": "read", "usage": "<session> read <timer id>", "example": "timer violet read 1b6f6a8e-3c1d-4f7e-9a2b-5d4c3b2a1f00"},
        {"topic": "history", "usage": "<session> history <timer id> [--limit <rows>] [--next <cursor>]",
         "example": "timer violet history 1b6f6a8e-3c1d-4f7e-9a2b-5d4c3b2a1f00 --limit 50"},
        {"topic": "lodge", "usage": "<session> lodge --json-file <file | -> [--seat] [--retry=<id>]",
         "example": "timer violet lodge --json-file timer.json"},
        {"topic": "cancel", "usage": "<session> cancel <timer id> --json-file <file | -> [--seat] [--retry=<id>]",
         "example": "timer violet cancel 1b6f6a8e-3c1d-4f7e-9a2b-5d4c3b2a1f00 --json-file change.json"},
        {"topic": "snooze", "usage": "<session> snooze <timer id> --json-file <file | -> [--seat] [--retry=<id>]",
         "example": "timer violet snooze 1b6f6a8e-3c1d-4f7e-9a2b-5d4c3b2a1f00 --json-file snooze.json"},
        {"topic": "answer", "usage": "<session> answer --json-file <file | -> [--seat] [--retry=<id>]",
         "example": "timer violet answer --json-file answer.json"},
    ]},
}

EXEMPTIONS = {"outbox": "library", "witness": "library", "probe-stop": "fixture"}

# A wire form references the tool forms that can issue it. Client syntax remains in TOOLS only.
_CLIENTS = {
    "announce": ((("verb", "announce"),),), "blocked": ((("verb", "blocked"),),), "wait": ((("verb", "wait"),),),
    "done": ((("verb", "done"),),), "recommend": ((("verb", "recommend"),),),
    "ask": ((("verb", "ask"),), (("verb", "ask-json"),)),
    "enroll": ((("connect", None),),),
    "bind": ((("bind", None), ("connect", None)),),
    "ack": ((("ack", "send"),),),
    "card": ((("card", None),),),
    "taking": ((("taking", "issue"),), (("taking", "branch"),)),
    "declare": ((("declare", None),), (("edge", "link"),), (("edge", "unlink"),)),
    "checkpoint": ((("checkpoint", "note"),), (("checkpoint", None),)),
    "holds": ((("holds", "branch"),), (("holds", "issue"),)),
    "say": ((("say", None),),), "detach": ((("disconnect", None),),),
    # A merge speaks to GitHub, not the door.
    "gate": tuple((("gate", form["topic"]),) for form in TOOLS["gate"]["forms"] if form["topic"] != "merge"),
}


def _client_errors(verbs: dict[str, dict]) -> list[str]:
    """Return missing or drifted client references for wire forms that have one."""
    errors = []
    for verb, form_clients in _CLIENTS.items():
        if len(verbs[verb]["forms"]) != len(form_clients):
            errors.append(f"{verb} has a client-form count mismatch")
            continue
        for form, clients in zip(verbs[verb]["forms"], form_clients):
            expected = [{"script": script, "topic": topic} for script, topic in clients]
            if form.get("clients") != expected:
                errors.append(f"{verb}/{clients[0][1] or 'default'} has no matching client form")
    return errors


for _verb, _form_clients in _CLIENTS.items():
    if len(VERBS[_verb]["forms"]) != len(_form_clients):
        raise ValueError(f"{_verb}: client-form count does not match wire forms")
    for _form, _clients in zip(VERBS[_verb]["forms"], _form_clients):
        _form["clients"] = [{"script": _script, "topic": _topic} for _script, _topic in _clients]


def _script(script: str) -> dict:
    try:
        return TOOLS[script]
    except KeyError:
        raise ValueError(f"{script}: no help entry") from None


def wire_help(verb: str) -> str:
    """Render static wire usage for one documented verb."""
    try:
        forms = VERBS[verb]["forms"]
    except KeyError:
        raise ValueError(f"{verb}: no wire help") from None
    lines = [f"usage: {verb}:"]
    for form in forms:
        lines.extend((f"  {form['grammar']}", f"example: {form['example']}"))
    return "\n".join(lines)


def _client_form(script: str, topic: str) -> dict:
    for form in _script(script)["forms"]:
        if form["topic"] == topic:
            return form
    raise ValueError(f"{script}: no help topic {topic!r}")


def _invocation(script: str, invocation: str | None) -> str:
    if invocation is not None:
        return invocation
    path = Path(__file__).with_name("enroll") / f"{script}.py"
    return f'"${{STEERING_PYTHON:-python3}}" {shlex.quote(str(path))}'


def _example(script: str, invocation: str, example: str) -> str:
    for name in (script, "steering-launch.py"):
        if example == name:
            return invocation
        if example.startswith(name + " "):
            return invocation + example[len(name):]
    return f"{invocation} {example}"


# The forms of a script with a current session that take none: each names the session it is about.
_NAMED_SESSION = ("--frame-path", "--took-through")


def script_help(script: str, invocation: str | None = None, topic: str | None = None) -> str:
    """Render static client help, optionally narrowed to one declared client form."""
    forms = [_client_form(script, topic)] if topic is not None else _script(script)["forms"]
    name = _invocation(script, invocation)
    lines = []
    tool = _script(script)
    for form in forms:
        # A fact of a recording is asked by its session's name, and never for the harness's current one.
        current = "[--current] " if tool.get("current") and form["topic"] not in _NAMED_SESSION else ""
        lines.extend((f"usage: {name} {current}{form['usage']}", f"example: {_example(script, name, form['example'])}"))
    if tool.get("current") and topic not in _NAMED_SESSION:
        lines.append("--current: execute for this harness's current session instead of displaying bare-call help.")
    return "\n".join(lines)


def help_requested(script: str, argv: list[str], *, bare: bool = True) -> bool:
    """Whether argv is exactly a static help request, never a token search inside content."""
    tool = _script(script)
    if not argv:
        return bare and tool.get("bare", True)
    if argv in (["-h"], ["--help"]):
        return True
    return (len(argv) == 2 and argv[1] in ("-h", "--help") and
            any(form["topic"] == argv[0] for form in tool["forms"]))


def error(script: str, reason: str) -> int:
    """Print an invocation diagnosis and static recovery, returning POSIX syntax status."""
    print(f"error: {reason}", file=sys.stderr)
    print(script_help(script), file=sys.stderr)
    return 2


def current_args(script: str, argv: list[str]) -> list[str]:
    """Remove one exact inferred-session flag, rejecting its ambiguous spellings."""
    _script(script)
    flags = [arg for arg in argv if arg == "--current"]
    if any(arg.startswith("--current=") for arg in argv):
        raise ValueError("--current takes no value")
    if len(flags) > 1:
        raise ValueError("--current may appear once")
    return [arg for arg in argv if arg != "--current"]
