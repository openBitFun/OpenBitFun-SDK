//! In-process OpenBitFun agent for Rust applications.
//!
//! Enable `in-process` for the application entry points: `Agent`,
//! `AgentBuilder`, `Session`, and typed turn outcomes.
//! The records and permission helpers are shared with product assembly.
#[doc(hidden)]
pub mod records;

#[cfg(feature = "in-process")]
mod agent;
#[cfg(feature = "in-process")]
mod embedding;
#[doc(hidden)]
#[cfg(feature = "recovery-records")]
pub mod recovery;
#[cfg(feature = "in-process")]
mod storage;
#[cfg(feature = "in-process")]
mod tool_batch;
#[cfg(feature = "in-process")]
pub use agent::{Agent, AgentBuilder, Session, TurnOutcome, TurnResult};
#[cfg(feature = "in-process")]
pub use embedding::{ModelProvider, ModelStream, Tool, ToolContext};
#[cfg(feature = "in-process")]
pub use openbitfun_agent_runtime::dialog_turn::TurnTokenUsage;
#[cfg(feature = "in-process")]
pub use openbitfun_ai_adapters::{
    AIConfig, Message as ModelMessage, ToolDefinition, UnifiedResponse,
};
#[cfg(feature = "in-process")]
pub use openbitfun_runtime_ports::{PermissionReply, PermissionRequestEvent};
#[cfg(feature = "in-process")]
pub use tokio_util::sync::CancellationToken;

#[cfg(feature = "permissions")]
#[doc(hidden)]
pub mod permissions;

#[cfg(feature = "in-process")]
pub use openbitfun_services_core::session::SessionWriteLockError;

#[cfg(feature = "in-process")]
pub use recovery::{InterruptedCall, ToolRecovery};
