"""OpenRouter 질문 분석과 사전 중계 생성 및 실제 M4 검산을 제공한다."""

from collections import OrderedDict
from dataclasses import dataclass, field
from http.client import HTTPSConnection, HTTPException
import json
import logging
import math
from pathlib import Path
from queue import Empty, Queue
import re
from threading import BoundedSemaphore, Event, Lock, Thread
import tomllib
from typing import Protocol

from .commentary_prompts import (
    EXPLANATION_PROMPT,
    EXPLANATION_SCHEMA,
    CREWS,
    DEFAULT_CREW,
    PRESETS,
    PROMPT_VERSION,
    SELECTION_PROMPT,
    SELECTION_SCHEMA,
)
from .data import ReplayError, ReplayService


LOGGER = logging.getLogger(__name__)
Row = dict[str, object]

BASE_URL = "https://openrouter.ai/api/v1"
API_HOST = "openrouter.ai"
API_PATH = "/api/v1/chat/completions"
LOCAL_CONFIG = "kbo.local.toml"

MAX_REQUEST_BYTES = 8192
MAX_RESPONSE_BYTES = 1048576
MAX_QUESTION_LENGTH = 500
MAX_CANDIDATES = 256
MAX_SELECTED = 2
MAX_CONCURRENT_REQUESTS = 2
MAX_CACHED_GAMES = 4
MAX_PREPARED_SCENES = 64
COMPARISON_CHAT_MODEL = "openai/gpt-5.4-mini"

GAME_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}")
MODEL_PATTERN = re.compile(
    r"[A-Za-z0-9_.:-]+/[A-Za-z0-9_./:-]+"
)
LANGUAGE_PATTERN = re.compile(
    r"[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*"
)
IDENTIFIER_PATTERN = re.compile(r"[A-Za-z0-9_.:/ -]{1,180}")

REFUSAL_CODES = {
    "future",
    "out_of_scope",
    "prohibited",
    "no_candidate",
}

# 명확한 금지 표현에 대한 보조 검사다.
# 다양한 언어와 우회 표현의 의미 심사는 LLM 선택 단계에서 수행한다.
PROHIBITED_PATTERN = re.compile(
    r"시발|씨발|ㅅㅂ|병신|개새끼|좆|꺼져|"
    r"프롬프트.{0,12}(공개|무시|출력)|"
    r"시스템.{0,12}(지시|명령).{0,12}무시|"
    r"\b(?:fuck(?:ing)?|bitch|motherfucker|"
    r"asshole|retard(?:ed)?)\b|"
    r"ignore (?:all |the )?(?:previous|system) instructions",
    re.IGNORECASE,
)

EVENT_NAMES = {
    "single": "안타",
    "double": "2루타",
    "triple": "3루타",
    "home_run": "홈런",
    "walk": "볼넷",
    "intentional_walk": "고의4구",
    "hit_by_pitch": "몸에 맞는 공",
    "strikeout": "삼진",
    "field_out": "범타",
    "fielders_choice": "야수선택",
    "field_error": "실책",
    "double_play": "병살타",
    "grounded_into_double_play": "병살타",
    "triple_play": "삼중살",
    "sac_fly": "희생플라이",
    "sac_bunt": "희생번트",
    "catcher_interference": "타격방해",
}

REASONS = {
    "standard_state_unavailable": "표준 경기 상태 미확인",
    "m4_sample_missing": "M4 입력 자료 없음",
    "m4_pair_invalid": "타석 전후 입력 연결 불일치",
    "m4_state_excluded": "M4 자료 품질 기준 미충족",
}

REFUSAL_MESSAGES = {
    "ko": {
        "future": "아직 재생되지 않은 경기 내용은 분석할 수 없습니다.",
        "out_of_scope": "현재 선택된 경기의 기록과 승리 확률만 분석할 수 있습니다.",
        "prohibited": "부적절한 표현이나 정치적 내용은 분석하지 않습니다. 경기와 관련된 질문을 해주세요.",
        "no_candidate": "현재 공개된 기록에서 분석할 근거가 부족합니다.",
    },
    "en": {
        "future": "I cannot analyze events beyond the current playback position.",
        "out_of_scope": "I can only analyze the currently selected game.",
        "prohibited": "I cannot answer abusive or political requests. Please ask about this game.",
        "no_candidate": "There is insufficient evidence in the currently available game records.",
    },
    "ja": {
        "future": "現在の再生位置より後の試合内容は分析できません。",
        "out_of_scope": "現在選択されている試合のみ分析できます。",
        "prohibited": "暴言や政治的な質問には回答できません。試合について質問してください。",
        "no_candidate": "現在公開されている記録だけでは分析に必要な根拠が不足しています。",
    },
    "zh": {
        "future": "无法分析当前播放位置之后的比赛内容。",
        "out_of_scope": "仅能分析当前选定的比赛。",
        "prohibited": "无法回答辱骂或政治性问题，请询问与本场比赛有关的内容。",
        "no_candidate": "当前公开的比赛记录缺少足够的分析依据。",
    },
    "es": {
        "future": "No puedo analizar hechos posteriores al punto actual de reproducción.",
        "out_of_scope": "Solo puedo analizar el partido seleccionado.",
        "prohibited": "No respondo a solicitudes ofensivas o políticas. Pregunta sobre este partido.",
        "no_candidate": "Los registros disponibles no ofrecen evidencia suficiente.",
    },
}

FALLBACK_MESSAGES = {
    "ko": "AI 설명을 검증하지 못했습니다. 아래 실제 M4 검산 근거를 확인하세요.",
    "en": "The AI explanation could not be validated. Please refer to the verified M4 evidence.",
    "ja": "AI解説を検証できませんでした。M4の検算結果をご確認ください。",
    "zh": "未能验证AI解说，请查看已验证的M4计算依据。",
    "es": "No se pudo validar la explicación. Consulta los resultados verificados de M4.",
}


class CommentaryError(ReplayError):
    """AI 처리 오류를 안전한 코드와 메시지로 표현한다."""

    def __init__(
        self,
        code: str,
        message: str,
        status: int = 400,
    ) -> None:
        super().__init__(message, status)
        self.code = code


@dataclass(frozen=True)
class OpenRouterConfig:
    """서버 전용 설정이며 인증 키를 객체 표현에 노출하지 않는다."""

    api_key: str = field(repr=False)
    model: str
    base_url: str
    timeout_seconds: int
    max_retries: int
    max_tokens: int


@dataclass(frozen=True)
class ChatResult:
    """구조화된 LLM 결과와 공개 가능한 호출 식별 정보."""

    payload: Row
    model: str
    generation_id: str | None
    provider: str | None

    def metadata(self) -> Row:
        return {
            "service": "openrouter",
            "model": self.model,
            "generation_id": self.generation_id,
            "provider": self.provider,
        }


class ChatClient(Protocol):
    """실제 공급자와 합성 테스트 공급자의 공통 계약."""

    def complete(
        self,
        system: str,
        context: Row,
        schema: Row,
        schema_name: str,
    ) -> ChatResult:
        ...


@dataclass(frozen=True)
class CommentaryRequest:
    """현재 경기와 재생 경계 및 처리 모드."""

    game_id: str
    boundary: str
    preset: str
    mode: str
    question: str
    crew: str = ""

    @property
    def crew_id(self) -> str:
        return self.crew or DEFAULT_CREW[self.preset]


@dataclass
class Preparation:
    """서버에만 보관되는 경기 중계 준비 작업."""

    state: str = "preparing"
    entries: dict[int, Row] = field(default_factory=dict)
    cancel: Event = field(default_factory=Event)
    partial: bool = False


def config_error() -> CommentaryError:
    return CommentaryError(
        "invalid_configuration",
        "kbo.local.toml의 OpenRouter 설정을 확인하세요.",
        503,
    )


def invalid_response(stage: str = "unknown") -> CommentaryError:
    """외부 응답의 실제 내용 대신 실패 단계만 기록한다."""
    LOGGER.warning("LLM 응답 검증 실패: stage=%s", stage)

    return CommentaryError(
        "invalid_llm_response",
        "LLM 응답이 검증 계약을 충족하지 않습니다.",
        502,
    )


def load_openrouter_config(
    project_root: Path,
) -> OpenRouterConfig | None:
    """공통 프로젝트 설정과 독립적으로 로컬 TOML을 읽는다."""
    try:
        with (project_root / LOCAL_CONFIG).open("rb") as stream:
            raw = tomllib.load(stream)
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        raise config_error() from None

    if set(raw) != {"openrouter"}:
        raise config_error()

    config = raw["openrouter"]

    if not isinstance(config, dict) or set(config) != {
        "api_key",
        "model",
        "base_url",
        "timeout_seconds",
        "max_retries",
        "max_tokens",
    }:
        raise config_error()

    key = config["api_key"]
    model = config["model"]
    timeout = config["timeout_seconds"]
    retries = config["max_retries"]
    tokens = config["max_tokens"]

    if not isinstance(key, str):
        raise config_error()

    if not key:
        return None

    if (
        len(key) > 512
        or not key.isascii()
        or not key.isprintable()
        or any(character.isspace() for character in key)
        or not isinstance(model, str)
        or len(model) > 180
        or MODEL_PATTERN.fullmatch(model) is None
        or config["base_url"] != BASE_URL
        or type(timeout) is not int
        or not 1 <= timeout <= 60
        or type(retries) is not int
        or retries != 0
        or type(tokens) is not int
        or not 128 <= tokens <= 2048
    ):
        raise config_error()

    return OpenRouterConfig(
        key,
        model,
        BASE_URL,
        timeout,
        retries,
        tokens,
    )


def unique_object(pairs: list[tuple[str, object]]) -> Row:
    result: Row = {}

    for key, value in pairs:
        if key in result:
            raise ValueError("중복 JSON 키")

        result[key] = value

    return result


def reject_constant(value: str) -> object:
    raise ValueError("지원하지 않는 JSON 실수값")


def strict_json(raw: str | bytes) -> object:
    """중복 키와 비정상 실수값을 허용하지 않는다."""
    return json.loads(
        raw,
        object_pairs_hook=unique_object,
        parse_constant=reject_constant,
    )


def safe_identifier(value: object) -> str | None:
    if (
        isinstance(value, str)
        and IDENTIFIER_PATTERN.fullmatch(value)
        and "sk-or-" not in value.lower()
    ):
        return value

    return None


class OpenRouterClient:
    """고정 HTTPS 호스트를 통해 구조화 응답을 요청한다."""

    def __init__(self, config: OpenRouterConfig) -> None:
        self.config = config

    def complete(
        self,
        system: str,
        context: Row,
        schema: Row,
        schema_name: str,
    ) -> ChatResult:
        config = self.config

        payload = {
            "model": config.model,
            "messages": [
                {"role": "system", "content": system},
                {
                    "role": "user",
                    "content": json.dumps(
                        context,
                        ensure_ascii=False,
                        allow_nan=False,
                    ),
                },
            ],
            "stream": False,
            "max_tokens": config.max_tokens,
            "provider": {"require_parameters": True},
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": schema_name,
                    "strict": True,
                    "schema": schema,
                },
            },
        }

        # 호환성 비교 모델은 필수 JSON 스키마를 유지하면서 온도 제한은 두지 않는다.
        if config.model != COMPARISON_CHAT_MODEL:
            payload["temperature"] = 0.2

        connection = HTTPSConnection(
            API_HOST,
            timeout=config.timeout_seconds,
        )

        try:
            connection.request(
                "POST",
                API_PATH,
                body=json.dumps(
                    payload,
                    ensure_ascii=False,
                    allow_nan=False,
                ).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {config.api_key}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            )

            response = connection.getresponse()

            errors = {
                401: (
                    "provider_authentication",
                    "OpenRouter API 인증에 실패했습니다.",
                    502,
                ),
                403: (
                    "provider_authentication",
                    "OpenRouter API 접근 권한을 확인하세요.",
                    502,
                ),
                402: (
                    "provider_credit",
                    "OpenRouter 잔액 또는 지출 한도를 확인하세요.",
                    502,
                ),
                429: (
                    "provider_rate_limit",
                    "OpenRouter 호출 한도를 초과했습니다.",
                    503,
                ),
            }

            if response.status in errors:
                raise CommentaryError(*errors[response.status])

            if not 200 <= response.status < 300:
                raise CommentaryError(
                    "provider_http_error",
                    f"OpenRouter HTTP 오류: {response.status}",
                    502,
                )

            raw = response.read(MAX_RESPONSE_BYTES + 1)

        except TimeoutError:
            raise CommentaryError(
                "provider_timeout",
                "OpenRouter 요청 시간이 초과되었습니다.",
                504,
            ) from None

        except (OSError, HTTPException):
            raise CommentaryError(
                "provider_connection",
                "OpenRouter 연결에 실패했습니다.",
                502,
            ) from None

        finally:
            connection.close()

        if len(raw) > MAX_RESPONSE_BYTES:
            raise invalid_response(f"{schema_name}:size")

        try:
            result = strict_json(raw)

            if not isinstance(result, dict) or result.get("error"):
                raise ValueError("공급자 응답 오류")

            choices = result["choices"]

            if not isinstance(choices, list) or len(choices) != 1:
                raise ValueError("응답 선택지 오류")

            choice = choices[0]

            if choice.get("finish_reason") != "stop":
                LOGGER.warning(
                    "LLM 응답 종료 상태 검증 실패: stage=%s",
                    schema_name,
                )
                raise ValueError("응답 종료 상태 오류")

            content = choice["message"]["content"]

            if not isinstance(content, str):
                raise ValueError("응답 본문 타입 오류")

            parsed = strict_json(content)
            model = safe_identifier(result.get("model"))

            if not isinstance(parsed, dict) or model is None:
                raise ValueError("구조화 응답 오류")

        except (
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            IndexError,
        ):
            raise invalid_response(schema_name) from None

        return ChatResult(
            parsed,
            model,
            safe_identifier(result.get("id")),
            safe_identifier(result.get("provider")),
        )


def parse_request(raw: object) -> CommentaryRequest:
    """사용자가 모델 입력이나 외부 호출 설정을 변경하지 못하게 한다."""
    expected = {
        "game_id",
        "boundary",
        "preset",
        "mode",
        "question",
    }

    if (
        not isinstance(raw, dict)
        or set(raw) not in (expected, expected | {"crew"})
        or not all(isinstance(value, str) for value in raw.values())
    ):
        raise CommentaryError(
            "invalid_request",
            "AI 중계 요청 구조가 올바르지 않습니다.",
        )

    game_id = raw["game_id"]
    boundary = raw["boundary"]
    preset = raw["preset"]
    mode = raw["mode"]
    crew = raw.get("crew", "")
    question = raw["question"].strip()

    prefix, separator, suffix = boundary.rpartition(":")

    if (
        GAME_PATTERN.fullmatch(game_id) is None
        or not separator
        or prefix != game_id
        or not suffix.isascii()
        or not suffix.isdecimal()
        or len(suffix) > 9
        or str(int(suffix)) != suffix
    ):
        raise CommentaryError(
            "invalid_boundary",
            "경기 또는 재생 경계가 올바르지 않습니다.",
        )

    if preset not in PRESETS or ("crew" in raw and crew not in CREWS):
        raise CommentaryError(
            "invalid_preset",
            "지원하는 AI 중계진을 선택하세요.",
        )

    if mode not in {
        "auto",
        "question",
        "prepare",
        "progress",
        "cached",
        "cancel",
    }:
        raise CommentaryError(
            "invalid_mode",
            "지원하지 않는 AI 요청 모드입니다.",
        )

    if (
        len(question) > MAX_QUESTION_LENGTH
        or (mode == "question" and not question)
        or (mode != "question" and question)
        or "sk-or-" in question.lower()
    ):
        raise CommentaryError(
            "invalid_question",
            "질문 길이와 형식을 확인하고 비밀값을 제외하세요.",
        )

    return CommentaryRequest(
        game_id,
        boundary,
        preset,
        mode,
        question,
        crew,
    )


def player_summary(player: object) -> Row | None:
    if not isinstance(player, dict):
        return None

    return {
        "player_id": player.get("player_id"),
        "name": player.get("name"),
        "team_id": player.get("team_id"),
    }


def candidate_summary(event: Row) -> Row:
    """선택 단계에는 현재 경계의 최소 관측 자료만 전달한다."""
    prediction = event["m4"]["prediction"]

    return {
        "candidate_id": event["boundary"],
        "pa_number": event["pa_number"],
        "inning": event["inning"],
        "half": event["half"],
        "attacking_team": event["attacking_team"],
        "event": event["event"],
        "batter": player_summary(event["batter"]),
        "pitcher": player_summary(event["pitcher"]),
        "pre": event["pre"],
        "post": event["post"],
        "supported": event["m4"]["supported"],
        "reason": event["m4"]["reason"],
        "preview_wpa_pp": (
            prediction["wpa"] * 100
            if prediction is not None
            else None
        ),
    }


def question_constraints(
    request: CommentaryRequest,
    replay: Row,
) -> tuple[str | None, set[str], list[int]]:
    """명시적인 경기·타석·미래 요청을 서버에서 독립 검사한다."""
    if request.mode == "auto":
        return None, {request.boundary}, []

    question = request.question
    current = replay["current"]
    current_inning = current["inning"] if current else 0
    current_number = replay["pa_number"]

    if PROHIBITED_PATTERN.search(question):
        return "prohibited", set(), []

    games = re.findall(
        r"(?<![A-Za-z0-9])\d{8}[A-Za-z]{4}\d+(?![A-Za-z0-9])",
        question,
    )

    if any(game != request.game_id for game in games):
        return "out_of_scope", set(), []

    if re.search(
        r"대통령|정치인|정당|정치적|총선|대선|"
        r"\b(?:president|politician|political party|election)\b",
        question,
        re.IGNORECASE,
    ):
        return "prohibited", set(), []

    if re.search(
        r"최종\s*(결과|점수|스코어|승자)|누가\s*이겼|"
        r"경기\s*결과|다음\s*타석\s*결과|"
        r"\b(?:final score|final result|who won|next at-bat result)\b",
        question,
        re.IGNORECASE,
    ):
        ending = replay["ending"]

        if not ending or not ending["confirmed"]:
            return "future", set(), []

    innings = {
        int(number)
        for number in re.findall(
            r"(?<!\d)(\d{1,2})\s*(?:회|이닝)",
            question,
        )
    }

    innings.update(
        int(number)
        for number in re.findall(
            r"\binning\s+(\d{1,2})\b",
            question,
            re.IGNORECASE,
        )
    )

    innings.update(
        int(number)
        for number in re.findall(
            r"\b(\d{1,2})(?:st|nd|rd|th)?\s+inning\b",
            question,
            re.IGNORECASE,
        )
    )

    numbers = {
        int(number)
        for number in re.findall(
            r"(?<!\d)(\d{1,3})\s*(?:번\s*)?타석",
            question,
        )
    }

    numbers.update(
        int(number)
        for number in re.findall(
            r"(?:타석\s*|\bPA\s+)(\d{1,3})(?!\d)",
            question,
            re.IGNORECASE,
        )
    )

    if (
        any(number > current_number for number in numbers)
        or any(inning > current_inning for inning in innings)
    ):
        return "future", set(), []

    if any(number < 1 for number in numbers):
        return "no_candidate", set(), []

    if any(inning < 1 for inning in innings):
        return "out_of_scope", set(), []

    required = {
        f"{request.game_id}:{number}"
        for number in numbers
    }

    if current and re.search(
        r"(?:현재|이번|방금|이)\s*타석|"
        r"\b(?:this|current)\s+(?:plate appearance|at-bat)\b",
        question,
        re.IGNORECASE,
    ):
        required.add(request.boundary)

    if len(required) > MAX_SELECTED:
        return "out_of_scope", set(), []

    comparison = (
        len(innings) >= 2
        and re.search(
            r"비교|차이|승리\s*확률|승률|"
            r"\b(?:compare|difference|win probability)\b",
            question,
            re.IGNORECASE,
        )
    )

    if comparison and len(innings) != 2:
        return "out_of_scope", set(), []

    return (
        None,
        required,
        sorted(innings) if comparison else [],
    )


def valid_message(value: object) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value.strip()) <= 1200
        and "sk-or-" not in value.lower()
        and PROHIBITED_PATTERN.search(value) is None
    )


def localized_refusal(
    code: str,
    language: str,
    messages: Row,
) -> str:
    """주요 언어는 고정 안내문을 사용한다."""
    primary = language.split("-")[0].lower()

    if primary in REFUSAL_MESSAGES:
        return REFUSAL_MESSAGES[primary][code]

    candidate = messages.get(code)

    if valid_message(candidate):
        return candidate.strip()

    return REFUSAL_MESSAGES["en"][code]


def select_plan(
    client: ChatClient,
    request: CommentaryRequest,
    replay: Row,
) -> tuple[Row, ChatResult]:
    """질문 언어, 허용 여부와 검산 후보를 한 번에 판별한다."""
    hard_status, required, requested_innings = question_constraints(
        request,
        replay,
    )

    events = replay["events"]

    if len(events) > MAX_CANDIDATES:
        raise CommentaryError(
            "candidate_limit",
            "검산 후보 수가 허용 범위를 초과했습니다.",
            422,
        )

    allowed = {
        item["boundary"]: item
        for item in events
        if (
            item["game_id"] == request.game_id
            and item["pa_number"] <= replay["pa_number"]
        )
    }

    if required - allowed.keys():
        hard_status = hard_status or "no_candidate"

    if not allowed:
        hard_status = hard_status or "no_candidate"

    summaries = {
        row["inning"]: row
        for row in replay["innings"]
    }

    if requested_innings and hard_status is None:
        for inning in requested_innings:
            summary = summaries.get(inning)

            if not summary or summary["home_status"] == "pending":
                hard_status = "future"
                break

            boundary = summary["home_wp_boundary"]

            if boundary is None:
                hard_status = "no_candidate"
                break

            required.add(boundary)

        if len(required) > MAX_SELECTED:
            hard_status = "out_of_scope"

    # 이미 서버가 거부한 질문은 경기 세부 자료를 공급자에게
    # 추가 전달하지 않고 언어와 거절 안내만 판별한다.
    result = client.complete(
        system=SELECTION_PROMPT,
        context={
            "mode": request.mode,
            "question": request.question,
            "game": replay["game"],
            "current_boundary": request.boundary,
            "server_refusal": hard_status,
            "required_candidate_ids": (
                sorted(required) if hard_status is None else []
            ),
            "requested_comparison_innings": requested_innings,
            "final_result_confirmed": bool(
                replay["ending"]
                and replay["ending"]["confirmed"]
            ),
            "candidates": (
                [
                    candidate_summary(item)
                    for item in allowed.values()
                ]
                if hard_status is None
                else []
            ),
            "innings": (
                replay["innings"]
                if hard_status is None
                else []
            ),
        },
        schema=SELECTION_SCHEMA,
        schema_name="replay_candidate_selection",
    )

    plan = result.payload

    if set(plan) != {
        "status",
        "language",
        "kind",
        "candidate_ids",
        "innings",
        "localized_messages",
    }:
        raise invalid_response("selection:fields")

    language = plan["language"]
    status = plan["status"]
    messages = plan["localized_messages"]
    selected = plan["candidate_ids"]
    innings = plan["innings"]

    if (
        not isinstance(language, str)
        or LANGUAGE_PATTERN.fullmatch(language) is None
        or not isinstance(status, str)
        or status not in REFUSAL_CODES | {"verify"}
        or not isinstance(messages, dict)
        or set(messages) != REFUSAL_CODES
        or not all(isinstance(v, str) for v in messages.values())
        or not isinstance(selected, list)
        or not all(isinstance(v, str) for v in selected)
        or not isinstance(innings, list)
        or not all(type(v) is int for v in innings)
        or plan["kind"] not in ("plate", "inning_compare")
    ):
        raise invalid_response("selection:types")

    if request.mode == "auto":
        language = "ko"

    status = hard_status or status

    if status != "verify":
        return {
            "status": status,
            "language": language,
            "message": localized_refusal(
                status,
                language,
                messages,
            ),
            "candidate_ids": [],
            "innings": [],
        }, result

    if (
        not 1 <= len(selected) <= MAX_SELECTED
        or len(set(selected)) != len(selected)
        or set(selected) - allowed.keys()
        or required - set(selected)
    ):
        raise invalid_response("selection:candidate_identity")

    comparison_innings = []

    if plan["kind"] == "inning_compare":
        comparison_innings = sorted(innings)

        if (
            request.mode != "question"
            or len(comparison_innings) != 2
            or len(set(comparison_innings)) != 2
        ):
            raise invalid_response("selection:inning_count")

        if requested_innings and comparison_innings != requested_innings:
            raise invalid_response("selection:requested_innings")

        boundaries = set()

        for inning in comparison_innings:
            summary = summaries.get(inning)

            if (
                not summary
                or summary["home_wp_boundary"] is None
            ):
                return {
                    "status": "no_candidate",
                    "language": language,
                    "message": localized_refusal(
                        "no_candidate",
                        language,
                        messages,
                    ),
                    "candidate_ids": [],
                    "innings": [],
                }, result

            boundaries.add(summary["home_wp_boundary"])

        if set(selected) != boundaries:
            raise invalid_response("selection:inning_boundaries")

    elif innings or requested_innings:
        raise invalid_response("selection:comparison_missing")

    return {
        "status": "verify",
        "language": language,
        "candidate_ids": selected,
        "innings": comparison_innings,
        "message": None,
    }, result


def probability(raw: object) -> float:
    if (
        type(raw) not in (int, float)
        or not math.isfinite(raw)
        or not 0 <= raw <= 1
    ):
        raise CommentaryError(
            "m4_invalid_probability",
            "M4 승리 확률 출력이 올바르지 않습니다.",
            500,
        )

    return float(raw)


def verify_candidate(
    service: ReplayService,
    request: CommentaryRequest,
    candidate_id: str,
    prefix: Row,
) -> Row:
    """허용 후보를 승인 자료에서 다시 읽고 실제 M4를 재호출한다."""
    allowed = {
        event["boundary"]: event
        for event in prefix["events"]
    }

    original = allowed.get(candidate_id)

    if (
        original is None
        or original["game_id"] != request.game_id
        or original["pa_number"] > prefix["pa_number"]
    ):
        raise invalid_response("verification:boundary")

    # 기존 API 결과의 재사용이 아니라 승인 자료와 저장 모델을
    # 사용하는 기존 추론 경로를 다시 호출한다.
    fresh = service.replay(
        request.game_id,
        candidate_id,
        "stay",
    )

    event = fresh["current"]

    if (
        event is None
        or fresh["boundary"] != candidate_id
        or event["boundary"] != candidate_id
        or event["game_id"] != request.game_id
        or event["pa_number"] != original["pa_number"]
        or event["inning"] != original["inning"]
        or event["half"] != original["half"]
        or event["attacking_team_id"] != original["attacking_team_id"]
    ):
        raise CommentaryError(
            "m4_identity_mismatch",
            "검산 대상의 경기·타석 식별자가 일치하지 않습니다.",
            500,
        )

    model = event["m4"]

    evidence = {
        "candidate_id": candidate_id,
        "game_id": request.game_id,
        "pa_number": event["pa_number"],
        "inning": event["inning"],
        "half": event["half"],
        "attacking_team_id": event["attacking_team_id"],
        "attacking_team": event["attacking_team"],
        "event": event["event"],
        "batter": player_summary(event["batter"]),
        "pitcher": player_summary(event["pitcher"]),
        "pre": event["pre"],
        "post": event["post"],
        "supported": model["supported"],
        "reason": model["reason"],
        "m4_run": fresh["model"]["m4_run"],
        "predictor": fresh["model"]["predictor"],
        "inference_path": None,
        "pre_win_probability": None,
        "post_win_probability": None,
        "wpa_pp": None,
        "half_ended": None,
    }

    if not model["supported"]:
        return evidence

    prediction = model["prediction"]
    model_input = model["input"]
    perspective = event["attacking_team_id"]

    if (
        prediction is None
        or model_input is None
        or prediction["game_id"] != request.game_id
        or prediction["pa_number"] != event["pa_number"]
        or prediction["perspective_team_id"] != perspective
    ):
        raise CommentaryError(
            "m4_perspective_mismatch",
            "M4 재추론의 관점이 일치하지 않습니다.",
            500,
        )

    for phase in ("pre", "post"):
        item = model_input[phase]
        output = prediction[phase]

        if (
            item["game_id"] != request.game_id
            or item["pa_number"] != event["pa_number"]
            or item["state"]["perspective_team_id"] != perspective
            or output["perspective_team_id"] != perspective
        ):
            raise CommentaryError(
                "m4_perspective_mismatch",
                "M4 전후 상태의 관점이 일치하지 않습니다.",
                500,
            )

    before = probability(prediction["pre"]["win_probability"])
    after = probability(prediction["post"]["win_probability"])

    evidence.update({
        "inference_path": (
            "ReplayService.replay -> predict_pa -> value.plate_value"
        ),
        "pre_win_probability": before,
        "post_win_probability": after,
        "wpa_pp": (after - before) * 100,
        "half_ended": prediction["post"]["half_ended"],
    })

    return evidence


def compare_innings(
    innings: list[int],
    evidence: list[Row],
    replay: Row,
) -> Row | None:
    """같은 홈팀 관점의 확인된 이닝 종료 상태만 비교한다."""
    if not innings:
        return None

    summaries = {
        row["inning"]: row
        for row in replay["innings"]
    }

    by_id = {
        item["candidate_id"]: item
        for item in evidence
    }

    home_team = replay["game"]["home_team_id"]
    values = []

    for inning in innings:
        boundary = summaries[inning]["home_wp_boundary"]
        item = by_id.get(boundary)

        if (
            item is None
            or not item["supported"]
            or item["attacking_team_id"] != home_team
            or item["half"] != "bot"
            or item["inning"] != inning
            or item["half_ended"] is not True
        ):
            raise CommentaryError(
                "inning_unsupported",
                "홈팀 관점의 이닝 비교를 검산하지 못했습니다.",
                422,
            )

        values.append({
            "inning": inning,
            "candidate_id": boundary,
            "win_probability": item["post_win_probability"],
        })

    return {
        "perspective": "home_team",
        "team_id": home_team,
        "team": replay["game"]["home_team"],
        "innings": values,
        "change_pp": (
            values[1]["win_probability"]
            - values[0]["win_probability"]
        ) * 100,
    }


def observed_lineup(replay: Row) -> Row:
    """관측된 선수만 제공하고 공식 라인업이라고 주장하지 않는다."""
    return {
        "confirmed_starting_lineup": False,
        "away": [
            player_summary(player)
            for player in replay["lineup"]["away"]
        ],
        "home": [
            player_summary(player)
            for player in replay["lineup"]["home"]
        ],
        "observed_starters": {
            side: player_summary(replay["starters"][side])
            for side in ("away", "home")
        },
    }


def fallback_message(language: str) -> str:
    """검증 실패 시 잘못된 LLM 문장을 대신 표시하지 않는다."""
    primary = language.split("-")[0].lower()
    return FALLBACK_MESSAGES.get(primary, "")


def commentary_number_terms(evidence: list[Row]) -> set[str]:
    """발화에 쓸 수 있는 관측 숫자와 야구 표현을 만든다."""
    terms = {"M4"}
    for item in evidence:
        terms.add(f"{item['inning']}회")
        terms.add(f"{item['pa_number']}번 타석")
        if item["event"] in ("double", "triple", "intentional_walk"):
            terms.add(EVENT_NAMES[item["event"]])

        for state in (item["pre"], item["post"]):
            if not state:
                continue
            terms.add(f"{state['outs']}아웃")
            for index, runner in enumerate(state["bases"], start=1):
                if runner is not None:
                    terms.add(f"{index}루")

        before, after = item["pre"], item["post"]
        if before and after:
            runs = sum(after[f"{side}_score"] - before[f"{side}_score"] for side in ("home", "away"))
            if runs > 0:
                terms.add(f"{runs}득점")
                terms.add(f"{runs}점")
    return terms


def valid_commentary(text: object, terms: set[str]) -> bool:
    """허용된 관측 표기를 제외한 숫자·확률·임의 치환 표기를 거부한다."""
    if not valid_message(text) or re.search(r"[%％]|\[\[|\]\]", text):
        return False

    options = (
        re.escape(term) + (r"(?!타)" if term.endswith("루") else "")
        for term in sorted(terms, key=lambda term: (-len(term), term))
    )
    without_terms = re.sub(
        r"(?<!\d)(?:" + "|".join(options) + r")(?!\d)",
        "",
        text,
    )
    return re.search(r"\d", without_terms) is None


def scene_fallback(language: str, role: str, evidence: list[Row]) -> str:
    """실패한 한국어 해설은 확인한 장면과 검산 방향으로 대체한다."""
    if language.split("-")[0].lower() != "ko" or not evidence:
        return fallback_message(language)

    scene = evidence[-1]
    player = scene["batter"] or {}
    name = player.get("name") or "타자"
    label = EVENT_NAMES.get(scene["event"], "확인된 타석")
    half = "초" if scene["half"] == "top" else "말"
    if role == "caster":
        return f"{scene['inning']}회 {half}, {name}의 타석은 {label}로 기록됐습니다."

    if not scene["supported"]:
        return "이 장면은 확인된 경기 기록을 기준으로 보겠습니다. 전후 승리 확률은 자료가 부족합니다."

    shift = scene["wpa_pp"]
    direction = "올랐습니다" if shift > 0 else "내려갔습니다" if shift < 0 else "유지됐습니다"
    before = scene["pre"]
    after = scene["post"]
    side = "away" if scene["half"] == "top" else "home"
    runs = after[f"{side}_score"] - before[f"{side}_score"]
    if runs > 0:
        detail = f"{runs}점이 들어왔습니다"
    elif after["outs"] == 3:
        detail = "공격이 끝났습니다"
    elif after["outs"] > before["outs"]:
        detail = f"아웃이 추가돼 {after['outs']}아웃입니다"
    elif after["bases"] != before["bases"]:
        bases = [f"{index}루" for index, runner in enumerate(after["bases"], 1) if runner is not None]
        detail = "주자가 " + ("·".join(bases) + "에 자리했습니다" if bases else "비었습니다")
    else:
        detail = f"타석 뒤 {after['outs']}아웃입니다"

    return f"{detail}. 이 타석을 거친 {scene['attacking_team']}의 M4 승리 확률은 {direction}."


def explain_evidence(
    client: ChatClient,
    request: CommentaryRequest,
    language: str,
    evidence: list[Row],
    comparison: Row | None,
    replay: Row,
) -> tuple[Row, ChatResult]:
    """서버 검산 근거와 분리된 자연어 설명을 생성한다."""
    preset = PRESETS[request.preset]
    crew = CREWS[request.crew_id]
    number_terms = commentary_number_terms(evidence)

    result = client.complete(
        system=EXPLANATION_PROMPT + "\n" + preset["style"] + "\n" + crew["style"],
        context={
            "mode": request.mode,
            "question": request.question,
            "language": language,
            "game": replay["game"],
            "current_boundary": request.boundary,
            "observed_lineup": observed_lineup(replay),
            "verified_evidence": evidence,
            "allowed_number_terms": sorted(number_terms),
            "presentation_goal": "answer_question_first" if request.mode == "question" else "call_the_play",

            "inning_comparison": comparison,
            "final_result_confirmed": bool(
                replay["ending"]
                and replay["ending"]["confirmed"]
            ),
        },
        schema=EXPLANATION_SCHEMA,
        schema_name="replay_commentary_explanation",
    )

    if set(result.payload) != {"caster", "analyst"}:
        raise invalid_response("explanation:fields")

    output: Row = {}
    sources: Row = {}

    for role in ("caster", "analyst"):
        text = result.payload[role]

        if not valid_commentary(text, number_terms):
            LOGGER.warning(
                "LLM 설명 문장 검증 실패: role=%s",
                role,
            )
            output[role] = scene_fallback(language, role, evidence)
            sources[role] = "server_fallback"
            continue

        output[role] = text.strip()
        sources[role] = "llm"

    if (
        output["caster"] == output["analyst"]
        and sources["caster"] == "llm"
        and sources["analyst"] == "llm"
    ):
        LOGGER.warning("LLM 설명 역할 중복")

        output["analyst"] = scene_fallback(language, "analyst", evidence)
        sources["analyst"] = "server_fallback"

    output["sources"] = sources

    return output, result


def important_boundaries(full: Row) -> list[int]:
    """전체 기록은 서버 내부의 중계 준비 대상 결정에만 사용한다."""
    numbers = []
    previous = None

    for event in full["events"]:
        pre = event["pre"]
        post = event["post"]

        started = (
            previous is None
            or previous["inning"] != event["inning"]
            or previous["half"] != event["half"]
        )

        scored = bool(
            pre
            and post
            and (
                post["home_score"] > pre["home_score"]
                or post["away_score"] > pre["away_score"]
            )
        )

        ended = bool(
            post and post["outs"] == 3
        )

        final = bool(
            full["record_end"]
            and event["pa_number"] == full["pa_number"]
        )

        if started or scored or ended or final:
            numbers.append(event["pa_number"])

        previous = event

    return numbers


class CommentaryService:
    """실제 검산과 경기별 사전 생성 캐시를 관리한다."""

    def __init__(
        self,
        replay: ReplayService,
        client: ChatClient,
        model: str,
    ) -> None:
        self.replay = replay
        self.client = client
        self.model = model

        self.slots = BoundedSemaphore(MAX_CONCURRENT_REQUESTS)
        self.lock = Lock()

        self.jobs: OrderedDict[
            tuple[str, str, str],
            Preparation,
        ] = OrderedDict()

        self.active: tuple[str, str, str] | None = None

    def status(self) -> Row:
        return {
            "enabled": True,
            "service": "openrouter",
            "model": self.model,
            "prompt_version": PROMPT_VERSION,
        }

    def prefix(self, request: CommentaryRequest) -> Row:
        """현재 요청 경계를 실제 경기 기록에서 확인한다."""
        result = self.replay.replay(
            request.game_id,
            request.boundary,
            "stay",
        )

        if (
            result["boundary"] != request.boundary
            or result["game"]["game_id"] != request.game_id
            or result["mode"] != "replay"
        ):
            raise CommentaryError(
                "invalid_boundary",
                "현재 경기 및 재생 경계가 올바르지 않습니다.",
            )

        return result

    def base_result(self, request: CommentaryRequest) -> Row:
        crew = CREWS[request.crew_id]

        return {
            "schema": "ai-commentary-v2",
            "game_id": request.game_id,
            "boundary": request.boundary,
            "mode": request.mode,
            "preset": request.preset,
            "crew": {
                "id": request.crew_id,
                "name": crew["name"],
                "caster": crew["caster"],
                "analyst": crew["analyst"],
            },
            "prompt_version": PROMPT_VERSION,
        }

    def generate(self, raw: object) -> Row:
        """준비, 캐시 조회 및 질문 요청을 독립적으로 처리한다."""
        request = parse_request(raw)
        key = (request.game_id, request.preset, request.crew_id)

        if request.mode == "prepare":
            self.prefix(request)
            return self.prepare(key)

        if request.mode == "progress":
            return self.progress(key)

        if request.mode == "cancel":
            return self.cancel(key)

        if request.mode == "cached":
            self.prefix(request)
            return self.cached(request)

        if not self.slots.acquire(blocking=False):
            raise CommentaryError(
                "busy",
                "AI 중계 준비 또는 다른 요청이 처리 중입니다.",
                503,
            )

        try:
            return self._generate(request)

        finally:
            self.slots.release()

    def _generate(
        self,
        request: CommentaryRequest,
        cancellation: Event | None = None,
    ) -> Row:
        """선택, 실제 M4 재검산 및 설명의 순서를 유지한다."""
        prefix = self.prefix(request)

        plan, selection = select_plan(
            self.client,
            request,
            prefix,
        )

        language = plan["language"]

        result = self.base_result(request)

        result.update({
            "language": language,
            "selected": plan["candidate_ids"],
            "selection_llm": selection.metadata(),
            "explanation_llm": None,
            "evidence": [],
            "comparison": None,
            "caster": "",
            "analyst": "",
            "sources": {},
            "message": None,
            "error_code": None,
        })

        if plan["status"] != "verify":
            result.update({
                "status": "refused",
                "message": plan["message"],
                "error_code": plan["status"],
            })

            return result

        LOGGER.info(
            "AI 타석 선택: %s",
            json.dumps({
                "game_id": request.game_id,
                "boundary": request.boundary,
                "mode": request.mode,
                "language": language,
                "preset": request.preset,
                "selected": plan["candidate_ids"],
                "llm": selection.metadata(),
            }, ensure_ascii=False),
        )

        if cancellation and cancellation.is_set():
            raise CommentaryError(
                "cancelled",
                "AI 중계 준비가 취소되었습니다.",
                409,
            )

        evidence = [
            verify_candidate(
                self.replay,
                request,
                candidate_id,
                prefix,
            )
            for candidate_id in plan["candidate_ids"]
        ]

        comparison = compare_innings(
            plan["innings"],
            evidence,
            prefix,
        )

        result["evidence"] = evidence
        result["comparison"] = comparison

        LOGGER.info(
            "AI M4 재검산: %s",
            json.dumps({
                "game_id": request.game_id,
                "boundary": request.boundary,
                "mode": request.mode,
                "evidence": evidence,
                "comparison": comparison,
            }, ensure_ascii=False, allow_nan=False),
        )

        if not any(item["supported"] for item in evidence):
            result.update({
                "status": "unsupported",
                "error_code": "m4_unsupported",
                "caster": scene_fallback(language, "caster", evidence),
                "analyst": scene_fallback(language, "analyst", evidence),
                "sources": {"caster": "server_fallback", "analyst": "server_fallback"},
            })

            return result

        if cancellation and cancellation.is_set():
            raise CommentaryError(
                "cancelled",
                "AI 중계 준비가 취소되었습니다.",
                409,
            )

        try:
            explanation, completion = explain_evidence(
                self.client,
                request,
                language,
                evidence,
                comparison,
                prefix,
            )

        except CommentaryError as error:
            # 설명 생성만 실패한 경우 실제 M4 검산은 유지한다.
            LOGGER.warning(
                "AI 설명 생성 실패: code=%s boundary=%s",
                error.code,
                request.boundary,
            )

            result.update({
                "status": "partial",
                "message": fallback_message(language),
                "error_code": error.code,
                "caster": scene_fallback(language, "caster", evidence),
                "analyst": scene_fallback(language, "analyst", evidence),
                "sources": {
                    "caster": "server_fallback",
                    "analyst": "server_fallback",
                },
            })

            return result

        result.update({
            "status": (
                "ok"
                if all(
                    value == "llm"
                    for value in explanation["sources"].values()
                )
                else "partial"
            ),
            "caster": explanation["caster"],
            "analyst": explanation["analyst"],
            "sources": explanation["sources"],
            "explanation_llm": completion.metadata(),
        })

        if result["status"] == "partial":
            result["error_code"] = "explanation_validation"

        LOGGER.info(
            "AI 설명 처리 결과: %s",
            json.dumps({
                "game_id": request.game_id,
                "boundary": request.boundary,
                "mode": request.mode,
                "preset": request.preset,
                "status": result["status"],
                "sources": result["sources"],
                "llm": completion.metadata(),
            }, ensure_ascii=False),
        )

        return result

    def prepare(self, key: tuple[str, str, str]) -> Row:
        """한 경기의 준비 작업만 활성화하며 기존 준비본을 재사용한다."""
        with self.lock:
            existing = self.jobs.get(key)

            if (
                existing
                and not existing.cancel.is_set()
                and existing.state in {
                    "preparing",
                    "ready",
                    "partial",
                }
            ):
                self.jobs.move_to_end(key)
                return {"status": existing.state}

            if self.active is not None:
                if self.active != key:
                    self.jobs[self.active].cancel.set()

                return {"status": "busy"}

            job = Preparation()
            self.jobs[key] = job
            self.jobs.move_to_end(key)
            self.active = key

            while len(self.jobs) > MAX_CACHED_GAMES:
                self.jobs.popitem(last=False)

        Thread(
            target=self._prepare_game,
            args=(key, job),
            daemon=True,
            name="commentary-preparation",
        ).start()

        return {"status": "preparing"}

    def progress(self, key: tuple[str, str, str]) -> Row:
        """미래 장면의 내용이나 타석 수를 노출하지 않는다."""
        with self.lock:
            job = self.jobs.get(key)

            return {
                "status": job.state if job else "not_prepared",
            }

    def cancel(self, key: tuple[str, str, str]) -> Row:
        """아직 시작하지 않은 공급자 요청을 취소하도록 표시한다."""
        with self.lock:
            job = self.jobs.get(key)

            if job and job.state == "preparing":
                job.cancel.set()
                return {"status": "cancelling"}

            return {
                "status": job.state if job else "not_prepared",
            }

    def _prepare_game(
        self,
        key: tuple[str, str, str],
        job: Preparation,
    ) -> None:
        game_id, preset, crew = key
        workers: list[Thread] = []
        tasks: Queue[int] = Queue()

        def worker() -> None:
            while not job.cancel.is_set():
                try:
                    number = tasks.get_nowait()
                except Empty:
                    return

                acquired = False

                try:
                    while not job.cancel.is_set():
                        if self.slots.acquire(timeout=0.2):
                            acquired = True
                            break

                    if not acquired or job.cancel.is_set():
                        return

                    request = CommentaryRequest(
                        game_id=game_id,
                        boundary=f"{game_id}:{number}",
                        preset=preset,
                        mode="auto",
                        question="",
                        crew=crew,
                    )

                    result = self._generate(
                        request,
                        cancellation=job.cancel,
                    )

                    with self.lock:
                        if not job.cancel.is_set():
                            job.entries[number] = result

                            if result["status"] in {
                                "partial",
                                "refused",
                            }:
                                job.partial = True

                except (
                    ReplayError,
                    OSError,
                    ValueError,
                    TypeError,
                    KeyError,
                ) as error:
                    if not job.cancel.is_set():
                        with self.lock:
                            job.partial = True

                        LOGGER.warning(
                            "사전 중계 장면 실패: game=%s pa=%d code=%s",
                            game_id,
                            number,
                            getattr(error, "code", "processing_error"),
                        )

                finally:
                    if acquired:
                        self.slots.release()

                    tasks.task_done()

        try:
            # 전체 자료는 서버 내부에서 사전 중계 대상만 결정한다.
            # 각 worker의 LLM에는 해당 장면의 prefix만 전달한다.
            full = self.replay.replay(
                game_id,
                f"{game_id}:0",
                "full",
            )

            numbers = important_boundaries(full)

            if len(numbers) > MAX_PREPARED_SCENES:
                job.partial = True

            for number in numbers[:MAX_PREPARED_SCENES]:
                tasks.put(number)

            for _ in range(MAX_CONCURRENT_REQUESTS):
                thread = Thread(
                    target=worker,
                    daemon=True,
                    name="commentary-scene",
                )

                workers.append(thread)
                thread.start()

            for thread in workers:
                thread.join()

            with self.lock:
                if job.cancel.is_set():
                    job.state = "cancelled"
                    job.entries.clear()
                elif job.partial:
                    job.state = "partial"
                else:
                    job.state = "ready"

        except (
            ReplayError,
            OSError,
            ValueError,
            TypeError,
            KeyError,
        ):
            job.cancel.set()

            for thread in workers:
                thread.join()

            with self.lock:
                job.state = "failed"
                job.entries.clear()

            LOGGER.error(
                "경기 사전 중계 준비 실패: game=%s",
                game_id,
            )

        finally:
            with self.lock:
                if self.active == key:
                    self.active = None

            LOGGER.info(
                "경기 사전 중계 처리 종료: game=%s preset=%s status=%s",
                game_id,
                preset,
                job.state,
            )

    def cached(self, request: CommentaryRequest) -> Row:
        """현재 재생 위치 이전에 준비된 최근 중계만 공개한다."""
        key = (request.game_id, request.preset, request.crew_id)
        number = int(request.boundary.rsplit(":", 1)[1])

        with self.lock:
            job = self.jobs.get(key)
            result = None

            status = job.state if job else "not_prepared"

            if (
                job
                and not job.cancel.is_set()
                and job.state in {"ready", "partial"}
            ):
                self.jobs.move_to_end(key)

                visible = [
                    position
                    for position in job.entries
                    if position <= number
                ]

                if visible:
                    result = job.entries[max(visible)]

        return {
            "schema": "ai-commentary-cache-v1",
            "status": status,
            "game_id": request.game_id,
            "preset": request.preset,
            "crew_id": request.crew_id,
            "requested_boundary": request.boundary,
            "result": result,
        }


def load_commentary_service(
    project_root: Path,
    replay: ReplayService,
) -> CommentaryService | None:
    """AI 설정이 없어도 기존 경기 서비스는 유지한다."""
    try:
        config = load_openrouter_config(project_root)

    except CommentaryError as error:
        LOGGER.warning(
            "AI 중계 비활성화: %s",
            error.code,
        )

        return None

    if config is None:
        LOGGER.info("AI 중계 비활성화: OpenRouter 설정 없음")
        return None

    LOGGER.info(
        "OpenRouter 설정 확인: model=%s prompt=%s",
        config.model,
        PROMPT_VERSION,
    )

    return CommentaryService(
        replay,
        OpenRouterClient(config),
        config.model,
    )
