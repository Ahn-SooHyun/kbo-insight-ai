"""정적 웹 페이지와 경기 분석 API를 같은 로컬 서버에서 제공한다."""

import argparse
from collections.abc import Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import sqlite3
from urllib.parse import parse_qs, urlsplit

from .data import ReplayError, ReplayService
from .media import (
    ASSET_ID_PATTERN,
    MediaAsset,
    load_media_catalog,
    read_asset,
)
from .presentation import add_presentation, half_boundary
from .records import game_records, list_players, player_record
from ..settings import SettingsError, load_settings


LOGGER = logging.getLogger(__name__)

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_QUERY_FIELDS = 8
WEB_ROOT = Path(__file__).resolve().parent / "web"
MEDIA_DIRECTORY = Path("data") / "replay_media"

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/replay": ("replay.html", "text/html; charset=utf-8"),
    "/players": ("players.html", "text/html; charset=utf-8"),
    "/settings": ("settings.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/site.css": ("site.css", "text/css; charset=utf-8"),
    "/broadcast.css": ("broadcast.css", "text/css; charset=utf-8"),
    "/preferences.css": ("preferences.css", "text/css; charset=utf-8"),
    "/records.css": ("records.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/preferences.js": ("preferences.js", "text/javascript; charset=utf-8"),
    "/records.js": ("records.js", "text/javascript; charset=utf-8"),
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


def query_integer(params: dict[str, list[str]], name: str) -> int:
    """음수나 과도하게 긴 숫자 입력을 차단한다."""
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
    """읽기 전용 경기 서비스와 검증된 이미지 목록을 보관한다."""

    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        service: ReplayService,
        media: dict[str, MediaAsset] | None = None,
    ) -> None:
        self.service = service
        self.media = dict(media or {})

        super().__init__(address, ReplayHandler)


class ReplayHandler(BaseHTTPRequestHandler):
    """등록된 정적 페이지와 제한된 GET API를 제공한다."""

    server: ReplayHTTPServer

    def send_content(
        self,
        status: int,
        content_type: str,
        content: bytes,
    ) -> None:
        """공통 보안 및 캐시 정책을 적용해 응답한다."""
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

        except (BrokenPipeError, ConnectionResetError):
            LOGGER.info("브라우저가 응답 연결을 종료했습니다.")

    def send_json(self, status: int, payload: object) -> None:
        """비정상 실수값을 포함하지 않는 JSON을 전송한다."""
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

    def send_media(self, path: str, query: str) -> None:
        """검증 목록에 등록된 이미지 파일만 제공한다."""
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

    def dispatch_replay(self, params: dict[str, list[str]]) -> object:
        """기존 재생 API와 명시적 반이닝 이동을 처리한다."""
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
                half = query_value(params, "half")

                target = half_boundary(
                    service.standard_path,
                    game_id,
                    boundary,
                    inning,
                    half,
                )

                return add_presentation(
                    service.replay(game_id, target, "stay")
                )
        else:
            if "inning" in params or "half" in params:
                raise ReplayError(
                    "이닝 이동에만 이닝과 초·말 인자를 사용합니다."
                )

            inning = None

        return add_presentation(
            service.replay(game_id, boundary, move, inning)
        )

    def dispatch_records(
        self,
        path: str,
        params: dict[str, list[str]],
    ) -> object:
        """개인 설정이나 M4 추론과 독립적으로 통계를 조회한다."""
        standard = self.server.service.standard_path

        if path == "/api/game-records":
            allow_query(params, {"game_id", "boundary"})

            game_id = query_value(params, "game_id")
            boundary = query_value(params, "boundary")

            if len(game_id) > 64 or len(boundary) > 96:
                raise ReplayError("경기 식별자 길이 오류")

            return game_records(standard, game_id, boundary)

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
        """등록된 API만 기존 경기 서비스에 전달한다."""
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

        if path in (
            "/api/game-records",
            "/api/players",
            "/api/player-record",
        ):
            return self.dispatch_records(path, params)

        raise ReplayError("등록되지 않은 API입니다.", 404)

    def do_GET(self) -> None:
        """같은 출처의 정적 페이지와 조회 API를 처리한다."""
        try:
            port = self.server.server_port

            if self.headers.get("Host") not in (
                f"127.0.0.1:{port}",
                f"localhost:{port}",
            ):
                raise ReplayError("허용되지 않은 로컬 호스트", 403)

            try:
                request = urlsplit(self.path)

            except ValueError as exc:
                raise ReplayError("요청 URL 형식 오류") from exc

            if request.scheme or request.netloc:
                raise ReplayError("지원하지 않는 요청 형식입니다.")

            if request.path in STATIC_FILES:
                if request.query:
                    raise ReplayError("정적 파일 요청 인자 오류")

                filename, content_type = STATIC_FILES[request.path]

                self.send_content(
                    200,
                    content_type,
                    (WEB_ROOT / filename).read_bytes(),
                )
                return

            if request.path.startswith("/media/"):
                self.send_media(request.path, request.query)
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

            except ValueError as exc:
                raise ReplayError(
                    "요청 인자 형식 또는 개수 오류"
                ) from exc

            self.send_json(
                200,
                self.dispatch_api(request.path, params),
            )

        except ReplayError as exc:
            self.send_json(exc.status, {"error": str(exc)})

        except (BrokenPipeError, ConnectionResetError):
            LOGGER.info("브라우저가 요청 연결을 종료했습니다.")

        except (sqlite3.Error, OSError, ValueError, KeyError, TypeError):
            LOGGER.exception("경기 자료 조회 또는 추론 실패")

            self.send_json(
                500,
                {"error": "경기 자료 또는 모델 처리에 실패했습니다. 서버 로그를 확인하세요."},
            )

    def log_message(self, format: str, *args: object) -> None:
        """HTTP 요청 결과를 프로젝트 로깅으로 남긴다."""
        LOGGER.info(format, *args)


def main(argv: Sequence[str] | None = None) -> int:
    """검증된 모델을 로드하고 로컬 웹 서버를 실행한다."""
    parser = argparse.ArgumentParser(
        description="KBO Insight AI 로컬 웹 서비스",
    )

    parser.add_argument("--project-root", type=Path, default=None)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)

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

        media = load_media_catalog(
            settings.project_root / MEDIA_DIRECTORY,
            service.standard_path,
        )

        with ReplayHTTPServer(
            (HOST, args.port),
            service,
            media,
        ) as server:
            LOGGER.info(
                "승인된 M4 로딩 완료: %s",
                service.health(),
            )

            for page in ("", "replay", "players", "settings"):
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

    except (SettingsError, ValueError, OSError, sqlite3.Error):
        LOGGER.exception("웹 서버 시작 실패")
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
