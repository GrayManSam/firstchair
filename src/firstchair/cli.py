"""Command-line entry point."""

import argparse
import json
import re
import sys
from collections.abc import Callable
from time import monotonic
from functools import partial
from pathlib import Path
from typing import Any

from . import accounts, describe_version
from .config import read_synthetic_config
from . import bench, outcomes
from .conductor import configure_parser as configure_conduct_parser
from .conductor import execute as execute_conduct
from .delegation import configure_parser as configure_delegate_parser
from .delegation import execute as execute_delegation
from .inventory import provider_inventory, routing_explanation
from .live import PROVIDERS as LIVE_PROVIDERS
from .live import LiveLimits, LiveProvider, LiveSession, describe, readiness
from .parallel import run_bounded
from .patterns import (
    MAX_PATTERN_SEATS,
    PATTERNS,
    PRESETS,
    ROLES,
    PatternSession,
    build_session,
    resolve_team,
    session_for,
)
from .handoff import WorkerReview
from .provider import ExecutionLimits, ProviderError, SyntheticProvider
from .quota import Quota, read_quota
from .rotation import MAX_ACCOUNTS, Policy, Rotation, Seat, ledger_path, read_policy
from .versions import SUPPORTED_CONTRACTS, support_note, supported_range
from .sessions import SESSION_ENV, require_owner, resolve_session
from .state_listing import list_runs
from .workflow import (
    continue_steps,
    continue_workflow,
    demo_plan,
    demo_review,
    demo_synthesize,
    record_pattern,
    recover_workflow,
    record_path,
    run_steps,
    run_workflow,
)

STAGES = ("plan", "review", "synthesize")
STATE_DIR = Path(".firstchair")
LEGACY_STATE_DIR = Path(".triadmux")
LEGACY_NOTICE = (
    "Firstchair replaces triadmux. "
    "The triadmux command will be removed in the next minor release."
)


def default_state_dir() -> Path:
    """Read the former TriadMux state directory until the new one exists."""
    if not STATE_DIR.exists() and LEGACY_STATE_DIR.is_dir():
        print(f"Reading former state directory {LEGACY_STATE_DIR}/", file=sys.stderr)
        return LEGACY_STATE_DIR
    return STATE_DIR


def legacy_main(argv: list[str] | None = None) -> int:
    print(LEGACY_NOTICE, file=sys.stderr)
    return main(argv, prog="triadmux")


def _verified_providers() -> list[str]:
    """Live providers on PATH whose version passes the check, as doctor reports them."""
    def probe(name: str) -> str | None:
        return name if readiness(name)["contract"] in SUPPORTED_CONTRACTS else None

    found = run_bounded([partial(probe, name) for name in LIVE_PROVIDERS], limit=len(LIVE_PROVIDERS))
    return [name for name in found if name is not None]


# A run's three stages. The synthetic worker's review is structured, not text.
TextStages = tuple[Callable[[str], str], Callable[[str], str], Callable[[str], str]]
ReviewStages = tuple[Callable[[str], str], Callable[[str], WorkerReview], Callable[[WorkerReview], str]]


def _read_seat_quota(seat: Seat) -> Quota | None:
    return read_quota(seat.provider, seat.profile)


def _byte_limit(settings: dict[str, int | float], key: str, default: int) -> int:
    """A byte limit from the synthetic settings. ``read_synthetic_config`` checks the file's."""
    value = settings.get(key, default)
    if type(value) is not int:
        raise ValueError(f"{key} must be an integer")
    return value


def _synthetic_limits(settings: dict[str, int | float]) -> ExecutionLimits:
    defaults = ExecutionLimits()
    return ExecutionLimits(
        timeout=settings.get("timeout", defaults.timeout),
        output_bytes=_byte_limit(settings, "max_output_bytes", defaults.output_bytes),
        input_bytes=_byte_limit(settings, "max_input_bytes", defaults.input_bytes),
    )


def _synthetic_stages(worker: SyntheticProvider) -> ReviewStages:
    """The synthetic worker's stages with their real types: text, a review, then text."""
    def text(reply: str | WorkerReview) -> str:
        if not isinstance(reply, str):
            raise ProviderError("malformed_response")
        return reply

    def plan(task: str) -> str:
        return text(worker.run("plan", task))

    def review(plan_text: str) -> WorkerReview:
        reply = worker.run("review", plan_text)
        if isinstance(reply, str):
            raise ProviderError("malformed_response")
        return reply

    def synthesize(feedback: WorkerReview) -> str:
        return text(worker.run("synthesize", feedback))

    return plan, review, synthesize


def _fallback_seat(text: str) -> tuple[str, str | None]:
    """Read --fallback PROVIDER or PROVIDER:PROFILE."""
    name, separator, profile = text.partition(":")
    if name not in LIVE_PROVIDERS or (separator and not profile):
        raise argparse.ArgumentTypeError(
            f"expected one of {', '.join(LIVE_PROVIDERS)}, optionally followed by :PROFILE"
        )
    return name, profile or None


class _Version(argparse.Action):
    """Print the version on request only, so other commands never ask Git for the commit."""

    def __call__(self, parser: argparse.ArgumentParser, *_: object) -> None:
        print(describe_version())
        parser.exit()


def _stats(args: argparse.Namespace) -> int:
    from .delegation import DelegateError, ledger_state, repo_root

    try:
        repo = repo_root(Path(args.repo or Path.cwd()))
    except DelegateError as error:
        print(json.dumps({"error": str(error)}), file=sys.stderr)
        return 2
    if args.since is not None and not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(T[0-9:+.Z-]*)?", args.since):
        print(json.dumps({"error": "--since must be an ISO date such as 2026-12-01"}), file=sys.stderr)
        return 2
    report = outcomes.summarize(
        outcomes.read(ledger_state(repo)), kind=args.kind, since=args.since, source=args.source,
    )
    print(json.dumps(report, indent=2))
    return 0


def main(argv: list[str] | None = None, prog: str = "firstchair") -> int:
    words = sys.argv[1:] if argv is None else argv
    if prog == "firstchair" and (not words or words[0] == "console"):
        # Bare `firstchair` in a terminal opens the console, as `fchair` does.
        if words or (sys.stdin.isatty() and sys.stdout.isatty()):
            from .console import main as console_main

            return console_main(words[1:])
    parser = argparse.ArgumentParser(prog=prog)
    parser.add_argument(
        "--version", action=_Version, nargs=0, help="show the version and the commit it was built from",
    )
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument(
        "--session",
        help=f"This lead session's ID (default: ${SESSION_ENV}; run makes one when unset)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("console", help="Open the live console (also: fchair, or firstchair alone)")
    doctor = commands.add_parser("doctor", help="Discover providers and check their versions")
    doctor.add_argument("--offline", action="store_true", help="Only search PATH; do not run --version")
    run = commands.add_parser("run", help="Answer a task with a review, single, cascade or critique pattern")
    modes = run.add_mutually_exclusive_group()
    modes.add_argument("--demo", action="store_true")
    modes.add_argument(
        "--provider", choices=("synthetic", *LIVE_PROVIDERS),
        help="Lead provider. Live providers run read-only with your existing sign-in",
    )
    run.add_argument("--reviewer", choices=LIVE_PROVIDERS, help="Live reviewer provider (default: the lead)")
    run.add_argument(
        "--pattern", choices=PATTERNS,
        help="review: plan, review, answer (default). single: one answer. cascade: draft, "
        "judge scores 1-5, escalate below --accept-score. critique: draft, parallel critics, revise",
    )
    run.add_argument(
        "--effort-preset", choices=tuple(PRESETS),
        help="standard = single, high = cascade, max = critique with up to 3 critics from other "
        "vendors. Fills seats you did not name from installed, verified providers",
    )
    run.add_argument(
        "--judge", type=_fallback_seat, metavar="PROVIDER[:PROFILE]",
        help="cascade: who scores the draft (default: the reviewer)",
    )
    run.add_argument(
        "--accept-score", type=int, metavar="N",
        help="cascade: the lowest judge score that accepts the draft, 1-5 (default 3)",
    )
    run.add_argument(
        "--escalate", type=_fallback_seat, metavar="PROVIDER[:PROFILE]",
        help="cascade: who repairs a draft scored below --accept-score (default: the judge)",
    )
    run.add_argument(
        "--critic", action="append", type=_fallback_seat, default=None, metavar="PROVIDER[:PROFILE]",
        help="critique: a critic, repeatable up to 3 (default: the reviewer). Other vendors work best",
    )
    run.add_argument(
        "--fallback", action="append", type=_fallback_seat, default=None, metavar="PROVIDER[:PROFILE]",
        help="Extra provider, or a second named account, used when an earlier one is out of usage",
    )
    run.add_argument(
        "--rotate-accounts", action="store_true",
        help="Use every named sign-in of the chosen providers and pick the best one for each stage",
    )
    run.add_argument(
        "--account-switch-percent", type=int,
        help="Move off an account when its real usage reaches this percent (default 90)",
    )
    run.add_argument("--account-token-limit", type=int, help="Move off an account after this many tokens in the window")
    run.add_argument("--account-call-limit", type=int, help="Move off an account after this many stages in the window")
    run.add_argument("--account-window", type=float, help="Seconds the limits look back (default 18000)")
    run.add_argument("--account-cooldown", type=float, help="Seconds to rest an account that ran out of usage (default 3600)")
    run.add_argument("--workspace", type=Path, help="Directory live providers may read (default: an empty temp dir)")
    run.add_argument("--profile", help="Named account profile for the lead (see firstchair auth)")
    run.add_argument("--reviewer-profile", help="Named account profile for the reviewer")
    run.add_argument("--timeout", type=float, default=None, help="Per-stage timeout in seconds")
    run.add_argument("--max-output-bytes", type=int, default=None, help="Provider output limit")
    run.add_argument("--max-input-bytes", type=int, help="Maximum bytes in each provider request")
    run.add_argument("--total-timeout", type=float, help="Time budget across all stages")
    run.add_argument("--config", type=Path, help="TOML file with synthetic execution limits")
    run.add_argument("--dry-run", action="store_true", help="Show the execution plan without running it")
    run.add_argument("--format", choices=("json", "text"), default="json", help="Output format")
    run.add_argument("task", help="Task text, or - to read it from stdin")
    status = commands.add_parser("status", help="Read a run record")
    status.add_argument("run_id")
    commands.add_parser("runs", help="List saved run summaries")
    recover = commands.add_parser("recover", help="Mark an abandoned run interrupted")
    recover.add_argument("run_id")
    resume = commands.add_parser("resume", help="Continue a stopped run from the last finished stage")
    resume.add_argument("run_id")
    resume.add_argument("--provider", choices=LIVE_PROVIDERS, help="Provider to add when the saved ones are exhausted")
    resume.add_argument("--reviewer", choices=LIVE_PROVIDERS)
    resume.add_argument(
        "--fallback", action="append", type=_fallback_seat, default=None, metavar="PROVIDER[:PROFILE]",
    )
    resume.add_argument(
        "--retry-exhausted", action="store_true",
        help="Try the providers this run retired again, for example after a limit reset",
    )
    resume.add_argument("--workspace", type=Path)
    resume.add_argument("--profile")
    resume.add_argument("--reviewer-profile")
    resume.add_argument("--timeout", type=float, default=None)
    resume.add_argument("--max-output-bytes", type=int, default=None)
    resume.add_argument("--max-input-bytes", type=int)
    resume.add_argument("--total-timeout", type=float)
    resume.add_argument("--format", choices=("json", "text"), default="json")
    delegate = commands.add_parser("delegate", help="Dispatch workers in isolated Git worktrees")
    configure_delegate_parser(delegate)
    conduct = commands.add_parser("conduct", help="Run a score of workers from the primary seat")
    configure_conduct_parser(conduct)
    stats = commands.add_parser(
        "stats", help="Report worker outcomes by provider, model, effort and kind of work",
    )
    stats.add_argument("--repo", help="Project whose outcome ledger to read (default: current checkout)")
    stats.add_argument("--kind", choices=outcomes.KINDS, help="Only this kind of work")
    stats.add_argument("--since", metavar="DATE", help="Only runs on or after this ISO date")
    stats.add_argument(
        "--source", choices=(*outcomes.SOURCES, "all"), default="work",
        help="Everyday work, bench runs, grader runs or all (default: work)",
    )
    bench_parser = commands.add_parser(
        "bench", help="Measure seats on fixed tasks with hidden tests (uses real quota)",
    )
    bench.configure_parser(bench_parser)
    auth = commands.add_parser("auth", help="Manage named provider logins")
    accounts.configure_parser(auth)
    args = parser.parse_args(argv)
    if args.command == "auth":
        return accounts.execute(args)
    if args.command == "delegate":
        return execute_delegation(args)
    if args.command == "conduct":
        return execute_conduct(args)
    if args.command == "bench":
        return bench.execute(args)
    if args.command == "stats":
        return _stats(args)
    if args.state_dir is None:
        args.state_dir = default_state_dir()

    result: dict[str, Any]
    try:
        if args.command == "doctor":
            providers = provider_inventory()
            if not args.offline:
                def probe(name: str, current: str | bool | None) -> dict[str, str | bool | None]:
                    # The same fresh probe the gate before a run uses (issue #42).
                    report = readiness(name)
                    found, judged = report.get("version"), report.get("contract")
                    version = found if isinstance(found, str) else None
                    contract = judged if isinstance(judged, str) else None
                    supported = contract in SUPPORTED_CONTRACTS
                    fields: dict[str, str | bool | None] = {
                        "version": version,
                        "contract": contract,
                        "supported": supported_range(name),
                        "readiness": "ready" if supported else current,
                        "enabled": supported,
                    }
                    if contract == "unsupported_provider_version":
                        fields["hint"] = support_note(name, version)
                    return fields

                probed = run_bounded(
                    [partial(probe, name, providers[name]["readiness"]) for name in LIVE_PROVIDERS],
                    limit=len(LIVE_PROVIDERS),
                )
                for name, fields in zip(LIVE_PROVIDERS, probed, strict=True):
                    providers[name].update(fields)
            result = {"providers": providers}
        elif args.command == "run":
            if args.task == "-":
                args.task = sys.stdin.read()
            if not args.task.strip():
                raise ValueError("task must contain text")
            if args.effort_preset is not None and args.demo:
                raise ValueError("--effort-preset picks live providers and cannot run with --demo")
            if not args.demo and args.provider is None and args.effort_preset is None:
                raise ValueError("one of --demo, --provider or --effort-preset is required")
            team = None
            pattern_options = (args.judge, args.escalate, args.critic, args.accept_score)
            if args.pattern not in (None, "review") or args.effort_preset is not None or any(
                value is not None for value in pattern_options
            ):
                if args.provider is not None and args.provider not in LIVE_PROVIDERS:
                    raise ValueError("run patterns and effort presets require a live --provider")
                if args.demo:
                    raise ValueError("run patterns require a live --provider or --effort-preset")
                team = resolve_team(
                    pattern=args.pattern, preset=args.effort_preset,
                    lead=(args.provider, args.profile) if args.provider else None,
                    reviewer=(args.reviewer, args.reviewer_profile) if args.reviewer else None,
                    judge=args.judge, escalate=args.escalate, critics=args.critic or (),
                    accept_score=args.accept_score, verified=_verified_providers,
                )
                for warning in team.warnings:
                    print(f"warning: {warning}", file=sys.stderr)
                if team.pattern == "review":
                    # A preset may run the review pattern. Its seats feed the usual path.
                    lead_seat, reviewer_seat = team.get("lead"), team.get("reviewer")
                    assert lead_seat is not None and reviewer_seat is not None
                    args.provider, args.profile = lead_seat.spec()
                    args.reviewer, args.reviewer_profile = reviewer_seat.spec()
            live = args.provider in LIVE_PROVIDERS or (team is not None and team.pattern != "review")
            tuning = (
                args.account_token_limit, args.account_call_limit, args.account_window, args.account_cooldown,
                args.account_switch_percent,
            )
            live_only = (
                args.reviewer, args.workspace, args.profile, args.reviewer_profile, args.fallback,
                args.rotate_accounts or None, *tuning,
            )
            if not live and any(value is not None for value in live_only):
                raise ValueError(
                    "--reviewer, --workspace, --profile, --fallback and account rotation "
                    "require a live --provider"
                )
            if not args.rotate_accounts and any(value is not None for value in tuning):
                raise ValueError("the --account-* limits require --rotate-accounts")
            overrides = {
                "timeout": args.timeout,
                "max_output_bytes": args.max_output_bytes,
                "max_input_bytes": args.max_input_bytes,
                "total_timeout": args.total_timeout,
            }
            overrides = {key: value for key, value in overrides.items() if value is not None}
            details = None
            limits: LiveLimits | ExecutionLimits
            stages: TextStages | None = None
            synthetic_stages: ReviewStages | None = None
            if live:
                if args.config is not None:
                    raise ValueError("--config applies to --provider synthetic")
                defaults = LiveLimits()
                live_limits = LiveLimits(
                    timeout=overrides.get("timeout", defaults.timeout),
                    output_bytes=overrides.get("max_output_bytes", defaults.output_bytes),
                    input_bytes=overrides.get("max_input_bytes", defaults.input_bytes),
                )
                limits = live_limits
                total = overrides.get("total_timeout")
                if total is not None and not 0 < total <= 4 * 3600:
                    raise ValueError("total timeout must be greater than 0 and at most 14400 seconds")
                deadline = None if total is None else monotonic() + total
                def make(name: str, profile: str | None) -> LiveProvider:
                    return LiveProvider(name, live_limits, args.workspace, profile, deadline)

                session: LiveSession
                if team is not None and team.pattern != "review":
                    session = build_session(team, make, args.fallback or ())
                    lead, reviewer = session.lead, session.reviewer
                else:
                    lead = make(args.provider, args.profile)
                    reviewer_name = args.reviewer or args.provider
                    if reviewer_name == args.provider and args.reviewer_profile in (None, args.profile):
                        reviewer = lead
                    else:
                        reviewer = make(
                            reviewer_name,
                            args.reviewer_profile or (args.profile if reviewer_name == args.provider else None),
                        )
                    extras = tuple(make(name, profile) for name, profile in (args.fallback or []))
                    session = LiveSession(lead, reviewer, extras)
                if args.rotate_accounts:
                    policy = Policy(**{
                        key: value for key, value in {
                            "token_limit": args.account_token_limit,
                            "call_limit": args.account_call_limit,
                            "window_seconds": args.account_window,
                            "cooldown_seconds": args.account_cooldown,
                            "switch_percent": args.account_switch_percent,
                        }.items() if value is not None
                    })
                    # Every named sign-in of a provider this run already names joins the pool.
                    named = {seat.provider for seat in session.seats()}
                    have = {(seat.provider, seat.profile) for seat in session.seats()}
                    pool = tuple(
                        make(item["provider"], item["profile"])
                        for item in accounts.list_profiles()
                        if item["provider"] in named and (item["provider"], item["profile"]) not in have
                    )
                    rotation = Rotation(ledger_path(), policy, reader=_read_seat_quota)
                    if isinstance(session, PatternSession):
                        session = session_for(
                            session.pattern, session.roles, [*session.seats(), *pool],
                            session.accept_score, session.warnings, rotation=rotation,
                        )
                    else:
                        session = LiveSession(lead, reviewer, session.extras + pool, rotation=rotation)
                    if len(session.seats()) > MAX_ACCOUNTS:
                        raise ValueError(f"at most {MAX_ACCOUNTS} accounts can share a run")
                elif isinstance(session, PatternSession):
                    if len(session.seats()) > MAX_PATTERN_SEATS:
                        raise ValueError(
                            f"at most {MAX_PATTERN_SEATS} seats can share a {session.pattern} run; "
                            "add --rotate-accounts for more"
                        )
                elif len(session.seats()) > 3:
                    raise ValueError("at most 3 providers can share a run; add --rotate-accounts for more")
                if isinstance(session, PatternSession):
                    steps = session.steps()
                else:
                    stages = (session.plan, session.review, session.synthesize)
                details = session.details
            elif args.provider:
                settings = read_synthetic_config(args.config) if args.config is not None else {}
                settings.update(overrides)
                limits = _synthetic_limits(settings)
                synthetic = SyntheticProvider(limits, total_timeout=settings.get("total_timeout"))
                synthetic_stages = _synthetic_stages(synthetic)
            else:
                if overrides or args.config is not None:
                    raise ValueError("execution configuration requires --provider")
                stages = (demo_plan, demo_review, demo_synthesize)
            if args.dry_run and live and isinstance(session, PatternSession):
                assert team is not None
                result = {
                    "status": "planned",
                    "pattern": team.pattern,
                    "provider": session.lead.provider,
                    "selection": "preset" if team.preset is not None else "explicit",
                    "plan": team.as_record(),
                    "roles": describe(session.roles),
                    "failover": [seat.provider for seat in session.seats()],
                    **({
                        "rotation": session.rotation.policy.as_record(),
                        "accounts": session.rotation.choose(session.seats(), session.lead)[1],
                    } if session.rotation is not None else {}),
                    "limits": {
                        "stage_timeout": limits.timeout,
                        "stage_output_bytes": limits.output_bytes,
                        "stage_input_bytes": limits.input_bytes,
                        "total_timeout": total,
                    },
                    "permissions": "read-only",
                }
            elif args.dry_run and live:
                result = {
                    "status": "planned",
                    "pattern": "review",
                    "provider": args.provider,
                    "selection": "preset" if team is not None else "explicit",
                    **({"plan": team.as_record()} if team is not None else {}),
                    "roles": describe({"lead": lead, "reviewer": reviewer}),
                    "stages": {"plan": "lead", "review": "reviewer", "synthesize": "lead"},
                    "failover": [seat.provider for seat in session.seats()],
                    **({
                        "rotation": session.rotation.policy.as_record(),
                        "accounts": session.rotation.choose(session.seats(), lead)[1],
                    } if session.rotation is not None else {}),
                    "limits": {
                        "stage_timeout": limits.timeout,
                        "stage_output_bytes": limits.output_bytes,
                        "stage_input_bytes": limits.input_bytes,
                        "total_timeout": total,
                    },
                    "permissions": "read-only",
                }
            elif args.dry_run:
                result = {
                    "status": "planned",
                    "provider": args.provider or "demo",
                    "selection": "explicit",
                    "routing": routing_explanation(args.provider or "demo"),
                    "stages": STAGES,
                }
                if args.provider:
                    result["limits"] = {
                        "stage_timeout": limits.timeout,
                        "stage_output_bytes": limits.output_bytes,
                        "stage_input_bytes": limits.input_bytes,
                        "total_timeout": synthetic.total_timeout,
                    }
                    # Provider stages use a controller temp dir, not the repo cwd.
                    result["workspace"] = "temporary"
            else:
                if live:
                    # Reject an unsupported CLI before a run record is created.
                    session.task = args.task
                    for seat in session.seats():
                        try:
                            seat.prepare()
                        except ProviderError as error:
                            raise ValueError(seat.not_ready(error)) from None
                if live and isinstance(session, PatternSession):
                    result = run_steps(
                        args.task, args.state_dir, steps, pattern=session.pattern, details=details,
                        provider=session.lead.provider, prelude=session.details(),
                        session=resolve_session(args.session, create=True),
                    )
                else:
                    prelude = session.details() if live else None
                    owner = resolve_session(args.session, create=True)
                    name = args.provider or "demo"
                    if synthetic_stages is not None:
                        result = run_workflow(
                            args.task, args.state_dir, *synthetic_stages, details=details,
                            provider=name, prelude=prelude, session=owner,
                        )
                    elif stages is not None:
                        result = run_workflow(
                            args.task, args.state_dir, *stages, details=details,
                            provider=name, prelude=prelude, session=owner,
                        )
                    else:
                        raise ValueError("run has no stages")
        elif args.command == "resume":
            result = _resume(args)
        elif args.command == "recover":
            result = recover_workflow(
                args.state_dir, args.run_id, session=resolve_session(args.session),
            )
        elif args.command == "runs":
            result = {"runs": list_runs(args.state_dir)}
        else:
            path = record_path(args.state_dir, args.run_id)
            result = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(result, dict):
                raise ValueError("invalid run record")
    except (OSError, ValueError) as error:
        print(json.dumps({"error": _error_text(args, error)}), file=sys.stderr)
        return 1

    if args.command in {"run", "resume"} and args.format == "text" and "run_id" in result:
        _print_text(result)
    else:
        print(json.dumps(result, indent=2))
    if args.command == "recover":
        return 0
    return int(result.get("status") in {"failed", "interrupted"})


def _error_text(args: argparse.Namespace, error: Exception) -> str:
    """The message for a failed command. A missing run record names the run, not a path."""
    run_id = getattr(args, "run_id", None)
    if (
        isinstance(error, FileNotFoundError) and isinstance(run_id, str)
        and Path(str(error.filename or "")).name == f"{run_id}.json"
    ):
        return f"no saved run {run_id}; firstchair runs lists saved runs"
    return str(error)


_TEXT_STAGES = {
    "review": ("plan", "review"),
    "single": (),
    "cascade": ("draft", "judge"),
    "critique": ("draft", "critic-1", "critic-2", "critic-3"),
}


def _print_text(record: dict[str, object]) -> None:
    """Human-readable run summary. The JSON record stays on disk."""
    stages = record.get("stages")
    pattern = record.get("pattern", "review")
    shown = _TEXT_STAGES.get(pattern, ()) if isinstance(pattern, str) else ()
    if isinstance(stages, dict):
        for name in shown:
            stage = stages.get(name)
            if isinstance(stage, dict):
                title = f"Critic {name.removeprefix('critic-')}" if name.startswith("critic-") else name.title()
                print(f"## {title} ({stage.get('provider')})\n\n{str(stage.get('text', '')).strip()}\n")
    cascade = record.get("cascade")
    if pattern == "cascade" and isinstance(cascade, dict) and "score" in cascade:
        print(
            f"Judge score {cascade.get('score')}/5, accepted at {cascade.get('accept_score')} or more: "
            f"{cascade.get('decision')}\n"
        )
    if record.get("status") == "completed":
        print(f"## Result\n\n{str(record.get('result', '')).strip()}\n")
    else:
        print(f"## {record.get('status')}: {record.get('error', 'unknown')}\n")
    exhausted = record.get("exhausted")
    if isinstance(exhausted, list) and exhausted:
        skipped = ", ".join(
            f"{item['provider']} ({item['error']})"
            for item in exhausted
            if (
                isinstance(item, dict)
                and isinstance(item.get("provider"), str)
                and isinstance(item.get("error"), str)
            )
        )
        if skipped:
            print(f"Skipped: {skipped}\n")
    usage = record.get("usage")
    if isinstance(usage, dict) and usage.get("provenance") != "unknown":
        print(f"Tokens ({usage['provenance']}): {usage['input_tokens']} in, {usage['output_tokens']} out")
    print(f"Run {record['run_id']} · firstchair status {record['run_id']}", file=sys.stderr)


def _resume(args: argparse.Namespace) -> dict[str, object]:
    path = record_path(args.state_dir, args.run_id)
    record = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(record, dict):
        raise ValueError("invalid run record")
    owner = resolve_session(args.session)
    # Checked again under the run lock. This check stops before any provider probe.
    require_owner(record.get("session"), owner, f"run {args.run_id}")
    provider_name = record.get("provider")
    live_request = any(
        value is not None
        for value in (
            args.provider, args.reviewer, args.workspace, args.profile,
            args.reviewer_profile, args.fallback,
        )
    )
    if provider_name == "demo":
        if live_request or args.retry_exhausted:
            raise ValueError("a demo run cannot add or retry a live provider")
        return continue_workflow(
            args.state_dir, args.run_id, demo_plan, demo_review, demo_synthesize, session=owner,
        )
    if provider_name == "synthetic":
        if live_request or args.retry_exhausted:
            raise ValueError("a synthetic run cannot add or retry a live provider")
        overrides = {
            key: value for key, value in {
                "timeout": args.timeout,
                "max_output_bytes": args.max_output_bytes,
                "max_input_bytes": args.max_input_bytes,
                "total_timeout": args.total_timeout,
            }.items() if value is not None
        }
        synthetic = SyntheticProvider(_synthetic_limits(overrides), total_timeout=overrides.get("total_timeout"))
        return continue_workflow(args.state_dir, args.run_id, *_synthetic_stages(synthetic), session=owner)
    if provider_name not in LIVE_PROVIDERS:
        raise ValueError("run has no saved provider")
    record_pattern(record)
    session = _resume_session(args, record)
    spent = session.spent()
    for seat in session.seats():
        if (seat.provider, seat.profile) in spent:
            continue
        try:
            seat.prepare()
        except ProviderError as error:
            raise ValueError(seat.not_ready(error)) from None
    if isinstance(session, PatternSession):
        return continue_steps(
            args.state_dir, args.run_id, session.steps(), details=session.details, session=owner,
        )
    return continue_workflow(
        args.state_dir, args.run_id,
        session.plan, session.review, session.synthesize, details=session.details,
        session=owner,
    )


def _resume_session(args: argparse.Namespace, record: dict[str, object]) -> LiveSession:
    overrides = {
        key: value for key, value in {
            "timeout": args.timeout,
            "max_output_bytes": args.max_output_bytes,
            "max_input_bytes": args.max_input_bytes,
            "total_timeout": args.total_timeout,
        }.items() if value is not None
    }
    defaults = LiveLimits()
    limits = LiveLimits(
        timeout=overrides.get("timeout", defaults.timeout),
        output_bytes=overrides.get("max_output_bytes", defaults.output_bytes),
        input_bytes=overrides.get("max_input_bytes", defaults.input_bytes),
    )
    total = overrides.get("total_timeout")
    if total is not None and not 0 < total <= 4 * 3600:
        raise ValueError("total timeout must be greater than 0 and at most 14400 seconds")
    deadline = None if total is None else monotonic() + total
    workspace = args.workspace
    if workspace is None:
        saved = record.get("workspace")
        if isinstance(saved, str) and Path(saved).is_dir():
            workspace = Path(saved)
    pattern = record_pattern(record)
    allowed_roles = ("lead", "reviewer") if pattern == "review" else ROLES
    specs: list[tuple[str, str | None]] = []
    saved_roles: dict[str, tuple[str, str | None]] = {}
    roster = record.get("roster")
    if isinstance(roster, list):
        for item in roster:
            if not isinstance(item, dict):
                raise ValueError("invalid provider roster")
            name = item.get("provider")
            profile = item.get("profile")
            if not isinstance(name, str) or name not in LIVE_PROVIDERS:
                raise ValueError("invalid provider roster")
            if profile is not None and not isinstance(profile, str):
                raise ValueError("invalid provider roster")
            roles = item.get("roles", [])
            if not isinstance(roles, list) or any(role not in allowed_roles for role in roles):
                raise ValueError("invalid provider roster")
            for role in roles:
                if role in saved_roles:
                    raise ValueError("invalid provider roster")
                saved_roles[role] = (name, profile)
            specs.append((name, profile))
    if pattern == "review" and saved_roles and set(saved_roles) != {"lead", "reviewer"}:
        raise ValueError("invalid provider roster")
    if pattern != "review" and "lead" not in saved_roles:
        raise ValueError("invalid provider roster")
    if args.provider is not None:
        specs.append((args.provider, args.profile))
    if args.reviewer is not None:
        specs.append((args.reviewer, args.reviewer_profile))
    specs.extend(args.fallback or [])
    unique: list[tuple[str, str | None]] = []
    seen: set[tuple[str, str | None]] = set()
    for spec in specs:
        if spec not in seen:
            seen.add(spec)
            unique.append(spec)
    if not unique:
        raise ValueError("resume needs --provider when the run has no roster")
    rotation = None
    if "rotation" in record:
        # The run was started with account rotation. Keep its rules.
        rotation = Rotation(ledger_path(), read_policy(record["rotation"]), reader=_read_seat_quota)
    seat_limit = 3 if pattern == "review" else MAX_PATTERN_SEATS
    if len(unique) > (MAX_ACCOUNTS if rotation is not None else seat_limit):
        raise ValueError("too many providers or accounts share this run")
    seats = {
        spec: LiveProvider(spec[0], limits, workspace, spec[1], deadline) for spec in unique
    }
    if pattern != "review":
        cascade = record.get("cascade")
        accept = cascade.get("accept_score") if isinstance(cascade, dict) else None
        if accept is not None and (type(accept) is not int or not 1 <= accept <= 5):
            raise ValueError("invalid cascade record")
        warnings = record.get("warnings", [])
        if not isinstance(warnings, list) or not all(isinstance(item, str) for item in warnings):
            raise ValueError("invalid warning list")
        pattern_session = session_for(
            pattern, {role: seats[spec] for role, spec in saved_roles.items()}, list(seats.values()),
            accept, warnings, rotation=rotation,
        )
        pattern_session.restore(record)
        if args.retry_exhausted:
            pattern_session.exhausted = []
        return pattern_session
    if saved_roles:
        # Providers named on resume are extra seats. The saved roles stay put.
        lead, reviewer = seats[saved_roles["lead"]], seats[saved_roles["reviewer"]]
    else:
        # A roster saved without roles: first seat leads, second reviews.
        lead = seats[unique[0]]
        reviewer = seats[unique[1]] if len(unique) > 1 else lead
    extras = tuple(seat for seat in seats.values() if seat is not lead and seat is not reviewer)
    session = LiveSession(lead, reviewer, extras, rotation=rotation)
    session.restore(record)
    if args.retry_exhausted:
        session.exhausted = []
    return session
