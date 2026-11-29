"use strict";

(() => {
  const COOKIE_NAME = "kbo_preferences_v1";
  const COOKIE_MAX_AGE = 365 * 24 * 60 * 60;

  const DEFAULTS = Object.freeze({
    theme: "system",
    favoriteTeam: "none",
    commentary: "off",
    commentaryCrew: "sbs",
  });

  const THEMES = new Set(["light", "dark", "system"]);

  const TEAM_NAMES = Object.freeze({
    2001: "KIA",
    2002: "KT",
    2003: "LG",
    2004: "NC",
    2005: "SSG",
    2006: "두산",
    2007: "롯데",
    2008: "삼성",
    2009: "키움",
    2010: "한화",
  });

  const TEAMS = new Set(["none", ...Object.keys(TEAM_NAMES)]);

  const COMMENTARY = Object.freeze({
    off: "off",
    broadcast: "broadcast",
    expert: "broadcast",
    data: "data",
    beginner: "data",
  });
  const COMMENTARY_CREWS = new Set(["sbs", "player"]);

  const systemTheme = window.matchMedia("(prefers-color-scheme: dark)");

  const $ = (id) => document.getElementById(id);

  let mediaAssets = [];
  let mediaStatus = "loading";

  const logos = new WeakMap();

  /* 브라우저 설정 */

  function normalize(raw) {
    const value =
      raw && typeof raw === "object" && !Array.isArray(raw) ? raw : {};

    return {
      theme: THEMES.has(value.theme) ? value.theme : DEFAULTS.theme,

      favoriteTeam: TEAMS.has(value.favoriteTeam)
        ? value.favoriteTeam
        : DEFAULTS.favoriteTeam,

      commentary: Object.hasOwn(COMMENTARY, value.commentary)
        ? COMMENTARY[value.commentary]
        : DEFAULTS.commentary,
      commentaryCrew: COMMENTARY_CREWS.has(value.commentaryCrew)
        ? value.commentaryCrew
        : ["data", "beginner"].includes(value.commentary)
          ? "player"
          : DEFAULTS.commentaryCrew,
    };
  }

  function readCookie() {
    try {
      const prefix = `${COOKIE_NAME}=`;

      const item = document.cookie
        .split(";")
        .map((part) => part.trim())
        .find((part) => part.startsWith(prefix));

      return item ? item.slice(prefix.length) : null;
    } catch {
      return null;
    }
  }

  function getPreferences() {
    const raw = readCookie();

    try {
      return raw === null
        ? normalize(null)
        : normalize(JSON.parse(decodeURIComponent(raw)));
    } catch {
      return normalize(null);
    }
  }

  function savePreferences(raw) {
    const encoded = encodeURIComponent(JSON.stringify(normalize(raw)));

    const secure = location.protocol === "https:" ? "; Secure" : "";

    try {
      document.cookie =
        `${COOKIE_NAME}=${encoded}; Max-Age=${COOKIE_MAX_AGE}` +
        "; Path=/; SameSite=Lax" +
        secure;
    } catch {
      return false;
    }

    return readCookie() === encoded;
  }

  function applyTheme(preferences = getPreferences()) {
    const theme =
      preferences.theme === "system"
        ? systemTheme.matches
          ? "dark"
          : "light"
        : preferences.theme;

    document.documentElement.dataset.theme = theme;

    document.documentElement.dataset.themePreference = preferences.theme;
  }

  window.KboPreferences = Object.freeze({
    get: getPreferences,
  });

  applyTheme();

  systemTheme.addEventListener("change", () => {
    const preferences = getPreferences();

    if (preferences.theme === "system") {
      applyTheme(preferences);
    }
  });

  window.addEventListener("focus", () => applyTheme());
  window.addEventListener("pageshow", () => applyTheme());

  function initializePreferredTeam(field) {
    let observer = null;

    function selectOnce() {
      if (!field.isConnected) {
        observer?.disconnect();
        return;
      }

      if (field.disabled) {
        return;
      }

      observer?.disconnect();

      if (field.querySelector('.team-button[aria-pressed="true"]')) {
        return;
      }

      const favorite = getPreferences().favoriteTeam;

      if (favorite === "none") {
        return;
      }

      const button = field.querySelector(
        `.team-button[data-team="${favorite}"]`,
      );

      if (button && !button.matches(":disabled")) {
        button.click();
      }
    }

    if (!field.disabled) {
      selectOnce();
      return;
    }

    observer = new MutationObserver(selectOnce);

    observer.observe(field, {
      attributes: true,
      attributeFilter: ["disabled"],
    });

    selectOnce();
  }

  function fillForm(form, preferences) {
    for (const [name, value] of Object.entries(preferences)) {
      const field = form.elements.namedItem(name);

      if (field) {
        field.value = value;
      }
    }
  }

  function formPreferences(form) {
    const values = new FormData(form);

    return normalize({
      theme: values.get("theme"),
      favoriteTeam: values.get("favoriteTeam"),
      commentary: values.get("commentary"),
      commentaryCrew: values.get("commentaryCrew"),
    });
  }

  function showStatus(message, error = false) {
    const status = $("preferences-status");

    if (!status) {
      return;
    }

    status.textContent = message;
    status.classList.toggle("error", error);
    status.classList.toggle("saved", !error);
  }

  function commitPreferences(form, preferences, message) {
    if (!savePreferences(preferences)) {
      fillForm(form, getPreferences());
      applyTheme();

      showStatus(
        "설정을 저장하지 못했습니다. 브라우저의 쿠키 허용 여부를 확인하세요.",
        true,
      );

      return;
    }

    const saved = getPreferences();

    fillForm(form, saved);
    applyTheme(saved);
    showStatus(message);
  }

  function initializeSettingsForm() {
    const form = $("preferences-form");

    if (!form) {
      return;
    }

    fillForm(form, getPreferences());

    form.hidden = false;

    form.addEventListener("submit", (event) => event.preventDefault());
    form.addEventListener("change", () => {
      commitPreferences(
        form,
        formPreferences(form),
        "변경한 설정을 저장했습니다.",
      );
    });

    $("reset-preferences").addEventListener("click", () => {
      commitPreferences(
        form,
        normalize(null),
        "모든 설정을 기본값으로 초기화했습니다.",
      );
    });
  }

  /* 공통 UI */

  function element(tag, text = null, className = null) {
    const node = document.createElement(tag);

    if (text !== null) {
      node.textContent = text;
    }

    if (className !== null) {
      node.className = className;
    }

    return node;
  }

  function externalLink(label, url) {
    const link = element("a", label);

    link.href = url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";

    return link;
  }

  function initializeNavigation() {
    const menus = [
      document.querySelector(".site-nav"),
      document.querySelector('.footer-links[aria-label="서비스 링크"]'),
    ];

    for (const menu of menus) {
      if (!menu) {
        continue;
      }

      if (!menu.querySelector('a[href="/players"]')) {
        const link = element("a", "선수 기록");

        link.href = "/players";

        const settings = menu.querySelector('a[href="/settings"]');

        menu.insertBefore(link, settings ?? null);
      }

      for (const [href, label] of [
        ["/forecasts", "시즌 전망"],
        ["/team-strength", "팀 전력 분석"],
        ["/models", "모델 성능·설명"],
      ]) {
        if (!menu.querySelector(`a[href="${href}"]`)) {
          const link = element("a", label);
          link.href = href;
          menu.insertBefore(link, menu.querySelector('a[href="/settings"]'));
        }
      }

      if (!menu.querySelector('a[href="/settings"]')) {
        const link = element("a", "설정");

        link.href = "/settings";
        menu.append(link);
      }

      for (const link of menu.querySelectorAll("a")) {
        if (link.getAttribute("href") === location.pathname) {
          link.setAttribute("aria-current", "page");
        } else {
          link.removeAttribute("aria-current");
        }
      }
    }
  }

  function initializeHome() {
    if (location.pathname !== "/") {
      return;
    }

    const features = document.querySelector("#about .feature-grid");

    if (features && !features.querySelector('a[href="/players"]')) {
      const card = element("article", null, "panel feature-card");

      const link = element("a", "선수 기록 확인 →");

      link.href = "/players";

      card.append(
        element("span", "04", "feature-number"),
        element("h3", "선수 성적 분석"),
        element(
          "p",
          "타자와 투수의 전체 수록 기간, 연도별, 월별 성적을 비교하고 경기별 기록을 확인합니다.",
        ),
        link,
      );

      features.append(card);
    }

    // 서로 다른 평가 지표를 하나의 공통 축으로 비교하지 않는다.
    for (const card of document.querySelectorAll(".home-metric")) {
      const actual = Number(card.querySelector("strong")?.textContent);

      const comparison = card.querySelector(".positive, .negative");

      const match = comparison?.textContent.match(
        /기준\s+([0-9]+(?:\.[0-9]+)?)/,
      );

      const baseline = match ? Number(match[1]) : NaN;

      if (
        !Number.isFinite(actual) ||
        !Number.isFinite(baseline) ||
        actual < 0 ||
        baseline < 0 ||
        Math.max(actual, baseline) <= 0
      ) {
        continue;
      }

      const bars = element("div", null, "model-comparison-bars");

      for (const [label, value, className] of [
        ["기준 모델", baseline, "baseline-meter"],
        ["운영 모델", actual, "operating-meter"],
      ]) {
        const row = element("div", null, "model-comparison-row");

        const meter = element("meter", null, className);

        meter.min = 0;
        meter.max = Math.max(actual, baseline) * 1.12;
        meter.value = value;

        meter.setAttribute("aria-label", `${label}: ${value}`);

        row.append(
          element("span", label),
          meter,
          element("strong", value.toFixed(6)),
        );

        bars.append(row);
      }

      card.append(bars);
    }
  }

  /* 구단 및 선수 이미지 */

  function validMedia(item) {
    return (
      item &&
      typeof item.id === "string" &&
      /^[A-Za-z0-9_-]{1,96}$/.test(item.id) &&
      item.url === `/media/${item.id}` &&
      ["logo", "profile", "game"].includes(item.kind) &&
      Object.hasOwn(TEAM_NAMES, item.team_id) &&
      typeof item.source_url === "string" &&
      item.source_url.startsWith("https://")
    );
  }

  function chooseLogo(teamId, season = null) {
    const candidates = mediaAssets.filter(
      (item) => item.kind === "logo" && item.team_id === teamId,
    );

    const exact = candidates.find((item) => item.season === season);

    if (exact) {
      return exact;
    }

    // 특정 과거 경기에 다른 시즌의 로고를 당시 로고로
    // 표시하지 않는다. 일반 대표 로고만 대체 사용한다.
    return candidates.find((item) => item.season === null) ?? null;
  }

  function setLogo(mark, teamId, season = null) {
    const shortName = TEAM_NAMES[teamId];

    const previous = logos.get(mark);

    if (!shortName) {
      previous?.image?.remove();
      logos.delete(mark);
      mark.hidden = false;
      return;
    }

    // 선수 및 구단의 내부 약칭을 사용자 화면에서 제거한다.
    if (mark.textContent !== shortName) {
      mark.textContent = shortName;
    }

    const asset = chooseLogo(teamId, season);

    if (
      previous &&
      previous.teamId === teamId &&
      previous.assetId === (asset?.id ?? null)
    ) {
      return;
    }

    previous?.image?.remove();

    mark.hidden = false;

    const state = {
      teamId,
      assetId: asset?.id ?? null,
      image: null,
    };

    logos.set(mark, state);

    if (!asset) {
      mark.title = `${shortName} · 등록된 구단 로고 없음`;
      return;
    }

    const image = element("img", null, "team-logo-image");

    image.classList.add(
      mark.classList.contains("club-mark")
        ? "team-logo-large"
        : "team-logo-small",
    );

    image.alt = "";
    image.decoding = "async";
    image.hidden = true;

    image.title =
      `${asset.credit} · ` +
      (asset.season === null ? "대표 로고" : `${asset.season}시즌 로고`);

    state.image = image;

    mark.before(image);

    image.addEventListener(
      "load",
      () => {
        if (logos.get(mark) !== state || !mark.isConnected) {
          return;
        }

        image.hidden = false;
        mark.hidden = true;
      },
      { once: true },
    );

    image.addEventListener(
      "error",
      () => {
        if (logos.get(mark) !== state) {
          return;
        }

        image.remove();
        mark.hidden = false;
        mark.title = `${shortName} · 이미지 로딩 실패`;
      },
      { once: true },
    );

    image.src = asset.url;
  }

  function refreshLogos() {
    for (const mark of document.querySelectorAll(
      ".team-button .team-mark, .favorite-option .favorite-mark",
    )) {
      const teamId = Number(mark.closest("[data-team]")?.dataset.team);

      if (TEAM_NAMES[teamId]) {
        setLogo(mark, teamId);
      }
    }

    const date = $("game-date")?.textContent ?? "";

    const match = date.match(/^(\d{4})-/);

    const season = match ? Number(match[1]) : null;

    for (const side of ["away", "home"]) {
      const mark = $(`${side}-mark`);

      if (mark) {
        setLogo(mark, Number(mark.dataset.team), season);
      }
    }

    const profile = $("player-profile");
    const mark = $("profile-mark");

    if (profile && mark) {
      const teamId = Number(profile.dataset.team);

      setLogo(mark, teamId);
    }
  }

  function choosePlayerPhoto(teamId, playerId, season) {
    const candidates = mediaAssets.filter(
      (item) =>
        item.player_id === playerId &&
        item.team_id === teamId &&
        ["profile", "game"].includes(item.kind),
    );

    // 조회 연도의 실제 사진을 우선하고, 같은 팀의 다른
    // 시즌 사진을 사용하면 촬영 시즌을 반드시 표시한다.
    candidates.sort((first, second) => {
      const firstExact = Number(first.season === season);
      const secondExact = Number(second.season === season);

      if (firstExact !== secondExact) {
        return secondExact - firstExact;
      }

      if (first.kind !== second.kind) {
        return first.kind === "profile" ? -1 : 1;
      }

      return (
        (second.season ?? 0) - (first.season ?? 0) ||
        first.id.localeCompare(second.id)
      );
    });

    return candidates[0] ?? null;
  }

  function initializePlayerPhoto() {
    const profile = $("player-profile");
    const detail = $("player-detail");
    const select = $("player-select");

    if (!profile || !detail || !select) {
      return () => {};
    }

    const figure = element("figure", null, "player-portrait");

    const frame = element("div", null, "player-portrait-frame");

    const fallback = element("div", null, "player-portrait-fallback");

    fallback.setAttribute("aria-label", "선수 사진 미등록");

    fallback.setAttribute("role", "img");

    const caption = element("figcaption", "선수 사진 미등록");

    frame.append(fallback);
    figure.append(frame, caption);
    profile.prepend(figure);

    let activeKey = null;
    let generation = 0;

    function reset() {
      generation += 1;
      activeKey = null;

      frame.replaceChildren(fallback);
      fallback.hidden = false;
      caption.replaceChildren(document.createTextNode("선수 사진 미등록"));
    }

    function refresh() {
      const playerId = select.value;
      const teamId = Number(profile.dataset.team);

      const knownId = $("profile-id")?.textContent === `선수 ID: ${playerId}`;

      if (detail.hidden || !playerId || !knownId || !TEAM_NAMES[teamId]) {
        reset();
        return;
      }

      const season =
        $("record-period")?.value === "career"
          ? null
          : Number($("record-year")?.value) || null;

      const asset = choosePlayerPhoto(teamId, playerId, season);

      const key = `${teamId}:${playerId}:${asset?.id ?? "none"}`;

      if (key === activeKey) {
        return;
      }

      reset();

      activeKey = key;

      if (!asset) {
        return;
      }

      const current = generation;

      const image = element("img", null, "player-photo-image");

      image.alt =
        `${asset.name} ${asset.season}년 ` +
        (asset.kind === "profile" ? "프로필 사진" : "경기 사진");

      image.decoding = "async";
      image.hidden = true;

      frame.append(image);

      image.addEventListener(
        "load",
        () => {
          if (
            current !== generation ||
            activeKey !== key ||
            detail.hidden ||
            select.value !== playerId
          ) {
            return;
          }

          fallback.hidden = true;
          image.hidden = false;

          const label =
            asset.kind === "profile"
              ? `${asset.season}시즌 프로필`
              : `${asset.season}시즌 참고 경기 사진`;

          caption.replaceChildren(
            element("span", label),
            externalLink(`출처: ${asset.credit}`, asset.source_url),
            element("span", asset.rights, "media-rights"),
          );
        },
        { once: true },
      );

      image.addEventListener(
        "error",
        () => {
          if (current !== generation) {
            return;
          }

          image.remove();

          fallback.hidden = false;

          caption.textContent = "사진을 불러올 수 없습니다.";
        },
        { once: true },
      );

      image.src = asset.url;
    }

    const observer = new MutationObserver(refresh);

    observer.observe(detail, {
      attributes: true,
      attributeFilter: ["hidden"],
    });

    observer.observe(profile, {
      attributes: true,
      attributeFilter: ["data-team"],
    });

    const identity = $("profile-id");

    if (identity) {
      observer.observe(identity, {
        childList: true,
        characterData: true,
        subtree: true,
      });
    }

    select.addEventListener("change", refresh);

    $("record-period")?.addEventListener("change", refresh);
    $("record-year")?.addEventListener("change", refresh);

    return refresh;
  }

  function initializeRecordMetrics() {
    const grid = $("record-metrics");

    if (!grid) {
      return;
    }

    function enhance() {
      const cards = [...grid.querySelectorAll(":scope > .record-metric")];

      if (!cards.length) {
        return;
      }

      const role = $("player-role")?.value;

      const priority =
        role === "pitcher"
          ? ["ERA", "IP", "WHIP", "SO", "OPS", "BF"]
          : ["AVG", "HR", "OBP", "OPS", "H", "PA"];

      const main = [];
      const secondary = [];

      for (const card of cards) {
        const key = card.querySelector("small")?.textContent;

        const index = priority.indexOf(key);

        card.classList.toggle("record-key-metric", index >= 0);

        if (index >= 0) {
          main.push({ card, index });
        } else {
          secondary.push(card);
        }
      }

      if (grid.querySelector(".record-group-heading") || !main.length) {
        return;
      }

      main.sort((first, second) => first.index - second.index);

      grid.replaceChildren(
        element("h3", "주요 성적", "record-group-heading"),
        ...main.map((item) => item.card),
        element("h3", "상세 성적", "record-group-heading"),
        ...secondary,
      );
    }

    const observer = new MutationObserver(enhance);

    observer.observe(grid, {
      childList: true,
    });

    enhance();
  }

  function initializeFooter() {
    const footer = document.querySelector(".site-footer .shell");

    if (!footer) {
      return;
    }

    const details = element("details", null, "media-credits");

    const summary = element("summary", "이미지 및 공식 참고 자료");

    const sources = element("div", null, "media-credit-content");

    details.append(summary, sources);

    const bottom = footer.querySelector(".footer-bottom");

    footer.insertBefore(details, bottom ?? null);

    function refresh() {
      sources.replaceChildren();

      const references = element("div", null, "official-reference-links");

      references.append(
        externalLink(
          "KBO 공식 구단 소개",
          "https://www.koreabaseball.com/Kbo/League/TeamInfo.aspx",
        ),
        externalLink(
          "KBO 공식 선수 검색",
          "https://www.koreabaseball.com/Player/Search.aspx",
        ),
      );

      sources.append(references);

      if (mediaStatus === "loading") {
        sources.append(element("p", "등록된 이미지 목록을 확인하고 있습니다."));

        return;
      }

      if (mediaStatus === "error") {
        sources.append(
          element(
            "p",
            "이미지 목록을 불러오지 못했습니다. 경기 기록은 정상적으로 조회할 수 있습니다.",
          ),
        );

        return;
      }

      const availableLogos = new Set(
        mediaAssets
          .filter((item) => item.kind === "logo")
          .map((item) => item.team_id),
      );

      const photoCount = mediaAssets.filter(
        (item) => item.kind !== "logo",
      ).length;

      sources.append(
        element(
          "p",
          `등록 로고 ${availableLogos.size}/10개 구단 · ` +
            `등록 선수 이미지 ${photoCount}개`,
        ),
      );

      sources.append(
        element(
          "p",
          "이미지는 등록된 출처 및 이용 근거 범위에서 제공하며, " +
            "선수 사진은 상세 프로필에서 촬영 시즌과 출처를 표시합니다.",
        ),
      );

      const list = element("ul", null, "logo-source-list");

      for (const item of mediaAssets.filter((asset) => asset.kind === "logo")) {
        const line = element("li");

        line.append(
          externalLink(
            `${TEAM_NAMES[item.team_id]} · ` +
              `${item.season ?? "대표"} · ${item.credit}`,
            item.source_url,
          ),
          element("span", item.rights, "media-rights"),
        );

        list.append(line);
      }

      if (list.childElementCount) {
        sources.append(list);
      }
    }

    refresh();

    return refresh;
  }

  async function loadMedia() {
    try {
      const response = await fetch("/api/media", {
        cache: "no-store",
      });

      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }

      const data = await response.json();

      if (data.version !== 1 || !Array.isArray(data.assets)) {
        throw new Error("이미지 목록 응답 형식 오류");
      }

      mediaAssets = data.assets.filter(validMedia);
      mediaStatus = "ready";
    } catch {
      mediaAssets = [];
      mediaStatus = "error";
    }
  }

  function initializeMedia() {
    const refreshPhoto = initializePlayerPhoto();
    const refreshFooter = initializeFooter();

    function refreshAll() {
      refreshLogos();
      refreshPhoto();
      refreshFooter?.();
    }

    const observer = new MutationObserver(refreshLogos);

    for (const side of ["away", "home"]) {
      const mark = $(`${side}-mark`);

      if (mark) {
        observer.observe(mark, {
          attributes: true,
          attributeFilter: ["data-team"],
          childList: true,
        });
      }
    }

    const profile = $("player-profile");

    if (profile) {
      observer.observe(profile, {
        attributes: true,
        attributeFilter: ["data-team"],
      });
    }

    const profileMark = $("profile-mark");

    if (profileMark) {
      observer.observe(profileMark, {
        childList: true,
      });
    }

    const date = $("game-date");

    if (date) {
      observer.observe(date, {
        childList: true,
      });
    }

    const roster = $("player-team-grid");

    if (roster) {
      observer.observe(roster, {
        childList: true,
      });
    }

    refreshAll();

    loadMedia().then(refreshAll);
  }

  document.addEventListener("DOMContentLoaded", () => {
    initializeNavigation();
    initializeSettingsForm();
    initializeHome();
    initializeRecordMetrics();
    initializeMedia();

    for (const field of document.querySelectorAll(
      "[data-preferred-team-picker]",
    )) {
      initializePreferredTeam(field);
    }
  });
})();
