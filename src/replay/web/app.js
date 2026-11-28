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
  teamId: null,
  seasons: [],
  games: [],
  gameId: null,
  replay: null,
  fullAnalysis: null,
  tab: "replay",
  playing: false,
  timer: null,
  generation: 0,
  playbackEpoch: 0,
  request: null,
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

function reasonName(reason) {
  return REASONS[reason] ?? "지원 근거 미확인";
}

function notice(message, error = false) {
  text("notice", message);
  $("notice").classList.toggle("error", error);
}

async function api(path, parameters = {}, signal = undefined) {
  const query = new URLSearchParams(parameters).toString();
  const suffix = query ? `?${query}` : "";

  const response = await fetch(`${path}${suffix}`, {
    cache: "no-store",
    signal,
  });

  const data = await response.json();

  if (!response.ok) {
    throw new Error(data.error ?? `HTTP ${response.status}`);
  }

  return data;
}

function option(select, value, label) {
  const element = document.createElement("option");

  element.value = String(value);
  element.textContent = label;

  select.append(element);
}

/* 경기 선택 */

function fillSelect(id, placeholder, entries = []) {
  const select = $(id);

  select.replaceChildren();
  option(select, "", placeholder);

  for (const entry of entries) {
    option(select, entry.value, entry.label);
  }

  select.disabled = entries.length === 0;
}

function resetDates() {
  fillSelect("month", "월 선택");
  fillSelect("day", "일 선택");
  fillSelect("game", "경기 선택");
}

function selectTeam(teamId) {
  if (state.teamId === teamId) {
    return;
  }

  clearGame();

  state.teamId = teamId;
  state.games = [];

  for (const button of document.querySelectorAll(".team-button")) {
    button.setAttribute(
      "aria-pressed",
      String(Number(button.dataset.team) === teamId),
    );
  }

  fillSelect(
    "season",
    "연도 선택",
    state.seasons.map((season) => ({
      value: season,
      label: `${season}년`,
    })),
  );

  resetDates();

  notice("선택한 팀의 경기 연도를 선택하세요.");
}

async function loadGames() {
  clearGame();

  const season = $("season").value;
  const teamId = state.teamId;
  const generation = state.generation;

  state.games = [];
  resetDates();

  if (!season || teamId === null) {
    notice("팀과 연도를 선택하세요.");
    return;
  }

  notice("선택한 팀의 경기 기록을 불러오는 중입니다.");

  try {
    const result = await api("/api/games", { season });

    if (generation !== state.generation) {
      return;
    }

    // 홈 또는 원정으로 참가한 실제 경기만 선택한다.
    state.games = result.games.filter(
      (game) => game.home_team_id === teamId || game.away_team_id === teamId,
    );

    const months = [
      ...new Set(state.games.map((game) => game.date.slice(5, 7))),
    ].sort();

    fillSelect(
      "month",
      "월 선택",
      months.map((month) => ({
        value: month,
        label: `${Number(month)}월`,
      })),
    );

    notice(
      state.games.length
        ? `${season}년 경기 ${state.games.length}개 · 월을 선택하세요.`
        : "해당 팀과 연도의 재생 가능 경기 기록이 없습니다.",
    );
  } catch (error) {
    if (generation === state.generation) {
      notice(error.message, true);
    }
  }
}

function selectMonth() {
  clearGame();

  const month = $("month").value;
  const season = $("season").value;

  fillSelect("day", "일 선택");
  fillSelect("game", "경기 선택");

  if (!month || !season) {
    notice("경기 월을 선택하세요.");
    return;
  }

  const prefix = `${season}-${month}-`;

  const days = [
    ...new Set(
      state.games
        .filter((game) => game.date.startsWith(prefix))
        .map((game) => game.date.slice(8, 10)),
    ),
  ].sort();

  fillSelect(
    "day",
    "일 선택",
    days.map((day) => ({
      value: day,
      label: `${Number(day)}일`,
    })),
  );

  notice(
    days.length
      ? `${Number(month)}월 경기 날짜를 선택하세요.`
      : "해당 월의 경기 기록이 없습니다.",
  );
}

function gameLabel(game) {
  const number = game.game_number > 0 ? ` · ${game.game_number}차전` : "";

  return (
    `${game.away_team} vs ${game.home_team}` + number + ` · ${game.game_id}`
  );
}

function selectDay() {
  clearGame();

  const season = $("season").value;
  const month = $("month").value;
  const day = $("day").value;

  fillSelect("game", "경기 선택");

  if (!season || !month || !day) {
    notice("경기 날짜를 선택하세요.");
    return;
  }

  const date = `${season}-${month}-${day}`;

  const games = state.games.filter((game) => game.date === date);

  fillSelect(
    "game",
    "경기 선택",
    games.map((game) => ({
      value: game.game_id,
      label: gameLabel(game),
    })),
  );

  if (games.length === 1) {
    // 해당 날짜에 경기가 하나뿐이면 자동으로 재생한다.
    $("game").value = games[0].game_id;
    loadGame();
    return;
  }

  notice(
    games.length
      ? `${date} · 경기 ${games.length}개 중 하나를 선택하세요.`
      : "해당 날짜의 경기 기록이 없습니다.",
  );
}

/* 비동기 요청과 재생 상태 관리 */

function beginRequest(kind) {
  if (state.request) {
    return null;
  }

  const request = {
    kind,
    generation: state.generation,
    controller: new AbortController(),
  };

  state.request = request;
  updateControls();

  return request;
}

function isCurrentRequest(request) {
  return (
    state.request === request &&
    state.generation === request.generation &&
    !request.controller.signal.aborted
  );
}

function finishRequest(request) {
  if (state.request === request) {
    state.request = null;
    updateControls();
  }
}

function cancelRequest(kind = null) {
  const request = state.request;

  if (!request || (kind !== null && request.kind !== kind)) {
    return;
  }

  // 요청을 먼저 분리하여 늦게 도착한 응답을 폐기한다.
  state.request = null;
  request.controller.abort();

  updateControls();
}

function stopPlayback() {
  state.playing = false;
  state.playbackEpoch += 1;

  clearTimeout(state.timer);
  state.timer = null;

  cancelRequest("auto");
  updateControls();
}

function cancelFullAnalysis() {
  state.fullAnalysis = null;
  cancelRequest("full");
}

function clearGame() {
  stopPlayback();
  cancelRequest();

  state.generation += 1;
  state.gameId = null;
  state.replay = null;
  state.fullAnalysis = null;

  renderAll();
}

function updateControls() {
  const active = Boolean(state.replay);
  const busy = Boolean(state.request);
  const ready = active && !busy;

  const atStart = !active || state.replay.pa_number === 0;
  const atEnd = !active || state.replay.record_end;

  $("empty-state").hidden = active;
  $("game-workspace").hidden = !active;

  for (const id of [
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

  $("play").disabled = !active || atEnd || (busy && !state.playing);

  for (const button of document.querySelectorAll(
    "#timeline button, #major-rows button, #inning-rows button",
  )) {
    button.disabled = !ready;
  }

  text("play", state.playing ? "일시정지" : "재생");
}

function schedulePlayback() {
  clearTimeout(state.timer);
  state.timer = null;

  if (
    !state.playing ||
    !state.replay ||
    state.replay.record_end ||
    state.tab !== "replay"
  ) {
    stopPlayback();
    return;
  }

  if (state.request) {
    return;
  }

  const epoch = state.playbackEpoch;
  const delay = BASE_INTERVAL_MS / Number($("speed").value);

  state.timer = setTimeout(async () => {
    state.timer = null;

    if (!state.playing || state.playbackEpoch !== epoch) {
      return;
    }

    await moveReplay("next", {}, true);

    // 이전 재생 루프가 새로운 재생을 덮어쓰지 않게 한다.
    if (state.playing && state.playbackEpoch === epoch) {
      schedulePlayback();
    }
  }, delay);
}

function startPlayback() {
  if (
    !state.replay ||
    state.request ||
    state.replay.record_end ||
    state.tab !== "replay" ||
    state.playing
  ) {
    return;
  }

  state.playing = true;
  state.playbackEpoch += 1;

  updateControls();
  schedulePlayback();
}

function setTab(tab) {
  stopPlayback();

  if (state.tab !== tab) {
    cancelRequest("move");
  }

  state.tab = tab;

  if (tab === "replay") {
    cancelFullAnalysis();
  }

  $("replay-panel").hidden = tab !== "replay";
  $("analysis-panel").hidden = tab !== "analysis";

  for (const name of ["replay", "analysis"]) {
    const active = name === tab;

    $(`${name}-tab`).classList.toggle("active", active);
    $(`${name}-tab`).setAttribute("aria-pressed", String(active));
  }

  renderAll();
}

async function loadGame() {
  const gameId = $("game").value;

  clearGame();

  if (!gameId) {
    notice("재생할 경기를 선택하세요.");
    return;
  }

  state.gameId = gameId;

  const request = beginRequest("load");

  if (!request) {
    return;
  }

  notice("경기 기록을 불러오는 중입니다.");

  try {
    const data = await api(
      "/api/replay",
      {
        game_id: gameId,
        boundary: `${gameId}:0`,
        move: "stay",
      },
      request.controller.signal,
    );

    if (!isCurrentRequest(request)) {
      return;
    }

    state.replay = data;

    finishRequest(request);
    setTab("replay");

    notice("경기를 불러왔습니다. 자동 재생을 시작합니다.");

    startPlayback();
  } catch (error) {
    if (isCurrentRequest(request)) {
      notice(error.message, true);
    }
  } finally {
    finishRequest(request);
  }
}

async function moveReplay(move, extra = {}, automatic = false) {
  if (!state.replay || state.request) {
    return;
  }

  if (automatic && !state.playing) {
    return;
  }

  if (!automatic) {
    stopPlayback();
  }

  const request = beginRequest(automatic ? "auto" : "move");

  if (!request) {
    return;
  }

  try {
    const data = await api(
      "/api/replay",
      {
        game_id: state.gameId,
        boundary: state.replay.boundary,
        move,
        ...extra,
      },
      request.controller.signal,
    );

    if (!isCurrentRequest(request)) {
      return;
    }

    state.replay = data;

    // 위치가 바뀌면 전체 분석을 해제하고
    // 현재 재생 경계 기준으로 다시 표시한다.
    state.fullAnalysis = null;

    finishRequest(request);

    if (data.record_end) {
      stopPlayback();
    }

    renderAll();

    notice(
      data.record_end
        ? (ENDINGS[data.ending.kind] ?? "기록 종료")
        : `현재 타석: ${data.pa_number}`,
    );
  } catch (error) {
    if (isCurrentRequest(request)) {
      finishRequest(request);
      stopPlayback();
      notice(error.message, true);
    }
  } finally {
    finishRequest(request);
  }
}

async function requestFullAnalysis() {
  if (!state.replay || state.request || state.tab !== "analysis") {
    return;
  }

  stopPlayback();

  const request = beginRequest("full");

  if (!request) {
    return;
  }

  try {
    const data = await api(
      "/api/replay",
      {
        game_id: state.gameId,
        boundary: state.replay.boundary,
        move: "full",
      },
      request.controller.signal,
    );

    if (!isCurrentRequest(request) || state.tab !== "analysis") {
      return;
    }

    // 전체 경기 분석은 별도 상태에만 보관한다.
    state.fullAnalysis = data;

    renderAnalysis();

    notice("전체 경기 분석 모드입니다. 재생 위치는 유지됩니다.");
  } catch (error) {
    if (isCurrentRequest(request)) {
      notice(error.message, true);
    }
  } finally {
    finishRequest(request);
  }
}

function selectPlay(boundary) {
  if (!state.replay || state.request) {
    return;
  }

  setTab("replay");

  moveReplay("stay", { boundary });
}

/* 리플레이 화면 표시 */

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

  if (post.outs === 3) {
    text(
      "runners",
      occupied.length
        ? `반이닝 종료 · 기록상 잔루 ${occupied.join(" · ")}`
        : "반이닝 종료 · 기록상 잔루 없음",
    );
    return;
  }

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
  $("inning-input").value = current?.inning ?? 1;

  // 승인된 M4 시즌 규칙에 맞춰 이닝 선택 상한을 설정한다.
  $("inning-input").max = data?.game.season >= 2025 ? 11 : 12;

  renderTimeline(data);
  renderPlayers(data);
}

/* 경기 분석 그래프와 표 */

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

  if (innings.length < 2 || !first || !second) {
    container.textContent = "비교할 이닝이 부족합니다.";
    return;
  }

  if (first.inning === second.inning) {
    container.textContent = "서로 다른 두 이닝을 선택하세요.";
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

    select.disabled = innings.length < 2;
  }

  if (innings.length >= 2 && $("compare-a").value === $("compare-b").value) {
    const alternative = innings.find(
      (inning) => String(inning.inning) !== $("compare-a").value,
    );

    if (alternative) {
      $("compare-b").value = String(alternative.inning);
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

function renderAll() {
  renderReplay();
  renderAnalysis();
  updateControls();
}

/* 화면 초기화와 사용자 이벤트 */

async function initialize() {
  renderAll();

  try {
    const health = await api("/api/health");
    const seasons = await api("/api/seasons");

    state.seasons = [...seasons.seasons].sort(
      (first, second) => second - first,
    );

    $("team-field").disabled = state.seasons.length === 0;

    text("connection", "M4 연결 완료");

    notice(
      state.seasons.length
        ? "먼저 경기 리플레이를 진행할 팀을 선택하세요."
        : "재생 가능한 시즌 기록이 없습니다.",
    );

    $("connection").title = `저장 예측기: ${health.predictor}`;
  } catch (error) {
    $("team-field").disabled = true;

    text("connection", "서버 연결 실패");

    notice(error.message, true);
  }
}

for (const button of document.querySelectorAll(".team-button")) {
  button.addEventListener("click", () =>
    selectTeam(Number(button.dataset.team)),
  );
}

$("season").addEventListener("change", loadGames);
$("month").addEventListener("change", selectMonth);
$("day").addEventListener("change", selectDay);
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
  if (state.playing && !state.request) {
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
    moveReplay("inning", {
      inning: input.value,
    });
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
  cancelFullAnalysis();

  renderAll();

  notice("현재 재생 위치 기준 분석으로 돌아왔습니다.");
});

$("compare-a").addEventListener("change", renderComparison);

$("compare-b").addEventListener("change", renderComparison);

window.addEventListener("pagehide", () => {
  stopPlayback();
  cancelRequest();
  state.generation += 1;
});

initialize();
