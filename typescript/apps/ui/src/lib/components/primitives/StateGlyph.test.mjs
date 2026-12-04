// ABOUTME: Pins StateGlyph's Ring v2 shapes: each agent state has its own ring, a waiting call
// says what it waits on, a refusal is not a crash, and a glyph mounted already settled rests on its
// final frame instead of replaying its draw.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { render } from "svelte/server";
import { describe, it } from "vitest";

import StateGlyph from "./StateGlyph.svelte";

const html = (props) => render(StateGlyph, { props }).body;
const ring = (props) => html(props).match(/class="state-glyph ring-glyph (ring-\w+)/)?.[1] ?? null;

describe("StateGlyph", () => {
  it("draws every state Agent Kit reports on the same ring", () => {
    const expected = {
      approval: "ring-approval",
      callback: "ring-callback",
      autoreview: "ring-autoreview",
      steer: "ring-steer",
      steered: "ring-steered",
      steerdrop: "ring-steerdrop",
      complete: "ring-succeeded",
      available: "ring-succeeded",
      error: "ring-failed",
      rejected: "ring-rejected",
      closed: "ring-closed",
      queued: "ring-queued",
      retrying: "ring-retrying",
      stuck: "ring-stalled",
      starting: "ring-starting",
      connecting: "ring-starting",
      offline: "ring-offline",
      unknown: "ring-unknown",
      interrupted: "ring-interrupted",
      expired: "ring-expired"
    };
    for (const [kind, mode] of Object.entries(expected)) assert.equal(ring({ kind }), mode, kind);
  });

  it("gives each kind of live work its own motion, and none once it stops", () => {
    assert.equal(ring({ kind: "model", running: true }), "ring-streaming");
    assert.equal(ring({ kind: "reasoning", running: true }), "ring-thinking");
    assert.equal(ring({ kind: "tool", running: true }), "ring-tool");
    assert.equal(ring({ kind: "delegating", running: true }), "ring-delegating");
    assert.equal(ring({ kind: "planning", running: true }), "ring-planning");
    assert.doesNotMatch(html({ kind: "tool" }), /state-glyph/, "a stopped tool draws nothing");
    assert.equal(ring({ kind: "toolwait", running: true }), "ring-toolwait");
    assert.equal(ring({ kind: "idle", running: true }), "ring-idle", "alive with nothing to do breathes");
    assert.doesNotMatch(html({ kind: "idle" }), /state-glyph/, "an idle status elsewhere stays a pip");
  });

  it("splits a finished group's ring by outcome only when it ended mixed", () => {
    const body = html({ kind: "error", rollup: { done: 5, failed: 1 } });
    assert.match(body, /ring-rollup/);
    const segs = [...body.matchAll(/class="seg (done|failed)[^"]*"[^>]*style="stroke-dasharray: ([\d.]+) 110; transform: rotate\((-?[\d.]+)deg\);?"/g)];
    assert.deepEqual(segs.map((m) => m[1]), ["done", "failed"]);
    assert.ok(Math.abs(Number(segs[0][2]) - (500 / 6 - 6)) < 0.01, "done takes five sixths, less its gap");
    assert.equal(ring({ kind: "error", rollup: { done: 0, failed: 3 } }), "ring-failed", "all failed is just failed");
  });

  it("fills the ring to known progress instead of spinning", () => {
    const body = html({ kind: "model", running: true, progress: 33 });
    assert.match(body, /ring-progress/);
    assert.match(body, /class="arc[^"]*"[^>]*style="stroke-dasharray: 33 110;?"/);
    assert.match(html({ kind: "model", running: true, progress: 140 }), /stroke-dasharray: 100 110/, "clamped");
    assert.doesNotMatch(html({ kind: "model", progress: 33 }), /state-glyph/, "settled work shows no progress");
  });

  it("rests a settled glyph on its final frame when it mounts, so a scrolled-in row does not replay", () => {
    for (const kind of ["complete", "error", "rejected", "closed", "steered", "steerdrop"]) {
      assert.doesNotMatch(html({ kind }), /settling/, kind);
    }
    const source = readFileSync(new URL("./StateGlyph.svelte", import.meta.url), "utf8");
    assert.match(source, /\.settling\.ring-succeeded \.check \{/, "the draw is keyed to a change, not to mount");
    assert.match(source, /@media \(prefers-reduced-motion: reduce\) \{\s*\.ring-glyph circle,\s*\.ring-glyph path,\s*\.ring-glyph g \{\s*animation: none;/);
  });
});
