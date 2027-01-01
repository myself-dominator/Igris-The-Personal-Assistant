//! SimpleAgent — single-turn generation without tools.
//!
//! Uses the Igris inference engine.

use crate::traits::OjAgent;
use crate::utils::strip_think_tags;
use igris_core::{AgentContext, AgentResult, IgrisError};
use crate::completion::{AgentCompletion, text_history};
use igris_engine::completion::CompletionModel;
use std::collections::HashMap;

/// Single-turn agent that runs one model turn.
pub struct SimpleAgent<M: CompletionModel> {
    agent: AgentCompletion<M>,
}

impl<M: CompletionModel> SimpleAgent<M> {
    pub fn new(model: M, system_prompt: &str, temperature: f64) -> Self {
        let agent = AgentCompletion::new(model, system_prompt, temperature);
        Self { agent }
    }
}

#[async_trait::async_trait]
impl<M: CompletionModel + 'static> OjAgent for SimpleAgent<M> {
    fn agent_id(&self) -> &str {
        "simple"
    }

    fn accepts_tools(&self) -> bool {
        false
    }

    async fn run(
        &self,
        input: &str,
        context: Option<&AgentContext>,
    ) -> Result<AgentResult, IgrisError> {
        let history = text_history(context);

        let response = self
            .agent
            .chat(input, &history)
            .await
            .map_err(|e| {
                IgrisError::Agent(igris_core::error::AgentError::Execution(
                    e.to_string(),
                ))
            })?;

        let content = strip_think_tags(&response);

        Ok(AgentResult {
            content,
            tool_results: vec![],
            turns: 1,
            metadata: HashMap::new(),
        })
    }
}
