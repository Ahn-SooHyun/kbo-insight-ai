"use strict";

(() => {
  const byId = (id) => document.getElementById(id);
  const decimal = (value) => (Number.isFinite(value) ? value.toFixed(2) : "—");
  const percent = (value) =>
    Number.isFinite(value) ? `${decimal(100 * value)}%` : "—";
  const status = byId("season-forecast-status");
  const submit = byId("season-forecast-submit");

  function chance(value, valid) {
    return Number.isFinite(value) ? `${percent(value)} (${valid})` : "—";
  }

  function record(results) {
    return `${results.wins}–${results.losses}–${results.ties}`;
  }

  function append(body, values) {
    const line = body.insertRow();
    for (const value of values) {
      line.insertCell().textContent = value;
    }
  }

  function render(data) {
    const forecast = byId("season-forecast-rows");
    const strength = byId("team-strength-rows");
    const scheduleMode = {
      retrospective_schedule_assumption: "사후 일정 가정",
      provided_snapshot_unverified: "제공한 일정의 공개 시각 표기 적용",
      completed_regular_season: "정규시즌 완료",
    };
    const mode = scheduleMode[data.schedule.mode] || "제공한 일정 스냅샷";

    byId("season-schedule-summary").textContent =
      `${data.as_of_kst} · ${mode} · 완료 ${data.completed_games}경기 · ` +
      `잔여 ${data.scheduled_games}경기 · 일정 미확보 ${data.missing_games}경기 · ` +
      `${data.iterations}회, 시드 ${data.seed}`;
    forecast.replaceChildren();
    strength.replaceChildren();

    const teams = [...data.teams].sort(
      (first, second) =>
        (first.regular_season.rank.expected ?? Infinity) -
          (second.regular_season.rank.expected ?? Infinity) ||
        first.team_id - second.team_id,
    );

    for (const team of teams) {
      const summary = team.regular_season;
      const first = summary.regular_season_first;
      const qualifies = summary.postseason_qualification;
      const title = team.korean_series;
      append(forecast, [
        team.name,
        decimal(summary.final_wins.expected),
        decimal(summary.rank.expected),
        chance(first.probabilities["1"], first.valid),
        chance(qualifies.probabilities["1"], qualifies.valid),
        chance(title.probability, title.valid),
      ]);

      const season = team.observed_strength.season.overall;
      const recent = team.observed_strength.recent.overall;
      append(strength, [
        team.name,
        record(season),
        percent(season.win_rate),
        decimal(season.runs_for_per_game),
        decimal(season.runs_against_per_game),
        record(recent),
        percent(recent.win_rate),
      ]);
    }

    byId("season-forecast-results").hidden = false;
    byId("team-strength").hidden = false;
  }

  byId("season-forecast-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const query = new URLSearchParams({
      as_of: byId("season-forecast-date").value,
      retrospective: byId("season-forecast-retrospective").checked
        ? "yes"
        : "no",
    });

    submit.disabled = true;
    byId("season-forecast-results").hidden = true;
    byId("team-strength").hidden = true;
    status.textContent = "정규시즌과 한국시리즈 전망을 계산하고 있습니다.";

    try {
      const response = await fetch(`/api/season-forecast?${query}`);
      const data = await response.json();
      if (!response.ok) {
        throw new Error(data.error || "전망을 계산하지 못했습니다.");
      }

      render(data);
      status.textContent = "";
    } catch (error) {
      status.textContent = error.message;
    } finally {
      submit.disabled = false;
    }
  });
})();
