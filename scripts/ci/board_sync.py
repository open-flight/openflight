#!/usr/bin/env python3
"""Keep the Kanban board's Status column in step with pull requests and parents.

GitHub's built-in project workflows cannot tell a draft pull request from a
ready one and know nothing about sub-issues, so cards stay where they were
dropped. This script reads the whole board and moves cards by four rules:

1. An open pull request sits in In progress while it is a draft and in
   In review once it is ready.
2. An issue that an open pull request closes ("Fixes #12", or the sidebar
   link) goes to In review when one of those pull requests is ready, and to
   In progress when they are all drafts.
3. An issue in Backlog or Ready that an open pull request names in its title
   or description goes to In progress.
4. A sub-issue with no pull request of its own follows its parent when the
   parent's card moves.

A card moved by hand is left alone. Each rule reacts to an event (a pull
request opened, marked ready or converted to draft; a parent card moved) and
only moves a card whose Status was last set before that event. The one
exception: an open pull request never stays in Backlog or Ready.

The workflow's own GITHUB_TOKEN cannot reach an organization project, so the
token comes from BOARD_SYNC_TOKEN (or GH_TOKEN when run by hand). Without
--apply the script only prints the moves it would make.

Standard library only, so the workflow runs it without installing anything.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta

BACKLOG = "Backlog"
READY = "Ready"
IN_PROGRESS = "In progress"
IN_REVIEW = "In review"
DONE = "Done"
UNTRIAGED = (None, BACKLOG, READY)

# The built-in project workflows ("Item added to project", "Pull request linked
# to issue") set a Status a few seconds after the pull request event they react
# to. A Status set within this window counts as part of that event, not as a
# later move by hand.
AUTOMATION_GRACE = timedelta(minutes=2)

GRAPHQL_URL = "https://api.github.com/graphql"

BOARD_QUERY = """
query($owner: String!, $number: Int!, $cursor: String) {
  organization(login: $owner) {
    projectV2(number: $number) {
      id
      field(name: "Status") {
        ... on ProjectV2SingleSelectField { id options { id name } }
      }
      items(first: 50, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          isArchived
          fieldValueByName(name: "Status") {
            ... on ProjectV2ItemFieldSingleSelectValue { name updatedAt }
          }
          content {
            __typename
            ... on Issue {
              number
              state
              repository { nameWithOwner }
              parent { number repository { nameWithOwner } }
              closedByPullRequestsReferences(first: 10) { nodes { ...pull } }
            }
            ... on PullRequest {
              ...pull
              title
              body
              author { __typename }
            }
          }
        }
      }
    }
  }
}
fragment pull on PullRequest {
  number
  state
  isDraft
  createdAt
  repository { nameWithOwner }
  timelineItems(
    last: 1
    itemTypes: [READY_FOR_REVIEW_EVENT, CONVERT_TO_DRAFT_EVENT, REOPENED_EVENT]
  ) {
    nodes {
      ... on ReadyForReviewEvent { createdAt }
      ... on ConvertToDraftEvent { createdAt }
      ... on ReopenedEvent { createdAt }
    }
  }
}
"""

MOVE_MUTATION = """
mutation($project: ID!, $item: ID!, $field: ID!, $option: String!) {
  updateProjectV2ItemFieldValue(input: {
    projectId: $project, itemId: $item, fieldId: $field,
    value: { singleSelectOptionId: $option }
  }) { projectV2Item { id } }
}
"""

_HIDDEN_TEXT = re.compile(r"<!--.*?-->|```.*?```|~~~.*?~~~|`[^`\n]*`", re.DOTALL)
_BARE_REFERENCE = re.compile(r"(?<![\w/#&])#(\d+)\b")
_QUALIFIED_REFERENCE = re.compile(r"(?<![\w/.-])([\w.-]+/[\w.-]+)#(\d+)\b")
_URL_REFERENCE = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/issues/(\d+)")


@dataclass(frozen=True)
class PullState:
    """What the rules need to know about one open pull request."""

    key: str
    is_draft: bool
    # When it was opened, reopened, marked ready or converted to draft,
    # whichever came last.
    changed_at: datetime

    @property
    def target(self) -> str:
        return IN_PROGRESS if self.is_draft else IN_REVIEW


@dataclass(frozen=True)
class Card:
    """One open issue or pull request on the board."""

    item_id: str
    key: str
    kind: str  # "issue" or "pull"
    status: str | None
    status_at: datetime | None
    pull: PullState | None = None  # pull cards
    mentions: frozenset[str] = frozenset()  # pull cards: issues it names
    parent: str | None = None  # issue cards
    closing_pulls: tuple[PullState, ...] = ()  # issue cards


@dataclass(frozen=True)
class Move:
    card: Card
    target: str
    reason: str


def find_mentions(text: str, repository: str) -> frozenset[str]:
    """Issue keys ("owner/repo#12") named in a pull request's title and body.

    Template comments and code are skipped: the pull request template itself
    says 'Reference related issues with "Fixes #123"' inside a comment.
    """
    visible = _HIDDEN_TEXT.sub(" ", text)
    keys = {f"{repository}#{number}" for number in _BARE_REFERENCE.findall(visible)}
    for pattern in (_QUALIFIED_REFERENCE, _URL_REFERENCE):
        keys.update(f"{repo}#{number}" for repo, number in pattern.findall(visible))
    return frozenset(keys)


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _pull_state(node: dict) -> PullState:
    times = [node["createdAt"]]
    times += [event["createdAt"] for event in node["timelineItems"]["nodes"] if event]
    return PullState(
        key=f"{node['repository']['nameWithOwner']}#{node['number']}",
        is_draft=node["isDraft"],
        changed_at=max(_parse_time(value) for value in times),
    )


def cards_from_items(nodes: list[dict]) -> list[Card]:
    """Turn the board's GraphQL item nodes into the open cards the rules use."""
    cards = []
    for node in nodes:
        content = node.get("content") or {}
        kind = {"Issue": "issue", "PullRequest": "pull"}.get(content.get("__typename"))
        if kind is None or node["isArchived"] or content["state"] != "OPEN":
            continue
        repository = content["repository"]["nameWithOwner"]
        status = node.get("fieldValueByName") or {}
        common = {
            "item_id": node["id"],
            "key": f"{repository}#{content['number']}",
            "kind": kind,
            "status": status.get("name"),
            "status_at": _parse_time(status["updatedAt"]) if status.get("updatedAt") else None,
        }
        if kind == "pull":
            # Dependabot quotes upstream changelogs, whose "#123" are another
            # repository's numbers, so a bot's text names no issue of ours.
            is_bot = (content.get("author") or {}).get("__typename") == "Bot"
            text = f"{content['title']}\n{content.get('body') or ''}"
            cards.append(
                Card(
                    **common,
                    pull=_pull_state(content),
                    mentions=frozenset() if is_bot else find_mentions(text, repository),
                )
            )
        else:
            parent = content.get("parent")
            closing = content["closedByPullRequestsReferences"]["nodes"]
            cards.append(
                Card(
                    **common,
                    parent=(
                        f"{parent['repository']['nameWithOwner']}#{parent['number']}"
                        if parent
                        else None
                    ),
                    closing_pulls=tuple(
                        _pull_state(pull) for pull in closing if pull and pull["state"] == "OPEN"
                    ),
                )
            )
    return cards


def _untouched_since(card: Card, event_at: datetime) -> bool:
    """True when nobody has moved the card since the event."""
    return card.status_at is None or card.status_at <= event_at + AUTOMATION_GRACE


def _numbers(pulls: list[PullState]) -> str:
    return ", ".join("#" + pull.key.rsplit("#", 1)[1] for pull in pulls)


def _pull_card_move(card: Card) -> Move | None:
    pull = card.pull
    if card.status == pull.target:
        return None
    if card.status in UNTRIAGED or _untouched_since(card, pull.changed_at):
        state = "draft" if pull.is_draft else "ready for review"
        return Move(card, pull.target, f"pull request is {state}")
    return None


def _issue_pull_move(card: Card, mentioning: list[PullState]) -> Move | None:
    if card.closing_pulls:
        ready = [pull for pull in card.closing_pulls if not pull.is_draft]
        deciding = ready or list(card.closing_pulls)
        target = IN_REVIEW if ready else IN_PROGRESS
        reason = f"closed by {'ready' if ready else 'draft'} PR {_numbers(deciding)}"
    elif mentioning and card.status in UNTRIAGED:
        deciding = mentioning
        target = IN_PROGRESS
        reason = f"named by PR {_numbers(deciding)}"
    else:
        return None
    event_at = max(pull.changed_at for pull in deciding)
    if card.status == target or not _untouched_since(card, event_at):
        return None
    return Move(card, target, reason)


def plan_moves(cards: list[Card]) -> list[Move]:
    """The moves that bring the board in line with the rules, in card order."""
    by_key = {card.key: card for card in cards}
    mentioned_by: dict[str, list[PullState]] = {}
    for card in cards:
        for key in card.mentions:
            mentioned_by.setdefault(key, []).append(card.pull)

    moves: dict[str, Move] = {}
    for card in cards:
        if card.kind == "pull":
            move = _pull_card_move(card)
        else:
            move = _issue_pull_move(card, mentioned_by.get(card.key, []))
        if move:
            moves[card.key] = move

    visited: set[str] = set()

    def follow_parent(card: Card) -> None:
        if card.key in visited:
            return
        visited.add(card.key)
        parent = by_key.get(card.parent) if card.parent else None
        if parent is None or parent.kind != "issue":
            return
        follow_parent(parent)  # parents first, so a moved parent carries a whole chain
        if card.closing_pulls or card.key in mentioned_by:
            return  # its own pull request says more than its parent does
        parent_move = moves.get(parent.key)
        parent_status = parent_move.target if parent_move else parent.status
        if parent_status in (None, DONE) or parent_status == card.status:
            return
        parent_moved_later = card.status_at is None or (
            parent.status_at is not None and card.status_at < parent.status_at
        )
        if parent_move or parent_moved_later:
            number = parent.key.rsplit("#", 1)[1]
            moves[card.key] = Move(card, parent_status, f"parent #{number} moved")

    for card in cards:
        if card.kind == "issue":
            follow_parent(card)

    return [moves[card.key] for card in cards if card.key in moves]


def graphql(token: str, query: str, variables: dict) -> dict:
    request = urllib.request.Request(
        GRAPHQL_URL,
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as error:
        raise SystemExit(f"GitHub API returned {error.code}: {error.read().decode()}") from error
    if payload.get("errors"):
        raise SystemExit(f"GitHub API error: {json.dumps(payload['errors'])}")
    return payload["data"]


def fetch_board(token: str, owner: str, number: int) -> tuple[str, str, dict[str, str], list[dict]]:
    """The project id, Status field id, Status option ids by name, and item nodes."""
    nodes: list[dict] = []
    cursor = None
    while True:
        variables = {"owner": owner, "number": number, "cursor": cursor}
        project = graphql(token, BOARD_QUERY, variables)["organization"]["projectV2"]
        nodes += project["items"]["nodes"]
        page = project["items"]["pageInfo"]
        if not page["hasNextPage"]:
            break
        cursor = page["endCursor"]
    options = {option["name"]: option["id"] for option in project["field"]["options"]}
    return project["id"], project["field"]["id"], options, nodes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--owner", default="open-flight", help="organization that owns the board")
    parser.add_argument("--project", type=int, default=1, help="project number")
    parser.add_argument("--apply", action="store_true", help="move the cards (default: dry run)")
    args = parser.parse_args(argv)

    token = os.environ.get("BOARD_SYNC_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        print("Set BOARD_SYNC_TOKEN (or GH_TOKEN) to a token that can read the board.")
        return 2

    project_id, field_id, options, nodes = fetch_board(token, args.owner, args.project)
    moves = plan_moves(cards_from_items(nodes))
    for move in moves:
        card = move.card
        print(f"{card.kind} {card.key}: {card.status} -> {move.target} ({move.reason})")
        if args.apply:
            variables = {
                "project": project_id,
                "item": card.item_id,
                "field": field_id,
                "option": options[move.target],
            }
            graphql(token, MOVE_MUTATION, variables)
    verb = "Moved" if args.apply else "Dry run: would move"
    print(f"{verb} {len(moves)} of {len(nodes)} cards.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
