"""경기 기록 조회, 재생 경계 검증 및 저장 M4 추론을 담당한다."""

from collections import defaultdict
from contextlib import closing
from dataclasses import asdict
from hashlib import file_digest
from pathlib import Path
import sqlite3

from . import SCHEMA_VERSION
from ..models.game_state_value import model as m4
from ..models.game_state_value import value
from ..models.game_state_value.data import expected_split
from ..models.game_state_value.__main__ import load_payload
from ..settings import Settings


STANDARD_RUN = "e020dafedc8b4fd9ac6696d0e4e4a92e"
STANDARD_VERIFICATION = "37b56c39caf5435e8fb2a17f993ec4df"
MODEL_DATA_RUN = "259b38decaac4ed68dd5a596cfbe4849"
M4_RUN = "52df3aae7b45406790165d4c871614b7"

ASSET_HASHES = {
    "standard": (
        "15632b3b796ce255f4bc5038e6f680b214"
        "385beb47b9e21ebd1bb790b7962aee"
    ),
    "model_data": (
        "c8383a9d3e8930830a137d1b6791cbb26"
        "e2316dbbbdf4f0f436ceda9a43890d0"
    ),
    "m4": (
        "ac256bfacb9dbaa56e7fc3476fbb6541"
        "cd2b707b61e4c226e882ec4952f36a36"
    ),
}

TEAM_NAMES = {
    2001: "KIA",
    2002: "KT",
    2003: "LG",
    2004: "NC",
    2005: "SSG",
    2006: "두산",
    2007: "롯데",
    2008: "삼성",
    2009: "키움",
    2010: "한화",
}

SEASONS = tuple(sorted(m4.SEASON_INNING_LIMITS))
PHASES = ("pre", "post")
MAJOR_PA_LIMIT = 10

HALF_END_EVIDENCE = {
    "three_outs",
    "home_leads_partial_bottom_candidate",
}

Row = dict[str, object]


class ReplayError(ValueError):
    """사용자의 잘못된 경기 또는 재생 경계 요청."""

    def __init__(
        self,
        message: str,
        status: int = 400,
    ) -> None:
        super().__init__(message)
        self.status = status


def open_readonly(path: Path) -> sqlite3.Connection:
    """SQLite 파일을 쓰기 불가능한 연결로 연다."""
    db = sqlite3.connect(
        path.resolve().as_uri() + "?mode=ro",
        uri=True,
    )
    db.row_factory = sqlite3.Row

    try:
        db.execute("PRAGMA query_only = ON")
    except sqlite3.Error:
        db.close()
        raise

    return db


def verify_hash(path: Path, expected: str) -> None:
    """승인된 자산과 파일 바이트 지문이 같은지 확인한다."""
    with path.open("rb") as stream:
        actual = file_digest(stream, "sha256").hexdigest()

    if actual != expected:
        raise ValueError(
            f"승인 자산 SHA-256 불일치: {path.name}"
        )


def team_name(team_id: int) -> str:
    """지원 팀의 표시 이름을 반환한다."""
    return TEAM_NAMES.get(team_id, f"팀 {team_id}")


def game_metadata(game: Row) -> Row:
    """재생 시작 시 공개할 경기 식별 정보만 구성한다."""
    return {
        "game_id": game["game_id"],
        "season": game["season"],
        "date": game["date"],
        "game_number": game["game_number"],
        "home_team_id": game["home_team_id"],
        "away_team_id": game["away_team_id"],
        "home_team": team_name(game["home_team_id"]),
        "away_team": team_name(game["away_team_id"]),
    }


def boundary_id(game_id: str, number: int) -> str:
    """경기와 재생 위치가 함께 들어 있는 식별자를 만든다."""
    return f"{game_id}:{number}"


def resolve_boundary(
    game_id: str,
    boundary: str,
    rows: list[Row],
    move: str,
    inning: int | None = None,
) -> int:
    """현재 경계를 확인하고 명시적으로 요청한 위치를 반환한다."""
    prefix, separator, suffix = boundary.rpartition(":")

    if (
        not separator
        or prefix != game_id
        or not suffix.isascii()
        or not suffix.isdecimal()
        or len(suffix) > 9
    ):
        raise ReplayError("경기 또는 재생 경계가 올바르지 않습니다.")

    current = int(suffix)

    if boundary != boundary_id(game_id, current):
        raise ReplayError("재생 경계 식별자 형식 오류")

    numbers = [0, *(row["pa_number"] for row in rows)]

    if current not in numbers:
        raise ReplayError("해당 경기의 재생 경계가 없습니다.", 404)

    if move == "stay":
        return current

    if move == "full":
        return numbers[-1]

    if move in ("next", "previous"):
        index = numbers.index(current)
        offset = 1 if move == "next" else -1
        target = index + offset

        if not 0 <= target < len(numbers):
            raise ReplayError("더 이동할 재생 위치가 없습니다.", 409)

        return numbers[target]

    first_by_inning = {}

    for row in rows:
        first_by_inning.setdefault(
            row["inning"],
            row["pa_number"],
        )

    if move == "inning":
        if inning not in first_by_inning:
            raise ReplayError("해당 이닝의 기록이 없습니다.", 404)

        return first_by_inning[inning]

    if move not in ("next_inning", "previous_inning"):
        raise ReplayError("지원하지 않는 이동 요청입니다.")

    current_inning = next(
        (
            row["inning"]
            for row in rows
            if row["pa_number"] == current
        ),
        0,
    )

    if move == "next_inning":
        candidates = [
            number for number in first_by_inning
            if number > current_inning
        ]

        if candidates:
            return first_by_inning[min(candidates)]

    else:
        candidates = [
            number for number in first_by_inning
            if number < current_inning
        ]

        if candidates:
            return first_by_inning[max(candidates)]

        if current > 0:
            return 0

    raise ReplayError("더 이동할 이닝이 없습니다.", 409)


def observed_state(row: Row, phase: str) -> Row | None:
    """표준 검증을 통과한 타석 경계만 표시용 상태로 변환한다."""
    if not row["eligible"]:
        return None

    return {
        "home_score": row[f"{phase}_home_score"],
        "away_score": row[f"{phase}_away_score"],
        "outs": row[f"{phase}_outs"],
        "bases": [
            row[f"{phase}_on_1b"],
            row[f"{phase}_on_2b"],
            row[f"{phase}_on_3b"],
        ],
    }


def final_evidence(
    game: Row,
    row: Row,
    last_pa: int,
) -> Row | None:
    """실제 마지막 타석에 대해서만 공식 종료 근거를 구성한다."""
    if (
        row["pa_number"] != last_pa
        or not row["eligible"]
        or game["status"] != "Final"
        or game["result_valid"] != 1
        or game["final_score_match"] != 1
        or game["order_valid"] != 1
        or game["boundary_valid"] != 1
        or game["check_source_sha"] != row["source_sha"]
        or row["post_home_score"] != game["home_score"]
        or row["post_away_score"] != game["away_score"]
    ):
        return None

    home = row["post_home_score"]
    away = row["post_away_score"]

    if not isinstance(home, int) or not isinstance(away, int):
        return None

    winner = (
        "home" if home > away
        else "away" if away > home
        else "tie"
    )

    if winner != game["winner"]:
        return None

    terminal = game["terminal_state"]

    valid_terminal = (
        terminal == "final_tie"
        and winner == "tie"
    ) or (
        terminal == "half_ended_three_outs"
        and row["post_outs"] == 3
        and winner != "tie"
    ) or (
        terminal == "home_leads_partial_bottom_candidate"
        and row["half"] == "bot"
        and isinstance(row["post_outs"], int)
        and 0 <= row["post_outs"] < 3
        and winner == "home"
    )

    if not valid_terminal:
        return None

    return {
        "game_id": game["game_id"],
        "pa_number": last_pa,
        "last_pa": last_pa,
        "source_sha": row["source_sha"],
        "end_source_row": row["end_source_row"],
        "official_status": "Final",
        "official_home_score": home,
        "official_away_score": away,
        "winner": winner,
        "result_valid": game["result_valid"],
        "final_score_match": game["final_score_match"],
        "order_valid": game["order_valid"],
        "boundary_valid": game["boundary_valid"],
        "terminal_state": terminal,
    }


def model_state(
    game: Row,
    pa: Row,
    sample: Row,
    phase: str,
) -> m4.State:
    """M4 입력을 표준 상태, 식별자 및 출처와 독립 대조한다."""
    number = pa["pa_number"]
    pair_id = f"{game['game_id']}:{number}"
    sample_id = f"{pair_id}:{phase}"

    m4.require(
        sample["status"] == "eligible"
        and sample["sample_id"] == sample_id
        and sample["input_id"] == sample_id
        and sample["pair_id"] == pair_id
        and sample["game_id"] == game["game_id"]
        and sample["pa_number"] == number
        and sample["phase"] == phase
        and sample["sample_date"] == game["date"]
        and sample["split"] == expected_split(game["date"])
        and sample["source_sha"] == pa["source_sha"]
        and sample["start_source_row"] == pa["start_source_row"]
        and sample["end_source_row"] == pa["end_source_row"]
        and bool(pa["eligible"]),
        "M4 표본 식별자, 분할 또는 출처 불일치",
    )

    state = m4.parse_state({
        name: sample[f"input_{name}"]
        for name in m4.INPUT_COLUMNS
    })

    expected_team = (
        game["home_team_id"]
        if pa["half"] == "bot"
        else game["away_team_id"]
    )

    m4.require(
        state.season == game["season"]
        and state.competition == game["competition"]
        and state.home_team_id == game["home_team_id"]
        and state.away_team_id == game["away_team_id"]
        and state.perspective_team_id == expected_team
        and state.inning == pa["inning"]
        and state.half == pa["half"]
        and state.phase == phase
        and state.home_score == pa[f"{phase}_home_score"]
        and state.away_score == pa[f"{phase}_away_score"]
        and state.outs == pa[f"{phase}_outs"]
        and state.on_first == int(
            pa[f"{phase}_on_1b"] is not None
        )
        and state.on_second == int(
            pa[f"{phase}_on_2b"] is not None
        )
        and state.on_third == int(
            pa[f"{phase}_on_3b"] is not None
        ),
        "M4 입력과 표준 관측 상태 불일치",
    )

    return state


def unsupported(reason: str) -> Row:
    """미지원 상태의 공통 응답 계약."""
    return {
        "supported": False,
        "reason": reason,
        "input": None,
        "prediction": None,
    }


def predict_pa(
    asset: value.ValueModel,
    game: Row,
    pa: Row,
    samples: list[Row],
    evidence: Row | None,
) -> Row:
    """같은 공격팀의 두 경계를 기존 M4로 실제 평가한다."""
    if not pa["eligible"]:
        return unsupported("standard_state_unavailable")

    if not samples:
        return unsupported("m4_sample_missing")

    if (
        len(samples) != 2
        or {item["phase"] for item in samples} != set(PHASES)
    ):
        return unsupported("m4_pair_invalid")

    if any(item["status"] != "eligible" for item in samples):
        return unsupported("m4_state_excluded")

    by_phase = {
        item["phase"]: item
        for item in samples
    }

    try:
        m4.require(
            by_phase["pre"]["split"] == by_phase["post"]["split"],
            "M4 전후 분할 불일치",
        )

        terminal = by_phase["pre"]["terminal_evidence"]

        m4.require(
            terminal in HALF_END_EVIDENCE
            and terminal == by_phase["post"]["terminal_evidence"],
            "M4 전후 반이닝 종료 지원 근거 불일치",
        )

        pre = model_state(game, pa, by_phase["pre"], "pre")
        post = model_state(game, pa, by_phase["post"], "post")

        m4.validate_pair(pre, post)

        final = m4.parse_final(evidence)

        # 표본의 종료 지원 근거는 같은 반이닝에 반복 저장된다.
        # 개별 타석을 종료로 처리하려면 실제 post 상태와
        # 별도로 확인한 공식 종료 근거가 필요하다.
        if post.outs == 3:
            m4.require(
                terminal == "three_outs",
                "3아웃 상태의 종료 지원 근거 불일치",
            )

        elif final is not None:
            m4.require(
                terminal == "home_leads_partial_bottom_candidate"
                and final.terminal_state == terminal,
                "부분 반이닝 종료 지원 근거 불일치",
            )

        # LI는 화면 요구 범위가 아니므로 생략한다.
        # 기존 M4의 WP 및 RE 계산 함수는 그대로 사용한다.
        prediction = value.plate_value(
            asset,
            pre,
            post,
            final,
            with_importance=False,
        )

        model_input = {
            "pre": value.boundary_input(
                game["game_id"],
                pa["pa_number"],
                pre,
            ),
            "post": value.boundary_input(
                game["game_id"],
                pa["pa_number"],
                post,
            ),
            "final": asdict(final) if final else None,
        }

    except ValueError as exc:
        raise ValueError(
            "승인된 M4 입력 계약 또는 종료 근거 불일치"
        ) from exc

    return {
        "supported": True,
        "reason": None,
        "input": model_input,
        "prediction": {
            "game_id": game["game_id"],
            "pa_number": pa["pa_number"],
            **prediction,
        },
    }


def summarize_innings(
    events: list[Row],
    ending: Row | None,
    last_in_half: dict[tuple[int, str], int] | None = None,
) -> list[Row]:
    """확인된 반이닝 경계와 누적 점수로 이닝 분석을 구성한다.

    Args:
        events: 현재 재생 경계까지 공개된 타석.
        ending: 현재 경계에서 확인한 실제 경기 종료 정보.
        last_in_half: 서버 내부에서 확인한 반이닝별 마지막 기록.

    Returns:
        이닝별 득점, 상태, 홈팀 WP 및 직전 이닝 대비 변화폭.
    """
    grouped = defaultdict(list)

    for event in events:
        grouped[(event["inning"], event["half"])].append(event)

    max_inning = max(
        (event["inning"] for event in events),
        default=0,
    )

    result = []
    previous_home_wp = None
    previous_totals = {
        "top": 0,
        "bot": 0,
    }

    for inning in range(1, max_inning + 1):
        summary = {
            "inning": inning,
            "away_runs": None,
            "home_runs": None,
            "away_start_expected_runs": None,
            "home_start_expected_runs": None,
            "away_status": "unavailable",
            "home_status": "unavailable",
            "home_win_probability": None,
            "home_win_change_pp": None,
            "home_wp_boundary": None,
            "home_wp_reason": "home_half_end_unavailable",
        }

        for half, side in (("top", "away"), ("bot", "home")):
            rows = grouped.get((inning, half), [])

            if not rows:
                omitted = (
                    half == "bot"
                    and ending is not None
                    and ending["inning"] == inning
                    and ending["bottom_omitted"]
                )

                summary[f"{side}_status"] = (
                    "omitted" if omitted else
                    "pending" if inning == max_inning
                    and ending is None else "unavailable"
                )

                previous_totals[half] = None

                if omitted:
                    summary["home_wp_reason"] = "home_half_omitted"

                continue

            first = rows[0]
            last = rows[-1]
            pre = first["pre"]
            post = last["post"]

            # 누락된 앞 타석을 건너뛴 상태를
            # 정상 반이닝의 시작으로 인정하지 않는다.
            opening_half = inning == 1 and half == "top"
            previous_post = None
            if opening_half:
                adjacent = first["pa_number"] == 1
            else:
                previous_key = (
                    (inning, "top")
                    if half == "bot"
                    else (inning - 1, "bot")
                )

                previous_rows = grouped.get(previous_key, [])

                adjacent = bool(
                    previous_rows
                    and previous_rows[-1]["pa_number"] + 1
                    == first["pa_number"]
                )

                if adjacent:
                    previous_post = previous_rows[-1]["post"]

                    if previous_post is not None:
                        adjacent = previous_post["outs"] == 3

            # 공개된 시작 타석의 M4 사전 상태만 사용한다.
            # 실제 득점이 확정되기 전에도 시작 시 기대득점은 표시할 수 있다.
            opening_prediction = first["m4"].get("prediction")
            if (
                adjacent
                and (opening_half or previous_post is not None)
                and pre is not None
                and pre["outs"] == 0
                and opening_prediction is not None
                and opening_prediction.get("perspective_team_id") == first.get("attacking_team_id")
            ):
                summary[f"{side}_start_expected_runs"] = opening_prediction["pre"].get(
                    "remaining_expected_runs"
                )

            consecutive = all(
                right["pa_number"] == left["pa_number"] + 1
                for left, right in zip(rows, rows[1:])
            )

            quality = (
                adjacent
                and consecutive
                and pre is not None
                and pre["outs"] == 0
                and all(
                    item["pre"] is not None
                    and item["post"] is not None
                    for item in rows
                )
            )

            if quality:
                # 타석 사이에는 주루 등의 별도 사건이 존재할 수 있다.
                # 따라서 공격팀 점수와 아웃은 감소하지 않아야 하고,
                # 같은 반이닝 수비팀 점수는 유지되어야 한다.
                other = "home" if side == "away" else "away"

                quality = all(
                    left["post"][f"{side}_score"]
                    <= right["pre"][f"{side}_score"]
                    and left["post"][f"{other}_score"]
                    == right["pre"][f"{other}_score"]
                    and left["post"]["outs"]
                    <= right["pre"]["outs"]
                    and left["post"]["outs"] < 3
                    for left, right in zip(rows, rows[1:])
                )

            confirmed_final = (
                ending is not None
                and ending["confirmed"]
                and ending["pa_number"] == last["pa_number"]
            )

            # 3아웃처럼 보이는 중간 기록을 실제 반이닝
            # 마지막 타석으로 잘못 해석하지 않도록 한다.
            at_half_end = (
                last_in_half is None
                or last_in_half.get((inning, half))
                == last["pa_number"]
            )

            completed = (
                at_half_end
                and post is not None
                and (
                    post["outs"] == 3
                    or confirmed_final
                )
            )

            baseline = previous_totals[half]

            if not quality or not completed:
                summary[f"{side}_status"] = (
                    "pending"
                    if quality
                    and inning == max_inning
                    and ending is None
                    and last is events[-1]
                    else "unavailable"
                )

                previous_totals[half] = None
                continue

            total = post[f"{side}_score"]

            # 이전 공격 종료 점수와 이번 공격 시작 점수가
            # 일치해야 해당 이닝의 득점을 계산할 수 있다.
            if (
                isinstance(total, int)
                and isinstance(baseline, int)
                and total >= baseline
                and pre[f"{side}_score"] == baseline
            ):
                summary[f"{side}_runs"] = total - baseline
                summary[f"{side}_status"] = "complete"
            else:
                summary[f"{side}_status"] = "unavailable"

            # 이번 득점을 확정할 수 없더라도 유효 종료 점수는
            # 이후 이닝의 새로운 누적 점수 근거가 될 수 있다.
            previous_totals[half] = total

            if half != "bot":
                continue

            prediction = last["m4"]["prediction"]

            if prediction is None:
                summary["home_wp_reason"] = last["m4"]["reason"]
                continue

            if (
                prediction["perspective_team_id"]
                != last["attacking_team_id"]
                or not prediction["post"]["half_ended"]
            ):
                summary["home_wp_reason"] = "home_half_end_invalid"
                continue

            probability = prediction["post"]["win_probability"]

            summary["home_win_probability"] = probability
            summary["home_wp_boundary"] = last["boundary"]
            summary["home_wp_reason"] = None

            if previous_home_wp is not None:
                summary["home_win_change_pp"] = (
                    probability - previous_home_wp
                ) * 100

        previous_home_wp = summary["home_win_probability"]
        result.append(summary)

    return result


class ReplayService:
    """읽기 전용 DB 및 단일 저장 M4를 사용하는 서비스."""

    def __init__(
        self,
        standard_path: Path,
        model_path: Path,
        asset: value.ValueModel,
    ) -> None:
        self.standard_path = standard_path
        self.model_path = model_path
        self.asset = asset

    @classmethod
    def load(cls, settings: Settings) -> "ReplayService":
        """승인된 경로와 지문을 확인해 서비스 인스턴스를 만든다."""
        standard_path = (
            settings.processed_dir
            / "standard"
            / STANDARD_RUN
            / f"verified-{STANDARD_VERIFICATION}.sqlite3"
        )

        model_path = (
            settings.processed_dir
            / "model_data"
            / MODEL_DATA_RUN
            / "model_data.sqlite3"
        )

        asset_path = (
            settings.models_dir
            / "m4"
            / M4_RUN
            / "model.json"
        )

        verify_hash(standard_path, ASSET_HASHES["standard"])
        verify_hash(model_path, ASSET_HASHES["model_data"])
        verify_hash(asset_path, ASSET_HASHES["m4"])

        payload = load_payload(asset_path)

        if payload["training_run_id"] != M4_RUN:
            raise ValueError("승인 M4 실행 ID 불일치")

        service = cls(
            standard_path,
            model_path,
            payload["model"],
        )

        # 서버 시작 전 필수 조회 계약을 확인한다.
        with closing(open_readonly(standard_path)) as db:
            for table in (
                "games",
                "plate_appearances",
                "eligible_states",
                "game_checks",
                "player_observations",
                "starter_candidates",
            ):
                db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()

        with closing(open_readonly(model_path)) as db:
            for table in ("m4_index", "m4_inputs"):
                db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()

        return service

    def health(self) -> Row:
        """로드된 모델과 자료의 식별 정보를 제공한다."""
        return {
            "status": "ok",
            "schema": SCHEMA_VERSION,
            "standard_run": STANDARD_RUN,
            "standard_verification": STANDARD_VERIFICATION,
            "model_data_run": MODEL_DATA_RUN,
            "m4_run": M4_RUN,
            "predictor": self.asset["predictor"]["name"],
        }

    def seasons(self) -> list[int]:
        """타석 자료가 있는 지원 정규시즌을 제공한다."""
        return [
            season
            for season in SEASONS
            if self.games(season)
        ]

    def games(self, season: int) -> list[Row]:
        """경기 목록에서 최종 득점과 종료 정보를 제외한다."""
        if season not in SEASONS:
            raise ReplayError("지원하지 않는 시즌입니다.", 404)

        with closing(open_readonly(self.standard_path)) as db:
            rows = db.execute(
                """
                SELECT g.game_id, g.season, g.date,
                       g.game_number, g.home_team_id,
                       g.away_team_id
                FROM games g
                WHERE g.season = ?
                  AND g.competition = 'regular'
                  AND EXISTS (
                      SELECT 1 FROM plate_appearances p
                      WHERE p.game_id = g.game_id
                  )
                ORDER BY g.date, g.game_id
                """,
                (season,),
            )

            return [
                game_metadata(dict(row))
                for row in rows
            ]

    def _model_samples(
        self,
        game_id: str,
        boundary: int,
    ) -> dict[int, list[Row]]:
        """정답 테이블을 열지 않고 요청 경계까지 입력을 조회한다."""
        columns = ", ".join(
            f"x.{name} AS input_{name}"
            for name in m4.INPUT_COLUMNS
        )

        grouped = defaultdict(list)

        with closing(open_readonly(self.model_path)) as db:
            rows = db.execute(
                f"""
                SELECT i.*, x.sample_id AS input_id, {columns}
                FROM m4_index i
                LEFT JOIN m4_inputs x USING (sample_id)
                WHERE i.game_id = ?
                  AND i.pa_number <= ?
                ORDER BY i.pa_number, i.phase
                """,
                (game_id, boundary),
            )

            for row in rows:
                grouped[row["pa_number"]].append(dict(row))

        return dict(grouped)

    def replay(
        self,
        game_id: str,
        boundary: str,
        move: str = "stay",
        inning: int | None = None,
    ) -> Row:
        """요청한 타석 경계까지의 기록 및 분석 결과를 반환한다."""
        with closing(open_readonly(self.standard_path)) as db:
            record = db.execute(
                """
                SELECT g.*,
                       c.source_sha AS check_source_sha,
                       c.final_score_match,
                       c.order_valid,
                       c.boundary_valid,
                       c.terminal_state
                FROM games g
                LEFT JOIN game_checks c USING (game_id)
                WHERE g.game_id = ?
                  AND g.competition = 'regular'
                """,
                (game_id,),
            ).fetchone()

            if record is None or record["season"] not in SEASONS:
                raise ReplayError("지원 경기 정보가 없습니다.", 404)

            game = dict(record)

            # 실제 타석 순서와 이동 경계를 결정하기 위한 내부 조회다.
            # 응답에는 요청 위치 이후의 행을 포함하지 않는다.
            all_rows = [
                dict(row)
                for row in db.execute(
                    """
                    SELECT p.*,
                           CASE WHEN e.pa_number IS NULL
                                THEN 0 ELSE 1 END AS eligible
                    FROM plate_appearances p
                    LEFT JOIN eligible_states e
                        USING (game_id, pa_number)
                    WHERE p.game_id = ?
                    ORDER BY p.pa_number
                    """,
                    (game_id,),
                )
            ]

            if not all_rows:
                raise ReplayError("타석 기록이 없습니다.", 404)

            position = resolve_boundary(
                game_id,
                boundary,
                all_rows,
                move,
                inning,
            )

            visible = [
                row for row in all_rows
                if row["pa_number"] <= position
            ]

            # 전체 반이닝의 마지막 기록은 내부 검증에만 사용한다.
            # 아직 공개되지 않은 타석 번호를 응답에 추가하지 않는다.
            last_in_half = {
                (row["inning"], row["half"]): row["pa_number"]
                for row in all_rows
            }

            names = defaultdict(set)

            for row in db.execute(
                """
                SELECT player_id, team_id, name
                FROM player_observations
                WHERE season = ?
                  AND team_id IN (?, ?)
                """,
                (
                    game["season"],
                    game["home_team_id"],
                    game["away_team_id"],
                ),
            ):
                names[
                    (row["player_id"], row["team_id"])
                ].add(row["name"])

            starters = [
                dict(row)
                for row in db.execute(
                    """
                    SELECT side, team_id, player_id, name, method,
                           source_sha, source_row
                    FROM starter_candidates
                    WHERE game_id = ?
                      AND method = 'hf_first_observed'
                    ORDER BY side, source_row
                    """,
                    (game_id,),
                )
            ]

        samples = (
            self._model_samples(game_id, position)
            if position > 0
            else {}
        )

        def player(player_id: str, team_id: int) -> Row:
            """팀·시즌·선수 ID의 고유한 이름만 표시한다."""
            candidates = names.get((player_id, team_id), set())

            return {
                "player_id": player_id,
                "name": (
                    next(iter(candidates))
                    if len(candidates) == 1
                    else None
                ),
                "team_id": team_id,
            }

        events = []
        ending = None
        lineup = {"home": {}, "away": {}}
        observed_starters = {"home": None, "away": None}
        seen_defense = set()
        last_pa = all_rows[-1]["pa_number"]

        for row in visible:
            number = row["pa_number"]
            side = "home" if row["half"] == "bot" else "away"
            defense = "away" if side == "home" else "home"

            attack_team = game[f"{side}_team_id"]
            defense_team = game[f"{defense}_team_id"]

            evidence = final_evidence(game, row, last_pa)

            m4_result = predict_pa(
                self.asset,
                game,
                row,
                samples.get(number, []),
                evidence,
            )

            batter = None
            pitcher = None
            end_batter = None
            end_pitcher = None

            if row["eligible"]:
                batter = player(
                    row["start_batter_id"],
                    attack_team,
                )
                pitcher = player(
                    row["start_pitcher_id"],
                    defense_team,
                )
                end_batter = player(
                    row["end_batter_id"],
                    attack_team,
                )
                end_pitcher = player(
                    row["end_pitcher_id"],
                    defense_team,
                )

                for participant in (batter, end_batter):
                    lineup[side].setdefault(
                        participant["player_id"],
                        participant,
                    )

                if defense not in seen_defense:
                    candidates = [
                        candidate
                        for candidate in starters
                        if candidate["side"] == defense
                        and candidate["team_id"] == defense_team
                        and candidate["player_id"] == pitcher["player_id"]
                        and candidate["source_sha"] == row["source_sha"]
                        and candidate["source_row"] == row["start_source_row"]
                    ]

                    if len(candidates) == 1:
                        observed_starters[defense] = candidates[0]

            seen_defense.add(defense)

            event = {
                "game_id": game_id,
                "pa_number": number,
                "pair_id": f"{game_id}:{number}",
                "boundary": boundary_id(game_id, number),
                "inning": row["inning"],
                "half": row["half"],
                "attacking_team_id": attack_team,
                "attacking_team": team_name(attack_team),
                "eligible": bool(row["eligible"]),
                "event": (
                    row["event"]
                    if row["eligible"] and row["result_valid"]
                    else None
                ),
                "batter": batter,
                "pitcher": pitcher,
                "end_batter": end_batter,
                "end_pitcher": end_pitcher,
                "participant_changed": (
                    bool(row["participant_changed"])
                    if row["eligible"] else None
                ),
                "pre": observed_state(row, "pre"),
                "post": observed_state(row, "post"),
                "source": (
                    {
                        "sha256": row["source_sha"],
                        "start_row": row["start_source_row"],
                        "end_row": row["end_source_row"],
                    }
                    if row["eligible"] else None
                ),
                "m4": m4_result,
            }

            events.append(event)

            if number == last_pa:
                bottom_omitted = bool(
                    evidence is not None
                    and row["half"] == "top"
                    and row["inning"] >= m4.REGULATION_INNINGS
                    and row["post_outs"] == 3
                    and evidence["winner"] == "home"
                )

                walkoff = bool(
                    evidence is not None
                    and row["half"] == "bot"
                    and row["inning"] >= m4.REGULATION_INNINGS
                    and row["pre_home_score"] <= row["pre_away_score"]
                    and row["post_home_score"] > row["post_away_score"]
                )

                if evidence is None:
                    kind = "record_end_unconfirmed"
                elif bottom_omitted:
                    kind = "home_half_omitted"
                elif walkoff:
                    kind = "observed_walkoff_pattern"
                elif evidence["winner"] == "tie":
                    kind = "confirmed_tie"
                elif row["post_outs"] == 3:
                    kind = "confirmed_three_outs"
                else:
                    kind = "confirmed_partial_final"

                ending = {
                    "confirmed": evidence is not None,
                    "kind": kind,
                    "pa_number": number,
                    "inning": row["inning"],
                    "half": row["half"],
                    "extra_innings": (
                        row["inning"] > m4.REGULATION_INNINGS
                    ),
                    "bottom_omitted": bottom_omitted,
                    "evidence": evidence,
                }

        major = []

        for event in events:
            prediction = event["m4"]["prediction"]

            if prediction is None:
                continue

            major.append({
                "boundary": event["boundary"],
                "pa_number": event["pa_number"],
                "inning": event["inning"],
                "half": event["half"],
                "event": event["event"],
                "attacking_team_id": event["attacking_team_id"],
                "attacking_team": event["attacking_team"],
                "pre_win_probability": (
                    prediction["pre"]["win_probability"]
                ),
                "post_win_probability": (
                    prediction["post"]["win_probability"]
                ),
                "wpa_pp": prediction["wpa"] * 100,
            })

        major.sort(
            key=lambda item: (
                -abs(item["wpa_pp"]),
                item["pa_number"],
            ),
        )

        return {
            "schema": SCHEMA_VERSION,
            "game": game_metadata(game),
            "mode": "full" if move == "full" else "replay",
            "boundary": boundary_id(game_id, position),
            "pa_number": position,
            "record_end": ending is not None,
            "ending": ending,
            "model": self.health(),
            "current": events[-1] if events else None,
            "events": events,
            "innings": summarize_innings(
                events,
                ending,
                last_in_half,
            ),
            "major_plays": major[:MAJOR_PA_LIMIT],
            "starters": observed_starters,
            "lineup": {
                "kind": "observed_batters_only",
                "confirmed_starting_lineup": False,
                "home": list(lineup["home"].values()),
                "away": list(lineup["away"].values()),
            },
        }
