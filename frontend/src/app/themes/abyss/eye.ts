/**
 * 「深渊帷幕」主题 · 注视之眼（高级版雕刻纤维虹膜与真实眼睑闭合 + 精简模式叙事高光）
 *
 * - 高级版（simplified = false）：离屏预烘焙高精纤维虹膜（渊红基质 + 72 道波纹古金肌理 + 锯齿瞳环 +
 *   微刻角膜轮）、真实上下眼睑贝塞尔裁切眨眼（不压扁眼球）、三层 3D 视差注视与细微跳视（micro-saccade）、
 *   雕花黄铜眼眶外弧与两枚深雾远眼；遇 san_loss / madness / fumble 时瞳孔收窄、虹膜暴亮、渊红丝涌动；
 * - 精简模式（simplified = true）：保持平时隐藏、仅在事件时凝聚睁开一瞬不变。
 */
namespace AbyssTheme {
    interface Blinker {
        nextAt: number;
        startAt: number;
        doublePending: boolean;
    }

    interface EyeReveal {
        kind: "fumble" | "san_loss" | "madness";
        age: number;
        duration: number;
        intensity: number;
        peakAlpha: number;
    }

    const BLINK_DURATION = 0.56;
    const mainBlinker: Blinker = { nextAt: randomBetween(7, 14), startAt: -1, doublePending: false };
    const distantBlinkerA: Blinker = { nextAt: randomBetween(16, 30), startAt: -1, doublePending: false };
    const distantBlinkerB: Blinker = { nextAt: randomBetween(24, 42), startAt: -1, doublePending: false };

    let reveal: EyeReveal | null = null;
    let engravedIrisCanvas: HTMLCanvasElement | null = null;
    let engravedIrisSize = 0;
    let classicIrisCanvas: HTMLCanvasElement | null = null;
    let classicIrisSize = 0;
    let socketSprite: HTMLCanvasElement | null = null;
    let socketAttempted = false;
    let scleraSprite: HTMLCanvasElement | null = null;
    let scleraEnergySprite: HTMLCanvasElement | null = null;
    let scleraAttempted = false;
    let simpleIrisSprite: HTMLCanvasElement | null = null;
    let simpleIrisGlowSprite: HTMLCanvasElement | null = null;
    let simpleIrisAttempted = false;

    function dispose(): void {
        reveal = null;
        ThemeFxEngine.disposeCanvas2D(engravedIrisCanvas);
        ThemeFxEngine.disposeCanvas2D(classicIrisCanvas);
        ThemeFxEngine.disposeCanvas2D(socketSprite);
        ThemeFxEngine.disposeCanvas2D(scleraSprite);
        ThemeFxEngine.disposeCanvas2D(scleraEnergySprite);
        ThemeFxEngine.disposeCanvas2D(simpleIrisSprite);
        ThemeFxEngine.disposeCanvas2D(simpleIrisGlowSprite);
        engravedIrisCanvas = null;
        engravedIrisSize = 0;
        classicIrisCanvas = null;
        classicIrisSize = 0;
        socketSprite = null;
        socketAttempted = false;
        scleraSprite = null;
        scleraEnergySprite = null;
        scleraAttempted = false;
        simpleIrisSprite = null;
        simpleIrisGlowSprite = null;
        simpleIrisAttempted = false;
    }

    function ensureSocketSprite(): HTMLCanvasElement | null {
        if (socketAttempted) return socketSprite;
        socketAttempted = true;
        const size = 256;
        const half = size * 0.5;
        const canvas = document.createElement("canvas");
        canvas.width = size;
        canvas.height = size;
        const ctx = canvas.getContext("2d");
        if (ctx === null) return null;
        const grad = ctx.createRadialGradient(half, half, half * (0.25 / 1.48), half, half, half);
        grad.addColorStop(0, "rgba(2, 1, 5, 0.84)");
        grad.addColorStop(0.58, "rgba(4, 3, 9, 0.56)");
        grad.addColorStop(1, "rgba(2, 1, 5, 0)");
        ctx.fillStyle = grad;
        ctx.fillRect(0, 0, size, size);
        socketSprite = canvas;
        return socketSprite;
    }

    function ensureScleraSprites(): { base: HTMLCanvasElement | null; energy: HTMLCanvasElement | null } {
        if (scleraAttempted) return { base: scleraSprite, energy: scleraEnergySprite };
        scleraAttempted = true;
        const size = 256;
        const half = size * 0.5;
        const unit = half / 1.1;

        const base = document.createElement("canvas");
        base.width = size;
        base.height = size;
        const bctx = base.getContext("2d");
        if (bctx !== null) {
            const sclera = bctx.createRadialGradient(
                half - 0.12 * unit,
                half - 0.22 * unit,
                0.12 * unit,
                half,
                half,
                1.02 * unit,
            );
            sclera.addColorStop(0, rgba(BONE, 0.56));
            sclera.addColorStop(0.54, rgba({ r: 142, g: 118, b: 108 }, 0.32));
            sclera.addColorStop(0.84, rgba(OXBLOOD, 0.2));
            sclera.addColorStop(1, "rgba(8, 5, 12, 0.78)");
            bctx.fillStyle = sclera;
            bctx.fillRect(0, 0, size, size);
            scleraSprite = base;
        }

        const rim = document.createElement("canvas");
        rim.width = size;
        rim.height = size;
        const rctx = rim.getContext("2d");
        if (rctx !== null) {
            const grad = rctx.createRadialGradient(
                half - 0.12 * unit,
                half - 0.22 * unit,
                0.12 * unit,
                half,
                half,
                1.02 * unit,
            );
            grad.addColorStop(0, "rgba(0, 0, 0, 0)");
            grad.addColorStop(0.54, rgba(OXBLOOD, 0));
            grad.addColorStop(0.84, rgba(OXBLOOD, 0.12));
            grad.addColorStop(1, "rgba(0, 0, 0, 0)");
            rctx.fillStyle = grad;
            rctx.fillRect(0, 0, size, size);
            scleraEnergySprite = rim;
        }
        return { base: scleraSprite, energy: scleraEnergySprite };
    }

    function ensureSimpleIrisSprites(): { base: HTMLCanvasElement | null; glow: HTMLCanvasElement | null } {
        if (simpleIrisAttempted) return { base: simpleIrisSprite, glow: simpleIrisGlowSprite };
        simpleIrisAttempted = true;
        const size = 128;
        const half = size * 0.5;

        const base = document.createElement("canvas");
        base.width = size;
        base.height = size;
        const bctx = base.getContext("2d");
        if (bctx !== null) {
            const iris = bctx.createRadialGradient(half, half, half * 0.08, half, half, half);
            iris.addColorStop(0, "rgba(4, 2, 6, 0.98)");
            iris.addColorStop(0.55, rgba(OXBLOOD, 0.7));
            iris.addColorStop(0.84, rgba(BRASS, 0.78));
            iris.addColorStop(1, "rgba(4, 2, 6, 0)");
            bctx.fillStyle = iris;
            bctx.fillRect(0, 0, size, size);
            simpleIrisSprite = base;
        }

        const glow = document.createElement("canvas");
        glow.width = size;
        glow.height = size;
        const gctx = glow.getContext("2d");
        if (gctx !== null) {
            const irisGlow = gctx.createRadialGradient(half, half, half * 0.08, half, half, half);
            irisGlow.addColorStop(0, "rgba(4, 2, 6, 0)");
            irisGlow.addColorStop(0.55, rgba(OXBLOOD, 0.25));
            irisGlow.addColorStop(0.84, rgba(BRASS, 0.2));
            irisGlow.addColorStop(1, "rgba(4, 2, 6, 0)");
            gctx.fillStyle = irisGlow;
            gctx.fillRect(0, 0, size, size);
            simpleIrisGlowSprite = glow;
        }
        return { base: simpleIrisSprite, glow: simpleIrisGlowSprite };
    }

    function flare(time: number): number {
        return Math.pow(Math.max(0, Math.sin(time * 0.285)), 20);
    }

    function openness(blinker: Blinker, time: number, minGap: number, maxGap: number): number {
        if (blinker.startAt < 0 && time >= blinker.nextAt) {
            blinker.startAt = time;
        }
        if (blinker.startAt >= 0) {
            const progress = (time - blinker.startAt) / BLINK_DURATION;
            if (progress >= 1) {
                blinker.startAt = -1;
                if (blinker.doublePending) {
                    blinker.doublePending = false;
                    blinker.nextAt = time + 0.38;
                } else {
                    blinker.nextAt = time + randomBetween(minGap, maxGap);
                    blinker.doublePending = Math.random() < 0.18;
                }
                return 1;
            }
            const p = clamp(progress, 0, 1);
            const lid = p < 0.54 ? easeOutCubic(p / 0.54) : 1 - easeOutCubic((p - 0.54) / 0.46);
            return clamp(1 - lid * 0.985, 0.015, 1);
        }
        return 1;
    }

    function traceAlmond(ctx: CanvasRenderingContext2D, r: number, openRatio = 1): void {
        const halfH = r * 0.92 * clamp(openRatio, 0.015, 1.08);
        ctx.beginPath();
        ctx.moveTo(-r, 0);
        ctx.bezierCurveTo(-r * 0.48, -halfH * 1.02, r * 0.48, -halfH * 1.02, r, 0);
        ctx.bezierCurveTo(r * 0.48, halfH * 0.94, -r * 0.48, halfH * 0.94, -r, 0);
        ctx.closePath();
    }

    /** 离屏预烘焙高级版高精纤维虹膜贴图（含渊红基质、72 道波纹古金纤维、锯齿瞳环与星盘外圈刻痕）。 */
    function ensureClassicIris(radius: number): HTMLCanvasElement | null {
        const targetSize = clamp(Math.ceil(radius * 2.4 * 2), 160, 512);
        if (classicIrisCanvas !== null && Math.abs(classicIrisSize - targetSize) < 24) {
            return classicIrisCanvas;
        }
        ThemeFxEngine.disposeCanvas2D(classicIrisCanvas);
        const canvas = document.createElement("canvas");
        canvas.width = targetSize;
        canvas.height = targetSize;
        const ctx = canvas.getContext("2d");
        if (ctx === null) return null;

        const cx = targetSize * 0.5;
        const cy = targetSize * 0.5;
        const r = targetSize * 0.44;
        const rand = createSessionRandom(0x4e7e);

        // 虹膜底色多层渐变：暗核 → 淤血暗红 → 炽古铜 → 琥珀骨金 → 暗黑角膜缘
        const base = ctx.createRadialGradient(cx, cy, r * 0.06, cx, cy, r);
        base.addColorStop(0, "rgba(3, 2, 5, 1)");
        base.addColorStop(0.28, "rgba(22, 8, 13, 0.98)");
        base.addColorStop(0.50, "rgba(114, 36, 34, 0.96)");
        base.addColorStop(0.68, "rgba(176, 86, 56, 0.92)");
        base.addColorStop(0.82, "rgba(214, 174, 98, 0.94)");
        base.addColorStop(0.92, "rgba(86, 56, 36, 0.94)");
        base.addColorStop(0.98, "rgba(10, 6, 12, 0.96)");
        base.addColorStop(1, "rgba(4, 2, 6, 0)");
        ctx.beginPath();
        ctx.arc(cx, cy, r, 0, TAU);
        ctx.fillStyle = base;
        ctx.fill();

        // 深暗基质隐窝（Fuchs crypts）
        for (let i = 0; i < 28; i += 1) {
            const a = (i / 28) * TAU + (rand() - 0.5) * 0.14;
            const d = r * (0.42 + rand() * 0.36);
            const len = r * (0.14 + rand() * 0.18);
            const w = r * (0.025 + rand() * 0.032);
            ctx.save();
            ctx.translate(cx + Math.cos(a) * d, cy + Math.sin(a) * d);
            ctx.rotate(a);
            ctx.beginPath();
            ctx.ellipse(0, 0, len * 0.5, w, 0, 0, TAU);
            ctx.fillStyle = i % 3 === 0 ? "rgba(6, 2, 6, 0.42)" : "rgba(48, 12, 16, 0.34)";
            ctx.fill();
            ctx.restore();
        }

        // 72 道放射波纹古金与骨白纤维
        ctx.lineCap = "round";
        for (let i = 0; i < 72; i += 1) {
            const a = (i / 72) * TAU + (rand() - 0.5) * 0.04;
            const r0 = r * (0.28 + (i % 4) * 0.045);
            const r1 = r * (0.86 + (i % 3) * 0.035);
            const midR = (r0 + r1) * 0.52;
            const bend = (rand() - 0.5) * 0.14;
            ctx.beginPath();
            ctx.moveTo(cx + Math.cos(a) * r0, cy + Math.sin(a) * r0);
            ctx.quadraticCurveTo(
                cx + Math.cos(a + bend) * midR,
                cy + Math.sin(a + bend) * midR,
                cx + Math.cos(a + bend * 0.35) * r1,
                cy + Math.sin(a + bend * 0.35) * r1,
            );
            const bright = i % 5 === 0;
            ctx.lineWidth = Math.max(0.7, r * (bright ? 0.015 : 0.0085));
            ctx.strokeStyle = bright
                ? rgba(BONE, 0.32 + rand() * 0.16)
                : i % 2 === 0
                    ? rgba(BRASS, 0.28 + rand() * 0.22)
                    : rgba(OXBLOOD, 0.28 + rand() * 0.18);
            ctx.stroke();
        }

        // 锯齿状瞳卷环（Collarette）
        ctx.beginPath();
        const segs = 96;
        for (let i = 0; i <= segs; i += 1) {
            const a = (i / segs) * TAU;
            const ripple = 0.46 + Math.sin(a * 11) * 0.032 + Math.cos(a * 19) * 0.018 + Math.sin(a * 29) * 0.009;
            const px = cx + Math.cos(a) * r * ripple;
            const py = cy + Math.sin(a) * r * ripple;
            if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
        }
        ctx.closePath();
        ctx.lineWidth = Math.max(1.2, r * 0.02);
        ctx.strokeStyle = rgba(BONE, 0.36);
        ctx.stroke();

        // 内圈星盘蚀刻细刻线
        ctx.strokeStyle = rgba(BRASS, 0.44);
        ctx.lineWidth = Math.max(0.8, r * 0.01);
        for (let i = 0; i < 24; i += 1) {
            const a = (i / 24) * TAU;
            const major = i % 3 === 0;
            ctx.beginPath();
            ctx.moveTo(cx + Math.cos(a) * r * (major ? 0.78 : 0.84), cy + Math.sin(a) * r * (major ? 0.78 : 0.84));
            ctx.lineTo(cx + Math.cos(a) * r * 0.91, cy + Math.sin(a) * r * 0.91);
            ctx.stroke();
        }

        // 零星生物荧光金斑
        for (let i = 0; i < 18; i += 1) {
            const a = rand() * TAU;
            const d = r * (0.56 + rand() * 0.26);
            ctx.fillStyle = rgba(i % 2 === 0 ? BONE : BRASS, 0.35 + rand() * 0.3);
            ctx.beginPath();
            ctx.arc(cx + Math.cos(a) * d, cy + Math.sin(a) * d, Math.max(0.8, r * (0.01 + rand() * 0.014)), 0, TAU);
            ctx.fill();
        }

        // 暗黑角膜缘与外黄铜金线
        ctx.beginPath();
        ctx.arc(cx, cy, r * 0.96, 0, TAU);
        ctx.lineWidth = Math.max(2, r * 0.055);
        ctx.strokeStyle = "rgba(4, 2, 7, 0.82)";
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(cx, cy, r * 0.92, 0, TAU);
        ctx.lineWidth = Math.max(1, r * 0.014);
        ctx.strokeStyle = rgba(BRASS, 0.56);
        ctx.stroke();

        classicIrisCanvas = canvas;
        classicIrisSize = targetSize;
        return canvas;
    }

    function paintClassicEye(
        scene: Scene,
        cx: number,
        cy: number,
        r: number,
        alpha: number,
        open: number,
        detail: number,
        energy: number,
    ): void {
        const ctx = scene.ctx;
        const t = scene.time;
        ctx.save();
        ctx.translate(cx, cy);
        ctx.globalAlpha = clamp(alpha, 0, 1);

        // 1. 外围深渊凹陷眼窝暗影 + 雕花黄铜眼角微饰（仅主眼）
        if (detail > 0) {
            const socket = ensureSocketSprite();
            if (socket !== null) {
                ctx.save();
                ctx.beginPath();
                ctx.ellipse(0, 0, r * 1.5, r * 1.02, 0, 0, TAU);
                ctx.clip();
                ctx.drawImage(socket, -r * 1.48, -r * 1.48, r * 2.96, r * 2.96);
                ctx.restore();
            }

            // 眼眶外雕花细眉弓与底弧
            const browOpen = 0.72 + 0.28 * open;
            ctx.beginPath();
            ctx.moveTo(-r * 1.24, 0);
            ctx.quadraticCurveTo(0, -r * 1.06 * browOpen, r * 1.24, 0);
            ctx.lineWidth = 1.05;
            ctx.strokeStyle = rgba(BRASS, 0.26 + energy * 0.28);
            ctx.stroke();

            ctx.beginPath();
            ctx.moveTo(-r * 1.18, r * 0.04);
            ctx.quadraticCurveTo(0, r * 0.94 * browOpen, r * 1.18, r * 0.04);
            ctx.lineWidth = 0.85;
            ctx.strokeStyle = rgba(PLUM, 0.22 + energy * 0.2);
            ctx.stroke();

            // 左右眼角仪轨菱针
            for (const side of [-1, 1]) {
                const bx = side * r * 1.09;
                const d = r * 0.07;
                ctx.beginPath();
                ctx.moveTo(bx + side * d * 2.1, 0);
                ctx.lineTo(bx, -d * 0.55);
                ctx.lineTo(bx - side * d * 0.65, 0);
                ctx.lineTo(bx, d * 0.55);
                ctx.closePath();
                ctx.fillStyle = rgba(BRASS, 0.32 + energy * 0.25);
                ctx.fill();
            }

            // 狂乱/苏醒脉冲时自眼角飘散的渊红丝雾
            if (energy > 0.14) {
                const tendrilAlpha = clamp((energy - 0.14) * 0.42, 0, 0.45);
                ctx.strokeStyle = rgba(OXBLOOD, tendrilAlpha);
                ctx.lineWidth = 1.2;
                for (let k = 0; k < 4; k += 1) {
                    const side = k % 2 === 0 ? -1 : 1;
                    const dirY = k < 2 ? -1 : 1;
                    const wave = Math.sin(t * 2.4 + k * 1.7) * r * 0.12;
                    ctx.beginPath();
                    ctx.moveTo(side * r * 0.96, 0);
                    ctx.quadraticCurveTo(
                        side * r * 1.28,
                        dirY * r * 0.18 + wave,
                        side * r * (1.56 + energy * 0.25),
                        dirY * r * 0.34 - wave * 0.6,
                    );
                    ctx.stroke();
                }
            }
        }

        // 2. 真实眼睑贝塞尔裁切区域（眨眼时只合拢眼睑，不再压扁圆润眼球）
        traceAlmond(ctx, r, open);
        ctx.fillStyle = "rgba(5, 4, 9, 0.96)";
        ctx.fill();

        if (open > 0.04) {
            ctx.save();
            ctx.clip();

            // 立体球面巩膜（旧骨白受光 + 边缘暗红血气 + 球体暗部）
            const scleraSprites = ensureScleraSprites();
            if (scleraSprites.base !== null) {
                ctx.drawImage(scleraSprites.base, -r * 1.1, -r * 1.1, r * 2.2, r * 2.2);
                if (energy > 0.02 && scleraSprites.energy !== null) {
                    ctx.save();
                    ctx.globalAlpha = clamp(alpha * energy, 0, 1);
                    ctx.drawImage(scleraSprites.energy, -r * 1.1, -r * 1.1, r * 2.2, r * 2.2);
                    ctx.restore();
                }
            }

            // 分支微血管（仅主眼）
            if (detail > 0) {
                ctx.strokeStyle = rgba(OXBLOOD, 0.22 + energy * 0.18);
                ctx.lineCap = "round";
                for (let i = 0; i < 8; i += 1) {
                    const side = i % 2 === 0 ? -1 : 1;
                    const row = Math.floor(i / 2) - 1.5;
                    const sy = row * r * 0.18;
                    const wobble = Math.sin(i * 2.7 + 0.8) * r * 0.09;
                    const mx = side * r * 0.68;
                    const my = sy + wobble * 0.5;
                    const ex = side * r * (0.46 + (i % 3) * 0.05);
                    const ey = sy + wobble;
                    ctx.lineWidth = Math.max(0.6, r * 0.011);
                    ctx.beginPath();
                    ctx.moveTo(side * r * 0.98, sy * 0.65);
                    ctx.quadraticCurveTo(mx, my, ex, ey);
                    ctx.stroke();

                    // 细支叉
                    ctx.lineWidth = Math.max(0.45, r * 0.0065);
                    ctx.beginPath();
                    ctx.moveTo(mx, my);
                    ctx.lineTo(ex + side * r * 0.04, ey + (i % 2 === 0 ? 1 : -1) * r * 0.08);
                    ctx.stroke();
                }
            }

            // 细微生理跳视（micro-saccade）+ 三层视差注视
            const jitterX = detail > 0 ? Math.sin(t * 3.7) * Math.pow(Math.max(0, Math.sin(t * 0.73)), 10) * r * 0.025 : 0;
            const jitterY = detail > 0 ? Math.cos(t * 4.1) * Math.pow(Math.max(0, Math.sin(t * 0.61 + 1)), 10) * r * 0.018 : 0;
            const gazeX = clamp(scene.pointer.x, -1, 1);
            const gazeY = clamp(scene.pointer.y, -1, 1);
            const irisR = r * 0.49;
            const irisX = gazeX * irisR * 0.26 + jitterX;
            const irisY = gazeY * irisR * 0.19 + jitterY;
            const pupilX = gazeX * irisR * 0.36 + jitterX * 1.25;
            const pupilY = gazeY * irisR * 0.26 + jitterY * 1.25;

            // 预烘焙高精纤维虹膜（缓慢旋转）
            const irisSprite = detail > 0 ? ensureClassicIris(irisR) : null;
            if (irisSprite !== null) {
                ctx.save();
                ctx.translate(irisX, irisY);
                ctx.rotate(t * 0.075);
                const drawSize = irisR * 2.28;
                ctx.drawImage(irisSprite, -drawSize * 0.5, -drawSize * 0.5, drawSize, drawSize);
                if (energy > 0.06) {
                    ctx.globalCompositeOperation = "lighter";
                    ctx.globalAlpha = clamp(alpha * energy * 0.38, 0, 0.55);
                    ctx.drawImage(irisSprite, -drawSize * 0.5, -drawSize * 0.5, drawSize, drawSize);
                }
                ctx.restore();
            } else {
                const simpleSprites = ensureSimpleIrisSprites();
                if (simpleSprites.base !== null) {
                    ctx.drawImage(simpleSprites.base, irisX - irisR, irisY - irisR, irisR * 2, irisR * 2);
                    if (energy > 0.02 && simpleSprites.glow !== null) {
                        ctx.save();
                        ctx.globalAlpha = clamp(alpha * energy, 0, 1);
                        ctx.drawImage(simpleSprites.glow, irisX - irisR, irisY - irisR, irisR * 2, irisR * 2);
                        ctx.restore();
                    }
                }
            }

            // 呼吸与惊惧收缩的垂直猫科裂瞳
            const breath = 1 + Math.sin(t * 1.25) * 0.08;
            const slitW = irisR * clamp((0.155 - energy * 0.065) * breath, 0.06, 0.22);
            const slitH = irisR * clamp(0.68 + energy * 0.14, 0.58, 0.84);

            // 瞳孔周缘暗红炽边
            ctx.beginPath();
            ctx.moveTo(pupilX, pupilY - slitH * 1.12);
            ctx.quadraticCurveTo(pupilX + slitW * 2.1, pupilY, pupilX, pupilY + slitH * 1.12);
            ctx.quadraticCurveTo(pupilX - slitW * 2.1, pupilY, pupilX, pupilY - slitH * 1.12);
            ctx.closePath();
            ctx.fillStyle = rgba(OXBLOOD, 0.28 + energy * 0.3);
            ctx.fill();

            // 尖锐虚空裂瞳本体
            ctx.beginPath();
            ctx.moveTo(pupilX, pupilY - slitH);
            ctx.quadraticCurveTo(pupilX + slitW * 1.45, pupilY, pupilX, pupilY + slitH);
            ctx.quadraticCurveTo(pupilX - slitW * 1.45, pupilY, pupilX, pupilY - slitH);
            ctx.closePath();
            ctx.fillStyle = "rgba(0, 0, 2, 0.99)";
            ctx.fill();

            // 湿润角膜双高光（反向微视差）
            if (detail > 0) {
                const specX = irisX - irisR * 0.32 - gazeX * irisR * 0.05;
                const specY = irisY - irisR * 0.34 - gazeY * irisR * 0.04;
                ctx.save();
                ctx.translate(specX, specY);
                ctx.rotate(-0.48);
                ctx.beginPath();
                ctx.ellipse(0, 0, irisR * (0.11 + energy * 0.03), irisR * 0.055, 0, 0, TAU);
                ctx.fillStyle = rgba(BONE, 0.62 + energy * 0.25);
                ctx.fill();
                ctx.restore();

                ctx.beginPath();
                ctx.arc(irisX + irisR * 0.26, irisY + irisR * 0.24, Math.max(1.2, irisR * 0.04), 0, TAU);
                ctx.fillStyle = rgba(BRASS, 0.36 + energy * 0.22);
                ctx.fill();

                ctx.beginPath();
                ctx.arc(irisX, irisY, irisR * 0.86, Math.PI * 1.1, Math.PI * 1.54);
                ctx.lineWidth = Math.max(1.1, r * 0.018);
                ctx.strokeStyle = rgba(BONE, 0.16 + energy * 0.18);
                ctx.stroke();
            }

            // 上眼睑投射在眼球上的深邃弧形阴影（大幅提升立体感）
            const halfH = r * 0.92 * open;
            ctx.beginPath();
            ctx.moveTo(-r * 1.04, 0);
            ctx.bezierCurveTo(-r * 0.48, -halfH * 1.02, r * 0.48, -halfH * 1.02, r * 1.04, 0);
            ctx.lineTo(r * 1.04, -r * 1.1);
            ctx.lineTo(-r * 1.04, -r * 1.1);
            ctx.closePath();
            ctx.strokeStyle = "rgba(1, 0, 3, 0.65)";
            ctx.lineWidth = Math.max(3, r * 0.22);
            ctx.stroke();

            ctx.restore();
        }

        // 3. 眼睑描边（上厚重深影 + 精细古金高光沿 + 下微光边）
        const halfH = r * 0.92 * clamp(open, 0.015, 1.08);
        ctx.beginPath();
        ctx.moveTo(-r * 1.01, 0);
        ctx.bezierCurveTo(-r * 0.48, -halfH * 1.04, r * 0.48, -halfH * 1.04, r * 1.01, 0);
        ctx.lineWidth = Math.max(2, r * 0.065);
        ctx.strokeStyle = "rgba(1, 1, 3, 0.86)";
        ctx.stroke();

        ctx.beginPath();
        ctx.moveTo(-r * 0.97, -r * 0.01);
        ctx.bezierCurveTo(-r * 0.46, -halfH * 0.98, r * 0.46, -halfH * 0.98, r * 0.97, -r * 0.01);
        ctx.lineWidth = Math.max(0.9, r * 0.017);
        ctx.strokeStyle = rgba(BRASS, 0.44 + energy * 0.36);
        ctx.stroke();

        ctx.beginPath();
        ctx.moveTo(-r * 0.92, r * 0.01);
        ctx.bezierCurveTo(-r * 0.46, halfH * 0.94, r * 0.46, halfH * 0.94, r * 0.92, r * 0.01);
        ctx.lineWidth = Math.max(0.8, r * 0.012);
        ctx.strokeStyle = rgba(BONE, 0.22 + energy * 0.2);
        ctx.stroke();

        ctx.restore();
    }

    function ensureEngravedIris(radius: number): HTMLCanvasElement | null {
        const targetSize = Math.max(120, Math.ceil(radius * 2.2));
        if (engravedIrisCanvas !== null && Math.abs(engravedIrisSize - targetSize) < 16) {
            return engravedIrisCanvas;
        }
        ThemeFxEngine.disposeCanvas2D(engravedIrisCanvas);
        const canvas = document.createElement("canvas");
        canvas.width = targetSize;
        canvas.height = targetSize;
        const ctx = canvas.getContext("2d");
        if (ctx === null) return null;
        const cx = targetSize * 0.5;
        const cy = targetSize * 0.5;
        const r = targetSize * 0.46;

        const iris = ctx.createRadialGradient(cx, cy, r * 0.08, cx, cy, r);
        iris.addColorStop(0, "rgba(3, 3, 6, 0.98)");
        iris.addColorStop(0.42, "rgba(26, 12, 16, 0.92)");
        iris.addColorStop(0.7, rgba(OXBLOOD, 0.52));
        iris.addColorStop(0.86, rgba(BRASS, 0.6));
        iris.addColorStop(0.95, rgba(BRASS, 0.14));
        iris.addColorStop(1, "rgba(0, 0, 0, 0)");
        ctx.beginPath(); ctx.arc(cx, cy, r, 0, TAU); ctx.fillStyle = iris; ctx.fill();

        ctx.strokeStyle = rgba(BRASS, 0.28);
        ctx.lineWidth = 0.85;
        for (let i = 0; i < 36; i += 1) {
            const a = (i / 36) * TAU;
            ctx.beginPath();
            ctx.moveTo(cx + Math.cos(a) * r * (0.36 + (i % 3) * 0.06), cy + Math.sin(a) * r * (0.36 + (i % 3) * 0.06));
            ctx.lineTo(cx + Math.cos(a) * r * (0.9 + (i % 2) * 0.04), cy + Math.sin(a) * r * (0.9 + (i % 2) * 0.04));
            ctx.stroke();
        }
        ctx.beginPath(); ctx.arc(cx, cy, r * 0.92, 0, TAU);
        ctx.strokeStyle = rgba(BRASS, 0.42); ctx.lineWidth = 1.2; ctx.stroke();

        engravedIrisCanvas = canvas;
        engravedIrisSize = targetSize;
        return canvas;
    }

    function triggerEvent(detail: ThemeFxEngine.FxEventDetail): void {
        if (detail.type === "fumble") {
            reveal = { kind: "fumble", age: 0, duration: 1.8, intensity: detail.intensity ?? 1, peakAlpha: 0.46 };
        } else if (detail.type === "san_loss") {
            reveal = { kind: "san_loss", age: 0, duration: 2.2, intensity: detail.intensity ?? 1, peakAlpha: 0.66 };
        } else if (detail.type === "madness") {
            reveal = { kind: "madness", age: 0, duration: 2.4, intensity: detail.intensity ?? 1, peakAlpha: 0.78 };
        }
    }

    function drawSimplifiedReveal(scene: Scene): void {
        if (reveal === null) return;
        const p = clamp(reveal.age / reveal.duration, 0, 1);
        let visibility: number;
        let lidOpen: number;
        if (p < 0.32) {
            const k = easeOutCubic(p / 0.32);
            visibility = k;
            lidOpen = 0.06 + 0.94 * k;
        } else if (p < 0.66) {
            visibility = 1;
            lidOpen = 1;
        } else {
            const k = (p - 0.66) / 0.34;
            visibility = (1 - k) * (1 - k);
            lidOpen = clamp(1 - k * 0.88, 0.04, 1);
        }

        const ctx = scene.ctx;
        const w = scene.viewport.width;
        const h = scene.viewport.height;
        const min = Math.min(w, h);
        const r = Math.max(66, min * 0.135);
        const cx = w * 0.5 + scene.pointer.x * 10;
        const cy = h * 0.44 + scene.pointer.y * 7;
        const masterAlpha = reveal.peakAlpha * visibility * scene.intensity;

        ctx.save();
        ctx.fillStyle = `rgba(3, 3, 7, ${(0.36 * visibility * (reveal.kind === "madness" ? 1.2 : 0.9)).toFixed(3)})`;
        ctx.fillRect(0, 0, w, h);

        const fogSprite = ThemeFxEngine.getGlowSprite({ r: 4, g: 3, b: 8 }, 96, true);
        ctx.globalAlpha = clamp(masterAlpha * 1.15, 0, 0.92);
        ctx.drawImage(fogSprite, cx - r * 2.1, cy - r * 1.5, r * 4.2, r * 3.0);

        ctx.translate(cx, cy);
        ctx.scale(1, lidOpen);
        ctx.globalAlpha = clamp(masterAlpha, 0, 0.88);

        traceAlmond(ctx, r);
        ctx.fillStyle = "rgba(8, 7, 12, 0.86)";
        ctx.fill();
        ctx.save();
        ctx.clip();
        ctx.fillStyle = rgba(BONE, 0.18);
        ctx.fillRect(-r, -r * 0.9, r * 2, r * 1.15);

        const irisR = r * 0.54;
        const irisSprite = ensureEngravedIris(irisR);
        const pupilX = scene.pointer.x * irisR * 0.28;
        const pupilY = scene.pointer.y * irisR * 0.22;
        if (irisSprite !== null) {
            ctx.save();
            ctx.translate(pupilX * 0.45, pupilY * 0.45);
            ctx.rotate(reveal.age * 0.12);
            ctx.drawImage(irisSprite, -irisR, -irisR, irisR * 2, irisR * 2);
            ctx.restore();
        }
        const slitW = irisR * (reveal.kind === "madness" ? 0.11 : 0.15);
        const slitH = irisR * 0.66;
        ctx.beginPath(); ctx.ellipse(pupilX, pupilY, slitW * 1.55, slitH * 1.1, 0, 0, TAU);
        ctx.fillStyle = rgba(OXBLOOD, 0.26); ctx.fill();
        ctx.beginPath(); ctx.ellipse(pupilX, pupilY, slitW, slitH, 0, 0, TAU);
        ctx.fillStyle = "rgba(1, 1, 3, 0.98)"; ctx.fill();
        ctx.beginPath(); ctx.arc(pupilX - irisR * 0.2, pupilY - irisR * 0.26, irisR * 0.055, 0, TAU);
        ctx.fillStyle = rgba(BONE, 0.42); ctx.fill();
        ctx.restore();

        ctx.beginPath();
        ctx.moveTo(-r * 0.94, 0);
        ctx.quadraticCurveTo(0, -r * 0.82, r * 0.94, 0);
        ctx.lineWidth = 1.2;
        ctx.strokeStyle = rgba(BRASS, 0.36);
        ctx.stroke();
        ctx.restore();
    }

    function draw(scene: Scene): void {
        if (scene.intensity <= 0.01) return;
        let eventEnergy = 0;
        if (reveal !== null) {
            reveal.age += scene.delta;
            if (reveal.age >= reveal.duration) {
                reveal = null;
            } else {
                eventEnergy = Math.sin((reveal.age / reveal.duration) * Math.PI);
            }
        }

        if (scene.simplified) {
            drawSimplifiedReveal(scene);
            return;
        }

        const width = scene.viewport.width;
        const height = scene.viewport.height;
        const min = Math.min(width, height);
        const energy = clamp(flare(scene.time) + eventEnergy * 0.95, 0, 1.35);

        // 两枚深雾远眼（右上与左下暗处，独立眨眼）
        const openA = openness(distantBlinkerA, scene.time, 15, 36);
        const ax = 0.78 * width + scene.pointer.x * 4;
        const ay = 0.20 * height + scene.pointer.y * 3;
        paintClassicEye(scene, ax, ay, 0.025 * min, (0.09 + energy * 0.16) * scene.intensity * tide(scene.time), openA, 0, energy);
        if (openA > 0.5 && energy > 0.1) {
            drawGlow(scene.ctx, BRASS, ax, ay, 0.042 * min, 0.045 * energy * scene.intensity);
        }

        if (width >= 960) {
            const openB = openness(distantBlinkerB, scene.time, 22, 48);
            const bx = 0.23 * width + scene.pointer.x * 3.5;
            const by = 0.27 * height + scene.pointer.y * 2.5;
            paintClassicEye(scene, bx, by, 0.019 * min, (0.075 + energy * 0.14) * scene.intensity * tide(scene.time), openB, 0, energy);
        }

        // 法阵中心主体之眼
        const r = Math.max(54, min * 0.105);
        const cx = width * 0.5 + scene.pointer.x * 7;
        const cy = height * 0.455 + scene.pointer.y * 5;
        const mainOpen = eventEnergy > 0.15 ? 1 : openness(mainBlinker, scene.time, 14, 38);
        paintClassicEye(
            scene,
            cx,
            cy,
            r,
            clamp(0.66 + eventEnergy * 0.28, 0, 0.95) * scene.intensity * tide(scene.time),
            mainOpen,
            1,
            energy,
        );
        drawGlow(
            scene.ctx,
            energy > 0.22 ? OXBLOOD : BRASS,
            cx,
            cy,
            r * (1.55 + energy * 0.25),
            (0.055 + energy * 0.085) * scene.intensity * Math.max(0.18, mainOpen),
        );
    }

    export const Eye = { draw, triggerEvent, dispose };
}
