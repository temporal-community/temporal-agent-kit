import { ApplicationFailure } from "@temporalio/common";
import { isToolScope, type JsonValue, type Scope, type StreamEventOf } from "./agent-protocol/index.ts";

type ToolEnd = StreamEventOf<"tool_end">;
type ToolError = StreamEventOf<"tool_error">;

export type ClassifyResult<Result> = (
  result: Result,
  error: (message: string) => ToolError,
  end: (output: unknown) => ToolEnd,
) => ToolEnd | ToolError;

export function toolExecution(scope: Scope | null, name: string, input: Record<string, unknown>) {
  if (!isToolScope(scope))
    throw new Error("no current tool — toolExecution() requires a prepared tool scope");

  const identity = { tool_id: scope.current.tool_id, tool_name: name };
  return {
    start: (): StreamEventOf<"tool_start"> => ({
      ...identity,
      type: "tool_start",
      tool_input: input,
      parent: scope.parent,
    }),
    error: (message: string): ToolError => ({ ...identity, type: "tool_error", message }),
    end: (output: unknown): ToolEnd => ({
      ...identity,
      type: "tool_end",
      tool_output: toolOutputJson(name, output),
    }),
  };
}

export function toolOutputJson(toolName: string, result: unknown): JsonValue {
  if (result === undefined) return null;

  const notJson = (path: string, what: string) =>
    ApplicationFailure.create({
      type: "ToolOutputNotJson",
      nonRetryable: true,
      message: `tool '${toolName}' returned a value with no JSON form at ${path}: ${what}`,
    });
  const ancestors = new Set<object>();
  const encode = (value: unknown, path: string, key: string): JsonValue => {
    if (value === null || typeof value === "string" || typeof value === "boolean") return value;

    if (typeof value === "number") {
      if (!Number.isFinite(value)) throw notJson(path, String(value));
      return value;
    }

    if (typeof value !== "object") throw notJson(path, `a ${typeof value}`);
    const toJSON = (value as { toJSON?: unknown }).toJSON;
    if (typeof toJSON === "function") return encode(toJSON.call(value, key), path, key);

    if (ancestors.has(value)) throw notJson(path, "a cycle");
    ancestors.add(value);
    try {
      if (Array.isArray(value))
        return value.map((item, i) => {
          if (item === undefined) throw notJson(`${path}[${i}]`, "undefined");
          return encode(item, `${path}[${i}]`, String(i));
        });

      const tag = Object.prototype.toString.call(value).slice(8, -1);
      if (tag !== "Object") throw notJson(path, `a ${tag}`);
      const out: { [k: string]: JsonValue } = {};
      for (const [k, v] of Object.entries(value)) {
        if (v !== undefined) out[k] = encode(v, `${path}.${k}`, k);
      }
      return out;
    } finally {
      ancestors.delete(value);
    }
  };
  return encode(result, "$", "");
}
