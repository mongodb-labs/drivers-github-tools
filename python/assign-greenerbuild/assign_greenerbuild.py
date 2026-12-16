"""Assign a pull request or issue to the greenerbuild person.

The rotation runs in Slack, in Tellspin. Tellspin has no API, and the app
install a direct Slack API call would need is gated behind an IT ticket, so
this reads the rotation the self-serve way instead: Tellspin publishes it as a
subscribable iCal feed.

    BEGIN:VEVENT
    DTSTART;VALUE=DATE:20261130
    DTEND;VALUE=DATE:20261205
    DESCRIPTION:On-call: Alex\\nSlack IDs: U07KCKZQ08K
    SUMMARY:Python Greenerbuild - Alex
    END:VEVENT

Each event is one shift, so "who is on greenerbuild now" is the event whose date range
covers today. The feed names the person and their Slack id -- not their GitHub
login -- so a map from id (or name) to login is needed. That map is shared by
every repository that uses the rotation: it lives beside this action, on main,
and is fetched at run time from the ``github_map_url`` the caller passes, so a
change to who is on rotation is one commit rather than a release every caller
would have to pick up. An inline ``github_map`` overrides the fetch.

The rotation runs Monday to Friday, so a weekend has no shift of its own: a
pull request that arrives then goes to the next person up, whoever has the
next shift to start, whenever it starts. A weekday no event covers -- a gap in
the feed -- means nobody is on greenerbuild, which is reported and succeeds. Shifts are
bare dates read in the rotation's timezone, US Eastern. An event naming somebody who is not in
the map fails the run: a green run that assigned nobody looks exactly like a
working one.

Pull requests opened by the team itself are left alone; which authors count as
"the team" is the ``skip_associations`` input.

Two modes. ``event`` assigns the one pull request the triggering event names.
``sweep`` assigns every open, non-draft, unassigned pull request opened in the
last ``max_age_days`` by someone outside the team, so it can run on a schedule:
a scheduled run needs no ``pull_request_target``, yet has secrets and a token
that can assign, even for pull requests from forks and bots.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# GitHub's author_association values that mean "part of the team": an org
# member, an org owner, or someone invited as a repository collaborator.
DEFAULT_SKIP = ["MEMBER", "OWNER", "COLLABORATOR"]

# How far back a sweep looks for unassigned pull requests, so the first run
# does not claim a backlog of old ones.
DEFAULT_MAX_AGE_DAYS = 7

# Shifts are bare dates (VALUE=DATE), so "today" is the rotation's local day.
# The Python greenerbuild rotation runs on US Eastern time.
ROTATION_TZ_NAME = "America/New_York"

# "Slack IDs: U07KCKZQ08K" in an event's DESCRIPTION. A user id starts with U,
# or W on Enterprise Grid.
SLACK_IDS = re.compile(r"Slack IDs:\s*(.+)", re.IGNORECASE)
USER_ID = re.compile(r"\b[UW][A-Z0-9]{6,}\b")


def warn(message: str) -> None:
    print(f"::warning::{message}")


def fatal(message: str) -> SystemExit:
    return SystemExit(f"::error::{message}")


def parse_associations(raw: str) -> list[str]:
    """Parse the ``skip_associations`` input.

    An unset value keeps the default -- skip the team -- so a caller that
    leaves the input out still leaves the team's own pull requests alone. An
    explicit ``'[]'`` -- quoted in the workflow, since inputs are strings --
    assigns regardless of the author.
    """
    raw = (raw or "").strip()
    if not raw:
        return list(DEFAULT_SKIP)
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise fatal(f"skip_associations is not valid JSON: {exc}")
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise fatal(f"skip_associations must be a JSON list of strings, got {raw!r}")
    return value


def unfold(text: str) -> list[str]:
    """Undo iCal line folding, where a leading space continues the last line."""
    lines: list[str] = []
    for line in text.splitlines():
        if line[:1] in (" ", "\t") and lines:
            lines[-1] += line[1:]
        else:
            lines.append(line)
    return lines


def parse_events(text: str) -> list[dict[str, str]]:
    """Return each VEVENT as a map of property name to value."""
    events: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for line in unfold(text):
        if line == "BEGIN:VEVENT":
            current = {}
        elif line == "END:VEVENT":
            if current is not None:
                events.append(current)
            current = None
        elif current is not None and ":" in line:
            name, _, value = line.partition(":")
            # Drop parameters, so DTSTART;VALUE=DATE keys as DTSTART.
            current[name.split(";", 1)[0].upper()] = value
    return events


def as_date(value: str):
    """Parse an iCal DATE value (YYYYMMDD), or None if it is not one.

    strptime alone accepts unpadded months and days, so ``2026122`` would read
    as December 2 rather than fail; require exactly eight ASCII digits first.
    """
    value = value.strip()
    if not re.fullmatch(r"[0-9]{8}", value):
        return None
    try:
        return datetime.strptime(value, "%Y%m%d").date()
    except ValueError:
        return None


def shift_dates(event: dict[str, str]):
    """An event's start and exclusive end date.

    A missing DTEND means a one-day event. A date in any other form than
    YYYYMMDD fails the run: guessing would quietly shorten a shift, and a pull
    request would go unassigned on a green run.
    """
    raw_start = event.get("DTSTART", "")
    start = as_date(raw_start)
    if start is None:
        raise fatal(f"the rotation feed has a shift with an unreadable DTSTART {raw_start!r}")
    raw_end = event.get("DTEND")
    if raw_end is None:
        return start, start + timedelta(days=1)
    end = as_date(raw_end)
    if end is None:
        raise fatal(f"the rotation feed has a shift with an unreadable DTEND {raw_end!r}")
    return start, end


def covers(event: dict[str, str], day) -> bool:
    """Whether an event's date range covers a day.

    DTEND is exclusive, which is why the comparison is ``< end``.
    """
    start, end = shift_dates(event)
    return start <= day < end


def next_shifts(events: list[dict[str, str]], day) -> list[dict[str, str]]:
    """The shifts that start soonest after a day, whenever that is.

    More than one event can start on the same day, so this returns every event
    sharing the earliest start, or nothing when no shift is still to come.
    """
    upcoming = [(shift_dates(event)[0], event) for event in events]
    upcoming = [(start, event) for start, event in upcoming if start > day]
    if not upcoming:
        return []
    soonest = min(start for start, _ in upcoming)
    return [event for start, event in upcoming if start == soonest]


def current_day():
    """Today in the rotation's timezone, US Eastern."""
    try:
        tz = ZoneInfo(ROTATION_TZ_NAME)
    except ZoneInfoNotFoundError:
        # A fixed offset would be an hour off for most of the year, so refuse
        # rather than quietly pick the wrong day's shift near midnight.
        raise fatal(f"no timezone database on this runner for {ROTATION_TZ_NAME}")
    return datetime.now(tz).date()


def is_weekend(day) -> bool:
    return day.weekday() >= 5


def unescape(text: str) -> str:
    """Undo iCal TEXT escaping: a backslash-n is a newline, and a backslash
    before a comma, semicolon or backslash is that character, literally."""
    return re.sub(r"\\(.)", lambda m: "\n" if m.group(1) in "nN" else m.group(1), text)


def event_people(event: dict[str, str]) -> tuple[list[str], str | None]:
    """The Slack ids and the display name an event names."""
    description = unescape(event.get("DESCRIPTION", ""))
    match = SLACK_IDS.search(description)
    ids = USER_ID.findall(match.group(1)) if match else []

    name = None
    for line in description.splitlines():
        if line.lower().startswith("on-call:"):
            name = line.split(":", 1)[1].strip()
            break
    if not name:
        # SUMMARY reads "<schedule> - <name>".
        summary = unescape(event.get("SUMMARY", ""))
        name = summary.split(" - ", 1)[1].strip() if " - " in summary else None
    return ids, name


class HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but only to https URLs.

    urllib follows an https-to-http redirect by default, which would send the
    secret feed URL in the clear and let the schedule or login map be altered
    in transit.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.lower().startswith("https://"):
            raise fatal("refusing to follow a redirect to a non-https URL")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str) -> str:
    """Fetch a URL over https. Raises OSError on any transport failure.

    Any other scheme -- file://, ftp://, plain http -- is refused, as is a
    redirect to one, since the URLs are caller-supplied and decide who gets
    assigned.
    """
    if not url.lower().startswith("https://"):
        raise fatal(f"only https URLs are fetched, got {url!r}")
    request = urllib.request.Request(
        url, headers={"User-Agent": "drivers-github-tools"}
    )
    opener = urllib.request.build_opener(HttpsOnlyRedirects)
    with opener.open(request, timeout=30) as response:
        return response.read().decode("utf-8", "replace")


def parse_map(raw: str) -> dict[str, str]:
    """Parse the ``github_map`` input: Slack id or name to GitHub login."""
    raw = (raw or "").strip()
    if not raw:
        raise fatal(
            "github_map is required: a JSON object of Slack id or name to "
            "GitHub login"
        )
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise fatal(f"github_map is not valid JSON: {exc}")
    if not isinstance(value, dict) or not all(
        isinstance(v, str) for v in value.values()
    ):
        raise fatal(f"github_map must be a JSON object of names to logins, got {raw!r}")
    return value


def load_map(raw: str, url: str) -> dict[str, str]:
    """Resolve the Slack-id-or-name to GitHub-login map.

    An inline ``github_map`` wins; otherwise the shared map is fetched from
    ``github_map_url``. Fetching at run time, rather than bundling the map in
    the action, means a change to the rotation is a commit to main instead of a
    release that every caller must then pick up.
    """
    raw = (raw or "").strip()
    if raw:
        return parse_map(raw)
    url = (url or "").strip()
    if not url:
        raise fatal("github_map or github_map_url is required")
    try:
        text = fetch(url)
    except OSError as exc:
        raise fatal(f"could not fetch the shared github_map: {exc}")
    return parse_map(text)


def login_for(
    ids: list[str], name: str | None, mapping: dict[str, str]
) -> str | None:
    """Map a greenerbuild member to a GitHub login, by Slack id then by name."""
    for key in [*ids, name]:
        if key and key in mapping:
            return mapping[key]
    return None


def gh_error(exc: subprocess.CalledProcessError) -> str:
    """Pull the message out of gh's ``gh: <message> (HTTP <code>)`` stderr."""
    for line in reversed((exc.stderr or "").strip().splitlines()):
        line = line.strip()
        if line.startswith("gh: "):
            return line[4:].strip()
    lines = (exc.stderr or "").strip().splitlines()
    return lines[-1].strip() if lines else ""


def assign(number: str, logins: list[str], dry_run: bool) -> None:
    """Assign the logins to the pull request or issue.

    The issues endpoint covers pull requests too, since a pull request is an
    issue. Adding an assignee who is already assigned is a no-op.
    """
    if dry_run:
        print(f"Would assign #{number} to {', '.join(logins)}")
        return
    args = [
        "api",
        "--method",
        "POST",
        f"repos/{{owner}}/{{repo}}/issues/{number}/assignees",
    ]
    for login in logins:
        args += ["-f", f"assignees[]={login}"]
    try:
        result = subprocess.run(
            ["gh", *args], check=True, capture_output=True, text=True
        )
    except subprocess.CalledProcessError as exc:
        raise fatal(
            f"could not assign #{number} to {', '.join(logins)}: {gh_error(exc)}"
        )
    # GitHub silently drops a login that cannot be assigned -- no repository
    # access, say -- and still returns success, so check the issue it returns.
    try:
        assigned = {a["login"].lower() for a in json.loads(result.stdout)["assignees"]}
    except (ValueError, KeyError, TypeError):
        raise fatal(f"could not read the assignees GitHub returned for #{number}")
    missing = [login for login in logins if login.lower() not in assigned]
    if missing:
        raise fatal(
            f"GitHub did not assign #{number} to {', '.join(missing)}; "
            "check they have access to the repository"
        )
    print(f"Assigned #{number} to {', '.join(logins)}")


def rotation_logins(ics_url: str, mapping: dict[str, str]) -> tuple[list[str], list[str]] | None:
    """Who is on greenerbuild today: ``(logins, unmapped names)``.

    Returns None, after a warning, when nobody is on greenerbuild.
    """
    try:
        feed = fetch(ics_url)
    except OSError as exc:
        raise fatal(f"could not fetch the rotation feed: {exc}")

    today = current_day()
    # A body that is not a calendar -- a login page, a disabled feed -- parses
    # to no events and would look like a gap in the rotation: a green run that
    # assigned nobody. An empty but real calendar is still a legitimate gap.
    if "BEGIN:VCALENDAR" not in feed:
        raise fatal("the rotation feed is not an iCal calendar; check ics_url")
    events = parse_events(feed)
    # Read every event's dates up front, so a change to the feed's date format
    # fails the run even when no event is near today.
    for event in events:
        shift_dates(event)

    # A shift that covers today always wins, weekend or not. The rotation runs
    # Monday to Friday, so usually none covers a weekend; a pull request that
    # arrives then goes to the next person up, whenever their shift starts.
    shifts = [event for event in events if covers(event, today)]
    if not shifts and is_weekend(today):
        shifts = next_shifts(events, today)
        if not shifts:
            warn(f"{today} is a weekend and no later shift is in the rotation feed")
            return None
        start = shift_dates(shifts[0])[0]
        print(f"{today} is a weekend; assigning the next shift, starting {start}.")
    elif not shifts:
        warn(f"no shift covers {today} in the rotation feed; nobody is on greenerbuild")
        return None

    logins: list[str] = []
    unmapped: list[str] = []
    for event in shifts:
        ids, name = event_people(event)
        login = login_for(ids, name, mapping)
        if not login:
            unmapped.append(name or (ids[0] if ids else "an unnamed member"))
        elif login not in logins:
            logins.append(login)
    return logins, unmapped


def parse_max_age(raw: str) -> int:
    """Parse the ``max_age_days`` input: how far back a sweep looks."""
    try:
        days = int((raw or "").strip() or DEFAULT_MAX_AGE_DAYS)
    except ValueError:
        raise fatal(f"max_age_days must be a whole number, got {raw!r}")
    if days < 1:
        raise fatal(f"max_age_days must be at least 1, got {days}")
    return days


def unassigned_pulls(skip: list[str], max_age_days: int) -> list[str]:
    """Numbers of open, ready, recent pull requests nobody is assigned to.

    The pulls API is used because ``gh pr list`` does not expose the author
    association. Pull requests by the team (``skip``) are left out.
    """
    try:
        result = subprocess.run(
            [
                "gh",
                "api",
                "--paginate",
                "repos/{owner}/{repo}/pulls?state=open&per_page=100",
                "--jq",
                ".[] | {number, draft, created_at, "
                "association: .author_association, assignees: (.assignees | length)}",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        raise fatal(f"could not list pull requests: {gh_error(exc)}")
    cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
    numbers: list[str] = []
    for line in result.stdout.splitlines():
        if not line.strip():
            continue
        try:
            pull = json.loads(line)
            created = datetime.fromisoformat(pull["created_at"].replace("Z", "+00:00"))
            number = str(pull["number"])
        except (ValueError, KeyError, TypeError, AttributeError):
            raise fatal(f"could not read the pull request list: {line!r}")
        if pull.get("draft") or pull.get("assignees") or created < cutoff:
            continue
        if pull.get("association") in skip:
            continue
        numbers.append(number)
    return numbers


def main() -> int:
    ics_url = os.environ.get("ICS_URL", "").strip()
    number = os.environ.get("NUMBER", "").strip()
    dry_run = os.environ.get("DRY_RUN") == "true"
    mode = os.environ.get("MODE", "").strip() or "event"
    associations = parse_associations(os.environ.get("SKIP_ASSOCIATIONS", ""))
    association = os.environ.get("AUTHOR_ASSOCIATION", "").strip()

    if mode not in ("event", "sweep"):
        raise fatal(f"mode must be 'event' or 'sweep', got {mode!r}")

    # The team's own pull requests do not need triage. An empty association --
    # anything that is not a pull_request event -- is never skipped.
    if mode == "event" and association and association in associations:
        print(f"Author association is {association}; nothing to assign.")
        return 0

    if not ics_url:
        raise fatal("ics_url is required")
    if mode == "event" and not number:
        raise fatal(
            "no pull request or issue number. Pass `number`, e.g. "
            "number: ${{ github.event.pull_request.number }}"
        )
    max_age_days = parse_max_age(os.environ.get("MAX_AGE_DAYS", ""))
    mapping = load_map(
        os.environ.get("GITHUB_MAP", ""), os.environ.get("GITHUB_MAP_URL", "")
    )

    # Resolve the rotation first, so a broken feed or map fails the run even on
    # a day with nothing to assign.
    rotation = rotation_logins(ics_url, mapping)
    if rotation is None:
        return 0
    logins, unmapped = rotation

    numbers = [number] if mode == "event" else unassigned_pulls(associations, max_age_days)
    if mode == "sweep":
        print(f"{len(numbers)} unassigned pull request(s) to assign.")

    # Assign whoever is mapped before failing on whoever is not, so the pull
    # requests still land on somebody while the red run flags the map. One
    # pull request failing does not stop the rest.
    failures: list[str] = []
    if logins:
        for target in numbers:
            if mode == "event":
                assign(target, logins, dry_run)
                continue
            try:
                assign(target, logins, dry_run)
            except SystemExit as exc:
                failures.append(str(exc))
                print(exc)
    if unmapped:
        raise fatal(
            f"{', '.join(unmapped)} on greenerbuild but not in github_map; add them and retry"
        )
    if failures:
        raise fatal(f"{len(failures)} pull request(s) could not be assigned")
    return 0


if __name__ == "__main__":
    sys.exit(main())
