/**
 * 「深渊帷幕」主题 · 仪式法阵层（原版完整三环螺旋 + 精简模式残缺铜版星环）
 */
namespace AbyssTheme {
    interface BakedLayer {
        canvas: HTMLCanvasElement;
        cssSize: number;
    }

    const RUNES = "ᚠᚢᚦᚨᚱᚲᚷᚹᚺᚾᛁᛃᛇᛈᛉᛊᛏᛒᛖᛗᛚᛜᛞᛟᛥᛯᛰ";

    let ticksLayer: BakedLayer | null = null;
    let runeLayer: BakedLayer | null = null;
    let starLayer: BakedLayer | null = null;
    let brassRuneAtlas: ThemeFxEngine.GlyphAtlas | null = null;
    let boneRuneAtlas: ThemeFxEngine.GlyphAtlas | null = null;
    let centerX = 0;
    let centerY = 0;
    let baseRadius = 0;

    let critRippleAge = -1;
    let madnessTremorAge = -1;

    function dispose(): void {
        ThemeFxEngine.disposeCanvas2D(ticksLayer?.canvas ?? null);
        ThemeFxEngine.disposeCanvas2D(runeLayer?.canvas ?? null);
        ThemeFxEngine.disposeCanvas2D(starLayer?.canvas ?? null);
        brassRuneAtlas?.dispose();
        boneRuneAtlas?.dispose();
        ticksLayer = null;
        runeLayer = null;
        starLayer = null;
        brassRuneAtlas = null;
        boneRuneAtlas = null;
    }

    function bakeRing(
        radius: number,
        dpr: number,
        painter: (ctx: CanvasRenderingContext2D, r: number) => void,
    ): BakedLayer | null {
        const pad = 20;
        const cssSize = (radius + pad) * 2;
        const canvas = document.createElement("canvas");
        canvas.width = Math.max(1, Math.round(cssSize * dpr));
        canvas.height = canvas.width;
        const ctx = canvas.getContext("2d");
        if (ctx === null) {
            return null;
        }
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.translate(radius + pad, radius + pad);
        painter(ctx, radius);
        return { canvas, cssSize };
    }

    function paintClassicTicks(ctx: CanvasRenderingContext2D, r: number): void {
        ctx.strokeStyle = rgba(BRASS, 0.42);
        ctx.lineWidth = 1;
        ctx.beginPath(); ctx.arc(0, 0, r, 0, TAU); ctx.stroke();

        ctx.strokeStyle = rgba(BONE, 0.16);
        ctx.beginPath(); ctx.arc(0, 0, r * 0.965, 0, TAU); ctx.stroke();

        const count = 96;
        for (let i = 0; i < count; i += 1) {
            const angle = (i / count) * TAU;
            const major = i % 8 === 0;
            const inner = r * (major ? 0.88 : 0.938);
            const outer = r * (major ? 1.05 : 0.994);
            ctx.beginPath();
            ctx.moveTo(Math.cos(angle) * inner, Math.sin(angle) * inner);
            ctx.lineTo(Math.cos(angle) * outer, Math.sin(angle) * outer);
            ctx.lineWidth = major ? 1.8 : 1;
            ctx.strokeStyle = rgba(BRASS, major ? 0.86 : 0.3);
            ctx.stroke();
        }
        for (let i = 0; i < 4; i += 1) {
            const angle = (i / 4) * TAU - Math.PI / 2;
            const size = r * 0.028;
            ctx.save();
            ctx.translate(Math.cos(angle) * r * 0.905, Math.sin(angle) * r * 0.905);
            ctx.rotate(angle);
            ctx.beginPath();
            ctx.moveTo(0, -size); ctx.lineTo(size * 1.6, 0); ctx.lineTo(0, size); ctx.lineTo(-size * 1.6, 0);
            ctx.closePath();
            ctx.lineWidth = 1.4;
            ctx.strokeStyle = rgba(BRASS, 0.58);
            ctx.stroke();
            ctx.restore();
        }
    }

    function paintClassicRunes(ctx: CanvasRenderingContext2D, r: number): void {
        const count = 34;
        const fontSize = clamp(Math.round(r * 0.085), 9, 26);
        ctx.font = `${fontSize}px "Cinzel", "Noto Serif SC", serif`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        for (let i = 0; i < count; i += 1) {
            const angle = (i / count) * TAU;
            ctx.save();
            ctx.translate(Math.cos(angle) * r, Math.sin(angle) * r);
            ctx.rotate(angle + Math.PI / 2);
            ctx.fillStyle = i % 6 === 0 ? rgba(BRASS, 0.82) : rgba(BONE, i % 2 === 0 ? 0.48 : 0.32);
            ctx.fillText(RUNES.charAt(i % RUNES.length), 0, 0);
            ctx.restore();
        }
        ctx.lineWidth = 1;
        ctx.strokeStyle = rgba(BONE, 0.18);
        ctx.beginPath(); ctx.arc(0, 0, r - fontSize * 1.35, 0, TAU); ctx.stroke();
        ctx.strokeStyle = rgba(BRASS, 0.18);
        ctx.beginPath(); ctx.arc(0, 0, r + fontSize * 1.35, 0, TAU); ctx.stroke();
    }

    function paintClassicGeometry(ctx: CanvasRenderingContext2D, r: number): void {
        const rings: number[][] = [
            [0.66, 0.2, 0.28, 1.3],
            [0.5, -0.5, 0.72, 1.1],
            [0.33, 2.4, 3.05, 1],
        ];
        for (const ring of rings) {
            ctx.beginPath();
            ctx.arc(0, 0, r * (ring[0] ?? 0), ring[1] ?? 0, ring[2] ?? 0);
            ctx.lineWidth = ring[3] ?? 1;
            ctx.strokeStyle = rgba(BRASS, 0.3);
            ctx.stroke();
        }
        const turns = 2.15;
        const steps = 220;
        ctx.beginPath();
        for (let i = 0; i <= steps; i += 1) {
            const p = i / steps;
            const angle = p * TAU * turns - Math.PI * 0.42;
            const radius = r * (0.14 + 0.46 * p) * (1 + Math.sin(angle * 2.6) * 0.018);
            const x = Math.cos(angle) * radius;
            const y = Math.sin(angle) * radius;
            if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.lineWidth = 1.5;
        ctx.strokeStyle = rgba(BRASS, 0.44);
        ctx.stroke();

        ctx.beginPath();
        for (let i = 0; i <= steps; i += 1) {
            const p = i / steps;
            const angle = p * TAU * turns - Math.PI * 0.02;
            const radius = r * (0.12 + 0.44 * p) * (1 + Math.cos(angle * 3.1) * 0.02);
            const x = Math.cos(angle) * radius;
            const y = Math.sin(angle) * radius;
            if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.lineWidth = 1;
        ctx.strokeStyle = rgba(OXBLOOD, 0.2);
        ctx.stroke();

        for (let i = 0; i < 7; i += 1) {
            const angle = (i / 7) * TAU + Math.PI * 0.16;
            ctx.beginPath();
            ctx.moveTo(Math.cos(angle) * r * 0.52, Math.sin(angle) * r * 0.52);
            ctx.lineTo(Math.cos(angle) * r * 0.63, Math.sin(angle) * r * 0.63);
            ctx.lineWidth = 1.2;
            ctx.strokeStyle = rgba(BONE, i % 2 === 0 ? 0.2 : 0.12);
            ctx.stroke();
        }
    }

    function paintSimplifiedOuter(ctx: CanvasRenderingContext2D, r: number): void {
        ctx.strokeStyle = rgba(BRASS, 0.36);
        ctx.lineWidth = 1.1;
        for (const [a0, a1] of [[0.12, 1.88], [2.24, 4.12], [4.55, 5.95]] as Array<[number, number]>) {
            ctx.beginPath(); ctx.arc(0, 0, r, a0, a1); ctx.stroke();
        }
        ctx.strokeStyle = rgba(BONE, 0.14);
        ctx.lineWidth = 0.8;
        ctx.beginPath(); ctx.arc(0, 0, r * 0.94, 0, TAU); ctx.stroke();
        for (let i = 0; i < 72; i += 1) {
            const angle = (i / 72) * TAU;
            const major = i % 6 === 0;
            ctx.beginPath();
            ctx.moveTo(Math.cos(angle) * r * (major ? 0.88 : 0.935), Math.sin(angle) * r * (major ? 0.88 : 0.935));
            ctx.lineTo(Math.cos(angle) * r * (major ? 1.03 : 0.985), Math.sin(angle) * r * (major ? 1.03 : 0.985));
            ctx.lineWidth = major ? 1.4 : 0.8;
            ctx.strokeStyle = rgba(BRASS, major ? 0.62 : 0.24);
            ctx.stroke();
        }
    }

    function paintSimplifiedInner(ctx: CanvasRenderingContext2D, r: number): void {
        const count = 24;
        const fontSize = clamp(Math.round(r * 0.085), 9, 20);
        ctx.font = `500 ${fontSize}px "Cinzel", "Noto Serif SC", serif`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        for (let i = 0; i < count; i += 1) {
            if (i % 7 === 2) continue;
            const angle = (i / count) * TAU;
            ctx.save();
            ctx.translate(Math.cos(angle) * r, Math.sin(angle) * r);
            ctx.rotate(angle + Math.PI / 2);
            ctx.fillStyle = i % 4 === 0 ? rgba(BRASS, 0.62) : rgba(BONE, 0.3);
            ctx.fillText(RUNES.charAt(i % RUNES.length), 0, 0);
            ctx.restore();
        }
        ctx.strokeStyle = rgba(BRASS, 0.26);
        ctx.lineWidth = 1;
        ctx.beginPath(); ctx.arc(0, 0, r * 0.72, 0.4, 2.5); ctx.stroke();
        ctx.beginPath(); ctx.arc(0, 0, r * 0.72, 3.6, 5.4); ctx.stroke();
    }

    function rebuild(viewport: Viewport, _mode: ThemeFxEngine.PerformanceMode, simplified: boolean): void {
        dispose();
        const min = Math.min(viewport.width, viewport.height);
        const scale = clamp(AbyssFx.settings().sigilScale, 0.7, 1.3);
        baseRadius = Math.max(120, min * (viewport.width < 1000 ? 0.27 : 0.35)) * scale;
        centerX = viewport.width * 0.5;
        centerY = viewport.height * 0.46;
        const dpr = Math.min(viewport.dpr, 2);

        if (simplified) {
            ticksLayer = bakeRing(baseRadius * 1.04, Math.min(dpr, 1.5), paintSimplifiedOuter);
            runeLayer = bakeRing(baseRadius * 0.84, Math.min(dpr, 1.5), paintSimplifiedInner);
            return;
        }

        ticksLayer = bakeRing(baseRadius * 1.04, dpr, paintClassicTicks);
        runeLayer = bakeRing(baseRadius * 0.9, dpr, paintClassicRunes);
        starLayer = bakeRing(baseRadius * 0.76, dpr, paintClassicGeometry);

        const floatFontSize = clamp(Math.round(baseRadius * 0.08), 9, 24);
        const fontFamily = '"Cinzel", "Noto Serif SC", serif';
        brassRuneAtlas = ThemeFxEngine.createGlyphAtlas({
            glyphs: RUNES,
            fontSize: floatFontSize,
            fontFamily,
            color: rgba(BRASS, 0.92),
            ratio: 2,
        });
        boneRuneAtlas = ThemeFxEngine.createGlyphAtlas({
            glyphs: RUNES,
            fontSize: floatFontSize,
            fontFamily,
            color: rgba(BONE, 0.92),
            ratio: 2,
        });
    }

    function triggerEvent(detail: ThemeFxEngine.FxEventDetail): void {
        if (detail.type === "critical_success") {
            critRippleAge = 0;
        } else if (detail.type === "madness") {
            madnessTremorAge = 0;
        }
    }

    function drawLayer(
        ctx: CanvasRenderingContext2D,
        layer: BakedLayer | null,
        cx: number,
        cy: number,
        rotation: number,
        alpha: number,
        scale: number,
    ): void {
        if (layer === null || alpha <= 0.004) return;
        ctx.save();
        ctx.translate(cx, cy);
        ctx.rotate(rotation);
        const size = layer.cssSize * scale;
        ctx.globalAlpha = clamp(alpha, 0, 1);
        ctx.drawImage(layer.canvas, -size * 0.5, -size * 0.5, size, size);
        ctx.restore();
    }

    function drawClassicFloatingRunes(scene: Scene, cx: number, cy: number, flare: number): void {
        if (brassRuneAtlas === null || boneRuneAtlas === null) return;
        const ctx = scene.ctx;
        const t = scene.time;
        const count = 16;
        const fontSize = clamp(Math.round(baseRadius * 0.08), 9, 24);
        ctx.save();
        ctx.translate(cx, cy);
        for (let i = 0; i < count; i += 1) {
            const phase = i * 2.399;
            const angle = (i / count) * TAU - t * 0.021 + Math.sin(t * 0.18 + phase) * 0.014;
            const bob = Math.sin(t * 0.7 + phase) * baseRadius * 0.024;
            const radius = baseRadius * (0.9 + ((i % 3) - 1) * 0.05) + bob;
            const x = Math.cos(angle) * radius;
            const y = Math.sin(angle) * radius;
            const flicker = 0.5 + 0.5 * Math.sin(t * 1.15 + phase * 1.7);
            const lit = i % 5 === 0;
            if (lit) {
                drawGlow(ctx, BRASS, x, y, fontSize * 1.1, clamp(0.1 * flicker * scene.intensity * (1 + flare), 0, 1));
            }
            const glyph = RUNES.charAt((i * 7) % RUNES.length);
            const scale = 0.84 + (i % 4) * 0.07;
            let alpha = (lit ? 0.62 : 0.3) * (0.55 + flicker * 0.45) * scene.intensity * (1 + flare * 0.85);
            if (!lit) alpha *= 0.78;
            ctx.save();
            ctx.translate(x, y);
            ctx.rotate(angle + Math.PI / 2 + Math.sin(t * 0.6 + phase) * 0.05);
            ctx.globalAlpha = clamp(alpha, 0, 1);
            (lit ? brassRuneAtlas : boneRuneAtlas).draw(ctx, glyph, 0, 0, scale);
            ctx.restore();
        }
        ctx.restore();
    }

    function drawClassicSweeper(scene: Scene, cx: number, cy: number, flare: number): void {
        const ctx = scene.ctx;
        const radius = baseRadius * 0.9;
        const segments = 26;
        const span = Math.PI * 0.5;
        const head = scene.time * 0.55;
        ctx.save();
        ctx.translate(cx, cy);
        for (let i = 0; i < segments; i += 1) {
            const fade = 1 - i / segments;
            const alpha = 0.1 * fade * fade * scene.intensity * (1 + flare * 1.4);
            const from = head - (i / segments) * span;
            ctx.beginPath();
            ctx.arc(0, 0, radius, from - span / segments, from);
            ctx.lineWidth = 2;
            ctx.strokeStyle = rgba(BRASS, alpha);
            ctx.stroke();
        }
        ctx.restore();
    }

    function draw(scene: Scene): void {
        if (scene.intensity <= 0.005 || baseRadius <= 0) return;
        const ctx = scene.ctx;
        const t = scene.time;
        const pulse = tide(t);

        let critBoost = 0;
        if (critRippleAge >= 0) {
            critRippleAge += scene.delta;
            if (critRippleAge >= 0.65) {
                critRippleAge = -1;
            } else {
                const p = critRippleAge / 0.65;
                critBoost = Math.sin(p * Math.PI);
                const r = baseRadius * (0.45 + easeOutCubic(p) * 0.85);
                ctx.save();
                ctx.strokeStyle = rgba(BRASS, (1 - p) * 0.44);
                ctx.lineWidth = 1.6 * (1 - p) + 0.5;
                ctx.beginPath();
                ctx.arc(centerX, centerY, r, 0, TAU);
                ctx.stroke();
                ctx.restore();
            }
        }

        let tremorX = 0;
        let tremorY = 0;
        if (madnessTremorAge >= 0) {
            madnessTremorAge += scene.delta;
            if (madnessTremorAge >= 2.2) {
                madnessTremorAge = -1;
            } else {
                const env = Math.sin((madnessTremorAge / 2.2) * Math.PI);
                tremorX = Math.sin(madnessTremorAge * 44) * 3.2 * env;
                tremorY = Math.cos(madnessTremorAge * 39) * 2.2 * env;
            }
        }

        if (scene.simplified) {
            const cx = centerX - scene.pointer.x * 4 + tremorX;
            const cy = centerY - scene.pointer.y * 3 + tremorY;
            const baseAlpha = (0.24 + critBoost * 0.34) * scene.intensity * (0.9 + tideLight(t) * 0.1);
            drawLayer(ctx, ticksLayer, cx, cy, t * 0.018, baseAlpha * 0.9, pulse);
            drawLayer(ctx, runeLayer, cx, cy, -t * 0.013, baseAlpha * 0.82, pulse * 0.99);
            return;
        }

        // 原版完整：法阵苏醒脉冲 + 柔光 + 三环反向旋转 + 亮环线 + 16 枚独立浮动符文 + 扫描流光
        const cx = centerX + tremorX;
        const cy = centerY + tremorY;
        const flare = clamp(Math.pow(Math.max(0, Math.sin(t * 0.285)), 22) + critBoost * 0.85, 0, 1.4);
        const base = 0.42 * scene.intensity * (0.9 + tideLight(t) * 0.1);

        // 背后柔光与自发光（使用预烘焙光晕贴图，性能更高且观感一致）
        drawGlow(ctx, BRASS, cx, cy, baseRadius * 1.45 * pulse, (0.065 + flare * 0.095) * scene.intensity);
        drawGlow(ctx, PLUM, cx, cy, baseRadius * 1.15 * pulse, 0.035 * scene.intensity);

        drawLayer(ctx, ticksLayer, cx, cy, t * 0.028, base * (0.86 + flare * 0.7), pulse);
        drawLayer(ctx, runeLayer, cx, cy, -t * 0.021, base * (1.05 + flare * 0.5), pulse * 0.99);
        drawLayer(ctx, starLayer, cx, cy, t * 0.011, base * (0.9 + flare * 0.4), pulse);

        ctx.save();
        ctx.globalAlpha = (0.2 + flare * 0.45) * scene.intensity * (0.9 + tideLight(t) * 0.2);
        ctx.lineWidth = 1.4;
        ctx.strokeStyle = rgba(BRASS, 0.55);
        ctx.beginPath();
        ctx.arc(cx, cy, baseRadius * 0.9, 0, TAU);
        ctx.stroke();
        ctx.restore();

        drawClassicFloatingRunes(scene, cx, cy, flare);
        drawClassicSweeper(scene, cx, cy, flare);
    }

    export const Sigils: CanvasLayerApi & {
        triggerEvent(detail: ThemeFxEngine.FxEventDetail): void;
    } = {
        rebuild,
        draw,
        dispose,
        triggerEvent,
    };
}
