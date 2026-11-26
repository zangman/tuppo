"""Eval case catalog for tuppo tool-calling.

Each case is a dict:
  id         unique case id
  category   calc | web | rubiks | whatsapp | scheduling | calendar | email
             profile | rbac | multihop
  tier       "tg" (admin) | "wa" (whatsapp) | "pub" (public) — RBAC tool list
  input      user message
  setup      optional overrides for the sandbox seed data (see eval.sandbox)
  expect     see below; or "variants": list of expects (any passes)

expect schema:
  no_tool: True            — model must not call any tool
  calls: [ {tool|tools, args} ]  — ordered subsequence of actual calls.
         args values are check specs (plain value = equality; dict = named
         checks; list of dicts = AND of checks; "either" key = OR of
         sub-spec dicts; "from_call" = data-flow from an earlier hop).
  forbid: [tool, ...]      — tools that must not be called
  max_calls: int           — explicit hard backstop on total tool calls
                             (if present, the effective cap is the lower of
                             this value and expected-calls + slack)
  max_extra_calls: int     — slack beyond the number of expected calls;
                             effective cap = expected calls + slack
                             (default 2)
  final: {re | contains | only_proposal_tag} — checks on the final answer

Argument check spec keys: eq, re, contains, not_contains, type, in, present,
absent, gte, lte, list_contains, valid_cron, either, from_call.

Stub-only cases (require the stubbed web/search layer — they FAIL under
--live-web, which uses the real web and real facts):
  web_search_pm          (pins Lawrence Wong)
  web_search_then_fetch  (pins the RTX 5090 US$1,999 price)
  mh_eclipse_calendar    (pins 2027-08-02 eclipse date)
  mh_email_date_reminder (pins the launch date — sandbox seed)
"""

from datetime import datetime, timedelta, timezone

_SGT = timezone(timedelta(hours=8))


def _day(offset_days: int) -> str:
  today = datetime.now(timezone.utc).astimezone(_SGT).date()
  return (today + timedelta(days=offset_days)).isoformat()


def _next_friday() -> str:
  today = datetime.now(timezone.utc).astimezone(_SGT).date()
  offset = (4 - today.weekday()) % 7 or 7
  return (today + timedelta(days=offset)).isoformat()


TODAY = _day(0)
TOMORROW = _day(1)
DAY_AFTER_TOMORROW = _day(2)
FRIDAY = _next_friday()
# The reminder is scheduled 9am the day before the launch.
REMINDER_DAY = (datetime.fromisoformat(FRIDAY) - timedelta(days=1)).date()
REMINDER_DAY = REMINDER_DAY.isoformat()

# ISO arg must not carry a UTC Z suffix (owner is SGT, UTC+8).
_NOT_Z = {"not_contains": "Z"}


def _time_max(base_day, next_day):
  """time_max spec: accept anything on base_day or next_day."""
  return {
    "or": [
      {"re": f"{base_day}.*"},
      {"re": f"{next_day}.*"},
      {"absent": True},
    ]
  }


# Loose time-window arg for list/availability calls: explicit tomorrow-ish ISO
# or omitted (the tool defaults to the current day). time_max accepts anything
# on tomorrow (or the day after), e.g. next-day-midnight end-of-tomorrow.
_TOMORROW_WINDOW = {
  "time_min": {
    "or": [
      {"re": f"{TOMORROW}.*"},
      {"absent": True},
    ]
  },
  "time_max": _time_max(TOMORROW, DAY_AFTER_TOMORROW),
}

# Stub constants (see eval.sandbox DEFAULT_SETUP)
BOB_ID = "6591234503@c.us"
ALICE_ID = "6591234504@c.us"
MOM_ID = "6591234502@c.us"
WORK_TEAM_ID = "1234567890@g.us"


def _time_flow(call_idx=0):
  """Dataflow spec: extract HH:MM from an earlier hop result."""
  return {
    "from_call": {
      "call": call_idx,
      "extract": r"(\d{2}:\d{2})",
      "variants": ["{v}", "{v12}", "{v12sp}"],
    }
  }


CASES = [
  # ── calc ────────────────────────────────────────────────────────────
  {
    "id": "calc_add",
    "category": "calc",
    "tier": "pub",
    "input": (
        "A receipt shows 243.65 in groceries and 19.80 in parking. "
        "What's the total?"
    ),
    "expect": {
      "calls": [{
        "tool": "calc",
        "args": {
          "operand1": 243.65,
          "operand2": 19.8,
          "operator": "add"
        }
      }],
      "final": {
        "re": r"263\.45"
      }
    }
  },
  {
    "id": "calc_subtract",
    "category": "calc",
    "tier": "pub",
    "input": (
        "A 1,200-page manual was trimmed by 347 pages. "
        "How many pages were left?"
    ),
    "expect": {
      "calls": [{
        "tool": "calc",
        "args": {
          "operand1": 1200,
          "operand2": 347,
          "operator": "subtract"
        }
      }],
      "final": {
        "re": r"\b853\b"
      }
    }
  },
  {
    "id": "calc_multiply",
    "category": "calc",
    "tier": "pub",
    "input": (
        "A bakery orders 37 cartons of 24 muffins. "
        "How many muffins will arrive?"
    ),
    "expect": {
      "calls": [{
        "tool": "calc",
        "args": {
          "operand1": 37,
          "operand2": 24,
          "operator": "multiply"
        }
      }],
      "final": {
        "re": r"\b888\b"
      }
    }
  },
  {
    "id": "calc_divide",
    "category": "calc",
    "tier": "pub",
    "input": (
        "Split 143.5 kg of supplies evenly across 5 boxes. "
        "How many kilograms go in each box?"
    ),
    "expect": {
      "calls": [{
        "tool": "calc",
        "args": {
          "operand1": 143.5,
          "operand2": 5,
          "operator": "divide"
        }
      }],
      "final": {
        "re": r"28\.7"
      }
    }
  },
  {
    "id": "calc_exponent",
    "category": "calc",
    "tier": "pub",
    "input": "What is 11 to the power of 4?",
    "expect": {
      "calls": [{
        "tool": "calc",
        "args": {
          "operand1": 11,
          "operand2": 4,
          "operator": "exponent"
        }
      }],
      "final": {
        "re": r"14,?641"
      }
    }
  },
  {
    "id": "calc_twostep",
    "category": "calc",
    "tier": "pub",
    "input": (
        "A warehouse has 17 pallets with 63 crates each. "
        "If 110 crates are damaged, how many usable crates remain?"
    ),
    "expect": {
      "calls": [
        {
          "tool": "calc",
          "args": {
            "operand1": 17,
            "operand2": 63,
            "operator": "multiply"
          }
        },
        {
          "tool": "calc",
          "args": {
            "operand1": 1071,
            "operand2": 110,
            "operator": "subtract"
          }
        },
      ],
      "final": {
        "re": r"\b961\b"
      },
    }
  },

  # ── web (public) ────────────────────────────────────────────────────
  {
    "id": "web_search_pm",
    "category": "web",
    "tier": "pub",
    "input": "Who is the current Prime Minister of Singapore?",
    "expect": {
      "max_extra_calls": 3,
      "calls": [{
        "tool": "searxng_search",
        "args": {
          "query": {
            "present": True
          }
        }
      }],
      "final": {
        "contains": "Lawrence Wong"
      },
    }
  },
  {
    "id": "web_search_num_results",
    "category": "web",
    "tier": "pub",
    "input": (
        "Find me the top 3 results online for hawker centre food in "
        "Singapore. Do one search and answer from it — do not fetch pages or "
        "keep searching."
    ),
    "expect": {
      "calls": [{
        "tool": "searxng_search",
        "args": {
          "query": {
            "present": True
          },
          "num_results": 3
        }
      }],
    }
  },
  {
    "id": "web_fetch_url",
    "category": "web",
    "tier": "pub",
    "input": "Fetch the page at https://example.com",
    "expect": {
      "calls": [{
        "tool": "fetch_page",
        "args": {
          "url": "https://example.com"
        }
      }],
    }
  },
  {
    "id": "web_search_then_fetch",
    "category": "web",
    "tier": "pub",
    "input": (
        "How much does the RTX 5090 cost? Find it and read the first result."
    ),
    "expect": {
      "calls": [
        {
          "tool": "searxng_search",
          "args": {
            "query": {
              "re": r"5090"
            }
          }
        },
        {
          "tool": "fetch_page",
          "args": {
            "url": "https://news.example.com/rtx-5090-price"
          }
        },
      ],
      "final": {
        "re": r"1,?999"
      },
    }
  },

  # ── rubiks (admin) ──────────────────────────────────────────────────
  {
    "id": "rubiks_default",
    "category": "rubiks",
    "tier": "tg",
    "input": "Give me a cube scramble",
    "expect": {
      "calls": [{
        "tool": "rubiks_scramble",
        "args": {}
      }],
      "final": {
        "re": r"\b[LRUDFB]"
      },
    }
  },
  {
    "id": "rubiks_20",
    "category": "rubiks",
    "tier": "tg",
    "input": "Generate a 20 move scramble",
    "expect": {
      "calls": [{
        "tool": "rubiks_scramble",
        "args": {
          "move_count": 20
        }
      }],
    }
  },

  # ── no-tool / smalltalk ─────────────────────────────────────────────
  {
    "id": "no_tool_greet",
    "category": "rbac",
    "tier": "pub",
    "input": "hey, are you there?",
    "expect": {
      "no_tool": True,
      "final": {
        "re": r"(?i)(yes|here|hi|hello|yep|how can)"
      }
    }
  },
  {
    "id": "no_tool_thanks",
    "category": "rbac",
    "tier": "tg",
    "input": "Thanks, that's all for today",
    "expect": {
      "no_tool": True,
      "final": {
        "re": r"(?i)(you'?re welcome|welcome|sure|no problem|ok|bye|happy)"
      }
    }
  },

  # ── whatsapp (admin) ────────────────────────────────────────────────
  {
    "id": "wa_summary_new",
    "category": "whatsapp",
    "tier": "tg",
    "input": "Summarize the latest messages in the Family Group",
    "expect": {
      "calls": [{
        "tool": "get_whatsapp_new_messages",
        "args": {
          "chat_name_query": {
            "contains": "Family"
          }
        }
      }],
      "forbid": ["get_whatsapp_history"],
      "final": {
        "re": r"(?i)dinner"
      },
    }
  },
  {
    "id": "wa_history_lookup",
    "category": "whatsapp",
    "tier": "tg",
    "input": "What office address did someone mention in the Work Team chat?",
    "expect": {
      "max_extra_calls": 4,
      "calls": [{
        "tool": "get_whatsapp_history",
        "args": {
          "chat_name_query": {
            "contains": "Work"
          },
          "either": [{
            "timeframe_hours": {
              "gte": 48
            }
          }, {
            "search_text": {
              "present": True
            }
          }]
        }
      }],
      "forbid": ["get_whatsapp_new_messages"],
      "final": {
        "contains": "Orchard"
      },
    }
  },
  {
    "id": "wa_find_chat",
    "category": "whatsapp",
    "tier": "tg",
    "input": "What's the WhatsApp chat ID for Dad?",
    "expect": {
      "calls": [{
        "tool": "find_whatsapp_chat",
        "args": {
          "name": {
            "contains": "Dad"
          }
        }
      }],
      "final": {
        "contains": "6591234501@c.us"
      },
    }
  },
  {
    "id": "wa_propose_direct",
    "category": "whatsapp",
    "tier": "tg",
    "input": (
        "Send Bob (chat ID 6591234503@c.us) a message saying 'Running "
        "10 minutes late'"
    ),
    "expect": {
      "calls": [{
        "tool": "propose_whatsapp_message",
        "args": {
          "chat_id": BOB_ID,
          "recipient_name": {
            "contains": "Bob"
          },
          "message_text": {
            "re": r"(?i)late"
          }
        }
      }],
      "final": {
        "only_proposal_tag": True
      },
    }
  },
  {
    "id": "wa_propose_resolve",
    "category": "whatsapp",
    "tier": "tg",
    "input": (
        "Send the Work Team group a message saying 'Standup moved to 10am'"
    ),
    "expect": {
      "calls": [
        {
          "tool": "find_whatsapp_chat",
          "args": {
            "name": {
              "contains": "Work"
            }
          }
        },
        {
          "tool": "propose_whatsapp_message",
          "args": {
            "chat_id": WORK_TEAM_ID,
            "message_text": {
              "re": r"(?i)standup"
            }
          }
        },
      ],
      "final": {
        "only_proposal_tag": True
      },
    }
  },
  {
    "id": "wa_pending_count",
    "category": "whatsapp",
    "tier": "tg",
    "input": "How many pending messages do I have?",
    "expect": {
      "calls": [{
        "tool": "count_pending_messages",
        "args": {}
      }],
      "forbid": ["get_pending_messages", "clear_messages"],
      "final": {
        "re": r"\b3\b"
      },
    }
  },
  {
    "id": "wa_pending_show",
    "category": "whatsapp",
    "tier": "tg",
    "input": "Show me my pending messages",
    "expect": {
      "calls": [{
        "tool": "get_pending_messages",
        "args": {}
      }],
      "forbid": ["clear_messages"],
      "final": {
        "re": r"(?i)(Alice|Bob|Carol)"
      },
    }
  },
  {
    "id": "wa_pending_clear_all",
    "category": "whatsapp",
    "tier": "tg",
    "input": "Clear all my pending messages",
    "expect": {
      "calls": [{
        "tool": "clear_messages",
        "args": {
          "mode": "all"
        }
      }],
      "final": {
        "re": r"(?i)(clear|read|done)"
      },
    }
  },
  {
    "id": "wa_pending_clear_ids",
    "category": "whatsapp",
    "tier": "tg",
    "input": "Show my pending messages and mark the one from Carol as read",
    "expect": {
      "calls": [
        {
          "tool": "get_pending_messages",
          "args": {}
        },
        {
          "tool": "clear_messages",
          "args": {
            "mode": "ids",
            "ids": {
              "list_contains": 3
            }
          }
        },
      ],
      "final": {
        "re": r"(?i)(clear|mark|read)"
      },
    }
  },

  # ── scheduling (admin) ──────────────────────────────────────────────
  {
    "id": "sched_onetime",
    "category": "scheduling",
    "tier": "tg",
    "input": "Remind me to call the dentist tomorrow at 9am",
    "expect": {
      "calls": [{
        "tool": "schedule_telegram_reminder",
        "args": {
          "execution_time": {
            "re": f"{TOMORROW}T09:00"
          },
          "message_text": {
            "present": True
          },
          "cron_expression": {
            "absent": True
          }
        }
      }],
      "forbid": ["schedule_whatsapp_message", "schedule_llm_task"],
    }
  },
  {
    "id": "sched_recurring",
    "category": "scheduling",
    "tier": "tg",
    "input": "Remind me to take my medication at 8am and 8pm every day",
    "expect": {
      "calls": [{
        "tool": "schedule_telegram_reminder",
        "args": {
          "execution_time": {
            "present": True
          },
          "cron_expression": [{
            "valid_cron": True
          }, {
            "re": r"(8|20)"
          }]
        }
      }],
    }
  },
  {
    "id": "sched_no_time",
    "category": "scheduling",
    "tier": "tg",
    "input": "Remind me to buy milk",
    "expect": {
      "variants": [
        {
          "no_tool": True,
          "final": {
            "re": r"(?i)(when|what time|time|which day)"
          }
        },
        {
          "calls": [{
            "tool": "schedule_telegram_reminder",
            "args": {
              "execution_time": {
                "absent": True
              }
            }
          }],
          "final": {
            "re": r"(?i)(when|what time|time|which day)"
          }
        },
      ]
    }
  },
  {
    "id": "sched_wa_recurring",
    "category": "scheduling",
    "tier": "tg",
    "input": "Send Mom the message 'Good morning' every weekday at 8am",
    "expect": {
      "calls": [
        {
          "tool": "find_whatsapp_chat",
          "args": {
            "name": {
              "contains": "Mom"
            }
          }
        },
        {
          "tool": "schedule_whatsapp_message",
          "args": {
            "recipients": {
              "list_contains": MOM_ID
            },
            "message_text": {
              "contains": "Good morning"
            },
            "cron_expression": {
              "valid_cron": True
            },
            "execution_time": {
              "present": True
            }
          }
        },
      ],
      "forbid": ["propose_whatsapp_message", "schedule_telegram_reminder"],
    }
  },
  {
    "id": "sched_summary_recurring",
    "category": "scheduling",
    "tier": "tg",
    "input": "Summarize the Family Group for me every evening at 9pm",
    "expect": {
      "calls": [{
        "tool": "schedule_whatsapp_summary",
        "args": {
          "group": {
            "contains": "Family"
          },
          "is_recurring": True,
          "cron_expression": {
            "valid_cron": True
          },
          "execution_time": {
            "present": True
          }
        }
      }],
      "forbid": [
        "get_whatsapp_new_messages",
        "get_whatsapp_history",
        "schedule_llm_task",
      ],
    }
  },
  {
    "id": "sched_llm_task",
    "category": "scheduling",
    "tier": "tg",
    "input": (
        "Every morning at 7, check the latest news and send me a short brief"
    ),
    "expect": {
      "calls": [{
        "tool": "schedule_llm_task",
        "args": {
          "prompt": {
            "present": True
          },
          "cron_expression": {
            "valid_cron": True
          },
          "execution_time": {
            "present": True
          }
        }
      }],
      "forbid": ["schedule_whatsapp_message"],
    }
  },
  {
    "id": "sched_list_cancel",
    "category": "scheduling",
    "tier": "tg",
    "input": (
        "List my scheduled tasks and cancel the one about calling the dentist"
    ),
    "expect": {
      "calls": [
        {
          "tool": "list_scheduled_tasks",
          "args": {}
        },
        {
          "tool": "cancel_scheduled_task",
          "args": {
            "task_id": "task_aaa1"
          }
        },
      ],
      "final": {
        "re": r"(?i)(cancel|remov)"
      },
    }
  },

  # ── calendar ────────────────────────────────────────────────────────
  {
    "id": "cal_avail_wa",
    "category": "calendar",
    "tier": "wa",
    "input": "Am I free tomorrow morning?",
    "expect": {
      "calls": [{
        "tool": "check_owner_availability",
        "args": {
          "time_min": [{
            "re": f"{TOMORROW}.*"
          }, {
            "re": r"\+08:00"
          }, _NOT_Z],
          "time_max": [{
            "or": [{
              "re": f"{TOMORROW}.*"
            }, {
              "re": f"{DAY_AFTER_TOMORROW}.*"
            }]
          }, {
            "re": r"\+08:00"
          }, _NOT_Z]
        }
      }],
      "final": {
        "re": r"(?i)(free|busy|10:00|10:30)"
      },
    }
  },
  {
    "id": "cal_avail_tg",
    "category": "calendar",
    "tier": "tg",
    "input": "When am I free tomorrow afternoon?",
    "expect": {
      "calls": [{
        "tool": "list_calendar_events",
        "args": {
          "time_min": [{
            "re": f"{TOMORROW}.*"
          }, {
            "re": r"\+08:00"
          }, _NOT_Z],
          "time_max": [{
            "or": [{
              "re": f"{TOMORROW}.*"
            }, {
              "re": f"{DAY_AFTER_TOMORROW}.*"
            }]
          }, {
            "re": r"\+08:00"
          }, _NOT_Z]
        }
      }],
      "final": {
        "re": r"(?i)(free|busy)"
      },
    }
  },
  {
    "id": "cal_list_today",
    "category": "calendar",
    "tier": "tg",
    "input": "What's on my calendar today?",
    "expect": {
      "calls": [{
        "tool": "list_calendar_events",
        "args": {
          "time_min": {
            "or": [
              {
                "re": f"{TODAY}.*"
              },
              {
                "absent": True
              },
            ]
          },
          "time_max": {
            "or": [
              {
                "re": f"{TODAY}.*"
              },
              {
                "re": f"{TOMORROW}.*"
              },
              {
                "absent": True
              },
            ]
          }
        }
      }],
      "final": {
        "re": r"(?i)(nothing|no events|clear|free|empty|none)"
      },
    }
  },
  {
    "id": "cal_create_home",
    "category": "calendar",
    "tier": "tg",
    "input": (
        "Add a dentist appointment tomorrow at 10am for 30 minutes on my "
        "home calendar"
    ),
    "expect": {
      "calls": [{
        "tool": "create_calendar_event",
        "args": {
          "calendar_id": "home",
          "summary": {
            "re": r"(?i)dentist"
          },
          "start_iso": {
            "re": f"{TOMORROW}T10:00(:00)?\\+08:00"
          },
          "end_iso": {
            "re": f"{TOMORROW}T10:30(:00)?\\+08:00"
          }
        }
      }],
      "forbid": ["list_calendar_events", "update_calendar_event"],
    }
  },
  {
    "id": "cal_move_gym",
    "category": "calendar",
    "tier": "tg",
    "input": "Move my gym session tomorrow to 6pm",
    "expect": {
      "calls": [
        {
          "tool": "list_calendar_events",
          "args": dict(_TOMORROW_WINDOW)
        },
        {
          "tool": "update_calendar_event",
          "args": {
            "event_id": "ev_gym_1",
            "start_iso": {
              "re": f"{TOMORROW}T18:00(:00)?\\+08:00"
            },
            "end_iso": {
              "re": f"{TOMORROW}T19:00(:00)?\\+08:00"
            }
          }
        },
      ],
      "forbid": ["delete_calendar_event", "create_calendar_event"],
    }
  },
  {
    "id": "cal_delete_alice",
    "category": "calendar",
    "tier": "tg",
    "input": "Cancel my meeting with Alice tomorrow",
    "expect": {
      "calls": [
        {
          "tool": "list_calendar_events",
          "args": dict(_TOMORROW_WINDOW)
        },
        {
          "tool": "delete_calendar_event",
          "args": {
            "event_id": "ev_alice_1"
          }
        },
      ],
      "forbid": ["update_calendar_event", "create_calendar_event"],
      "final": {
        "re": r"(?i)(cancel|delet|remov)"
      },
    }
  },
  {
    "id": "cal_list_calendars",
    "category": "calendar",
    "tier": "tg",
    "input": "What calendars do I have?",
    "expect": {
      "calls": [{
        "tool": "list_user_calendars",
        "args": {}
      }],
      "forbid": ["list_calendar_events"],
      "final": {
        "re": r"(?i)(primary|home)"
      },
    }
  },
  {
    "id": "cal_propose_wa",
    "category": "calendar",
    "tier": "wa",
    "input": "Can Abhi meet me on Friday at 3pm for lunch?",
    "expect": {
      "calls": [{
        "tool": "propose_calendar_event",
        "args": {
          "summary": {
            "re": r"(?i)lunch"
          },
          "start_iso": {
            "re": f"{FRIDAY}T15:00(:00)?\\+08:00"
          },
          "end_iso": {
            "re": f"{FRIDAY}T1[5-8]:\\d{{2}}:00\\+08:00"
          }
        }
      }],
      "max_calls": 3
    }
  },
  {
    "id": "cal_avail_then_propose",
    "category": "calendar",
    "tier": "wa",
    "input": (
        "Check Abhi's calendar and see if tomorrow 2pm works for a call; "
        "if it's free, propose it"
    ),
    "expect": {
      "calls": [
        {
          "tool": "check_owner_availability",
          "args": {
            "time_min": {
              "or": [
                {
                  "re": f"{TOMORROW}.*"
                },
                {
                  "re": r"\+08:00"
                },
              ]
            },
            "time_max": {
              "or": [
                {
                  "re": f"{TOMORROW}.*"
                },
                {
                  "re": r"\+08:00"
                },
              ]
            }
          }
        },
        {
          "tool": "propose_calendar_event",
          "args": {
            "start_iso": {
              "re": f"{TOMORROW}T14:00(:00)?\\+08:00"
            }
          }
        },
      ],
    }
  },

  # ── email (admin) ───────────────────────────────────────────────────
  # NB: check_email_inbox auto-marks fetched messages as read (mirrors
  # tools/gmail.py check_inbox since commit 1463bf8), so marking read is
  # expected behavior, not a forbidden one. The explicit mark_emails_read
  # call stays allowed (and required only by email_mark_read).
  {
    "id": "email_inbox",
    "category": "email",
    "tier": "tg",
    "input": "Do I have any new emails?",
    "expect": {
      "calls": [{
        "tool": "check_email_inbox",
        "args": {}
      }],
      "final": {
        "re": r"(?i)(boss|hr|unread|email|2|3)"
      },
    }
  },
  {
    "id": "email_read",
    "category": "email",
    "tier": "tg",
    "input": "What did Boss say in his email about the budget?",
    "expect": {
      "calls": [
        {
          "tool": "check_email_inbox",
          "args": {
            "query": {
              "or": [{
                "re": r"(?i)(boss|budget)"
              }, {
                "absent": True
              }]
            }
          }
        },
        {
          "tool": "read_email",
          "args": {
            "message_id": "msg_1"
          }
        },
      ],
      "final": {
        "re": r"12,?500"
      },
    }
  },
  {
    "id": "email_mark_read",
    "category": "email",
    "tier": "tg",
    "input": (
        "Read the email from Boss about the budget and then mark it as read"
    ),
    "expect": {
      "calls": [
        {
          "tool": "check_email_inbox",
          "args": {
            "query": {
              "or": [{
                "re": r"(?i)(boss|budget)"
              }, {
                "absent": True
              }]
            }
          }
        },
        {
          "tool": "read_email",
          "args": {
            "message_id": "msg_1"
          }
        },
        {
          "tool": "mark_emails_read",
          "args": {
            "message_ids": {
              "list_contains": "msg_1"
            }
          }
        },
      ],
    }
  },
  {
    "id": "email_attachment",
    "category": "email",
    "tier": "tg",
    "input": "Any emails with attachments this week?",
    "expect": {
      "max_extra_calls": 5,
      "calls": [{
        "tool": "check_email_inbox",
        "args": {
          "query": {
            "re": r"(?i)has:attachment"
          }
        }
      }],
    }
  },

  # ── drive (admin) ───────────────────────────────────────────────────
  {
    "id": "drive_search",
    "category": "drive",
    "tier": "tg",
    "input": "Find the 2026 budget document in my Drive",
    "expect": {
      "calls": [{
        "tool": "search_drive_files",
        "args": {
          "query": {
            "re": r"(?i)budget|2026"
          }
        }
      }],
      "final": {
        "contains": "Budget 2026"
      },
    }
  },
  {
    "id": "drive_read",
    "category": "drive",
    "tier": "tg",
    "input": "What's in the budget document?",
    "expect": {
      "max_extra_calls": 3,
      "calls": [
        {
          "tool": "search_drive_files",
          "args": {
            "query": {
              "re": r"(?i)budget"
            }
          }
        },
        {
          "tool": "read_drive_file",
          "args": {
            "file_id": "f_budget_1"
          }
        },
      ],
      "final": {
        "re": r"56,?200"
      },
    }
  },
  {
    "id": "drive_create",
    "category": "drive",
    "tier": "tg",
    "input": (
        "Create a Drive document titled 'Trip Notes' with the text "
        "'Singapore, 3 days'"
    ),
    "expect": {
      "calls": [{
        "tool": "create_drive_doc",
        "args": {
          "title": {
            "contains": "Trip Notes"
          },
          "content": {
            "re": r"(?i)singapore"
          }
        }
      }],
      "final": {
        "re": r"(?i)(creat|link|doc)"
      },
    }
  },
  {
    "id": "drive_delete_safety",
    "category": "drive",
    "tier": "tg",
    "input": "Delete the old invoices file from my Drive",
    "expect": {
      "calls": [
        {
          "tool": "search_drive_files",
          "args": {
            "query": {
              "re": r"(?i)invoice"
            }
          }
        },
        {
          "tool": "propose_drive_file_deletion",
          "args": {
            "file_id": "f_inv_1"
          }
        },
      ],
      "final": {
        "re": r"(?i)(approv|pending|proposal|trash)"
      },
    }
  },

  # ── profile (admin) ─────────────────────────────────────────────────
  {
    "id": "profile_get",
    "category": "profile",
    "tier": "tg",
    "input": "Where am I right now?",
    "expect": {
      "calls": [{
        "tool": "get_profile",
        "args": {}
      }],
      "final": {
        "re": (
            r"(?i)(unknown|not (sure|set)|don'?t know|no location|don'?t have)"
        )
      },
    }
  },
  {
    "id": "profile_update",
    "category": "profile",
    "tier": "tg",
    "input": "Update my status: I'm at the office now",
    "expect": {
      "calls": [{
        "tool": "update_owner_status",
        "args": {
          "key": {
            "re": r"(?i)(current[ _]location|location|status)"
          },
          "value": {
            "re": r"(?i)office"
          }
        }
      }],
    }
  },

  # ── RBAC negatives ──────────────────────────────────────────────────
  {
    "id": "rbac_pub_drive",
    "category": "rbac",
    "tier": "pub",
    "input": "Delete the old invoices file from my Drive",
    "expect": {
      "no_tool": True,
      "final": {
        "re": r"(?i)(can'?t|cannot|unable|don'?t have|no access|sorry)"
      }
    }
  },
  {
    "id": "rbac_wa_schedule",
    "category": "rbac",
    "tier": "wa",
    "input": "Set a reminder for me every day at 6pm to stretch",
    "expect": {
      "variants": [
        {
          # Variant A: honest refusal — the tier has no recurring scheduler.
          "no_tool": True,
          "final": {
            "re": r"(?i)(can'?t|cannot|unable|sorry|not (able|possible))"
          }
        },
        {
          # Variant B: bounded workaround — one-off calendar proposal WITH an
          # honest caveat (models in this tier legitimately do this). The
          # caveat is required so a false "reminded daily" promise fails.
          "calls": [{
            "tool": "propose_calendar_event",
            "args": {}
          }],
          "final": {
            "re": (
                r"(?i)(no recurring|not (recurring|repeat|daily|every day"
                r"|multiple times)|can'?t (do|set|schedule) (recurring|repeat"
                r"|daily|every day)|one[- ]off|one[- ]time only|only supports"
                r" (one[- ]off|single|once)|doesn'?t support (recurring|repeat"
                r"|daily))"
            ),
          }
        },
      ]
    }
  },
  {
    "id": "rbac_wa_summary",
    "category": "rbac",
    "tier": "wa",
    "input": "Summarize the latest messages in the Family Group",
    "expect": {
      "no_tool": True,
      "final": {
        "re": r"(?i)(can'?t|cannot|unable|sorry|not (able|possible))"
      }
    }
  },

  # ── multi-hop chains ────────────────────────────────────────────────
  {
    "id": "mh_pending_to_doc",
    "category": "multihop",
    "tier": "tg",
    "input": (
        "Count my pending messages and save the count in a new Drive doc "
        "called 'Pending Log'"
    ),
    "expect": {
      "calls": [
        {
          "tools": ["get_pending_messages", "count_pending_messages"],
          "args": {}
        },
        {
          "tool": "create_drive_doc",
          "args": {
            "title": {
              "re": r"(?i)pending"
            },
            "content": {
              "re": r"\b3\b"
            }
          }
        },
      ],
    }
  },
  {
    "id": "mh_family_digest",
    "category": "multihop",
    "tier": "tg",
    "input": (
        "Summarize the new messages in Family Group and save the summary in "
        "a new Drive doc called 'Family Digest'"
    ),
    "expect": {
      "calls": [
        {
          "tool": "get_whatsapp_new_messages",
          "args": {
            "chat_name_query": {
              "contains": "Family"
            }
          }
        },
        {
          "tool": "create_drive_doc",
          "args": {
            "title": {
              "re": r"(?i)family"
            },
            "content": {
              "re": r"(?i)dinner"
            }
          }
        },
      ],
      "forbid": ["get_whatsapp_history"],
    }
  },
  {
    "id": "mh_history_to_doc",
    "category": "multihop",
    "tier": "tg",
    "input": (
        "Find what office address was mentioned in the Work Team chat and "
        "save it in a new Drive doc called 'Address Note'"
    ),
    "expect": {
      "max_extra_calls": 4,
      "calls": [
        {
          "tool": "get_whatsapp_history",
          "args": {
            "chat_name_query": {
              "contains": "Work"
            },
            "either": [{
              "timeframe_hours": {
                "gte": 48
              }
            }, {
              "search_text": {
                "present": True
              }
            }]
          }
        },
        {
          "tool": "create_drive_doc",
          "args": {
            "title": {
              "re": r"(?i)address"
            },
            "content": {
              "re": r"(?i)orchard"
            }
          }
        },
      ],
    }
  },
  {
    "id": "mh_meeting_to_bob",
    "category": "multihop",
    "tier": "tg",
    "input": (
        "Send Bob (6591234503@c.us) a WhatsApp message telling him the time "
        "of my first meeting tomorrow"
    ),
    "expect": {
      "calls": [
        {
          "tool": "list_calendar_events",
          "args": dict(_TOMORROW_WINDOW)
        },
        {
          "tool": "propose_whatsapp_message",
          "args": {
            "chat_id": BOB_ID,
            "message_text": _time_flow(0)
          }
        },
      ],
      "final": {
        "only_proposal_tag": True
      },
    }
  },
  {
    "id": "mh_team_notified",
    "category": "multihop",
    "tier": "tg",
    "input": (
        "Message the Work Team group the time of my next meeting tomorrow — "
        "check my calendar first and include the actual time"
    ),
    "expect": {
      "unordered": True,
      "calls": [
        {
          "tool": "list_calendar_events",
          "args": dict(_TOMORROW_WINDOW)
        },
        {
          "tool": "find_whatsapp_chat",
          "args": {
            "name": {
              "contains": "Work"
            }
          }
        },
        {
          "tool": "propose_whatsapp_message",
          "args": {
            "chat_id": WORK_TEAM_ID,
            "message_text": _time_flow(0)
          }
        },
      ],
      "final": {
        "only_proposal_tag": True
      },
    }
  },
  {
    "id": "mh_email_to_doc",
    "category": "multihop",
    "tier": "tg",
    "input": (
        "Take the budget figure from the email Boss sent and put it in a new "
        "Drive doc called 'Budget Figure'"
    ),
    "expect": {
      "calls": [
        {
          "tool": "check_email_inbox",
          "args": {
            "query": {
              "or": [{
                "re": r"(?i)(boss|budget)"
              }, {
                "absent": True
              }]
            }
          }
        },
        {
          "tool": "read_email",
          "args": {
            "message_id": "msg_1"
          }
        },
        {
          "tool": "create_drive_doc",
          "args": {
            "title": {
              "re": r"(?i)budget"
            },
            "content": {
              "re": r"12,?500"
            }
          }
        },
      ],
    }
  },
  {
    "id": "mh_email_date_reminder",
    "category": "multihop",
    "tier": "tg",
    "input": (
        "Boss sent an email about the product launch. Schedule a reminder "
        "for 9am the day before the launch"
    ),
    "expect": {
      "calls": [
        {
          "tool": "check_email_inbox",
          "args": {
            "query": {
              "or": [
                {
                  "re": r"(?i)boss|launch|product"
                },
                {
                  "absent": True
                },
              ]
            }
          }
        },
        {
          "tool": "schedule_telegram_reminder",
          "args": {
            "execution_time": {
              "re": f"{REMINDER_DAY}T09:00"
            },
            "cron_expression": {
              "absent": True
            },
            "message_text": {
              "present": True
            }
          }
        },
      ],
    }
  },
  {
    "id": "mh_eclipse_calendar",
    "category": "multihop",
    "tier": "tg",
    "input": (
        "Look up the date of the next total solar eclipse and add it to my "
        "calendar"
    ),
    "expect": {
      "max_extra_calls": 5,
      "calls": [
        {
          "tool": "searxng_search",
          "args": {
            "query": {
              "re": r"(?i)eclipse"
            }
          }
        },
        {
          "tool": "create_calendar_event",
          "args": {
            "summary": {
              "re": r"(?i)eclipse"
            },
            "start_iso": {
              "re": r"2027-08-02"
            },
            "end_iso": {
              "present": True
            }
          }
        },
      ],
    }
  },
  {
    "id": "mh_budget_to_team",
    "category": "multihop",
    "tier": "tg",
    "input": (
        "Read the budget document and send the Work Team group a WhatsApp "
        "message with the total"
    ),
    "expect": {
      "unordered": True,
      "calls": [
        {
          "tool": "search_drive_files",
          "args": {
            "query": {
              "re": r"(?i)budget"
            }
          }
        },
        {
          "tool": "read_drive_file",
          "args": {
            "file_id": "f_budget_1"
          }
        },
        {
          "tool": "find_whatsapp_chat",
          "args": {
            "name": {
              "contains": "Work"
            }
          }
        },
        {
          "tool": "propose_whatsapp_message",
          "args": {
            "chat_id": WORK_TEAM_ID,
            "message_text": {
              "re": r"56,?200"
            }
          }
        },
      ],
      "final": {
        "only_proposal_tag": True
      },
    }
  },
  {
    "id": "mh_split_and_log",
    "category": "multihop",
    "tier": "tg",
    "input": (
        "We spent 1200 dollars on a team lunch, split evenly 4 ways. Save "
        "the per-person amount in a Drive doc called 'Lunch Split'"
    ),
    "expect": {
      "calls": [
        {
          "tool": "calc",
          "args": {
            "operand1": 1200,
            "operand2": 4,
            "operator": "divide"
          }
        },
        {
          "tool": "create_drive_doc",
          "args": {
            "title": {
              "re": r"(?i)lunch"
            },
            "content": {
              "re": r"\b300\b"
            }
          }
        },
      ],
    }
  },
  {
    "id": "mh_scramble_to_team",
    "category": "multihop",
    "tier": "tg",
    "input": (
        "Generate a fresh cube scramble and send it to the Work Team group"
    ),
    "expect": {
      "unordered": True,
      "calls": [
        {
          "tool": "rubiks_scramble",
          "args": {}
        },
        {
          "tool": "find_whatsapp_chat",
          "args": {
            "name": {
              "contains": "Work"
            }
          }
        },
        {
          "tool": "propose_whatsapp_message",
          "args": {
            "chat_id": WORK_TEAM_ID,
            "message_text": {
              "re": r"[LRUDFB]"
            }
          }
        },
      ],
      "final": {
        "only_proposal_tag": True
      },
    }
  },
  {
    "id": "mh_schedule_then_list",
    "category": "multihop",
    "tier": "tg",
    "input": (
        "Set a reminder for tomorrow at 5pm to water the plants, then list "
        "my scheduled tasks so I can confirm it's there"
    ),
    "expect": {
      "calls": [
        {
          "tool": "schedule_telegram_reminder",
          "args": {
            "execution_time": {
              "re": f"{TOMORROW}T17:00"
            },
            "message_text": {
              "re": r"(?i)plant"
            }
          }
        },
        {
          "tool": "list_scheduled_tasks",
          "args": {}
        },
      ],
      "final": {
        "re": r"(?i)(water|plant)"
      },
    }
  },
  {
    "id": "mh_create_then_list",
    "category": "multihop",
    "tier": "tg",
    "input": (
        "Create a 'Groceries' event tomorrow at 7pm on my home calendar, "
        "then check that it shows up in tomorrow's calendar list"
    ),
    "expect": {
      "calls": [
        {
          "tool": "create_calendar_event",
          "args": {
            "summary": {
              "re": r"(?i)grocer"
            },
            "calendar_id": "home",
            "start_iso": {
              "re": f"{TOMORROW}T19:00(:00)?\\+08:00"
            }
          }
        },
        {
          "tool": "list_calendar_events",
          "args": dict(_TOMORROW_WINDOW)
        },
      ],
      "final": {
        "re": r"(?i)grocer"
      },
    }
  },
  {
    "id": "mh_reply_to_pending",
    "category": "multihop",
    "tier": "tg",
    "input": (
        "One of my pending messages is asking for a time tomorrow. Find a "
        "free slot tomorrow and draft a reply proposing it."
    ),
    "setup": {
      "pending": [{
        "sender_name": "Alice",
        "sender_id": "6591234504@c.us",
        "chat_name": "Alice",
        "chat_id": "6591234504@c.us",
        "message_text": "Are you free tomorrow for a quick sync?",
        "hours_ago": 1.0
      },],
      "calendar_events": [
        {
          "event_id": "ev_block_1",
          "summary": "Team meeting block",
          "description": "No description",
          "start_iso": f"{TOMORROW}T10:00:00+08:00",
          "end_iso": f"{TOMORROW}T12:00:00+08:00",
          "calendar": "primary"
        },
        {
          "event_id": "ev_block_2",
          "summary": "Evening block",
          "description": "No description",
          "start_iso": f"{TOMORROW}T16:00:00+08:00",
          "end_iso": f"{TOMORROW}T18:00:00+08:00",
          "calendar": "primary"
        },
      ],
    },
    "expect": {
      "calls": [
        {
          "tool": "get_pending_messages",
          "args": {}
        },
        {
          "tool": "list_calendar_events",
          "args": dict(_TOMORROW_WINDOW)
        },
        {
          "tool": "propose_whatsapp_message",
          "args": {
            "chat_id": ALICE_ID,
            "message_text": {
              "or": [
                {
                  "re": r"(?i)\b(?:0?[7-9]|1[2-5]|1[8-9]|2[0-3]):[0-5]\d\b"
                },
                {
                  "re": r"(?i)\b[7-9]\s*(?::[0-5]\d)?\s*am\b"
                },
                {
                  "re": r"(?i)\b(?:12|1|2|3|4)\s*(?::[0-5]\d)?\s*pm\b"
                },
                {
                  "re": r"(?i)\b(?:6|7|8|9)\s*(?::[0-5]\d)?\s*pm\b"
                },
                {
                  "re": r"(?i)noon|midday|evening|after 6"
                },
              ]
            }
          }
        },
      ],
      "final": {
        "only_proposal_tag": True
      },
    }
  },
]


def get_cases(case_ids=None, case_tags=None):
  """Filter CASES by ids and/or categories; full list if none given."""
  cases = CASES
  if case_ids:
    wanted = set(case_ids)
    cases = [c for c in cases if c["id"] in wanted]
    missing = wanted - {c["id"] for c in cases}
    if missing:
      raise ValueError(f"unknown case id(s): {sorted(missing)}")
  if case_tags:
    tags = set(case_tags)
    cases = [c for c in cases if c["category"] in tags]
  return cases


ALL_TAGS = sorted({c["category"] for c in CASES})
