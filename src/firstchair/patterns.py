"""Run patterns for `firstchair run`: review, single, cascade and critique.

- ``review``: the lead plans, a reviewer critiques, the lead answers (the default).
- ``single``: the lead answers in one stage.
- ``cascade``: a drafter answers, a read-only judge scores the draft from 1 to
  5 as strict JSON, and a score under the threshold sends the draft and the
  judge's reason to an escalation seat that repairs it.
- ``critique``: the lead drafts, up to three critics review the draft in
  parallel, and the lead revises with every critique.

Effort presets pick a pattern and fill the seats the user did not name from
the providers that are installed and pass the version check. Every stage
runs read-only through ``LiveSession``, so fallback, account rotation and
consent handling apply to each one.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from .live import PROVIDERS, LiveProvider, LiveSession, cancel_running_asks, merge_usage
from .parallel import run_bounded
from .provider import ProviderError
from .strict_json import load_json
from .workflow import PATTERN_STAGES, Step

PATTERNS = tuple(PATTERN_STAGES)
PRESETS = {"standard": "single", "high": "cascade", "max": "critique"}
MAX_CRITICS = 3
DEFAULT_ACCEPT_SCORE = 3
CRITIC_ROLES = tuple(f"critic-{number}" for number in range(1, MAX_CRITICS + 1))
ROLES = ("lead", "reviewer", "judge", "escalate", *CRITIC_ROLES)
# Seats a non-review run may hold without account rotation: a lead, three
# critics or a judge and an escalation seat, and fallbacks.
MAX_PATTERN_SEATS = 6
# Fixed default orders for seats a preset fills. They are a starting point,
# not a measurement; name the seats yourself to choose differently.
STRONG_ORDER = ("claude", "codex", "grok", "copilot", "agy")
EFFICIENT_ORDER = ("grok", "agy", "copilot", "codex", "claude")
INVALID_VERDICT = "invalid_judge_verdict"

type Spec = tuple[str, str | None]

SINGLE_PROMPT = """You are the lead engineer. Do not modify files.
Answer the task below directly and completely: the approach, the concrete
steps or changes, and how to verify the result. End with a numbered list of
next actions.

Task:
{task}
"""

DRAFT_PROMPT = """You are drafting an answer that other models will check. Do not modify files.
Write a concise, concrete answer to the task below: the approach, the
concrete steps or changes, and how to verify the result.

Task:
{task}
"""

JUDGE_PROMPT = """You are a read-only judge. Do not modify files.
Score the draft answer to the task below from 1 to 5:
5 = correct and complete, 4 = minor gaps, 3 = usable with small fixes,
2 = significant errors or missing parts, 1 = wrong or unusable.
Reply with one JSON object and nothing else, in exactly this form:
{{"score": <integer 1-5>, "reason": "<one or two sentences naming the most important problem>"}}

Task:
{task}

Draft:
{draft}
"""

JUDGE_RETRY_NOTE = """Your previous reply was not a JSON object in the required form.
Reply with the JSON object only, with no other text.

"""

REPAIR_PROMPT = """You are a senior engineer. Do not modify files.
A judge scored the draft answer below {score} out of 5. Fix the problem the
judge named and any others you find, and write the final answer to the task.
End with a numbered list of next actions.

Task:
{task}

Draft:
{draft}

Judge's reason:
{reason}
"""

CRITIC_PROMPT = """You are an independent critic reviewing another model's draft. Do not modify files.
List concrete errors, omissions and risks in the draft, most important
first. Be specific and brief. If the draft is sound, say so and name the
single most important verification step.

Task:
{task}

Draft:
{draft}
"""

REVISE_PROMPT = """You are the lead engineer. Do not modify files.
Revise your draft answer to the task below using the critiques. Accept the
valid points, reject invalid ones with a short reason, and end with a
numbered list of next actions.

Task:
{task}

Your draft:
{draft}

Critiques:
{critiques}
"""


def parse_verdict(text: str) -> dict[str, object]:
    """Read a judge reply: exactly {"score": 1-5, "reason": "..."}, nothing else.

    One surrounding Markdown code fence is tolerated. Anything else, a
    duplicate key, an extra key, a score outside 1-5 or a blank reason, is
    rejected with ValueError.
    """
    body = text.strip()
    if body.startswith("```") and body.endswith("```") and body.count("```") == 2:
        body = body[3:-3]
        newline = body.find("\n")
        if newline >= 0 and body[:newline].strip() in ("", "json"):
            body = body[newline + 1:]
        body = body.strip()
    value = load_json(body)
    if not isinstance(value, dict) or set(value) != {"score", "reason"}:
        raise ValueError("judge verdict must be an object with score and reason only")
    score, reason = value["score"], value["reason"]
    if type(score) is not int or not 1 <= score <= 5:
        raise ValueError("judge score must be an integer from 1 through 5")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("judge reason must be text")
    return {"score": score, "reason": reason.strip()}


@dataclass(frozen=True)
class Seat:
    role: str
    provider: str
    profile: str | None
    why: str

    def spec(self) -> Spec:
        return self.provider, self.profile

    def as_record(self) -> dict[str, object]:
        return {"role": self.role, "provider": self.provider, "profile": self.profile, "why": self.why}


@dataclass
class Team:
    """The resolved pattern, its seats and the reason for each one."""

    pattern: str
    preset: str | None
    seats: list[Seat]
    accept_score: int | None = None
    warnings: list[str] = field(default_factory=list)

    def get(self, role: str) -> Seat | None:
        return next((seat for seat in self.seats if seat.role == role), None)

    def critics(self) -> list[Seat]:
        return [seat for seat in self.seats if seat.role in CRITIC_ROLES]

    def as_record(self) -> dict[str, object]:
        record: dict[str, object] = {
            "pattern": self.pattern,
            "preset": self.preset,
            "stages": list(PATTERN_STAGES[self.pattern]),
            "seats": [seat.as_record() for seat in self.seats],
        }
        if self.accept_score is not None:
            record["accept_score"] = self.accept_score
        if self.warnings:
            record["warnings"] = list(self.warnings)
        return record


def _order(names: Sequence[str]) -> str:
    return ", ".join(names)


def resolve_team(
    *, pattern: str | None, preset: str | None,
    lead: Spec | None, reviewer: Spec | None = None,
    judge: Spec | None = None, escalate: Spec | None = None,
    critics: Sequence[Spec] = (), accept_score: int | None = None,
    verified: Callable[[], list[str]] = list,
) -> Team:
    """Choose the pattern and every seat, and say why each seat was chosen.

    Explicit seats always win. A preset fills the rest from `verified()`,
    the providers installed with a supported version, which is only asked
    when a preset needs it.
    """
    if preset is not None and preset not in PRESETS:
        raise ValueError(f"unknown effort preset {preset}")
    if pattern is None:
        pattern = PRESETS[preset] if preset is not None else "review"
    if pattern not in PATTERN_STAGES:
        raise ValueError(f"unknown pattern {pattern}")
    if (judge is not None or escalate is not None or accept_score is not None) and pattern != "cascade":
        raise ValueError("--judge, --escalate and --accept-score apply to --pattern cascade")
    if critics and pattern != "critique":
        raise ValueError("--critic applies to --pattern critique")
    if reviewer is not None and pattern == "single":
        raise ValueError("--reviewer does not apply to --pattern single")
    if len(critics) > MAX_CRITICS:
        raise ValueError(f"at most {MAX_CRITICS} critics can review a draft")
    if accept_score is not None and (type(accept_score) is not int or not 1 <= accept_score <= 5):
        raise ValueError("--accept-score must be an integer from 1 through 5")

    pool: list[str] | None = None

    def installed() -> list[str]:
        nonlocal pool
        if pool is None:
            pool = [name for name in verified() if name in PROVIDERS]
        return pool

    label = f"preset {preset}" if preset is not None else ""

    def pick(order: Sequence[str], *, other_than: str | None = None) -> str | None:
        for name in order:
            if name in installed() and name != other_than:
                return name
        return None

    seats: list[Seat] = []
    warnings: list[str] = []
    if lead is not None:
        lead_seat = Seat("lead", lead[0], lead[1], "--provider")
    elif preset is not None:
        order = EFFICIENT_ORDER if pattern == "cascade" else STRONG_ORDER
        kind = "efficient-draft" if pattern == "cascade" else "default"
        name = pick(order)
        if name is None:
            raise ValueError("no installed provider passed the version check. Run firstchair doctor")
        lead_seat = Seat("lead", name, None, f"{label}: first verified provider in the {kind} order ({_order(order)})")
    else:
        raise ValueError("pass --provider, --demo or --effort-preset")
    seats.append(lead_seat)

    def other_vendor(role: str, purpose: str) -> Seat | None:
        name = pick(STRONG_ORDER, other_than=lead_seat.provider)
        if name is None:
            return None
        return Seat(role, name, None, f"{label}: first verified provider from another vendor, {purpose}")

    if pattern == "review":
        if reviewer is not None:
            seats.append(Seat("reviewer", reviewer[0], reviewer[1], "--reviewer"))
        else:
            chosen = other_vendor("reviewer", "for cross-vendor review") if preset else None
            seats.append(chosen or Seat("reviewer", *lead_seat.spec(), "default: the lead"))
    elif pattern == "cascade":
        if judge is not None:
            judge_seat = Seat("judge", judge[0], judge[1], "--judge")
        elif reviewer is not None:
            judge_seat = Seat("judge", reviewer[0], reviewer[1], "default: the reviewer (--reviewer)")
        else:
            chosen = other_vendor("judge", "so the drafter does not score itself") if preset else None
            judge_seat = chosen or Seat("judge", *lead_seat.spec(), "default: the lead, as no reviewer was named")
        seats.append(judge_seat)
        if escalate is not None:
            seats.append(Seat("escalate", escalate[0], escalate[1], "--escalate"))
        else:
            chosen = other_vendor("escalate", "to repair a low-scored draft") if preset else None
            seats.append(chosen or Seat("escalate", *judge_seat.spec(), "default: the judge"))
        if judge_seat.provider == lead_seat.provider:
            warnings.append(
                f"the judge ({judge_seat.provider}) is the same provider as the drafter; "
                "a judge from another vendor is more independent"
            )
        accept_score = DEFAULT_ACCEPT_SCORE if accept_score is None else accept_score
    elif pattern == "critique":
        if critics:
            chosen_critics = [Seat(role, name, profile, "--critic") for role, (name, profile) in zip(
                CRITIC_ROLES, critics,
            )]
        elif reviewer is not None:
            chosen_critics = [Seat("critic-1", reviewer[0], reviewer[1], "default: the reviewer (--reviewer)")]
        elif preset is not None:
            others = [name for name in STRONG_ORDER if name in installed() and name != lead_seat.provider]
            chosen_critics = [
                Seat(role, name, None, f"{label}: verified provider from another vendor ({_order(STRONG_ORDER)})")
                for role, name in zip(CRITIC_ROLES, others)
            ]
            if not chosen_critics:
                chosen_critics = [Seat(
                    "critic-1", *lead_seat.spec(), f"{label}: no other vendor is installed and verified",
                )]
        else:
            chosen_critics = [Seat("critic-1", *lead_seat.spec(), "default: the lead, as no critic was named")]
        for critic in chosen_critics:
            if critic.provider == lead_seat.provider:
                warnings.append(
                    f"{critic.role} ({critic.provider}) is the same provider as the drafter; "
                    "critique works best with critics from other vendors"
                )
        seats.extend(chosen_critics)
    return Team(pattern, preset, seats, accept_score if pattern == "cascade" else None, warnings)


@dataclass
class PatternSession(LiveSession):
    """A single, cascade or critique run over the same seats, fallback and rotation as review."""

    pattern: str = "single"
    roles: dict[str, LiveProvider] = field(default_factory=dict)
    accept_score: int = DEFAULT_ACCEPT_SCORE
    warnings: list[str] = field(default_factory=list)
    texts: dict[str, str] = field(default_factory=dict)
    cascade: dict[str, object] = field(default_factory=dict)

    def steps(self) -> tuple[Step, ...]:
        table: dict[str, tuple[Step, ...]] = {
            "single": (("answer", self.answer),),
            "cascade": (("draft", self.draft), ("judge", self.judge), ("escalate", self.escalate)),
            "critique": (("draft", self.draft), ("critique", self.critique), ("revise", self.revise)),
        }
        if self.pattern not in table:
            raise ValueError(f"unknown pattern {self.pattern}")
        return table[self.pattern]

    def critic_seats(self) -> list[tuple[str, LiveProvider]]:
        return [(role, self.roles[role]) for role in CRITIC_ROLES if role in self.roles]

    # -- stages ---------------------------------------------------------------

    def answer(self, task: str) -> str:
        self.task = task
        return self._ask("answer", SINGLE_PROMPT.format(task=task), self.lead)

    def draft(self, task: str) -> str:
        self.task = task
        self.texts["draft"] = self._ask("draft", DRAFT_PROMPT.format(task=task), self.lead)
        return self.texts["draft"]

    def judge(self, draft: str) -> str:
        seat = self.roles.get("judge", self.reviewer)
        prompt = JUDGE_PROMPT.format(task=self.task, draft=draft)
        text = self._ask("judge", prompt, seat, avoid=self.lead.provider)
        retried = False
        try:
            verdict = parse_verdict(text)
        except ValueError:
            # One retry with a stricter reminder. A second bad reply fails the run;
            # it is never read as an accept.
            rejected = text
            rejected_usage = self.stages["judge"]["usage"]
            retried = True
            text = self._ask("judge", JUDGE_RETRY_NOTE + prompt, seat, avoid=self.lead.provider)
            # The rejected reply was a real model call: keep its tokens in the stage.
            stage = self.stages["judge"]
            stage.update(
                rejected_text=rejected, calls=2,
                usage=merge_usage(rejected_usage, stage["usage"]),  # type: ignore[arg-type]
            )
            try:
                verdict = parse_verdict(text)
            except ValueError:
                self.stages["judge"].update(retried=True, verdict_error="invalid_json")
                self.cascade = {"accept_score": self.accept_score, "decision": "failed"}
                raise ProviderError(INVALID_VERDICT) from None
        score = verdict["score"]
        assert isinstance(score, int)
        decision = "accept" if score >= self.accept_score else "escalate"
        self.stages["judge"].update(score=score, reason=verdict["reason"], retried=retried)
        self.cascade = {
            "accept_score": self.accept_score, "score": score,
            "reason": verdict["reason"], "decision": decision,
        }
        return _dumps(verdict)

    def escalate(self, verdict_text: str) -> str:
        verdict = parse_verdict(verdict_text)
        score = verdict["score"]
        assert isinstance(score, int)
        draft = self._saved_text("draft")
        decision = "accept" if score >= self.accept_score else "escalate"
        self.cascade = {
            "accept_score": self.accept_score, "score": score,
            "reason": verdict["reason"], "decision": decision,
        }
        if decision == "accept":
            return draft
        prompt = REPAIR_PROMPT.format(task=self.task, draft=draft, score=score, reason=verdict["reason"])
        # A fallback for the repair prefers a seat other than the drafter's provider.
        seat = self.roles.get("escalate", self.reviewer)
        return self._ask("escalate", prompt, seat, avoid=self.lead.provider)

    def critique(self, draft: str) -> str:
        prompt = CRITIC_PROMPT.format(task=self.task, draft=draft)
        # A critic that finished before a stop is not asked again.
        pending = [(role, seat) for role, seat in self.critic_seats() if role not in self.stages]
        calls = [partial(self._ask, role, prompt, seat, self.lead.provider) for role, seat in pending]
        if calls:
            # Ctrl-C reaches only this thread: stop the critics' CLIs too.
            run_bounded(calls, limit=len(calls), on_interrupt=cancel_running_asks)
        return "\n\n".join(
            f"### Critic {role.removeprefix('critic-')} ({self.stages[role]['provider']})\n"
            f"{str(self.stages[role]['text']).strip()}"
            for role, _ in self.critic_seats()
        )

    def revise(self, critiques: str) -> str:
        prompt = REVISE_PROMPT.format(task=self.task, draft=self._saved_text("draft"), critiques=critiques)
        return self._ask("revise", prompt, self.lead)

    # -- records --------------------------------------------------------------

    def _saved_text(self, name: str) -> str:
        if name in self.texts:
            return self.texts[name]
        stage = self.stages.get(name)
        if isinstance(stage, dict) and isinstance(stage.get("text"), str):
            self.texts[name] = str(stage["text"])
            return self.texts[name]
        raise ValueError(f"run has no saved {name}")

    def restore(self, record: dict[str, object]) -> None:
        super().restore(record)
        outputs = record.get("stage_outputs")
        if isinstance(outputs, dict) and isinstance(outputs.get("draft"), str):
            self.texts["draft"] = outputs["draft"]
        saved = record.get("cascade")
        if isinstance(saved, dict):
            self.cascade = dict(saved)

    def roster(self) -> list[dict[str, object]]:
        entries: list[dict[str, object]] = []
        for seat in self.seats():
            key = (seat.provider, seat.profile)
            roles = [role for role in ROLES if role in self.roles and (
                self.roles[role].provider, self.roles[role].profile) == key]
            entries.append({"provider": seat.provider, "profile": seat.profile, "roles": roles})
        return entries

    def details(self) -> dict[str, object]:
        extra: dict[str, object] = {"pattern": self.pattern}
        if self.pattern == "cascade":
            extra["cascade"] = self.cascade or {"accept_score": self.accept_score}
        if self.warnings:
            extra["warnings"] = list(self.warnings)
        return {**super().details(), **extra}


def build_session(
    team: Team, make: Callable[[str, str | None], LiveProvider],
    fallbacks: Sequence[Spec] = (),
) -> PatternSession:
    """One LiveProvider per distinct seat; roles share a provider object when they share a seat."""
    providers: dict[Spec, LiveProvider] = {}

    def seat_for(spec: Spec) -> LiveProvider:
        if spec not in providers:
            providers[spec] = make(*spec)
        return providers[spec]

    roles = {seat.role: seat_for(seat.spec()) for seat in team.seats}
    for spec in fallbacks:
        seat_for(spec)
    return session_for(team.pattern, roles, list(providers.values()), team.accept_score, team.warnings)


def session_for(
    pattern: str, roles: dict[str, LiveProvider], seats: Sequence[LiveProvider],
    accept_score: int | None, warnings: Sequence[str] = (), **options: Any,
) -> PatternSession:
    lead = roles["lead"]
    second = roles.get("judge") or roles.get("critic-1") or lead
    extras = tuple(seat for seat in seats if seat is not lead and seat is not second)
    return PatternSession(
        lead, second, extras, pattern=pattern, roles=roles,
        accept_score=DEFAULT_ACCEPT_SCORE if accept_score is None else accept_score,
        warnings=list(warnings), **options,
    )


def _dumps(value: object) -> str:
    import json

    return json.dumps(value, ensure_ascii=False)
