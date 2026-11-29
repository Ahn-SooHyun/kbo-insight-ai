"""승인된 저장 예측기를 로컬 웹의 사전 입력과 관측 비교에 연결한다."""

from collections.abc import Mapping
from contextlib import closing
from datetime import date, timedelta
import logging
from pathlib import Path
import sqlite3
from typing import cast

from .data import TEAM_NAMES, ReplayError, ReplayService, Row, open_readonly, verify_hash
from ..evaluation.final_evaluation import model_columns
from ..evaluation.final_scoring import parse_final_target
from ..evaluation.fixed_assets import ASSETS
from ..models.game_outcome import model as m1
from ..models.game_state_value import value as m4
from ..models.plate_appearance import model as m2
from ..models.plate_appearance import probability as p2
from ..models.player_performance import data as d3
from ..models.player_performance import model as m3
from ..models.pitch_outcome import model as m5


LOGGER = logging.getLogger(__name__)

MODEL_HASHES = {
    "m1": "68c1ddeca8c54fed6359ec771f4026ee9802c73b49623c2d0076879da8f9da4a",
    "m2": "7475253a1a5779186d68e0265ab102aeeb93294d5d9747ecb4a67ef086bc7026",
    "m3_hitter": "e1647d31e503e5b43e8b77f5538db6728ddcbc30c147dcb325cd243378367760",
    "m3_pitcher": "b482bcebd8634e893661b985f80a72da6a965db9eef1282b8994311d85433c71",
    "m5": "cdf8813d4bc1ad4dafb758687f6fe34e1b4ec15e92afc9f8cbfc91194d91b90e",
}

def run_forecast(name: str, model: object, inputs: Mapping[str, object]) -> Row:
    """평가 기준 모델을 섞지 않고 기존 운영 추론만 호출한다."""
    if name == "m1":
        return cast(Row, m1.predict(cast(m1.Model, model), inputs))

    if name == "m2":
        probabilities = p2.predict_probabilities(cast(p2.OperationalModel, model), inputs)
        return {"probabilities": dict(zip(m2.CLASSES, probabilities, strict=True))}

    if name == "m5":
        return m5.predict(cast(m5.Runtime, model), inputs)

    raise ValueError("경기 예측에 지원하지 않는 모델입니다.")


def player_rate(numerator: object, denominator: object, scale: int = 1) -> float | None:
    """분자 또는 분모가 미관측이거나 분모가 0이면 계산하지 않는다."""
    if not isinstance(numerator, (float, int)) or not isinstance(denominator, (float, int)):
        return None

    return scale * numerator / denominator if denominator > 0 else None


def pitching_rates(counts: Mapping[str, object]) -> Row:
    """아웃 수를 실제 분모로 사용하며 미관측·0이닝은 공란으로 처리한다."""
    outs = counts.get("outs")

    hits = counts.get("hits")
    walks = counts.get("walks")
    strikeouts = counts.get("strikeouts")
    hits_and_walks = (
        hits + walks if isinstance(hits, (float, int)) and isinstance(walks, (float, int))
        else None
    )
    return {
        "whip": player_rate(hits_and_walks, outs, 3),
        "k9": player_rate(strikeouts, outs, 27),
        "bb9": player_rate(walks, outs, 27),
        "hr9": player_rate(counts.get("home_runs"), outs, 27),
        "kbb": player_rate(strikeouts, walks, 1),
    }


def _available(name: str, forecast: Row | None, actual: Row | None = None) -> Row:
    return {
        "model": name,
        "status": "available" if forecast is not None else "unsupported",
        "prediction": forecast,
        "actual": actual,
    }


class PredictionService:
    """재생에 필요한 저장 모델을 검증하고 확정 계약에서만 추론한다."""

    def __init__(self, replay: ReplayService, models: Mapping[str, object]) -> None:
        self.replay = replay
        self.models = models

    @classmethod
    def load(cls, replay: ReplayService, models_dir: Path) -> "PredictionService":
        """기존 리플레이는 선택 자산이 없어도 사용할 수 있게 유지한다."""
        models = {}
        for spec in ASSETS:
            if spec.name not in MODEL_HASHES:
                continue

            path = models_dir / spec.family / spec.run_id / "model.json"
            if not path.is_file():
                continue

            try:
                verify_hash(path, MODEL_HASHES[spec.name])
                models[spec.name] = spec.loader(path)
            except (OSError, ValueError, KeyError, TypeError):
                LOGGER.warning("선택 예측기의 승인 자산 검증 실패: %s", spec.name)

        return cls(replay, models)

    def catalog(self) -> list[Row]:
        """운영 예측기 식별자와 서버의 실제 로드 여부를 공개한다."""
        return [
            {
                "name": spec.name,
                "run_id": spec.run_id,
                "loaded": spec.name == "m4" or spec.name in self.models,
            }
            for spec in ASSETS
        ]

    def _rows(
        self,
        name: str,
        where: str,
        args: tuple[object, ...],
        order: str = "x.sample_id",
    ) -> list[sqlite3.Row]:
        """내부의 고정 필터와 모델 계약 열만 사용해 사전 입력을 조회한다."""
        columns = ", ".join(f'i."{column}"' for column in model_columns(name))
        metadata = (
            "x.role, x.last_observed_date"
            if name.startswith("m3_")
            else "x.game_id"
        )

        with closing(open_readonly(self.replay.model_path)) as db:
            return db.execute(
                f"""
                SELECT x.sample_id, x.sample_date, {metadata}, {columns}
                FROM {name}_index x
                JOIN {name}_inputs i USING (sample_id)
                WHERE {where}
                ORDER BY {order}
                """,
                args,
            ).fetchall()

    def _prediction(self, name: str, row: sqlite3.Row) -> Row:
        inputs = {column: row[column] for column in model_columns(name)}

        return run_forecast(name, self.models[name], inputs)

    def game(self, game_id: str, replay: Row) -> Row:
        """경기 전 득점 입력과 재생 종료가 확인된 실제 점수를 연결한다."""
        if "m1" not in self.models:
            return _available("m1", None)

        rows = self._rows(
            "m1",
            "x.game_id = ? AND x.status = 'eligible' AND i.competition = 'regular'",
            (game_id,),
        )
        if not rows:
            return _available("m1", None)

        forecast = self._prediction("m1", rows[0])
        ending = cast(Row | None, replay["ending"])
        actual = None
        if ending and ending["confirmed"]:
            evidence = cast(Row, ending["evidence"])
            home = cast(int, evidence["official_home_score"])
            away = cast(int, evidence["official_away_score"])
            actual = {"home": home, "away": away, "result": m1.score_outcome(home, away)}

        return _available("m1", forecast, actual)

    def plate(self, game_id: str, current: Row | None) -> Row:
        """공개된 현재 타석의 사전 확률과 실제 타석 결과를 비교한다."""
        if "m2" not in self.models or not current:
            return _available("m2", None)

        rows = self._rows(
            "m2",
            "x.game_id = ? AND x.pa_number = ? AND x.status = 'eligible' AND i.competition = 'regular'",
            (game_id, current["pa_number"]),
        )
        if not rows:
            return _available("m2", None)

        forecast = self._prediction("m2", rows[0])
        event = current["event"]
        probabilities = cast(dict[str, float], forecast["probabilities"])
        actual = (
            {"event": event, "probability": probabilities[cast(str, event)]}
            if event in probabilities else None
        )
        return _available("m2", forecast, actual)

    def game_state(self, current: Row | None) -> Row | None:
        """표준 상태와 대조한 현재 타석에서만 중요도를 추가로 계산한다."""
        if not current:
            return None

        result = cast(Row, current["m4"])
        inputs = cast(Row | None, result["input"])
        return m4.predict(self.replay.asset, inputs) if inputs else None

    def pitches(self, game_id: str, current: Row | None) -> list[Row]:
        """공개된 한 타석의 순서 검증을 통과한 투구만 비교한다."""
        if "m5" not in self.models or not current or not current["eligible"]:
            return []

        rows = self._rows(
            "m5",
            "x.game_id = ? AND x.pa_number = ? AND x.status = 'eligible' AND i.competition = 'regular'",
            (game_id, current["pa_number"]),
            "x.pitch_number",
        )

        if not rows:
            return []

        # 현재 타석의 추론을 먼저 완료하고 비교용 정답은 별도로 읽는다.
        forecasts = {row["sample_id"]: self._prediction("m5", row) for row in rows}
        with closing(open_readonly(self.replay.model_path)) as db:
            actual_rows = db.execute(
                """
                SELECT x.sample_id, t.target_pitch_type, t.target_pitch_result
                FROM m5_index x JOIN m5_targets t USING (sample_id)
                WHERE x.game_id = ? AND x.pa_number = ?
                """,
                (game_id, current["pa_number"]),
            )
            actual = {
                row["sample_id"]: {
                    "pitch_type": row["target_pitch_type"],
                    "pitch_result": row["target_pitch_result"],
                }
                for row in actual_rows
            }

        return [
            {
                "pitch_number": row["pitch_number"],
                **_available("m5", forecasts[row["sample_id"]], actual.get(row["sample_id"])),
            }
            for row in rows
        ]

    def player_model(self, player_id: str, role: str, team: int) -> str:
        if (
            role not in ("hitter", "pitcher") or not 1 <= len(player_id) <= 64
            or team not in TEAM_NAMES
        ):
            raise ReplayError("선수 식별자, 유형, 구단을 확인하세요.")

        return f"m3_{role}"

    def player_anchors(self, player_id: str, role: str, team: int) -> Row:
        """선택 선수의 실제 예측 가능한 월요일과 기간별 비교 지원을 반환한다."""
        name = self.player_model(player_id, role, team)
        if name not in self.models:
            return {"anchors": [], "recommended": None, "reason": "model_unavailable"}

        with closing(open_readonly(self.replay.model_path)) as db:
            rows = db.execute(f"""
                SELECT x.sample_date AS anchor, COUNT(CASE WHEN t.usable = 1 THEN 1 END) AS confirmed,
                       COUNT(CASE WHEN t.observed_games > 0 THEN 1 END) AS observed,
                       COUNT(CASE WHEN t.usable = 0 AND t.observed_games > 0 THEN 1 END) AS partial
                FROM {name}_index x JOIN {name}_inputs i USING (sample_id)
                LEFT JOIN {name}_targets t USING (sample_id)
                WHERE x.player_id = ? AND i.known_team_id = ?
                  AND x.status = 'candidate' AND x.split = 'test'
                  AND x.sample_date >= ? AND x.sample_date < ?
                GROUP BY x.sample_id, x.sample_date ORDER BY x.sample_date DESC
                """, (player_id, team, d3.TEST_START.isoformat(), d3.OBSERVATION_END.isoformat()))
            anchors = [dict(row) for row in rows]

        recommended = max(anchors, key=lambda row: (row["confirmed"], row["observed"], row["anchor"]), default=None)
        return {
            "anchors": anchors, "recommended": recommended["anchor"] if recommended else None,
            "reason": None if anchors else "input_unavailable",
        }

    def player(self, player_id: str, role: str, anchor: str, team: int) -> Row:
        """지정한 2026년 월요일의 타자 또는 투수 기록을 승인 창과 비교한다."""
        try:
            calendar_day = date.fromisoformat(anchor)
        except ValueError as error:
            raise ReplayError("기준일은 YYYY-MM-DD 형식이어야 합니다.") from error

        if (
            calendar_day.isoformat() != anchor
            or calendar_day.weekday() != 0
            or not d3.TEST_START <= calendar_day < d3.OBSERVATION_END
        ):
            raise ReplayError("2026년 관측 범위의 월요일을 선택하세요.")

        name = self.player_model(player_id, role, team)
        if name not in self.models:
            return _available(name, None)

        rows = self._rows(
            name,
            """x.player_id = ? AND x.sample_date = ? AND i.known_team_id = ?
               AND x.status = 'candidate' AND x.split = 'test'""",
            (player_id, anchor, team),
        )
        if not rows:
            return _available(name, None)

        row = rows[0]
        fitted, intervals, _ = cast(
            tuple[m3.Fitted, Mapping[str, object], object], self.models[name]
        )
        player = d3.parse_input({
            **{column: row[column] for column in model_columns(name)},
            "sample_id": row["sample_id"],
            "role": row["role"],
            "sample_date": row["sample_date"],
            "last_observed_date": row["last_observed_date"],
            "season_active": True,
        })
        forecast = m3.format_prediction(fitted, player, intervals)

        periods = cast(dict[str, Row], forecast["periods"])
        for period in periods.values():
            derived = cast(Row, period["derived"])
            for metric in ("hit_rate", "strikeout_rate"):
                rate = cast(Row, derived[metric])
                derived[metric] = rate["value"]

            if role == "pitcher":
                derived.update(pitching_rates(cast(Row, period["counts"])))

        with closing(open_readonly(self.replay.model_path)) as db:
            raw = db.execute(
                f"SELECT * FROM {name}_targets WHERE sample_id = ?",
                (player.sample_id,),
            )
            targets = {target["horizon"]: dict(target) for target in raw}

        if set(targets) != set(d3.HORIZONS):
            return _available(name, forecast)

        verified = tuple(parse_final_target(targets[horizon], player) for horizon in d3.HORIZONS)
        d3.verify_target_relationships(verified)

        with closing(open_readonly(self.replay.standard_path)) as db:
            end_row = db.execute(
                """
                SELECT MAX(date) FROM eligible_games
                WHERE season = 2026 AND competition = 'regular'
                GROUP BY season HAVING MIN(COALESCE(season_complete, 0)) = 1
                """
            ).fetchone()
        end = date.fromisoformat(end_row[0]) + timedelta(days=1) if end_row else None

        if verified[-1].window_end != end:
            raise ValueError("선수 잔여 시즌 종료 근거가 일치하지 않습니다.")

        actual = {}
        for target in verified:
            raw = targets[target.horizon]
            scope = (
                "confirmed" if target.usable
                else "partial_observed" if raw["observed_games"] is not None and raw["observed_games"] > 0
                else "unavailable"
            )
            prefix = "target" if target.usable else "observed"
            counts = {
                metric: raw[f"{prefix}_{metric}"] for metric in d3.metrics(role)
            } if scope != "unavailable" else None
            derived = None
            if counts is not None:
                derived = {
                    "hit_rate": player_rate(counts["hits"], counts["ab"]),
                    "strikeout_rate": player_rate(counts["strikeouts"], counts[d3.exposure(role)]),
                }
                if role == "pitcher":
                    derived.update({"innings": player_rate(counts["outs"], 3), **pitching_rates(counts)})

            actual[target.horizon] = {
                "status": target.status,
                "scope": scope,
                "window_end": raw["window_end"],
                "observed_through_exclusive": raw["observed_through_exclusive"],
                "counts": counts,
                "derived": derived,
            }

        return _available(name, forecast, actual)
