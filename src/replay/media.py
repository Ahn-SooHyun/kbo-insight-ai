"""사용 근거가 확인된 로컬 구단 및 선수 이미지 자료를 제공한다."""

from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
import logging
from pathlib import Path
import re
from urllib.parse import urlsplit

from .data import SEASONS, TEAM_NAMES, open_readonly


LOGGER = logging.getLogger(__name__)

MANIFEST_NAME = "manifest.json"
MAX_MANIFEST_BYTES = 2 * 1024 * 1024
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_ASSETS = 10000

ASSET_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,96}")
FILE_NAME_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,128}\.(png|jpg|jpeg|webp)")
SHA_PATTERN = re.compile(r"[a-f0-9]{64}")

MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}

MEDIA_KINDS = {"logo", "profile", "game"}


@dataclass(frozen=True, slots=True)
class MediaAsset:
    """검증된 이미지의 저장 위치와 출처 정보를 보관한다."""

    asset_id: str
    kind: str
    team_id: int
    player_id: str | None
    season: int | None
    name: str | None
    root: Path
    filename: str
    digest: str
    content_type: str
    source_url: str
    credit: str
    rights: str
    identity_source: str | None

    def public(self) -> dict[str, object]:
        """브라우저에 필요한 식별자와 출처만 공개한다."""
        return {
            "id": self.asset_id,
            "kind": self.kind,
            "team_id": self.team_id,
            "player_id": self.player_id,
            "season": self.season,
            "name": self.name,
            "url": f"/media/{self.asset_id}",
            "source_url": self.source_url,
            "credit": self.credit,
            "rights": self.rights,
        }


def read_limited(path: Path, limit: int) -> bytes:
    """과도하게 큰 파일의 메모리 로딩을 방지한다."""
    with path.open("rb") as file:
        content = file.read(limit + 1)

    if len(content) > limit:
        raise ValueError("이미지 자료의 허용 크기를 초과했습니다.")

    return content


def valid_image_header(content: bytes, content_type: str) -> bool:
    """지원하는 래스터 이미지의 기본 파일 형식을 검사한다."""
    if content_type == "image/png":
        return content.startswith(b"\x89PNG\r\n\x1a\n")

    if content_type == "image/jpeg":
        return (
            content.startswith(b"\xff\xd8\xff")
            and content.endswith(b"\xff\xd9")
        )

    if content_type == "image/webp":
        return (
            len(content) >= 12
            and content[:4] == b"RIFF"
            and content[8:12] == b"WEBP"
        )

    return False


def required_text(
    raw: dict[str, object],
    key: str,
    limit: int = 1000,
) -> str:
    """필수 메타데이터의 타입과 길이를 검사한다."""
    value = raw.get(key)

    if not isinstance(value, str):
        raise ValueError(f"이미지 메타데이터 누락: {key}")

    value = value.strip()

    if not value or len(value) > limit:
        raise ValueError(f"이미지 메타데이터 형식 오류: {key}")

    return value


def source_url(raw: dict[str, object], key: str) -> str:
    """출처 링크를 안전한 HTTPS 주소로 제한한다."""
    value = required_text(raw, key, 2048)
    parsed = urlsplit(value)

    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or any(character.isspace() for character in value)
    ):
        raise ValueError(f"이미지 출처 URL 형식 오류: {key}")

    return value


def read_asset(asset: MediaAsset) -> bytes:
    """등록된 이미지 한 개만 읽고 파일 해시를 다시 확인한다."""
    root = asset.root.resolve(strict=True)

    path = (root / asset.filename).resolve(strict=True)

    if (
        not path.is_relative_to(root)
        or not path.is_file()
    ):
        raise ValueError("허용된 이미지 저장 경로가 아닙니다.")

    content = read_limited(path, MAX_IMAGE_BYTES)

    if sha256(content).hexdigest() != asset.digest:
        raise ValueError("등록된 이미지의 SHA-256이 일치하지 않습니다.")

    if not valid_image_header(content, asset.content_type):
        raise ValueError("지원하지 않거나 손상된 이미지 형식입니다.")

    return content


def parse_asset(
    root: Path,
    raw: dict[str, object],
) -> MediaAsset:
    """이미지 목록의 한 항목을 검사하고 안전한 자료로 변환한다."""
    asset_id = required_text(raw, "id", 96)
    kind = required_text(raw, "kind", 16)
    filename = required_text(raw, "filename", 140)
    digest = required_text(raw, "sha256", 64)
    team_id = raw.get("team_id")
    season = raw.get("season")

    if ASSET_ID_PATTERN.fullmatch(asset_id) is None:
        raise ValueError("이미지 식별자 형식 오류")

    if kind not in MEDIA_KINDS:
        raise ValueError("지원하지 않는 이미지 유형입니다.")

    if (
        type(team_id) is not int
        or team_id not in TEAM_NAMES
    ):
        raise ValueError("지원하지 않는 팀 식별자입니다.")

    if season is not None and (
        type(season) is not int
        or season not in SEASONS
    ):
        raise ValueError("지원하지 않는 이미지 시즌입니다.")

    if FILE_NAME_PATTERN.fullmatch(filename) is None:
        raise ValueError("이미지 파일명 형식 오류")

    if SHA_PATTERN.fullmatch(digest) is None:
        raise ValueError("이미지 SHA-256 형식 오류")

    player_id = None
    name = None
    identity_source = None

    if kind == "logo":
        if raw.get("player_id") is not None:
            raise ValueError("구단 로고에 선수 ID를 지정할 수 없습니다.")
    else:
        if season is None:
            raise ValueError("선수 이미지의 촬영 시즌이 필요합니다.")

        player_id = required_text(raw, "player_id", 128)
        name = required_text(raw, "name", 128)
        identity_source = source_url(raw, "identity_source")

    content_type = MEDIA_TYPES[Path(filename).suffix]

    asset = MediaAsset(
        asset_id=asset_id,
        kind=kind,
        team_id=team_id,
        player_id=player_id,
        season=season,
        name=name,
        root=root,
        filename=filename,
        digest=digest,
        content_type=content_type,
        source_url=source_url(raw, "source_url"),
        credit=required_text(raw, "credit"),
        rights=required_text(raw, "rights"),
        identity_source=identity_source,
    )

    read_asset(asset)

    return asset


def load_media_catalog(
    root: Path,
    standard_path: Path,
) -> dict[str, MediaAsset]:
    """사용 가능한 이미지와 선수 식별 근거를 시작 시 검증한다.

    이미지 자료는 선택적 자원이다. 누락되거나 검증에 실패하더라도
    기존 경기 재생 및 모델 추론을 중단시키지 않는다.
    """
    manifest = root / MANIFEST_NAME

    if not manifest.is_file():
        LOGGER.info(
            "선택적 이미지 목록 없음: 구단 이름과 기본 실루엣을 사용합니다."
        )
        return {}

    try:
        root = root.resolve(strict=True)
        manifest = manifest.resolve(strict=True)

        if not manifest.is_relative_to(root):
            raise ValueError("허용된 이미지 목록 경로가 아닙니다.")

        content = read_limited(
            manifest,
            MAX_MANIFEST_BYTES,
        )

        payload = json.loads(content.decode("utf-8"))

        if not isinstance(payload, dict):
            raise ValueError("이미지 목록은 JSON 객체여야 합니다.")

        if payload.get("version") != 1:
            raise ValueError("지원하지 않는 이미지 목록 버전입니다.")

        rows = payload.get("assets")

        if (
            not isinstance(rows, list)
            or len(rows) > MAX_ASSETS
        ):
            raise ValueError("이미지 목록의 형식 또는 개수 오류")

    except (OSError, UnicodeError, ValueError, TypeError):
        LOGGER.warning(
            "이미지 목록 검증 실패: 이미지 기능을 비활성화합니다.",
            exc_info=True,
        )
        return {}

    catalog: dict[str, MediaAsset] = {}
    seen: set[str] = set()

    try:
        with closing(open_readonly(standard_path)) as db:
            identities = {
                (row["player_id"], row["team_id"], row["season"]): row["name"]
                for row in db.execute(
                    """
                    SELECT player_id, team_id, season, MIN(name) AS name
                    FROM player_observations
                    GROUP BY player_id, team_id, season
                    HAVING COUNT(DISTINCT name) = 1
                    """
                )
            }

        for raw in rows:
            if not isinstance(raw, dict):
                LOGGER.warning("이미지 항목의 형식이 올바르지 않습니다.")
                continue

            raw_id = raw.get("id")

            if isinstance(raw_id, str):
                if raw_id in seen:
                    catalog.pop(raw_id, None)

                    LOGGER.warning(
                        "중복 이미지 식별자를 제외합니다: %s",
                        raw_id,
                    )
                    continue

                seen.add(raw_id)

            try:
                asset = parse_asset(root, raw)

                if asset.player_id is not None:
                    identity = (
                        asset.player_id,
                        asset.team_id,
                        asset.season,
                    )

                    if identities.get(identity) != asset.name:
                        raise ValueError(
                            "표준 자료의 선수·팀·시즌 이름과 일치하지 않습니다."
                        )

                catalog[asset.asset_id] = asset

            except (OSError, ValueError, TypeError):
                LOGGER.warning(
                    "이미지 검증 실패로 제외: %r",
                    raw_id,
                    exc_info=True,
                )

    except Exception as exc:
        # 선택적 이미지 때문에 승인된 경기 조회 기능을 중단하지 않는다.
        LOGGER.warning(
            "이미지 식별 자료 조회 실패: %s",
            type(exc).__name__,
            exc_info=True,
        )
        return {}

    LOGGER.info(
        "검증된 이미지 %d개 / 등록 항목 %d개",
        len(catalog),
        len(rows),
    )

    return catalog
