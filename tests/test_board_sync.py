"""scripts/ci/board_sync.py moves Kanban cards to follow pull requests and parents."""

import importlib.util
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ci" / "board_sync.py"
_spec = importlib.util.spec_from_file_location("board_sync", SCRIPT)
board_sync = importlib.util.module_from_spec(_spec)
sys.modules["board_sync"] = board_sync  # dataclasses look their module up by name
_spec.loader.exec_module(board_sync)

REPO = "open-flight/openflight"
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)


def pull_state(number, *, draft=False, changed_at=T0):
    return board_sync.PullState(key=f"{REPO}#{number}", is_draft=draft, changed_at=changed_at)


def pull_card(number, status, *, status_at=T0, mentions=(), **state):
    return board_sync.Card(
        item_id=f"item-{number}",
        key=f"{REPO}#{number}",
        kind="pull",
        status=status,
        status_at=status_at,
        pull=pull_state(number, **state),
        mentions=frozenset(f"{REPO}#{n}" for n in mentions),
    )


def issue_card(number, status, *, status_at=T0, parent=None, closing_pulls=()):
    return board_sync.Card(
        item_id=f"item-{number}",
        key=f"{REPO}#{number}",
        kind="issue",
        status=status,
        status_at=status_at,
        parent=f"{REPO}#{parent}" if parent else None,
        closing_pulls=tuple(closing_pulls),
    )


def planned(cards):
    """The planned moves as {card number: target column}."""
    return {
        int(move.card.key.rsplit("#", 1)[1]): move.target for move in board_sync.plan_moves(cards)
    }


# --- Pull request cards ---------------------------------------------------


@pytest.mark.parametrize("status", [None, "Backlog", "Ready"])
def test_ready_pull_request_leaves_the_untriaged_columns(status):
    # Parked in Backlog long after it opened: still moved, a PR never belongs there.
    card = pull_card(10, status, status_at=T0 + 48 * HOUR)
    assert planned([card]) == {10: "In review"}


def test_draft_pull_request_goes_to_in_progress():
    assert planned([pull_card(10, "Backlog", draft=True)]) == {10: "In progress"}


def test_pull_request_in_the_right_column_is_not_moved():
    cards = [pull_card(10, "In review"), pull_card(11, "In progress", draft=True)]
    assert planned(cards) == {}


def test_marking_a_draft_ready_moves_it_to_in_review():
    card = pull_card(10, "In progress", status_at=T0, changed_at=T0 + HOUR)
    assert planned([card]) == {10: "In review"}


def test_converting_to_draft_moves_it_back_to_in_progress():
    card = pull_card(10, "In review", status_at=T0, draft=True, changed_at=T0 + HOUR)
    assert planned([card]) == {10: "In progress"}


def test_ready_pull_request_parked_by_hand_stays_where_it_was_put():
    # Marked ready at T0, then dragged back to In progress a day later.
    card = pull_card(10, "In progress", status_at=T0 + 24 * HOUR, changed_at=T0)
    assert planned([card]) == {}


# --- Issues with pull requests --------------------------------------------


def test_issue_closed_by_a_ready_pull_request_goes_to_in_review():
    issue = issue_card(5, "Ready", closing_pulls=[pull_state(10, changed_at=T0 + HOUR)])
    assert planned([issue]) == {5: "In review"}


def test_issue_closed_only_by_drafts_goes_to_in_progress():
    issue = issue_card(
        5, "Backlog", closing_pulls=[pull_state(10, draft=True, changed_at=T0 + HOUR)]
    )
    assert planned([issue]) == {5: "In progress"}


def test_status_set_by_builtin_automation_right_after_the_event_does_not_block():
    # "Pull request linked to issue" sets In progress seconds after the PR opens.
    opened = T0 + HOUR
    issue = issue_card(
        5,
        "In progress",
        status_at=opened + timedelta(seconds=5),
        closing_pulls=[pull_state(10, changed_at=opened)],
    )
    assert planned([issue]) == {5: "In review"}


def test_issue_moved_by_hand_after_the_pull_request_event_is_left_alone():
    issue = issue_card(
        5, "In progress", status_at=T0 + 3 * HOUR, closing_pulls=[pull_state(10, changed_at=T0)]
    )
    assert planned([issue]) == {}


def test_a_new_draft_does_not_reopen_the_question_for_an_older_ready_pull_request():
    # Ready PR at T0, issue pulled back to In progress by hand, then a draft opens.
    issue = issue_card(
        5,
        "In progress",
        status_at=T0 + HOUR,
        closing_pulls=[
            pull_state(10, changed_at=T0),
            pull_state(11, draft=True, changed_at=T0 + 2 * HOUR),
        ],
    )
    assert planned([issue]) == {}


def test_issue_named_by_a_draft_pull_request_goes_to_in_progress():
    cards = [
        issue_card(5, "Backlog", status_at=T0),
        pull_card(10, "In progress", draft=True, changed_at=T0 + HOUR, mentions=[5]),
    ]
    assert planned(cards) == {5: "In progress"}


def test_naming_an_issue_never_pulls_it_out_of_in_review():
    cards = [
        issue_card(5, "In review", status_at=T0),
        pull_card(10, "In progress", draft=True, changed_at=T0 + HOUR, mentions=[5]),
    ]
    assert planned(cards) == {}


def test_named_issue_sent_back_to_backlog_by_hand_stays_there():
    cards = [
        issue_card(5, "Backlog", status_at=T0 + 3 * HOUR),
        pull_card(10, "In progress", draft=True, changed_at=T0, mentions=[5]),
    ]
    assert planned(cards) == {}


# --- Sub-issues -----------------------------------------------------------


def test_sub_issues_follow_a_parent_that_moved_after_them():
    cards = [
        issue_card(1, "In progress", status_at=T0 + HOUR),
        issue_card(2, "Backlog", status_at=T0, parent=1),
        issue_card(3, "Ready", status_at=T0, parent=1),
    ]
    assert planned(cards) == {2: "In progress", 3: "In progress"}


def test_sub_issue_moved_after_its_parent_keeps_its_own_column():
    cards = [
        issue_card(1, "In progress", status_at=T0),
        issue_card(2, "Backlog", status_at=T0 + HOUR, parent=1),
    ]
    assert planned(cards) == {}


def test_parent_moved_by_this_run_takes_the_whole_chain_with_it():
    cards = [
        # Listed child-first on purpose: order on the board must not matter.
        issue_card(3, "Backlog", status_at=T0 + 5 * HOUR, parent=2),
        issue_card(2, "Backlog", status_at=T0 + 5 * HOUR, parent=1),
        issue_card(1, "Ready", status_at=T0, closing_pulls=[pull_state(10, changed_at=T0 + HOUR)]),
    ]
    assert planned(cards) == {3: "In review", 2: "In review", 1: "In review"}


def test_sub_issue_with_its_own_pull_request_does_not_follow_the_parent():
    cards = [
        issue_card(1, "Backlog", status_at=T0 + 9 * HOUR),
        issue_card(2, "In review", status_at=T0 + HOUR, parent=1, closing_pulls=[pull_state(10)]),
        issue_card(3, "In progress", status_at=T0 + HOUR, parent=1),
        pull_card(11, "In progress", draft=True, mentions=[3]),
    ]
    assert planned(cards) == {}


def test_open_sub_issues_are_not_dragged_into_done():
    cards = [
        issue_card(1, "Done", status_at=T0 + HOUR),
        issue_card(2, "In progress", status_at=T0, parent=1),
    ]
    assert planned(cards) == {}


# --- Reading the board ----------------------------------------------------


def test_find_mentions_reads_plain_qualified_and_url_references():
    text = (
        "Part of #12, see open-flight/enclosure#3 and "
        "https://github.com/open-flight/openflight/issues/45#issuecomment-9."
    )
    assert board_sync.find_mentions(text, REPO) == {
        f"{REPO}#12",
        "open-flight/enclosure#3",
        f"{REPO}#45",
    }


def test_find_mentions_skips_template_comments_and_code():
    text = (
        '<!--\n- Reference related issues with "Fixes #123".\n-->\n'
        "Colour `#404` and\n```\nissue #500\n```\nbut really #7."
    )
    assert board_sync.find_mentions(text, REPO) == {f"{REPO}#7"}


def _pull_node(number, *, draft=False, state="OPEN", created="2026-12-01T10:00:00Z", events=()):
    return {
        "number": number,
        "state": state,
        "isDraft": draft,
        "createdAt": created,
        "repository": {"nameWithOwner": REPO},
        "timelineItems": {"nodes": [{"createdAt": at} for at in events]},
    }


def _item(item_id, content, status="Backlog", archived=False):
    return {
        "id": item_id,
        "isArchived": archived,
        "fieldValueByName": {"name": status, "updatedAt": "2026-12-01T09:00:00Z"}
        if status
        else None,
        "content": content,
    }


def test_cards_from_items_keeps_open_cards_and_reads_their_links():
    issue = {
        "__typename": "Issue",
        "number": 5,
        "state": "OPEN",
        "repository": {"nameWithOwner": REPO},
        "parent": {"number": 1, "repository": {"nameWithOwner": REPO}},
        "closedByPullRequestsReferences": {
            "nodes": [
                _pull_node(10, events=["2026-12-02T08:00:00Z"]),
                _pull_node(11, state="MERGED"),
            ]
        },
    }
    human_pull = {
        "__typename": "PullRequest",
        **_pull_node(10, draft=True),
        "title": "feat: thing (#5)",
        "body": None,
        "author": {"__typename": "User"},
    }
    bot_pull = {
        "__typename": "PullRequest",
        **_pull_node(12),
        "title": "build(deps): bump x",
        "body": "Upstream changelog: fixed #5",
        "author": {"__typename": "Bot"},
    }
    closed_issue = {**issue, "number": 6, "state": "CLOSED"}
    nodes = [
        _item("a", issue, status=None),
        _item("b", human_pull),
        _item("c", bot_pull),
        _item("d", closed_issue),
        _item("e", {**issue, "number": 7}, archived=True),
        _item("f", {"__typename": "DraftIssue"}),
        _item("g", None),
    ]

    cards = {card.item_id: card for card in board_sync.cards_from_items(nodes)}

    assert set(cards) == {"a", "b", "c"}
    assert cards["a"].status is None and cards["a"].status_at is None
    assert cards["a"].parent == f"{REPO}#1"
    # Only the open pull request counts, timed by its latest ready/draft event.
    assert [pull.key for pull in cards["a"].closing_pulls] == [f"{REPO}#10"]
    assert cards["a"].closing_pulls[0].changed_at == datetime(2026, 12, 2, 8, 0, tzinfo=UTC)
    assert cards["b"].pull.is_draft and cards["b"].mentions == {f"{REPO}#5"}
    assert cards["c"].mentions == frozenset()  # a bot's "#5" is another repo's number
