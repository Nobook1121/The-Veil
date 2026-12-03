/**
 * 「羊皮纸·秘典」主题 · 极轻量 2D 烛光与金尘画布引擎（原版经典 + 精简手稿双态）
 *
 * 目标：单帧耗时 < 1.5ms，零 WebGL、零实时 SVG 滤镜、零 backdrop-filter。
 * - 一次性离屏烘焙静态细纸纤维 PNG 写入 `--theme-tome-grain`（两种模式均零实时 feTurbulence）；
 * - 默认（simplified = false）：保留改之前的经典暖古羊皮纸与 CSS 柔光呼吸（tomeSheen），
 *   画布仅以柔和金尘微粒、提灯照卷指针微光与跑团叙事事件涟漪（大成功金箔 / 大失败墨晕 / 翻页暖光）点缀；
 * - 精简模式（simplified = true）：切换为深鞣皮革书脊、火漆印章手稿组件与克制书房烛光画布。
 */
namespace TomeTheme {
    const CANVAS_CLASS = "theme-tome-canvas";
    const THEME_CLASS = "theme-tome";
    const THEME_ID = "pattern_tome";
    const SEED_KEY = "trpg_tome_session_seed";

    interface TomeSettings {
        simplified: boolean;
        performanceMode: ThemeFxEngine.PerformanceMode;
        tomeTone: "day" | "night";
        candlelight: number;
        dustDensity: number;
        lanternFollow: boolean;
    }

    interface Mote {
        x: number;
        y: number;
        vx: number;
        vy: number;
        radius: number;
        alpha: number;
        phase: number;
        twinkleSpeed: number;
        gold: boolean;
        depth: number;
    }

    interface InkRipple {
        x: number;
        y: number;
        age: number;
        duration: number;
        maxRadius: number;
        tone: "warm" | "gold" | "ink";
    }

    interface NarrativePulse {
        kind: "critical_success" | "fumble" | "san_loss" | "madness" | "scene_transition";
        age: number;
        duration: number;
        intensity: number;
    }

    const DEFAULT_SETTINGS: TomeSettings = {
        simplified: false,
        performanceMode: "balanced",
        tomeTone: "day",
        candlelight: 0.65,
        dustDensity: 0.7,
        lanternFollow: true,
    };

    const DAY_CANDLE: ThemeFxEngine.Rgb = { r: 255, g: 224, b: 158 };
    const DAY_GOLD: ThemeFxEngine.Rgb = { r: 214, g: 162, b: 68 };
    const DAY_DUST: ThemeFxEngine.Rgb = { r: 255, g: 244, b: 214 };
    const NIGHT_CANDLE: ThemeFxEngine.Rgb = { r: 255, g: 186, b: 96 };
    const NIGHT_GOLD: ThemeFxEngine.Rgb = { r: 236, g: 188, b: 102 };
    const NIGHT_DUST: ThemeFxEngine.Rgb = { r: 238, g: 210, b: 162 };
    const INK_WASH: ThemeFxEngine.Rgb = { r: 34, g: 22, b: 18 };
    const COLD_MIST: ThemeFxEngine.Rgb = { r: 122, g: 138, b: 146 };

    let settings: TomeSettings = { ...DEFAULT_SETTINGS };
    let managedCanvas: ThemeFxEngine.ManagedCanvas | null = null;
    let motes: Mote[] = [];
    let ripples: InkRipple[] = [];
    let activePulse: NarrativePulse | null = null;
    let lanternX = 0;
    let lanternY = 0;
    let lanternReady = false;
    let viewWidth = 0;
    let viewHeight = 0;

    let candleSpriteDay: HTMLCanvasElement | null = null;
    let candleSpriteNight: HTMLCanvasElement | null = null;
    let goldSpriteDay: HTMLCanvasElement | null = null;
    let goldSpriteNight: HTMLCanvasElement | null = null;
    let dustSpriteDay: HTMLCanvasElement | null = null;
    let dustSpriteNight: HTMLCanvasElement | null = null;
    let inkSprite: HTMLCanvasElement | null = null;
    let coldSprite: HTMLCanvasElement | null = null;

    function ensureSprites(): void {
        if (candleSpriteDay !== null) {
            return;
        }
        candleSpriteDay = ThemeFxEngine.getGlowSprite(DAY_CANDLE, 128, true);
        candleSpriteNight = ThemeFxEngine.getGlowSprite(NIGHT_CANDLE, 128, true);
        goldSpriteDay = ThemeFxEngine.getGlowSprite(DAY_GOLD, 32, false);
        goldSpriteNight = ThemeFxEngine.getGlowSprite(NIGHT_GOLD, 32, false);
        dustSpriteDay = ThemeFxEngine.getGlowSprite(DAY_DUST, 24, true);
        dustSpriteNight = ThemeFxEngine.getGlowSprite(NIGHT_DUST, 24, true);
        inkSprite = ThemeFxEngine.getGlowSprite(INK_WASH, 96, true);
        coldSprite = ThemeFxEngine.getGlowSprite(COLD_MIST, 96, true);
    }

    function applyBakedPaperGrain(night: boolean): void {
        const body = document.body;
        if (body === null) {
            return;
        }
        const grainUrl = ThemeFxEngine.bakedNoiseCssUrl({
            key: night ? "tome-fiber-night-v1" : "tome-fiber-day-v1",
            size: 160,
            tint: night ? { r: 168, g: 142, b: 102 } : { r: 142, g: 112, b: 74 },
            alpha: night ? 0.11 : 0.12,
            fiber: 0.45,
            seed: night ? 0x20a7 : 0x1924,
        });
        body.style.setProperty("--theme-tome-grain", grainUrl);
        body.style.setProperty("--theme-tome-candle-alpha", settings.candlelight.toFixed(3));
    }

    function parseSettings(values: ThemeRegistry.ThemeValues): TomeSettings {
        return {
            simplified: values.simplified === true,
            performanceMode: ThemeFxEngine.normalizePerformanceMode(values.performanceMode, "balanced"),
            tomeTone: values.tomeTone === "night" ? "night" : "day",
            candlelight: ThemeFxEngine.clamp(
                typeof values.candlelight === "number" ? values.candlelight : Number(values.candlelight ?? DEFAULT_SETTINGS.candlelight),
                0,
                1,
            ),
            dustDensity: ThemeFxEngine.clamp(
                typeof values.dustDensity === "number" ? values.dustDensity : Number(values.dustDensity ?? DEFAULT_SETTINGS.dustDensity),
                0,
                1,
            ),
            lanternFollow: typeof values.lanternFollow === "boolean" ? values.lanternFollow : DEFAULT_SETTINGS.lanternFollow,
        };
    }

    function rebuildMotes(
        viewport: ThemeFxEngine.Viewport,
        mode: ThemeFxEngine.PerformanceMode,
        simplified: boolean,
    ): void {
        viewWidth = viewport.width;
        viewHeight = viewport.height;
        const density = settings.dustDensity;
        if (density <= 0.02) {
            motes = [];
            return;
        }
        const narrow = viewport.width < 820;
        const baseCount = simplified
            ? (mode === "high" ? (narrow ? 18 : 26) : (narrow ? 12 : 18))
            : (mode === "high" ? (narrow ? 22 : 34) : (narrow ? 16 : 24));
        const count = Math.max(0, Math.round(baseCount * density));
        const rand = ThemeFxEngine.createSessionRandom(SEED_KEY, 1);
        const list: Mote[] = [];
        for (let i = 0; i < count; i += 1) {
            const gold = rand() < 0.38;
            list.push({
                x: rand() * viewWidth,
                y: rand() * viewHeight,
                vx: (rand() - 0.5) * 6,
                vy: -(4 + rand() * 9),
                radius: gold ? 2.4 + rand() * 3.4 : 1.8 + rand() * 2.8,
                alpha: gold ? 0.24 + rand() * 0.34 : 0.16 + rand() * 0.24,
                phase: rand() * ThemeFxEngine.TAU,
                twinkleSpeed: 0.7 + rand() * 1.4,
                gold,
                depth: 0.35 + rand() * 0.65,
            });
        }
        motes = list;
        if (!lanternReady) {
            lanternX = viewWidth * 0.5;
            lanternY = viewHeight * 0.35;
            lanternReady = true;
        }
    }

    function pushRipple(x: number, y: number, tone: "warm" | "gold" | "ink", maxRadius = 110): void {
        ripples.push({
            x,
            y,
            age: 0,
            duration: tone === "ink" ? 0.9 : 0.75,
            maxRadius,
            tone,
        });
        if (ripples.length > 5) {
            ripples.shift();
        }
    }

    function boostGoldMotes(): void {
        for (const mote of motes) {
            if (mote.gold) {
                mote.vy = Math.min(mote.vy - 18, -24);
            }
        }
    }

    function drawCandlelight(ctx: CanvasRenderingContext2D, frame: ThemeFxEngine.FrameState, night: boolean): void {
        const strength = settings.candlelight * frame.intensity;
        if (strength <= 0.01) {
            return;
        }
        const sprite = night ? candleSpriteNight : candleSpriteDay;
        if (sprite === null) {
            return;
        }

        let pulseMod = 1;
        let coldShift = 0;
        if (activePulse !== null) {
            const p = ThemeFxEngine.clamp(activePulse.age / activePulse.duration, 0, 1);
            const bell = Math.sin(p * Math.PI);
            if (activePulse.kind === "fumble") {
                pulseMod = 1 - bell * 0.32 * (0.6 + 0.4 * Math.sin(activePulse.age * 28));
            } else if (activePulse.kind === "san_loss" || activePulse.kind === "madness") {
                pulseMod = 1 - bell * 0.45;
                coldShift = bell * (activePulse.kind === "madness" ? 0.55 : 0.38);
            } else if (activePulse.kind === "critical_success") {
                pulseMod = 1 + bell * 0.38;
            }
        }

        const t = frame.time;
        const flicker = 0.92 + Math.sin(t * 1.45) * 0.05 + Math.sin(t * 3.1) * 0.03;
        const minSide = Math.min(viewWidth, viewHeight);

        ctx.save();
        ctx.globalCompositeOperation = night ? "lighter" : "soft-light";

        // 原版日间模式下，CSS tomeSheen 已承担柔和柔光；此处仅在精简模式或夜间模式下叠主烛灯，避免画面过曝发白。
        if (frame.simplified || night) {
            const anchorX = viewWidth * 0.18 + Math.sin(t * 0.42) * 14;
            const anchorY = viewHeight * 0.16 + Math.cos(t * 0.36) * 10;
            const anchorRadius = minSide * (night ? 0.72 : 0.66) * flicker * pulseMod;
            ctx.globalAlpha = ThemeFxEngine.clamp((night ? 0.24 : 0.34) * strength * pulseMod, 0, 0.55);
            ctx.drawImage(sprite, anchorX - anchorRadius, anchorY - anchorRadius, anchorRadius * 2, anchorRadius * 2);

            const rimX = viewWidth * 0.84;
            const rimY = viewHeight * 0.78;
            const rimRadius = minSide * 0.46;
            ctx.globalAlpha = ThemeFxEngine.clamp((night ? 0.11 : 0.18) * strength * flicker, 0, 0.32);
            ctx.drawImage(sprite, rimX - rimRadius, rimY - rimRadius, rimRadius * 2, rimRadius * 2);
        }

        if (settings.lanternFollow && frame.pointer.inside) {
            const settle = ThemeFxEngine.clamp(1 - Math.pow(0.015, frame.delta), 0, 1);
            lanternX = ThemeFxEngine.lerp(lanternX, frame.pointer.clientX, settle);
            lanternY = ThemeFxEngine.lerp(lanternY, frame.pointer.clientY, settle);
            const lampRadius = minSide * (night ? 0.32 : 0.28);
            const lampAlpha = frame.simplified || night ? (night ? 0.17 : 0.2) : 0.14;
            ctx.globalAlpha = ThemeFxEngine.clamp(lampAlpha * strength * pulseMod, 0, 0.34);
            ctx.drawImage(sprite, lanternX - lampRadius, lanternY - lampRadius, lampRadius * 2, lampRadius * 2);
        }

        if (coldShift > 0.01 && coldSprite !== null) {
            ctx.globalCompositeOperation = "source-over";
            const coldR = Math.max(viewWidth, viewHeight) * 0.42;
            ctx.globalAlpha = ThemeFxEngine.clamp(coldShift * 0.24, 0, 0.32);
            ctx.drawImage(coldSprite, -coldR * 0.4, -coldR * 0.4, coldR * 1.4, coldR * 1.4);
            ctx.drawImage(coldSprite, viewWidth - coldR, viewHeight - coldR, coldR * 1.4, coldR * 1.4);
        }

        ctx.restore();
    }

    function drawMotes(ctx: CanvasRenderingContext2D, frame: ThemeFxEngine.FrameState, night: boolean): void {
        if (motes.length === 0) {
            return;
        }
        const goldSprite = night ? goldSpriteNight : goldSpriteDay;
        const dustSprite = night ? dustSpriteNight : dustSpriteDay;
        if (goldSprite === null || dustSprite === null) {
            return;
        }
        const t = frame.time;
        const dt = frame.delta;
        const modeScale = !frame.simplified && !night ? 0.68 : 1;

        ctx.save();
        ctx.globalCompositeOperation = night ? "lighter" : "source-over";
        for (const mote of motes) {
            if (mote.vy < -13) {
                mote.vy = ThemeFxEngine.lerp(mote.vy, -7.5, ThemeFxEngine.clamp(dt * 2.2, 0, 1));
            }
            mote.x += (mote.vx + Math.sin(t * 0.45 + mote.phase) * 4.5) * dt;
            mote.y += mote.vy * dt;

            if (mote.y < -16) {
                mote.y = viewHeight + 14;
                mote.x = Math.random() * viewWidth;
            }
            if (mote.x < -20) {
                mote.x = viewWidth + 16;
            } else if (mote.x > viewWidth + 20) {
                mote.x = -16;
            }

            const twinkle = 0.52 + 0.48 * Math.sin(t * mote.twinkleSpeed + mote.phase);
            const alpha = ThemeFxEngine.clamp(
                mote.alpha * twinkle * frame.intensity * (night ? 1.05 : 0.85) * modeScale,
                0,
                0.78,
            );
            const radius = mote.radius * (0.9 + 0.18 * twinkle);
            const sprite = mote.gold ? goldSprite : dustSprite;
            ctx.globalAlpha = alpha;
            ctx.drawImage(sprite, mote.x - radius * 2, mote.y - radius * 2, radius * 4, radius * 4);
        }
        ctx.restore();
    }

    function drawRipples(ctx: CanvasRenderingContext2D, frame: ThemeFxEngine.FrameState, night: boolean): void {
        if (ripples.length === 0) {
            return;
        }
        ctx.save();
        for (let i = ripples.length - 1; i >= 0; i -= 1) {
            const ripple = ripples[i];
            if (ripple === undefined) continue;
            ripple.age += frame.delta;
            if (ripple.age >= ripple.duration) {
                ripples.splice(i, 1);
                continue;
            }
            const progress = ripple.age / ripple.duration;
            const eased = ThemeFxEngine.easeOutCubic(progress);
            const fade = (1 - progress) * (1 - progress);
            const radius = 14 + eased * ripple.maxRadius;

            if (ripple.tone === "ink" && inkSprite !== null) {
                ctx.globalAlpha = fade * (night ? 0.34 : 0.24);
                ctx.drawImage(inkSprite, ripple.x - radius, ripple.y - radius, radius * 2, radius * 2);
            } else {
                const rgb = ripple.tone === "gold" ? (night ? NIGHT_GOLD : DAY_GOLD) : (night ? NIGHT_CANDLE : DAY_GOLD);
                ctx.strokeStyle = ThemeFxEngine.rgba(rgb, fade * (night ? 0.38 : 0.28));
                ctx.lineWidth = 1.2 * (1 - progress * 0.5);
                ctx.beginPath();
                ctx.arc(ripple.x, ripple.y, radius, 0, ThemeFxEngine.TAU);
                ctx.stroke();
            }
        }
        ctx.restore();
    }

    function drawSceneTransition(ctx: CanvasRenderingContext2D, frame: ThemeFxEngine.FrameState, night: boolean): void {
        if (activePulse === null || activePulse.kind !== "scene_transition") {
            return;
        }
        const progress = ThemeFxEngine.clamp(activePulse.age / activePulse.duration, 0, 1);
        const sweepX = ThemeFxEngine.lerp(-viewWidth * 0.2, viewWidth * 1.2, ThemeFxEngine.easeOutCubic(progress));
        const bandW = viewWidth * 0.28;
        const alpha = Math.sin(progress * Math.PI) * (night ? 0.16 : 0.22);
        const sprite = night ? candleSpriteNight : candleSpriteDay;
        if (sprite === null) return;
        ctx.save();
        ctx.globalCompositeOperation = night ? "lighter" : "soft-light";
        ctx.globalAlpha = alpha;
        ctx.drawImage(sprite, sweepX - bandW, -viewHeight * 0.15, bandW * 2, viewHeight * 1.3);
        ctx.restore();
    }

    const runtime: ThemeFxEngine.ThemeRuntime = {
        id: THEME_ID,
        bodyClass: THEME_CLASS,
        getPerformanceMode(): ThemeFxEngine.PerformanceMode {
            const values = ThemeRegistry.getValues(THEME_ID);
            return ThemeFxEngine.normalizePerformanceMode(values.performanceMode, "balanced");
        },
        isSimplified(): boolean {
            return ThemeRegistry.getValues(THEME_ID).simplified === true;
        },
        applySettings(values: ThemeRegistry.ThemeValues): void {
            const prevTone = settings.tomeTone;
            const prevDust = settings.dustDensity;
            settings = parseSettings(values);
            applyBakedPaperGrain(settings.tomeTone === "night");
            if (managedCanvas !== null && (prevTone !== settings.tomeTone || Math.abs(prevDust - settings.dustDensity) > 0.01)) {
                rebuildMotes(
                    { width: viewWidth || window.innerWidth, height: viewHeight || window.innerHeight, dpr: 1 },
                    settings.performanceMode,
                    settings.simplified,
                );
            }
        },
        mount(host: ThemeFxEngine.HostContext): void {
            ensureSprites();
            managedCanvas = host.createCanvas2D(CANVAS_CLASS);
            ripples = [];
            activePulse = null;
            lanternReady = false;
            applyBakedPaperGrain(settings.tomeTone === "night");
        },
        unmount(): void {
            managedCanvas = null;
            motes = [];
            ripples = [];
            activePulse = null;
            lanternReady = false;
        },
        onResize(viewport: ThemeFxEngine.Viewport, mode: ThemeFxEngine.PerformanceMode): void {
            rebuildMotes(viewport, mode, settings.simplified);
        },
        onPointerDown(clientX: number, clientY: number): void {
            pushRipple(clientX, clientY, settings.tomeTone === "night" ? "warm" : "ink", 74);
        },
        onEvent(detail: ThemeFxEngine.FxEventDetail): void {
            if (detail.type === "critical_success") {
                activePulse = { kind: "critical_success", age: 0, duration: 0.72, intensity: detail.intensity ?? 1 };
                boostGoldMotes();
                const rect = detail.sourceElement?.getBoundingClientRect();
                const x = rect ? rect.left + rect.width * 0.5 : viewWidth * 0.5;
                const y = rect ? rect.top + rect.height * 0.5 : viewHeight * 0.5;
                pushRipple(x, y, "gold", 150);
            } else if (detail.type === "fumble") {
                activePulse = { kind: "fumble", age: 0, duration: 0.75, intensity: detail.intensity ?? 1 };
                const rect = detail.sourceElement?.getBoundingClientRect();
                const x = rect ? rect.left + rect.width * 0.5 : viewWidth * 0.5;
                const y = rect ? rect.top + rect.height * 0.5 : viewHeight * 0.5;
                pushRipple(x, y, "ink", 165);
            } else if (detail.type === "san_loss" || detail.type === "madness") {
                activePulse = {
                    kind: detail.type,
                    age: 0,
                    duration: detail.type === "madness" ? 1.85 : 1.5,
                    intensity: detail.intensity ?? 1,
                };
            } else if (detail.type === "scene_transition") {
                activePulse = { kind: "scene_transition", age: 0, duration: 0.5, intensity: detail.intensity ?? 1 };
            }
        },
        onFrame(frame: ThemeFxEngine.FrameState): void {
            if (managedCanvas === null) {
                return;
            }
            const ctx = managedCanvas.ctx;
            const night = settings.tomeTone === "night";

            if (activePulse !== null) {
                activePulse.age += frame.delta;
                if (activePulse.age >= activePulse.duration) {
                    activePulse = null;
                }
            }

            ctx.clearRect(0, 0, frame.viewport.width, frame.viewport.height);
            drawCandlelight(ctx, frame, night);
            drawMotes(ctx, frame, night);
            drawRipples(ctx, frame, night);
            drawSceneTransition(ctx, frame, night);
        },
    };

    ThemeFxEngine.register(runtime);
}
