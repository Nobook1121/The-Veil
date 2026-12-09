/**
 * 「深渊帷幕」主题 · 个人设置同步、离屏纹理、符文图集与点击仪式波纹（高级版 + 精简模式双态）
 *
 * - 一次性离屏烘焙静态铜版画噪声 PNG 写入 `--theme-abyss-grain`（零实时 SVG feTurbulence）；
 * - 背景漂移符文与指针拖尾符文使用单一预烘焙 GlyphAtlas，零逐帧 fillText；
 * - 高级版（simplified = false）：28 枚呼吸漂移符文 + 指针符文拖尾与暖金星屑 + 点击双环黄铜仪式印记波纹；
 * - 精简模式（simplified = true）：保持左右侧退隐 12–16 枚淡符文与克制指针反馈不变。
 */
namespace AbyssTheme {
    export interface FxSettings {
        simplified: boolean;
        performanceMode: ThemeFxEngine.PerformanceMode;
        chatAlpha: number;
        sidebarAlpha: number;
        railAlpha: number;
        trail: boolean;
        trailStrength: number;
        driftRunes: boolean;
        veilAlpha: number;
        veilBlur: number;
        tentacleDensity: number;
        tentacleSize: number;
        tentacleHeight: number;
        tentacleHeightVariance: number;
        swaySpeed: number;
        sigilScale: number;
        trailDensity: number;
    }

    interface DriftRune {
        x: number;
        y: number;
        scale: number;
        glyph: string;
        alpha: number;
        speed: number;
        sway: number;
        phase: number;
        angle: number;
        spin: number;
        lit: boolean;
    }

    interface FxParticle {
        x: number;
        y: number;
        vx: number;
        vy: number;
        scale: number;
        glyph: string;
        age: number;
        life: number;
        alpha: number;
        angle: number;
        spin: number;
        warm: boolean;
        brass: boolean;
    }

    interface SealRipple {
        x: number;
        y: number;
        age: number;
        duration: number;
        rotation: number;
    }

    const RUNES = "ᚠᚢᚦᚨᚱᚲᚷᚹᚺᚾᛁᛃᛇᛈᛉᛊᛏᛒᛖᛗᛚᛜᛞᛟ";
    const DEFAULT_SETTINGS: FxSettings = {
        simplified: false,
        performanceMode: "balanced",
        chatAlpha: 0.6,
        sidebarAlpha: 0.5,
        railAlpha: 0.7,
        trail: true,
        trailStrength: 0.55,
        driftRunes: true,
        veilAlpha: 0.55,
        veilBlur: 10,
        tentacleDensity: 1,
        tentacleSize: 1,
        tentacleHeight: 1,
        tentacleHeightVariance: 0.2,
        swaySpeed: 1,
        sigilScale: 1,
        trailDensity: 0.55,
    };

    let settings: FxSettings = { ...DEFAULT_SETTINGS };
    let viewWidth = 0;
    let viewHeight = 0;
    let isSimplified = false;
    let driftRunes: DriftRune[] = [];
    let particles: FxParticle[] = [];
    let ripples: SealRipple[] = [];
    let lastTrailX = 0;
    let lastTrailY = 0;
    let hasTrailOrigin = false;

    let brassAtlas: ThemeFxEngine.GlyphAtlas | null = null;
    let boneAtlas: ThemeFxEngine.GlyphAtlas | null = null;
    let oxbloodAtlas: ThemeFxEngine.GlyphAtlas | null = null;

    function ensureAtlases(): void {
        if (brassAtlas !== null) {
            return;
        }
        const fontFamily = '"Cinzel", "Noto Serif SC", serif';
        brassAtlas = ThemeFxEngine.createGlyphAtlas({
            glyphs: RUNES,
            fontSize: 16,
            fontFamily,
            fontWeight: "600",
            color: rgba(BRASS, 0.94),
            ratio: 2,
        });
        boneAtlas = ThemeFxEngine.createGlyphAtlas({
            glyphs: RUNES,
            fontSize: 16,
            fontFamily,
            fontWeight: "600",
            color: rgba(BONE, 0.92),
            ratio: 2,
        });
        oxbloodAtlas = ThemeFxEngine.createGlyphAtlas({
            glyphs: RUNES,
            fontSize: 16,
            fontFamily,
            fontWeight: "600",
            color: rgba(OXBLOOD, 0.94),
            ratio: 2,
        });
    }

    function disposeAtlases(): void {
        brassAtlas?.dispose();
        boneAtlas?.dispose();
        oxbloodAtlas?.dispose();
        brassAtlas = null;
        boneAtlas = null;
        oxbloodAtlas = null;
    }

    function clampSetting(value: unknown, min: number, max: number, fallback: number): number {
        const parsed = typeof value === "number" ? value : Number(value);
        return Number.isFinite(parsed) ? clamp(parsed, min, max) : fallback;
    }

    function syncFromValues(values: ThemeRegistry.ThemeValues): void {
        settings = {
            simplified: values.simplified === true,
            performanceMode: ThemeFxEngine.normalizePerformanceMode(values.performanceMode, "balanced"),
            chatAlpha: clampSetting(values.chatAlpha, 0.3, 1, DEFAULT_SETTINGS.chatAlpha),
            sidebarAlpha: clampSetting(values.sidebarAlpha, 0.3, 1, DEFAULT_SETTINGS.sidebarAlpha),
            railAlpha: clampSetting(values.railAlpha, 0.3, 1, DEFAULT_SETTINGS.railAlpha),
            trail: typeof values.trail === "boolean" ? values.trail : DEFAULT_SETTINGS.trail,
            trailStrength: clampSetting(values.trailStrength, 0.15, 1, DEFAULT_SETTINGS.trailStrength),
            driftRunes: typeof values.driftRunes === "boolean" ? values.driftRunes : DEFAULT_SETTINGS.driftRunes,
            veilAlpha: clampSetting(values.veilAlpha, 0.25, 0.95, DEFAULT_SETTINGS.veilAlpha),
            veilBlur: clampSetting(values.veilBlur, 0, 24, DEFAULT_SETTINGS.veilBlur),
            tentacleDensity: clampSetting(values.tentacleDensity, 0.4, 1.4, DEFAULT_SETTINGS.tentacleDensity),
            tentacleSize: clampSetting(values.tentacleSize, 0.7, 1.3, DEFAULT_SETTINGS.tentacleSize),
            tentacleHeight: clampSetting(values.tentacleHeight, 0.6, 1.4, DEFAULT_SETTINGS.tentacleHeight),
            tentacleHeightVariance: clampSetting(
                values.tentacleHeightVariance,
                0,
                0.5,
                DEFAULT_SETTINGS.tentacleHeightVariance,
            ),
            swaySpeed: clampSetting(values.swaySpeed, 0.4, 1.6, DEFAULT_SETTINGS.swaySpeed),
            sigilScale: clampSetting(values.sigilScale, 0.7, 1.3, DEFAULT_SETTINGS.sigilScale),
            trailDensity: clampSetting(values.trailDensity, 0.2, 1.5, DEFAULT_SETTINGS.trailDensity),
        };
        isSimplified = settings.simplified;
        applyCssVars();
    }

    function setOrClearVar(root: HTMLElement, name: string, value: string, isDefault: boolean): void {
        if (isDefault) {
            root.style.removeProperty(name);
        } else {
            root.style.setProperty(name, value);
        }
    }

    function applyCssVars(): void {
        const root = document.body;
        if (root === null) {
            return;
        }
        const chatDefault = Math.abs(settings.chatAlpha - DEFAULT_SETTINGS.chatAlpha) < 0.001;
        const sidebarDefault = Math.abs(settings.sidebarAlpha - DEFAULT_SETTINGS.sidebarAlpha) < 0.001;
        const railDefault = Math.abs(settings.railAlpha - DEFAULT_SETTINGS.railAlpha) < 0.001;
        const veilAlphaDefault = Math.abs(settings.veilAlpha - DEFAULT_SETTINGS.veilAlpha) < 0.001;
        const veilBlurDefault = Math.abs(settings.veilBlur - DEFAULT_SETTINGS.veilBlur) < 0.01;

        const panelAlpha = clamp(settings.chatAlpha + (settings.simplified ? 0.1 : 0.15), 0.35, 1);
        setOrClearVar(root, "--theme-chat-alpha", settings.chatAlpha.toFixed(3), chatDefault);
        setOrClearVar(root, "--theme-chat-panel-alpha", panelAlpha.toFixed(3), chatDefault);
        setOrClearVar(root, "--theme-sidebar-alpha", settings.sidebarAlpha.toFixed(3), sidebarDefault);
        setOrClearVar(root, "--theme-rail-alpha", settings.railAlpha.toFixed(3), railDefault);
        setOrClearVar(root, "--theme-veil-alpha", settings.veilAlpha.toFixed(3), veilAlphaDefault);
        setOrClearVar(root, "--theme-veil-blur", `${Math.round(settings.veilBlur)}px`, veilBlurDefault);
        root.style.setProperty(
            "--theme-abyss-grain",
            ThemeFxEngine.bakedNoiseCssUrl({
                key: "abyss-copperplate-grain-v1",
                size: 160,
                tint: { r: 164, g: 148, b: 122 },
                alpha: 0.085,
                fiber: 0.2,
                seed: 0x1928,
            }),
        );
    }

    function randomRune(): string {
        return RUNES.charAt(Math.floor(Math.random() * RUNES.length)) || "ᚠ";
    }

    function rebuild(
        viewport: Viewport,
        mode: ThemeFxEngine.PerformanceMode,
        simplified: boolean,
    ): void {
        ensureAtlases();
        viewWidth = viewport.width;
        viewHeight = viewport.height;
        isSimplified = simplified;
        const seeded = createSessionRandom(0xda57);
        const narrow = viewport.width < 900;
        const list: DriftRune[] = [];

        if (simplified) {
            const count = mode === "high" ? (narrow ? 10 : 16) : (narrow ? 7 : 12);
            for (let i = 0; i < count; i += 1) {
                const leftSide = i % 2 === 0;
                const x = leftSide
                    ? seeded() * viewWidth * 0.24
                    : viewWidth * (0.76 + seeded() * 0.24);
                list.push({
                    x,
                    y: seeded() * viewHeight,
                    scale: 0.55 + seeded() * 0.55,
                    glyph: RUNES.charAt(Math.floor(seeded() * RUNES.length)) || "ᚠ",
                    alpha: 0.03 + seeded() * 0.065,
                    speed: 3 + seeded() * 8,
                    sway: 4 + seeded() * 10,
                    phase: seeded() * TAU,
                    angle: (seeded() - 0.5) * 0.45,
                    spin: (seeded() - 0.5) * 0.03,
                    lit: false,
                });
            }
        } else {
            const count = narrow ? 16 : 28;
            for (let i = 0; i < count; i += 1) {
                list.push({
                    x: seeded() * viewWidth,
                    y: seeded() * viewHeight,
                    scale: (9 + seeded() * 15) / 16,
                    glyph: RUNES.charAt(Math.floor(seeded() * RUNES.length)) || "ᚠ",
                    alpha: 0.035 + seeded() * 0.1,
                    speed: 3.2 + seeded() * 11.5,
                    sway: 6 + seeded() * 20,
                    phase: seeded() * TAU,
                    angle: (seeded() - 0.5) * 0.5,
                    spin: (seeded() - 0.5) * 0.045,
                    lit: i % 6 === 0,
                });
            }
        }

        driftRunes = list;
        particles = [];
        ripples = [];
        hasTrailOrigin = false;
    }

    function drawAmbient(scene: Scene): void {
        if (!settings.driftRunes || driftRunes.length === 0 || brassAtlas === null || boneAtlas === null) {
            return;
        }
        const ctx = scene.ctx;
        ctx.save();
        if (!scene.simplified) {
            ctx.globalCompositeOperation = "lighter";
        }
        for (const rune of driftRunes) {
            rune.y -= rune.speed * scene.delta;
            rune.x += Math.sin(scene.time * (scene.simplified ? 0.32 : 0.36) + rune.phase)
                * rune.sway
                * scene.delta
                * (scene.simplified ? 0.14 : 0.13);
            rune.angle += rune.spin * scene.delta;
            if (rune.y < -40) {
                rune.y = viewHeight + 30;
                if (!scene.simplified) {
                    rune.x = Math.random() * viewWidth;
                }
            }
            if (!scene.simplified) {
                if (rune.x < -60) rune.x = viewWidth + 40;
                else if (rune.x > viewWidth + 60) rune.x = -40;
            }
            let alpha = rune.alpha * scene.intensity;
            if (!scene.simplified) {
                const cx = (rune.x - viewWidth * 0.5) / Math.max(1, viewWidth * 0.5);
                const cy = (rune.y - viewHeight * 0.46) / Math.max(1, viewHeight * 0.5);
                const centerBias = clamp(Math.hypot(cx, cy) * 0.52, 0, 1);
                const pulse = 0.64 + 0.36 * Math.sin(scene.time * 1.1 + rune.phase * 1.9);
                alpha *= (0.48 + centerBias * 0.52) * pulse;
                if (rune.lit) {
                    drawGlow(ctx, BRASS, rune.x, rune.y, 16 * rune.scale, alpha * 0.48);
                }
            }
            ctx.save();
            ctx.translate(rune.x, rune.y);
            ctx.rotate(rune.angle);
            ctx.globalAlpha = clamp(alpha, 0, scene.simplified ? 0.28 : 1);
            (rune.lit && !scene.simplified ? boneAtlas : brassAtlas).draw(ctx, rune.glyph, 0, 0, rune.scale);
            ctx.restore();
        }
        ctx.restore();
    }

    function spawnParticle(x: number, y: number, burst: boolean, burstAngle?: number): void {
        const maxParticles = isSimplified ? 48 : 96;
        if (!settings.trail || particles.length >= maxParticles) {
            return;
        }
        const strength = settings.trailStrength;
        const angle = burstAngle ?? Math.random() * TAU;
        if (isSimplified) {
            const speed = burst ? 16 + Math.random() * 32 * strength : 3 + Math.random() * 10;
            particles.push({
                x,
                y,
                vx: Math.cos(angle) * speed,
                vy: Math.sin(angle) * speed - (burst ? 0 : 5),
                scale: (burst ? 0.72 : 0.54) + Math.random() * 0.42 * strength,
                glyph: randomRune(),
                age: 0,
                life: (burst ? 0.65 : 0.46) + Math.random() * 0.45,
                alpha: (burst ? 0.26 : 0.12) + 0.24 * strength,
                angle: (Math.random() - 0.5) * 1,
                spin: (Math.random() - 0.5) * 1.8,
                warm: Math.random() < 0.16,
                brass: false,
            });
            return;
        }
        const speed = burst ? 36 + Math.random() * 44 * strength : 4 + Math.random() * 14;
        const ringOffset = burst ? 18 + Math.random() * 14 : 0;
        const roll = Math.random();
        particles.push({
            x: x + Math.cos(angle) * ringOffset,
            y: y + Math.sin(angle) * ringOffset,
            vx: Math.cos(angle) * speed,
            vy: Math.sin(angle) * speed - (burst ? 0 : 7),
            scale: ((burst ? 11 : 9) + Math.random() * 9 * strength) / 16,
            glyph: randomRune(),
            age: 0,
            life: (burst ? 0.82 : 0.54) + Math.random() * 0.52,
            alpha: (burst ? 0.30 : 0.16) + 0.28 * strength,
            angle: burst ? angle + Math.PI * 0.5 : (Math.random() - 0.5) * 1.2,
            spin: (Math.random() - 0.5) * 2.1,
            warm: roll < 0.18,
            brass: roll >= 0.18 && roll < 0.58,
        });
    }

    function onTrailMove(x: number, y: number, pressed: boolean): void {
        if (!settings.trail) {
            hasTrailOrigin = false;
            return;
        }
        if (!hasTrailOrigin) {
            lastTrailX = x;
            lastTrailY = y;
            hasTrailOrigin = true;
            return;
        }
        const dist = Math.hypot(x - lastTrailX, y - lastTrailY);
        const density = settings.trailDensity;
        if (isSimplified) {
            if (dist < (pressed ? 14 : 22) / Math.max(0.4, density)) {
                return;
            }
            lastTrailX = x;
            lastTrailY = y;
            const probability = clamp(0.28 + settings.trailStrength * 0.35 + (density - 0.5) * 0.3, 0, 0.9);
            if (Math.random() < probability) {
                spawnParticle(x, y, false);
            }
            return;
        }
        if (dist < (pressed ? 10 : 16) / Math.max(0.4, density)) {
            return;
        }
        lastTrailX = x;
        lastTrailY = y;
        const count = pressed ? 2 : 1;
        const probability = clamp(0.35 + settings.trailStrength * 0.4 + (density - 0.55) * 0.35, 0, 1);
        for (let i = 0; i < count; i += 1) {
            if (Math.random() < probability) {
                spawnParticle(x, y, false);
            }
        }
    }

    function onPointerDown(x: number, y: number): void {
        if (!settings.trail) {
            return;
        }
        const count = isSimplified
            ? Math.round((4 + settings.trailStrength * 6) * Math.min(1.4, settings.trailDensity + 0.4))
            : Math.round((6 + settings.trailStrength * 7) * Math.min(1.4, settings.trailDensity + 0.35));
        const baseRot = Math.random() * TAU;
        for (let i = 0; i < count; i += 1) {
            const radial = isSimplified ? undefined : baseRot + (i / Math.max(1, count)) * TAU + (Math.random() - 0.5) * 0.22;
            spawnParticle(x, y, true, radial);
        }
        if (!isSimplified) {
            ripples.push({ x, y, age: 0, duration: 0.85, rotation: Math.random() * TAU });
            if (ripples.length > 4) {
                ripples.shift();
            }
        }
    }

    function drawSealRipples(ctx: CanvasRenderingContext2D, scene: Scene): void {
        if (ripples.length === 0) return;
        for (let i = ripples.length - 1; i >= 0; i -= 1) {
            const rp = ripples[i];
            if (rp === undefined) continue;
            rp.age += scene.delta;
            if (rp.age >= rp.duration) {
                ripples.splice(i, 1);
                continue;
            }
            const p = rp.age / rp.duration;
            const eased = easeOutCubic(p);
            const fade = (1 - p) * (1 - p);
            const r = 14 + eased * (56 + settings.trailStrength * 28);

            ctx.save();
            ctx.translate(rp.x, rp.y);
            ctx.rotate(rp.rotation + eased * 0.65);
            ctx.strokeStyle = rgba(BRASS, fade * 0.52 * scene.intensity);
            ctx.lineWidth = 1.4 * (1 - p * 0.5);
            ctx.beginPath();
            ctx.arc(0, 0, r, 0, TAU);
            ctx.stroke();

            ctx.strokeStyle = rgba(BONE, fade * 0.3 * scene.intensity);
            ctx.lineWidth = 0.75;
            ctx.beginPath();
            ctx.arc(0, 0, r * 0.78, 0, TAU);
            ctx.stroke();

            // 四方位小菱刺
            for (let k = 0; k < 4; k += 1) {
                const a = (k / 4) * TAU;
                ctx.beginPath();
                ctx.moveTo(Math.cos(a) * r * 0.84, Math.sin(a) * r * 0.84);
                ctx.lineTo(Math.cos(a) * r * 1.14, Math.sin(a) * r * 1.14);
                ctx.strokeStyle = rgba(BRASS, fade * 0.62 * scene.intensity);
                ctx.lineWidth = 1;
                ctx.stroke();
            }
            ctx.restore();
        }
    }

    function drawPointer(scene: Scene): void {
        if ((particles.length === 0 && ripples.length === 0) || boneAtlas === null || oxbloodAtlas === null || brassAtlas === null) {
            return;
        }
        const ctx = scene.ctx;
        ctx.save();
        ctx.globalCompositeOperation = "lighter";
        if (!scene.simplified) {
            drawSealRipples(ctx, scene);
        }
        for (let i = particles.length - 1; i >= 0; i -= 1) {
            const p = particles[i];
            if (p === undefined) continue;
            p.age += scene.delta;
            if (p.age >= p.life) {
                particles.splice(i, 1);
                continue;
            }
            const fade = 1 - p.age / p.life;
            p.x += p.vx * scene.delta;
            p.y += p.vy * scene.delta;
            p.vx *= scene.simplified ? 0.95 : 0.96;
            p.vy = p.vy * (scene.simplified ? 0.95 : 0.96) - (scene.simplified ? 6 : 8) * scene.delta;
            p.angle += p.spin * scene.delta;

            ctx.save();
            ctx.translate(p.x, p.y);
            ctx.rotate(p.angle);
            ctx.globalAlpha = clamp(p.alpha * fade * scene.intensity, 0, scene.simplified ? 0.7 : 1);
            const atlas = p.warm ? oxbloodAtlas : p.brass ? brassAtlas : boneAtlas;
            atlas.draw(ctx, p.glyph, 0, 0, p.scale * (scene.simplified ? 0.72 + fade * 0.35 : 0.7 + fade * 0.5));
            ctx.restore();
        }
        ctx.restore();
    }

    function dispose(): void {
        driftRunes = [];
        particles = [];
        ripples = [];
        hasTrailOrigin = false;
        disposeAtlases();
    }

    function invalidateGlyphs(): void {
        disposeAtlases();
        ensureAtlases();
    }

    export const AbyssFx = {
        syncFromValues,
        rebuild,
        drawAmbient,
        drawPointer,
        onTrailMove,
        onPointerDown,
        dispose,
        invalidateGlyphs,
        settings: (): FxSettings => ({ ...settings }),
    };
}
