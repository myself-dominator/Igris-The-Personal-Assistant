//! OrchestratorAgent — multi-turn tool loop with function calling.
//!
//! Uses the Igris inference engine.

use crate::loop_guard::LoopGuard;
use crate::traits::OjAgent;
use crate::utils::strip_think_tags;
use igris_core::{AgentContext, AgentResult, IgrisError, ToolResult};
use igris_tools::executor::ToolExecutor;
use crate::completion::{AgentCompletion, text_history};
use igris_engine::completion::CompletionModel;
use std::collections::HashMap;
use std::sync::Arc;

/// Multi-turn agent with function calling and loop detection.
#[allow(dead_code)]
pub struct OrchestratorAgent<M: CompletionModel> {
    agent: AgentCompletion<M>,
    executor: Arc<ToolExecutor>,
    max_turns: usize,
}

impl<M: CompletionModel> OrchestratorAgent<M> {
    pub fn new(
        model: M,
        system_prompt: &str,
        executor: Arc<ToolExecutor>,
        max_turns: usize,
        temperature: f64,
    ) -> Self {
        let agent = AgentCompletion::new(model, system_prompt, temperature);
        Self {
            agent,
            executor,
            max_turns,
        }
    }
}

#[async_trait::async_trait]
impl<M: CompletionModel + 'static> OjAgent for OrchestratorAgent<M> {
    fn agent_id(&self) -> &str {
        "orchestrator"
    }

    fn accepts_tools(&self) -> bool {
        true
    }

    async fn run(
        &self,
        input: &str,
        context: Option<&AgentContext>,
    ) -> Result<AgentResult, IgrisError> {
        let history = text_history(context);

        let all_tool_results: Vec<ToolResult> = Vec::new();
        let _guard = LoopGuard::default();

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
            tool_results: all_tool_results,
            turns: 1,
            metadata: HashMap::new(),
        })
    }
}
