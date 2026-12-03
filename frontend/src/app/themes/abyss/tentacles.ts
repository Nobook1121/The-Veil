/**
 * 「深渊帷幕」主题 · 触手层（原版活体雕塑 + 精简水墨退隐双态）
 *
 * - 默认（simplified = false）：完整保留改之前的 13 根（宽屏）/ 3 根（窄屏）活体触手，
 *   含连续收尖轮廓、六道体节折痕、皮下色斑、纵向肌理、腹面浅带、湿膜反光与尖端微光；
 * - 精简模式（simplified = true）：4–6 根边缘退隐水墨触手 + 预烘焙铜版画肌理噪点，
 *   让中央阅读区完全留白且开销极低。
 */
namespace AbyssTheme {
    type Side = "bottom" | "top" | "left" | "right";

    interface Tentacle {
        side: Side;
        anchor: number;
        lengthRatio: number;
        widthRatio: number;
        lean: number;
        curl: number;
        bulge: number;
        amplitude: number;
        phase: number;
        speed: number;
        depth: number;
        tone: number;
        xs: number[];
        ys: number[];
        nx: number[];
        ny: number[];
        hw: number[];
        lightSign: number;
    }

    interface GradientStop {
        at: number;
        color: string;
    }

    interface LightBand {
        offset: number;
        widthFactor: number;
        stops: GradientStop[];
    }

    const SEGMENTS = 36;
    const WIDE_BREAKPOINT = 900;

    /** 触手粗细保护区间：与设置项 tentacleSize 解耦自高度控制。 */
    const MIN_WIDTH_RATIO = 0.048;
    const MAX_WIDTH_RATIO = 0.175;

    /** 固定基准高度表（方差为 0 时同位置严格平齐）。 */
    const BASE_HEIGHT = {
        bottomInner: 0.57,
        bottomOuter: 0.62,
        sideTall: 0.76,
        sideShort: 0.51,
        sideMidShort: 0.49,
        sideMidTall: 0.78,
        topTall: 0.32,
        topMid: 0.30,
        topShort: 0.28,
    };

    const SIMPLIFIED_HEIGHT = {
        bottomInner: 0.44,
        bottomOuter: 0.56,
        sideTall: 0.46,
        sideShort: 0.34,
        topTall: 0.28,
        topShort: 0.24,
    };

    const LIGHT_X = -0.55;
    const LIGHT_Y = -0.84;

    const VOID: Rgb = { r: 5, g: 4, b: 8 };
    const BODY_DARK: Rgb = { r: 26, g: 18, b: 24 };
    const BODY_BASE: Rgb = { r: 92, g: 70, b: 74 };
    const BODY_MID: Rgb = { r: 120, g: 90, b: 92 };
    const BODY_WARM: Rgb = { r: 172, g: 132, b: 122 };
    const BODY_TIP: Rgb = { r: 224, g: 198, b: 176 };
    const BODY_LIT: Rgb = { r: 244, g: 228, b: 208 };

    const LIGHT_BAND_DEFS: number[][] = [
        [0.16, 2.35, 0.085],
        [0.34, 1.95, 0.12],
        [0.5, 1.55, 0.145],
        [0.64, 1.1, 0.15],
        [0.76, 0.62, 0.115],
    ];
    const LIGHT_STOP_POSITIONS = [0, 0.36, 0.5, 0.72, 0.86, 1];

    function lightTint(s: number): Rgb {
        if (s < 0.5) {
            return BODY_MID;
        }
        if (s < 0.8) {
            return BODY_WARM;
        }
        return BODY_TIP;
    }

    const LIGHT_BANDS: LightBand[] = LIGHT_BAND_DEFS.map((def) => {
        const gain = def[2] ?? 0;
        const stops = LIGHT_STOP_POSITIONS.map((at) => ({
            at,
            color: rgba(lightTint(at), (0.012 + Math.pow(at, 1.25) * gain) * 0.48),
        }));
        return { offset: def[0] ?? 0, widthFactor: def[1] ?? 1, stops };
    });

    const GRADIENT_STOP_POSITIONS = [0, 0.4, 0.7, 1];

    function buildStops(tint: Rgb, profile: (s: number) => number): GradientStop[] {
        return GRADIENT_STOP_POSITIONS.map((at) => ({
            at,
            color: rgba(tint, clamp(profile(at), 0, 1)),
        }));
    }

    const WET_STOPS = buildStops(BODY_LIT, (s) => 0.11 * Math.pow(s, 1.6));
    const LANE_STOPS = buildStops(BODY_MID, (s) => 0.05 * (1 - s * 0.55));
    const RIM_STOPS: GradientStop[][] = [BODY_TIP, BRASS, PLUM].map((tint) =>
        buildStops(tint, (s) => 0.008 + 0.075 * Math.pow(s, 1.6)),
    );
    const LANES = [0.34, 0.06, -0.24];

    let tentacles: Tentacle[] = [];
    let viewWidth = 0;
    let viewHeight = 0;
    const blobCache = new Map<string, HTMLCanvasElement>();
    let skinPattern: CanvasPattern | null = null;
    let skinPatternCanvas: HTMLCanvasElement | null = null;

    function fxSettings(): FxSettings {
        return AbyssFx.settings();
    }

    function buildBlobSprite(key: string, r: number, g: number, b: number): HTMLCanvasElement {
        const cached = blobCache.get(key);
        if (cached !== undefined) {
            return cached;
        }
        const size = 128;
        const sprite = document.createElement("canvas");
        sprite.width = size;
        sprite.height = size;
        const ctx = sprite.getContext("2d");
        if (ctx) {
            const c = size / 2;
            const grad = ctx.createRadialGradient(c, c, 0, c, c, c);
            grad.addColorStop(0, `rgba(${r}, ${g}, ${b}, 0.9)`);
            grad.addColorStop(0.46, `rgba(${r}, ${g}, ${b}, 0.52)`);
            grad.addColorStop(0.76, `rgba(${r}, ${g}, ${b}, 0.14)`);
            grad.addColorStop(1, `rgba(${r}, ${g}, ${b}, 0)`);
            ctx.fillStyle = grad;
            ctx.fillRect(0, 0, size, size);
        }
        blobCache.set(key, sprite);
        return sprite;
    }

    function ensureSkinPattern(ctx: CanvasRenderingContext2D): CanvasPattern | null {
        if (skinPattern !== null) {
            return skinPattern;
        }
        const size = 96;
        const tile = document.createElement("canvas");
        tile.width = size;
        tile.height = size;
        const tCtx = tile.getContext("2d");
        if (tCtx === null) {
            return null;
        }
        const rand = createSessionRandom(0x41a9);
        tCtx.fillStyle = "rgba(8, 10, 17, 0.88)";
        tCtx.fillRect(0, 0, size, size);
        tCtx.strokeStyle = "rgba(180, 165, 140, 0.045)";
        tCtx.lineWidth = 0.7;
        for (let i = -size; i < size * 2; i += 6) {
            tCtx.beginPath();
            tCtx.moveTo(i, 0);
            tCtx.lineTo(i + size * 0.5, size);
            tCtx.stroke();
        }
        for (let i = 0; i < 120; i += 1) {
            const x = rand() * size;
            const y = rand() * size;
            const r = 1 + rand() * 3.5;
            tCtx.fillStyle = rand() < 0.5 ? "rgba(3, 4, 8, 0.22)" : "rgba(78, 118, 122, 0.045)";
            tCtx.beginPath();
            tCtx.arc(x, y, r, 0, TAU);
            tCtx.fill();
        }
        skinPatternCanvas = tile;
        skinPattern = ctx.createPattern(tile, "repeat");
        return skinPattern;
    }

    function dispose(): void {
        tentacles = [];
        for (const sprite of blobCache.values()) {
            ThemeFxEngine.disposeCanvas2D(sprite);
        }
        blobCache.clear();
        skinPattern = null;
        ThemeFxEngine.disposeCanvas2D(skinPatternCanvas);
        skinPatternCanvas = null;
    }

    function makeTentacle(
        side: Side,
        anchor: number,
        seed: number,
        rand: (min: number, max: number) => number,
    ): Tentacle {
        const short = side !== "bottom";
        return {
            side,
            anchor,
            lengthRatio: short ? rand(0.28, 0.38) : rand(0.56, 0.68),
            widthRatio: short ? rand(0.078, 0.106) : rand(0.098, 0.126),
            lean: (seed % 2 === 0 ? -1 : 1) * rand(0.10, 0.26),
            curl: (seed % 2 === 0 ? -1 : 1) * rand(0.10, 0.34),
            bulge: rand(0.12, 0.26),
            amplitude: rand(0.05, 0.095),
            phase: rand(0, TAU),
            speed: rand(0.18, 0.32),
            depth: rand(0.35, 1),
            tone: seed % 6 === 1 ? 1 : seed % 8 === 3 ? 2 : 0,
            xs: new Array<number>(SEGMENTS + 1).fill(0),
            ys: new Array<number>(SEGMENTS + 1).fill(0),
            nx: new Array<number>(SEGMENTS + 1).fill(0),
            ny: new Array<number>(SEGMENTS + 1).fill(0),
            hw: new Array<number>(SEGMENTS + 1).fill(0),
            lightSign: 1,
        };
    }

    function rebuild(
        viewport: Viewport,
        mode: ThemeFxEngine.PerformanceMode,
        simplified: boolean,
    ): void {
        viewWidth = viewport.width;
        viewHeight = viewport.height;
        const wide = viewport.width >= WIDE_BREAKPOINT;
        const fx = fxSettings();
        const nextRandom = createSessionRandom(0x7e11);
        const rand = (min: number, max: number): number => min + nextRandom() * (max - min);

        const arm = (
            side: Side,
            anchor: number,
            width: number,
            length: number,
            depth: number,
            lean: number,
            curl: number,
        ): Tentacle => {
            const t = makeTentacle(side, anchor, Math.floor(rand(0, 997)), rand);
            // 「触手大小」只作用于粗细/体量；widthRatio 是根部半宽比例，长度不受影响。
            t.widthRatio = clamp(
                width * clamp(fx.tentacleSize, 0.7, 1.3),
                MIN_WIDTH_RATIO,
                MAX_WIDTH_RATIO,
            );
            // 高度随机性严格只作用于 lengthRatio，且无条件消耗随机数保持序列稳定。
            const heightNoise = rand(-1, 1) * clamp(fx.tentacleHeightVariance, 0, 0.5);
            t.lengthRatio = clamp(length * fx.tentacleHeight * (1 + heightNoise), 0.14, 0.98);
            t.depth = depth;
            if (simplified) {
                t.lean = lean + rand(-0.05, 0.05);
                t.curl = curl + rand(-0.08, 0.08);
                t.amplitude = rand(0.032, 0.06);
                t.speed = rand(0.14, 0.24);
            } else {
                t.lean = lean + rand(-0.07, 0.07);
                t.curl = curl + rand(-0.09, 0.09);
                t.amplitude = side === "bottom" ? rand(0.05, 0.09) : rand(0.06, 0.11);
            }
            return t;
        };

        const list: Tentacle[] = [];
        const density = clamp(fx.tentacleDensity, 0.4, 1.4);

        if (simplified) {
            list.push(arm("bottom", 0.05 + rand(0, 0.03), 0.102, SIMPLIFIED_HEIGHT.bottomOuter, 0.92, 0.12, -0.24));
            list.push(arm("bottom", 0.92 + rand(0, 0.03), 0.098, SIMPLIFIED_HEIGHT.bottomOuter, 0.88, -0.14, 0.26));
            if (wide) {
                list.push(arm("left", 0.62 + rand(-0.04, 0.04), 0.078, SIMPLIFIED_HEIGHT.sideTall, 0.56, -0.16, 0.22));
                list.push(arm("right", 0.58 + rand(-0.04, 0.04), 0.072, SIMPLIFIED_HEIGHT.sideShort, 0.52, 0.14, -0.22));
                if (density >= 0.85 || mode === "high") {
                    list.push(arm("top", 0.09 + rand(-0.02, 0.02), 0.064, SIMPLIFIED_HEIGHT.topTall, 0.42, 0.12, -0.26));
                }
                if (density >= 1.0 && mode === "high") {
                    list.push(arm("bottom", 0.17 + rand(-0.02, 0.02), 0.068, SIMPLIFIED_HEIGHT.bottomInner, 0.38, -0.14, 0.2));
                }
            } else if (density >= 0.85) {
                list.push(arm("top", 0.88, 0.06, SIMPLIFIED_HEIGHT.topShort, 0.42, -0.12, 0.24));
            }
        } else {
            const baseCount = wide ? 6 : 3;
            const bottomCount = clamp(Math.round(baseCount * density), wide ? 3 : 2, wide ? 9 : 5);
            const bottomAnchors = Array.from(
                { length: bottomCount },
                (_value, index) => 0.08 + (0.84 * index) / Math.max(1, bottomCount - 1),
            );
            for (const base of bottomAnchors) {
                const anchor = clamp(base + rand(-0.025, 0.025), 0.04, 0.96);
                const inner = Math.abs(anchor - 0.5) < 0.16;
                const outward = anchor < 0.5 ? -1 : 1;
                const curl = rand(-0.3, 0.3);
                list.push(
                    arm(
                        "bottom",
                        anchor,
                        inner ? rand(0.068, 0.096) : rand(0.076, 0.132),
                        inner ? BASE_HEIGHT.bottomInner : BASE_HEIGHT.bottomOuter,
                        inner ? rand(0.32, 0.5) : rand(0.4, 1),
                        inner ? outward * rand(0.12, 0.2) : outward * rand(0.04, 0.14),
                        curl,
                    ),
                );
            }
            if (wide && density >= 0.6) {
                list.push(arm("left", 0.44, 0.088, BASE_HEIGHT.sideTall, rand(0.78, 1), -0.1, 0.2));
                list.push(arm("left", 0.68, 0.06, BASE_HEIGHT.sideShort, rand(0.45, 0.7), 0.12, -0.16));
                list.push(arm("right", 0.34, 0.058, BASE_HEIGHT.sideMidShort, rand(0.4, 0.62), -0.14, 0.18));
                list.push(arm("right", 0.58, 0.084, BASE_HEIGHT.sideMidTall, rand(0.82, 1), 0.1, -0.2));
                list.push(arm("top", 0.16, 0.072, BASE_HEIGHT.topTall, 0.72, -0.08, 0.3));
                list.push(arm("top", 0.5, rand(0.058, 0.07), BASE_HEIGHT.topMid, 0.8, 0.12, -0.34));
                list.push(arm("top", 0.82, 0.062, BASE_HEIGHT.topShort, 0.66, -0.07, 0.26));
            }
        }

        list.sort((a, b) => a.depth - b.depth);
        tentacles = list;
    }

    function shadeAt(t: Tentacle, index: number): number {
        return (t.nx[index] ?? 0) * LIGHT_X + (t.ny[index] ?? 0) * LIGHT_Y;
    }

    function halfWidthAt(t: Tentacle, s: number, min: number, time: number): number {
        const base = t.widthRatio * min * 0.5;
        const taper = Math.pow(1 - Math.pow(s, 2.2), 0.85);
        const swell = 1 + Math.sin(s * Math.PI * 1.3 + t.phase * 0.2) * t.bulge * 0.7;
        const club = 1 + 0.06 * Math.exp(-Math.pow((s - 0.68) / 0.18, 2));
        const ripple = 1 + 0.05 * Math.sin(s * 6.8 + t.phase * 1.7) + 0.02 * Math.sin(s * 12.6 + t.phase * 0.9);
        return Math.max(0, base * taper * swell * club * ripple * tide(time));
    }

    function halfWidthCached(t: Tentacle, s: number): number {
        const pos = clamp(s, 0, 1) * SEGMENTS;
        const index = Math.floor(pos);
        const next = index < SEGMENTS ? index + 1 : SEGMENTS;
        const ratio = pos - index;
        return (t.hw[index] ?? 0) * (1 - ratio) + (t.hw[next] ?? 0) * ratio;
    }

    function shapeClassic(t: Tentacle, scene: Scene): void {
        const min = Math.min(viewWidth, viewHeight);
        const length = t.lengthRatio * min * tide(scene.time);
        const amp = t.amplitude * length;
        const clock = scene.time * t.speed * fxSettings().swaySpeed + t.phase;
        const parX = scene.pointer.x * 13 * t.depth;
        const parY = scene.pointer.y * 8 * t.depth;

        for (let i = 0; i <= SEGMENTS; i += 1) {
            const s = i / SEGMENTS;
            const travel = clock - s * 2.2;
            const swell = Math.pow(s, 1.6);
            const wave = (Math.sin(travel) + Math.sin(travel * 2.05 + 0.9) * 0.26) * amp * swell;
            const curl = t.curl * length * Math.pow(s, 2.6);
            const lag = Math.sin(clock * 0.5 - s * 1.2) * amp * 0.1 * s;
            const bow = Math.sin(s * Math.PI) * t.lean * length * 0.3;
            let x: number;
            let y: number;
            if (t.side === "bottom") {
                x = t.anchor * viewWidth + t.lean * length * s + bow + curl + wave + lag + parX * s;
                y = viewHeight + min * 0.1 - length * s + parY * s;
            } else if (t.side === "top") {
                x = t.anchor * viewWidth + t.lean * length * s + bow + curl + wave + lag + parX * s;
                y = -min * 0.1 + length * s + parY * s;
            } else if (t.side === "left") {
                x = -min * 0.06 + length * s + parX * s;
                y = t.anchor * viewHeight + t.lean * length * s + bow + curl + wave + lag + parY * s;
            } else {
                x = viewWidth + min * 0.06 - length * s + parX * s;
                y = t.anchor * viewHeight + t.lean * length * s + bow + curl + wave + lag + parY * s;
            }
            t.xs[i] = x;
            t.ys[i] = y;
        }

        for (let i = 0; i <= SEGMENTS; i += 1) {
            const prev = i > 0 ? i - 1 : 0;
            const next = i < SEGMENTS ? i + 1 : SEGMENTS;
            const tx = (t.xs[next] ?? 0) - (t.xs[prev] ?? 0);
            const ty = (t.ys[next] ?? 0) - (t.ys[prev] ?? 0);
            const len = Math.hypot(tx, ty) || 1;
            t.nx[i] = -ty / len;
            t.ny[i] = tx / len;
        }

        let shadeSum = 0;
        for (let i = 0; i <= SEGMENTS; i += 1) {
            shadeSum += shadeAt(t, i);
        }
        t.lightSign = shadeSum >= 0 ? 1 : -1;

        for (let i = 0; i <= SEGMENTS; i += 1) {
            t.hw[i] = halfWidthAt(t, i / SEGMENTS, min, scene.time);
        }
    }

    function shapeSimplified(t: Tentacle, scene: Scene): void {
        const min = Math.min(viewWidth, viewHeight);
        const fx = fxSettings();
        const length = t.lengthRatio * min * tide(scene.time);
        const amp = t.amplitude * length;
        const clock = scene.time * t.speed * clamp(fx.swaySpeed, 0.4, 1.6) + t.phase;
        const parX = scene.pointer.x * 8 * t.depth;
        const parY = scene.pointer.y * 5 * t.depth;

        for (let i = 0; i <= SEGMENTS; i += 1) {
            const s = i / SEGMENTS;
            const travel = clock - s * 2.0;
            const wave = (Math.sin(travel) + Math.sin(travel * 1.9 + 0.7) * 0.2) * amp * Math.pow(s, 1.65);
            const curl = t.curl * length * Math.pow(s, 2.7);
            const bow = Math.sin(s * Math.PI) * t.lean * length * 0.28;
            let x: number;
            let y: number;
            if (t.side === "bottom") {
                x = t.anchor * viewWidth + t.lean * length * s + bow + curl + wave + parX * s;
                y = viewHeight + min * 0.09 - length * s + parY * s;
            } else if (t.side === "top") {
                x = t.anchor * viewWidth + t.lean * length * s + bow + curl + wave + parX * s;
                y = -min * 0.09 + length * s + parY * s;
            } else if (t.side === "left") {
                x = -min * 0.08 + length * s + parX * s;
                y = t.anchor * viewHeight + t.lean * length * s + bow + curl + wave + parY * s;
            } else {
                x = viewWidth + min * 0.08 - length * s + parX * s;
                y = t.anchor * viewHeight + t.lean * length * s + bow + curl + wave + parY * s;
            }
            t.xs[i] = x;
            t.ys[i] = y;
            const taper = Math.pow(Math.max(0, 1 - s), 1.24);
            t.hw[i] = Math.max(1.2, t.widthRatio * min * taper * (1 + Math.sin(s * 9 + t.phase) * 0.04));
        }

        let avgDot = 0;
        for (let i = 0; i <= SEGMENTS; i += 1) {
            const prev = Math.max(0, i - 1);
            const next = Math.min(SEGMENTS, i + 1);
            const dx = (t.xs[next] ?? 0) - (t.xs[prev] ?? 0);
            const dy = (t.ys[next] ?? 0) - (t.ys[prev] ?? 0);
            const len = Math.hypot(dx, dy) || 1;
            const nx = -dy / len;
            const ny = dx / len;
            t.nx[i] = nx;
            t.ny[i] = ny;
            avgDot += nx * LIGHT_X + ny * LIGHT_Y;
        }
        t.lightSign = avgDot >= 0 ? 1 : -1;
    }

    function traceOutline(ctx: CanvasRenderingContext2D, t: Tentacle): void {
        ctx.beginPath();
        for (let i = 0; i <= SEGMENTS; i += 1) {
            const half = t.hw[i] ?? 0;
            const x = (t.xs[i] ?? 0) + (t.nx[i] ?? 0) * half;
            const y = (t.ys[i] ?? 0) + (t.ny[i] ?? 0) * half;
            if (i === 0) ctx.moveTo(x, y);
            else ctx.lineTo(x, y);
        }
        const tipHalf = Math.max(0.5, t.hw[SEGMENTS] ?? 0);
        const tipX = t.xs[SEGMENTS] ?? 0;
        const tipY = t.ys[SEGMENTS] ?? 0;
        const tx = (t.xs[SEGMENTS] ?? 0) - (t.xs[SEGMENTS - 1] ?? 0);
        const ty = (t.ys[SEGMENTS] ?? 0) - (t.ys[SEGMENTS - 1] ?? 0);
        const tLen = Math.hypot(tx, ty) || 1;
        if (tipHalf > 1.5) {
            for (let k = 1; k < 6; k += 1) {
                const ang = (Math.PI * k) / 6;
                ctx.lineTo(
                    tipX + (t.nx[SEGMENTS] ?? 0) * tipHalf * Math.cos(ang) + (tx / tLen) * tipHalf * Math.sin(ang),
                    tipY + (t.ny[SEGMENTS] ?? 0) * tipHalf * Math.cos(ang) + (ty / tLen) * tipHalf * Math.sin(ang),
                );
            }
        } else {
            ctx.lineTo(tipX + (tx / tLen) * 0.6, tipY + (ty / tLen) * 0.6);
        }
        for (let i = SEGMENTS; i >= 0; i -= 1) {
            const half = t.hw[i] ?? 0;
            ctx.lineTo((t.xs[i] ?? 0) - (t.nx[i] ?? 0) * half, (t.ys[i] ?? 0) - (t.ny[i] ?? 0) * half);
        }
        ctx.closePath();
    }

    function fillBand(
        ctx: CanvasRenderingContext2D,
        t: Tentacle,
        direction: number,
        offset: number,
        widthFactor: number,
    ): void {
        ctx.beginPath();
        for (let i = 0; i <= SEGMENTS; i += 1) {
            const half = t.hw[i] ?? 0;
            const off = half * offset * Math.abs(shadeAt(t, i)) * t.lightSign * direction;
            const thick = half * widthFactor * 0.5;
            const px = (t.xs[i] ?? 0) + (t.nx[i] ?? 0) * (off + thick);
            const py = (t.ys[i] ?? 0) + (t.ny[i] ?? 0) * (off + thick);
            if (i === 0) ctx.moveTo(px, py);
            else ctx.lineTo(px, py);
        }
        for (let i = SEGMENTS; i >= 0; i -= 1) {
            const half = t.hw[i] ?? 0;
            const off = half * offset * Math.abs(shadeAt(t, i)) * t.lightSign * direction;
            const thick = half * widthFactor * 0.5;
            ctx.lineTo(
                (t.xs[i] ?? 0) + (t.nx[i] ?? 0) * (off - thick),
                (t.ys[i] ?? 0) + (t.ny[i] ?? 0) * (off - thick),
            );
        }
        ctx.closePath();
        ctx.fill();
    }

    function bandGradient(ctx: CanvasRenderingContext2D, t: Tentacle, stops: GradientStop[]): CanvasGradient {
        const gradient = ctx.createLinearGradient(
            t.xs[0] ?? 0,
            t.ys[0] ?? 0,
            t.xs[SEGMENTS] ?? 0,
            t.ys[SEGMENTS] ?? 0,
        );
        for (const stop of stops) {
            gradient.addColorStop(stop.at, stop.color);
        }
        return gradient;
    }

    function strokeSide(
        ctx: CanvasRenderingContext2D,
        t: Tentacle,
        startIndex: number,
        endIndex: number,
        offsetFactor: number,
        widthFactor: number,
    ): void {
        if (endIndex < startIndex) return;
        let halfSum = 0;
        let count = 0;
        ctx.beginPath();
        for (let i = startIndex; i <= endIndex; i += 1) {
            const half = t.hw[i] ?? 0;
            const off = half * offsetFactor * t.lightSign;
            const px = (t.xs[i] ?? 0) + (t.nx[i] ?? 0) * off;
            const py = (t.ys[i] ?? 0) + (t.ny[i] ?? 0) * off;
            if (i === startIndex) ctx.moveTo(px, py);
            else ctx.lineTo(px, py);
            halfSum += half;
            count += 1;
        }
        ctx.lineWidth = Math.max(1, (halfSum / Math.max(1, count)) * widthFactor);
        ctx.stroke();
    }

    function drawBody(ctx: CanvasRenderingContext2D, t: Tentacle, min: number, scene: Scene): void {
        const presence = scene.intensity * (0.5 + 0.5 * t.depth);
        const detail = 0.5 + 0.5 * t.depth;

        traceOutline(ctx, t);
        ctx.save();
        ctx.globalAlpha = presence;
        ctx.fillStyle = rgba(BODY_BASE, 0.96);
        ctx.fill();

        ctx.clip();
        ctx.globalAlpha = 0.5 * presence;
        ctx.lineWidth = Math.max(2.4, t.widthRatio * min * 0.13);
        ctx.strokeStyle = rgba(VOID, 1);
        ctx.stroke();

        ctx.lineCap = "round";
        ctx.lineJoin = "round";

        ctx.globalCompositeOperation = "source-over";
        ctx.fillStyle = rgba(VOID, 1);
        ctx.globalAlpha = clamp(0.4 * presence, 0, 1);
        fillBand(ctx, t, -1, 0.5, 1.55);
        ctx.fillStyle = rgba(BODY_DARK, 1);
        ctx.globalAlpha = clamp(0.34 * presence, 0, 1);
        fillBand(ctx, t, -1, 0.72, 1.0);
        ctx.fillStyle = rgba(VOID, 1);
        ctx.globalAlpha = clamp(0.26 * presence, 0, 1);
        fillBand(ctx, t, -1, 0.9, 0.44);

        ctx.globalCompositeOperation = "lighter";
        ctx.globalAlpha = clamp(presence * detail, 0, 1);
        for (const band of LIGHT_BANDS) {
            ctx.fillStyle = bandGradient(ctx, t, band.stops);
            fillBand(ctx, t, 1, band.offset, band.widthFactor);
        }

        ctx.globalCompositeOperation = "lighter";
        ctx.fillStyle = "rgba(132, 52, 58, 1)";
        ctx.globalAlpha = clamp(0.18 * presence * detail * 0.9, 0, 1);
        fillBand(ctx, t, -1, 0.9, 0.36);

        ctx.globalAlpha = clamp(presence * detail, 0, 1);
        ctx.strokeStyle = bandGradient(ctx, t, WET_STOPS);
        strokeSide(ctx, t, Math.round(SEGMENTS * 0.24), SEGMENTS - 1, 0.92, 0.06);

        const darkBlob = buildBlobSprite("dark", 10, 6, 12);
        const warmBlob = buildBlobSprite("warm", 150, 98, 88);
        ctx.globalCompositeOperation = "source-over";
        for (let i = 0; i < 13; i += 1) {
            const s = 0.06 + i * 0.062;
            const index = clamp(Math.round(s * SEGMENTS), 0, SEGMENTS);
            const half = halfWidthCached(t, s);
            if (half < 5) continue;
            const nx = t.nx[index] ?? 0;
            const ny = t.ny[index] ?? 0;
            const side = Math.sin(i * 5.3 + t.phase * 2.1) * 0.58;
            const cx = (t.xs[index] ?? 0) + nx * half * side;
            const cy = (t.ys[index] ?? 0) + ny * half * side;
            const radius = half * (1.05 + 0.75 * Math.abs(Math.cos(i * 2.7 + t.phase)));
            ctx.globalAlpha = clamp(0.18 * presence * detail, 0, 1);
            ctx.drawImage(darkBlob, cx - radius, cy - radius * 0.85, radius * 2, radius * 1.7);
        }
        for (let i = 0; i < 5; i += 1) {
            const s = 0.2 + i * 0.14;
            const index = clamp(Math.round(s * SEGMENTS), 0, SEGMENTS);
            const half = halfWidthCached(t, s);
            const nx = t.nx[index] ?? 0;
            const ny = t.ny[index] ?? 0;
            const shade = nx * LIGHT_X + ny * LIGHT_Y;
            if (half < 5 || Math.abs(shade) < 0.2) continue;
            const cx = (t.xs[index] ?? 0) + nx * half * 0.6 * t.lightSign;
            const cy = (t.ys[index] ?? 0) + ny * half * 0.6 * t.lightSign;
            const radius = half * (0.7 + 0.5 * Math.abs(Math.sin(i * 3.1)));
            ctx.globalAlpha = clamp(0.1 * presence * detail, 0, 1);
            ctx.drawImage(warmBlob, cx - radius, cy - radius * 0.8, radius * 2, radius * 1.6);
        }

        ctx.globalCompositeOperation = "lighter";
        ctx.globalAlpha = clamp(presence * detail, 0, 1);
        ctx.strokeStyle = bandGradient(ctx, t, LANE_STOPS);
        const laneStart = Math.round(SEGMENTS * 0.12);
        const laneEnd = SEGMENTS - 2;
        let laneHalfSum = 0;
        for (let i = laneStart; i <= laneEnd; i += 1) {
            laneHalfSum += t.hw[i] ?? 0;
        }
        ctx.lineWidth = Math.max(1, (laneHalfSum / Math.max(1, laneEnd - laneStart + 1)) * 0.1);
        for (const lane of LANES) {
            ctx.beginPath();
            for (let i = laneStart; i <= laneEnd; i += 1) {
                const half = t.hw[i] ?? 0;
                const off = half * lane * Math.abs(shadeAt(t, i)) * t.lightSign;
                const px = (t.xs[i] ?? 0) + (t.nx[i] ?? 0) * off;
                const py = (t.ys[i] ?? 0) + (t.ny[i] ?? 0) * off;
                if (i === laneStart) ctx.moveTo(px, py);
                else ctx.lineTo(px, py);
            }
            ctx.stroke();
        }
        ctx.restore();
    }

    function drawFolds(ctx: CanvasRenderingContext2D, t: Tentacle, scene: Scene): void {
        const strength = scene.intensity * (0.45 + 0.55 * t.depth);
        const slots = [0.1, 0.24, 0.38, 0.52, 0.66, 0.78];
        ctx.save();
        ctx.lineCap = "round";
        for (let n = 0; n < slots.length; n += 1) {
            const slot = slots[n] ?? 0;
            const s = slot + Math.sin(n * 2.4 + t.phase) * 0.018;
            const i = clamp(Math.round(s * SEGMENTS), 0, SEGMENTS);
            const half = halfWidthCached(t, s);
            if (half < 4) continue;
            const x = t.xs[i] ?? 0;
            const y = t.ys[i] ?? 0;
            const nx = t.nx[i] ?? 0;
            const ny = t.ny[i] ?? 0;
            const tx = -ny;
            const ty = nx;
            const bend = half * 0.06;
            const push = half * 0.1 * -t.lightSign;
            const weight = 0.6 + 0.4 * Math.abs(Math.sin(n * 1.9 + t.phase * 0.7));

            ctx.globalAlpha = clamp(0.24 * weight * strength, 0, 1);
            ctx.lineWidth = Math.max(1, half * 0.038);
            ctx.strokeStyle = rgba(VOID, 0.9);
            ctx.beginPath();
            ctx.moveTo(x + nx * half * 0.94, y + ny * half * 0.94);
            ctx.quadraticCurveTo(x + tx * bend, y + ty * bend, x - nx * half * 0.94, y - ny * half * 0.94);
            ctx.stroke();

            ctx.globalAlpha = clamp(0.1 * weight * strength, 0, 1);
            ctx.lineWidth = Math.max(1, half * 0.02);
            ctx.strokeStyle = rgba(BODY_WARM, 0.9);
            ctx.beginPath();
            ctx.moveTo(x + nx * half * 0.86 + nx * push, y + ny * half * 0.86 + ny * push);
            ctx.quadraticCurveTo(
                x + tx * bend + nx * push,
                y + ty * bend + ny * push,
                x - nx * half * 0.86 + nx * push,
                y - ny * half * 0.86 + ny * push,
            );
            ctx.stroke();
        }
        ctx.restore();
    }

    function ventralSign(t: Tentacle, start: number, end: number): number {
        let sum = 0;
        let count = 0;
        const from = Math.round(start * SEGMENTS);
        const to = Math.round(end * SEGMENTS);
        for (let i = from; i <= to; i += 1) {
            sum += (t.nx[i] ?? 0) * LIGHT_X + (t.ny[i] ?? 0) * LIGHT_Y;
            count += 1;
        }
        return (count > 0 ? sum / count : 0) >= 0 ? -1 : 1;
    }

    function drawVentralSheen(ctx: CanvasRenderingContext2D, t: Tentacle, scene: Scene): void {
        const start = 0.18;
        const end = 0.78;
        const ventral = ventralSign(t, start, end);
        const from = Math.round(start * SEGMENTS);
        const to = Math.round(end * SEGMENTS);
        const strength = clamp(scene.intensity * (0.4 + 0.6 * t.depth), 0, 1);
        const LAYERS: number[][] = [
            [0.32, 0.03],
            [0.19, 0.042],
            [0.085, 0.04],
        ];
        const centerInset = 0.4;
        ctx.save();
        ctx.globalCompositeOperation = "lighter";
        ctx.fillStyle = rgba(BODY_WARM, 0.9);
        for (const layer of LAYERS) {
            const spread = layer[0] ?? 0;
            const alpha = layer[1] ?? 0;
            ctx.globalAlpha = clamp(alpha * strength, 0, 1);
            ctx.beginPath();
            for (let i = from; i <= to; i += 1) {
                const s = i / SEGMENTS;
                const half = t.hw[i] ?? 0;
                const fade = Math.min(1, (s - start) / 0.14) * Math.min(1, (end - s) / 0.18);
                const off = clamp((centerInset + spread * fade) * ventral, -0.9, 0.9);
                const x = (t.xs[i] ?? 0) + (t.nx[i] ?? 0) * half * off;
                const y = (t.ys[i] ?? 0) + (t.ny[i] ?? 0) * half * off;
                if (i === from) ctx.moveTo(x, y);
                else ctx.lineTo(x, y);
            }
            for (let i = to; i >= from; i -= 1) {
                const s = i / SEGMENTS;
                const half = t.hw[i] ?? 0;
                const fade = Math.min(1, (s - start) / 0.14) * Math.min(1, (end - s) / 0.18);
                const off = clamp((centerInset - spread * fade) * ventral, -0.9, 0.9);
                ctx.lineTo((t.xs[i] ?? 0) + (t.nx[i] ?? 0) * half * off, (t.ys[i] ?? 0) + (t.ny[i] ?? 0) * half * off);
            }
            ctx.closePath();
            ctx.fill();
        }
        ctx.restore();
    }

    function drawRimLight(ctx: CanvasRenderingContext2D, t: Tentacle, scene: Scene): void {
        const toneIndex = t.tone === 1 ? 1 : t.tone === 2 ? 2 : 0;
        const stops = RIM_STOPS[toneIndex] ?? RIM_STOPS[0] ?? [];
        ctx.save();
        ctx.lineCap = "round";
        ctx.lineJoin = "round";
        ctx.strokeStyle = bandGradient(ctx, t, stops);
        ctx.globalAlpha = clamp(scene.intensity * (0.5 + 0.5 * t.depth), 0, 1);
        strokeSide(ctx, t, 3, SEGMENTS, 0.95, 0);
        ctx.restore();
    }

    function drawTip(ctx: CanvasRenderingContext2D, t: Tentacle, min: number, scene: Scene): void {
        const tipX = t.xs[SEGMENTS] ?? 0;
        const tipY = t.ys[SEGMENTS] ?? 0;
        const tone = t.tone === 1 ? BRASS : t.tone === 2 ? PLUM : BODY_TIP;
        const pulse = 0.7 + 0.3 * Math.sin(scene.time * 0.9 + t.phase * 2);
        drawGlow(ctx, tone, tipX, tipY, min * 0.036, 0.1 * pulse * scene.intensity * (0.4 + 0.6 * t.depth));
    }

    function traceSilhouette(ctx: CanvasRenderingContext2D, t: Tentacle, widthScale: number): void {
        ctx.beginPath();
        for (let i = 0; i <= SEGMENTS; i += 1) {
            const x = (t.xs[i] ?? 0) + (t.nx[i] ?? 0) * (t.hw[i] ?? 0) * widthScale;
            const y = (t.ys[i] ?? 0) + (t.ny[i] ?? 0) * (t.hw[i] ?? 0) * widthScale;
            if (i === 0) ctx.moveTo(x, y);
            else ctx.lineTo(x, y);
        }
        for (let i = SEGMENTS; i >= 0; i -= 1) {
            const x = (t.xs[i] ?? 0) - (t.nx[i] ?? 0) * (t.hw[i] ?? 0) * widthScale;
            const y = (t.ys[i] ?? 0) - (t.ny[i] ?? 0) * (t.hw[i] ?? 0) * widthScale;
            ctx.lineTo(x, y);
        }
        ctx.closePath();
    }

    function paintInkTentacle(ctx: CanvasRenderingContext2D, t: Tentacle, scene: Scene): void {
        const depthAlpha = (0.28 + t.depth * 0.44) * scene.intensity;
        const pattern = ensureSkinPattern(ctx);

        traceSilhouette(ctx, t, 1.24);
        ctx.fillStyle = `rgba(3, 5, 10, ${(depthAlpha * 0.34).toFixed(3)})`;
        ctx.fill();

        traceSilhouette(ctx, t, 1.0);
        ctx.fillStyle = pattern || `rgba(9, 10, 17, ${(depthAlpha * 0.82).toFixed(3)})`;
        ctx.globalAlpha = clamp(depthAlpha * 0.92, 0, 0.88);
        ctx.fill();

        traceSilhouette(ctx, t, 0.64);
        ctx.globalAlpha = clamp(depthAlpha * 0.62, 0, 0.72);
        ctx.fillStyle = "rgba(4, 5, 9, 0.85)";
        ctx.fill();

        const rimAlpha = (0.06 + t.depth * 0.14) * scene.intensity * (0.85 + tideLight(scene.time) * 0.2);
        ctx.globalAlpha = 1;
        ctx.beginPath();
        const startIdx = Math.floor(SEGMENTS * 0.22);
        for (let i = startIdx; i <= SEGMENTS; i += 1) {
            const x = (t.xs[i] ?? 0) + (t.nx[i] ?? 0) * (t.hw[i] ?? 0) * 0.94 * t.lightSign;
            const y = (t.ys[i] ?? 0) + (t.ny[i] ?? 0) * (t.hw[i] ?? 0) * 0.94 * t.lightSign;
            if (i === startIdx) ctx.moveTo(x, y);
            else ctx.lineTo(x, y);
        }
        ctx.strokeStyle = rgba(t.depth > 0.7 ? BRASS : ABYSS_TEAL, rimAlpha);
        ctx.lineWidth = Math.max(0.8, 1.4 * t.depth);
        ctx.stroke();

        ctx.beginPath();
        for (let i = Math.floor(SEGMENTS * 0.14); i <= SEGMENTS - 2; i += 1) {
            const x = (t.xs[i] ?? 0) + (t.nx[i] ?? 0) * (t.hw[i] ?? 0) * 0.32 * t.lightSign;
            const y = (t.ys[i] ?? 0) + (t.ny[i] ?? 0) * (t.hw[i] ?? 0) * 0.32 * t.lightSign;
            if (i === Math.floor(SEGMENTS * 0.14)) ctx.moveTo(x, y);
            else ctx.lineTo(x, y);
        }
        ctx.strokeStyle = rgba(BONE, rimAlpha * 0.35);
        ctx.lineWidth = 0.75;
        ctx.stroke();
    }

    function draw(scene: Scene): void {
        if (tentacles.length === 0 || scene.intensity <= 0.004) {
            return;
        }
        const ctx = scene.ctx;
        if (scene.simplified) {
            ctx.save();
            for (const t of tentacles) {
                shapeSimplified(t, scene);
                paintInkTentacle(ctx, t, scene);
            }
            ctx.restore();
            return;
        }
        const min = Math.min(viewWidth, viewHeight);
        for (const t of tentacles) {
            shapeClassic(t, scene);
            drawBody(ctx, t, min, scene);
            drawFolds(ctx, t, scene);
            drawVentralSheen(ctx, t, scene);
            drawRimLight(ctx, t, scene);
            drawTip(ctx, t, min, scene);
        }
    }

    export const Tentacles: CanvasLayerApi = { rebuild, draw, dispose };
}
