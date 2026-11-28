"use strict";

const BASE_INTERVAL_MS = 1600;
const SVG_NS = "http://www.w3.org/2000/svg";

const EVENT_NAMES = {
  single: "안타",
  double: "2루타",
  triple: "3루타",
  home_run: "홈런",
  walk: "볼넷",
  intentional_walk: "고의4구",
  hit_by_pitch: "몸에 맞는 공",
  strikeout: "삼진",
  field_out: "범타",
  fielders_choice: "야수선택",
  field_error: "실책",
  double_play: "병살타",
  grounded_into_double_play: "병살타",
  triple_play: "삼중살",
  sac_fly: "희생플라이",
  sac_bunt: "희생번트",
  catcher_interference: "타격방해",
};

const REASONS = {
  standard_state_unavailable: "표준 상태 품질 미지원",
  m4_sample_missing: "M4 표본 없음",
  m4_pair_invalid: "M4 전후 상태 연결 미지원",
  m4_state_excluded: "M4 품질 기준 제외 상태",
  home_half_end_unavailable: "홈 공격 종료 미확인",
  home_half_end_invalid: "홈 공격 종료 근거 불일치",
  home_half_omitted: "홈 공격 생략",
};

const ENDINGS = {
  record_end_unconfirmed: "기록 종료 · 공식 종료 근거 미확인",
  home_half_omitted: "경기 종료 · 홈 공격 생략",
  observed_walkoff_pattern: "경기 종료 · 관측 끝내기 패턴",
  confirmed_tie: "공식 무승부 종료",
  confirmed_three_outs: "공식 3아웃 종료",
  confirmed_partial_final: "공식 부분 반이닝 종료",
};

const state = {
  gameId: null,
  replay: null,
  fullAnalysis: null,
  tab: "replay",
  playing: false,
  busy: false,
  timer: null,
  generation: 0,
};

const $ = (id) => document.getElementById(id);

function text(id, value) {
  $(id).textContent = value ?? "—";
}

function percent(value) {
  return Number.isFinite(value) ? `${(value * 100).toFixed(2)}%` : "—";
}

function points(value) {
  if (!Number.isFinite(value)) {
    return "—";
  }

  const rounded = Number(value.toFixed(2));
  const sign = rounded > 0 ? "+" : "";

  return `${sign}${rounded.toFixed(2)}%p`;
}

function changeClass(node, value) {
  node.classList.remove("positive", "negative");

  if (value > 0) {
    node.classList.add("positive");
  } else if (value < 0) {
    node.classList.add("negative");
  }
}

function eventName(event) {
  return event ? (EVENT_NAMES[event] ?? event) : "미확인";
}

function halfName(half) {
  return half === "top" ? "초" : "말";
}

function participantName(player) {
  if (!player) {
    return "미확인";
  }

  return player.name ?? `${player.player_id} (이름 미확인)`;
}

function notice(message, error = false) {
  text("notice", message);
  $("notice").classList.toggle("error", error);
}

function reasonName(reason) {
  return REASONS[reason] ?? "지원 근거 미확인";
}

async function api(path, parameters = {}) {
  const query = new URLSearchParams(parameters);
  const suffix = query.size ? `?${query.toString()}` : "";

  const response = await fetch(`${path}${suffix}`, {
    cache: "no-store",
  });

  const data = await response.json();

  if (!response.ok) {
    throw new Error(data.error ?? `HTTP ${response.status}`);
  }

  return data;
}

function option(select, value, label) {
  const element = document.createElement("option");
  element.value = value;
  element.textContent = label;
  select.append(element);
}

function stopPlayback() {
  state.playing = false;
  clearTimeout(state.timer);
  state.timer = null;
  updateControls();
}

function updateControls() {
  const active = Boolean(state.replay);
  const ready = active && !state.busy;
  const atStart = !active || state.replay.pa_number === 0;
  const atEnd = !active || state.replay.record_end;

  for (const id of [
    "previous-inning",
    "previous-pa",
    "seek-inning",
    "seek-pa",
    "prefix-analysis",
    "full-analysis",
  ]) {
    $(id).disabled = !ready;
  }

  $("previous-inning").disabled = !ready || atStart;
  $("previous-pa").disabled = !ready || atStart;
  $("next-inning").disabled = !ready || atEnd;
  $("next-pa").disabled = !ready || atEnd;
  $("play").disabled = !active || atEnd || (state.busy && !state.playing);

  text("play", state.playing ? "일시정지" : "재생");
}

function schedulePlayback() {
  clearTimeout(state.timer);

  if (!state.playing || !state.replay || state.replay.record_end) {
    stopPlayback();
    return;
  }

  const delay = BASE_INTERVAL_MS / Number($("speed").value);

  state.timer = setTimeout(async () => {
    await moveReplay("next", {}, true);

    if (state.playing) {
      schedulePlayback();
    }
  }, delay);
}

function startPlayback() {
  if (!state.replay || state.busy || state.replay.record_end) {
    return;
  }

  state.playing = true;
  updateControls();
  schedulePlayback();
}

function setTab(tab) {
  state.tab = tab;

  $("replay-panel").hidden = tab !== "replay";
  $("analysis-panel").hidden = tab !== "analysis";

  for (const name of ["replay", "analysis"]) {
    const active = name === tab;
    $(`${name}-tab`).classList.toggle("active", active);
    $(`${name}-tab`).setAttribute("aria-pressed", String(active));
  }

  if (tab === "analysis") {
    stopPlayback();
    renderAnalysis();
  }
}

function clearGame() {
  stopPlayback();
  state.generation += 1;
  state.gameId = null;
  state.replay = null;
  state.fullAnalysis = null;
  state.busy = false;
  renderReplay();
  renderAnalysis();
  updateControls();
}

async function loadGames() {
  clearGame();

  const generation = state.generation;
  const season = $("season").value;
  const select = $("game");

  select.replaceChildren();
  option(select, "", "경기 선택");
  select.disabled = true;

  if (!season) {
    return;
  }

  try {
    const result = await api("/api/games", { season });

    if (generation !== state.generation) {
      return;
    }

    for (const game of result.games) {
      option(
        select,
        game.game_id,
        `${game.date} · ${game.away_team} vs ${game.home_team}` +
          ` · ${game.game_id}`,
      );
    }

    select.disabled = result.games.length === 0;
    notice(`${season}년 재생 기록 보유 경기 ${result.games.length}개`);
  } catch (error) {
    if (generation === state.generation) {
      notice(error.message, true);
    }
  }
}

async function loadGame() {
  clearGame();

  const gameId = $("game").value;

  if (!gameId) {
    return;
  }

  state.gameId = gameId;
  state.busy = true;

  const generation = state.generation;

  updateControls();

  try {
    const data = await api("/api/replay", {
      game_id: gameId,
      boundary: `${gameId}:0`,
      move: "stay",
    });

    if (generation !== state.generation) {
      return;
    }

    state.replay = data;
    setTab("replay");
    renderReplay();

    notice("경기 기록을 불러왔습니다. 자동 재생을 시작합니다.");
  } catch (error) {
    if (generation === state.generation) {
      notice(error.message, true);
    }
  } finally {
    if (generation === state.generation) {
      state.busy = false;
      updateControls();

      if (state.replay) {
        startPlayback();
      }
    }
  }
}

async function moveReplay(move, extra = {}, automatic = false) {
  if (!state.replay || state.busy) {
    return;
  }

  if (!automatic) {
    stopPlayback();
  }

  state.busy = true;
  const generation = state.generation;
  updateControls();

  try {
    const data = await api("/api/replay", {
      game_id: state.gameId,
      boundary: state.replay.boundary,
      move,
      ...extra,
    });

    if (generation !== state.generation) {
      return;
    }

    state.replay = data;

    // 이동 이후 전체 분석 모드를 유지하지 않아
    // 기본 재생 화면에 사후 정보가 남지 않게 한다.
    state.fullAnalysis = null;

    renderReplay();
    renderAnalysis();

    if (data.record_end) {
      stopPlayback();
    }

    notice(
      data.record_end
        ? (ENDINGS[data.ending.kind] ?? "기록 종료")
        : `현재 타석: ${data.pa_number}`,
    );
  } catch (error) {
    if (generation === state.generation) {
      stopPlayback();
      notice(error.message, true);
    }
  } finally {
    if (generation === state.generation) {
      state.busy = false;
      updateControls();
    }
  }
}

async function requestFullAnalysis() {
  if (!state.replay || state.busy) {
    return;
  }

  stopPlayback();
  state.busy = true;

  const generation = state.generation;

  updateControls();

  try {
    const data = await api("/api/replay", {
      game_id: state.gameId,
      boundary: state.replay.boundary,
      move: "full",
    });

    if (generation !== state.generation) {
      return;
    }

    // 전체 분석은 별도 상태로 보관한다.
    // 기존 리플레이 경계는 변경하지 않는다.
    state.fullAnalysis = data;
    renderAnalysis();

    notice("전체 경기 분석 모드입니다. 리플레이 위치는 유지됩니다.");
  } catch (error) {
    if (generation === state.generation) {
      notice(error.message, true);
    }
  } finally {
    if (generation === state.generation) {
      state.busy = false;
      updateControls();
    }
  }
}

function selectPlay(boundary) {
  setTab("replay");
  moveReplay("stay", { boundary });
}

function renderBases(post) {
  const bases = post?.bases ?? [];

  for (let index = 1; index <= 3; index += 1) {
    $(`base${index}`).classList.toggle(
      "occupied",
      post != null && bases[index - 1] != null,
    );

    $(`base${index}`).classList.toggle("unknown", post == null);

    $(`out${index}`).classList.toggle(
      "active",
      post != null && post.outs >= index,
    );
  }

  text("outs-text", post?.outs ?? "—");

  if (!post) {
    text("runners", "주자 미확인");
    return;
  }

  const occupied = bases
    .map((player, index) => (player == null ? null : `${index + 1}루`))
    .filter(Boolean);

  text("runners", occupied.join(" · ") || "주자 없음");
}

function renderTimeline(data) {
  const container = $("timeline");

  container.replaceChildren();

  if (!data?.events.length) {
    const element = document.createElement("span");
    element.className = "muted";
    element.textContent = "재생 기록 없음";
    container.append(element);
    return;
  }

  const major = new Set(data.major_plays.map((play) => play.boundary));

  for (const event of data.events) {
    const button = document.createElement("button");

    button.type = "button";
    button.textContent =
      `${event.inning}${halfName(event.half)}` + ` · ${event.pa_number}`;

    button.title = eventName(event.event);

    button.classList.toggle("current", event.boundary === data.boundary);

    button.classList.toggle("major", major.has(event.boundary));

    button.addEventListener("click", () => selectPlay(event.boundary));

    container.append(button);
  }
}

function renderPlayers(data) {
  for (const side of ["away", "home"]) {
    text(
      `${side}-lineup-title`,
      data?.game[`${side}_team`] ?? (side === "away" ? "원정팀" : "홈팀"),
    );

    const starter = data?.starters[side];

    text(
      `${side}-starter`,
      starter
        ? `관측 선발: ${starter.name} (${starter.method})`
        : "선발투수 미확인",
    );

    const list = $(`${side}-lineup`);
    list.replaceChildren();

    for (const batter of data?.lineup[side] ?? []) {
      const element = document.createElement("li");

      element.textContent = participantName(batter);
      list.append(element);
    }
  }
}

function renderReplay() {
  const data = state.replay;
  const current = data?.current;
  const post = current?.post;

  text("away-name", data?.game.away_team ?? "원정");
  text("home-name", data?.game.home_team ?? "홈");

  text(
    "inning-label",
    current
      ? `${current.inning}회 ${halfName(current.half)}`
      : data
        ? "재생 시작 전"
        : "경기 선택 전",
  );

  text("away-score", post?.away_score);
  text("home-score", post?.home_score);

  text("batter", participantName(current?.batter));
  text("pitcher", participantName(current?.pitcher));

  if (current?.participant_changed) {
    text(
      "batter",
      `${participantName(current.batter)} → ` +
        participantName(current.end_batter),
    );

    text(
      "pitcher",
      `${participantName(current.pitcher)} → ` +
        participantName(current.end_pitcher),
    );
  }

  text("event-name", current ? eventName(current.event) : "—");
  text("position", `타석 ${data?.pa_number ?? 0}`);

  renderBases(post);

  const prediction = current?.m4.prediction;
  const change = prediction ? prediction.wpa * 100 : null;

  text(
    "perspective",
    current ? `${current.attacking_team} 공격팀 관점` : "공격팀 관점",
  );

  text("pre-wp", percent(prediction?.pre.win_probability));
  text("post-wp", percent(prediction?.post.win_probability));
  text("wpa", points(change));
  changeClass($("wpa"), change);

  text(
    "model-reason",
    prediction
      ? `저장 M4 · ${prediction.post.win_method}`
      : current
        ? reasonName(current.m4.reason)
        : "모델 지원 상태 미확인",
  );

  text(
    "model-evidence",
    current
      ? JSON.stringify(
          {
            pair_id: current.pair_id,
            source: current.source,
            model: data.model,
            m4: current.m4,
            ending: data.ending,
          },
          null,
          2,
        )
      : "—",
  );

  $("pa-input").value = data?.pa_number ?? 0;

  if (current) {
    $("inning-input").value = current.inning;
  }

  renderTimeline(data);
  renderPlayers(data);
  updateControls();
}

function svgElement(name, attrs, content = null) {
  const element = document.createElementNS(SVG_NS, name);

  for (const [key, value] of Object.entries(attrs)) {
    element.setAttribute(key, String(value));
  }

  if (content !== null) {
    element.textContent = content;
  }

  return element;
}

function renderChart(innings) {
  const svg = $("wp-chart");
  svg.replaceChildren();

  const left = 55;
  const right = 710;
  const top = 20;
  const bottom = 260;

  const count = Math.max(innings.length, 1);

  const x = (inning) =>
    count === 1
      ? (left + right) / 2
      : left + ((right - left) * (inning - 1)) / (count - 1);

  const y = (probability) => bottom - (bottom - top) * probability;

  for (const probability of [0, 0.25, 0.5, 0.75, 1]) {
    svg.append(
      svgElement("line", {
        x1: left,
        x2: right,
        y1: y(probability),
        y2: y(probability),
        class: "chart-grid",
      }),
      svgElement(
        "text",
        {
          x: left - 8,
          y: y(probability) + 4,
          "text-anchor": "end",
          class: "chart-label",
        },
        `${probability * 100}%`,
      ),
    );
  }

  let previous = null;
  let supported = 0;

  for (const inning of innings) {
    svg.append(
      svgElement(
        "text",
        {
          x: x(inning.inning),
          y: 286,
          "text-anchor": "middle",
          class: "chart-label",
        },
        `${inning.inning}회`,
      ),
    );

    const probability = inning.home_win_probability;

    if (!Number.isFinite(probability)) {
      previous = null;
      continue;
    }

    supported += 1;

    if (previous !== null) {
      svg.append(
        svgElement("line", {
          x1: x(previous.inning),
          y1: y(previous.home_win_probability),
          x2: x(inning.inning),
          y2: y(probability),
          class: "chart-line",
        }),
      );
    }

    const point = svgElement("circle", {
      cx: x(inning.inning),
      cy: y(probability),
      r: 5,
      class: "chart-point",
    });

    point.append(
      svgElement("title", {}, `${inning.inning}회말 · ${percent(probability)}`),
    );

    svg.append(point);

    previous = inning;
  }

  if (!supported) {
    svg.append(
      svgElement(
        "text",
        {
          x: (left + right) / 2,
          y: 125,
          "text-anchor": "middle",
          class: "chart-label",
        },
        "확인된 홈 공격 종료 확률 없음",
      ),
    );
  }
}

function tableCell(row, value, change = null) {
  const element = document.createElement("td");
  element.textContent = value ?? "—";

  if (change !== null) {
    changeClass(element, change);
  }

  row.append(element);
  return element;
}

function playCell(row, label, boundary) {
  const cell = document.createElement("td");
  const button = document.createElement("button");

  button.type = "button";
  button.textContent = label;
  button.addEventListener("click", () => selectPlay(boundary));

  cell.append(button);
  row.append(cell);
}

function inningScore(value, status) {
  if (Number.isInteger(value)) {
    return String(value);
  }

  return status === "omitted"
    ? "생략"
    : status === "pending"
      ? "진행 중"
      : "미확인";
}

function analysisData() {
  return state.fullAnalysis ?? state.replay;
}

function renderInningRows(innings) {
  const body = $("inning-rows");
  body.replaceChildren();

  for (const inning of innings) {
    const row = document.createElement("tr");

    tableCell(row, `${inning.inning}회`);

    tableCell(row, inningScore(inning.away_runs, inning.away_status));

    tableCell(row, inningScore(inning.home_runs, inning.home_status));

    const wpCell = tableCell(row, percent(inning.home_win_probability));

    if (inning.home_wp_reason) {
      wpCell.title = reasonName(inning.home_wp_reason);
    }

    tableCell(
      row,
      points(inning.home_win_change_pp),
      inning.home_win_change_pp,
    );

    if (inning.home_wp_boundary) {
      playCell(row, "장면 이동", inning.home_wp_boundary);
    } else {
      tableCell(row, reasonName(inning.home_wp_reason));
    }

    body.append(row);
  }
}

function renderMajorRows(plays) {
  const body = $("major-rows");
  body.replaceChildren();

  for (const play of plays) {
    const row = document.createElement("tr");

    playCell(row, `타석 ${play.pa_number}`, play.boundary);

    tableCell(row, `${play.inning}회 ${halfName(play.half)}`);

    tableCell(row, play.attacking_team);
    tableCell(row, eventName(play.event));
    tableCell(row, percent(play.pre_win_probability));
    tableCell(row, percent(play.post_win_probability));
    tableCell(row, points(play.wpa_pp), play.wpa_pp);

    body.append(row);
  }
}

function renderComparison() {
  const innings = analysisData()?.innings ?? [];

  const first = innings.find(
    (item) => item.inning === Number($("compare-a").value),
  );

  const second = innings.find(
    (item) => item.inning === Number($("compare-b").value),
  );

  const container = $("compare-result");
  container.replaceChildren();

  if (!first || !second) {
    container.textContent = "비교할 이닝이 없습니다.";
    return;
  }

  const title = document.createElement("h3");

  title.textContent = `${first.inning}회 vs ${second.inning}회`;

  container.append(title);

  for (const inning of [first, second]) {
    const line = document.createElement("p");

    line.textContent =
      `${inning.inning}회 · 원정 ` +
      inningScore(inning.away_runs, inning.away_status) +
      " / 홈 " +
      inningScore(inning.home_runs, inning.home_status) +
      ` · 홈 승리 확률 ${percent(inning.home_win_probability)}`;

    container.append(line);
  }

  const difference =
    Number.isFinite(first.home_win_probability) &&
    Number.isFinite(second.home_win_probability)
      ? (second.home_win_probability - first.home_win_probability) * 100
      : null;

  const change = document.createElement("strong");

  change.textContent =
    difference === null
      ? "비교 확률 미지원"
      : `홈 승리 확률 차이: ${points(difference)}`;

  changeClass(change, difference);
  container.append(change);
}

function resetCompareOptions(innings) {
  for (const id of ["compare-a", "compare-b"]) {
    const select = $(id);
    const previous = select.value;

    select.replaceChildren();

    for (const inning of innings) {
      option(select, inning.inning, `${inning.inning}회`);
    }

    if (innings.some((inning) => String(inning.inning) === previous)) {
      select.value = previous;
    } else if (id === "compare-b" && innings.length) {
      select.value = String(innings.at(-1).inning);
    }
  }
}

function renderAnalysis() {
  const data = analysisData();
  const innings = data?.innings ?? [];

  text(
    "analysis-mode",
    state.fullAnalysis
      ? "전체 경기 분석 · 사용자가 전체 공개를 요청함"
      : `현재 재생 위치까지 분석 · 타석 ${data?.pa_number ?? 0}`,
  );

  renderChart(innings);
  renderInningRows(innings);
  renderMajorRows(data?.major_plays ?? []);

  text(
    "ending-status",
    data?.ending
      ? ENDINGS[data.ending.kind] +
          (data.ending.extra_innings ? " · 연장 경기" : "")
      : "현재 경계에서 종료 정보는 공개되지 않았습니다.",
  );

  resetCompareOptions(innings);
  renderComparison();
}

async function initialize() {
  updateControls();
  renderChart([]);

  try {
    const health = await api("/api/health");
    const seasons = await api("/api/seasons");

    text("connection", "M4 연결 완료");

    for (const season of seasons.seasons) {
      option($("season"), season, `${season} 시즌`);
    }

    notice(`저장 모델: ${health.predictor} · 시즌을 선택하세요.`);
  } catch (error) {
    text("connection", "서버 연결 실패");
    notice(error.message, true);
  }
}

$("season").addEventListener("change", loadGames);
$("game").addEventListener("change", loadGame);

$("replay-tab").addEventListener("click", () => setTab("replay"));

$("analysis-tab").addEventListener("click", () => setTab("analysis"));

$("play").addEventListener("click", () => {
  if (state.playing) {
    stopPlayback();
  } else {
    startPlayback();
  }
});

$("speed").addEventListener("change", () => {
  if (state.playing && !state.busy) {
    schedulePlayback();
  }
});

$("previous-pa").addEventListener("click", () => moveReplay("previous"));

$("next-pa").addEventListener("click", () => moveReplay("next"));

$("previous-inning").addEventListener("click", () =>
  moveReplay("previous_inning"),
);

$("next-inning").addEventListener("click", () => moveReplay("next_inning"));

$("seek-inning").addEventListener("click", () => {
  const input = $("inning-input");

  if (input.reportValidity()) {
    moveReplay("inning", { inning: input.value });
  }
});

$("seek-pa").addEventListener("click", () => {
  const input = $("pa-input");

  if (state.gameId && input.reportValidity()) {
    moveReplay("stay", {
      boundary: `${state.gameId}:${input.value}`,
    });
  }
});

$("full-analysis").addEventListener("click", requestFullAnalysis);

$("prefix-analysis").addEventListener("click", () => {
  state.fullAnalysis = null;
  renderAnalysis();
});

$("compare-a").addEventListener("change", renderComparison);

$("compare-b").addEventListener("change", renderComparison);

initialize();
