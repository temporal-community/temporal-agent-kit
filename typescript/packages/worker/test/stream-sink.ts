import type { TestContext } from "node:test";
import type { AgentEvent, AgentStreamItem } from "@temporalio/agent-kit/agent-protocol";
import type { Duration } from "@temporalio/common";
import { WorkflowStreamClient } from "@temporalio/workflow-streams/client";

export function sink(t: TestContext): {
  envelopes: AgentEvent[];
  events: AgentStreamItem[];
  opened: { batchInterval: Duration }[];
  disposed(): number;
} {
  const envelopes: AgentEvent[] = [];
  const events: AgentStreamItem[] = [];
  const opened: { batchInterval: Duration }[] = [];
  let disposed = 0;

  t.mock.method(WorkflowStreamClient, "fromWithinActivity", (options: { batchInterval: Duration }) => {
    opened.push(options);
    return {
      topic: () => ({
        publish(envelope: AgentEvent) {
          envelopes.push(envelope);
          events.push(envelope.event);
        },
      }),
      [Symbol.asyncDispose]: async () => {
        disposed += 1;
      },
    };
  });

  return { envelopes, events, opened, disposed: () => disposed };
}
