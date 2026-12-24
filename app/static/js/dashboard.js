"use strict";

const dashboard = document.getElementById("dashboard");
const notice = document.getElementById("feedback-status");
const latestRequests = new Map();
const pendingWrites = new Map();
let noticeTimer;

class RequestError extends Error {
  constructor(status) {
    super("API request failed");
    this.status = status;
  }
}

function showNotice(message, isError = false) {
  window.clearTimeout(noticeTimer);
  notice.textContent = message;
  notice.classList.toggle("is-error", isError);
  notice.hidden = false;
  noticeTimer = window.setTimeout(() => { notice.hidden = true; }, 6500);
}

function errorMessage(error, conflict = "Данные уже изменились. Обновите раздел.") {
  const messages = {
    400: "Не удалось принять запрос.",
    403: "Запрос отклонён. Откройте панель по её локальному адресу.",
    404: "Запись уже недоступна. Обновите раздел.",
    409: conflict,
    413: "Данные превышают допустимый размер.",
    422: "Проверьте введённые данные и допустимые даты.",
    429: "Слишком частые запросы. Для новостей интервал между обновлениями — 5 минут.",
    503: "Данные временно недоступны. Попробуйте ещё раз.",
  };
  return messages[error?.status] || "Не удалось выполнить действие. Попробуйте ещё раз.";
}

async function apiRequest(method, path, data) {
  const response = await fetch(path, {
    method,
    credentials: "same-origin",
    redirect: "error",
    cache: "no-store",
    headers: data === undefined ? {} : {"Content-Type": "application/json"},
    body: data === undefined ? undefined : JSON.stringify(data),
    signal: AbortSignal.timeout(16000),
  });
  if (!response.ok) throw new RequestError(response.status);
  if (response.status === 204) return null;
  return response.json();
}

function orderedWrite(key, method, path, data) {
  const previous = pendingWrites.get(key);
  const write = () => apiRequest(method, path, data);
  const request = previous ? previous.then(write, write) : write();
  pendingWrites.set(key, request);
  return request.finally(() => {
    if (pendingWrites.get(key) === request) pendingWrites.delete(key);
  });
}

function refreshPanel(id, path) {
  const target = document.getElementById(id);
  if (!target) return Promise.resolve();
  const url = path || target.dataset.refresh;
  if (!url) return Promise.resolve();
  target.dataset.refresh = url;
  return htmx.ajax("GET", url, {source: target, target, swap: "outerHTML"}).catch(error => {
    // HTMX rejects without a value when it aborts or emits a transport error.
    // Its event handlers report real failures; a replaced read needs no notice.
    if (error !== undefined) throw error;
  });
}

function selectDate(day) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) return;
  dashboard.dataset.day = day;
  const location = new URL(window.location.href);
  location.searchParams.set("date", day);
  history.replaceState(null, "", location);
  return Promise.allSettled([
    refreshPanel("calendar-panel", "/ui/calendar?date=" + day),
    refreshPanel("tarot-panel", "/ui/tarot?date=" + day),
  ]);
}

function profileData(values) {
  const interests = values.get("interests").split(/\r?\n/).map(value => value.trim()).filter(Boolean);
  if (interests.length > 20 || interests.some(value => Array.from(value).length > 64)) {
    throw new Error("Введите до 20 интересов длиной не больше 64 символов.");
  }
  return {birth_date: values.get("birth_date"), interests};
}

async function submitForm(form) {
  if (form.dataset.busy) return;
  const feedback = form.querySelector("[data-form-error]");
  const button = form.querySelector("button[type=submit]");
  const values = new FormData(form);
  form.dataset.busy = "true";
  form.setAttribute("aria-busy", "true");
  feedback.hidden = true;
  button.disabled = true;
  try {
    const profile = form.dataset.form === "profile";
    let data;
    if (profile) {
      try {
        data = profileData(values);
      } catch (error) {
        feedback.textContent = error.message;
        feedback.hidden = false;
        return;
      }
      await orderedWrite("profile", form.dataset.method, "/profile", data);
    } else {
      const id = form.dataset.id;
      await orderedWrite(id ? "habit:" + id : "new-habit", id ? "PUT" : "POST", id ? "/habits/" + id : "/habits", {
        name: values.get("name").trim(),
        description: values.get("description").trim() || null,
      });
    }
    form.closest("dialog").close();
    showNotice(profile ? "Профиль сохранён." : "Привычка сохранена.");
    const panels = profile ? ["profile-panel", "horoscope-panel", "news-panel"] : ["calendar-panel"];
    await Promise.allSettled(panels.map(id => refreshPanel(id)));
  } catch (error) {
    feedback.textContent = errorMessage(error);
    feedback.hidden = false;
  } finally {
    delete form.dataset.busy;
    form.removeAttribute("aria-busy");
    button.disabled = false;
  }
}

async function runAction(button) {
  const {action, id, day, completed, vote} = button.dataset;
  if (action === "delete-habit" && !window.confirm("Удалить привычку вместе с её отметками?")) return;
  if (action === "reset-adaptation" && !window.confirm("Сбросить оценки и настройки рекомендаций?")) return;
  button.disabled = true;
  button.setAttribute("aria-busy", "true");
  try {
    if (action === "completion") {
      await orderedWrite("habit:" + id, completed === "true" ? "DELETE" : "PUT",
        "/habits/" + id + "/completions/" + day);
      await refreshPanel("calendar-panel");
    } else if (action === "delete-habit") {
      await orderedWrite("habit:" + id, "DELETE", "/habits/" + id);
      showNotice("Привычка удалена.");
      await refreshPanel("calendar-panel");
    } else if (action === "refresh-news") {
      const result = await apiRequest("POST", "/news/refresh", {});
      showNotice(Object.values(result.sources).includes("ok") ? "Лента обновлена." : "Источники не прислали публикаций.");
      await refreshPanel("news-panel");
    } else if (action === "vote") {
      await orderedWrite("adaptation", "PUT", "/news/" + id + "/feedback", {feedback: vote});
      showNotice("Оценка сохранена.");
      await refreshPanel("news-panel");
    } else if (action === "reset-adaptation") {
      await orderedWrite("adaptation", "DELETE", "/news/adaptation");
      showNotice("Оценки и адаптация сброшены.");
      await refreshPanel("news-panel");
    } else if (action === "tarot") {
      await apiRequest("PUT", "/entertainment/tarot/" + day);
      if (dashboard.dataset.day === day) await refreshPanel("tarot-panel");
    } else if (action === "dice") {
      const result = await apiRequest("POST", "/entertainment/dice");
      if (Number.isInteger(result.value) && result.value >= 1 && result.value <= 6) {
        document.getElementById("die").dataset.value = String(result.value);
        document.getElementById("dice-result").textContent = "Выпало " + result.value;
      }
    }
  } catch (error) {
    showNotice(errorMessage(error, action === "vote"
      ? "Оценка уже задана или достигнут лимит. Сброс адаптации удалит все оценки."
      : undefined), true);
  } finally {
    button.removeAttribute("aria-busy");
    button.disabled = false;
  }
}

document.addEventListener("submit", event => {
  const form = event.target.closest("form[data-form]");
  if (form) {
    event.preventDefault();
    void submitForm(form);
  }
});

document.addEventListener("click", event => {
  const button = event.target.closest("button");
  if (!button) return;
  if (button.hasAttribute("data-open-dialog")) {
    document.getElementById(button.dataset.openDialog).showModal();
  } else if (button.hasAttribute("data-close-dialog")) {
    button.closest("dialog").close();
  } else if (button.dataset.selectDate) {
    void selectDate(button.dataset.selectDate);
  } else if (button.hasAttribute("data-retry")) {
    const panel = button.closest("[data-refresh]");
    if (panel) void refreshPanel(panel.id).catch(() => showNotice("Не удалось загрузить раздел.", true));
  } else if (button.dataset.action) {
    void runAction(button);
  }
});

function isCurrentRequest(event) {
  const {target, xhr} = event.detail;
  return !target.id || latestRequests.get(target.id) === xhr;
}

document.addEventListener("htmx:beforeRequest", event => {
  const {target, xhr, requestConfig} = event.detail;
  if (target.id) latestRequests.set(target.id, xhr);
  // Remember the requested tab/page as soon as navigation starts.
  if (target.hasAttribute("data-refresh")) target.dataset.refresh = requestConfig.path;
  target.setAttribute("aria-busy", "true");
});

document.addEventListener("htmx:beforeOnLoad", event => {
  if (!isCurrentRequest(event)) event.preventDefault();
});

document.addEventListener("htmx:beforeSwap", event => {
  if (!isCurrentRequest(event)) {
    event.preventDefault();
    return;
  }
  const {target, xhr} = event.detail;
  if (xhr.getResponseHeader("X-Aura-Fragment") !== "1") return;
  if (target.id === "calendar-panel" || target.id === "tarot-panel") {
    const date = new URL(xhr.responseURL).searchParams.get("date");
    if (date && date !== dashboard.dataset.day) {
      event.detail.shouldSwap = false;
      return;
    }
  }
  if (xhr.status === 422 || xhr.status === 503) {
    event.detail.shouldSwap = true;
    event.detail.isError = false;
    event.detail.swapOverride = "innerHTML";
  }
});

document.addEventListener("htmx:afterRequest", event => {
  if (isCurrentRequest(event)) event.detail.target.removeAttribute("aria-busy");
});
document.addEventListener("htmx:sendError", event => {
  if (isCurrentRequest(event)) showNotice("Связь с панелью прервалась.", true);
});
document.addEventListener("htmx:responseError", event => {
  if (isCurrentRequest(event)) showNotice(errorMessage(new RequestError(event.detail.xhr.status)), true);
});
