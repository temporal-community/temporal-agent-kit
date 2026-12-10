// ABOUTME: The console's three places in App: Home, the overview of registered agents and eval
// suites; agents, their sessions; and evals, their runs. Each place has its own desk, left panel
// and top-bar launcher, and the URL names the place and what is open in it.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, it } from "vitest";

import { stripComments } from "./support/controllerHarness.mjs";

const app = stripComments(readFileSync(new URL("../src/App.svelte", import.meta.url), "utf8"));

describe("the console's places", () => {
  it("draws Home with no left panel, and each place's own list in it otherwise", () => {
    assert.match(app, /const sidebarShown = \$derived\(sessionManagerHeld && !home\);/);
    assert.match(app, /\{#if sidebarShown\}\s*<aside class="session-drawer"/);
    assert.match(app, /\{#if atEvals\}\s*<RunsPane api=\{evalApi\} \/>[\s\S]*?\{:else\}\s*<SessionControls\s+display="pane"/, "evals lists runs; agents lists sessions");
    assert.match(app, /\{#if !home\}\s*<button\s+type="button"\s+class=\{\["head-button session-drawer-trigger"/, "Home has no panel to toggle");
  });

  it("starts sessions only in agents, and runs only in evals", () => {
    assert.match(app, /\{#if place === "agents"\}\s*<SessionControls\s+display="launcher"/);
    assert.match(app, /\{:else if atEvals\}\s*<button[^>]*aria-label="New eval run"[\s\S]*?onclick=\{\(\) => \(suitesDialog = \{ suite: null \}\)\}/);
  });

  it("opens the eval suites dialog from Home's list, and lands in evals once a run starts", () => {
    assert.match(app, /onOpenSuite: \(key: string\) => \(suitesDialog = \{ suite: key \}\)/);
    assert.match(app, /<EvalSuitesDialog\s+api=\{evalApi\}\s+suite=\{suitesDialog\.suite\}[\s\S]*?onStarted=\{\(\) => goTo\("evals"\)\}/);
  });

  it("picks a run's session from the agents page's own session list", () => {
    assert.match(app, /<EvalSuitesDialog[\s\S]*?sessionList=\{\{\s+sessions: run\.sessions,/);
  });

  it("keeps agents' empty desk saying what to do, and a session open always in agents", () => {
    assert.match(app, /empty=\{place === "agents" \? noSessionOpen : undefined\}/);
    assert.match(app, /if \(run\.session\) chosenPlace = "agents";/);
  });

  it("names the place and the open run in the URL", () => {
    assert.match(app, /if \(home\) url\.searchParams\.delete\("v"\);\s*else url\.searchParams\.set\("v", place\);/);
    assert.match(app, /if \(atEvals && evals\.selected\) url\.searchParams\.set\("r", evals\.selected\);/);
    assert.match(app, /<Breadcrumbs \{place\} openId=\{atEvals \? \(evals\.current\?\.workflowId \?\? null\) : \(run\.session\?\.workflow_id \?\? null\)\} onPlace=\{goTo\} \/>/);
  });
});
