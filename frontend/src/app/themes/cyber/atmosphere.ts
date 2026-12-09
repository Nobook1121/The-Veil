/**
 * 「赛博档案」主题 · WebGL 体积氛围层（高级版精修 + 精简模式双着色器）
 *
 * 托管于 ThemeFxEngine.createWebGLBackdrop，统一享受按需挂载与 WEBGL_lose_context 硬销毁：
 * - 高级版（simplified = false）：冷光全息星云雾 + 上下透视 3D 远景网格 + 边缘六边形光学晶格 +
 *   120 列光纤数据导管 + 双反向光学扫描激光 + 指针磷光激励 + 偶发 CRT 同步故障条；
 * - 精简模式（simplified = true）：保持 0.35x 极轻冷光雾与单道扫描带不变。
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
        "        p = p * 2.05 + vec2(13.1, 7.7);",
        "        amp *= 0.5;",
        "    }",
        "    return value;",
        "}",
        "",
        "float hexEdge(vec2 p) {",
        "    vec2 r = vec2(1.0, 1.7320508);",
        "    vec2 h = r * 0.5;",
        "    vec2 a = mod(p, r) - h;",
        "    vec2 b = mod(p - h, r) - h;",
        "    vec2 g = dot(a, a) < dot(b, b) ? a : b;",
        "    float x = abs(g.x);",
        "    float y = abs(g.y);",
        "    float d = max(dot(vec2(x, y), normalize(r)), x);",
        "    return smoothstep(0.455, 0.495, d);",
        "}",
        "",
        "void main() {",
        "    vec2 uv = vUv;",
        "    float aspect = uRes.x / max(uRes.y, 1.0);",
        "    vec2 p = vec2(uv.x * aspect, uv.y);",
        "    float t = uTime;",
        "",
        "    // 体积冷光雾",
        "    float fog = fbm(p * 1.25 + vec2(t * 0.012, -t * 0.018));",
        "    float fog2 = fbm(p * 2.9 - vec2(t * 0.007, t * 0.011) + fog * 0.35);",
        "    float edgeMask = smoothstep(0.14, 0.85, abs(uv.x - 0.5) * 2.0);",
        "",
        "    // 底部与顶部 3D 透视全息网格（缓慢向前巡航，中央阅读区平滑隐退）",
        "    float horizonY = 0.52 - uPointer.y * 0.025;",
        "    float dy = abs(uv.y - horizonY);",
        "    float perspMask = smoothstep(0.14, 0.48, dy);",
        "    float depthZ = 0.28 / max(dy, 0.055);",
        "    vec2 planeUv = vec2((uv.x - 0.5 - uPointer.x * 0.04) * aspect * depthZ * 1.65, depthZ * 1.15 - t * 0.24);",
        "    vec2 gDist = abs(fract(planeUv) - 0.5);",
        "    float pGrid = max(smoothstep(0.468, 0.498, gDist.x), smoothstep(0.468, 0.498, gDist.y));",
        "    float pFade = exp(-depthZ * 0.32) * perspMask;",
        "    float bottomBoost = uv.y < horizonY ? 1.15 : 0.62;",
        "    float perspGrid = pGrid * pFade * bottomBoost;",
        "",
        "    // 指针激励与边缘微显的六边形光学晶格",
        "    vec2 pointerPos = vec2(uPointer.x * 0.5 + 0.5, 0.5 - uPointer.y * 0.5);",
        "    vec2 pointerDelta = (uv - pointerPos) * vec2(aspect, 1.0);",
        "    float pointerLight = exp(-dot(pointerDelta, pointerDelta) * 6.4);",
        "    float hex = hexEdge(p * 15.0 + vec2(0.0, t * 0.05));",
        "    float hexVis = hex * (0.06 + edgeMask * 0.16 + pointerLight * 0.55);",
        "",
        "    // 120 列竖向光纤数据导管（双侧更饱满，中央克制）",
        "    float cols = 120.0;",
        "    float columnIndex = floor(uv.x * cols);",
        "    float columnSeed = hash(vec2(columnIndex, 3.0));",
        "    float activeColumn = step(0.60, hash(vec2(columnIndex, 11.0)));",
        "    float isAmberCol = step(0.89, hash(vec2(columnIndex, 27.0)));",
        "    float flow = fract(uv.y * 1.85 + t * (0.06 + columnSeed * 0.19) + columnSeed * 11.0);",
        "    float packet = smoothstep(0.0, 0.28, flow) * smoothstep(1.0, 0.62, flow);",
        "    float colLine = smoothstep(0.32, 0.5, 1.0 - abs(fract(uv.x * cols) - 0.5) * 2.0);",
        "    float column = packet * activeColumn * colLine * (0.48 + edgeMask * 0.62);",
        "",
        "    // 细密 CRT 扫描线",
        "    float scan = 0.5 + 0.5 * sin(uv.y * 920.0);",
        "    scan = pow(scan, 22.0) * 0.45;",
        "",
        "    // 双反向光学扫描激光带（磷青下行 + 冰蓝细线上行）",
        "    float bandPos = 1.0 - fract(t * 0.042);",
        "    float band = exp(-abs(uv.y - bandPos) * 36.0);",
        "    band += smoothstep(bandPos, bandPos + 0.14, uv.y) * step(bandPos, uv.y) * 0.06;",
        "    float bandUpPos = fract(t * 0.027 + 0.45);",
        "    float bandUp = exp(-abs(uv.y - bandUpPos) * 95.0);",
        "",
        "    // 偶发水平同步微故障与事件漂移",
        "    float glitchRow = floor(uv.y * 92.0);",
        "    float glitch = step(0.986, hash(vec2(glitchRow, floor(t * 1.8))));",
        "    glitch *= 0.22 * step(0.58, hash(vec2(floor(t * 5.2), glitchRow)));",
        "    float eventDrift = uExtra * exp(-abs(sin(uv.y * 30.0 - t * 15.0)) * 4.6);",
        "",
        "    vec3 deep = vec3(0.009, 0.024, 0.034);",
        "    vec3 teal = vec3(0.095, 0.640, 0.520);",
        "    vec3 blue = vec3(0.110, 0.310, 0.680);",
        "    vec3 amber = vec3(0.740, 0.490, 0.150);",
        "    vec3 alert = vec3(0.860, 0.230, 0.340);",
        "",
        "    vec3 col = deep;",
        "    col = mix(col, blue, fog * (0.48 + edgeMask * 0.24));",
        "    col = mix(col, teal, fog2 * (0.36 + edgeMask * 0.22));",
        "    col += mix(blue, teal, 0.52) * perspGrid * 0.68;",
        "    col += teal * hexVis * 0.48;",
        "    col += mix(teal, amber, isAmberCol) * column * 0.78;",
        "    col = mix(col, amber, glitch * 0.52);",
        "    col += vec3(0.20, 0.66, 0.56) * band * 0.34;",
        "    col += vec3(0.26, 0.52, 0.88) * bandUp * 0.34;",
        "    col += vec3(0.22, 0.72, 0.60) * pointerLight * 0.32;",
        "    col += scan * 0.022;",
        "    col = mix(col, alert, clamp(eventDrift * 0.54, 0.0, 0.54));",
        "",
        "    float vig = smoothstep(0.36, 1.02, distance(uv, vec2(0.5, 0.48)));",
        "    col *= 1.0 - vig * 0.54;",
        "",
        "    float grain = hash(gl_FragCoord.xy + floor(t * 24.0)) - 0.5;",
        "    col += grain * 0.013;",
        "",
        "    float alpha = 0.28 + fog * 0.08 + perspGrid * 0.24 + hexVis * 0.14 + column * 0.14",
        "        + band * 0.12 + bandUp * 0.09 + pointerLight * 0.10 + vig * 0.06 + eventDrift * 0.12;",
        "    alpha = clamp(alpha, 0.0, 0.76) * uIntensity;",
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
            handle.resize(viewport, mode === "high" ? 0.46 : 0.40, 340, mode === "high" ? 900 : 760);
        }
    }

    function draw(time: number, pointer: Pointer, intensity: number, eventDrift = 0): void {
        if (handle === null) {
            return;
        }
        handle.draw(time, pointer.x * 0.72, pointer.y * 0.55, intensity, eventDrift);
    }

    function dispose(): void {
        if (handle !== null) {
            handle.dispose();
            handle = null;
        }
    }

    export const Atmosphere = { mount, resize, draw, dispose };
}
