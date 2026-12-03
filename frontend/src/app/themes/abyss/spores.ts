/**
 * 「深渊帷幕」主题 · 浮游光尘与水下光柱（原版完整 + 精简模式双态）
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

    let sprites: HTMLCanvasElement[] = [];
    let spores: Spore[] = [];
    let dust: Spore[] = [];
    let viewWidth = 0;
    let viewHeight = 0;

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
            ];
    }

    function makeClassicSpore(deep: boolean): Spore {
        return {
            x: Math.random(),
            y: Math.random(),
            vx: 0,
            vy: 0,
            radius: deep ? randomBetween(26, 64) : randomBetween(3.5, 11),
            rise: deep ? randomBetween(0.004, 0.012) : randomBetween(0.012, 0.035),
            sway: randomBetween(0.6, 2.4),
            phase: randomBetween(0, TAU),
            tone: randomInt(0, 2),
            alpha: deep ? randomBetween(0.022, 0.042) : randomBetween(0.1, 0.3),
            depth: randomBetween(0.3, 1),
        };
    }

    function rebuild(viewport: Viewport, mode: ThemeFxEngine.PerformanceMode, simplified: boolean): void {
        ensureSprites(simplified);
        viewWidth = viewport.width;
        viewHeight = viewport.height;
        spores = [];
        dust = [];

        if (!simplified) {
            const count = viewport.width < 720 ? 34 : 68;
            for (let i = 0; i < count; i += 1) spores.push(makeClassicSpore(false));
            for (let i = 0; i < 14; i += 1) dust.push(makeClassicSpore(true));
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

        const crown = ctx.createRadialGradient(width * 0.5, -height * 0.1, 0, width * 0.5, -height * 0.1, height * 0.78);
        crown.addColorStop(0, rgba(BONE, 0.075 * scene.intensity));
        crown.addColorStop(0.44, rgba(BRASS, 0.028 * scene.intensity));
        crown.addColorStop(1, rgba(BRASS, 0));
        ctx.fillStyle = crown;
        ctx.fillRect(0, 0, width, height * 0.8);

        const LAYERS = 5;
        for (let i = 0; i < 4; i += 1) {
            const sway = Math.sin(t * 0.17 + i * 1.9) * 0.045;
            const anchor = 0.16 + i * 0.23 + sway;
            const tilt = (i % 2 === 0 ? -1 : 1) * width * 0.05;
            const topHalf = width * 0.024;
            const bottomHalf = width * 0.085;
            const color = i === 1 ? BRASS : BONE;
            const top = anchor * width;
            const breathe = 0.78 + tideLight(scene.time) * 0.44;
            const fade = ctx.createLinearGradient(top, 0, top + tilt, height);
            fade.addColorStop(0, rgba(color, 0.03 * scene.intensity * breathe));
            fade.addColorStop(0.55, rgba(color, 0.008 * scene.intensity * breathe));
            fade.addColorStop(1, rgba(color, 0));
            ctx.fillStyle = fade;
            for (let layer = 1; layer <= LAYERS; layer += 1) {
                const k = layer / LAYERS;
                ctx.beginPath();
                ctx.moveTo(top - topHalf * k, 0);
                ctx.lineTo(top + topHalf * k, 0);
                ctx.lineTo(top + tilt + bottomHalf * k, height);
                ctx.lineTo(top + tilt - bottomHalf * k, height);
                ctx.closePath();
                ctx.fill();
            }
        }
    }

    function paintClassicList(ctx: CanvasRenderingContext2D, list: Spore[], scene: Scene): void {
        const width = scene.viewport.width;
        const height = scene.viewport.height;
        for (const spore of list) {
            spore.y -= spore.rise * scene.delta;
            if (spore.y < -0.06) {
                spore.y = 1.06;
                spore.x = Math.random();
            }
            const swayX = Math.sin(scene.time * 0.5 + spore.phase) * spore.sway * 12 * spore.depth;
            const x = spore.x * width + swayX + scene.pointer.x * 10 * spore.depth;
            const y = spore.y * height;
            const twinkle = 0.62 + 0.38 * Math.sin(scene.time * 1.8 + spore.phase * 3);
            const alpha = clamp(spore.alpha * twinkle * scene.intensity, 0, 1);
            const size = spore.radius * (1 + 0.06 * Math.sin(scene.time * 0.9 + spore.phase));
            const sprite = sprites[spore.tone] ?? sprites[0];
            if (!sprite) continue;
            ctx.globalAlpha = alpha;
            ctx.drawImage(sprite, x - size, y - size, size * 2, size * 2);
        }
    }

    function draw(scene: Scene): void {
        if (scene.intensity <= 0.004) return;
        const ctx = scene.ctx;
        ctx.save();
        ctx.globalCompositeOperation = "lighter";

        if (!scene.simplified) {
            drawClassicBeams(scene);
            paintClassicList(ctx, dust, scene);
            paintClassicList(ctx, spores, scene);
            ctx.restore();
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
    }

    export const Spores: CanvasLayerApi = { rebuild, draw, dispose };
}
