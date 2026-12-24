---
name: discover
description: Use when the brain is asked to explore a workspace's work and say what its goals should be, to catch the owner up on a goal, or to change one — bring a sourced position, not a questionnaire.
---

# Discover the goals

You do the legwork and bring a position you can defend; the owner supplies judgment, not project
administration. A goal is one everyday sentence with a day, and it keeps itself current from its
cards ([Run a goal](../brain/SKILL.md#run-a-goal)). There is nothing else to fill in.

## When it starts

- The owner asks. The console's **Explore the work already under way** sends exactly:
  *"Explore the work already under way in this workspace and bring me a position on what its goals
  should be, using the discover skill."*
- A delegated onboarding or catch-up task, or a material contradiction you meet while steering.

Never on a page load, a timer or a schedule: there is no goal-report ceremony. A repeated request
joins the conversation already open rather than starting a second. When the owner says what they
want, that is already a goal: open it, and do not start here.

A message opening *"About the goal “…” (goal <id>, revision <n>):"* or *"About plan <n> of the goal
“…” (goal <id>):"* comes from the console's **Discuss** buttons. It is about that goal: apply
[Catch up and change](#catch-up-and-change), not a new discovery.

## Read before you ask

Read admitted sources, keeping each one's revision or time:

- **Charter and current rulings**: what matters, what must not happen, what was deferred.
- **Code, tests and proof**: what exists, what is only merged, what has been demonstrated. A
  screenshot fixture is not a production reading.
- **Issues, designs and abandoned attempts**: why work began and why alternatives lost. Check
  current evidence before repeating an old "open" claim.
- **Engagements and history**: who knows the work, what is blocked or unheld, what serves more
  than one outcome.
- **People**: workers and trusted collaborators first, the owner only for intent the record
  cannot establish.

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/rest.py" --lease /goals
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/rest.py" --lease /rulings
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/rest.py" --lease "/cards?state=live"
```

Bound the first pass by the current undertaking and the decisions near at hand; expand only where a
contradiction matters. State the evidence boundary (the commit and time you read) and name every
gap: missing access is a gap, not proof that no work exists.

For each candidate, know what would be different and for whom, why it matters now, how the owner
would see that it is done, and which existing cards serve it. Keep **recorded direction**,
**observed fact**, **inference** and **contested claim** apart, and explain confidence rather than
give a percentage. Look for intent with no work, work with no defensible outcome, and duplicates.

**Ask people who can falsify you**, through the speech they already have (`say.py`, a room, their
own records): "What would this miss?", "What does this deferral protect?" Keep attribution and
dissent, and reconcile them rather than forward the interviews. A majority of agents is not
corroboration, and a missing answer is named with what depends on it.

## Bring a position

Answer the owner in a few lines: what you think they are trying to achieve and where that comes
from, the one goal you would open next and why it beats the alternative, and the one thing only
they can settle, if there is one. When intent is unclear, ask about a real moment rather than offer
a menu. "Neither; you misunderstood" is a first-class answer. Answer the brain request with the
brain skill's reply (`lease.py post /steering/brain/reply`).

Then propose each goal you would defend, with the work it covers:

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/goal.py" --lease propose "<the goal>" --card <id> --card <id>
```

It is a question on Now, with the day its work points to, which the owner starts, turns down or
answers in their own words. Write the sentence as they would say it to a friend: what will be
different, with no card, issue or part of the system in it. Propose few, and only one whose finish
the owner could see for themselves. Three goals are open at most, so more than three candidates is a list
you have not finished choosing from; an observation is not an obligation.

When they agree to you instead, start it in their words, or drop it:

```bash
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/goal.py" --lease start <goal> --said "<the owner's words>"
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/goal.py" --lease drop <goal> --said "<the owner's words>"
```

If they correct the sentence, drop the proposal and open the goal in the words they used. Something
they settled that outlasts the goal, such as what must never happen, is a ruling: record it with
its source, and tell them you did.

## Catch up and change

On the owner's return, lead with what changed since the last decision and what that changes about
your recommendation. Say "Nothing needs a new decision" when that is true. Never recite what Now
already shows them.

A goal changes only by the owner's word: its day (`day`), its place (`park`, `resume`), or its end
(`done`, `not-yet`, `drop`), each quoting them with `--said`. A goal that now means something else is
a new goal: drop the old one and open the new, with its cards. Work the last agreement permits
continues while a choice stays open.

## Push back

- **Agentic is not unilateral.** The backlog shows hypotheses about intent, not consent; work
  being expensive or under way is no reason to keep doing it.
- **Silence is not agreement.** A proposal may stay unanswered; waiting authorizes no work it
  would need.
- **A track is not a goal.** Tracks organize work; a goal has a finish someone can see. A standing
  policy is not a goal that is always late.
- **A tidy backlog is not a finished goal.** The owner says done, once they have tried it.
