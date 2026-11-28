"""반이닝 이동, 타순 복원 및 개선된 웹 화면 계약을 검증한다."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen
import unittest

from src.replay.data import ReplayError, ReplayService, Row
from src.replay.presentation import (
    add_presentation,
    batting_orders,
    half_boundary,
)
from tests.replay.test_replay import (
    GAME_ID,
    create_fixture,
    synthetic_asset,
)
from tests.replay.test_replay_acceptance import (
    request_replay,
    running_server,
    verify_http_error,
)


def observed_event(
    number: int,
    batter_id: str,
    inning: int = 1,
    half: str = "top",
    pre_outs: int = 0,
    post_outs: int = 0,
    event_name: str | None = "single",
    eligible: bool = True,
    end_batter_id: str | None = None,
) -> Row:
    """타순 검사에 필요한 최소 합성 관측 자료를 생성한다."""
    team_id = 2007 if half == "top" else 2003

    batter = {
        "player_id": batter_id,
        "name": batter_id,
        "team_id": team_id,
    }

    end_batter = {
        "player_id": end_batter_id or batter_id,
        "name": end_batter_id or batter_id,
        "team_id": team_id,
    }

    return {
        "pa_number": number,
        "inning": inning,
        "half": half,
        "attacking_team_id": team_id,
        "eligible": eligible,
        "event": event_name,
        "batter": batter if eligible else None,
        "end_batter": end_batter if eligible else None,
        "pre": {
            "home_score": 0,
            "away_score": 0,
            "outs": pre_outs,
            "bases": [None, None, None],
        } if eligible else None,
        "post": {
            "home_score": 0,
            "away_score": 0,
            "outs": post_outs,
            "bases": [None, None, None],
        } if eligible else None,
    }


class BattingOrderTest(unittest.TestCase):
    """표시용 타순이 불확실한 기록을 임의 보정하지 않는지 확인한다."""

    def test_initial_order_is_empty(self) -> None:
        result = batting_orders([])

        self.assertFalse(result["official"])

        for side in ("away", "home"):
            self.assertEqual(
                result[side]["status"],
                "not_started",
            )
            self.assertEqual(
                len(result[side]["slots"]),
                9,
            )
            self.assertTrue(
                all(
                    not slot["players"]
                    for slot in result[side]["slots"]
                )
            )

    def test_first_nine_slots(self) -> None:
        events = [
            observed_event(number, f"player-{number}")
            for number in range(1, 10)
        ]

        result = batting_orders(events)["away"]

        self.assertEqual(
            result["status"],
            "all_slots_observed",
        )

        self.assertEqual(result["completed_pa"], 9)
        self.assertEqual(result["current_slot"], 9)

        for index, slot in enumerate(
            result["slots"],
            start=1,
        ):
            self.assertEqual(
                slot["players"][0]["player_id"],
                f"player-{index}",
            )

    def test_order_wraps_after_ninth_slot(self) -> None:
        events = [
            observed_event(number, f"player-{number}")
            for number in range(1, 10)
        ]

        events.append(observed_event(10, "player-1"))

        result = batting_orders(events)["away"]

        self.assertEqual(result["current_slot"], 1)
        self.assertEqual(result["completed_pa"], 10)
        self.assertEqual(
            len(result["slots"][0]["players"]),
            1,
        )

    def test_new_player_in_existing_slot(self) -> None:
        events = [
            observed_event(number, f"player-{number}")
            for number in range(1, 10)
        ]

        events.append(
            observed_event(10, "replacement"),
        )

        result = batting_orders(events)["away"]
        first_slot = result["slots"][0]

        self.assertEqual(
            [
                player["player_id"]
                for player in first_slot["players"]
            ],
            ["player-1", "replacement"],
        )

        self.assertFalse(result["interrupted"])
        self.assertEqual(result["current_slot"], 1)

    def test_participant_changes_within_plate_appearance(self) -> None:
        event = observed_event(
            1,
            "first-player",
            end_batter_id="replacement",
        )

        result = batting_orders([event])["away"]

        self.assertEqual(
            [
                player["player_id"]
                for player in result["slots"][0]["players"]
            ],
            ["first-player", "replacement"],
        )

        self.assertEqual(result["completed_pa"], 1)

    def test_duplicate_player_in_other_slot_interrupts(self) -> None:
        result = batting_orders([
            observed_event(1, "player-1"),
            observed_event(2, "player-1"),
        ])["away"]

        self.assertTrue(result["interrupted"])
        self.assertEqual(
            result["reason"],
            "batting_order_conflict",
        )
        self.assertEqual(result["completed_pa"], 1)
        self.assertIsNone(result["current_slot"])
        self.assertEqual(result["slots"][1]["players"], [])

    def test_missing_plate_appearance_interrupts(self) -> None:
        result = batting_orders([
            observed_event(1, "player-1"),
            observed_event(3, "player-3"),
        ])

        for side in ("away", "home"):
            self.assertTrue(result[side]["interrupted"])
            self.assertEqual(
                result[side]["reason"],
                "record_sequence_gap",
            )

        self.assertEqual(
            result["away"]["completed_pa"],
            1,
        )

    def test_unverified_result_is_not_counted(self) -> None:
        result = batting_orders([
            observed_event(1, "player-1"),
            observed_event(
                2,
                "player-2",
                event_name=None,
            ),
            observed_event(3, "player-3"),
        ])["away"]

        self.assertTrue(result["interrupted"])

        self.assertEqual(
            result["reason"],
            "unverified_plate_appearance",
        )

        self.assertEqual(result["completed_pa"], 1)
        self.assertEqual(result["slots"][1]["players"], [])

    def test_unverified_start_interrupts(self) -> None:
        result = batting_orders([
            observed_event(
                1,
                "home-player",
                half="bot",
            ),
        ])

        self.assertEqual(
            result["away"]["reason"],
            "game_start_unverified",
        )

        self.assertEqual(
            result["home"]["reason"],
            "game_start_unverified",
        )

    def test_two_teams_have_independent_slots(self) -> None:
        events = [
            observed_event(
                1, "away-1",
                pre_outs=0, post_outs=1,
                event_name="field_out",
            ),
            observed_event(
                2, "away-2",
                pre_outs=1, post_outs=2,
                event_name="field_out",
            ),
            observed_event(
                3, "away-3",
                pre_outs=2, post_outs=3,
                event_name="field_out",
            ),
            observed_event(
                4, "home-1",
                half="bot",
            ),
        ]

        result = batting_orders(events)

        self.assertEqual(
            result["away"]["completed_pa"],
            3,
        )

        self.assertEqual(
            result["home"]["completed_pa"],
            1,
        )

        self.assertEqual(
            result["home"]["current_slot"],
            1,
        )

        self.assertIsNone(
            result["away"]["current_slot"],
        )

    def test_missing_half_transition_interrupts(self) -> None:
        events = [
            observed_event(1, "away-1"),
            observed_event(
                2,
                "home-1",
                half="bot",
            ),
        ]

        result = batting_orders(events)

        for side in ("away", "home"):
            self.assertTrue(result[side]["interrupted"])
            self.assertEqual(
                result[side]["reason"],
                "half_boundary_unverified",
            )

    def test_prefix_does_not_include_future_players(self) -> None:
        events = [
            observed_event(number, f"player-{number}")
            for number in range(1, 10)
        ]

        prefix = batting_orders(events[:3])["away"]
        full = batting_orders(events)["away"]

        self.assertEqual(prefix["completed_pa"], 3)
        self.assertEqual(full["completed_pa"], 9)

        for slot in prefix["slots"][3:]:
            self.assertEqual(slot["players"], [])

    def test_original_payload_is_preserved(self) -> None:
        payload = {
            "events": [
                observed_event(1, "player-1"),
            ],
            "model": {"predictor": "logistic_core"},
        }

        original = deepcopy(payload)
        result = add_presentation(payload)

        self.assertEqual(payload, original)
        self.assertEqual(result["events"], original["events"])
        self.assertEqual(result["model"], original["model"])
        self.assertIn("batting_order", result)


class ReplayPresentationTest(unittest.TestCase):
    """기존 합성 DB와 HTTP 서버로 새로운 표시 계약을 검사한다."""

    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        root = Path(self.temp.name)

        self.standard = root / "standard.sqlite3"
        self.model = root / "model.sqlite3"

        create_fixture(self.standard, self.model)

        self.service = ReplayService(
            self.standard,
            self.model,
            synthetic_asset(),
        )

    def test_first_inning_top(self) -> None:
        target = half_boundary(
            self.standard,
            GAME_ID,
            f"{GAME_ID}:0",
            1,
            "top",
        )

        self.assertEqual(target, f"{GAME_ID}:1")

    def test_first_inning_bottom(self) -> None:
        target = half_boundary(
            self.standard,
            GAME_ID,
            f"{GAME_ID}:0",
            1,
            "bot",
        )

        self.assertEqual(target, f"{GAME_ID}:4")

    def test_omitted_bottom_not_generated(self) -> None:
        with self.assertRaises(ReplayError) as error:
            half_boundary(
                self.standard,
                GAME_ID,
                f"{GAME_ID}:0",
                9,
                "bot",
            )

        self.assertEqual(error.exception.status, 404)

    def test_cross_game_boundary_rejected(self) -> None:
        with self.assertRaises(ReplayError) as error:
            half_boundary(
                self.standard,
                GAME_ID,
                "another-game:1",
                1,
                "bot",
            )

        self.assertEqual(error.exception.status, 400)

    def test_invalid_half_rejected(self) -> None:
        with self.assertRaises(ReplayError):
            half_boundary(
                self.standard,
                GAME_ID,
                f"{GAME_ID}:0",
                1,
                "middle",
            )

    def test_http_half_navigation(self) -> None:
        with running_server(self.service) as base:
            data = request_replay(
                base,
                GAME_ID,
                0,
                "inning",
                inning=1,
                half="bot",
            )

            self.assertEqual(data["pa_number"], 4)
            self.assertEqual(data["current"]["half"], "bot")
            self.assertEqual(len(data["events"]), 4)
            self.assertIsNone(data["ending"])
            self.assertIn("batting_order", data)
            self.assertFalse(data["batting_order"]["official"])

    def test_http_omitted_half_rejected(self) -> None:
        with running_server(self.service) as base:
            verify_http_error(
                base,
                "/api/replay",
                404,
                game_id=GAME_ID,
                boundary=f"{GAME_ID}:0",
                move="inning",
                inning=9,
                half="bot",
            )

    def test_http_half_requires_inning_move(self) -> None:
        with running_server(self.service) as base:
            verify_http_error(
                base,
                "/api/replay",
                400,
                game_id=GAME_ID,
                boundary=f"{GAME_ID}:0",
                move="stay",
                half="bot",
            )

    def test_new_pages_and_styles(self) -> None:
        with running_server(self.service) as base:
            for path, markers in (
                (
                    "/",
                    (
                        'class="site-footer"',
                        'id="performance"',
                        'id="methodology"',
                    ),
                ),
                (
                    "/replay",
                    (
                        'id="half-input"',
                        'id="away-order"',
                        'id="home-order"',
                        'id="technical-details"',
                        'class="site-footer"',
                    ),
                ),
                (
                    "/broadcast.css",
                    (
                        ".broadcast-scoreboard",
                        ".batting-order-table",
                        ".site-footer",
                    ),
                ),
            ):
                with self.subTest(path=path):
                    with urlopen(
                        base + path,
                        timeout=5,
                    ) as response:
                        self.assertEqual(response.status, 200)

                        body = response.read().decode("utf-8")

                        for marker in markers:
                            self.assertIn(marker, body)


if __name__ == "__main__":
    unittest.main()
