"""정적 웹 페이지와 경기 분석 API를 같은 로컬 서버에서 제공한다."""

import argparse
from collections.abc import Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import sqlite3
from urllib.parse import parse_qs, urlsplit
from typing import cast

from .commentary import (
    MAX_REQUEST_BYTES,
    CommentaryError,
    CommentaryService,
    load_commentary_service,
    strict_json,
)
from .data import ReplayError, ReplayService
from .media import (
    ASSET_ID_PATTERN,
    MediaAsset,
    load_media_catalog,
    read_asset,
)
from .presentation import add_presentation, half_boundary
from .predictions import PredictionService
from .season_forecasts import SeasonForecastService, team_strength
from ..models.game_outcome.model import Model as GameOutcomeModel
from .records import game_records, list_players, player_record
from ..settings import SettingsError, load_settings


LOGGER = logging.getLogger(__name__)

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_QUERY_FIELDS = 8
POST_READ_TIMEOUT = 5

WEB_ROOT = Path(__file__).resolve().parent / "web"
MEDIA_DIRECTORY = Path("data") / "replay_media"
COMMENTARY_SCRIPT = "commentary.js"

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/replay": ("replay.html", "text/html; charset=utf-8"),
    "/players": ("players.html", "text/html; charset=utf-8"),
    "/forecasts": ("forecasts.html", "text/html; charset=utf-8"),
    "/team-strength": ("team-strength.html", "text/html; charset=utf-8"),
    "/models": ("models.html", "text/html; charset=utf-8"),
    "/settings": ("settings.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/site.css": ("site.css", "text/css; charset=utf-8"),
    "/broadcast.css": ("broadcast.css", "text/css; charset=utf-8"),
    "/preferences.css": ("preferences.css", "text/css; charset=utf-8"),
    "/records.css": ("records.css", "text/css; charset=utf-8"),
    "/commentary.css": ("commentary.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/preferences.js": ("preferences.js", "text/javascript; charset=utf-8"),
    "/records.js": ("records.js", "text/javascript; charset=utf-8"),
    "/predictions.js": ("predictions.js", "text/javascript; charset=utf-8"),
    "/analytics.css": ("analytics.css", "text/css; charset=utf-8"),
    "/forecasts.js": ("forecasts.js", "text/javascript; charset=utf-8"),
}


def query_value(
    params: dict[str, list[str]],
    name: str,
    default: str | None = None,
) -> str:
    """중복 및 빈 쿼리 인자를 허용하지 않는다."""
    values = params.get(name)

    if values is None:
        if default is not None:
            return default

        raise ReplayError(f"필수 요청 인자 누락: {name}")

    if len(values) != 1 or not values[0]:
        raise ReplayError(f"요청 인자 형식 오류: {name}")

    return values[0]


def query_integer(
    params: dict[str, list[str]],
    name: str,
) -> int:
    """음수 또는 과도하게 긴 숫자 입력을 차단한다."""
    raw = query_value(params, name)

    if not raw.isascii() or not raw.isdecimal() or len(raw) > 9:
        raise ReplayError(f"정수 요청 인자 오류: {name}")

    return int(raw)


def allow_query(
    params: dict[str, list[str]],
    allowed: set[str],
) -> None:
    """정의되지 않은 요청 인자를 거부한다."""
    if set(params) - allowed:
        raise ReplayError("지원하지 않는 요청 인자가 있습니다.")


class ReplayHTTPServer(ThreadingHTTPServer):
    """읽기 전용 경기 서비스와 이미지·AI 서비스를 보관한다."""

    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        service: ReplayService,
        media: dict[str, MediaAsset] | None = None,
        commentary: CommentaryService | None = None,
        predictions: PredictionService | None = None,
        season_forecasts: SeasonForecastService | None = None,
    ) -> None:
        self.service = service
        self.media = dict(media or {})
        self.commentary = commentary
        self.predictions = predictions
        self.season_forecasts = season_forecasts

        super().__init__(address, ReplayHandler)


class ReplayHandler(BaseHTTPRequestHandler):
    """동일 출처의 정적 파일 및 경기·AI 요청을 처리한다."""

    server: ReplayHTTPServer

    def send_content(
        self,
        status: int,
        content_type: str,
        content: bytes,
    ) -> None:
        """공통 보안 정책과 연결 종료 예외를 처리한다."""
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; "
                "script-src 'self'; "
                "style-src 'self'; "
                "img-src 'self'; "
                "connect-src 'self'; "
                "object-src 'none'; "
                "base-uri 'none'; "
                "frame-ancestors 'none'",
            )

            self.end_headers()
            self.wfile.write(content)

        except (ConnectionError, TimeoutError):
            # BrokenPipeError, ConnectionResetError 및 Windows의
            # ConnectionAbortedError를 모두 정상 연결 종료로 처리한다.
            LOGGER.info("브라우저가 응답 연결을 종료했습니다.")

    def send_json(
        self,
        status: int,
        payload: object,
    ) -> None:
        content = json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")

        self.send_content(
            status,
            "application/json; charset=utf-8",
            content,
        )

    def validate_host(self) -> None:
        """허용된 루프백 주소 이외의 요청을 차단한다."""
        port = self.server.server_port

        if self.headers.get("Host") not in (
            f"127.0.0.1:{port}",
            f"localhost:{port}",
        ):
            raise ReplayError("허용되지 않은 로컬 호스트", 403)

    def send_static(self, path: str) -> None:
        filename, content_type = STATIC_FILES[path]
        content = (WEB_ROOT / filename).read_bytes()

        if filename == "preferences.js":
            # 기존 HTML 스크립트 계약은 보존하고
            # 독립된 AI 중계 UI 모듈을 이어서 제공한다.
            content += (
                b"\n;\n"
                + (WEB_ROOT / COMMENTARY_SCRIPT).read_bytes()
            )

        self.send_content(
            200,
            content_type,
            content,
        )

    def send_media(self, path: str, query: str) -> None:
        """검증된 목록에 등록된 이미지 파일만 제공한다."""
        if query:
            raise ReplayError("이미지 요청 인자 오류")

        asset_id = path.removeprefix("/media/")

        if ASSET_ID_PATTERN.fullmatch(asset_id) is None:
            raise ReplayError("등록되지 않은 이미지입니다.", 404)

        asset = self.server.media.get(asset_id)

        if asset is None:
            raise ReplayError("등록되지 않은 이미지입니다.", 404)

        try:
            content = read_asset(asset)

        except (OSError, ValueError):
            LOGGER.warning(
                "이미지 제공 실패: %s",
                asset_id,
                exc_info=True,
            )

            raise ReplayError(
                "현재 제공할 수 있는 이미지가 없습니다.",
                404,
            ) from None

        self.send_content(
            200,
            asset.content_type,
            content,
        )

    def dispatch_replay(
        self,
        params: dict[str, list[str]],
    ) -> object:
        """기존 재생 및 반이닝 이동 계약을 유지한다."""
        allow_query(
            params,
            {"game_id", "boundary", "move", "inning", "half"},
        )

        service = self.server.service
        game_id = query_value(params, "game_id")
        boundary = query_value(params, "boundary")
        move = query_value(params, "move", "stay")

        if len(game_id) > 64 or len(boundary) > 96:
            raise ReplayError("경기 식별자 길이 오류")

        if move == "inning":
            inning = query_integer(params, "inning")

            if "half" in params:
                target = half_boundary(
                    service.standard_path,
                    game_id,
                    boundary,
                    inning,
                    query_value(params, "half"),
                )

                return add_presentation(
                    service.replay(
                        game_id,
                        target,
                        "stay",
                    )
                )

        else:
            if "inning" in params or "half" in params:
                raise ReplayError(
                    "이닝 이동에만 이닝과 초·말 인자를 사용합니다."
                )

            inning = None

        return add_presentation(
            service.replay(
                game_id,
                boundary,
                move,
                inning,
            )
        )

    def dispatch_records(
        self,
        path: str,
        params: dict[str, list[str]],
    ) -> object:
        """개인 설정 및 AI 중계와 독립된 선수 기록 조회."""
        standard = self.server.service.standard_path

        if path == "/api/game-records":
            allow_query(params, {"game_id", "boundary"})

            game_id = query_value(params, "game_id")
            boundary = query_value(params, "boundary")

            if len(game_id) > 64 or len(boundary) > 96:
                raise ReplayError("경기 식별자 길이 오류")

            return game_records(
                standard,
                game_id,
                boundary,
            )

        if path == "/api/players":
            allow_query(params, {"team", "role"})

            return {
                "players": list_players(
                    standard,
                    query_integer(params, "team"),
                    query_value(params, "role"),
                ),
            }

        if path == "/api/player-record":
            allow_query(
                params,
                {"team", "role", "player_id", "scope", "year", "month"},
            )

            return player_record(
                standard,
                query_integer(params, "team"),
                query_value(params, "role"),
                query_value(params, "player_id"),
                query_value(params, "scope", "all"),
                query_integer(params, "year") if "year" in params else None,
                query_integer(params, "month") if "month" in params else None,
            )

        raise ReplayError("등록되지 않은 기록 API입니다.", 404)

    def dispatch_api(
        self,
        path: str,
        params: dict[str, list[str]],
    ) -> object:
        service = self.server.service

        if path == "/api/health":
            allow_query(params, set())
            return service.health()

        if path == "/api/seasons":
            allow_query(params, set())
            return {"seasons": service.seasons()}

        if path == "/api/games":
            allow_query(params, {"season"})

            return {
                "games": service.games(
                    query_integer(params, "season")
                ),
            }

        if path == "/api/media":
            allow_query(params, set())

            return {
                "version": 1,
                "assets": [
                    asset.public()
                    for asset in self.server.media.values()
                ],
            }

        if path == "/api/replay":
            return self.dispatch_replay(params)

        if path == "/api/models":
            allow_query(params, set())
            forecasts = self.server.predictions
            return {"models": forecasts.catalog() if forecasts else []}

        if path == "/api/team-strength":
            allow_query(params, {"as_of"})
            return team_strength(service, query_value(params, "as_of"))

        if path == "/api/season-forecast":
            allow_query(params, {"as_of", "retrospective"})
            forecasts = self.server.season_forecasts
            if forecasts is None:
                raise ReplayError("2026년 전망에 필요한 승인 저장 M1이 없습니다.", 503)

            mode = query_value(params, "retrospective", "no")
            if mode not in {"yes", "no"}:
                raise ReplayError("일정 가정 선택 값이 올바르지 않습니다.")

            return forecasts.run(query_value(params, "as_of"), mode == "yes")

        if path in ("/api/replay-predictions", "/api/player-prediction", "/api/player-prediction-dates"):
            forecasts = self.server.predictions
            if forecasts is None:
                raise ReplayError("저장 예측 서비스가 준비되지 않았습니다.", 503)

            if path == "/api/player-prediction-dates":
                allow_query(params, {"player_id", "role", "team"})
                return forecasts.player_anchors(
                    query_value(params, "player_id"),
                    query_value(params, "role"),
                    query_integer(params, "team"),
                )

            if path == "/api/player-prediction":
                allow_query(params, {"player_id", "role", "anchor", "team"})
                return forecasts.player(
                    query_value(params, "player_id"),
                    query_value(params, "role"),
                    query_value(params, "anchor"),
                    query_integer(params, "team"),
                )

            allow_query(params, {"game_id", "boundary"})
            game_id = query_value(params, "game_id")
            boundary = query_value(params, "boundary")
            if len(game_id) > 64 or len(boundary) > 96:
                raise ReplayError("경기 식별자 길이 오류")

            replay = service.replay(game_id, boundary)
            return {
                "game_id": game_id,
                "boundary": replay["boundary"],
                "m1": forecasts.game(game_id, replay),
                "m2": forecasts.plate(game_id, replay["current"]),
                "m4": forecasts.game_state(replay["current"]),
                "m5": forecasts.pitches(game_id, replay["current"]),
            }

        if path == "/api/commentary-status":
            allow_query(params, set())

            commentary = self.server.commentary

            if commentary is None:
                return {
                    "enabled": False,
                    "service": "openrouter",
                    "model": None,
                }

            return commentary.status()

        if path in (
            "/api/game-records",
            "/api/players",
            "/api/player-record",
        ):
            return self.dispatch_records(path, params)

        raise ReplayError("등록되지 않은 API입니다.", 404)

    def do_GET(self) -> None:
        try:
            self.validate_host()

            try:
                request = urlsplit(self.path)

            except ValueError as error:
                raise ReplayError(
                    "요청 URL 형식 오류"
                ) from error

            if request.scheme or request.netloc:
                raise ReplayError("지원하지 않는 요청 형식입니다.")

            if request.path in STATIC_FILES:
                if request.query:
                    raise ReplayError("정적 파일 요청 인자 오류")

                self.send_static(request.path)
                return

            if request.path.startswith("/media/"):
                self.send_media(
                    request.path,
                    request.query,
                )
                return

            try:
                params = parse_qs(
                    request.query,
                    keep_blank_values=True,
                    strict_parsing=True,
                    encoding="utf-8",
                    errors="strict",
                    max_num_fields=MAX_QUERY_FIELDS,
                )

            except ValueError as error:
                raise ReplayError(
                    "요청 인자 형식 또는 개수 오류"
                ) from error

            self.send_json(
                200,
                self.dispatch_api(
                    request.path,
                    params,
                ),
            )

        except ReplayError as error:
            self.send_json(
                error.status,
                {"error": str(error)},
            )

        except (ConnectionError, TimeoutError):
            LOGGER.info("브라우저가 요청 연결을 종료했습니다.")

        except (
            sqlite3.Error,
            OSError,
            ValueError,
            KeyError,
            TypeError,
        ):
            LOGGER.exception("경기 자료 조회 또는 추론 실패")

            self.send_json(
                500,
                {
                    "error": (
                        "경기 자료 또는 모델 처리에 실패했습니다. "
                        "서버 로그를 확인하세요."
                    ),
                },
            )

    def read_commentary_request(self) -> object:
        """동일 출처의 제한된 UTF-8 JSON 요청만 허용한다."""
        host = self.headers.get("Host")

        if self.headers.get("Origin") != f"http://{host}":
            raise CommentaryError(
                "invalid_origin",
                "같은 로컬 웹 출처의 요청만 허용합니다.",
                403,
            )

        if (
            self.headers.get_content_type() != "application/json"
            or self.headers.get("Transfer-Encoding") is not None
        ):
            raise CommentaryError(
                "invalid_content_type",
                "JSON 형식의 요청만 허용합니다.",
                415,
            )

        lengths = self.headers.get_all(
            "Content-Length",
            [],
        )

        if len(lengths) != 1:
            raise CommentaryError(
                "invalid_content_length",
                "올바른 요청 크기가 필요합니다.",
            )

        raw_length = lengths[0]

        if (
            not raw_length.isascii()
            or not raw_length.isdecimal()
            or len(raw_length) > 9
        ):
            raise CommentaryError(
                "invalid_content_length",
                "요청 크기가 올바르지 않습니다.",
            )

        length = int(raw_length)

        if not 0 < length <= MAX_REQUEST_BYTES:
            raise CommentaryError(
                "request_size_limit",
                "AI 요청 크기 제한을 초과했습니다.",
                413,
            )

        original_timeout = self.connection.gettimeout()

        try:
            self.connection.settimeout(POST_READ_TIMEOUT)
            body = self.rfile.read(length)

        except TimeoutError:
            raise CommentaryError(
                "request_timeout",
                "요청 본문 수신 시간이 초과되었습니다.",
                408,
            ) from None

        finally:
            self.connection.settimeout(original_timeout)

        if len(body) != length:
            raise CommentaryError(
                "incomplete_request",
                "요청 본문이 완전하지 않습니다.",
            )

        try:
            return strict_json(body.decode("utf-8"))

        except (ValueError, UnicodeError):
            raise CommentaryError(
                "invalid_json",
                "요청 JSON 형식이 올바르지 않습니다.",
            ) from None

    def do_POST(self) -> None:
        """AI 중계 준비, 캐시 조회 및 질문 요청을 처리한다."""
        try:
            self.validate_host()

            if self.path != "/api/commentary":
                raise CommentaryError(
                    "unknown_endpoint",
                    "등록되지 않은 API입니다.",
                    404,
                )

            raw = self.read_commentary_request()
            commentary = self.server.commentary

            if commentary is None:
                raise CommentaryError(
                    "not_configured",
                    "kbo.local.toml의 OpenRouter 설정을 확인하세요.",
                    503,
                )

            self.send_json(
                200,
                commentary.generate(raw),
            )

        except CommentaryError as error:
            LOGGER.warning(
                "AI 중계 요청 실패: %s",
                error.code,
            )

            self.send_json(
                error.status,
                {
                    "code": error.code,
                    "error": str(error),
                },
            )

        except ReplayError as error:
            self.send_json(
                error.status,
                {
                    "code": "replay_error",
                    "error": str(error),
                },
            )

        except (ConnectionError, TimeoutError):
            LOGGER.info("브라우저가 AI 요청 연결을 종료했습니다.")

        except (
            sqlite3.Error,
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
        ):
            # 질문 전문, 공급자 응답 전문과 인증값은 기록하지 않는다.
            LOGGER.error("AI 중계 자료 또는 모델 처리 실패")

            self.send_json(
                500,
                {
                    "code": "commentary_processing_error",
                    "error": "AI 중계 또는 M4 검산에 실패했습니다.",
                },
            )

    def log_message(
        self,
        format: str,
        *args: object,
    ) -> None:
        if self.command == "POST":
            LOGGER.info("POST 요청 처리")
            return

        LOGGER.info(format, *args)


def main(argv: Sequence[str] | None = None) -> int:
    """승인 자료를 로드하고 로컬 웹 서버를 실행한다."""
    parser = argparse.ArgumentParser(
        description="KBO Insight AI 로컬 웹 서비스",
    )

    parser.add_argument(
        "--project-root",
        type=Path,
        default=None,
    )

    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
    )

    parser.add_argument(
        "--forecast-schedule",
        type=Path,
        help="2026년 전망에 사용할 승인 공개 일정 스냅샷 JSON",
    )

    args = parser.parse_args(argv)

    if not 1024 <= args.port <= 65535:
        parser.error("포트 범위는 1024~65535입니다.")

    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )

    try:
        settings = load_settings(args.project_root)

        LOGGER.info("승인 자료 및 저장 M4를 검증합니다.")

        service = ReplayService.load(settings)

        for filename, _ in STATIC_FILES.values():
            if not (WEB_ROOT / filename).is_file():
                raise OSError(f"웹 파일 누락: {filename}")

        if not (WEB_ROOT / COMMENTARY_SCRIPT).is_file():
            raise OSError(f"웹 파일 누락: {COMMENTARY_SCRIPT}")

        media = load_media_catalog(
            settings.project_root / MEDIA_DIRECTORY,
            service.standard_path,
        )

        commentary = load_commentary_service(
            settings.project_root,
            service,
        )

        predictions = PredictionService.load(service, settings.models_dir)
        season_forecasts = None
        if "m1" in predictions.models:
            season_forecasts = SeasonForecastService(
                service,
                cast(GameOutcomeModel, predictions.models["m1"]),
                args.forecast_schedule,
            )

        with ReplayHTTPServer(
            (HOST, args.port),
            service,
            media,
            commentary,
            predictions,
            season_forecasts,
        ) as server:
            LOGGER.info(
                "승인된 M4 로딩 완료: %s",
                service.health(),
            )

            for page in ("", "replay", "players", "forecasts", "team-strength", "models", "settings"):
                LOGGER.info(
                    "웹 페이지: http://%s:%d/%s",
                    HOST,
                    args.port,
                    page,
                )

            try:
                server.serve_forever()

            except KeyboardInterrupt:
                LOGGER.info("사용자 요청으로 서버를 종료합니다.")

                if commentary is not None:
                    with commentary.lock:
                        for job in commentary.jobs.values():
                            job.cancel.set()

    except (SettingsError, ValueError, OSError, sqlite3.Error):
        LOGGER.exception("웹 서버 시작 실패")
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
