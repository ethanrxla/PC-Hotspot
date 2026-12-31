# Windows dashboard host

With Blood 0.0.26 from Windows OpenSSH session 0, build the first counter example in pkg/ui/README.md and run it from the same session. The observed dashboard equivalent returns 2 from ui.run when opening a Win32 window. Compare with an interactive desktop before attributing this to Blood. FakeShell works in the SSH session.

The browser host at 3f40e34 selects WebGPU or Canvas 2D. To reproduce, inspect the renderer returned by pkg/ui/web/js/render.js with navigator.gpu unavailable. This project composites Blood's two raster planes using WebGL2 in web/bridge.js.
