import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { after, before, it } from "node:test";
import { fileURLToPath } from "node:url";
import { Client, Connection } from "@temporalio/client";
import { NativeConnection, Worker } from "@temporalio/worker";
import { AgentClient } from "../src/agent-client.ts";
import { AgentKitPlugin, toolActivity } from "../src/index.ts";
import { retryModel, retryTool } from "./scopes-activities.ts";
import { probeTool } from "./scopes-fixtures.ts";
import { collect, startServer } from "./support.ts";

const taskQueue = `scopes-${randomUUID()}`;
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
    workflowsPath: fileURLToPath(new URL("./scopes-fixtures.js", import.meta.url)),
    activities: { retryModel },
    plugins: [new AgentKitPlugin({ tools: [toolActivity(probeTool, retryTool)] })],
  });
  const running = worker.run();
  cleanup.push(async () => {
    worker.shutdown();
    await running;
  });
});

async function probe(text: string) {
  const workflowId = randomUUID();
  const handle = await client.workflow.start("ScopeAgent", { workflowId, taskQueue, args: [{}] });
  try {
    await new AgentClient(client, workflowId).submitMessage("probe", { text });
    return (await collect(client, workflowId)).map(({ event }) => event);
  } finally {
    await handle.terminate();
  }
}

it("model interaction ID survives an activity retry", async () => {
  const events = await probe("model_retry");
  const starts = events.filter((event) => event.type === "model_interaction_started");

  assert.equal(starts.length, 2);
  assert.equal(starts[0]!.model_interaction_id, starts[1]!.model_interaction_id);
});

it("tool ID survives an activity retry", async () => {
  const events = await probe("tool_retry");
  const ids = events.filter((event) => event.type === "tool_start").map((event) => event.tool_id);

  assert.equal(ids.length, 2);
  assert.equal(ids[0], ids[1]);
});

it("a standalone tool parents the tool it calls directly", async () => {
  const events = await probe("nested_tools");
  const [outer, inner] = events.filter((event) => event.type === "tool_start");

  assert.ok(outer && inner);
  assert.equal(outer.parent, null);
  assert.deepEqual(inner.parent, { tool_id: outer.tool_id });
});

it("a ReAct loop parents each tool to its model interaction", async () => {
  const events = await probe("react_loop");
  const models = events.filter((event) => event.type === "model_interaction_started");
  const tools = events.filter((event) => event.type === "tool_start");

  assert.equal(models.length, 2);
  assert.deepEqual(
    tools.map((tool) => tool.parent),
    models.map(({ model_interaction_id }) => ({ model_interaction_id })),
  );
});

it("a standalone tool parents the model interactions in its ReAct loop", async () => {
  const events = await probe("standalone_tool");
  const standalone = events.find((event) => event.type === "tool_start");
  const models = events.filter((event) => event.type === "model_interaction_started");

  assert.ok(standalone);
  const parent = { tool_id: standalone.tool_id };
  assert.deepEqual(models.map((model) => model.parent), [parent, parent]);
});
