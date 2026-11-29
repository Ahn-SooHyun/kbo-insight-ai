"""합성 SQLite 자료로 재생 경계와 M4 연결 계약을 검사한다."""

from contextlib import closing
from dataclasses import asdict
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen
import unittest

from src.models.game_state_value import model as m4
from src.models.game_state_value import value
from src.replay.__main__ import ReplayHTTPServer
from src.replay.data import (
    ReplayError,
    ReplayService,
    final_evidence,
    open_readonly,
    predict_pa,
    resolve_boundary,
    summarize_innings,
    verify_hash,
)


GAME_ID = "20250322LTLG0"
SOURCE_SHA = "a" * 64

HOME_ID = 2003
AWAY_ID = 2007

DAY = "2025-03-22"


def state(
    inning: int = 1,
    half: str = "top",
    phase: str = "pre",
    home_score: int = 0,
    away_score: int = 0,
    outs: int = 0,
) -> m4.State:
    """기존 M4 입력 계약에 맞는 합성 상태를 구성한다."""
    raw = {
        "season": 2025,
        "competition": "regular",
        "home_team_id": HOME_ID,
        "away_team_id": AWAY_ID,
        "perspective_team_id": (
            HOME_ID if half == "bot" else AWAY_ID
        ),
        "inning": inning,
        "half": half,
        "phase": phase,
        "home_score": home_score,
        "away_score": away_score,
        "outs": outs,
        "on_first": 0,
        "on_second": 0,
        "on_third": 0,
        "home_season_games": 0,
        "home_season_rf": 0,
        "home_season_ra": 0,
        "home_season_wins": 0,
        "away_season_games": 0,
        "away_season_rf": 0,
        "away_season_ra": 0,
        "away_season_wins": 0,
    }

    return m4.parse_state(raw)


def synthetic_asset() -> value.ValueModel:
    """합성 표본과 기존 계산 함수로 테스트 전용 모델을 만든다."""
    observations = [
        m4.Observation(
            state(),
            index % 2,
            0,
            None,
        )
        for index in range(40)
    ]

    return {
        "predictor": m4.fit_frequency(observations),
        "re_table": value.fit_re(observations),
        "transitions": {},
        "reference": {
            "mean": 0.0,
            "support": 0,
        },
    }


def insert_row(
    db: sqlite3.Connection,
    table: str,
    row: dict[str, object],
) -> None:
    """합성 DB에 테스트 자료를 삽입한다."""
    columns = ", ".join(row)
    placeholders = ", ".join("?" for _ in row)

    db.execute(
        f"INSERT INTO {table} ({columns}) VALUES ({placeholders})",
        tuple(row.values()),
    )


def create_fixture(
    standard_path: Path,
    model_path: Path,
) -> None:
    """홈 공격 생략 및 누락 이닝을 포함한 통제 자료를 생성한다.

    1회와 9회만 관측한 축소 합성 경기다.
    실제 경기 자료를 복제한 것이 아니며 운영 DB는 열지 않는다.
    """
    game = {
        "game_id": GAME_ID,
        "season": 2025,
        "competition": "regular",
        "date": DAY,
        "game_number": 0,
        "home_team_id": HOME_ID,
        "away_team_id": AWAY_ID,
        "home_score": 1,
        "away_score": 0,
        "status": "Final",
        "winner": "home",
        "result_valid": 1,
    }

    with (
        closing(sqlite3.connect(standard_path)) as standard,
        closing(sqlite3.connect(model_path)) as model,
    ):
        standard.executescript("""
            CREATE TABLE games (
                game_id TEXT PRIMARY KEY,
                season INTEGER,
                competition TEXT,
                date TEXT,
                game_number INTEGER,
                home_team_id INTEGER,
                away_team_id INTEGER,
                home_score INTEGER,
                away_score INTEGER,
                status TEXT,
                winner TEXT,
                result_valid INTEGER
            );

            CREATE TABLE game_checks (
                game_id TEXT PRIMARY KEY,
                source_sha TEXT,
                final_score_match INTEGER,
                order_valid INTEGER,
                boundary_valid INTEGER,
                terminal_state TEXT
            );

            CREATE TABLE plate_appearances (
                game_id TEXT,
                pa_number INTEGER,
                inning INTEGER,
                half TEXT,
                start_batter_id TEXT,
                end_batter_id TEXT,
                start_pitcher_id TEXT,
                end_pitcher_id TEXT,
                participant_changed INTEGER,
                event TEXT,
                result_valid INTEGER,
                state_valid INTEGER,
                pre_home_score INTEGER,
                pre_away_score INTEGER,
                pre_outs INTEGER,
                pre_on_1b TEXT,
                pre_on_2b TEXT,
                pre_on_3b TEXT,
                post_home_score INTEGER,
                post_away_score INTEGER,
                post_outs INTEGER,
                post_on_1b TEXT,
                post_on_2b TEXT,
                post_on_3b TEXT,
                source_sha TEXT,
                start_source_row INTEGER,
                end_source_row INTEGER,
                PRIMARY KEY (game_id, pa_number)
            );

            CREATE VIEW eligible_states AS
            SELECT * FROM plate_appearances
            WHERE state_valid = 1;

            CREATE TABLE player_observations (
                player_id TEXT,
                season INTEGER,
                team_id INTEGER,
                name TEXT
            );

            CREATE TABLE starter_candidates (
                game_id TEXT,
                side TEXT,
                team_id INTEGER,
                player_id TEXT,
                name TEXT,
                method TEXT,
                source_sha TEXT,
                source_row INTEGER
            );
        """)

        model.execute("""
            CREATE TABLE m4_index (
                sample_id TEXT PRIMARY KEY,
                game_id TEXT,
                sample_date TEXT,
                split TEXT,
                status TEXT,
                pair_id TEXT,
                pa_number INTEGER,
                phase TEXT,
                terminal_evidence TEXT,
                source_sha TEXT,
                start_source_row INTEGER,
                end_source_row INTEGER
            )
        """)

        columns = ", ".join(m4.INPUT_COLUMNS)

        model.execute(
            "CREATE TABLE m4_inputs ("
            f"sample_id TEXT PRIMARY KEY, {columns})"
        )

        insert_row(standard, "games", game)

        insert_row(standard, "game_checks", {
            "game_id": GAME_ID,
            "source_sha": SOURCE_SHA,
            "final_score_match": 1,
            "order_valid": 1,
            "boundary_valid": 1,
            "terminal_state": "half_ended_three_outs",
        })

        for player_id, team_id, name in (
            ("away-batter", AWAY_ID, "합성 원정 타자"),
            ("home-batter", HOME_ID, "합성 홈 타자"),
            ("away-pitcher", AWAY_ID, "합성 원정 투수"),
            ("home-pitcher", HOME_ID, "합성 홈 투수"),
        ):
            insert_row(standard, "player_observations", {
                "player_id": player_id,
                "season": 2025,
                "team_id": team_id,
                "name": name,
            })

        # 1회초 3아웃, 1회말 홈런과 3아웃,
        # 9회초 3아웃으로 끝나는 축소 기록이다.
        specifications = [
            (1, "top", 0, 0, 0, 1, "field_out"),
            (1, "top", 0, 0, 1, 2, "field_out"),
            (1, "top", 0, 0, 2, 3, "field_out"),
            (1, "bot", 0, 1, 0, 0, "home_run"),
            (1, "bot", 1, 1, 0, 1, "field_out"),
            (1, "bot", 1, 1, 1, 2, "field_out"),
            (1, "bot", 1, 1, 2, 3, "field_out"),
            (9, "top", 1, 1, 0, 1, "field_out"),
            (9, "top", 1, 1, 1, 2, "field_out"),
            (9, "top", 1, 1, 2, 3, "field_out"),
        ]

        for number, spec in enumerate(specifications, start=1):
            (
                inning,
                half,
                pre_score,
                post_score,
                pre_outs,
                post_outs,
                event,
            ) = spec

            attack = "home" if half == "bot" else "away"
            defense = "away" if attack == "home" else "home"

            pre = state(
                inning,
                half,
                "pre",
                pre_score,
                0,
                pre_outs,
            )

            post = state(
                inning,
                half,
                "post",
                post_score,
                0,
                post_outs,
            )

            raw = {
                "game_id": GAME_ID,
                "pa_number": number,
                "inning": inning,
                "half": half,
                "start_batter_id": f"{attack}-batter",
                "end_batter_id": f"{attack}-batter",
                "start_pitcher_id": f"{defense}-pitcher",
                "end_pitcher_id": f"{defense}-pitcher",
                "participant_changed": 0,
                "event": event,
                "result_valid": 1,
                "state_valid": 1,
                "source_sha": SOURCE_SHA,
                "start_source_row": number * 10,
                "end_source_row": number * 10 + 1,
            }

            for phase, item in (("pre", pre), ("post", post)):
                raw[f"{phase}_home_score"] = item.home_score
                raw[f"{phase}_away_score"] = item.away_score
                raw[f"{phase}_outs"] = item.outs

                for base in ("1b", "2b", "3b"):
                    raw[f"{phase}_on_{base}"] = None

                sample_id = f"{GAME_ID}:{number}:{phase}"

                insert_row(model, "m4_index", {
                    "sample_id": sample_id,
                    "game_id": GAME_ID,
                    "sample_date": DAY,
                    "split": "validation",
                    "status": "eligible",
                    "pair_id": f"{GAME_ID}:{number}",
                    "pa_number": number,
                    "phase": phase,
                    "terminal_evidence": "three_outs",
                    "source_sha": SOURCE_SHA,
                    "start_source_row": number * 10,
                    "end_source_row": number * 10 + 1,
                })

                insert_row(model, "m4_inputs", {
                    "sample_id": sample_id,
                    **asdict(item),
                })

            insert_row(standard, "plate_appearances", raw)

        for side, team_id, number in (
            ("home", HOME_ID, 1),
            ("away", AWAY_ID, 4),
        ):
            insert_row(standard, "starter_candidates", {
                "game_id": GAME_ID,
                "side": side,
                "team_id": team_id,
                "player_id": f"{side}-pitcher",
                "name": f"합성 {side} 선발",
                "method": "hf_first_observed",
                "source_sha": SOURCE_SHA,
                "source_row": number * 10,
            })

        standard.commit()
        model.commit()


class ReplayTest(unittest.TestCase):
    """서비스의 자료·경계·추론·HTTP 동작을 검증한다."""

    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        root = Path(self.temp.name)

        self.standard = root / "standard.sqlite3"
        self.model = root / "model.sqlite3"

        create_fixture(self.standard, self.model)

        self.asset = synthetic_asset()

        self.service = ReplayService(
            self.standard,
            self.model,
            self.asset,
        )

    def replay(
        self,
        number: int,
        move: str = "stay",
    ) -> dict[str, object]:
        return self.service.replay(
            GAME_ID,
            f"{GAME_ID}:{number}",
            move,
        )

    def test_game_list_excludes_results(self) -> None:
        games = self.service.games(2025)

        self.assertEqual(len(games), 1)

        self.assertEqual(
            set(games[0]),
            {
                "game_id",
                "season",
                "date",
                "game_number",
                "home_team_id",
                "away_team_id",
                "home_team",
                "away_team",
            },
        )

    def test_supported_seasons(self) -> None:
        self.assertEqual(self.service.seasons(), [2025])

        with self.assertRaises(ReplayError):
            self.service.games(2001)

    def test_initial_boundary(self) -> None:
        data = self.replay(0)

        self.assertIsNone(data["current"])
        self.assertIsNone(data["ending"])
        self.assertFalse(data["record_end"])
        self.assertEqual(data["events"], [])
        self.assertEqual(data["innings"], [])
        self.assertEqual(data["major_plays"], [])
        self.assertEqual(data["lineup"]["home"], [])
        self.assertEqual(data["lineup"]["away"], [])
        self.assertIsNone(data["starters"]["home"])
        self.assertIsNone(data["starters"]["away"])

    def test_boundary_prefix(self) -> None:
        prefix = self.replay(4)
        full = self.replay(0, "full")

        self.assertEqual(len(prefix["events"]), 4)
        self.assertEqual(len(full["events"]), 10)

        self.assertEqual(
            prefix["events"],
            full["events"][:4],
        )

        self.assertIsNone(prefix["ending"])

        self.assertTrue(
            all(
                event["m4"]["input"]["final"] is None
                for event in prefix["events"]
            )
        )

        self.assertTrue(
            all(
                play["pa_number"] <= 4
                for play in prefix["major_plays"]
            )
        )

    def test_navigation_next_previous(self) -> None:
        self.assertEqual(self.replay(0, "next")["pa_number"], 1)
        self.assertEqual(self.replay(1, "previous")["pa_number"], 0)

    def test_navigation_innings(self) -> None:
        self.assertEqual(
            self.replay(1, "next_inning")["pa_number"],
            8,
        )

        self.assertEqual(
            self.replay(8, "previous_inning")["pa_number"],
            1,
        )

        self.assertEqual(
            self.service.replay(
                GAME_ID,
                f"{GAME_ID}:0",
                "inning",
                9,
            )["pa_number"],
            8,
        )

    def test_cross_game_boundary_rejected(self) -> None:
        with self.assertRaises(ReplayError) as error:
            self.service.replay(
                GAME_ID,
                "another-game:1",
            )

        self.assertEqual(error.exception.status, 400)

    def test_nonexistent_boundary(self) -> None:
        with self.assertRaises(ReplayError) as error:
            self.replay(999)

        self.assertEqual(error.exception.status, 404)

    def test_invalid_game(self) -> None:
        with self.assertRaises(ReplayError) as error:
            self.service.replay(
                "missing-game",
                "missing-game:0",
            )

        self.assertEqual(error.exception.status, 404)

    def test_invalid_boundary_format(self) -> None:
        for boundary in (
            f"{GAME_ID}:-1",
            f"{GAME_ID}:01",
            f"{GAME_ID}:1:post",
        ):
            with self.subTest(boundary=boundary):
                with self.assertRaises(ReplayError):
                    self.service.replay(
                        GAME_ID,
                        boundary,
                    )

    def test_end_movement_rejected(self) -> None:
        with self.assertRaises(ReplayError) as error:
            self.replay(10, "next")

        self.assertEqual(error.exception.status, 409)

    def test_actual_model_functions(self) -> None:
        current = self.replay(1)["current"]
        result = current["m4"]

        self.assertTrue(result["supported"])

        prediction = result["prediction"]

        direct = value.plate_value(
            self.asset,
            m4.parse_state(
                result["input"]["pre"]["state"],
            ),
            m4.parse_state(
                result["input"]["post"]["state"],
            ),
            with_importance=False,
        )

        for key in ("pre", "post", "wpa", "actual_runs"):
            self.assertEqual(
                prediction[key],
                direct[key],
            )

        self.assertEqual(
            prediction["perspective_team_id"],
            AWAY_ID,
        )

    def test_home_graph_only_after_bottom(self) -> None:
        before = self.replay(3)["innings"][0]
        during = self.replay(6)["innings"][0]
        completed = self.replay(7)["innings"][0]

        self.assertIsNone(before["home_win_probability"])
        self.assertIsNone(during["home_win_probability"])

        self.assertIsNotNone(
            completed["home_win_probability"]
        )

        self.assertEqual(
            completed["home_wp_boundary"],
            f"{GAME_ID}:7",
        )

        self.assertEqual(completed["away_runs"], 0)
        self.assertEqual(completed["home_runs"], 1)
        self.assertIsNone(
            completed["home_win_change_pp"]
        )

    def test_home_bottom_omitted(self) -> None:
        data = self.replay(0, "full")
        final = data["ending"]

        self.assertTrue(final["confirmed"])
        self.assertTrue(final["bottom_omitted"])
        self.assertEqual(final["kind"], "home_half_omitted")

        self.assertEqual(
            data["innings"][-1]["home_status"],
            "omitted",
        )

        self.assertIsNone(
            data["innings"][-1]["home_win_probability"]
        )

        prediction = data["current"]["m4"]["prediction"]

        self.assertEqual(
            prediction["perspective_team_id"],
            AWAY_ID,
        )

        self.assertEqual(
            prediction["post"]["win_probability"],
            0.0,
        )

        self.assertTrue(
            prediction["post"]["game_end_confirmed"]
        )

    def test_inning_expected_runs_come_from_visible_opening_state(self) -> None:
        self.assertEqual(self.replay(0)["innings"], [])
        first = self.replay(1)
        start = first["innings"][0]
        opening = first["current"]["m4"]["prediction"]["pre"]
        self.assertEqual(start["away_start_expected_runs"], opening["remaining_expected_runs"])
        self.assertIsNone(start["home_start_expected_runs"])
        self.assertEqual(start["away_status"], "pending")

        full = self.replay(0, "full")
        self.assertIsNone(full["innings"][1]["away_start_expected_runs"])
        self.assertIsNone(full["innings"][-1]["home_start_expected_runs"])

    def test_missing_innings_not_filled(self) -> None:
        data = self.replay(0, "full")

        for item in data["innings"][1:8]:
            self.assertIsNone(item["away_runs"])
            self.assertIsNone(item["home_runs"])
            self.assertIsNone(item["home_win_probability"])
            self.assertIsNone(item["home_win_change_pp"])

    def test_observed_starters_boundary(self) -> None:
        first = self.replay(1)
        fourth = self.replay(4)

        self.assertIsNotNone(first["starters"]["home"])
        self.assertIsNone(first["starters"]["away"])

        self.assertIsNotNone(fourth["starters"]["home"])
        self.assertIsNotNone(fourth["starters"]["away"])

        self.assertFalse(
            fourth["lineup"]["confirmed_starting_lineup"]
        )

    def test_excluded_model_state(self) -> None:
        with closing(sqlite3.connect(self.model)) as db:
            db.execute("""
                UPDATE m4_index
                SET status = 'excluded_half'
                WHERE pa_number = 1
            """)
            db.commit()

        current = self.replay(1)["current"]

        self.assertTrue(current["eligible"])
        self.assertFalse(current["m4"]["supported"])
        self.assertIsNone(current["m4"]["prediction"])

        self.assertEqual(
            current["m4"]["reason"],
            "m4_state_excluded",
        )

    def test_missing_standard_state(self) -> None:
        with closing(sqlite3.connect(self.standard)) as db:
            db.execute("""
                UPDATE plate_appearances
                SET state_valid = 0
                WHERE pa_number = 1
            """)
            db.commit()

        data = self.replay(1)
        current = data["current"]

        self.assertFalse(current["eligible"])
        self.assertIsNone(current["pre"])
        self.assertIsNone(current["post"])
        self.assertIsNone(current["event"])
        self.assertIsNone(current["batter"])

        self.assertEqual(
            current["m4"]["reason"],
            "standard_state_unavailable",
        )

    def test_missing_model_sample(self) -> None:
        with closing(sqlite3.connect(self.model)) as db:
            db.execute("""
                DELETE FROM m4_index
                WHERE pa_number = 1
            """)
            db.commit()

        current = self.replay(1)["current"]

        self.assertEqual(
            current["m4"]["reason"],
            "m4_sample_missing",
        )

    def test_model_source_mismatch_rejected(self) -> None:
        with closing(sqlite3.connect(self.model)) as db:
            db.execute("""
                UPDATE m4_index
                SET source_sha = 'incorrect'
                WHERE pa_number = 1
            """)
            db.commit()

        with self.assertRaises(ValueError):
            self.replay(1)

    def test_read_only_connection(self) -> None:
        with closing(open_readonly(self.standard)) as db:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("DELETE FROM games")

    def test_asset_hash_rejected(self) -> None:
        with self.assertRaises(ValueError):
            verify_hash(self.standard, "0" * 64)

    def test_unconfirmed_end(self) -> None:
        with closing(sqlite3.connect(self.standard)) as db:
            db.execute("""
                UPDATE game_checks
                SET final_score_match = 0
            """)
            db.commit()

        data = self.replay(0, "full")

        self.assertTrue(data["record_end"])
        self.assertFalse(data["ending"]["confirmed"])
        self.assertFalse(data["ending"]["bottom_omitted"])
        self.assertIsNone(data["ending"]["evidence"])

    def test_walkoff_evidence(self) -> None:
        game = {
            "game_id": GAME_ID,
            "status": "Final",
            "result_valid": 1,
            "final_score_match": 1,
            "order_valid": 1,
            "boundary_valid": 1,
            "check_source_sha": SOURCE_SHA,
            "home_score": 4,
            "away_score": 3,
            "winner": "home",
            "terminal_state": (
                "home_leads_partial_bottom_candidate"
            ),
        }

        pa = {
            "pa_number": 80,
            "eligible": True,
            "source_sha": SOURCE_SHA,
            "end_source_row": 400,
            "post_home_score": 4,
            "post_away_score": 3,
            "post_outs": 1,
            "half": "bot",
        }

        evidence = final_evidence(game, pa, 80)

        self.assertIsNotNone(evidence)
        self.assertIsNone(final_evidence(game, pa, 81))

        post = state(9, "bot", "post", 4, 3, 1)

        self.assertEqual(
            m4.final_result(
                post,
                m4.parse_final(evidence),
            ),
            1,
        )

    def test_extra_inning_rule(self) -> None:
        self.assertEqual(m4.inning_limit(2024), 12)
        self.assertEqual(m4.inning_limit(2025), 11)

        extra = state(11, "bot", "post", 3, 3, 3)

        self.assertEqual(extra.inning, 11)

        with self.assertRaises(ValueError):
            state(12, "bot", "post", 3, 3, 3)

    def test_http_contract(self) -> None:
        with ReplayHTTPServer(
            ("127.0.0.1", 0),
            self.service,
        ) as server:
            thread = Thread(
                target=server.serve_forever,
                daemon=True,
            )
            thread.start()

            base = f"http://127.0.0.1:{server.server_port}"

            try:
                with urlopen(
                    base + "/api/health",
                    timeout=5,
                ) as response:
                    self.assertEqual(response.status, 200)

                    payload = json.load(response)

                    self.assertEqual(
                        payload["status"],
                        "ok",
                    )

                query = urlencode({
                    "game_id": GAME_ID,
                    "boundary": f"{GAME_ID}:1",
                })

                with urlopen(
                    base + "/api/replay?" + query,
                    timeout=5,
                ) as response:
                    payload = json.load(response)

                    self.assertEqual(payload["pa_number"], 1)
                    self.assertEqual(len(payload["events"]), 1)
                    self.assertIsNone(payload["ending"])

                for path, expected in (
                    ("/api/games?season=wrong", 400),
                    ("/api/games?season=2025&season=2026", 400),
                    ("/api/unknown", 404),
                    ("/api/replay?game_id=invalid&boundary=invalid:0", 404),
                ):
                    with self.subTest(path=path):
                        with self.assertRaises(HTTPError) as error:
                            urlopen(base + path, timeout=5)

                        self.assertEqual(
                            error.exception.code,
                            expected,
                        )

            finally:
                server.shutdown()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
