# OpenBitFun Agent SDK

Build agents that run inside your Rust application. OpenBitFun handles the model loop, tool calls, and local session history. Your application decides which tools the agent can use and when a person needs to approve an action.

[Quickstart](#quickstart) · [Rust guide](sdk/rust/README.md) · [API reference](https://docs.rs/obf-agent-runtime) · [crates.io](https://crates.io/crates/obf-agent-runtime)

## Why use OpenBitFun?

Consider a support assistant that creates a ticket. The ticket service accepts the write, then your app exits before it saves the receipt. On restart, the SDK identifies the unresolved call and pauses the turn. Your app can look up the ticket, supply the confirmed result, and continue without issuing the same write again.

- **Embed the runtime.** Run the agent in a desktop app, CLI, or service without starting a separate agent process. Use a built-in model client or bring your own streaming provider.
- **Control each tool call.** Register Rust functions with typed arguments, inspect pending requests, and approve or reject individual calls. Stream text and tool progress to your UI, or cancel a turn.
- **Return typed results.** Ask for a Rust type with `run_typed::<T>()`. If you enable retries for invalid output, correction requests run with tools disabled.
- **Resume local sessions.** Reopen a session by ID after a restart. For interrupted tool batches, reuse saved results and request fresh approval for calls that have yet to start.

## Quickstart

Build a small assistant that reads a release note and answers a question. The example approves only reads of `notes.txt` in a dedicated workspace. Its contents will be sent to your model.

### 1. Create a Rust application

Use a recent stable Rust toolchain and a model that supports streaming and tool calls through an OpenAI-compatible Chat Completions endpoint.

```sh
cargo new release-assistant
cd release-assistant
cargo add obf-agent-runtime@0.1.1 anyhow serde_json
cargo add tokio --features macros,rt
mkdir workspace
echo 'Version 1.4 adds offline search. The rollout starts on Friday.' > workspace/notes.txt
```

### 2. Connect your model and handle approvals

Set these environment variables in the shell where you run the application. Keep credentials outside the workspace.

| Variable | Value |
| --- | --- |
| `MODEL_BASE_URL` | Your API base URL including the version prefix, such as `https://api.openai.com/v1` |
| `MODEL_ID` | The model name accepted by your endpoint |
| `MODEL_API_KEY` | Your provider API key |

Replace `src/main.rs` with the following code. Adjust `context_window` to match your model.

```rust
use obf_agent_runtime::{Agent, CancellationToken, PermissionReply, TurnEvent, TurnOutcome};
use serde_json::json;
use std::env;

#[tokio::main(flavor = "current_thread")]
async fn main() -> anyhow::Result<()> {
    let root = env::current_dir()?;
    let base = env::var("MODEL_BASE_URL")?;
    let model = serde_json::from_value(json!({
        "name": "release-assistant",
        "format": "openai",
        "base_url": base,
        "request_url": format!("{}/chat/completions", base.trim_end_matches('/')),
        "model": env::var("MODEL_ID")?,
        "api_key": env::var("MODEL_API_KEY")?,
        "context_window": 32768,
        "inline_think_in_text": false,
        "skip_ssl_verify": false
    }))?;

    let agent = Agent::open(&root.join("workspace"), &root.join("sessions"), model)?;
    let session = agent.create_session("Release notes").await?;
    println!("Session {}", session.id());

    let prompt = "Use Read on notes.txt. What changed and when does rollout start?";
    let mut turn = session.start_turn(prompt, CancellationToken::new()).await;
    while let Some(event) = turn.next_event().await {
        match event {
            TurnEvent::PermissionRequested(_) | TurnEvent::Lagged { .. } => {
                for request in turn.pending_permissions().await {
                    let reply = if request.action == "read" && request.resources == ["notes.txt"] {
                        PermissionReply::Once
                    } else {
                        PermissionReply::Reject { feedback: None }
                    };
                    turn.reply(&request.request_id, reply).await?;
                }
            }
            TurnEvent::ToolStarted { call } => println!("Running {}", call.tool_name),
            _ => {}
        }
    }

    match turn.wait().await.outcome {
        TurnOutcome::Completed(answer) => println!("{answer}"),
        TurnOutcome::Cancelled => println!("Cancelled"),
        TurnOutcome::Failed(error) => return Err(error),
        TurnOutcome::OutcomeUnknown(error) => {
            anyhow::bail!("Check the session before retrying. {error}")
        }
        _ => anyhow::bail!("Unexpected turn outcome"),
    }
    Ok(())
}
```

### 3. Run the assistant

```sh
cargo run
```

You should see a session ID, a `Running Read` event, and an answer mentioning offline search and Friday. The wording depends on the model. The SDK stores the conversation under `sessions/`, outside the directory available to the built-in `Read` tool.

To continue the conversation in a later run, replace `agent.create_session("Release notes").await?` with `agent.restore_session(&saved_id).await?` using the printed ID and the same directories. Only one writer can hold a session at a time.

## Recover an interrupted tool call

After reopening a session, call `session.tool_recovery().await?`. If it returns a pending batch, keep its original turn ID.

| What the SDK recorded | What your application should do |
| --- | --- |
| The call was waiting for approval | Handle a fresh permission request during recovery. |
| Dispatch began but the result is missing | Check the external system. Supply a confirmed result with `reconcile_tool_result`. If the outcome is still unknown, leave the turn pending. |
| A result was saved | Continue the turn. The SDK reuses the result without calling the tool again. |

Resume with `start_tool_recovery` and handle events as in the quickstart. For typed turns, use `start_typed_tool_recovery::<T>` with the original schema. Your application owns external idempotency. Store the invocation IDs with each write so you can find its receipt after a restart.

[Read the recovery guide](sdk/rust/README.md#recover-an-interrupted-tool-call)

## Next steps

- [Register your own tools](sdk/rust/README.md#use-the-crate-in-another-project) with `AgentBuilder` and `Tool::new`.
- [Stream events and handle cancellation](sdk/rust/README.md#turn-control-and-structured-results) with `TurnHandle`.
- [Request a typed answer](sdk/rust/README.md#request-a-typed-final-answer) with Serde and JSON Schema.
- [Bring your own model](src/crates/core/README.md) by implementing `ModelProvider` and using `AgentBuilder::from_provider`. Disable the runtime's default features to omit the [built-in transports](src/crates/providers/README.md).

The Rust SDK is available as [`obf-agent-runtime`](src/crates/runtime/README.md). The TypeScript SDK is currently private.

## Contributing

See the [contributor guide](CONTRIBUTING.md) for build instructions, tests, packaging, and repository sync.

## License

[MIT](LICENSE)
