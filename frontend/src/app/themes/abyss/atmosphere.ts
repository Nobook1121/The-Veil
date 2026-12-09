/**
 * 「深渊帷幕」主题 · WebGL 体积氛围层（高级版精修 + 精简模式双着色器）
 *
 * 托管给 ThemeFxEngine.createWebGLBackdrop，切走或切到 static 自动调用 WEBGL_lose_context 释放显存。
 * - 高级版（simplified = false）：域扭曲深海暗流 + 双层干涉水下焦散 + 扇形教堂体积光柱 + 指针水波微光 + 渊红底涌；
 * - 精简模式（simplified = true）：保持克制轻量的低噪深海水层不变。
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
        "    mat2 rot = mat2(0.80, -0.60, 0.60, 0.80);",
        "    for (int i = 0; i < 4; i++) {",
        "        value += amp * noise(p);",
        "        p = rot * p * 2.04 + vec2(13.7, 8.3);",
        "        amp *= 0.5;",
        "    }",
        "    return value;",
        "}",
        "",
        "void main() {",
        "    vec2 uv = vUv;",
        "    float aspect = uRes.x / max(uRes.y, 1.0);",
        "    vec2 p = vec2((uv.x - 0.5) * aspect, uv.y - 0.5) + uPointer * 0.045;",
        "    float t = uTime;",
        "",
        "    // 域扭曲深海暗流：两层旋转 fBM 相互牵引，呈现墨雾般的流体层理",
        "    vec2 warp = vec2(",
        "        fbm(p * 1.15 + vec2(t * 0.015, -t * 0.022)),",
        "        fbm(p * 1.25 + vec2(-t * 0.013, t * 0.018) + vec2(4.2, 1.9))",
        "    );",
        "    float fog = fbm(p * 1.45 + warp * 0.85 + vec2(0.0, -t * 0.016));",
        "    float plume = fbm(p * 2.35 - warp * 0.65 + vec2(t * 0.009, t * 0.012));",
        "",
        "    // 双层尖锐水下焦散（ridge interference），越靠近水面越清晰",
        "    float topFade = smoothstep(0.02, 0.96, uv.y);",
        "    float cA = fbm(p * 3.1 + warp * 0.55 + vec2(t * 0.028, -t * 0.024));",
        "    float cB = fbm(p * 4.4 - warp * 0.42 + vec2(-t * 0.021, -t * 0.031));",
        "    float ridgeA = 1.0 - abs(sin(cA * 10.5 + t * 0.32));",
        "    float ridgeB = 1.0 - abs(sin(cB * 12.0 - t * 0.26));",
        "    float caustic = pow(ridgeA * ridgeB, 3.2) * (0.35 + 0.65 * topFade);",
        "",
        "    // 从沉没穹顶倾泻而下的扇形体积光柱",
        "    vec2 crown = vec2(p.x, uv.y - 1.18);",
        "    float rayAngle = atan(crown.x, -crown.y);",
        "    float sway = sin(t * 0.14 + uExtra * 2.6) * 0.09;",
        "    float rayPattern = fbm(vec2(rayAngle * 4.6 + sway + t * 0.022, uv.y * 0.55 - t * 0.008));",
        "    float rayFine = 0.5 + 0.5 * sin(rayAngle * 14.0 + t * 0.18 + warp.x * 2.2);",
        "    float rays = pow(max(0.0, rayPattern * 1.48 - 0.44), 2.15) * (0.65 + 0.35 * rayFine);",
        "    rays *= smoothstep(-0.08, 0.95, uv.y) * smoothstep(1.25, 0.25, abs(rayAngle));",
        "",
        "    // 指针水下提灯微光与柔和扰动",
        "    vec2 ptrUv = vec2(uPointer.x * 0.5 + 0.5, 0.5 - uPointer.y * 0.5);",
        "    vec2 ptrDelta = (uv - ptrUv) * vec2(aspect, 1.0);",
        "    float ptrDist = length(ptrDelta);",
        "    float ptrGlow = exp(-ptrDist * ptrDist * 5.8);",
        "    float ptrRing = exp(-abs(ptrDist - (0.14 + 0.03 * sin(t * 1.1))) * 26.0) * 0.18;",
        "",
        "    // 底部渊海暗涌与巨大阴影体量",
        "    float bottomMask = smoothstep(0.58, 0.0, uv.y);",
        "    float mass = smoothstep(0.50, 0.92, fbm(p * 0.72 + warp * 0.28 + vec2(t * 0.006, 0.0)));",
        "    float flarePulse = pow(max(0.0, sin(t * 0.285)), 16.0);",
        "",
        "    vec3 voidInk = vec3(0.016, 0.013, 0.028);",
        "    vec3 slate = vec3(0.068, 0.082, 0.125);",
        "    vec3 plum = vec3(0.285, 0.175, 0.395);",
        "    vec3 oxblood = vec3(0.380, 0.115, 0.128);",
        "    vec3 brass = vec3(0.660, 0.510, 0.275);",
        "    vec3 bone = vec3(0.880, 0.825, 0.705);",
        "",
        "    vec3 col = voidInk;",
        "    col = mix(col, slate, plume * 0.48);",
        "    col = mix(col, plum, smoothstep(0.22, 0.84, fog) * 0.68);",
        "    col = mix(col, oxblood, bottomMask * smoothstep(0.32, 0.80, plume) * (0.40 + flarePulse * 0.28));",
        "    col += brass * caustic * (0.68 + uExtra * 0.34);",
        "    col += mix(brass, bone, 0.58) * rays * (0.58 + uExtra * 0.30 + flarePulse * 0.14);",
        "    col += mix(brass, plum, 0.34) * (ptrGlow * 0.22 + ptrRing * 0.16);",
        "    col = mix(col, voidInk * 0.36, mass * 0.46);",
        "",
        "    float vig = smoothstep(0.34, 1.02, distance(uv, vec2(0.5, 0.50)));",
        "    col *= 1.0 - vig * 0.58;",
        "",
        "    float grain = hash(gl_FragCoord.xy + floor(t * 20.0)) - 0.5;",
        "    col += grain * 0.015;",
        "",
        "    float alpha = 0.28 + fog * 0.10 + caustic * 0.22 + rays * 0.24 + ptrGlow * 0.08 + vig * 0.10 + uExtra * 0.10;",
        "    alpha = clamp(alpha, 0.0, 0.78) * uIntensity;",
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
            handle.resize(viewport, mode === "high" ? 0.44 : 0.38, 340, mode === "high" ? 860 : 740);
        }
    }

    function draw(time: number, pointer: Pointer, intensity: number, causticBoost = 0): void {
        if (handle === null) {
            return;
        }
        handle.draw(time, pointer.x * 0.65, pointer.y * 0.45, intensity, causticBoost);
    }

    function dispose(): void {
        if (handle !== null) {
            handle.dispose();
            handle = null;
        }
    }

    export const Atmosphere = { mount, resize, draw, dispose };
}
