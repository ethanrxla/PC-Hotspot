---
name: pc-hotspot
description: Build and diagnose the Windows Blood PC-Hotspot engine and dashboard.
---

Use 64-bit Windows PowerShell from the repository root. Follow README.md for LLVM, the separate engine and dashboard Blood stores on D:, verified WinDivert download, native and wasm builds and browser assets. Run blood test, blood check and blood lint in each package.

Start with build\dashboard.exe --demo for a read-only preview. Use elevated build\pc-hotspot.exe status, devices and log tail for local diagnostics. Keep tokens, credentials, client identifiers and logs private. Never commit downloaded binaries or local state.

Read notes/engine-verification.md before live tests. Credential setup, sharing and SYSTEM task changes require explicit authorization. Check the watchdog reason before restarting. Verify that sharing stops after a test.
