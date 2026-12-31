// Host glue for the Blood dashboard. Blood (surface.wasm) owns every page, the request queue,
// the GLSL, the background uniforms and the chart vertices. This file only moves bytes.
import {drawQuads2d, labels, setMeasureScale} from './render.js'

// Labels paint at 94% of Blood's run size (below); text selection measures glyphs at the same size.
const LABEL_SCALE = 0.94
setMeasureScale(LABEL_SCALE)

const enc = new TextEncoder(), dec = new TextDecoder()
const SCRATCH = 524288
let wasm = null

// Copies bytes into wasm memory for one call.
function give(e, data, call) {
  const size = Math.max(1, data.length), ptr = e.blood_alloc(size, 16)
  try { new Uint8Array(e.memory.buffer, ptr, data.length).set(data); return call(ptr, data.length) }
  finally { e.blood_free(ptr, size) }
}

// Lends Blood one reused output buffer and returns a copy of what it wrote. Reuse keeps wasm
// memory from growing (and detaching the host's frame views) while a frame is being painted.
function take(Type, call) {
  const count = SCRATCH / Type.BYTES_PER_ELEMENT
  const n = call(wasm.scratch, count)
  return new Type(wasm.e.memory.buffer, wasm.scratch, n).slice()
}

// Called by window.js once the surface exists: pass the query, then run Blood's fetch queue.
export function connect(e, handle, redraw) {
  wasm = {e, handle, scratch: e.blood_alloc(SCRATCH, 16)}
  give(e, enc.encode(location.search), (p, n) => e.dashboard_boot(handle, p, n))
  redraw()
  const key = 'pc-hotspot.session'
  let session = ''
  try { session = localStorage.getItem(key) || '' } catch {}
  // Before the first UI input there may be no Blood timer scheduled.
  setInterval(() => e.dashboard_idle(handle), 2000)
  let busy = false
  setInterval(async () => {
    if (busy) return
    const raw = take(Uint8Array, (p, n) => e.dashboard_take(handle, p, n))
    if (!raw.length) return
    busy = true
    const r = JSON.parse(dec.decode(raw))
    let status = 0, body = ''
    try {
      const res = await fetch('/api/' + r.path, {
        credentials: 'omit', mode: 'same-origin', method: r.method, body: r.method === 'POST' ? r.body : undefined, cache: 'no-store', redirect: 'error',
        headers: {Authorization: 'Bearer ' + (r.token || session), 'Content-Type': 'application/json'}})
      status = res.status
      if (r.path === 'status' && res.ok) {
        session = res.headers.get('X-Dashboard-Session') || ''
        try { localStorage.setItem(key, session) } catch {}
      } else if (status === 403 && !r.token) {
        session = ''
        try { localStorage.removeItem(key) } catch {}
      }
      body = await res.text()
    } catch {}
    give(e, enc.encode(body), (p, n) => e.dashboard_load(handle, BigInt(r.id), status, p, n))
    busy = false
    redraw()
  }, 100)
}

// WebGL2 renderer for pkg/ui/web/host.js: Blood background, Blood shape plane, Blood chart, Blood text plane.
export async function renderer(back) {
  const gl = back.getContext('webgl2', {alpha: false})
  if (!gl) throw Error('WebGL2 required')
  const planes = [0, 1].map(() => document.createElement('canvas').getContext('2d'))
  const textures = planes.map(() => gl.createTexture())
  const chartBuffer = gl.createBuffer(), chartVao = gl.createVertexArray()
  let programs = null, chartCount = 0, chartDirty = false, chart = null, scale = 1, raf = 0

  function compile(vertex, fragment) {
    const p = gl.createProgram()
    for (const [type, code] of [[gl.VERTEX_SHADER, vertex], [gl.FRAGMENT_SHADER, fragment]]) {
      const s = gl.createShader(type)
      gl.shaderSource(s, code)
      gl.compileShader(s)
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw Error(gl.getShaderInfoLog(s))
      gl.attachShader(p, s)
      gl.deleteShader(s)
    }
    gl.linkProgram(p)
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw Error(gl.getProgramInfoLog(p))
    return p
  }

  function setup() {
    const src = k => dec.decode(take(Uint8Array, (p, n) => wasm.e.dashboard_glsl(k, p, n)))
    programs = {back: compile(src(0), src(1)), plane: compile(src(0), src(2)), chart: compile(src(3), src(4))}
    gl.bindVertexArray(chartVao)
    gl.bindBuffer(gl.ARRAY_BUFFER, chartBuffer)
    for (const [name, size, offset] of [['a_pos', 2, 0], ['a_col', 4, 8]]) {
      const at = gl.getAttribLocation(programs.chart, name)
      gl.enableVertexAttribArray(at)
      gl.vertexAttribPointer(at, size, gl.FLOAT, false, 24, offset)
    }
    gl.bindVertexArray(null)
  }

  function plane(i) {
    gl.useProgram(programs.plane)
    gl.activeTexture(gl.TEXTURE0)
    gl.bindTexture(gl.TEXTURE_2D, textures[i])
    gl.drawArrays(gl.TRIANGLES, 0, 3)
  }

  function frame(now) {
    raf = 0
    if (!wasm) return
    if (!programs) setup()
    const {e, handle} = wasm
    const u = take(Float32Array, (p, n) => e.dashboard_uniforms(handle, BigInt(Math.round(now * 1e6)), p, n))
    if (u[3]) chartDirty = true
    gl.viewport(0, 0, back.width, back.height)
    gl.disable(gl.BLEND)
    gl.useProgram(programs.back)
    gl.uniform2f(gl.getUniformLocation(programs.back, 'u_res'), back.width, back.height)
    gl.uniform1f(gl.getUniformLocation(programs.back, 'u_time'), u[0])
    gl.uniform1f(gl.getUniformLocation(programs.back, 'u_heat'), u[1])
    gl.drawArrays(gl.TRIANGLES, 0, 3)
    gl.enable(gl.BLEND)
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA)
    plane(0)
    if (chartDirty) {
      chartDirty = false
      const mesh = chart ? take(Float32Array, (p, n) => e.dashboard_chart(handle, chart.rect[2], chart.rect[3], p, n)) : []
      gl.bindBuffer(gl.ARRAY_BUFFER, chartBuffer)
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(mesh), gl.DYNAMIC_DRAW)
      chartCount = mesh.length / 6
    }
    if (chart && chartCount) {
      const [x, y, w, h] = chart.rect.map(v => Math.round(v * scale))
      const [cx, cy, cw, ch] = chart.clip.map(v => Math.round(v * scale))
      gl.enable(gl.SCISSOR_TEST)
      gl.scissor(cx, back.height - cy - ch, Math.max(0, cw), Math.max(0, ch))
      gl.viewport(x, back.height - y - h, w, h)
      gl.useProgram(programs.chart)
      gl.uniform2f(gl.getUniformLocation(programs.chart, 'u_size'), chart.rect[2], chart.rect[3])
      gl.bindVertexArray(chartVao)
      gl.drawArrays(gl.TRIANGLES, 0, chartCount)
      gl.bindVertexArray(null)
      gl.disable(gl.SCISSOR_TEST)
      gl.viewport(0, 0, back.width, back.height)
    }
    plane(1)
    if (u[2]) raf = requestAnimationFrame(frame)
  }

  function draw(f, w, h, s) {
    scale = s
    for (const ctx of planes) {
      ctx.canvas.width = back.width = Math.round(w * s)
      ctx.canvas.height = back.height = Math.round(h * s)
    }
    // Base shapes under the base text; overlay shapes (Blood's selection Copy menu, popovers)
    // and their text paint over both.
    const runs = f.runs.map(r => ({...r, size: r.size * LABEL_SCALE}))
    drawQuads2d(planes[0], f, w, h, s, 'base')
    labels(planes[1], runs, w, h, s, 'base')
    drawQuads2d(planes[1], f, w, h, s, 'overlay', false)
    labels(planes[1], runs, w, h, s, 'overlay', false)
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true)
    planes.forEach((ctx, i) => {
      gl.bindTexture(gl.TEXTURE_2D, textures[i])
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR)
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, ctx.canvas)
    })
    chart = f.surfaces.find(x => x.visible && x.slotId === 1) ?? null
    chartDirty = true
    if (!raf) raf = requestAnimationFrame(frame)
    return true
  }

  return ['WebGL2', draw, () => { cancelAnimationFrame(raf); for (const p of Object.values(programs ?? {})) gl.deleteProgram(p) }]
}
