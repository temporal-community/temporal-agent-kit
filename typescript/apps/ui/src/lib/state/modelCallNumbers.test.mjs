// ABOUTME: Parallel same-model calls are told apart by model_interaction_id, not start-order
// numbers. The full id stays in the label; panes do not invent a shortened form.

import assert from "node:assert/strict";
import { describe, it } from "vitest";

import { labeledModel, sameModelNeedsTag } from "./modelCallNumbers.ts";

describe("model call labels", () => {
  it("tags only models that ran more than once, using the full interaction id", () => {
    assert.deepEqual(sameModelNeedsTag(["gpt", "claude", "gpt"]), [true, false, true]);
    assert.deepEqual(sameModelNeedsTag(["gpt", "claude"]), [false, false]);
    assert.deepEqual(sameModelNeedsTag([]), []);
    assert.equal(labeledModel("gpt-5.4-mini", "mi-hotels", true), "gpt-5.4-mini · mi-hotels");
    assert.equal(labeledModel("gpt-5.4-mini", "mi-hotels", false), "gpt-5.4-mini");
    assert.equal(labeledModel("gpt-5.4-mini", null, true), "gpt-5.4-mini");
    assert.equal(
      labeledModel("gpt-5.4-mini", "abcdefghijklmnopq", true),
      "gpt-5.4-mini · abcdefghijklmnopq",
      "a long id is not chopped in the label"
    );
  });
});
