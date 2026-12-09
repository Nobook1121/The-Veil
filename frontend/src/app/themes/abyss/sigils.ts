/**
 * 「深渊帷幕」主题 · 仪式星盘法阵层（高级版精工月相星盘 + 精简模式残缺铜版星环）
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
        const pad = 28;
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

    function paintMoonPhase(ctx: CanvasRenderingContext2D, r: number, phaseIndex: number): void {
        ctx.beginPath();
        ctx.arc(0, 0, r, 0, TAU);
        ctx.fillStyle = "rgba(8, 6, 14, 0.85)";
        ctx.fill();
        ctx.lineWidth = 0.9;
        ctx.strokeStyle = rgba(BRASS, 0.72);
        ctx.stroke();

        // 8 个标准月相（0 新月 → 4 满月 → 7 残月）
        if (phaseIndex === 0) {
            ctx.beginPath();
            ctx.arc(0, 0, r * 0.42, 0, TAU);
            ctx.strokeStyle = rgba(OXBLOOD, 0.45);
            ctx.lineWidth = 0.7;
            ctx.stroke();
            return;
        }
        ctx.save();
        ctx.beginPath();
        ctx.arc(0, 0, r * 0.88, 0, TAU);
        ctx.clip();
        ctx.fillStyle = rgba(BONE, phaseIndex === 4 ? 0.85 : 0.7);
        if (phaseIndex === 4) {
            ctx.fillRect(-r, -r, r * 2, r * 2);
        } else {
            const waxing = phaseIndex < 4;
            ctx.beginPath();
            ctx.arc(0, 0, r * 0.88, waxing ? -Math.PI * 0.5 : Math.PI * 0.5, waxing ? Math.PI * 0.5 : Math.PI * 1.5);
            ctx.fill();
            const bulge = phaseIndex === 2 || phaseIndex === 6 ? 0 : (phaseIndex === 3 || phaseIndex === 5 ? 0.52 : -0.52);
            if (bulge !== 0) {
                ctx.beginPath();
                ctx.ellipse(0, 0, r * 0.88 * Math.abs(bulge), r * 0.88, 0, 0, TAU);
                ctx.fillStyle = bulge > 0 ? rgba(BONE, 0.7) : "rgba(8, 6, 14, 0.92)";
                ctx.fill();
            }
        }
        ctx.restore();
    }

    function paintClassicTicks(ctx: CanvasRenderingContext2D, r: number): void {
        // 双层黄铜表圈与虚线辅助轨
        ctx.strokeStyle = rgba(BRASS, 0.48);
        ctx.lineWidth = 1.25;
        ctx.beginPath(); ctx.arc(0, 0, r, 0, TAU); ctx.stroke();

        ctx.strokeStyle = rgba(BONE, 0.2);
        ctx.lineWidth = 0.85;
        ctx.beginPath(); ctx.arc(0, 0, r * 0.968, 0, TAU); ctx.stroke();

        ctx.save();
        ctx.setLineDash([2.5, 5.5]);
        ctx.strokeStyle = rgba(BRASS, 0.28);
        ctx.beginPath(); ctx.arc(0, 0, r * 1.055, 0, TAU); ctx.stroke();
        ctx.restore();

        // 120 道精密星盘刻度（主/中/细三级）
        const count = 120;
        for (let i = 0; i < count; i += 1) {
            const angle = (i / count) * TAU;
            const major = i % 10 === 0;
            const medium = !major && i % 5 === 0;
            const inner = r * (major ? 0.875 : medium ? 0.918 : 0.942);
            const outer = r * (major ? 1.045 : medium ? 1.012 : 0.996);
            ctx.beginPath();
            ctx.moveTo(Math.cos(angle) * inner, Math.sin(angle) * inner);
            ctx.lineTo(Math.cos(angle) * outer, Math.sin(angle) * outer);
            ctx.lineWidth = major ? 1.8 : medium ? 1.2 : 0.8;
            ctx.strokeStyle = rgba(major ? BRASS : BONE, major ? 0.88 : medium ? 0.46 : 0.24);
            ctx.stroke();
        }

        // 八方位月相徽章环
        const moonR = clamp(r * 0.032, 4.5, 11);
        for (let i = 0; i < 8; i += 1) {
            const angle = (i / 8) * TAU - Math.PI * 0.5;
            const mx = Math.cos(angle) * r * 1.005;
            const my = Math.sin(angle) * r * 1.005;
            ctx.save();
            ctx.translate(mx, my);
            ctx.rotate(angle + Math.PI * 0.5);
            paintMoonPhase(ctx, moonR, i);
            ctx.restore();
        }

        // 四主方位星盘尖指针
        for (let i = 0; i < 4; i += 1) {
            const angle = (i / 4) * TAU - Math.PI / 2;
            const size = r * 0.03;
            ctx.save();
            ctx.translate(Math.cos(angle) * r * 0.895, Math.sin(angle) * r * 0.895);
            ctx.rotate(angle);
            ctx.beginPath();
            ctx.moveTo(size * 1.9, 0);
            ctx.lineTo(0, -size * 0.72);
            ctx.lineTo(-size * 1.2, 0);
            ctx.lineTo(0, size * 0.72);
            ctx.closePath();
            ctx.fillStyle = rgba(BRASS, 0.34);
            ctx.fill();
            ctx.lineWidth = 1.2;
            ctx.strokeStyle = rgba(BONE, 0.62);
            ctx.stroke();
            ctx.restore();
        }
    }

    function paintClassicRunes(ctx: CanvasRenderingContext2D, r: number): void {
        const count = 36;
        const fontSize = clamp(Math.round(r * 0.082), 9, 25);
        ctx.font = `600 ${fontSize}px "Cinzel", "Noto Serif SC", serif`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        for (let i = 0; i < count; i += 1) {
            const angle = (i / count) * TAU;
            ctx.save();
            ctx.translate(Math.cos(angle) * r, Math.sin(angle) * r);
            ctx.rotate(angle + Math.PI / 2);
            const accent = i % 6 === 0;
            if (accent) {
                // 节点小菱形框
                const s = fontSize * 0.82;
                ctx.beginPath();
                ctx.moveTo(0, -s); ctx.lineTo(s * 0.78, 0); ctx.lineTo(0, s); ctx.lineTo(-s * 0.78, 0);
                ctx.closePath();
                ctx.strokeStyle = rgba(BRASS, 0.36);
                ctx.lineWidth = 0.8;
                ctx.stroke();
            }
            ctx.fillStyle = accent ? rgba(BRASS, 0.92) : rgba(BONE, i % 2 === 0 ? 0.56 : 0.36);
            ctx.fillText(RUNES.charAt(i % RUNES.length), 0, 0);
            ctx.restore();

            // 符文间细小分隔菱点
            const mid = ((i + 0.5) / count) * TAU;
            ctx.fillStyle = rgba(BRASS, i % 3 === 0 ? 0.5 : 0.25);
            ctx.beginPath();
            ctx.arc(Math.cos(mid) * r, Math.sin(mid) * r, i % 3 === 0 ? 1.5 : 0.9, 0, TAU);
            ctx.fill();
        }
        ctx.lineWidth = 1.05;
        ctx.strokeStyle = rgba(BONE, 0.22);
        ctx.beginPath(); ctx.arc(0, 0, r - fontSize * 1.22, 0, TAU); ctx.stroke();
        ctx.strokeStyle = rgba(BRASS, 0.28);
        ctx.beginPath(); ctx.arc(0, 0, r + fontSize * 1.22, 0, TAU); ctx.stroke();
    }

    function paintClassicGeometry(ctx: CanvasRenderingContext2D, r: number): void {
        // 偏心黄道环（中世纪航海星盘质感）
        ctx.save();
        ctx.strokeStyle = rgba(PLUM, 0.34);
        ctx.lineWidth = 1.05;
        ctx.beginPath();
        ctx.arc(r * 0.085, -r * 0.055, r * 0.72, 0, TAU);
        ctx.stroke();
        ctx.strokeStyle = rgba(BRASS, 0.22);
        ctx.lineWidth = 0.8;
        ctx.beginPath();
        ctx.arc(-r * 0.06, r * 0.045, r * 0.62, 0, TAU);
        ctx.stroke();
        ctx.restore();

        // 非欧几里得七芒星（交织细黄铜线）
        const pts = 7;
        const starR = r * 0.78;
        ctx.beginPath();
        for (let i = 0; i <= pts; i += 1) {
            const idx = (i * 3) % pts;
            const a = (idx / pts) * TAU - Math.PI * 0.5;
            const x = Math.cos(a) * starR;
            const y = Math.sin(a) * starR;
            if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.lineWidth = 0.95;
        ctx.strokeStyle = rgba(BRASS, 0.3);
        ctx.stroke();

        // 外切七边形与顶点星徽
        ctx.beginPath();
        for (let i = 0; i <= pts; i += 1) {
            const a = (i / pts) * TAU - Math.PI * 0.5;
            const x = Math.cos(a) * starR;
            const y = Math.sin(a) * starR;
            if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.lineWidth = 0.7;
        ctx.strokeStyle = rgba(BONE, 0.16);
        ctx.stroke();

        for (let i = 0; i < pts; i += 1) {
            const a = (i / pts) * TAU - Math.PI * 0.5;
            const x = Math.cos(a) * starR;
            const y = Math.sin(a) * starR;
            ctx.beginPath();
            ctx.arc(x, y, 3.2, 0, TAU);
            ctx.fillStyle = rgba(i % 2 === 0 ? BRASS : OXBLOOD, 0.65);
            ctx.fill();
            ctx.beginPath();
            ctx.arc(x, y, 6.2, 0, TAU);
            ctx.strokeStyle = rgba(BRASS, 0.28);
            ctx.lineWidth = 0.7;
            ctx.stroke();
        }

        // 断弧内环
        const rings: number[][] = [
            [0.66, 0.2, 1.52, 1.3],
            [0.66, 3.1, 4.95, 1.0],
            [0.50, -0.5, 1.25, 1.1],
            [0.50, 2.2, 3.9, 0.9],
            [0.34, 1.8, 3.55, 1.0],
        ];
        for (const ring of rings) {
            ctx.beginPath();
            ctx.arc(0, 0, r * (ring[0] ?? 0), ring[1] ?? 0, ring[2] ?? 0);
            ctx.lineWidth = ring[3] ?? 1;
            ctx.strokeStyle = rgba(BRASS, 0.34);
            ctx.stroke();
        }

        // 双重深渊黄金/渊红对数螺线
        const turns = 2.2;
        const steps = 220;
        ctx.beginPath();
        for (let i = 0; i <= steps; i += 1) {
            const p = i / steps;
            const angle = p * TAU * turns - Math.PI * 0.42;
            const radius = r * (0.14 + 0.48 * p) * (1 + Math.sin(angle * 2.6) * 0.018);
            const x = Math.cos(angle) * radius;
            const y = Math.sin(angle) * radius;
            if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.lineWidth = 1.45;
        ctx.strokeStyle = rgba(BRASS, 0.46);
        ctx.stroke();

        ctx.beginPath();
        for (let i = 0; i <= steps; i += 1) {
            const p = i / steps;
            const angle = p * TAU * turns - Math.PI * 0.02;
            const radius = r * (0.12 + 0.46 * p) * (1 + Math.cos(angle * 3.1) * 0.02);
            const x = Math.cos(angle) * radius;
            const y = Math.sin(angle) * radius;
            if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.lineWidth = 1.05;
        ctx.strokeStyle = rgba(OXBLOOD, 0.28);
        ctx.stroke();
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
        baseRadius = Math.max(120, min * (viewport.width < 1000 ? 0.27 : 0.36)) * scale;
        centerX = viewport.width * 0.5;
        centerY = viewport.height * 0.455;
        const dpr = Math.min(viewport.dpr, 2);

        if (simplified) {
            ticksLayer = bakeRing(baseRadius * 1.04, Math.min(dpr, 1.5), paintSimplifiedOuter);
            runeLayer = bakeRing(baseRadius * 0.84, Math.min(dpr, 1.5), paintSimplifiedInner);
            return;
        }

        ticksLayer = bakeRing(baseRadius * 1.04, dpr, paintClassicTicks);
        runeLayer = bakeRing(baseRadius * 0.89, dpr, paintClassicRunes);
        starLayer = bakeRing(baseRadius * 0.74, dpr, paintClassicGeometry);

        const floatFontSize = clamp(Math.round(baseRadius * 0.078), 9, 23);
        const fontFamily = '"Cinzel", "Noto Serif SC", serif';
        brassRuneAtlas = ThemeFxEngine.createGlyphAtlas({
            glyphs: RUNES,
            fontSize: floatFontSize,
            fontFamily,
            fontWeight: "600",
            color: rgba(BRASS, 0.94),
            ratio: 2,
        });
        boneRuneAtlas = ThemeFxEngine.createGlyphAtlas({
            glyphs: RUNES,
            fontSize: floatFontSize,
            fontFamily,
            fontWeight: "500",
            color: rgba(BONE, 0.92),
            ratio: 2,
        });
    }

    function triggerEvent(detail: ThemeFxEngine.FxEventDetail): void {
        if (detail.type === "critical_success") {
            critRippleAge = 0;
        } else if (detail.type === "madness" || detail.type === "san_loss") {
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
        const count = 18;
        const fontSize = clamp(Math.round(baseRadius * 0.078), 9, 23);
        ctx.save();
        ctx.translate(cx, cy);
        for (let i = 0; i < count; i += 1) {
            const phase = i * 2.399;
            const angle = (i / count) * TAU - t * 0.022 + Math.sin(t * 0.19 + phase) * 0.016;
            const bob = Math.sin(t * 0.72 + phase) * baseRadius * 0.024;
            const radius = baseRadius * (0.9 + ((i % 3) - 1) * 0.055) + bob;
            const x = Math.cos(angle) * radius;
            const y = Math.sin(angle) * radius;
            const flicker = 0.5 + 0.5 * Math.sin(t * 1.2 + phase * 1.7);
            const lit = i % 4 === 0;
            if (lit) {
                drawGlow(ctx, BRASS, x, y, fontSize * 1.2, clamp(0.11 * flicker * scene.intensity * (1 + flare), 0, 1));
            }
            const glyph = RUNES.charAt((i * 7) % RUNES.length);
            const scale = 0.82 + (i % 4) * 0.075;
            let alpha = (lit ? 0.66 : 0.3) * (0.52 + flicker * 0.48) * scene.intensity * (1 + flare * 0.85);
            if (!lit) alpha *= 0.76;
            ctx.save();
            ctx.translate(x, y);
            ctx.rotate(angle + Math.PI / 2 + Math.sin(t * 0.62 + phase) * 0.055);
            ctx.globalAlpha = clamp(alpha, 0, 1);
            (lit ? brassRuneAtlas : boneRuneAtlas).draw(ctx, glyph, 0, 0, scale);
            ctx.restore();
        }
        ctx.restore();
    }

    function drawClassicSweepersAndOrbits(scene: Scene, cx: number, cy: number, flare: number): void {
        const ctx = scene.ctx;
        const t = scene.time;

        // 双反向彗星扫描流光
        const drawArcSweeper = (radius: number, speed: number, span: number, tone: Rgb, baseAlpha: number, lw: number) => {
            const segments = 22;
            const head = t * speed;
            const dir = speed >= 0 ? 1 : -1;
            ctx.save();
            ctx.translate(cx, cy);
            ctx.lineCap = "round";
            for (let i = 0; i < segments; i += 1) {
                const fade = 1 - i / segments;
                const a0 = head - dir * ((i + 1) / segments) * span;
                const a1 = head - dir * (i / segments) * span;
                ctx.beginPath();
                ctx.arc(0, 0, radius, Math.min(a0, a1), Math.max(a0, a1));
                ctx.lineWidth = lw * (0.45 + 0.55 * fade);
                ctx.strokeStyle = rgba(tone, baseAlpha * fade * fade * scene.intensity * (1 + flare * 1.4));
                ctx.stroke();
            }
            const hx = Math.cos(head) * radius;
            const hy = Math.sin(head) * radius;
            drawGlow(ctx, tone, hx, hy, 12 + flare * 10, clamp((baseAlpha * 1.8 + flare * 0.14) * scene.intensity, 0, 0.55));
            ctx.restore();
        };

        drawArcSweeper(baseRadius * 0.89, 0.48, Math.PI * 0.48, BRASS, 0.24, 2.5);
        drawArcSweeper(baseRadius * 0.64, -0.34, Math.PI * 0.36, flare > 0.25 ? OXBLOOD : PLUM, 0.20, 1.85);

        // 倾斜椭圆黄道微轨 + 4 枚巡行黄铜星粒
        ctx.save();
        ctx.translate(cx, cy);
        for (let k = 0; k < 2; k += 1) {
            const tilt = k === 0 ? -0.36 : 0.42;
            const rx = baseRadius * (k === 0 ? 1.14 : 0.96);
            const ry = baseRadius * (k === 0 ? 0.34 : 0.28);
            ctx.save();
            ctx.rotate(tilt + Math.sin(t * 0.08 + k * 2) * 0.04);
            ctx.beginPath();
            ctx.ellipse(0, 0, rx, ry, 0, 0, TAU);
            ctx.lineWidth = 0.85;
            ctx.strokeStyle = rgba(k === 0 ? BRASS : PLUM, (0.17 + flare * 0.16) * scene.intensity);
            ctx.stroke();

            for (let n = 0; n < 2; n += 1) {
                const orbA = t * (k === 0 ? 0.24 : -0.19) + n * Math.PI + k * 1.2;
                const ox = Math.cos(orbA) * rx;
                const oy = Math.sin(orbA) * ry;
                const depthFade = 0.45 + 0.55 * (0.5 + 0.5 * Math.sin(orbA));
                ctx.fillStyle = rgba(n === 0 ? BONE : BRASS, (0.48 + flare * 0.3) * depthFade * scene.intensity);
                ctx.beginPath();
                ctx.arc(ox, oy, (k === 0 ? 2.4 : 1.9) * (0.75 + 0.35 * depthFade), 0, TAU);
                ctx.fill();
                drawGlow(ctx, n === 0 ? BRASS : OXBLOOD, ox, oy, 11 * depthFade, 0.1 * depthFade * scene.intensity);
            }
            ctx.restore();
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
            if (critRippleAge >= 0.78) {
                critRippleAge = -1;
            } else {
                const p = critRippleAge / 0.78;
                critBoost = Math.sin(p * Math.PI);
                const r = baseRadius * (0.42 + easeOutCubic(p) * 0.96);
                ctx.save();
                ctx.strokeStyle = rgba(BRASS, (1 - p) * 0.54);
                ctx.lineWidth = 2.0 * (1 - p) + 0.5;
                ctx.beginPath();
                ctx.arc(centerX, centerY, r, 0, TAU);
                ctx.stroke();
                if (!scene.simplified) {
                    ctx.strokeStyle = rgba(BONE, (1 - p) * 0.34);
                    ctx.lineWidth = 0.9;
                    ctx.beginPath();
                    ctx.arc(centerX, centerY, r * 0.88, 0, TAU);
                    ctx.stroke();
                }
                ctx.restore();
            }
        }

        let tremorX = 0;
        let tremorY = 0;
        let madnessEnv = 0;
        if (madnessTremorAge >= 0) {
            madnessTremorAge += scene.delta;
            if (madnessTremorAge >= 2.2) {
                madnessTremorAge = -1;
            } else {
                madnessEnv = Math.sin((madnessTremorAge / 2.2) * Math.PI);
                tremorX = Math.sin(madnessTremorAge * 44) * 3.4 * madnessEnv;
                tremorY = Math.cos(madnessTremorAge * 39) * 2.4 * madnessEnv;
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

        // 高级版：微视差 + 法阵苏醒脉冲 + 三环反向旋转 + 亮环线 + 18 枚浮动符文 + 双扫描流光 + 倾斜星轨
        const cx = centerX - scene.pointer.x * 5 + tremorX;
        const cy = centerY - scene.pointer.y * 3.5 + tremorY;
        const flare = clamp(Math.pow(Math.max(0, Math.sin(t * 0.285)), 20) + critBoost * 0.9 + madnessEnv * 0.55, 0, 1.45);
        const base = 0.58 * scene.intensity * (0.88 + tideLight(t) * 0.14);

        drawGlow(ctx, BRASS, cx, cy, baseRadius * 1.54 * pulse, (0.115 + flare * 0.12) * scene.intensity);
        drawGlow(ctx, madnessEnv > 0.1 ? OXBLOOD : PLUM, cx, cy, baseRadius * 1.22 * pulse, (0.075 + madnessEnv * 0.09) * scene.intensity);

        drawLayer(ctx, ticksLayer, cx, cy, t * 0.025, base * (0.88 + flare * 0.65), pulse);
        drawLayer(ctx, runeLayer, cx, cy, -t * 0.019, base * (1.06 + flare * 0.48), pulse * 0.99);
        drawLayer(ctx, starLayer, cx, cy, t * 0.012, base * (0.94 + flare * 0.42), pulse);

        ctx.save();
        ctx.globalAlpha = (0.22 + flare * 0.42) * scene.intensity * (0.88 + tideLight(t) * 0.22);
        ctx.lineWidth = 1.25;
        ctx.strokeStyle = rgba(madnessEnv > 0.2 ? OXBLOOD : BRASS, 0.58);
        ctx.beginPath();
        ctx.arc(cx, cy, baseRadius * 0.89, 0, TAU);
        ctx.stroke();
        ctx.restore();

        drawClassicFloatingRunes(scene, cx, cy, flare);
        drawClassicSweepersAndOrbits(scene, cx, cy, flare);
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
