"""리플레이 표시용 반이닝 탐색과 기록 기반 타순 복원을 담당한다."""

from contextlib import closing
from pathlib import Path

from .data import (
    SEASONS,
    ReplayError,
    Row,
    boundary_id,
    open_readonly,
    resolve_boundary,
)


ORDER_SIZE = 9
SIDES = ("away", "home")
HALVES = ("top", "bot")


def half_boundary(
    standard_path: Path,
    game_id: str,
    boundary: str,
    inning: int,
    half: str,
) -> str:
    """같은 경기에서 요청한 반이닝의 첫 실제 타석을 찾는다.

    기존 재생 경계 검증을 재사용하며 누락되거나 생략된
    반이닝에는 새로운 타석 번호를 생성하지 않는다.
    """
    if half not in HALVES or inning < 1:
        raise ReplayError("이닝 또는 초·말 선택이 올바르지 않습니다.")

    with closing(open_readonly(standard_path)) as db:
        game = db.execute(
            """
            SELECT season, competition
            FROM games
            WHERE game_id = ?
            """,
            (game_id,),
        ).fetchone()

        if (
            game is None
            or game["season"] not in SEASONS
            or game["competition"] != "regular"
        ):
            raise ReplayError("지원 경기 정보가 없습니다.", 404)

        rows = [
            dict(row)
            for row in db.execute(
                """
                SELECT pa_number, inning, half
                FROM plate_appearances
                WHERE game_id = ?
                ORDER BY pa_number
                """,
                (game_id,),
            )
        ]

    if not rows:
        raise ReplayError("타석 기록이 없습니다.", 404)

    resolve_boundary(
        game_id,
        boundary,
        rows,
        "stay",
    )

    for row in rows:
        if row["inning"] == inning and row["half"] == half:
            return boundary_id(game_id, row["pa_number"])

    raise ReplayError(
        "선택한 반이닝의 재생 기록이 없습니다.",
        404,
    )


def empty_order() -> Row:
    """관측 전에는 모든 타순을 미관측 상태로 둔다."""
    return {
        "slots": [
            {
                "order": number,
                "players": [],
                "last_pa": None,
            }
            for number in range(1, ORDER_SIZE + 1)
        ],
        "completed_pa": 0,
        "interrupted": False,
        "reason": None,
        "current_slot": None,
        "status": "not_started",
    }


def interrupt(order: Row, reason: str) -> None:
    """최초 불확실성의 원인을 보존하고 이후 복원을 중단한다."""
    if not order["interrupted"]:
        order["interrupted"] = True
        order["reason"] = reason

    order["current_slot"] = None


def half_number(inning: int, half: str) -> int:
    """반이닝을 시간 순서 비교용 정수로 변환한다."""
    return (inning - 1) * 2 + int(half == "bot")


def append_appearance(order: Row, event: Row) -> None:
    """확인 가능한 타석을 기록 기반 타순 한 칸에 연결한다."""
    if order["interrupted"]:
        return

    batter = event["batter"]
    end_batter = event["end_batter"]

    if (
        not event["eligible"]
        or event["event"] is None
        or event["pre"] is None
        or event["post"] is None
        or batter is None
        or end_batter is None
    ):
        interrupt(order, "unverified_plate_appearance")
        return

    participants = []

    for player in (batter, end_batter):
        if (
            not player.get("player_id")
            or player.get("team_id") != event["attacking_team_id"]
        ):
            interrupt(order, "invalid_participant")
            return

        if not any(
            item["player_id"] == player["player_id"]
            for item in participants
        ):
            participants.append(player)

    index = order["completed_pa"] % ORDER_SIZE
    slot = order["slots"][index]

    # 이미 다른 타순에서 확인된 선수가 등장하면
    # 순환 가정과 실제 관측이 충돌한 것으로 본다.
    other_ids = {
        player["player_id"]
        for position, item in enumerate(order["slots"])
        if position != index
        for player in item["players"]
    }

    if any(
        player["player_id"] in other_ids
        for player in participants
    ):
        interrupt(order, "batting_order_conflict")
        return

    for player in participants:
        history = slot["players"]

        if (
            not history
            or history[-1]["player_id"] != player["player_id"]
        ):
            # 공식 교체 유형은 확인하지 않고 관측 순서만 보존한다.
            history.append(dict(player))

    slot["last_pa"] = event["pa_number"]
    order["completed_pa"] += 1
    order["current_slot"] = index + 1


def batting_orders(events: list[Row]) -> Row:
    """현재 재생 경계 내 유효 타석만 이용해 양 팀 타순을 복원한다.

    공식 타순 자료를 대신하는 표시용 파생 정보다.
    불완전한 타석이나 순서 누락을 발견하면 임의 복원하지 않는다.
    """
    orders = {
        side: empty_order()
        for side in SIDES
    }

    previous = None

    for number, event in enumerate(events, start=1):
        for order in orders.values():
            order["current_slot"] = None

        inning = event["inning"]
        half = event["half"]

        # 전체 경기 타석 번호가 이어져야 양 팀의
        # 공격 순서를 정확하게 구분할 수 있다.
        if (
            event["pa_number"] != number
            or not isinstance(inning, int)
            or inning < 1
            or half not in HALVES
        ):
            for order in orders.values():
                interrupt(order, "record_sequence_gap")

            break

        pre = event["pre"]
        side = "away" if half == "top" else "home"

        if previous is None:
            if (
                inning != 1
                or half != "top"
                or pre is None
                or pre["outs"] != 0
                or pre["home_score"] != 0
                or pre["away_score"] != 0
                or any(base is not None for base in pre["bases"])
            ):
                for order in orders.values():
                    interrupt(order, "game_start_unverified")

                break

        else:
            previous_half = half_number(
                previous["inning"],
                previous["half"],
            )
            current_half = half_number(inning, half)

            if current_half not in (
                previous_half,
                previous_half + 1,
            ):
                for order in orders.values():
                    interrupt(order, "half_sequence_gap")

                break

            if current_half != previous_half:
                previous_post = previous["post"]

                if (
                    previous_post is None
                    or previous_post["outs"] != 3
                    or pre is None
                    or pre["outs"] != 0
                ):
                    for order in orders.values():
                        interrupt(order, "half_boundary_unverified")

                    break

            elif (
                previous["post"] is not None
                and previous["post"]["outs"] == 3
            ):
                for order in orders.values():
                    interrupt(order, "half_boundary_conflict")

                break

        append_appearance(orders[side], event)
        previous = event

    for order in orders.values():
        if order["interrupted"]:
            order["status"] = "interrupted"

        elif all(slot["players"] for slot in order["slots"]):
            order["status"] = "all_slots_observed"

        elif order["completed_pa"] > 0:
            order["status"] = "partial"

    return {
        "kind": "record_inferred_batting_order",
        "official": False,
        **orders,
    }


def add_presentation(payload: Row) -> Row:
    """기존 리플레이 응답 계약에 표시용 타순 정보만 추가한다."""
    return {
        **payload,
        "batting_order": batting_orders(payload["events"]),
    }