"use strict";

window.KboPredictions = (() => {
  const byId = (id) => document.getElementById(id);
  const decimal = (value) => (Number.isFinite(value) ? value.toFixed(2) : "—");
  const percent = (value) =>
    Number.isFinite(value) ? `${decimal(value * 100)}%` : "—";
  const labels = {
    games: "경기",
    pa: "타석",
    ab: "타수",
    bf: "상대 타자",
    outs: "아웃",
    hits: "안타",
    walks: "볼넷",
    home_runs: "홈런",
    strikeouts: "삼진",
    hbp: "몸에 맞는 공",
    pitches: "투구",
    hit_rate: "안타 비율",
    strikeout_rate: "삼진 비율",
    innings: "이닝",
    whip: "WHIP",
    k9: "K/9",
    bb9: "BB/9",
    hr9: "HR/9",
    kbb: "K/BB",
  };

  async function read(path, params, signal) {
    const response = await fetch(`${path}?${new URLSearchParams(params)}`, {
      signal,
    });
    const result = await response.json();
    if (!response.ok) {
      throw new Error(result.error || "저장 예측을 조회하지 못했습니다.");
    }

    return result;
  }

  function row(body, values) {
    const current = body.insertRow();
    for (const value of values) {
      current.insertCell().textContent = value;
    }
  }

  function sortedProbabilities(probabilities) {
    return Object.entries(probabilities).sort(
      (first, second) => second[1] - first[1],
    );
  }

  let gameId = null;
  let boundary = null;
  let gameRequest = null;
  let currentPa = null;

  let pregame;
  let scoreFormat = "mixed";
  let matchupRequest;
  let matchupResult;

  function expectedRuns(value) {
    if (!Number.isFinite(value)) {
      return "—";
    }

    switch (scoreFormat) {
      case "floor":
        return String(Math.floor(value));
      case "round":
        return String(Math.round(value));
      default:
        return decimal(value);
    }
  }

  function renderGame() {
    const output = byId("pregame-prediction");
    const score = byId("ml-expected-score");
    const title = byId("ml-score-title");
    const mixed = scoreFormat === "mixed";
    title.textContent = mixed
      ? "M1 · 경기 전 대표 예상 스코어 · 원정 : 홈"
      : "M1 · 경기 전 최종 기대득점 · 원정 : 홈";
    const representative = pregame?.representative_score;
    const finalScore = representative
      ? `${representative.away} : ${representative.home}`
      : "—";
    const expectedScore = pregame
      ? `${expectedRuns(pregame.away_expected_runs)} : ${expectedRuns(pregame.home_expected_runs)}`
      : "—";
    score.textContent = mixed ? finalScore : expectedScore;
    if (pregame) {
      const chance = pregame.result_probabilities;
      const label = mixed
        ? `기대득점 ${expectedScore}`
        : `대표 스코어 ${finalScore}`;
      output.textContent = `${label} · 원정 승 ${percent(chance.away)} · 무 ${percent(chance.tie)} · 홈 승 ${percent(chance.home)}`;
    }
  }

  function showMatchup(result) {
    const m2 = sortedProbabilities(
      result.m2.prediction?.probabilities ?? {},
    )[0];
    const last = result.m5.at(-1);
    const m5 = sortedProbabilities(last?.prediction?.pitch_type ?? {})[0];
    const actualPlate = result.m2.actual?.event;
    const actualPitch = last?.actual?.pitch_type;
    byId("matchup-other-models").replaceChildren(
      Object.assign(document.createElement("span"), {
        textContent: m2
          ? `M2 · 최상위 예측 ${eventName(m2[0])} ${percent(m2[1])}` +
            (actualPlate ? ` · 실제 ${eventName(actualPlate)}` : "")
          : "M2 · 타석 예측 미지원",
      }),
      Object.assign(document.createElement("span"), {
        textContent: m5
          ? `M5 · ${last.pitch_number}구 최상위 예상 구종 ${m5[0]} ${percent(m5[1])}` +
            (actualPitch ? ` · 실제 ${actualPitch}` : "")
          : "M5 · 투구 예측 미지원",
      }),
    );
  }

  function showPlayComparison(data) {
    const plate = byId("plate-probabilities");
    const pitches = byId("pitch-probabilities");
    const m2 = data.m2.prediction?.probabilities;
    plate.replaceChildren();
    pitches.replaceChildren();

    for (const [name, probability] of sortedProbabilities(m2 ?? {})) {
      row(plate, [
        eventName(name),
        percent(probability),
        data.m2.actual?.event === name ? "실제" : "",
      ]);
    }
    for (const { pitch_number, actual, prediction } of data.m5) {
      row(pitches, [
        pitch_number,
        actual ? `${actual.pitch_type} / ${actual.pitch_result}` : "—",
        formatAxis(prediction.pitch_type),
        formatAxis(prediction.pitch_result),
      ]);
    }

    const gameState = data.m4;
    byId("plate-state-values").textContent = gameState
      ? `공격팀 반이닝 잔여 기대득점 ${decimal(gameState.pre.remaining_expected_runs)} → ${decimal(gameState.post.remaining_expected_runs)} · ` +
        `타석 실제 득점 ${gameState.actual_runs} · 타석 득점 가치 ${decimal(gameState.run_value)} · ` +
        `타석 직전 상황 중요도 ${decimal(gameState.importance?.value)}`
      : "";
    const messages = [`타석 ${currentPa} 기준`];
    if (!m2) {
      messages.push("M2 타석 예측 미지원");
    }
    if (!data.m5.length) {
      messages.push("M5 투구 예측 미지원");
    }
    if (data.m1.actual) {
      messages.push(
        `공식 최종 점수 원정 ${data.m1.actual.away} : ${data.m1.actual.home} 홈`,
      );
    }
    plate.closest("table").hidden = !plate.rows.length;
    pitches.closest("table").hidden = !pitches.rows.length;
    byId("play-prediction-tables").hidden =
      !plate.rows.length && !pitches.rows.length;
    byId("play-prediction-status").textContent = messages.join(" · ");
  }

  async function refreshPlayPredictions() {
    const summary =
      state.tab === "replay" && byId("matchup-model-summary").open;
    const comparison = state.tab === "analysis";
    const output = summary
      ? byId("matchup-other-models")
      : byId("play-prediction-status");
    if (!summary && !comparison) {
      matchupRequest?.controller.abort();
      matchupRequest = null;
      return;
    }

    if (currentPa === null) {
      output.textContent = "첫 타석이 재생되면 예측과 실제 기록을 표시합니다.";
      return;
    }
    if (matchupResult?.boundary === boundary) {
      (summary ? showMatchup : showPlayComparison)(matchupResult.data);
      return;
    }

    output.textContent = `타석 ${currentPa}의 M2·M5 예측을 확인하고 있습니다.`;
    if (matchupRequest) {
      return;
    }

    // 재생 속도가 빨라도 한 요청만 진행하고, 응답 뒤에는 최신 타석만 조회한다.
    const request = { boundary, controller: new AbortController() };
    matchupRequest = request;
    try {
      const data = await read(
        "/api/replay-predictions",
        { game_id: gameId, boundary: request.boundary },
        request.controller.signal,
      );
      if (matchupRequest === request && request.boundary === boundary) {
        matchupResult = { boundary, data };
        void refreshPlayPredictions();
      }
    } catch (error) {
      if (matchupRequest === request && request.boundary === boundary) {
        const currentOutput =
          state.tab === "replay"
            ? byId("matchup-other-models")
            : byId("play-prediction-status");
        currentOutput.textContent = error.message;
      }
    } finally {
      if (matchupRequest === request) {
        matchupRequest = null;
        if (request.boundary !== boundary) {
          void refreshPlayPredictions();
        }
      }
    }
  }

  function replayChanged(snapshot) {
    const nextGame = snapshot?.game.game_id ?? null;
    const nextBoundary = snapshot?.boundary ?? null;

    const gameChanged = nextGame !== gameId;
    if (gameChanged) {
      gameId = nextGame;
      matchupRequest?.controller.abort();
      matchupRequest = null;
      matchupResult = null;
    }
    if (nextBoundary !== boundary || gameChanged) {
      boundary = nextBoundary;
      currentPa = snapshot?.current ? snapshot.pa_number : null;
      byId("play-prediction-status").textContent = "";
      byId("plate-state-values").textContent = "";
      byId("plate-probabilities").replaceChildren();
      byId("pitch-probabilities").replaceChildren();
      byId("play-prediction-tables").hidden = true;
    }
    void refreshPlayPredictions();

    if (!gameChanged) {
      return;
    }

    gameRequest?.abort();
    pregame = null;
    renderGame();
    byId("pregame-prediction").textContent = gameId
      ? "경기 전 예측 조회 중"
      : "";
    if (!gameId) {
      return;
    }

    const controller = new AbortController();
    gameRequest = controller;
    read(
      "/api/replay-predictions",
      {
        game_id: gameId,
        boundary: `${gameId}:0`,
      },
      controller.signal,
    )
      .then((data) => {
        if (gameRequest === controller && !controller.signal.aborted) {
          pregame = data.m1.prediction;
          if (!pregame) {
            byId("pregame-prediction").textContent =
              "M1 · 경기 전 입력 또는 저장 모델 미지원";
          }
          renderGame();
        }
      })
      .catch((error) => {
        if (gameRequest === controller && !controller.signal.aborted) {
          byId("pregame-prediction").textContent = error.message;
        }
      });
  }

  function formatAxis(probabilities) {
    return sortedProbabilities(probabilities)
      .map(([name, value]) => `${name} ${percent(value)}`)
      .join(" · ");
  }

  function connectReplay() {
    const modeNotes = {
      floor: "기대득점의 소수부를 버려 표시합니다.",
      round: "기대득점을 가장 가까운 정수로 표시합니다.",
      decimal: "기대득점을 소수 둘째 자리까지 표시합니다.",
      mixed:
        "대표 스코어는 정수, M1·M4 기대득점은 소수 둘째 자리까지 표시합니다.",
    };
    const modes = [...byId("score-format").querySelectorAll("button")];
    for (const button of modes) {
      button.addEventListener("click", () => {
        scoreFormat = button.dataset.scoreFormat;
        modes.forEach((item) =>
          item.setAttribute("aria-pressed", String(item === button)),
        );
        byId("score-format-note").textContent = modeNotes[scoreFormat];
        renderGame();
        document.dispatchEvent(new Event("kbo-score-format"));
      });
    }

    byId("matchup-model-summary").addEventListener(
      "toggle",
      refreshPlayPredictions,
    );
    byId("matchup-analysis-link").addEventListener("click", () =>
      byId("analysis-tab").click(),
    );
  }

  function connectPlayer(selection) {
    const form = byId("player-forecast-form");
    const output = byId("player-forecast-rows");
    const status = byId("player-forecast-status");
    const dates = byId("player-forecast-date");
    const suggested = byId("player-forecast-recommended");
    const submit = byId("player-forecast-submit");
    const formatDate = (iso) => (iso ? iso.replaceAll("-", ". ") : "");
    const results = byId("player-forecast-results");
    const periodStatus = byId("player-forecast-period-status");
    const periodButtons = [
      ...results.querySelectorAll("[data-forecast-period]"),
    ];
    let activePeriod = "7d";
    let forecast;

    let request;
    let datesRequest;
    let selectedPlayer;
    let recommended;

    function clearResult() {
      request?.abort();
      forecast = null;
      results.hidden = true;
      output.replaceChildren();
    }

    function reset() {
      clearResult();
      datesRequest?.abort();
      selectedPlayer = null;
      dates.replaceChildren();
      dates.disabled = submit.disabled = suggested.disabled = true;
      status.textContent = "";
    }

    async function refresh() {
      const params = selection();
      const key = params ? JSON.stringify(params) : null;
      if (!key || key === selectedPlayer) {
        return;
      }

      reset();
      selectedPlayer = key;
      const controller = new AbortController();
      datesRequest = controller;
      status.textContent = "선택할 수 있는 기준일을 찾고 있습니다.";

      try {
        const result = await read(
          "/api/player-prediction-dates",
          params,
          controller.signal,
        );
        if (controller.signal.aborted) {
          return;
        }

        for (const item of result.anchors) {
          const label =
            item.confirmed || item.partial
              ? `확정 ${item.confirmed}/3 · 일부 관측 ${item.partial}/3`
              : "관측 비교 자료 없음";
          dates.add(
            new Option(
              `${formatDate(item.anchor)} (월) · ${label}`,
              item.anchor,
            ),
          );
        }

        recommended = result.recommended;
        if (recommended) {
          dates.value = recommended;
          dates.disabled = submit.disabled = suggested.disabled = false;
          status.textContent = "비교 근거가 가장 많은 월요일을 선택했습니다.";
        } else {
          status.textContent =
            result.reason === "model_unavailable"
              ? "이 선수 유형의 승인 저장 모델을 불러올 수 없습니다."
              : "선택 선수와 구단에 연결된 2026년 사전 입력이 없습니다.";
        }
      } catch (error) {
        if (!controller.signal.aborted) {
          selectedPlayer = null;
          status.textContent = error.message;
        }
      }
    }

    function observedText(value, period, format, missing = "기록 미확인") {
      if (!Number.isFinite(value)) {
        return period?.scope === "unavailable" || !period
          ? "관측 미지원"
          : missing;
      }
      return `${format(value)}${period.scope === "partial_observed" ? " (부분)" : ""}`;
    }

    function periodDescription(period) {
      if (!period || period.scope === "unavailable") {
        return "관측 미지원 · 비교에 사용할 관측값이 없습니다.";
      }
      if (period.scope === "confirmed") {
        return "확정 · 선택한 기간의 검증된 관측값입니다.";
      }

      const end = formatDate(period.observed_through_exclusive);
      const reason =
        period.status === "partial_unfinished"
          ? "기간이 끝나지 않았습니다."
          : period.status === "partial"
            ? "일부 기록이 누락됐거나 품질 기준을 통과하지 못했습니다."
            : "기간 전체의 기록을 확정할 수 없습니다.";
      return `일부 관측 · ${end} 전까지 확인된 경기만 집계했습니다. ${reason}`;
    }

    function difference(value, observed, period, rate = false) {
      if (
        period?.scope !== "confirmed" ||
        !Number.isFinite(value) ||
        !Number.isFinite(observed)
      ) {
        return "—";
      }
      const rounded = Number(
        ((observed - value) * (rate ? 100 : 1)).toFixed(2),
      );
      return `${rounded > 0 ? "+" : ""}${rounded === 0 ? "0.00" : decimal(rounded)}${rate ? "%p" : ""}`;
    }

    function renderPeriod() {
      if (!forecast) {
        return;
      }

      const prediction = forecast.prediction.periods[activePeriod];
      const actual = forecast.actual?.[activePeriod];
      const active = periodButtons.find(
        (button) => button.dataset.forecastPeriod === activePeriod,
      );
      periodStatus.textContent = `${active.textContent} · ${formatDate(forecast.prediction.sample_date)} 기준 · ${periodDescription(actual)}`;
      output.replaceChildren();

      for (const [metric, value] of Object.entries(prediction.counts)) {
        const observed = actual?.counts?.[metric];
        row(output, [
          labels[metric] ?? metric,
          decimal(value),
          observedText(observed, actual, String),
          difference(value, observed, actual),
        ]);
      }
      for (const [metric, value] of Object.entries(prediction.derived)) {
        const rate = metric.endsWith("_rate");
        const format = rate ? percent : decimal;
        const observed = actual?.derived?.[metric];
        row(output, [
          labels[metric] ?? metric,
          Number.isFinite(value) ? format(value) : "분모 없음",
          observedText(observed, actual, format, "분모 없음"),
          difference(value, observed, actual, rate),
        ]);
      }
    }

    for (const button of periodButtons) {
      button.addEventListener("click", () => {
        activePeriod = button.dataset.forecastPeriod;
        periodButtons.forEach((item) =>
          item.setAttribute("aria-pressed", String(item === button)),
        );
        renderPeriod();
      });
    }

    dates.addEventListener("change", () => {
      clearResult();
      status.textContent = "";
    });
    suggested.addEventListener("click", () => {
      dates.value = recommended;
      form.requestSubmit();
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const params = selection();
      if (!params || !dates.value) {
        return;
      }

      clearResult();
      const controller = new AbortController();
      request = controller;
      status.textContent = "선수 예측을 계산하고 있습니다.";

      try {
        const result = await read(
          "/api/player-prediction",
          {
            ...params,
            anchor: dates.value,
          },
          controller.signal,
        );
        if (request !== controller || controller.signal.aborted) {
          return;
        }

        if (!result.prediction) {
          status.textContent = "이 기준일에 사용할 예측 입력이 없습니다.";
          return;
        }

        forecast = result;
        renderPeriod();
        results.hidden = false;
        status.textContent = "";
      } catch (error) {
        if (!controller.signal.aborted) {
          status.textContent = error.message;
        }
      }
    });

    return { refresh, reset };
  }

  return { connectPlayer, connectReplay, replayChanged, expectedRuns };
})();
