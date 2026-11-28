# 경기 리플레이·이닝별 승리 확률 분석 웹

## 목적과 범위

[Issue #43](https://github.com/Ahn-SooHyun/kbo-insight-ai/issues/43)의 확장 A 시연을 위한 로컬 웹이다. 기록된 타석을 순서대로 보여 주고, 기존 경기 상황 가치 모델(M4)의 실제 계산을 연결한다. 새 예측기 학습, 외부 배포, LLM 및 자동 중계는 포함하지 않는다. 과거 경기 기록의 재생이며 실제 경기 당시의 실시간 정보 공개를 재현하는 서비스는 아니다.

## 실행

프로젝트 루트에서 기존 Python 3.12 환경을 사용한다. 별도 웹 프레임워크 설치는 필요 없다.

```powershell
Set-Location -LiteralPath 'D:/Programming/kbo-insight-ai'
& ./.venv/Scripts/python.exe -X utf8 -B -m src.replay --project-root . --port 8765
```

브라우저에서 `http://127.0.0.1:8765/`를 연다. 시즌과 경기를 선택하면 재생이 시작된다. 서버 종료는 실행 창에서 Ctrl+C를 사용한다. 다른 포트를 선택한 경우 URL의 포트도 바꾼다. 소스 저장소에서 실행하는 로컬 시연 계약이며 설치 배포판 및 외부 접근은 검증 대상이 아니다.

## 승인 자산

경로는 `kbo.toml`의 `processed_dir`, `models_dir`를 기준으로 한다. 서버 시작 시 아래 파일의 SHA-256과 M4 내부 저장 계약을 검증한다. 불일치 시 시작하지 않는다.

| 자산           | 프로젝트 기준 상대 경로                                                                                      | SHA-256                                                            |
| -------------- | ------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------ |
| 표준 검증 자료 | `data/processed/standard/e020dafedc8b4fd9ac6696d0e4e4a92e/verified-37b56c39caf5435e8fb2a17f993ec4df.sqlite3` | `15632b3b796ce255f4bc5038e6f680b214385beb47b9e21ebd1bb790b7962aee` |
| 모델 자료      | `data/processed/model_data/259b38decaac4ed68dd5a596cfbe4849/model_data.sqlite3`                              | `c8383a9d3e8930830a137d1b6791cbb26e2316dbbbdf4f0f436ceda9a43890d0` |
| 저장 M4        | `models/m4/52df3aae7b45406790165d4c871614b7/model.json`                                                      | `ac256bfacb9dbaa56e7fc3476fbb6541cd2b707b61e4c226e882ec4952f36a36` |

기존 모델 자료에서 유효 M4 타석이 하나 이상 있는 경기 수는 2023년 700/720, 2024년 698/720, 2025년 533/720, 2026년 614/720이다. 유효 타석 쌍은 총 200,181개다. 이는 웹에서 모든 경계가 지원된다는 의미가 아니며 실제 응답의 지원 상태를 확인한다. 기록 타석이 있는 2023~2026년 정규시즌 경기만 목록에 제공한다.

## 구조 및 책임

- `src/replay/data.py`: 읽기 전용 SQLite 조회, 경기·타석·시점 확인, 저장 M4 추론, 이닝 집계.
- `src/replay/__main__.py`: 루프백 HTTP 서버, 제한된 정적 파일과 JSON API.
- `src/replay/web/`: 브라우저 재생, 탭과 그래프, 사용자 요청 관리.
- `tests/replay/`: 통제된 자료의 시점·모델 연결·HTTP 계약 검사.

`m4_index`와 `m4_inputs`를 `sample_id`로 연결한다. `m4_targets`를 읽지 않는다. 승인 자산은 읽기 전용으로 연다. 표준 상태와 모델 입력의 식별자, 날짜, 공격팀, 점수, 주자, 아웃 및 원본 출처를 대조한다. `load_payload()`와 `value.plate_value(..., with_importance=False)`를 재사용한다. 화면에서 사용하지 않는 LI는 계산하지 않는다. M4의 예측값과 공식 종료 규칙값을 구분한다.

## HTTP 계약

응답은 JSON이며 스키마 식별자는 `inning-replay-v1`이다. GET만 사용한다. 서버는 `127.0.0.1`에 바인딩되며 동일 출처에서 웹과 API를 제공한다.

| 경로           | 요청                                         | 반환                                                        |
| -------------- | -------------------------------------------- | ----------------------------------------------------------- |
| `/api/health`  | 없음                                         | 자산 실행 ID, 예측기 이름, 응답 스키마                      |
| `/api/seasons` | 없음                                         | 기록이 있는 지원 시즌 배열                                  |
| `/api/games`   | `season=2025`                                | 날짜, 경기·팀 식별자 및 팀 표시명. 최종 점수 및 결과는 없음 |
| `/api/replay`  | `game_id`, `boundary`, 선택 `move`, `inning` | 지정 경계까지의 기록, 모델 입력·출력, 분석 및 관측 선수     |

예: `GET /api/replay?game_id=20250322LTLG0&boundary=20250322LTLG0%3A1&move=stay`.

재생 경계는 `game_id:pa_number`, 시작은 `game_id:0`이다. 직접 이동은 같은 경기의 실제 경계를 지정한다. `move=next`, `previous`, `next_inning`, `previous_inning`은 현재 경계를 기준으로 이동한다. `move=inning&inning=2`는 해당 이닝의 첫 기록 타석으로 이동한다. `move=full`은 명시적으로 전체 경기 분석을 요청한다. 브라우저는 전체 분석 응답을 별도로 유지하며 기존 재생 위치를 바꾸지 않는다.

### 응답과 후속 중계 연결

- `game`, `boundary`, `pa_number`, `mode`, `record_end`, `ending`: 경기와 현재 재생 경계. 종료 근거는 마지막 기록 경계에서만 반환된다.
- `events`, `current`: 현재까지 공개된 타석과 현재 타석. 타석의 `pair_id`는 `game_id:pa_number`이며 M4 상태 식별자는 `pair_id:pre`와 `pair_id:post`다.
- `current.m4.supported`, `reason`, `input`, `prediction`: 지원 여부 및 검산용 기존 M4 입력과 실제 계산값. `input`은 기존 `value.predict()`의 전후 상태 입력 계약을 따른다. `prediction`에는 LI를 제외한 `pre`, `post`, `wpa`, `actual_runs`, RE 변화 등 기존 계산값을 제공한다. 후속 작업에서 `current.m4.input`으로 기존 `value.predict()`를 호출하여 같은 상태의 WP/WPA를 검산할 수 있다.
- `innings`: 확인된 홈 공격 종료의 WP, 근거 경계, 직전 이닝 대비 %p, 이닝별 득점과 지원 상태. 비교 기준이 없으면 null이다.
- `major_plays`: 공개된 경계 내의 공격팀 관점 절대 WPA 상위 타석. 팀, 전후 확률, %p를 함께 반환한다.
- `starters`, `lineup`: 해당 위치까지 확인된 실제 관측 선발 근거 및 관측 타자 목록. 공식 선발 타순·수비 위치는 확정하지 않는다.

잘못된 요청은 400, 미등록 경기·경계는 404, 더 이동할 위치가 없으면 409, 비허용 Host는 403, 내부 자료 또는 모델 오류는 500이다. 정상 미지원은 200 응답 내 `supported=false`, 사유 코드 및 null 값으로 나타낸다. 대표 사유는 `standard_state_unavailable`, `m4_sample_missing`, `m4_pair_invalid`, `m4_state_excluded`다.

## 해석 및 제한

- 승리 확률은 해당 공격팀의 승리 사건 확률이다. 패배와 무승부는 비승리로 정의된다. 반대 팀 확률을 1-WP로 계산하지 않는다.
- 홈팀 그래프는 말 공격이 실제 종료된 지원 상태만 사용한다. 3아웃 또는 입증된 공식 종료만 해당한다. 홈 공격 생략 시 값은 null이며 보간하지 않는다. 종료 원인을 추측하지 않는다.
- 큰 변화 타석은 서로 다른 공격팀의 WP 수준을 직접 뺀 값이 아니라 동일 공격팀의 타석 전후 WPA를 사용한다.
- 기록되지 않은 타석·주자·선수 정보 및 미확인 상태를 임의 생성하지 않는다. 관측 타자 목록은 공식 라인업이 아니다. 시즌별 선수명 연결은 기록 재생을 위한 표시용으로만 쓰인다.
- 품질 검증과 M4 표본 채택은 사후 검증된 고정 자료에 따른다. 미래 타석, 최종 득점 및 사후 종료 근거를 앞선 API 응답에 노출하지 않지만, 당시 이용 가능한 정보만으로 자료 품질을 판단한 실시간 재현이라고 주장하지 않는다.
- 재생 속도는 브라우저 타이머의 목표 간격이며 실제 서버 응답 시간이 추가된다. 새 요청 중 일시정지는 다음 요청을 멈추지만 이미 진행 중인 요청의 응답은 도착할 수 있다.
- 개발용 로컬 서버이며 외부 배포, 사용자 인증, 대규모 트래픽 처리는 지원하지 않는다.

## 검증 계획과 증거 기록

사전 검증에서는 사용자 전달 로그를 기준으로 승인 자산 3개의 SHA-256 일치, M4 1.1.0 `logistic_core` 로딩 및 기존 대표 예제와 일치를 확인했다. 기준 판본은 `dc426b4531b56f96b880345d052be649623a3132`이다.

대표 경기 `20250322LTLG0`의 1번 타석은 황성빈 대 치리노스이며 표준 기록에서 삼진이다. 기존 M4 예제의 롯데 공격팀 관점 직전 WP 0.5109265910554903, 직후 WP 0.47556473163568924, WPA -0.03536185941980108을 인수한다. 이 경기의 기록 타석은 83개이며 9회말 홈 공격은 생략되었다. 신규 웹에서 이 값을 실제로 대조해야 한다.

아래는 신규 웹의 실행 검증 명령이다.

```powershell
Set-Location -LiteralPath 'D:/Programming/kbo-insight-ai'
$py = Join-Path (Get-Location).Path '.venv/Scripts/python.exe'
& $py -X utf8 -B -m unittest tests.replay.test_replay -v
& $py -X utf8 -B -m unittest tests.models.test_game_state_value tests.foundation.test_foundation -v
& $py -X utf8 -B -m unittest discover -s tests -p 'test_*.py'
```

신규 웹의 실제 서버 실행, 대표 API 수치 비교, 브라우저 재생·이동·탭 전환, 초기·중간·전체 경계 응답 비교, 정상 종료·끝내기·연장·생략·누락 및 회귀 검증 결과는 구현 적용 후 확인해야 한다. 작성 시점에는 신규 웹 검증이 미실행 상태이다. 결과와 실제 경기·타석 ID, 명령, 종료 코드, 지원 제한을 검증 후 업데이트한다.

관련 문서: [M4 상태와 예측 계약](game_state_value.md) · [저장 자산 실행 인수 안내](execution_handover.md)
