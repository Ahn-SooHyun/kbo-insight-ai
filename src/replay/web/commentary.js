"use strict";

(() => {
  const PRESETS = Object.freeze({
    off: {
      name: "AI 중계 사용 안 함",
      caster: "",
      analyst: "",
      description: "기존 경기 기록과 M4 분석만 이용합니다.",
    },
    broadcast: {
      name: "현장감·전술형",
      caster: "강현",
      analyst: "윤서",
      description: "생동감 있는 현장 중계와 경기 상황·전술 분석",
    },
    data: {
      name: "데이터·선수 관점형",
      caster: "서진",
      analyst: "민재",
      description: "선수 기록과 M4 승리 확률 중심의 데이터 분석",
    },
  });

  const LEGACY_PRESETS = Object.freeze({
    off: "off",
    broadcast: "broadcast",
    expert: "broadcast",
    data: "data",
    beginner: "data",
  });

  const POLL_INTERVAL_MS = 1000;
  const MAX_QUESTION_LENGTH = 500;
  const REGULATION_INNINGS = 9;

  const REASONS = {
    standard_state_unavailable: "표준 경기 상태 미확인",
    m4_sample_missing: "M4 입력 자료 없음",
    m4_pair_invalid: "타석 전후 입력 연결 미확인",
    m4_state_excluded: "M4 자료 품질 기준 미충족",
  };

  const $ = (id) => document.getElementById(id);

  function node(tag, text = "", className = "") {
    const element = document.createElement(tag);

    element.textContent = text;

    if (className) {
      element.className = className;
    }

    return element;
  }

  function action(label, className = "") {
    const button = node("button", label, className);
    button.type = "button";
    return button;
  }

  function savedPreset() {
    const value = window.KboPreferences?.get()?.commentary;
    return LEGACY_PRESETS[value] ?? "off";
  }

  function loadStyles() {
    const link = node("link");

    link.rel = "stylesheet";
    link.href = "/commentary.css";

    document.head.append(link);
  }

  function playerName(player) {
    return player?.name ?? player?.player_id ?? "미확인";
  }

  function eventLabel(event) {
    if (typeof eventName === "function") {
      return eventName(event);
    }

    return event ?? "결과 미확인";
  }

  function wp(value) {
    return Number.isFinite(value) ? `${(value * 100).toFixed(2)}%` : "—";
  }

  function pp(value) {
    return Number.isFinite(value)
      ? `${value > 0 ? "+" : ""}${value.toFixed(2)}%p`
      : "—";
  }

  function boundaryNumber(boundary) {
    return Number(boundary?.split(":").at(-1));
  }

  function stateLabel(value) {
    if (!value) {
      return "상태 미확인";
    }

    const bases = (value.bases ?? [])
      .map((runner, index) => (runner == null ? null : `${index + 1}루`))
      .filter(Boolean);

    return (
      `원정 ${value.away_score} : 홈 ${value.home_score}` +
      ` · ${value.outs}아웃 · ` +
      (bases.length ? bases.join(", ") : "주자 없음")
    );
  }

  /* 설정 페이지의 가상 중계진 선택 */

  function initializeSettings() {
    const form = $("preferences-form");

    if (!form) {
      return;
    }

    const first = form.querySelector('input[name="commentary"]');
    const section = first?.closest("section");

    if (!section) {
      return;
    }

    section.classList.add("ai-crew-settings");

    const heading = section.querySelector("h2");
    const description = section.querySelector(".preference-heading .muted");

    if (heading) {
      heading.textContent = "AI 중계진 선택";
    }

    if (description) {
      description.textContent =
        "경기 중계를 담당할 가상 캐스터와 해설위원을 선택하세요.";
    }

    const selected = savedPreset();

    for (const input of section.querySelectorAll('input[name="commentary"]')) {
      const label = input.closest("label");

      if (!label) {
        continue;
      }

      // 과거 설정값은 읽을 수 있게 유지하되
      // 실제 화면에는 두 중계진과 끄기 옵션만 표시한다.
      if (!Object.hasOwn(PRESETS, input.value)) {
        label.hidden = true;
        continue;
      }

      label.classList.add("ai-crew-option");

      const preset = PRESETS[input.value];
      const title = label.querySelector("strong");
      const note = label.querySelector(".muted");

      input.checked = input.value === selected;

      if (title) {
        title.textContent = preset.name;
      }

      if (note) {
        note.textContent = preset.description;
      }

      if (input.value !== "off") {
        const members = node("div", "", "ai-crew-members");

        const caster = node("span");
        caster.append(node("b", preset.caster), node("small", "캐스터"));

        const analyst = node("span");
        analyst.append(node("b", preset.analyst), node("small", "해설위원"));

        members.append(caster, analyst);
        label.append(members);
      }
    }

    const notice = section.querySelector(".preference-note");

    if (notice) {
      notice.textContent =
        "중계진은 가상 인물입니다. 선택한 설정을 저장하면 " +
        "다음 경기부터 해당 중계진을 기본으로 사용합니다. " +
        "AI 중계는 OpenRouter 연결이 필요합니다.";
    }
  }

  /* 이닝별 점수판 */

  function createScoreboard() {
    const scoreboard = document.querySelector(".broadcast-scoreboard");

    if (!scoreboard) {
      return null;
    }

    const section = node("div", "", "ai-linescore");

    section.id = "ai-linescore";

    const table = node("table", "", "ai-linescore-table");
    const head = node("thead");
    const body = node("tbody");

    table.setAttribute("aria-label", "현재 재생 위치의 이닝별 득점");

    table.append(head, body);

    const scroll = node("div", "", "ai-linescore-scroll");

    scroll.append(table);

    const legend = node(
      "p",
      "* 진행 중 · — 미진행 · X 공격 생략 · ? 기록 미확인",
      "ai-linescore-legend",
    );

    section.append(scroll, legend);

    scoreboard.append(section);

    return { head, body };
  }

  function partialRuns(data, inning, side) {
    const half = side === "away" ? "top" : "bot";
    const scoreKey = `${side}_score`;

    const prior = data.innings.filter((item) => item.inning < inning);

    // 이전 이닝에 누락된 점수가 있으면 이번 이닝의 기준점을
    // 확정하지 않는다.
    if (
      prior.length !== inning - 1 ||
      prior.some(
        (item) =>
          item[`${side}_status`] !== "complete" ||
          !Number.isInteger(item[`${side}_runs`]),
      )
    ) {
      return null;
    }

    const baseline = prior.reduce((sum, item) => sum + item[`${side}_runs`], 0);

    const events = data.events.filter(
      (item) => item.inning === inning && item.half === half,
    );

    if (!events.length) {
      return null;
    }

    let previous = null;

    for (const event of events) {
      if (
        !event.eligible ||
        !event.pre ||
        !event.post ||
        !Number.isInteger(event.pre[scoreKey]) ||
        !Number.isInteger(event.post[scoreKey]) ||
        event.post[scoreKey] < event.pre[scoreKey]
      ) {
        return null;
      }

      if (!previous) {
        if (event.pre[scoreKey] !== baseline || event.pre.outs !== 0) {
          return null;
        }
      } else if (
        event.pa_number !== previous.pa_number + 1 ||
        event.pre[scoreKey] !== previous.post[scoreKey]
      ) {
        return null;
      }

      previous = event;
    }

    return previous.post[scoreKey] - baseline;
  }

  function inningCell(data, inning, side) {
    const summary = data?.innings.find((item) => item.inning === inning);

    if (!summary) {
      return "—";
    }

    const status = summary[`${side}_status`];
    const runs = summary[`${side}_runs`];

    if (status === "complete" && Number.isInteger(runs)) {
      return String(runs);
    }

    if (status === "omitted") {
      return "X";
    }

    if (status === "pending") {
      const current = partialRuns(data, inning, side);

      return current === null ? "?" : `${current}*`;
    }

    const half = side === "away" ? "top" : "bot";

    const observed = data.events.some(
      (event) => event.inning === inning && event.half === half,
    );

    return observed ? "?" : "—";
  }

  function renderScoreboardTable(scoreboard, data) {
    if (!scoreboard) {
      return;
    }

    const inningCount = Math.max(
      REGULATION_INNINGS,
      data?.current?.inning ?? 0,
    );

    const headings = ["팀"];

    for (let inning = 1; inning <= inningCount; inning += 1) {
      headings.push(String(inning));
    }

    headings.push("R");

    const headRow = node("tr");

    headings.forEach((heading, index) => {
      const cell = node("th", heading);

      cell.scope = "col";

      if (index === data?.current?.inning) {
        cell.classList.add("ai-inning-current");
      }

      if (heading === "R") {
        cell.classList.add("ai-inning-total");
      }

      headRow.append(cell);
    });

    scoreboard.head.replaceChildren(headRow);

    const rows = [];

    for (const side of ["away", "home"]) {
      const row = node("tr");

      const name =
        data?.game[`${side}_team`] ?? (side === "away" ? "원정" : "홈");

      const title = node("th", name);
      title.scope = "row";

      row.append(title);

      for (let inning = 1; inning <= inningCount; inning += 1) {
        const value = inningCell(data, inning, side);
        const cell = node("td", value);

        if (/^[1-9]\d*\*?$/.test(value)) {
          cell.classList.add("ai-inning-scored");
        }

        const currentHalf = side === "away" ? "top" : "bot";

        if (
          inning === data?.current?.inning &&
          currentHalf === data?.current?.half
        ) {
          cell.classList.add("ai-inning-current");
        }

        row.append(cell);
      }

      const total = data?.current?.post?.[`${side}_score`];

      row.append(
        node(
          "td",
          Number.isInteger(total) ? String(total) : "—",
          "ai-inning-total",
        ),
      );

      rows.push(row);
    }

    scoreboard.body.replaceChildren(...rows);
  }

  /* 중계 카드 및 분석 질문 UI */

  function createRole(label, className) {
    const card = node("article", "", `ai-role ${className}`);

    const header = node("div", "", "ai-role-header");
    const avatar = node("span", label[0], "ai-role-avatar");
    const identity = node("div");

    const role = node("small", label);
    const name = node("strong", "—");

    identity.append(role, name);
    header.append(avatar, identity);

    const content = node("p", "중계 대기", "ai-role-content");

    card.append(header, content);

    return {
      card,
      avatar,
      name,
      content,
    };
  }

  function buildPanel(workspace, replayPanel) {
    const panel = node("section", "", "panel ai-broadcast-panel");

    panel.id = "ai-commentary-panel";

    const header = node("div", "", "ai-broadcast-header");

    const heading = node("div");
    heading.append(
      node("span", "AI BROADCAST", "ai-eyebrow"),
      node("h2", "AI 중계석"),
    );

    const preset = node("select");
    preset.id = "ai-commentary-preset";

    preset.setAttribute("aria-label", "AI 중계진 선택");

    for (const [value, crew] of Object.entries(PRESETS)) {
      const option = node("option", crew.name);
      option.value = value;
      preset.append(option);
    }

    preset.value = savedPreset();

    header.append(heading, preset);

    const status = node("div", "AI 연결 확인 중", "ai-preparation-status");

    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");

    const controls = node("div", "", "ai-preparation-actions");

    const prepare = action("중계 준비", "primary");
    const skip = action("중계 없이 재생");

    controls.append(prepare, skip);

    const scene = node("div", "경기를 선택하세요.", "ai-scene");

    const source = node("p", "", "ai-source-label");

    const roles = node("div", "", "ai-roles");

    const caster = createRole("캐스터", "ai-caster");
    const analyst = createRole("해설위원", "ai-analyst");

    roles.append(caster.card, analyst.card);

    const evidenceDetails = node("details", "", "ai-evidence-details");

    const evidence = node("div");
    evidenceDetails.append(node("summary", "중계 M4 검산 근거"), evidence);

    const lineup = node("details", "", "ai-lineup-details");

    const lineupText = node("p");

    lineup.append(node("summary", "현재까지 관측된 선수"), lineupText);

    const form = node("form", "", "ai-question-panel");

    const question = node("textarea");
    question.id = "ai-question";
    question.rows = 3;
    question.maxLength = MAX_QUESTION_LENGTH;
    question.required = true;
    question.placeholder =
      "현재 경기의 중요한 타석이나 승리 확률 변화를 질문하세요.";

    const questionLabel = node("label", "AI 경기 분석");
    questionLabel.htmlFor = question.id;

    const submit = node("button", "분석 요청", "primary");

    submit.type = "submit";

    const formActions = node("div", "", "ai-question-actions");

    formActions.append(
      node("small", "현재 재생 위치의 경기 기록만 분석합니다.", "muted"),
      submit,
    );

    const questionStatus = node("p", "", "ai-question-status");

    questionStatus.setAttribute("role", "status");
    questionStatus.setAttribute("aria-live", "polite");

    const answer = node("div", "", "ai-question-answer");

    form.append(questionLabel, question, formActions, questionStatus, answer);

    panel.append(
      header,
      status,
      controls,
      scene,
      source,
      roles,
      evidenceDetails,
      lineup,
      form,
    );

    workspace.insertBefore(panel, replayPanel);

    return {
      panel,
      preset,
      status,
      prepare,
      skip,
      scene,
      source,
      caster,
      analyst,
      evidence,
      evidenceDetails,
      lineupText,
      form,
      question,
      submit,
      questionStatus,
      answer,
    };
  }

  function renderCrew(ui) {
    const crew = PRESETS[ui.preset.value];

    ui.caster.name.textContent = crew.caster || "—";
    ui.analyst.name.textContent = crew.analyst || "—";

    ui.caster.avatar.textContent = crew.caster[0] || "C";
    ui.analyst.avatar.textContent = crew.analyst[0] || "A";
  }

  function renderScene(ui, data) {
    if (!data) {
      ui.scene.textContent = "경기를 선택하세요.";
      ui.lineupText.textContent = "";
      return;
    }

    const event = data.current;

    if (!event) {
      ui.scene.textContent = `${data.game.away_team} 대 ${data.game.home_team} · 경기 시작 전`;
    } else {
      ui.scene.textContent =
        `${event.inning}회${event.half === "top" ? "초" : "말"}` +
        ` · ${event.pa_number}번 타석 · ${event.attacking_team} 공격` +
        ` · ${playerName(event.batter)} 대 ${playerName(event.pitcher)}` +
        ` · ${eventLabel(event.event)}`;
    }

    const lineups = [];

    for (const side of ["away", "home"]) {
      const players = (data.lineup?.[side] ?? []).map(playerName).join(", ");

      lineups.push(
        `${data.game[`${side}_team`]}: ${players || "미확인"}` +
          ` / 관측 선발 후보: ${playerName(data.starters?.[side])}`,
      );
    }

    ui.lineupText.textContent =
      lineups.join(" · ") + " — 공식 선발 라인업으로 확정하지 않습니다.";
  }

  function renderEvidence(container, result) {
    container.replaceChildren();

    for (const item of result.evidence ?? []) {
      const card = node("article", "", "ai-verification-card");

      const title = node(
        "h3",
        `${item.inning}회${item.half === "top" ? "초" : "말"}` +
          ` · ${item.pa_number}번 타석`,
      );

      const perspective = node(
        "p",
        `${item.attacking_team} 공격팀 관점 · ${item.candidate_id}`,
        "ai-perspective",
      );

      card.append(
        title,
        perspective,
        node(
          "p",
          `${playerName(item.batter)} 대 ${playerName(item.pitcher)}` +
            ` · ${eventLabel(item.event)}`,
        ),
      );

      const metrics = node("div", "", "ai-verification-metrics");

      for (const [label, value] of [
        ["직전 WP", wp(item.pre_win_probability)],
        ["직후 WP", wp(item.post_win_probability)],
        ["변화폭", pp(item.wpa_pp)],
      ]) {
        const metric = node("div");

        metric.append(node("small", label), node("strong", value));

        if (label === "변화폭" && item.wpa_pp > 0) {
          metric.classList.add("ai-positive");
        } else if (label === "변화폭" && item.wpa_pp < 0) {
          metric.classList.add("ai-negative");
        }

        metrics.append(metric);
      }

      card.append(
        metrics,
        node("p", `직전: ${stateLabel(item.pre)}`, "muted"),
        node("p", `직후: ${stateLabel(item.post)}`, "muted"),
        node(
          "p",
          item.supported
            ? `저장 M4 ${item.predictor} · 실제 재추론`
            : `미지원: ${REASONS[item.reason] ?? item.reason}`,
          "muted",
        ),
      );

      const technical = node("details");

      technical.append(
        node("summary", "기술 식별 정보"),
        node("p", `M4 실행 ID: ${item.m4_run}`),
        node("p", item.inference_path ?? "추론 미지원"),
      );

      card.append(technical);
      container.append(card);
    }

    if (result.comparison) {
      const comparison = result.comparison;

      const content = node("div", "", "ai-verification-card");

      content.append(node("h3", `${comparison.team} 홈팀 관점 이닝 비교`));

      for (const item of comparison.innings) {
        content.append(
          node("p", `${item.inning}회 종료: ${wp(item.win_probability)}`),
        );
      }

      content.append(node("strong", `변화폭 ${pp(comparison.change_pp)}`));

      container.append(content);
    }

    if (result.selection_llm || result.explanation_llm) {
      const technical = node("details", "", "ai-generation-details");

      technical.append(node("summary", "LLM 호출 식별 정보"));

      for (const [label, metadata] of [
        ["타석 선택", result.selection_llm],
        ["설명 생성", result.explanation_llm],
      ]) {
        if (metadata) {
          technical.append(
            node(
              "p",
              `${label}: ${metadata.model} · ` +
                `${metadata.generation_id ?? "호출 ID 미제공"}`,
            ),
          );
        }
      }

      container.append(technical);
    }

    if (result.evidence?.length) {
      container.append(
        node(
          "p",
          "승리 확률 변화는 모델의 반응이며 사건의 인과적 효과를 의미하지 않습니다.",
          "ai-evidence-note",
        ),
      );
    }
  }

  function renderRole(role, text, source, language = "ko") {
    role.content.textContent = text || "생성된 해설 없음";
    role.content.lang = language;

    role.card.classList.toggle("ai-role-fallback", source !== "llm");
  }

  function clearCommentary(ui, opening = false) {
    ui.source.textContent = "";

    renderRole(
      ui.caster,
      opening ? "오늘의 경기 리플레이를 시작합니다." : "중계 대기",
      "record",
    );

    renderRole(
      ui.analyst,
      opening
        ? "관측된 기록을 바탕으로 경기 흐름을 살펴보겠습니다."
        : "중계 대기",
      "record",
    );

    ui.evidence.replaceChildren();
    ui.evidenceDetails.open = false;

    if (opening) {
      ui.source.textContent = "오프닝 · 관측 기록 기반 안내";
    }
  }

  function renderCommentary(ui, result) {
    if (!result) {
      clearCommentary(ui, state.replay?.pa_number === 0);
      return;
    }

    const current = result.boundary === state.replay?.boundary;

    ui.source.textContent =
      `${current ? "현재 장면" : "최근 중계"}` +
      ` · ${boundaryNumber(result.boundary)}번 타석` +
      ` · ${result.status === "ok" ? "AI 중계" : "일부 미지원"}`;

    renderRole(
      ui.caster,
      result.caster,
      result.sources?.caster,
      result.language,
    );

    renderRole(
      ui.analyst,
      result.analyst,
      result.sources?.analyst,
      result.language,
    );

    renderEvidence(ui.evidence, result);
  }

  function renderAnswer(ui, result) {
    ui.answer.replaceChildren();

    if (result.status === "refused") {
      const message = node(
        "p",
        result.message ?? "분석할 수 없는 질문입니다.",
        "ai-refusal",
      );

      message.lang = result.language ?? "ko";
      ui.answer.append(message);
      return;
    }

    const crew = PRESETS[result.preset];

    for (const [role, name, label] of [
      ["caster", crew.caster, "캐스터"],
      ["analyst", crew.analyst, "해설위원"],
    ]) {
      if (!result[role]) {
        continue;
      }

      const article = node("article", "", "ai-answer-message");

      const content = node("p", result[role]);
      content.lang = result.language ?? "ko";

      article.append(
        node(
          "strong",
          `${name} · ${label}` +
            (result.sources?.[role] === "llm" ? "" : " · 검증 안내"),
        ),
        content,
      );

      ui.answer.append(article);
    }

    if (result.message) {
      const message = node("p", result.message, "muted");

      message.lang = result.language ?? "ko";
      ui.answer.append(message);
    }

    renderEvidenceIntoAnswer(ui.answer, result);
  }

  function renderEvidenceIntoAnswer(answer, result) {
    if (!result.evidence?.length) {
      return;
    }

    const details = node("details", "", "ai-evidence-details");

    const evidence = node("div");

    details.append(node("summary", "질문에 대한 실제 M4 재검산"), evidence);

    renderEvidence(evidence, result);

    details.open = true;
    answer.append(details);
  }

  /* 서버 요청 */

  async function postCommentary(
    target,
    mode,
    question = "",
    signal = undefined,
  ) {
    const response = await fetch("/api/commentary", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      credentials: "same-origin",
      cache: "no-store",
      signal,
      body: JSON.stringify({
        game_id: target.gameId,
        boundary: target.boundary,
        preset: target.preset,
        mode,
        question,
      }),
    });

    const result = await response.json();

    if (!response.ok) {
      throw new Error(result.error ?? `HTTP ${response.status}`);
    }

    return result;
  }

  function delay(milliseconds) {
    return new Promise((resolve) => setTimeout(resolve, milliseconds));
  }

  /* 기존 리플레이 상태와 AI 요청의 독립적인 동기화 */

  function initializeReplay() {
    const workspace = $("game-workspace");
    const replayPanel = $("replay-panel");

    if (!workspace || !replayPanel || typeof state === "undefined") {
      return;
    }

    const scoreboard = createScoreboard();
    const ui = buildPanel(workspace, replayPanel);

    let configured = false;
    let checked = false;
    let localOverride = false;

    let session = null;
    let cacheRequest = null;
    let questionRequest = null;
    let lastCacheKey = "";
    let lastQuestionKey = "";
    let lastScoreKey = "";

    function currentTarget() {
      if (!state.replay) {
        return null;
      }

      return {
        gameId: state.gameId,
        boundary: state.replay.boundary,
        generation: state.generation,
        preset: ui.preset.value,
      };
    }

    function gameKey(target) {
      return target
        ? JSON.stringify([target.generation, target.gameId, target.preset])
        : "";
    }

    function questionKey() {
      return JSON.stringify([
        gameKey(currentTarget()),
        state.replay?.boundary,
        state.tab,
        Boolean(state.fullAnalysis),
      ]);
    }

    function abortRequest(request) {
      request?.controller.abort();
    }

    function cancelSession() {
      const previous = session;
      session = null;

      if (!previous) {
        return;
      }

      previous.controller?.abort();

      if (previous.status === "preparing" || previous.status === "busy") {
        void postCommentary(previous.target, "cancel").catch(() => {});
      }
    }

    function clearQuestion() {
      abortRequest(questionRequest);
      questionRequest = null;

      ui.questionStatus.textContent = "";
      ui.answer.replaceChildren();
    }

    function updateButtons() {
      const active = Boolean(state.replay);
      const enabled = configured && active && ui.preset.value !== "off";

      const preparing = Boolean(
        session && ["preparing", "busy"].includes(session.status),
      );

      ui.prepare.disabled = !enabled || preparing;
      ui.skip.disabled = !active || !preparing;

      ui.question.disabled = !enabled || !state.replay?.current;

      ui.submit.disabled = ui.question.disabled || Boolean(questionRequest);
    }

    function showStatus() {
      if (ui.preset.value === "off") {
        ui.status.textContent = "AI 중계 꺼짐 · 기존 경기 리플레이 사용";
        ui.status.dataset.state = "off";
        return;
      }

      if (!checked) {
        ui.status.textContent = "OpenRouter 연결 확인 중";
        ui.status.dataset.state = "loading";
        return;
      }

      if (!configured) {
        ui.status.textContent =
          "AI 연결 설정이 없습니다. kbo.local.toml을 확인하세요.";
        ui.status.dataset.state = "error";
        return;
      }

      const status = session?.status;

      const messages = {
        preparing: "경기 시작 전 AI 중계 대본을 준비하고 있습니다.",
        busy: "이전 중계 준비를 정리하고 있습니다.",
        ready: "중계 준비 완료 · 설정한 배속으로 재생합니다.",
        partial: "중계 일부 준비 완료 · 미지원 장면은 기록으로 표시합니다.",
        failed:
          "중계 준비 실패 · 경기 재생과 질문은 별도로 이용할 수 있습니다.",
        skipped: "중계 준비 건너뜀 · 경기 기록과 AI 질문 이용 가능",
        cancelled: "중계 준비 취소",
      };

      ui.status.textContent = messages[status] ?? "중계 준비 대기";

      ui.status.dataset.state = status ?? "idle";
    }

    function isSessionCurrent(candidate) {
      return (
        session === candidate &&
        !candidate.controller?.signal.aborted &&
        candidate.key === gameKey(currentTarget())
      );
    }

    async function prepareSession(candidate, resume) {
      if (!configured || !isSessionCurrent(candidate)) {
        return;
      }

      if (candidate.running) {
        return;
      }

      if (state.playing) {
        stopPlayback();
      }

      const playbackEpoch = state.playbackEpoch;

      candidate.controller?.abort();
      candidate.controller = new AbortController();
      candidate.running = true;
      candidate.status = "preparing";

      showStatus();
      updateButtons();

      try {
        let mode = "prepare";

        while (isSessionCurrent(candidate)) {
          const result = await postCommentary(
            candidate.target,
            mode,
            "",
            candidate.controller.signal,
          );

          if (!isSessionCurrent(candidate)) {
            return;
          }

          candidate.status = result.status;
          showStatus();

          if (
            ["ready", "partial", "failed", "cancelled"].includes(result.status)
          ) {
            break;
          }

          if (!["busy", "preparing", "not_prepared"].includes(result.status)) {
            throw new Error("중계 준비 상태 오류");
          }

          mode = result.status === "preparing" ? "progress" : "prepare";

          await delay(POLL_INTERVAL_MS);
        }

        if (!isSessionCurrent(candidate)) {
          return;
        }

        lastCacheKey = "";
        void refreshCache();
      } catch (error) {
        if (isSessionCurrent(candidate)) {
          candidate.status = "failed";

          ui.status.textContent = `중계 준비 실패: ${error.message}`;

          ui.status.dataset.state = "error";
        }
      } finally {
        candidate.running = false;

        if (isSessionCurrent(candidate)) {
          showStatus();
          updateButtons();

          if (
            resume &&
            state.playbackEpoch === playbackEpoch &&
            state.tab === "replay" &&
            !state.request &&
            !state.replay.record_end
          ) {
            startPlayback();
          }
        }
      }
    }

    async function refreshCache() {
      const target = currentTarget();

      if (
        !target ||
        !session ||
        !["ready", "partial"].includes(session.status) ||
        target.preset === "off"
      ) {
        return;
      }

      const key = JSON.stringify([session.key, target.boundary]);

      if (key === lastCacheKey) {
        return;
      }

      lastCacheKey = key;
      abortRequest(cacheRequest);

      const request = {
        key,
        controller: new AbortController(),
      };

      cacheRequest = request;

      function current() {
        return (
          cacheRequest === request &&
          lastCacheKey === key &&
          !request.controller.signal.aborted &&
          gameKey(currentTarget()) === session?.key &&
          state.replay?.boundary === target.boundary
        );
      }

      try {
        const payload = await postCommentary(
          target,
          "cached",
          "",
          request.controller.signal,
        );

        if (!current()) {
          return;
        }

        if (
          payload.schema !== "ai-commentary-cache-v1" ||
          payload.game_id !== target.gameId ||
          payload.preset !== target.preset ||
          payload.requested_boundary !== target.boundary
        ) {
          throw new Error("중계 캐시 응답 식별자 불일치");
        }

        const result = payload.result;

        if (
          result &&
          (result.game_id !== target.gameId ||
            result.preset !== target.preset ||
            boundaryNumber(result.boundary) > boundaryNumber(target.boundary))
        ) {
          throw new Error("중계 캐시 재생 경계 불일치");
        }

        renderCommentary(ui, result);
      } catch (error) {
        if (current()) {
          clearCommentary(ui);
          ui.source.textContent = `중계 조회 실패: ${error.message}`;
        }
      } finally {
        if (cacheRequest === request) {
          cacheRequest = null;
        }
      }
    }

    function initializeSession(target) {
      const key = gameKey(target);

      if (session?.key === key) {
        return;
      }

      cancelSession();

      abortRequest(cacheRequest);
      cacheRequest = null;

      clearQuestion();

      lastCacheKey = "";

      clearCommentary(ui, state.replay?.pa_number === 0);

      if (!target || target.preset === "off") {
        showStatus();
        updateButtons();
        return;
      }

      const resume = state.playing;

      session = {
        key,
        target,
        status: "idle",
        controller: new AbortController(),
        running: false,
        resume,
      };

      // 경기 선택 직후 기존 자동 재생을 시작하기 전에
      // 사전 중계 준비를 먼저 진행한다.
      if (!checked) {
        if (resume) {
          stopPlayback();
        }

        session.waitingForConfig = true;
        return;
      }

      if (configured) {
        void prepareSession(session, resume);
      }
    }

    function synchronize() {
      const data = state.replay;
      const target = currentTarget();

      const scoreKey = JSON.stringify([state.generation, data?.boundary]);

      if (scoreKey !== lastScoreKey) {
        lastScoreKey = scoreKey;

        renderScoreboardTable(scoreboard, data);
        renderScene(ui, data);

        // 이전 위치로 돌아간 경우 미래 중계가 화면에 남지
        // 않도록 캐시 응답 도착 전에도 기존 문장을 지운다.
        clearCommentary(ui, data?.pa_number === 0);
      }

      initializeSession(target);

      const key = questionKey();

      if (key !== lastQuestionKey) {
        lastQuestionKey = key;
        clearQuestion();
      }

      renderCrew(ui);
      updateButtons();

      if (session && ["ready", "partial"].includes(session.status)) {
        void refreshCache();
      }
    }

    ui.preset.addEventListener("change", () => {
      localOverride = true;

      const resume = Boolean(state.playing || session?.resume);

      cancelSession();
      synchronize();

      if (
        ui.preset.value === "off" &&
        resume &&
        !state.request &&
        state.tab === "replay"
      ) {
        startPlayback();
      }
    });

    ui.prepare.addEventListener("click", () => {
      if (session && configured) {
        void prepareSession(
          session,
          state.playing || state.replay?.pa_number === 0,
        );
      }
    });

    ui.skip.addEventListener("click", () => {
      const previous = session;
      const target = currentTarget();

      if (!previous || !target) {
        return;
      }

      cancelSession();

      session = {
        key: gameKey(target),
        target,
        status: "skipped",
        controller: new AbortController(),
        running: false,
        resume: false,
      };

      showStatus();
      updateButtons();

      if (
        state.tab === "replay" &&
        !state.request &&
        !state.replay.record_end
      ) {
        startPlayback();
      }
    });

    ui.form.addEventListener("submit", async (event) => {
      event.preventDefault();

      const target = currentTarget();
      const question = ui.question.value.trim();

      if (
        !target ||
        !configured ||
        target.preset === "off" ||
        !question ||
        question.length > MAX_QUESTION_LENGTH
      ) {
        return;
      }

      if (state.playing) {
        stopPlayback();
      }

      clearQuestion();

      const request = {
        key: questionKey(),
        controller: new AbortController(),
      };

      questionRequest = request;

      function current() {
        return (
          questionRequest === request &&
          request.key === questionKey() &&
          !request.controller.signal.aborted
        );
      }

      ui.questionStatus.textContent =
        "질문 심사 · 검산 대상 선택 · 실제 M4 재추론 중";

      updateButtons();

      try {
        const result = await postCommentary(
          target,
          "question",
          question,
          request.controller.signal,
        );

        if (!current()) {
          return;
        }

        if (
          result.schema !== "ai-commentary-v2" ||
          result.game_id !== target.gameId ||
          result.boundary !== target.boundary ||
          result.preset !== target.preset ||
          result.mode !== "question" ||
          !["ok", "partial", "refused", "unsupported"].includes(result.status)
        ) {
          throw new Error("질문 응답 식별자 또는 형식 불일치");
        }

        renderAnswer(ui, result);

        const statuses = {
          ok: "분석 완료",
          partial: "검산 완료 · AI 설명 일부 미지원",
          refused: "현재 질문은 분석 범위에서 제외됩니다.",
          unsupported: "현재 타석의 M4 검산은 미지원입니다.",
        };

        ui.questionStatus.textContent = statuses[result.status];
      } catch (error) {
        if (current()) {
          ui.questionStatus.textContent = `분석 실패: ${error.message}`;
        }
      } finally {
        if (questionRequest === request) {
          questionRequest = null;
          updateButtons();
        }
      }
    });

    const observer = new MutationObserver(synchronize);

    for (const id of ["position", "analysis-mode", "play"]) {
      const element = $(id);

      if (element) {
        observer.observe(element, {
          childList: true,
          characterData: true,
          subtree: true,
          attributes: true,
        });
      }
    }

    observer.observe(workspace, {
      attributes: true,
      attributeFilter: ["hidden"],
    });

    observer.observe(replayPanel, {
      attributes: true,
      attributeFilter: ["hidden"],
    });

    window.addEventListener("focus", () => {
      if (!localOverride && ui.preset.value !== savedPreset()) {
        ui.preset.value = savedPreset();
        synchronize();
      }
    });

    window.addEventListener("pagehide", () => {
      cancelSession();
      abortRequest(cacheRequest);
      abortRequest(questionRequest);
      observer.disconnect();
    });

    renderCrew(ui);
    synchronize();
    showStatus();

    fetch("/api/commentary-status", {
      cache: "no-store",
      credentials: "same-origin",
    })
      .then(async (response) => {
        if (!response.ok) {
          throw new Error("AI 설정 확인 실패");
        }

        const result = await response.json();

        checked = true;
        configured = result.enabled === true;

        const candidate = session;

        if (candidate?.waitingForConfig) {
          candidate.waitingForConfig = false;

          if (configured) {
            void prepareSession(candidate, candidate.resume);
          } else if (candidate.resume && state.tab === "replay") {
            startPlayback();
          }
        }

        showStatus();
        updateButtons();
      })
      .catch(() => {
        checked = true;
        configured = false;

        if (
          session?.waitingForConfig &&
          session.resume &&
          state.tab === "replay"
        ) {
          startPlayback();
        }

        showStatus();
        updateButtons();
      });
  }

  if (location.pathname === "/settings" || location.pathname === "/replay") {
    loadStyles();
  }

  document.addEventListener("DOMContentLoaded", () => {
    if (location.pathname === "/settings") {
      initializeSettings();
    }

    if (location.pathname === "/replay") {
      initializeReplay();
    }
  });
})();
