# Vendored wake word runtime for kestreld

The comma's Python environment is baked into AGNOS, so kestreld loads these from here by
`platform.machine()` instead of pip.

| Package | Version | Source | License |
|---|---|---|---|
| pymicro-wakeword | 2.5.0 (`py3-none-manylinux_2_35_aarch64`) | PyPI, OHF-Voice/pymicro-wakeword | Apache-2.0 |
| pymicro-features | 2.0.2 (`cp39-abi3-manylinux_2_28_aarch64`) | PyPI, OHF-Voice/pymicro-features | Apache-2.0 |

Only the `okay_nabu` built-in model is kept, as a fallback. Kestrel's own model goes in
`openpilot/sunnypilot/kestrel/models/hey_kestrel.json` + `hey_kestrel.tflite`.

The `.so` files are force-added past the repo's `*.so` ignore rule.
