"""리플레이 추가 회귀 검사와 명시적 운영 자산 검증."""

import argparse
from collections.abc import Iterator
from contextlib import closing, contextmanager
import json
import math
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import perf_counter
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen
import unittest

from src.models.game_state_value import model as m4
from src.models.game_state_value import value
from src.models.game_state_value.__main__ import load_model
from src.replay.__main__ import ReplayHTTPServer
from src.replay.data import (
    ASSET_HASHES,
    M4_RUN,
    ReplayService,
    Row,
    open_readonly,
    summarize_innings,
    verify_hash,
)
from src.settings import load_settings
from tests.replay.test_replay import (
    GAME_ID,
    create_fixture,
    synthetic_asset,
)


REPRESENTATIVE_GAME = "20250322LTLG0"
FIRST_PA = 1
FIRST_INNING_END = 10
MIDDLE_PA = 40
LAST_PA = 83

REQUEST_TIMEOUT = 60
ABS_TOLERANCE = 1e-12

EXPECTED_FIRST_PRE = 0.5109265910554903
EXPECTED_FIRST_POST = 0.47556473163568924
EXPECTED_FIRST_WPA = -0.03536185941980108

GAME_FIELDS = {
    "game_id",
    "season",
    "date",
    "game_number",
    "home_team_id",
    "away_team_id",
    "home_team",
    "away_team",
}


def require(condition: bool, message: str) -> None:
    """최적화 옵션과 무관하게 검증 실패를 명시적으로 보고한다."""
    if not condition:
        raise AssertionError(message)


def same_number(first: float, second: float) -> bool:
    """동일 모델에서 계산한 수치를 허용 오차 내에서 비교한다."""
    return math.isclose(
        first,
        second,
        rel_tol=0,
        abs_tol=ABS_TOLERANCE,
    )


def display(title: str, payload: object) -> None:
    """실행 증거를 사람이 읽을 수 있는 JSON으로 출력한다."""
    print(f"\n=== {title} ===")

    print(json.dumps(
        payload,
        ensure_ascii=False,
        indent=2,
        allow_nan=False,
    ))


@contextmanager
def running_server(
    service: ReplayService,
) -> Iterator[str]:
    """임시 루프백 포트에서 실제 HTTP 서버를 실행하고 종료한다."""
    with ReplayHTTPServer(
        ("127.0.0.1", 0),
        service,
    ) as server:
        thread = Thread(
            target=server.serve_forever,
            daemon=True,
        )

        thread.start()

        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(timeout=5)

            require(
                not thread.is_alive(),
                "검증 HTTP 서버 종료 실패",
            )


def get_json(
    base: str,
    path: str,
    **params: object,
) -> Row:
    """실제 HTTP 응답과 경과 시간을 확인한다."""
    query = urlencode(params)
    url = base + path + ("?" + query if query else "")

    started = perf_counter()

    with urlopen(
        url,
        timeout=REQUEST_TIMEOUT,
    ) as response:
        require(
            response.status == 200,
            f"정상 응답 실패: {url}",
        )

        require(
            response.headers.get_content_type()
            == "application/json",
            f"JSON 응답 계약 불일치: {url}",
        )

        payload = json.load(response)

        print(
            f"HTTP {response.status} {path} "
            f"{perf_counter() - started:.3f}s"
        )

    require(
        isinstance(payload, dict),
        f"JSON 객체가 아닌 응답: {url}",
    )

    return payload


def request_replay(
    base: str,
    game_id: str,
    number: int,
    move: str = "stay",
    **params: object,
) -> Row:
    """경기와 타석 식별자를 함께 지정해 리플레이를 요청한다."""
    return get_json(
        base,
        "/api/replay",
        game_id=game_id,
        boundary=f"{game_id}:{number}",
        move=move,
        **params,
    )


def verify_http_error(
    base: str,
    path: str,
    expected: int,
    **params: object,
) -> None:
    """사용자 입력 오류가 지정한 HTTP 상태로 처리되는지 검사한다."""
    query = urlencode(params)
    url = base + path + ("?" + query if query else "")

    try:
        with urlopen(
            url,
            timeout=REQUEST_TIMEOUT,
        ):
            raise AssertionError(
                f"오류 응답이 필요한 요청: {url}"
            )

    except HTTPError as exc:
        payload = json.loads(
            exc.read().decode("utf-8")
        )

        display("HTTP ERROR", {
            "path": path,
            "params": params,
            "expected": expected,
            "actual": exc.code,
            "response": payload,
        })

        require(
            exc.code == expected,
            f"HTTP 상태 불일치: {url}",
        )

        require(
            isinstance(payload.get("error"), str),
            "JSON 오류 응답 계약 불일치",
        )


def verify_static_files(base: str) -> None:
    """같은 서버에서 화면·CSS·JavaScript를 제공하는지 검사한다."""
    files = (
        ("/", "text/html", "KBO Insight AI"),
        ("/style.css", "text/css", ".score"),
        ("/app.js", "text/javascript", "AbortController"),
    )

    for path, content_type, marker in files:
        with urlopen(
            base + path,
            timeout=REQUEST_TIMEOUT,
        ) as response:
            body = response.read().decode("utf-8")

            require(
                response.status == 200,
                f"정적 파일 응답 실패: {path}",
            )

            require(
                response.headers.get_content_type()
                == content_type,
                f"정적 파일 MIME 불일치: {path}",
            )

            require(
                marker in body,
                f"정적 파일 내용 확인 실패: {path}",
            )

            require(
                response.headers.get("Cache-Control")
                == "no-store",
                f"캐시 정책 불일치: {path}",
            )

            require(
                "default-src 'self'"
                in response.headers.get(
                    "Content-Security-Policy",
                    "",
                ),
                f"CSP 확인 실패: {path}",
            )

            print(f"STATIC HTTP 200 {path}")


class ReplayAcceptanceTest(unittest.TestCase):
    """운영 자산 없이 추가 계약과 회귀 위험을 검증한다."""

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

    def replay(
        self,
        number: int,
        move: str = "stay",
    ) -> Row:
        return self.service.replay(
            GAME_ID,
            f"{GAME_ID}:{number}",
            move,
        )

    def test_wrong_matching_split_rejected(self) -> None:
        """전후 분할이 서로 같더라도 실제 날짜와 다르면 거부한다."""
        with closing(sqlite3.connect(self.model)) as db:
            db.execute("""
                UPDATE m4_index
                SET split = 'train'
                WHERE pa_number = 1
            """)
            db.commit()

        with self.assertRaises(ValueError):
            self.replay(1)

    def test_terminal_evidence_mismatch_rejected(self) -> None:
        """같은 타석의 전후 종료 지원 근거 불일치를 거부한다."""
        with closing(sqlite3.connect(self.model)) as db:
            db.execute("""
                UPDATE m4_index
                SET terminal_evidence =
                    'home_leads_partial_bottom_candidate'
                WHERE pa_number = 1
                  AND phase = 'pre'
            """)
            db.commit()

        with self.assertRaises(ValueError):
            self.replay(1)

    def test_unknown_terminal_evidence_rejected(self) -> None:
        """허용되지 않은 반이닝 종료 지원 근거를 거부한다."""
        with closing(sqlite3.connect(self.model)) as db:
            db.execute("""
                UPDATE m4_index
                SET terminal_evidence = 'unresolved'
                WHERE pa_number = 1
            """)
            db.commit()

        with self.assertRaises(ValueError):
            self.replay(1)

    def test_inning_score_baseline_mismatch(self) -> None:
        """시작 누적 점수 불일치를 현재 이닝 득점으로 오인하지 않는다."""
        with closing(sqlite3.connect(self.standard)) as db:
            db.execute("""
                UPDATE plate_appearances
                SET pre_home_score = pre_home_score + 1,
                    post_home_score = post_home_score + 1
                WHERE inning = 1 AND half = 'bot'
            """)
            db.commit()

        with closing(sqlite3.connect(self.model)) as db:
            db.execute("""
                UPDATE m4_inputs
                SET home_score = home_score + 1
                WHERE sample_id IN (
                    SELECT sample_id
                    FROM m4_index
                    WHERE pa_number BETWEEN 4 AND 7
                )
            """)
            db.commit()

        data = self.replay(7)
        first = data["innings"][0]

        self.assertIsNone(first["home_runs"])
        self.assertEqual(first["home_status"], "unavailable")

    def test_missing_half_start(self) -> None:
        """반이닝 앞 타석 누락 시 정상 완료 이닝으로 처리하지 않는다."""
        with closing(sqlite3.connect(self.standard)) as db:
            db.execute("""
                DELETE FROM plate_appearances
                WHERE pa_number = 4
            """)
            db.commit()

        with closing(sqlite3.connect(self.model)) as db:
            db.execute("""
                DELETE FROM m4_inputs
                WHERE sample_id IN (
                    SELECT sample_id
                    FROM m4_index
                    WHERE pa_number = 4
                )
            """)

            db.execute("""
                DELETE FROM m4_index
                WHERE pa_number = 4
            """)

            db.commit()

        data = self.replay(7)
        first = data["innings"][0]

        self.assertIsNone(first["home_runs"])
        self.assertIsNone(first["home_win_probability"])
        self.assertEqual(first["home_status"], "unavailable")

    def test_unconfirmed_half_last_record(self) -> None:
        """내부 기록상 마지막 타석이 아니면 종료 WP를 제공하지 않는다."""
        data = self.replay(7)

        summaries = summarize_innings(
            data["events"],
            None,
            {
                (1, "top"): 3,
                (1, "bot"): 8,
            },
        )

        self.assertIsNone(
            summaries[0]["home_win_probability"]
        )

        self.assertIsNone(
            summaries[0]["home_runs"]
        )

    def test_static_files_same_server(self) -> None:
        """웹 화면과 조회 API가 동일 출처에서 제공된다."""
        with running_server(self.service) as base:
            verify_static_files(base)

            health = get_json(base, "/api/health")

            self.assertEqual(health["status"], "ok")

    def test_malformed_query_rejected(self) -> None:
        """형식 오류와 과다 쿼리는 서버 내부 오류가 아니다."""
        excessive = "&".join(
            f"field{index}=1"
            for index in range(9)
        )

        with running_server(self.service) as base:
            for path in (
                "/api/games?season",
                "/api/games?season=%FF",
                "/api/health?" + excessive,
            ):
                with self.subTest(path=path):
                    verify_http_error(
                        base,
                        path,
                        400,
                    )

    def test_full_analysis_does_not_persist_server_side(self) -> None:
        """전체 요청 이후에도 기본 재생 응답은 지정 위치만 반환한다."""
        full = self.replay(0, "full")
        prefix = self.replay(1)

        self.assertTrue(full["record_end"])
        self.assertIsNotNone(full["ending"])

        self.assertFalse(prefix["record_end"])
        self.assertIsNone(prefix["ending"])
        self.assertEqual(prefix["mode"], "replay")

        self.assertEqual(
            prefix["events"],
            full["events"][:1],
        )

        self.assertIsNone(
            prefix["current"]["m4"]["input"]["final"]
        )


def verify_visible_prefix(
    prefix: Row,
    full: Row,
    number: int,
) -> None:
    """사후 결과와 미래 타석이 기본 재생 응답에 없는지 확인한다."""
    require(
        prefix["pa_number"] == number,
        "요청 재생 위치 불일치",
    )

    require(
        prefix["mode"] == "replay",
        "기본 재생 모드 불일치",
    )

    require(
        prefix["events"] == [
            event
            for event in full["events"]
            if event["pa_number"] <= number
        ],
        "현재 경계의 타석 기록 불일치",
    )

    require(
        prefix["current"]
        == (
            prefix["events"][-1]
            if prefix["events"]
            else None
        ),
        "현재 타석 식별 불일치",
    )

    require(
        set(prefix["game"]) == GAME_FIELDS,
        "경기 메타데이터의 결과 필드 노출",
    )

    require(
        prefix["ending"] is None
        and not prefix["record_end"],
        "재생 경계 이전에 경기 종료 정보 노출",
    )

    participants = {
        "home": set(),
        "away": set(),
    }

    for event in prefix["events"]:
        side = "home" if event["half"] == "bot" else "away"

        for key in ("batter", "end_batter"):
            item = event[key]

            if item is not None:
                participants[side].add(item["player_id"])

        model_input = event["m4"]["input"]

        require(
            model_input is None
            or model_input["final"] is None,
            "미래 공식 종료 근거 노출",
        )

    for side in ("home", "away"):
        actual = {
            player["player_id"]
            for player in prefix["lineup"][side]
        }

        require(
            actual == participants[side],
            "미래 관측 타자 목록 노출",
        )

    for item in prefix["major_plays"]:
        require(
            item["pa_number"] <= number,
            "미래 주요 타석 노출",
        )

    visible_boundaries = {
        event["boundary"]
        for event in prefix["events"]
    }

    for item in prefix["innings"]:
        boundary = item["home_wp_boundary"]

        require(
            boundary is None
            or boundary in visible_boundaries,
            "미래 이닝 승리 확률 노출",
        )

    display("PREFIX VERIFICATION", {
        "boundary": prefix["boundary"],
        "pa_number": number,
        "visible_events": len(prefix["events"]),
        "record_end": prefix["record_end"],
        "ending": prefix["ending"],
        "starters": prefix["starters"],
        "innings": prefix["innings"],
        "verified": True,
    })


def verify_direct_predictions(
    service: ReplayService,
    asset: value.ValueModel,
    data: Row,
) -> dict[int, Row]:
    """API 입력을 원본 모델 DB와 대조하고 직접 추론한다."""
    game_id = data["game"]["game_id"]

    columns = ", ".join(
        f"x.{name} AS {name}"
        for name in m4.INPUT_COLUMNS
    )

    with closing(open_readonly(service.model_path)) as db:
        raw_inputs = {
            row["index_id"]: dict(row)
            for row in db.execute(
                f"""
                SELECT i.sample_id AS index_id,
                       i.pair_id,
                       i.phase AS index_phase,
                       i.status,
                       x.sample_id AS input_id,
                       {columns}
                FROM m4_index i
                JOIN m4_inputs x USING (sample_id)
                WHERE i.game_id = ?
                  AND i.status = 'eligible'
                """,
                (game_id,),
            )
        }

    predictions = {}

    for event in data["events"]:
        result = event["m4"]

        if not result["supported"]:
            require(
                result["prediction"] is None
                and result["input"] is None
                and result["reason"] is not None,
                "미지원 응답 계약 불일치",
            )
            continue

        number = event["pa_number"]
        model_input = result["input"]
        api_prediction = result["prediction"]

        direct_input = {}

        for phase in ("pre", "post"):
            sample_id = f"{game_id}:{number}:{phase}"

            require(
                sample_id in raw_inputs,
                f"원본 M4 입력 누락: {sample_id}",
            )

            raw = raw_inputs[sample_id]

            require(
                raw["input_id"] == sample_id
                and raw["pair_id"] == f"{game_id}:{number}"
                and raw["index_phase"] == phase,
                f"원본 M4 식별자 불일치: {sample_id}",
            )

            direct_input[phase] = {
                "game_id": game_id,
                "pa_number": number,
                "state": {
                    name: raw[name]
                    for name in m4.INPUT_COLUMNS
                },
            }

            require(
                model_input[phase] == direct_input[phase],
                f"API와 원본 입력 불일치: {sample_id}",
            )

        direct_input["final"] = model_input["final"]

        if direct_input["final"] is not None:
            ending = data["ending"]

            require(
                ending is not None
                and ending["confirmed"]
                and ending["pa_number"] == number
                and direct_input["final"] == ending["evidence"],
                "M4 공식 종료 입력 불일치",
            )

        direct = value.predict(asset, direct_input)

        require(
            direct["perspective_team_id"]
            == api_prediction["perspective_team_id"]
            == event["attacking_team_id"],
            "같은 공격팀 관점 불일치",
        )

        for phase in ("pre", "post"):
            require(
                same_number(
                    direct[phase]["win_probability"],
                    api_prediction[phase]["win_probability"],
                ),
                f"직접 추론 WP 불일치: {game_id}:{number}:{phase}",
            )

        require(
            same_number(
                direct["wpa"],
                api_prediction["wpa"],
            ),
            f"직접 추론 WPA 불일치: {game_id}:{number}",
        )

        require(
            direct["actual_runs"]
            == api_prediction["actual_runs"],
            "득점 변화 불일치",
        )

        predictions[number] = {
            "game_id": game_id,
            "pa_number": number,
            "team_id": direct["perspective_team_id"],
            "direct_pre": direct["pre"]["win_probability"],
            "api_pre": api_prediction["pre"]["win_probability"],
            "direct_post": direct["post"]["win_probability"],
            "api_post": api_prediction["post"]["win_probability"],
            "direct_wpa": direct["wpa"],
            "api_wpa": api_prediction["wpa"],
            "match": True,
        }

    display("DIRECT M4 SUMMARY", {
        "game_id": game_id,
        "visible_pa": len(data["events"]),
        "supported_pa": len(predictions),
        "all_supported_predictions_match": True,
    })

    return predictions


def verify_standard_records(
    service: ReplayService,
    data: Row,
) -> None:
    """API 경기 상태와 종료 근거를 표준 DB에 독립 대조한다."""
    game_id = data["game"]["game_id"]

    with closing(open_readonly(service.standard_path)) as db:
        game = db.execute(
            "SELECT * FROM games WHERE game_id = ?",
            (game_id,),
        ).fetchone()

        rows = {
            row["pa_number"]: dict(row)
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
        }

        checks = db.execute(
            """
            SELECT *
            FROM game_checks
            WHERE game_id = ?
            """,
            (game_id,),
        ).fetchone()

    require(game is not None, "표준 경기 자료 누락")

    expected_numbers = [
        number
        for number in rows
        if number <= data["pa_number"]
    ]

    require(
        [event["pa_number"] for event in data["events"]]
        == expected_numbers,
        "표준 타석 순서 불일치",
    )

    for event in data["events"]:
        raw = rows[event["pa_number"]]

        require(
            event["inning"] == raw["inning"]
            and event["half"] == raw["half"]
            and event["eligible"] == bool(raw["eligible"]),
            "표준 타석 경계 불일치",
        )

        if not raw["eligible"]:
            require(
                event["pre"] is None
                and event["post"] is None
                and event["event"] is None
                and not event["m4"]["supported"],
                "표준 제외 상태를 정상 자료로 제공함",
            )
            continue

        for phase in ("pre", "post"):
            expected = {
                "home_score": raw[f"{phase}_home_score"],
                "away_score": raw[f"{phase}_away_score"],
                "outs": raw[f"{phase}_outs"],
                "bases": [
                    raw[f"{phase}_on_1b"],
                    raw[f"{phase}_on_2b"],
                    raw[f"{phase}_on_3b"],
                ],
            }

            require(
                event[phase] == expected,
                "표준 상태와 API 응답 불일치",
            )

        require(
            event["batter"]["player_id"]
            == raw["start_batter_id"]
            and event["pitcher"]["player_id"]
            == raw["start_pitcher_id"],
            "표준 참가자 식별 불일치",
        )

        require(
            event["source"] == {
                "sha256": raw["source_sha"],
                "start_row": raw["start_source_row"],
                "end_row": raw["end_source_row"],
            },
            "표준 출처 근거 불일치",
        )

        expected_event = (
            raw["event"]
            if raw["result_valid"]
            else None
        )

        require(
            event["event"] == expected_event,
            "관측 타석 결과 불일치",
        )

    ending = data["ending"]

    if ending is not None and ending["confirmed"]:
        evidence = ending["evidence"]
        last = rows[max(rows)]

        require(
            data["pa_number"] == max(rows)
            and ending["pa_number"] == max(rows),
            "공식 종료가 마지막 타석에 연결되지 않음",
        )

        require(
            evidence["official_home_score"] == game["home_score"]
            and evidence["official_away_score"] == game["away_score"]
            and evidence["winner"] == game["winner"]
            and evidence["source_sha"] == last["source_sha"]
            and evidence["end_source_row"] == last["end_source_row"],
            "공식 종료 원본 근거 불일치",
        )

        require(
            checks is not None
            and checks["final_score_match"] == 1
            and checks["order_valid"] == 1
            and checks["boundary_valid"] == 1
            and evidence["terminal_state"] == checks["terminal_state"],
            "공식 종료 품질 근거 불일치",
        )

    print(
        f"STANDARD_RECORDS_OK {game_id} "
        f"boundary={data['pa_number']} "
        f"events={len(data['events'])}"
    )


def verify_analysis(
    data: Row,
    direct: dict[int, Row],
) -> None:
    """이닝 그래프 및 주요 타석 값을 직접 추론 결과와 대조한다."""
    events = {
        event["boundary"]: event
        for event in data["events"]
    }

    previous_wp = None

    for inning in data["innings"]:
        wp = inning["home_win_probability"]
        change = inning["home_win_change_pp"]

        if wp is None:
            require(
                change is None
                and inning["home_wp_boundary"] is None,
                "미지원 확률에 변화폭 또는 근거가 존재함",
            )
        else:
            event = events[inning["home_wp_boundary"]]

            require(
                event["half"] == "bot"
                and event["inning"] == inning["inning"]
                and event["attacking_team_id"]
                == data["game"]["home_team_id"]
                and event["m4"]["prediction"]["post"]["half_ended"],
                "홈 승리 확률 반이닝 근거 오류",
            )

            require(
                same_number(
                    wp,
                    direct[event["pa_number"]]["direct_post"],
                ),
                "홈 그래프 직접 추론값 불일치",
            )

            if previous_wp is None:
                require(
                    change is None,
                    "비교점 없는 이닝 변화폭 생성",
                )
            else:
                require(
                    change is not None
                    and same_number(
                        change,
                        (wp - previous_wp) * 100,
                    ),
                    "이닝별 변화폭 계산 불일치",
                )

        if inning["home_status"] == "omitted":
            require(
                inning["home_runs"] is None
                and wp is None,
                "생략된 홈 공격 수치 생성",
            )

        for side, half in (("away", "top"), ("home", "bot")):
            runs = inning[f"{side}_runs"]

            if runs is None:
                continue

            half_events = [
                event
                for event in data["events"]
                if event["inning"] == inning["inning"]
                and event["half"] == half
            ]

            require(
                bool(half_events)
                and half_events[0]["pre"] is not None
                and half_events[-1]["post"] is not None,
                "이닝 득점 원본 경계 누락",
            )

            expected_runs = (
                half_events[-1]["post"][f"{side}_score"]
                - half_events[0]["pre"][f"{side}_score"]
            )

            require(
                runs == expected_runs,
                "이닝별 득점 계산 불일치",
            )

        previous_wp = wp

    expected_major = sorted(
        (
            event
            for event in data["events"]
            if event["m4"]["supported"]
        ),
        key=lambda event: (
            -abs(event["m4"]["prediction"]["wpa"]),
            event["pa_number"],
        ),
    )[:10]

    require(
        [play["pa_number"] for play in data["major_plays"]]
        == [event["pa_number"] for event in expected_major],
        "주요 타석 정렬 또는 범위 불일치",
    )

    for play in data["major_plays"]:
        result = direct[play["pa_number"]]

        require(
            play["attacking_team_id"] == result["team_id"]
            and same_number(
                play["pre_win_probability"],
                result["direct_pre"],
            )
            and same_number(
                play["post_win_probability"],
                result["direct_post"],
            )
            and same_number(
                play["wpa_pp"],
                result["direct_wpa"] * 100,
            ),
            "주요 타석 직접 추론값 불일치",
        )

    display("ANALYSIS VERIFICATION", {
        "game_id": data["game"]["game_id"],
        "boundary": data["boundary"],
        "innings": data["innings"],
        "major_plays": data["major_plays"],
        "verified": True,
    })


def verify_real_cases(
    base: str,
    service: ReplayService,
    asset: value.ValueModel,
) -> None:
    """실자료에서 정상·끝내기·연장·무승부·누락 사례를 찾는다."""
    with closing(open_readonly(service.standard_path)) as db:
        endings = [
            dict(row)
            for row in db.execute("""
                WITH last_pa AS (
                    SELECT game_id, MAX(pa_number) AS pa_number
                    FROM plate_appearances
                    GROUP BY game_id
                )
                SELECT
                    g.game_id,
                    g.winner,
                    p.pa_number,
                    p.inning,
                    p.half,
                    p.pre_home_score,
                    p.pre_away_score,
                    p.post_home_score,
                    p.post_away_score,
                    p.post_outs,
                    c.terminal_state
                FROM last_pa l
                JOIN plate_appearances p
                    USING (game_id, pa_number)
                JOIN games g USING (game_id)
                JOIN game_checks c USING (game_id)
                JOIN eligible_states e
                    USING (game_id, pa_number)
                WHERE g.season BETWEEN 2023 AND 2026
                  AND g.competition = 'regular'
                  AND g.result_valid = 1
                  AND g.status = 'Final'
                  AND c.final_score_match = 1
                  AND c.order_valid = 1
                  AND c.boundary_valid = 1
                ORDER BY g.game_id
            """)
        ]

        missing = db.execute("""
            SELECT p.game_id, p.pa_number
            FROM plate_appearances p
            JOIN games g USING (game_id)
            LEFT JOIN eligible_states e
                USING (game_id, pa_number)
            WHERE g.season BETWEEN 2023 AND 2026
              AND g.competition = 'regular'
              AND e.pa_number IS NULL
            ORDER BY p.game_id, p.pa_number
            LIMIT 1
        """).fetchone()

    cases = {
        "normal_bottom": next((
            row for row in endings
            if row["half"] == "bot"
            and row["winner"] == "away"
            and row["terminal_state"] == "half_ended_three_outs"
        ), None),
        "walkoff": next((
            row for row in endings
            if row["inning"] >= 9
            and row["half"] == "bot"
            and row["winner"] == "home"
            and row["terminal_state"]
                == "home_leads_partial_bottom_candidate"
            and row["pre_home_score"] <= row["pre_away_score"]
            and row["post_home_score"] > row["post_away_score"]
        ), None),
        "extra_innings": next((
            row for row in endings
            if row["inning"] > 9
            and row["terminal_state"] in (
                "half_ended_three_outs",
                "home_leads_partial_bottom_candidate",
                "final_tie",
            )
        ), None),
        "tie": next((
            row for row in endings
            if row["winner"] == "tie"
            and row["terminal_state"] == "final_tie"
        ), None),
    }

    unavailable_cases = []

    for name, raw in cases.items():
        if raw is None:
            unavailable_cases.append(name)
            print(f"{name}: REAL_CASE_NOT_FOUND")
            continue

        display("REAL CASE SOURCE " + name, raw)

        data = request_replay(
            base,
            raw["game_id"],
            0,
            "full",
        )

        ending = data["ending"]

        require(
            ending is not None
            and ending["confirmed"]
            and ending["pa_number"] == raw["pa_number"],
            f"공식 종료 근거 확인 실패: {name}",
        )

        if name == "normal_bottom":
            require(
                ending["kind"] == "confirmed_three_outs",
                "정상 3아웃 종료 분류 오류",
            )

        elif name == "walkoff":
            require(
                ending["kind"] == "observed_walkoff_pattern",
                "끝내기 패턴 분류 오류",
            )

        elif name == "extra_innings":
            require(
                ending["extra_innings"],
                "연장 경기 분류 오류",
            )

        elif name == "tie":
            require(
                ending["kind"] == "confirmed_tie",
                "무승부 종료 분류 오류",
            )

        verify_standard_records(service, data)

        direct = verify_direct_predictions(
            service,
            asset,
            data,
        )

        verify_analysis(data, direct)

        display("REAL CASE VERIFIED " + name, {
            "ending": ending,
            "final_m4_supported": data["current"]["m4"]["supported"],
            "final_prediction": direct.get(raw["pa_number"]),
        })

    if missing is None:
        unavailable_cases.append("missing_standard_state")
        print("missing_standard_state: REAL_CASE_NOT_FOUND")
    else:
        data = request_replay(
            base,
            missing["game_id"],
            missing["pa_number"],
        )

        current = data["current"]

        require(
            current["pre"] is None
            and current["post"] is None
            and not current["m4"]["supported"]
            and current["m4"]["reason"]
            == "standard_state_unavailable",
            "누락 표준 상태 처리 오류",
        )

        display("MISSING STANDARD STATE", current)

    with closing(open_readonly(service.model_path)) as db:
        excluded = db.execute("""
            SELECT game_id, pa_number
            FROM m4_index
            WHERE status = 'excluded_half'
              AND phase = 'post'
            ORDER BY game_id, pa_number
            LIMIT 1
        """).fetchone()

    if excluded is None:
        unavailable_cases.append("excluded_m4_state")
        print("excluded_m4_state: REAL_CASE_NOT_FOUND")
    else:
        data = request_replay(
            base,
            excluded["game_id"],
            excluded["pa_number"],
        )

        current = data["current"]

        require(
            not current["m4"]["supported"]
            and current["m4"]["prediction"] is None
            and current["m4"]["reason"] == "m4_state_excluded",
            "M4 제외 상태 처리 오류",
        )

        display("EXCLUDED M4 STATE", current)

    display("REAL CASE COVERAGE", {
        "unavailable_cases": unavailable_cases,
    })

    require(
        not unavailable_cases,
        "필수 실자료 검증 사례 일부 미확보",
    )


def run_live(project_root: Path) -> None:
    """승인된 실제 자산과 HTTP 서버로 전체 기술 검증을 수행한다."""
    settings = load_settings(project_root)

    service = ReplayService.load(settings)

    asset_path = (
        settings.models_dir
        / "m4"
        / M4_RUN
        / "model.json"
    )

    # 서버 로딩과 별도로 저장 자산을 다시 열어 직접 추론한다.
    asset = load_model(asset_path)

    display("APPROVED ASSETS", {
        "standard": str(service.standard_path),
        "model_data": str(service.model_path),
        "m4": str(asset_path),
        "health": service.health(),
    })

    try:
        with running_server(service) as base:
            verify_static_files(base)

            health = get_json(base, "/api/health")

            require(
                health["status"] == "ok"
                and health["m4_run"] == M4_RUN
                and health["predictor"] == "logistic_core",
                "승인 모델과 서버 로딩 정보 불일치",
            )

            seasons = get_json(base, "/api/seasons")

            require(
                seasons["seasons"] == [2023, 2024, 2025, 2026],
                "지원 시즌 불일치",
            )

            games = get_json(
                base,
                "/api/games",
                season=2025,
            )["games"]

            game = next(
                item for item in games
                if item["game_id"] == REPRESENTATIVE_GAME
            )

            require(
                set(game) == GAME_FIELDS,
                "경기 목록에 사후 결과 포함",
            )

            display("GAME LIST ITEM", game)

            initial = request_replay(
                base,
                REPRESENTATIVE_GAME,
                0,
            )

            first = request_replay(
                base,
                REPRESENTATIVE_GAME,
                0,
                "next",
            )

            current = first["current"]

            # 이름 비교 실패 시에도 실제 반환값을 반드시 남긴다.
            display("FIRST PA PARTICIPANTS", {
                "pa_number": first["pa_number"],
                "batter": current["batter"],
                "pitcher": current["pitcher"],
                "event": current["event"],
            })

            require(
                first["pa_number"] == FIRST_PA,
                "첫 타석 이동 실패",
            )

            require(
                current["batter"]["player_id"] == "hf:50500"
                and current["batter"]["name"] == "황성빈"
                and current["pitcher"]["player_id"] == "hf:55146"
                and current["pitcher"]["name"] == "치리노스"
                and current["event"] == "strikeout",
                "첫 타석 선수 또는 결과 불일치",
            )

            require(
                current["m4"]["supported"],
                "대표 첫 타석 M4 미지원",
            )

            prediction = current["m4"]["prediction"]

            require(
                same_number(
                    prediction["pre"]["win_probability"],
                    EXPECTED_FIRST_PRE,
                )
                and same_number(
                    prediction["post"]["win_probability"],
                    EXPECTED_FIRST_POST,
                )
                and same_number(
                    prediction["wpa"],
                    EXPECTED_FIRST_WPA,
                ),
                "기존 저장 예제의 첫 타석 WP/WPA 불일치",
            )

            display("FIRST PA RESPONSE", current)

            first_half = request_replay(
                base,
                REPRESENTATIVE_GAME,
                3,
            )

            require(
                first_half["innings"][0]["home_win_probability"]
                is None,
                "홈 공격 전 홈 WP 생성",
            )

            first_inning = request_replay(
                base,
                REPRESENTATIVE_GAME,
                FIRST_INNING_END,
            )

            require(
                first_inning["current"]["m4"]["supported"]
                and first_inning["current"]["half"] == "bot"
                and first_inning["innings"][0]["home_wp_boundary"]
                == f"{REPRESENTATIVE_GAME}:{FIRST_INNING_END}",
                "대표 1회말 종료 근거 불일치",
            )

            middle = request_replay(
                base,
                REPRESENTATIVE_GAME,
                MIDDLE_PA,
            )

            full = request_replay(
                base,
                REPRESENTATIVE_GAME,
                0,
                "full",
            )

            require(
                full["mode"] == "full"
                and full["pa_number"] == LAST_PA
                and len(full["events"]) == LAST_PA,
                "대표 전체 경기 타석 범위 불일치",
            )

            require(
                initial["events"] == []
                and initial["innings"] == []
                and initial["current"] is None
                and initial["starters"]["home"] is None
                and initial["starters"]["away"] is None,
                "초기 경계에 미래 기록 노출",
            )

            display("INITIAL RESPONSE", initial)

            verify_visible_prefix(initial, full, 0)
            verify_visible_prefix(first, full, FIRST_PA)
            verify_visible_prefix(middle, full, MIDDLE_PA)

            require(
                full["ending"]["confirmed"]
                and full["ending"]["bottom_omitted"]
                and full["ending"]["kind"] == "home_half_omitted",
                "대표 경기 홈 공격 생략 확인 실패",
            )

            require(
                full["innings"][-1]["home_status"] == "omitted"
                and full["innings"][-1]["home_win_probability"]
                is None,
                "생략된 9회말 승리 확률 생성",
            )

            require(
                full["current"]["post"]["home_score"] == 12
                and full["current"]["post"]["away_score"] == 2,
                "대표 경기 최종 점수 불일치",
            )

            require(
                sum(
                    item["home_runs"]
                    for item in full["innings"]
                    if item["home_runs"] is not None
                ) == 12
                and sum(
                    item["away_runs"]
                    for item in full["innings"]
                    if item["away_runs"] is not None
                ) == 2,
                "대표 경기 이닝 득점 합계 불일치",
            )

            verify_standard_records(service, full)

            direct = verify_direct_predictions(
                service,
                asset,
                full,
            )

            require(
                FIRST_PA in direct
                and FIRST_INNING_END in direct,
                "대표 비교 타석 직접 추론 누락",
            )

            display("FIRST PA DIRECT COMPARISON", direct[FIRST_PA])

            display(
                "FIRST INNING DIRECT COMPARISON",
                direct[FIRST_INNING_END],
            )

            require(
                same_number(
                    first_inning["innings"][0]["home_win_probability"],
                    direct[FIRST_INNING_END]["direct_post"],
                ),
                "1회말 홈 그래프와 직접 추론 불일치",
            )

            verify_analysis(full, direct)

            display("FULL ENDING", full["ending"])

            if full["major_plays"]:
                display(
                    "TOP WPA DIRECT COMPARISON",
                    direct[full["major_plays"][0]["pa_number"]],
                )

            # 전체 분석 요청 이후에도 기본 재생 응답은
            # 요청 위치만 공개해야 한다.
            repeated_prefix = request_replay(
                base,
                REPRESENTATIVE_GAME,
                MIDDLE_PA,
            )

            require(
                repeated_prefix == middle,
                "전체 분석 이후 기본 경계 응답 변경",
            )

            second_inning = request_replay(
                base,
                REPRESENTATIVE_GAME,
                FIRST_PA,
                "next_inning",
            )

            require(
                second_inning["current"]["inning"] == 2,
                "다음 이닝 이동 실패",
            )

            previous_inning = request_replay(
                base,
                REPRESENTATIVE_GAME,
                second_inning["pa_number"],
                "previous_inning",
            )

            require(
                previous_inning["pa_number"] == FIRST_PA,
                "이전 이닝 이동 실패",
            )

            third_inning = request_replay(
                base,
                REPRESENTATIVE_GAME,
                0,
                "inning",
                inning=3,
            )

            require(
                third_inning["current"]["inning"] == 3,
                "이닝 직접 이동 실패",
            )

            verify_http_error(
                base,
                "/api/replay",
                400,
                game_id=REPRESENTATIVE_GAME,
                boundary="another-game:1",
            )

            verify_http_error(
                base,
                "/api/replay",
                404,
                game_id=REPRESENTATIVE_GAME,
                boundary=f"{REPRESENTATIVE_GAME}:999",
            )

            verify_http_error(
                base,
                "/api/replay",
                404,
                game_id="missing-game",
                boundary="missing-game:0",
            )

            verify_http_error(
                base,
                "/api/replay",
                409,
                game_id=REPRESENTATIVE_GAME,
                boundary=f"{REPRESENTATIVE_GAME}:{LAST_PA}",
                move="next",
            )

            verify_http_error(
                base,
                "/api/games?season=2025&season=2026",
                400,
            )

            verify_http_error(
                base,
                "/api/health?" + "&".join(
                    f"field{index}=1"
                    for index in range(9)
                ),
                400,
            )

            verify_real_cases(
                base,
                service,
                asset,
            )

    finally:
        # 실행 전 승인 자산이 실행 후에도 보존됐는지 확인한다.
        verify_hash(
            service.standard_path,
            ASSET_HASHES["standard"],
        )

        verify_hash(
            service.model_path,
            ASSET_HASHES["model_data"],
        )

        verify_hash(
            asset_path,
            ASSET_HASHES["m4"],
        )

        print("\nprotected_assets_unchanged=True")

    print("\nreplay_live_verification=OK")


def main() -> int:
    """명시적으로 선택한 경우에만 실제 운영 자산 검증을 실행한다."""
    if "--live" not in sys.argv[1:]:
        unittest.main()
        return 0

    parser = argparse.ArgumentParser(
        description="경기 리플레이 운영 자산 종합 검증",
    )

    parser.add_argument(
        "--live",
        action="store_true",
    )

    parser.add_argument(
        "--project-root",
        type=Path,
        default=Path.cwd(),
    )

    args = parser.parse_args()

    run_live(args.project_root)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
