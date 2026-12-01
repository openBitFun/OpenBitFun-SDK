use anyhow::{ensure, Context, Result};
use openbitfun_agent::{
    AIConfig, Agent, AgentBuilder, CancellationToken, ModelMessage, ModelProvider, ModelStream,
    PermissionReply, PermissionRequestEvent, Tool, ToolDefinition, TurnOutcome, UnifiedResponse,
};
use std::{
    io::{Read, Write},
    path::Path,
};
use tokio::time::{timeout, Duration};

#[derive(serde::Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
struct TicketArgs {
    ticket: String,
}

struct FixtureModel;

#[async_trait::async_trait]
impl ModelProvider for FixtureModel {
    fn model_id(&self) -> &str {
        "injected-fixture"
    }
    async fn stream(
        &self,
        messages: Vec<ModelMessage>,
        tools: Vec<ToolDefinition>,
    ) -> Result<ModelStream> {
        ensure!(tools.iter().any(|tool| tool.name == "Read"));
        if messages
            .iter()
            .any(|m| m.content.as_deref() == Some("fail"))
        {
            anyhow::bail!("fixture model unavailable");
        }
        Ok(ModelStream::new(futures::stream::iter([Ok(
            UnifiedResponse {
                text: Some("injected reply".into()),
                finish_reason: Some("stop".into()),
                ..Default::default()
            },
        )])))
    }
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    let mut input = String::new();
    std::io::stdin().read_to_string(&mut input)?;
    let request: serde_json::Value = if let Some(action) = std::env::args().nth(1) {
        ensure!(matches!(action.as_str(), "resume" | "conflict"));
        let url = std::env::var("OPENBITFUN_SDK_SMOKE_BASE_URL")?;
        serde_json::json!({
            "model": {
                "name": "fixture-model",
                "model": "fixture-model",
                "base_url": url,
                "request_url": format!("{url}/chat/completions"),
                "api_key": input.trim_end(),
                "format": "openai",
                "context_window": 65536,
                "inline_think_in_text": false,
                "skip_ssl_verify": false
            },
            "workspace": std::env::var("OPENBITFUN_SDK_SMOKE_WORKSPACE")?,
            "data": std::env::var("OPENBITFUN_E2E_HOME")?,
            "restore": std::env::args().nth(2).context("missing session ID")?,
            "mode": action,
            "expected_call": "call_embedded_read",
            "expected_answer": "OpenBitFun SDK session resumed"
        })
    } else {
        serde_json::from_str(&input)?
    };
    let field = |key: &str| {
        request[key]
            .as_str()
            .with_context(|| format!("missing {key}"))
    };
    let model: AIConfig = serde_json::from_value(request["model"].clone())?;
    let workspace = Path::new(field("workspace")?);
    let data = Path::new(field("data")?);
    let mode = field("mode")?;
    if mode == "injected" {
        let agent = AgentBuilder::from_provider(FixtureModel).open(workspace, data)?;
        let session = agent.create_session("model fixture").await?;
        ensure!(session.run("hello", CancellationToken::new()).await? == "injected reply");
        let failed = session.run_turn("fail", CancellationToken::new()).await;
        ensure!(
            matches!(failed.outcome, TurnOutcome::Failed(ref error) if error.to_string() == "fixture model unavailable")
        );
        ensure!(failed.usage.is_none() && failed.session_id == session.id());

        // Block a fresh session's first checkpoint using a file in the fixture data root.
        // Failure to persist must invalidate the writer and report an uncertain outcome.
        let project = std::fs::read_dir(data.join("projects"))?
            .next()
            .context("missing project")??;
        let session = agent.create_session("checkpoint fixture").await?;
        let turns = project
            .path()
            .join("sessions")
            .join(session.id())
            .join("turns");
        std::fs::write(turns, "fixture obstruction")?;
        let uncertain = session.run_turn("hello", CancellationToken::new()).await;
        ensure!(matches!(uncertain.outcome, TurnOutcome::OutcomeUnknown(_)));
        ensure!(session
            .run("hello", CancellationToken::new())
            .await
            .is_err());
        return Ok(());
    }
    let agent = if mode.starts_with("custom-") {
        let tool = Tool::new(
            "record_ticket",
            "Record a ticket",
            |args: TicketArgs, ctx| async move {
                let mut log = std::fs::OpenOptions::new()
                    .create(true)
                    .append(true)
                    .open(ctx.workspace.join("ticket-log"))?;
                writeln!(log, "{} {}", ctx.tool_call_id, args.ticket)?;
                Ok(format!("recorded {}", args.ticket))
            },
        )?;
        AgentBuilder::new(model)
            .instructions("Handle a support ticket.")
            .tool(tool)?
            .open(workspace, data)?
    } else {
        Agent::open(workspace, data, model)?
    };
    if field("mode")? == "conflict" {
        let result = agent.restore_session(field("restore")?).await;
        ensure!(
            matches!(
                result
                    .err()
                    .as_ref()
                    .and_then(|e| e.downcast_ref::<openbitfun_agent::SessionWriteLockError>()),
                Some(openbitfun_agent::SessionWriteLockError::InUse)
            ),
            "expected a writer conflict"
        );
        return Ok(());
    }
    let expected_call = request["expected_call"].as_str().unwrap_or("export-read");
    let session = match request["restore"].as_str() {
        Some(id) => agent.restore_session(id).await?,
        None => agent.create_session("export smoke").await?,
    };
    let cancel = CancellationToken::new();
    let mut permissions = agent.subscribe_permissions();
    let mut events = session.subscribe_events();
    let run = session.run_turn(mode, cancel.clone());
    tokio::pin!(run);
    let request_ticket = &request["ticket"];
    let mut asked = 0;
    let answer = timeout(Duration::from_secs(25), async {
        loop {
            tokio::select! {
                result = &mut run => break Ok::<_, anyhow::Error>(result),
                event = permissions.recv() => {
                    if let PermissionRequestEvent::Asked { request } = event? {
                        ensure!(
                            request.session_id == session.id() && request.tool_call_id.as_deref() == Some(expected_call),
                            "incorrect approval correlation"
                        );
                        if mode.starts_with("custom-") {
                            ensure!(request.source.identity == "record_ticket");
                            ensure!(&request.display_metadata["arguments"]["ticket"] == request_ticket);
                        }
                        asked += 1;
                        if mode.ends_with("cancel") {
                            cancel.cancel();
                        } else {
                            let reply = if mode.ends_with("reject") {
                                PermissionReply::Reject { feedback: None }
                            } else {
                                PermissionReply::Once
                            };
                            agent.reply(&request.request_id, reply).await?;
                        }
                    }
                }
            }
        }
    }).await??;
    ensure!(answer.session_id == session.id() && !answer.turn_id.is_empty());
    let text = match answer.outcome {
        TurnOutcome::Completed(text) => text,
        TurnOutcome::Cancelled if mode.ends_with("cancel") => String::new(),
        other => anyhow::bail!("unexpected turn outcome: {other:?}"),
    };
    timeout(Duration::from_secs(2), events.recv()).await??;
    if let Some(answer) = request["expected_answer"].as_str() {
        ensure!(asked == 1 && text == answer);
    }
    println!(
        "{}",
        serde_json::json!({"session":session.id(),"answer":text,"asked":asked,"usage":answer.usage,"turn":answer.turn_id})
    );
    Ok(())
}
