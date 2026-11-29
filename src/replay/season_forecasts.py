"""2026년 정규시즌과 한국시리즈 전망을 기존 시뮬레이터에 연결한다."""

from contextlib import closing
from dataclasses import replace
from datetime import date
from pathlib import Path
from threading import Lock
from typing import cast

from .data import ReplayError, ReplayService, Row, team_name
from ..models.game_outcome import model as m1
from ..simulation.postseason import engine as postseason
from ..simulation.postseason.data import seed_input
from ..simulation.regular_season import engine as regular
from ..simulation.regular_season.data import (
    cutoff_timestamp,
    load_schedule_snapshot,
    open_readonly,
    parse_day,
    read_archive_schedule,
    read_completed,
)
from ..simulation.regular_season.rules import KBO_2025, PlayedGame, SeasonRules, validate_schedule
from ..simulation.support_analysis.analysis import team_profile


SEASON = 2026
OPENING_DAY = date(SEASON, 3, 28)
POSTSEASON_START = date(SEASON, 10, 14)
ITERATIONS = 1000
SEED = 42

# 공식 규정 제1~3조의 경기 수·순위 처리는 2025년과 동일하다.
# 전년도 최종 순위는 한국시리즈 우승·준우승을 우선하고
# 3위 이하는 2025년 정규시즌 순으로 정한다.
RULES_2026 = replace(
    KBO_2025,
    season=SEASON,
    previous_rank={
        team: rank for rank, team in enumerate(
            (2003, 2010, 2005, 2008, 2004, 2002, 2007, 2001, 2006, 2009),
            start=1,
        )
    },
)
RULES_SOURCE = (
    "https://6ptotvmi5753.edge.naverncp.com/KBO_FILE/ebook/pdf/"
    "2026_%EB%A6%AC%EA%B7%B8%EA%B7%9C%EC%A0%95.pdf"
)
POSTSEASON_SOURCE = (
    "https://www.koreabaseball.com/MediaNews/Notice/View.aspx?bdSe=12183"
)
PREVIOUS_RANK_SOURCE = (
    "https://www.tving.com/sports/kbo/history?gameSeason=0&tab=team&yearSeason=2025"
)
PREVIOUS_SERIES_SOURCE = (
    "https://koreabaseball.com/MediaNews/News/BreakingNews/View.aspx?bdSe=60387"
)

# 기존 2025 대진 계산기는 2026년 제30~46조와 동일한 진입 시드,
# 홈구장 순서, 승수 및 연장 처리 가정을 사용한다.
POSTSEASON_RULESET_SEASON = 2025


def forecast_day(as_of: str) -> date:
    """2026년 웹 전망의 날짜 범위를 검증한다."""
    try:
        cutoff = parse_day(as_of)
    except ValueError as error:
        raise ReplayError("기준일은 YYYY-MM-DD 형식이어야 합니다.") from error

    if not OPENING_DAY <= cutoff <= POSTSEASON_START:
        raise ReplayError("기준일은 2026-03-28부터 2026-10-14까지 선택하세요.")

    return cutoff


def completed_before(replay: ReplayService, cutoff: date) -> tuple[PlayedGame, ...]:
    """승인 두 DB에 공통으로 있는 기준일 전 완료 경기만 읽는다."""
    with (
        closing(open_readonly(replay.standard_path)) as standard,
        closing(open_readonly(replay.model_path)) as model_data,
    ):
        return read_completed(standard, model_data, SEASON, cutoff)


def team_strength(replay: ReplayService, as_of: str) -> Row:
    """시즌 전망 실행과 독립적으로 완료 경기 기반 팀 전력을 반환한다."""
    cutoff = forecast_day(as_of)
    completed = completed_before(replay, cutoff)
    teams = RULES_2026.teams
    return {
        "as_of_kst": cutoff_timestamp(cutoff),
        "completed_games": len(completed),
        "teams": [
            {"name": team_name(team), **team_profile(team, teams, completed, cutoff)}
            for team in teams
        ],
    }


class SeasonForecastService:
    """기준일별 전망을 요청할 때 승인 DB를 닫힌 상태로 유지한다."""

    def __init__(
        self,
        replay: ReplayService,
        model: m1.Model,
        schedule: Path | None,
    ) -> None:
        self.replay = replay
        self.model = model
        self.schedule = schedule
        self.running = Lock()

    def run(self, as_of: str, retrospective: bool) -> Row:
        """동일한 정규시즌 반복의 시드로 한국시리즈 우승까지 집계한다."""
        cutoff = forecast_day(as_of)

        if not self.running.acquire(blocking=False):
            raise ReplayError("다른 시즌 전망을 계산하고 있습니다.", 409)

        try:
            return self._calculate(cutoff, retrospective)
        finally:
            self.running.release()

    def _calculate(self, cutoff: date, retrospective: bool) -> Row:
        rules: SeasonRules = RULES_2026
        with (
            closing(open_readonly(self.replay.standard_path)) as standard,
            closing(open_readonly(self.replay.model_path)) as model_data,
        ):
            completed = read_completed(standard, model_data, SEASON, cutoff)

            if len(completed) == rules.total_games:
                remaining = ()
                schedule = {"mode": "completed_regular_season"}
            elif self.schedule and not retrospective:
                try:
                    remaining, schedule = load_schedule_snapshot(self.schedule, SEASON, cutoff)
                except (OSError, ValueError) as error:
                    raise ReplayError(
                        "승인 일정 파일 또는 공개 시각을 확인하세요.",
                    ) from error
                # 응답은 공개 일정의 계보만 노출한다. 로컬 파일 경로는 제외한다.
                del schedule["snapshot_path"], schedule["entries"]
            elif retrospective:
                remaining = read_archive_schedule(standard, SEASON, cutoff)
                schedule = {
                    "mode": "retrospective_schedule_assumption",
                    "publication_independently_verified": False,
                    "source": "승인 표준 DB의 사후 경기 식별 정보",
                }
            else:
                raise ReplayError(
                    "기준일 이전 공개 일정 파일을 지정하거나 사후 일정 가정을 선택하세요.",
                )

        fixtures = [*(game.fixture for game in completed), *remaining]
        missing = validate_schedule(rules, fixtures)
        missing_games = sum(item["missing_games"] for item in missing)

        iterations = regular.simulate(
            rules,
            cutoff,
            completed,
            remaining,
            regular.M1Sampler(self.model),
            ITERATIONS,
            SEED,
        )
        regular_summary = cast(dict[str, Row], regular.summarize(rules, iterations)["teams"])
        initial = regular.build_state(rules, completed)
        draws = tuple(seed_input(iteration, rules.teams) for iteration in iterations)
        brackets = postseason.simulate(
            POSTSEASON_RULESET_SEASON,
            draws,
            postseason.FixedProfileSampler(self.model, initial, cutoff),
            SEED,
        )
        series_summary = cast(
            dict[str, Row],
            postseason.summarize(POSTSEASON_RULESET_SEASON, rules.teams, brackets)["teams"],
        )

        return {
            "season": SEASON,
            "as_of_kst": cutoff_timestamp(cutoff),
            "iterations": ITERATIONS,
            "seed": SEED,
            "completed_games": len(completed),
            "scheduled_games": len(remaining),
            "missing_games": missing_games,
            "schedule": schedule,
            "rules_source": RULES_SOURCE,
            "previous_rank_source": PREVIOUS_RANK_SOURCE,
            "previous_series_source": PREVIOUS_SERIES_SOURCE,
            "postseason_source": POSTSEASON_SOURCE,
            "formal_backtest": False,
            "teams": [
                {
                    "team_id": team,
                    "name": team_name(team),
                    "regular_season": regular_summary[str(team)],
                    "korean_series": series_summary[str(team)]["korean_series_champion"],
                    "korean_series_entry": series_summary[str(team)]["korean_series_entry"],
                    "postseason_rounds": series_summary[str(team)]["rounds"],
                    "observed_strength": team_profile(team, rules.teams, completed, cutoff),
                }
                for team in rules.teams
            ],
        }
