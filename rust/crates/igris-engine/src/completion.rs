//! Async completion for agents backed by a synchronous inference engine.

use crate::InferenceEngine;
use igris_core::error::AgentError;
use igris_core::{IgrisError, Message};
use std::sync::Arc;

#[async_trait::async_trait]
pub trait CompletionModel: Send + Sync {
    async fn complete(
        &self,
        messages: Vec<Message>,
        temperature: f64,
    ) -> Result<String, IgrisError>;
}

pub struct EngineCompletion<E> {
    engine: Arc<E>,
    model: String,
}

impl<E: InferenceEngine> EngineCompletion<E> {
    pub fn new(engine: Arc<E>, model: String) -> Self {
        Self { engine, model }
    }
}

#[async_trait::async_trait]
impl<E: InferenceEngine + 'static> CompletionModel for EngineCompletion<E> {
    async fn complete(
        &self,
        messages: Vec<Message>,
        temperature: f64,
    ) -> Result<String, IgrisError> {
        let engine = Arc::clone(&self.engine);
        let model = self.model.clone();
        tokio::task::spawn_blocking(move || {
            engine
                .generate(&messages, &model, temperature, 2048, None)
                .map(|result| result.content)
        })
        .await
        .map_err(|error| IgrisError::Agent(AgentError::Execution(error.to_string())))?
    }
}
