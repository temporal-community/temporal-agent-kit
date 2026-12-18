import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { after, before, describe, it } from "node:test";
import { fileURLToPath } from "node:url";
import type { AgentEvent } from "@temporalio/agent-kit/agent-protocol";
import { Client, Connection } from "@temporalio/client";
import { NativeConnection, Worker, type WorkerOptions } from "@temporalio/worker";
import { AgentKitPlugin } from "../src/plugin.ts";
import { collect, one, replyText, send, startServer } from "./support.ts";

function assertLineage(events: AgentEvent[], refereed: boolean) {
  one(events, "message_handler_start");
  one(events, "message_handler_end");
  const handler = events.find((e) => e.event.type === "message_handler_start")!;
  assert.ok(handler.message_id);
  assert.ok(replyText(events));
  if (!refereed) assert.match(replyText(events), /^Red rolled [1-6]\. Blue rolled [1-6]\./);

  for (const { event, turn_id, message_id } of events) {
    if (
      event.type === "message_handler_end" ||
      event.type === "model_interaction_started" ||
      event.type === "model_interaction_ended" ||
      event.type === "tool_requested" ||
      event.type === "tool_start" ||
      event.type === "tool_end"
    ) {
      assert.equal(turn_id, handler.turn_id);
      assert.equal(message_id, handler.message_id);
    }
  }

  const items = events.map((e) => e.event);
  const starts = items.filter((e) => e.type === "model_interaction_started");
  const ends = items.filter((e) => e.type === "model_interaction_ended");
  const models = new Map(starts.map((e) => [e.model_interaction_id, e.model]));
  assert.equal(models.size, refereed ? 2 : 4);
  assert.equal(starts.length, models.size);
  assert.equal(ends.length, models.size);
  assert.ok(starts.every((e) => e.parent === null));
  assert.deepEqual(new Map(ends.map((e) => [e.model_interaction_id, e.model])), models);

  const requests = items.filter((e) => e.type === "tool_requested");
  const tools = items.filter((e) => e.type === "tool_start");
  const results = items.filter((e) => e.type === "tool_end");
  assert.deepEqual(
    requests.map((e) => e.tool_name).sort(),
    refereed ? ["roll_blue", "roll_red"] : ["roll_die", "roll_die"],
  );
  assert.equal(new Set(requests.map((e) => e.tool_id)).size, 2);
  assert.equal(tools.length, 2);
  assert.equal(results.length, 2);
  const parents = new Set(requests.map((e) => e.parent.model_interaction_id));
  assert.equal(parents.size, refereed ? 1 : 2);
  for (const parent of parents) assert.ok(models.has(parent));

  for (const request of requests) {
    const tool = tools.find((e) => e.tool_id === request.tool_id);
    const result = results.find((e) => e.tool_id === request.tool_id);
    assert.ok(tool && result);
    assert.equal(tool.tool_name, request.tool_name);
    assert.equal(result.tool_name, request.tool_name);
    assert.deepEqual(tool.parent, request.parent);
    const roll = result.tool_output;
    assert.ok(typeof roll === "number" && Number.isInteger(roll) && roll >= 1 && roll <= 6);
  }
}

type Plugin = NonNullable<WorkerOptions["plugins"]>[number];

export function lineageTests(url: string, plugin: (live: boolean) => Plugin) {
  const live = process.env.DICE_LIVE === "1";
  describe(`model and tool lineage (${live ? "live" : "mock"})`, () => {
    const taskQueue = `dice-${randomUUID()}`;
    let client: Client;
    const cleanup: (() => Promise<unknown>)[] = [];

    after(async () => {
      for (const close of cleanup.reverse()) await close();
    });

    before(async () => {
      const server = await startServer();
      cleanup.push(() => server.teardown());

      const native = await NativeConnection.connect({ address: server.address });
      cleanup.push(() => native.close());

      const connection = await Connection.connect({ address: server.address });
      cleanup.push(() => connection.close());

      client = new Client({ connection, namespace: server.namespace });
      const worker = await Worker.create({
        connection: native,
        namespace: server.namespace,
        taskQueue,
        workflowsPath: fileURLToPath(new URL("./lineage-workflow.js", url)),
        plugins: [plugin(live), new AgentKitPlugin()],
      });
      const running = worker.run();
      cleanup.push(async () => {
        worker.shutdown();
        await running;
      });
    });

    for (const game of ["DiceGame1", "DiceGame2"]) {
      it(game, { timeout: live ? 120_000 : 30_000 }, async () => {
        const refereed = game === "DiceGame2";
        const workflowId = `${game}-${randomUUID()}`;
        const handle = await client.workflow.start(game, {
          workflowId,
          taskQueue,
          args: [{}, { live }],
        });
        try {
          await send(handle, "play", {
            text: refereed ? "Play a dice match between Red and Blue." : "Roll!",
          });
          assertLineage(await collect(client, workflowId), refereed);
        } finally {
          await handle.terminate("test finished");
        }
      });
    }
  });
}
