/**
 * 「深渊帷幕」主题 · 沉没建筑层与景深暗雾（原版完整 + 精简模式双态）
 *
 * - 默认（simplified = false）：完整离屏烘焙沉没教堂肋拱、尖拱石门、门楣符文、沉睡巨物、
 *   悬链、断柱、海床断崖、礁石、远景模糊触手与暗处小眼，外加独立景深暗雾层；
 * - 精简模式（simplified = true）：仅保留柔和的深海景深暗雾层。
 */
namespace AbyssTheme {
    interface BakedEnvLayer {
        canvas: HTMLCanvasElement;
        pad: number;
        cssWidth: number;
        cssHeight: number;
    }

    const PAD = 36;
    const EYE_VOID: Rgb = { r: 3, g: 2, b: 5 };

    let envLayer: BakedEnvLayer | null = null;
    let depthFogCanvas: HTMLCanvasElement | null = null;

    function dispose(): void {
        ThemeFxEngine.disposeCanvas2D(envLayer?.canvas ?? null);
        ThemeFxEngine.disposeCanvas2D(depthFogCanvas);
        envLayer = null;
        depthFogCanvas = null;
    }

    function paintSmallEyes(ctx: CanvasRenderingContext2D, width: number, height: number): void {
        const min = Math.min(width, height);
        const rand = createSessionRandom(0xe11e);
        const rBetween = (a: number, b: number) => a + rand() * (b - a);
        const count = 13;
        for (let i = 0; i < count; i += 1) {
            const sideBias = i % 2 === 0 ? 1 : -1;
            const x = width * clamp(0.5 + sideBias * rBetween(0.16, 0.45), 0.03, 0.97);
            const y = height * rBetween(0.62, 0.92);
            const size = min * rBetween(0.009, 0.03);
            const wide = rBetween(0.86, 1.2);
            const open = rBetween(0.45, 1);
            const tilt = rBetween(-0.6, 0.6);
            const alpha = rBetween(0.035, 0.095);

            ctx.save();
            ctx.translate(x, y);
            ctx.rotate(tilt);

            ctx.beginPath();
            ctx.ellipse(0, 0, size * wide, size * open * 0.62, 0, 0, TAU);
            ctx.fillStyle = rgba(BONE, alpha);
            ctx.fill();
            ctx.lineWidth = Math.max(1, size * 0.12);
            ctx.strokeStyle = rgba(BONE, alpha * 0.55);
            ctx.stroke();

            if (open < 0.62) {
                ctx.beginPath();
                ctx.ellipse(0, 0, size * 0.96 * wide, size * 0.1, 0, 0, TAU);
                ctx.fillStyle = rgba(EYE_VOID, alpha * 4.2);
                ctx.fill();
            } else {
                const irisR = size * rBetween(0.34, 0.46);
                ctx.beginPath();
                ctx.arc(rBetween(-size * 0.12, size * 0.12), 0, irisR, 0, TAU);
                ctx.fillStyle = i % 3 === 0 ? rgba(OXBLOOD, alpha * 5) : rgba(BRASS, alpha * 4.6);
                ctx.fill();
                ctx.beginPath();
                ctx.ellipse(0, 0, irisR * 0.18, irisR * 0.82, 0, 0, TAU);
                ctx.fillStyle = rgba(EYE_VOID, alpha * 9);
                ctx.fill();
                ctx.beginPath();
                ctx.arc(-irisR * 0.32, -irisR * 0.34, Math.max(0.8, irisR * 0.16), 0, TAU);
                ctx.fillStyle = rgba(BONE, alpha * 4.5);
                ctx.fill();
            }
            ctx.restore();
        }
    }

    function paintDeepWater(ctx: CanvasRenderingContext2D, width: number, height: number): void {
        const glow = ctx.createLinearGradient(0, height * 0.42, 0, height * 0.9);
        glow.addColorStop(0, "rgba(62, 48, 62, 0)");
        glow.addColorStop(0.55, "rgba(62, 48, 62, 0.05)");
        glow.addColorStop(1, "rgba(40, 30, 42, 0.01)");
        ctx.fillStyle = glow;
        ctx.fillRect(0, height * 0.42, width, height * 0.48);
    }

    function paintFarTentacles(ctx: CanvasRenderingContext2D, width: number, height: number): void {
        const min = Math.min(width, height);
        const arms: number[][] = [
            [0.06, 0.62, 0.52, -0.62, 0.7, 0.045, 0.3],
            [0.94, 0.58, 0.56, -2.5, -0.8, 0.05, 0.32],
            [0.3, -0.08, 0.44, 1.32, 0.55, 0.038, 0.24],
            [0.76, -0.06, 0.4, 1.9, -0.5, 0.034, 0.22],
        ];
        ctx.save();
        ctx.filter = "blur(9px)";
        for (const arm of arms) {
            const sx = arm[0] ?? 0;
            const sy = arm[1] ?? 0;
            const len = arm[2] ?? 0;
            const angle = arm[3] ?? 0;
            const bend = arm[4] ?? 0;
            const radius = arm[5] ?? 0.04;
            const alpha = arm[6] ?? 0.25;
            const steps = 26;
            ctx.beginPath();
            for (let i = 0; i <= steps; i += 1) {
                const p = i / steps;
                const t = angle + bend * p * 1.6;
                const x = width * sx + Math.cos(t) * len * min * p * 0.92;
                const y = height * sy + Math.sin(t) * len * min * p * 0.92;
                const r = Math.max(1, min * radius * Math.pow(1 - p, 0.85));
                ctx.arc(x, y, r, 0, TAU);
            }
            ctx.fillStyle = `rgba(58, 46, 54, ${alpha})`;
            ctx.fill();
        }
        ctx.restore();
    }

    function paintColossus(ctx: CanvasRenderingContext2D, width: number, height: number): void {
        const cx = width * 0.5;
        const baseY = height * 1.02;
        const headR = Math.min(width * 0.155, height * 0.26);
        const shoulderR = Math.min(width * 0.4, height * 0.52);

        ctx.beginPath();
        ctx.ellipse(cx, baseY + height * 0.14, shoulderR, height * 0.3, 0, 0, TAU);
        const shoulder = ctx.createRadialGradient(cx, baseY, 0, cx, baseY, shoulderR);
        shoulder.addColorStop(0, "rgba(3, 3, 7, 0.42)");
        shoulder.addColorStop(0.7, "rgba(3, 3, 7, 0.24)");
        shoulder.addColorStop(1, "rgba(3, 3, 7, 0)");
        ctx.fillStyle = shoulder;
        ctx.fill();

        ctx.beginPath();
        ctx.ellipse(cx, baseY - height * 0.07, headR, headR * 1.22, 0, 0, TAU);
        ctx.fillStyle = "rgba(3, 3, 7, 0.36)";
        ctx.fill();
        ctx.beginPath();
        ctx.ellipse(cx, baseY - height * 0.07, headR, headR * 1.22, 0, Math.PI * 1.02, Math.PI * 1.98);
        ctx.lineWidth = 1.4;
        ctx.strokeStyle = rgba(BONE, 0.05);
        ctx.stroke();

        for (let i = -2; i <= 2; i += 1) {
            const offset = i * headR * 0.34;
            ctx.beginPath();
            ctx.moveTo(cx + offset, baseY - height * 0.07 - headR * 0.72);
            ctx.quadraticCurveTo(
                cx + offset * 1.3,
                baseY - height * 0.05,
                cx + offset * 1.14,
                baseY + height * 0.02,
            );
            ctx.lineWidth = 1;
            ctx.strokeStyle = rgba(BRASS, 0.028);
            ctx.stroke();
        }
    }

    function paintVault(ctx: CanvasRenderingContext2D, width: number, height: number): void {
        const vx = width * 0.5;
        const vy = -height * 0.62;
        const start = Math.PI * 0.06;
        const end = Math.PI * 0.94;
        for (let i = 0; i < 6; i += 1) {
            const radius = height * (0.72 + i * 0.105);
            const alpha = 0.125 - i * 0.012;
            ctx.beginPath();
            ctx.arc(vx, vy, radius, start, end);
            ctx.lineWidth = i === 0 ? 1.8 : 1;
            ctx.strokeStyle = rgba(BRASS, Math.max(0.02, alpha));
            ctx.stroke();
        }
        ctx.lineWidth = 1;
        ctx.strokeStyle = rgba(BRASS, 0.04);
        for (let i = 0; i <= 8; i += 1) {
            const angle = Math.PI * (0.12 + i * 0.095);
            ctx.beginPath();
            ctx.moveTo(vx + Math.cos(angle) * height * 0.55, vy + Math.sin(angle) * height * 0.55);
            ctx.lineTo(vx + Math.cos(angle) * height * 1.55, vy + Math.sin(angle) * height * 1.55);
            ctx.stroke();
        }
    }

    function paintGate(ctx: CanvasRenderingContext2D, width: number, height: number): void {
        const ax = width * 0.5;
        const half = Math.min(width * 0.27, height * 0.4);
        const bottom = height * 1.06;
        const shoulder = height * 0.36;

        const hollow = ctx.createLinearGradient(0, height * 0.12, 0, height);
        hollow.addColorStop(0, "rgba(2, 2, 5, 0.14)");
        hollow.addColorStop(0.6, "rgba(2, 2, 5, 0.08)");
        hollow.addColorStop(1, "rgba(2, 2, 5, 0)");
        ctx.beginPath();
        ctx.moveTo(ax - half * 0.94, bottom);
        ctx.lineTo(ax - half * 0.94, shoulder);
        ctx.quadraticCurveTo(ax - half * 0.86, height * 0.18, ax, height * 0.12);
        ctx.quadraticCurveTo(ax + half * 0.86, height * 0.18, ax + half * 0.94, shoulder);
        ctx.lineTo(ax + half * 0.94, bottom);
        ctx.closePath();
        ctx.fillStyle = hollow;
        ctx.fill();

        ctx.beginPath();
        ctx.moveTo(ax - half, bottom);
        ctx.lineTo(ax - half, shoulder);
        ctx.quadraticCurveTo(ax - half * 0.92, height * 0.17, ax, height * 0.11);
        ctx.quadraticCurveTo(ax + half * 0.92, height * 0.17, ax + half, shoulder);
        ctx.lineTo(ax + half, bottom);
        ctx.lineWidth = 1.6;
        ctx.strokeStyle = rgba(BRASS, 0.13);
        ctx.stroke();

        ctx.beginPath();
        ctx.moveTo(ax - half * 0.9, bottom);
        ctx.lineTo(ax - half * 0.9, shoulder + height * 0.02);
        ctx.quadraticCurveTo(ax - half * 0.82, height * 0.21, ax, height * 0.155);
        ctx.quadraticCurveTo(ax + half * 0.82, height * 0.21, ax + half * 0.9, shoulder + height * 0.02);
        ctx.lineTo(ax + half * 0.9, bottom);
        ctx.lineWidth = 1;
        ctx.strokeStyle = rgba(PLUM, 0.05);
        ctx.stroke();

        const runes = "ᚠᚢᚦᚨᚱᚲᚷᚹ";
        ctx.font = `${Math.max(9, Math.round(height * 0.016))}px "Cinzel", "Noto Serif SC", serif`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillStyle = rgba(BONE, 0.07);
        for (let i = 0; i < 8; i += 1) {
            const spanAngle = Math.PI * (1.08 + (i / 7) * 0.84);
            const x = ax + Math.cos(spanAngle) * half * 0.94;
            const y = height * 0.23 + Math.sin(spanAngle) * height * 0.29 * 0.28;
            ctx.fillText(runes.charAt(i), x, y);
        }
    }

    function paintChains(ctx: CanvasRenderingContext2D, width: number, height: number): void {
        for (const anchor of [0.355, 0.645]) {
            const x = width * anchor;
            const length = height * 0.2;
            const links = 15;
            for (let i = 0; i < links; i += 1) {
                const y = (i / links) * length;
                const sway = Math.sin(i * 0.55 + anchor * 12) * 1.6;
                ctx.save();
                ctx.translate(x + sway, y);
                ctx.rotate(i % 2 === 0 ? 0 : Math.PI / 2);
                ctx.beginPath();
                ctx.ellipse(0, 0, 3.1, 5.2, 0, 0, TAU);
                ctx.lineWidth = 1.1;
                ctx.strokeStyle = rgba(BRASS, 0.12);
                ctx.stroke();
                ctx.restore();
            }
        }
    }

    function paintPillars(ctx: CanvasRenderingContext2D, width: number, height: number): void {
        const drawColumn = (cx: number, top: number, w: number, h: number, tilt: number): void => {
            ctx.save();
            ctx.translate(cx, top);
            ctx.rotate(tilt);
            ctx.beginPath();
            ctx.moveTo(-w * 0.5, 0);
            ctx.lineTo(w * 0.5, 0);
            ctx.lineTo(w * 0.42, h);
            ctx.lineTo(-w * 0.42, h);
            ctx.closePath();
            const body = ctx.createLinearGradient(-w * 0.5, 0, w * 0.5, 0);
            body.addColorStop(0, "rgba(16, 13, 20, 0.85)");
            body.addColorStop(0.55, "rgba(10, 9, 14, 0.9)");
            body.addColorStop(1, "rgba(4, 4, 8, 0.95)");
            ctx.fillStyle = body;
            ctx.fill();
            ctx.beginPath();
            ctx.moveTo(-w * 0.5, 0);
            ctx.lineTo(w * 0.5, 0);
            ctx.lineWidth = 1.2;
            ctx.strokeStyle = rgba(BONE, 0.07);
            ctx.stroke();
            for (let i = -1; i <= 1; i += 1) {
                ctx.beginPath();
                ctx.moveTo(i * w * 0.3, h * 0.12);
                ctx.lineTo(i * w * 0.26, h * 0.92);
                ctx.lineWidth = 1;
                ctx.strokeStyle = "rgba(0, 0, 0, 0.35)";
                ctx.stroke();
            }
            ctx.restore();
        };
        drawColumn(width * 0.155, height * 0.68, width * 0.028, height * 0.26, -0.06);
        drawColumn(width * 0.845, height * 0.7, width * 0.026, height * 0.24, 0.05);
    }

    function paintBoulder(ctx: CanvasRenderingContext2D, cx: number, cy: number, rx: number, ry: number): void {
        ctx.beginPath();
        ctx.ellipse(cx, cy, rx, ry, 0.1, 0, TAU);
        ctx.fillStyle = "rgba(2, 2, 4, 0.92)";
        ctx.fill();
        ctx.beginPath();
        ctx.ellipse(cx - rx * 0.12, cy - ry * 0.4, rx * 0.72, ry * 0.22, -0.16, Math.PI * 0.92, Math.PI * 1.95);
        ctx.lineWidth = 1;
        ctx.strokeStyle = rgba(BONE, 0.05);
        ctx.stroke();
    }

    function paintLedge(ctx: CanvasRenderingContext2D, width: number, height: number): void {
        const top = height * 0.885;
        ctx.beginPath();
        ctx.moveTo(-PAD, height + PAD);
        ctx.lineTo(-PAD, top + height * 0.02);
        const steps = 9;
        for (let i = 0; i <= steps; i += 1) {
            const x = (width * i) / steps;
            const y = top + Math.sin(i * 1.7 + 0.6) * height * 0.016 + Math.sin(i * 3.1) * height * 0.006;
            ctx.lineTo(x, y);
        }
        ctx.lineTo(width + PAD, height + PAD);
        ctx.closePath();
        const fill = ctx.createLinearGradient(0, top - height * 0.04, 0, height + PAD);
        fill.addColorStop(0, "rgba(6, 5, 10, 0)");
        fill.addColorStop(0.4, "rgba(4, 4, 8, 0.55)");
        fill.addColorStop(1, "rgba(2, 2, 4, 0.9)");
        ctx.fillStyle = fill;
        ctx.fill();

        ctx.beginPath();
        ctx.moveTo(-PAD, top + height * 0.02);
        for (let i = 0; i <= steps; i += 1) {
            const x = (width * i) / steps;
            const y = top + Math.sin(i * 1.7 + 0.6) * height * 0.016 + Math.sin(i * 3.1) * height * 0.006;
            ctx.lineTo(x, y);
        }
        ctx.lineWidth = 1;
        ctx.strokeStyle = rgba(BONE, 0.035);
        ctx.stroke();

        paintBoulder(ctx, width * 0.035, height * 0.965, width * 0.1, height * 0.075);
        paintBoulder(ctx, width * 0.955, height * 0.975, width * 0.085, height * 0.065);
    }

    function bakeDepthFog(viewport: Viewport, simplified: boolean): void {
        const canvas = document.createElement("canvas");
        canvas.width = Math.max(1, Math.round(viewport.width * viewport.dpr));
        canvas.height = Math.max(1, Math.round(viewport.height * viewport.dpr));
        const ctx = canvas.getContext("2d");
        if (ctx === null) {
            return;
        }
        ctx.setTransform(viewport.dpr, 0, 0, viewport.dpr, 0, 0);
        const w = viewport.width;
        const h = viewport.height;

        const bottom = ctx.createLinearGradient(0, h * (simplified ? 0.64 : 0.66), 0, h);
        bottom.addColorStop(0, "rgba(3, 3, 7, 0)");
        bottom.addColorStop(0.55, simplified ? "rgba(4, 5, 10, 0.24)" : "rgba(3, 3, 7, 0.16)");
        bottom.addColorStop(1, simplified ? "rgba(3, 4, 8, 0.62)" : "rgba(2, 2, 5, 0.42)");
        ctx.fillStyle = bottom;
        ctx.fillRect(0, h * 0.64, w, h * 0.36);

        const top = ctx.createLinearGradient(0, 0, 0, h * 0.24);
        top.addColorStop(0, simplified ? "rgba(4, 5, 10, 0.32)" : "rgba(3, 3, 7, 0.26)");
        top.addColorStop(1, "rgba(3, 3, 7, 0)");
        ctx.fillStyle = top;
        ctx.fillRect(0, 0, w, h * 0.24);

        const vig = ctx.createRadialGradient(w * 0.5, h * 0.45, Math.min(w, h) * 0.3, w * 0.5, h * 0.45, Math.max(w, h) * 0.78);
        vig.addColorStop(0, "rgba(2, 2, 5, 0)");
        vig.addColorStop(0.62, "rgba(2, 2, 5, 0.13)");
        vig.addColorStop(1, simplified ? "rgba(2, 3, 7, 0.68)" : "rgba(1, 1, 3, 0.62)");
        ctx.fillStyle = vig;
        ctx.fillRect(0, 0, w, h);

        depthFogCanvas = canvas;
    }

    function rebuild(viewport: Viewport, _mode: ThemeFxEngine.PerformanceMode, simplified: boolean): void {
        dispose();
        if (viewport.width <= 0 || viewport.height <= 0) {
            return;
        }
        bakeDepthFog(viewport, simplified);
        if (simplified) {
            return;
        }
        const cssWidth = viewport.width + PAD * 2;
        const cssHeight = viewport.height + PAD * 2;
        const dpr = Math.min(viewport.dpr, 2);
        const canvas = document.createElement("canvas");
        canvas.width = Math.max(1, Math.round(cssWidth * dpr));
        canvas.height = Math.max(1, Math.round(cssHeight * dpr));
        const ctx = canvas.getContext("2d");
        if (ctx === null) {
            return;
        }
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.translate(PAD, PAD);
        paintDeepWater(ctx, viewport.width, viewport.height);
        paintFarTentacles(ctx, viewport.width, viewport.height);
        paintColossus(ctx, viewport.width, viewport.height);
        paintVault(ctx, viewport.width, viewport.height);
        paintGate(ctx, viewport.width, viewport.height);
        paintChains(ctx, viewport.width, viewport.height);
        paintPillars(ctx, viewport.width, viewport.height);
        paintLedge(ctx, viewport.width, viewport.height);
        paintSmallEyes(ctx, viewport.width, viewport.height);
        envLayer = { canvas, pad: PAD, cssWidth, cssHeight };
    }

    function draw(scene: Scene): void {
        if (envLayer === null || scene.intensity <= 0.004) {
            return;
        }
        const ctx = scene.ctx;
        const offsetX = -scene.pointer.x * 7;
        const offsetY = -scene.pointer.y * 4;
        ctx.save();
        ctx.globalAlpha = clamp(scene.intensity * 0.95, 0, 1);
        ctx.drawImage(
            envLayer.canvas,
            -envLayer.pad + offsetX,
            -envLayer.pad + offsetY,
            envLayer.cssWidth,
            envLayer.cssHeight,
        );
        ctx.restore();
    }

    function drawDepthFog(scene: Scene): void {
        if (depthFogCanvas === null || scene.intensity <= 0.004) {
            return;
        }
        scene.ctx.save();
        scene.ctx.globalAlpha = clamp(scene.intensity, 0, 1);
        scene.ctx.drawImage(depthFogCanvas, 0, 0, scene.viewport.width, scene.viewport.height);
        scene.ctx.restore();
    }

    export const Environment: CanvasLayerApi & {
        drawDepthFog(scene: Scene): void;
    } = {
        rebuild,
        draw,
        drawDepthFog,
        dispose,
    };
}
