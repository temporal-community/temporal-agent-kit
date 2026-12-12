// ABOUTME: Asserts the top bar's trail: Temporal Agent Kit, then the place, then its section, then the
// open thing's ID. On Home both places are offered; in a place each menu segment switches siblings.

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

  const sections = {
    current: "experiments",
    options: [
      { id: "runs", label: "eval runs" },
      { id: "experiments", label: "experiments" }
    ],
    tip: "Switch between eval runs and experiments",
    onSection() {}
  };

  it("names the place's section after it, with a menu of its sections, before the open ID", () => {
    const body = html({ place: "evals", sections, openId: "experiment-1" });
    assert.match(body, />evals<svg[\s\S]*?class="crumb crumb-place crumb-section[^"]*"[^>]*aria-haspopup="menu"[^>]*>experiments<svg[\s\S]*?crumb-id/);
    assert.match(body, /role="menuitemradio" aria-checked="false"[^>]*>eval runs<\/button>[\s\S]*?role="menuitemradio" aria-checked="true"[^>]*>experiments<\/button>/);
    assert.doesNotMatch(body, /class="crumb crumb-place"[^>]*aria-current="page"/, "the place is not where the reader is");
  });

  it("marks the section as current when nothing is open in it", () => {
    const body = html({ place: "evals", sections });
    assert.match(body, /class="crumb crumb-place crumb-section[^"]*"[^>]*aria-current="page"/);
    assert.doesNotMatch(body, /crumb-id/);
  });

  it("offers every section as a link on the place's landing, which is where the reader is", () => {
    const body = html({ place: "evals", sections: { ...sections, current: null } });
    assert.match(body, /class="crumb crumb-place[^"]*"[^>]*aria-current="page"[^>]*>evals<svg/);
    assert.match(body, /class="crumb crumb-section[^"]*">eval runs<\/button>[\s\S]*?·[\s\S]*?class="crumb crumb-section[^"]*">experiments<\/button>/);
    assert.doesNotMatch(body, /s1-sections/, "no section menu on the landing");
  });
});
