"use strict";

(() => {
  const COOKIE_NAME = "kbo_preferences_v1";
  const COOKIE_MAX_AGE = 365 * 24 * 60 * 60;

  const DEFAULTS = Object.freeze({
    theme: "system",
    favoriteTeam: "none",
    commentary: "off",
  });

  const THEMES = new Set(["light", "dark", "system"]);

  const TEAMS = new Set([
    "none",
    "2001",
    "2002",
    "2003",
    "2004",
    "2005",
    "2006",
    "2007",
    "2008",
    "2009",
    "2010",
  ]);

  const COMMENTARY = new Set([
    "off",
    "broadcast",
    "expert",
    "data",
    "beginner",
  ]);

  const systemTheme = window.matchMedia("(prefers-color-scheme: dark)");

  function normalize(raw) {
    const value =
      raw && typeof raw === "object" && !Array.isArray(raw) ? raw : {};

    return {
      theme: THEMES.has(value.theme) ? value.theme : DEFAULTS.theme,
      favoriteTeam: TEAMS.has(value.favoriteTeam)
        ? value.favoriteTeam
        : DEFAULTS.favoriteTeam,
      commentary: COMMENTARY.has(value.commentary)
        ? value.commentary
        : DEFAULTS.commentary,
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
    });
  }

  function showStatus(message, error = false) {
    const status = document.getElementById("preferences-status");

    if (!status) {
      return;
    }

    status.textContent = message;
    status.classList.toggle("error", error);
    status.classList.toggle("saved", !error);
  }

  function commitPreferences(form, preferences, message) {
    if (!savePreferences(preferences)) {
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
    const form = document.getElementById("preferences-form");

    if (!form) {
      return;
    }

    fillForm(form, getPreferences());
    form.hidden = false;

    form.addEventListener("submit", (event) => {
      event.preventDefault();

      commitPreferences(form, formPreferences(form), "설정을 저장했습니다.");
    });

    form.addEventListener("change", () => {
      showStatus("변경한 설정을 적용하려면 저장 버튼을 누르세요.");
    });

    document
      .getElementById("reset-preferences")
      .addEventListener("click", () => {
        commitPreferences(
          form,
          normalize(null),
          "모든 설정을 기본값으로 초기화했습니다.",
        );
      });
  }

  // 기존 홈·설정 HTML을 유지하면서 공통 메뉴의
  // 신규 서비스 링크를 한 곳에서 추가한다.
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
        const link = document.createElement("a");

        link.href = "/players";
        link.textContent = "선수 기록";

        const settings = menu.querySelector('a[href="/settings"]');

        menu.insertBefore(link, settings ?? null);
      }

      if (!menu.querySelector('a[href="/settings"]')) {
        const link = document.createElement("a");

        link.href = "/settings";
        link.textContent = "설정";
        menu.append(link);
      }

      for (const link of menu.querySelectorAll("a")) {
        if (link.getAttribute("href") === location.pathname) {
          link.setAttribute("aria-current", "page");
        }
      }
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    initializeNavigation();
    initializeSettingsForm();

    for (const field of document.querySelectorAll(
      "[data-preferred-team-picker]",
    )) {
      initializePreferredTeam(field);
    }
  });
})();
