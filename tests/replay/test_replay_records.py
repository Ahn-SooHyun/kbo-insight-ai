"""선수 기록과 경기 재생 경계의 통계 계약을 검증한다."""

from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from src.replay.data import ReplayError, ReplayService
from src.replay.records import (
    apply_result,
    calculate_rates,
    empty_counts,
    game_records,
    list_players,
    player_record,
)
from tests.replay.test_replay import synthetic_asset
from tests.replay.test_replay_acceptance import (
    get_json,
    running_server,
    verify_http_error,
)


AWAY = 2007
HOME = 2003
OTHER = 2001

HITTER = "hf:10001"
SECOND = "hf:10002"
THIRD = "hf:10003"
PITCHER = "hf:10004"
RELIEF_ONE = "hf:10005"
RELIEF_TWO = "hf:10006"

FIRST_GAME = "synthetic-1"
SECOND_GAME = "synthetic-2"
THIRD_GAME = "synthetic-3"

HITTER_COUNTS = (
    "pa",
    "ab",
    "hits",
    "home_runs",
    "walks",
    "hbp",
    "strikeouts",
)


def insert(
    db: sqlite3.Connection,
    table: str,
    values: dict[str, object],
) -> None:
    """테스트 전용 자료를 명시된 컬럼에 삽입한다."""
    columns = ", ".join(values)
    placeholders = ", ".join("?" for _ in values)

    db.execute(
        f"INSERT INTO {table} ({columns}) VALUES ({placeholders})",
        tuple(values.values()),
    )


def create_records_fixture(path: Path) -> None:
    """운영 자산과 독립적인 선수 기록 합성 자료를 생성한다."""
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE games (
                game_id TEXT PRIMARY KEY,
                season INTEGER,
                date TEXT,
                competition TEXT,
                home_team_id INTEGER,
                away_team_id INTEGER,
                result_valid INTEGER,
                status TEXT
            );

            CREATE VIEW eligible_games AS
            SELECT * FROM games
            WHERE result_valid = 1 AND status = 'Final';

            CREATE TABLE player_observations (
                player_id TEXT,
                season INTEGER,
                team_id INTEGER,
                name TEXT
            );

            CREATE TABLE player_games (
                game_id TEXT,
                team_id INTEGER,
                player_id TEXT,
                role TEXT,
                observed_pa INTEGER,
                observed_ab INTEGER,
                observed_hits INTEGER,
                observed_home_runs INTEGER,
                observed_walks INTEGER,
                observed_hbp INTEGER,
                observed_strikeouts INTEGER,
                observed_bf INTEGER,
                observed_outs INTEGER,
                observed_pitches INTEGER,
                PRIMARY KEY (game_id, team_id, player_id, role)
            );

            CREATE TABLE player_admission (
                game_id TEXT,
                team_id INTEGER,
                player_id TEXT,
                role TEXT,
                admitted INTEGER,
                PRIMARY KEY (game_id, team_id, player_id, role)
            );

            CREATE VIEW eligible_player_games AS
            SELECT p.*
            FROM player_games p
            JOIN player_admission a
                USING (game_id, team_id, player_id, role)
            WHERE a.admitted = 1;

            CREATE TABLE plate_appearances (
                game_id TEXT,
                pa_number INTEGER,
                inning INTEGER,
                half TEXT,
                start_batter_id TEXT,
                end_batter_id TEXT,
                start_pitcher_id TEXT,
                end_pitcher_id TEXT,
                credited_batter_candidate TEXT,
                credited_pitcher_candidate TEXT,
                participant_changed INTEGER,
                event TEXT,
                result_valid INTEGER,
                state_valid INTEGER,
                physical_pitch_rows INTEGER,
                pitch_order_valid INTEGER,
                pre_outs INTEGER,
                post_outs INTEGER,
                post_on_1b TEXT,
                post_on_2b TEXT,
                post_on_3b TEXT,
                PRIMARY KEY (game_id, pa_number)
            );

            CREATE VIEW eligible_states AS
            SELECT * FROM plate_appearances
            WHERE state_valid = 1;

            CREATE TABLE pitches (
                game_id TEXT,
                pa_number INTEGER,
                pitch_number INTEGER,
                batter_id TEXT,
                pitcher_id TEXT,
                order_valid INTEGER,
                PRIMARY KEY (game_id, pa_number, pitch_number)
            );

            CREATE TABLE pitching_records (
                game_id TEXT,
                team_id INTEGER,
                hf_candidate_id TEXT,
                outs INTEGER,
                batters_faced INTEGER,
                pitches INTEGER,
                at_bats INTEGER,
                hits INTEGER,
                home_runs INTEGER,
                walks_hbp INTEGER,
                strikeouts INTEGER,
                runs INTEGER,
                earned_runs INTEGER,
                is_starter INTEGER,
                valid INTEGER
            );

            CREATE VIEW direct_pitching_candidates AS
            SELECT * FROM pitching_records WHERE valid = 1;
        """)

        games = (
            (FIRST_GAME, 2025, "2025-03-22", HOME, AWAY),
            (SECOND_GAME, 2025, "2025-06-10", OTHER, HOME),
            (THIRD_GAME, 2026, "2026-04-01", OTHER, AWAY),
        )

        for game_id, season, day, home, away in games:
            insert(db, "games", {
                "game_id": game_id,
                "season": season,
                "date": day,
                "competition": "regular",
                "home_team_id": home,
                "away_team_id": away,
                "result_valid": 1,
                "status": "Final",
            })

        db.executemany(
            "INSERT INTO player_observations VALUES (?, ?, ?, ?)",
            (
                (HITTER, 2025, AWAY, "합성타자"),
                (HITTER, 2025, HOME, "합성타자"),
                (HITTER, 2026, AWAY, "합성타자"),
                (SECOND, 2025, AWAY, "합성선수2"),
                (THIRD, 2025, AWAY, "합성선수3"),
                (PITCHER, 2025, HOME, "합성투수"),
                (RELIEF_ONE, 2025, HOME, "합성구원1"),
                (RELIEF_TWO, 2025, HOME, "합성구원2"),
            ),
        )

        def add_pa(
            game_id: str,
            number: int,
            batter: str,
            event: str,
            pre_outs: int,
            post_outs: int,
            runner: str | None = None,
        ) -> None:
            insert(db, "plate_appearances", {
                "game_id": game_id,
                "pa_number": number,
                "inning": 1,
                "half": "top",
                "start_batter_id": batter,
                "end_batter_id": batter,
                "start_pitcher_id": PITCHER,
                "end_pitcher_id": PITCHER,
                "credited_batter_candidate": batter,
                "credited_pitcher_candidate": PITCHER,
                "participant_changed": 0,
                "event": event,
                "result_valid": 1,
                "state_valid": 1,
                "physical_pitch_rows": 1,
                "pitch_order_valid": 1,
                "pre_outs": pre_outs,
                "post_outs": post_outs,
                "post_on_1b": runner,
                "post_on_2b": None,
                "post_on_3b": None,
            })

            insert(db, "pitches", {
                "game_id": game_id,
                "pa_number": number,
                "pitch_number": 1,
                "batter_id": batter,
                "pitcher_id": PITCHER,
                "order_valid": 1,
            })

        add_pa(FIRST_GAME, 1, HITTER, "single", 0, 0, HITTER)
        add_pa(FIRST_GAME, 2, SECOND, "strikeout", 0, 1, HITTER)
        add_pa(FIRST_GAME, 3, THIRD, "home_run", 1, 1)
        add_pa(SECOND_GAME, 1, HITTER, "field_out", 0, 1)
        add_pa(THIRD_GAME, 1, HITTER, "walk", 0, 0, HITTER)

        def add_player(
            game_id: str,
            team: int,
            player: str,
            role: str,
            **counts: int,
        ) -> None:
            insert(db, "player_games", {
                "game_id": game_id,
                "team_id": team,
                "player_id": player,
                "role": role,
                **{
                    f"observed_{key}": value
                    for key, value in counts.items()
                },
            })

            insert(db, "player_admission", {
                "game_id": game_id,
                "team_id": team,
                "player_id": player,
                "role": role,
                "admitted": 1,
            })

        def add_hitter(
            game_id: str,
            team: int,
            player: str,
            event: str,
        ) -> None:
            counts = empty_counts("hitter")
            apply_result(counts, "hitter", event)

            add_player(
                game_id,
                team,
                player,
                "hitter",
                **{
                    key: counts[key]
                    for key in HITTER_COUNTS
                },
            )

        add_hitter(FIRST_GAME, AWAY, HITTER, "single")
        add_hitter(FIRST_GAME, AWAY, SECOND, "strikeout")
        add_hitter(FIRST_GAME, AWAY, THIRD, "home_run")
        add_hitter(SECOND_GAME, HOME, HITTER, "field_out")
        add_hitter(THIRD_GAME, AWAY, HITTER, "walk")

        add_player(
            FIRST_GAME,
            HOME,
            PITCHER,
            "pitcher",
            bf=3,
            ab=3,
            hits=2,
            home_runs=1,
            walks=0,
            hbp=0,
            strikeouts=1,
            outs=1,
            pitches=3,
        )

        insert(db, "pitching_records", {
            "game_id": FIRST_GAME,
            "team_id": HOME,
            "hf_candidate_id": PITCHER,
            "outs": 1,
            "batters_faced": 3,
            "pitches": 3,
            "at_bats": 3,
            "hits": 2,
            "home_runs": 1,
            "walks_hbp": 0,
            "strikeouts": 1,
            "runs": 2,
            "earned_runs": 2,
            "is_starter": 1,
            "valid": 1,
        })

        db.commit()


class RecordsFixture(unittest.TestCase):
    """공통 테스트 자료만 제공하여 테스트 중복 상속을 피한다."""

    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.path = Path(self.temp.name) / "records.sqlite3"

        create_records_fixture(self.path)


class PlayerRecordsTest(RecordsFixture):
    """선수 소속 이력과 기간별 누적 기록을 확인한다."""

    def test_role_and_team_filter(self) -> None:
        hitters = list_players(self.path, AWAY, "hitter")
        pitchers = list_players(self.path, HOME, "pitcher")

        self.assertIn(
            HITTER,
            {item["player_id"] for item in hitters},
        )

        self.assertNotIn(
            PITCHER,
            {item["player_id"] for item in hitters},
        )

        self.assertEqual(
            [item["player_id"] for item in pitchers],
            [PITCHER],
        )

    def test_wrong_team_rejected(self) -> None:
        with self.assertRaises(ReplayError) as error:
            player_record(self.path, OTHER, "hitter", HITTER)

        self.assertEqual(error.exception.status, 404)

    def test_wrong_role_rejected(self) -> None:
        with self.assertRaises(ReplayError):
            player_record(self.path, AWAY, "pitcher", HITTER)

    def test_weighted_career_rates(self) -> None:
        data = player_record(self.path, AWAY, "hitter", HITTER)
        stats = data["stats"]

        self.assertEqual(stats["games"], 3)
        self.assertEqual(stats["pa"], 3)
        self.assertEqual(stats["ab"], 2)
        self.assertEqual(stats["hits"], 1)
        self.assertEqual(stats["walks"], 1)

        self.assertAlmostEqual(stats["avg"], 0.5)
        self.assertAlmostEqual(stats["obp"], 2 / 3)
        self.assertAlmostEqual(stats["slg"], 0.5)
        self.assertAlmostEqual(stats["ops"], 2 / 3 + 0.5)

    def test_selected_team_only(self) -> None:
        data = player_record(
            self.path,
            AWAY,
            "hitter",
            HITTER,
            scope="team",
        )

        self.assertEqual(data["stats"]["games"], 2)
        self.assertEqual(data["stats"]["ab"], 1)
        self.assertEqual(data["stats"]["hits"], 1)
        self.assertEqual(data["stats"]["avg"], 1)

    def test_year_and_month(self) -> None:
        season = player_record(
            self.path,
            AWAY,
            "hitter",
            HITTER,
            year=2025,
        )

        monthly = player_record(
            self.path,
            AWAY,
            "hitter",
            HITTER,
            year=2025,
            month=6,
        )

        self.assertEqual(season["stats"]["games"], 2)
        self.assertEqual(len(season["periods"]), 2)
        self.assertEqual(monthly["stats"]["games"], 1)
        self.assertEqual(monthly["stats"]["avg"], 0)
        self.assertEqual(monthly["periods"][0]["key"], SECOND_GAME)

    def test_month_requires_year(self) -> None:
        with self.assertRaises(ReplayError):
            player_record(
                self.path,
                AWAY,
                "hitter",
                HITTER,
                month=3,
            )

    def test_missing_period_is_not_zero_average(self) -> None:
        data = player_record(
            self.path,
            AWAY,
            "hitter",
            HITTER,
            year=2025,
            month=12,
        )

        self.assertIsNone(data["stats"]["avg"])
        self.assertIsNone(data["stats"]["hits"])
        self.assertEqual(data["periods"], [])

    def test_pitcher_direct_earned_runs(self) -> None:
        data = player_record(
            self.path,
            HOME,
            "pitcher",
            PITCHER,
        )

        stats = data["stats"]

        self.assertEqual(stats["outs"], 1)
        self.assertEqual(stats["earned_runs"], 2)
        self.assertEqual(stats["starts"], 1)
        self.assertAlmostEqual(stats["era"], 54)
        self.assertAlmostEqual(stats["whip"], 6)

    def test_unmatched_pitching_record(self) -> None:
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE pitching_records SET hits = 1")
            db.commit()

        data = player_record(
            self.path,
            HOME,
            "pitcher",
            PITCHER,
        )

        self.assertIsNone(data["stats"]["era"])
        self.assertIsNone(data["stats"]["earned_runs"])
        self.assertEqual(data["stats"]["hits"], 2)

    def test_invalid_earned_runs(self) -> None:
        """실점보다 많은 자책점은 채택하지 않는다."""
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""
                UPDATE pitching_records
                SET runs = 1, earned_runs = 2
            """)
            db.commit()

        stats = player_record(
            self.path,
            HOME,
            "pitcher",
            PITCHER,
        )["stats"]

        self.assertIsNone(stats["runs"])
        self.assertIsNone(stats["earned_runs"])
        self.assertIsNone(stats["era"])
        self.assertEqual(stats["hits"], 2)

    def test_duplicate_direct_pitching_candidates(self) -> None:
        """동일 선수의 직접 기록 후보가 중복되면 채택하지 않는다."""
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""
                INSERT INTO pitching_records
                SELECT * FROM pitching_records
            """)
            db.commit()

        stats = player_record(
            self.path,
            HOME,
            "pitcher",
            PITCHER,
        )["stats"]

        self.assertIsNone(stats["starts"])
        self.assertIsNone(stats["earned_runs"])
        self.assertIsNone(stats["era"])

    def test_excluded_game_is_not_counted(self) -> None:
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(
                """
                UPDATE player_admission
                SET admitted = 0
                WHERE game_id = ?
                """,
                (FIRST_GAME,),
            )
            db.commit()

        result = player_record(
            self.path,
            AWAY,
            "hitter",
            HITTER,
        )

        self.assertEqual(result["stats"]["games"], 2)
        self.assertEqual(result["coverage"]["excluded_rows"], 1)
        self.assertEqual(result["stats"]["hits"], 0)

    def test_zero_denominator(self) -> None:
        stats = calculate_rates(
            empty_counts("pitcher"),
            "pitcher",
        )

        self.assertIsNone(stats["avg"])
        self.assertIsNone(stats["ops"])
        self.assertIsNone(stats["era"])
        self.assertIsNone(stats["whip"])

    def test_extra_count_mismatch(self) -> None:
        """추가 타석 집계가 승인 집계와 다르면 비율을 확정하지 않는다."""
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(
                """
                UPDATE plate_appearances
                SET event = 'home_run'
                WHERE game_id = ?
                  AND pa_number = 1
                """,
                (FIRST_GAME,),
            )
            db.commit()

        stats = player_record(
            self.path,
            AWAY,
            "hitter",
            HITTER,
            scope="team",
        )["stats"]

        self.assertEqual(stats["hits"], 1)
        self.assertIsNone(stats["total_bases"])
        self.assertIsNone(stats["slg"])
        self.assertIsNone(stats["ops"])

    def test_grouped_result_counts(self) -> None:
        """SQL 그룹 집계와 건별 누적 결과가 일치한다."""
        grouped = empty_counts("hitter")
        repeated = empty_counts("hitter")

        apply_result(
            grouped,
            role="hitter",
            event="double",
            amount=3,
        )

        for _ in range(3):
            apply_result(
                repeated,
                role="hitter",
                event="double",
            )

        self.assertEqual(grouped, repeated)
        self.assertEqual(grouped["total_bases"], 6)

    def test_unknown_name_retains_player_identity(self) -> None:
        """이름이 없는 선수도 이름을 추측하지 않고 ID를 유지한다."""
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(
                """
                DELETE FROM player_observations
                WHERE player_id = ?
                """,
                (HITTER,),
            )
            db.commit()

        roster = list_players(
            self.path,
            AWAY,
            "hitter",
        )

        player = next(
            item for item in roster
            if item["player_id"] == HITTER
        )

        self.assertIsNone(player["name"])
        self.assertEqual(player["aliases"], [])
        self.assertEqual(player["player_id"], HITTER)


class GameRecordsTest(RecordsFixture):
    """재생 위치별 선수 기록과 미래 결과 차단을 확인한다."""

    def test_initial_boundary(self) -> None:
        data = game_records(
            self.path,
            FIRST_GAME,
            f"{FIRST_GAME}:0",
        )

        self.assertEqual(data["away"]["hitter"], [])
        self.assertEqual(data["home"]["pitcher"], [])
        self.assertEqual(data["coverage"]["missing_pa"], 0)
        self.assertIsNone(data["field"])

    def test_first_plate_appearance(self) -> None:
        data = game_records(
            self.path,
            FIRST_GAME,
            f"{FIRST_GAME}:1",
        )

        self.assertEqual(len(data["away"]["hitter"]), 1)

        hitter = data["away"]["hitter"][0]
        pitcher = data["home"]["pitcher"][0]

        self.assertEqual(hitter["player_id"], HITTER)
        self.assertEqual(hitter["stats"]["hits"], 1)
        self.assertEqual(pitcher["stats"]["pitches"], 1)

        self.assertFalse(hitter["partial"])
        self.assertFalse(pitcher["partial"])

        self.assertEqual(
            data["field"]["bases"][0]["player_id"],
            HITTER,
        )

        self.assertEqual(
            data["field"]["bases"][0]["name"],
            "합성타자",
        )

    def test_future_home_run_not_visible(self) -> None:
        first = game_records(
            self.path,
            FIRST_GAME,
            f"{FIRST_GAME}:1",
        )

        full = game_records(
            self.path,
            FIRST_GAME,
            f"{FIRST_GAME}:3",
        )

        self.assertEqual(
            first["home"]["pitcher"][0]["stats"]["home_runs"],
            0,
        )

        self.assertEqual(
            full["home"]["pitcher"][0]["stats"]["home_runs"],
            1,
        )

        visible = {
            item["player_id"]
            for item in first["away"]["hitter"]
        }

        self.assertNotIn(THIRD, visible)

    def test_pitcher_prefix_earned_runs_not_used(self) -> None:
        data = game_records(
            self.path,
            FIRST_GAME,
            f"{FIRST_GAME}:3",
        )

        stats = data["home"]["pitcher"][0]["stats"]

        self.assertIsNone(stats["earned_runs"])
        self.assertIsNone(stats["era"])
        self.assertEqual(stats["outs"], 1)

    def test_cross_game_boundary_rejected(self) -> None:
        with self.assertRaises(ReplayError):
            game_records(
                self.path,
                FIRST_GAME,
                f"{SECOND_GAME}:1",
            )

    def test_uncertain_attribution(self) -> None:
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(
                """
                UPDATE plate_appearances
                SET credited_batter_candidate = NULL
                WHERE game_id = ?
                  AND pa_number = 1
                """,
                (FIRST_GAME,),
            )
            db.commit()

        data = game_records(
            self.path,
            FIRST_GAME,
            f"{FIRST_GAME}:1",
        )

        item = data["away"]["hitter"][0]

        self.assertEqual(item["uncredited"], 1)
        self.assertFalse(item["appearances"][0]["credited"])
        self.assertTrue(item["partial"])
        self.assertIsNone(item["stats"]["avg"])

    def test_invalid_pitch_order_is_not_counted(self) -> None:
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(
                """
                UPDATE pitches
                SET order_valid = 0
                WHERE game_id = ?
                  AND pa_number = 1
                """,
                (FIRST_GAME,),
            )
            db.commit()

        data = game_records(
            self.path,
            FIRST_GAME,
            f"{FIRST_GAME}:1",
        )

        pitcher = data["home"]["pitcher"][0]

        self.assertIsNone(pitcher["stats"]["pitches"])
        self.assertTrue(pitcher["partial"])

    def test_missing_pitch_rows(self) -> None:
        """관측 투구 행이 부족하면 투구 수를 확정하지 않는다."""
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(
                """
                UPDATE plate_appearances
                SET physical_pitch_rows = 2
                WHERE game_id = ?
                  AND pa_number = 1
                """,
                (FIRST_GAME,),
            )
            db.commit()

        data = game_records(
            self.path,
            FIRST_GAME,
            f"{FIRST_GAME}:1",
        )

        pitcher = data["home"]["pitcher"][0]

        self.assertEqual(pitcher["unknown_pitches"], 1)
        self.assertIsNone(pitcher["stats"]["pitches"])

    def test_missing_pa_does_not_create_complete_rates(self) -> None:
        """재생 경계 내부 누락이 있어도 이후 기록을 당겨오지 않는다."""
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(
                """
                DELETE FROM plate_appearances
                WHERE game_id = ?
                  AND pa_number = 2
                """,
                (FIRST_GAME,),
            )

            db.execute(
                """
                DELETE FROM pitches
                WHERE game_id = ?
                  AND pa_number = 2
                """,
                (FIRST_GAME,),
            )
            db.commit()

        before = game_records(
            self.path,
            FIRST_GAME,
            f"{FIRST_GAME}:1",
        )

        after = game_records(
            self.path,
            FIRST_GAME,
            f"{FIRST_GAME}:3",
        )

        self.assertEqual(before["coverage"]["missing_pa"], 0)
        self.assertFalse(before["home"]["pitcher"][0]["partial"])

        self.assertEqual(after["coverage"]["missing_pa"], 1)
        self.assertEqual(after["coverage"]["visible_pa"], 2)

        pitcher = after["home"]["pitcher"][0]

        self.assertTrue(pitcher["partial"])
        self.assertEqual(pitcher["stats"]["hits"], 2)
        self.assertIsNone(pitcher["stats"]["outs"])
        self.assertIsNone(pitcher["stats"]["pitches"])
        self.assertIsNone(pitcher["stats"]["ops"])

        for hitter in after["away"]["hitter"]:
            self.assertTrue(hitter["partial"])
            self.assertIsNone(hitter["stats"]["avg"])

    def test_excluded_state_does_not_create_complete_rates(self) -> None:
        """제외된 상태의 기록은 0으로 간주하지 않는다."""
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(
                """
                UPDATE plate_appearances
                SET state_valid = 0
                WHERE game_id = ?
                  AND pa_number = 2
                """,
                (FIRST_GAME,),
            )
            db.commit()

        data = game_records(
            self.path,
            FIRST_GAME,
            f"{FIRST_GAME}:2",
        )

        self.assertEqual(data["coverage"]["excluded_states"], 1)
        self.assertEqual(data["coverage"]["missing_pa"], 0)
        self.assertIsNone(data["field"])

        hitter = data["away"]["hitter"][0]
        pitcher = data["home"]["pitcher"][0]

        self.assertTrue(hitter["partial"])
        self.assertTrue(pitcher["partial"])

        self.assertIsNone(hitter["stats"]["avg"])
        self.assertIsNone(pitcher["stats"]["whip"])

    def test_middle_pitcher_is_not_omitted(self) -> None:
        """한 타석의 중간 투수도 실제 투구 기록으로 표시한다."""
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(
                """
                UPDATE plate_appearances
                SET end_pitcher_id = ?,
                    credited_pitcher_candidate = NULL,
                    participant_changed = 1,
                    physical_pitch_rows = 3
                WHERE game_id = ?
                  AND pa_number = 1
                """,
                (RELIEF_TWO, FIRST_GAME),
            )

            for number, pitcher in (
                (2, RELIEF_ONE),
                (3, RELIEF_TWO),
            ):
                insert(db, "pitches", {
                    "game_id": FIRST_GAME,
                    "pa_number": 1,
                    "pitch_number": number,
                    "batter_id": HITTER,
                    "pitcher_id": pitcher,
                    "order_valid": 1,
                })

            db.commit()

        data = game_records(
            self.path,
            FIRST_GAME,
            f"{FIRST_GAME}:1",
        )

        pitchers = data["home"]["pitcher"]

        self.assertEqual(
            [player["player_id"] for player in pitchers],
            [PITCHER, RELIEF_ONE, RELIEF_TWO],
        )

        for pitcher in pitchers:
            self.assertEqual(pitcher["stats"]["pitches"], 1)
            self.assertEqual(pitcher["stats"]["bf"], 0)
            self.assertEqual(pitcher["uncredited"], 1)
            self.assertTrue(pitcher["partial"])
            self.assertIsNone(pitcher["stats"]["outs"])

    def test_middle_batter_is_not_omitted(self) -> None:
        """타석 도중 교체된 타자의 결과 귀속을 추측하지 않는다."""
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(
                """
                UPDATE plate_appearances
                SET end_batter_id = ?,
                    credited_batter_candidate = NULL,
                    participant_changed = 1,
                    physical_pitch_rows = 3
                WHERE game_id = ?
                  AND pa_number = 1
                """,
                (THIRD, FIRST_GAME),
            )

            for number, batter in (
                (2, SECOND),
                (3, THIRD),
            ):
                insert(db, "pitches", {
                    "game_id": FIRST_GAME,
                    "pa_number": 1,
                    "pitch_number": number,
                    "batter_id": batter,
                    "pitcher_id": PITCHER,
                    "order_valid": 1,
                })

            db.commit()

        data = game_records(
            self.path,
            FIRST_GAME,
            f"{FIRST_GAME}:1",
        )

        hitters = data["away"]["hitter"]

        self.assertEqual(
            [player["player_id"] for player in hitters],
            [HITTER, SECOND, THIRD],
        )

        for hitter in hitters:
            self.assertEqual(hitter["uncredited"], 1)
            self.assertTrue(hitter["partial"])
            self.assertIsNone(hitter["stats"]["avg"])

        pitcher = data["home"]["pitcher"][0]

        self.assertEqual(pitcher["stats"]["pitches"], 3)
        self.assertEqual(pitcher["stats"]["bf"], 1)

    def test_http_contract(self) -> None:
        service = ReplayService(
            self.path,
            self.path,
            synthetic_asset(),
        )

        with running_server(service) as base:
            roster = get_json(
                base,
                "/api/players",
                team=AWAY,
                role="hitter",
            )

            self.assertTrue(roster["players"])

            data = get_json(
                base,
                "/api/player-record",
                team=AWAY,
                role="hitter",
                player_id=HITTER,
                year=2025,
                month=3,
            )

            self.assertEqual(data["stats"]["hits"], 1)

            prefix = get_json(
                base,
                "/api/game-records",
                game_id=FIRST_GAME,
                boundary=f"{FIRST_GAME}:1",
            )

            self.assertEqual(prefix["pa_number"], 1)
            self.assertEqual(prefix["coverage"]["missing_pa"], 0)

            verify_http_error(
                base,
                "/api/player-record",
                404,
                team=OTHER,
                role="hitter",
                player_id=HITTER,
            )

            verify_http_error(
                base,
                "/api/game-records",
                400,
                game_id=FIRST_GAME,
                boundary=f"{SECOND_GAME}:1",
            )


if __name__ == "__main__":
    unittest.main()
