// ABOUTME: Pins how parallel calls to the same model are told apart: by start order, only when a
// model ran more than once in the group. They read as a random id suffix before, cut to a different
// length in State Flow than in Logs, so one call had two names.

import assert from "node:assert/strict";
import { describe, it } from "vitest";

import { numberedModel, sameModelNumbers } from "./modelCallNumbers.ts";

describe("sameModelNumbers", () => {
  it("numbers only models that ran more than once, in the order they started", () => {
    assert.deepEqual(sameModelNumbers(["gpt", "claude", "gpt"]), [1, null, 2]);
    assert.deepEqual(sameModelNumbers(["gpt", "claude"]), [null, null], "different models need no number");
    assert.deepEqual(sameModelNumbers([]), []);
    assert.equal(numberedModel("gpt-5.4-mini", 2), "gpt-5.4-mini #2");
    assert.equal(numberedModel("gpt-5.4-mini", null), "gpt-5.4-mini");
  });
});
