# Browser host: text measurement and host glue

Observed with Blood 0.0.26 and `pkg/ui/web` from the checkout in `D:\tools\blood`.

## Hugging text clips in the browser

`ui.web.Surface` steps the scene with `ui.OutlineText {}` (pkg/ui/web/surface.blood, `step_with`). The browser then draws each run with the Canvas 2D font in `render.js` `labels()`. Outline metrics run narrower than the canvas font for bold text, capitals and symbols such as U+25CB, so a `.Hug` text node or button label loses its last glyph.

Repro: in any `ui.web` app, draw `v.text("t", "CONNECTED DEVICES", style)` with `ui.Font.sized(11.0, ui.FACE_SEMIBOLD)` inside a `.Hug` row and open it in Chrome. The final `S` is clipped. A host text-measure hook for the web surface would fix it. The dashboard works around it in Blood by appending an en space (`fit()` in dashboard/view.blood) and by breaking long paragraphs by hand, since single-line text does not wrap in the browser.

`v.text_box` ignores `Style.bg` and `Style.border` in the browser host; the dashboard wraps text in a styled `v.row` instead.

## What the JS glue still has to do

`pkg/ui/web` has no API for a custom WebGL2 layer, a fetch bridge or a background pass, so `web/bridge.js` (about 150 lines) keeps these jobs, all driven by Blood exports:

- `connect`: hands `location.search` to `dashboard_boot`, then drains `dashboard_take` (requests Blood queued), calls `fetch`, and returns status and body through `dashboard_load`.
- `renderer`: compiles the GLSL strings from `dashboard_glsl`, draws the background with uniforms from `dashboard_uniforms`, composites Blood's shape and text planes, and draws the chart vertices from `dashboard_chart` into the rectangle of the `v.surface` slot.

Calling `blood_alloc` from inside the host's `draw` callback can grow wasm memory and detach the frame views the host still uses (`Cannot perform Construct on a detached ArrayBuffer`). The glue reuses one scratch buffer and reads the chart mesh in its own animation frame.
