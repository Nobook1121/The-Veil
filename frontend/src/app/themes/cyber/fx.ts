/**
 * 「赛博档案」主题 · 指针交互、光学粒子图集与设置同步
 *
 * 性能与架构要点：
 * - 指针拖尾与点击涟漪全部走预烘焙 Hex Glyph Atlas，rAF 零 fillText；
 * - 屏幕四角取景框与指针锁定框均在主题激活时懒创建，切换走或切入 static 时彻底移除；
 * - 一次性离屏烘焙静态终端颗粒纹理（零 SVG 滤镜）。
 */
namespace CyberTheme {
    export type RainCharset = "katakana" | "symbols" | "hex" | "binary" | "mixed";

    export interface FxSettings {
        simplified: boolean;
        performanceMode: ThemeFxEngine.PerformanceMode;
        enabled: boolean;
        intensity: number;
        rainDensity: number;
        rainSpeed: number;
        charset: RainCharset;
        reticle: boolean;
    }

    interface TrailParticle {
        x: number;
        y: number;
        vx: number;
        vy: number;
        scale: number;
        life: number;
        maxLife: number;
        glyph: string;
        warm: boolean;
    }

    interface Ripple {
        x: number;
        y: number;
        progress: number;
        glyphs: Array<{ angle: number; distance: number; glyph: string }>;
    }

    const DEFAULT_SETTINGS: FxSettings = {
        simplified: false,
        performanceMode: "balanced",
        enabled: true,
        intensity: 0.68,
        rainDensity: 0.8,
        rainSpeed: 1,
        charset: "mixed",
        reticle: true,
    };

    const CHARSETS: RainCharset[] = ["katakana", "symbols", "hex", "binary", "mixed"];
    const MAX_PARTICLES = 42;
    const HEX_CHARS = "0123456789ABCDEF";

    let settings: FxSettings = { ...DEFAULT_SETTINGS };
    let reticleElement: HTMLElement | null = null;
    let reticleLabel: HTMLElement | null = null;
    let frameElement: HTMLElement | null = null;
    let reticleX = 0;
    let reticleY = 0;
    let reticleTargetX = 0;
    let reticleTargetY = 0;
    let reticleVisible = false;
    let lastLabelUpdate = 0;
    let lastMoveX = 0;
    let lastMoveY = 0;
    let hasMoveOrigin = false;
    let lastActivityAt = 0;
    let particles: TrailParticle[] = [];
    let ripples: Ripple[] = [];

    let phosphorHexAtlas: ThemeFxEngine.GlyphAtlas | null = null;
    let amberHexAtlas: ThemeFxEngine.GlyphAtlas | null = null;

    function ensureHexAtlases(): void {
        if (phosphorHexAtlas !== null && amberHexAtlas !== null) {
            return;
        }
        const fontFamily = '"Share Tech Mono", "Cascadia Mono", monospace';
        phosphorHexAtlas = ThemeFxEngine.createGlyphAtlas({
            glyphs: HEX_CHARS,
            fontSize: 11,
            fontFamily,
            color: rgba(PHOSPHOR, 1),
            ratio: 2,
        });
        amberHexAtlas = ThemeFxEngine.createGlyphAtlas({
            glyphs: HEX_CHARS,
            fontSize: 11,
            fontFamily,
            color: rgba(AMBER, 1),
            ratio: 2,
        });
    }

    function disposeHexAtlases(): void {
        phosphorHexAtlas?.dispose();
        amberHexAtlas?.dispose();
        phosphorHexAtlas = null;
        amberHexAtlas = null;
    }

    function clampSetting(value: unknown, min: number, max: number, fallback: number): number {
        const parsed = typeof value === "number" ? value : Number(value);
        return Number.isFinite(parsed) ? clamp(parsed, min, max) : fallback;
    }

    function syncFromValues(values: ThemeRegistry.ThemeValues): void {
        const charset = typeof values.charset === "string" && CHARSETS.includes(values.charset as RainCharset)
            ? (values.charset as RainCharset)
            : DEFAULT_SETTINGS.charset;
        settings = {
            simplified: typeof values.simplified === "boolean" ? values.simplified : DEFAULT_SETTINGS.simplified,
            performanceMode: ThemeFxEngine.normalizePerformanceMode(values.performanceMode, "balanced"),
            enabled: typeof values.enabled === "boolean" ? values.enabled : DEFAULT_SETTINGS.enabled,
            intensity: clampSetting(values.intensity, 0.2, 1, DEFAULT_SETTINGS.intensity),
            rainDensity: clampSetting(values.rainDensity, 0.3, 1, DEFAULT_SETTINGS.rainDensity),
            rainSpeed: clampSetting(values.rainSpeed, 0.5, 2, DEFAULT_SETTINGS.rainSpeed),
            charset,
            reticle: typeof values.reticle === "boolean" ? values.reticle : DEFAULT_SETTINGS.reticle,
        };
        applyCssVars();
    }

    function applyCssVars(): void {
        const body = document.body;
        if (body === null) {
            return;
        }
        const off = !settings.enabled || settings.performanceMode === "static";
        if (body.classList.contains("cyber-fx-off") !== !settings.enabled) {
            body.classList.toggle("cyber-fx-off", !settings.enabled);
        }
        const scanAlpha = settings.simplified
            ? (0.06 + settings.intensity * 0.1).toFixed(3)
            : (0.10 + settings.intensity * 0.16).toFixed(3);
        const glowAlpha = settings.simplified
            ? (0.24 + settings.intensity * 0.34).toFixed(3)
            : (0.18 + settings.intensity * 0.34).toFixed(3);
        body.style.setProperty("--theme-cyber-scanline-alpha", scanAlpha);
        body.style.setProperty("--theme-cyber-glow-alpha", glowAlpha);
        body.style.setProperty(
            "--theme-cyber-grain",
            ThemeFxEngine.bakedNoiseCssUrl({
                key: "cyber-optical-grain-v1",
                size: 128,
                tint: { r: 120, g: 224, b: 198 },
                alpha: 0.055,
                fiber: 0,
                seed: 0x5c3a,
            }),
        );
        if (!settings.reticle || off) {
            hideReticle();
        }
    }

    function mountDom(host: ThemeFxEngine.HostContext): void {
        unmountDom();
        ensureHexAtlases();

        const frame = document.createElement("div");
        frame.className = "theme-cyber-frame";
        frame.setAttribute("aria-hidden", "true");
        frame.innerHTML = host.simplified
            ? [
                '<span class="cyber-frame-corner tl"></span>',
                '<span class="cyber-frame-corner tr"></span>',
                '<span class="cyber-frame-corner bl"></span>',
                '<span class="cyber-frame-corner br"></span>',
            ].join("")
            : [
                '<span class="cyber-frame-corner tl"></span>',
                '<span class="cyber-frame-corner tr"></span>',
                '<span class="cyber-frame-corner bl"></span>',
                '<span class="cyber-frame-corner br"></span>',
                '<span class="cyber-frame-telemetry top"><i class="cyber-rec-dot"></i>REC // ARCHIVE_07 · OPTICAL BUS</span>',
                '<span class="cyber-frame-telemetry bottom">SEC-LVL 04 // STREAM ENCRYPTED</span>',
            ].join("");
        document.body.appendChild(frame);
        frameElement = host.trackElement(frame);

        const reticle = document.createElement("div");
        reticle.className = "theme-cyber-reticle";
        reticle.setAttribute("aria-hidden", "true");
        reticle.innerHTML = host.simplified
            ? [
                '<span class="cyber-reticle-corner tl"></span>',
                '<span class="cyber-reticle-corner tr"></span>',
                '<span class="cyber-reticle-corner bl"></span>',
                '<span class="cyber-reticle-corner br"></span>',
                '<span class="cyber-reticle-dot"></span>',
                '<span class="cyber-reticle-label">OPTIC // 0000.0000</span>',
            ].join("")
            : [
                '<span class="cyber-reticle-ring"></span>',
                '<span class="cyber-reticle-axis h"></span>',
                '<span class="cyber-reticle-axis v"></span>',
                '<span class="cyber-reticle-corner tl"></span>',
                '<span class="cyber-reticle-corner tr"></span>',
                '<span class="cyber-reticle-corner bl"></span>',
                '<span class="cyber-reticle-corner br"></span>',
                '<span class="cyber-reticle-dot"></span>',
                '<span class="cyber-reticle-label">OPTIC // 0000.0000</span>',
            ].join("");
        document.body.appendChild(reticle);
        reticleElement = host.trackElement(reticle);
        reticleLabel = reticle.querySelector<HTMLElement>(".cyber-reticle-label");
    }

    const pulseTimers = new Map<string, number>();

    function clearPulseTimers(): void {
        for (const timerId of pulseTimers.values()) {
            window.clearTimeout(timerId);
        }
        pulseTimers.clear();
    }

    function unmountDom(): void {
        clearPulseTimers();
        hideReticle();
        reticleElement?.remove();
        frameElement?.remove();
        reticleElement = null;
        reticleLabel = null;
        frameElement = null;
        particles = [];
        ripples = [];
        hasMoveOrigin = false;
        disposeHexAtlases();
    }

    function hideReticle(): void {
        reticleVisible = false;
        if (reticleElement !== null) {
            reticleElement.classList.remove("is-visible", "is-locking");
        }
    }

    function ensureReticle(): void {
        if (!settings.reticle || !settings.enabled || !isThemeActive()) {
            hideReticle();
            return;
        }
        if (reticleElement !== null && !reticleVisible) {
            reticleVisible = true;
            reticleElement.classList.add("is-visible");
        }
    }

    function updateReticle(delta: number, pointer: Pointer): void {
        if (frameElement !== null) {
            const ox = (-pointer.x * 3.5).toFixed(1);
            const oy = (-pointer.y * 2.5).toFixed(1);
            frameElement.style.transform = `translate3d(${ox}px, ${oy}px, 0)`;
        }
        ensureReticle();
        if (!reticleVisible || reticleElement === null) {
            return;
        }
        const settle = 1 - Math.pow(0.0014, delta);
        reticleX = lerp(reticleX, reticleTargetX, clamp(settle, 0, 1));
        reticleY = lerp(reticleY, reticleTargetY, clamp(settle, 0, 1));
        reticleElement.style.transform = `translate3d(${reticleX.toFixed(1)}px, ${reticleY.toFixed(1)}px, 0)`;
        const now = performance.now();
        if (now - lastLabelUpdate > 140 && reticleLabel !== null) {
            lastLabelUpdate = now;
            reticleLabel.textContent = `OPTIC // ${reticleTargetX.toFixed(0).padStart(4, "0")}.${reticleTargetY
                .toFixed(0)
                .padStart(4, "0")}`;
        }
        const idle = now - lastActivityAt > 2600;
        reticleElement.classList.toggle("is-idle", idle);
    }

    function onPointerMove(clientX: number, clientY: number): void {
        lastActivityAt = performance.now();
        reticleTargetX = clientX;
        reticleTargetY = clientY;
        if (!reticleVisible) {
            reticleX = clientX;
            reticleY = clientY;
        }
        if (!settings.reticle || !settings.enabled || !isThemeActive()) {
            return;
        }
        ensureReticle();
        reticleElement?.classList.remove("is-idle");
        spawnTrail(clientX, clientY);
    }

    function onPointerDown(clientX: number, clientY: number): void {
        lastActivityAt = performance.now();
        if (!settings.enabled || !isThemeActive()) {
            return;
        }
        if (settings.reticle && reticleElement !== null) {
            reticleElement.classList.add("is-locking");
            window.setTimeout(() => {
                reticleElement?.classList.remove("is-locking");
            }, 280);
        }
        spawnRipple(clientX, clientY);
    }

    function onPointerLeave(): void {
        hideReticle();
        hasMoveOrigin = false;
    }

    function spawnTrail(x: number, y: number): void {
        const distance = Math.hypot(x - lastMoveX, y - lastMoveY);
        lastMoveX = x;
        lastMoveY = y;
        if (!hasMoveOrigin) {
            hasMoveOrigin = true;
            return;
        }
        if (distance < 18 || particles.length >= MAX_PARTICLES) {
            return;
        }
        particles.push({
            x: x + randomBetween(-4, 4),
            y: y + randomBetween(-4, 4),
            vx: randomBetween(-14, 14),
            vy: randomBetween(8, 26),
            scale: randomBetween(0.75, 1.15),
            life: 0,
            maxLife: randomBetween(0.45, 0.95),
            glyph: hexLabel(1),
            warm: Math.random() < 0.22,
        });
    }

    function spawnRipple(x: number, y: number): void {
        const glyphs: Array<{ angle: number; distance: number; glyph: string }> = [];
        const count = 6;
        for (let i = 0; i < count; i += 1) {
            glyphs.push({
                angle: (i / count) * ThemeFxEngine.TAU + randomBetween(-0.18, 0.18),
                distance: randomBetween(24, 46),
                glyph: hexLabel(1),
            });
        }
        ripples.push({ x, y, progress: 0, glyphs });
        if (ripples.length > 3) {
            ripples.shift();
        }
    }

    function drawParticles(scene: Scene): void {
        if (particles.length === 0 && ripples.length === 0) {
            return;
        }
        ensureHexAtlases();
        if (phosphorHexAtlas === null || amberHexAtlas === null) {
            return;
        }
        const ctx = scene.ctx;
        ctx.save();
        ctx.globalCompositeOperation = "lighter";

        for (let i = particles.length - 1; i >= 0; i -= 1) {
            const p = particles[i];
            if (p === undefined) continue;
            p.life += scene.delta;
            p.x += p.vx * scene.delta;
            p.y += p.vy * scene.delta;
            const fade = 1 - p.life / p.maxLife;
            if (fade <= 0) {
                particles.splice(i, 1);
                continue;
            }
            ctx.globalAlpha = fade * 0.48;
            const atlas = p.warm ? amberHexAtlas : phosphorHexAtlas;
            atlas.draw(ctx, p.glyph, p.x, p.y, p.scale);
        }

        for (let i = ripples.length - 1; i >= 0; i -= 1) {
            const ripple = ripples[i];
            if (ripple === undefined) continue;
            ripple.progress += scene.delta * 1.85;
            if (ripple.progress >= 1) {
                ripples.splice(i, 1);
                continue;
            }
            const eased = easeOutCubic(ripple.progress);
            const fade = 1 - ripple.progress;
            const radius = 26 + eased * (scene.simplified ? 72 : 84);
            ctx.globalAlpha = 1;
            ctx.strokeStyle = rgba(PHOSPHOR, fade * 0.52);
            ctx.lineWidth = 1.2 * fade + 0.35;
            ctx.beginPath();
            ctx.arc(ripple.x, ripple.y, radius, 0, ThemeFxEngine.TAU);
            ctx.stroke();

            if (!scene.simplified) {
                // 高级版：内层旋转六边形光学锁定环 + 中心瞬闪
                const hexR = 14 + eased * 54;
                ctx.beginPath();
                for (let k = 0; k <= 6; k += 1) {
                    const a = eased * 0.7 + (k / 6) * ThemeFxEngine.TAU;
                    const hx = ripple.x + Math.cos(a) * hexR;
                    const hy = ripple.y + Math.sin(a) * hexR;
                    if (k === 0) ctx.moveTo(hx, hy); else ctx.lineTo(hx, hy);
                }
                ctx.closePath();
                ctx.strokeStyle = rgba(AMBER, fade * 0.44);
                ctx.lineWidth = 0.9;
                ctx.stroke();

                if (ripple.progress < 0.35) {
                    drawGlow(ctx, PHOSPHOR, ripple.x, ripple.y, 26, (1 - ripple.progress / 0.35) * 0.28);
                }
            }

            for (const item of ripple.glyphs) {
                const dist = 16 + item.distance * eased;
                const gx = ripple.x + Math.cos(item.angle) * dist;
                const gy = ripple.y + Math.sin(item.angle) * dist;
                ctx.globalAlpha = fade * 0.58;
                const atlas = item.glyph.charCodeAt(0) % 3 === 0 ? amberHexAtlas : phosphorHexAtlas;
                atlas.draw(ctx, item.glyph, gx, gy, 0.94);
            }
        }
        ctx.restore();
    }

    function schedulePulseClear(cls: string, ms: number): void {
        const prev = pulseTimers.get(cls);
        if (prev !== undefined) {
            window.clearTimeout(prev);
        }
        const timerId = window.setTimeout(() => {
            pulseTimers.delete(cls);
            frameElement?.classList.remove(cls);
        }, ms);
        pulseTimers.set(cls, timerId);
    }

    function pulseFrame(type: ThemeFxEngine.FxEventType): void {
        if (frameElement === null) return;
        if (type === "scene_transition") {
            frameElement.classList.remove("is-scene-pulse");
            void frameElement.offsetWidth;
            frameElement.classList.add("is-scene-pulse");
            schedulePulseClear("is-scene-pulse", 480);
        } else if (type === "critical_success") {
            frameElement.classList.remove("is-crit-pulse");
            void frameElement.offsetWidth;
            frameElement.classList.add("is-crit-pulse");
            schedulePulseClear("is-crit-pulse", 360);
        } else if (type === "fumble" || type === "san_loss" || type === "madness") {
            frameElement.classList.remove("is-alert-pulse");
            void frameElement.offsetWidth;
            frameElement.classList.add("is-alert-pulse");
            schedulePulseClear("is-alert-pulse", 420);
        }
    }

    export const Fx = {
        syncFromValues,
        mountDom,
        unmountDom,
        settings: (): FxSettings => ({ ...settings }),
        isEnabled: (): boolean => settings.enabled,
        onPointerMove,
        onPointerDown,
        onPointerLeave,
        updateReticle,
        drawParticles,
        pulseFrame,
    };
}
