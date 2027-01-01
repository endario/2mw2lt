// Every tool this pack registers, as data (#12043): the module builds and refuses each call by
// reading it (frames.ts's seatCall, timerCall and judge), and a reader in another language can take
// the same object, since what follows `export const TOOLS: ToolTable = ` is strict JSON to the end
// of the file: quoted keys, no trailing commas, no comments.
import type { ToolTable } from './frames'

export const TOOLS: ToolTable = {
  "frames": {
    "description": "Read the frames waiting for this session, each with its daemon-written from: line. Reading is the acknowledgement: what it returns is acknowledged, so a frame that needs nothing gets no reply and no further call.",
    "inputSchema": {
      "type": "object",
      "properties": {},
      "additionalProperties": false
    }
  },
  "checkpoint": {
    "description": "Hand this session's checkpoint to the platform, which scans and keeps its text (/2mw2lt:checkpoint says what goes in it). With mirror, the same text is posted as a comment on that pull request or issue once the platform has kept it.",
    "inputSchema": {
      "type": "object",
      "properties": {
        "boundary": {
          "type": "string",
          "enum": [
            "spec-settled",
            "unit-done",
            "context",
            "handover",
            "exit"
          ],
          "description": "The boundary this checkpoint is written at."
        },
        "text": {
          "type": "string",
          "maxLength": 8192,
          "description": "The note, as /2mw2lt:checkpoint lays it out: at most 8192 bytes."
        },
        "learned": {
          "type": "array",
          "description": "At most eight lessons: each one rule and the mistake it prevents, scoped to repository paths or \"*\".",
          "items": {
            "type": "object",
            "properties": {
              "text": {
                "type": "string"
              },
              "scope": {
                "type": "array",
                "items": {
                  "type": "string"
                }
              }
            },
            "required": [
              "text",
              "scope"
            ],
            "additionalProperties": false
          }
        },
        "mirror": {
          "type": "string",
          "description": "A GitHub pull request or issue URL to post the note on."
        },
        "card": {
          "type": "string",
          "pattern": "^[0-9a-f]{1,24}$",
          "description": "The card this checkpoint is of, by its wire id or a unique prefix of one; the session must execute the card. A handover naming its card is what a launch onto the card takes it over by."
        }
      },
      "required": [
        "boundary",
        "text"
      ],
      "additionalProperties": false
    }
  },
  "seat": {
    "relay": {
      "description": "The seat, or a goal's steward for a session its launches started: relay a directive to a session. The daemon frames the seat's as on the owner's behalf, and a steward's as its own, within the seat's bounds.",
      "fields": {
        "to": {
          "type": "string",
          "description": "The session to direct.",
          "word": true
        },
        "epoch": {
          "type": "integer",
          "description": "The session's enrolment epoch, when it must be that one."
        },
        "checkpoint": {
          "type": "string",
          "description": "A checkpoint's id, when the session takes over from it: the daemon hands it the checkpoint's text after the directive, so do not paste the text.",
          "word": true
        },
        "text": {
          "type": "string",
          "description": "The directive, naming the card. Paragraphs and lists keep their lines, and the session reads it as markdown.",
          "lines": true
        }
      },
      "required": [
        "to",
        "text"
      ],
      "call": {
        "client": "say",
        "line": [
          "relay: token @lease ",
          "to ",
          {
            "$field": "to"
          },
          {
            "$if": "epoch",
            "then": [
              "@",
              {
                "$field": "epoch"
              }
            ]
          },
          {
            "$if": "checkpoint",
            "then": [
              " checkpoint ",
              {
                "$field": "checkpoint"
              }
            ]
          },
          " ",
          {
            "$field": "text"
          }
        ]
      }
    },
    "dispose": {
      "description": "Seat only: close one of the brain's Needs You rows, with a reason the owner can read.",
      "fields": {
        "item": {
          "type": "string",
          "description": "The row's id.",
          "word": true
        },
        "reason": {
          "type": "string",
          "description": "Why it is closed."
        }
      },
      "required": [
        "item",
        "reason"
      ],
      "call": {
        "client": "say",
        "line": [
          "dispose: token @lease ",
          {
            "$field": "item"
          },
          " ",
          {
            "$field": "reason"
          }
        ]
      }
    },
    "promote": {
      "description": "Seat only: hand one of the brain's Needs You rows to the owner because only they can decide it, with a reason they can read.",
      "fields": {
        "item": {
          "type": "string",
          "description": "The row's id.",
          "word": true
        },
        "reason": {
          "type": "string",
          "description": "Why it is the owner's."
        }
      },
      "required": [
        "item",
        "reason"
      ],
      "call": {
        "client": "say",
        "line": [
          "promote: token @lease ",
          {
            "$field": "item"
          },
          " ",
          {
            "$field": "reason"
          }
        ]
      }
    },
    "answer-ask": {
      "description": "Seat only: answer a session's question on your queue. It returns to the asker as your word on the owner's behalf, theirs to acknowledge or correct. Promote it instead when only the owner can decide: security, user impact, irreversibility or their own call.",
      "fields": {
        "item": {
          "type": "string",
          "description": "The row's id.",
          "word": true
        },
        "choices": {
          "type": "string",
          "description": "The offered choices you take, one label to a line, as the question lists them.",
          "lines": true
        },
        "words": {
          "type": "string",
          "description": "Your own words, where the question offers no choices or allows another answer.",
          "lines": true
        }
      },
      "required": [
        "item"
      ],
      "rules": [
        {
          "need": {
            "any": [
              "choices",
              "words"
            ]
          },
          "refused": "choices or words is required"
        }
      ],
      "call": {
        "client": "say",
        "line": [
          "answer-ask: token @lease ",
          {
            "$field": "item"
          },
          {
            "$lines": "choices",
            "prefix": "\nchoose "
          },
          {
            "$if": "words",
            "then": [
              "\n",
              {
                "$field": "words"
              }
            ]
          }
        ]
      }
    },
    "hand-back": {
      "description": "Seat only: give the seat up. Record what the seat brief lacks while you still hold the seat, write a handover checkpoint, then hand back; without a current one it refuses, unless because says why you go without. The answer is the brief of the seat you left. Not retire, which retires a worker session.",
      "fields": {
        "because": {
          "type": "string",
          "description": "Why you go without a current seat checkpoint.",
          "maxBytes": 2000
        }
      },
      "required": [],
      "call": {
        "client": "say",
        "line": [
          "hand-back: token @lease",
          {
            "$if": "because",
            "then": [
              " because ",
              {
                "$field": "because"
              }
            ]
          }
        ]
      }
    },
    "out-of-band": {
      "description": "Seat only: record on one of the owner's Needs You rows the answer the owner gave somewhere else (#6325). The row closes as the owner's answer relayed by you — a ruling on their behalf, theirs to acknowledge or correct, never a seat dismissal — and the session that raised it is told, so it does not wait on a row nobody will answer. It takes no ask: relay an ask's answer with close, ground answered, which keeps the owner's words and the channel whole.",
      "fields": {
        "item": {
          "type": "string",
          "description": "The row's id.",
          "word": true
        },
        "channel": {
          "type": "string",
          "description": "Where the owner gave the answer, and when: such as \"the owner's chat, 2026-10-13T13:20Z\"."
        },
        "words": {
          "type": "string",
          "description": "The owner's decision as they gave it."
        }
      },
      "required": [
        "item",
        "channel",
        "words"
      ],
      "call": {
        "client": "say",
        "line": [
          "out-of-band: token @lease ",
          {
            "$field": "item"
          },
          " via ",
          {
            "$field": "channel"
          },
          ": ",
          {
            "$field": "words"
          }
        ]
      }
    },
    "close": {
      "description": "Seat only: close one of the owner's Needs You rows, asks included, on a ground they read (#13726). answered: the owner gave the answer somewhere else; send their words, where and when, and for an ask the offered choices those words take, and the answer returns to its asker as if the owner had answered in the desk. done: what the row asked about has happened. overtaken: its deadline passed or later work made it moot. retracted: your own ask, whose answer you no longer need. done and overtaken take only an ask, a recommendation or a block. Every close is recorded as yours on the owner's behalf, which they can correct; a done, overtaken or retracted close they can also reopen, unless something else routes by the row or the same session's block is open again.",
      "fields": {
        "item": {
          "type": "string",
          "description": "The row's id.",
          "word": true
        },
        "ground": {
          "type": "string",
          "description": "Why the row closes.",
          "enum": [
            "answered",
            "done",
            "overtaken",
            "retracted"
          ]
        },
        "reason": {
          "type": "string",
          "description": "For done, overtaken or retracted: why, in words the owner reads."
        },
        "channel": {
          "type": "string",
          "description": "For answered: where the owner gave the answer, and when, such as \"the seat's session, 2026-12-16T01:00Z\"."
        },
        "choices": {
          "type": "string",
          "description": "For answered, on an ask: the offered choices the owner's words take, one label to a line; a label holding a newline, or opening with a quote, written as a JSON string.",
          "lines": true
        },
        "words": {
          "type": "string",
          "description": "For answered: the owner's decision exactly as they gave it.",
          "lines": true
        }
      },
      "required": [
        "item",
        "ground"
      ],
      "rules": [
        {
          "when": {
            "ground": "answered"
          },
          "need": "channel",
          "refused": "an answer names where and when the owner gave it"
        },
        {
          "when": {
            "ground": "answered"
          },
          "need": "words",
          "refused": "an answer carries the owner's words"
        },
        {
          "when": {
            "ground": "answered"
          },
          "forbid": "reason",
          "refused": "an answer carries the owner's words and where they gave them, not a reason"
        },
        {
          "when": {
            "ground": "done"
          },
          "forbid": {
            "any": [
              "channel",
              "words",
              "choices"
            ]
          },
          "refused": "the owner's words, channel and choices ride an answer alone; done carries your reason"
        },
        {
          "when": {
            "ground": "overtaken"
          },
          "forbid": {
            "any": [
              "channel",
              "words",
              "choices"
            ]
          },
          "refused": "the owner's words, channel and choices ride an answer alone; overtaken carries your reason"
        },
        {
          "when": {
            "ground": "retracted"
          },
          "forbid": {
            "any": [
              "channel",
              "words",
              "choices"
            ]
          },
          "refused": "the owner's words, channel and choices ride an answer alone; retracted carries your reason"
        },
        {
          "when": {
            "ground": "done"
          },
          "need": "reason",
          "refused": "done says why"
        },
        {
          "when": {
            "ground": "overtaken"
          },
          "need": "reason",
          "refused": "overtaken says why"
        },
        {
          "when": {
            "ground": "retracted"
          },
          "need": "reason",
          "refused": "retracted says why"
        }
      ],
      "call": {
        "client": "say",
        "line": [
          "close: token @lease ",
          {
            "$field": "item"
          },
          " ",
          {
            "$field": "ground"
          },
          {
            "$if": {
              "ground": "answered"
            },
            "then": [
              {
                "$lines": "choices",
                "prefix": "\nchoose "
              },
              "\nvia ",
              {
                "$field": "channel"
              },
              "\n",
              {
                "$field": "words"
              }
            ],
            "else": [
              " ",
              {
                "$field": "reason"
              }
            ]
          }
        ]
      }
    },
    "propose-close": {
      "description": "Seat only: put the owner's Needs You rows you would close, stale, superseded or already acted on, to the owner as one question (#12255). Nothing closes until the owner answers it.",
      "fields": {
        "rows": {
          "type": "string",
          "description": "One line per row, at most eleven: the row's id, a space, why it can close.",
          "lines": true
        }
      },
      "required": [
        "rows"
      ],
      "call": {
        "client": "say",
        "line": [
          "propose-close: token @lease\n",
          {
            "$field": "rows"
          }
        ]
      }
    },
    "retire": {
      "description": "The seat, or a goal's steward for a session its launches started: retire a session, ending its process and its enrolment. Refused while it has unpublished work. The line is the Go form, `retire: <session> because <reason>`, so the reason is required; the incumbent's `on <node>` form is not one this client sends.",
      "fields": {
        "worker": {
          "type": "string",
          "description": "The worker's session.",
          "word": true
        },
        "reason": {
          "type": "string",
          "description": "Why it is retired."
        }
      },
      "required": [
        "worker",
        "reason"
      ],
      "call": {
        "client": "say",
        "line": [
          "retire: token @lease ",
          {
            "$field": "worker"
          },
          " because ",
          {
            "$field": "reason"
          }
        ]
      }
    },
    "wake": {
      "description": "The seat, or a goal's steward for a session its launches started: wake a session that has gone dark.",
      "fields": {
        "target": {
          "type": "string",
          "description": "The session to wake.",
          "word": true
        },
        "reason": {
          "type": "string",
          "description": "Why."
        }
      },
      "required": [
        "target",
        "reason"
      ],
      "call": {
        "client": "say",
        "line": [
          "wake: token @lease ",
          {
            "$field": "target"
          },
          " because ",
          {
            "$field": "reason"
          }
        ]
      }
    },
    "respond": {
      "description": "Seat only: answer the dialog a session waits at, the one its Needs You row names (doc 212). allow lets a shell command run once, never always, given whole in command exactly as the dialog shows it: allow what the session's card plainly needs and least privilege covers; deny refuses the call with your reason as its message and the turn goes on; esc refuses it and ends the turn; answer chooses a question's drawn options, one label per question in the order asked. Promote what is the owner's to decide: irreversible, security-sensitive or outward-facing.",
      "fields": {
        "session": {
          "type": "string",
          "description": "The session waiting at the dialog.",
          "word": true
        },
        "need": {
          "type": "string",
          "description": "The Needs You row's id that names the dialog.",
          "word": true
        },
        "choice": {
          "type": "string",
          "enum": [
            "allow",
            "deny",
            "esc",
            "answer"
          ],
          "description": "What you answer."
        },
        "labels": {
          "type": "string",
          "description": "For answer: the chosen option labels as the question drew them, one per question in order, separated by \"; \". A label's own \";\" is written %3B and its own \"%\" %25.",
          "encode": "labels"
        },
        "command": {
          "type": "string",
          "description": "For allow: the shell command, pasted byte for byte as the dialog shows it, newlines and all, with nothing escaped by you; the session's hook allows the call only when it runs exactly this.",
          "encode": "verbatim"
        },
        "reason": {
          "type": "string",
          "description": "Why: the session reads it with a deny, and the act keeps it with an allow for the owner to audit.",
          "lines": true
        }
      },
      "required": [
        "session",
        "need",
        "choice",
        "reason"
      ],
      "rules": [
        {
          "when": {
            "choice": "answer"
          },
          "need": "labels",
          "refused": "labels go with answer, and only with answer"
        },
        {
          "when": "labels",
          "need": {
            "choice": "answer"
          },
          "refused": "labels go with answer, and only with answer"
        },
        {
          "when": {
            "choice": "allow"
          },
          "need": "command",
          "refused": "a command goes with allow, and only with allow"
        },
        {
          "when": "command",
          "need": {
            "choice": "allow"
          },
          "refused": "a command goes with allow, and only with allow"
        }
      ],
      "call": {
        "client": "say",
        "line": [
          "respond: token @lease ",
          {
            "$field": "session"
          },
          " ",
          {
            "$field": "need"
          },
          " ",
          {
            "$field": "choice"
          },
          {
            "$if": {
              "choice": "answer"
            },
            "then": [
              " ",
              {
                "$field": "labels"
              }
            ],
            "else": [
              {
                "$if": {
                  "choice": "allow"
                },
                "then": [
                  " ",
                  {
                    "$field": "command"
                  }
                ]
              }
            ]
          },
          " because ",
          {
            "$field": "reason"
          }
        ]
      }
    },
    "rehome": {
      "description": "Seat only: move a stopped Claude Code session to another account on the same machine, keeping its conversation. Name the account as for a launch, by its alias or its ID under its vendor (Anthropic when vendor is not given), or name only the vendor and leave the account to placement, which takes the first of the vendor's accounts on the machine that takes the session; and the floor or model and the effort it resumes on, a model by its family word or the vendor's own id where it has none; without them it resumes on the launcher's defaults. compact runs /compact on the account it leaves first; without_checkpoint, only with compact, skips the checkpoint that compact otherwise requires.",
      "fields": {
        "session": {
          "type": "string",
          "description": "The session to move.",
          "word": true
        },
        "vendor": {
          "type": "string",
          "description": "The account's vendor, such as zai; Anthropic when not given.",
          "word": true
        },
        "account": {
          "type": "string",
          "description": "The account to move it to: its alias, or its ID (a_ and five characters). Only with vendor may it be left out, for placement to choose.",
          "word": true
        },
        "model": {
          "type": "string",
          "description": "The model it resumes on: a family word such as opus, or the vendor's own id where it has none. Prefer floor.",
          "word": true
        },
        "floor": {
          "type": "string",
          "enum": [
            "uncommon",
            "rare",
            "epic",
            "legendary"
          ],
          "description": "In place of model: the least rung of the model it resumes on, which its destination chooses as a floor launch does."
        },
        "effort": {
          "type": "string",
          "enum": [
            "low",
            "medium",
            "high",
            "xhigh",
            "max"
          ],
          "description": "The effort it resumes at."
        },
        "compact": {
          "type": "boolean",
          "description": "Compact the session before it moves."
        },
        "without_checkpoint": {
          "type": "boolean",
          "description": "Compact without a current checkpoint."
        },
        "reason": {
          "type": "string",
          "description": "Why."
        }
      },
      "required": [
        "session",
        "reason"
      ],
      "rules": [
        {
          "need": {
            "any": [
              "vendor",
              "account"
            ]
          },
          "refused": "account is required without vendor"
        },
        {
          "when": {
            "without_checkpoint": true
          },
          "need": {
            "compact": true
          },
          "refused": "without_checkpoint is only with compact"
        }
      ],
      "call": {
        "client": "say",
        "line": [
          "rehome: token @lease ",
          {
            "$field": "session"
          },
          " to",
          {
            "$if": "vendor",
            "then": [
              " vendor ",
              {
                "$field": "vendor"
              }
            ]
          },
          {
            "$if": "account",
            "then": [
              " ",
              {
                "$field": "account"
              }
            ]
          },
          {
            "$if": "model",
            "then": [
              " model ",
              {
                "$field": "model"
              }
            ]
          },
          {
            "$if": "floor",
            "then": [
              " floor ",
              {
                "$field": "floor"
              }
            ]
          },
          {
            "$if": "effort",
            "then": [
              " effort ",
              {
                "$field": "effort"
              }
            ]
          },
          {
            "$if": {
              "compact": true
            },
            "then": [
              {
                "$if": {
                  "without_checkpoint": true
                },
                "then": [
                  " compact without checkpoint"
                ],
                "else": [
                  " compact"
                ]
              }
            ]
          },
          " because ",
          {
            "$field": "reason"
          }
        ]
      }
    },
    "park": {
      "description": "The seat, or a goal's steward for a session its launches started: park an idle Claude Code session: its process stops and frees its worker slot, its enrolment, cards and queued messages stay, and a wake resumes it with its conversation. Refused unless idle. The park stands an hour unless until says otherwise; then you are told it is over.",
      "fields": {
        "session": {
          "type": "string",
          "description": "The session to park.",
          "word": true
        },
        "until": {
          "type": "string",
          "description": "When the park ends: a time (RFC 3339) or a duration such as 45m or 2h.",
          "word": true
        },
        "reason": {
          "type": "string",
          "description": "What needs its slot."
        }
      },
      "required": [
        "session",
        "reason"
      ],
      "call": {
        "client": "say",
        "line": [
          "park: token @lease ",
          {
            "$field": "session"
          },
          {
            "$if": "until",
            "then": [
              " until ",
              {
                "$field": "until"
              }
            ]
          },
          " because ",
          {
            "$field": "reason"
          }
        ]
      }
    },
    "keep": {
      "description": "The seat, or a goal's steward for a session its launches started: keep a finished session idle on purpose, because work in its territory is expected soon. Name the plan as the reason; the keep stands half an hour unless until says otherwise, and work placed on the session ends it.",
      "fields": {
        "session": {
          "type": "string",
          "description": "The session to keep.",
          "word": true
        },
        "until": {
          "type": "string",
          "description": "When the keep ends: a time (RFC 3339) or a duration such as 45m or 2h.",
          "word": true
        },
        "reason": {
          "type": "string",
          "description": "The work expected in its territory, and when."
        }
      },
      "required": [
        "session",
        "reason"
      ],
      "call": {
        "client": "say",
        "line": [
          "keep: token @lease ",
          {
            "$field": "session"
          },
          {
            "$if": "until",
            "then": [
              " until ",
              {
                "$field": "until"
              }
            ]
          },
          " because ",
          {
            "$field": "reason"
          }
        ]
      }
    },
    "unkeep": {
      "description": "The seat, or a goal's steward for a session its launches started: clear the keep on a session.",
      "fields": {
        "session": {
          "type": "string",
          "description": "The kept session.",
          "word": true
        }
      },
      "required": [
        "session"
      ],
      "call": {
        "client": "say",
        "line": [
          "unkeep: token @lease ",
          {
            "$field": "session"
          }
        ]
      }
    },
    "series_floor": {
      "description": "Seat only: set the rung a gate series's rounds are held to — a review's by its pull request, a critique's by its branch — any rung from uncommon, over its card's floor and the asks made before it. A queued round takes it at its next offer without commissioning again; one offered or running keeps its floor. A card retier made later governs again.",
      "fields": {
        "kind": {
          "type": "string",
          "description": "The series: a review or a critique.",
          "enum": [
            "review",
            "critic"
          ]
        },
        "repo": {
          "type": "string",
          "description": "The repository, owner/name.",
          "word": true
        },
        "pr": {
          "type": "integer",
          "description": "The pull request, for a review."
        },
        "branch": {
          "type": "string",
          "description": "The branch, for a critique.",
          "word": true
        },
        "floor": {
          "type": "string",
          "description": "The rung.",
          "enum": [
            "uncommon",
            "rare",
            "epic",
            "legendary"
          ]
        },
        "reason": {
          "type": "string",
          "description": "Why the series stands there."
        }
      },
      "required": [
        "kind",
        "repo",
        "floor",
        "reason"
      ],
      "rules": [
        {
          "when": {
            "kind": "review"
          },
          "need": "pr",
          "refused": "a review series names its pr"
        },
        {
          "when": {
            "kind": "critic"
          },
          "need": "branch",
          "refused": "a critique series names its branch"
        }
      ],
      "call": {
        "client": "say",
        "line": [
          "floor: token @lease ",
          {
            "$field": "kind"
          },
          " ",
          {
            "$field": "repo"
          },
          " ",
          {
            "$if": {
              "kind": "review"
            },
            "then": [
              "pr ",
              {
                "$field": "pr"
              }
            ],
            "else": [
              "branch ",
              {
                "$field": "branch"
              }
            ]
          },
          " ",
          {
            "$field": "floor"
          },
          " ",
          {
            "$field": "reason"
          }
        ]
      }
    },
    "gate_cancel": {
      "description": "Seat only: cancel a gate round in your workspace, whoever commissioned it, while it is queued, awaiting its head or running, with a reason the round keeps. A card's executor withdraws a round its departed commissioner left with gate.py cancel, without you.",
      "fields": {
        "gate": {
          "type": "string",
          "description": "The commission's id.",
          "word": true
        },
        "reason": {
          "type": "string",
          "description": "Why the round is cancelled.",
          "max": 177
        }
      },
      "required": [
        "gate",
        "reason"
      ],
      "call": {
        "client": "say",
        "line": [
          "gate-cancel: token @lease ",
          {
            "$field": "gate"
          },
          " because ",
          {
            "$field": "reason"
          }
        ]
      }
    },
    "card_reclassify": {
      "description": "Seat only: correct a card's name, track, significance, state, priority or major mark.",
      "fields": {
        "card": {
          "type": "string",
          "description": "The card.",
          "word": true
        },
        "field": {
          "type": "string",
          "description": "What to correct.",
          "enum": [
            "name",
            "track",
            "significance",
            "state",
            "priority",
            "major"
          ]
        },
        "value": {
          "type": "string",
          "description": "The new value; for track a lane id or off-track."
        },
        "why": {
          "type": "string",
          "description": "Why."
        }
      },
      "required": [
        "card",
        "field",
        "value",
        "why"
      ],
      "call": {
        "client": "card",
        "argv": [
          "reclassify",
          {
            "$field": "card"
          },
          {
            "$field": "field"
          },
          {
            "$field": "value"
          },
          {
            "$field": "why"
          }
        ]
      }
    },
    "card_retire": {
      "description": "Seat only: retire a card that no longer describes real work.",
      "fields": {
        "card": {
          "type": "string",
          "description": "The card.",
          "word": true
        },
        "why": {
          "type": "string",
          "description": "Why."
        }
      },
      "required": [
        "card",
        "why"
      ],
      "call": {
        "client": "card",
        "argv": [
          "retire",
          {
            "$field": "card"
          },
          {
            "$field": "why"
          }
        ]
      }
    },
    "card_scope": {
      "description": "Seat only: make placed work a card. The card is yours to execute unless executor names another session.",
      "fields": {
        "name": {
          "type": "string",
          "description": "The card's name."
        },
        "track": {
          "type": "string",
          "description": "Its lane, or off-track in a workspace that has no lanes.",
          "word": true
        },
        "anchors": {
          "type": "array",
          "description": "Anchors, as resolves:<n> or advances:<n>."
        },
        "major": {
          "type": "boolean",
          "description": "Declare the work major."
        },
        "card": {
          "type": "string",
          "description": "The card id to scope under, to retry one.",
          "word": true
        },
        "executor": {
          "type": "string",
          "description": "The session that runs it, when that is not you.",
          "word": true
        },
        "criticality": {
          "type": "string",
          "description": "Triage: how much breaks if the work is wrong.",
          "enum": [
            "critical",
            "major",
            "minor",
            "trivial"
          ]
        },
        "size": {
          "type": "string",
          "description": "Triage: how large the work is.",
          "enum": [
            "S",
            "M",
            "L",
            "XL"
          ]
        }
      },
      "required": [
        "name",
        "track"
      ],
      "call": {
        "client": "card",
        "argv": [
          "scope",
          {
            "$if": "card",
            "then": [
              "--card",
              {
                "$field": "card"
              }
            ]
          },
          {
            "$field": "name"
          },
          {
            "$field": "track"
          },
          {
            "$if": "executor",
            "then": [
              "--executor",
              {
                "$field": "executor"
              }
            ]
          },
          {
            "$spread": "anchors"
          },
          {
            "$if": {
              "major": true
            },
            "then": [
              "major"
            ]
          },
          {
            "$if": {
              "any": [
                "criticality",
                "size"
              ]
            },
            "then": [
              {
                "$join": [
                  "triage:",
                  {
                    "$field": "criticality"
                  },
                  ",",
                  {
                    "$field": "size"
                  }
                ]
              }
            ]
          }
        ]
      }
    },
    "card_session": {
      "description": "Seat only: name a session as a card's executor or planned one.",
      "fields": {
        "card": {
          "type": "string",
          "description": "The card.",
          "word": true
        },
        "session": {
          "type": "string",
          "description": "The session.",
          "word": true
        },
        "role": {
          "type": "string",
          "description": "Its role.",
          "enum": [
            "executor",
            "planned"
          ]
        }
      },
      "required": [
        "card",
        "session",
        "role"
      ],
      "call": {
        "client": "card",
        "argv": [
          "session",
          {
            "$field": "card"
          },
          {
            "$field": "session"
          },
          {
            "$field": "role"
          }
        ]
      }
    },
    "answer": {
      "description": "Seat only: answer a snapshot or a regroup by its episode once you have reviewed it: acted, saying what you did, or considered, saying why nothing needed you. This is how a snapshot is answered, never by speaking to the owner.",
      "fields": {
        "episode": {
          "type": "string",
          "description": "The episode the signal carries.",
          "word": true
        },
        "verdict": {
          "type": "string",
          "description": "What you did with it.",
          "enum": [
            "acted",
            "considered"
          ]
        },
        "because": {
          "type": "string",
          "description": "What you did, or why nothing needed you, in at most 2000 characters.",
          "max": 2000
        }
      },
      "required": [
        "episode",
        "verdict",
        "because"
      ],
      "call": {
        "client": "say",
        "line": [
          "answer: token @lease ",
          {
            "$field": "episode"
          },
          " ",
          {
            "$field": "verdict"
          },
          " because ",
          {
            "$field": "because"
          }
        ]
      }
    },
    "say": {
      "description": "Seat only: speak to the owner on the Direct line, as the brain: first, again, or about a say they sent. Each call is one message. Never to acknowledge a frame: reading one did that, and a snapshot is answered with the answer tool. A say carrying a directive is a request, open until you name its id in request. Never the answer to a prompt typed into this session, whose from: line says typed into this session: the turn's own text is, since they read it where they typed.",
      "fields": {
        "text": {
          "type": "string",
          "description": "What you say. Paragraphs and lists keep their lines, and the owner reads it as markdown.",
          "lines": true
        },
        "request": {
          "type": "string",
          "description": "The id of the owner's say this is about, if it is about one.",
          "word": true
        }
      },
      "required": [
        "text"
      ],
      "call": {
        "client": "reply",
        "json": {
          "lease_token": "@lease",
          "text": {
            "$field": "text"
          },
          "request": {
            "$field": "request"
          }
        }
      }
    }
  },
  "timer": {
    "timer_list": {
      "readOnly": true,
      "description": "List this workspace's standing timers, with the cursor the next page takes. history adds the settled ones after them.",
      "fields": {
        "limit": {
          "type": "integer",
          "description": "Rows to read."
        },
        "next": {
          "type": "string",
          "description": "The cursor the previous page named.",
          "word": true
        },
        "history": {
          "type": "boolean",
          "description": "Also list the timers that have settled, cancelled or answered, after the standing ones."
        }
      },
      "required": [],
      "call": {
        "argv": [
          "list",
          {
            "$if": "limit",
            "then": [
              "--limit",
              {
                "$field": "limit"
              }
            ]
          },
          {
            "$if": "next",
            "then": [
              "--next",
              {
                "$field": "next"
              }
            ]
          },
          {
            "$if": {
              "history": true
            },
            "then": [
              "--history"
            ]
          }
        ]
      }
    },
    "timer_read": {
      "readOnly": true,
      "description": "Read one timer by its id.",
      "fields": {
        "timer": {
          "type": "string",
          "description": "The timer's id.",
          "word": true
        }
      },
      "required": [
        "timer"
      ],
      "call": {
        "argv": [
          "read",
          {
            "$field": "timer"
          }
        ]
      }
    },
    "timer_lodge": {
      "description": "Lodge a timer, addressed to yourself, the seat, or a named session. The text is your own words for the moment it fires: receipt is the door's, and the answer is a frame when it does. It fires once, at a moment or after a delay, or repeats on a cron schedule. A firing of a repeating timer replaces the one before it that nobody answered.",
      "fields": {
        "text": {
          "type": "string",
          "description": "The timer's own words: what to do when it fires.",
          "lines": true
        },
        "target": {
          "type": "string",
          "description": "Who the firing addresses.",
          "enum": [
            "self",
            "seat",
            "session"
          ]
        },
        "target_session": {
          "type": "string",
          "description": "The session it addresses, when target is session.",
          "word": true
        },
        "at": {
          "type": "string",
          "description": "When it fires, as RFC 3339.",
          "word": true
        },
        "after_seconds": {
          "type": "integer",
          "description": "Seconds from now until it fires."
        },
        "cron": {
          "type": "string",
          "description": "When it repeats, as five cron fields: minute, hour, day of month, month, day of week. Its minutes stand at least five apart.",
          "max": 200
        },
        "zone": {
          "type": "string",
          "description": "The time zone cron is read in, by its IANA name, such as Asia/Singapore. UTC without it.",
          "word": true
        },
        "until": {
          "type": "string",
          "description": "The end of cron's schedule, as RFC 3339.",
          "word": true
        },
        "seat": {
          "type": "boolean",
          "description": "Send on the seat's route, at the generation this session holds; refused when it does not hold the seat."
        }
      },
      "required": [
        "text",
        "target"
      ],
      "oneOf": [
        "at",
        "after_seconds",
        "cron"
      ],
      "call": {
        "argv": [
          "lodge",
          "--json-file",
          "-",
          {
            "$if": {
              "seat": true
            },
            "then": [
              "--seat"
            ]
          }
        ],
        "json": {
          "text": {
            "$field": "text"
          },
          "target": {
            "kind": {
              "$field": "target"
            },
            "session": {
              "$field": "target_session"
            }
          },
          "when": {
            "at": {
              "$field": "at"
            },
            "after_seconds": {
              "$field": "after_seconds"
            },
            "cron": {
              "$field": "cron"
            },
            "zone": {
              "$field": "zone"
            },
            "until": {
              "$field": "until"
            }
          }
        }
      }
    },
    "timer_cancel": {
      "description": "Cancel a timer, at the revision the read named.",
      "fields": {
        "timer": {
          "type": "string",
          "description": "The timer's id.",
          "word": true
        },
        "revision": {
          "type": "integer",
          "description": "The revision the read named."
        },
        "because": {
          "type": "string",
          "description": "Why it is cancelled, kept with the cancelled revision.",
          "lines": true,
          "maxBytes": 2000
        },
        "seat": {
          "type": "boolean",
          "description": "Send on the seat's route, at the generation this session holds."
        }
      },
      "required": [
        "timer",
        "revision"
      ],
      "call": {
        "argv": [
          "cancel",
          {
            "$field": "timer"
          },
          "--json-file",
          "-",
          {
            "$if": {
              "seat": true
            },
            "then": [
              "--seat"
            ]
          }
        ],
        "json": {
          "revision": {
            "$field": "revision"
          },
          "action": "cancel",
          "because": {
            "$field": "because"
          }
        }
      }
    },
    "timer_snooze": {
      "description": "Snooze a timer to a later moment, at the revision the read named.",
      "fields": {
        "timer": {
          "type": "string",
          "description": "The timer's id.",
          "word": true
        },
        "revision": {
          "type": "integer",
          "description": "The revision the read named."
        },
        "at": {
          "type": "string",
          "description": "When it fires next, as RFC 3339.",
          "word": true
        },
        "after_seconds": {
          "type": "integer",
          "description": "Seconds from now until it fires next."
        },
        "seat": {
          "type": "boolean",
          "description": "Send on the seat's route, at the generation this session holds."
        }
      },
      "required": [
        "timer",
        "revision"
      ],
      "oneOf": [
        "at",
        "after_seconds"
      ],
      "call": {
        "argv": [
          "snooze",
          {
            "$field": "timer"
          },
          "--json-file",
          "-",
          {
            "$if": {
              "seat": true
            },
            "then": [
              "--seat"
            ]
          }
        ],
        "json": {
          "revision": {
            "$field": "revision"
          },
          "action": "snooze",
          "when": {
            "at": {
              "$field": "at"
            },
            "after_seconds": {
              "$field": "after_seconds"
            }
          }
        }
      }
    },
    "timer_answer": {
      "description": "Answer a timer that fired: acted, saying what you did, or considered, saying why nothing needed you. The delivery id is the history's, exact.",
      "fields": {
        "delivery": {
          "type": "string",
          "description": "The delivery id the firing's history named.",
          "word": true
        },
        "verdict": {
          "type": "string",
          "description": "What you did with it.",
          "enum": [
            "acted",
            "considered"
          ]
        },
        "because": {
          "type": "string",
          "description": "What you did, or why nothing needed you.",
          "lines": true
        },
        "seat": {
          "type": "boolean",
          "description": "Send on the seat's route, at the generation this session holds."
        }
      },
      "required": [
        "delivery",
        "verdict",
        "because"
      ],
      "call": {
        "argv": [
          "answer",
          "--json-file",
          "-",
          {
            "$if": {
              "seat": true
            },
            "then": [
              "--seat"
            ]
          }
        ],
        "json": {
          "delivery": {
            "$field": "delivery"
          },
          "verdict": {
            "$field": "verdict"
          },
          "because": {
            "$field": "because"
          }
        }
      }
    }
  }
}
