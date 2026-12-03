/**
 * 「深渊帷幕」主题 · 注视之眼（原版常驻注视 + 精简模式叙事高光）
 *
 * - 默认（simplified = false）：沿用原版法阵中心主体之眼 + 右上方远眼，随指针注视、自然眨眼，
 *   并在 san_loss / madness / fumble 事件时虹膜暴亮、瞳孔收窄、压迫感放大；
 * - 精简模式（simplified = true）：平时完全隐藏，仅在 san_loss / madness / fumble 时凝聚睁开一瞬。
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

    const BLINK_DURATION = 0.55;
    const mainBlinker: Blinker = { nextAt: randomBetween(7, 14), startAt: -1, doublePending: false };
    const distantBlinker: Blinker = { nextAt: randomBetween(20, 34), startAt: -1, doublePending: false };

    let reveal: EyeReveal | null = null;
    let engravedIrisCanvas: HTMLCanvasElement | null = null;
    let engravedIrisSize = 0;

    function dispose(): void {
        reveal = null;
        ThemeFxEngine.disposeCanvas2D(engravedIrisCanvas);
        engravedIrisCanvas = null;
        engravedIrisSize = 0;
    }

    function flare(time: number): number {
        return Math.pow(Math.max(0, Math.sin(time * 0.285)), 22);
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
                    blinker.nextAt = time + 0.42;
                } else {
                    blinker.nextAt = time + randomBetween(minGap, maxGap);
                    blinker.doublePending = Math.random() < 0.16;
                }
                return 1;
            }
            const p = clamp(progress, 0, 1);
            const lid = p < 0.62 ? easeOutCubic(p / 0.62) : 1 - easeOutCubic((p - 0.62) / 0.38);
            return clamp(1 - lid * 0.98, 0.02, 1);
        }
        return 1;
    }

    function traceAlmond(ctx: CanvasRenderingContext2D, r: number): void {
        ctx.beginPath();
        ctx.moveTo(-r, 0);
        ctx.quadraticCurveTo(0, -r * 0.92, r, 0);
        ctx.quadraticCurveTo(0, r * 0.92, -r, 0);
        ctx.closePath();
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
        ctx.save();
        ctx.translate(cx, cy);
        ctx.scale(1, Math.max(0.02, open));
        ctx.globalAlpha = clamp(alpha, 0, 1);

        traceAlmond(ctx, r * 1.08);
        const socket = ctx.createRadialGradient(0, 0, r * 0.1, 0, 0, r * 1.1);
        socket.addColorStop(0, "rgba(3, 2, 5, 0.9)");
        socket.addColorStop(0.55, "rgba(6, 5, 9, 0.86)");
        socket.addColorStop(1, "rgba(2, 2, 4, 0.92)");
        ctx.fillStyle = socket;
        ctx.fill();

        traceAlmond(ctx, r);
        const sclera = ctx.createLinearGradient(0, -r * 0.9, 0, r * 0.9);
        sclera.addColorStop(0, rgba(BONE, 0.46));
        sclera.addColorStop(0.42, rgba({ r: 116, g: 96, b: 92 }, 0.24));
        sclera.addColorStop(1, "rgba(10, 8, 14, 0.12)");
        ctx.fillStyle = sclera;
        ctx.fill();

        if (detail > 0) {
            ctx.save();
            ctx.strokeStyle = rgba(OXBLOOD, 0.16);
            ctx.lineWidth = Math.max(0.7, r * 0.012);
            for (let i = 0; i < 6; i += 1) {
                const side = i % 2 === 0 ? -1 : 1;
                const startY = -r * (0.12 + i * 0.07);
                const wobble = Math.sin(i * 2.4) * r * 0.08;
                ctx.beginPath();
                ctx.moveTo(side * r * 0.9, startY);
                ctx.quadraticCurveTo(side * r * 0.62, startY + wobble * 0.4, side * r * (0.48 + i * 0.02), startY + wobble);
                ctx.stroke();
            }
            ctx.restore();
        }

        ctx.beginPath();
        ctx.moveTo(-r * 0.96, 0);
        ctx.quadraticCurveTo(0, -r * 0.9, r * 0.96, 0);
        ctx.lineWidth = Math.max(1.6, r * 0.055);
        ctx.strokeStyle = "rgba(1, 1, 3, 0.7)";
        ctx.stroke();
        ctx.beginPath();
        ctx.moveTo(-r * 0.9, -r * 0.02);
        ctx.quadraticCurveTo(0, -r * 0.84, r * 0.9, -r * 0.02);
        ctx.lineWidth = Math.max(0.8, r * 0.016);
        ctx.strokeStyle = rgba(BRASS, 0.26 + energy * 0.3);
        ctx.stroke();

        const irisR = r * 0.52;
        const iris = ctx.createRadialGradient(0, 0, irisR * 0.05, 0, 0, irisR);
        iris.addColorStop(0, "rgba(4, 3, 6, 0.98)");
        iris.addColorStop(0.4, "rgba(30, 15, 18, 0.96)");
        iris.addColorStop(0.66, rgba(OXBLOOD, 0.56 + energy * 0.3));
        iris.addColorStop(0.84, rgba(BRASS, 0.7 + energy * 0.28));
        iris.addColorStop(0.95, rgba(BRASS, 0.18));
        iris.addColorStop(1, rgba(BRASS, 0));
        ctx.beginPath();
        ctx.arc(0, 0, irisR, 0, TAU);
        ctx.fillStyle = iris;
        ctx.fill();

        ctx.beginPath();
        ctx.arc(0, 0, irisR * 0.995, 0, TAU);
        ctx.lineWidth = Math.max(1.6, r * 0.028);
        ctx.strokeStyle = "rgba(2, 1, 4, 0.55)";
        ctx.stroke();

        if (detail > 0) {
            const spin = scene.time * 0.1;
            ctx.strokeStyle = rgba(BRASS, (0.1 + energy * 0.3) * detail);
            ctx.lineWidth = Math.max(0.6, r * 0.012);
            for (let i = 0; i < 22; i += 1) {
                const angle = (i / 22) * TAU + spin + Math.sin(i * 2.3) * 0.04;
                const inner = irisR * (0.4 + (i % 3) * 0.05);
                ctx.beginPath();
                ctx.moveTo(Math.cos(angle) * inner, Math.sin(angle) * inner);
                ctx.lineTo(Math.cos(angle) * irisR * 0.96, Math.sin(angle) * irisR * 0.96);
                ctx.stroke();
            }
        }

        ctx.beginPath();
        ctx.arc(0, 0, irisR * 0.94, 0, TAU);
        ctx.lineWidth = Math.max(0.9, r * 0.018);
        ctx.strokeStyle = rgba(BRASS, 0.36 + energy * 0.4);
        ctx.stroke();

        if (detail > 0) {
            ctx.beginPath();
            for (let i = 0; i <= 64; i += 1) {
                const angle = (i / 64) * TAU;
                const ripple = 0.42 + Math.sin(angle * 9.0) * 0.014 + Math.sin(angle * 17.0) * 0.007;
                const x = Math.cos(angle) * irisR * ripple;
                const y = Math.sin(angle) * irisR * ripple;
                if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
            }
            ctx.lineWidth = Math.max(0.7, r * 0.011);
            ctx.strokeStyle = rgba(BRASS, 0.16 + energy * 0.24);
            ctx.stroke();
        }

        const pupilX = scene.pointer.x * irisR * 0.26;
        const pupilY = scene.pointer.y * irisR * 0.22;
        const pupilTall = irisR * (0.62 - energy * 0.12);
        ctx.beginPath();
        ctx.ellipse(pupilX, pupilY, irisR * 0.26, pupilTall * 1.14, 0, 0, TAU);
        ctx.fillStyle = rgba(OXBLOOD, 0.16 + energy * 0.2);
        ctx.fill();
        ctx.beginPath();
        ctx.ellipse(pupilX, pupilY, irisR * 0.15, pupilTall, 0, 0, TAU);
        ctx.fillStyle = "rgba(0, 0, 2, 0.99)";
        ctx.fill();

        ctx.beginPath();
        ctx.moveTo(-r * 0.85, 0);
        ctx.quadraticCurveTo(0, -r * 0.82, r * 0.85, 0);
        ctx.lineWidth = Math.max(2, r * 0.09);
        ctx.strokeStyle = "rgba(0, 0, 1, 0.26)";
        ctx.stroke();

        if (detail > 0) {
            ctx.beginPath();
            ctx.arc(pupilX - irisR * 0.2, pupilY - irisR * 0.3, irisR * (0.07 + energy * 0.03), 0, TAU);
            ctx.fillStyle = rgba(BONE, 0.5 + energy * 0.3);
            ctx.fill();
            ctx.beginPath();
            ctx.arc(0, 0, irisR * 1.16, Math.PI * 1.14, Math.PI * 1.58);
            ctx.lineWidth = Math.max(1, r * 0.02);
            ctx.strokeStyle = rgba(BONE, 0.14 + energy * 0.2);
            ctx.stroke();
        }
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

        // 原版完整：远眼 + 法阵中心主体之眼（遇 SAN / 疯狂 / 大失败时虹膜强化脉冲）
        const width = scene.viewport.width;
        const height = scene.viewport.height;
        const min = Math.min(width, height);
        const energy = clamp(flare(scene.time) + eventEnergy * 0.9, 0, 1.3);

        // 远眼
        const distantOpen = openness(distantBlinker, scene.time, 18, 46);
        const dx = 0.82 * width + scene.pointer.x * 4;
        const dy = 0.19 * height + scene.pointer.y * 3;
        paintClassicEye(scene, dx, dy, 0.026 * min, (0.055 + energy * 0.12) * scene.intensity * tide(scene.time), distantOpen, 0, energy);
        if (distantOpen > 0.6 && energy > 0.1) {
            drawGlow(scene.ctx, BRASS, dx, dy, 0.026 * min * 1.5, 0.04 * energy * scene.intensity);
        }

        // 主体之眼
        const r = Math.max(52, min * 0.1);
        const cx = width * 0.5 + scene.pointer.x * 8;
        const cy = height * 0.455 + scene.pointer.y * 6;
        const mainOpen = eventEnergy > 0.15 ? 1 : openness(mainBlinker, scene.time, 16, 44);
        paintClassicEye(scene, cx, cy, r, clamp(0.6 + eventEnergy * 0.28, 0, 0.92) * scene.intensity * tide(scene.time), mainOpen, 1, energy);
        drawGlow(
            scene.ctx,
            energy > 0.2 ? OXBLOOD : BRASS,
            cx,
            cy,
            r * 1.5,
            (0.045 + energy * 0.065) * scene.intensity * Math.max(0.2, mainOpen),
        );
    }

    export const Eye = { draw, triggerEvent, dispose };
}
