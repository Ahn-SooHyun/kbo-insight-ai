"""공통 설정 페이지와 경기·선수 조회 화면 계약을 검사한다."""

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

SERVICE_PAGES = (
    "/",
    "/replay",
    "/players",
    "/settings",
)

COMMON_STYLES = (
    "/style.css",
    "/site.css",
    "/broadcast.css",
    "/preferences.css",
)

TEAM_IDS = {
    str(team_id)
    for team_id in range(2001, 2011)
}


class PageParser(HTMLParser):
    """HTML 입력 항목과 정적 자원 연결을 확인한다."""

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

    def ids(self) -> list[str]:
        """페이지의 ID 목록을 반환한다."""
        return [
            attrs["id"]
            for _, attrs in self.elements
            if attrs.get("id") is not None
        ]


class ReplayPreferencesTest(unittest.TestCase):
    """운영 자산에 의존하지 않고 정적 화면과 HTTP 계약을 검사한다."""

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
        """정적 자원의 HTTP 응답과 보안 정책을 검사한다."""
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

            policy = response.headers.get(
                "Content-Security-Policy",
                "",
            )

            self.assertIn("script-src 'self'", policy)
            self.assertIn("style-src 'self'", policy)

            return response.read().decode("utf-8")

    def parse_page(self, base: str, path: str) -> PageParser:
        """HTML을 읽고 페이지 구조를 반환한다."""
        parser = PageParser()

        parser.feed(
            self.get_page(base, path, "text/html"),
        )

        return parser

    def test_settings_page(self) -> None:
        """설정 페이지는 경기 재생 스크립트와 독립적이다."""
        with running_server(self.service) as base:
            body = self.get_page(
                base,
                "/settings",
                "text/html",
            )

        self.assertIn('id="preferences-form"', body)
        self.assertIn('id="reset-preferences"', body)
        self.assertIn('id="preferences-status"', body)
        self.assertNotIn('type="submit"', body)

        self.assertNotIn('id="game-workspace"', body)
        self.assertNotIn('src="/app.js"', body)
        self.assertNotIn('src="/records.js"', body)

    def test_preference_options_and_defaults(self) -> None:
        """세 설정 그룹의 허용값과 기본값을 검사한다."""
        with running_server(self.service) as base:
            parser = self.parse_page(base, "/settings")

        expected = {
            "theme": (
                {"light", "dark", "system"},
                "system",
            ),
            "favoriteTeam": (
                {"none", *TEAM_IDS},
                "none",
            ),
            "commentary": (
                {
                    "off",
                    "broadcast",
                    "data",
                },
                "off",
            ),
            "commentaryCrew": ({"sbs", "player"}, "sbs"),
        }

        for name, (values, default) in expected.items():
            with self.subTest(name=name):
                radios = parser.radios(name)

                self.assertEqual(len(radios), len(values))

                self.assertEqual(
                    {attrs["value"] for attrs in radios},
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
        """기본 CSS·설정 CSS·기능 CSS의 실제 계층을 검사한다."""
        with running_server(self.service) as base:
            for path in SERVICE_PAGES:
                with self.subTest(path=path):
                    parser = self.parse_page(base, path)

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

                    # 기본 CSS 이후 테마 변수를 선언하고,
                    # 기록 화면만 해당 변수를 사용하는 기록 CSS를 연결한다.
                    expected_styles = list(COMMON_STYLES)

                    if path in ("/replay", "/players"):
                        expected_styles.append("/records.css")

                    self.assertEqual(styles, expected_styles)

                    self.assertEqual(
                        scripts.count("/preferences.js"),
                        1,
                    )

                    self.assertIn("/settings", links)

                    if path == "/replay":
                        self.assertEqual(
                            scripts,
                            [
                                "/preferences.js",
                                "/records.js",
                                "/predictions.js",
                                "/app.js",
                            ],
                        )

                    elif path == "/players":
                        self.assertEqual(
                            scripts,
                            [
                                "/preferences.js",
                                "/predictions.js",
                                "/records.js",
                            ],
                        )

                    else:
                        self.assertEqual(
                            scripts,
                            ["/preferences.js"],
                        )

    def test_replay_preferred_team_picker(self) -> None:
        """선호 팀 자동 선택 필드와 팀 ID를 검사한다."""
        with running_server(self.service) as base:
            parser = self.parse_page(base, "/replay")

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
            TEAM_IDS,
        )

    def test_unique_page_ids(self) -> None:
        """동일 페이지에서 중복 ID로 이벤트 연결이 깨지지 않게 한다."""
        with running_server(self.service) as base:
            for path in SERVICE_PAGES:
                with self.subTest(path=path):
                    parser = self.parse_page(base, path)
                    ids = parser.ids()

                    self.assertEqual(
                        len(ids),
                        len(set(ids)),
                    )

    def test_player_record_controls(self) -> None:
        """선수 검색, 기간 선택, 그래프 및 기록 표가 존재한다."""
        with running_server(self.service) as base:
            parser = self.parse_page(base, "/players")

        expected = {
            "player-team-grid",
            "player-role",
            "player-search",
            "player-select",
            "player-detail",
            "record-period",
            "record-year",
            "record-month",
            "record-scope",
            "record-metric",
            "record-metrics",
            "record-chart",
            "record-table",
            "record-coverage",
        }

        self.assertTrue(
            expected.issubset(set(parser.ids())),
        )

        role = next(
            attrs
            for tag, attrs in parser.elements
            if tag == "select"
            and attrs.get("id") == "player-role"
        )

        self.assertIn("disabled", role)

    def test_game_record_controls(self) -> None:
        """경기별 기록 전환과 관측 선수 표시 영역을 검사한다."""
        with running_server(self.service) as base:
            parser = self.parse_page(base, "/replay")

        ids = set(parser.ids())

        expected = {
            "field-batter",
            "field-pitcher",
            "field-runner1",
            "field-runner2",
            "field-runner3",
            "game-records-status",
            "away-record-head",
            "home-record-head",
            "away-pa-history",
            "home-pa-history",
        }

        self.assertTrue(expected.issubset(ids))

        role_buttons = [
            (
                attrs.get("data-record-side"),
                attrs.get("data-record-role"),
            )
            for tag, attrs in parser.elements
            if tag == "button"
            and "data-record-side" in attrs
        ]

        self.assertCountEqual(
            role_buttons,
            [
                ("away", "hitter"),
                ("away", "pitcher"),
                ("home", "hitter"),
                ("home", "pitcher"),
            ],
        )

        self.assertNotIn("away-lineup", ids)
        self.assertNotIn("home-lineup", ids)

    def test_new_static_resources(self) -> None:
        """설정과 기록용 정적 자원을 동일 서버에서 제공한다."""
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

            records_css = self.get_page(
                base,
                "/records.css",
                "text/css",
            )

            records_script = self.get_page(
                base,
                "/records.js",
                "text/javascript",
            )

        self.assertIn('[data-theme="dark"]', css)
        self.assertIn("kbo_preferences_v1", script)
        self.assertIn("SameSite=Lax", script)
        self.assertIn("/players", script)

        self.assertIn("var(--preference-surface)", records_css)
        self.assertIn("/api/player-record", records_script)
        self.assertIn("/api/game-records", records_script)

    def test_settings_query_rejected(self) -> None:
        """정적 설정 페이지는 임의 쿼리를 허용하지 않는다."""
        with running_server(self.service) as base:
            with self.assertRaises(HTTPError) as error:
                urlopen(
                    base + "/settings?theme=invalid",
                    timeout=TIMEOUT,
                )

        self.assertEqual(error.exception.code, 400)

    def test_preferences_cookie_does_not_change_replay(self) -> None:
        """브라우저 설정과 M4 응답은 독립적으로 관리한다."""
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