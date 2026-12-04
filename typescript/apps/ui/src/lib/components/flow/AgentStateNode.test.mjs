// ABOUTME: The graph's result box tails text only while it streams. It used to tail every
// change, so a finished, deeply nested reply opened on its last lines — a staircase of closing
// braces — instead of on what the handler said.
// Also the card's anatomy: a glyph only where it is the state, the status as a word rather
// than a box, and an empty reply said in words rather than drawn as an empty box.

import assert from "node:assert/strict";
import { render } from "svelte/server";
import { describe, it, vi } from "vitest";

import AgentStateNode, {
  resultScrollTop,
  setNameFilterToggler,
  setFoldDriller,
  setNodeOpener
} from "./AgentStateNode.svelte";
import AgentWorkflowNode from "./AgentWorkflowNode.svelte";
import { buildAgentGraph } from "$lib/state/flowProjection.ts";
import { foldLegend, foldRuns, foldStatusCounts } from "$lib/state/foldRuns.ts";

/* Handle reads a live SvelteFlow canvas from context; nothing here needs one, so it is stubbed,
   keeping the props it was given for the port checks. */
const handles = vi.hoisted(() => []);
vi.mock("@xyflow/svelte", () => ({
  Handle: (_renderer, props) => handles.push(props),
  Position: { Left: "left", Right: "right", Top: "top", Bottom: "bottom" }
}));

function card(data, { opener = false } = {}) {
  const Component = opener
    ? (...args) => {
        setNodeOpener(() => {});
        return AgentStateNode(...args);
      }
    : AgentStateNode;
  return render(Component, { props: { id: "input", data } }).body;
}

function head(html, name) {
  const match = html.match(new RegExp(`class="${name}\\b[^"]*"([\\s\\S]*?)(?:class="(body|workflow-title-group|actions)\\b|</div>)`));
  assert.ok(match, `no ${name} in the rendered card`);
  return match[1];
}

const svgCount = (html) => (html.match(/<svg\b/g) ?? []).length;

describe("the result box", () => {
  const box = { scrollHeight: 900 };

  it("opens a finished reply at its top", () => {
    assert.equal(resultScrollTop(box, false, true), 0);
  });

  it("follows a stream's tail while the reader is at the end", () => {
    assert.equal(resultScrollTop(box, true, true), 900);
  });

  it("leaves a reader who scrolled back mid-stream where they are", () => {
    assert.equal(resultScrollTop(box, true, false), null);
  });
});

describe("a card's header carries no decoration", () => {
  // The Input card wore "⊙ TURN 4": a glyph that said nothing, in a box that looked
  // pressable. Glyphs are for state a reader acts on, so an idle card has none.
  it("draws no glyph for a state that is only a label", () => {
    const html = card({ tone: "neutral", title: "Input", state: "turn 4", subtitle: "user message", detail: "hi" });
    assert.equal(svgCount(head(html, "head")), 0);
  });

  it("leads the title with one glyph where the glyph is the state", () => {
    for (const state of ["awaiting approval", "done", "failed", "running"]) {
      const header = head(card({ tone: "tool", title: "run_script", state, detail: "" }), "head");
      assert.equal(svgCount(header), 1, state);
      assert.ok(header.indexOf("<svg") < header.indexOf("run_script"), `${state}: the glyph must come before the title`);
      assert.equal(svgCount(header.slice(header.indexOf("run_script"))), 0, `${state}: the status word carries no glyph`);
    }
  });

  it("keeps an idle runtime group neutral and its header to words", () => {
    const html = render(AgentWorkflowNode, {
      props: { data: { tone: "agent", title: "Agent runtime", state: "idle", subtitle: "model calls" } }
    }).body;
    // Green means something finished; a runtime waiting for its first message has not.
    assert.match(html, /class="workflow-boundary[^"]*\bstatus-neutral\b/);
    assert.equal(svgCount(head(html, "workflow-head")), 0);
  });
});

describe("a runtime boundary whose detail is missing", () => {
  // The reason lived in a hover tip on a span nothing could focus, so a keyboard, a
  // touch screen and a screen reader never got it.
  it("says why on the card itself, not in a tip", () => {
    const reason = "Stalled without delivering its turn";
    const html = render(AgentWorkflowNode, {
      props: { data: { tone: "neutral", title: "task subagent runtime", state: "closed", reason } }
    }).body;
    assert.match(html, new RegExp(`class="workflow-reason[^"]*"[^>]*>${reason}<`));
    assert.doesNotMatch(html, /data-tip="[^"]*Stalled/);
    assert.match(html, /class="workflow-boundary[^"]*\bstatus-neutral\b/, "closed is neutral, not red");
  });
});

describe("a status is a word, not a control", () => {
  // A hairline box means "press me" (typescript/apps/ui/AGENTS.md); the band already carries the tone.
  it("renders the status as a quiet, non-interactive chip", () => {
    const status = head(card({ tone: "neutral", title: "Input", state: "turn 4" }), "head");
    assert.match(status, /<span [^>]*class="chip\b[^"]*\bquiet\b/);
    assert.doesNotMatch(status, /\bfilled\b|\binteractive\b|<button/);
  });

  it("omits the body tray when a running card has no body content yet", () => {
    const html = card({ tone: "model", variant: "model", title: "gpt-5.4-mini", state: "running" });
    assert.match(html, /class="state-node\b[^"]*\bhead-only\b/);
    assert.doesNotMatch(html, /class="body\b/);
  });
});

describe("the card's ports", () => {
  it("light only the handles an edge uses, in its color, and none can be grabbed or announced", () => {
    handles.length = 0;
    card({ tone: "tool", title: "run_script", state: "awaiting", ports: { "target-left": "var(--live)" } });
    assert.equal(handles.length, 6, "three target and three source handles");
    for (const props of handles) {
      assert.equal(props.isConnectable, false, props.id);
      assert.equal(props["aria-hidden"], true, props.id);
      const lit = props.id === "target-left";
      assert.equal(props.class, lit ? "node-handle port" : "node-handle", props.id);
      assert.equal(props.style, lit ? "--port-color: var(--live)" : undefined, props.id);
    }
  });

  /* Edges end at the layout's height; a thought opened or still streaming grows the card past it,
     and a port at 50% of the grown card slid off its edge. */
  it("sit where the layout's height puts the edge's end, not where the card grew to", () => {
    handles.length = 0;
    void render(AgentStateNode, {
      props: { id: "input", data: { tone: "tool", title: "run_script", state: "awaiting", ports: { "source-right": "var(--live)" } }, height: 174 }
    }).body;
    const style = (id) => handles.find((props) => props.id === id)?.style;
    assert.equal(style("source-right"), "top: 87px; --port-color: var(--live)");
    assert.equal(style("target-bottom"), "top: 174px; bottom: auto");
    assert.equal(style("target-top"), undefined, "the top edge is where the card starts either way");
  });
});

describe("a long title", () => {
  it("is offered whole in a tip", () => {
    const title = `fetch_krakow_emea_shared_services_export_${"with_retries_".repeat(8)}`;
    assert.match(card({ tone: "tool", title, state: "awaiting" }), new RegExp(`data-tip="${title}"`));
  });

  /* Names that share a long prefix differ at the end, so the end is what stays. */
  it("gives way in the middle, keeping its end", () => {
    const title = "mcp__github-enterprise-cloud__list_pull_request_review_comments";
    const html = card({ tone: "tool", title, state: "done" });
    assert.match(html, /class="title-stem[^"]*">mcp__github-enterprise-cloud__list_pull_request_r<\/span>/);
    assert.match(html, /class="title-tail[^"]*">eview_comments<\/span>/);
    assert.doesNotMatch(card({ tone: "tool", title: "read_file", state: "done" }), /title-tail/, "a short title stays whole");
  });
});

describe("an empty reply", () => {
  // An empty bordered scroller read as a broken textarea.
  it("says so in muted text instead of drawing an empty box", () => {
    const html = card({ tone: "neutral", title: "Output", state: "idle", detail: "" });
    assert.match(html, /class="result-empty[^"]*">No result yet</);
    assert.doesNotMatch(html, /result-body/);
  });
});

describe("a reply on the Output card", () => {
  const frame = (event, data) => ({ event, data: { type: event, ...data } });
  const outputCard = (frames) => {
    const node = buildAgentGraph([frame("turn_started", { user_message: "weather?", turn_number: 1 }), ...frames]).nodes.find(
      (n) => n.id === "output"
    );
    assert.ok(node, "the fixture should produce an Output node");
    return card(node.data);
  };

  // It showed "- **Berlin**: 72°F" with its asterisks, where the chat drew a list.
  it("is drawn by the chat's markdown renderer when it is prose", () => {
    const text = "- **Berlin**: 72°F\n- `Paris`: 68°F\n\n<script>alert(1)</script>";
    const html = outputCard([frame("reply_delta", { text }), frame("message_handler_end", { output: { text } })]);
    assert.match(html, /class="markdown-message/);
    assert.match(html, /<ul>[\s\S]*<strong>Berlin<\/strong>/);
    assert.match(html, /<code>Paris<\/code>/);
    assert.doesNotMatch(html, /<script/);
    assert.match(html, /&lt;script>alert\(1\)&lt;\/script>|&lt;script&gt;/);
  });

  it("stays a plain preview when the handler returned data", () => {
    const output = { city: "Berlin", note: "**not markdown**" };
    const html = outputCard([frame("reply_delta", { text: JSON.stringify(output) }), frame("message_handler_end", { output })]);
    assert.doesNotMatch(html, /markdown-message|<strong>/);
    assert.match(html, /&quot;city&quot;: &quot;Berlin&quot;|"city": "Berlin"/);
  });
});

describe("a card's actions", () => {
  it("are named icon buttons, present only where the canvas can open the card", () => {
    const data = { tone: "neutral", title: "Input", state: "turn 4", detail: "hi" };
    assert.doesNotMatch(card(data), /icon-button/);
    const html = card(data, { opener: true });
    assert.match(html, /<button[^>]*aria-label="Open Input details"[^>]*data-tip="Open details"/);
  });
});

describe("a folded calls card", () => {
  const calls = [
    { id: "j-1", name: "jev-latest", batch: 1, state: "finished", inputTokens: 100, outputTokens: 5 },
    { id: "j-2", name: "jev-latest", batch: 1, state: "finished", inputTokens: 100, outputTokens: 5 },
    { id: "c-1", name: "claude-sonnet-5-5", batch: 2, state: "finished", inputTokens: 900, outputTokens: 40 },
    { id: "g-1", name: "gpt-5.5", batch: 3, state: "finished", inputTokens: 50, outputTokens: 2 },
    { id: "m-1", name: "gemini-3.5", batch: 4, state: "finished", inputTokens: 70, outputTokens: 3 }
  ];

  function foldedCard(data, { hidden = new Set(), toggle = () => {}, drill = () => {} } = {}) {
    const Component = (...args) => {
      setNameFilterToggler(toggle);
      setFoldDriller(drill);
      return AgentStateNode(...args);
    };
    return render(Component, {
      props: {
        id: "mi-summary",
        data: {
          tone: "neutral",
          variant: "model",
          title: "Model calls",
          state: "finished",
          legend: foldLegend(calls, hidden),
          runs: foldRuns(calls, hidden),
          statusCounts: foldStatusCounts(calls),
          drillPath: ["mi-summary"],
          rowDrill: "run",
          ...data
        }
      }
    }).body;
  }

  /* Two pills and a "+3" hid which models ran; every one is listed, each a filter toggle. */
  it("lists every model in the legend, each a pressed toggle", () => {
    const html = foldedCard({});
    for (const name of ["jev-latest", "claude-sonnet-5-5", "gpt-5.5", "gemini-3.5"]) {
      assert.match(html, new RegExp(`aria-pressed="true"[^>]*aria-label="Hide ${name}`));
    }
    assert.doesNotMatch(html, />\+\d+</, "no +N stands in for names");
    assert.match(html, /aria-label="Open 5 model calls as the flow"/);
  });

  /* A list of rows read like the Logs pane and took a click to reach. The strip is a TanStack
     chart: one keyboard stop, a segment per run in order, hover tooltips and Enter or click
     opening the run, all owned by the chart. */
  const segmentKeys = (html, mark) =>
    [...html.matchAll(new RegExp(`data-ts-key="${mark}:[^"]*:([^":]+)"`, "g"))].map((match) => match[1]);

  it("draws the runs as a strip in the order they ran, one keyboard stop for the chart", () => {
    const html = foldedCard({});
    assert.doesNotMatch(html, /aria-expanded/, "nothing to expand: the order is on the card");
    assert.match(html, /<svg[^>]*role="img"[^>]*aria-label="5 model calls, in the order they ran"[^>]*tabindex="0"/);
    assert.deepEqual(segmentKeys(html, "runs-done"), ["j-1", "c-1", "g-1", "m-1"], "a segment per run, the parallel pair as one");
  });

  /* 73 batches drew 73 four-pixel slivers: a barcode nobody could read or press. */
  it("merges neighbors past 24 segments, in order, so the strip stays readable", () => {
    const many = Array.from({ length: 60 }, (_, i) => ({
      id: `r-${i}`,
      name: i % 2 ? "claude" : "jev",
      batch: i,
      state: i === 41 ? "failed" : "finished"
    }));
    const html = foldedCard({ legend: foldLegend(many), runs: foldRuns(many), statusCounts: foldStatusCounts(many) });
    const segments = [...html.matchAll(/data-ts-key="runs-(\w+):[^"]*"/g)].map((match) => match[1]);
    assert.ok(segments.length <= 24, `got ${segments.length} segments`);
    assert.equal(segments.filter((status) => status === "failed").length, 1, "a merged segment still shows its failure");
  });

  it("marks a hidden model's run in its place in the strip", () => {
    const html = foldedCard({}, { hidden: new Set(["claude-sonnet-5-5"]) });
    assert.match(html, /aria-pressed="false"[^>]*aria-label="Show claude-sonnet-5-5/);
    assert.deepEqual(segmentKeys(html, "runs-hidden"), ["hidden-c-1"], "the hidden run keeps its place as a marker");
    assert.deepEqual(segmentKeys(html, "runs-done"), ["j-1", "g-1", "m-1"]);
    assert.match(html, />1 hidden</, "the count line says how many calls are hidden");
  });

  /* Settled history stays small: status and strip, names on the strip where they fit, in the
     drill-in and in the filter menu. */
  it("draws a settled fold as its status and strip, naming segments that fit", () => {
    const html = foldedCard({ compact: true, nodeWidth: 360 });
    assert.doesNotMatch(html, /class="fold-legend/);
    assert.match(html, /<text[^>]*data-ts-key="labels:[^"]*j-1"[^>]*>jev-latest<\/text>/, "a wide segment names its model");
  });

  /* "4 tool calls" over a "get_pull_request ×4" pill said the count twice and cut the name. */
  it("titles a one-tool fold by the tool, with its status under it and no legend or strip", () => {
    const tools = ["t-1", "t-2"].map((id) => ({ id, name: "get_pull_request", batch: 1, state: "running" }));
    const html = foldedCard({
      tone: "tool",
      variant: "tool",
      title: "get_pull_request",
      state: "running",
      legend: foldLegend(tools),
      runs: foldRuns(tools),
      statusCounts: foldStatusCounts(tools)
    });
    assert.match(html, /class="title\b[^"]*"[^>]*>get_pull_request</);
    assert.match(html, /class="fold-status[^"]*"[^>]*data-tip="2 get_pull_request calls"/);
    assert.match(html, />2 running</, "the count says how the calls stand, not only how many");
    assert.match(html, /class="[^"]*\btool-mark\b/);
    assert.doesNotMatch(html, /class="fold-legend|class="run-strip/, "one run has nothing to order");
  });
});
