//! Application-supplied models and one-time-approved tools for the local host.
use anyhow::{ensure, Result};
use openbitfun_ai_adapters::{AIClient, Message, StreamResponse, ToolDefinition, UnifiedResponse};
use schemars::JsonSchema;
use serde::{de::DeserializeOwned, Serialize};
use serde_json::Value;
use std::{future::Future, path::PathBuf, pin::Pin, sync::Arc, time::Duration};
use tokio_util::sync::CancellationToken;

/// A stream of provider-neutral model deltas for one attempt.
pub struct ModelStream(pub(crate) StreamResponse);

impl ModelStream {
    pub fn new(
        stream: impl futures::Stream<Item = Result<UnifiedResponse>> + Send + 'static,
    ) -> Self {
        Self(StreamResponse {
            stream: Box::pin(stream),
            raw_sse_rx: None,
            trace_handle: None,
        })
    }
}

/// Model transport for one streaming attempt. The runtime owns the tool loop.
#[async_trait::async_trait]
pub trait ModelProvider: Send + Sync {
    fn model_id(&self) -> &str;
    fn stream_idle_timeout(&self) -> Option<Duration> {
        None
    }
    async fn stream(
        &self,
        messages: Vec<Message>,
        tools: Vec<ToolDefinition>,
    ) -> Result<ModelStream>;
}

#[async_trait::async_trait]
impl ModelProvider for AIClient {
    fn model_id(&self) -> &str {
        &self.config.model
    }
    fn stream_idle_timeout(&self) -> Option<Duration> {
        AIClient::stream_idle_timeout(self)
    }
    async fn stream(
        &self,
        messages: Vec<Message>,
        tools: Vec<ToolDefinition>,
    ) -> Result<ModelStream> {
        self.send_message_stream_once(messages, Some(tools), None)
            .await
            .map(ModelStream)
    }
}

/// Identifies the approved invocation. Use the call identity when recording side effects.
#[non_exhaustive]
pub struct ToolContext {
    pub workspace: PathBuf,
    pub session_id: String,
    pub turn_id: String,
    pub round_id: String,
    pub tool_call_id: String,
    pub cancellation: CancellationToken,
}

type ToolFuture = Pin<Box<dyn Future<Output = Result<Value>> + Send>>;

type ApprovedTool = Box<dyn FnOnce(ToolContext) -> ToolFuture + Send>;

/// A trusted application callback. The runtime advertises its input schema and
/// checks arguments before requesting approval for that exact call.
pub struct Tool {
    pub(crate) definition: ToolDefinition,
    pub(crate) prepare: Box<dyn Fn(Value) -> Result<ApprovedTool> + Send + Sync>,
}

impl Tool {
    pub fn new<A, O, F, Fut>(name: &str, description: &str, handler: F) -> Result<Self>
    where
        A: JsonSchema + DeserializeOwned + Send + 'static,
        O: Serialize,
        F: Fn(A, ToolContext) -> Fut + Send + Sync + 'static,
        Fut: Future<Output = Result<O>> + Send + 'static,
    {
        ensure!(
            !name.is_empty()
                && name.len() <= 64
                && name
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-')),
            "invalid tool name"
        );
        let parameters = serde_json::to_value(schemars::schema_for!(A))?;
        ensure!(
            parameters["type"] == "object",
            "tool arguments must have an object schema"
        );
        let handler = Arc::new(handler);
        Ok(Self {
            definition: ToolDefinition {
                name: name.into(),
                description: description.into(),
                parameters,
            },
            prepare: Box::new(move |value| {
                let args = serde_json::from_value(value)?;
                let handler = handler.clone();
                Ok(Box::new(move |ctx| {
                    Box::pin(async move { Ok(serde_json::to_value(handler(args, ctx).await?)?) })
                }))
            }),
        })
    }
}
