"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  const SVG = "http://www.w3.org/2000/svg";

  const TEAMS = [
    [2001, "KIA", "KIA 타이거즈"],
    [2002, "KT", "KT 위즈"],
    [2003, "LG", "LG 트윈스"],
    [2004, "NC", "NC 다이노스"],
    [2005, "SSG", "SSG 랜더스"],
    [2006, "OB", "두산 베어스"],
    [2007, "LT", "롯데 자이언츠"],
    [2008, "SS", "삼성 라이온즈"],
    [2009, "WO", "키움 히어로즈"],
    [2010, "HH", "한화 이글스"],
  ];

  const COMMON = [
    ["ab", "타수", "AB"],
    ["hits", "안타", "H"],
    ["singles", "1루타", "1B"],
    ["doubles", "2루타", "2B"],
    ["triples", "3루타", "3B"],
    ["home_runs", "홈런", "HR"],
    ["walks", "볼넷", "BB"],
    ["strikeouts", "삼진", "SO"],
    ["hbp", "사구", "HBP"],
    ["sac_fly", "희생플라이", "SF"],
    ["sac_bunt", "희생번트", "SH"],
    ["double_play", "병살타", "GDP"],
    ["total_bases", "루타", "TB"],
    ["avg", "타율", "AVG", 3],
    ["obp", "출루율", "OBP", 3],
    ["slg", "장타율", "SLG", 3],
    ["ops", "OPS", "OPS", 3],
    ["k_pct", "삼진율", "K%", "percent"],
    ["bb_pct", "볼넷률", "BB%", "percent"],
  ];

  const METRICS = {
    hitter: [
      ["games", "관측 경기", "G"],
      ["pa", "타석", "PA"],
      ...COMMON,
      ["iso", "순장타율", "ISO", 3],
    ],
    pitcher: [
      ["games", "관측 등판", "G"],
      ["starts", "선발", "GS"],
      ["outs", "투구 이닝", "IP", "innings"],
      ["pitches", "투구 수", "NP"],
      ["bf", "상대 타자", "BF"],
      ...COMMON.map((metric) => {
        const [key, label, short, format] = metric;

        const labels = {
          ab: "상대 타수",
          hits: "피안타",
          singles: "피1루타",
          doubles: "피2루타",
          triples: "피3루타",
          home_runs: "피홈런",
          strikeouts: "탈삼진",
          sac_fly: "허용 희생플라이",
          sac_bunt: "허용 희생번트",
          double_play: "유도 병살",
          total_bases: "허용 루타",
          avg: "피안타율",
          obp: "피출루율",
          slg: "피장타율",
          ops: "피OPS",
          k_pct: "탈삼진율",
        };

        return [key, labels[key] ?? label, short, format];
      }),
      ["runs", "실점", "R"],
      ["earned_runs", "자책점", "ER"],
      ["era", "평균자책점", "ERA", 2],
      ["whip", "WHIP", "WHIP", 2],
      ["k9", "9이닝당 탈삼진", "K/9", 2],
      ["bb9", "9이닝당 볼넷", "BB/9", 2],
      ["hr9", "9이닝당 피홈런", "HR/9", 2],
      ["kbb", "삼진/볼넷", "K/BB", 2],
    ],
  };

  const EVENTS = {
    single: "안타",
    double: "2루타",
    triple: "3루타",
    home_run: "홈런",
    walk: "볼넷",
    hit_by_pitch: "사구",
    strikeout: "삼진",
    field_out: "범타",
    field_error: "실책",
    fielders_choice: "야수선택",
    double_play: "병살타",
    triple_play: "삼중살",
    sac_fly: "희생플라이",
    sac_bunt: "희생번트",
    catcher_interference: "타격방해",
  };

  const GAME_HITTER_KEYS = [
    "pa",
    "ab",
    "hits",
    "home_runs",
    "walks",
    "strikeouts",
    "hbp",
    "avg",
    "ops",
  ];

  const GAME_PITCHER_KEYS = [
    "outs",
    "pitches",
    "bf",
    "hits",
    "home_runs",
    "walks",
    "strikeouts",
    "hbp",
    "avg",
    "ops",
    "whip",
  ];

  function element(tag, content = null, className = null) {
    const node = document.createElement(tag);

    if (content !== null) {
      node.textContent = content;
    }

    if (className !== null) {
      node.className = className;
    }

    return node;
  }

  function text(id, value) {
    const node = $(id);

    if (node) {
      node.textContent = value ?? "—";
    }
  }

  function playerName(player) {
    if (!player) {
      return "미확인";
    }

    return player.name ?? player.aliases?.join(" / ") ?? player.player_id;
  }

  function formatValue(value, format) {
    if (!Number.isFinite(value)) {
      return "—";
    }

    if (format === "innings") {
      return `${Math.floor(value / 3)}.${value % 3}`;
    }

    if (format === "percent") {
      return `${value.toFixed(1)}%`;
    }

    if (typeof format === "number") {
      return value.toFixed(format);
    }

    return value.toLocaleString("ko-KR");
  }

  function metricList(role, keys) {
    return keys
      .map((key) => METRICS[role].find((metric) => metric[0] === key))
      .filter(Boolean);
  }

  function addOption(select, value, label) {
    const option = element("option", label);
    option.value = String(value);
    select.append(option);
  }

  async function api(path, params, signal) {
    const query = new URLSearchParams(params).toString();

    const response = await fetch(`${path}?${query}`, {
      cache: "no-store",
      signal,
    });

    const data = await response.json();

    if (!response.ok) {
      throw new Error(data.error ?? `HTTP ${response.status}`);
    }

    return data;
  }

  function svg(tag, attrs = {}, content = null) {
    const node = document.createElementNS(SVG, tag);

    for (const [key, value] of Object.entries(attrs)) {
      node.setAttribute(key, String(value));
    }

    if (content !== null) {
      node.textContent = content;
    }

    return node;
  }

  /* 선수 기록 페이지 */

  function initializePlayers() {
    const teamGrid = $("player-team-grid");

    if (!teamGrid) {
      return;
    }

    const role = $("player-role");
    const search = $("player-search");
    const select = $("player-select");
    const period = $("record-period");
    const year = $("record-year");
    const month = $("record-month");
    const scope = $("record-scope");
    const metric = $("record-metric");

    let teamId = null;
    let roster = [];
    let detail = null;
    let request = null;
    let desiredPlayer = null;

    function cancel() {
      request?.abort();
      request = null;
    }

    function notice(message, error = false) {
      text("player-notice", message);
      $("player-notice").classList.toggle("error", error);
    }

    function clearDetail() {
      detail = null;
      $("player-detail").hidden = true;
      $("player-empty").hidden = false;
    }

    function resetRoster() {
      cancel();
      clearDetail();

      roster = [];
      search.value = "";
      search.disabled = true;

      select.replaceChildren();
      addOption(select, "", "선수 선택");
      select.disabled = true;
    }

    function chooseTeam(id) {
      if (teamId === id) {
        return;
      }

      resetRoster();
      teamId = id;
      role.value = "";
      role.disabled = false;

      for (const button of teamGrid.querySelectorAll("button")) {
        button.setAttribute(
          "aria-pressed",
          String(Number(button.dataset.team) === id),
        );
      }

      notice("선택한 팀의 선수 유형을 선택하세요.");
    }

    function filterRoster() {
      const previous = select.value;
      const term = search.value.trim().toLocaleLowerCase("ko-KR");

      const items = roster.filter((player) =>
        [player.name ?? "", ...player.aliases, player.player_id].some((value) =>
          value.toLocaleLowerCase("ko-KR").includes(term),
        ),
      );

      select.replaceChildren();
      addOption(select, "", "선수 선택");

      for (const player of items) {
        const label =
          `${playerName(player)} · ${player.player_id}` +
          ` · ${player.seasons.join(", ")}`;

        addOption(select, player.player_id, label);
      }

      select.disabled = items.length === 0;

      if (items.some((player) => player.player_id === previous)) {
        select.value = previous;
      } else if (previous) {
        cancel();
        clearDetail();
      }

      notice(`선택 조건에 해당하는 선수 ${items.length}명`);
    }

    async function loadRoster() {
      resetRoster();

      if (!teamId || !role.value) {
        return;
      }

      const controller = new AbortController();
      request = controller;

      notice("선수 명단을 불러오는 중입니다.");

      try {
        const data = await api(
          "/api/players",
          {
            team: teamId,
            role: role.value,
          },
          controller.signal,
        );

        if (request !== controller) {
          return;
        }

        roster = data.players;
        search.disabled = roster.length === 0;
        filterRoster();

        if (
          desiredPlayer &&
          roster.some((player) => player.player_id === desiredPlayer)
        ) {
          select.value = desiredPlayer;
          desiredPlayer = null;
          loadRecord(true);
        } else {
          desiredPlayer = null;
        }
      } catch (error) {
        if (!controller.signal.aborted) {
          notice(error.message, true);
        }
      } finally {
        if (request === controller) {
          request = null;
        }
      }
    }

    function updatePeriods(data) {
      const previousYear = year.value;
      const previousMonth = month.value;

      year.replaceChildren();

      for (const value of [...data.available_years].reverse()) {
        addOption(year, value, `${value}년`);
      }

      if (data.available_years.includes(Number(previousYear))) {
        year.value = previousYear;
      }

      month.replaceChildren();

      const months = data.available_months[year.value] ?? [];

      for (const value of months) {
        addOption(month, value, `${value}월`);
      }

      if (months.includes(Number(previousMonth))) {
        month.value = previousMonth;
      }

      $("record-year-field").hidden = period.value === "career";
      $("record-month-field").hidden = period.value !== "month";
    }

    function renderMetrics(data) {
      const container = $("record-metrics");
      container.replaceChildren();

      for (const [key, label, short, format] of METRICS[role.value]) {
        const card = element("article", null, "record-metric");
        card.append(
          element("span", label, "muted"),
          element("strong", formatValue(data.stats[key], format)),
          element("small", short, "muted"),
        );
        container.append(card);
      }

      const coverage = data.coverage;

      text(
        "record-coverage",
        `관측 경기 ${coverage.observed_games}개 중 ` +
          `품질 채택 ${coverage.admitted_games}개 · ` +
          `제외 선수 기록 ${coverage.excluded_rows}개. ` +
          "공식 전체 출전 성적이 아닌 채택 자료의 집계입니다.",
      );
    }

    function renderTable(data) {
      const table = $("record-table");
      const head = table.tHead;
      const body = table.tBodies[0];

      head.replaceChildren();
      body.replaceChildren();

      const columns = METRICS[role.value];
      const header = element("tr");

      header.append(element("th", "기간"));
      header.append(element("th", "채택/관측 경기"));

      for (const [, label, short] of columns) {
        const th = element("th", short);
        th.title = label;
        header.append(th);
      }

      head.append(header);

      for (const item of data.periods) {
        const row = element("tr");

        row.append(
          element("td", item.label),
          element(
            "td",
            `${item.coverage.admitted_games}/${item.coverage.observed_games}`,
          ),
        );

        for (const [key, , , format] of columns) {
          row.append(element("td", formatValue(item.stats[key], format)));
        }

        body.append(row);
      }

      text(
        "period-table-title",
        {
          career: "연도별 전체 기록",
          year: "월별 전체 기록",
          month: "경기별 전체 기록",
        }[period.value],
      );
    }

    function renderChart() {
      const chart = $("record-chart");
      chart.replaceChildren();

      if (!detail) {
        return;
      }

      const definition = METRICS[role.value].find(
        (item) => item[0] === metric.value,
      );

      if (!definition) {
        return;
      }

      const [key, label, , format] = definition;
      const values = detail.periods.map((item) => item.stats[key]);
      const known = values.filter(Number.isFinite);

      text("record-chart-label", label);

      if (!known.length) {
        chart.append(
          svg(
            "text",
            {
              x: 400,
              y: 145,
              "text-anchor": "middle",
              class: "chart-label",
            },
            "지원되는 기록이 없습니다.",
          ),
        );
        return;
      }

      const left = 65;
      const right = 775;
      const top = 20;
      const bottom = 250;
      const max = Math.max(...known, 0);

      const ceiling =
        format === "innings" || format === undefined
          ? Math.max(4, Math.ceil(max / 4) * 4)
          : Math.max(max * 1.12, 0.01);

      const x = (index) =>
        values.length === 1
          ? (left + right) / 2
          : left + ((right - left) * index) / (values.length - 1);

      const y = (value) => bottom - ((bottom - top) * value) / ceiling;

      for (let index = 0; index <= 4; index += 1) {
        const value = (ceiling * index) / 4;

        chart.append(
          svg("line", {
            x1: left,
            x2: right,
            y1: y(value),
            y2: y(value),
            class: "chart-grid",
          }),
          svg(
            "text",
            {
              x: left - 8,
              y: y(value) + 4,
              "text-anchor": "end",
              class: "chart-label",
            },
            formatValue(value, format),
          ),
        );
      }

      let previous = null;
      const labelInterval = Math.max(1, Math.ceil(values.length / 7));

      detail.periods.forEach((item, index) => {
        const value = item.stats[key];

        if (index % labelInterval === 0 || index === values.length - 1) {
          const labelText =
            period.value === "month" ? item.label.slice(5, 10) : item.label;

          chart.append(
            svg(
              "text",
              {
                x: x(index),
                y: 275,
                "text-anchor": "middle",
                class: "chart-label",
              },
              labelText,
            ),
          );
        }

        if (!Number.isFinite(value)) {
          previous = null;
          return;
        }

        if (previous !== null) {
          chart.append(
            svg("line", {
              x1: x(previous.index),
              y1: y(previous.value),
              x2: x(index),
              y2: y(value),
              class: "chart-line",
            }),
          );
        }

        const point = svg("circle", {
          cx: x(index),
          cy: y(value),
          r: 4,
          class: "chart-point",
        });

        point.append(
          svg("title", {}, `${item.label}: ${formatValue(value, format)}`),
        );

        chart.append(point);
        previous = { index, value };
      });
    }

    function renderDetail(data) {
      detail = data;

      const team = TEAMS.find((item) => item[0] === teamId);

      $("player-profile").dataset.team = String(teamId);
      text("profile-mark", team[1]);
      text("profile-team", `${team[2]} · 선택 팀`);
      text("profile-name", playerName(data.player));
      text("profile-role", role.value === "hitter" ? "타자" : "투수");
      text("profile-id", `선수 ID: ${data.player.player_id}`);

      updatePeriods(data);

      text(
        "record-heading",
        period.value === "career"
          ? "전체 수록 기간 누적 기록"
          : `${data.year}년${data.month ? ` ${data.month}월` : ""} 누적 기록`,
      );

      const previousMetric = metric.value;

      metric.replaceChildren();

      // 실제 조회 범위에서 적어도 하나의 값이 존재하는
      // 지표만 그래프 선택 항목으로 제공한다.
      for (const [key, label] of METRICS[role.value]) {
        if (data.periods.some((item) => Number.isFinite(item.stats[key]))) {
          addOption(metric, key, label);
        }
      }

      if (
        [...metric.options].some((option) => option.value === previousMetric)
      ) {
        metric.value = previousMetric;
      } else if (
        [...metric.options].some(
          (option) =>
            option.value === (role.value === "hitter" ? "avg" : "era"),
        )
      ) {
        metric.value = role.value === "hitter" ? "avg" : "era";
      }

      metric.disabled = metric.options.length === 0;

      renderMetrics(data);
      renderTable(data);
      renderChart();

      $("player-detail").hidden = false;
      $("player-empty").hidden = true;

      notice("선수 기록을 불러왔습니다.");
    }

    async function loadRecord(reset = false) {
      cancel();

      if (!roster.some((player) => player.player_id === select.value)) {
        clearDetail();
        return;
      }

      if (reset) {
        clearDetail();
        period.value = "career";
        scope.value = "all";
      }

      const params = {
        team: teamId,
        role: role.value,
        player_id: select.value,
        scope: scope.value,
      };

      if (period.value !== "career") {
        if (!year.value) {
          notice("조회할 연도가 없습니다.");
          return;
        }

        params.year = year.value;
      }

      if (period.value === "month") {
        if (!month.value) {
          notice("조회할 월이 없습니다.");
          return;
        }

        params.month = month.value;
      }

      const controller = new AbortController();
      request = controller;

      $("record-metrics").replaceChildren();
      $("record-table").tBodies[0].replaceChildren();
      $("record-chart").replaceChildren();
      text("record-coverage", "기록을 불러오는 중입니다.");

      notice("선수 기록을 조회하는 중입니다.");

      try {
        const data = await api("/api/player-record", params, controller.signal);

        if (request === controller) {
          renderDetail(data);
        }
      } catch (error) {
        if (!controller.signal.aborted) {
          clearDetail();
          notice(error.message, true);
        }
      } finally {
        if (request === controller) {
          request = null;
        }
      }
    }

    for (const [id, short, name] of TEAMS) {
      const button = element("button", null, "team-button");
      const mark = element("span", short, "team-mark");

      button.type = "button";
      button.dataset.team = String(id);
      button.setAttribute("aria-pressed", "false");
      button.append(mark, element("span", name));

      button.addEventListener("click", () => chooseTeam(id));
      teamGrid.append(button);
    }

    role.addEventListener("change", loadRoster);
    search.addEventListener("input", filterRoster);
    select.addEventListener("change", () => loadRecord(true));

    period.addEventListener("change", () => {
      if (detail) {
        updatePeriods(detail);
        loadRecord();
      }
    });

    year.addEventListener("change", () => {
      if (detail) {
        updatePeriods(detail);
        loadRecord();
      }
    });

    month.addEventListener("change", () => loadRecord());

    scope.addEventListener("change", () => {
      period.value = "career";
      loadRecord();
    });

    metric.addEventListener("change", renderChart);

    window.addEventListener("pagehide", cancel);

    // 리플레이 선수 링크의 명시적 선택은 선호 팀보다 우선한다.
    const link = new URLSearchParams(location.hash.slice(1));
    const linkedTeam = Number(link.get("team"));

    if (
      TEAMS.some((item) => item[0] === linkedTeam) &&
      ["hitter", "pitcher"].includes(link.get("role")) &&
      link.get("player")
    ) {
      chooseTeam(linkedTeam);
      role.value = link.get("role");
      desiredPlayer = link.get("player");
      loadRoster();
    } else {
      const favorite = Number(window.KboPreferences.get().favoriteTeam);

      if (TEAMS.some((item) => item[0] === favorite)) {
        chooseTeam(favorite);
      }
    }
  }

  /* 리플레이 현재 경계 기준 선수 기록 */

  let gameRequest = null;
  let gameKey = null;
  let renderedGame = null;
  let latestReplay = null;
  let jumpTo = null;

  const selectedGamePlayer = { away: null, home: null };
  const gameRole = { away: "hitter", home: "hitter" };

  function resetGameRecords() {
    gameRequest?.abort();
    gameRequest = null;
    gameKey = null;
    renderedGame = null;
    latestReplay = null;

    for (const side of ["away", "home"]) {
      selectedGamePlayer[side] = null;

      $(`${side}-order`)?.replaceChildren();
      $(`${side}-pa-history`)?.replaceChildren();
    }

    for (const id of [
      "field-batter",
      "field-pitcher",
      "field-runner1",
      "field-runner2",
      "field-runner3",
    ]) {
      text(id, "—");
    }

    text("game-records-status", "재생 위치의 기록을 확인합니다.");
  }

  function renderField(field) {
    text("field-batter", field ? playerName(field.batter) : "미확인");
    text("field-pitcher", field ? playerName(field.pitcher) : "미확인");

    for (let index = 0; index < 3; index += 1) {
      text(
        `field-runner${index + 1}`,
        field
          ? field.bases[index]
            ? playerName(field.bases[index])
            : "주자 없음"
          : "미확인",
      );
    }

    text(
      "field-record-note",
      field?.outs === 3
        ? "반이닝 종료 시 기록된 잔루와 직전 타석 참가자입니다."
        : "직전 타석 참가자와 타석 종료 시점의 주자입니다.",
    );
  }

  function playerLink(item, role) {
    const link = element("a", "선수 기록 보기", "player-detail-link");

    const hash = new URLSearchParams({
      team: item.team_id,
      role,
      player: item.player_id,
    });

    link.href = `/players#${hash}`;

    return link;
  }

  function renderHistory(side, item, role) {
    const container = $(`${side}-pa-history`);
    container.replaceChildren();

    if (!item) {
      container.append(
        element("p", "선수를 선택하면 타석 이력이 표시됩니다.", "muted"),
      );
      return;
    }

    container.append(
      element(
        "h3",
        `${playerName(item)} · ${role === "hitter" ? "타석 결과" : "상대 타석 결과"}`,
      ),
    );

    const links = element("div", null, "record-history-grid");

    for (const appearance of item.appearances) {
      const button = element("button", null, "record-history-item");
      button.type = "button";

      const half = appearance.half === "top" ? "초" : "말";

      button.append(
        element(
          "small",
          `${appearance.inning}회${half} · ${appearance.pa_number}번째`,
        ),
        element("strong", EVENTS[appearance.event] ?? "미확인"),
      );

      if (!appearance.credited) {
        button.append(element("small", "기록 귀속 미확인", "muted"));
      }

      button.addEventListener("click", () => jumpTo(appearance.boundary));

      links.append(button);
    }

    if (!links.childElementCount) {
      links.append(element("p", "귀속된 타석 이력이 없습니다.", "muted"));
    }

    container.append(links, playerLink(item, role));
  }

  function renderTeam(side) {
    if (!renderedGame || !latestReplay) {
      return;
    }

    const role = gameRole[side];
    const body = $(`${side}-order`);
    const head = $(`${side}-record-head`);

    body.replaceChildren();
    head.replaceChildren();

    const players = renderedGame[side][role];
    const byId = new Map(players.map((item) => [item.player_id, item]));

    const columns = metricList(
      role,
      role === "hitter" ? GAME_HITTER_KEYS : GAME_PITCHER_KEYS,
    );

    const header = element("tr");
    header.append(
      element("th", role === "hitter" ? "타순" : "구분"),
      element("th", "선수"),
    );

    for (const [, label, short] of columns) {
      const th = element("th", short);
      th.title = label;
      header.append(th);
    }

    head.append(header);

    const starter = latestReplay.starters[side]?.player_id;
    const used = new Set();
    let selected = null;

    function addRow(order, player, current = false) {
      const row = element("tr");
      const item = player ? byId.get(player.player_id) : null;

      if (current) {
        row.classList.add("current-batter");
      }

      row.append(element("td", order));

      const nameCell = element("td");

      if (player && item) {
        const button = element(
          "button",
          playerName(item),
          "player-name-button",
        );
        button.type = "button";

        if (selectedGamePlayer[side] === item.player_id) {
          button.setAttribute("aria-pressed", "true");
          selected = item;
        }

        button.addEventListener("click", () => {
          selectedGamePlayer[side] = item.player_id;
          renderTeam(side);
        });

        nameCell.append(button);

        if (item.uncredited) {
          nameCell.append(
            element(
              "small",
              `귀속 미확인 ${item.uncredited}`,
              "muted record-warning",
            ),
          );
        }

        used.add(item.player_id);
      } else {
        nameCell.textContent = player ? playerName(player) : "미관측";
      }

      row.append(nameCell);

      for (const [key, , , format] of columns) {
        row.append(element("td", formatValue(item?.stats[key], format)));
      }

      body.append(row);
    }

    if (role === "hitter") {
      const order = latestReplay.batting_order?.[side];
      const slots =
        order?.slots ??
        Array.from({ length: 9 }, (_, index) => ({
          order: index + 1,
          players: [],
        }));

      for (const slot of slots) {
        const observed = [...slot.players].reverse();

        addRow(
          String(slot.order),
          observed[0] ?? null,
          order?.current_slot === slot.order,
        );

        for (const previous of observed.slice(1)) {
          addRow(`${slot.order} · 이전`, previous);
        }
      }

      // 기존 전체 관측 타자 영역을 중복 생성하지 않는다.
      // 복원 타순에 포함되지 않은 선수만 추가한다.
      for (const player of players) {
        if (!used.has(player.player_id)) {
          addRow("미확인", player);
        }
      }
    } else {
      for (const player of players) {
        addRow(player.player_id === starter ? "선발" : "등판", player);
      }
    }

    if (!selected && players.length) {
      selected = players[0];
      selectedGamePlayer[side] = selected.player_id;
    }

    renderHistory(side, selected, role);

    for (const button of document.querySelectorAll(
      `[data-record-side="${side}"]`,
    )) {
      button.setAttribute(
        "aria-pressed",
        String(button.dataset.recordRole === role),
      );
    }

    text(`${side}-count`, `${players.length}명`);
  }

  async function renderReplay(data, jump) {
    if (!$("game-records-status")) {
      return;
    }

    if (!data) {
      resetGameRecords();
      return;
    }

    jumpTo = jump;

    const nextKey = data.boundary;

    if (gameKey === nextKey) {
      return;
    }

    if (latestReplay?.game.game_id !== data.game.game_id) {
      selectedGamePlayer.away = null;
      selectedGamePlayer.home = null;
      gameRole.away = "hitter";
      gameRole.home = "hitter";
    }

    gameRequest?.abort();

    latestReplay = data;
    gameKey = nextKey;
    renderedGame = null;

    // 이전 타석의 통계가 새 경기 상태에 남지 않도록 제거한다.
    for (const side of ["away", "home"]) {
      $(`${side}-order`).replaceChildren();
      $(`${side}-pa-history`).replaceChildren();
      $(`${side}-record-head`).replaceChildren();
      text(`${side}-count`, "—");
    }

    renderField(null);
    text("game-records-status", "현재 타석까지의 기록 조회 중");

    const controller = new AbortController();
    gameRequest = controller;

    try {
      const result = await api(
        "/api/game-records",
        {
          game_id: data.game.game_id,
          boundary: nextKey,
        },
        controller.signal,
      );

      if (
        gameRequest !== controller ||
        result.game_id !== data.game.game_id ||
        result.boundary !== nextKey
      ) {
        return;
      }

      renderedGame = result;

      renderField(result.field);

      for (const side of ["away", "home"]) {
        renderTeam(side);
      }

      const coverage = result.coverage;

      text(
        "game-records-status",
        `타석 ${result.pa_number}까지의 관측 기록 · ` +
          `미지원 상태 ${coverage.excluded_states}개 · ` +
          `미확인 결과 ${coverage.unverified_results}개`,
      );
    } catch (error) {
      if (!controller.signal.aborted) {
        gameKey = null;
        text("game-records-status", error.message);
      }
    } finally {
      if (gameRequest === controller) {
        gameRequest = null;
      }
    }
  }

  function initializeGameRecords() {
    for (const button of document.querySelectorAll("[data-record-side]")) {
      button.addEventListener("click", () => {
        const side = button.dataset.recordSide;
        gameRole[side] = button.dataset.recordRole;
        selectedGamePlayer[side] = null;
        renderTeam(side);
      });
    }
  }

  window.KboRecords = Object.freeze({
    renderReplay,
    resetGameRecords,
  });

  initializePlayers();
  initializeGameRecords();

  window.addEventListener("pagehide", () => {
    gameRequest?.abort();
  });
})();
