import type { AgentSseFrame } from "$lib/api/types";

/** Split a captured Agent Kit SSE body into the frames the mock client streams. */
export function parseSseTranscript(text: string): AgentSseFrame[] {
  const frames: AgentSseFrame[] = [];
  let event: string | undefined;
  const dataLines: string[] = [];

  const flush = () => {
    if (event === undefined) {
      dataLines.length = 0;
      return;
    }
    const raw = dataLines.join("\n");
    dataLines.length = 0;
    if (!raw) {
      event = undefined;
      return;
    }
    const data = JSON.parse(raw) as AgentSseFrame["data"];
    frames.push({ event, data } as AgentSseFrame);
    event = undefined;
  };

  for (const line of text.split(/\r?\n/)) {
    if (line === "") {
      flush();
      continue;
    }
    if (line.startsWith(":")) continue;
    if (line.startsWith("event:")) {
      if (event !== undefined && dataLines.length > 0) flush();
      event = line.slice("event:".length).trim();
      continue;
    }
    if (line.startsWith("data:")) {
      dataLines.push(line.slice("data:".length).replace(/^ /, ""));
    }
  }
  flush();
  return frames;
}
