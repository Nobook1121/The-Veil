/**
 * 「赛博档案」主题 · WebGL 体积氛围层（原版完整 + 精简模式双着色器）
 *
 * 托管于 ThemeFxEngine.createWebGLBackdrop，统一享受按需挂载与 WEBGL_lose_context 硬销毁：
 * - 默认（simplified = false）：沿用原版完整体积雾、104 列竖向数据导管、细密扫描线、网格、偶发残影与胶片颗粒；
 * - 精简模式（simplified = true）：0.35x 极轻冷光雾与单道扫描带。
 */
namespace CyberTheme {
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
        "    for (int i = 0; i < 4; i++) {",
        "        value += amp * noise(p);",
        "        p = p * 2.06 + vec2(13.1, 7.7);",
        "        amp *= 0.5;",
        "    }",
        "    return value;",
        "}",
        "",
        "void main() {",
        "    vec2 uv = vUv;",
        "    float aspect = uRes.x / max(uRes.y, 1.0);",
        "    vec2 p = vec2(uv.x * aspect, uv.y);",
        "    float t = uTime;",
        "",
        "    float fog = fbm(p * 1.35 + vec2(t * 0.011, -t * 0.017));",
        "    float fog2 = fbm(p * 3.2 - vec2(t * 0.006, t * 0.009));",
        "",
        "    float cols = 104.0;",
        "    float columnIndex = floor(uv.x * cols);",
        "    float columnSeed = hash(vec2(columnIndex, 3.0));",
        "    float activeColumn = step(0.64, hash(vec2(columnIndex, 11.0)));",
        "    float flow = fract(uv.y * 1.7 + t * (0.05 + columnSeed * 0.16) + columnSeed * 9.0);",
        "    float packet = smoothstep(0.0, 0.34, flow) * smoothstep(1.0, 0.58, flow);",
        "    float column = packet * activeColumn;",
        "",
        "    float scan = 0.5 + 0.5 * sin(uv.y * 1080.0);",
        "    scan = pow(scan, 26.0) * 0.55;",
        "",
        "    float bandPos = fract(t * 0.033);",
        "    float band = exp(-abs(uv.y - bandPos) * 34.0);",
        "    band += smoothstep(bandPos, 0.0, uv.y) * 0.05 * (1.0 - bandPos);",
        "",
        "    vec2 pointerPos = uPointer * 0.5 + 0.5;",
        "    vec2 pointerDelta = (uv - pointerPos) * vec2(aspect, 1.0);",
        "    float pointerLight = exp(-dot(pointerDelta, pointerDelta) * 7.5);",
        "",
        "    vec2 gridUv = uv * vec2(aspect, 1.0) * 42.0;",
        "    float gridLine = smoothstep(0.485, 0.5, abs(fract(gridUv.x) - 0.5))",
        "        + smoothstep(0.485, 0.5, abs(fract(gridUv.y) - 0.5));",
        "    gridLine = clamp(gridLine, 0.0, 1.0) * 0.5;",
        "",
        "    float glitchRow = floor(uv.y * 86.0);",
        "    float glitch = step(0.985, hash(vec2(glitchRow, floor(t * 1.6))));",
        "    glitch *= 0.16 * step(0.55, hash(vec2(floor(t * 5.0), glitchRow)));",
        "    float eventDrift = uExtra * exp(-abs(sin(uv.y * 28.0 - t * 14.0)) * 5.0);",
        "",
        "    vec3 deep = vec3(0.012, 0.030, 0.040);",
        "    vec3 teal = vec3(0.075, 0.520, 0.420);",
        "    vec3 blue = vec3(0.090, 0.250, 0.580);",
        "    vec3 amber = vec3(0.560, 0.360, 0.110);",
        "    vec3 alert = vec3(0.760, 0.220, 0.320);",
        "",
        "    vec3 col = deep;",
        "    col = mix(col, blue, fog * 0.42);",
        "    col = mix(col, teal, fog2 * 0.30);",
        "    col = mix(col, teal, column * 0.55);",
        "    col = mix(col, blue, gridLine * 0.22);",
        "    col = mix(col, amber, glitch * 0.35);",
        "    col += vec3(0.10, 0.32, 0.28) * band * 0.12;",
        "    col += vec3(0.14, 0.44, 0.40) * pointerLight * 0.16;",
        "    col += scan * 0.015;",
        "    col = mix(col, alert, clamp(eventDrift * 0.4, 0.0, 0.4));",
        "",
        "    float vig = smoothstep(0.34, 0.96, distance(uv, vec2(0.5, 0.46)));",
        "    col *= 1.0 - vig * 0.72;",
        "",
        "    float grain = hash(gl_FragCoord.xy + floor(t * 26.0)) - 0.5;",
        "    col += grain * 0.014;",
        "",
        "    float alpha = 0.15 + fog * 0.05 + column * 0.05 + band * 0.06",
        "        + pointerLight * 0.05 + vig * 0.07 + eventDrift * 0.08;",
        "    alpha = clamp(alpha, 0.0, 0.52) * uIntensity;",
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
        "    for (int i = 0; i < 3; i++) {",
        "        v += a * noise(p);",
        "        p = p * 2.04 + vec2(11.7, 6.3);",
        "        a *= 0.5;",
        "    }",
        "    return v;",
        "}",
        "",
        "void main() {",
        "    vec2 uv = vUv;",
        "    float aspect = uRes.x / max(uRes.y, 1.0);",
        "    vec2 p = vec2(uv.x * aspect, uv.y);",
        "    float t = uTime;",
        "",
        "    float fogA = fbm(p * 1.2 + vec2(t * 0.008, -t * 0.012));",
        "    float fogB = fbm(p * 2.5 - vec2(t * 0.005, t * 0.007));",
        "    float edgeMask = smoothstep(0.18, 0.72, abs(uv.x - 0.5) * 2.0);",
        "    float bandPos = fract(t * 0.038);",
        "    float band = exp(-abs(uv.y - bandPos) * 42.0);",
        "    vec2 ptr = uPointer * 0.5 + 0.5;",
        "    vec2 d = (uv - ptr) * vec2(aspect, 1.0);",
        "    float ptrLight = exp(-dot(d, d) * 8.5);",
        "    float drift = uExtra * exp(-abs(sin(uv.y * 28.0 - t * 14.0)) * 5.0);",
        "",
        "    vec3 base = vec3(0.016, 0.035, 0.051);",
        "    vec3 phosphor = vec3(0.12, 0.58, 0.46);",
        "    vec3 ice = vec3(0.14, 0.30, 0.58);",
        "    vec3 alert = vec3(0.76, 0.22, 0.32);",
        "",
        "    vec3 col = base;",
        "    col = mix(col, ice, fogA * (0.24 + edgeMask * 0.22));",
        "    col = mix(col, phosphor, fogB * (0.14 + edgeMask * 0.16));",
        "    col += vec3(0.12, 0.42, 0.36) * band * 0.14;",
        "    col += vec3(0.12, 0.38, 0.34) * ptrLight * 0.13;",
        "    col = mix(col, alert, clamp(drift * 0.42, 0.0, 0.42));",
        "",
        "    float vig = smoothstep(0.38, 0.98, distance(uv, vec2(0.5, 0.48)));",
        "    col *= 1.0 - vig * 0.55;",
        "",
        "    float alpha = (0.22 + fogA * 0.06 + band * 0.07 + ptrLight * 0.04 + drift * 0.1) * uIntensity;",
        "    alpha = clamp(alpha, 0.0, 0.52);",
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
            handle.resize(viewport, mode === "high" ? 0.38 : 0.35, 260, mode === "high" ? 720 : 640);
        } else {
            handle.resize(viewport, mode === "high" ? 0.4 : 0.38, 320, mode === "high" ? 820 : 720);
        }
    }

    function draw(time: number, pointer: Pointer, intensity: number, eventDrift = 0): void {
        if (handle === null) {
            return;
        }
        handle.draw(time, pointer.x * 0.7, pointer.y * 0.5, intensity, eventDrift);
    }

    function dispose(): void {
        if (handle !== null) {
            handle.dispose();
            handle = null;
        }
    }

    export const Atmosphere = { mount, resize, draw, dispose };
}
