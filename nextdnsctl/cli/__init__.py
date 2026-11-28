"""nextdnsctl command line."""

from __future__ import annotations

import logging
from typing import Any, Optional

import click

from .. import __version__
from ..auth import PROFILE_ENV_VAR, NoAPIKeyError, find_api_key, load_api_key
from ..client import DEFAULT_TIMEOUT, APIError, Client, NextDNSError
from ..config import DEFAULT_FILE, ConfigError
from ..planner import Planner, PlanError
from ..pull import DuplicateNameError
from ..sources import SourceError
from .status import StatusAwareHandler, request_indicator, status

EXIT_ERROR = 1
EXIT_CHANGES = 2  # plan: there are changes
EXIT_PARTIAL = 3  # apply: some but not all changes were applied

EXPECTED_ERRORS = (ConfigError, PlanError, NextDNSError, NoAPIKeyError, SourceError, DuplicateNameError)


class ConfirmationRequired(click.ClickException):
    """Asking for confirmation isn't possible (no terminal); exit 2 like a usage error, without the usage text."""

    exit_code = 2


def make_client(api_key: str, timeout: float = DEFAULT_TIMEOUT) -> Client:
    """Create the API client. Tests replace this to talk to a fake API."""
    client = Client(api_key, timeout=timeout)
    client.hooks = request_indicator
    return client


class State:
    """Shared per-invocation state, created lazily so `--help` and `auth` need no API key."""

    def __init__(
        self,
        *,
        profile: Optional[str],
        file: str,
        json_output: bool,
        verbose: bool,
        timeout: float,
        dry_run: bool,
        allow_gaps: bool = False,
    ):
        self.profile = profile
        self.file = file
        self.json = json_output
        self.verbose = verbose
        self.timeout = timeout
        self.dry_run = dry_run
        self.allow_gaps = allow_gaps
        self._client: Optional[Client] = None
        self._planner: Optional[Planner] = None

    @property
    def client(self) -> Client:
        if self._client is None:
            self._client = make_client(load_api_key(), self.timeout)
        return self._client

    @property
    def planner(self) -> Planner:
        if self._planner is None:
            self._planner = Planner(self.client, allow_gaps=self.allow_gaps, progress=status.update)
        return self._planner

    def require_profile(self) -> str:
        if not self.profile:
            raise click.UsageError(f"No profile given. Use -p/--profile NAME or set {PROFILE_ENV_VAR}.")
        return self.profile


class RootGroup(click.Group):
    """Turns expected errors into a clean message and exit code 1 instead of a traceback."""

    def invoke(self, ctx: click.Context) -> Any:
        try:
            return super().invoke(ctx)
        except APIError as e:
            if e.status in (401, 403) and e.path == "profiles":
                source = find_api_key()
                where = f" (from {source.origin})" if source else ""
                raise click.ClickException(
                    f"NextDNS rejected the API key{where}. Set a new one with 'nextdnsctl auth login'; "
                    "you'll find it at https://my.nextdns.io/account."
                ) from e
            raise click.ClickException(str(e)) from e
        except EXPECTED_ERRORS as e:
            raise click.ClickException(str(e)) from e


def _deprecated_noop(ctx: click.Context, param: click.Parameter, value: Any) -> Any:
    if value is not None:
        click.echo(
            f"warning: --{param.name.replace('_', '-')} has no effect since nextdnsctl 2.0 "
            "(writes are paced to NextDNS's rate limit automatically)",
            err=True,
        )
    return value


@click.group(cls=RootGroup, context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__, prog_name="nextdnsctl")
@click.option("-p", "--profile", envvar=PROFILE_ENV_VAR, help=f"Profile name or ID (or set {PROFILE_ENV_VAR}).")
@click.option(
    "-f",
    "--file",
    "file",
    default=DEFAULT_FILE,
    envvar="NEXTDNS_FILE",
    show_default=True,
    help="Profile file for pull/plan/apply.",
)
@click.option("--json", "json_output", is_flag=True, help="Machine-readable output on stdout.")
@click.option("-v", "--verbose", is_flag=True, help="Show every entry and every request.")
@click.option("-q", "--quiet", is_flag=True, help="Only show errors.")
@click.option("--timeout", type=float, default=DEFAULT_TIMEOUT, show_default=True, help="Request timeout in seconds.")
@click.option("--dry-run", is_flag=True, help="Show what would change without changing anything.")
@click.option(
    "--allow-gaps",
    is_flag=True,
    help="For a list too large for one request, allow entries it keeps to be missing for a few "
    "minutes while they're re-added, if that saves many writes.",
)
@click.option("--concurrency", type=int, hidden=True, callback=_deprecated_noop, expose_value=False)
@click.option("--retry-attempts", type=int, hidden=True, callback=_deprecated_noop, expose_value=False)
@click.option("--retry-delay", type=float, hidden=True, callback=_deprecated_noop, expose_value=False)
@click.pass_context
def cli(ctx: click.Context, profile, file, json_output, verbose, quiet, timeout, dry_run, allow_gaps) -> None:
    """Bulk-edit, import and back up NextDNS denylists and allowlists.

    \b
    Start:           nextdnsctl auth login
    Lists:           denylist / allowlist  (list, add, remove, import, export, clear)
    Diagnose:        why, logs
    Other edits:     rewrites, profile
    Whole profiles:  pull → edit nextdns.yaml → plan → apply  (adopt: keep dashboard edits)

    Choose the profile with -p NAME or the NEXTDNS_PROFILE environment variable.
    """
    level = logging.ERROR if quiet else logging.DEBUG if verbose else logging.INFO
    _configure_logging(level, verbose)
    status.enabled = status.enabled and not quiet
    ctx.obj = State(
        profile=profile,
        file=file,
        json_output=json_output,
        verbose=verbose,
        timeout=timeout,
        dry_run=dry_run,
        allow_gaps=allow_gaps,
    )


def _configure_logging(level: int, verbose: bool) -> None:
    # INFO records (e.g. short rate-limit waits) reach the handler, which shows them in the
    # status line unless --verbose prints everything.
    handler = StatusAwareHandler(verbose)
    handler.setFormatter(_Formatter())
    root = logging.getLogger("nextdnsctl")
    root.handlers[:] = [handler]
    root.setLevel(level)
    root.propagate = False


class _Formatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        message = record.getMessage()
        if record.levelno >= logging.ERROR:
            return f"error: {message}"
        if record.levelno >= logging.WARNING:
            return f"warning: {message}"
        return message


pass_state = click.make_pass_decorator(State)


def main() -> None:
    cli(prog_name="nextdnsctl")


# Register commands (imported for their side effects on `cli`).
from . import declarative, lists, misc  # noqa: E402,F401
