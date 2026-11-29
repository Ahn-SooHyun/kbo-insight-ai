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
  let replayRequest = null;
  let gameRequest = null;

  function renderGame(data) {
    const estimate = data.m1.prediction;
    const output = byId("pregame-prediction");
    if (!estimate) {
      output.textContent = "경기 전 예상 점수를 제공할 수 없습니다.";
      return;
    }

    const score = estimate.representative_score;
    const chance = estimate.result_probabilities;
    output.textContent =
      `경기 전 예상 원정 ${score.away} : ${score.home} 홈 · ` +
      `기대득점 ${decimal(estimate.away_expected_runs)} : ${decimal(estimate.home_expected_runs)} · ` +
      `홈 승 ${percent(chance.home)} / 무 ${percent(chance.tie)} / 원정 승 ${percent(chance.away)}`;
  }

  function replayChanged(snapshot) {
    const nextGame = snapshot?.game.game_id ?? null;
    const nextBoundary = snapshot?.boundary ?? null;

    if (nextBoundary !== boundary) {
      boundary = nextBoundary;
      replayRequest?.abort();
      byId("play-prediction-status").textContent = "";
      byId("plate-state-values").textContent = "";
      byId("plate-probabilities").replaceChildren();
      byId("pitch-probabilities").replaceChildren();
      byId("load-play-predictions").disabled = !snapshot?.current;
    }

    if (nextGame === gameId) {
      return;
    }

    gameId = nextGame;
    gameRequest?.abort();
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
          renderGame(data);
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

  function connectReplay(stopPlayback, eventName) {
    byId("load-play-predictions").addEventListener("click", async () => {
      if (!gameId || !boundary) {
        return;
      }

      stopPlayback();
      replayRequest?.abort();
      const controller = new AbortController();
      replayRequest = controller;
      byId("play-prediction-status").textContent =
        "현재 타석의 예측을 계산하는 중입니다.";

      try {
        const data = await read(
          "/api/replay-predictions",
          {
            game_id: gameId,
            boundary,
          },
          controller.signal,
        );
        if (replayRequest !== controller || controller.signal.aborted) {
          return;
        }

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
        if (gameState) {
          byId("plate-state-values").textContent =
            `공격팀 반이닝 잔여 기대득점 ${decimal(gameState.pre.remaining_expected_runs)} → ` +
            `${decimal(gameState.post.remaining_expected_runs)} · ` +
            `타석 실제 득점 ${gameState.actual_runs} · 타석 득점 가치 ${decimal(gameState.run_value)} · ` +
            `타석 직전 상황 중요도 ${decimal(gameState.importance?.value)}`;
        }

        const messages = [];
        if (!m2) {
          messages.push("비교 가능한 타석 결과 예측이 없습니다.");
        }
        if (!data.m5.length) {
          messages.push("비교 가능한 실제 투구와 예측이 없습니다.");
        }
        if (data.m1.actual) {
          messages.push(
            `공식 최종 점수 원정 ${data.m1.actual.away} : ${data.m1.actual.home} 홈`,
          );
        }
        byId("play-prediction-status").textContent = messages.join(" ");
      } catch (error) {
        if (replayRequest === controller && !controller.signal.aborted) {
          byId("play-prediction-status").textContent = error.message;
        }
      }
    });
  }

  function connectPlayer(selection) {
    const form = byId("player-forecast-form");
    const output = byId("player-forecast-rows");
    const status = byId("player-forecast-status");
    let request = null;

    function reset() {
      request?.abort();
      output.replaceChildren();
      status.textContent = "";
    }

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      reset();
      const params = selection();
      if (!params) {
        return;
      }

      const controller = new AbortController();
      request = controller;
      status.textContent = "선수 예측 계산 중";

      try {
        const result = await read(
          "/api/player-prediction",
          {
            ...params,
            anchor: byId("player-forecast-date").value,
          },
          controller.signal,
        );
        if (request !== controller || controller.signal.aborted) {
          return;
        }

        if (!result.prediction) {
          status.textContent =
            "선택 선수의 해당 월요일 사전 입력 자료가 없습니다.";
          return;
        }

        for (const [period, title] of [
          ["7d", "7일"],
          ["28d", "28일"],
          ["remaining", "잔여 시즌"],
        ]) {
          const prediction = result.prediction.periods[period];
          for (const [metric, value] of Object.entries(prediction.counts)) {
            const actual = result.actual?.[period]?.counts?.[metric];
            row(output, [
              title,
              labels[metric] ?? metric,
              decimal(value),
              actual ?? "—",
            ]);
          }
          for (const [metric, value] of Object.entries(prediction.derived)) {
            const format = metric.endsWith("_rate") ? percent : decimal;
            row(output, [
              title,
              labels[metric] ?? metric,
              format(value),
              format(result.actual?.[period]?.derived?.[metric]),
            ]);
          }
        }

        status.textContent = `${result.prediction.sample_date} KST 기준 · —는 비교 관측값 미지원`;
      } catch (error) {
        if (request === controller && !controller.signal.aborted) {
          status.textContent = error.message;
        }
      }
    });

    return reset;
  }

  return { connectPlayer, connectReplay, replayChanged };
})();
