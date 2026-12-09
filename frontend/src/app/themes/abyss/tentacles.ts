/**
 * 「深渊帷幕」主题 · 触手层（高级版无缝连续柱面着色 + FK 卷曲伸展 + 阻尼 FABRIK 鼠标追踪 + 精简水墨双态）
 *
 * - 高级版（simplified = false）：
 *   1. 100% 纵向无缝连续柱面光照：以多层嵌套二次中点样条柔化色带替代分段线性渐变四边形，
 *      任意 360° 盘卷与锥度收细下彻底消除“一节一节”的阶梯光照接缝，叠加中央古神之眼柔和径向暖光；
 *   2. 定弧长前向运动学（FK）+ 异步卷曲/伸展呼吸波：每根触手拥有独立多谐波卷展节律，
 *      从尖端向中段传播，模拟真实章鱼/蕨类卷梢在“紧致鹦鹉螺螺卷 ↔ 舒展探水长鞭”之间缓慢切换并伴随自然伸缩；
 *   3. 混合阻尼 FABRIK 逆向运动学鼠标追踪：指针靠近时，邻近 1–3 根中前景触手自动舒展卷梢，
 *      经二阶临界阻尼弹簧平滑追随并环绕指针微幅游弋（保持自然 S 波浪弧度、永不僵直），
 *      点击或触发 SAN/疯狂事件时惊缩回弹并迅速收卷，指针移开后柔和恢复自主呼吸；
 *   4. 离线预烘焙 3D 放射肌纹 / 侧视凸出双排错位吸盘精灵，严格贴合内凹腹面并深嵌无缝肉柄；
 *   5. 远/近景分层交错（drawBack 置于法阵与古神之眼之后，draw 绘制中前景环抱触手）。
 * - 精简模式（simplified = true）：100% 保持原 4–6 根边缘退隐水墨触手不变。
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
        /** 螺旋盘卷方向（+1 / -1），腹面吸盘严格绑定至卷曲内凹侧，永不跳边。 */
        curlSign: number;
        /** 梢部满卷累计强度（弧度尺度）。 */
        coilAmount: number;
        /** 根部反向 S 拱弧强度。 */
        archAmount: number;
        /** 卷曲 ↔ 伸展异步呼吸相位与角速度。 */
        coilPhase: number;
        coilSpeed: number;
        /** 伸展态残留微弯 / 满卷态倍率。 */
        coilMin: number;
        coilMax: number;
        /** 基础出射角偏移（弧度）。 */
        launchBias: number;
        /** 指针追踪 IK 权重与二阶阻尼弹簧状态（世界坐标）。 */
        seekWeight: number;
        seekX: number;
        seekY: number;
        seekVx: number;
        seekVy: number;
        seekReady: boolean;
        hoverAngle: number;
        hoverRadius: number;
        /** 帧内临时排序分数（用于挑选最近 1–3 根活跃追踪触手）。 */
        seekRaw: number;
        /** 点击/事件惊缩回弹状态。 */
        recoil: number;
        recoilVel: number;
        /** 骨骼、FK 参考线、段长、切/法线、宽度与轮廓缓冲（长度 MAX_SEGMENTS + 1）。 */
        xs: number[];
        ys: number[];
        fx: number[];
        fy: number[];
        segLen: number[];
        tx: number[];
        ty: number[];
        nx: number[];
        ny: number[];
        hw: number[];
        hwPos: number[];
        hwNeg: number[];
        arc: number[];
        kappa: number[];
        lx: number[];
        ly: number[];
        rx: number[];
        ry: number[];
        lightSign: number;
        ventral: number;
        avgLit: number;
        minX: number;
        minY: number;
        maxX: number;
        maxY: number;
    }

    interface ClassicPalette {
        key: string;
        shadow: Rgb;
        dorsalDeep: Rgb;
        dorsalMid: Rgb;
        dorsalLit: Rgb;
        ventral: Rgb;
        ventralBright: Rgb;
        suckerOuter: Rgb;
        suckerRim: Rgb;
        suckerLit: Rgb;
        suckerInner: Rgb;
        suckerCavity: Rgb;
        rimAccent: Rgb;
        bioTone: Rgb;
        mottleRgb: Rgb;
    }

    const SEGMENTS = 36;
    const CLASSIC_SEGMENTS_HIGH = 48;
    const CLASSIC_SEGMENTS_BALANCED = 36;
    const MAX_SEGMENTS = CLASSIC_SEGMENTS_HIGH;
    const WIDE_BREAKPOINT = 900;
    const BACK_DEPTH_CUTOFF = 0.45;
    const MAX_SEEKING_ARMS = 3;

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

    /** 主光源方向（左上方沉没大教堂天窗光柱）。 */
    const LIGHT_X = -0.52;
    const LIGHT_Y = -0.854;

    const FOG_COLOR: Rgb = { r: 9, g: 7, b: 16 };
    const WET_SPEC: Rgb = { r: 248, g: 234, b: 204 };

    /** 三组古籍克苏鲁深海色板：黑曜暗梅 / 蚀刻古铜褐 / 渊红酒紫。 */
    const CLASSIC_PALETTES: ClassicPalette[] = [
        {
            key: "plum",
            shadow: { r: 6, g: 4, b: 11 },
            dorsalDeep: { r: 20, g: 13, b: 29 },
            dorsalMid: { r: 58, g: 40, b: 64 },
            dorsalLit: { r: 122, g: 88, b: 104 },
            ventral: { r: 108, g: 82, b: 74 },
            ventralBright: { r: 154, g: 122, b: 104 },
            suckerOuter: { r: 92, g: 64, b: 62 },
            suckerRim: { r: 186, g: 152, b: 126 },
            suckerLit: { r: 238, g: 218, b: 188 },
            suckerInner: { r: 112, g: 56, b: 58 },
            suckerCavity: { r: 18, g: 8, b: 15 },
            rimAccent: { r: 214, g: 180, b: 124 },
            bioTone: BRASS,
            mottleRgb: { r: 146, g: 94, b: 118 },
        },
        {
            key: "bronze",
            shadow: { r: 7, g: 5, b: 9 },
            dorsalDeep: { r: 24, g: 17, b: 19 },
            dorsalMid: { r: 64, g: 47, b: 40 },
            dorsalLit: { r: 134, g: 98, b: 70 },
            ventral: { r: 116, g: 88, b: 70 },
            ventralBright: { r: 164, g: 132, b: 98 },
            suckerOuter: { r: 98, g: 70, b: 52 },
            suckerRim: { r: 196, g: 164, b: 122 },
            suckerLit: { r: 244, g: 224, b: 184 },
            suckerInner: { r: 118, g: 64, b: 46 },
            suckerCavity: { r: 20, g: 10, b: 9 },
            rimAccent: { r: 226, g: 192, b: 122 },
            bioTone: BRASS,
            mottleRgb: { r: 174, g: 128, b: 76 },
        },
        {
            key: "oxblood",
            shadow: { r: 8, g: 4, b: 9 },
            dorsalDeep: { r: 26, g: 12, b: 21 },
            dorsalMid: { r: 70, g: 34, b: 44 },
            dorsalLit: { r: 136, g: 76, b: 78 },
            ventral: { r: 116, g: 78, b: 74 },
            ventralBright: { r: 164, g: 120, b: 108 },
            suckerOuter: { r: 98, g: 52, b: 54 },
            suckerRim: { r: 190, g: 148, b: 124 },
            suckerLit: { r: 240, g: 212, b: 186 },
            suckerInner: { r: 122, g: 46, b: 50 },
            suckerCavity: { r: 22, g: 7, b: 12 },
            rimAccent: { r: 210, g: 140, b: 114 },
            bioTone: OXBLOOD,
            mottleRgb: { r: 168, g: 76, b: 72 },
        },
    ];

    /** 连续柱面嵌套样条带配置（r ∈ [-1, +1]：-1 为背缘，+1 为腹缘）。 */
    const DORSAL_MID_BANDS_HIGH: ReadonlyArray<readonly [number, number]> = [
        [-0.90, 0.44],
        [-0.82, 0.31],
        [-0.75, 0.19],
        [-0.68, 0.07],
        [-0.61, -0.04],
        [-0.54, -0.15],
    ];
    const DORSAL_MID_BANDS_BAL: ReadonlyArray<readonly [number, number]> = [
        [-0.88, 0.40],
        [-0.76, 0.20],
        [-0.64, 0.02],
        [-0.54, -0.14],
    ];
    const DORSAL_LIT_BANDS_HIGH: ReadonlyArray<readonly [number, number]> = [
        [-0.72, 0.08],
        [-0.65, -0.03],
        [-0.59, -0.13],
        [-0.53, -0.21],
        [-0.47, -0.29],
        [-0.42, -0.35],
    ];
    const DORSAL_LIT_BANDS_BAL: ReadonlyArray<readonly [number, number]> = [
        [-0.70, 0.04],
        [-0.60, -0.12],
        [-0.51, -0.24],
        [-0.43, -0.33],
    ];
    const VENTRAL_BANDS_HIGH: ReadonlyArray<readonly [number, boolean]> = [
        [0.44, false],
        [0.54, false],
        [0.64, false],
        [0.74, true],
        [0.83, true],
        [0.91, true],
    ];
    const VENTRAL_BANDS_BAL: ReadonlyArray<readonly [number, boolean]> = [
        [0.46, false],
        [0.60, false],
        [0.74, true],
        [0.87, true],
    ];

    let tentacles: Tentacle[] = [];
    let viewWidth = 0;
    let viewHeight = 0;
    let classicSegs = CLASSIC_SEGMENTS_HIGH;
    let lastShapedTime = -1;
    let madnessAge = -1;
    let critAge = -1;

    const blobCache = new Map<string, HTMLCanvasElement>();
    const suckerInnerCache = new Map<string, HTMLCanvasElement>();
    const suckerSideCache = new Map<string, HTMLCanvasElement>();
    let skinPattern: CanvasPattern | null = null;
    let skinPatternCanvas: HTMLCanvasElement | null = null;
    let classicHatchPattern: CanvasPattern | null = null;
    let classicHatchCanvas: HTMLCanvasElement | null = null;
    let cachedEyeGlow: CanvasGradient | null = null;
    let cachedEyeGlowW = 0;
    let cachedEyeGlowH = 0;

    function fxSettings(): FxSettings {
        return AbyssFx.settings();
    }

    /** 支持升序与降序边界的标准 Hermite smoothstep。 */
    function smoothstep(edge0: number, edge1: number, x: number): number {
        if (edge0 === edge1) return x < edge0 ? 0 : 1;
        const t = clamp((x - edge0) / (edge1 - edge0), 0, 1);
        return t * t * (3 - 2 * t);
    }

    function mixRgb(a: Rgb, b: Rgb, t: number): Rgb {
        const k = clamp(t, 0, 1);
        return {
            r: Math.round(a.r + (b.r - a.r) * k),
            g: Math.round(a.g + (b.g - a.g) * k),
            b: Math.round(a.b + (b.b - a.b) * k),
        };
    }

    function buildBlobSprite(key: string, r: number, g: number, b: number): HTMLCanvasElement {
        const cached = blobCache.get(key);
        if (cached !== undefined) {
            return cached;
        }
        const size = 64;
        const sprite = document.createElement("canvas");
        sprite.width = size;
        sprite.height = size;
        const ctx = sprite.getContext("2d");
        if (ctx) {
            const c = size / 2;
            const grad = ctx.createRadialGradient(c, c, 0, c, c, c);
            grad.addColorStop(0, `rgba(${r}, ${g}, ${b}, 0.88)`);
            grad.addColorStop(0.45, `rgba(${r}, ${g}, ${b}, 0.42)`);
            grad.addColorStop(0.76, `rgba(${r}, ${g}, ${b}, 0.12)`);
            grad.addColorStop(1, `rgba(${r}, ${g}, ${b}, 0)`);
            ctx.fillStyle = grad;
            ctx.fillRect(0, 0, size, size);
        }
        blobCache.set(key, sprite);
        return sprite;
    }

    /** 预烘焙 3D 俯斜视腹面吸盘精灵（64×64）。 */
    function getInnerSuckerSprite(pal: ClassicPalette): HTMLCanvasElement {
        const cached = suckerInnerCache.get(pal.key);
        if (cached !== undefined) return cached;
        const size = 64;
        const c = size * 0.5;
        const r = size * 0.34;
        const canvas = document.createElement("canvas");
        canvas.width = size;
        canvas.height = size;
        const ctx = canvas.getContext("2d");
        if (ctx !== null) {
            const ao = ctx.createRadialGradient(c + 1.5, c - 2.5, r * 0.55, c + 1.5, c - 2.5, r * 1.42);
            ao.addColorStop(0, rgba(pal.shadow, 0.72));
            ao.addColorStop(0.62, rgba(pal.shadow, 0.32));
            ao.addColorStop(1, rgba(pal.shadow, 0));
            ctx.fillStyle = ao;
            ctx.fillRect(0, 0, size, size);

            const dome = ctx.createRadialGradient(c - r * 0.24, c + r * 0.28, r * 0.1, c, c, r);
            dome.addColorStop(0, rgba(pal.suckerLit, 0.96));
            dome.addColorStop(0.48, rgba(pal.suckerRim, 0.98));
            dome.addColorStop(0.84, rgba(pal.suckerOuter, 0.96));
            dome.addColorStop(1, rgba(pal.shadow, 0.94));
            ctx.beginPath();
            ctx.arc(c, c, r, 0, TAU);
            ctx.fillStyle = dome;
            ctx.fill();

            ctx.save();
            ctx.beginPath();
            ctx.arc(c, c, r * 0.92, 0, TAU);
            ctx.clip();
            ctx.lineWidth = 1.0;
            for (let k = 0; k < 14; k += 1) {
                const a = (k / 14) * TAU;
                ctx.strokeStyle = k % 2 === 0 ? rgba(pal.shadow, 0.26) : rgba(pal.suckerLit, 0.16);
                ctx.beginPath();
                ctx.moveTo(c + Math.cos(a) * r * 0.44, c + Math.sin(a) * r * 0.44);
                ctx.lineTo(c + Math.cos(a) * r * 0.92, c + Math.sin(a) * r * 0.92);
                ctx.stroke();
            }
            ctx.restore();

            const pit = ctx.createRadialGradient(c, c + r * 0.08, r * 0.06, c, c + r * 0.02, r * 0.56);
            pit.addColorStop(0, rgba(pal.suckerCavity, 0.98));
            pit.addColorStop(0.58, rgba(pal.suckerCavity, 0.88));
            pit.addColorStop(0.86, rgba(pal.suckerInner, 0.72));
            pit.addColorStop(1, rgba(pal.suckerRim, 0));
            ctx.beginPath();
            ctx.arc(c, c + r * 0.02, r * 0.56, 0, TAU);
            ctx.fillStyle = pit;
            ctx.fill();

            ctx.strokeStyle = rgba(WET_SPEC, 0.64);
            ctx.lineWidth = 2.0;
            ctx.lineCap = "round";
            ctx.beginPath();
            ctx.arc(c, c, r * 0.74, Math.PI * 0.22, Math.PI * 0.76);
            ctx.stroke();

            ctx.fillStyle = rgba(WET_SPEC, 0.68);
            ctx.beginPath();
            ctx.arc(c - r * 0.36, c + r * 0.56, 1.8, 0, TAU);
            ctx.fill();
        }
        suckerInnerCache.set(pal.key, canvas);
        return canvas;
    }

    /** 预烘焙 3D 侧视突出边缘吸盘精灵（64×64，朝 +y 伸出，宽厚肉柄无缝融入腹缘）。 */
    function getSideSuckerSprite(pal: ClassicPalette): HTMLCanvasElement {
        const cached = suckerSideCache.get(pal.key);
        if (cached !== undefined) return cached;
        const size = 64;
        const cx = size * 0.5;
        const canvas = document.createElement("canvas");
        canvas.width = size;
        canvas.height = size;
        const ctx = canvas.getContext("2d");
        if (ctx !== null) {
            const stalkGrad = ctx.createLinearGradient(cx - 22, 0, cx + 22, 34);
            stalkGrad.addColorStop(0, rgba(pal.suckerOuter, 0.92));
            stalkGrad.addColorStop(0.32, rgba(pal.ventral, 0.98));
            stalkGrad.addColorStop(0.68, rgba(pal.ventralBright, 0.98));
            stalkGrad.addColorStop(1, rgba(pal.suckerOuter, 0.92));
            ctx.beginPath();
            ctx.moveTo(cx - 22, 0);
            ctx.quadraticCurveTo(cx - 19, 22, cx - 23, 35);
            ctx.lineTo(cx + 23, 35);
            ctx.quadraticCurveTo(cx + 19, 22, cx + 22, 0);
            ctx.closePath();
            ctx.fillStyle = stalkGrad;
            ctx.fill();

            ctx.beginPath();
            ctx.ellipse(cx, 38, 24, 15, 0, 0, TAU);
            const rimGrad = ctx.createRadialGradient(cx - 6, 42, 3, cx, 38, 25);
            rimGrad.addColorStop(0, rgba(pal.suckerLit, 0.94));
            rimGrad.addColorStop(0.50, rgba(pal.suckerRim, 0.96));
            rimGrad.addColorStop(0.84, rgba(pal.suckerOuter, 0.96));
            rimGrad.addColorStop(1, rgba(pal.shadow, 0.92));
            ctx.fillStyle = rimGrad;
            ctx.fill();
            ctx.lineWidth = 1.4;
            ctx.strokeStyle = rgba(pal.shadow, 0.72);
            ctx.stroke();

            const pit = ctx.createRadialGradient(cx, 41.5, 2, cx, 41, 14.5);
            pit.addColorStop(0, rgba(pal.suckerCavity, 0.96));
            pit.addColorStop(0.60, rgba(pal.suckerCavity, 0.86));
            pit.addColorStop(0.88, rgba(pal.suckerInner, 0.68));
            pit.addColorStop(1, rgba(pal.suckerRim, 0));
            ctx.beginPath();
            ctx.ellipse(cx, 41, 14, 7.8, 0, 0, TAU);
            ctx.fillStyle = pit;
            ctx.fill();

            ctx.strokeStyle = rgba(WET_SPEC, 0.56);
            ctx.lineWidth = 1.8;
            ctx.lineCap = "round";
            ctx.beginPath();
            ctx.ellipse(cx, 40, 18.8, 10, 0, Math.PI * 0.18, Math.PI * 0.74);
            ctx.stroke();
        }
        suckerSideCache.set(pal.key, canvas);
        return canvas;
    }

    /** 精简水墨模式专用铜版画肌理（原样保留）。 */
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

    /** 高级版透明叠加细微铜版交叉排线 + 生物色素微粒贴图。 */
    function ensureClassicHatch(ctx: CanvasRenderingContext2D): CanvasPattern | null {
        if (classicHatchPattern !== null) {
            return classicHatchPattern;
        }
        const size = 84;
        const tile = document.createElement("canvas");
        tile.width = size;
        tile.height = size;
        const tCtx = tile.getContext("2d");
        if (tCtx === null) {
            return null;
        }
        const rand = createSessionRandom(0x6b2f);
        tCtx.lineWidth = 0.6;
        tCtx.strokeStyle = "rgba(220, 196, 152, 0.065)";
        for (let i = -size; i < size * 2; i += 7) {
            tCtx.beginPath();
            tCtx.moveTo(i, 0);
            tCtx.lineTo(i + size * 0.55, size);
            tCtx.stroke();
        }
        tCtx.strokeStyle = "rgba(4, 2, 8, 0.20)";
        for (let i = -size; i < size * 2; i += 9) {
            tCtx.beginPath();
            tCtx.moveTo(i + size * 0.45, 0);
            tCtx.lineTo(i, size);
            tCtx.stroke();
        }
        for (let i = 0; i < 84; i += 1) {
            const x = rand() * size;
            const y = rand() * size;
            const r = 0.7 + rand() * 1.9;
            tCtx.fillStyle = rand() < 0.62 ? "rgba(6, 3, 10, 0.20)" : "rgba(199, 162, 92, 0.065)";
            tCtx.beginPath();
            tCtx.arc(x, y, r, 0, TAU);
            tCtx.fill();
        }
        classicHatchCanvas = tile;
        classicHatchPattern = ctx.createPattern(tile, "repeat");
        return classicHatchPattern;
    }

    function dispose(): void {
        tentacles = [];
        lastShapedTime = -1;
        madnessAge = -1;
        critAge = -1;
        for (const sprite of blobCache.values()) ThemeFxEngine.disposeCanvas2D(sprite);
        for (const sprite of suckerInnerCache.values()) ThemeFxEngine.disposeCanvas2D(sprite);
        for (const sprite of suckerSideCache.values()) ThemeFxEngine.disposeCanvas2D(sprite);
        blobCache.clear();
        suckerInnerCache.clear();
        suckerSideCache.clear();
        skinPattern = null;
        ThemeFxEngine.disposeCanvas2D(skinPatternCanvas);
        skinPatternCanvas = null;
        classicHatchPattern = null;
        ThemeFxEngine.disposeCanvas2D(classicHatchCanvas);
        classicHatchCanvas = null;
        cachedEyeGlow = null;
        cachedEyeGlowW = 0;
        cachedEyeGlowH = 0;
    }

    function makeBuf(): number[] {
        return new Array<number>(MAX_SEGMENTS + 1).fill(0);
    }

    function makeTentacle(
        side: Side,
        anchor: number,
        seed: number,
        rand: (min: number, max: number) => number,
    ): Tentacle {
        const short = side !== "bottom";
        const defaultSign = seed % 2 === 0 ? -1 : 1;
        return {
            side,
            anchor,
            lengthRatio: short ? rand(0.28, 0.38) : rand(0.56, 0.68),
            widthRatio: short ? rand(0.078, 0.106) : rand(0.098, 0.126),
            lean: defaultSign * rand(0.10, 0.26),
            curl: defaultSign * rand(0.10, 0.34),
            bulge: rand(0.12, 0.26),
            amplitude: rand(0.05, 0.095),
            phase: rand(0, TAU),
            speed: rand(0.22, 0.36),
            depth: rand(0.35, 1),
            tone: seed % 5 === 1 ? 1 : seed % 7 === 3 ? 2 : 0,
            curlSign: defaultSign,
            coilAmount: rand(22, 32),
            archAmount: rand(0.65, 1.0),
            coilPhase: rand(0, TAU),
            coilSpeed: rand(0.30, 0.48),
            coilMin: rand(0.08, 0.20),
            coilMax: rand(1.06, 1.28),
            launchBias: 0,
            seekWeight: 0,
            seekX: 0,
            seekY: 0,
            seekVx: 0,
            seekVy: 0,
            seekReady: false,
            hoverAngle: rand(0, TAU),
            hoverRadius: rand(18, 42),
            seekRaw: 0,
            recoil: 0,
            recoilVel: 0,
            xs: makeBuf(),
            ys: makeBuf(),
            fx: makeBuf(),
            fy: makeBuf(),
            segLen: makeBuf(),
            tx: makeBuf(),
            ty: makeBuf(),
            nx: makeBuf(),
            ny: makeBuf(),
            hw: makeBuf(),
            hwPos: makeBuf(),
            hwNeg: makeBuf(),
            arc: makeBuf(),
            kappa: makeBuf(),
            lx: makeBuf(),
            ly: makeBuf(),
            rx: makeBuf(),
            ry: makeBuf(),
            lightSign: 1,
            ventral: 1,
            avgLit: 0.5,
            minX: 0,
            minY: 0,
            maxX: 0,
            maxY: 0,
        };
    }

    function rebuild(
        viewport: Viewport,
        mode: ThemeFxEngine.PerformanceMode,
        simplified: boolean,
    ): void {
        viewWidth = viewport.width;
        viewHeight = viewport.height;
        classicSegs = mode === "high" ? CLASSIC_SEGMENTS_HIGH : CLASSIC_SEGMENTS_BALANCED;
        lastShapedTime = -1;
        const wide = viewport.width >= WIDE_BREAKPOINT;
        const fx = fxSettings();
        const nextRandom = createSessionRandom(0x7e11);
        const rand = (min: number, max: number): number => min + nextRandom() * (max - min);
        let phaseIndex = 0;

        const arm = (
            side: Side,
            anchor: number,
            width: number,
            length: number,
            depth: number,
            lean: number,
            curl: number,
            coil = 28,
            arch = 0.82,
            launchBias = 0,
            toneOverride?: number,
            coilPhaseOverride?: number,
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
                t.lean = lean + rand(-0.04, 0.04);
                t.curl = curl + rand(-0.05, 0.05);
                t.curlSign = curl >= 0 ? 1 : -1;
                t.coilAmount = coil * rand(0.92, 1.08);
                t.archAmount = arch * rand(0.88, 1.12);
                t.launchBias = launchBias + rand(-0.035, 0.035);
                t.amplitude = side === "bottom" ? rand(0.46, 0.76) : rand(0.50, 0.82);
                t.speed = rand(0.32, 0.50) * (0.8 + depth * 0.3);
                // 错峰分配卷展相位，确保任意时刻同时存在紧卷螺涡、半展弯钩与优雅伸展态
                t.coilPhase = coilPhaseOverride ?? ((phaseIndex * 2.39996) % TAU);
                t.coilSpeed = rand(0.38, 0.62);
                t.coilMin = rand(0.04, 0.18);
                t.coilMax = rand(1.06, 1.28);
                t.ventral = t.curlSign;
                t.hoverAngle = phaseIndex * 1.9 + rand(-0.3, 0.3);
                t.hoverRadius = 14 + (phaseIndex % 3) * 12;
                if (toneOverride !== undefined) {
                    t.tone = toneOverride;
                }
                phaseIndex += 1;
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
            const bottomCount = clamp(Math.round(baseCount * density), wide ? 3 : 2, wide ? 8 : 5);
            const curatedWide = [0.19, 0.31, 0.43, 0.57, 0.69, 0.81, 0.11, 0.89];
            for (let index = 0; index < bottomCount; index += 1) {
                const rawAnchor = wide && index < curatedWide.length
                    ? (curatedWide[index] ?? 0.5)
                    : 0.16 + (0.68 * index) / Math.max(1, bottomCount - 1);
                const anchor = clamp(rawAnchor + rand(-0.014, 0.014), 0.06, 0.94);
                const distCenter = Math.abs(anchor - 0.5);
                const inner = distCenter < 0.13;
                const heroCorner = distCenter >= 0.26 && distCenter <= 0.36;
                const leftSide = anchor < 0.5;
                const curlDir = leftSide ? -1 : 1;
                const launchBias = inner
                    ? (leftSide ? -0.14 : 0.14)
                    : heroCorner
                        ? (leftSide ? 0.24 : -0.32)
                        : (leftSide ? 0.08 : -0.04);
                const depth = inner
                    ? rand(0.28, 0.40)
                    : heroCorner
                        ? rand(0.86, 0.95)
                        : rand(0.56, 0.68);
                const width = inner
                    ? rand(0.088, 0.108)
                    : heroCorner
                        ? rand(0.106, 0.124)
                        : rand(0.072, 0.088);
                const coil = inner ? rand(18, 22) : heroCorner ? rand(32, 36) : rand(28, 33);
                const arch = inner ? 0.68 : heroCorner ? 0.92 : 0.78;
                const tone = heroCorner ? (leftSide ? 0 : 1) : (index % 3);
                list.push(
                    arm(
                        "bottom",
                        anchor,
                        width,
                        inner ? BASE_HEIGHT.bottomInner : BASE_HEIGHT.bottomOuter,
                        depth,
                        leftSide ? 0.10 : -0.10,
                        curlDir * 0.28,
                        coil,
                        arch,
                        launchBias,
                        tone,
                    ),
                );
            }

            if (wide && density >= 0.55) {
                // 左翼主角触手：水平探入左侧留白，支持优雅卷螺与舒展探向鼠标
                list.push(arm("left", 0.42, 0.108, BASE_HEIGHT.sideTall, 0.96, -0.08, 0.34, 34, 0.84, -0.06, 0, 0.6));
                // 左翼下侧辅触手：错峰呼吸（主角卷时辅蔓舒展）
                list.push(arm("left", 0.78, 0.078, BASE_HEIGHT.sideShort, 0.74, 0.08, -0.28, 30, 0.72, 0.06, 2, 3.8));
                // 右翼主角触手：水平探入右侧留白
                list.push(arm("right", 0.44, 0.108, BASE_HEIGHT.sideMidTall, 0.95, 0.08, -0.34, 34, 0.84, 0.06, 1, 2.2));
                // 右翼下侧辅触手
                list.push(arm("right", 0.79, 0.076, BASE_HEIGHT.sideMidShort, 0.72, -0.08, 0.28, 30, 0.72, -0.06, 0, 5.1));
                // 顶部环抱垂蔓触手（左右中景 + 中央远景暗影）
                list.push(arm("top", 0.22, 0.072, BASE_HEIGHT.topTall, 0.58, 0.06, 0.30, 31, 0.70, 0.16, 1, 1.4));
                list.push(arm("top", 0.50, 0.082, BASE_HEIGHT.topMid, 0.32, -0.05, -0.22, 18, 0.62, -0.08, 0, 4.4));
                list.push(arm("top", 0.78, 0.072, BASE_HEIGHT.topShort, 0.58, -0.06, -0.30, 31, 0.70, -0.16, 2, 2.9));
            }
        }

        list.sort((a, b) => a.depth - b.depth);
        tentacles = list;
    }

    function triggerEvent(detail: ThemeFxEngine.FxEventDetail): void {
        if (detail.type === "madness" || detail.type === "san_loss") {
            madnessAge = 0;
            for (const t of tentacles) {
                t.recoilVel += (detail.type === "madness" ? 3.8 : 2.4) * (0.5 + t.depth * 0.5);
            }
        } else if (detail.type === "critical_success") {
            critAge = 0;
            for (const t of tentacles) {
                t.recoilVel -= 1.6 * (0.4 + t.depth * 0.6);
            }
        }
    }

    function onPointerDown(clientX: number, clientY: number): void {
        if (tentacles.length === 0) return;
        const n = classicSegs;
        const midIdx = Math.round(n * 0.64);
        for (const t of tentacles) {
            const mx = t.xs[midIdx] ?? 0;
            const my = t.ys[midIdx] ?? 0;
            const tx = t.xs[n] ?? 0;
            const ty = t.ys[n] ?? 0;
            const dist = Math.min(Math.hypot(clientX - mx, clientY - my), Math.hypot(clientX - tx, clientY - ty));
            if (dist < 380) {
                const power = (1 - dist / 380) * (0.6 + t.depth * 0.65);
                t.recoilVel += 4.4 * power;
            }
        }
    }

    /** 头足类肌肉静力臂宽分布（健壮肌肩 + 双曲渐细 + 轻微蠕动节律 + 纤细鞭梢）。 */
    function classicHalfWidth(t: Tentacle, u: number, min: number, time: number): number {
        const base = t.widthRatio * min * 0.50;
        const shoulder = 1 + 0.14 * Math.exp(-Math.pow((u - 0.08) / 0.12, 2));
        const taper = Math.pow(Math.max(0, 1 - u), 1.24) * (0.78 + 0.22 * Math.cos(u * Math.PI * 0.5));
        const swell = 1 + Math.sin(u * Math.PI * 1.4 + t.phase * 0.35) * t.bulge * 0.22;
        const peristalsis = 1 + 0.036 * Math.sin(u * 10 - time * 1.05 + t.phase);
        return Math.max(0.9, base * shoulder * taper * swell * peristalsis * tide(time));
    }

    /** 计算触手根部坐标、初始出射角与基准总弧长（用于稳定的 FK 与鼠标邻近判定）。 */
    function computeRootAndLength(
        t: Tentacle,
        scene: Scene,
    ): { rx: number; ry: number; theta0: number; baseLen: number; parX: number; parY: number } {
        const min = Math.min(viewWidth, viewHeight);
        const isSide = t.side === "left" || t.side === "right";
        const isFar = t.depth < BACK_DEPTH_CUTOFF;
        const reachScale = isSide
            ? clamp(viewWidth / Math.max(1, min * 1.44), 0.98, 1.22)
            : (t.side === "top" ? 1.22 : (isFar ? 0.96 : 1.06));
        const baseLen = t.lengthRatio * min * reachScale * tide(scene.time);
        const parX = scene.pointer.x * 13 * t.depth;
        const parY = scene.pointer.y * 8 * t.depth;

        let rx = 0;
        let ry = 0;
        let theta0 = 0;
        if (t.side === "bottom") {
            rx = t.anchor * viewWidth + parX * 0.2;
            ry = viewHeight + min * 0.045 + parY * 0.1;
            theta0 = -Math.PI * 0.5 + t.launchBias;
        } else if (t.side === "top") {
            rx = t.anchor * viewWidth + parX * 0.18;
            ry = -min * 0.04 + parY * 0.08;
            theta0 = Math.PI * 0.5 + t.launchBias;
        } else if (t.side === "left") {
            rx = -min * 0.035 + parX * 0.1;
            ry = t.anchor * viewHeight + parY * 0.2;
            theta0 = t.launchBias;
        } else {
            rx = viewWidth + min * 0.035 + parX * 0.1;
            ry = t.anchor * viewHeight + parY * 0.2;
            theta0 = Math.PI + t.launchBias;
        }
        theta0 += (isSide ? scene.pointer.y : scene.pointer.x) * 0.04 * t.depth;
        return { rx, ry, theta0, baseLen, parX, parY };
    }

    /** 预评估每根触手对鼠标的邻近权重，平滑挑选最近的 1–3 根主动伸展追随指针。 */
    function computeSeekRankings(scene: Scene): void {
        if (!scene.pointer.inside) {
            for (const t of tentacles) t.seekRaw = 0;
            return;
        }
        const min = Math.min(viewWidth, viewHeight);
        const px = scene.pointer.clientX;
        const py = scene.pointer.clientY;
        const reachRadius = clamp(min * 0.64, 290, 560);
        const candidates: Tentacle[] = [];

        for (const t of tentacles) {
            t.seekRaw = 0;
            if (t.depth < BACK_DEPTH_CUTOFF) continue;
            const { rx, ry, theta0, baseLen } = computeRootAndLength(t, scene);
            // 沿自然出射方向取 66% 处的静息探查中心，避免追随反馈引起自激抖动
            const probeX = rx + Math.cos(theta0) * baseLen * 0.66;
            const probeY = ry + Math.sin(theta0) * baseLen * 0.66;
            const dProbe = Math.hypot(px - probeX, py - probeY);
            const tipX = t.seekReady ? (t.xs[classicSegs] ?? probeX) : probeX;
            const tipY = t.seekReady ? (t.ys[classicSegs] ?? probeY) : probeY;
            const dTip = Math.hypot(px - tipX, py - tipY);
            const dEff = Math.min(dProbe, dTip * 1.12);
            const dRoot = Math.hypot(px - rx, py - ry);
            const maxReach = baseLen * 1.42;
            if (dEff < reachRadius && dRoot < maxReach) {
                const prox = smoothstep(reachRadius, reachRadius * 0.16, dEff);
                const lenGate = smoothstep(maxReach, baseLen * 0.86, dRoot);
                // 点击惊缩期间短暂抑制追踪，惊缩后自然重新探向鼠标
                const recoilGate = clamp(1 - Math.max(0, t.recoil) * 1.35, 0, 1);
                const raw = prox * lenGate * recoilGate * (0.55 + 0.45 * t.depth);
                if (raw > 0.01) {
                    t.seekRaw = raw;
                    candidates.push(t);
                }
            }
        }

        if (candidates.length > MAX_SEEKING_ARMS) {
            candidates.sort((a, b) => b.seekRaw - a.seekRaw);
            for (let i = MAX_SEEKING_ARMS; i < candidates.length; i += 1) {
                // 超出前 3 根的远处触手只保留极轻的好奇微倾，画面保持克制优雅
                candidates[i]!.seekRaw *= 0.22;
            }
        }
    }

    /**
     * 软约束 FABRIK 逆向运动学：
     * 让触手尖端平滑追随目标点 (goalX, goalY)，同时在中段保留 FK 生物 S 波浪柔度，
     * 严格保持每段弧长不变并限制最大伸展比 ≤ 0.93（绝不拉成僵硬直棍）。
     */
    function applySoftFabrik(
        t: Tentacle,
        rx: number,
        ry: number,
        goalX: number,
        goalY: number,
        totalLen: number,
        weight: number,
        scene: Scene,
    ): void {
        const n = classicSegs;
        let gx = goalX;
        let gy = goalY;
        const gdx = gx - rx;
        const gdy = gy - ry;
        const gDist = Math.hypot(gdx, gdy) || 1;
        const maxDist = totalLen * 0.92;
        if (gDist > maxDist) {
            gx = rx + (gdx / gDist) * maxDist;
            gy = ry + (gdy / gDist) * maxDist;
        }

        const xs = t.xs;
        const ys = t.ys;
        const fx = t.fx;
        const fy = t.fy;
        const segLen = t.segLen;
        const eyeX = viewWidth * 0.5;
        const eyeY = viewHeight * 0.455;
        const eyeSafeR = Math.min(viewWidth, viewHeight) * 0.20;

        // 3 次前后向 FABRIK 迭代 + 柔软 FK 波浪松弛
        const iterations = scene.mode === "balanced" ? 2 : 3;
        const wiggleClock = scene.time * (1.2 + t.speed) + t.phase;
        for (let iter = 0; iter < iterations; iter += 1) {
            // 1) 后向到达：从尖端拉向目标点
            xs[n] = gx;
            ys[n] = gy;
            for (let i = n - 1; i >= 0; i -= 1) {
                const dx = (xs[i] ?? 0) - (xs[i + 1] ?? 0);
                const dy = (ys[i] ?? 0) - (ys[i + 1] ?? 0);
                const d = Math.hypot(dx, dy) || 1e-4;
                const sl = segLen[i] ?? 1;
                const ratio = sl / d;
                xs[i] = (xs[i + 1] ?? 0) + dx * ratio;
                ys[i] = (ys[i + 1] ?? 0) + dy * ratio;
            }

            // 2) 生物柔度松弛：中段柔和回拉向自然 S 波浪，且避免直穿古神之眼瞳孔
            const baseRelax = iter === iterations - 1 ? 0.14 : 0.24;
            for (let i = 1; i < n; i += 1) {
                const u = i / n;
                const env = Math.pow(1 - u, 1.35) * baseRelax * (1 - weight * 0.32);
                let px = lerp(xs[i] ?? 0, fx[i] ?? 0, env);
                let py = lerp(ys[i] ?? 0, fy[i] ?? 0, env);

                // 追随过程中仍保留细微游弋波纹
                if (iter === 0) {
                    const waveEnv = Math.sin(u * Math.PI) * weight * 1.4;
                    const wave = Math.sin(wiggleClock - u * 5.2) * waveEnv;
                    const sdx = (xs[i + 1] ?? px) - (xs[i - 1] ?? px);
                    const sdy = (ys[i + 1] ?? py) - (ys[i - 1] ?? py);
                    const sLen = Math.hypot(sdx, sdy) || 1;
                    px += (-sdy / sLen) * wave;
                    py += (sdx / sLen) * wave;
                }

                // 轻柔绕开中央古神之眼
                const ex = px - eyeX;
                const ey = py - eyeY;
                const eDist = Math.hypot(ex, ey);
                if (eDist < eyeSafeR && eDist > 1) {
                    const push = (eyeSafeR - eDist) * 0.35;
                    px += (ex / eDist) * push;
                    py += (ey / eDist) * push;
                }
                xs[i] = px;
                ys[i] = py;
            }

            // 3) 前向到达：钉死根部并向外恢复严格弧长
            xs[0] = rx;
            ys[0] = ry;
            for (let i = 1; i <= n; i += 1) {
                const dx = (xs[i] ?? 0) - (xs[i - 1] ?? 0);
                const dy = (ys[i] ?? 0) - (ys[i - 1] ?? 0);
                const d = Math.hypot(dx, dy) || 1e-4;
                const sl = segLen[i - 1] ?? 1;
                const ratio = sl / d;
                xs[i] = (xs[i - 1] ?? 0) + dx * ratio;
                ys[i] = (ys[i - 1] ?? 0) + dy * ratio;
            }
        }

        // 追随末梢保留一丝极细腻的灵动微勾（最后 ~14% 微微向腹侧轻挑）
        const hookStart = Math.round(n * 0.85);
        const hdx = (xs[hookStart] ?? rx) - (xs[hookStart - 1] ?? rx);
        const hdy = (ys[hookStart] ?? ry) - (ys[hookStart - 1] ?? ry);
        let hTheta = Math.atan2(hdy, hdx);
        let hx = xs[hookStart] ?? rx;
        let hy = ys[hookStart] ?? ry;
        const hookGain = t.curlSign * (0.20 + 0.09 * Math.sin(wiggleClock * 1.15)) * weight;
        for (let i = hookStart + 1; i <= n; i += 1) {
            const p = (i - hookStart) / Math.max(1, n - hookStart);
            hTheta += hookGain * p * p;
            const sl = segLen[i - 1] ?? 1;
            hx += Math.cos(hTheta) * sl;
            hy += Math.sin(hTheta) * sl;
            xs[i] = lerp(xs[i] ?? hx, hx, 0.32 * weight);
            ys[i] = lerp(ys[i] ?? hy, hy, 0.32 * weight);
        }
    }

    /**
     * 高级版核心运动学：
     * 定弧长 FK 卷曲/伸展呼吸波 + 邻近触手尖端阻尼 FABRIK 鼠标追踪 + 防自交轮廓计算。
     */
    function shapeClassic(t: Tentacle, scene: Scene, madnessEnv: number, critEnv: number): void {
        const n = classicSegs;
        const min = Math.min(viewWidth, viewHeight);
        const dt = clamp(scene.delta, 0, 0.05);
        const fx = fxSettings();
        const isFar = t.depth < BACK_DEPTH_CUTOFF;
        const speedMul = clamp(fx.swaySpeed, 0.4, 1.6) * (1 + madnessEnv * 1.1);
        const clock = scene.time * t.speed * speedMul + t.phase;

        // 更新点击/事件惊缩弹簧与鼠标追踪平滑权重
        if (dt > 0) {
            t.recoilVel += (-t.recoil * 8.4 - t.recoilVel * 3.6) * dt;
            t.recoil = clamp(t.recoil + t.recoilVel * dt, -0.55, 1.45);

            const rate = t.seekRaw > t.seekWeight ? 4.4 : 2.3;
            const alpha = 1 - Math.exp(-dt * rate);
            t.seekWeight = lerp(t.seekWeight, t.seekRaw, alpha);
            if (t.seekWeight < 0.002 && t.seekRaw === 0) t.seekWeight = 0;
        } else if (!t.seekReady && t.seekRaw > 0) {
            t.seekWeight = t.seekRaw;
        }

        const { rx, ry, theta0, baseLen, parX, parY } = computeRootAndLength(t, scene);

        // 全局平均卷展因子：用于驱动整臂在“紧卷收拢 ↔ 舒展探出”时的自然伸缩
        const meanWave = Math.sin(scene.time * t.coilSpeed * speedMul + t.coilPhase)
            + 0.22 * Math.sin(scene.time * t.coilSpeed * 1.73 * speedMul + t.coilPhase * 1.85);
        const meanCurlT = smoothstep(-0.92, 0.92, meanWave);
        // 鼠标靠近时主动舒展伸长，点击惊缩时回缩卷紧
        const effectiveMeanCurl = clamp(
            meanCurlT * (1 - t.seekWeight * 0.85) + Math.max(0, t.recoil) * 0.65 - critEnv * 0.35,
            0,
            1.35,
        );
        // 仅当指针接近或超出自然臂长 78% 时才额外伸长，近距悬停时收敛多余松弛、姿态更灵巧
        const distToPtr = scene.pointer.inside
            ? Math.hypot(scene.pointer.clientX - rx, scene.pointer.clientY - ry)
            : baseLen * 0.7;
        const reachBoost = smoothstep(baseLen * 0.76, baseLen * 1.12, distToPtr) * 0.11;
        const closeTuck = smoothstep(baseLen * 0.72, baseLen * 0.42, distToPtr) * 0.08;
        const stretchFactor = lerp(1.12, 0.91, clamp(effectiveMeanCurl, 0, 1))
            * (1 + t.seekWeight * (reachBoost - closeTuck));
        const totalLen = baseLen * stretchFactor;

        const waveGain = t.amplitude * (1 + madnessEnv * 0.55 + Math.max(0, t.recoil) * 0.25) * lerp(1.18, 0.86, clamp(effectiveMeanCurl, 0, 1));
        const baseStep = totalLen / n;
        const eyeX = viewWidth * 0.5;
        const eyeY = viewHeight * 0.455;
        const eyeSafeR = min * 0.24;

        let x = rx;
        let y = ry;
        let theta = theta0;

        t.fx[0] = x;
        t.fy[0] = y;
        t.xs[0] = x;
        t.ys[0] = y;
        t.hw[0] = classicHalfWidth(t, 0, min, scene.time);

        for (let i = 1; i <= n; i += 1) {
            const u = i / n;
            const uMid = (i - 0.5) / n;
            const du = 1 / n;
            // 梢部段长渐密（均值严格等于 1.0），确保紧卷螺涡圆润无折角
            const ds = baseStep * (1.26 - 0.52 * uMid);
            t.segLen[i - 1] = ds;

            // 1. 反向 S 拱弧（舒展态时略微柔和）
            const sArch = -t.curlSign * t.archAmount * lerp(0.72, 1.05, meanCurlT)
                * Math.sin(uMid * Math.PI * 1.45) * (1 - smoothstep(0.46, 0.72, uMid));
            // 2. 双频肌液静力行波蠕动（伸展态梢部摆动更舒展灵动）
            const wavePrimary = Math.sin(clock - uMid * 4.25) * (0.42 + 1.32 * Math.pow(uMid, 1.15)) * waveGain;
            const waveSecondary = Math.sin(clock * 1.78 - uMid * 7.8 + 1.1) * Math.pow(uMid, 1.5) * 0.42 * waveGain;

            // 3. 沿脊线传播的尖端卷曲 / 伸展呼吸波（从最尖端率先卷入、自中段依次舒展）
            const localWave = Math.sin(scene.time * t.coilSpeed * speedMul + t.coilPhase - (1 - uMid) * 0.95)
                + 0.22 * Math.sin(scene.time * t.coilSpeed * 1.73 * speedMul + t.coilPhase * 1.85);
            const localCurlT = smoothstep(-0.92, 0.92, localWave);
            const baseCoilMul = lerp(t.coilMin, t.coilMax, localCurlT);
            // 追随鼠标时主动展开螺卷去够指针；点击惊缩 / SAN 疯狂时瞬间收紧卷曲
            const coilMul = clamp(
                baseCoilMul * (1 - t.seekWeight * 0.88)
                    + Math.max(0, t.recoil) * 0.92
                    + madnessEnv * 0.42
                    - critEnv * 0.30,
                -0.12,
                1.75,
            );
            const tipFactor = smoothstep(0.42, 1.0, uMid);
            const spiralCoil = t.curlSign * t.coilAmount * coilMul * Math.pow(tipFactor, 1.85);

            // 4. 前/中景触手柔和避让中央古神之眼
            let eyeRepel = 0;
            if (!isFar && uMid > 0.24) {
                const ex = x - eyeX;
                const ey = y - eyeY;
                const eDist = Math.hypot(ex, ey);
                if (eDist < eyeSafeR && eDist > 1) {
                    const fxVec = Math.cos(theta);
                    const fyVec = Math.sin(theta);
                    const cross = fxVec * (ey / eDist) - fyVec * (ex / eDist);
                    const steer = cross >= 0 ? 1 : -1;
                    eyeRepel = steer * 4.5 * smoothstep(eyeSafeR, eyeSafeR * 0.42, eDist);
                }
            }

            const dTheta = (sArch + wavePrimary + waveSecondary + spiralCoil + eyeRepel) * du;
            theta += dTheta;
            x += Math.cos(theta) * ds;
            y += Math.sin(theta) * ds;

            const px = x + parX * Math.pow(u, 1.35) * 0.42 * (1 - t.seekWeight * 0.7);
            const py = y + parY * Math.pow(u, 1.35) * 0.42 * (1 - t.seekWeight * 0.7);
            t.fx[i] = px;
            t.fy[i] = py;
            t.xs[i] = px;
            t.ys[i] = py;
            t.hw[i] = classicHalfWidth(t, u, min, scene.time);
        }

        // 更新尖端追踪二阶临界阻尼弹簧并求解软约束 FABRIK
        const fkTipX = t.fx[n] ?? rx;
        const fkTipY = t.fy[n] ?? ry;
        if (!t.seekReady) {
            t.seekX = fkTipX;
            t.seekY = fkTipY;
            t.seekVx = 0;
            t.seekVy = 0;
            t.seekReady = true;
        }
        const orbitAng = t.hoverAngle + scene.time * (0.72 + t.speed * 0.5) * t.curlSign;
        const hoverX = scene.pointer.clientX + Math.cos(orbitAng) * t.hoverRadius;
        const hoverY = scene.pointer.clientY + Math.sin(orbitAng) * t.hoverRadius;
        const desiredX = scene.pointer.inside && t.seekRaw > 0.01 ? hoverX : fkTipX;
        const desiredY = scene.pointer.inside && t.seekRaw > 0.01 ? hoverY : fkTipY;

        if (dt > 0) {
            const stiff = 16 + t.depth * 8;
            const damp = 6.8 + t.depth * 1.8;
            t.seekVx += ((desiredX - t.seekX) * stiff - t.seekVx * damp) * dt;
            t.seekVy += ((desiredY - t.seekY) * stiff - t.seekVy * damp) * dt;
            t.seekX += t.seekVx * dt;
            t.seekY += t.seekVy * dt;
        } else if (t.seekWeight > 0.01) {
            t.seekX = lerp(fkTipX, desiredX, 0.85);
            t.seekY = lerp(fkTipY, desiredY, 0.85);
        }

        if (!isFar && t.seekWeight > 0.008) {
            const w = clamp(t.seekWeight * 0.92, 0, 0.92);
            const goalX = lerp(fkTipX, t.seekX, w);
            const goalY = lerp(fkTipY, t.seekY, w);
            applySoftFabrik(t, rx, ry, goalX, goalY, totalLen, w, scene);
        }

        // 基于最终骨骼重算精确弧长、切/法线、真实曲率与内缘防自交钳制
        t.arc[0] = 0;
        for (let i = 1; i <= n; i += 1) {
            const dx = (t.xs[i] ?? 0) - (t.xs[i - 1] ?? 0);
            const dy = (t.ys[i] ?? 0) - (t.ys[i - 1] ?? 0);
            t.arc[i] = (t.arc[i - 1] ?? 0) + Math.hypot(dx, dy);
        }

        let lightSum = 0;
        let dorsalLitSum = 0;
        const dSign = -t.curlSign;
        for (let i = 0; i <= n; i += 1) {
            const prev = Math.max(0, i - 1);
            const next = Math.min(n, i + 1);
            const dx = (t.xs[next] ?? 0) - (t.xs[prev] ?? 0);
            const dy = (t.ys[next] ?? 0) - (t.ys[prev] ?? 0);
            const len = Math.hypot(dx, dy) || 1;
            const c = dx / len;
            const s = dy / len;
            const nx = -s;
            const ny = c;
            t.tx[i] = c;
            t.ty[i] = s;
            t.nx[i] = nx;
            t.ny[i] = ny;
            const dot = nx * LIGHT_X + ny * LIGHT_Y;
            lightSum += dot;
            dorsalLitSum += clamp(dot * dSign * 0.5 + 0.5, 0, 1);
        }

        let minX = Number.POSITIVE_INFINITY;
        let minY = Number.POSITIVE_INFINITY;
        let maxX = Number.NEGATIVE_INFINITY;
        let maxY = Number.NEGATIVE_INFINITY;
        for (let i = 0; i <= n; i += 1) {
            const prev = Math.max(0, i - 1);
            const next = Math.min(n, i + 1);
            const c0 = t.tx[prev] ?? 1;
            const s0 = t.ty[prev] ?? 0;
            const c1 = t.tx[next] ?? 1;
            const s1 = t.ty[next] ?? 0;
            const dAng = Math.atan2(c0 * s1 - s0 * c1, c0 * c1 + s0 * s1);
            const spanArc = Math.max(1e-2, (t.arc[next] ?? 0) - (t.arc[prev] ?? 0));
            const k = dAng / spanArc;
            t.kappa[i] = k;

            const hw = t.hw[i] ?? 0;
            const maxSafe = 0.78 / (Math.abs(k) + 1e-4);
            const hwPos = k > 0 ? Math.min(hw, maxSafe) : hw;
            const hwNeg = k < 0 ? Math.min(hw, maxSafe) : hw;
            t.hwPos[i] = hwPos;
            t.hwNeg[i] = hwNeg;
            const lx = (t.xs[i] ?? 0) + (t.nx[i] ?? 0) * hwPos;
            const ly = (t.ys[i] ?? 0) + (t.ny[i] ?? 0) * hwPos;
            const rxp = (t.xs[i] ?? 0) - (t.nx[i] ?? 0) * hwNeg;
            const ryp = (t.ys[i] ?? 0) - (t.ny[i] ?? 0) * hwNeg;
            t.lx[i] = lx;
            t.ly[i] = ly;
            t.rx[i] = rxp;
            t.ry[i] = ryp;
            if (lx < minX) minX = lx;
            if (rxp < minX) minX = rxp;
            if (lx > maxX) maxX = lx;
            if (rxp > maxX) maxX = rxp;
            if (ly < minY) minY = ly;
            if (ryp < minY) minY = ryp;
            if (ly > maxY) maxY = ly;
            if (ryp > maxY) maxY = ryp;
        }
        t.minX = Math.max(0, Math.floor(minX - 6));
        t.minY = Math.max(0, Math.floor(minY - 6));
        t.maxX = Math.min(viewWidth, Math.ceil(maxX + 6));
        t.maxY = Math.min(viewHeight, Math.ceil(maxY + 6));
        t.lightSign = lightSum >= 0 ? 1 : -1;
        t.ventral = t.curlSign;
        t.avgLit = dorsalLitSum / (n + 1);
    }

    /** 精简水墨模式运动学（100% 保持原逻辑不变）。 */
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

    /** 二次中点样条平滑轮廓（含柔和圆润鞭梢帽）。 */
    function traceSmoothOutline(ctx: CanvasRenderingContext2D, t: Tentacle, expand = 0, shiftX = 0, shiftY = 0): void {
        const n = classicSegs;
        ctx.beginPath();
        ctx.moveTo((t.lx[0] ?? 0) + (t.nx[0] ?? 0) * expand + shiftX, (t.ly[0] ?? 0) + (t.ny[0] ?? 0) * expand + shiftY);
        for (let i = 1; i < n; i += 1) {
            const ax = (t.lx[i] ?? 0) + (t.nx[i] ?? 0) * expand + shiftX;
            const ay = (t.ly[i] ?? 0) + (t.ny[i] ?? 0) * expand + shiftY;
            const bx = (t.lx[i + 1] ?? 0) + (t.nx[i + 1] ?? 0) * expand + shiftX;
            const by = (t.ly[i + 1] ?? 0) + (t.ny[i + 1] ?? 0) * expand + shiftY;
            ctx.quadraticCurveTo(ax, ay, (ax + bx) * 0.5, (ay + by) * 0.5);
        }
        const lnx = (t.lx[n] ?? 0) + (t.nx[n] ?? 0) * expand + shiftX;
        const lny = (t.ly[n] ?? 0) + (t.ny[n] ?? 0) * expand + shiftY;
        const rnx = (t.rx[n] ?? 0) - (t.nx[n] ?? 0) * expand + shiftX;
        const rny = (t.ry[n] ?? 0) - (t.ny[n] ?? 0) * expand + shiftY;
        const tipExt = Math.max(1.2, (t.hw[n] ?? 1) + expand) * 1.5;
        ctx.lineTo(lnx, lny);
        ctx.quadraticCurveTo(
            (t.xs[n] ?? 0) + (t.tx[n] ?? 0) * tipExt + shiftX,
            (t.ys[n] ?? 0) + (t.ty[n] ?? 0) * tipExt + shiftY,
            rnx,
            rny,
        );
        for (let i = n - 1; i >= 1; i -= 1) {
            const ax = (t.rx[i] ?? 0) - (t.nx[i] ?? 0) * expand + shiftX;
            const ay = (t.ry[i] ?? 0) - (t.ny[i] ?? 0) * expand + shiftY;
            const bx = (t.rx[i - 1] ?? 0) - (t.nx[i - 1] ?? 0) * expand + shiftX;
            const by = (t.ry[i - 1] ?? 0) - (t.ny[i - 1] ?? 0) * expand + shiftY;
            ctx.quadraticCurveTo(ax, ay, (ax + bx) * 0.5, (ay + by) * 0.5);
        }
        ctx.lineTo((t.rx[0] ?? 0) - (t.nx[0] ?? 0) * expand + shiftX, (t.ry[0] ?? 0) - (t.ny[0] ?? 0) * expand + shiftY);
        ctx.closePath();
    }

    /**
     * 沿整根触手绘制绝对连续的二次中点样条闭合带（r0 → r1，-1 为背缘，+1 为腹缘）。
     * 全程单路径无任何分段切割，从根部到 360° 螺旋尖端数学上完全连续、零接缝。
     */
    function traceSmoothRibbon(
        ctx: CanvasRenderingContext2D,
        t: Tentacle,
        r0: number,
        r1: number,
    ): void {
        const n = classicSegs;
        const s0 = r0 * t.ventral;
        const s1 = r1 * t.ventral;
        const xs = t.xs;
        const ys = t.ys;
        const nx = t.nx;
        const ny = t.ny;
        const w0 = s0 >= 0 ? t.hwPos : t.hwNeg;
        const w1 = s1 >= 0 ? t.hwPos : t.hwNeg;

        ctx.beginPath();
        const o00 = s0 * (w0[0] ?? 0);
        ctx.moveTo((xs[0] ?? 0) + (nx[0] ?? 0) * o00, (ys[0] ?? 0) + (ny[0] ?? 0) * o00);
        let ax = (xs[1] ?? 0) + (nx[1] ?? 0) * s0 * (w0[1] ?? 0);
        let ay = (ys[1] ?? 0) + (ny[1] ?? 0) * s0 * (w0[1] ?? 0);
        for (let i = 1; i < n; i += 1) {
            const bx = (xs[i + 1] ?? 0) + (nx[i + 1] ?? 0) * s0 * (w0[i + 1] ?? 0);
            const by = (ys[i + 1] ?? 0) + (ny[i + 1] ?? 0) * s0 * (w0[i + 1] ?? 0);
            ctx.quadraticCurveTo(ax, ay, (ax + bx) * 0.5, (ay + by) * 0.5);
            ax = bx;
            ay = by;
        }
        ctx.lineTo(ax, ay);
        let rxp = (xs[n] ?? 0) + (nx[n] ?? 0) * s1 * (w1[n] ?? 0);
        let ryp = (ys[n] ?? 0) + (ny[n] ?? 0) * s1 * (w1[n] ?? 0);
        ctx.lineTo(rxp, ryp);
        rxp = (xs[n - 1] ?? 0) + (nx[n - 1] ?? 0) * s1 * (w1[n - 1] ?? 0);
        ryp = (ys[n - 1] ?? 0) + (ny[n - 1] ?? 0) * s1 * (w1[n - 1] ?? 0);
        for (let i = n - 1; i >= 1; i -= 1) {
            const bx = (xs[i - 1] ?? 0) + (nx[i - 1] ?? 0) * s1 * (w1[i - 1] ?? 0);
            const by = (ys[i - 1] ?? 0) + (ny[i - 1] ?? 0) * s1 * (w1[i - 1] ?? 0);
            ctx.quadraticCurveTo(rxp, ryp, (rxp + bx) * 0.5, (ryp + by) * 0.5);
            rxp = bx;
            ryp = by;
        }
        ctx.lineTo(rxp, ryp);
        ctx.closePath();
    }

    /** 沿脊线平滑描边辅助（单次二次中点样条 stroke）。 */
    function traceOffsetSpline(
        ctx: CanvasRenderingContext2D,
        t: Tentacle,
        sideSign: number,
        factor: number,
        startIdx: number,
        endIdx: number,
    ): void {
        const s0 = clamp(startIdx, 0, classicSegs);
        const s1 = clamp(endIdx, s0, classicSegs);
        const pt = (i: number): [number, number] => {
            const hwS = sideSign > 0 ? (t.hwPos[i] ?? 0) : (t.hwNeg[i] ?? 0);
            const off = sideSign * hwS * factor;
            return [(t.xs[i] ?? 0) + (t.nx[i] ?? 0) * off, (t.ys[i] ?? 0) + (t.ny[i] ?? 0) * off];
        };
        ctx.beginPath();
        const [x0, y0] = pt(s0);
        ctx.moveTo(x0, y0);
        for (let i = s0 + 1; i < s1; i += 1) {
            const [ax, ay] = pt(i);
            const [bx, by] = pt(i + 1);
            ctx.quadraticCurveTo(ax, ay, (ax + bx) * 0.5, (ay + by) * 0.5);
        }
        const [xe, ye] = pt(s1);
        ctx.lineTo(xe, ye);
    }

    /**
     * 100% 纵向无缝连续柱面光照填充（已裁切于平滑样条轮廓内）：
     * 通过嵌套多层低透明度完整样条带叠加出顺滑高斯柱面明暗（单步色差 ≤ 3/255），
     * 零分段四边形、零逐段梯度跳变、零 `createLinearGradient` 分配。
     */
    function fillContinuousCylindricalShading(
        ctx: CanvasRenderingContext2D,
        t: Tentacle,
        cShadow: Rgb,
        cMid: Rgb,
        cLit: Rgb,
        cVentral: Rgb,
        cVentralHi: Rgb,
        presence: number,
        balanced: boolean,
        critEnv: number,
    ): void {
        const lite = balanced || t.depth < 0.76;
        const midBands = lite ? DORSAL_MID_BANDS_BAL : DORSAL_MID_BANDS_HIGH;
        const litBands = lite ? DORSAL_LIT_BANDS_BAL : DORSAL_LIT_BANDS_HIGH;
        const ventralBands = lite ? VENTRAL_BANDS_BAL : VENTRAL_BANDS_HIGH;
        const litMod = 0.78 + 0.34 * t.avgLit;

        // 1. 背部中调柱面圆隆（柔和宽高斯叠加）
        ctx.fillStyle = rgba(cMid, 1);
        ctx.globalAlpha = clamp((lite ? 0.25 : 0.19) * presence, 0, 0.45);
        for (const [r0, r1] of midBands) {
            traceSmoothRibbon(ctx, t, r0, r1);
            ctx.fill();
        }

        // 2. 背脊柔和主高光柱面带
        ctx.fillStyle = rgba(cLit, 1);
        ctx.globalAlpha = clamp((lite ? 0.16 : 0.125) * litMod * presence, 0, 0.35);
        for (const [r0, r1] of litBands) {
            traceSmoothRibbon(ctx, t, r0, r1);
            ctx.fill();
        }

        // 3. 丝滑连续湿膜高光细脊（无任何虚线断点）
        ctx.fillStyle = rgba(WET_SPEC, 1);
        ctx.globalAlpha = clamp(0.055 * litMod * presence * (0.55 + 0.45 * t.depth), 0, 0.12);
        traceSmoothRibbon(ctx, t, -0.49, -0.29);
        ctx.fill();
        ctx.globalAlpha = clamp(0.08 * litMod * presence * t.depth, 0, 0.14);
        traceSmoothRibbon(ctx, t, -0.44, -0.34);
        ctx.fill();
        if (!lite) {
            ctx.globalAlpha = clamp(0.085 * litMod * presence * t.depth, 0, 0.15);
            traceSmoothRibbon(ctx, t, -0.41, -0.37);
            ctx.fill();
        }

        // 4. 背缘深渊暗影柔化收边（营造圆柱体转向背光面的厚重感）
        ctx.fillStyle = rgba(cShadow, 1);
        const edgeStops = lite ? [-0.74, -0.88] : [-0.67, -0.79, -0.90];
        ctx.globalAlpha = clamp((lite ? 0.34 : 0.27) * presence, 0, 0.55);
        for (const r1 of edgeStops) {
            traceSmoothRibbon(ctx, t, -1.08, r1);
            ctx.fill();
        }

        // 5. 背腹交界柔和明暗交界线（肌沟核心暗带）
        ctx.globalAlpha = clamp((lite ? 0.22 : 0.16) * presence, 0, 0.4);
        traceSmoothRibbon(ctx, t, 0.20, 0.56);
        ctx.fill();
        if (!lite) {
            traceSmoothRibbon(ctx, t, 0.30, 0.48);
            ctx.fill();
        }

        // 6. 腹面浅色羊皮纸肉膜连续过渡带（与外排吸盘肉柄色阶自然融合）
        const vAlpha = clamp((lite ? 0.30 : 0.225) * presence, 0, 0.48);
        const vStyle = rgba(cVentral, 1);
        const vhStyle = rgba(cVentralHi, 1);
        for (const [r0, bright] of ventralBands) {
            ctx.fillStyle = bright ? vhStyle : vStyle;
            ctx.globalAlpha = bright ? vAlpha * 1.05 : vAlpha;
            traceSmoothRibbon(ctx, t, r0, 1.08);
            ctx.fill();
        }

        // 7. 中央古神之眼 / 黄金星盘全局连续径向暖光漫反射（共享缓存渐变 + 局部包围盒填充）
        const bw = t.maxX - t.minX;
        const bh = t.maxY - t.minY;
        if (bw > 0 && bh > 0) {
            if (cachedEyeGlow === null || cachedEyeGlowW !== viewWidth || cachedEyeGlowH !== viewHeight) {
                const eyeX = viewWidth * 0.5;
                const eyeY = viewHeight * 0.455;
                const eyeR = Math.max(viewWidth, viewHeight) * 0.52;
                const grad = ctx.createRadialGradient(eyeX, eyeY, eyeR * 0.04, eyeX, eyeY, eyeR);
                grad.addColorStop(0, rgba(BRASS, 1));
                grad.addColorStop(0.55, rgba(BRASS, 0.38));
                grad.addColorStop(1, "rgba(0, 0, 0, 0)");
                cachedEyeGlow = grad;
                cachedEyeGlowW = viewWidth;
                cachedEyeGlowH = viewHeight;
            }
            const warmA = clamp((0.18 + critEnv * 0.18 + t.seekWeight * 0.06) * presence, 0, 0.42);
            ctx.save();
            ctx.globalCompositeOperation = "lighter";
            ctx.globalAlpha = warmA;
            ctx.fillStyle = cachedEyeGlow;
            ctx.fillRect(t.minX, t.minY, bw, bh);
            ctx.restore();
        }

        ctx.globalAlpha = 1;
    }

    /** 按精确弧长采样脊线上的插值姿态。 */
    function sampleSpineAtArc(
        t: Tentacle,
        targetArc: number,
        out: { x: number; y: number; tx: number; ty: number; nx: number; ny: number; hw: number; hwVentral: number; u: number },
    ): boolean {
        const n = classicSegs;
        const maxArc = t.arc[n] ?? 0;
        if (targetArc <= 0 || targetArc >= maxArc) return false;
        let lo = 0;
        let hi = n;
        while (lo + 1 < hi) {
            const mid = (lo + hi) >> 1;
            if ((t.arc[mid] ?? 0) <= targetArc) lo = mid;
            else hi = mid;
        }
        const a0 = t.arc[lo] ?? 0;
        const a1 = t.arc[hi] ?? a0 + 1;
        const k = clamp((targetArc - a0) / Math.max(1e-4, a1 - a0), 0, 1);
        out.x = lerp(t.xs[lo] ?? 0, t.xs[hi] ?? 0, k);
        out.y = lerp(t.ys[lo] ?? 0, t.ys[hi] ?? 0, k);
        const tx = lerp(t.tx[lo] ?? 0, t.tx[hi] ?? 0, k);
        const ty = lerp(t.ty[lo] ?? 0, t.ty[hi] ?? 0, k);
        const tLen = Math.hypot(tx, ty) || 1;
        out.tx = tx / tLen;
        out.ty = ty / tLen;
        out.nx = -out.ty;
        out.ny = out.tx;
        out.hw = lerp(t.hw[lo] ?? 0, t.hw[hi] ?? 0, k);
        const v0 = t.ventral > 0 ? (t.hwPos[lo] ?? 0) : (t.hwNeg[lo] ?? 0);
        const v1 = t.ventral > 0 ? (t.hwPos[hi] ?? 0) : (t.hwNeg[hi] ?? 0);
        out.hwVentral = lerp(v0, v1, k);
        out.u = (lo + k) / n;
        return true;
    }

    const spineSample = { x: 0, y: 0, tx: 0, ty: 0, nx: 0, ny: 0, hw: 0, hwVentral: 0, u: 0 };

    /** 外排突出 3D 吸盘（带肉柄深嵌腹缘内侧，形成无缝波浪剪影）。 */
    function drawMarginalSuckers(
        ctx: CanvasRenderingContext2D,
        t: Tentacle,
        pal: ClassicPalette,
        presence: number,
        balanced: boolean,
    ): void {
        if (t.depth < 0.48) return;
        const maxArc = t.arc[classicSegs] ?? 0;
        if (maxArc < 40) return;
        const sprite = getSideSuckerSprite(pal);
        const v = t.ventral;
        const spacingScale = balanced ? 1.28 : 1.08;
        const depthDim = 0.36 + 0.56 * Math.pow(t.depth, 1.3);
        let sArc = maxArc * 0.03;
        let safety = 0;

        ctx.save();
        while (sArc < maxArc * 0.90 && safety < 38) {
            safety += 1;
            if (!sampleSpineAtArc(t, sArc, spineSample)) break;
            const hw = spineSample.hw;
            if (hw < 2.2) break;
            const fade = smoothstep(0.01, 0.09, spineSample.u) * smoothstep(0.91, 0.72, spineSample.u);
            const alpha = clamp(presence * depthDim * fade * 0.84, 0, 0.86);
            if (alpha > 0.03) {
                const cupW = clamp(hw * 0.92, 4.0, 38);
                const cupH = cupW * 0.88;
                const anchorDist = spineSample.hwVentral * 0.56;
                const ax = spineSample.x + spineSample.nx * v * anchorDist;
                const ay = spineSample.y + spineSample.ny * v * anchorDist;
                const angle = Math.atan2(spineSample.ty, spineSample.tx);

                ctx.save();
                ctx.translate(ax, ay);
                ctx.rotate(angle);
                if (v < 0) ctx.scale(1, -1);
                ctx.globalAlpha = alpha;
                ctx.drawImage(sprite, -cupW * 0.5, -cupH * 0.06, cupW, cupH);
                ctx.restore();
            }
            sArc += Math.max(4.8, hw * spacingScale);
        }
        ctx.restore();
    }

    /** 内排错位腹面 3D 吸盘（与外排错开半步，构成经典交错双排章鱼吸盘）。 */
    function drawInnerSuckers(
        ctx: CanvasRenderingContext2D,
        t: Tentacle,
        pal: ClassicPalette,
        presence: number,
        balanced: boolean,
    ): void {
        if (t.depth < 0.52) return;
        const maxArc = t.arc[classicSegs] ?? 0;
        if (maxArc < 48) return;
        const sprite = getInnerSuckerSprite(pal);
        const v = t.ventral;
        const spacingScale = balanced ? 1.28 : 1.08;
        const depthDim = 0.34 + 0.56 * Math.pow(t.depth, 1.3);
        let sArc = maxArc * 0.03 + Math.max(4, (t.hw[2] ?? 12) * spacingScale * 0.5);
        let safety = 0;

        ctx.save();
        while (sArc < maxArc * 0.86 && safety < 36) {
            safety += 1;
            if (!sampleSpineAtArc(t, sArc, spineSample)) break;
            const hw = spineSample.hw;
            if (hw < 2.9) break;
            const fade = smoothstep(0.03, 0.12, spineSample.u) * smoothstep(0.87, 0.66, spineSample.u);
            const alpha = clamp(presence * depthDim * fade * 0.78, 0, 0.82);
            if (alpha > 0.03) {
                const cupW = clamp(hw * 0.86, 4.4, 36);
                const cupH = cupW * 0.70;
                const anchorDist = spineSample.hwVentral * 0.52;
                const ax = spineSample.x + spineSample.nx * v * anchorDist;
                const ay = spineSample.y + spineSample.ny * v * anchorDist;
                const angle = Math.atan2(spineSample.ty, spineSample.tx);

                ctx.save();
                ctx.translate(ax, ay);
                ctx.rotate(angle);
                if (v < 0) ctx.scale(1, -1);
                ctx.globalAlpha = alpha;
                ctx.drawImage(sprite, -cupW * 0.5, -cupH * 0.5, cupW, cupH);
                ctx.restore();
            }
            sArc += Math.max(4.8, hw * spacingScale);
        }
        ctx.restore();
    }

    /** 绘制单根高级版精雕触手。 */
    function drawClassicTentacle(ctx: CanvasRenderingContext2D, t: Tentacle, scene: Scene, critEnv: number): void {
        const pal = CLASSIC_PALETTES[t.tone % CLASSIC_PALETTES.length] ?? CLASSIC_PALETTES[0]!;
        const n = classicSegs;
        const balanced = scene.mode === "balanced";
        const isFar = t.depth < BACK_DEPTH_CUTOFF;
        const fogMix = clamp((1 - t.depth) * (isFar ? 0.80 : 0.44), 0.02, 0.78);
        const presence = scene.intensity * (isFar ? (0.42 + t.depth * 0.52) : (0.68 + t.depth * 0.32));
        if (presence <= 0.01) return;

        const v = t.ventral;
        const d = -v;
        const cShadow = mixRgb(pal.shadow, FOG_COLOR, fogMix * 0.35);
        const cDeep = mixRgb(pal.dorsalDeep, FOG_COLOR, fogMix);
        const cMid = mixRgb(pal.dorsalMid, FOG_COLOR, fogMix);
        const cLit = mixRgb(pal.dorsalLit, FOG_COLOR, fogMix * 0.82);
        const cVentral = mixRgb(pal.ventral, FOG_COLOR, fogMix * 0.84);
        const cVentralHi = mixRgb(pal.ventralBright, FOG_COLOR, fogMix * 0.74);
        const cRim = mixRgb(pal.rimAccent, FOG_COLOR, fogMix * 0.5);

        // 1. 深海柔和环境遮蔽投影（零 shadowBlur）
        if (!isFar) {
            ctx.save();
            traceSmoothOutline(ctx, t, 3 + t.depth * 4.5, 4 * t.depth, 7 * t.depth);
            ctx.fillStyle = rgba(cShadow, presence * (0.28 + 0.16 * t.depth));
            ctx.fill();
            ctx.restore();
        }

        // 2. 外排突出 3D 吸盘
        drawMarginalSuckers(ctx, t, pal, presence, balanced);

        // 3. 主臂体（平滑二次样条裁切）
        ctx.save();
        traceSmoothOutline(ctx, t, 0, 0, 0);
        if (isFar) {
            ctx.fillStyle = rgba(cDeep, clamp(presence * 0.84, 0, 0.9));
            ctx.fill();
            ctx.clip();
            traceSmoothRibbon(ctx, t, -0.78, 0.15);
            ctx.fillStyle = rgba(cMid, presence * 0.24);
            ctx.fill();
            ctx.restore();
            return;
        }

        ctx.fillStyle = rgba(cDeep, clamp(presence * 0.98, 0, 1));
        ctx.fill();
        ctx.clip();

        // 3a. 100% 纵向无缝连续柱面光照（零分节阶梯）
        fillContinuousCylindricalShading(ctx, t, cShadow, cMid, cLit, cVentral, cVentralHi, presence, balanced, critEnv);

        // 3b. 细微铜版蚀刻交叉排线肌理（仅前景近臂，按包围盒铺满已裁切臂体）
        if (t.depth > 0.72 && t.maxX > t.minX && t.maxY > t.minY) {
            const hatch = ensureClassicHatch(ctx);
            if (hatch !== null) {
                ctx.globalAlpha = clamp(presence * 0.18, 0, 0.24);
                ctx.fillStyle = hatch;
                ctx.fillRect(t.minX, t.minY, t.maxX - t.minX, t.maxY - t.minY);
                ctx.globalAlpha = 1;
            }
        }

        // 3c. 锁皮头足类色素斑块（chromatophores，沿脊线自然分布）
        const darkBlob = buildBlobSprite("ab-dark", 10, 5, 14);
        const accentBlob = buildBlobSprite(`m-${pal.key}`, pal.mottleRgb.r, pal.mottleRgb.g, pal.mottleRgb.b);
        const specBlob = buildBlobSprite("ab-wet", WET_SPEC.r, WET_SPEC.g, WET_SPEC.b);
        const mottleCount = balanced ? 7 : 12;
        for (let m = 0; m < mottleCount; m += 1) {
            const u = 0.05 + (m / mottleCount) * 0.76;
            const idx = clamp(Math.round(u * n), 1, n - 1);
            const hw = t.hw[idx] ?? 0;
            if (hw < 4.5) continue;
            const lat = d * (0.14 + 0.46 * Math.abs(Math.sin(m * 3.17 + t.phase * 1.9)));
            const mx = (t.xs[idx] ?? 0) + (t.nx[idx] ?? 0) * hw * lat;
            const my = (t.ys[idx] ?? 0) + (t.ny[idx] ?? 0) * hw * lat;
            const r = hw * (0.42 + 0.34 * Math.abs(Math.cos(m * 2.13 + t.phase)));
            ctx.globalAlpha = clamp(presence * (m % 3 === 0 ? 0.20 : 0.26), 0, 0.34);
            ctx.drawImage(m % 3 === 0 ? accentBlob : darkBlob, mx - r, my - r * 0.76, r * 2, r * 1.52);
        }

        // 3d. 流动水下柔和湿光晕斑（沿背脊高光带缓慢滑动，替代生硬虚线）
        if (!balanced && t.depth > 0.62) {
            ctx.save();
            ctx.globalCompositeOperation = "lighter";
            const maxArc = t.arc[n] ?? 0;
            for (let g = 0; g < 5; g += 1) {
                const phaseU = ((g * 0.21 + scene.time * 0.022 + t.phase * 0.1) % 0.76) + 0.06;
                if (!sampleSpineAtArc(t, maxArc * phaseU, spineSample)) continue;
                const hw = spineSample.hw;
                if (hw < 4.0) continue;
                const gx = spineSample.x + spineSample.nx * d * hw * 0.39;
                const gy = spineSample.y + spineSample.ny * d * hw * 0.39;
                const shimmer = 0.45 + 0.55 * Math.sin(scene.time * 0.9 + g * 2.4 + t.phase);
                const fade = smoothstep(0.06, 0.18, phaseU) * smoothstep(0.82, 0.64, phaseU);
                ctx.save();
                ctx.translate(gx, gy);
                ctx.rotate(Math.atan2(spineSample.ty, spineSample.tx));
                ctx.globalAlpha = clamp(0.11 * shimmer * fade * presence * t.depth, 0, 0.16);
                ctx.drawImage(specBlob, -hw * 1.48, -hw * 0.20, hw * 2.96, hw * 0.40);
                ctx.restore();
            }
            ctx.restore();
        }

        // 3e. 极淡有机表皮微皱（克制透明度，绝不切断柱面光照连续性）
        if (!balanced && t.depth > 0.70) {
            ctx.lineCap = "round";
            for (let f = 0; f < 6; f += 1) {
                const u = 0.10 + f * 0.085 + Math.sin(f * 2.7 + t.phase) * 0.015;
                const idx = clamp(Math.round(u * n), 1, n - 2);
                const hw = t.hw[idx] ?? 0;
                if (hw < 9) continue;
                const nx = t.nx[idx] ?? 0;
                const ny = t.ny[idx] ?? 0;
                const tx = t.tx[idx] ?? 0;
                const ty = t.ty[idx] ?? 0;
                const cx = t.xs[idx] ?? 0;
                const cy = t.ys[idx] ?? 0;
                ctx.beginPath();
                ctx.moveTo(cx + nx * d * hw * 0.72, cy + ny * d * hw * 0.72);
                ctx.quadraticCurveTo(cx + tx * hw * 0.26, cy + ty * hw * 0.26, cx + nx * v * hw * 0.22, cy + ny * v * hw * 0.22);
                ctx.lineWidth = Math.max(0.8, hw * 0.045);
                ctx.strokeStyle = rgba(cShadow, presence * 0.09);
                ctx.stroke();
            }
        }
        ctx.globalAlpha = 1;

        // 3f. 柔和内部轮廓暗描边
        traceSmoothOutline(ctx, t, 0, 0, 0);
        ctx.lineWidth = Math.max(1.8, (t.hw[0] ?? 20) * 0.08);
        ctx.strokeStyle = rgba(cShadow, presence * 0.78);
        ctx.stroke();
        ctx.restore();

        // 4. 背缘连续暖金轮廓光（自视口外根部 i=0 起笔，避免画内出现断头起笔点）
        ctx.save();
        ctx.lineCap = "round";
        const rimAlpha = clamp((0.24 + 0.16 * t.depth + critEnv * 0.24 + t.seekWeight * 0.11) * presence, 0, 0.60);
        traceOffsetSpline(ctx, t, d, 0.94, 0, n);
        ctx.lineWidth = Math.max(0.85, 1.38 * (0.55 + 0.45 * t.depth));
        ctx.strokeStyle = rgba(cRim, rimAlpha);
        ctx.stroke();

        traceOffsetSpline(ctx, t, d, 0.92, Math.round(n * 0.48), n);
        ctx.lineWidth = 0.78;
        ctx.strokeStyle = rgba(pal.suckerLit, clamp(rimAlpha * 0.58, 0, 0.44));
        ctx.stroke();
        ctx.restore();

        // 5. 前景主角臂背脊微疣（柔和融入背缘轮廓光）
        if (!balanced && t.depth > 0.72) {
            ctx.save();
            for (let k = 0; k < 6; k += 1) {
                const u = 0.12 + k * 0.095 + Math.sin(k * 3.1 + t.phase) * 0.014;
                const idx = clamp(Math.round(u * n), 2, n - 4);
                const hw = t.hw[idx] ?? 0;
                if (hw < 8) continue;
                const off = d * (d > 0 ? (t.hwPos[idx] ?? 0) : (t.hwNeg[idx] ?? 0)) * 0.93;
                const bx = (t.xs[idx] ?? 0) + (t.nx[idx] ?? 0) * off;
                const by = (t.ys[idx] ?? 0) + (t.ny[idx] ?? 0) * off;
                const rx = hw * 0.15;
                const ry = hw * 0.085;
                ctx.save();
                ctx.translate(bx, by);
                ctx.rotate(Math.atan2(t.ty[idx] ?? 0, t.tx[idx] ?? 1));
                ctx.beginPath();
                ctx.ellipse(0, 0, rx, ry, 0, 0, TAU);
                ctx.fillStyle = rgba(cMid, presence * 0.86);
                ctx.fill();
                ctx.beginPath();
                ctx.ellipse(-rx * 0.14, d * ry * 0.28, rx * 0.48, ry * 0.34, 0, 0, TAU);
                ctx.fillStyle = rgba(cRim, presence * 0.26);
                ctx.fill();
                ctx.restore();
            }
            ctx.restore();
        }

        // 6. 内排错位腹面 3D 吸盘
        drawInnerSuckers(ctx, t, pal, presence, balanced);

        // 7. 克制的古铜/血赭行波生物荧光侧孔（靠近鼠标追随时微微点亮）
        if (t.depth > 0.56) {
            const waveClock = scene.time * 1.2 - t.phase;
            const nodeCount = balanced ? 5 : 7;
            for (let k = 0; k < nodeCount; k += 1) {
                const u = 0.18 + k * (0.64 / nodeCount);
                const idx = clamp(Math.round(u * n), 1, n - 1);
                const hw = t.hw[idx] ?? 0;
                if (hw < 2.4) continue;
                const pulse = Math.pow(0.5 + 0.5 * Math.sin(waveClock - u * 5.6), 3.0)
                    + critEnv * 0.48
                    + t.seekWeight * 0.14 * u;
                if (pulse < 0.24) continue;
                const lat = d * hw * 0.18;
                const gx = (t.xs[idx] ?? 0) + (t.nx[idx] ?? 0) * lat;
                const gy = (t.ys[idx] ?? 0) + (t.ny[idx] ?? 0) * lat;
                drawGlow(ctx, pal.bioTone, gx, gy, Math.max(5.5, hw * 0.52), clamp(0.20 * pulse * presence, 0, 0.38));
                ctx.fillStyle = rgba(WET_SPEC, clamp(0.40 * pulse * presence, 0, 0.62));
                ctx.beginPath();
                ctx.arc(gx, gy, Math.max(0.8, Math.min(1.7, hw * 0.068)), 0, TAU);
                ctx.fill();
            }
        }

        // 8. 卷梢柔和微光点睛（追随鼠标时尖端泛起好奇微芒）
        const tipX = t.xs[n] ?? 0;
        const tipY = t.ys[n] ?? 0;
        const tipPulse = 0.65 + 0.35 * Math.sin(scene.time * 1.05 + t.phase * 2.1);
        drawGlow(
            ctx,
            pal.bioTone,
            tipX,
            tipY,
            (20 + t.seekWeight * 10) * (0.65 + 0.35 * t.depth),
            (0.12 + critEnv * 0.12 + t.seekWeight * 0.16) * tipPulse * presence,
        );
    }

    /** 精简水墨模式轮廓与渲染（100% 保持原样）。 */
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

    function stepClassicFrame(scene: Scene): { madnessEnv: number; critEnv: number } {
        let madnessEnv = 0;
        let critEnv = 0;
        if (lastShapedTime === scene.time) {
            if (madnessAge >= 0) madnessEnv = Math.sin(clamp(madnessAge / 2.2, 0, 1) * Math.PI);
            if (critAge >= 0) critEnv = Math.sin(clamp(critAge / 0.9, 0, 1) * Math.PI);
            return { madnessEnv, critEnv };
        }
        lastShapedTime = scene.time;
        if (madnessAge >= 0) {
            madnessAge += scene.delta;
            if (madnessAge >= 2.2) madnessAge = -1;
            else madnessEnv = Math.sin(clamp(madnessAge / 2.2, 0, 1) * Math.PI);
        }
        if (critAge >= 0) {
            critAge += scene.delta;
            if (critAge >= 0.9) critAge = -1;
            else critEnv = Math.sin(clamp(critAge / 0.9, 0, 1) * Math.PI);
        }
        computeSeekRankings(scene);
        for (const t of tentacles) {
            shapeClassic(t, scene, madnessEnv, critEnv);
        }
        return { madnessEnv, critEnv };
    }

    /** 高级版远景暗影触手（置于星盘法阵与古神之眼之后，营造深海立体纵深）。 */
    function drawBack(scene: Scene): void {
        if (scene.simplified || tentacles.length === 0 || scene.intensity <= 0.004) {
            return;
        }
        const { critEnv } = stepClassicFrame(scene);
        const ctx = scene.ctx;
        for (const t of tentacles) {
            if (t.depth >= BACK_DEPTH_CUTOFF) continue;
            drawClassicTentacle(ctx, t, scene, critEnv);
        }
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
        const alreadyStepped = lastShapedTime === scene.time;
        const { critEnv } = stepClassicFrame(scene);
        for (const t of tentacles) {
            if (alreadyStepped && t.depth < BACK_DEPTH_CUTOFF) continue;
            drawClassicTentacle(ctx, t, scene, critEnv);
        }
    }

    export const Tentacles: CanvasLayerApi & {
        drawBack(scene: Scene): void;
        onPointerDown(clientX: number, clientY: number): void;
        triggerEvent(detail: ThemeFxEngine.FxEventDetail): void;
    } = {
        rebuild,
        drawBack,
        draw,
        onPointerDown,
        triggerEvent,
        dispose,
    };
}
