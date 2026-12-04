//! Live broadcast event bus backing both Axum SSE streams and Tauri UI events.

use serde::{Deserialize, Serialize};
use serde_json::Value;
use tokio::sync::broadcast;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DesktopEvent {
    #[serde(rename = "type")]
    pub event_type: String,
    pub payload: Value,
}

#[derive(Clone)]
pub struct EventBus {
    tx: broadcast::Sender<DesktopEvent>,
}

impl EventBus {
    pub fn new(capacity: usize) -> Self {
        let (tx, _) = broadcast::channel(capacity.max(64));
        Self { tx }
    }

    pub fn emit(&self, event_type: impl Into<String>, payload: Value) {
        let _ = self.tx.send(DesktopEvent {
            event_type: event_type.into(),
            payload,
        });
    }

    pub fn subscribe(&self) -> broadcast::Receiver<DesktopEvent> {
        self.tx.subscribe()
    }
}

impl Default for EventBus {
    fn default() -> Self {
        Self::new(256)
    }
}
