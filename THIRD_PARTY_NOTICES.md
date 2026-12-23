# Third-Party Notices & Open-Source Licenses

**Fast BLF Converter** 本身以 [MIT License](LICENSE) 开源发布。

本应用及桌面发行包（Windows 便携版 / macOS `.app`）使用并随包分发以下第三方开源组件。各类开源许可证全文保存在同级目录 [`LICENSES/`](LICENSES/) 与根目录 [`LICENSE`](LICENSE) 中。

---

## 1. PySide6 / shiboken6 / Qt 6.12

- **组件**：PySide6 6.12.0、shiboken6 6.12.0、Qt 6.12（动态链接库）
- **版权声明**：Copyright (C) The Qt Company Ltd. and other contributors.
- **适用许可**：**GNU Lesser General Public License v3.0 (`LGPL-3.0-only`)**
  - 上游 wheel 元数据声明为 `LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only`；本项目仅选用 `LGPL-3.0-only` 授权，并在打包阶段排除仅以 GPL/商业授权提供的 Qt 模块（如 `QtVirtualKeyboard`）及本应用未使用的模块（`QtQml*`、`QtQuick`、`QtPdf`、`QtSvg`、`QtOpenGL`、`QtNetwork`）。
  - 实际使用的 Qt 模块为 `QtCore`、`QtGui`、`QtWidgets`（以及平台运行库依赖，如 macOS/Linux 上被 `QtGui` 动态链接的 `QtDBus`）。
- **许可全文**：[`LICENSES/LGPL-3.0.txt`](LICENSES/LGPL-3.0.txt)（依据 LGPL-3.0 §4(b)，一并随附其引用的基础条款文本 [`LICENSES/GPL-3.0.txt`](LICENSES/GPL-3.0.txt)；仅作 LGPL-3.0 配套文本，本项目本身仍以 MIT 许可发布）
- **开源源码获取地址**：
  - Qt Open Source：https://www.qt.io/download-open-source
  - PySide6 / shiboken6：https://code.qt.io/cgit/pyside/pyside-setup.git/
- **动态库替换说明（LGPL-3.0 合规声明）**：
  - Fast BLF Converter 桌面发行包采用 PyInstaller `onedir` 目录结构动态加载 PySide6、shiboken6 与 Qt 共享库，未对 Qt 进行静态链接，也不限制用户替换动态库。
  - 用户可自行编译同版本兼容的 Qt 6.12 / PySide6 6.12 / shiboken6 6.12 动态库，并直接替换发行目录中的对应动态库文件（Windows 位于 `_internal/PySide6/` 与 `_internal/shiboken6/` 下的 `.dll` / `.pyd`；macOS 位于 `FastBLFConverter.app/Contents/Frameworks/PySide6/` 与 `shiboken6/` 下的 `.framework` / `.dylib` / `.so`），无需重新编译本应用。
  - *(English summary: Fast BLF Converter dynamically links to Qt 6.12, PySide6, and shiboken6 under LGPL-3.0-only. Users are free to replace the bundled Qt / PySide6 / shiboken6 shared libraries in the distribution directory with compatible self-built versions. Official Qt open-source code is available at https://www.qt.io/download-open-source.)*

---

## 2. Apache ECharts 5.5.1

- **组件**：Apache ECharts 5.5.1（UMD 压缩版，位于 `gui/assets/echarts.min.js`，导出离线 HTML 报告时原样内嵌）
- **版权声明**：Copyright The Apache Software Foundation
- **适用许可**：**Apache License 2.0 (`Apache-2.0`)**
- **许可全文**：[`LICENSES/Apache-2.0.txt`](LICENSES/Apache-2.0.txt)
- **溯源与 NOTICE**：[`gui/assets/NOTICE.txt`](gui/assets/NOTICE.txt)（`echarts.min.js` 头部保留完整 ASF 声明，未做任何修改；SHA-256：`e84270bd0cd5bdf60fefc26d00c2a391cb2e81f4d26a7a9ee16185a54773a3cf`）
- **项目主页**：https://echarts.apache.org/

---

## 3. CPython 3.12

- **组件**：CPython 3.12 运行时与标准库（随桌面发行包分发）
- **版权声明**：Copyright (c) 2001–2024 Python Software Foundation. All Rights Reserved.
- **适用许可**：**Python Software Foundation License Version 2 (`PSF-2.0`)**
- **许可全文**：[`LICENSES/PSF-2.0.txt`](LICENSES/PSF-2.0.txt)
- **项目主页**：https://www.python.org/

---

## 4. 随包分发的系统/压缩/加密动态库

桌面打包产物随 Python 运行时附带以下第三方 C 运行时动态库：

| 组件 | 常见动态库文件名 | 许可 | 许可全文 / 项目主页 |
| --- | --- | --- | --- |
| **OpenSSL 3** | `libssl.3.dylib` / `libcrypto.3.dylib` / `libssl-3*.dll` / `libcrypto-3*.dll` | `Apache-2.0` | [`LICENSES/Apache-2.0.txt`](LICENSES/Apache-2.0.txt) · https://www.openssl.org/ |
| **zlib** | `libz.1.dylib` / `zlib*.dll` | `Zlib` | [`LICENSES/Zlib.txt`](LICENSES/Zlib.txt) · https://zlib.net/ |
| **bzip2** | `libbz2.dylib` / `libbz2*.dll` | `bzip2-1.0.6`（BSD 风格宽松许可） | https://sourceware.org/bzip2/ |
| **XZ Utils (liblzma)** | `liblzma.5.dylib` / `liblzma*.dll` | `0BSD`（公共领域 / 宽松许可） | [`LICENSES/0BSD.txt`](LICENSES/0BSD.txt) · https://tukaani.org/xz/ |

---

## 5. Rust 依赖清单（`crates/fast_blf_core`）

<!-- BEGIN RUST CRATES -->
以下清单由 `scripts/gen_third_party_notices.py` 基于 `cargo metadata --format-version 1 --locked --offline` 自动生成（不含开发/测试专用依赖），共 **370** 个 crate 条目（**358** 个不同 crate 名称）。

- 全部运行时与构建期 Rust 依赖均采用宽松开源许可（`MIT`、`Apache-2.0`、`Apache-2.0 WITH LLVM-exception`、`BSD-2-Clause`、`BSD-3-Clause`、`Zlib`、`Unicode-3.0`、`ISC`、`BSL-1.0`、`Unlicense`、`0BSD`、`CC0-1.0`、`MIT-0`）。
- 注：`r-efi` 为三选一许可 `MIT OR Apache-2.0 OR LGPL-2.1-or-later`，本项目按 `MIT` / `Apache-2.0` 选用。
- 对应许可全文保存在本仓库与发行目录的 `LICENSES/` 目录下（项目自身 MIT 许可位于根目录 `LICENSE`）。

| Crate | Version | License | Repository |
| --- | --- | --- | --- |
| `adler2` | `2.0.1` | `0BSD OR MIT OR Apache-2.0` | https://github.com/oyvindln/adler2 |
| `aho-corasick` | `1.1.5` | `Unlicense OR MIT` | https://github.com/BurntSushi/aho-corasick |
| `alloc-no-stdlib` | `2.0.4` | `BSD-3-Clause` | https://github.com/dropbox/rust-alloc-no-stdlib |
| `alloc-stdlib` | `0.2.4` | `BSD-3-Clause` | https://github.com/dropbox/rust-alloc-no-stdlib |
| `allocator-api2` | `0.2.21` | `MIT OR Apache-2.0` | https://github.com/zakarumych/allocator-api2 |
| `android_system_properties` | `0.1.6` | `MIT OR Apache-2.0` | https://github.com/nical/android_system_properties |
| `argminmax` | `0.6.3` | `MIT` | https://github.com/jvdd/argminmax |
| `array-init-cursor` | `0.2.1` | `MIT/Apache-2.0` | https://github.com/planus-org/planus |
| `arrayvec` | `0.7.8` | `MIT OR Apache-2.0` | https://github.com/bluss/arrayvec |
| `async-channel` | `2.5.0` | `Apache-2.0 OR MIT` | https://github.com/smol-rs/async-channel |
| `async-stream` | `0.3.6` | `MIT` | https://github.com/tokio-rs/async-stream |
| `async-stream-impl` | `0.3.6` | `MIT` | https://github.com/tokio-rs/async-stream |
| `async-trait` | `0.1.92` | `MIT OR Apache-2.0` | https://github.com/dtolnay/async-trait |
| `atoi_simd` | `0.18.1` | `MIT OR Apache-2.0` | https://github.com/RoDmitry/atoi_simd |
| `atomic-waker` | `1.1.2` | `Apache-2.0 OR MIT` | https://github.com/smol-rs/atomic-waker |
| `autocfg` | `1.5.1` | `Apache-2.0 OR MIT` | https://github.com/cuviper/autocfg |
| `base64` | `0.22.1` | `MIT OR Apache-2.0` | https://github.com/marshallpierce/rust-base64 |
| `base64` | `0.23.1` | `MIT OR Apache-2.0` | https://github.com/marshallpierce/rust-base64 |
| `bincode` | `2.0.1` | `MIT` | https://github.com/bincode-org/bincode |
| `bincode_derive` | `2.0.1` | `MIT` | https://github.com/bincode-org/bincode |
| `bitflags` | `2.13.2` | `MIT OR Apache-2.0` | https://github.com/bitflags/bitflags |
| `blake3` | `1.8.7` | `CC0-1.0 OR Apache-2.0 OR Apache-2.0 WITH LLVM-exception` | https://github.com/BLAKE3-team/BLAKE3 |
| `blf_asc` | `0.2.0` | `MIT OR Apache-2.0` | https://github.com/chirikoro/blf_asc |
| `block-buffer` | `0.12.1` | `MIT OR Apache-2.0` | https://github.com/RustCrypto/utils |
| `boxcar` | `0.2.14` | `MIT` | https://github.com/ibraheemdev/boxcar |
| `brotli` | `8.0.4` | `BSD-3-Clause AND MIT` | https://github.com/dropbox/rust-brotli |
| `brotli-decompressor` | `5.0.3` | `BSD-3-Clause/MIT` | https://github.com/dropbox/rust-brotli-decompressor |
| `bumpalo` | `3.20.3` | `MIT OR Apache-2.0` | https://github.com/fitzgen/bumpalo |
| `bytemuck` | `1.25.2` | `Zlib OR Apache-2.0 OR MIT` | https://github.com/Lokathor/bytemuck |
| `bytemuck_derive` | `1.12.1` | `Zlib OR Apache-2.0 OR MIT` | https://github.com/Lokathor/bytemuck |
| `byteorder` | `1.5.1` | `Unlicense OR MIT` | https://github.com/BurntSushi/byteorder |
| `bytes` | `1.12.1` | `MIT` | https://github.com/tokio-rs/bytes |
| `calamine` | `0.40.0` | `MIT` | https://github.com/tafia/calamine |
| `can-dbc` | `10.0.0` | `MIT OR Apache-2.0` | https://github.com/oxibus/can-dbc |
| `can-dbc-pest` | `0.8.1` | `MIT OR Apache-2.0` | https://github.com/oxibus/can-dbc-pest |
| `castaway` | `0.2.4` | `MIT` | https://github.com/sagebind/castaway |
| `cc` | `1.8.0` | `MIT OR Apache-2.0` | https://github.com/rust-lang/cc-rs |
| `cfb` | `0.17.0` | `MIT` | https://github.com/mdsteele/rust-cfb |
| `cfg-if` | `1.0.5` | `MIT OR Apache-2.0` | https://github.com/rust-lang/cfg-if |
| `cfg_aliases` | `0.2.2` | `MIT` | https://github.com/katharostech/cfg_aliases |
| `chacha20` | `0.10.2` | `MIT OR Apache-2.0` | https://github.com/RustCrypto/stream-ciphers |
| `chrono` | `0.4.45` | `MIT OR Apache-2.0` | https://github.com/chronotope/chrono |
| `chrono-tz` | `0.10.4` | `MIT OR Apache-2.0` | https://github.com/chronotope/chrono-tz |
| `codepage` | `0.1.3` | `Apache-2.0 OR MIT` | https://github.com/hsivonen/codepage |
| `comfy-table` | `7.2.2` | `MIT` | https://github.com/nukesor/comfy-table |
| `compact_str` | `0.9.1` | `MIT` | https://github.com/ParkMyCar/compact_str |
| `concurrent-queue` | `2.5.0` | `Apache-2.0 OR MIT` | https://github.com/smol-rs/concurrent-queue |
| `const-oid` | `0.10.2` | `Apache-2.0 OR MIT` | https://github.com/RustCrypto/formats |
| `constant_time_eq` | `0.4.2` | `CC0-1.0 OR MIT-0 OR Apache-2.0` | https://github.com/cesarb/constant_time_eq |
| `constant_time_eq` | `0.6.2` | `CC0-1.0 OR MIT-0 OR Apache-2.0` | https://codeberg.org/cesarb/constant_time_eq |
| `core-foundation` | `0.10.1` | `MIT OR Apache-2.0` | https://github.com/servo/core-foundation-rs |
| `core-foundation-sys` | `0.8.7` | `MIT OR Apache-2.0` | https://github.com/servo/core-foundation-rs |
| `core_detect` | `1.0.0` | `MIT/Apache-2.0` | https://github.com/thomcc/core_detect |
| `cpufeatures` | `0.3.1` | `MIT OR Apache-2.0` | https://github.com/RustCrypto/utils |
| `crc32fast` | `1.5.2` | `MIT OR Apache-2.0` | https://github.com/srijs/rust-crc32fast |
| `crossbeam-channel` | `0.5.17` | `MIT OR Apache-2.0` | https://github.com/crossbeam-rs/crossbeam |
| `crossbeam-deque` | `0.8.8` | `MIT OR Apache-2.0` | https://github.com/crossbeam-rs/crossbeam |
| `crossbeam-epoch` | `0.9.21` | `MIT OR Apache-2.0` | https://github.com/crossbeam-rs/crossbeam |
| `crossbeam-queue` | `0.3.14` | `MIT OR Apache-2.0` | https://github.com/crossbeam-rs/crossbeam |
| `crossbeam-utils` | `0.8.23` | `MIT OR Apache-2.0` | https://github.com/crossbeam-rs/crossbeam |
| `crossterm` | `0.29.0` | `MIT` | https://github.com/crossterm-rs/crossterm |
| `crossterm_winapi` | `0.9.1` | `MIT` | https://github.com/crossterm-rs/crossterm-winapi |
| `crunchy` | `0.2.4` | `MIT` | https://github.com/eira-fransham/crunchy |
| `crypto-common` | `0.2.2` | `MIT OR Apache-2.0` | https://github.com/RustCrypto/traits |
| `debug_unsafe` | `0.1.4` | `MIT OR Apache-2.0` | https://github.com/RoDmitry/debug_unsafe |
| `digest` | `0.11.3` | `MIT OR Apache-2.0` | https://github.com/RustCrypto/traits |
| `digest-io` | `0.1.0` | `MIT OR Apache-2.0` | https://github.com/RustCrypto/utils |
| `displaydoc` | `0.2.7` | `MIT OR Apache-2.0` | https://github.com/yaahc/displaydoc |
| `document-features` | `0.2.12` | `MIT OR Apache-2.0` | https://github.com/slint-ui/document-features |
| `dyn-clone` | `1.0.20` | `MIT OR Apache-2.0` | https://github.com/dtolnay/dyn-clone |
| `either` | `1.19.0` | `MIT OR Apache-2.0` | https://github.com/rayon-rs/either |
| `encoding_rs` | `0.8.42` | `(Apache-2.0 OR MIT) AND BSD-3-Clause` | https://github.com/hsivonen/encoding_rs |
| `equivalent` | `1.0.3` | `Apache-2.0 OR MIT` | https://github.com/indexmap-rs/equivalent |
| `errno` | `0.3.14` | `MIT OR Apache-2.0` | https://github.com/lambda-fairy/rust-errno |
| `ethnum` | `1.5.3` | `MIT OR Apache-2.0` | https://github.com/nlordell/ethnum-rs |
| `event-listener` | `5.4.2` | `Apache-2.0 OR MIT` | https://github.com/smol-rs/event-listener |
| `event-listener-strategy` | `0.5.4` | `Apache-2.0 OR MIT` | https://github.com/smol-rs/event-listener-strategy |
| `fallible-streaming-iterator` | `0.1.9` | `MIT/Apache-2.0` | https://github.com/sfackler/fallible-streaming-iterator |
| `fast-float2` | `0.2.4` | `MIT OR Apache-2.0` | https://github.com/Alexhuszagh/fast-float-rust |
| `fastrand` | `2.5.0` | `Apache-2.0 OR MIT` | https://github.com/smol-rs/fastrand |
| `find-msvc-tools` | `0.1.14` | `MIT OR Apache-2.0` | https://github.com/rust-lang/cc-rs |
| `flate2` | `1.1.10` | `MIT OR Apache-2.0` | https://github.com/rust-lang/flate2-rs |
| `fnv` | `1.0.7` | `Apache-2.0 / MIT` | https://github.com/servo/rust-fnv |
| `foldhash` | `0.1.5` | `Zlib` | https://github.com/orlp/foldhash |
| `foldhash` | `0.2.0` | `Zlib` | https://github.com/orlp/foldhash |
| `form_urlencoded` | `1.2.2` | `MIT OR Apache-2.0` | https://github.com/servo/rust-url |
| `fs4` | `1.1.0` | `MIT OR Apache-2.0` | https://github.com/al8n/fs4 |
| `futures` | `0.3.34` | `MIT OR Apache-2.0` | https://github.com/rust-lang/futures-rs |
| `futures-channel` | `0.3.34` | `MIT OR Apache-2.0` | https://github.com/rust-lang/futures-rs |
| `futures-core` | `0.3.34` | `MIT OR Apache-2.0` | https://github.com/rust-lang/futures-rs |
| `futures-executor` | `0.3.34` | `MIT OR Apache-2.0` | https://github.com/rust-lang/futures-rs |
| `futures-io` | `0.3.34` | `MIT OR Apache-2.0` | https://github.com/rust-lang/futures-rs |
| `futures-macro` | `0.3.34` | `MIT OR Apache-2.0` | https://github.com/rust-lang/futures-rs |
| `futures-sink` | `0.3.34` | `MIT OR Apache-2.0` | https://github.com/rust-lang/futures-rs |
| `futures-task` | `0.3.34` | `MIT OR Apache-2.0` | https://github.com/rust-lang/futures-rs |
| `futures-util` | `0.3.34` | `MIT OR Apache-2.0` | https://github.com/rust-lang/futures-rs |
| `getrandom` | `0.2.17` | `MIT OR Apache-2.0` | https://github.com/rust-random/getrandom |
| `getrandom` | `0.4.3` | `MIT OR Apache-2.0` | https://github.com/rust-random/getrandom |
| `glob` | `0.3.4` | `MIT OR Apache-2.0` | https://github.com/rust-lang/glob |
| `h2` | `0.4.20` | `MIT` | https://github.com/hyperium/h2 |
| `half` | `2.7.1` | `MIT OR Apache-2.0` | https://github.com/VoidStarKat/half-rs |
| `hashbrown` | `0.15.5` | `MIT OR Apache-2.0` | https://github.com/rust-lang/hashbrown |
| `hashbrown` | `0.17.1` | `MIT OR Apache-2.0` | https://github.com/rust-lang/hashbrown |
| `heck` | `0.5.0` | `MIT OR Apache-2.0` | https://github.com/withoutboats/heck |
| `hex` | `0.4.3` | `MIT OR Apache-2.0` | https://github.com/KokaKiwi/rust-hex |
| `home` | `0.5.12` | `MIT OR Apache-2.0` | https://github.com/rust-lang/cargo |
| `http` | `1.5.0` | `MIT OR Apache-2.0` | https://github.com/hyperium/http |
| `http-body` | `1.1.0` | `MIT` | https://github.com/hyperium/http-body |
| `http-body-util` | `0.1.5` | `MIT` | https://github.com/hyperium/http-body |
| `httparse` | `1.10.1` | `MIT OR Apache-2.0` | https://github.com/seanmonstar/httparse |
| `humantime` | `2.4.0` | `MIT OR Apache-2.0` | https://github.com/chronotope/humantime |
| `hybrid-array` | `0.4.15` | `MIT OR Apache-2.0` | https://github.com/RustCrypto/hybrid-array |
| `hyper` | `1.12.0` | `MIT` | https://github.com/hyperium/hyper |
| `hyper-rustls` | `0.27.10` | `Apache-2.0 OR ISC OR MIT` | https://github.com/rustls/hyper-rustls |
| `hyper-util` | `0.1.21` | `MIT` | https://github.com/hyperium/hyper-util |
| `iana-time-zone` | `0.1.65` | `MIT OR Apache-2.0` | https://github.com/strawlab/iana-time-zone |
| `iana-time-zone-haiku` | `0.1.2` | `MIT OR Apache-2.0` | https://github.com/strawlab/iana-time-zone |
| `icu_collections` | `2.3.0` | `Unicode-3.0` | https://github.com/unicode-org/icu4x |
| `icu_locale_core` | `2.3.0` | `Unicode-3.0` | https://github.com/unicode-org/icu4x |
| `icu_normalizer` | `2.3.0` | `Unicode-3.0` | https://github.com/unicode-org/icu4x |
| `icu_normalizer_data` | `2.3.0` | `Unicode-3.0` | https://github.com/unicode-org/icu4x |
| `icu_properties` | `2.3.0` | `Unicode-3.0` | https://github.com/unicode-org/icu4x |
| `icu_properties_data` | `2.3.0` | `Unicode-3.0` | https://github.com/unicode-org/icu4x |
| `icu_provider` | `2.3.1` | `Unicode-3.0` | https://github.com/unicode-org/icu4x |
| `idna` | `1.1.0` | `MIT OR Apache-2.0` | https://github.com/servo/rust-url/ |
| `idna_adapter` | `1.2.2` | `Apache-2.0 OR MIT` | https://github.com/hsivonen/idna_adapter |
| `indexmap` | `2.14.2` | `Apache-2.0 OR MIT` | https://github.com/indexmap-rs/indexmap |
| `ipnet` | `2.12.2` | `MIT OR Apache-2.0` | https://github.com/krisprice/ipnet |
| `itertools` | `0.14.0` | `MIT OR Apache-2.0` | https://github.com/rust-itertools/itertools |
| `itoa` | `1.0.18` | `MIT OR Apache-2.0` | https://github.com/dtolnay/itoa |
| `jobserver` | `0.1.35` | `MIT OR Apache-2.0` | https://github.com/rust-lang/jobserver-rs |
| `js-sys` | `0.3.106` | `MIT OR Apache-2.0` | https://github.com/wasm-bindgen/wasm-bindgen/tree/master/crates/js-sys |
| `libc` | `0.2.190` | `MIT OR Apache-2.0` | https://github.com/rust-lang/libc |
| `libm` | `0.2.16` | `MIT` | https://github.com/rust-lang/compiler-builtins |
| `linux-raw-sys` | `0.12.1` | `Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT` | https://github.com/sunfishcode/linux-raw-sys |
| `litemap` | `0.8.3` | `Unicode-3.0` | https://github.com/unicode-org/icu4x |
| `litrs` | `1.0.1` | `MIT OR Apache-2.0` | https://github.com/LukasKalbertodt/litrs |
| `lock_api` | `0.4.14` | `MIT OR Apache-2.0` | https://github.com/Amanieu/parking_lot |
| `log` | `0.4.34` | `MIT OR Apache-2.0` | https://github.com/rust-lang/log |
| `lru-slab` | `0.1.3` | `MIT OR Apache-2.0 OR Zlib` | https://github.com/Ralith/lru-slab |
| `lz4` | `1.28.1` | `MIT` | https://github.com/10xGenomics/lz4-rs |
| `lz4-sys` | `1.11.1+lz4-1.10.0` | `MIT` | https://github.com/10xGenomics/lz4-rs |
| `memchr` | `2.8.3` | `Unlicense OR MIT` | https://github.com/BurntSushi/memchr |
| `memmap2` | `0.9.11` | `MIT OR Apache-2.0` | https://github.com/RazrFalcon/memmap2-rs |
| `miniz_oxide` | `0.9.1` | `MIT OR Zlib OR Apache-2.0` | https://github.com/Frommi/miniz_oxide/tree/master/miniz_oxide |
| `mio` | `1.2.4` | `MIT` | https://github.com/tokio-rs/mio |
| `multiversion_no_op` | `1.0.0` | `Apache-2.0 OR MIT` | https://github.com/hsivonen/multiversion_no_op |
| `nix` | `0.32.0` | `MIT` | https://github.com/nix-rust/nix |
| `now` | `0.1.3` | `MIT` | https://github.com/Kilerd/now |
| `ntapi` | `0.4.3` | `Apache-2.0 OR MIT` | https://github.com/MSxDOS/ntapi |
| `num-derive` | `0.4.2` | `MIT OR Apache-2.0` | https://github.com/rust-num/num-derive |
| `num-traits` | `0.2.19` | `MIT OR Apache-2.0` | https://github.com/rust-num/num-traits |
| `objc2-core-foundation` | `0.3.2` | `Zlib OR Apache-2.0 OR MIT` | https://github.com/madsmtm/objc2 |
| `objc2-io-kit` | `0.3.2` | `Zlib OR Apache-2.0 OR MIT` | https://github.com/madsmtm/objc2 |
| `object_store` | `0.13.2` | `MIT/Apache-2.0` | https://github.com/apache/arrow-rs-object-store |
| `once_cell` | `1.21.4` | `MIT OR Apache-2.0` | https://github.com/matklad/once_cell |
| `openssl-probe` | `0.2.1` | `MIT OR Apache-2.0` | https://github.com/rustls/openssl-probe |
| `parking` | `2.2.1` | `Apache-2.0 OR MIT` | https://github.com/smol-rs/parking |
| `parking_lot` | `0.12.5` | `MIT OR Apache-2.0` | https://github.com/Amanieu/parking_lot |
| `parking_lot_core` | `0.9.12` | `MIT OR Apache-2.0` | https://github.com/Amanieu/parking_lot |
| `percent-encoding` | `2.3.2` | `MIT OR Apache-2.0` | https://github.com/servo/rust-url/ |
| `pest` | `2.9.3` | `MIT OR Apache-2.0` | https://github.com/pest-parser/pest |
| `pest_derive` | `2.9.3` | `MIT OR Apache-2.0` | https://github.com/pest-parser/pest |
| `pest_generator` | `2.9.3` | `MIT OR Apache-2.0` | https://github.com/pest-parser/pest |
| `pest_meta` | `2.9.3` | `MIT OR Apache-2.0` | https://github.com/pest-parser/pest |
| `phf` | `0.12.1` | `MIT` | https://github.com/rust-phf/rust-phf |
| `phf_shared` | `0.12.1` | `MIT` | https://github.com/rust-phf/rust-phf |
| `pin-project-lite` | `0.2.17` | `Apache-2.0 OR MIT` | https://github.com/taiki-e/pin-project-lite |
| `pkg-config` | `0.3.34` | `MIT OR Apache-2.0` | https://github.com/rust-lang/pkg-config-rs |
| `planus` | `1.1.1` | `MIT/Apache-2.0` | https://github.com/planus-org/planus |
| `polars` | `0.55.2` | `MIT` | https://github.com/pola-rs/polars |
| `polars-arrow` | `0.55.2` | `MIT AND Apache-2.0` | https://github.com/pola-rs/polars |
| `polars-arrow-format` | `0.2.1` | `Apache-2.0` | https://github.com/pola-rs/arrow-format |
| `polars-async` | `0.55.2` | `MIT` | https://github.com/pola-rs/polars |
| `polars-buffer` | `0.55.2` | `MIT` | https://github.com/pola-rs/polars |
| `polars-compute` | `0.55.2` | `MIT` | https://github.com/pola-rs/polars |
| `polars-config` | `0.55.2` | `MIT` | https://github.com/pola-rs/polars |
| `polars-core` | `0.55.2` | `MIT` | https://github.com/pola-rs/polars |
| `polars-dtype` | `0.55.2` | `MIT` | https://github.com/pola-rs/polars |
| `polars-error` | `0.55.2` | `MIT` | https://github.com/pola-rs/polars |
| `polars-expr` | `0.55.2` | `MIT` | https://github.com/pola-rs/polars |
| `polars-io` | `0.55.2` | `MIT` | https://github.com/pola-rs/polars |
| `polars-lazy` | `0.55.2` | `MIT` | https://github.com/pola-rs/polars |
| `polars-mem-engine` | `0.55.2` | `MIT` | https://github.com/pola-rs/polars |
| `polars-ooc` | `0.55.2` | `MIT` | https://github.com/pola-rs/polars |
| `polars-ops` | `0.55.2` | `MIT` | https://github.com/pola-rs/polars |
| `polars-parquet` | `0.55.2` | `MIT AND Apache-2.0` | https://github.com/pola-rs/polars |
| `polars-parquet-format` | `0.1.0` | `MIT AND Apache-2.0` | https://github.com/pola-rs/parquet-format |
| `polars-plan` | `0.55.2` | `MIT` | https://github.com/pola-rs/polars |
| `polars-row` | `0.55.2` | `MIT` | https://github.com/pola-rs/polars |
| `polars-schema` | `0.55.2` | `MIT` | https://github.com/pola-rs/polars |
| `polars-sql` | `0.55.2` | `MIT` | https://github.com/pola-rs/polars |
| `polars-stream` | `0.55.2` | `MIT` | https://github.com/pola-rs/polars |
| `polars-time` | `0.55.2` | `MIT` | https://github.com/pola-rs/polars |
| `polars-utils` | `0.55.2` | `MIT` | https://github.com/pola-rs/polars |
| `portable-atomic` | `1.15.0` | `Apache-2.0 OR MIT` | https://github.com/taiki-e/portable-atomic |
| `potential_utf` | `0.1.6` | `Unicode-3.0` | https://github.com/unicode-org/icu4x |
| `proc-macro2` | `1.0.107` | `MIT OR Apache-2.0` | https://github.com/dtolnay/proc-macro2 |
| `psm` | `0.1.24` | `MIT OR Apache-2.0` | https://github.com/rust-lang/stacker/ |
| `pyo3` | `0.30.1` | `MIT OR Apache-2.0` | https://github.com/pyo3/pyo3 |
| `pyo3-build-config` | `0.30.1` | `MIT OR Apache-2.0` | https://github.com/pyo3/pyo3 |
| `pyo3-ffi` | `0.30.1` | `MIT OR Apache-2.0` | https://github.com/pyo3/pyo3 |
| `pyo3-macros` | `0.30.1` | `MIT OR Apache-2.0` | https://github.com/pyo3/pyo3 |
| `pyo3-macros-backend` | `0.30.1` | `MIT OR Apache-2.0` | https://github.com/pyo3/pyo3 |
| `quick-xml` | `0.39.4` | `MIT` | https://github.com/tafia/quick-xml |
| `quick-xml` | `0.42.0` | `MIT` | https://github.com/tafia/quick-xml |
| `quinn` | `0.11.12` | `MIT OR Apache-2.0` | https://github.com/quinn-rs/quinn |
| `quinn-proto` | `0.11.19` | `MIT OR Apache-2.0` | https://github.com/quinn-rs/quinn |
| `quinn-udp` | `0.5.16` | `MIT OR Apache-2.0` | https://github.com/quinn-rs/quinn |
| `quote` | `1.0.47` | `MIT OR Apache-2.0` | https://github.com/dtolnay/quote |
| `r-efi` | `6.0.0` | `MIT OR Apache-2.0 OR LGPL-2.1-or-later` | https://github.com/r-efi/r-efi |
| `rand` | `0.10.3` | `MIT OR Apache-2.0` | https://github.com/rust-random/rand |
| `rand_core` | `0.10.1` | `MIT OR Apache-2.0` | https://github.com/rust-random/rand_core |
| `rand_distr` | `0.6.0` | `MIT OR Apache-2.0` | https://github.com/rust-random/rand_distr |
| `rand_pcg` | `0.10.2` | `MIT OR Apache-2.0` | https://github.com/rust-random/rngs |
| `raw-cpuid` | `11.6.0` | `MIT` | https://github.com/gz/rust-cpuid |
| `rayon` | `1.12.0` | `MIT OR Apache-2.0` | https://github.com/rayon-rs/rayon |
| `rayon-core` | `1.13.0` | `MIT OR Apache-2.0` | https://github.com/rayon-rs/rayon |
| `recursive` | `0.1.1` | `MIT` | https://github.com/orlp/recursive |
| `recursive-proc-macro-impl` | `0.1.1` | `MIT` | https://github.com/orlp/recursive |
| `redox_syscall` | `0.5.18` | `MIT` | https://gitlab.redox-os.org/redox-os/syscall |
| `regex` | `1.13.1` | `MIT OR Apache-2.0` | https://github.com/rust-lang/regex |
| `regex-automata` | `0.4.18` | `MIT OR Apache-2.0` | https://github.com/rust-lang/regex |
| `regex-syntax` | `0.8.11` | `MIT OR Apache-2.0` | https://github.com/rust-lang/regex |
| `reqwest` | `0.12.28` | `MIT OR Apache-2.0` | https://github.com/seanmonstar/reqwest |
| `ring` | `0.17.14` | `Apache-2.0 AND ISC` | https://github.com/briansmith/ring |
| `rmp` | `0.8.15` | `MIT` | https://github.com/3Hren/msgpack-rust |
| `rmp-serde` | `1.3.1` | `MIT` | https://github.com/3Hren/msgpack-rust |
| `rust_xlsxwriter` | `0.99.1` | `MIT OR Apache-2.0` | https://github.com/jmcnamara/rust_xlsxwriter |
| `rustc-hash` | `2.1.3` | `Apache-2.0 OR MIT` | https://github.com/rust-lang/rustc-hash |
| `rustix` | `1.1.5` | `Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT` | https://github.com/bytecodealliance/rustix |
| `rustls` | `0.23.46` | `Apache-2.0 OR ISC OR MIT` | https://github.com/rustls/rustls |
| `rustls-native-certs` | `0.8.5` | `Apache-2.0 OR ISC OR MIT` | https://github.com/rustls/rustls-native-certs |
| `rustls-pki-types` | `1.15.1` | `MIT OR Apache-2.0` | https://github.com/rustls/pki-types |
| `rustls-webpki` | `0.103.15` | `ISC` | https://github.com/rustls/webpki |
| `rustversion` | `1.0.23` | `MIT OR Apache-2.0` | https://github.com/dtolnay/rustversion |
| `ryu` | `1.0.23` | `Apache-2.0 OR BSL-1.0` | https://github.com/dtolnay/ryu |
| `same-file` | `1.0.6` | `Unlicense/MIT` | https://github.com/BurntSushi/same-file |
| `schannel` | `0.1.29` | `MIT` | https://github.com/steffengy/schannel-rs |
| `scopeguard` | `1.2.0` | `MIT OR Apache-2.0` | https://github.com/bluss/scopeguard |
| `security-framework` | `3.7.0` | `MIT OR Apache-2.0` | https://github.com/kornelski/rust-security-framework |
| `security-framework-sys` | `2.17.0` | `MIT OR Apache-2.0` | https://github.com/kornelski/rust-security-framework |
| `serde` | `1.0.229` | `MIT OR Apache-2.0` | https://github.com/serde-rs/serde |
| `serde_core` | `1.0.229` | `MIT OR Apache-2.0` | https://github.com/serde-rs/serde |
| `serde_derive` | `1.0.229` | `MIT OR Apache-2.0` | https://github.com/serde-rs/serde |
| `serde_json` | `1.0.157` | `MIT OR Apache-2.0` | https://github.com/serde-rs/json |
| `serde_stacker` | `0.1.14` | `MIT OR Apache-2.0` | https://github.com/dtolnay/serde-stacker |
| `serde_urlencoded` | `0.7.1` | `MIT/Apache-2.0` | https://github.com/nox/serde_urlencoded |
| `sha2` | `0.11.1` | `MIT OR Apache-2.0` | https://github.com/RustCrypto/hashes |
| `shlex` | `2.0.1` | `MIT OR Apache-2.0` | https://github.com/comex/rust-shlex |
| `signal-hook` | `0.4.5` | `MIT OR Apache-2.0` | https://github.com/vorner/signal-hook |
| `signal-hook-registry` | `1.4.8` | `MIT OR Apache-2.0` | https://github.com/vorner/signal-hook |
| `simd-adler32` | `0.3.10` | `MIT` | https://github.com/mcountryman/simd-adler32 |
| `simdutf8` | `0.1.5` | `MIT OR Apache-2.0` | https://github.com/rusticstuff/simdutf8 |
| `siphasher` | `1.0.4` | `MIT OR Apache-2.0` | https://github.com/jedisct1/rust-siphash |
| `slab` | `0.4.12` | `MIT` | https://github.com/tokio-rs/slab |
| `slotmap` | `1.1.1` | `Zlib` | https://github.com/orlp/slotmap |
| `smallvec` | `1.16.3` | `MIT OR Apache-2.0` | https://github.com/servo/rust-smallvec |
| `snap` | `1.1.2` | `BSD-3-Clause` | https://github.com/BurntSushi/rust-snappy |
| `socket2` | `0.6.5` | `MIT OR Apache-2.0` | https://github.com/rust-lang/socket2 |
| `sqlparser` | `0.62.0` | `Apache-2.0` | https://github.com/apache/datafusion-sqlparser-rs |
| `sqlparser_derive` | `0.5.0` | `Apache-2.0` | https://github.com/sqlparser-rs/sqlparser-rs |
| `stable_deref_trait` | `1.2.1` | `MIT OR Apache-2.0` | https://github.com/storyyeller/stable_deref_trait |
| `stacker` | `0.1.25` | `MIT OR Apache-2.0` | https://github.com/rust-lang/stacker |
| `static_assertions` | `1.1.0` | `MIT OR Apache-2.0` | https://github.com/nvzqz/static-assertions-rs |
| `streaming-decompression` | `0.1.2` | `Apache-2.0` | https://github.com/jorgecarleitao/streaming-decompressor |
| `streaming-iterator` | `0.1.9` | `MIT OR Apache-2.0` | https://github.com/sfackler/streaming-iterator |
| `strength_reduce` | `0.2.4` | `MIT OR Apache-2.0` | http://github.com/ejmahler/strength_reduce |
| `strum_macros` | `0.28.0` | `MIT` | https://github.com/Peternator7/strum |
| `subtle` | `2.6.1` | `BSD-3-Clause` | https://github.com/dalek-cryptography/subtle |
| `syn` | `2.0.119` | `MIT OR Apache-2.0` | https://github.com/dtolnay/syn |
| `syn` | `3.0.9` | `MIT OR Apache-2.0` | https://github.com/dtolnay/syn |
| `sync_wrapper` | `1.0.2` | `Apache-2.0` | https://github.com/Actyx/sync_wrapper |
| `synstructure` | `0.14.0` | `MIT` | https://github.com/mystor/synstructure |
| `sysinfo` | `0.39.6` | `MIT` | https://github.com/GuillaumeGomez/sysinfo |
| `target-lexicon` | `0.13.5` | `Apache-2.0 WITH LLVM-exception` | https://github.com/bytecodealliance/target-lexicon |
| `tempfile` | `3.27.0` | `MIT OR Apache-2.0` | https://github.com/Stebalien/tempfile |
| `thiserror` | `2.0.21` | `MIT OR Apache-2.0` | https://github.com/dtolnay/thiserror |
| `thiserror-impl` | `2.0.21` | `MIT OR Apache-2.0` | https://github.com/dtolnay/thiserror |
| `thread_local` | `1.1.10` | `MIT OR Apache-2.0` | https://github.com/Amanieu/thread_local-rs |
| `tinystr` | `0.8.4` | `Unicode-3.0` | https://github.com/unicode-org/icu4x |
| `tinyvec` | `1.13.3` | `Zlib OR Apache-2.0 OR MIT` | https://github.com/Lokathor/tinyvec |
| `tokio` | `1.53.3` | `MIT` | https://github.com/tokio-rs/tokio |
| `tokio-macros` | `2.7.2` | `MIT` | https://github.com/tokio-rs/tokio |
| `tokio-rustls` | `0.26.6` | `MIT OR Apache-2.0` | https://github.com/rustls/tokio-rustls |
| `tokio-util` | `0.7.20` | `MIT` | https://github.com/tokio-rs/tokio |
| `tower` | `0.5.3` | `MIT` | https://github.com/tower-rs/tower |
| `tower-http` | `0.6.11` | `MIT` | https://github.com/tower-rs/tower-http |
| `tower-layer` | `0.3.3` | `MIT` | https://github.com/tower-rs/tower |
| `tower-service` | `0.3.3` | `MIT` | https://github.com/tower-rs/tower |
| `tracing` | `0.1.44` | `MIT` | https://github.com/tokio-rs/tracing |
| `tracing-attributes` | `0.1.31` | `MIT` | https://github.com/tokio-rs/tracing |
| `tracing-core` | `0.1.36` | `MIT` | https://github.com/tokio-rs/tracing |
| `try-lock` | `0.2.5` | `MIT` | https://github.com/seanmonstar/try-lock |
| `typed-path` | `0.12.3` | `MIT OR Apache-2.0` | https://github.com/chipsenkbeil/typed-path |
| `typed-path` | `0.13.0` | `MIT OR Apache-2.0` | https://github.com/chipsenkbeil/typed-path |
| `typenum` | `1.20.1` | `MIT OR Apache-2.0` | https://github.com/paholg/typenum |
| `ucd-trie` | `0.1.7` | `MIT OR Apache-2.0` | https://github.com/BurntSushi/ucd-generate |
| `unicode-ident` | `1.0.27` | `(MIT OR Apache-2.0) AND Unicode-3.0` | https://github.com/dtolnay/unicode-ident |
| `unicode-normalization` | `0.1.25` | `MIT OR Apache-2.0` | https://github.com/unicode-rs/unicode-normalization |
| `unicode-reverse` | `1.0.9` | `MIT OR Apache-2.0` | https://github.com/mbrubeck/unicode-reverse |
| `unicode-segmentation` | `1.13.3` | `MIT OR Apache-2.0` | https://github.com/unicode-rs/unicode-segmentation |
| `unicode-width` | `0.2.2` | `MIT OR Apache-2.0` | https://github.com/unicode-rs/unicode-width |
| `untrusted` | `0.9.0` | `ISC` | https://github.com/briansmith/untrusted |
| `unty` | `0.0.4` | `MIT OR Apache-2.0` | https://github.com/bincode-org/unty |
| `url` | `2.5.8` | `MIT OR Apache-2.0` | https://github.com/servo/rust-url |
| `utf8_iter` | `1.0.4` | `Apache-2.0 OR MIT` | https://github.com/hsivonen/utf8_iter |
| `uuid` | `1.28.0` | `Apache-2.0 OR MIT` | https://github.com/uuid-rs/uuid |
| `version_check` | `0.9.5` | `MIT/Apache-2.0` | https://github.com/SergioBenitez/version_check |
| `virtue` | `0.0.18` | `MIT` | https://github.com/bincode-org/virtue |
| `walkdir` | `2.5.0` | `Unlicense/MIT` | https://github.com/BurntSushi/walkdir |
| `want` | `0.3.2` | `MIT` | https://github.com/seanmonstar/want |
| `wasi` | `0.11.1+wasi-snapshot-preview1` | `Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT` | https://github.com/bytecodealliance/wasi |
| `wasm-bindgen` | `0.2.129` | `MIT OR Apache-2.0` | https://github.com/wasm-bindgen/wasm-bindgen |
| `wasm-bindgen-futures` | `0.4.79` | `MIT OR Apache-2.0` | https://github.com/wasm-bindgen/wasm-bindgen/tree/master/crates/futures |
| `wasm-bindgen-macro` | `0.2.129` | `MIT OR Apache-2.0` | https://github.com/wasm-bindgen/wasm-bindgen/tree/master/crates/macro |
| `wasm-bindgen-macro-support` | `0.2.129` | `MIT OR Apache-2.0` | https://github.com/wasm-bindgen/wasm-bindgen/tree/main/crates/macro-support |
| `wasm-bindgen-shared` | `0.2.129` | `MIT OR Apache-2.0` | https://github.com/wasm-bindgen/wasm-bindgen/tree/master/crates/shared |
| `wasm-streams` | `0.4.2` | `MIT OR Apache-2.0` | https://github.com/MattiasBuelens/wasm-streams/ |
| `web-sys` | `0.3.106` | `MIT OR Apache-2.0` | https://github.com/wasm-bindgen/wasm-bindgen/tree/master/crates/web-sys |
| `web-time` | `1.1.0` | `MIT OR Apache-2.0` | https://github.com/daxpedda/web-time |
| `winapi` | `0.3.9` | `MIT/Apache-2.0` | https://github.com/retep998/winapi-rs |
| `winapi-i686-pc-windows-gnu` | `0.4.0` | `MIT/Apache-2.0` | https://github.com/retep998/winapi-rs |
| `winapi-util` | `0.1.11` | `Unlicense OR MIT` | https://github.com/BurntSushi/winapi-util |
| `winapi-x86_64-pc-windows-gnu` | `0.4.0` | `MIT/Apache-2.0` | https://github.com/retep998/winapi-rs |
| `windows` | `0.62.2` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `windows-collections` | `0.3.2` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `windows-core` | `0.62.2` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `windows-future` | `0.3.2` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `windows-implement` | `0.60.2` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `windows-interface` | `0.59.3` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `windows-link` | `0.2.1` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `windows-numerics` | `0.3.1` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `windows-result` | `0.4.1` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `windows-strings` | `0.5.1` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `windows-sys` | `0.52.0` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `windows-sys` | `0.61.2` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `windows-targets` | `0.52.6` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `windows-threading` | `0.2.1` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `windows_aarch64_gnullvm` | `0.52.6` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `windows_aarch64_msvc` | `0.52.6` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `windows_i686_gnu` | `0.52.6` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `windows_i686_gnullvm` | `0.52.6` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `windows_i686_msvc` | `0.52.6` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `windows_x86_64_gnu` | `0.52.6` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `windows_x86_64_gnullvm` | `0.52.6` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `windows_x86_64_msvc` | `0.52.6` | `MIT OR Apache-2.0` | https://github.com/microsoft/windows-rs |
| `writeable` | `0.6.4` | `Unicode-3.0` | https://github.com/unicode-org/icu4x |
| `xxhash-rust` | `0.8.19` | `BSL-1.0` | https://github.com/DoumanAsh/xxhash-rust |
| `yoke` | `0.8.3` | `Unicode-3.0` | https://github.com/unicode-org/icu4x |
| `yoke-derive` | `0.8.4` | `Unicode-3.0` | https://github.com/unicode-org/icu4x |
| `zerocopy` | `0.8.63` | `BSD-2-Clause OR Apache-2.0 OR MIT` | https://github.com/google/zerocopy |
| `zerocopy-derive` | `0.8.63` | `BSD-2-Clause OR Apache-2.0 OR MIT` | https://github.com/google/zerocopy |
| `zerofrom` | `0.1.8` | `Unicode-3.0` | https://github.com/unicode-org/icu4x |
| `zerofrom-derive` | `0.1.8` | `Unicode-3.0` | https://github.com/unicode-org/icu4x |
| `zeroize` | `1.9.1` | `Apache-2.0 OR MIT` | https://github.com/RustCrypto/utils |
| `zeroize_derive` | `1.5.0` | `Apache-2.0 OR MIT` | https://github.com/RustCrypto/utils |
| `zerotrie` | `0.2.5` | `Unicode-3.0` | https://github.com/unicode-org/icu4x |
| `zerovec` | `0.11.8` | `Unicode-3.0` | https://github.com/unicode-org/icu4x |
| `zerovec-derive` | `0.11.6` | `Unicode-3.0` | https://github.com/unicode-org/icu4x |
| `zip` | `8.6.0` | `MIT` | https://github.com/zip-rs/zip2 |
| `zip` | `9.10.1` | `MIT` | https://github.com/zip-rs/zip2 |
| `zlib-rs` | `0.6.8` | `Zlib` | https://github.com/trifectatechfoundation/zlib-rs |
| `zmij` | `1.0.23` | `MIT` | https://github.com/dtolnay/zmij |
| `zopfli` | `0.8.4` | `Apache-2.0` | https://github.com/zopfli-rs/zopfli |
| `zstd` | `0.13.3` | `MIT` | https://github.com/gyscos/zstd-rs |
| `zstd` | `0.14.2` | `BSD-3-Clause` | https://github.com/gyscos/zstd-rs |
| `zstd-safe` | `7.3.0` | `BSD-3-Clause` | https://github.com/gyscos/zstd-rs |
| `zstd-safe` | `8.1.0` | `BSD-3-Clause` | https://github.com/gyscos/zstd-rs |
| `zstd-sys` | `2.1.1+zstd.1.5.7` | `BSD-3-Clause` | https://github.com/gyscos/zstd-rs |
<!-- END RUST CRATES -->

---

## 6. 许可证全文索引（`LICENSES/`）

- [`LICENSE`](LICENSE) — MIT License（Fast BLF Converter 项目自身）
- [`LICENSES/LGPL-3.0.txt`](LICENSES/LGPL-3.0.txt) — GNU Lesser General Public License v3.0（PySide6 / shiboken6 / Qt 6.12）
- [`LICENSES/GPL-3.0.txt`](LICENSES/GPL-3.0.txt) — GNU General Public License v3.0（仅作为 LGPL-3.0 §4(b) 引用之配套文本随附，本应用不包含 GPL-only Qt 模块）
- [`LICENSES/Apache-2.0.txt`](LICENSES/Apache-2.0.txt) — Apache License 2.0（Apache ECharts、OpenSSL 3 及 Apache-2.0 Rust crates）
- [`LICENSES/Apache-2.0-WITH-LLVM-exception.txt`](LICENSES/Apache-2.0-WITH-LLVM-exception.txt) — Apache-2.0 WITH LLVM-exception
- [`LICENSES/PSF-2.0.txt`](LICENSES/PSF-2.0.txt) — Python Software Foundation License v2（CPython 3.12）
- [`LICENSES/MIT.txt`](LICENSES/MIT.txt) — MIT License（MIT Rust crates）
- [`LICENSES/BSD-2-Clause.txt`](LICENSES/BSD-2-Clause.txt) — BSD 2-Clause License
- [`LICENSES/BSD-3-Clause.txt`](LICENSES/BSD-3-Clause.txt) — BSD 3-Clause License
- [`LICENSES/Zlib.txt`](LICENSES/Zlib.txt) — zlib License
- [`LICENSES/ISC.txt`](LICENSES/ISC.txt) — ISC License
- [`LICENSES/Unicode-3.0.txt`](LICENSES/Unicode-3.0.txt) — Unicode License v3
- [`LICENSES/BSL-1.0.txt`](LICENSES/BSL-1.0.txt) — Boost Software License 1.0
- [`LICENSES/Unlicense.txt`](LICENSES/Unlicense.txt) — The Unlicense
- [`LICENSES/0BSD.txt`](LICENSES/0BSD.txt) — BSD Zero Clause License
- [`LICENSES/CC0-1.0.txt`](LICENSES/CC0-1.0.txt) — Creative Commons Zero v1.0 Universal
