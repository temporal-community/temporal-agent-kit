// ABOUTME: Pins that the browser tab names the open view. Every view was "Temporal Agent UI", an old
// name, so tabs and a screen reader's window list could not tell home from a session, or one
// session from another (WCAG 2.4.2).

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, it } from "vitest";

import { PRODUCT_NAME, pageTitle } from "../src/lib/state/sessionHistory.ts";

const app = readFileSync(new URL("../src/App.svelte", import.meta.url), "utf8");
const index = readFileSync(new URL("../index.html", import.meta.url), "utf8");
const open = (title, over = {}) => ({ session: { workflow_id: "wf", created_at: 1, title }, agent: "Q&A Agent", ...over });

describe("the page title", () => {
  it("is the product on home, before and after the app loads", () => {
    assert.equal(pageTitle(null), "Temporal Agent Kit");
    assert.match(index, new RegExp(`<title>${PRODUCT_NAME}</title>`));
  });

  it("leads with the session, then its agent, then the product", () => {
    assert.equal(pageTitle(open("Book Lisbon to Tokyo")), "Book Lisbon to Tokyo · Q&A Agent · Temporal Agent Kit");
  });

  it("puts what is waiting first, where a cut-short tab still shows it", () => {
    assert.equal(
      pageTitle(open("Book Lisbon to Tokyo", { pendingLabel: "3 approvals needed" })),
      "3 approvals needed · Book Lisbon to Tokyo · Q&A Agent · Temporal Agent Kit"
    );
  });

  it("cuts a long opening message at a word", () => {
    const long = "Summarize every incident from last week and draft a postmortem for each one that paged";
    const [session] = pageTitle(open(long)).split(" · ");
    assert.equal(session, "Summarize every incident from last week and draft a…");
  });

  it("is set from the open session, its agent and what it waits on", () => {
    assert.match(
      app,
      /document\.title = pageTitle\(run\.session && \{ session: run\.session, agent: run\.runInfo\.agentLabel, pendingLabel \}\);/
    );
  });
});
