//! Stable keys shared by the session catalog and static preview.

use std::collections::HashMap;

use crate::decoder::MessagePlan;

pub(crate) struct SignalKeys<'a> {
    first_id: HashMap<(u32, &'a str, &'a str), u32>,
}

impl<'a> SignalKeys<'a> {
    pub(crate) fn from_catalog(messages: impl Iterator<Item = &'a MessagePlan>) -> Self {
        let mut first_id = HashMap::new();
        for message in messages {
            for signal in &message.signals {
                first_id
                    .entry((message.channel, message.name.as_str(), signal.name.as_str()))
                    .and_modify(|id: &mut u32| *id = (*id).min(message.frame_id))
                    .or_insert(message.frame_id);
            }
        }
        Self { first_id }
    }

    pub(crate) fn key(&self, message: &'a MessagePlan, signal: &'a str) -> String {
        let MessagePlan {
            channel,
            frame_id,
            name,
            ..
        } = message;
        if self
            .first_id
            .get(&(*channel, name.as_str(), signal))
            .is_some_and(|id| id != frame_id)
        {
            format!("ch{channel}/{name}@{frame_id:08X}/{signal}")
        } else {
            format!("ch{channel}/{name}/{signal}")
        }
    }
}
