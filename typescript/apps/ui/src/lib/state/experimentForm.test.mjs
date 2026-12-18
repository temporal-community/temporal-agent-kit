// ABOUTME: Asserts the new experiment form: tasks take their payload fields from the picked
// handler's schema, agent variants from the agent's init data, a draft becomes the request
// `POST /api/experiments` takes, and what keeps a draft from starting is said per task, variant
// and setting.

import assert from "node:assert/strict";
import { describe, it } from "vitest";

import { draftRequest, draftSize, newDraft, newTask, newVariant, withHandler } from "./experimentForm";

const TEXT = { title: "TextMessage", type: "object", properties: { text: { title: "Text", type: "string" } }, required: ["text"] };
const AGENT = {
  key: "support",
  workflow_type: "SupportAgent",
  task_queue: "q",
  label: "Support",
  description: "",
  init_data: {
    required: false,
    schema: { title: "Settings", type: "object", properties: { system_prompt: { title: "System prompt", type: "string" } }, required: ["system_prompt"] }
  },
  handlers: [
    { name: "ask", description: "", input: TEXT },
    { name: "ping", description: "", input: { title: "Ping", type: "object", properties: {} } }
  ]
};

describe("experiment form", () => {
  it("a_complete_draft_becomes_the_start_request", () => {
    const draft = newDraft(AGENT, "replies");
    draft.tasks[0].values.text = "Where is my order?";
    const concise = newVariant(AGENT, 2);
    concise.id = "concise";
    concise.values.system_prompt = "Be brief.";
    draft.variants.push(concise);
    const result = draftRequest(draft, AGENT);
    assert.ok("request" in result, JSON.stringify(result));
    assert.deepEqual(result.request, {
      agent: "support",
      default_eval_suite: "replies",
      tasks: [{ id: "task-1", handler: "ask", payload: { text: "Where is my order?" } }],
      variants: [{ id: "baseline" }, { id: "concise", start_data: { system_prompt: "Be brief." } }],
      repetitions: 5,
      max_concurrency: 4,
      trial_timeout_seconds: 300,
      experiment_id: null
    });
  });

  it("a_variant_must_carry_init_data_the_agent_requires", () => {
    const required = { ...AGENT, init_data: { ...AGENT.init_data, required: true } };
    const draft = newDraft(required, "replies");
    draft.tasks[0].values.text = "hi";
    assert.equal(draft.variants[0].useDefaults, false);
    const result = draftRequest({ ...draft, variants: [{ ...draft.variants[0], useDefaults: true }] }, required);
    assert.ok("problems" in result);
    assert.ok(result.problems.fields[draft.variants[0].key]["system_prompt"]);
  });

  it("problems_name_the_task_variant_or_setting_that_needs_attention", () => {
    const draft = newDraft(AGENT, "");
    const second = newTask(AGENT, 2);
    second.id = draft.tasks[0].id;
    draft.tasks.push(second);
    draft.repetitions = "0";
    const result = draftRequest(draft, AGENT);
    assert.ok("problems" in result);
    const messages = result.problems.messages;
    assert.ok(messages.includes("Pick an eval suite"));
    assert.ok(messages.includes('Task ID "task-1" is used more than once'));
    assert.ok(messages.some((m) => m.startsWith("Task task-1:")));
    assert.ok(messages.includes("Repetitions must be a whole number of at least 1"));
  });

  it("changing_a_tasks_handler_empties_its_payload_for_the_new_fields", () => {
    const task = { ...newTask(AGENT, 1), values: { text: "hello" } };
    assert.deepEqual(withHandler(AGENT, task, "ping").values, {});
  });

  it("the_size_counts_trials_waves_and_the_longest_possible_run", () => {
    const draft = { ...newDraft(AGENT, "replies"), repetitions: "10", concurrency: "4", timeout: "60" };
    draft.tasks.push(newTask(AGENT, 2));
    assert.deepEqual(draftSize(draft), { trials: 20, waves: 5, longestSeconds: 5 * 65 });
  });
});
