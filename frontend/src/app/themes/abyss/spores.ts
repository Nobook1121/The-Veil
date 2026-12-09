/**
 * 「深渊帷幕」主题 · 浮游光尘、上升深海气泡与水下光柱（高级版精修 + 精简模式双态）
 */
namespace AbyssTheme {
    interface Spore {
        x: number;
        y: number;
        vx: number;
        vy: number;
        radius: number;
        rise: number;
        sway: number;
        phase: number;
        tone: number;
        alpha: number;
        depth: number;
    }

    interface Bubble {
        x: number;
        y: number;
        radius: number;
        rise: number;
        wobble: number;
        phase: number;
        alpha: number;
    }

    let sprites: HTMLCanvasElement[] = [];
    let bubbleSprite: HTMLCanvasElement | null = null;
    let crownSprite: HTMLCanvasElement | null = null;
    let beamStrips: HTMLCanvasElement[] = [];
    let beamAssetsAttempted = false;
    let spores: Spore[] = [];
    let dust: Spore[] = [];
    let bubbles: Bubble[] = [];
    let viewWidth = 0;
    let viewHeight = 0;

    function ensureBeamAssets(): void {
        if (beamAssetsAttempted) return;
        beamAssetsAttempted = true;

        const crownSize = 256;
        const half = crownSize * 0.5;
        const crownCanvas = document.createElement("canvas");
        crownCanvas.width = crownSize;
        crownCanvas.height = crownSize;
        const cctx = crownCanvas.getContext("2d");
        if (cctx !== null) {
            const crown = cctx.createRadialGradient(half, half, 0, half, half, half);
            crown.addColorStop(0, rgba(BONE, 0.08));
            crown.addColorStop(0.42, rgba(BRASS, 0.032));
            crown.addColorStop(0.75, rgba(PLUM, 0.015));
            crown.addColorStop(1, rgba(BRASS, 0));
            cctx.fillStyle = crown;
            cctx.fillRect(0, 0, crownSize, crownSize);
            crownSprite = crownCanvas;
        }

        const specs = [
            { color: BONE, topAlpha: 0.028 },
            { color: BRASS, topAlpha: 0.028 },
            { color: PLUM, topAlpha: 0.024 },
        ];
        beamStrips = [];
        for (const spec of specs) {
            const strip = document.createElement("canvas");
            strip.width = 4;
            strip.height = 256;
            const sctx = strip.getContext("2d");
            if (sctx === null) continue;
            const fade = sctx.createLinearGradient(0, 0, 0, 256);
            fade.addColorStop(0, rgba(spec.color, spec.topAlpha));
            fade.addColorStop(0.55, rgba(spec.color, 0.008));
            fade.addColorStop(1, rgba(spec.color, 0));
            sctx.fillStyle = fade;
            sctx.fillRect(0, 0, 4, 256);
            beamStrips.push(strip);
        }
    }

    function ensureBubbleSprite(): HTMLCanvasElement | null {
        if (bubbleSprite !== null) {
            return bubbleSprite;
        }
        const size = 48;
        const canvas = document.createElement("canvas");
        canvas.width = size;
        canvas.height = size;
        const ctx = canvas.getContext("2d");
        if (ctx === null) return null;
        const c = size * 0.5;
        const r = size * 0.42;

        const fill = ctx.createRadialGradient(c - r * 0.28, c - r * 0.28, r * 0.06, c, c, r);
        fill.addColorStop(0, "rgba(244, 234, 212, 0.26)");
        fill.addColorStop(0.55, "rgba(199, 162, 92, 0.04)");
        fill.addColorStop(0.88, "rgba(220, 206, 178, 0.22)");
        fill.addColorStop(1, "rgba(220, 206, 178, 0)");
        ctx.fillStyle = fill;
        ctx.beginPath();
        ctx.arc(c, c, r, 0, TAU);
        ctx.fill();

        ctx.strokeStyle = rgba(BONE, 0.52);
        ctx.lineWidth = 1.1;
        ctx.beginPath();
        ctx.arc(c, c, r * 0.92, 0, TAU);
        ctx.stroke();

        // 上方弯月反光
        ctx.strokeStyle = "rgba(255, 248, 232, 0.85)";
        ctx.lineWidth = 1.6;
        ctx.lineCap = "round";
        ctx.beginPath();
        ctx.arc(c, c, r * 0.66, Math.PI * 1.12, Math.PI * 1.48);
        ctx.stroke();

        bubbleSprite = canvas;
        return canvas;
    }

    function ensureSprites(simplified: boolean): void {
        sprites = simplified
            ? [
                ThemeFxEngine.getGlowSprite(BONE, 48, true),
                ThemeFxEngine.getGlowSprite(BRASS, 48, true),
                ThemeFxEngine.getGlowSprite(ABYSS_TEAL, 48, true),
            ]
            : [
                glowSprite(BONE, 64),
                glowSprite(BRASS, 64),
                glowSprite(PLUM, 64),
                glowSprite(OXBLOOD, 48),
            ];
    }

    function makeClassicSpore(deep: boolean): Spore {
        const roll = Math.random();
        const tone = roll < 0.36 ? 0 : roll < 0.72 ? 1 : roll < 0.91 ? 2 : 3;
        return {
            x: Math.random() * Math.max(1, viewWidth),
            y: Math.random() * Math.max(1, viewHeight),
            vx: 0,
            vy: 0,
            radius: deep ? randomBetween(28, 68) : randomBetween(3.2, 10.5),
            rise: deep ? randomBetween(4, 11) : randomBetween(10, 28),
            sway: randomBetween(6, 22),
            phase: randomBetween(0, TAU),
            tone,
            alpha: deep ? randomBetween(0.022, 0.044) : randomBetween(0.11, 0.32),
            depth: randomBetween(0.3, 1),
        };
    }

    function makeBubble(rand: () => number): Bubble {
        const flank = rand() < 0.72;
        const x = flank
            ? (rand() < 0.5 ? rand() * viewWidth * 0.3 : viewWidth * (0.7 + rand() * 0.3))
            : rand() * viewWidth;
        return {
            x,
            y: rand() * viewHeight,
            radius: 2.2 + rand() * 5.8,
            rise: 16 + rand() * 34,
            wobble: 5 + rand() * 14,
            phase: rand() * TAU,
            alpha: 0.14 + rand() * 0.24,
        };
    }

    function rebuild(viewport: Viewport, mode: ThemeFxEngine.PerformanceMode, simplified: boolean): void {
        ensureSprites(simplified);
        viewWidth = viewport.width;
        viewHeight = viewport.height;
        spores = [];
        dust = [];
        bubbles = [];

        if (!simplified) {
            ensureBubbleSprite();
            const narrow = viewport.width < 760;
            const count = mode === "high" ? (narrow ? 38 : 76) : (narrow ? 30 : 58);
            for (let i = 0; i < count; i += 1) spores.push(makeClassicSpore(false));
            for (let i = 0; i < (narrow ? 10 : 16); i += 1) dust.push(makeClassicSpore(true));
            const rand = createSessionRandom(0xb0b1);
            const bubbleCount = mode === "high" ? (narrow ? 12 : 24) : (narrow ? 9 : 16);
            for (let i = 0; i < bubbleCount; i += 1) bubbles.push(makeBubble(rand));
            return;
        }

        const narrow = viewport.width < 760;
        const count = mode === "high" ? (narrow ? 22 : 38) : (narrow ? 16 : 26);
        const rand = createSessionRandom(0x5b07);
        for (let i = 0; i < count; i += 1) {
            spores.push({
                x: rand() * viewWidth,
                y: rand() * viewHeight,
                vx: 0,
                vy: 0,
                radius: 2.2 + rand() * 5.2,
                rise: 5 + rand() * 14,
                sway: 4 + rand() * 12,
                phase: rand() * TAU,
                tone: Math.floor(rand() * 3),
                alpha: 0.08 + rand() * 0.2,
                depth: 0.35 + rand() * 0.65,
            });
        }
    }

    function drawClassicBeams(scene: Scene): void {
        const ctx = scene.ctx;
        const width = scene.viewport.width;
        const height = scene.viewport.height;
        const t = scene.time;

        ensureBeamAssets();
        if (crownSprite !== null) {
            const rCrown = height * 0.82;
            ctx.save();
            ctx.beginPath();
            ctx.rect(0, 0, width, height * 0.84);
            ctx.clip();
            ctx.globalAlpha = clamp(scene.intensity, 0, 1);
            ctx.drawImage(crownSprite, width * 0.5 - rCrown, -height * 0.08 - rCrown, rCrown * 2, rCrown * 2);
            ctx.restore();
        }

        const LAYERS = 4;
        const anchors = [0.16, 0.37, 0.61, 0.82];
        for (let i = 0; i < anchors.length; i += 1) {
            const baseAnchor = anchors[i] ?? 0.5;
            const sway = Math.sin(t * 0.16 + i * 1.85) * 0.04;
            const top = (baseAnchor + sway) * width;
            // 从上方穹顶呈自然扇形散射
            const tilt = (baseAnchor - 0.5) * width * 0.34;
            const topHalf = width * 0.022;
            const bottomHalf = width * 0.092;
            const stripIdx = i === 1 ? 1 : i === 2 ? 2 : 0;
            const strip = beamStrips[stripIdx] ?? beamStrips[0];
            if (!strip) continue;
            const breathe = 0.72 + 0.28 * Math.sin(t * 0.45 + i * 1.3) + tideLight(t) * 0.22;
            const beamAlpha = clamp(scene.intensity * breathe, 0, 1);
            for (let layer = 1; layer <= LAYERS; layer += 1) {
                const k = layer / LAYERS;
                const x1 = top - topHalf * k;
                const x2 = top + topHalf * k;
                const x3 = top + tilt + bottomHalf * k;
                const x4 = top + tilt - bottomHalf * k;
                const minX = Math.min(x1, x4);
                const maxX = Math.max(x2, x3);
                ctx.save();
                ctx.beginPath();
                ctx.moveTo(x1, 0);
                ctx.lineTo(x2, 0);
                ctx.lineTo(x3, height);
                ctx.lineTo(x4, height);
                ctx.closePath();
                ctx.clip();
                ctx.globalAlpha = beamAlpha;
                ctx.drawImage(strip, minX, 0, Math.max(1, maxX - minX), height);
                ctx.restore();
            }
        }
    }

    function paintClassicList(ctx: CanvasRenderingContext2D, list: Spore[], scene: Scene, interactive: boolean): void {
        const dt = scene.delta;
        const t = scene.time;
        const hasPtr = interactive && scene.pointer.inside;
        const ptrX = scene.pointer.clientX;
        const ptrY = scene.pointer.clientY;

        for (const spore of list) {
            if (hasPtr) {
                const dx = spore.x - ptrX;
                const dy = spore.y - ptrY;
                const distSq = dx * dx + dy * dy;
                if (distSq > 9 && distSq < 155 * 155) {
                    const dist = Math.sqrt(distSq);
                    const push = (1 - dist / 155) * 58 * dt * spore.depth;
                    // 轻微切向涡流 + 径向排开，模拟深水拨动
                    spore.vx += ((dx / dist) * 0.82 - (dy / dist) * 0.25) * push;
                    spore.vy += ((dy / dist) * 0.82 + (dx / dist) * 0.25) * push;
                }
            }
            spore.vx *= Math.pow(0.16, dt);
            spore.vy *= Math.pow(0.16, dt);
            spore.x += (spore.vx + Math.sin(t * 0.48 + spore.phase) * spore.sway * 0.45 * spore.depth) * dt;
            spore.y += (spore.vy - spore.rise * (0.65 + 0.35 * spore.depth)) * dt;

            if (spore.y < -spore.radius * 2 - 12) {
                spore.y = viewHeight + spore.radius + 16;
                spore.x = Math.random() * viewWidth;
                spore.vx = 0;
                spore.vy = 0;
            }
            if (spore.x < -spore.radius * 2 - 20) spore.x = viewWidth + spore.radius + 16;
            else if (spore.x > viewWidth + spore.radius * 2 + 20) spore.x = -spore.radius - 16;

            const x = spore.x + scene.pointer.x * 11 * spore.depth;
            const y = spore.y;
            const twinkle = 0.56 + 0.44 * Math.sin(t * 1.75 + spore.phase * 2.8);
            const alpha = clamp(spore.alpha * twinkle * scene.intensity, 0, 0.85);
            const size = spore.radius * (0.94 + 0.1 * Math.sin(t * 0.95 + spore.phase));
            const sprite = sprites[spore.tone] ?? sprites[0];
            if (!sprite) continue;
            ctx.globalAlpha = alpha;
            ctx.drawImage(sprite, x - size, y - size, size * 2, size * 2);
        }
    }

    function paintBubbles(ctx: CanvasRenderingContext2D, scene: Scene): void {
        if (bubbles.length === 0 || bubbleSprite === null) return;
        const t = scene.time;
        const dt = scene.delta;
        ctx.save();
        ctx.globalCompositeOperation = "screen";
        for (const b of bubbles) {
            b.y -= b.rise * dt;
            if (b.y < -20) {
                b.y = viewHeight + 18;
                b.x = Math.random() < 0.72
                    ? (Math.random() < 0.5 ? Math.random() * viewWidth * 0.3 : viewWidth * (0.7 + Math.random() * 0.3))
                    : Math.random() * viewWidth;
            }
            const wx = b.x + Math.sin(t * 1.35 + b.phase) * b.wobble + scene.pointer.x * 7;
            const squash = 1 + Math.sin(t * 3.2 + b.phase) * 0.08;
            const fadeTop = smoothRange(b.y, 0, viewHeight * 0.14);
            const fadeBottom = smoothRange(viewHeight - b.y, 0, viewHeight * 0.08);
            ctx.globalAlpha = clamp(b.alpha * fadeTop * fadeBottom * scene.intensity, 0, 0.45);
            const rx = b.radius * squash;
            const ry = b.radius / squash;
            ctx.drawImage(bubbleSprite, wx - rx, b.y - ry, rx * 2, ry * 2);
        }
        ctx.restore();
    }

    function smoothRange(value: number, edge0: number, edge1: number): number {
        const x = clamp((value - edge0) / Math.max(1, edge1 - edge0), 0, 1);
        return x * x * (3 - 2 * x);
    }

    function draw(scene: Scene): void {
        if (scene.intensity <= 0.004) return;
        const ctx = scene.ctx;
        ctx.save();
        ctx.globalCompositeOperation = "lighter";

        if (!scene.simplified) {
            drawClassicBeams(scene);
            paintClassicList(ctx, dust, scene, false);
            paintClassicList(ctx, spores, scene, true);
            ctx.restore();
            paintBubbles(ctx, scene);
            return;
        }

        const t = scene.time;
        const dt = scene.delta;
        const hasPtr = scene.pointer.inside;
        const ptrX = scene.pointer.clientX;
        const ptrY = scene.pointer.clientY;
        for (const s of spores) {
            if (hasPtr) {
                const dx = s.x - ptrX;
                const dy = s.y - ptrY;
                const distSq = dx * dx + dy * dy;
                if (distSq > 4 && distSq < 135 * 135) {
                    const dist = Math.sqrt(distSq);
                    const push = (1 - dist / 135) * 42 * dt;
                    s.vx += (dx / dist) * push;
                    s.vy += (dy / dist) * push;
                }
            }
            s.vx *= Math.pow(0.18, dt);
            s.vy *= Math.pow(0.18, dt);
            s.x += (s.vx + Math.sin(t * 0.42 + s.phase) * s.sway * 0.35) * dt;
            s.y += (s.vy - s.rise) * dt;
            if (s.y < -20) { s.y = viewHeight + 18; s.x = Math.random() * viewWidth; }
            if (s.x < -24) s.x = viewWidth + 20;
            else if (s.x > viewWidth + 24) s.x = -20;

            const twinkle = 0.56 + 0.44 * Math.sin(t * 1.35 + s.phase * 2.1);
            const sprite = sprites[s.tone] ?? sprites[0];
            if (!sprite) continue;
            const size = s.radius * 2.2;
            ctx.globalAlpha = clamp(s.alpha * twinkle * scene.intensity, 0, 0.55);
            ctx.drawImage(sprite, s.x - size, s.y - size, size * 2, size * 2);
        }
        ctx.restore();
    }

    function dispose(): void {
        spores = [];
        dust = [];
        bubbles = [];
        ThemeFxEngine.disposeCanvas2D(bubbleSprite);
        ThemeFxEngine.disposeCanvas2D(crownSprite);
        for (const strip of beamStrips) {
            ThemeFxEngine.disposeCanvas2D(strip);
        }
        bubbleSprite = null;
        crownSprite = null;
        beamStrips = [];
        beamAssetsAttempted = false;
    }

    export const Spores: CanvasLayerApi = { rebuild, draw, dispose };
}
