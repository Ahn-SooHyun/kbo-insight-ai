"use strict";

(() => {
  const byId = (id) => document.getElementById(id);
  const decimal = (value) => (Number.isFinite(value) ? value.toFixed(2) : "—");
  const percent = (value) =>
    Number.isFinite(value) ? `${decimal(100 * value)}%` : "—";
  const record = ({ wins, losses, ties }) => `${wins}–${losses}–${ties}`;
  const dateLabel = (date) => date.slice(0, 10).replaceAll("-", ". ");
  function node(tag, text, className = "") {
    const result = document.createElement(tag);
    result.textContent = text;
    result.className = className;
    return result;
  }

  function cells(parent, values, header = false) {
    const tr = document.createElement("tr");
    for (const [index, value] of values.entries()) {
      const heading = header || index === 0;
      const cell = node(heading ? "th" : "td", value);
      if (heading) {
        cell.scope = header ? "col" : "row";
      }
      tr.append(cell);
    }
    parent.append(tr);
  }

  async function read(path, params = {}) {
    const response = await fetch(`${path}?${new URLSearchParams(params)}`);
    const result = await response.json();
    if (!response.ok) {
      throw new Error(result.error || "자료를 불러오지 못했습니다.");
    }
    return result;
  }

  function shortcuts(input) {
    function refresh() {
      for (const button of document.querySelectorAll("[data-cutoff]")) {
        button.setAttribute(
          "aria-pressed",
          String(button.dataset.cutoff === input.value),
        );
      }
    }

    for (const button of document.querySelectorAll("[data-cutoff]")) {
      button.addEventListener("click", () => {
        input.value = button.dataset.cutoff;
        refresh();
        input.dispatchEvent(new Event("change", { bubbles: true }));
      });
    }
    input.addEventListener("change", refresh);
    refresh();
  }

  function submit(form, status, results, action) {
    const fields = [...form.elements];
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      fields.forEach((field) => {
        field.disabled = true;
      });
      results.hidden = true;
      status.textContent = "계산 중입니다.";
      try {
        await action();
        results.hidden = false;
        status.textContent = "";
      } catch (error) {
        status.textContent = error.message;
      } finally {
        fields.forEach((field) => {
          field.disabled = false;
        });
      }
    });
  }

  function chance(value, valid) {
    return Number.isFinite(value)
      ? `${percent(value)} (${valid})`
      : `미결정 (${valid})`;
  }

  const regularFirst = ({ regular_season: regular }) =>
    regular.regular_season_first.probabilities["1"];
  const qualification = ({ regular_season: regular }) =>
    regular.postseason_qualification.probabilities["1"];
  const champion = (team) => team.korean_series.probability;

  function drawPodium(teams, score, postseason, completed) {
    const podium = byId("season-podium");
    podium.replaceChildren();
    byId("season-podium-title").textContent = postseason
      ? "M1 · 한국시리즈 우승 확률 상위"
      : completed
        ? "정규시즌 최종 순위"
        : "M1 · 정규시즌 1위 확률 상위";
    const eligible = teams
      .filter((team) => Number.isFinite(score(team)) && score(team) > 0)
      .sort(
        (first, second) =>
          score(second) - score(first) || first.team_id - second.team_id,
      );
    if (!eligible.length) {
      podium.append(
        node("p", "유효 반복이 없어 상위권을 표시할 수 없습니다.", "muted"),
      );
      return;
    }

    const tieGroups = [];
    for (const team of eligible) {
      const previous = tieGroups.at(-1);
      if (previous?.value === score(team)) {
        previous.names.push(team.name);
      } else {
        const rank = tieGroups.reduce(
          (count, group) => count + group.names.length,
          1,
        );
        if (rank > 3) {
          break;
        }
        tieGroups.push({
          rank,
          value: score(team),
          names: [team.name],
          id: team.team_id,
        });
      }
    }

    for (const { rank, value, names, id } of tieGroups) {
      const card = node("article", "", `podium-card podium-${rank}`);
      card.dataset.team = id;
      card.append(
        node(
          "span",
          names.length > 1 ? `공동 ${rank}위` : `${rank}위`,
          "podium-rank",
        ),
        node("strong", names.join(" · ")),
        node(
          "span",
          completed && !postseason ? `최종 ${rank}위` : percent(value),
          "podium-probability",
        ),
      );
      podium.append(card);
    }
  }

  function forecasts(form) {
    const input = byId("season-forecast-date");
    const mode = byId("season-forecast-retrospective");
    const status = byId("season-forecast-status");
    const results = byId("season-forecast-results");
    const tabs = byId("season-view-tabs");
    const animatedPanels = results.querySelectorAll(
      ".podium-wrap, .analytics-table",
    );
    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
    let transition = [];
    let forecast;
    shortcuts(input);
    for (const field of [input, mode]) {
      field.addEventListener("change", () => {
        forecast = null;
        results.hidden = true;
        status.textContent = "";
      });
    }

    function render() {
      const postseason = location.hash === "#postseason";
      const view = postseason ? "postseason" : "regular";
      const changed = tabs.dataset.view !== view;
      tabs.dataset.view = view;
      byId("regular-view").ariaCurrent = postseason ? "false" : "page";
      byId("postseason-view").ariaCurrent = postseason ? "page" : "false";
      if (!forecast) {
        return;
      }

      const { teams, schedule } = forecast;
      const completed = schedule.mode === "completed_regular_season";
      const score = postseason
        ? champion
        : completed
          ? ({ regular_season: regular }) =>
              regular.rank.unresolved === 0 &&
              Number.isInteger(regular.rank.expected)
                ? 11 - regular.rank.expected
                : null
          : regularFirst;
      const modeLabel = {
        retrospective_schedule_assumption: "사후 확정 일정 가정",
        provided_snapshot_unverified: "공개 일정 스냅샷 · 기재 시각 기준",
        completed_regular_season: "정규시즌 확정 경기 기록",
      };
      byId("season-results-title").textContent = postseason
        ? "M1 · 포스트시즌 전망"
        : completed
          ? "정규시즌 최종 순위 · 실제 기록"
          : "M1 · 정규시즌 전망";
      byId("season-as-of-summary").textContent = dateLabel(forecast.as_of_kst);
      byId("season-schedule-summary").textContent =
        modeLabel[schedule.mode] ?? "일정 출처 미확인";
      byId("season-run-summary").textContent =
        `${forecast.iterations.toLocaleString("ko-KR")}회 · 시드 ${forecast.seed}`;
      for (const [id, count] of [
        ["season-completed-summary", forecast.completed_games],
        ["season-scheduled-summary", forecast.scheduled_games],
        ["season-missing-summary", forecast.missing_games],
      ]) {
        byId(id).textContent = `${count.toLocaleString("ko-KR")}경기`;
      }

      drawPodium(teams, score, postseason, completed);
      const header = byId("season-forecast-columns");
      const body = byId("season-forecast-rows");
      header.replaceChildren();
      body.replaceChildren();
      cells(
        header,
        postseason
          ? [
              "팀",
              "포스트시즌 진출",
              "준플레이오프 참가",
              "플레이오프 참가",
              "한국시리즈 진출",
              "한국시리즈 우승",
            ]
          : completed
            ? [
                "팀",
                "최종 승수",
                "최종 순위",
                "정규시즌 1위",
                "포스트시즌 진출",
              ]
            : [
                "팀",
                "기대 승수",
                "기대 순위",
                "정규시즌 1위",
                "포스트시즌 진출",
              ],
        true,
      );

      const ordered = [...teams].sort((first, second) =>
        postseason
          ? (champion(second) ?? -1) - (champion(first) ?? -1)
          : (first.regular_season.rank.expected ?? Infinity) -
            (second.regular_season.rank.expected ?? Infinity),
      );

      for (const team of ordered) {
        const regular = team.regular_season;
        const advancement = chance(
          qualification(team),
          regular.postseason_qualification.valid,
        );
        const round = (event) => chance(event.probability, event.valid);
        cells(
          body,
          postseason
            ? [
                team.name,
                advancement,
                round(team.postseason_rounds.semiPlayoff.reach),
                round(team.postseason_rounds.playoff.reach),
                round(team.korean_series_entry),
                round(team.korean_series),
              ]
            : [
                team.name,
                completed
                  ? (regular.final_wins.expected ?? "—")
                  : decimal(regular.final_wins.expected),
                completed
                  ? (regular.rank.expected ?? "미결정")
                  : decimal(regular.rank.expected),
                chance(regularFirst(team), regular.regular_season_first.valid),
                advancement,
              ],
        );
      }

      if (changed && !results.hidden && !reducedMotion.matches) {
        transition.forEach((animation) => animation.cancel());
        transition = [...animatedPanels].map((panel) =>
          panel.animate(
            [
              { opacity: 0.7, transform: "translateY(5px)" },
              { opacity: 1, transform: "translateY(0)" },
            ],
            { duration: 190, easing: "ease-out" },
          ),
        );
      }
    }

    reducedMotion.addEventListener("change", (event) => {
      if (event.matches) {
        transition.forEach((animation) => animation.cancel());
      }
    });
    window.addEventListener("hashchange", render);
    render();
    submit(form, status, results, async () => {
      const cutoff = input.value;
      const assumption = mode.value;
      forecast = await read("/api/season-forecast", {
        as_of: cutoff,
        retrospective: assumption,
      });
      if (input.value !== cutoff || mode.value !== assumption) {
        forecast = null;
        throw new Error(
          "기준일이 바뀌었습니다. 선택한 조건으로 다시 계산하세요.",
        );
      }
      render();
    });
  }

  function strength(form) {
    const input = byId("team-strength-date");
    const status = byId("team-strength-status");
    const results = byId("team-strength-results");
    const select = byId("team-strength-team");
    const windowSelect = byId("team-strength-window");
    const splits = byId("team-strength-splits");
    let data;
    shortcuts(input);
    input.addEventListener("change", () => {
      results.hidden = true;
      status.textContent = "";
    });

    function renderTeam() {
      const team = data?.teams.find(
        (item) => String(item.team_id) === select.value,
      );
      if (!team) {
        return;
      }
      const period = team[windowSelect.value];
      splits.replaceChildren();
      const add = (name, item) =>
        cells(splits, [
          name,
          record(item),
          percent(item.win_rate),
          decimal(item.run_difference_per_game),
        ]);
      add("홈", period.home);
      add("원정", period.away);
      for (const opponent of data.teams) {
        const versus = period.opponents[opponent.team_id];
        if (versus) {
          add(opponent.name, versus);
        }
      }
    }

    select.addEventListener("change", renderTeam);
    windowSelect.addEventListener("change", renderTeam);
    submit(form, status, results, async () => {
      const cutoff = input.value;
      data = await read("/api/team-strength", { as_of: cutoff });
      if (input.value !== cutoff) {
        throw new Error("기준일이 바뀌었습니다. 다시 조회하세요.");
      }

      const body = byId("team-strength-rows");
      const selected = select.value;
      body.replaceChildren();
      select.replaceChildren();
      for (const team of [...data.teams].sort(
        (a, b) =>
          (b.season.overall.win_rate ?? -1) - (a.season.overall.win_rate ?? -1),
      )) {
        const season = team.season.overall;
        const recent = team.recent.overall;
        cells(body, [
          team.name,
          record(season),
          percent(season.win_rate),
          decimal(season.runs_for_per_game),
          decimal(season.runs_against_per_game),
          record(recent),
          percent(recent.win_rate),
        ]);
        select.add(new Option(team.name, team.team_id));
      }
      if ([...select.options].some((option) => option.value === selected)) {
        select.value = selected;
      }
      renderTeam();
    });
  }

  function modelCharts() {
    const chart = byId("model-performance-chart");
    const measures = [
      ["M1", "경기 승무패 Log loss", 0.788515, 0.785552],
      ["M2", "타석 결과 Log loss", 1.703398, 1.686291],
      ["M3 타자", "정규화 MAE", 0.331951, 0.331914],
      ["M3 투수", "정규화 MAE", 0.323385, 0.364164],
      ["M4", "승리 확률 Log loss", 0.47195, 0.46395],
      ["M5", "공동 Log loss · 전체 빈도 기준", 3.671111, 3.369668],
    ];
    for (const [model, measure, baseline, operating] of measures) {
      const card = node("article", "", "model-chart");
      const difference = (100 * (operating - baseline)) / baseline;
      const trend =
        difference < 0 ? "positive" : difference > 0 ? "negative" : "";
      const movement =
        difference < 0 ? "감소" : difference > 0 ? "증가" : "변화 없음";
      const heading = node("div", "", "model-chart-heading");
      heading.append(
        node("h3", model),
        node(
          "span",
          difference
            ? `오차 ${decimal(Math.abs(difference))}% ${movement}`
            : movement,
          `model-trend ${trend}`,
        ),
      );
      card.append(heading, node("p", measure, "model-chart-measure"));
      for (const [label, value, style] of [
        ["기준", baseline, "baseline"],
        ["운영", operating, "operating"],
      ]) {
        const line = node("div", "", `model-chart-line ${style}`);
        const bar = node("progress", "");
        bar.max = Math.max(baseline, operating);
        bar.value = value;
        bar.setAttribute("aria-hidden", "true");
        line.append(node("span", label), bar, node("strong", value.toFixed(6)));
        card.append(line);
      }
      chart.append(card);
    }
  }

  async function models() {
    modelCharts();
    const statuses = [...document.querySelectorAll("[data-model]")];
    const summary = byId("model-connection-summary");
    try {
      const data = await read("/api/models");
      let loaded = 0;
      for (const cell of statuses) {
        const model = data.models.find(
          (item) => item.name === cell.dataset.model,
        );
        const connected = model?.loaded === true;
        loaded += Number(connected);
        const status = node(
          "span",
          connected ? "연결됨" : "미연결",
          `model-connection ${connected ? "positive" : "muted"}`,
        );
        if (model) {
          status.title = `실행 ID ${model.run_id}`;
        }
        cell.replaceChildren(status);
      }
      summary.textContent = `운영 예측기 ${statuses.length}개 중 ${loaded}개 연결`;
    } catch {
      summary.textContent = "서버 연결 상태를 확인하지 못했습니다.";
      statuses.forEach((cell) => {
        cell.textContent = "확인 실패";
      });
    }
  }

  const forecastForm = byId("season-forecast-form");
  const strengthForm = byId("team-strength-form");
  if (forecastForm) {
    forecasts(forecastForm);
  } else if (strengthForm) {
    strength(strengthForm);
  } else if (byId("model-catalog")) {
    void models();
  }
})();
