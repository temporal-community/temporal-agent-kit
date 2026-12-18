import { Context } from "@temporalio/activity";
import type { TurnStreamContext } from "@temporalio/agent-kit";
import { withModelInteractionPublisher } from "../src/index.ts";

export async function retryModel(context: TurnStreamContext, failFirst: boolean) {
  await withModelInteractionPublisher(context, {}, () => {
    if (failFirst && Context.current().info.attempt === 1) throw new Error("retry");
  });
}

export async function retryTool({ failFirst }: { failFirst: boolean }) {
  if (failFirst && Context.current().info.attempt === 1) throw new Error("retry");

  return "ok";
}
