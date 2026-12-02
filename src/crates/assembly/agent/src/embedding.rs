//! Application-supplied models and one-time-approved tools for the local host.
use crate::{turn_handle::TurnPublisher, ToolInvocation};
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
    /// Opt in when the provider can send an output schema alongside ordinary tools.
    fn structured_output_with_tools(&self) -> Option<&dyn StructuredOutputProvider> {
        None
    }
    fn stream_idle_timeout(&self) -> Option<Duration> {
        None
    }
    async fn stream(
        &self,
        messages: Vec<Message>,
        tools: Vec<ToolDefinition>,
    ) -> Result<ModelStream>;
}

/// Model transport for a schema-constrained turn, including its intermediate tool rounds.
#[async_trait::async_trait]
pub trait StructuredOutputProvider: Send + Sync {
    async fn stream_structured(
        &self,
        messages: Vec<Message>,
        tools: Vec<ToolDefinition>,
        output_schema: &Value,
    ) -> Result<ModelStream>;
}

#[async_trait::async_trait]
impl StructuredOutputProvider for AIClient {
    async fn stream_structured(
        &self,
        messages: Vec<Message>,
        tools: Vec<ToolDefinition>,
        output_schema: &Value,
    ) -> Result<ModelStream> {
        let context = openbitfun_ai_adapters::ModelRequestContext {
            output_schema: Some(output_schema.clone()),
            ..Default::default()
        };
        self.send_message_stream_once_with_request_context(
            messages,
            Some(tools),
            Some(context),
            None,
        )
        .await
        .map(ModelStream)
    }
}

#[async_trait::async_trait]
impl ModelProvider for AIClient {
    fn structured_output_with_tools(&self) -> Option<&dyn StructuredOutputProvider> {
        self.sends_output_schema_with_tools().then_some(self)
    }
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

#[derive(Clone, Copy)]
pub(crate) enum TurnModel<'a> {
    Text(&'a dyn ModelProvider),
    Structured(&'a dyn StructuredOutputProvider, &'a Value),
}

impl<'a> TurnModel<'a> {
    pub(crate) fn select(
        provider: &'a dyn ModelProvider,
        schema: Option<&'a Value>,
    ) -> Result<Self> {
        match schema {
            Some(schema) => Ok(Self::Structured(
                provider
                    .structured_output_with_tools()
                    .ok_or(crate::StructuredOutputError::UnsupportedProvider)?,
                schema,
            )),
            None => Ok(Self::Text(provider)),
        }
    }

    pub(crate) fn schema(self) -> Option<&'a Value> {
        match self {
            Self::Text(_) => None,
            Self::Structured(_, schema) => Some(schema),
        }
    }

    pub(crate) async fn stream(
        self,
        messages: Vec<Message>,
        tools: Vec<ToolDefinition>,
    ) -> Result<ModelStream> {
        match self {
            Self::Text(provider) => provider.stream(messages, tools).await,
            Self::Structured(provider, schema) => {
                provider.stream_structured(messages, tools, schema).await
            }
        }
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
    pub(crate) progress: Option<(std::sync::Weak<TurnPublisher>, ToolInvocation)>,
}

impl ToolContext {
    /// Publish progress while this callback is active on an observed turn.
    pub fn report_progress(&self, message: impl Into<String>) {
        if let Some((publisher, call)) = &self.progress {
            let message = message.into();
            if let Some(publisher) = publisher.upgrade() {
                publisher.progress(call, message);
            }
        }
    }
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
