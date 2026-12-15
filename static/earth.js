// The page background: the Earth as seen from space above home, lit by the Sun
// where it really is right now. Day side from NASA's Blue Marble, night side
// from its Black Marble city lights. The view stays over home, so as the day
// goes on the sunlit half and the night edge sweep across it.
//
// Drawn once a minute (the night edge moves a quarter of a degree a minute), and
// again on resize. Without WebGL the plain background stays.

const EARTH_REDRAW_MS = 60 * 1000;

function rad(deg) {
  return (deg * Math.PI) / 180;
}

// Where the Sun is overhead at `date`, in degrees: declination as latitude and
// longitude east of Greenwich. Low-precision almanac formulas, good to a few
// tenths of a degree, far finer than the picture.
function sunPosition(date) {
  const d = date.getTime() / 86400000 - 10957.5; // days since 2000-01-01 12:00 UTC
  const g = rad(357.529 + 0.98560028 * d);
  const q = 280.459 + 0.98564736 * d;
  const lambda = rad(q + 1.915 * Math.sin(g) + 0.02 * Math.sin(2 * g));
  const tilt = rad(23.439 - 0.00000036 * d);
  const decl = Math.asin(Math.sin(tilt) * Math.sin(lambda));
  const ra = Math.atan2(Math.cos(tilt) * Math.sin(lambda), Math.cos(lambda));
  const gmstDeg = (280.46061837 + 360.98564736629 * d) % 360;
  let lon = ((ra * 180) / Math.PI - gmstDeg) % 360;
  if (lon < -180) lon += 360;
  if (lon >= 180) lon -= 360;
  return { lat: (decl * 180) / Math.PI, lon };
}

// A point on a unit globe: x towards 0° longitude, y towards 90° east, z north.
function toVector(latDeg, lonDeg) {
  const lat = rad(latDeg), lon = rad(lonDeg);
  return [Math.cos(lat) * Math.cos(lon), Math.cos(lat) * Math.sin(lon), Math.sin(lat)];
}

// The directions of screen right (east), screen up (north) and out of the screen
// (straight up from home), for a view looking down on home.
function viewBasis(latDeg, lonDeg) {
  const lat = rad(latDeg), lon = rad(lonDeg);
  return {
    east: [-Math.sin(lon), Math.cos(lon), 0],
    north: [-Math.sin(lat) * Math.cos(lon), -Math.sin(lat) * Math.sin(lon), Math.cos(lat)],
    out: toVector(latDeg, lonDeg),
  };
}

// Home from the location in Settings; without one, the equator at the longitude
// the time zone implies, so the right half of the world is still in view. Takes
// the standard-time offset (Date's sign: minutes behind UTC), not summer time's.
function homeFrom(location, standardOffsetMinutes) {
  if (location && Number.isFinite(location.latitude) && Number.isFinite(location.longitude)) {
    return { lat: location.latitude, lon: location.longitude };
  }
  let lon = -standardOffsetMinutes / 4;
  if (lon > 180) lon -= 360; // UTC+12 and beyond; no zone is more than 12 hours behind
  return { lat: 0, lon };
}

// Standard time is the larger of the January and July offsets, whichever
// hemisphere's summer it is.
function standardOffset(year) {
  return Math.max(new Date(year, 0, 1).getTimezoneOffset(), new Date(year, 6, 1).getTimezoneOffset());
}

// Where the globe sits on a screen: centred, slightly larger than the shorter
// side, so its edge just runs off it. Device pixels, y measured from the bottom.
function globePlacement(width, height) {
  const radius = Math.round(Math.min(width, height) * 0.56);
  return { x: width / 2, y: height * 0.5, radius };
}

// Turning the globe by hand: the point under the pointer follows it, so a drag
// of one globe radius turns it by about 57 degrees. Dragging right brings the
// lands to the west into view; dragging down brings the north. The centre stays
// short of the poles, and longitude wraps.
function dragView(view, dxCss, dyCss, radiusCss) {
  const degPerPx = 180 / (Math.PI * radiusCss);
  const lat = Math.max(-85, Math.min(85, view.lat + dyCss * degPerPx));
  let lon = view.lon - dxCss * degPerPx;
  lon = ((((lon + 180) % 360) + 360) % 360) - 180;
  return { lat, lon };
}

// The arrow keys turn it a step at a time: the same as dragging that way.
const ARROW_DRAG = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };

// The telescope, top right: hides the page so only the globe shows, and lets it
// be turned. Pressing it again, or Escape, brings the page back, over home.
function setSecret(on) {
  document.body.classList.toggle("secret", on);
  const button = document.getElementById("secret-toggle");
  if (button) button.setAttribute("aria-pressed", on ? "true" : "false");
  if (!on) document.dispatchEvent(new Event("earth-home"));
}

function addSecretButton() {
  const button = document.createElement("button");
  button.type = "button";
  button.id = "secret-toggle";
  button.className = "secret-toggle";
  button.setAttribute("aria-label", "Globe only");
  button.innerHTML =
    '<svg viewBox="0 0 24 24" aria-hidden="true">' +
    '<path d="M3.5 12.6 15.6 5.6l2.1 3.6-12.1 7z"/><path d="M15.6 5.6l2-1.2 2.1 3.6-2 1.2"/>' +
    '<path d="M11 13.6 7.6 21M11 13.6 14.4 21"/></svg>';
  button.setAttribute("aria-pressed", "false");
  button.addEventListener("click", () => setSecret(!document.body.classList.contains("secret")));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && document.body.classList.contains("secret")) setSecret(false);
  });
  document.body.appendChild(button);
}

const EARTH_VERTEX = `
attribute vec2 aPos;
void main() { gl_Position = vec4(aPos, 0.0, 1.0); }`;

const EARTH_FRAGMENT = `
precision highp float;
uniform vec3 uGlobe;          // centre x, y and radius, device pixels
uniform float uPixel;         // device pixels per CSS pixel
uniform vec3 uEast, uNorth, uOut, uSun;
uniform sampler2D uDay, uNight;

// A hash without sin(): sin of a large number loses precision on many GPUs,
// which lined the stars up in vertical stripes.
float hash(vec2 p) {
  vec3 q = fract(vec3(p.xyx) * 0.1031);
  q += dot(q, q.yzx + 33.33);
  return fract((q.x + q.y) * q.z);
}

// One star at most per 22-pixel cell, at a random spot, size and brightness.
float star(vec2 at) {
  vec2 cell = floor(at / 22.0);
  if (hash(cell) < 0.6) return 0.0;
  vec2 spot = 3.0 + vec2(hash(cell + 11.3), hash(cell + 27.1)) * 16.0;
  float size = 0.6 + 1.2 * pow(hash(cell + 5.7), 5.0);
  float brightness = 0.3 + 0.7 * pow(hash(cell + 3.1), 2.0);
  return brightness * (1.0 - smoothstep(size * 0.35, size, length(at - cell * 22.0 - spot)));
}

void main() {
  vec2 p = (gl_FragCoord.xy - uGlobe.xy) / uGlobe.z;
  float r2 = dot(p, p);
  vec3 space = vec3(0.012, 0.02, 0.045);
  vec3 col;
  if (r2 < 1.0) {
    float z = sqrt(1.0 - r2);
    vec3 w = p.x * uEast + p.y * uNorth + z * uOut;
    float lat = asin(clamp(w.z, -1.0, 1.0));
    float lon = atan(w.y, w.x);
    vec2 uv = vec2(lon / 6.2831853 + 0.5, 0.5 - lat / 3.1415927);
    vec3 day = texture2D(uDay, uv).rgb;
    vec3 night = texture2D(uNight, uv).rgb;
    float sun = dot(w, uSun);
    float dayness = smoothstep(-0.06, 0.06, sun);
    // Sunlight falls off towards the night edge and warms as the Sun gets low.
    vec3 lit = day * (0.08 + 1.05 * smoothstep(-0.04, 0.6, sun));
    lit *= mix(vec3(1.0, 0.72, 0.5), vec3(1.0), smoothstep(0.0, 0.18, sun));
    // Faint land stays dim; the lights are lifted and warmed so cities glow.
    float glow = smoothstep(0.12, 0.6, max(night.r, max(night.g, night.b)));
    vec3 dark = night * 0.45 + vec3(1.0, 0.78, 0.45) * glow * 1.5;
    col = mix(dark, lit, dayness);
    float rim = pow(1.0 - z, 2.5);
    col += vec3(0.30, 0.55, 1.0) * rim * (0.08 + 0.75 * smoothstep(-0.25, 0.4, sun));
  } else {
    vec2 dir = normalize(p);
    float edgeSun = dot(dir.x * uEast + dir.y * uNorth, uSun);
    float halo = exp(-(sqrt(r2) - 1.0) * 16.0) * (0.12 + 0.88 * smoothstep(-0.3, 0.5, edgeSun));
    vec2 at = gl_FragCoord.xy / uPixel;
    vec3 tint = mix(vec3(0.75, 0.85, 1.0), vec3(1.0, 0.92, 0.8), hash(floor(at / 22.0) + 41.0));
    col = space + vec3(0.25, 0.5, 1.0) * halo * 0.55 + tint * star(at) * 0.9;
  }
  gl_FragColor = vec4(col, 1.0);
}`;

function earthShader(gl, type, source) {
  const shader = gl.createShader(type);
  gl.shaderSource(shader, source);
  gl.compileShader(shader);
  if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(shader));
  return shader;
}

function earthTexture(gl, unit, image) {
  const texture = gl.createTexture();
  gl.activeTexture(gl.TEXTURE0 + unit);
  gl.bindTexture(gl.TEXTURE_2D, texture);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, gl.RGB, gl.UNSIGNED_BYTE, image);
  // No mipmaps: they leave a seam where longitude wraps from +180 to -180.
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
}

function loadEarthImage(src) {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () => resolve(image);
    image.onerror = () => reject(new Error("could not load " + src));
    image.src = src;
  });
}

async function startEarth() {
  const canvas = document.createElement("canvas");
  canvas.className = "earth";
  canvas.setAttribute("aria-hidden", "true");
  const gl = canvas.getContext("webgl", { antialias: false, alpha: false });
  if (!gl) return;

  let location = null;
  try {
    const response = await fetch("/api/config");
    const cfg = await response.json();
    if (cfg.configured) location = cfg.config.location;
  } catch (err) {
    /* no location: homeFrom falls back to the time zone */
  }
  const home = homeFrom(location, standardOffset(new Date().getFullYear()));
  let view = home;

  let images;
  try {
    images = await Promise.all([loadEarthImage("/static/earth/day.jpg"), loadEarthImage("/static/earth/night.jpg")]);
  } catch (err) {
    return; // the plain background stays
  }

  const program = gl.createProgram();
  gl.attachShader(program, earthShader(gl, gl.VERTEX_SHADER, EARTH_VERTEX));
  gl.attachShader(program, earthShader(gl, gl.FRAGMENT_SHADER, EARTH_FRAGMENT));
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) return;
  gl.useProgram(program);

  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
  const aPos = gl.getAttribLocation(program, "aPos");
  gl.enableVertexAttribArray(aPos);
  gl.vertexAttribPointer(aPos, 2, gl.FLOAT, false, 0, 0);

  earthTexture(gl, 0, images[0]);
  earthTexture(gl, 1, images[1]);
  const at = (name) => gl.getUniformLocation(program, name);
  gl.uniform1i(at("uDay"), 0);
  gl.uniform1i(at("uNight"), 1);

  function draw() {
    const basis = viewBasis(view.lat, view.lon);
    gl.uniform3fv(at("uEast"), basis.east);
    gl.uniform3fv(at("uNorth"), basis.north);
    gl.uniform3fv(at("uOut"), basis.out);
    const ratio = window.devicePixelRatio || 1;
    const width = Math.round(window.innerWidth * ratio);
    const height = Math.round(window.innerHeight * ratio);
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
    gl.viewport(0, 0, width, height);
    const globe = globePlacement(width, height);
    gl.uniform3f(at("uGlobe"), globe.x, globe.y, globe.radius);
    gl.uniform1f(at("uPixel"), ratio);
    const sun = sunPosition(new Date());
    gl.uniform3fv(at("uSun"), toVector(sun.lat, sun.lon));
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  }

  draw();
  document.body.prepend(canvas);
  // Reading its size settles the starting opacity, so the fade-in has something
  // to fade from (waiting for a frame never comes in a tab in the background).
  void canvas.offsetWidth;
  canvas.classList.add("shown");
  addSecretButton();

  // Turning it by hand, only while the page is hidden.
  const turnable = () => document.body.classList.contains("secret");
  const radiusCss = () => globePlacement(window.innerWidth, window.innerHeight).radius;
  let last = null;
  canvas.addEventListener("pointerdown", (event) => {
    if (!turnable()) return;
    last = { x: event.clientX, y: event.clientY };
    canvas.setPointerCapture(event.pointerId);
    canvas.classList.add("turning");
  });
  canvas.addEventListener("pointermove", (event) => {
    if (!last) return;
    view = dragView(view, event.clientX - last.x, event.clientY - last.y, radiusCss());
    last = { x: event.clientX, y: event.clientY };
    draw();
  });
  const stop = () => { last = null; canvas.classList.remove("turning"); };
  canvas.addEventListener("pointerup", stop);
  canvas.addEventListener("pointercancel", stop);
  document.addEventListener("keydown", (event) => {
    const step = ARROW_DRAG[event.key];
    if (!step || !turnable()) return;
    event.preventDefault();
    const px = radiusCss() * rad(5); // five degrees a press
    view = dragView(view, step[0] * px, step[1] * px, radiusCss());
    draw();
  });
  document.addEventListener("earth-home", () => { stop(); view = home; draw(); });
  window.addEventListener("resize", draw);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) draw(); });
  setInterval(() => { if (!document.hidden) draw(); }, EARTH_REDRAW_MS);
}

// A graphics card that cannot run the shader leaves the plain background.
startEarth().catch(() => {});
