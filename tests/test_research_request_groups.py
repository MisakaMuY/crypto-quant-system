"""Request list is grouped by 用途 without hiding rows or changing their order."""

from app.pages.research import request_group_key, request_groups


def row(category, state="PENDING", identity="x"):
    return {"category": category, "state": state, "id": identity}


def test_iteration_review_group_comes_before_engineering_help():
    rows = [row("ENGINEERING_HELP", identity="e1"), row("ITERATION_REVIEW", identity="i1")]

    groups = request_groups(rows)

    assert [group["label"] for group in groups] == ["量策复盘", "工程排查"]
    assert groups[0]["rows"] == [rows[1]]
    assert groups[1]["rows"] == [rows[0]]


def test_group_counts_cover_pending_and_reviewed():
    rows = [
        row("ENGINEERING_HELP", "PENDING", "a"),
        row("ENGINEERING_HELP", "REVIEWED", "b"),
        row("ITERATION_REVIEW", "PENDING", "c"),
    ]

    groups = {group["category"]: group for group in request_groups(rows)}

    assert groups["ENGINEERING_HELP"]["pending"] == 1
    assert len(groups["ENGINEERING_HELP"]["rows"]) == 2
    assert groups["ITERATION_REVIEW"]["pending"] == 1
    assert len(groups["ITERATION_REVIEW"]["rows"]) == 1


def test_order_inside_a_group_is_preserved():
    rows = [
        row("ENGINEERING_HELP", identity="newest"),
        row("ENGINEERING_HELP", identity="older"),
        row("ENGINEERING_HELP", identity="oldest"),
    ]

    assert [item["id"] for item in request_groups(rows)[0]["rows"]] == [
        "newest",
        "older",
        "oldest",
    ]


def test_empty_group_is_omitted():
    groups = request_groups([row("ITERATION_REVIEW")])

    assert [group["label"] for group in groups] == ["量策复盘"]


def test_unknown_category_stays_visible_under_engineering_help():
    rows = [row("FUTURE_CATEGORY", identity="u1")]

    groups = request_groups(rows)

    assert [group["label"] for group in groups] == ["工程排查"]
    assert groups[0]["rows"] == rows
    assert request_group_key(rows[0]) == "ENGINEERING_HELP"


def test_no_requests_means_no_groups():
    assert request_groups([]) == []
