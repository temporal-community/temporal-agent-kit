// ABOUTME: The console's three places in App: Home, the overview of registered agents and eval
// suites; agents, their sessions; and evals, its eval runs or its experiments. Each place has its
// own desk, left panel and top-bar launcher, and the URL names the place and what is open in it.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, it } from "vitest";

import { stripComments } from "./support/controllerHarness.mjs";

const app = stripComments(readFileSync(new URL("../src/App.svelte", import.meta.url), "utf8"));

describe("the console's places", () => {
  it("draws Home with no left panel, and each place's own list in it otherwise", () => {
    assert.match(app, /\{#if sidebarShown\}\s*<aside class="session-drawer"/);
    assert.match(
      app,
      /\{#if atExperiments\}\s*<ExperimentsPane api=\{evalApi\} \/>[\s\S]*?\{:else if atEvals\}\s*<RunsPane api=\{evalApi\} \/>[\s\S]*?\{:else\}\s*<SessionControls\s+display="pane"/,
      "evals lists its experiments or its runs; agents lists sessions"
    );
    assert.match(app, /\{#if !home && !atEvalsHome\}\s*<button\s+type="button"\s+class=\{\["head-button session-drawer-trigger"/, "Home has no panel to toggle");
  });

  it("switches evals between its eval runs and its experiments in the trail, each on its own desk", () => {
    assert.match(app, /const atExperiments = \$derived\(atEvals && evalsView === "experiments"\);/);
    assert.match(app, /const deskStack = \$derived\(home \? homeStack : atEvalsHome \? evalsHomeStack : atExperiments \? experimentsStack : atEvals \? evalsStack/);
    assert.match(app, /const evalsSections = \$derived<Sections<EvalsSection> \| null>\(\s*atEvals\s*\?\s*\{\s*current: evalsView === "overview" \? null : evalsView,[\s\S]*?\{ id: "runs", label: "eval runs" \},\s*\{ id: "experiments", label: "experiments" \}[\s\S]*?onSection: \(next\) => \(evalsView = next\)/);
    assert.doesNotMatch(app, /evalsSwitch/, "no second switch beside the trail");
  });

  it("lands evals on its landing, which offers eval runs and experiments without a sidebar", () => {
    assert.match(app, /let evalsView = \$state<"overview" \| EvalsSection>\(linkedExperiment !== null \? "experiments" : linkedRun !== null \? "runs" : "overview"\);/);
    assert.match(app, /current: evalsView === "overview" \? null : evalsView,/);
    assert.match(app, /function goTo\(next: Place\): void \{[\s\S]*?if \(next === "evals"\) evalsView = "overview";/);
    assert.match(app, /const deskStack = \$derived\(home \? homeStack : atEvalsHome \? evalsHomeStack : /);
    assert.match(app, /const sidebarShown = \$derived\(sessionManagerHeld && !home && !atEvalsHome\);/);
    assert.match(app, /\{:else if pane\.kind === "evalsOverview"\}\s*<EvalsOverview[\s\S]*?onSection=\{\(section\) => \(evalsView = section\)\}/);
    assert.match(app, /if \(atEvalRuns\) url\.searchParams\.set\("r", evals\.selected \?\? ""\);/);
  });

  it("starts sessions only in agents, runs in evals, and experiments in its experiments", () => {
    assert.match(app, /\{#if place === "agents"\}\s*<SessionControls\s+display="launcher"/);
    assert.match(app, /\{:else if atExperiments\}\s*<button[^>]*aria-label="New experiment"[\s\S]*?onclick=\{\(\) => \(newExperimentOpen = true\)\}/);
    assert.match(app, /\{:else if atEvalRuns\}\s*<button[^>]*aria-label="New eval run"[\s\S]*?onclick=\{\(\) => \(suitesDialog = \{ suite: null \}\)\}/);
  });

  it("opens the eval suites dialog from Home's list, and lands on the eval runs list once a run starts", () => {
    assert.match(app, /onOpenSuite: \(key: string\) => \(suitesDialog = \{ suite: key \}\)/);
    assert.match(app, /<EvalSuitesDialog\s+api=\{evalApi\}\s+suite=\{suitesDialog\.suite\}[\s\S]*?onStarted=\{\(\) => \{\s*goTo\("evals"\);\s*evalsView = "runs";/);
  });

  it("lands on the experiments list once an experiment starts", () => {
    assert.match(app, /<NewExperimentDialog[\s\S]*?onStarted=\{\(\) => \{\s*goTo\("evals"\);\s*evalsView = "experiments";/);
  });

  it("picks a run's session from the agents page's own session list", () => {
    assert.match(app, /<EvalSuitesDialog[\s\S]*?sessionList=\{\{\s+sessions: run\.sessions,/);
  });

  it("keeps agents' empty desk saying what to do, and a session open always in agents", () => {
    assert.match(app, /empty=\{place === "agents" \? noSessionOpen : undefined\}/);
    assert.match(app, /if \(run\.session\) chosenPlace = "agents";/);
  });

  it("names the place and the open run or experiment in the URL", () => {
    assert.match(app, /if \(home\) url\.searchParams\.delete\("v"\);\s*else url\.searchParams\.set\("v", place\);/);
    assert.match(app, /if \(atExperiments\) url\.searchParams\.set\("x", experiments\.selected \?\? ""\);/);
    assert.match(
      app,
      /<Breadcrumbs\s+\{place\}\s+sections=\{evalsSections\}\s+openId=\{atExperiments \? \(experiments\.current\?\.workflow_id \?\? null\) : atEvalRuns \? \(evals\.current\?\.workflowId \?\? null\) : atEvals \? null : \(run\.session\?\.workflow_id \?\? null\)\}\s+onPlace=\{goTo\}\s+\/>/
    );
  });

  it("shows an experiment beside one report at a time, switched from the experiment's own pane", () => {
    assert.match(app, /initial: \[\[makePane\(\{ kind: "experimentOverview" \}\)\], \[makePane\(\{ kind: "experimentResults" \}\)\]\]/, "the experiment, then Results, by default");
    assert.match(app, /function showReport\(report: ExperimentReport\): void \{\s*keepDesk\(experimentsStack, \["experimentOverview", report\]\);\s*keepDesk\(experimentsDrawer, \["experimentOverview", report\]\);/, "a report takes the place of the one open");
    assert.match(app, /<ExperimentOverviewPane api=\{evalApi\} report=\{experimentReport\} onReport=\{showReport\}/);
    assert.match(app, /if \(isExperimentReport\(kind\)\) return showReport\(kind\);/, "the search opens a report the same way");
  });
});
