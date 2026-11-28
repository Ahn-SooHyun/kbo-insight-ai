"""선택적 이미지 자료의 식별·무결성 및 HTTP 제공을 검증한다."""

from base64 import b64decode
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from collections.abc import Iterator
from urllib.error import HTTPError
from urllib.request import urlopen
import unittest

from src.replay.__main__ import ReplayHTTPServer
from src.replay.data import ReplayService
from src.replay.media import (
    MediaAsset,
    load_media_catalog,
    read_asset,
)
from tests.replay.test_replay import synthetic_asset
from tests.replay.test_replay_records import (
    AWAY,
    HITTER,
    OTHER,
    create_records_fixture,
)


TIMEOUT = 5

# 외부 저작물에 의존하지 않는 합성 PNG 테스트 자료.
TEST_PNG = b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCA"
    "AAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="
)


@contextmanager
def media_server(
    service: ReplayService,
    catalog: dict[str, MediaAsset],
) -> Iterator[str]:
    """임시 포트에서 이미지 기능이 포함된 서버를 실행한다."""
    with ReplayHTTPServer(
        ("127.0.0.1", 0),
        service,
        catalog,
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
            thread.join(timeout=TIMEOUT)


class ReplayMediaTest(unittest.TestCase):
    """운영 DB 및 실제 저작물 없이 이미지 계약을 확인한다."""

    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.root = Path(self.temp.name)
        self.standard = self.root / "standard.sqlite3"
        self.media = self.root / "media"

        self.media.mkdir()

        create_records_fixture(self.standard)

        self.image = self.media / "sample.png"
        self.image.write_bytes(TEST_PNG)

        self.service = ReplayService(
            self.standard,
            self.standard,
            synthetic_asset(),
        )

    def logo(self, **changes: object) -> dict[str, object]:
        """테스트용 구단 이미지 등록 항목을 만든다."""
        return {
            "id": "team-test",
            "kind": "logo",
            "team_id": AWAY,
            "season": None,
            "filename": self.image.name,
            "sha256": sha256(TEST_PNG).hexdigest(),
            "source_url": "https://example.invalid/logo",
            "credit": "Synthetic test",
            "rights": "Synthetic test fixture",
            **changes,
        }

    def photo(self, **changes: object) -> dict[str, object]:
        """테스트용 선수 이미지 등록 항목을 만든다."""
        return self.logo(
            **{
                "id": "player-test",
                "kind": "profile",
                "player_id": HITTER,
                "season": 2025,
                "name": "합성타자",
                "source_url": "https://example.invalid/photo",
                "identity_source": "https://example.invalid/player",
                **changes,
            },
        )

    def manifest(self, *assets: dict[str, object]) -> None:
        """임시 이미지 등록 목록을 작성한다."""
        path = self.media / "manifest.json"

        path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "assets": list(assets),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    def load(self) -> dict[str, MediaAsset]:
        """임시 자료를 기존 승인 스키마와 대조한다."""
        return load_media_catalog(
            self.media,
            self.standard,
        )

    def test_missing_manifest_is_optional(self) -> None:
        """이미지가 없어도 기존 기능을 사용할 수 있다."""
        self.assertEqual(self.load(), {})

    def test_valid_logo_and_player_photo(self) -> None:
        """정상 이미지와 일치하는 선수 식별 정보를 채택한다."""
        self.manifest(
            self.logo(),
            self.photo(),
        )

        catalog = self.load()

        self.assertEqual(
            set(catalog),
            {"team-test", "player-test"},
        )

        self.assertEqual(
            read_asset(catalog["team-test"]),
            TEST_PNG,
        )

        self.assertEqual(
            catalog["player-test"].player_id,
            HITTER,
        )

        self.assertEqual(
            catalog["player-test"].season,
            2025,
        )

    def test_game_photo_supported(self) -> None:
        """프로필 외 참고 경기 사진도 별도 유형으로 지원한다."""
        self.manifest(
            self.photo(
                kind="game",
                id="player-game-test",
            ),
        )

        catalog = self.load()

        self.assertEqual(
            catalog["player-game-test"].kind,
            "game",
        )

    def test_wrong_player_identity(self) -> None:
        """같은 선수 ID라도 잘못된 이름의 사진은 제외한다."""
        self.manifest(
            self.photo(name="다른선수"),
        )

        self.assertEqual(self.load(), {})

    def test_wrong_player_team(self) -> None:
        """관측되지 않은 소속팀의 사진은 제외한다."""
        self.manifest(
            self.photo(team_id=OTHER),
        )

        self.assertEqual(self.load(), {})

    def test_photo_requires_season(self) -> None:
        """촬영 시즌이 누락된 선수 사진은 사용하지 않는다."""
        self.manifest(
            self.photo(season=None),
        )

        self.assertEqual(self.load(), {})

    def test_missing_rights_information(self) -> None:
        """사용 근거가 기재되지 않은 항목을 제외한다."""
        self.manifest(
            self.logo(rights=""),
        )

        self.assertEqual(self.load(), {})

    def test_wrong_digest(self) -> None:
        """등록 해시와 다른 이미지의 제공을 차단한다."""
        self.manifest(
            self.logo(sha256="0" * 64),
        )

        self.assertEqual(self.load(), {})

    def test_unapproved_file_extension(self) -> None:
        """임의 SVG나 실행 파일을 이미지로 제공하지 않는다."""
        self.manifest(
            self.logo(filename="script.svg"),
        )

        self.assertEqual(self.load(), {})

    def test_invalid_image_header(self) -> None:
        """확장자와 해시만 맞는 일반 문서를 이미지로 제공하지 않는다."""
        content = b"<html>not an image</html>"

        self.image.write_bytes(content)

        self.manifest(
            self.logo(
                sha256=sha256(content).hexdigest(),
            ),
        )

        self.assertEqual(self.load(), {})

    def test_path_traversal_rejected(self) -> None:
        """이미지 폴더 외부 경로를 등록하지 않는다."""
        self.manifest(
            self.logo(filename="../standard.sqlite3"),
        )

        self.assertEqual(self.load(), {})

    def test_duplicate_asset_id(self) -> None:
        """중복 이미지 식별자의 임의 덮어쓰기를 차단한다."""
        self.manifest(
            self.logo(),
            self.logo(),
        )

        self.assertEqual(self.load(), {})

    def test_invalid_source_url(self) -> None:
        """이미지 출처 링크에 실행 가능한 URL을 허용하지 않는다."""
        self.manifest(
            self.logo(source_url="javascript:alert(1)"),
        )

        self.assertEqual(self.load(), {})

    def test_invalid_manifest(self) -> None:
        """손상된 선택적 이미지 목록으로 서버가 중단되지 않는다."""
        (self.media / "manifest.json").write_text(
            "{invalid",
            encoding="utf-8",
        )

        self.assertEqual(self.load(), {})

    def test_changed_file_rejected_after_loading(self) -> None:
        """서버 시작 이후 변경된 파일도 다시 검증한다."""
        self.manifest(self.logo())

        catalog = self.load()

        self.image.write_bytes(
            TEST_PNG + b"changed",
        )

        with self.assertRaises(ValueError):
            read_asset(catalog["team-test"])

    def test_public_metadata_and_image_http(self) -> None:
        """공개 목록 및 이미지 요청의 동일 출처 정책을 확인한다."""
        self.manifest(
            self.logo(),
            self.photo(),
        )

        catalog = self.load()

        with media_server(self.service, catalog) as base:
            with urlopen(
                base + "/api/media",
                timeout=TIMEOUT,
            ) as response:
                payload = json.load(response)

                self.assertEqual(response.status, 200)
                self.assertEqual(payload["version"], 1)
                self.assertEqual(len(payload["assets"]), 2)

            for item in payload["assets"]:
                self.assertIn("source_url", item)
                self.assertIn("rights", item)
                self.assertNotIn("root", item)
                self.assertNotIn("filename", item)

            with urlopen(
                base + "/media/team-test",
                timeout=TIMEOUT,
            ) as response:
                self.assertEqual(response.status, 200)

                self.assertEqual(
                    response.headers.get_content_type(),
                    "image/png",
                )

                self.assertEqual(
                    response.headers.get("X-Content-Type-Options"),
                    "nosniff",
                )

                self.assertIn(
                    "img-src 'self'",
                    response.headers.get(
                        "Content-Security-Policy",
                        "",
                    ),
                )

                self.assertEqual(
                    response.read(),
                    TEST_PNG,
                )

    def test_unregistered_http_image(self) -> None:
        """허용되지 않은 경로와 등록되지 않은 이미지는 거부한다."""
        with media_server(self.service, {}) as base:
            for path in (
                "/media/unknown",
                "/media/%2e%2e",
                "/media/../standard.sqlite3",
            ):
                with self.subTest(path=path):
                    with self.assertRaises(HTTPError) as error:
                        urlopen(
                            base + path,
                            timeout=TIMEOUT,
                        )

                    self.assertEqual(
                        error.exception.code,
                        404,
                    )

    def test_image_query_rejected(self) -> None:
        """이미지 경로에서 임의 요청 인자를 받지 않는다."""
        self.manifest(self.logo())

        with media_server(self.service, self.load()) as base:
            with self.assertRaises(HTTPError) as error:
                urlopen(
                    base + "/media/team-test?file=other",
                    timeout=TIMEOUT,
                )

            self.assertEqual(error.exception.code, 400)

    def test_empty_media_does_not_change_service(self) -> None:
        """이미지 미등록 상태에서도 네 개의 기존 페이지를 제공한다."""
        with media_server(self.service, {}) as base:
            with urlopen(
                base + "/api/media",
                timeout=TIMEOUT,
            ) as response:
                data = json.load(response)

                self.assertEqual(data["assets"], [])

            for path in ("/", "/replay", "/players", "/settings"):
                with self.subTest(path=path):
                    with urlopen(
                        base + path,
                        timeout=TIMEOUT,
                    ) as response:
                        self.assertEqual(response.status, 200)


if __name__ == "__main__":
    unittest.main()
