//! 跨字节位运算解码内核：Intel（小端，LSB0 连续）与 Motorola（大端，MSB0 连续）。
//!
//! 本文件是零依赖纯函数模块，不碰 BLF/DBC/IO，便于用单元测试锁死位序。
//! 位序约定已用 `cantools` 参考实现做过 1440 组随机对拍（见 `docs/DEPS.md` §7），
//! **任何"看起来更直观"的改法都会破坏兼容性，禁止擅自修正**。
//!
//! 契约：`docs/INTERFACE.md` §3。

use crate::error::CoreError;

/// 信号字节序。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ByteOrder {
    /// Intel / Little Endian：`start_bit` 是信号 LSB 的 LSB0 位位置，位在 LSB0 空间连续。
    Intel,
    /// Motorola / Big Endian：DBC 的 `start_bit` 是"字节内从 LSB 数"的位置，
    /// 信号位（MSB→LSB）在 MSB0 索引空间连续排布。
    Motorola,
}

/// 信号数值编码类型（来自 DBC `SIG_VALTYPE_`；默认按整数解码）。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum SignalValueType {
    #[default]
    Integer,
    IeeeFloat32,
    IeeeDouble64,
}

/// 从字节切片中按位序约定取出 `bit_len` 位原始值（O(1) u64 块提取实现）。
///
/// * `start_bit` —— Intel 下是信号 **LSB** 的 LSB0 位位置；Motorola 下是 DBC 语义的
///   "字节内从 LSB 数"的位置（内部先转成 MSB0 索引 `i0`）。
/// * `bit_len` —— 位宽，必须落在 `1..=64`。
///
/// 返回 `Err(BAD_CONFIG)` 的情形（绝不 panic、绝不越界索引）：
/// `bit_len == 0`、`bit_len > 64`、以及按各自判据的越界
/// （Intel: `start_bit + bit_len > data.len()*8`；Motorola: `i0 + bit_len > data.len()*8`）。
#[inline]
pub fn extract_bits(
    data: &[u8],
    start_bit: u32,
    bit_len: u32,
    order: ByteOrder,
) -> Result<u64, CoreError> {
    if bit_len == 0 {
        return Err(CoreError::bad_config("bit_len 必须 >= 1，收到 0"));
    }
    if bit_len > 64 {
        return Err(CoreError::bad_config(format!("bit_len 必须 <= 64，收到 {bit_len}")));
    }

    let total_bits = data.len() as u64 * 8;

    match order {
        ByteOrder::Intel => {
            let start = start_bit as u64;
            let end = start + bit_len as u64;
            if end > total_bits {
                return Err(CoreError::bad_config(format!(
                    "Intel 信号越界：start_bit={start_bit} + bit_len={bit_len} = {end} > {}（数据 {} 字节）",
                    total_bits,
                    data.len()
                )));
            }

            let start_byte = (start / 8) as usize;
            let bit_off = (start % 8) as u32;
            let end_byte = ((end - 1) / 8) as usize;
            let span = end_byte - start_byte + 1;

            let mut buf = [0u8; 8];
            let first_copy = span.min(8);
            buf[..first_copy].copy_from_slice(&data[start_byte..start_byte + first_copy]);
            let mut val = u64::from_le_bytes(buf) >> bit_off;
            if span == 9 {
                // 跨第 9 字节（bit_off > 0 且 bit_off + bit_len > 64）：高位来自第 9 字节低位。
                let extra = data[start_byte + 8] as u64;
                val |= extra << (64 - bit_off);
            }
            let mask = if bit_len == 64 {
                u64::MAX
            } else {
                (1u64 << bit_len) - 1
            };
            Ok(val & mask)
        }
        ByteOrder::Motorola => {
            // DBC start 是"字节内从 LSB 数"的位置 → 转成 MSB0 索引 i0。
            let i0 = 8 * (start_bit as u64 / 8) + (7 - (start_bit as u64 % 8));
            let end = i0 + bit_len as u64;
            if end > total_bits {
                return Err(CoreError::bad_config(format!(
                    "Motorola 信号越界：i0={i0} + bit_len={bit_len} = {end} > {}（数据 {} 字节）",
                    total_bits,
                    data.len()
                )));
            }

            let start_byte = (i0 / 8) as usize;
            let bit_off = (i0 % 8) as u32;
            let end_byte = ((end - 1) / 8) as usize;
            let span = end_byte - start_byte + 1;

            let mut buf = [0u8; 8];
            let first_copy = span.min(8);
            buf[..first_copy].copy_from_slice(&data[start_byte..start_byte + first_copy]);
            let mut val = u64::from_be_bytes(buf) << bit_off;
            if span == 9 {
                // 跨第 9 字节（bit_off > 0 且 bit_off + bit_len > 64）：低位来自第 9 字节高位。
                let extra = data[start_byte + 8] as u64;
                val |= extra >> (8 - bit_off);
            }
            Ok(val >> (64 - bit_len))
        }
    }
}

/// 把原始位值按二补码还原后换算成物理量：`value * factor + offset`。
///
/// * `is_signed == true`：无分支算术右移符号扩展后转 `f64`。
/// * `is_signed == false`：直接 `raw as f64`（注意 IEEE 754 `f64` 有效尾数为 53 位，
///   位宽 > 53 的整数在 `f64` 表达上存在低位精度舍入）。
#[inline]
pub fn decode_physical(raw: u64, bit_len: u32, is_signed: bool, factor: f64, offset: f64) -> f64 {
    decode_physical_typed(raw, bit_len, is_signed, SignalValueType::Integer, factor, offset)
}

/// 按数值编码类型（整数 / IEEE 754 float32 / IEEE 754 double64）把原始位值换算成物理量。
#[inline]
pub fn decode_physical_typed(
    raw: u64,
    bit_len: u32,
    is_signed: bool,
    value_type: SignalValueType,
    factor: f64,
    offset: f64,
) -> f64 {
    let value = match value_type {
        SignalValueType::IeeeFloat32 => f32::from_bits(raw as u32) as f64,
        SignalValueType::IeeeDouble64 => f64::from_bits(raw),
        SignalValueType::Integer => {
            if is_signed {
                if bit_len == 0 {
                    0.0
                } else if bit_len >= 64 {
                    (raw as i64) as f64
                } else {
                    let shift = 64 - bit_len;
                    (((raw << shift) as i64) >> shift) as f64
                }
            } else {
                raw as f64
            }
        }
    };

    value * factor + offset
}

#[cfg(test)]
mod tests {
    use super::*;

    fn assert_close(actual: f64, expected: f64) {
        assert!(
            (actual - expected).abs() < 1e-9,
            "浮点不等：actual={actual}, expected={expected}"
        );
    }

    #[test]
    fn case01_intel_basic_single_byte() {
        let raw = extract_bits(&[0xFF, 0x00], 0, 8, ByteOrder::Intel).unwrap();
        assert_eq!(raw, 0xFF);
    }

    #[test]
    fn case02_intel_cross_byte() {
        let raw = extract_bits(&[0xAB, 0xCD], 4, 12, ByteOrder::Intel).unwrap();
        assert_eq!(raw, 0xCDA);
    }

    #[test]
    fn case03_motorola_whole_byte_identity() {
        let raw = extract_bits(&[0x12, 0x34], 7, 8, ByteOrder::Motorola).unwrap();
        assert_eq!(raw, 0x12);
    }

    #[test]
    fn case04_motorola_cross_byte() {
        let raw = extract_bits(&[0x12, 0x34], 4, 8, ByteOrder::Motorola).unwrap();
        assert_eq!(raw, 0x91);
    }

    #[test]
    fn case05_motorola_cross_byte_signed() {
        let raw = extract_bits(&[0x12, 0x34], 4, 12, ByteOrder::Motorola).unwrap();
        assert_eq!(raw, 0x91A);
        let value = decode_physical(raw, 12, true, 1.0, 0.0);
        assert_close(value, -1766.0);
    }

    #[test]
    fn case06_motorola_8bit_signed_twos_complement() {
        let raw = extract_bits(&[0xF6, 0x00], 7, 8, ByteOrder::Motorola).unwrap();
        assert_eq!(raw, 0xF6);
        let value = decode_physical(raw, 8, true, 1.0, 0.0);
        assert_close(value, -10.0);
    }

    #[test]
    fn case07_decode_12bit_all_ones_signed() {
        let value = decode_physical(0xFFF, 12, true, 1.0, 0.0);
        assert_close(value, -1.0);
    }

    #[test]
    fn case08_motorola_start_zero_trap() {
        let raw = extract_bits(&[0x12, 0x34], 0, 8, ByteOrder::Motorola).unwrap();
        assert_eq!(raw, 0x1A);
    }

    #[test]
    fn case09_intel_64bit_no_shift_overflow() {
        let raw = extract_bits(&[0xFF; 8], 0, 64, ByteOrder::Intel).unwrap();
        assert_eq!(raw, u64::MAX);
    }

    #[test]
    fn case10_intel_out_of_range_err() {
        let result = extract_bits(&[0u8; 8], 60, 8, ByteOrder::Intel);
        assert!(result.is_err(), "越界必须报错，实际得到 {result:?}");
    }

    #[test]
    fn case11_motorola_out_of_range_uses_i0() {
        let result = extract_bits(&[0u8; 1], 0, 8, ByteOrder::Motorola);
        assert!(result.is_err(), "Motorola 越界必须报错，实际得到 {result:?}");
    }

    #[test]
    fn case12_bit_len_zero_is_error() {
        let result = extract_bits(&[0u8; 1], 0, 0, ByteOrder::Intel);
        assert!(result.is_err(), "bit_len=0 必须报错，实际得到 {result:?}");
    }

    #[test]
    fn case13_decode_physical_factor_offset_order() {
        let value = decode_physical(100, 16, false, 0.1, -40.0);
        assert_close(value, -30.0);
    }

    #[test]
    fn case14_unaligned_64bit_span_9_bytes_matches_bitwise_reference() {
        // 防坑：CAN FD 中 64 位信号跨 9 字节边界（Intel 与 Motorola），与逐位参考实现零误差。
        let payload: [u8; 12] = [0x13, 0x57, 0x9B, 0xDF, 0x24, 0x68, 0xAC, 0xF0, 0xA5, 0x5A, 0xC3, 0x3C];
        for bit_len in [1u32, 7, 13, 32, 53, 63, 64] {
            for start_bit in 0u32..24 {
                // Intel 参考
                if (start_bit + bit_len) as usize <= payload.len() * 8 {
                    let mut expected = 0u64;
                    for i in 0..bit_len {
                        let pos = (start_bit + i) as usize;
                        expected |= (((payload[pos / 8] >> (pos % 8)) & 1) as u64) << i;
                    }
                    let actual = extract_bits(&payload, start_bit, bit_len, ByteOrder::Intel).unwrap();
                    assert_eq!(actual, expected, "Intel mismatch start={start_bit} len={bit_len}");
                }
                // Motorola 参考
                let i0 = 8 * (start_bit / 8) + (7 - (start_bit % 8));
                if (i0 + bit_len) as usize <= payload.len() * 8 {
                    let mut expected = 0u64;
                    for k in 0..bit_len {
                        let p = (i0 + k) as usize;
                        expected = (expected << 1) | (((payload[p / 8] >> (7 - (p % 8))) & 1) as u64);
                    }
                    let actual = extract_bits(&payload, start_bit, bit_len, ByteOrder::Motorola).unwrap();
                    assert_eq!(actual, expected, "Motorola mismatch start={start_bit} len={bit_len}");
                }
            }
        }
    }

    #[test]
    fn case15_ieee_float32_and_double64_decode() {
        let f32_val = -123.75f32;
        let f32_bytes = f32_val.to_le_bytes();
        let raw32 = extract_bits(&f32_bytes, 0, 32, ByteOrder::Intel).unwrap();
        let phys32 = decode_physical_typed(raw32, 32, true, SignalValueType::IeeeFloat32, 2.0, 10.0);
        assert_close(phys32, (f32_val as f64) * 2.0 + 10.0);

        let f64_val = 42.125f64;
        let f64_bytes = f64_val.to_be_bytes();
        let raw64 = extract_bits(&f64_bytes, 7, 64, ByteOrder::Motorola).unwrap();
        let phys64 = decode_physical_typed(raw64, 64, true, SignalValueType::IeeeDouble64, 1.0, -2.125);
        assert_close(phys64, 40.0);
    }
}
