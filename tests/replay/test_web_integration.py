"""웹 통합의 관측 경계와 2026년 공동 시즌 계산을 검사한다."""

from contextlib import closing
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

from src.evaluation.final_evaluation import model_columns
from src.models.game_outcome import model as m1
from src.models.player_performance import data as d3
from src.models.player_performance import model as m3
from src.replay.__main__ import ReplayHTTPServer
from src.replay.data import ReplayError, ReplayService
from src.replay.predictions import PredictionService, pitching_rates
from src.replay.season_forecasts import RULES_2026, SeasonForecastService, team_strength
from src.simulation.regular_season import SNAPSHOT_SCHEMA
from src.simulation.regular_season.rules import Fixture, PlayedGame
from tests.replay.test_replay import GAME_ID, create_fixture, synthetic_asset
from tests.models.test_player_performance import request, samples, target_row


def empty_m1_inputs() -> dict[str, object]:
    """개막전처럼 이력이 없는 합성 M1 입력을 생성한다."""
    return {
        key: "regular" if key == "competition" else 0
        for key in m1.INPUT_COLUMNS
    }


def trained_m1() -> m1.Model:
    """실제 훈련 자산 대신 작은 합성 경기로 기존 알고리즘을 구동한다."""
    inputs = empty_m1_inputs()
    return m1.fit([
        m1.Game(str(index), "2024-04-02", inputs, (4 + index % 3, 3), "home")
        for index in range(9)
    ])


class WebIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        standard = Path(temporary.name) / "standard.sqlite3"
        model = Path(temporary.name) / "model.sqlite3"
        create_fixture(standard, model)
        self.replay = ReplayService(standard, model, synthetic_asset())
        self.predictions = PredictionService(self.replay, {
            "m1": trained_m1(), "m2": object(), "m5": object(),
        })

        with closing(sqlite3.connect(model)) as db:
            for name, index_cols, values in (
                ("m1", "", [()]),
                ("m2", ", pa_number INTEGER", [(1,), (2,)]),
                ("m5", ", pa_number INTEGER, pitch_number INTEGER", [(1, 1), (2, 1)]),
            ):
                model_cols = model_columns(name)
                columns = ", ".join(f'"{column}"' for column in model_cols)
                db.execute(f"CREATE TABLE {name}_inputs(sample_id TEXT PRIMARY KEY, {columns})")
                db.execute(f"""
                    CREATE TABLE {name}_index(
                        sample_id TEXT PRIMARY KEY, game_id TEXT, sample_date TEXT, status TEXT
                        {index_cols}
                    )
                """)
                for ids in values:
                    sample_id = ":".join([GAME_ID, *map(str, ids)])
                    marks = ", ".join("?" for _ in range(4 + len(ids)))
                    db.execute(f"INSERT INTO {name}_index VALUES ({marks})",
                               (sample_id, GAME_ID, "2025-03-22", "eligible", *ids))

                    inputs = dict.fromkeys(model_cols, 0)
                    inputs["competition"] = "regular"
                    if name == "m5":
                        inputs["pitch_number"] = ids[1]
                    marks = ", ".join("?" for _ in range(1 + len(model_cols)))
                    db.execute(f"INSERT INTO {name}_inputs VALUES ({marks})",
                               (sample_id, *(inputs[key] for key in model_cols)))
            db.execute("""
                CREATE TABLE m5_targets(
                    sample_id TEXT PRIMARY KEY, target_pitch_type TEXT, target_pitch_result TEXT
                )
            """)
            db.executemany("INSERT INTO m5_targets VALUES (?, ?, ?)", [
                (f"{GAME_ID}:1:1", "FF", "B"),
                (f"{GAME_ID}:2:1", "SL", "W"),
            ])
            db.commit()

    def test_replay_boundary_and_static_routes(self) -> None:
        """시작 전에는 경기 사전 예측만 제공하고 타석 이동 뒤 실제 투구를 연결한다."""
        def fetch(port: int, boundary: str) -> dict[str, object]:
            query = urlencode({"game_id": GAME_ID, "boundary": boundary})
            with urlopen(f"http://127.0.0.1:{port}/api/replay-predictions?{query}", timeout=5) as response:
                return json.load(response)

        with (
            patch("src.replay.predictions.p2.predict_probabilities",
                  return_value=[1.0] + [0.0] * 14),
            patch("src.replay.predictions.m5.predict",
                  return_value={"pitch_type": {"FF": 1.0}, "pitch_result": {"B": 1.0}}),
            ReplayHTTPServer(("127.0.0.1", 0), self.replay, predictions=self.predictions) as server,
        ):
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                opening = fetch(server.server_port, f"{GAME_ID}:0")
                self.assertIsNotNone(opening["m1"]["prediction"])
                self.assertIsNone(opening["m1"]["actual"])
                self.assertIsNone(opening["m2"]["actual"])
                self.assertIsNone(opening["m4"])
                self.assertEqual(opening["m5"], [])

                first = fetch(server.server_port, f"{GAME_ID}:1")
                self.assertEqual(first["m1"]["prediction"], opening["m1"]["prediction"])
                self.assertIsNone(first["m1"]["actual"])
                self.assertIsNotNone(first["m2"]["prediction"])
                self.assertIsNotNone(first["m4"])
                self.assertEqual(first["m5"][0]["actual"], {"pitch_type": "FF", "pitch_result": "B"})
                self.assertEqual(len(first["m5"]), 1)

                with self.assertRaises(HTTPError) as caught:
                    fetch(server.server_port, "other:1")
                self.assertEqual(caught.exception.code, 400)

                with urlopen(f"http://127.0.0.1:{server.server_port}/forecasts", timeout=5) as response:
                    self.assertIn(b'id="season-forecast-form"', response.read())
            finally:
                server.shutdown()
                worker.join()

    def test_m1_actual_requires_confirmed_ending(self) -> None:
        record = {
            "ending": {
                "confirmed": True,
                "evidence": {"official_home_score": 5, "official_away_score": 2},
            },
        }
        self.assertEqual(
            self.predictions.game(GAME_ID, record)["actual"],
            {"home": 5, "away": 2, "result": "home"},
        )
        record["ending"]["confirmed"] = False
        self.assertIsNone(self.predictions.game(GAME_ID, record)["actual"])

    def test_player_role_date_and_ratio_support(self) -> None:
        for anchor in ("bad", "2026-09-01", "2025-03-24", "2026-11-30"):
            with self.subTest(anchor=anchor), self.assertRaises(ReplayError):
                self.predictions.player("hf:1", "hitter", anchor, 2001)

        self.assertIsNone(self.predictions.player("hf:1", "hitter", "2026-08-31", 2001)["prediction"])
        self.assertEqual(pitching_rates({"outs": 27, "hits": 8, "walks": 2, "strikeouts": 9, "home_runs": 1}),
                         {"whip": 10 / 9, "k9": 9, "bb9": 2, "hr9": 1, "kbb": 4.5})
        self.assertTrue(all(value is None for value in pitching_rates({"outs": 0}).values()))

    def test_player_windows_compare_both_roles_and_keep_observed_zero(self) -> None:
        anchor = date(2026, 8, 31)
        models = {}
        with (
            closing(sqlite3.connect(self.replay.standard_path)) as standard,
            closing(sqlite3.connect(self.replay.model_path)) as model,
        ):
            standard.execute("""
                CREATE TABLE eligible_games(date TEXT, season INTEGER, competition TEXT, season_complete INTEGER)
            """)
            standard.execute("INSERT INTO eligible_games VALUES ('2026-10-14', 2026, 'regular', 1)")
            standard.commit()
            for role in ("hitter", "pitcher"):
                name = f"m3_{role}"
                inputs = request(role, anchor)
                inputs["known_team_id"] = 2001
                player = d3.parse_input(inputs)
                training = samples(role, date(2023, 6, 5), 20)
                fitted = m3.fit(role, training, d3.CALIBRATION_START, 2)
                models[name] = (fitted, {key: {"radius": 1} for key in d3.output_keys(role)}, {})
                model.execute(f"""
                    CREATE TABLE {name}_index(
                        sample_id TEXT PRIMARY KEY, player_id TEXT, role TEXT,
                        sample_date TEXT, last_observed_date TEXT, status TEXT, split TEXT
                    )
                """)
                model.execute(f"INSERT INTO {name}_index VALUES (?, ?, ?, ?, ?, 'candidate', 'test')",
                              (player.sample_id, player.player_id, role, anchor.isoformat(),
                               player.last_observed.isoformat()))
                columns = ("sample_id", *model_columns(name))
                model.execute(f"CREATE TABLE {name}_inputs({', '.join(columns)})")
                marks = ", ".join("?" for _ in columns)
                model.execute(f"INSERT INTO {name}_inputs VALUES ({marks})",
                              tuple(inputs[column] for column in columns))
                targets = [
                    target_row(player, horizon, factor)
                    for horizon, factor in zip(d3.HORIZONS, (0, 3, 8), strict=True)
                ]
                targets[1].update(status="partial", usable=0, ratio_status="unavailable",
                                  target_hit_rate=None, target_strikeout_rate=None)
                for metric in d3.metrics(role):
                    targets[1][f"target_{metric}"] = None
                model.execute(f"CREATE TABLE {name}_targets({', '.join(targets[0])})")
                marks = ", ".join("?" for _ in targets[0])
                model.executemany(f"INSERT INTO {name}_targets VALUES ({marks})",
                                  [tuple(item.values()) for item in targets])
            model.commit()

        predictions = PredictionService(self.replay, models)
        for role in ("hitter", "pitcher"):
            with self.subTest(role=role):
                result = predictions.player("hf:1", role, anchor.isoformat(), 2001)
                self.assertEqual(set(result["prediction"]["periods"]), set(d3.HORIZONS))
                self.assertEqual(result["actual"]["7d"]["counts"]["games"], 0)
                self.assertEqual(result["actual"]["28d"]["counts"]["games"], 3)
                self.assertEqual(result["actual"]["28d"]["scope"], "partial_observed")
                self.assertEqual(result["actual"]["28d"]["derived"]["hit_rate"], 1 / 3)
                self.assertIsInstance(result["prediction"]["periods"]["28d"]["derived"]["hit_rate"], float)
                dates = predictions.player_anchors("hf:1", role, 2001)
                self.assertEqual(dates["recommended"], anchor.isoformat())
                self.assertEqual(dates["anchors"][0]["confirmed"], 2)
                self.assertEqual(dates["anchors"][0]["partial"], 1)
                if role == "pitcher":
                    self.assertIsNone(result["actual"]["7d"]["derived"]["whip"])
                    self.assertEqual(result["actual"]["28d"]["derived"]["whip"], 3)



def round_robin() -> tuple[Fixture, ...]:
    """구단당 144경기와 대진당 16경기인 합성 일정을 만든다."""
    start = date(2026, 3, 28)
    wheel = list(RULES_2026.teams)
    fixtures = []
    for round_number in range(144):
        day = start + timedelta(days=round_number)
        for number in range(5):
            home, away = wheel[number], wheel[-1 - number]
            if (round_number // 9) % 2:
                home, away = away, home
            fixtures.append(Fixture(f"game-{round_number}-{number}", day, home, away, 0))
        wheel = [wheel[0], wheel[-1], *wheel[1:-1]]
    return tuple(fixtures)


class SeasonForecastIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        database = self.root / "empty.sqlite3"
        with closing(sqlite3.connect(database)):
            pass
        self.replay = ReplayService(database, database, synthetic_asset())

    def test_joint_2026_forecast_reports_valid_denominators(self) -> None:
        cutoff = date(2026, 8, 1)
        schedule = round_robin()
        done = tuple(
            PlayedGame(game, 1, 2 + game.away % 4)
            for game in schedule if game.day < cutoff
        )
        remaining = tuple(game for game in schedule if game.day >= cutoff)
        with (
            patch("src.replay.season_forecasts.ITERATIONS", 12),
            patch("src.replay.season_forecasts.read_completed", return_value=done),
            patch("src.replay.season_forecasts.read_archive_schedule", return_value=remaining),
        ):
            result = SeasonForecastService(self.replay, trained_m1(), None).run(cutoff.isoformat(), True)

        self.assertEqual(result["season"], 2026)
        self.assertEqual(result["completed_games"] + result["scheduled_games"], 720)
        self.assertEqual(result["missing_games"], 0)
        self.assertEqual(result["schedule"]["mode"], "retrospective_schedule_assumption")
        self.assertFalse(result["formal_backtest"])
        self.assertEqual(len(result["teams"]), 10)
        self.assertTrue(any(team["korean_series"]["positive"] for team in result["teams"]))
        for team in result["teams"]:
            title = team["korean_series"]
            self.assertEqual(title["valid"] + title["unresolved"], 12)

    def test_completed_season_at_postseason_start_does_not_read_schedule(self) -> None:
        done = tuple(PlayedGame(game, 1, 2) for game in round_robin())
        with (
            patch("src.replay.season_forecasts.ITERATIONS", 2),
            patch("src.replay.season_forecasts.read_completed", return_value=done),
            patch("src.replay.season_forecasts.load_schedule_snapshot", side_effect=AssertionError),
            patch("src.replay.season_forecasts.read_archive_schedule", side_effect=AssertionError),
        ):
            service = SeasonForecastService(self.replay, trained_m1(), self.root / "missing.json")
            for retrospective in (False, True):
                with self.subTest(retrospective=retrospective):
                    result = service.run("2026-10-14", retrospective)
                    self.assertEqual(result["schedule"]["mode"], "completed_regular_season")
                    self.assertEqual(result["completed_games"], 720)
                    self.assertEqual(result["scheduled_games"], 0)
                    self.assertEqual(result["missing_games"], 0)
                    self.assertEqual(len(result["teams"]), 10)

    def test_team_strength_works_without_season_simulation(self) -> None:
        cutoff = date(2026, 8, 1)
        game = PlayedGame(round_robin()[0], 4, 2)
        with (
            patch("src.replay.season_forecasts.read_completed", return_value=(game,)),
            patch("src.replay.season_forecasts.regular.simulate", side_effect=AssertionError),
        ):
            result = team_strength(self.replay, cutoff.isoformat())

        self.assertEqual(result["completed_games"], 1)
        home = next(team for team in result["teams"] if team["team_id"] == game.fixture.home)
        self.assertEqual(home["season"]["home"]["wins"], 1)
        self.assertEqual(home["season"]["opponents"][str(game.fixture.away)]["wins"], 1)

    def test_schedule_requires_cutoff_or_deliberate_retrospective_mode(self) -> None:
        snapshot = self.root / "schedule.json"
        snapshot.write_text(json.dumps({
            "schema": SNAPSHOT_SCHEMA,
            "season": 2026,
            "published_at": "2026-09-02T00:00:00+09:00",
            "source_url": "https://www.koreabaseball.com/",
            "version": "synthetic",
            "fixtures": [],
        }), encoding="utf-8")
        with patch("src.replay.season_forecasts.read_completed", return_value=()):
            for path in (None, snapshot):
                with self.subTest(path=path), self.assertRaises(ReplayError):
                    SeasonForecastService(self.replay, trained_m1(), path).run("2026-09-01", False)

        with self.assertRaises(ReplayError):
            SeasonForecastService(self.replay, trained_m1(), None).run("2026-10-15", True)
