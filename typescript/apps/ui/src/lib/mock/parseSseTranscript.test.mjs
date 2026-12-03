import assert from "node:assert/strict";
import { describe, it } from "vitest";

import { parseSseTranscript } from "./parseSseTranscript.ts";

describe("parseSseTranscript", () => {
  it("parses event/data frames and ignores comments", () => {
    const frames = parseSseTranscript(
      [
        ": keep-alive",
        "event: turn_started",
        'data: {"type":"turn_started","agent_id":"9becb7","turn_id":"t1","turn_number":1,"message_id":null,"timestamp":1,"resume_offset":1}',
        "",
        "event: model_interaction_started",
        'data: {"type":"model_interaction_started","model_interaction_id":"mi-a","model":"jev-latest","agent_id":"9becb7","turn_id":"t1","turn_number":1,"message_id":"m1","timestamp":2,"resume_offset":2}',
        "",
        "event: model_interaction_started",
        'data: {"type":"model_interaction_started","model_interaction_id":"mi-b","model":"jev-latest","agent_id":"9becb7","turn_id":"t1","turn_number":1,"message_id":"m1","timestamp":2,"resume_offset":3}',
        ""
      ].join("\n")
    );
    assert.equal(frames.length, 3);
    assert.equal(frames[0].event, "turn_started");
    assert.equal(frames[1].data.model_interaction_id, "mi-a");
    assert.equal(frames[2].data.model_interaction_id, "mi-b");
  });

  it("joins multi-line data fields", () => {
    const frames = parseSseTranscript(
      [
        "event: reply_delta",
        'data: {"type":"reply_delta","text":"hello",',
        'data: "agent_id":"a","turn_id":"t","turn_number":1,"message_id":"m","timestamp":1,"resume_offset":1}',
        ""
      ].join("\n")
    );
    assert.equal(frames.length, 1);
    assert.equal(frames[0].data.text, "hello");
    assert.equal(frames[0].data.agent_id, "a");
  });
});
