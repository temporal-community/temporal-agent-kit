import type {
  CallbackResultRequest,
  CallbackResultResponse,
  AgentInterfaceFunction,
  AgentStatusResponse,
  AgentRegistration,
  AgentRegistryResponse,
  AgentSseFrame,
  ChatRequest,
  CreateSessionRequest,
  CreateSessionResponse,
  EvalRunDetail,
  EvalRunSummary,
  EvalRunsPage,
  EvalSuitesResponse,
  ExperimentDetail,
  ExperimentEventFrame,
  ExperimentRun,
  ExperimentRunsPage,
  FileChunk,
  FileViewRequest,
  OKFGraph,
  OKFGraphRequest,
  RegisterAgentsResponse,
  Session,
  SessionsPage,
  StartEvalRunRequest,
  StartExperimentRequest,
  StopExperimentAck,
  SubmitMessageResponse,
  ToolApprovalRequest,
  ToolApprovalResponse,
  WorkflowExecutionState,
  WorkflowId
} from "./types";

export interface AgentApi {
  listAgents(): Promise<AgentRegistryResponse>;
  /** Register every agent, or none: a key registered again is replaced and made active. */
  registerAgents(agents: AgentRegistration[]): Promise<RegisterAgentsResponse>;
  /** The agent as it was registered, which registers it again when sent back. */
  agentRegistration(key: string): Promise<AgentRegistration>;
  /** Stop the agent from starting new sessions. Its sessions stay listed and usable. */
  retireAgent(key: string): Promise<void>;
  /** Remove the agent from the registry. Its sessions leave the session list. */
  deleteAgent(key: string): Promise<void>;
  /** One page of sessions, newest first: the first without a token, else the one it names. */
  listSessions(pageToken?: string): Promise<SessionsPage>;
  /** One session by id, wherever it falls in the list; null when there is no such session. */
  getSession(sessionId: WorkflowId): Promise<Session | null>;
  createSession(request: CreateSessionRequest): Promise<CreateSessionResponse>;
  workflowStatus(workflowId: WorkflowId): Promise<WorkflowExecutionState>;
  agentInterface(sessionId: WorkflowId): Promise<AgentInterfaceFunction[]>;
  agentStatus(sessionId: WorkflowId): Promise<AgentStatusResponse>;
  /**
   * Stop an agent via the harness `close` signal: it winds down its turn loop, drains
   * in-flight work, and auto-denies pending approvals/callbacks. This is a first-class
   * control-plane action, not a message — it is deliberately NOT an agent handler, so it
   * works on any agent regardless of what it accepts.
   */
  closeSession(sessionId: WorkflowId): Promise<void>;
  attach(sessionId: WorkflowId, fromOffset?: number, signal?: AbortSignal): AsyncIterable<AgentSseFrame>;
  submitMessage(request: ChatRequest, signal?: AbortSignal): Promise<SubmitMessageResponse>;
  chat(request: ChatRequest, signal?: AbortSignal): AsyncIterable<AgentSseFrame>;
  approve(request: ToolApprovalRequest): Promise<ToolApprovalResponse>;
  provideCallbackResult(request: CallbackResultRequest): Promise<CallbackResultResponse>;
  /**
   * One page of a file in an activity-backed Code Mode mount, read from its store as it is
   * NOW: not as it was at any point in the session. Runs outside the agent's workflow.
   */
  viewFile(request: FileViewRequest): Promise<FileChunk>;
  /** An OKF bundle mount's whole graph, walked from its store as it is now. */
  okfGraph(request: OKFGraphRequest): Promise<OKFGraph>;
  /** The registered eval suites, each with its evaluators. */
  listEvalSuites(): Promise<EvalSuitesResponse>;
  /** Register every eval suite, or none; each schema is required. Returns those registered. */
  registerEvalSuites(suites: AgentRegistration[]): Promise<EvalSuitesResponse>;
  /** The eval suite as it was registered, so registering it again restores it. */
  evalSuiteRegistration(key: string): Promise<AgentRegistration>;
  /** Stop a suite starting new runs; its runs stay listed. */
  retireEvalSuite(key: string): Promise<void>;
  /** Remove a suite from the registry; its runs leave the run list. */
  deleteEvalSuite(key: string): Promise<void>;
  /** Start a suite on one turn of a session; the run lists as running until it returns. */
  startEvalRun(request: StartEvalRunRequest): Promise<EvalRunSummary>;
  /** One page of eval runs, newest first, whoever started them: the first page without a
      token, else the one it names. */
  listEvalRuns(options?: { pageToken?: string }): Promise<EvalRunsPage>;
  /** One run with its result or failure; null when it is not a run of a registered suite. */
  getEvalRun(workflowId: WorkflowId, runId?: string): Promise<EvalRunDetail | null>;
  /** Start an experiment: every task with every variant, repeated, each trial scored by a suite. */
  startExperiment(request: StartExperimentRequest): Promise<ExperimentRun>;
  /** One page of experiments, newest first. */
  listExperiments(options?: { pageToken?: string }): Promise<ExperimentRunsPage>;
  /** One experiment with its input and result or failure; null when it is not one of this
      server's experiments. */
  getExperiment(workflowId: WorkflowId, runId?: string): Promise<ExperimentDetail | null>;
  /** The experiment's events from `fromOffset` on: a running one's follow it until it ends, a
      closed one's replay what was retained and end. */
  experimentEvents(workflowId: WorkflowId, fromOffset?: number, signal?: AbortSignal): AsyncIterable<ExperimentEventFrame>;
  /** Stop a running experiment: no further trial starts and the trials running are cancelled.
      Rejects with `experiment_not_running` when it has already closed. */
  stopExperiment(workflowId: WorkflowId, reason: string | null): Promise<StopExperimentAck>;
}
