/**
 * 「深渊帷幕」主题 · WebGL 体积氛围层（原版完整 + 精简模式双着色器）
 *
 * 托管给 ThemeFxEngine.createWebGLBackdrop，切走或切到 static 自动调用 WEBGL_lose_context 释放显存。
 */
namespace AbyssTheme {
    const CLASSIC_FRAGMENT_SOURCE = [
        "precision highp float;",
        "uniform float uTime;",
        "uniform vec2 uRes;",
        "uniform vec2 uPointer;",
        "uniform float uIntensity;",
        "uniform float uExtra;",
        "varying vec2 vUv;",
        "",
        "float hash(vec2 p) {",
        "    return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453123);",
        "}",
        "",
        "float noise(vec2 p) {",
        "    vec2 i = floor(p);",
        "    vec2 f = fract(p);",
        "    f = f * f * (3.0 - 2.0 * f);",
        "    float a = hash(i);",
        "    float b = hash(i + vec2(1.0, 0.0));",
        "    float c = hash(i + vec2(0.0, 1.0));",
        "    float d = hash(i + vec2(1.0, 1.0));",
        "    return mix(mix(a, b, f.x), mix(c, d, f.x), f.y);",
        "}",
        "",
        "float fbm(vec2 p) {",
        "    float value = 0.0;",
        "    float amp = 0.5;",
        "    for (int i = 0; i < 5; i++) {",
        "        value += amp * noise(p);",
        "        p = p * 2.03 + vec2(17.3, 9.1);",
        "        amp *= 0.5;",
        "    }",
        "    return value;",
        "}",
        "",
        "void main() {",
        "    vec2 uv = vUv;",
        "    float aspect = uRes.x / max(uRes.y, 1.0);",
        "    vec2 p = vec2(uv.x * aspect, uv.y) + uPointer * 0.05;",
        "    float t = uTime;",
        "",
        "    float fog = fbm(p * 1.1 + vec2(t * 0.012, -t * 0.02));",
        "    float fog2 = fbm(p * 2.3 - vec2(t * 0.008, t * 0.011));",
        "",
        "    float c = fbm(p * 3.4 + vec2(t * 0.03, -t * 0.025) + fog * 0.6);",
        "    float caustic = pow(0.5 + 0.5 * sin(c * 9.0 + fog2 * 5.0 + t * 0.35), 8.0);",
        "",
        "    float raySeed = fbm(vec2(p.x * 1.7 + t * 0.018 + uExtra * 0.14, p.y * 0.4 - t * 0.006));",
        "    float rays = pow(max(0.0, raySeed * 1.5 - 0.45), 2.2);",
        "    rays *= smoothstep(1.05, 0.05, uv.y);",
        "    rays *= 0.62 + 0.38 * sin(uv.y * 6.0 + t * 0.2);",
        "",
        "    float mass = smoothstep(0.52, 0.95, fbm(p * 0.55 + vec2(t * 0.008, 0.0)));",
        "",
        "    vec3 deep = vec3(0.020, 0.015, 0.032);",
        "    vec3 brass = vec3(0.58, 0.46, 0.26);",
        "    vec3 plum = vec3(0.30, 0.20, 0.42);",
        "    vec3 bone = vec3(0.85, 0.80, 0.68);",
        "",
        "    vec3 col = deep;",
        "    col = mix(col, plum, fog * 0.55);",
        "    col = mix(col, brass, caustic * 0.30);",
        "    col = mix(col, bone, rays * (0.55 + uExtra * 0.18));",
        "    col = mix(col, deep * 0.35, mass * 0.75);",
        "",
        "    float vig = smoothstep(0.35, 0.95, distance(uv, vec2(0.5, 0.45)));",
        "    col *= 1.0 - vig * 0.78;",
        "",
        "    float grain = hash(gl_FragCoord.xy + floor(t * 24.0)) - 0.5;",
        "    float alpha = 0.16 + fog * 0.06 + caustic * 0.12 + rays * 0.17 + vig * 0.1;",
        "    alpha = clamp(alpha, 0.0, 0.6) * uIntensity;",
        "    col += grain * 0.018;",
        "",
        "    gl_FragColor = vec4(col * alpha, alpha);",
        "}",
    ].join("\n");

    const SIMPLIFIED_FRAGMENT_SOURCE = [
        "precision mediump float;",
        "uniform float uTime;",
        "uniform vec2 uRes;",
        "uniform vec2 uPointer;",
        "uniform float uIntensity;",
        "uniform float uExtra;",
        "varying vec2 vUv;",
        "",
        "float hash(vec2 p) {",
        "    return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453);",
        "}",
        "",
        "float noise(vec2 p) {",
        "    vec2 i = floor(p);",
        "    vec2 f = fract(p);",
        "    f = f * f * (3.0 - 2.0 * f);",
        "    float a = hash(i);",
        "    float b = hash(i + vec2(1.0, 0.0));",
        "    float c = hash(i + vec2(0.0, 1.0));",
        "    float d = hash(i + vec2(1.0, 1.0));",
        "    return mix(mix(a, b, f.x), mix(c, d, f.x), f.y);",
        "}",
        "",
        "float fbm(vec2 p) {",
        "    float v = 0.0;",
        "    float a = 0.5;",
        "    for (int i = 0; i < 4; i++) {",
        "        v += a * noise(p);",
        "        p = p * 2.02 + vec2(15.7, 8.9);",
        "        a *= 0.5;",
        "    }",
        "    return v;",
        "}",
        "",
        "void main() {",
        "    vec2 uv = vUv;",
        "    float aspect = uRes.x / max(uRes.y, 1.0);",
        "    vec2 p = vec2(uv.x * aspect, uv.y) + uPointer * 0.035;",
        "    float t = uTime;",
        "",
        "    float currentA = fbm(p * 1.05 + vec2(t * 0.008, t * 0.016));",
        "    float currentB = fbm(p * 2.15 - vec2(t * 0.006, -t * 0.011));",
        "    float sway = sin(t * 0.16 + uExtra * 2.4) * 0.08;",
        "    float rayNoise = fbm(vec2(p.x * 1.35 + sway + t * 0.01, p.y * 0.32 - t * 0.005));",
        "    float rays = pow(max(0.0, rayNoise * 1.38 - 0.44), 2.4) * smoothstep(1.02, 0.06, uv.y);",
        "    float caustField = fbm(p * 2.8 + vec2(t * 0.018, -t * 0.014) + currentA * 0.5);",
        "    float caustic = pow(0.5 + 0.5 * sin(caustField * 7.5 + currentB * 4.0 + t * 0.24), 7.0) * smoothstep(0.95, 0.1, uv.y);",
        "",
        "    vec3 indigo = vec3(0.024, 0.027, 0.047);",
        "    vec3 deepTeal = vec3(0.095, 0.185, 0.205);",
        "    vec3 plum = vec3(0.175, 0.135, 0.245);",
        "    vec3 brass = vec3(0.56, 0.45, 0.27);",
        "    vec3 bone = vec3(0.76, 0.72, 0.62);",
        "",
        "    vec3 col = indigo;",
        "    col = mix(col, plum, currentA * 0.38);",
        "    col = mix(col, deepTeal, currentB * 0.32);",
        "    col = mix(col, brass, caustic * 0.24);",
        "    col = mix(col, bone, rays * (0.34 + uExtra * 0.16));",
        "",
        "    float vig = smoothstep(0.32, 0.98, distance(uv, vec2(0.5, 0.42)));",
        "    col *= 1.0 - vig * 0.72;",
        "",
        "    float alpha = (0.20 + currentA * 0.07 + rays * 0.15 + caustic * 0.08 + vig * 0.08) * uIntensity;",
        "    alpha = clamp(alpha, 0.0, 0.56);",
        "    gl_FragColor = vec4(col * alpha, alpha);",
        "}",
    ].join("\n");

    let handle: ThemeFxEngine.WebGLBackdropHandle | null = null;
    let isSimplified = false;

    function mount(host: ThemeFxEngine.HostContext): void {
        dispose();
        isSimplified = host.simplified;
        handle = host.createWebGLBackdrop({
            className: ATMOSPHERE_CLASS,
            fragmentSource: host.simplified ? SIMPLIFIED_FRAGMENT_SOURCE : CLASSIC_FRAGMENT_SOURCE,
        });
    }

    function resize(viewport: Viewport, mode: ThemeFxEngine.PerformanceMode): void {
        if (handle === null) {
            return;
        }
        if (isSimplified) {
            handle.resize(viewport, mode === "high" ? 0.38 : 0.33, 260, mode === "high" ? 720 : 600);
        } else {
            handle.resize(viewport, mode === "high" ? 0.4 : 0.36, 320, mode === "high" ? 780 : 720);
        }
    }

    function draw(time: number, pointer: Pointer, intensity: number, causticBoost = 0): void {
        if (handle === null) {
            return;
        }
        handle.draw(time, pointer.x * 0.6, pointer.y * 0.4, intensity, causticBoost);
    }

    function dispose(): void {
        if (handle !== null) {
            handle.dispose();
            handle = null;
        }
    }

    export const Atmosphere = { mount, resize, draw, dispose };
}
