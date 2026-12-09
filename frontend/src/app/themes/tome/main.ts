/**
 * 「秘典·羊皮纸」主题 · ThemeFxEngine 运行时入口（高级版活体泥金秘典 + 精简手稿双态）
 *
 * 目标：零 WebGL、零实时 SVG 滤镜、零 backdrop-filter。
 * - 高级版（simplified = false）：旋转天体星盘与 16 向波特兰航海罗盘水印、四隅泥金卷草页框、
 *   日间午后斜射窗棂光束 / 夜间双蜂蜡烛火摇曳光晕、漂浮炼金天文符号、三层景深微尘与翻飞金箔片、
 *   「提灯照卷」指针气流拨散与金屑鹅毛笔拖尾、点击罗盘双环+水墨晕染涟漪，以及完整叙事事件动画；
 * - 精简模式（simplified = true）：保持原轻量烛光与金尘画布不变。
 *
 * 注意：本文件不直接自建画布，主画布均由 ThemeFxEngine.HostContext 托管。
 */
namespace TomeTheme {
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
        flake: boolean;
        angle: number;
        spin: number;
        depth: number;
    }

    interface TrailSpark {
        x: number;
        y: number;
        vx: number;
        vy: number;
        size: number;
        age: number;
        life: number;
        angle: number;
        gold: boolean;
    }

    interface InkRipple {
        x: number;
        y: number;
        age: number;
        duration: number;
        maxRadius: number;
        tone: "warm" | "gold" | "ink";
        rotation: number;
    }

    interface NarrativePulse {
        kind: "critical_success" | "fumble" | "san_loss" | "madness" | "scene_transition";
        age: number;
        duration: number;
        intensity: number;
    }

    let settings: TomeSettings = { ...DEFAULT_SETTINGS };
    let managedCanvas: ThemeFxEngine.ManagedCanvas | null = null;
    let motes: Mote[] = [];
    let sparks: TrailSpark[] = [];
    let ripples: InkRipple[] = [];
    let activePulse: NarrativePulse | null = null;
    let lanternX = 0;
    let lanternY = 0;
    let lanternReady = false;
    let lastTrailX = 0;
    let lastTrailY = 0;
    let hasTrailOrigin = false;
    let viewWidth = 0;
    let viewHeight = 0;

    let candleSpriteDay: HTMLCanvasElement | null = null;
    let candleSpriteNight: HTMLCanvasElement | null = null;
    let emberSpriteNight: HTMLCanvasElement | null = null;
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
        emberSpriteNight = ThemeFxEngine.getGlowSprite(NIGHT_EMBER, 96, true);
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
            key: night ? "tome-fiber-night-v2" : "tome-fiber-day-v2",
            size: 160,
            tint: night ? { r: 174, g: 146, b: 104 } : { r: 142, g: 112, b: 74 },
            alpha: night ? 0.115 : 0.125,
            fiber: 0.52,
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
            candlelight: clamp(
                typeof values.candlelight === "number" ? values.candlelight : Number(values.candlelight ?? DEFAULT_SETTINGS.candlelight),
                0,
                1,
            ),
            dustDensity: clamp(
                typeof values.dustDensity === "number" ? values.dustDensity : Number(values.dustDensity ?? DEFAULT_SETTINGS.dustDensity),
                0,
                1,
            ),
            lanternFollow: typeof values.lanternFollow === "boolean" ? values.lanternFollow : DEFAULT_SETTINGS.lanternFollow,
        };
    }

    function rebuildMotes(
        viewport: Viewport,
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
            : (mode === "high" ? (narrow ? 34 : 58) : (narrow ? 24 : 42));
        const count = Math.max(0, Math.round(baseCount * density));
        const rand = ThemeFxEngine.createSessionRandom(SEED_KEY, 1);
        const list: Mote[] = [];
        for (let i = 0; i < count; i += 1) {
            const gold = rand() < (simplified ? 0.38 : 0.52);
            const flake = !simplified && gold && rand() < 0.42;
            list.push({
                x: rand() * viewWidth,
                y: rand() * viewHeight,
                vx: (rand() - 0.5) * 7,
                vy: -(4.2 + rand() * 10.5),
                radius: flake ? 2.2 + rand() * 2.8 : gold ? 2.3 + rand() * 3.6 : 1.7 + rand() * 3.0,
                alpha: flake ? 0.42 + rand() * 0.36 : gold ? 0.28 + rand() * 0.34 : 0.18 + rand() * 0.26,
                phase: rand() * TAU,
                twinkleSpeed: flake ? 1.4 + rand() * 2.0 : 0.75 + rand() * 1.45,
                gold,
                flake,
                angle: rand() * TAU,
                spin: (rand() - 0.5) * 1.3,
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
            duration: tone === "ink" ? 0.96 : 0.84,
            maxRadius,
            tone,
            rotation: Math.random() * TAU,
        });
        if (ripples.length > 5) {
            ripples.shift();
        }
    }

    function spawnSparks(x: number, y: number, count: number, burst: boolean): void {
        if (settings.simplified || settings.dustDensity <= 0.02) return;
        for (let i = 0; i < count; i += 1) {
            if (sparks.length >= 64) break;
            const a = Math.random() * TAU;
            const spd = burst ? 18 + Math.random() * 44 : 4 + Math.random() * 12;
            sparks.push({
                x: x + (Math.random() - 0.5) * 5,
                y: y + (Math.random() - 0.5) * 5,
                vx: Math.cos(a) * spd,
                vy: Math.sin(a) * spd - (burst ? 12 : 8),
                size: burst ? 1.8 + Math.random() * 2.2 : 1.2 + Math.random() * 1.5,
                age: 0,
                life: burst ? 0.6 + Math.random() * 0.45 : 0.38 + Math.random() * 0.34,
                angle: Math.random() * TAU,
                gold: Math.random() < 0.76,
            });
        }
    }

    function boostGoldMotes(): void {
        for (const mote of motes) {
            if (mote.gold) {
                mote.vy = Math.min(mote.vy - 20, -28);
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
            const p = clamp(activePulse.age / activePulse.duration, 0, 1);
            const bell = Math.sin(p * Math.PI);
            if (activePulse.kind === "fumble") {
                pulseMod = 1 - bell * 0.36 * (0.55 + 0.45 * Math.sin(activePulse.age * 30));
            } else if (activePulse.kind === "san_loss" || activePulse.kind === "madness") {
                pulseMod = 1 - bell * 0.48;
                coldShift = bell * (activePulse.kind === "madness" ? 0.62 : 0.42);
            } else if (activePulse.kind === "critical_success") {
                pulseMod = 1 + bell * 0.42;
            }
        }

        const t = frame.time;
        // 多谐波自然蜂蜡烛火摇曳
        const flicker = 0.91
            + Math.sin(t * 1.55) * 0.045
            + Math.sin(t * 3.45 + 0.8) * 0.026
            + Math.sin(t * 6.9 + 1.9) * 0.012;
        const minSide = Math.min(viewWidth, viewHeight);
        const bounds = Illuminations.getStageBounds();

        ctx.save();
        ctx.globalCompositeOperation = night ? "lighter" : (frame.simplified ? "soft-light" : "source-over");

        if (frame.simplified) {
            const anchorX = viewWidth * 0.18 + Math.sin(t * 0.42) * 14;
            const anchorY = viewHeight * 0.16 + Math.cos(t * 0.36) * 10;
            const anchorRadius = minSide * (night ? 0.72 : 0.66) * flicker * pulseMod;
            ctx.globalAlpha = clamp((night ? 0.24 : 0.34) * strength * pulseMod, 0, 0.55);
            ctx.drawImage(sprite, anchorX - anchorRadius, anchorY - anchorRadius, anchorRadius * 2, anchorRadius * 2);

            const rimX = viewWidth * 0.84;
            const rimY = viewHeight * 0.78;
            const rimRadius = minSide * 0.46;
            ctx.globalAlpha = clamp((night ? 0.11 : 0.18) * strength * flicker, 0, 0.32);
            ctx.drawImage(sprite, rimX - rimRadius, rimY - rimRadius, rimRadius * 2, rimRadius * 2);
        } else if (night) {
            // 高级夜间模式：双黄铜烛台摇曳暖光 + 琥珀火芯余辉
            const leftX = bounds.left + bounds.width * 0.10 + Math.sin(t * 0.62) * 12;
            const leftY = bounds.top + bounds.height * 0.12 + Math.cos(t * 0.48) * 8;
            const mainR = minSide * 0.86 * flicker * pulseMod;
            ctx.globalAlpha = clamp(0.42 * strength * pulseMod, 0, 0.68);
            ctx.drawImage(sprite, leftX - mainR, leftY - mainR, mainR * 2, mainR * 2);

            if (emberSpriteNight !== null) {
                const emberR = minSide * 0.34 * flicker * pulseMod;
                ctx.globalAlpha = clamp(0.32 * strength * pulseMod, 0, 0.56);
                ctx.drawImage(emberSpriteNight, leftX - emberR, leftY - emberR, emberR * 2, emberR * 2);
            }

            const rightX = bounds.right - bounds.width * 0.08 + Math.cos(t * 0.54) * 10;
            const rightY = bounds.bottom - bounds.height * 0.16 + Math.sin(t * 0.44) * 8;
            const rimR = minSide * 0.62 * (0.95 + Math.sin(t * 2.3 + 1.1) * 0.05);
            ctx.globalAlpha = clamp(0.26 * strength * flicker * pulseMod, 0, 0.48);
            ctx.drawImage(sprite, rightX - rimR, rightY - rimR, rimR * 2, rimR * 2);
        } else {
            // 高级日间模式：柔和的左上书窗暖阳池 + 右下黄铜台灯微暖反光
            const sunX = bounds.left + bounds.width * 0.16 + Math.sin(t * 0.35) * 18;
            const sunY = bounds.top + bounds.height * 0.14 + Math.cos(t * 0.30) * 12;
            const sunR = minSide * 0.72 * flicker * pulseMod;
            ctx.globalAlpha = clamp(0.22 * strength * pulseMod, 0, 0.36);
            ctx.drawImage(sprite, sunX - sunR, sunY - sunR, sunR * 2, sunR * 2);

            const rimX = bounds.right - bounds.width * 0.12;
            const rimY = bounds.bottom - bounds.height * 0.18;
            const rimR = minSide * 0.46;
            ctx.globalAlpha = clamp(0.14 * strength * flicker, 0, 0.24);
            ctx.drawImage(sprite, rimX - rimR, rimY - rimR, rimR * 2, rimR * 2);
        }

        // 「提灯照卷」指针柔和光晕跟随
        if (settings.lanternFollow && frame.pointer.inside) {
            const settle = clamp(1 - Math.pow(0.012, frame.delta), 0, 1);
            lanternX = lerp(lanternX, frame.pointer.clientX, settle);
            lanternY = lerp(lanternY, frame.pointer.clientY, settle);
            const lampRadius = minSide * (night ? 0.36 : 0.30) * (frame.simplified ? 1 : flicker);
            const lampAlpha = night ? (frame.simplified ? 0.17 : 0.22) : (frame.simplified ? 0.2 : 0.22);
            ctx.globalAlpha = clamp(lampAlpha * strength * pulseMod, 0, 0.38);
            ctx.drawImage(sprite, lanternX - lampRadius, lanternY - lampRadius, lampRadius * 2, lampRadius * 2);
        }

        if (coldShift > 0.01 && coldSprite !== null) {
            ctx.globalCompositeOperation = "source-over";
            const coldR = Math.max(viewWidth, viewHeight) * 0.48;
            ctx.globalAlpha = clamp(coldShift * 0.28, 0, 0.38);
            ctx.drawImage(coldSprite, -coldR * 0.4, -coldR * 0.4, coldR * 1.4, coldR * 1.4);
            ctx.drawImage(coldSprite, viewWidth - coldR, viewHeight - coldR, coldR * 1.4, coldR * 1.4);
        }

        ctx.restore();
    }

    function drawMotesAndFlakes(ctx: CanvasRenderingContext2D, frame: ThemeFxEngine.FrameState, night: boolean): void {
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
        const hasDraft = !frame.simplified && frame.pointer.inside;
        const ptrX = frame.pointer.clientX;
        const ptrY = frame.pointer.clientY;
        const foilColor = night ? NIGHT_GOLD_BRIGHT : DAY_GOLD_BRIGHT;
        const foilRim = night ? NIGHT_GOLD : DAY_GOLD;

        ctx.save();
        ctx.globalCompositeOperation = night ? "lighter" : "source-over";
        for (const mote of motes) {
            // 高级版：指针划过时产生轻柔书房气流，吹散邻近微尘与金箔
            if (hasDraft) {
                const dx = mote.x - ptrX;
                const dy = mote.y - ptrY;
                const distSq = dx * dx + dy * dy;
                if (distSq > 9 && distSq < 140 * 140) {
                    const dist = Math.sqrt(distSq);
                    const push = (1 - dist / 140) * 52 * dt * mote.depth;
                    mote.vx += ((dx / dist) * 0.8 + (dy / dist) * 0.28) * push;
                    mote.vy += ((dy / dist) * 0.8 - (dx / dist) * 0.28) * push;
                }
            }

            mote.vx = lerp(mote.vx, 0, clamp(dt * 1.15, 0, 1));
            if (mote.vy < -14) {
                mote.vy = lerp(mote.vy, -8, clamp(dt * 2.1, 0, 1));
            } else if (mote.vy > -3.5) {
                mote.vy = lerp(mote.vy, -(5 + mote.depth * 5), clamp(dt * 1.2, 0, 1));
            }

            mote.x += (mote.vx + Math.sin(t * 0.48 + mote.phase) * (mote.flake ? 7.5 : 4.8) * mote.depth) * dt;
            mote.y += mote.vy * dt;
            mote.angle += mote.spin * dt;

            if (mote.y < -18) {
                mote.y = viewHeight + 16;
                mote.x = Math.random() * viewWidth;
                mote.vx = 0;
            }
            if (mote.x < -22) {
                mote.x = viewWidth + 18;
            } else if (mote.x > viewWidth + 22) {
                mote.x = -18;
            }

            const twinkle = 0.5 + 0.5 * Math.sin(t * mote.twinkleSpeed + mote.phase);
            if (mote.flake && !frame.simplified) {
                // 3D 翻飞金箔片：随余弦翻转产生真实金属闪光
                const flip = Math.cos(t * mote.twinkleSpeed * 1.35 + mote.phase);
                const glint = Math.pow(Math.abs(flip), 3);
                const r = mote.radius;
                ctx.save();
                ctx.translate(mote.x, mote.y);
                ctx.rotate(mote.angle);
                ctx.scale(1, Math.max(0.18, Math.abs(flip)));
                ctx.globalAlpha = clamp(mote.alpha * (0.45 + 0.55 * glint) * frame.intensity, 0, 0.86);
                ctx.beginPath();
                ctx.moveTo(0, -r);
                ctx.lineTo(r * 0.72, 0);
                ctx.lineTo(0, r * 0.92);
                ctx.lineTo(-r * 0.68, r * 0.1);
                ctx.closePath();
                ctx.fillStyle = rgba(glint > 0.62 ? foilColor : foilRim, 0.95);
                ctx.fill();
                ctx.restore();
                if (glint > 0.75) {
                    ctx.globalAlpha = clamp((glint - 0.75) * 1.4 * frame.intensity * (night ? 0.85 : 0.48), 0, 0.45);
                    ctx.drawImage(goldSprite, mote.x - r * 3, mote.y - r * 3, r * 6, r * 6);
                }
                continue;
            }

            const alpha = clamp(
                mote.alpha * twinkle * frame.intensity * (night ? 1.05 : 0.88),
                0,
                0.8,
            );
            const radius = mote.radius * (0.88 + 0.2 * twinkle);
            const sprite = mote.gold ? goldSprite : dustSprite;
            ctx.globalAlpha = alpha;
            ctx.drawImage(sprite, mote.x - radius * 2, mote.y - radius * 2, radius * 4, radius * 4);
        }
        ctx.restore();
    }

    function drawTrailSparks(ctx: CanvasRenderingContext2D, frame: ThemeFxEngine.FrameState, night: boolean): void {
        if (sparks.length === 0) return;
        const gold = night ? NIGHT_GOLD_BRIGHT : DAY_GOLD;
        const ink = night ? NIGHT_WAX : DAY_WAX;
        ctx.save();
        if (night) ctx.globalCompositeOperation = "lighter";
        for (let i = sparks.length - 1; i >= 0; i -= 1) {
            const s = sparks[i];
            if (!s) continue;
            s.age += frame.delta;
            if (s.age >= s.life) {
                sparks.splice(i, 1);
                continue;
            }
            s.x += s.vx * frame.delta;
            s.y += s.vy * frame.delta;
            s.vx *= Math.pow(0.24, frame.delta);
            s.vy *= Math.pow(0.24, frame.delta);
            s.angle += frame.delta * 2.2;
            const fade = 1 - s.age / s.life;
            const sz = s.size * (0.55 + 0.55 * fade);
            ctx.save();
            ctx.translate(s.x, s.y);
            ctx.rotate(s.angle);
            ctx.globalAlpha = clamp(fade * fade * (night ? 0.78 : 0.58) * frame.intensity, 0, 0.85);
            ctx.fillStyle = rgba(s.gold ? gold : ink, 1);
            ctx.beginPath();
            ctx.moveTo(0, -sz * 1.4);
            ctx.lineTo(sz * 0.55, 0);
            ctx.lineTo(0, sz * 1.4);
            ctx.lineTo(-sz * 0.55, 0);
            ctx.closePath();
            ctx.fill();
            ctx.restore();
        }
        ctx.restore();
    }

    function drawRipples(ctx: CanvasRenderingContext2D, frame: ThemeFxEngine.FrameState, night: boolean): void {
        if (ripples.length === 0) {
            return;
        }
        const blot = frame.simplified ? null : Illuminations.getInkBlotSprite();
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
            const eased = easeOutCubic(progress);
            const fade = (1 - progress) * (1 - progress);
            const radius = 14 + eased * ripple.maxRadius;

            if (ripple.tone === "ink" && (blot !== null || inkSprite !== null)) {
                ctx.save();
                ctx.translate(ripple.x, ripple.y);
                ctx.rotate(ripple.rotation);
                ctx.globalAlpha = fade * (night ? 0.36 : 0.24);
                const img = blot ?? inkSprite!;
                ctx.drawImage(img, -radius, -radius, radius * 2, radius * 2);
                ctx.restore();
            }

            // 高级版追加精致双环罗盘印记涟漪
            const rgb = ripple.tone === "gold"
                ? (night ? NIGHT_GOLD_BRIGHT : DAY_GOLD)
                : ripple.tone === "ink"
                    ? (night ? NIGHT_GOLD : DAY_INK)
                    : (night ? NIGHT_CANDLE : DAY_GOLD);
            const ringAlpha = fade * (ripple.tone === "ink" ? (frame.simplified ? 0 : 0.22) : (night ? 0.48 : 0.36));
            if (ringAlpha > 0.004) {
                ctx.save();
                ctx.translate(ripple.x, ripple.y);
                ctx.rotate(ripple.rotation + eased * 0.45);
                ctx.strokeStyle = rgba(rgb, ringAlpha);
                ctx.lineWidth = 1.25 * (1 - progress * 0.5);
                ctx.beginPath();
                ctx.arc(0, 0, radius, 0, TAU);
                ctx.stroke();

                if (!frame.simplified) {
                    ctx.strokeStyle = rgba(rgb, ringAlpha * 0.62);
                    ctx.lineWidth = 0.75;
                    ctx.beginPath();
                    ctx.arc(0, 0, radius * 0.8, 0, TAU);
                    ctx.stroke();
                    for (let k = 0; k < 4; k += 1) {
                        const a = (k / 4) * TAU;
                        ctx.beginPath();
                        ctx.moveTo(Math.cos(a) * radius * 0.86, Math.sin(a) * radius * 0.86);
                        ctx.lineTo(Math.cos(a) * radius * 1.12, Math.sin(a) * radius * 1.12);
                        ctx.stroke();
                    }
                }
                ctx.restore();
            }
        }
        ctx.restore();
    }

    function drawSceneTransition(ctx: CanvasRenderingContext2D, frame: ThemeFxEngine.FrameState, night: boolean): void {
        if (activePulse === null || activePulse.kind !== "scene_transition") {
            return;
        }
        const progress = clamp(activePulse.age / activePulse.duration, 0, 1);
        const sweepX = lerp(-viewWidth * 0.2, viewWidth * 1.2, easeOutCubic(progress));
        const bandW = viewWidth * 0.28;
        const alpha = Math.sin(progress * Math.PI) * (night ? 0.18 : 0.24);
        const sprite = night ? candleSpriteNight : candleSpriteDay;
        if (sprite === null) return;
        ctx.save();
        if (!frame.simplified && inkSprite !== null) {
            // 柔和的书页翻折投影跟随亮带
            ctx.globalAlpha = Math.sin(progress * Math.PI) * (night ? 0.28 : 0.16);
            ctx.drawImage(inkSprite, sweepX - bandW * 0.25, -viewHeight * 0.15, bandW * 0.85, viewHeight * 1.3);
        }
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
                const vp = { width: viewWidth || window.innerWidth, height: viewHeight || window.innerHeight, dpr: Math.min(window.devicePixelRatio || 1, 1.5) };
                rebuildMotes(vp, settings.performanceMode, settings.simplified);
                if (prevTone !== settings.tomeTone) {
                    Illuminations.rebuild(vp, settings.performanceMode, settings.simplified, settings.tomeTone === "night");
                }
            }
        },
        mount(host: ThemeFxEngine.HostContext): void {
            ensureSprites();
            managedCanvas = host.createCanvas2D(CANVAS_CLASS);
            ripples = [];
            sparks = [];
            activePulse = null;
            lanternReady = false;
            hasTrailOrigin = false;
            applyBakedPaperGrain(settings.tomeTone === "night");
        },
        unmount(): void {
            Illuminations.dispose();
            managedCanvas = null;
            motes = [];
            sparks = [];
            ripples = [];
            activePulse = null;
            lanternReady = false;
            hasTrailOrigin = false;
        },
        onResize(viewport: Viewport, mode: ThemeFxEngine.PerformanceMode): void {
            rebuildMotes(viewport, mode, settings.simplified);
            Illuminations.rebuild(viewport, mode, settings.simplified, settings.tomeTone === "night");
        },
        onFontsReady(viewport: Viewport): void {
            Illuminations.rebuild(viewport, settings.performanceMode, settings.simplified, settings.tomeTone === "night");
        },
        onPointerMove(clientX: number, clientY: number, pressed: boolean): void {
            if (settings.simplified || !settings.lanternFollow) {
                hasTrailOrigin = false;
                return;
            }
            if (!hasTrailOrigin) {
                lastTrailX = clientX;
                lastTrailY = clientY;
                hasTrailOrigin = true;
                return;
            }
            const dist = Math.hypot(clientX - lastTrailX, clientY - lastTrailY);
            if (dist < (pressed ? 18 : 30)) return;
            lastTrailX = clientX;
            lastTrailY = clientY;
            if (Math.random() < (pressed ? 0.85 : 0.45)) {
                spawnSparks(clientX, clientY, 1, false);
            }
        },
        onPointerDown(clientX: number, clientY: number): void {
            pushRipple(clientX, clientY, settings.tomeTone === "night" ? "warm" : "ink", settings.simplified ? 74 : 86);
            spawnSparks(clientX, clientY, 7, true);
        },
        onPointerLeave(): void {
            hasTrailOrigin = false;
        },
        onEvent(detail: ThemeFxEngine.FxEventDetail): void {
            if (detail.type === "critical_success") {
                activePulse = { kind: "critical_success", age: 0, duration: 0.82, intensity: detail.intensity ?? 1 };
                boostGoldMotes();
                const rect = detail.sourceElement?.getBoundingClientRect();
                const x = rect ? rect.left + rect.width * 0.5 : viewWidth * 0.5;
                const y = rect ? rect.top + rect.height * 0.5 : viewHeight * 0.5;
                pushRipple(x, y, "gold", 165);
                spawnSparks(x, y, 16, true);
            } else if (detail.type === "fumble") {
                activePulse = { kind: "fumble", age: 0, duration: 0.82, intensity: detail.intensity ?? 1 };
                const rect = detail.sourceElement?.getBoundingClientRect();
                const x = rect ? rect.left + rect.width * 0.5 : viewWidth * 0.5;
                const y = rect ? rect.top + rect.height * 0.5 : viewHeight * 0.5;
                pushRipple(x, y, "ink", 178);
            } else if (detail.type === "san_loss" || detail.type === "madness") {
                activePulse = {
                    kind: detail.type,
                    age: 0,
                    duration: detail.type === "madness" ? 1.95 : 1.55,
                    intensity: detail.intensity ?? 1,
                };
            } else if (detail.type === "scene_transition") {
                activePulse = { kind: "scene_transition", age: 0, duration: 0.55, intensity: detail.intensity ?? 1 };
            }
        },
        onFrame(frame: ThemeFxEngine.FrameState): void {
            if (managedCanvas === null) {
                return;
            }
            const ctx = managedCanvas.ctx;
            const night = settings.tomeTone === "night";

            let critBoost = 0;
            let dreadBoost = 0;
            if (activePulse !== null) {
                activePulse.age += frame.delta;
                if (activePulse.age >= activePulse.duration) {
                    activePulse = null;
                } else {
                    const bell = Math.sin(clamp(activePulse.age / activePulse.duration, 0, 1) * Math.PI);
                    if (activePulse.kind === "critical_success") critBoost = bell * activePulse.intensity;
                    else if (activePulse.kind === "san_loss" || activePulse.kind === "madness") {
                        dreadBoost = bell * (activePulse.kind === "madness" ? 1.15 : 0.8);
                    }
                }
            }

            ctx.clearRect(0, 0, frame.viewport.width, frame.viewport.height);
            if (!frame.simplified) {
                Illuminations.drawBackdrop(ctx, frame, night, settings.candlelight, critBoost, dreadBoost);
            }
            drawCandlelight(ctx, frame, night);
            drawMotesAndFlakes(ctx, frame, night);
            drawTrailSparks(ctx, frame, night);
            drawRipples(ctx, frame, night);
            drawSceneTransition(ctx, frame, night);
        },
    };

    ThemeFxEngine.register(runtime);
}
