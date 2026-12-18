// The new experiment form, as the console asks for it: tasks built from the agent's handler
// schemas, agent variants from its init data schema, and the run settings, checked and turned into
// the request `POST /api/experiments` takes. Pure, so it can be tested without a DOM.

import type { AgentDescriptor, AgentHandler, JsonRecord, StartExperimentRequest } from "$lib/api/types";
import { buildPayload, describeSchema, emptyValues, validate, type SchemaField } from "@temporalio/agent-kit-client";

export interface TaskDraft {
  /** The draft's own key, stable while ids are edited. */
  key: number;
  id: string;
  handler: string;
  values: Record<string, unknown>;
}

export interface VariantDraft {
  key: number;
  id: string;
  /** Start the agent with no init data, as a session starts. Not offered when the agent requires it. */
  useDefaults: boolean;
  values: Record<string, unknown>;
}

export interface ExperimentDraft {
  agent: string;
  suite: string;
  tasks: TaskDraft[];
  variants: VariantDraft[];
  repetitions: string;
  concurrency: string;
  timeout: string;
  experimentId: string;
}

let nextKey = 1;

/** The fields a handler's input schema renders as; none when it declares no schema. */
export function handlerFields(handler: AgentHandler | undefined): SchemaField[] {
  return handler?.input ? describeSchema(handler.input) : [];
}

export function initFields(agent: AgentDescriptor | undefined): SchemaField[] {
  return agent?.init_data ? describeSchema(agent.init_data.schema) : [];
}

const handlerOf = (agent: AgentDescriptor | undefined, name: string) => agent?.handlers?.find((h) => h.name === name);

export function newTask(agent: AgentDescriptor | undefined, index: number): TaskDraft {
  const handler = agent?.handlers?.[0];
  return { key: nextKey++, id: `task-${index}`, handler: handler?.name ?? "", values: emptyValues(handlerFields(handler)) };
}

/** A task with its handler changed, its payload emptied for the new handler's fields. */
export function withHandler(agent: AgentDescriptor | undefined, task: TaskDraft, handler: string): TaskDraft {
  return { ...task, handler, values: emptyValues(handlerFields(handlerOf(agent, handler))) };
}

export function newVariant(agent: AgentDescriptor | undefined, index: number): VariantDraft {
  return { key: nextKey++, id: index === 1 ? "baseline" : `variant-${index}`, useDefaults: index === 1 && !agent?.init_data?.required, values: emptyValues(initFields(agent)) };
}

export function newDraft(agent: AgentDescriptor | undefined, suite: string): ExperimentDraft {
  return {
    agent: agent?.key ?? "",
    suite,
    tasks: [newTask(agent, 1)],
    variants: [newVariant(agent, 1)],
    repetitions: "5",
    concurrency: "4",
    timeout: "300",
    experimentId: ""
  };
}

const wholeAtLeastOne = (s: string) => /^\s*\d+\s*$/.test(s) && Number(s) >= 1;

/** How big a draft is: its trials, how many waves of them run at its concurrency, and the
    longest the experiment can take if every trial uses its whole timeout. */
export function draftSize(draft: ExperimentDraft): { trials: number; waves: number; longestSeconds: number } {
  const reps = wholeAtLeastOne(draft.repetitions) ? Number(draft.repetitions) : 0;
  const conc = wholeAtLeastOne(draft.concurrency) ? Number(draft.concurrency) : 0;
  const timeout = wholeAtLeastOne(draft.timeout) ? Number(draft.timeout) : 0;
  const trials = draft.tasks.length * draft.variants.length * reps;
  const waves = conc ? Math.ceil(trials / conc) : 0;
  /* Each trial's agent gets a few seconds' grace to close past its timeout. */
  return { trials, waves, longestSeconds: waves * (timeout + 5) };
}

export interface DraftProblems {
  /** What keeps the draft from starting, each in a sentence. */
  messages: string[];
  /** Field problems by task or variant key, keyed by field path, as SchemaForm shows them. */
  fields: Record<number, Record<string, string>>;
}

/** The draft as a request; or what keeps it from being sent. */
export function draftRequest(
  draft: ExperimentDraft,
  agent: AgentDescriptor | undefined
): { request: StartExperimentRequest } | { problems: DraftProblems } {
  const messages: string[] = [];
  const fields: DraftProblems["fields"] = {};
  if (!agent) messages.push("Pick an agent");
  if (!draft.suite) messages.push("Pick an eval suite");
  if (!draft.tasks.length) messages.push("Add at least one task");
  if (!draft.variants.length) messages.push("Add at least one agent variant");

  const tasks = draft.tasks.map((task, i) => {
    const where = `Task ${task.id.trim() || `#${i + 1}`}`;
    if (!task.id.trim()) messages.push(`Task #${i + 1}: an ID is required`);
    const handler = handlerOf(agent, task.handler);
    if (!handler) messages.push(`${where}: pick a handler`);
    const schema = handlerFields(handler);
    const problems = validate(schema, task.values);
    if (Object.keys(problems).length) {
      fields[task.key] = problems;
      messages.push(`${where}: ${Object.keys(problems).length === 1 ? "a field needs" : "fields need"} attention`);
    }
    return { id: task.id.trim(), handler: task.handler, payload: safePayload(schema, task.values) };
  });

  const required = agent?.init_data?.required === true;
  const variants = draft.variants.map((variant, i) => {
    const where = `Agent variant ${variant.id.trim() || `#${i + 1}`}`;
    if (!variant.id.trim()) messages.push(`Agent variant #${i + 1}: an ID is required`);
    if (variant.useDefaults && !required) return { id: variant.id.trim() };
    const schema = initFields(agent);
    const problems = validate(schema, variant.values);
    if (Object.keys(problems).length) {
      fields[variant.key] = problems;
      messages.push(`${where}: ${Object.keys(problems).length === 1 ? "a field needs" : "fields need"} attention`);
    }
    return { id: variant.id.trim(), start_data: safePayload(schema, variant.values) };
  });

  const repeated = (ids: string[]) => [...new Set(ids.filter((id, i) => id && ids.indexOf(id) !== i))];
  for (const id of repeated(tasks.map((t) => t.id))) messages.push(`Task ID "${id}" is used more than once`);
  for (const id of repeated(variants.map((v) => v.id))) messages.push(`Agent variant ID "${id}" is used more than once`);
  for (const [value, name] of [
    [draft.repetitions, "Repetitions"],
    [draft.concurrency, "Trials in flight"],
    [draft.timeout, "Trial timeout"]
  ] as const) {
    if (!wholeAtLeastOne(value)) messages.push(`${name} must be a whole number of at least 1`);
  }

  if (messages.length) return { problems: { messages, fields } };
  return {
    request: {
      agent: agent!.key,
      default_eval_suite: draft.suite,
      tasks,
      variants,
      repetitions: Number(draft.repetitions),
      max_concurrency: Number(draft.concurrency),
      trial_timeout_seconds: Number(draft.timeout),
      experiment_id: draft.experimentId.trim() || null
    }
  };
}

function safePayload(schema: SchemaField[], values: Record<string, unknown>): JsonRecord {
  try {
    return buildPayload(schema, values);
  } catch {
    return {};
  }
}

/** Seconds as "2 h 5 min" or "12 min". */
export function formatDuration(seconds: number): string {
  if (!seconds) return "—";
  const h = Math.floor(seconds / 3600);
  const m = Math.round((seconds % 3600) / 60);
  return h ? `${h} h ${m} min` : `${m} min`;
}
