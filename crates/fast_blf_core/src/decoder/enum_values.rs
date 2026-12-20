//! `VAL_` 枚举值索引：按完整报文 ID（含标准/扩展位）与信号名聚合全部定义。

use std::collections::{BTreeMap, HashMap};

use can_dbc::{Dbc, MessageId, ValueDescription};

/// 一份 DBC 的枚举值索引（无全局状态，随 DBC 解析结果一起构建）。
#[derive(Debug, Clone, Default)]
pub(crate) struct EnumValueIndex {
    by_message: HashMap<MessageId, HashMap<String, Vec<(i64, String)>>>,
}

impl EnumValueIndex {
    /// 仅遍历一次 DBC 的全部 `VAL_` 定义：
    /// * 同一 `(报文 ID, 信号名)` 的多行 `VAL_` 合并到一起；
    /// * 同一原始码重复定义时按文件顺序后定义覆盖；
    /// * 结果按 `i64` 原始码升序排列（BTreeMap 保证）；
    /// * 环境变量等非信号定义直接跳过，未定义返回空表。
    pub(crate) fn from_dbc(dbc: &Dbc) -> Self {
        let mut grouped: HashMap<MessageId, HashMap<String, BTreeMap<i64, String>>> = HashMap::new();
        for entry in &dbc.value_descriptions {
            let ValueDescription::Signal {
                message_id,
                name,
                value_descriptions,
            } = entry
            else {
                continue;
            };
            let values = grouped
                .entry(*message_id)
                .or_default()
                .entry(name.clone())
                .or_default();
            for desc in value_descriptions {
                values.insert(desc.id, desc.description.clone());
            }
        }

        let by_message = grouped
            .into_iter()
            .map(|(message_id, signals)| {
                let signals = signals
                    .into_iter()
                    .map(|(name, values)| (name, values.into_iter().collect::<Vec<_>>()))
                    .collect();
                (message_id, signals)
            })
            .collect();
        Self { by_message }
    }

    /// 查询指定报文与信号的枚举值表；未定义时返回空 `Vec`。
    pub(crate) fn values_for_signal(
        &self,
        message_id: MessageId,
        signal_name: &str,
    ) -> Vec<(i64, String)> {
        self.by_message
            .get(&message_id)
            .and_then(|signals| signals.get(signal_name))
            .cloned()
            .unwrap_or_default()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn parse_dbc(text: &str) -> Dbc {
        Dbc::try_from(text).expect("解析合成 DBC")
    }

    const SPLIT_AND_OVERRIDE_DBC: &str = r#"VERSION ""

BO_ 291 VehSpd: 8 Vector__XXX
 SG_ Spd : 0|16@1+ (1,0) [0|0] "" Vector__XXX
 SG_ NoVal : 16|8@1+ (1,0) [0|0] "" Vector__XXX

VAL_ 291 Spd 2 "第一行" 5 "StateFive" ;
VAL_ 291 Spd 7 "StateSeven" -10 "NegTen" ;
VAL_ 291 Spd 2 "OverrideTwo" ;
"#;

    #[test]
    fn enum_values_merge_split_lines_override_later_negative_and_undefined() {
        let dbc = parse_dbc(SPLIT_AND_OVERRIDE_DBC);
        let index = EnumValueIndex::from_dbc(&dbc);
        let veh_spd = MessageId::Standard(291);

        assert_eq!(
            index.values_for_signal(veh_spd, "Spd"),
            vec![
                (-10, "NegTen".to_string()),
                (2, "OverrideTwo".to_string()),
                (5, "StateFive".to_string()),
                (7, "StateSeven".to_string()),
            ]
        );
        assert!(index.values_for_signal(veh_spd, "NoVal").is_empty());
        assert!(index.values_for_signal(veh_spd, "Missing").is_empty());
        assert!(index
            .values_for_signal(MessageId::Standard(999), "Spd")
            .is_empty());
    }

    const ID_ISOLATION_DBC: &str = r#"VERSION ""

BO_ 100 SameName: 8 Vector__XXX
 SG_ Spd : 0|16@1+ (1,0) [0|0] "" Vector__XXX

BO_ 291 VehSpd: 8 Vector__XXX
 SG_ Spd : 0|16@1+ (1,0) [0|0] "" Vector__XXX

BO_ 2147483939 ExtVehSpd: 8 Vector__XXX
 SG_ Spd : 0|16@1+ (1,0) [0|0] "" Vector__XXX

VAL_ 100 Spd 9 "OtherId" ;
VAL_ 291 Spd 2 "Standard291" ;
VAL_ 2147483939 Spd 42 "Extended291" ;
VAL_ ENV_SIG 1 "EnvOnly" ;
"#;

    #[test]
    fn enum_values_isolate_same_name_ids_and_standard_extended_same_number() {
        let dbc = parse_dbc(ID_ISOLATION_DBC);
        let index = EnumValueIndex::from_dbc(&dbc);

        assert_eq!(
            index.values_for_signal(MessageId::Standard(100), "Spd"),
            vec![(9, "OtherId".to_string())]
        );
        assert_eq!(
            index.values_for_signal(MessageId::Standard(291), "Spd"),
            vec![(2, "Standard291".to_string())]
        );
        assert_eq!(
            index.values_for_signal(MessageId::Extended(291), "Spd"),
            vec![(42, "Extended291".to_string())]
        );
        assert_eq!(
            MessageId::Extended(291).raw(),
            291u32 | (1 << 31),
            "扩展位必须保留"
        );
    }
}
