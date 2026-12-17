"""Tests for assign_greenerbuild.

Run with `python3 -m pytest python/assign-greenerbuild/test_assign_greenerbuild.py`.
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import assign_greenerbuild as agb  # noqa: E402


# A fixed Wednesday, so the weekend rule never takes over from the shifts the
# tests build around today, whatever day the suite runs on.
TODAY = datetime(2026, 12, 2).date()


@pytest.fixture(autouse=True)
def pin_today(monkeypatch):
    monkeypatch.setattr(agb, "current_day", lambda: TODAY)


def today():
    return TODAY


def ymd(day):
    return day.strftime("%Y%m%d")


def event(start, end, name, slack_id, summary=None):
    return "\n".join(
        [
            "BEGIN:VEVENT",
            f"DTSTART;VALUE=DATE:{start}",
            f"DTEND;VALUE=DATE:{end}",
            f"DESCRIPTION:On-call: {name}\\nSlack IDs: {slack_id}",
            f"SUMMARY:Python Greenerbuild - {summary or name}",
            "END:VEVENT",
        ]
    )


def feed(*events):
    return "\n".join(["BEGIN:VCALENDAR", *events, "END:VCALENDAR", ""])


# --- parsing the iCal feed ------------------------------------------------


def test_unfold_joins_a_continued_line():
    assert agb.unfold("A:one\n two\nB:three") == ["A:onetwo", "B:three"]


def test_parse_events_reads_properties():
    (parsed,) = agb.parse_events(feed(event("20261130", "20261205", "Alex", "U07KCKZQ08K")))
    assert parsed["DTSTART"] == "20261130"
    assert parsed["SUMMARY"] == "Python Greenerbuild - Alex"


def test_covers_includes_the_start_and_excludes_the_end():
    covering = {"DTSTART": "20261130", "DTEND": "20261205"}
    assert agb.covers(covering, datetime(2026, 11, 30).date())
    assert agb.covers(covering, datetime(2026, 12, 4).date())
    assert not agb.covers(covering, datetime(2026, 12, 5).date())
    assert not agb.covers(covering, datetime(2026, 11, 29).date())


def test_covers_treats_a_missing_dtend_as_one_day():
    single = {"DTSTART": "20261130"}
    assert agb.covers(single, datetime(2026, 11, 30).date())
    assert not agb.covers(single, datetime(2026, 12, 1).date())


def test_covers_fails_on_a_date_time_dtend():
    """Tellspin sends bare dates; any other form means the feed changed."""
    shift = {"DTSTART": "20261130", "DTEND": "20261205T000000Z"}
    with pytest.raises(SystemExit, match="unreadable DTEND"):
        agb.covers(shift, datetime(2026, 12, 1).date())


@pytest.mark.parametrize("value", ["2026122", "2026113", "202612022", "２０２６１２０２"])
def test_as_date_requires_exactly_eight_ascii_digits(value):
    assert agb.as_date(value) is None


def test_covers_fails_on_an_unreadable_dtstart():
    shift = {"DTSTART": "20261130T000000Z", "DTEND": "20261205"}
    with pytest.raises(SystemExit, match="unreadable DTSTART"):
        agb.covers(shift, datetime(2026, 12, 1).date())


def test_covers_fails_on_a_missing_dtstart():
    with pytest.raises(SystemExit, match="unreadable DTSTART"):
        agb.covers({"DTEND": "20261205"}, datetime(2026, 12, 1).date())


def test_next_shifts_picks_the_soonest_upcoming_shift():
    saturday = datetime(2026, 12, 5).date()
    past = {"DTSTART": "20261130", "DTEND": "20261205"}
    soonest = {"DTSTART": "20261208", "DTEND": "20261212"}
    later = {"DTSTART": "20261214", "DTEND": "20261219"}
    assert agb.next_shifts([later, past, soonest], saturday) == [soonest]


def test_next_shifts_returns_every_shift_sharing_the_soonest_start():
    saturday = datetime(2026, 12, 5).date()
    one = {"DTSTART": "20261207", "DTEND": "20261212"}
    two = {"DTSTART": "20261207", "DTEND": "20261210"}
    assert agb.next_shifts([one, two], saturday) == [one, two]


def test_next_shifts_is_empty_when_nothing_is_to_come():
    saturday = datetime(2026, 12, 5).date()
    assert agb.next_shifts([{"DTSTART": "20261130", "DTEND": "20261205"}], saturday) == []


def test_event_people_reads_the_id_and_name():
    (parsed,) = agb.parse_events(feed(event("20261130", "20261205", "Alex", "U07KCKZQ08K")))
    assert agb.event_people(parsed) == (["U07KCKZQ08K"], "Alex")


def test_event_people_reads_multiple_ids():
    (parsed,) = agb.parse_events(
        feed(event("20261130", "20261205", "Alex", "U07KCKZQ08K U03JU1P8Y5B"))
    )
    assert agb.event_people(parsed)[0] == ["U07KCKZQ08K", "U03JU1P8Y5B"]


def test_event_people_unescapes_ical_text():
    ev = {"DESCRIPTION": "On-call: Smith\\, Jo\\nSlack IDs: U07KCKZQ08K"}
    assert agb.event_people(ev) == (["U07KCKZQ08K"], "Smith, Jo")


@pytest.mark.parametrize("url", ["file:///etc/passwd", "http://example.test/x", "ftp://x/y"])
def test_fetch_refuses_non_https_urls(url):
    with pytest.raises(SystemExit, match="only https"):
        agb.fetch(url)


def test_redirects_to_http_are_refused():
    handler = agb.HttpsOnlyRedirects()
    request = agb.urllib.request.Request("https://example.test/feed.ics")
    with pytest.raises(SystemExit, match="non-https"):
        handler.redirect_request(
            request, None, 302, "Found", {}, "http://example.test/feed.ics"
        )


def test_redirects_to_https_are_followed():
    handler = agb.HttpsOnlyRedirects()
    request = agb.urllib.request.Request("https://example.test/feed.ics")
    followed = handler.redirect_request(
        request, None, 302, "Found", {}, "https://other.test/feed.ics"
    )
    assert followed.full_url == "https://other.test/feed.ics"


def test_event_people_falls_back_to_the_summary():
    text = "\n".join(
        [
            "BEGIN:VEVENT",
            "DTSTART;VALUE=DATE:20261130",
            "DTEND;VALUE=DATE:20261205",
            "SUMMARY:Python Greenerbuild - Alex",
            "END:VEVENT",
        ]
    )
    (parsed,) = agb.parse_events(text)
    assert agb.event_people(parsed) == ([], "Alex")


# --- the Slack-id to GitHub map -------------------------------------------


def test_parse_map_reads_a_json_object():
    assert agb.parse_map('{"U1": "iris-ho"}') == {"U1": "iris-ho"}


def test_parse_map_rejects_bad_json():
    with pytest.raises(SystemExit, match="::error::"):
        agb.parse_map("nope")


def test_parse_map_requires_a_value():
    with pytest.raises(SystemExit, match="::error::"):
        agb.parse_map("")


def test_load_map_prefers_an_inline_map(monkeypatch):
    monkeypatch.setattr(agb, "fetch", lambda url: pytest.fail("url was fetched"))
    assert agb.load_map('{"U1": "iris-ho"}', "https://maps.test/x") == {"U1": "iris-ho"}


def test_load_map_fetches_the_url(monkeypatch):
    monkeypatch.setattr(agb, "fetch", lambda url: '{"U1": "iris-ho"}')
    assert agb.load_map("", "https://maps.test/x") == {"U1": "iris-ho"}


def test_load_map_requires_one_of_them(monkeypatch):
    monkeypatch.setattr(agb, "fetch", lambda url: pytest.fail("url was fetched"))
    with pytest.raises(SystemExit, match="::error::"):
        agb.load_map("", "")


def test_load_map_reports_a_fetch_failure(monkeypatch):
    def boom(url):
        raise OSError("connection refused")

    monkeypatch.setattr(agb, "fetch", boom)
    with pytest.raises(SystemExit, match="::error::"):
        agb.load_map("", "https://maps.test/x")


def test_login_for_prefers_the_slack_id():
    assert agb.login_for(["U1"], "Alex", {"U1": "by-id", "Alex": "by-name"}) == "by-id"


def test_login_for_falls_back_to_the_name():
    assert agb.login_for(["U9"], "Alex", {"Alex": "by-name"}) == "by-name"


def test_login_for_returns_none_when_unmapped():
    assert agb.login_for(["U9"], "Nobody", {}) is None


# --- the author gate ------------------------------------------------------


def test_parse_associations_defaults_to_the_team():
    assert agb.parse_associations("") == ["MEMBER", "OWNER", "COLLABORATOR"]


def test_parse_associations_reads_a_list():
    assert agb.parse_associations('["NONE"]') == ["NONE"]


def test_parse_associations_reads_an_empty_list_as_skip_nobody():
    assert agb.parse_associations("[]") == []


def test_parse_associations_rejects_bad_json():
    with pytest.raises(SystemExit, match="::error::"):
        agb.parse_associations("MEMBER")


# --- main -----------------------------------------------------------------


class FakeRun:
    """Records gh calls and, like GitHub, returns the issue with its assignees.

    ``ignore`` names logins GitHub silently drops, as it does for a user who
    cannot be assigned.
    """

    def __init__(self, fail=False, ignore=(), lowercase=False):
        self.calls = []
        self.fail = fail
        self.lowercase = lowercase
        self.ignore = {login.lower() for login in ignore}

    def __call__(self, args, **kwargs):
        self.calls.append(args)
        if self.fail:
            raise subprocess.CalledProcessError(
                1, args, stderr="gh: Bad credentials (HTTP 401)"
            )
        logins = [a.split("=", 1)[1] for a in args if a.startswith("assignees[]=")]
        issue = {
            "assignees": [
                {"login": login.lower() if self.lowercase else login}
                for login in logins
                if login.lower() not in self.ignore
            ]
        }
        return subprocess.CompletedProcess(
            args, 0, stdout=json.dumps(issue), stderr=""
        )

    def logins(self):
        for args in self.calls:
            values = [a.split("=", 1)[1] for a in args if a.startswith("assignees[]=")]
            if values:
                return values
        return None


MAP_URL = "https://maps.test/github-map.json"
SHARED_MAP = {"U07KCKZQ08K": "alex-gh"}


def set_env(monkeypatch, number="7", github_map=""):
    monkeypatch.setenv("ICS_URL", "https://example.test/feed.ics")
    monkeypatch.setenv("NUMBER", number)
    monkeypatch.setenv("GITHUB_MAP", github_map)
    monkeypatch.setenv("GITHUB_MAP_URL", MAP_URL)
    monkeypatch.setenv("GH_REPO", "mongodb/pymongo")
    monkeypatch.delenv("DRY_RUN", raising=False)
    monkeypatch.delenv("SKIP_ASSOCIATIONS", raising=False)
    monkeypatch.delenv("AUTHOR_ASSOCIATION", raising=False)
    monkeypatch.delenv("MODE", raising=False)
    monkeypatch.delenv("MAX_AGE_DAYS", raising=False)


def stub(monkeypatch, feed_text, map_text=None):
    """Stand in the network: the map URL and the feed URL return canned text."""
    map_body = json.dumps(SHARED_MAP) if map_text is None else map_text
    fetched = []

    def fetch(url):
        fetched.append(url)
        return map_body if url == MAP_URL else feed_text

    monkeypatch.setattr(agb, "fetch", fetch)
    run = FakeRun()
    run.fetched = fetched
    monkeypatch.setattr(subprocess, "run", run)
    return run


COVERING = event(ymd(today()), ymd(today() + timedelta(days=2)), "Alex", "U07KCKZQ08K")
PAST = event("20200101", "20200105", "Alex", "U07KCKZQ08K")


def test_assigns_the_member_on_call(monkeypatch):
    set_env(monkeypatch)
    run = stub(monkeypatch, feed(COVERING))

    assert agb.main() == 0
    assert run.logins() == ["alex-gh"]


def test_the_shared_map_is_fetched_by_default(monkeypatch):
    set_env(monkeypatch)
    run = stub(monkeypatch, feed(COVERING))

    assert agb.main() == 0
    assert MAP_URL in run.fetched
    assert run.logins() == ["alex-gh"]


def test_an_inline_map_overrides_the_shared_one(monkeypatch):
    set_env(monkeypatch, github_map='{"U07KCKZQ08K": "inline-gh"}')
    run = stub(monkeypatch, feed(COVERING))

    assert agb.main() == 0
    assert MAP_URL not in run.fetched
    assert run.logins() == ["inline-gh"]


def test_a_team_member_is_not_assigned(monkeypatch):
    """The whole point: a maintainer's own pull request is left alone."""
    set_env(monkeypatch)
    monkeypatch.setenv("AUTHOR_ASSOCIATION", "MEMBER")
    monkeypatch.setattr(agb, "fetch", lambda url: pytest.fail("feed was fetched"))
    run = FakeRun()
    monkeypatch.setattr(subprocess, "run", run)

    assert agb.main() == 0
    assert run.calls == []


def test_an_outside_contributor_is_assigned(monkeypatch):
    set_env(monkeypatch)
    monkeypatch.setenv("AUTHOR_ASSOCIATION", "CONTRIBUTOR")
    run = stub(monkeypatch, feed(COVERING))

    assert agb.main() == 0
    assert run.logins() == ["alex-gh"]


def test_mapping_by_name_works(monkeypatch):
    set_env(monkeypatch, github_map='{"Alex": "alex-gh"}')
    run = stub(monkeypatch, feed(COVERING))

    assert agb.main() == 0
    assert run.logins() == ["alex-gh"]


def test_no_shift_today_warns_and_succeeds(monkeypatch, capsys):
    set_env(monkeypatch)
    run = stub(monkeypatch, feed(PAST))

    assert agb.main() == 0
    assert run.calls == []
    assert "::warning::" in capsys.readouterr().out


def test_a_weekend_assigns_the_next_shifts_person(monkeypatch):
    set_env(monkeypatch)
    monkeypatch.setattr(agb, "current_day", lambda: datetime(2026, 12, 5).date())
    run = stub(monkeypatch, feed(event("20261207", "20261212", "Alex", "U07KCKZQ08K")))

    assert agb.main() == 0
    assert run.logins() == ["alex-gh"]


def test_a_weekend_skips_past_a_monday_gap_to_the_next_shift(monkeypatch):
    """A Monday holiday: the next shift starts Tuesday, and its person gets it."""
    set_env(monkeypatch)
    monkeypatch.setattr(agb, "current_day", lambda: datetime(2026, 12, 5).date())
    run = stub(
        monkeypatch,
        feed(
            event("20261130", "20261205", "Iris", "U03JU1P8Y5B"),
            event("20261215", "20261219", "Iris", "U03JU1P8Y5B"),
            event("20261208", "20261212", "Alex", "U07KCKZQ08K"),
        ),
    )

    assert agb.main() == 0
    assert run.logins() == ["alex-gh"]


def test_a_shift_covering_the_weekend_wins_over_the_next_one(monkeypatch):
    set_env(monkeypatch)
    monkeypatch.setattr(agb, "current_day", lambda: datetime(2026, 12, 5).date())
    run = stub(
        monkeypatch,
        feed(
            event("20261130", "20261207", "Alex", "U07KCKZQ08K"),
            event("20261207", "20261212", "Iris", "U03JU1P8Y5B"),
        ),
    )

    assert agb.main() == 0
    assert run.logins() == ["alex-gh"]


def test_a_feed_that_is_not_a_calendar_is_fatal(monkeypatch):
    set_env(monkeypatch)
    run = stub(monkeypatch, "<html>Sign in to Slack</html>")

    with pytest.raises(SystemExit, match="not an iCal calendar"):
        agb.main()
    assert run.calls == []


def test_a_weekend_with_no_upcoming_shift_warns(monkeypatch, capsys):
    set_env(monkeypatch)
    monkeypatch.setattr(agb, "current_day", lambda: datetime(2026, 12, 5).date())
    run = stub(monkeypatch, feed(PAST))

    assert agb.main() == 0
    assert run.calls == []
    assert "::warning::" in capsys.readouterr().out


def test_an_unmapped_member_is_fatal(monkeypatch):
    set_env(monkeypatch, github_map='{"SomeoneElse": "x"}')
    stub(monkeypatch, feed(COVERING))

    with pytest.raises(SystemExit, match="::error::"):
        agb.main()


def test_one_unmapped_member_among_mapped_ones_is_fatal(monkeypatch):
    """The mapped member is still assigned, but the run fails on the other."""
    set_env(monkeypatch)
    covering_iris = event(
        ymd(today()), ymd(today() + timedelta(days=2)), "Iris", "U03JU1P8Y5B"
    )
    run = stub(monkeypatch, feed(COVERING, covering_iris))

    with pytest.raises(SystemExit, match="Iris on greenerbuild but not in github_map"):
        agb.main()
    assert run.logins() == ["alex-gh"]


def test_dry_run_assigns_nobody(monkeypatch):
    set_env(monkeypatch)
    monkeypatch.setenv("DRY_RUN", "true")
    run = stub(monkeypatch, feed(COVERING))

    assert agb.main() == 0
    assert run.calls == []


def test_a_fetch_failure_is_fatal(monkeypatch):
    set_env(monkeypatch)

    def fetch(url):
        if url == MAP_URL:
            return json.dumps(SHARED_MAP)
        raise OSError("connection refused")

    monkeypatch.setattr(agb, "fetch", fetch)
    monkeypatch.setattr(subprocess, "run", FakeRun())

    with pytest.raises(SystemExit, match="::error::"):
        agb.main()


def test_a_missing_number_is_fatal(monkeypatch):
    set_env(monkeypatch, number="")
    monkeypatch.setattr(agb, "fetch", lambda url: pytest.fail("feed was fetched"))
    monkeypatch.setattr(subprocess, "run", FakeRun())

    with pytest.raises(SystemExit, match="::error::"):
        agb.main()


def test_a_login_github_silently_drops_is_fatal(monkeypatch):
    set_env(monkeypatch)
    stub(monkeypatch, feed(COVERING))
    monkeypatch.setattr(subprocess, "run", FakeRun(ignore=["alex-gh"]))

    with pytest.raises(SystemExit, match="did not assign #7 to alex-gh"):
        agb.main()


def test_assignee_check_ignores_login_case(monkeypatch):
    set_env(monkeypatch)
    stub(monkeypatch, feed(COVERING), map_text=json.dumps({"U07KCKZQ08K": "Alex-GH"}))
    monkeypatch.setattr(subprocess, "run", FakeRun(lowercase=True))

    # GitHub reports the login in its own case, so a case-only difference
    # between the map and the response is not a missing assignee.
    assert agb.main() == 0


def test_a_gh_failure_is_fatal(monkeypatch):
    set_env(monkeypatch)
    stub(monkeypatch, feed(COVERING))
    monkeypatch.setattr(subprocess, "run", FakeRun(fail=True))

    with pytest.raises(SystemExit, match="Bad credentials"):
        agb.main()


# --- sweep mode -----------------------------------------------------------


NOW = datetime.now(timezone.utc)


def pull(number, association="CONTRIBUTOR", days_old=1, draft=False, assignees=0):
    return {
        "number": number,
        "draft": draft,
        "created_at": (NOW - timedelta(days=days_old)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "association": association,
        "assignees": assignees,
    }


class SweepRun(FakeRun):
    """FakeRun that also answers the pull request listing."""

    def __init__(self, pulls, **kwargs):
        super().__init__(**kwargs)
        self.pulls = pulls

    def __call__(self, args, **kwargs):
        if "--paginate" in args:
            self.calls.append(args)
            out = "\n".join(json.dumps(p) for p in self.pulls)
            return subprocess.CompletedProcess(args, 0, stdout=out, stderr="")
        return super().__call__(args, **kwargs)

    def assigned(self):
        return [
            next(a for a in args if a.startswith("repos/") and "issues/" in a).split("/")[4]
            for args in self.calls
            if "--paginate" not in args
        ]


def sweep(monkeypatch, pulls, **kwargs):
    set_env(monkeypatch, number="")
    monkeypatch.setenv("MODE", "sweep")
    stub(monkeypatch, feed(COVERING))
    run = SweepRun(pulls, **kwargs)
    monkeypatch.setattr(subprocess, "run", run)
    return run


def test_sweep_assigns_every_unassigned_outside_pull(monkeypatch):
    run = sweep(
        monkeypatch,
        [pull(1), pull(2, association="NONE"), pull(3, association="FIRST_TIME_CONTRIBUTOR")],
    )

    assert agb.main() == 0
    assert run.assigned() == ["1", "2", "3"]


def test_sweep_leaves_the_teams_pulls_alone(monkeypatch):
    run = sweep(
        monkeypatch,
        [pull(1, "MEMBER"), pull(2, "OWNER"), pull(3, "COLLABORATOR"), pull(4)],
    )

    assert agb.main() == 0
    assert run.assigned() == ["4"]


def test_sweep_skips_assigned_draft_and_old_pulls(monkeypatch):
    run = sweep(
        monkeypatch,
        [pull(1, assignees=1), pull(2, draft=True), pull(3, days_old=30), pull(4)],
    )

    assert agb.main() == 0
    assert run.assigned() == ["4"]


def test_sweep_max_age_days_is_configurable(monkeypatch):
    run = sweep(monkeypatch, [pull(1, days_old=30), pull(2, days_old=40)])
    monkeypatch.setenv("MAX_AGE_DAYS", "35")

    assert agb.main() == 0
    assert run.assigned() == ["1"]


def test_sweep_rejects_a_bad_max_age(monkeypatch):
    sweep(monkeypatch, [])
    monkeypatch.setenv("MAX_AGE_DAYS", "soon")

    with pytest.raises(SystemExit, match="max_age_days"):
        agb.main()


def test_sweep_with_nothing_to_assign_succeeds(monkeypatch):
    run = sweep(monkeypatch, [pull(1, "MEMBER")])

    assert agb.main() == 0
    assert run.assigned() == []


def test_sweep_dry_run_assigns_nobody(monkeypatch):
    run = sweep(monkeypatch, [pull(1)])
    monkeypatch.setenv("DRY_RUN", "true")

    assert agb.main() == 0
    assert run.assigned() == []


def test_sweep_ignores_the_event_author_association(monkeypatch):
    run = sweep(monkeypatch, [pull(1)])
    monkeypatch.setenv("AUTHOR_ASSOCIATION", "MEMBER")

    assert agb.main() == 0
    assert run.assigned() == ["1"]


def test_sweep_keeps_going_after_one_failure_then_fails(monkeypatch):
    run = sweep(monkeypatch, [pull(1), pull(2)])
    calls = []
    original = run.__call__

    def flaky(args, **kwargs):
        if "--paginate" not in args:
            calls.append(args)
            if len(calls) == 1:
                raise subprocess.CalledProcessError(1, args, stderr="gh: Not Found (HTTP 404)")
        return original(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", flaky)

    with pytest.raises(SystemExit, match="1 pull request"):
        agb.main()
    assert len(calls) == 2


def test_sweep_still_fails_on_a_broken_feed_with_nothing_to_assign(monkeypatch):
    sweep(monkeypatch, [])
    monkeypatch.setattr(
        agb,
        "fetch",
        lambda url: json.dumps(SHARED_MAP) if url == MAP_URL else "<html>Sign in</html>",
    )

    with pytest.raises(SystemExit, match="not an iCal calendar"):
        agb.main()


def test_an_unknown_mode_is_fatal(monkeypatch):
    set_env(monkeypatch)
    monkeypatch.setenv("MODE", "everything")

    with pytest.raises(SystemExit, match="mode must be"):
        agb.main()


# --- the gh call ----------------------------------------------------------


def test_assign_targets_the_issues_assignees_endpoint(monkeypatch):
    run = FakeRun()
    monkeypatch.setattr(subprocess, "run", run)

    agb.assign("42", ["iris-ho"], dry_run=False)

    args = run.calls[0]
    assert "repos/{owner}/{repo}/issues/42/assignees" in args
    assert "--method" in args and "POST" in args
    assert "assignees[]=iris-ho" in args


# --- a real Tellspin feed -------------------------------------------------


REAL_FEED = """\
BEGIN:VCALENDAR
VERSION:2.0
PRODID:icalendar-ruby
CALSCALE:GREGORIAN
BEGIN:VTIMEZONE
TZID:America/New_York
END:VTIMEZONE
BEGIN:VEVENT
DTSTAMP:20261201T234840Z
UID:63a25d00cbd8d7184ad562b1813eb7d4
DTSTART;VALUE=DATE:20261130
DTEND;VALUE=DATE:20261205
DESCRIPTION:On-call: Alex\\nSlack IDs: U07KCKZQ08K
SUMMARY:Python Greenerbuild - Alex
END:VEVENT
BEGIN:VEVENT
DTSTAMP:20261201T234840Z
UID:7dcdb38e60d3be3c0eefcfedb095db7d
DTSTART;VALUE=DATE:20261207
DTEND;VALUE=DATE:20261212
DESCRIPTION:On-call: Iris\\nSlack IDs: U03JU1P8Y5B
SUMMARY:Python Greenerbuild - Iris
END:VEVENT
END:VCALENDAR
"""


def test_a_real_feed_picks_the_shift_covering_a_day():
    events = agb.parse_events(REAL_FEED)
    shifts = [e for e in events if agb.covers(e, datetime(2026, 12, 3).date())]
    assert len(shifts) == 1
    assert agb.event_people(shifts[0]) == (["U07KCKZQ08K"], "Alex")
