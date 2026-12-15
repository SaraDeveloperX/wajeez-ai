// Opt-in browser regression: node --test tests/landing-navbar.browser.mjs
// Requires an already running local frontend and an installed browser. It never
// contacts Supabase, OAuth, or a backend; sessions and external responses are fixtures.
// Cross-page flows require the local frontend to have API/proxy mode configured
// (for example NEXT_PUBLIC_USE_API_PROXY=true); every API request is intercepted.
import assert from "node:assert/strict";
import { mkdtemp, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { chromium } from "playwright-core";

const baseUrl = new URL(process.env.LANDING_TEST_URL || "http://127.0.0.1:3000");
assert.ok(["127.0.0.1", "localhost", "[::1]"].includes(baseUrl.hostname), "LANDING_TEST_URL must identify a local frontend");
const widths = [1440, 768, 390, 320];
const user = {
  id: "00000000-0000-4000-8000-000000000001", aud: "authenticated", role: "authenticated",
  email: "visual-test@example.invalid", email_confirmed_at: "2026-01-01T00:00:00Z",
  created_at: "2026-01-01T00:00:00Z", app_metadata: { provider: "github", providers: ["github"] },
  user_metadata: { full_name: "Repository Reader With A Deliberately Long Account Name", user_name: "visual-test" },
};
const expires = Math.floor(Date.now() / 1000) + 3600;
const encode = (value) => Buffer.from(JSON.stringify(value)).toString("base64url");
const session = {
  access_token: `${encode({ alg: "HS256", typ: "JWT" })}.${encode({ sub: user.id, aud: "authenticated", role: "authenticated", exp: expires })}.visual-fixture`,
  token_type: "bearer", expires_in: 3600, expires_at: expires, refresh_token: "local-visual-fixture", user,
};
const closeTo = (actual, expected, message, tolerance = 0.5) => assert.ok(Math.abs(actual - expected) <= tolerance, `${message}: ${actual} versus ${expected}`);
const sameBox = (a, b, message) => {
  assert.ok(a && b, `${message}: missing element`);
  for (const key of ["x", "y", "width", "height"]) closeTo(a[key], b[key], `${message}.${key}`);
};

async function settleMotion(page) {
  await page.evaluate(() => document.fonts.ready);
  await page.waitForFunction(() => {
    const headline = document.querySelector("h1");
    const lines = [...document.querySelectorAll("[data-gsap-hero-line]")].filter((element) => element.getBoundingClientRect().height > 0);
    return headline && Number(getComputedStyle(headline).opacity) > 0.99 && lines.every((element) => Number(getComputedStyle(element).opacity) > 0.99);
  });
  await page.waitForTimeout(2200);
}

async function measure(page) {
  return page.evaluate(() => {
    const box = (selector) => {
      const element = document.querySelector(selector);
      if (!element) return null;
      const { x, y, width, height } = element.getBoundingClientRect();
      return { x, y, width, height };
    };
    return {
      navbar: box(".wajeez-navbar"), inner: box(".wajeez-navbar-inner"),
      logo: box(".wajeez-navbar img"), slot: box(".wajeez-auth-slot"),
      headline: box("h1"), input: box('[data-gsap-hero="input"]'),
      controls: [...document.querySelectorAll(".wajeez-navbar-control")].filter((element) => element.getBoundingClientRect().width > 0).map((element) => element.getBoundingClientRect().height),
      width: innerWidth, documentWidth: document.documentElement.scrollWidth,
      frames: window.__landingAuthFrames, shifts: window.__landingNavShifts,
    };
  });
}

test("landing navbar visual and keyboard parity in guest and authenticated states", { timeout: 240000 }, async (t) => {
  const artifacts = await mkdtemp(path.join(os.tmpdir(), "wajeez-landing-navbar-"));
  t.diagnostic(`Screenshots and measured results: ${artifacts}`);
  const browser = await chromium.launch({ channel: process.env.LANDING_BROWSER_CHANNEL || "msedge", headless: true });
  const results = [];
  const guestMeasurements = new Map();
  try {
    for (const state of ["guest", "authenticated"]) for (const width of widths) {
      await t.test(`${state} at ${width}px`, { timeout: 50000 }, async () => {
        const context = await browser.newContext({ viewport: { width, height: 1000 }, deviceScaleFactor: 1, reducedMotion: "no-preference" });
        const page = await context.newPage();
        const errors = [];
        const external = [];
        let probeRedirect = false;
        page.on("pageerror", (error) => errors.push(error.message));
        page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
        await context.route("**/*", async (route) => {
          const url = new URL(route.request().url());
          if (url.origin === baseUrl.origin && !url.pathname.startsWith("/api/")) return route.continue();
          external.push({ host: url.hostname, path: url.pathname, method: route.request().method() });
          let body = [];
          if (url.pathname.endsWith("/user")) body = user;
          if (url.pathname.endsWith("/settings")) {
            if (probeRedirect) await new Promise((resolve) => setTimeout(resolve, 1000));
            body = { external: { github: !probeRedirect } };
          }
          if (url.pathname.endsWith("/logout")) body = {};
          return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
        });
        await page.addInitScript(({ state, session }) => {
          window.__landingAuthFrames = [];
          window.__landingNavShifts = [];
          if (state === "authenticated") {
            const nativeGet = Storage.prototype.getItem;
            const nativeSet = Storage.prototype.setItem;
            let seeded = false;
            Storage.prototype.getItem = function (key) {
              if (!seeded && this === localStorage && /^sb-.*-auth-token$/.test(key)) {
                seeded = true;
                nativeSet.call(this, key, JSON.stringify(session));
              }
              return nativeGet.call(this, key);
            };
          }
          try {
            new PerformanceObserver((list) => {
              for (const entry of list.getEntries()) {
                if (entry.hadRecentInput) continue;
                const sources = entry.sources?.filter(({ node }) => node instanceof Element && node.closest(".wajeez-navbar"));
                if (sources?.length) window.__landingNavShifts.push({ value: entry.value, sources: sources.map(({ node }) => node.className) });
              }
            }).observe({ type: "layout-shift", buffered: true });
          } catch { /* Geometry sampling still verifies stability if LayoutShift is unavailable. */ }
          const started = performance.now();
          const box = (element) => {
            if (!element) return null;
            const { x, y, width, height } = element.getBoundingClientRect();
            return { x, y, width, height };
          };
          function sample() {
            const navbar = document.querySelector(".wajeez-navbar");
            if (navbar) window.__landingAuthFrames.push({
              navbar: box(navbar), logo: box(navbar.querySelector("img")), slot: box(navbar.querySelector(".wajeez-auth-slot")),
              hero: box(document.querySelector("#landing-hero")),
              guest: Boolean(navbar.querySelector(".wajeez-sign-in")), account: Boolean(navbar.querySelector(".wajeez-account-trigger")),
            });
            if (performance.now() - started < 5000) requestAnimationFrame(sample);
          }
          requestAnimationFrame(sample);
        }, { state, session });
        try {
          await page.goto(baseUrl.href, { waitUntil: "networkidle", timeout: 25000 });
          await page.waitForSelector(state === "guest" ? ".wajeez-sign-in" : ".wajeez-account-trigger");
          assert.match(await page.title(), /Wajeez/);
          assert.equal(await page.locator("h1").getAttribute("aria-label"), "Understand a GitHub repository and ask about the code");
          await settleMotion(page);
          const metrics = await measure(page);
          assert.ok(metrics.documentWidth <= width, "document must not overflow the viewport");
          closeTo(metrics.logo.width, 1449 / 601 * 36, "logo width");
          closeTo(metrics.logo.height, 36, "logo height");
          assert.ok(metrics.controls.length >= 2);
          for (const height of metrics.controls) closeTo(height, 44, "navbar control height");
          assert.ok(metrics.frames.length > 1, "initial auth resolution must be sampled");
          const completeFrames = metrics.frames.filter((frame) => frame.logo && frame.slot && frame.hero);
          assert.ok(completeFrames.length > 1);
          for (const frame of completeFrames) {
            sameBox(frame.navbar, completeFrames[0].navbar, "navbar during auth resolution");
            sameBox(frame.logo, completeFrames[0].logo, "logo during auth resolution");
            sameBox(frame.slot, completeFrames[0].slot, "auth slot during auth resolution");
            closeTo(frame.hero.x, completeFrames[0].hero.x, "hero x during auth resolution");
            closeTo(frame.hero.y, completeFrames[0].hero.y, "hero y during auth resolution");
          }
          assert.deepEqual(metrics.shifts, [], "navbar must not contribute layout shifts");
          if (state === "authenticated") {
            assert.ok(metrics.frames.some((frame) => frame.account));
            assert.ok(metrics.frames.every((frame) => !frame.guest), "authenticated visitors must never flash Sign in");
            const guest = guestMeasurements.get(width);
            for (const key of ["navbar", "inner", "logo", "slot", "headline", "input"]) sameBox(metrics[key], guest[key], `shared guest/account ${key}`);
          } else guestMeasurements.set(width, metrics);
          await page.screenshot({ path: path.join(artifacts, `${state}-${width}.png`) });
          for (let y = 500; y < await page.evaluate(() => document.documentElement.scrollHeight); y += 600) {
            await page.evaluate((top) => scrollTo({ top, behavior: "instant" }), y);
            await page.waitForTimeout(300);
          }
          await page.evaluate(() => scrollTo({ top: 0, behavior: "instant" }));
          await page.waitForTimeout(700);
          await page.screenshot({ path: path.join(artifacts, `${state}-${width}-full.png`), fullPage: true });
          const trigger = page.locator(state === "guest" ? ".wajeez-sign-in" : ".wajeez-account-trigger");
          const beforeHover = await trigger.boundingBox();
          await trigger.hover();
          await page.waitForTimeout(200);
          sameBox(await trigger.boundingBox(), beforeHover, "hover must not move the control");
          await trigger.focus();
          await page.keyboard.press("Enter");
          const panel = page.locator(state === "guest" ? '.wajeez-sign-in-panel[aria-hidden="false"]' : '.wajeez-account-menu[aria-hidden="false"]');
          await panel.waitFor({ state: "visible" });
          await page.waitForTimeout(250);
          const bounds = await panel.boundingBox();
          const gutter = width >= 1024 ? 32 : 24;
          assert.ok(bounds.x >= gutter - 0.5 && bounds.x + bounds.width <= width - gutter + 0.5, "panel must stay inside shared gutters");
          await page.screenshot({ path: path.join(artifacts, `${state}-${width}-menu.png`) });
          if (state === "guest") {
            const action = await page.locator(".wajeez-auth-action").evaluate((element) => {
              const style = getComputedStyle(element);
              return { fontSize: style.fontSize, whiteSpace: style.whiteSpace, width: element.clientWidth, contentWidth: element.scrollWidth };
            });
            assert.equal(action.fontSize, "13.5px");
            assert.equal(action.whiteSpace, "nowrap");
            assert.ok(action.contentWidth <= action.width, "GitHub sign-in label must fit on one line");
          }
          await page.keyboard.press("Tab");
          const focusedInside = await panel.evaluate((element) => element.contains(document.activeElement));
          assert.ok(focusedInside, "keyboard Tab must reach the open panel");
          if (state === "authenticated") assert.equal(await page.evaluate(() => document.activeElement?.getAttribute("role")), "menuitem");
          await page.keyboard.press("Escape");
          await page.waitForFunction(() => !document.querySelector('[role="menu"][aria-hidden="false"], [role="dialog"][aria-hidden="false"]'));
          assert.ok(await trigger.evaluate((element) => document.activeElement === element), "Escape must restore trigger focus from inside the panel");
          await trigger.click();
          await panel.waitFor({ state: "visible" });
          const heroBounds = await page.locator("#landing-hero").boundingBox();
          await page.mouse.click(heroBounds.x + 4, heroBounds.y + 4);
          await page.waitForFunction(() => !document.querySelector('[role="menu"][aria-hidden="false"], [role="dialog"][aria-hidden="false"]'));
          if (state === "guest") {
            // Hold the local availability fixture briefly, then deny OAuth so no
            // navigation or external authentication can occur during this check.
            probeRedirect = true;
            await trigger.click();
            await panel.waitFor({ state: "visible" });
            await page.waitForTimeout(250);
            await page.locator(".wajeez-auth-action").click();
            await page.locator(".wajeez-auth-progress").waitFor();
            closeTo((await trigger.boundingBox()).height, 44, "redirecting control height");
            const redirecting = await measure(page);
            for (const key of ["navbar", "logo", "slot", "headline", "input"]) sameBox(redirecting[key], metrics[key], `redirecting ${key}`);
            assert.ok(redirecting.documentWidth <= width, "redirecting state must not overflow");
            await page.screenshot({ path: path.join(artifacts, `${state}-${width}-redirecting.png`) });
            await page.waitForFunction(() => document.querySelector(".wajeez-sign-in")?.getAttribute("aria-busy") === "false");
          }
          assert.deepEqual(errors, [], "page and browser console errors");
          results.push({ state, width, metrics, external, errors });
        } finally {
          await page.screenshot({ path: path.join(artifacts, `${state}-${width}-final.png`) }).catch(() => {});
          await context.close();
          await writeFile(path.join(artifacts, "results.json"), JSON.stringify(results, null, 2));
        }
      });
    }
  } finally { await browser.close(); }
});

const analysisFixture = {
  owner: "fixture-owner", repo: "navbar-library", status: "completed", analysis_mode: "automatic",
  metadata: { name: "navbar-library", full_name: "fixture-owner/navbar-library", description: "Local navbar layout fixture.",
    html_url: "https://github.com/fixture-owner/navbar-library", language: "Python", stars: 0, forks: 0, default_branch: "main" },
  ai_analysis: { overview: "A local fixture for checking shared navigation.", architecture_summary: "A small library." },
  structure: { project_type: "library", entry_points: [] }, file_tree: { important_files: [] },
  important_files_content: [], reading_path: [], import_relationships: [], warnings: [],
};

async function sharedNavbarMetrics(page) {
  return page.evaluate(() => {
    const navbar = document.querySelector(".wajeez-navbar");
    const inner = navbar.querySelector("nav");
    const box = (element) => {
      const { x, y, width, height } = element.getBoundingClientRect();
      return { x, y, width, height };
    };
    const control = navbar.querySelector(".wajeez-sign-in,.wajeez-account-trigger");
    const style = getComputedStyle(control);
    return {
      navbar: box(navbar), inner: box(inner), logo: box(navbar.querySelector("img")), slot: box(navbar.querySelector(".wajeez-auth-slot")),
      control: box(control), padding: getComputedStyle(inner).paddingInlineStart,
      font: { family: style.fontFamily, size: style.fontSize, weight: style.fontWeight, lineHeight: style.lineHeight, tracking: style.letterSpacing },
      viewport: { width: innerWidth, scale: visualViewport.scale, deviceScaleFactor: devicePixelRatio },
      documentWidth: document.documentElement.scrollWidth,
    };
  });
}

async function signInMetrics(trigger) {
  return trigger.evaluate((element) => {
    const style = getComputedStyle(element);
    const { x, y, width, height } = element.getBoundingClientRect();
    const rgb = (color) => {
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = 1;
      const drawing = canvas.getContext("2d");
      drawing.fillStyle = color;
      drawing.fillRect(0, 0, 1, 1);
      return [...drawing.getImageData(0, 0, 1, 1).data];
    };
    return { x, y, width, height, background: style.backgroundColor, color: style.color,
      backgroundRgb: rgb(style.backgroundColor).slice(0, 3), textRgb: rgb(style.color).slice(0, 3),
      borderAlpha: rgb(style.borderTopColor)[3],
      borderWidth: style.borderTopWidth, borderStyle: style.borderTopStyle, borderColor: style.borderTopColor,
      radius: style.borderRadius, fontSize: style.fontSize, fontWeight: style.fontWeight,
      focusVisible: element.matches(":focus-visible"), outline: style.outlineStyle, outlineWidth: style.outlineWidth };
  });
}

test("cross-page navbar geometry and navy Sign in remain consistent through Landing, Results and History", { timeout: 360000 }, async (t) => {
  const artifacts = await mkdtemp(path.join(os.tmpdir(), "wajeez-cross-page-navbar-"));
  t.diagnostic(`Cross-page screenshots and measurements: ${artifacts}`);
  const browser = await chromium.launch({ channel: process.env.LANDING_BROWSER_CHANNEL || "msedge", headless: true });
  const results = [];
  try {
    for (const state of ["guest", "authenticated"]) for (const width of widths) {
      await t.test(`${state} at ${width}px across three views`, { timeout: 85000 }, async () => {
        const context = await browser.newContext({ viewport: { width, height: 1000 }, deviceScaleFactor: 1, reducedMotion: "no-preference" });
        const page = await context.newPage();
        const errors = [];
        const failures = [];
        const views = [];
        let stage = "navigation";
        let denyOAuth = false;
        page.on("pageerror", (error) => errors.push(error.message));
        page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
        const check = (callback) => { try { callback(); } catch (error) { failures.push(error.message); } };
        await context.route("**/*", async (route) => {
          const url = new URL(route.request().url());
          if (url.origin === baseUrl.origin && !url.pathname.startsWith("/api/")) return route.continue();
          let body = [];
          if (url.pathname.endsWith("/api/analyze")) body = analysisFixture;
          if (url.pathname.endsWith("/user")) body = user;
          if (url.pathname.endsWith("/settings")) {
            if (denyOAuth) await new Promise((resolve) => setTimeout(resolve, 900));
            body = { external: { github: !denyOAuth } };
          }
          if (url.pathname.endsWith("/rpc/save_repository_analysis")) body = [{ repository_id: "fixture-repository" }];
          if (url.pathname.endsWith("/logout")) body = {};
          return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
        });
        await page.addInitScript(({ state, session }) => {
          window.__sharedNavShifts = [];
          if (state === "authenticated") {
            const get = Storage.prototype.getItem;
            const set = Storage.prototype.setItem;
            let seeded = false;
            Storage.prototype.getItem = function (key) {
              if (!seeded && this === localStorage && /^sb-.*-auth-token$/.test(key)) {
                seeded = true;
                set.call(this, key, JSON.stringify(session));
              }
              return get.call(this, key);
            };
          }
          new PerformanceObserver((list) => {
            for (const entry of list.getEntries()) {
              if (entry.hadRecentInput) continue;
              const sources = entry.sources?.filter(({ node }) => node instanceof Element && node.closest(".wajeez-navbar"));
              if (sources?.length) window.__sharedNavShifts.push({ value: entry.value, sources: sources.map(({ node, previousRect, currentRect }) => ({
                tag: node.tagName, className: node.className, text: node.textContent?.slice(0, 80),
                previous: { x: previousRect.x, y: previousRect.y, width: previousRect.width, height: previousRect.height },
                current: { x: currentRect.x, y: currentRect.y, width: currentRect.width, height: currentRect.height },
              })) });
            }
          }).observe({ type: "layout-shift", buffered: true });
        }, { state, session });
        const capture = async (view) => {
          stage = `${view}: screenshot and metrics`;
          await page.evaluate(() => scrollTo({ top: 0, behavior: "instant" }));
          await page.waitForTimeout(700);
          const metrics = await sharedNavbarMetrics(page);
          await page.screenshot({ path: path.join(artifacts, `${state}-${width}-${view}.png`) });
          const reference = views[0]?.metrics;
          check(() => {
            assert.equal(metrics.viewport.width, width);
            assert.equal(metrics.viewport.scale, 1);
            assert.equal(metrics.viewport.deviceScaleFactor, 1);
            assert.ok(metrics.documentWidth <= width, `${view}: document overflow`);
            closeTo(metrics.inner.height, 66, `${view}: inner height`);
            closeTo(metrics.logo.height, 36, `${view}: logo height`);
            closeTo(metrics.logo.width, 1449 / 601 * 36, `${view}: logo width`);
            closeTo(metrics.control.height, 44, `${view}: control height`);
            assert.equal(metrics.padding, width >= 1024 ? "32px" : "24px");
            assert.ok(metrics.logo.x >= 0 && metrics.logo.x + metrics.logo.width <= width, `${view}: clipped logo`);
            assert.ok(metrics.control.x >= 0 && metrics.control.x + metrics.control.width <= width, `${view}: clipped control`);
            if (state === "guest") assert.equal(metrics.font.size, "13px");
            if (reference) {
              for (const key of ["navbar", "inner", "logo", "slot", "control"]) sameBox(metrics[key], reference[key], `${view}: shared ${key}`);
              assert.deepEqual(metrics.font, reference.font, `${view}: control typography`);
            }
          });
          const trigger = page.locator(state === "guest" ? ".wajeez-sign-in" : ".wajeez-account-trigger");
          await trigger.focus();
          await page.keyboard.press("Tab");
          await page.keyboard.press("Shift+Tab");
          const focus = await signInMetrics(trigger);
          check(() => {
            assert.ok(focus.focusVisible, `${view}: focus-visible must be reachable`);
            assert.notEqual(focus.outline, "none", `${view}: focus outline`);
            assert.ok(Number.parseFloat(focus.outlineWidth) >= 2, `${view}: visible keyboard focus`);
          });
          const states = {};
          views.push({ view, metrics, states });
          if (state === "guest") {
            stage = `${view}: navy control interactions`;
            await trigger.blur();
            await page.mouse.move(width / 2, 300);
            await page.waitForTimeout(220);
            states.idle = await signInMetrics(trigger);
            await trigger.hover();
            await page.waitForTimeout(220);
            states.hover = await signInMetrics(trigger);
            await page.mouse.move(width / 2, 300);
            await trigger.focus();
            await page.keyboard.press("Tab");
            await page.keyboard.press("Shift+Tab");
            await page.waitForTimeout(220);
            states.focus = await signInMetrics(trigger);
            await trigger.hover();
            await page.waitForTimeout(220);
            await page.mouse.down();
            await page.waitForTimeout(220);
            states.active = await signInMetrics(trigger);
            await page.mouse.up();
            stage = `${view}: sign-in panel opening`;
            const panel = page.locator('.wajeez-sign-in-panel[aria-hidden="false"]');
            await panel.waitFor({ state: "visible" });
            await page.mouse.move(4, 200);
            await page.waitForTimeout(250);
            states.open = await signInMetrics(trigger);
            denyOAuth = true;
            await page.locator(".wajeez-auth-action").click();
            stage = `${view}: redirect progress`;
            await page.locator(".wajeez-auth-progress").waitFor();
            await page.waitForTimeout(220);
            states.redirecting = await signInMetrics(trigger);
            await page.waitForFunction(() => document.querySelector(".wajeez-sign-in")?.getAttribute("aria-busy") === "false");
            denyOAuth = false;
            for (const [name, value] of Object.entries(states)) check(() => {
              sameBox(value, states.idle, `${view}/${name}: stable Sign in geometry`);
              const backgrounds = { idle: [39, 46, 58], hover: [27, 32, 43], focus: [39, 46, 58],
                active: [24, 28, 38], open: [39, 46, 58], redirecting: [39, 46, 58] };
              assert.deepEqual(value.textRgb, [247, 248, 250], `${view}/${name}: original light text`);
              assert.deepEqual(value.backgroundRgb, backgrounds[name], `${view}/${name}: original navy palette`);
              assert.equal(value.borderWidth, "1px", `${view}/${name}: border geometry`);
              assert.equal(value.borderStyle, "solid");
              assert.equal(value.borderAlpha, 0, `${view}/${name}: original borderless appearance`);
              if (name === "focus") {
                assert.ok(value.focusVisible, `${view}: keyboard focus-visible`);
                assert.notEqual(value.outline, "none", `${view}: focus outline`);
                assert.ok(Number.parseFloat(value.outlineWidth) >= 2, `${view}: focus outline width`);
              }
              closeTo(value.height, 44, `${view}/${name}: control height`);
              assert.equal(value.fontSize, "13px");
            });
          }
        };
        try {
          await page.goto(baseUrl.href, { waitUntil: "networkidle", timeout: 25000 });
          await page.waitForSelector(state === "guest" ? ".wajeez-sign-in" : ".wajeez-account-trigger");
          await settleMotion(page);
          await capture("landing");
          stage = "fixture analysis submission";
          await page.getByRole("textbox", { name: "GitHub repository URL" }).fill("https://github.com/fixture-owner/navbar-library");
          await page.locator(".repository-submit").click();
          await page.locator("#repository-brief").waitFor({ state: "visible" });
          await capture("results");
          stage = "History navigation";
          if (state === "authenticated") {
            await page.locator(".wajeez-account-trigger").click();
            await page.getByRole("menuitem", { name: "History", exact: true }).click();
          } else {
            if (width < 1024) await page.setViewportSize({ width: 1440, height: 1000 });
            await page.locator(".wajeez-navbar").getByRole("button", { name: "History", exact: true }).click();
            if (width < 1024) await page.setViewportSize({ width, height: 1000 });
          }
          await page.waitForFunction(() => document.documentElement.dataset.wajeezView === "saved");
          await capture("history");
          check(() => assert.deepEqual(errors, [], "browser/page console errors"));
          const awaitedShifts = await page.evaluate(() => window.__sharedNavShifts);
          check(() => assert.deepEqual(awaitedShifts, [], "navbar layout shifts"));
          assert.deepEqual(failures, [], `${state}/${width}: cross-page navbar regressions`);
        } catch (error) {
          failures.push(`${stage}: ${error.stack}`);
          failures.push((await page.locator("body").innerText()).slice(0, 5000));
          throw error;
        } finally {
          results.push({ state, width, stage, views, failures, errors });
          await page.screenshot({ path: path.join(artifacts, `${state}-${width}-diagnostic.png`) }).catch(() => {});
          await context.close();
          await writeFile(path.join(artifacts, "results.json"), JSON.stringify(results, null, 2));
        }
      });
    }
  } finally { await browser.close(); }
});
