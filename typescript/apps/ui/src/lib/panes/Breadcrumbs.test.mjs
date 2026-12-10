// ABOUTME: Asserts the top bar's trail: Temporal Agent Kit, then the place, then the open session's
// or eval run's ID. On Home both places are offered; in a place the segment switches to the other.

import assert from "node:assert/strict";
import { render } from "svelte/server";
import { describe, it } from "vitest";

import Breadcrumbs from "./Breadcrumbs.svelte";

const html = (props) => render(Breadcrumbs, { props: { onPlace() {}, ...props } }).body;

describe("the breadcrumbs", () => {
  it("offers both places from Home, and marks Home as where the reader is", () => {
    const body = html({ place: "home" });
    assert.match(body, /aria-current="page"[^>]*>\s*Temporal Agent Kit/);
    assert.match(body, />agents<\/button>[\s\S]*>evals<\/button>/);
    assert.doesNotMatch(body, /role="menu"/, "nothing to switch from on Home");
  });

  it("names the place, with a menu of both, and the open thing by its ID", () => {
    const body = html({ place: "evals", openId: "eval-1234" });
    assert.match(body, /class="crumb crumb-place[^"]*"[^>]*aria-haspopup="menu"[\s\S]*?evals/);
    assert.match(body, /role="menuitemradio" aria-checked="false"[^>]*>agents<\/button>[\s\S]*role="menuitemradio" aria-checked="true"[^>]*>evals<\/button>/);
    assert.match(body, /class="crumb crumb-id mono[^"]*" aria-current="page"[^>]*>eval-1234<\/span>/);
  });

  it("marks the place as current when nothing is open in it", () => {
    const body = html({ place: "agents" });
    assert.match(body, /class="crumb crumb-place[^"]*"[^>]*aria-current="page"/);
    assert.doesNotMatch(body, /crumb-id/);
  });
});
