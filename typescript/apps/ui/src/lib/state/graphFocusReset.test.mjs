// State Flow's finished-calls filter did nothing to a subagent the reader had opened or closed by
// hand: that choice was kept for the session, so the filter read as broken. Turning the filter now
// clears those choices, and every subagent takes the filter's rule at once.

import assert from "node:assert/strict";
import { describe, it } from "vitest";

import { installBrowserSurface } from "../../../tests/support/controllerHarness.mjs";
import { AgentRunController } from "./agentRun.svelte.ts";

const { freshStorage } = installBrowserSurface();

describe("the State Flow filter", () => {
  it("clears subagents and parallel model lists opened or closed by hand when it is turned", () => {
    freshStorage();
    const run = new AgentRunController({});
    run.toggleSubagentExpanded("wf-scout", true);
    run.toggleSubagentExpanded("wf-auditor", false);
    run.toggleParallelModelsExpanded(true);
    assert.deepEqual(run.graphExpandedSubagents, { "wf-scout": true, "wf-auditor": false });
    assert.equal(run.graphExpandedParallelModels, true);

    run.setGraphFocus(!run.graphFocus);
    assert.deepEqual(run.graphExpandedSubagents, {}, "the filter's rule applies to every subagent again");
    assert.equal(run.graphExpandedParallelModels, false, "the parallel model list closes with the filter");
  });
});
