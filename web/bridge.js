import {drawQuads2d, labels} from './render.js'

const demo = location.search === '?demo'
const form = document.querySelector('#login')
let token = ''
async function open() {
  form.remove()
  document.querySelector('#surface').hidden = false
  await import('./host.js')
}
if (demo) open()
else form.onsubmit = async event => {
  event.preventDefault()
  token = form.querySelector('input').value.trim()
  form.reset()
  try {
    if ((await request('status')).ok) return open()
  } catch {}
  form.querySelector('p').textContent = 'Connection failed. Check the engine and token.'
}
function request(path, body) {
  return fetch('/api/' + path, {
    method: body === undefined ? 'GET' : 'POST', body, cache: 'no-store', redirect: 'error',
    headers: {Authorization: 'Bearer ' + token, 'Content-Type': 'application/json'}
  })
}

export function connect(e, handle, redraw) {
  const encoder = new TextEncoder(), decoder = new TextDecoder()
  function update(raw, result) {
    const data = encoder.encode(raw)
    const size = Math.max(1, data.length)
    const ptr = e.blood_alloc(size, 16)
    if (!ptr) throw Error('Dashboard allocation failed')
    try {
      new Uint8Array(e.memory.buffer, ptr, data.length).set(data)
      e.dashboard_load(handle, ptr, data.length, result)
    } finally { e.blood_free(ptr, size) }
    redraw()
  }
  if (demo) return update('', 3)
  async function poll() {
    const size = 65536
    const ptr = e.blood_alloc(size, 16)
    if (!ptr) throw Error('Dashboard allocation failed')
    let action
    try {
      const n = e.dashboard_take(handle, ptr, size)
      if (n) action = JSON.parse(decoder.decode(new Uint8Array(e.memory.buffer, ptr, n)))
    } finally { e.blood_free(ptr, size) }
    let raw = '', result = 0
    try {
      if (action) result = (await request(action.path, action.body)).ok ? 1 : 2
      const response = await request('dashboard')
      if (response.ok) raw = await response.text()
    } catch { result = 2 }
    update(raw, result)
    setTimeout(poll, 2500)
  }
  poll()
}

// Rasterize the Blood shape and label planes separately, then composite in WebGL2.
export async function renderer(back) {
  const gl = back.getContext('webgl2', {alpha:false})
  if (!gl) throw Error('WebGL2 required')
  const program = gl.createProgram()
  function shader(type, code) {
    const s = gl.createShader(type)
    gl.shaderSource(s, '#version 300 es\n' + code)
    gl.compileShader(s)
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw Error(gl.getShaderInfoLog(s))
    gl.attachShader(program, s)
    gl.deleteShader(s)
  }
  shader(gl.VERTEX_SHADER, `out vec2 uv;
    void main(){
      vec2 p=vec2((gl_VertexID<<1)&2,gl_VertexID&2);
      uv=vec2(p.x,1.-p.y); gl_Position=vec4(p*2.-1.,0.,1.);
    }`)
  shader(gl.FRAGMENT_SHADER, `precision highp float;
    in vec2 uv; uniform sampler2D shapes, ink; out vec4 color;
    void main(){
      vec4 t=texture(ink,uv);
      color=vec4(mix(texture(shapes,uv).rgb,t.rgb,t.a),1.);
    }`)
  gl.linkProgram(program)
  if (!gl.getProgramParameter(program,gl.LINK_STATUS)) throw Error(gl.getProgramInfoLog(program))
  gl.useProgram(program)
  const planes = ['shapes','ink'].map((name,i)=>{
    gl.activeTexture(gl.TEXTURE0+i)
    gl.bindTexture(gl.TEXTURE_2D,gl.createTexture())
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR)
    gl.uniform1i(gl.getUniformLocation(program,name),i)
    return document.createElement('canvas').getContext('2d')
  })
  return ['WebGL2', (frame,w,h,scale)=>{
    for (const ctx of planes) {
      ctx.canvas.width=back.width=Math.round(w*scale)
      ctx.canvas.height=back.height=Math.round(h*scale)
    }
    drawQuads2d(planes[0],frame,w,h,scale)
    labels(planes[1],frame.runs.map(r=>({...r,size:r.size*0.94})),w,h,scale)
    planes.forEach((ctx,i)=>{
      gl.activeTexture(gl.TEXTURE0+i)
      gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,gl.RGBA,gl.UNSIGNED_BYTE,ctx.canvas)
    })
    gl.viewport(0,0,back.width,back.height)
    gl.drawArrays(gl.TRIANGLES,0,3)
    return true
  }, ()=>gl.deleteProgram(program)]
}
