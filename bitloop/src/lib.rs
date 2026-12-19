//! Bitloop for other languages: an agent that chats with a model provider,
//! keeps the conversation in a file the app names, and offers the app's own
//! tools to the model.
//!
//! This is a thin layer over the `bitloop` crate, exported with UniFFI. It
//! reaches only the provider's `base_url`. It reads no botd file, runs no
//! command, and offers no tool but the ones the app hands it.

use std::path::PathBuf;
use std::sync::{Arc, Mutex, PoisonError};

use bitloop::{Conversation, Host, Stop, ToolCall};
use tokio_util::sync::CancellationToken;

uniffi::setup_scaffolding!("bitloop");

/// The wire format a provider's API speaks.
#[derive(Clone, Copy, PartialEq, Eq, Debug, uniffi::Enum)]
pub enum Api {
    /// Mistral's chat completions API.
    Mistral,
    /// Any OpenAI-compatible chat completions server, such as Fireworks AI,
    /// OpenRouter, Ollama or llama.cpp.
    Openai,
}

impl From<Api> for bitloop::Api {
    fn from(api: Api) -> Self {
        match api {
            Api::Mistral => Self::Mistral,
            Api::Openai => Self::Openai,
        }
    }
}

#[derive(Clone, PartialEq, Eq, Debug, thiserror::Error, uniffi::Error)]
pub enum BitloopError {
    /// The turn was cancelled.
    #[error("the turn was interrupted")]
    Interrupted,
    /// A turn is already running on this agent.
    #[error("the agent is already running a turn")]
    Busy,
    /// The model's API failed or refused, in its own words where it gave any.
    #[error("{message}")]
    Failed { message: String },
    /// The conversation file could not be read or written.
    #[error("{message}")]
    Conversation { message: String },
    /// A value the app passed is not usable, such as a tool whose
    /// parameters are not JSON.
    #[error("{message}")]
    Invalid { message: String },
}

impl From<Stop> for BitloopError {
    fn from(stop: Stop) -> Self {
        match stop {
            Stop::Interrupted => Self::Interrupted,
            Stop::Failed(message) => Self::Failed { message },
        }
    }
}

/// A model provider: its API, where it takes requests, and its key. The key
/// is sent only to `base_url`, and never printed.
#[derive(uniffi::Object)]
pub struct Provider {
    inner: bitloop::Provider,
}

#[uniffi::export(async_runtime = "tokio")]
impl Provider {
    /// A provider at `base_url`, such as `https://api.mistral.ai/v1`. With
    /// no key, or an empty one, requests carry no `Authorization` header,
    /// as a local server wants.
    #[uniffi::constructor(default(key = None))]
    pub fn new(api: Api, base_url: String, key: Option<String>) -> Result<Arc<Self>, BitloopError> {
        let client = reqwest::Client::builder()
            .build()
            .map_err(|e| BitloopError::Invalid {
                message: format!("the HTTP client could not start: {e}"),
            })?;
        let key = key.and_then(bitloop::Key::new);
        Ok(Arc::new(Self {
            inner: bitloop::Provider::new(api.into(), base_url, key, client),
        }))
    }

    /// The ids of the models the provider lists, sorted. For Mistral only
    /// those that can call tools.
    pub async fn models(&self) -> Result<Vec<String>, BitloopError> {
        let models = self
            .inner
            .models(&[])
            .await
            .map_err(|message| BitloopError::Failed { message })?;
        Ok(models.into_iter().map(|m| m.id).collect())
    }
}

/// What a turn does, as it does it. `step` counts the model calls of the
/// turn from 1: a turn that runs a tool makes at least two.
#[derive(Clone, PartialEq, Eq, Debug, uniffi::Enum)]
pub enum Event {
    /// A piece of the answer's text as it streams.
    Text { step: u32, text: String },
    /// A piece of the model's reasoning as it streams.
    Reasoning { step: u32, text: String },
    /// The turn's token counts so far.
    Usage {
        input_tokens: u64,
        cache_read_tokens: u64,
        output_tokens: u64,
    },
    /// A model call's whole reply, once it is saved. The tool calls it
    /// makes follow, through the agent's tool handler.
    Reply {
        step: u32,
        text: String,
        reasoning: String,
    },
}

fn step(step: usize) -> u32 {
    u32::try_from(step).unwrap_or(u32::MAX)
}

impl From<bitloop::Event> for Event {
    fn from(event: bitloop::Event) -> Self {
        match event {
            bitloop::Event::Text { step: n, text } => Self::Text {
                step: step(n),
                text,
            },
            bitloop::Event::Reasoning { step: n, text } => Self::Reasoning {
                step: step(n),
                text,
            },
            bitloop::Event::Usage(usage) => Self::Usage {
                input_tokens: usage.input_tokens,
                cache_read_tokens: usage.cache_read_tokens,
                output_tokens: usage.output_tokens,
            },
            bitloop::Event::Reply {
                step: n,
                text,
                reasoning,
            } => Self::Reply {
                step: step(n),
                text,
                reasoning,
            },
        }
    }
}

/// Sees what a turn does. Called on the agent's own threads, so an app
/// hands each event to its UI from there.
#[uniffi::export(with_foreign)]
pub trait Listener: Send + Sync {
    fn on_event(&self, event: Event);
}

/// A tool the app offers the model.
#[derive(Clone, PartialEq, Eq, Debug, uniffi::Record)]
pub struct ToolDef {
    pub name: String,
    pub description: String,
    /// A JSON Schema for the arguments, as JSON text.
    pub parameters_json: String,
}

/// What a tool call gives back to the model.
#[derive(Clone, PartialEq, Eq, Debug, uniffi::Record)]
pub struct ToolResult {
    pub content: String,
    /// Whether `content` tells of a failure rather than a result.
    pub is_error: bool,
}

/// The app's own tools. `list` is read at the start of every turn; `call`
/// runs one call the model made. A failure is a result with `is_error` set,
/// which the model reads and can recover from.
#[uniffi::export(with_foreign)]
#[async_trait::async_trait]
pub trait ToolHandler: Send + Sync {
    fn list(&self) -> Vec<ToolDef>;
    /// Runs tool `name` with the model's arguments, a JSON text.
    async fn call(&self, name: String, arguments_json: String) -> ToolResult;
}

/// One chat with a model: a provider, a model, the conversation file, and
/// the app's tools if it has any. One turn runs at a time.
#[derive(uniffi::Object)]
pub struct Agent {
    provider: bitloop::Provider,
    model: Mutex<String>,
    system: String,
    tools: Option<Arc<dyn ToolHandler>>,
    conversation: tokio::sync::Mutex<Conversation>,
    /// The running turn's token, or a spent one between turns.
    cancel: Mutex<CancellationToken>,
}

#[uniffi::export(async_runtime = "tokio")]
impl Agent {
    /// An agent that keeps its conversation at `conversation_path`: it
    /// carries on the conversation there, or starts one when the file does
    /// not exist. `system` is the system prompt. With no `tools` the model
    /// is offered none.
    #[uniffi::constructor(default(system = "", tools = None))]
    pub fn new(
        provider: Arc<Provider>,
        model: String,
        conversation_path: String,
        system: String,
        tools: Option<Arc<dyn ToolHandler>>,
    ) -> Result<Arc<Self>, BitloopError> {
        let path = PathBuf::from(conversation_path);
        let conversation = if path.exists() {
            Conversation::resume(path)
        } else {
            Conversation::create(path, &uuid::Uuid::new_v4().to_string(), "app")
        }
        .map_err(|e| BitloopError::Conversation {
            message: e.to_string(),
        })?;
        let spent = CancellationToken::new();
        spent.cancel();
        Ok(Arc::new(Self {
            provider: provider.inner.clone(),
            model: Mutex::new(model),
            system,
            tools,
            conversation: tokio::sync::Mutex::new(conversation),
            cancel: Mutex::new(spent),
        }))
    }

    /// Sends `text` and runs the turn to its end: the model answers, calls
    /// tools and is asked again, until it answers without a tool call.
    /// Every event goes to `listener` as it happens. Ends with `Interrupted`
    /// after `cancel`, and with `Busy` while another turn runs.
    pub async fn send(
        &self,
        text: String,
        listener: Arc<dyn Listener>,
    ) -> Result<(), BitloopError> {
        let mut conversation = self
            .conversation
            .try_lock()
            .map_err(|_| BitloopError::Busy)?;
        let cancel = CancellationToken::new();
        *self.cancel.lock().unwrap_or_else(PoisonError::into_inner) = cancel.clone();
        let offered = match &self.tools {
            Some(handler) => handler.list(),
            None => Vec::new(),
        };
        let tools = offered
            .iter()
            .map(|tool| {
                let parameters = serde_json::from_str(&tool.parameters_json).map_err(|e| {
                    BitloopError::Invalid {
                        message: format!(
                            "tool `{}` has parameters that are not JSON: {e}",
                            tool.name
                        ),
                    }
                })?;
                Ok(bitloop::ToolDef {
                    name: tool.name.clone(),
                    description: tool.description.clone(),
                    parameters,
                })
            })
            .collect::<Result<Vec<_>, BitloopError>>()?;
        let host = Turn {
            agent: self,
            offered: offered.into_iter().map(|t| t.name).collect(),
            listener,
            cancel: cancel.clone(),
        };
        let turn = uuid::Uuid::new_v4().to_string();
        let ran = bitloop::run_turn(
            &self.provider,
            &host,
            &mut conversation,
            &self.system,
            &tools,
            text,
            &turn,
            &cancel,
        )
        .await;
        cancel.cancel();
        ran.map_err(Into::into)
    }

    /// Interrupts the running turn, if there is one. Its `send` ends with
    /// `Interrupted`, and the conversation stays valid for the next turn.
    pub fn cancel(&self) {
        self.cancel
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .cancel();
    }

    pub fn model(&self) -> String {
        self.model
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone()
    }

    /// Changes the model. A running turn uses it from its next model call.
    pub fn set_model(&self, model: String) {
        *self.model.lock().unwrap_or_else(PoisonError::into_inner) = model;
    }
}

/// One turn's side of the loop: it reads the agent's model, passes events
/// to the listener and tool calls to the handler.
struct Turn<'a> {
    agent: &'a Agent,
    /// The names of the tools offered this turn.
    offered: Vec<String>,
    listener: Arc<dyn Listener>,
    cancel: CancellationToken,
}

impl Host for Turn<'_> {
    fn model(&self) -> Result<String, Stop> {
        Ok(self.agent.model())
    }

    fn steered(&self, _close: bool) -> Vec<String> {
        Vec::new()
    }

    fn event(&self, event: bitloop::Event) -> impl Future<Output = ()> + Send {
        self.listener.on_event(event.into());
        std::future::ready(())
    }

    fn call_tool(
        &self,
        _step: usize,
        _n: usize,
        call: &ToolCall,
    ) -> impl Future<Output = Result<(String, bool), Stop>> + Send {
        let handler = self
            .agent
            .tools
            .clone()
            .filter(|_| self.offered.contains(&call.name));
        let cancel = self.cancel.clone();
        let name = call.name.clone();
        let arguments = call.arguments.clone();
        async move {
            let Some(handler) = handler else {
                return Ok((format!("There is no tool named `{name}`."), true));
            };
            tokio::select! {
                biased;
                () = cancel.cancelled() => Err(Stop::Interrupted),
                result = handler.call(name, arguments) => Ok((result.content, result.is_error)),
            }
        }
    }
}
