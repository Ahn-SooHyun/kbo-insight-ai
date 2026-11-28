"""검증된 선수 기록과 재생 경계 기준 경기 기록을 조회한다."""

from collections import defaultdict
from contextlib import closing
from pathlib import Path
import sqlite3

from .data import (
    SEASONS,
    TEAM_NAMES,
    ReplayError,
    Row,
    boundary_id,
    open_readonly,
    resolve_boundary,
    team_name,
)
from ..validation.standard_data import (
    HIT_EVENTS,
    NON_AB_EVENTS,
    PA_EVENTS,
)


ROLES = {"hitter", "pitcher"}

COMMON_COUNTS = (
    "ab", "hits", "home_runs", "walks", "hbp", "strikeouts",
)

EXTRA_COUNTS = (
    "singles", "doubles", "triples", "sac_fly",
    "sac_bunt", "double_play", "total_bases",
)

ROLE_COUNTS = {
    "hitter": ("pa", *COMMON_COUNTS, *EXTRA_COUNTS),
    "pitcher": (
        "bf", *COMMON_COUNTS, *EXTRA_COUNTS,
        "outs", "pitches", "runs", "earned_runs", "starts",
    ),
}

OBSERVED_COUNTS = {
    "hitter": ("pa", *COMMON_COUNTS),
    "pitcher": ("bf", *COMMON_COUNTS, "outs", "pitches"),
}

RATE_KEYS = (
    "avg", "obp", "slg", "ops", "iso",
    "k_pct", "bb_pct", "whip", "k9",
    "bb9", "hr9", "kbb",
)

BASE_COLUMNS = ("post_on_1b", "post_on_2b", "post_on_3b")

TOTAL_BASES = {
    "single": 1,
    "double": 2,
    "triple": 3,
    "home_run": 4,
}


def validate_selection(team: int, role: str) -> None:
    """지원 팀과 선수 역할만 허용한다."""
    if team not in TEAM_NAMES or role not in ROLES:
        raise ReplayError("팀 또는 선수 유형이 올바르지 않습니다.")


def divide(
    numerator: int | float | None,
    denominator: int | float | None,
    multiplier: float = 1.0,
) -> float | None:
    """누락 자료와 분모 0은 계산하지 않는다."""
    if (
        numerator is None
        or denominator is None
        or denominator <= 0
    ):
        return None

    return numerator / denominator * multiplier


def combine(*values: int | None) -> int | None:
    """구성 값이 모두 존재할 때만 합계를 계산한다."""
    if any(value is None for value in values):
        return None

    return sum(value for value in values if value is not None)


def empty_counts(role: str) -> Row:
    """공식 기록을 알 수 없는 값은 처음부터 None으로 관리한다."""
    result = dict.fromkeys(ROLE_COUNTS[role], 0)

    if role == "pitcher":
        for key in ("runs", "earned_runs", "starts"):
            result[key] = None

    return result


def apply_result(
    counts: Row,
    role: str,
    event: str,
    amount: int = 1,
) -> None:
    """표준 타석 결과 코드의 관측 기록을 누적한다."""
    if event not in PA_EVENTS:
        raise ValueError(f"지원하지 않는 타석 결과: {event}")

    if type(amount) is not int or amount < 1:
        raise ValueError("타석 집계 개수가 올바르지 않습니다.")

    counts["pa" if role == "hitter" else "bf"] += amount
    counts["ab"] += amount * int(event not in NON_AB_EVENTS)
    counts["hits"] += amount * int(event in HIT_EVENTS)
    counts["home_runs"] += amount * int(event == "home_run")
    counts["walks"] += amount * int(event == "walk")
    counts["hbp"] += amount * int(event == "hit_by_pitch")
    counts["strikeouts"] += amount * int(event == "strikeout")
    counts["singles"] += amount * int(event == "single")
    counts["doubles"] += amount * int(event == "double")
    counts["triples"] += amount * int(event == "triple")
    counts["sac_fly"] += amount * int(event == "sac_fly")
    counts["sac_bunt"] += amount * int(event == "sac_bunt")
    counts["double_play"] += amount * int(event == "double_play")
    counts["total_bases"] += amount * TOTAL_BASES.get(event, 0)


def calculate_rates(counts: Row, role: str) -> Row:
    """누적 분자·분모로 비율 스탯을 다시 계산한다."""
    hits = counts["hits"]
    ab = counts["ab"]
    walks = counts["walks"]
    hbp = counts["hbp"]
    strikeouts = counts["strikeouts"]

    appearances = counts["pa" if role == "hitter" else "bf"]

    obp = divide(
        combine(hits, walks, hbp),
        combine(ab, walks, hbp, counts["sac_fly"]),
    )

    slugging = divide(counts["total_bases"], ab)
    average = divide(hits, ab)

    result = {
        **counts,
        "avg": average,
        "obp": obp,
        "slg": slugging,
        "ops": (
            obp + slugging
            if obp is not None and slugging is not None
            else None
        ),
        "bb_pct": divide(walks, appearances, 100),
        "k_pct": divide(strikeouts, appearances, 100),
    }

    if role == "hitter":
        result["iso"] = (
            slugging - average
            if slugging is not None and average is not None
            else None
        )

        return result

    outs = counts["outs"]

    result.update({
        "era": divide(counts["earned_runs"], outs, 27),
        "whip": divide(combine(walks, hits), outs, 3),
        "k9": divide(strikeouts, outs, 27),
        "bb9": divide(walks, outs, 27),
        "hr9": divide(counts["home_runs"], outs, 27),
        "kbb": divide(strikeouts, walks),
    })

    return result


def player_names(
    db: sqlite3.Connection,
    season: int,
    team: int,
) -> dict[str, str]:
    """같은 시즌과 팀에서 이름이 고유한 선수만 연결한다."""
    return {
        row["player_id"]: row["name"]
        for row in db.execute(
            """
            SELECT player_id, MIN(name) AS name
            FROM player_observations
            WHERE season = ? AND team_id = ?
            GROUP BY player_id
            HAVING COUNT(DISTINCT name) = 1
            """,
            (season, team),
        )
    }


def list_players(path: Path, team: int, role: str) -> list[Row]:
    """선택 팀과 역할의 실제 출전 관측 이력으로 선수 목록을 만든다."""
    validate_selection(team, role)

    with closing(open_readonly(path)) as db:
        rows = db.execute(
            """
            WITH roster AS (
                SELECT DISTINCT p.player_id, g.season, p.team_id
                FROM player_games p
                JOIN eligible_games g USING (game_id)
                WHERE p.team_id = ?
                  AND p.role = ?
                  AND g.competition = 'regular'
                  AND g.season BETWEEN ? AND ?
            )
            SELECT r.player_id, r.season, o.name
            FROM roster r
            LEFT JOIN player_observations o
              ON o.player_id = r.player_id
             AND o.season = r.season
             AND o.team_id = r.team_id
            ORDER BY r.player_id, r.season, o.name
            """,
            (team, role, min(SEASONS), max(SEASONS)),
        ).fetchall()

    names = defaultdict(set)
    seasons = defaultdict(set)

    for row in rows:
        player_id = row["player_id"]
        seasons[player_id].add(row["season"])

        if row["name"]:
            names[player_id].add(row["name"])

    result = []

    for player_id, years in seasons.items():
        aliases = sorted(names[player_id])

        result.append({
            "player_id": player_id,
            "name": aliases[0] if len(aliases) == 1 else None,
            "aliases": aliases,
            "seasons": sorted(years),
            "team_id": team,
            "role": role,
        })

    return sorted(
        result,
        key=lambda item: (
            item["name"] or item["player_id"],
            item["player_id"],
        ),
    )


def observed_counts(row: Row, role: str) -> Row:
    """기존 품질 검증을 통과한 선수별 집계값을 사용한다."""
    result = dict.fromkeys(ROLE_COUNTS[role])

    for key in OBSERVED_COUNTS[role]:
        value = row[f"observed_{key}"]

        if value is not None and (
            type(value) is not int or value < 0
        ):
            raise ValueError(f"비정상 선수 기록: {key}")

        result[key] = value

    return result


def extra_result_counts(
    db: sqlite3.Connection,
    player_id: str,
    role: str,
) -> dict[tuple[str, str], Row]:
    """귀속 후보가 확인된 타석 결과를 경기·초말별로 집계한다."""
    column = (
        "credited_batter_candidate"
        if role == "hitter"
        else "credited_pitcher_candidate"
    )

    result = {}

    for row in db.execute(
        f"""
        SELECT game_id, half, event, COUNT(*) AS total
        FROM plate_appearances
        WHERE {column} = ?
          AND result_valid = 1
        GROUP BY game_id, half, event
        """,
        (player_id,),
    ):
        if row["event"] not in PA_EVENTS:
            continue

        key = (row["game_id"], row["half"])
        counts = result.setdefault(key, empty_counts(role))

        apply_result(
            counts,
            role,
            row["event"],
            row["total"],
        )

    return result


def pitching_candidates(
    db: sqlite3.Connection,
    player_id: str,
) -> dict[tuple[str, int], list[Row]]:
    """선수의 직접 투수 기록을 한 번 조회하여 경기별로 묶는다."""
    result = defaultdict(list)

    for row in db.execute(
        """
        SELECT *
        FROM direct_pitching_candidates
        WHERE hf_candidate_id = ?
        """,
        (player_id,),
    ):
        key = (row["game_id"], row["team_id"])
        result[key].append(dict(row))

    return dict(result)


def direct_pitching_counts(
    candidates: list[Row],
    counts: Row,
) -> None:
    """선수·경기·팀 및 구성 기록이 일치하는 직접 기록만 채택한다."""
    if len(candidates) != 1:
        return

    direct = candidates[0]

    expected = {
        "outs": counts["outs"],
        "batters_faced": counts["bf"],
        "pitches": counts["pitches"],
        "at_bats": counts["ab"],
        "hits": counts["hits"],
        "home_runs": counts["home_runs"],
        "walks_hbp": combine(counts["walks"], counts["hbp"]),
        "strikeouts": counts["strikeouts"],
    }

    if any(
        value is None or direct[key] != value
        for key, value in expected.items()
    ):
        return

    runs = direct["runs"]
    earned = direct["earned_runs"]

    # 자책점이 실점보다 큰 기록 등 비정상 조합은 채택하지 않는다.
    if (
        type(runs) is int
        and type(earned) is int
        and 0 <= earned <= runs
    ):
        counts["runs"] = runs
        counts["earned_runs"] = earned

    if direct["is_starter"] in (0, 1):
        counts["starts"] = direct["is_starter"]


def summarize(rows: list[Row], role: str) -> Row:
    """채택된 경기의 분자·분모를 합산하고 지원 범위를 보존한다."""
    admitted = [row for row in rows if row["admitted"]]
    result = {}

    for key in ROLE_COUNTS[role]:
        values = [row["counts"][key] for row in admitted]

        result[key] = (
            sum(values)
            if values and all(value is not None for value in values)
            else None
        )

    return {
        "stats": {
            "games": len({row["game_id"] for row in admitted}),
            **calculate_rates(result, role),
        },
        "coverage": {
            "observed_games": len({row["game_id"] for row in rows}),
            "admitted_games": len({
                row["game_id"] for row in admitted
            }),
            "excluded_rows": len(rows) - len(admitted),
            "scope": "admitted_observed_regular_games",
        },
    }


def player_record(
    path: Path,
    team: int,
    role: str,
    player_id: str,
    scope: str = "all",
    year: int | None = None,
    month: int | None = None,
) -> Row:
    """전체 수록 기간·연도·월의 관측 선수 기록을 제공한다."""
    validate_selection(team, role)

    if scope not in ("all", "team"):
        raise ReplayError("조회할 소속팀 범위가 올바르지 않습니다.")

    if year is not None and year not in SEASONS:
        raise ReplayError("지원하지 않는 시즌입니다.")

    if month is not None and (
        year is None or not 1 <= month <= 12
    ):
        raise ReplayError("연도와 월 선택이 올바르지 않습니다.")

    if not player_id or len(player_id) > 128:
        raise ReplayError("선수 식별자가 올바르지 않습니다.")

    # 전체 소속팀 조회도 선택 팀과 역할에 실제 관측 이력이
    # 있는 선수만 허용한다.
    matches = [
        player
        for player in list_players(path, team, role)
        if player["player_id"] == player_id
    ]

    if len(matches) != 1:
        raise ReplayError(
            "선택 팀과 역할의 선수 기록이 없습니다.",
            404,
        )

    player = matches[0]

    with closing(open_readonly(path)) as db:
        raw = [
            dict(row)
            for row in db.execute(
                """
                SELECT p.*, g.season, g.date,
                       g.home_team_id, g.away_team_id,
                       COALESCE(a.admitted, 0) AS admitted
                FROM player_games p
                JOIN eligible_games g USING (game_id)
                LEFT JOIN player_admission a
                  USING (game_id, team_id, player_id, role)
                WHERE p.player_id = ?
                  AND p.role = ?
                  AND g.competition = 'regular'
                  AND g.season BETWEEN ? AND ?
                  AND (? = 'all' OR p.team_id = ?)
                ORDER BY g.date, p.game_id, p.team_id
                """,
                (
                    player_id, role, min(SEASONS),
                    max(SEASONS), scope, team,
                ),
            )
        ]

        extras = extra_result_counts(db, player_id, role)

        direct = (
            pitching_candidates(db, player_id)
            if role == "pitcher"
            else {}
        )

        rows = []

        for row in raw:
            counts = dict.fromkeys(ROLE_COUNTS[role])

            if row["admitted"]:
                counts = observed_counts(row, role)
                home = row["team_id"] == row["home_team_id"]

                half = (
                    ("bot" if home else "top")
                    if role == "hitter"
                    else ("top" if home else "bot")
                )

                detail = extras.get((row["game_id"], half))

                compare = (
                    "pa" if role == "hitter" else "bf",
                    *COMMON_COUNTS,
                )

                # 추가 기록은 기존 품질 채택 집계와 일치해야 한다.
                if detail is not None and all(
                    detail[key] == counts[key] for key in compare
                ):
                    for key in EXTRA_COUNTS:
                        counts[key] = detail[key]

                if role == "pitcher":
                    key = (row["game_id"], row["team_id"])

                    direct_pitching_counts(
                        direct.get(key, []),
                        counts,
                    )

            opponent = (
                row["away_team_id"]
                if row["team_id"] == row["home_team_id"]
                else row["home_team_id"]
            )

            rows.append({
                "game_id": row["game_id"],
                "date": row["date"],
                "season": row["season"],
                "team_id": row["team_id"],
                "team": team_name(row["team_id"]),
                "opponent": team_name(opponent),
                "admitted": bool(row["admitted"]),
                "counts": counts,
            })

    months = defaultdict(set)

    for row in rows:
        months[row["season"]].add(int(row["date"][5:7]))

    selected = [
        row for row in rows
        if (year is None or row["season"] == year)
        and (month is None or int(row["date"][5:7]) == month)
    ]

    groups = defaultdict(list)

    for row in selected:
        if year is None:
            key = str(row["season"])
        elif month is None:
            key = row["date"][:7]
        else:
            key = row["game_id"]

        groups[key].append(row)

    periods = []

    for key, items in groups.items():
        first = items[0]

        label = (
            key
            if month is None
            else f'{first["date"]} · {first["opponent"]} · {key}'
        )

        periods.append({
            "key": key,
            "label": label,
            **summarize(items, role),
        })

    return {
        "player": player,
        "scope": scope,
        "year": year,
        "month": month,
        "available_years": sorted(months),
        "available_months": {
            str(season): sorted(values)
            for season, values in months.items()
        },
        **summarize(selected, role),
        "periods": periods,
    }


def participant_ids(
    row: Row,
    pitch_rows: list[Row],
    role: str,
    pitch_complete: bool,
) -> list[str]:
    """시작·종료 및 유효 투구에서 확인된 참가자를 순서대로 반환한다."""
    prefix = "batter" if role == "hitter" else "pitcher"

    ids = [row[f"start_{prefix}_id"]]

    if pitch_complete:
        ids.extend(
            pitch[f"{prefix}_id"] for pitch in pitch_rows
        )

    ids.append(row[f"end_{prefix}_id"])

    return list(dict.fromkeys(ids))


def complete_pitch_rows(row: Row, pitches: list[Row]) -> bool:
    """관측 투구 행 수와 순서, 중복 여부를 확인한다."""
    numbers = [pitch["pitch_number"] for pitch in pitches]

    return (
        row["pitch_order_valid"] == 1
        and len(pitches) == row["physical_pitch_rows"]
        and len(numbers) == len(set(numbers))
        and all(
            pitch["order_valid"] == 1
            and bool(pitch["batter_id"])
            and bool(pitch["pitcher_id"])
            for pitch in pitches
        )
    )


def game_records(
    path: Path,
    game_id: str,
    boundary: str,
) -> Row:
    """현재 재생 경계까지의 타자·투수 관측 기록을 계산한다."""
    with closing(open_readonly(path)) as db:
        game = db.execute(
            """
            SELECT season, competition, home_team_id, away_team_id
            FROM games WHERE game_id = ?
            """,
            (game_id,),
        ).fetchone()

        if (
            game is None
            or game["season"] not in SEASONS
            or game["competition"] != "regular"
        ):
            raise ReplayError("지원 경기 정보가 없습니다.", 404)

        boundaries = [
            dict(row)
            for row in db.execute(
                """
                SELECT pa_number, inning
                FROM plate_appearances
                WHERE game_id = ?
                ORDER BY pa_number
                """,
                (game_id,),
            )
        ]

        if not boundaries:
            raise ReplayError("타석 기록이 없습니다.", 404)

        position = resolve_boundary(
            game_id, boundary, boundaries, "stay",
        )

        rows = [
            dict(row)
            for row in db.execute(
                """
                SELECT p.*,
                    CASE WHEN e.pa_number IS NULL
                         THEN 0 ELSE 1 END AS eligible
                FROM plate_appearances p
                LEFT JOIN eligible_states e
                    USING (game_id, pa_number)
                WHERE p.game_id = ? AND p.pa_number <= ?
                ORDER BY p.pa_number
                """,
                (game_id, position),
            )
        ]

        pitch_rows = db.execute(
            """
            SELECT pa_number, pitch_number, batter_id,
                   pitcher_id, order_valid
            FROM pitches
            WHERE game_id = ?
              AND pa_number <= ?
              AND pitch_number > 0
            ORDER BY pa_number, pitch_number
            """,
            (game_id, position),
        ).fetchall()

        names = {
            side: player_names(
                db,
                game["season"],
                game[f"{side}_team_id"],
            )
            for side in ("away", "home")
        }

    pitches = defaultdict(list)

    for row in pitch_rows:
        pitches[row["pa_number"]].append(dict(row))

    teams = {
        side: {"hitter": {}, "pitcher": {}}
        for side in ("away", "home")
    }

    # 양의 연속 타석 번호에서 실제 행이 빠져 있으면
    # 누락 타석의 소속 선수나 결과를 추측할 수 없다.
    missing_pa = max(0, position - len(rows))

    incomplete = {
        side: {
            "hitter": missing_pa > 0,
            "pitcher": missing_pa > 0,
        }
        for side in ("away", "home")
    }

    excluded = 0
    unverified_results = 0
    field = None

    def participant(side: str, player_id: str) -> Row:
        return {
            "player_id": player_id,
            "name": names[side].get(player_id),
            "team_id": game[f"{side}_team_id"],
        }

    def record(side: str, role: str, player_id: str) -> Row:
        return teams[side][role].setdefault(player_id, {
            **participant(side, player_id),
            "counts": empty_counts(role),
            "appearances": [],
            "uncredited": 0,
            "unknown_outs": 0,
            "unknown_pitches": 0,
        })

    for row in rows:
        number = row["pa_number"]

        attack = "home" if row["half"] == "bot" else "away"
        defense = "away" if attack == "home" else "home"

        if not row["eligible"]:
            excluded += 1
            incomplete[attack]["hitter"] = True
            incomplete[defense]["pitcher"] = True
            field = None
            continue

        valid_result = (
            row["result_valid"] == 1
            and row["event"] in PA_EVENTS
        )

        if not valid_result:
            unverified_results += 1

        current_pitches = pitches.get(number, [])
        pitch_complete = complete_pitch_rows(row, current_pitches)

        batter_ids = participant_ids(
            row, current_pitches, "hitter", pitch_complete,
        )

        pitcher_ids = participant_ids(
            row, current_pitches, "pitcher", pitch_complete,
        )

        if row["participant_changed"] and not pitch_complete:
            incomplete[attack]["hitter"] = True
            incomplete[defense]["pitcher"] = True

        for role, side, ids, credit_column in (
            (
                "hitter",
                attack,
                batter_ids,
                "credited_batter_candidate",
            ),
            (
                "pitcher",
                defense,
                pitcher_ids,
                "credited_pitcher_candidate",
            ),
        ):
            credited = row[credit_column] if valid_result else None

            # 중간 참가자가 관측된 경우 임의로 결과를 귀속하지 않는다.
            if len(ids) != 1 or credited not in ids:
                credited = None

            for player_id in ids:
                item = record(side, role, player_id)
                assigned = player_id == credited

                item["appearances"].append({
                    "pa_number": number,
                    "boundary": boundary_id(game_id, number),
                    "inning": row["inning"],
                    "half": row["half"],
                    "event": row["event"] if valid_result else None,
                    "credited": assigned,
                })

                if assigned:
                    apply_result(
                        item["counts"],
                        role,
                        row["event"],
                    )
                else:
                    item["uncredited"] += 1

        pre_outs = row["pre_outs"]
        post_outs = row["post_outs"]

        # 타자가 교체되었더라도 투수가 동일하고 전체 투구를
        # 검증할 수 있다면 해당 투수의 아웃 귀속은 가능하다.
        outs_supported = (
            row["state_valid"] == 1
            and len(pitcher_ids) == 1
            and (
                row["participant_changed"] == 0
                or pitch_complete
            )
            and type(pre_outs) is int
            and type(post_outs) is int
            and 0 <= pre_outs <= post_outs <= 3
        )

        for pitcher_id in pitcher_ids:
            item = record(defense, "pitcher", pitcher_id)

            if pitch_complete:
                item["counts"]["pitches"] += sum(
                    pitch["pitcher_id"] == pitcher_id
                    for pitch in current_pitches
                )
            else:
                item["unknown_pitches"] += 1

            if outs_supported:
                item["counts"]["outs"] += post_outs - pre_outs
            else:
                item["unknown_outs"] += 1

        field = {
            "batter": participant(attack, row["end_batter_id"]),
            "pitcher": participant(defense, row["end_pitcher_id"]),
            "outs": row["post_outs"],
            "bases": [
                participant(attack, row[column])
                if row[column] is not None
                else None
                for column in BASE_COLUMNS
            ],
        }

    result = {}

    for side, roles in teams.items():
        result[side] = {}

        for role, players in roles.items():
            items = []

            for item in players.values():
                counts = dict(item["counts"])
                partial = incomplete[side][role]

                if role == "pitcher":
                    if item["unknown_outs"] or partial:
                        counts["outs"] = None

                    if item["unknown_pitches"] or partial:
                        counts["pitches"] = None

                stats = calculate_rates(counts, role)

                # 부분 관측 개수는 남기되 완전한 비율 성적으로
                # 해석될 수 있는 값은 제공하지 않는다.
                if item["uncredited"] or partial:
                    for key in RATE_KEYS:
                        if key in stats:
                            stats[key] = None

                items.append({
                    **{
                        key: value
                        for key, value in item.items()
                        if key != "counts"
                    },
                    "partial": bool(
                        partial
                        or item["uncredited"]
                        or item["unknown_outs"]
                        or item["unknown_pitches"]
                    ),
                    "stats": stats,
                })

            result[side][role] = items

    return {
        "game_id": game_id,
        "boundary": boundary_id(game_id, position),
        "pa_number": position,
        "coverage": {
            "visible_pa": len(rows),
            "missing_pa": missing_pa,
            "excluded_states": excluded,
            "unverified_results": unverified_results,
            "kind": "observed_prefix",
        },
        "field": field,
        **result,
    }
