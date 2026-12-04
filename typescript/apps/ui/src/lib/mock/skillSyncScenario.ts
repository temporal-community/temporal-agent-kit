import type { AgentDescriptor, AgentInterfaceFunction, AgentSseFrame, Session } from "$lib/api/types";
import type { MockScenario } from "./scenarios";

/** Dev-tools listing for the captured skill-sync SSE; loaded async in main.ts. */
export const SKILL_SYNC_LISTING = {
  name: "skillsync",
  label: "Skill-sync capture",
  group: "Agents",
  variants: { settled: "Settled", live: "Live" }
} as const;

export const SKILL_SYNC_DEFAULT_SRC = "/fixtures/skill-sync-session.sse";

const agents: AgentDescriptor[] = [
  {
    key: "skill-sync",
    workflow_type: "SkillSyncAgent",
    task_queue: "skill-sync",
    label: "Skill sync",
    description: "Finds skill-update topics from recent PRs across Temporal repos.",
    worker: {
      status: "ready",
      task_queue: "skill-sync",
      poller_count: 1,
      last_seen: 1_796_246_861,
      error: null
    }
  }
];

const agentInterface: AgentInterfaceFunction[] = [
  {
    name: "generate_topics",
    description: "Scan public Temporal repos for skill-update topics since a date.",
    parameters: {
      type: "object",
      properties: {
        skill_repo: { type: "string", title: "Skill repo" },
        since: { type: "string", title: "Since" }
      },
      required: ["skill_repo", "since"]
    },
    output: {
      type: "object",
      properties: {
        topics: { type: "array", title: "Topics" }
      }
    },
    mid_turn: "enqueue",
    model_callable: true
  }
];

const sessions: Session[] = [
  {
    workflow_id: "agent-session-skill-sync",
    created_at: 1_796_246_861,
    label: "Skill sync",
    agent_workflow_type: "SkillSyncAgent",
    title: "generate_topics · temporalio/skill-temporal-developer since 2026-11-24",
    /* Keep it open so the console attaches and replays the capture; a closed session
       never opens a stream. */
    execution_status: "RUNNING",
    closed: false
  }
];

/** Build a mock scenario from a captured skill-sync SSE transcript. */
export function skillSyncScenario(frames: AgentSseFrame[], variant = "settled"): MockScenario {
  const live = variant === "live";
  return {
    agents,
    sessions,
    frames,
    agentInterface,
    /* Settled: land the whole capture as a reattach backfill so the graph and logs are
       scrubbable. Live: backfill only the opening skill/repo tools, then pace the parallel
       model waves so swimlanes appear the way they did on the wire. */
    instantFrames: live ? 12 : frames.length,
    liveIntervalMs: live ? 8 : undefined
  };
}
