// ABOUTME: The State Flow's minimap starts hidden, is shown and hidden from its own corner, and the
// choice survives a reload. A wrapping link draws the bend its edge asks for.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { render } from "svelte/server";
import { describe, it, vi } from "vitest";

import { stripComments } from "../../../../tests/support/controllerHarness.mjs";
import AgentStateFlow, { edgeTypes } from "./AgentStateFlow.svelte";

let storedPrefs = {};
vi.mock("../../state/agentRunStorage.ts", () => ({
  readOperatorPrefs: () => storedPrefs,
  writeOperatorPrefs: () => {}
}));

const root = {
  id: "agent-runtime",
  type: "agentWorkflow",
  position: { x: 0, y: 0 },
  data: { title: "Parent agent runtime", state: "idle", interfaces: [] }
};

function flow(prefs) {
  storedPrefs = prefs;
  return stripComments(
    render(AgentStateFlow, {
      props: { graph: { nodes: [root], edges: [], callNames: [] }, ready: true, focus: false, onFocusChange: () => {} }
    }).body
  );
}

/* Sized by the window, the trail ran past a narrower pane and clipped the level the reader was on;
   a checklist of 38 names ran off the top of a short window with no way to scroll to it. */
describe("the State Flow's overlays fit the pane", () => {
  const own = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
  it("sizes the breadcrumbs by the pane and lets ancestors give way first", () => {
    const source = own("./AgentStateFlow.svelte");
    assert.doesNotMatch(source, /\.flow-breadcrumbs \{[^}]*100vw/);
    assert.match(source, /\.crumb-current \{\s*flex-shrink: 0\.25;/);
  });
  it("caps a checklist menu at the window and scrolls it", () => {
    assert.match(own("../../../app.css"), /\.table-menu \{[^}]*max-height: calc\(100dvh - 16px\);[^}]*overflow-y: auto;/);
  });
});

describe("the State Flow minimap toggle", () => {
  it("starts hidden, leaving a show button in the corner", () => {
    const body = flow({});
    assert.doesNotMatch(body, /svelte-flow__minimap/);
    assert.doesNotMatch(body, /minimap-toggle-panel[^"]*open/);
    assert.match(body, /aria-label="Show minimap"/);
  });

  it("shows the minimap once chosen, with its hide button pinned on it", () => {
    const body = flow({ flowMinimap: true });
    assert.match(body, /svelte-flow__minimap/);
    assert.match(body, /minimap-toggle-panel[^"]*open[\s\S]*?aria-label="Hide minimap"/);
  });

  it("keeps the toggle out of the zoom controls, away from the minimap", () => {
    const controls = flow({ flowMinimap: true }).match(/svelte-flow__controls[\s\S]*?<\/div>/)?.[0] ?? "";
    assert.ok(controls, "the controls render");
    assert.doesNotMatch(controls, /minimap/i);
  });
});

/* xyflow's built-in "smoothstep" drew with its defaults, and its edge wrapper never passes an edge's
   `pathOptions`: a link that skipped a row bent midway, through that row. The props here are the
   ones the wrapper passes, `data` among them. */
describe("a wrapping link", () => {
  it("draws the bend and square corners flowProjection asks for", () => {
    const props = { id: "e", source: "a", target: "b", sourceX: 300, sourceY: 0, targetX: 0, targetY: 200, sourcePosition: "bottom", targetPosition: "top" };
    const data = { pathOptions: { borderRadius: 0, stepPosition: 0.9 } };
    const path = render(edgeTypes.smoothstep, { props: { ...props, data } }).body;
    /* Between the 20px stubs at each end: 20 + 0.9 × 160. */
    assert.match(path, / d="M300 0L300 20L 300,164Q 300,164 300,164L 0,164Q 0,164 0,164L0 180L0 200"/);
  });
});
