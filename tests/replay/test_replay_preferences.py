"""공통 설정 페이지와 기존 경기 조회 계약의 회귀 위험을 검사한다."""

from html.parser import HTMLParser
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import unittest

from src.replay.data import ReplayService
from tests.replay.test_replay import (
    GAME_ID,
    create_fixture,
    synthetic_asset,
)
from tests.replay.test_replay_acceptance import running_server


TIMEOUT = 5


class PageParser(HTMLParser):
    """HTML의 입력 항목과 정적 자원 연결을 확인한다."""

    def __init__(self) -> None:
        super().__init__()
        self.elements: list[
            tuple[str, dict[str, str | None]]
        ] = []

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        self.elements.append((tag, dict(attrs)))

    def radios(self, name: str) -> list[dict[str, str | None]]:
        """같은 이름을 사용하는 라디오 입력 목록을 반환한다."""
        return [
            attrs
            for tag, attrs in self.elements
            if tag == "input"
            and attrs.get("type") == "radio"
            and attrs.get("name") == name
        ]


class ReplayPreferencesTest(unittest.TestCase):
    """별도 운영 자산 없이 설정 화면의 HTTP 계약을 확인한다."""

    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        root = Path(self.temp.name)

        standard = root / "standard.sqlite3"
        model = root / "model.sqlite3"

        create_fixture(standard, model)

        self.service = ReplayService(
            standard,
            model,
            synthetic_asset(),
        )

    def get_page(
        self,
        base: str,
        path: str,
        content_type: str,
    ) -> str:
        """등록된 정적 자원의 응답과 보안 정책을 검사한다."""
        with urlopen(
            base + path,
            timeout=TIMEOUT,
        ) as response:
            self.assertEqual(response.status, 200)

            self.assertEqual(
                response.headers.get_content_type(),
                content_type,
            )

            self.assertEqual(
                response.headers.get("Cache-Control"),
                "no-store",
            )

            self.assertIn(
                "script-src 'self'",
                response.headers.get(
                    "Content-Security-Policy",
                    "",
                ),
            )

            self.assertIn(
                "style-src 'self'",
                response.headers.get(
                    "Content-Security-Policy",
                    "",
                ),
            )

            return response.read().decode("utf-8")

    def test_settings_page(self) -> None:
        """설정 페이지가 별도의 HTML로 제공되는지 확인한다."""
        with running_server(self.service) as base:
            body = self.get_page(
                base,
                "/settings",
                "text/html",
            )

        self.assertIn(
            'id="preferences-form"',
            body,
        )

        self.assertIn(
            'id="reset-preferences"',
            body,
        )

        self.assertIn(
            'id="preferences-status"',
            body,
        )

        self.assertNotIn(
            'id="game-workspace"',
            body,
        )

        self.assertNotIn(
            'src="/app.js"',
            body,
        )

    def test_preference_options_and_defaults(self) -> None:
        """세 설정 그룹의 허용 항목과 초기 기본값을 검사한다."""
        with running_server(self.service) as base:
            body = self.get_page(
                base,
                "/settings",
                "text/html",
            )

        parser = PageParser()
        parser.feed(body)

        expected = {
            "theme": (
                {"light", "dark", "system"},
                "system",
            ),
            "favoriteTeam": (
                {
                    "none",
                    *(
                        str(team_id)
                        for team_id in range(2001, 2011)
                    ),
                },
                "none",
            ),
            "commentary": (
                {
                    "off",
                    "broadcast",
                    "expert",
                    "data",
                    "beginner",
                },
                "off",
            ),
        }

        for name, (values, default) in expected.items():
            with self.subTest(name=name):
                radios = parser.radios(name)

                self.assertEqual(
                    len(radios),
                    len(values),
                )

                self.assertEqual(
                    {
                        attrs["value"]
                        for attrs in radios
                    },
                    values,
                )

                self.assertEqual(
                    [
                        attrs["value"]
                        for attrs in radios
                        if "checked" in attrs
                    ],
                    [default],
                )

    def test_common_preferences_resources(self) -> None:
        """모든 서비스 페이지에 공통 설정 자원이 연결된다."""
        with running_server(self.service) as base:
            for path in ("/", "/replay", "/settings"):
                with self.subTest(path=path):
                    body = self.get_page(
                        base,
                        path,
                        "text/html",
                    )

                    parser = PageParser()
                    parser.feed(body)

                    scripts = [
                        attrs.get("src")
                        for tag, attrs in parser.elements
                        if tag == "script"
                    ]

                    styles = [
                        attrs.get("href")
                        for tag, attrs in parser.elements
                        if tag == "link"
                        and attrs.get("rel") == "stylesheet"
                    ]

                    links = [
                        attrs.get("href")
                        for tag, attrs in parser.elements
                        if tag == "a"
                    ]

                    self.assertIn("/preferences.js", scripts)
                    self.assertIn("/preferences.css", styles)
                    self.assertIn("/settings", links)

                    # 테마 CSS가 기존 CSS보다 뒤에 있어야 한다.
                    self.assertEqual(
                        styles[-1],
                        "/preferences.css",
                    )

                    if path == "/replay":
                        self.assertLess(
                            scripts.index("/preferences.js"),
                            scripts.index("/app.js"),
                        )

    def test_replay_preferred_team_picker(self) -> None:
        """선호 팀 자동 선택 대상과 실제 팀 목록을 확인한다."""
        with running_server(self.service) as base:
            body = self.get_page(
                base,
                "/replay",
                "text/html",
            )

        parser = PageParser()
        parser.feed(body)

        fields = [
            attrs
            for tag, attrs in parser.elements
            if tag == "fieldset"
            and "data-preferred-team-picker" in attrs
        ]

        self.assertEqual(len(fields), 1)
        self.assertEqual(fields[0].get("id"), "team-field")
        self.assertIn("disabled", fields[0])

        buttons = [
            attrs
            for tag, attrs in parser.elements
            if tag == "button"
            and "team-button" in (
                attrs.get("class") or ""
            ).split()
        ]

        self.assertEqual(len(buttons), 10)

        self.assertEqual(
            {
                button.get("data-team")
                for button in buttons
            },
            {
                str(team_id)
                for team_id in range(2001, 2011)
            },
        )

    def test_new_static_resources(self) -> None:
        """신규 CSS와 JavaScript를 기존 서버에서 제공한다."""
        with running_server(self.service) as base:
            css = self.get_page(
                base,
                "/preferences.css",
                "text/css",
            )

            script = self.get_page(
                base,
                "/preferences.js",
                "text/javascript",
            )

        self.assertIn(
            '[data-theme="dark"]',
            css,
        )

        self.assertIn(
            "kbo_preferences_v1",
            script,
        )

        self.assertIn(
            "SameSite=Lax",
            script,
        )

    def test_settings_query_rejected(self) -> None:
        """설정 페이지에서 임의 쿼리 입력을 허용하지 않는다."""
        with running_server(self.service) as base:
            with self.assertRaises(HTTPError) as error:
                urlopen(
                    base + "/settings?theme=invalid",
                    timeout=TIMEOUT,
                )

        self.assertEqual(error.exception.code, 400)

    def test_preferences_cookie_does_not_change_replay(self) -> None:
        """브라우저 개인 설정이 경기·모델 응답에 영향을 주지 않는다."""
        query = urlencode({
            "game_id": GAME_ID,
            "boundary": f"{GAME_ID}:1",
        })

        with running_server(self.service) as base:
            url = f"{base}/api/replay?{query}"

            with urlopen(
                url,
                timeout=TIMEOUT,
            ) as response:
                original = json.load(response)

            request = Request(
                url,
                headers={
                    "Cookie": "kbo_preferences_v1=invalid",
                },
            )

            with urlopen(
                request,
                timeout=TIMEOUT,
            ) as response:
                with_cookie = json.load(response)

        self.assertEqual(original, with_cookie)


if __name__ == "__main__":
    unittest.main()