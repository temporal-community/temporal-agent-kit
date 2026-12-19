# Model and tool lineage

In the call diagrams, blue outlines mark tool scopes and orange outlines mark
model scopes. **Context ID** is the scope’s `current` reference. A **Set**
arrow shows which call sets it. Solid arrows show the order of events.
The loop back to **Model Interaction Start** skips over completion events: the
model can run again once the requested tools return.

Follow a dotted `parent_id` line to find the caller’s context ID. On the
event, this is a `parent` reference to a tool or model interaction, or
`null` for a standalone call.

## Tool call base cases

### Standalone tool

The tool starts without a parent. Its ID becomes the parent of any call it makes.

```mermaid
---
config:
  flowchart:
    rankSpacing: 18
    nodeSpacing: 46
    padding: 8
    subGraphTitleMargin:
      bottom: 14
---
flowchart LR
    subgraph T1["Tool scope"]
        direction BT
        T1Context["Context ID:<br/>tool_id"]
        T1Start("Tool<br/>Start") -. Set .-> T1Context
    end
    None["× No parent_id"] -.- T1
    style None fill:none,stroke:none,color:#64748b
    style T1 fill:transparent,stroke:#1971c2,stroke-width:2px
    style T1Context fill:#a5d8ff,stroke:#1971c2,color:#1e293b
    classDef default fill:#e9ecef,stroke:#343a40,color:#212529
    linkStyle 0 stroke:#1971c2,color:#1971c2,stroke-width:1.5px,stroke-dasharray:6 4
```

### Model → Tool

The model requests a tool, then finishes. When the tool starts, it still points
back to the same model interaction as the request.

```mermaid
---
config:
  block:
    padding: 10
---
block-beta
    columns 1
    block:M1
        columns 4
        block:M1Call
            columns 1
            M1Title["Model scope"]
            M1Context["Context ID:<br/>model_interaction_id"]
            space:2
            M1Start("Model Interaction<br/>Start")
            M1Next("Next interaction")
        end
        block:M1RequestColumn
            columns 1
            space:4
            M1Request("Tool Requested")
            space
        end
        block:M1EndColumn
            columns 1
            space:4
            M1End("Model Interaction<br/>End")
            space
        end
        block:T1
            columns 1
            T1Title["Tool scope"]
            T1Context["Context ID:<br/>tool_id"]
            space:2
            T1Start("Tool Start")
            T1Return("Tool returns")
        end
    end
    M1Start -. "Set" .-> M1Context
    M1Start --> M1Request
    M1Request --> M1End
    M1Request -. "parent_id" .- M1Context
    T1Start -. "Set" .-> T1Context
    T1Start -. "parent_id" .- M1Context
    M1End --> T1Start
    T1Start --> T1Return
    T1Return --> M1Next
    M1Next --> M1Start
    style M1 fill:transparent,stroke:#e67700,stroke-width:2px
    style M1Context fill:#ffd8a8,stroke:#e67700,color:#1e293b
    style M1Call fill:none,stroke:none
    style M1RequestColumn fill:none,stroke:none
    style M1EndColumn fill:none,stroke:none
    style T1 fill:transparent,stroke:#1971c2,stroke-width:2px
    style T1Context fill:#a5d8ff,stroke:#1971c2,color:#1e293b
    classDef heading fill:none,stroke:none,color:#343a40
    class M1Title,T1Title heading
    classDef event fill:#e9ecef,stroke:#343a40,color:#212529
    class M1Start,M1Request,M1End,T1Start event
    classDef loop fill:#fff,stroke:#adb5bd,color:#495057
    class M1Next,T1Return loop
```

### Tool → Tool

The outer tool calls another tool directly. The inner tool takes the outer
tool’s ID as its parent, with no model request in between.

```mermaid
---
config:
  block:
    padding: 12
---
block-beta
    columns 1
    block:T1
        columns 2
        block:T1Call
            columns 1
            T1Title["Tool scope"]
            T1Context["Context ID:<br/>tool_id"]
            space
            T1Start("Tool Start")
            space
        end
        block:T2
            columns 1
            T2Title["Tool scope"]
            T2Context["Context ID:<br/>tool_id"]
            space
            T2Start("Tool Start")
        end
    end
    T1Start -. "Set" .-> T1Context
    T2Start -. "Set" .-> T2Context
    T2Start -. "parent_id" .- T1Context
    T1Start --> T2Start
    style T1 fill:transparent,stroke:#1971c2,stroke-width:2px
    style T1Context fill:#a5d8ff,stroke:#1971c2,color:#1e293b
    style T1Call fill:none,stroke:none
    style T2 fill:transparent,stroke:#1971c2,stroke-width:2px
    style T2Context fill:#a5d8ff,stroke:#1971c2,color:#1e293b
    classDef heading fill:none,stroke:none,color:#343a40
    class T1Title,T2Title heading
    classDef event fill:#e9ecef,stroke:#343a40,color:#212529
    class T1Start,T2Start event
```

## Model call base cases

### Standalone model

The model interaction starts without a parent. Each tool it requests points
back to this interaction.

```mermaid
---
config:
  flowchart:
    rankSpacing: 18
    nodeSpacing: 46
    padding: 8
    subGraphTitleMargin:
      bottom: 14
---
flowchart LR
    subgraph M1["Model scope"]
        direction BT
        M1Context["Context ID:<br/>model_interaction_id"]
        M1Start("Model<br/>Interaction<br/>Start") -. Set .-> M1Context
    end
    None["× No parent_id"] -.- M1
    style None fill:none,stroke:none,color:#64748b
    style M1 fill:transparent,stroke:#e67700,stroke-width:2px
    style M1Context fill:#ffd8a8,stroke:#e67700,color:#1e293b
    classDef default fill:#e9ecef,stroke:#343a40,color:#212529
    linkStyle 0 stroke:#e67700,color:#e67700,stroke-width:1.5px,stroke-dasharray:6 4
```

### Tool → Model

The tool opens a model scope. The interaction gets its own ID and keeps
the calling tool as its parent.

```mermaid
---
config:
  block:
    padding: 12
---
block-beta
    columns 1
    block:T1
        columns 2
        block:T1Call
            columns 1
            T1Title["Tool scope"]
            T1Context["Context ID:<br/>tool_id"]
            space
            T1Start("Tool Start")
            space
        end
        block:M1
            columns 1
            M1Title["Model scope"]
            M1Context["Context ID:<br/>model_interaction_id"]
            space
            M1Start("Model Interaction<br/>Start")
        end
    end
    T1Start -. "Set" .-> T1Context
    M1Start -. "Set" .-> M1Context
    M1Start -. "parent_id" .- T1Context
    T1Start --> M1Start
    style T1 fill:transparent,stroke:#1971c2,stroke-width:2px
    style T1Context fill:#a5d8ff,stroke:#1971c2,color:#1e293b
    style T1Call fill:none,stroke:none
    style M1 fill:transparent,stroke:#e67700,stroke-width:2px
    style M1Context fill:#ffd8a8,stroke:#e67700,color:#1e293b
    classDef heading fill:none,stroke:none,color:#343a40
    class T1Title,M1Title heading
    classDef event fill:#e9ecef,stroke:#343a40,color:#212529
    class T1Start,M1Start event
```

## Examples with nesting and parallel calls

### Tool → Model → Tool

The model points back to the outer tool. The tool it requests points back
to the model, not to the outer tool.

```mermaid
---
config:
  block:
    padding: 5
---
block-beta
    columns 1
    block:T1
        columns 2
        block:T1Call
            columns 4
            space
            T1Title["Tool scope 1"]
            space:3
            T1Context["Context ID:<br/>tool_id"]
            space:12
            T1Start("Tool Start")
            space:5
        end
        block:M1
            columns 4
            block:M1Call
                columns 1
                M1Title["Model scope 1"]
                M1Context["Context ID:<br/>model_interaction_id"]
                space:2
                M1Start("Model Interaction<br/>Start")
                M1Next("Next interaction")
            end
            block:M1RequestColumn
                columns 1
                space:4
                M1Request("Tool Requested")
                space
            end
            block:M1EndColumn
                columns 1
                space:4
                M1End("Model Interaction<br/>End")
                space
            end
            block:T2
                columns 1
                T2Title["Tool scope 2"]
                T2Context["Context ID:<br/>tool_id"]
                space:2
                T2Start("Tool Start")
                T2Return("Tool returns")
            end
        end
    end
    T1Start -. "Set" .-> T1Context
    M1Start -. "Set" .-> M1Context
    M1Start -. "parent_id" .- T1Context
    M1Start --> M1Request
    M1Request --> M1End
    M1Request -. "parent_id" .- M1Context
    T2Start -. "Set" .-> T2Context
    T2Start -. "parent_id" .- M1Context
    M1End --> T2Start
    T2Start --> T2Return
    T2Return --> M1Next
    M1Next --> M1Start
    T1Start --> M1Start
    style T1Context fill:#a5d8ff,stroke:#1971c2,color:#1e293b
    style T1Call fill:none,stroke:none
    style T1 fill:transparent,stroke:#1971c2,stroke-width:2px
    style M1 fill:transparent,stroke:#e67700,stroke-width:2px
    style M1Context fill:#ffd8a8,stroke:#e67700,color:#1e293b
    style M1Call fill:none,stroke:none
    style M1RequestColumn fill:none,stroke:none
    style M1EndColumn fill:none,stroke:none
    style T2 fill:transparent,stroke:#1971c2,stroke-width:2px
    style T2Context fill:#a5d8ff,stroke:#1971c2,color:#1e293b
    classDef heading fill:none,stroke:none,color:#343a40
    class T1Title,M1Title,T2Title heading
    classDef event fill:#e9ecef,stroke:#343a40,color:#212529
    class T1Start,M1Start,M1Request,M1End,T2Start event
    classDef loop fill:#fff,stroke:#adb5bd,color:#495057
    class M1Next,T2Return loop
```

### Model → Tool → Model

The tool sits between two model interactions. The first requests the tool;
the second starts inside it and takes the tool as its parent.

```mermaid
---
config:
  block:
    padding: 12
---
block-beta
    columns 1
    block:M1
        columns 2
        block:Sequence
            columns 3
            block:M1Call
                columns 1
                M1Title["Model scope 1"]
                M1Context["Context ID:<br/>model_interaction_id"]
                space
                M1Start("Model Interaction<br/>Start")
                M1Next("Next interaction")
            end
            block:M1RequestColumn
                columns 1
                space:3
                M1Request("Tool Requested")
                space
            end
            block:M1EndColumn
                columns 1
                space:3
                M1End("Model Interaction<br/>End")
                space
            end
        end
        block:T1
            columns 2
            block:T1Call
                columns 1
                T1Title["Tool scope 1"]
                T1Context["Context ID:<br/>tool_id"]
                space
                T1Start("Tool Start")
                T1Return("Tool End")
            end
            block:M2
                columns 1
                M2Title["Model scope 2"]
                M2Context["Context ID:<br/>model_interaction_id"]
                space
                M2Start("Model Interaction<br/>Start")
                M2End("Model Interaction<br/>End")
            end
        end
    end
    M1Start -. "Set" .-> M1Context
    M1Start --> M1Request
    M1Request --> M1End
    M1Request -. "parent_id" .- M1Context
    T1Start -. "Set" .-> T1Context
    T1Start -. "parent_id" .- M1Context
    M2Start -. "Set" .-> M2Context
    M2Start -. "parent_id" .- T1Context
    T1Start --> M2Start
    M1End --> T1Start
    M2Start --> M2End
    M2End --> T1Return
    T1Return --> M1Next
    M1Next --> M1Start
    style M1 fill:transparent,stroke:#e67700,stroke-width:2px
    style M1Context fill:#ffd8a8,stroke:#e67700,color:#1e293b
    style Sequence fill:none,stroke:none
    style M1Call fill:none,stroke:none
    style M1RequestColumn fill:none,stroke:none
    style M1EndColumn fill:none,stroke:none
    style T1 fill:transparent,stroke:#1971c2,stroke-width:2px
    style T1Context fill:#a5d8ff,stroke:#1971c2,color:#1e293b
    style T1Call fill:none,stroke:none
    style M2 fill:transparent,stroke:#e67700,stroke-width:2px
    style M2Context fill:#ffd8a8,stroke:#e67700,color:#1e293b
    classDef heading fill:none,stroke:none,color:#343a40
    class M1Title,T1Title,M2Title heading
    classDef event fill:#e9ecef,stroke:#343a40,color:#212529
    class M1Start,M1Request,M1End,T1Start,M2Start,M2End,T1Return event
    classDef loop fill:#fff,stroke:#adb5bd,color:#495057
    class M1Next loop
```

### Tool → ((Model → Tool) × 2)

Both model interactions share the outer tool as their parent. Each branch
has its own model scope. Its request and tool start point to that branch’s model.

```mermaid
---
config:
  block:
    padding: 10
---
block-beta
    columns 1
    block:T1
        columns 6
        block:T1Call
            columns 1
            T1Title["Tool scope 1"]
            T1Context["Context ID:<br/>tool_id"]
            space
            space:2
        end
        space
        block:M1:4
            columns 4
            block:M1Call
                columns 1
                M1Title["Model scope 1"]
                M1Context["Context ID:<br/>model_interaction_id"]
                space:2
                M1Start("Model Interaction<br/>Start")
                M1Next("Next interaction")
            end
            block:M1RequestColumn
                columns 1
                space:4
                M1Request("Tool Requested")
                space
            end
            block:M1EndColumn
                columns 1
                space:4
                M1End("Model Interaction<br/>End")
                space
            end
            block:T2
                columns 1
                T2Title["Tool scope 2"]
                T2Context["Context ID:<br/>tool_id"]
                space:2
                T2Start("Tool Start")
                T2Return("Tool returns")
            end
        end
        block:Dispatch
            columns 1
            T1Start("Tool Start")
            space:4
        end
        space
        block:M2:4
            columns 4
            block:M2Call
                columns 1
                M2Title["Model scope 2"]
                M2Context["Context ID:<br/>model_interaction_id"]
                space:2
                M2Start("Model Interaction<br/>Start")
                M2Next("Next interaction")
            end
            block:M2RequestColumn
                columns 1
                space:4
                M2Request("Tool Requested")
                space
            end
            block:M2EndColumn
                columns 1
                space:4
                M2End("Model Interaction<br/>End")
                space
            end
            block:T3
                columns 1
                T3Title["Tool scope 3"]
                T3Context["Context ID:<br/>tool_id"]
                space:2
                T3Start("Tool Start")
                T3Return("Tool returns")
            end
        end
    end
    T1Start -. "Set" .-> T1Context
    M1Start -. "Set" .-> M1Context
    M1Start -. "parent_id" .- T1Context
    M1Start --> M1Request
    M1Request --> M1End
    M1Request -. "parent_id" .- M1Context
    T2Start -. "Set" .-> T2Context
    T2Start -. "parent_id" .- M1Context
    M1End --> T2Start
    T2Start --> T2Return
    T2Return --> M1Next
    M1Next --> M1Start
    T1Start --> M1Start
    M2Start -. "Set" .-> M2Context
    M2Start -. "parent_id" .- T1Context
    M2Start --> M2Request
    M2Request --> M2End
    M2Request -. "parent_id" .- M2Context
    T3Start -. "Set" .-> T3Context
    T3Start -. "parent_id" .- M2Context
    M2End --> T3Start
    T3Start --> T3Return
    T3Return --> M2Next
    M2Next --> M2Start
    T1Start --> M2Start
    style T1 fill:transparent,stroke:#1971c2,stroke-width:2px
    style T1Context fill:#a5d8ff,stroke:#1971c2,color:#1e293b
    style T1Call fill:none,stroke:none
    style Dispatch fill:none,stroke:none
    style M1 fill:transparent,stroke:#e67700,stroke-width:2px
    style M1Context fill:#ffd8a8,stroke:#e67700,color:#1e293b
    style M1Call fill:none,stroke:none
    style M1RequestColumn fill:none,stroke:none
    style M1EndColumn fill:none,stroke:none
    style T2 fill:transparent,stroke:#1971c2,stroke-width:2px
    style T2Context fill:#a5d8ff,stroke:#1971c2,color:#1e293b
    style M2 fill:transparent,stroke:#e67700,stroke-width:2px
    style M2Context fill:#ffd8a8,stroke:#e67700,color:#1e293b
    style M2Call fill:none,stroke:none
    style M2RequestColumn fill:none,stroke:none
    style M2EndColumn fill:none,stroke:none
    style T3 fill:transparent,stroke:#1971c2,stroke-width:2px
    style T3Context fill:#a5d8ff,stroke:#1971c2,color:#1e293b
    classDef heading fill:none,stroke:none,color:#343a40
    class T1Title,M1Title,T2Title,M2Title,T3Title heading
    classDef event fill:#e9ecef,stroke:#343a40,color:#212529
    class T1Start,M1Start,M1Request,M1End,T2Start,M2Start,M2Request,M2End,T3Start event
    classDef loop fill:#fff,stroke:#adb5bd,color:#495057
    class M1Next,T2Return,M2Next,T3Return loop
```

### Model → ((Tool → Model) × 2)

The single Tool Requested step stands for both requests. Both tools point
back to the same model interaction. Each tool calls a model in its own
scope, so the two inner interactions have different parents.

```mermaid
---
config:
  block:
    padding: 5
---
block-beta
    columns 1
    block:M1
        columns 2
        block:Sequence
            columns 4
            block:M1Call
                columns 1
                M1Title["Model scope 1"]
                M1Context["Context ID:<br/>model_interaction_id"]
                space:6
                M1Start("Model Interaction<br/>Start")
                space:3 M1Next("Next interaction")
            end
            block:M1RequestColumn
                columns 1
                space:8
                M1Request("Tool Requested")
                space:4
            end
            block:M1EndColumn
                columns 1
                space:8
                M1End("Model Interaction<br/>End")
                space:4
            end
            space
        end
        block:M1Branches
            columns 4
            block:T1:2
                columns 2
                block:T1Call
                    columns 1
                    T1Title["Tool scope 1"]
                    T1Context["Context ID:<br/>tool_id"]
                    space
                    T1Start("Tool Start")
                end
                block:M2
                    columns 1
                    M2Title["Model scope 2"]
                    M2Context["Context ID:<br/>model_interaction_id"]
                    space
                    M2Start("Model Interaction<br/>Start")
                end
            end
            space:2
            block:T2:2
                columns 2
                block:T2Call
                    columns 1
                    T2Title["Tool scope 2"]
                    T2Context["Context ID:<br/>tool_id"]
                    space
                    T2Start("Tool Start")
                end
                block:M3
                    columns 1
                    M3Title["Model scope 3"]
                    M3Context["Context ID:<br/>model_interaction_id"]
                    space
                    M3Start("Model Interaction<br/>Start")
                end
            end
            space
            block:Results
                columns 1
                space:5
                Join("Both tool<br/>results")
            end
        end
    end
    M1Start -. "Set" .-> M1Context
    M1Start --> M1Request
    M1Request --> M1End
    M1Request -. "parent_id" .- M1Context
    T1Start -. "Set" .-> T1Context
    T1Start -. "parent_id" .- M1Context
    M2Start -. "Set" .-> M2Context
    M2Start -. "parent_id" .- T1Context
    T1Start --> M2Start
    M1End --> T1Start
    T1 --> Join
    T2Start -. "Set" .-> T2Context
    T2Start -. "parent_id" .- M1Context
    M3Start -. "Set" .-> M3Context
    M3Start -. "parent_id" .- T2Context
    T2Start --> M3Start
    M1End --> T2Start
    T2 --> Join
    Join --> M1Next
    M1Next --> M1Start
    style M1 fill:transparent,stroke:#e67700,stroke-width:2px
    style M1Context fill:#ffd8a8,stroke:#e67700,color:#1e293b
    style Sequence fill:none,stroke:none
    style M1Call fill:none,stroke:none
    style M1RequestColumn fill:none,stroke:none
    style M1EndColumn fill:none,stroke:none
    style M1Branches fill:none,stroke:none
    style T1 fill:transparent,stroke:#1971c2,stroke-width:2px
    style T1Context fill:#a5d8ff,stroke:#1971c2,color:#1e293b
    style T1Call fill:none,stroke:none
    style M2 fill:transparent,stroke:#e67700,stroke-width:2px
    style M2Context fill:#ffd8a8,stroke:#e67700,color:#1e293b
    style T2 fill:transparent,stroke:#1971c2,stroke-width:2px
    style T2Context fill:#a5d8ff,stroke:#1971c2,color:#1e293b
    style T2Call fill:none,stroke:none
    style M3 fill:transparent,stroke:#e67700,stroke-width:2px
    style M3Context fill:#ffd8a8,stroke:#e67700,color:#1e293b
    style Results fill:none,stroke:none
    classDef heading fill:none,stroke:none,color:#343a40
    class M1Title,T1Title,M2Title,T2Title,M3Title heading
    classDef event fill:#e9ecef,stroke:#343a40,color:#212529
    class M1Start,M1Request,M1End,T1Start,M2Start,T2Start,M3Start event
    classDef loop fill:#fff,stroke:#adb5bd,color:#495057
    class M1Next,Join loop
```

## Where each event is published

Blue marks Activity events and purple marks workflow steps and events.
Dashed borders mark optional approval steps. Dashed arrows connect the
two lifecycles: a model can request a tool, a tool can call a model, and
a completed tool can lead to another interaction in the same loop.

### Model interaction

The workflow sets the interaction ID before dispatch. The model Activity can
stream reply deltas and tool requests in either order. A retry uses the same
ID; the next pass through the loop gets a new one.

### Tool approval and execution

The workflow opens a tool scope before asking for approval. A human or an
automatic evaluator can decide. A denial or a cancelled request stops here.
Only a tool that will run becomes current. If approval isn’t required,
the workflow goes straight from Create scope to Set Context ID.

The diagram shows an Activity tool. The Activity publishes the start and
successful end. The workflow reports a final error or cancellation. For a
workflow tool, the workflow publishes all three kinds of outcome.

```mermaid
---
config:
  flowchart:
    rankSpacing: 20
    nodeSpacing: 24
    padding: 9
    subGraphTitleMargin:
      bottom: 18
---
flowchart TB
    subgraph Legend[" "]
        direction LR
        Optional("Optional") ~~~ Activity("Activity") ~~~ Workflow("Workflow")
    end
    style Legend fill:none,stroke:none
    TS ~~~ MS
    MC ~~~ Resolve
    Legend ~~~ TS
    subgraph Tool["Tool approval and execution"]
        TS["Create scope"] --> Ask("Tool Approval<br/>Requested")
        Ask --> Auto("Auto Approval<br/>Evaluation<br/>Started")
        Ask --> Resolve("Tool Approval<br/>Resolved")
        Ask --> Stop("Tool Approval<br/>Cancelled")
        Auto --> Done("Auto Approval<br/>Evaluation<br/>Ended")
        Auto --> Failed("Auto Approval<br/>Evaluation<br/>Error")
        Auto --> Halt("Auto Approval<br/>Evaluation<br/>Cancelled")
        Done -->|Approved| TC["Set Context ID"]
        Resolve -->|Approved| TC
        TC --> Run("Tool Start")
        Run --> EndTool("Tool End")
        Run --> Err("Tool Error")
        Run --> CancelTool("Tool Cancelled")
    end
    subgraph Model["Model interaction"]
        MS["Create scope"] --> MC["Set Context ID"]
        MC --> Start("Model Interaction<br/>Start")
        Start --> Request("Tool Requested") --> Delta("Reply Delta")
        Delta --> Cancel("Model Interaction<br/>Cancelled")
        Delta --> Finish("Model Interaction<br/>End")
    end
    style Model fill:transparent,stroke:#adb5bd
    Finish -.-> TS
    Run -.-> MS
    EndTool -.-> MC
    class Optional optional
    class Activity activity
    class Workflow workflow
    style Tool fill:transparent,stroke:#adb5bd
    classDef workflow fill:#d0bfff,stroke:#6741d9,color:#3b2380
    classDef activity fill:#a5d8ff,stroke:#1971c2,color:#123a63
    classDef optional fill:#f3f0ff,stroke:#6741d9,color:#3b2380,stroke-dasharray:5 3
    class MS,MC,Cancel,TS,TC,Err,CancelTool workflow
    class Start,Request,Delta,Finish,Run,EndTool activity
    class Ask,Auto,Resolve,Stop,Failed,Done,Halt optional
```
