import { AsyncLocalStorage, getRandomStream } from "@temporalio/workflow";
import {
  isToolRef,
  type ModelInteractionRef,
  type ModelInteractionScope as ModelInteractionScopeData,
  type Scope,
  type ToolRef,
  type ToolScope as ToolScopeData,
} from "./stream-context.ts";

export class ToolScope {
  scope: ToolScopeData;

  constructor(parent: ToolRef | ModelInteractionRef | null) {
    this.scope = { parent, current: null };
  }

  static get(): ToolScopeData {
    return activeToolScope().scope;
  }
}

export class ModelInteractionScope {
  scope: ModelInteractionScopeData;

  constructor(parent: ToolRef | null) {
    this.scope = { parent, current: null };
  }

  static get(): ModelInteractionScopeData {
    return activeModelInteractionScope().scope;
  }
}

const scopeStore = new AsyncLocalStorage<ToolScope | ModelInteractionScope>();

export function currentScope(): Scope | null {
  return scopeStore.getStore()?.scope ?? null;
}

export function inToolScope(): boolean {
  return scopeStore.getStore() instanceof ToolScope;
}

export function runWithScope<T>(
  scopeType: typeof ToolScope | typeof ModelInteractionScope,
  work: () => T,
  parent = currentScope()?.current ?? null,
): T {
  if (scopeType === ToolScope) return scopeStore.run(new ToolScope(parent), work);

  if (parent !== null && !isToolRef(parent))
    throw new Error("a model loop's scope cannot open inside a model interaction");

  return scopeStore.run(new ModelInteractionScope(parent), work);
}

function activeToolScope(): ToolScope {
  const state = scopeStore.getStore();
  if (!(state instanceof ToolScope))
    throw new Error("no current tool — ToolScope.get() requires a tool scope");

  return state;
}

function activeModelInteractionScope(): ModelInteractionScope {
  const state = scopeStore.getStore();
  if (!(state instanceof ModelInteractionScope))
    throw new Error("no current model interaction scope — use reactLoop() inside a tool");

  return state;
}

export function prepareTool(toolId: string): void {
  const state = activeToolScope();
  state.scope = {
    ...state.scope,
    current: { tool_id: toolId },
  };
}

export function prepareModelInteraction(modelInteractionId?: string): void {
  const state = activeModelInteractionScope();

  state.scope = {
    ...state.scope,
    current: {
      model_interaction_id:
        modelInteractionId ?? getRandomStream("agent-kit.model-interaction").uuid4(),
    },
  };
}

export function reactLoop<This, Args extends unknown[], Result>(
  work: (this: This, ...args: Args) => Result,
): (this: This, ...args: Args) => Result {
  return function (this: This, ...args: Args) {
    return runWithScope(ModelInteractionScope, () => work.apply(this, args));
  };
}

export function modelInteraction<This, Args extends unknown[], Result>(
  work: (this: This, ...args: Args) => Result,
  { newScope = false }: { newScope?: boolean } = {},
): (this: This, ...args: Args) => Result {
  return function (this: This, ...args: Args) {
    const invoke = () => {
      prepareModelInteraction();
      return work.apply(this, args);
    };

    return newScope ? runWithScope(ModelInteractionScope, invoke) : invoke();
  };
}
