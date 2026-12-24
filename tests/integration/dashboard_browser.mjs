// Browser test and full-page captures using the installed Chromium DevTools protocol.
import assert from "node:assert/strict";
import {spawn} from "node:child_process";
import {access, mkdir, mkdtemp, readFile, rm, writeFile} from "node:fs/promises";
import {basename, dirname, join, resolve} from "node:path";
import {setTimeout as sleep} from "node:timers/promises";

const origin = new URL(process.argv[2]);
assert.equal(origin.hostname, "127.0.0.1");
assert.equal(origin.protocol, "http:");
const outputDir = resolve(process.argv[3]);
await mkdir(outputDir, {recursive: true});

async function executable() {
  const candidates = [
    process.env.DASHBOARD_BROWSER_PATH,
    "C:/Program Files/Google/Chrome/Application/chrome.exe",
    "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    "/usr/bin/chromium",
    "/usr/bin/google-chrome",
  ];
  for (const candidate of candidates.filter(Boolean)) {
    try {
      await access(candidate);
      return candidate;
    } catch (error) {
      if (error.code !== "ENOENT") throw error;
    }
  }
  throw new Error("A local Chromium browser is required.");
}

const binary = await executable();
const browserProfile = await mkdtemp(join(outputDir, ".browser-"));
const browser = spawn(binary, [
  "--headless=new", "--remote-debugging-port=0", "--user-data-dir=" + browserProfile,
  "--disable-background-networking", "--disable-sync", "--no-first-run",
  "--no-default-browser-check", "about:blank",
], {windowsHide: true, stdio: "ignore"});
const closed = new Promise(resolveExit => browser.once("exit", resolveExit));
browser.on("error", error => { console.error(error.message); });

async function until(action, label, wait = 10000) {
  const end = Date.now() + wait;
  while (Date.now() < end) {
    const result = await action();
    if (result) return result;
    await sleep(90);
  }
  throw new Error("Timed out: " + label);
}

let ws;
let cdp;
const responses = [];
try {
  const browserPort = await until(async () => {
    try {
      return (await readFile(join(browserProfile, "DevToolsActivePort"), "utf8")).split("\n")[0];
    } catch (error) {
      if (error.code === "ENOENT") return null;
      throw error;
    }
  }, "Chromium debug port");
  const tabs = await (await fetch("http://127.0.0.1:" + browserPort + "/json/list")).json();
  ws = new WebSocket(tabs.find(tab => tab.type === "page").webSocketDebuggerUrl);
  await new Promise((accept, reject) => {
    ws.addEventListener("open", accept, {once: true});
    ws.addEventListener("error", reject, {once: true});
  });

  let sequence = 0;
  const pending = new Map();
  const securityErrors = [];
  const foreignRequests = [];
  const heldResponses = [];
  const writes = [];
  let fixtureRefreshes = 0;

  async function release(requestId) {
    try {
      await cdp("Fetch.continueResponse", {requestId});
    } catch (error) {
      // An XHR aborted by HTMX no longer has a live interception.
      if (!/Invalid InterceptionId|Invalid requestId|not paused/i.test(error.message)) throw error;
    }
  }

  function holdResponse(matches) {
    const held = {matches, requestId: null};
    heldResponses.push(held);
    return held;
  }

  async function intercept(event) {
    const url = new URL(event.request.url);
    if (url.pathname === "/news/refresh") {
      assert.equal(event.request.method, "POST");
      fixtureRefreshes++;
      await cdp("Fetch.fulfillRequest", {
        requestId: event.requestId,
        responseCode: 200,
        responseHeaders: [{name: "Content-Type", value: "application/json"}],
        body: Buffer.from(JSON.stringify({
          sources: {nasa: "ok", esa: "ok", cern: "unavailable"}, last_success_at: null,
        })).toString("base64"),
      });
      return;
    }
    const held = heldResponses.find(item => !item.requestId && item.matches(url, event.request.method));
    if (held) held.requestId = event.requestId;
    else await release(event.requestId);
  }

  ws.addEventListener("message", event => {
    const message = JSON.parse(event.data);
    if (message.id) {
      const request = pending.get(message.id);
      pending.delete(message.id);
      if (message.error) request.reject(new Error(message.error.message));
      else request.accept(message.result);
    } else if (message.method === "Page.javascriptDialogOpening") {
      void cdp("Page.handleJavaScriptDialog", {accept: true});
    } else if (message.method === "Runtime.exceptionThrown") {
      securityErrors.push(message.params.exceptionDetails.exception?.description || "JavaScript error");
    } else if (message.method === "Log.entryAdded" && message.params.entry.source === "security") {
      securityErrors.push(message.params.entry.text);
    } else if (message.method === "Network.requestWillBeSent") {
      const url = new URL(message.params.request.url);
      if (url.protocol.startsWith("http") && url.origin !== origin.origin) foreignRequests.push(url.origin);
      if (message.params.request.method !== "GET") writes.push(url.pathname);
    } else if (message.method === "Network.responseReceived") {
      const url = new URL(message.params.response.url);
      if (url.origin === origin.origin) {
        responses.push([url.pathname + url.search, message.params.response.status]);
      }
    } else if (message.method === "Fetch.requestPaused") {
      void intercept(message.params).catch(error => securityErrors.push(error.message));
    }
  });
  cdp = (method, params = {}) => new Promise((accept, reject) => {
    pending.set(++sequence, {accept, reject});
    ws.send(JSON.stringify({id: sequence, method, params}));
  });

  await Promise.all(["Page", "Runtime", "Network", "Log"].map(domain => cdp(domain + ".enable")));
  await cdp("Fetch.enable", {patterns: [
    {urlPattern: origin.origin + "/news/refresh", requestStage: "Request"},
    ...["/ui/calendar?*", "/ui/news?*", "/news/*/feedback"].map(path => ({
      urlPattern: origin.origin + path, requestStage: "Response",
    })),
  ]});
  await cdp("Emulation.setDeviceMetricsOverride", {width: 1440, height: 900, deviceScaleFactor: 1, mobile: false});

  async function evaluate(expression) {
    const result = await cdp("Runtime.evaluate", {expression, returnByValue: true, userGesture: true});
    if (result.exceptionDetails) {
      throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
    }
    return result.result.value;
  }

  async function found(selector) {
    await until(() => evaluate("Boolean(document.querySelector(" + JSON.stringify(selector) + "))"), selector);
  }

  async function click(selector) {
    await found(selector);
    await until(() => evaluate(
      "!document.querySelector(" + JSON.stringify(selector) + ")?.closest('.htmx-settling')"
    ), "control settled: " + selector);
    await evaluate("document.querySelector(" + JSON.stringify(selector) + ").click(); true");
    await sleep(290);
  }

  async function text(selector, expected) {
    return until(() => evaluate(
      "document.querySelector(" + JSON.stringify(selector) + ")?.textContent.includes("
      + JSON.stringify(expected) + ")"
    ), expected);
  }

  async function form(selector, values) {
    await found(selector);
    await evaluate(
      "(function () { const form = document.querySelector(" + JSON.stringify(selector)
      + "); for (const [name, value] of Object.entries(" + JSON.stringify(values)
      + ")) form.elements[name].value = value; form.requestSubmit(); })()"
    );
    await until(() => evaluate("!document.querySelector('dialog[open]')"), "form saved");
    await sleep(165);
  }

  async function loadDashboard(path = "/") {
    const previous = await evaluate("performance.timeOrigin");
    await cdp("Page.navigate", {url: new URL(path, origin).href});
    await until(() => evaluate("performance.timeOrigin !== " + previous), "dashboard navigated");
    await found("#dashboard");
    await found("#profile-panel .profile-details");
    await found("#calendar-panel .calendar-grid");
    await found("#news-panel .news-header");
    await sleep(300);
  }

  await loadDashboard();
  assert.equal(await evaluate("document.getElementById('die').hasAttribute('data-value')"), false);
  assert(await evaluate("Array.from(document.querySelectorAll('#die span')).every(pip => getComputedStyle(pip).visibility === 'hidden')"));
  await cdp("Input.dispatchKeyEvent", {type: "keyDown", key: "Tab", code: "Tab", windowsVirtualKeyCode: 9});
  await cdp("Input.dispatchKeyEvent", {type: "keyUp", key: "Tab", code: "Tab", windowsVirtualKeyCode: 9});
  assert.equal(await evaluate("document.activeElement.className"), "skip-link");
  const today = await evaluate("document.getElementById('dashboard').dataset.day");

  await click('[data-open-dialog="profile-dialog"]');
  await form('#profile-dialog form', {birth_date: "2000-09-12", interests: "Космос\nТехнологии"});
  await text("#profile-panel", "Дева");
  await click('[data-open-dialog="profile-dialog"]');
  await form('#profile-dialog form', {birth_date: "2000-09-12", interests: "Космос\nТехнологии\nНаука"});
  await text("#horoscope-panel", "Дева");
  await text("#profile-panel", "Наука");

  const habits = ["Утренняя прогулка", "Прочитать 10 страниц", "Час практики", "Медитация", "Стакан воды", "Удалить после проверки"];
  for (const habit of habits) {
    await click('[data-open-dialog="habit-new"]');
    await form('#habit-new form', {name: habit});
    await text(".habit-list", habit);
  }
  await click('.habit-list li:first-child [data-open-dialog]');
  const firstEditor = await evaluate("document.querySelector('.habit-list li:first-child dialog').id");
  await form("#" + firstEditor + " form", {name: "Утренняя зарядка", description: "15 минут"});
  await text(".habit-list", "Утренняя зарядка");
  await click('.habit-list li:last-child [data-action="delete-habit"]');
  await until(() => evaluate("document.querySelectorAll('.habit-list li').length === 5"), "habit removed");
  const staleProgress = holdResponse(url => url.pathname === "/ui/calendar");
  await click('.habit-list li:nth-child(1) [data-action="completion"]');
  await until(() => staleProgress.requestId, "first write's calendar response held");
  await click('.habit-list li:nth-child(2) [data-action="completion"]');
  await text(".progress-count", "Выполнено 2 из 5");
  await release(staleProgress.requestId);
  await sleep(165);
  assert(await evaluate("document.querySelector('.progress-count').textContent.includes('2 из 5')"));
  await click('.habit-list li:nth-child(3) [data-action="completion"]');
  await text(".progress-count", "Выполнено 3 из 5");
  await click('.habit-list li:first-child [data-action="completion"]');
  await text(".progress-count", "Выполнено 2 из 5");
  await click('.habit-list li:first-child [data-action="completion"]');
  await text(".progress-count", "Выполнено 3 из 5");

  await click('[data-open-dialog="history-dialog"]');
  await click('#history-dialog button[type="submit"]');
  await text("#habit-history", today);
  await click('#history-dialog [data-close-dialog]');

  const otherDay = await evaluate(
    "Array.from(document.querySelectorAll('.calendar-grid [data-select-date]')).find(button => button.dataset.selectDate !== "
    + JSON.stringify(today) + ").dataset.selectDate"
  );
  const staleDay = holdResponse(url => url.pathname === "/ui/calendar" && url.searchParams.get("date") === otherDay);
  await click('.calendar-grid [data-select-date="' + otherDay + '"]');
  await until(() => staleDay.requestId, "older date response held");
  await click('.calendar-grid [data-select-date="' + today + '"]');
  await until(() => evaluate("!document.getElementById('calendar-panel').hasAttribute('aria-busy')"), "latest date loaded");
  await release(staleDay.requestId);
  await sleep(165);
  assert(await evaluate("document.querySelector('.day[aria-pressed=true]').dataset.selectDate === " + JSON.stringify(today)));
  await click('.calendar-grid [data-select-date="' + otherDay + '"]');
  await found('.calendar-grid [data-select-date="' + otherDay + '"][aria-pressed="true"]');
  await loadDashboard("/?date=" + otherDay);
  await text(".progress-count", "Выполнено 0 из 5");
  await click(".today-button");
  await text(".progress-count", "Выполнено 3 из 5");

  await click('[data-action="refresh-news"]');
  await text("#feedback-status", "Лента обновлена.");
  await text(".news-item", "Тестовая публикация");
  assert.equal(fixtureRefreshes, 1);
  const staleTab = holdResponse(url => url.pathname === "/ui/news" && url.searchParams.get("view") === "all");
  await click('[hx-get="/ui/news?view=all"]');
  await until(() => staleTab.requestId, "older tab response held");
  await click('[hx-get="/ui/news?view=recommended"]');
  await until(() => evaluate("!document.getElementById('news-panel').hasAttribute('aria-busy')"), "latest tab loaded");
  await release(staleTab.requestId);
  await sleep(165);
  assert(await evaluate("document.querySelector('[hx-get=\"/ui/news?view=recommended\"]').getAttribute('aria-pressed') === 'true'"));
  await found('[hx-get="/ui/news?view=recommended"][aria-pressed="true"]');

  const voteDuringNavigation = holdResponse((url, method) => method === "PUT" && url.pathname.endsWith("/feedback"));
  await click('.news-item:first-child [data-vote="interesting"]');
  await until(() => voteDuringNavigation.requestId, "vote response held during navigation");
  const pendingTab = holdResponse(url => url.pathname === "/ui/news" && url.searchParams.get("view") === "all");
  await click('[hx-get="/ui/news?view=all"]');
  await until(() => pendingTab.requestId, "new tab requested before vote completed");
  await release(voteDuringNavigation.requestId);
  await found('[hx-get="/ui/news?view=all"][aria-pressed="true"]');
  await release(pendingTab.requestId);
  await found('[data-vote="interesting"][aria-pressed="true"]');
  await loadDashboard();
  await click('[hx-get="/ui/news?view=all"]');
  await found('[hx-get="/ui/news?view=all"][aria-pressed="true"]');
  await found('[data-vote="interesting"][aria-pressed="true"]');
  const pendingVote = holdResponse((url, method) => method === "PUT" && url.pathname.endsWith("/feedback"));
  await click('.news-item [data-vote="not_interesting"]:not([disabled])');
  await until(() => pendingVote.requestId, "vote response held before reset");
  await click('[data-action="reset-adaptation"]');
  assert(!writes.includes("/news/adaptation"), "reset overtook the pending vote");
  await release(pendingVote.requestId);
  await until(() => evaluate(
    "document.querySelectorAll('[data-vote][aria-pressed=true]').length === 0"
  ), "votes reset");
  assert(writes.includes("/news/adaptation"));
  await click('.news-item:first-child [data-vote="not_interesting"]');
  await found('[data-vote="not_interesting"][aria-pressed="true"]');

  await click('[data-action="tarot"]');
  await found(".tarot-name");
  const card = await evaluate("document.querySelector('.tarot-name').textContent");
  await click('[data-action="dice"]');
  await text("#dice-result", "Выпало");
  await loadDashboard();
  await text(".tarot-name", card);
  await text(".progress-count", "Выполнено 3 из 5");
  await click('[hx-get="/ui/news?view=all"]');
  await found('[hx-get="/ui/news?view=all"][aria-pressed="true"]');
  await found('[data-vote="not_interesting"][aria-pressed="true"]');
  await click('[hx-get="/ui/news?view=recommended"]');
  await found('[hx-get="/ui/news?view=recommended"][aria-pressed="true"]');
  assert.equal(await evaluate("document.getElementById('die').hasAttribute('data-value')"), false);
  await click('[data-action="dice"]');
  await text("#dice-result", "Выпало");

  for (const [width, height, columns] of [[1440, 900, 3], [1024, 820, 2], [390, 844, 1]]) {
    await cdp("Emulation.setDeviceMetricsOverride", {
      width, height, deviceScaleFactor: 1, mobile: width === 390,
    });
    await until(() => evaluate("innerWidth === " + width), "requested viewport width");
    const layout = await evaluate(
      "({fits: document.documentElement.scrollWidth <= document.documentElement.clientWidth, columns: getComputedStyle(document.querySelector('main')).gridTemplateColumns.split(' ').length})"
    );
    assert.deepEqual(layout, {fits: true, columns});
    if (width === 390) {
      const hitAreas = await evaluate(
        "Array.from(document.querySelectorAll('.habit-list li:first-child > button')).map(button => [button.offsetWidth, button.offsetHeight])"
      );
      assert.equal(hitAreas.length, 3);
      assert(hitAreas.every(([w, h]) => w >= 44 && h >= 44));
    }
    if (width === 1440) {
      const proportions = await evaluate(
        "getComputedStyle(document.querySelector('main')).gridTemplateColumns.split(' ').map(parseFloat)"
      );
      assert(proportions[1] > proportions[0] * 1.9 && proportions[1] < proportions[0] * 2.2);
    }
    const metrics = await cdp("Page.getLayoutMetrics");
    const screenshot = await cdp("Page.captureScreenshot", {
      format: "png", fromSurface: true, captureBeyondViewport: true,
      clip: {x: 0, y: 0, width, height: Math.ceil(metrics.cssContentSize.height), scale: 1},
    });
    await writeFile(join(outputDir, "aura-" + width + ".png"), Buffer.from(screenshot.data, "base64"));
  }
  assert.deepEqual(foreignRequests, []);
  assert.deepEqual(securityErrors, []);
  assert(!responses.some(([, status]) => status === 429), "The dashboard reached the Nginx rate limit");
  console.log("Dashboard scenarios passed; captured 1440, 1024 and 390 px.");
} catch (error) {
  console.error("Recent dashboard responses:", JSON.stringify(responses.slice(-12)));
  throw error;
} finally {
  if (ws?.readyState === WebSocket.OPEN) {
    await Promise.race([cdp("Browser.close").catch(() => {}), sleep(500)]);
    ws.close();
  }
  await Promise.race([closed, sleep(2000)]);
  if (browser.exitCode === null && browser.signalCode === null) {
    browser.kill();
    await Promise.race([closed, sleep(2000)]);
  }
  if (dirname(browserProfile) === outputDir && basename(browserProfile).startsWith(".browser-")) {
    await rm(browserProfile, {recursive: true, force: true, maxRetries: 6, retryDelay: 150});
  }
}
