//! Shared prompt assembly for the native text-based agents.

use igris_core::{AgentContext, IgrisError, Message, Role};
use igris_engine::completion::CompletionModel;

pub(crate) struct AgentCompletion<M> {
    model: M,
    system_prompt: String,
    temperature: f64,
}

impl<M: CompletionModel> AgentCompletion<M> {
    pub(crate) fn new(model: M, system_prompt: &str, temperature: f64) -> Self {
        Self {
            model,
            system_prompt: system_prompt.to_owned(),
            temperature,
        }
    }

    pub(crate) async fn chat(
        &self,
        input: &str,
        history: &[Message],
    ) -> Result<String, IgrisError> {
        let mut messages = Vec::with_capacity(history.len() + 2);
        if !self.system_prompt.is_empty() {
            messages.push(Message::system(&self.system_prompt));
        }
        messages.extend_from_slice(history);
        messages.push(Message::user(input));
        self.model.complete(messages, self.temperature).await
    }
}

pub(crate) fn text_history(context: Option<&AgentContext>) -> Vec<Message> {
    context.map_or_else(Vec::new, |ctx| {
        ctx.conversation
            .messages
            .iter()
            .filter_map(|message| match message.role {
                Role::User => Some(Message::user(&message.content)),
                Role::Assistant => Some(Message::assistant(&message.content)),
                _ => None,
            })
            .collect()
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    struct TestModel;

    #[async_trait::async_trait]
    impl CompletionModel for TestModel {
        async fn complete(
            &self,
            messages: Vec<Message>,
            temperature: f64,
        ) -> Result<String, IgrisError> {
            let turns: Vec<_> = messages
                .iter()
                .map(|message| (message.role, message.content.as_str()))
                .collect();
            assert_eq!(
                turns,
                vec![
                    (Role::System, "Be concise."),
                    (Role::User, "My name is Nova."),
                    (Role::Assistant, "Hello, Nova."),
                    (Role::User, "What is my name?"),
                ]
            );
            assert_eq!(temperature, 0.2);
            Ok("Nova".into())
        }
    }

    #[tokio::test]
    async fn keeps_system_prompt_and_conversation_order() {
        let runner = AgentCompletion::new(TestModel, "Be concise.", 0.2);
        let history = [
            Message::user("My name is Nova."),
            Message::assistant("Hello, Nova."),
        ];
        let reply = runner.chat("What is my name?", &history).await.unwrap();
        assert_eq!(reply, "Nova");
    }
}
