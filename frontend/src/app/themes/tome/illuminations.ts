/**
 * 「秘典·羊皮纸」主题 · 高级版泥金手稿与天体星盘层（仅 simplified = false 挂载绘制）
 *
 * 全部复杂几何线稿（天体星盘、八相月环、16 向波特兰航海罗盘玫瑰、黄道星座连线、
 * 四隅植物卷草花边与炼金天文符号图集）均一次性离屏烘焙，rAF 热路径只做 drawImage 与极轻路径。
 */
namespace TomeTheme {
    interface BakedLayer {
        canvas: HTMLCanvasElement;
        cssSize: number;
    }

    interface FloatingGlyph {
        x: number;
        y: number;
        glyph: string;
        scale: number;
        alpha: number;
        speed: number;
        sway: number;
        phase: number;
        angle: number;
        spin: number;
        gold: boolean;
    }

    const GLYPHS = "☉☽☿♀♂♃♄✧✦⚜✠❖✵⋆";
    const ROMAN = ["XII", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI"];

    let outerRing: BakedLayer | null = null;
    let middleRing: BakedLayer | null = null;
    let compassRose: BakedLayer | null = null;
    let frameCanvas: HTMLCanvasElement | null = null;
    let inkBlotSprite: HTMLCanvasElement | null = null;
    let sunbeamStrip: HTMLCanvasElement | null = null;
    let topGlowSprite: HTMLCanvasElement | null = null;
    let discSprite: HTMLCanvasElement | null = null;
    let bakeAttempted = false;
    let inkGlyphAtlas: ThemeFxEngine.GlyphAtlas | null = null;
    let goldGlyphAtlas: ThemeFxEngine.GlyphAtlas | null = null;
    let floatingGlyphs: FloatingGlyph[] = [];

    let bakedNight = false;
    let astrolabeRadius = 180;
    let stage: StageBounds = {
        left: 0,
        right: 1,
        top: 0,
        bottom: 1,
        width: 1,
        height: 1,
        cx: 0.5,
        cy: 0.5,
    };

    function dispose(): void {
        ThemeFxEngine.disposeCanvas2D(outerRing?.canvas ?? null);
        ThemeFxEngine.disposeCanvas2D(middleRing?.canvas ?? null);
        ThemeFxEngine.disposeCanvas2D(compassRose?.canvas ?? null);
        ThemeFxEngine.disposeCanvas2D(frameCanvas);
        ThemeFxEngine.disposeCanvas2D(inkBlotSprite);
        ThemeFxEngine.disposeCanvas2D(sunbeamStrip);
        ThemeFxEngine.disposeCanvas2D(topGlowSprite);
        ThemeFxEngine.disposeCanvas2D(discSprite);
        inkGlyphAtlas?.dispose();
        goldGlyphAtlas?.dispose();
        outerRing = null;
        middleRing = null;
        compassRose = null;
        frameCanvas = null;
        inkBlotSprite = null;
        sunbeamStrip = null;
        topGlowSprite = null;
        discSprite = null;
        bakeAttempted = false;
        inkGlyphAtlas = null;
        goldGlyphAtlas = null;
        floatingGlyphs = [];
    }

    function bakeSquare(
        radius: number,
        dpr: number,
        painter: (ctx: CanvasRenderingContext2D, r: number) => void,
    ): BakedLayer | null {
        const pad = 26;
        const cssSize = (radius + pad) * 2;
        const canvas = document.createElement("canvas");
        canvas.width = Math.max(1, Math.round(cssSize * dpr));
        canvas.height = canvas.width;
        const ctx = canvas.getContext("2d");
        if (ctx === null) return null;
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.translate(radius + pad, radius + pad);
        painter(ctx, radius);
        return { canvas, cssSize };
    }

    function paintMoonBadge(ctx: CanvasRenderingContext2D, r: number, phase: number, night: boolean): void {
        const ink = night ? NIGHT_GOLD : DAY_INK;
        const lit = night ? NIGHT_GOLD_BRIGHT : DAY_GOLD_BRIGHT;
        const shadow = night ? "rgba(18, 13, 8, 0.92)" : "rgba(86, 58, 30, 0.72)";

        ctx.beginPath();
        ctx.arc(0, 0, r, 0, TAU);
        ctx.fillStyle = shadow;
        ctx.fill();
        ctx.lineWidth = 0.85;
        ctx.strokeStyle = rgba(ink, night ? 0.72 : 0.62);
        ctx.stroke();

        if (phase === 0) return;

        ctx.save();
        ctx.beginPath();
        ctx.arc(0, 0, r * 0.86, 0, TAU);
        ctx.clip();
        ctx.fillStyle = rgba(lit, night ? 0.88 : 0.86);
        if (phase === 4) {
            ctx.fillRect(-r, -r, r * 2, r * 2);
        } else {
            const waxing = phase < 4;
            ctx.beginPath();
            ctx.arc(0, 0, r * 0.86, waxing ? -Math.PI * 0.5 : Math.PI * 0.5, waxing ? Math.PI * 0.5 : Math.PI * 1.5);
            ctx.fill();
            const bulge = phase === 2 || phase === 6 ? 0 : (phase === 3 || phase === 5 ? 0.52 : -0.52);
            if (bulge !== 0) {
                ctx.beginPath();
                ctx.ellipse(0, 0, r * 0.86 * Math.abs(bulge), r * 0.86, 0, 0, TAU);
                ctx.fillStyle = bulge > 0 ? rgba(lit, 0.86) : shadow;
                ctx.fill();
            }
        }
        ctx.restore();
    }

    /** 外环：精密经纬刻度、罗马时标、虚线天球轨与八方位月相图。 */
    function paintOuterAstrolabe(ctx: CanvasRenderingContext2D, r: number, night: boolean): void {
        const ink = night ? NIGHT_GOLD : DAY_INK;
        const gold = night ? NIGHT_GOLD_BRIGHT : DAY_GOLD;
        const wax = night ? NIGHT_WAX : DAY_WAX;

        // 双重外框线 + 点状辅助环
        ctx.strokeStyle = rgba(ink, night ? 0.68 : 0.78);
        ctx.lineWidth = 1.75;
        ctx.beginPath(); ctx.arc(0, 0, r, 0, TAU); ctx.stroke();

        ctx.strokeStyle = rgba(gold, night ? 0.62 : 0.78);
        ctx.lineWidth = 1.1;
        ctx.beginPath(); ctx.arc(0, 0, r * 0.962, 0, TAU); ctx.stroke();
        ctx.beginPath(); ctx.arc(0, 0, r * 0.875, 0, TAU); ctx.stroke();

        ctx.save();
        ctx.setLineDash([2.5, 6]);
        ctx.strokeStyle = rgba(ink, 0.52);
        ctx.lineWidth = 1.0;
        ctx.beginPath(); ctx.arc(0, 0, r * 1.045, 0, TAU); ctx.stroke();
        ctx.restore();

        // 120 道手绘铜版刻度
        for (let i = 0; i < 120; i += 1) {
            const a = (i / 120) * TAU;
            const major = i % 10 === 0;
            const mid = !major && i % 5 === 0;
            const r0 = r * (major ? 0.875 : mid ? 0.916 : 0.938);
            const r1 = r * (major ? 1.0 : 0.962);
            ctx.beginPath();
            ctx.moveTo(Math.cos(a) * r0, Math.sin(a) * r0);
            ctx.lineTo(Math.cos(a) * r1, Math.sin(a) * r1);
            ctx.lineWidth = major ? 1.65 : mid ? 1.15 : 0.78;
            ctx.strokeStyle = rgba(major ? wax : ink, major ? 0.82 : mid ? 0.62 : 0.44);
            ctx.stroke();
        }

        // 12 宫罗马数字刻字
        const fontSize = clamp(Math.round(r * 0.048), 8, 16);
        ctx.font = `600 ${fontSize}px "Cinzel", "EB Garamond", Georgia, serif`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillStyle = rgba(ink, night ? 0.66 : 0.62);
        for (let i = 0; i < 12; i += 1) {
            const a = (i / 12) * TAU - Math.PI * 0.5;
            ctx.save();
            ctx.translate(Math.cos(a) * r * 0.918, Math.sin(a) * r * 0.918);
            ctx.rotate(a + Math.PI * 0.5);
            ctx.fillText(ROMAN[i] ?? "", 0, 0);
            ctx.restore();
        }

        // 八相月环
        const moonR = clamp(r * 0.03, 4.5, 10.5);
        for (let i = 0; i < 8; i += 1) {
            const a = (i / 8) * TAU - Math.PI * 0.5 + Math.PI / 8;
            ctx.save();
            ctx.translate(Math.cos(a) * r * 1.035, Math.sin(a) * r * 1.035);
            ctx.rotate(a + Math.PI * 0.5);
            paintMoonBadge(ctx, moonR, i, night);
            ctx.restore();
        }
    }

    /** 中环：偏心黄道带、十二星座天文符号、手绘星图连线与微星点。 */
    function paintMiddleCelestial(ctx: CanvasRenderingContext2D, r: number, night: boolean): void {
        const ink = night ? NIGHT_GOLD : DAY_INK;
        const gold = night ? NIGHT_GOLD_BRIGHT : DAY_GOLD;
        const accent = night ? NIGHT_WAX : DAY_LAPIS;
        const rand = ThemeFxEngine.createSessionRandom(SEED_KEY, 42);

        // 偏心黄道双圈（模拟文艺复兴浑天仪）
        ctx.strokeStyle = rgba(accent, night ? 0.34 : 0.42);
        ctx.lineWidth = 1.1;
        ctx.beginPath(); ctx.arc(r * 0.09, -r * 0.06, r * 0.84, 0, TAU); ctx.stroke();
        ctx.lineWidth = 0.7;
        ctx.beginPath(); ctx.arc(r * 0.09, -r * 0.06, r * 0.78, 0, TAU); ctx.stroke();

        // 球面经纬虚弧（波特兰海图风向线 rhumb lines）
        ctx.strokeStyle = rgba(ink, 0.22);
        ctx.lineWidth = 0.65;
        for (let i = 0; i < 16; i += 1) {
            const a = (i / 16) * TAU;
            ctx.beginPath();
            ctx.moveTo(Math.cos(a) * r * 0.36, Math.sin(a) * r * 0.36);
            ctx.lineTo(Math.cos(a) * r * 0.98, Math.sin(a) * r * 0.98);
            ctx.stroke();
        }

        // 内接双正六边形交织十二芒星
        for (let s = 0; s < 2; s += 1) {
            ctx.beginPath();
            for (let i = 0; i <= 6; i += 1) {
                const a = (i / 6) * TAU + (s === 0 ? 0 : Math.PI / 6);
                const px = Math.cos(a) * r * 0.92;
                const py = Math.sin(a) * r * 0.92;
                if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
            }
            ctx.strokeStyle = rgba(s === 0 ? gold : ink, s === 0 ? 0.48 : 0.28);
            ctx.lineWidth = 0.85;
            ctx.stroke();
        }

        // 7 枚古典行星/炼金符号
        const planets = "☉☽☿♀♂♃♄";
        const fSize = clamp(Math.round(r * 0.066), 9, 18);
        ctx.font = `500 ${fSize}px "EB Garamond", "Noto Serif SC", serif`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        for (let i = 0; i < planets.length; i += 1) {
            const a = (i / planets.length) * TAU - Math.PI * 0.5;
            const px = Math.cos(a) * r * 0.72;
            const py = Math.sin(a) * r * 0.72;
            ctx.beginPath();
            ctx.arc(px, py, fSize * 0.72, 0, TAU);
            ctx.strokeStyle = rgba(gold, 0.42);
            ctx.lineWidth = 0.75;
            ctx.stroke();
            ctx.fillStyle = rgba(ink, 0.68);
            ctx.fillText(planets.charAt(i), px, py + 0.5);
        }

        // 4 组古典手绘星座点与虚线连缀
        for (let c = 0; c < 4; c += 1) {
            const baseA = (c / 4) * TAU + 0.4;
            const pts: Array<{ x: number; y: number }> = [];
            for (let k = 0; k < 5; k += 1) {
                const a = baseA + (k - 2) * 0.16 + (rand() - 0.5) * 0.08;
                const d = r * (0.48 + rand() * 0.36);
                pts.push({ x: Math.cos(a) * d, y: Math.sin(a) * d });
            }
            ctx.save();
            ctx.setLineDash([2.5, 3.5]);
            ctx.strokeStyle = rgba(gold, 0.55);
            ctx.lineWidth = 0.8;
            ctx.beginPath();
            for (let k = 0; k < pts.length; k += 1) {
                const p = pts[k]!;
                if (k === 0) ctx.moveTo(p.x, p.y); else ctx.lineTo(p.x, p.y);
            }
            ctx.stroke();
            ctx.restore();

            for (const p of pts) {
                ctx.fillStyle = rgba(gold, 0.85);
                ctx.beginPath();
                ctx.arc(p.x, p.y, 1.9 + rand() * 1.4, 0, TAU);
                ctx.fill();
            }
        }
    }

    /** 内核：16 向古典波特兰航海罗盘玫瑰（阴阳双面蚀刻尖针）。 */
    function paintCompassRose(ctx: CanvasRenderingContext2D, r: number, night: boolean): void {
        const ink = night ? NIGHT_GOLD : DAY_INK;
        const gold = night ? NIGHT_GOLD_BRIGHT : DAY_GOLD;
        const wax = night ? NIGHT_WAX : DAY_WAX;

        const drawNeedle = (angle: number, len: number, width: number, primary: boolean) => {
            ctx.save();
            ctx.rotate(angle);
            // 暗面半针
            ctx.beginPath();
            ctx.moveTo(0, 0);
            ctx.lineTo(len, 0);
            ctx.lineTo(len * 0.22, width);
            ctx.closePath();
            ctx.fillStyle = rgba(primary ? (night ? NIGHT_WAX : DAY_INK) : ink, primary ? 0.58 : 0.34);
            ctx.fill();
            // 亮面金箔半针
            ctx.beginPath();
            ctx.moveTo(0, 0);
            ctx.lineTo(len, 0);
            ctx.lineTo(len * 0.22, -width);
            ctx.closePath();
            ctx.fillStyle = rgba(primary ? gold : gold, primary ? 0.56 : 0.26);
            ctx.fill();
            ctx.lineWidth = 0.65;
            ctx.strokeStyle = rgba(ink, 0.55);
            ctx.beginPath();
            ctx.moveTo(0, 0);
            ctx.lineTo(len, 0);
            ctx.lineTo(len * 0.22, width);
            ctx.closePath();
            ctx.stroke();
            ctx.restore();
        };

        // 次级 8 针
        for (let i = 0; i < 8; i += 1) {
            const a = (i / 8) * TAU + Math.PI / 8;
            drawNeedle(a, r * 0.54, r * 0.065, false);
        }
        // 对角 4 针
        for (let i = 0; i < 4; i += 1) {
            const a = (i / 4) * TAU + Math.PI / 4;
            drawNeedle(a, r * 0.78, r * 0.1, false);
        }
        // 主方位 4 针（正北缀以封蜡红小菱）
        for (let i = 0; i < 4; i += 1) {
            const a = (i / 4) * TAU - Math.PI * 0.5;
            drawNeedle(a, r * 0.98, r * 0.145, true);
        }

        // 正北鸢尾/封蜡红微尖
        ctx.fillStyle = rgba(wax, 0.78);
        ctx.beginPath();
        ctx.moveTo(0, -r * 1.12);
        ctx.lineTo(r * 0.065, -r * 0.98);
        ctx.lineTo(0, -r * 0.88);
        ctx.lineTo(-r * 0.065, -r * 0.98);
        ctx.closePath();
        ctx.fill();

        // 中心黄铜同心枢轴
        ctx.beginPath();
        ctx.arc(0, 0, r * 0.18, 0, TAU);
        ctx.fillStyle = night ? "rgba(25, 19, 12, 0.92)" : "rgba(246, 236, 212, 0.85)";
        ctx.fill();
        ctx.lineWidth = 1.1;
        ctx.strokeStyle = rgba(ink, 0.65);
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(0, 0, r * 0.075, 0, TAU);
        ctx.fillStyle = rgba(wax, 0.75);
        ctx.fill();
    }

    /** 离屏烘焙四隅植物卷草花边与双线手稿页框（沿主舞台四周贴合）。 */
    function bakeManuscriptFrame(viewport: Viewport, night: boolean): void {
        if (stage.width < 320 || stage.height < 280) {
            frameCanvas = null;
            return;
        }
        const dpr = Math.min(viewport.dpr, 1.5);
        const canvas = document.createElement("canvas");
        canvas.width = Math.max(1, Math.round(viewport.width * dpr));
        canvas.height = Math.max(1, Math.round(viewport.height * dpr));
        const ctx = canvas.getContext("2d");
        if (ctx === null) return;
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

        const ink = night ? NIGHT_GOLD : DAY_INK;
        const gold = night ? NIGHT_GOLD_BRIGHT : DAY_GOLD;
        const wax = night ? NIGHT_WAX : DAY_WAX;
        const pad = 10;
        const x0 = stage.left + pad;
        const y0 = stage.top + pad;
        const x1 = stage.right - pad;
        const y1 = stage.bottom - pad;
        const w = Math.max(60, x1 - x0);
        const h = Math.max(60, y1 - y0);

        // 外细内微双线手稿页框（清晰典雅）
        ctx.strokeStyle = rgba(ink, night ? 0.34 : 0.38);
        ctx.lineWidth = 1.25;
        ctx.strokeRect(x0, y0, w, h);

        ctx.strokeStyle = rgba(gold, night ? 0.42 : 0.48);
        ctx.lineWidth = 0.9;
        ctx.strokeRect(x0 + 5, y0 + 5, w - 10, h - 10);

        // 四隅泥金卷草纹饰（对称贝塞尔涡卷 + 小叶瓣 + 菱形角扣）
        const drawCornerFlourish = (cx: number, cy: number, sx: number, sy: number) => {
            ctx.save();
            ctx.translate(cx, cy);
            ctx.scale(sx * 1.18, sy * 1.18);

            // 角扣双 L 装饰线
            ctx.strokeStyle = rgba(gold, night ? 0.78 : 0.80);
            ctx.lineWidth = 1.7;
            ctx.beginPath();
            ctx.moveTo(0, 50); ctx.lineTo(0, 0); ctx.lineTo(50, 0);
            ctx.stroke();

            // 涡卷主藤蔓（横向与纵向对称）
            ctx.strokeStyle = rgba(ink, night ? 0.66 : 0.68);
            ctx.lineWidth = 1.25;
            ctx.beginPath();
            ctx.moveTo(9, 9);
            ctx.bezierCurveTo(22, 6, 36, 16, 48, 8);
            ctx.bezierCurveTo(56, 3, 62, 11, 56, 16);
            ctx.bezierCurveTo(52, 19, 46, 16, 48, 12);
            ctx.stroke();

            ctx.beginPath();
            ctx.moveTo(9, 9);
            ctx.bezierCurveTo(6, 22, 16, 36, 8, 48);
            ctx.bezierCurveTo(3, 56, 11, 62, 16, 56);
            ctx.bezierCurveTo(19, 52, 16, 46, 12, 48);
            ctx.stroke();

            // 对角延伸嫩芽细枝
            ctx.strokeStyle = rgba(gold, night ? 0.72 : 0.72);
            ctx.lineWidth = 1.05;
            ctx.beginPath();
            ctx.moveTo(9, 9);
            ctx.quadraticCurveTo(24, 18, 30, 30);
            ctx.stroke();

            // 三枚小菱形叶片与封蜡红角星
            const drawLeaf = (lx: number, ly: number, ang: number, size: number) => {
                ctx.save();
                ctx.translate(lx, ly);
                ctx.rotate(ang);
                ctx.beginPath();
                ctx.moveTo(size, 0);
                ctx.quadraticCurveTo(0, -size * 0.45, -size * 0.6, 0);
                ctx.quadraticCurveTo(0, size * 0.45, size, 0);
                ctx.closePath();
                ctx.fillStyle = rgba(gold, night ? 0.68 : 0.64);
                ctx.fill();
                ctx.restore();
            };
            drawLeaf(26, 12, -0.25, 6.2);
            drawLeaf(12, 26, Math.PI * 0.5 + 0.25, 6.2);
            drawLeaf(32, 32, Math.PI * 0.25, 5.4);

            // 角心菱徽
            ctx.beginPath();
            ctx.moveTo(8, 1.5); ctx.lineTo(14.5, 8); ctx.lineTo(8, 14.5); ctx.lineTo(1.5, 8);
            ctx.closePath();
            ctx.fillStyle = rgba(wax, night ? 0.85 : 0.82);
            ctx.fill();
            ctx.strokeStyle = rgba(gold, night ? 0.88 : 0.86);
            ctx.lineWidth = 0.95;
            ctx.stroke();

            ctx.restore();
        };

        drawCornerFlourish(x0 + 2, y0 + 2, 1, 1);
        drawCornerFlourish(x1 - 2, y0 + 2, -1, 1);
        drawCornerFlourish(x0 + 2, y1 - 2, 1, -1);
        drawCornerFlourish(x1 - 2, y1 - 2, -1, -1);

        // 左右装订页边极淡刻点
        ctx.fillStyle = rgba(ink, night ? 0.22 : 0.2);
        const tickStep = 56;
        for (let y = y0 + 78; y < y1 - 72; y += tickStep) {
            ctx.beginPath();
            ctx.arc(x0 + 2.5, y, 1.1, 0, TAU);
            ctx.arc(x1 - 2.5, y, 1.1, 0, TAU);
            ctx.fill();
        }

        frameCanvas = canvas;
    }

    /** 预烘焙不规则铁胆墨渍扩散贴图（用于点击墨晕与大失败墨斑）。 */
    function ensureInkBlotSprite(): HTMLCanvasElement | null {
        if (inkBlotSprite !== null) return inkBlotSprite;
        const size = 128;
        const canvas = document.createElement("canvas");
        canvas.width = size;
        canvas.height = size;
        const ctx = canvas.getContext("2d");
        if (ctx === null) return null;
        const c = size * 0.5;
        const rand = ThemeFxEngine.createSessionRandom(SEED_KEY, 99);

        const core = ctx.createRadialGradient(c, c, 2, c, c, c * 0.85);
        core.addColorStop(0, "rgba(38, 22, 15, 0.72)");
        core.addColorStop(0.52, "rgba(52, 30, 18, 0.36)");
        core.addColorStop(0.82, "rgba(62, 36, 20, 0.14)");
        core.addColorStop(1, "rgba(38, 22, 15, 0)");
        ctx.fillStyle = core;
        ctx.beginPath();
        const segs = 36;
        for (let i = 0; i <= segs; i += 1) {
            const a = (i / segs) * TAU;
            const wobble = 0.72 + Math.sin(a * 5) * 0.11 + Math.cos(a * 9 + 1.2) * 0.08 + (rand() - 0.5) * 0.08;
            const px = c + Math.cos(a) * c * 0.82 * wobble;
            const py = c + Math.sin(a) * c * 0.82 * wobble;
            if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
        }
        ctx.closePath();
        ctx.fill();

        // 周围微小飞溅墨滴
        ctx.fillStyle = "rgba(42, 24, 15, 0.42)";
        for (let i = 0; i < 11; i += 1) {
            const a = rand() * TAU;
            const d = c * (0.58 + rand() * 0.3);
            ctx.beginPath();
            ctx.arc(c + Math.cos(a) * d, c + Math.sin(a) * d, 1.2 + rand() * 2.6, 0, TAU);
            ctx.fill();
        }
        inkBlotSprite = canvas;
        return canvas;
    }

    function rebuildGlyphs(mode: ThemeFxEngine.PerformanceMode, night: boolean): void {
        inkGlyphAtlas?.dispose();
        goldGlyphAtlas?.dispose();
        const fontFamily = '"EB Garamond", "Cinzel", "Noto Serif SC", serif';
        inkGlyphAtlas = ThemeFxEngine.createGlyphAtlas({
            glyphs: GLYPHS,
            fontSize: 16,
            fontFamily,
            fontWeight: "500",
            color: rgba(night ? NIGHT_DUST : DAY_INK, 0.85),
            ratio: 2,
        });
        goldGlyphAtlas = ThemeFxEngine.createGlyphAtlas({
            glyphs: GLYPHS,
            fontSize: 16,
            fontFamily,
            fontWeight: "600",
            color: rgba(night ? NIGHT_GOLD_BRIGHT : DAY_GOLD, 0.92),
            ratio: 2,
        });

        const rand = ThemeFxEngine.createSessionRandom(SEED_KEY, 77);
        const count = mode === "high" ? (stage.width < 680 ? 12 : 20) : (stage.width < 680 ? 8 : 14);
        const list: FloatingGlyph[] = [];
        for (let i = 0; i < count; i += 1) {
            // 偏向左右边栏附近的羊皮纸留白，柔和浮动
            const flank = rand() < 0.68;
            const tx = flank
                ? (rand() < 0.5 ? rand() * 0.28 : 0.72 + rand() * 0.28)
                : rand();
            list.push({
                x: stage.left + tx * stage.width,
                y: stage.top + rand() * stage.height,
                glyph: GLYPHS.charAt(Math.floor(rand() * GLYPHS.length)) || "✦",
                scale: 0.56 + rand() * 0.52,
                alpha: night ? (0.24 + rand() * 0.22) : (0.22 + rand() * 0.18),
                speed: 2.8 + rand() * 6.5,
                sway: 5 + rand() * 12,
                phase: rand() * TAU,
                angle: (rand() - 0.5) * 0.45,
                spin: (rand() - 0.5) * 0.055,
                gold: rand() < 0.55,
            });
        }
        floatingGlyphs = list;
    }

    function bakeBackdropGradients(night: boolean): void {
        const strip = document.createElement("canvas");
        strip.width = 4;
        strip.height = 256;
        const sctx = strip.getContext("2d");
        if (sctx !== null) {
            const grad = sctx.createLinearGradient(0, 0, 0, 256);
            grad.addColorStop(0, "rgba(255, 248, 220, 0.18)");
            grad.addColorStop(0.55, "rgba(255, 236, 184, 0.075)");
            grad.addColorStop(1, "rgba(255, 228, 166, 0)");
            sctx.fillStyle = grad;
            sctx.fillRect(0, 0, 4, 256);
            sunbeamStrip = strip;
        }

        const glow = document.createElement("canvas");
        glow.width = 256;
        glow.height = 256;
        const gctx = glow.getContext("2d");
        if (gctx !== null) {
            const topGlow = gctx.createRadialGradient(128, 128, 0, 128, 128, 128);
            topGlow.addColorStop(0, "rgba(255, 246, 210, 0.18)");
            topGlow.addColorStop(1, "rgba(255, 242, 198, 0)");
            gctx.fillStyle = topGlow;
            gctx.fillRect(0, 0, 256, 256);
            topGlowSprite = glow;
        }

        const disc = document.createElement("canvas");
        disc.width = 256;
        disc.height = 256;
        const dctx = disc.getContext("2d");
        if (dctx !== null) {
            const grad = dctx.createRadialGradient(128, 128, 128 * (0.08 / 1.12), 128, 128, 128);
            if (night) {
                grad.addColorStop(0, "rgba(232, 178, 86, 0.12)");
                grad.addColorStop(0.55, "rgba(182, 128, 52, 0.045)");
                grad.addColorStop(1, "rgba(0, 0, 0, 0)");
            } else {
                grad.addColorStop(0, "rgba(252, 244, 222, 0.26)");
                grad.addColorStop(0.62, "rgba(244, 230, 196, 0.11)");
                grad.addColorStop(1, "rgba(244, 230, 196, 0)");
            }
            dctx.fillStyle = grad;
            dctx.fillRect(0, 0, 256, 256);
            discSprite = disc;
        }
    }

    function rebuild(
        viewport: Viewport,
        mode: ThemeFxEngine.PerformanceMode,
        simplified: boolean,
        night: boolean,
    ): void {
        dispose();
        bakeAttempted = true;
        if (simplified || viewport.width <= 0 || viewport.height <= 0) {
            return;
        }
        bakedNight = night;
        stage = measureStageBounds(viewport.width, viewport.height);
        const minDim = Math.min(stage.width, stage.height);
        astrolabeRadius = clamp(minDim * 0.39, 130, 340);
        const dpr = Math.min(viewport.dpr, 1.5);

        outerRing = bakeSquare(astrolabeRadius * 1.02, dpr, (ctx, r) => paintOuterAstrolabe(ctx, r, night));
        middleRing = bakeSquare(astrolabeRadius * 0.82, dpr, (ctx, r) => paintMiddleCelestial(ctx, r, night));
        compassRose = bakeSquare(astrolabeRadius * 0.40, dpr, (ctx, r) => paintCompassRose(ctx, r, night));
        bakeManuscriptFrame(viewport, night);
        bakeBackdropGradients(night);
        ensureInkBlotSprite();
        rebuildGlyphs(mode, night);
    }

    function drawBaked(
        ctx: CanvasRenderingContext2D,
        layer: BakedLayer | null,
        cx: number,
        cy: number,
        rotation: number,
        alpha: number,
        scale = 1,
    ): void {
        if (layer === null || alpha <= 0.004) return;
        const size = layer.cssSize * scale;
        ctx.save();
        ctx.translate(cx, cy);
        ctx.rotate(rotation);
        ctx.globalAlpha = clamp(alpha, 0, 1);
        ctx.drawImage(layer.canvas, -size * 0.5, -size * 0.5, size, size);
        ctx.restore();
    }

    /** 日间午后窗棂斜射阳光与树影光斑 / 夜间柔和斜向烛影层次。 */
    function drawSunbeams(ctx: CanvasRenderingContext2D, frame: ThemeFxEngine.FrameState, night: boolean, strength: number): void {
        if (night || strength <= 0.02) return;
        const w = frame.viewport.width;
        const h = frame.viewport.height;
        const t = frame.time;

        ctx.save();
        ctx.globalCompositeOperation = "source-over";
        const beams = [0.12, 0.34, 0.58];
        if (sunbeamStrip !== null) {
            for (let i = 0; i < beams.length; i += 1) {
                const anchor = (beams[i] ?? 0.3) + Math.sin(t * 0.14 + i * 1.7) * 0.028;
                const topX = stage.left + stage.width * anchor;
                const slant = h * 0.42;
                const halfTop = stage.width * (0.068 + (i % 2) * 0.026);
                const halfBot = halfTop * 2.15;
                const breathe = 0.76 + 0.24 * Math.sin(t * 0.32 + i * 2.1);
                const minX = Math.min(topX - halfTop, topX + slant - halfBot);
                const maxX = Math.max(topX + halfTop, topX + slant + halfBot);

                ctx.save();
                ctx.beginPath();
                ctx.moveTo(topX - halfTop, 0);
                ctx.lineTo(topX + halfTop, 0);
                ctx.lineTo(topX + slant + halfBot, h);
                ctx.lineTo(topX + slant - halfBot, h);
                ctx.closePath();
                ctx.clip();
                ctx.globalAlpha = clamp(strength * breathe * frame.intensity, 0, 1);
                ctx.drawImage(sunbeamStrip, minX, 0, Math.max(1, maxX - minX), h);
                ctx.restore();
            }
        }
        // 顶部柔和暖光晕
        if (topGlowSprite !== null) {
            const glowR = Math.max(w, h) * 0.55;
            const gx = stage.left + stage.width * 0.24;
            const gy = -h * 0.08;
            ctx.globalAlpha = clamp(strength * frame.intensity, 0, 1);
            ctx.drawImage(topGlowSprite, gx - glowR, gy - glowR, glowR * 2, glowR * 2);
        }
        ctx.restore();
    }

    /** 绘制旋转天体星盘水印、巡行日月星粒与四隅卷草页框。 */
    function drawBackdrop(
        ctx: CanvasRenderingContext2D,
        frame: ThemeFxEngine.FrameState,
        night: boolean,
        candleStrength: number,
        critBoost: number,
        dreadBoost: number,
    ): void {
        if (frame.simplified || frame.intensity <= 0.005) return;
        if (night !== bakedNight || (!bakeAttempted && outerRing === null)) {
            rebuild(frame.viewport, frame.mode, false, night);
        }

        drawSunbeams(ctx, frame, night, candleStrength);

        const t = frame.time;
        const tremorX = dreadBoost > 0.05 ? Math.sin(t * 36) * 2.2 * dreadBoost : 0;
        const tremorY = dreadBoost > 0.05 ? Math.cos(t * 31) * 1.6 * dreadBoost : 0;
        const cx = stage.cx - frame.pointer.nx * 7 + tremorX;
        const cy = stage.cy - frame.pointer.ny * 4.5 + tremorY;
        const breathe = 1 + Math.sin(t * 0.36) * 0.01;

        ctx.save();
        // 星盘中央柔和古纸晕底，让铜版线稿在重纹理羊皮纸上清晰通透
        if (discSprite !== null) {
            const discR = astrolabeRadius * 1.12;
            ctx.save();
            ctx.globalAlpha = clamp(frame.intensity, 0, 1);
            ctx.drawImage(discSprite, cx - discR, cy - discR, discR * 2, discR * 2);
            ctx.restore();
        }

        const baseAlpha = (night ? 0.56 : 0.58) * frame.intensity * (1 + critBoost * 0.65);
        drawBaked(ctx, outerRing, cx, cy, t * 0.011, baseAlpha, breathe);
        drawBaked(ctx, middleRing, cx, cy, -t * 0.017, baseAlpha * 0.96, breathe * 0.995);

        // 内核罗盘玫瑰随指针做微幅磁针偏转
        const needleBias = Math.sin(t * 0.42) * 0.035 + frame.pointer.nx * 0.09;
        drawBaked(ctx, compassRose, cx, cy, needleBias, Math.min(0.88, baseAlpha * 1.24), breathe);
        ctx.restore();

        // 倾斜黄道金箔轨迹 + 巡行日/月双微星
        ctx.save();
        ctx.translate(cx, cy);
        if (night) ctx.globalCompositeOperation = "lighter";
        const gold = night ? NIGHT_GOLD_BRIGHT : DAY_GOLD;
        const wax = night ? NIGHT_WAX : DAY_WAX;
        ctx.save();
        ctx.rotate(-0.32 + Math.sin(t * 0.07) * 0.03);
        const rx = astrolabeRadius * 1.09;
        const ry = astrolabeRadius * 0.33;
        ctx.strokeStyle = rgba(gold, (night ? 0.36 : 0.44) * frame.intensity * (1 + critBoost));
        ctx.lineWidth = 1.1;
        ctx.beginPath();
        ctx.ellipse(0, 0, rx, ry, 0, 0, TAU);
        ctx.stroke();

        // 金日微粒与绛红/月白微粒
        for (let i = 0; i < 2; i += 1) {
            const a = t * (i === 0 ? 0.18 : -0.14) + i * Math.PI;
            const ox = Math.cos(a) * rx;
            const oy = Math.sin(a) * ry;
            const front = 0.55 + 0.45 * Math.sin(a);
            ctx.fillStyle = rgba(i === 0 ? gold : wax, (night ? 0.88 : 0.82) * front * frame.intensity);
            ctx.beginPath();
            ctx.arc(ox, oy, (i === 0 ? 4.0 : 3.2) * front, 0, TAU);
            ctx.fill();
            const gSprite = ThemeFxEngine.getGlowSprite(i === 0 ? gold : wax, 32, false);
            ctx.globalAlpha = clamp((night ? 0.52 : 0.34) * front * frame.intensity * (1 + critBoost), 0, 0.78);
            ctx.drawImage(gSprite, ox - 14, oy - 14, 28, 28);
            ctx.globalAlpha = 1;
        }
        ctx.restore();

        // 大成功瞬间：星盘外围绽放金色双环太阳爆裂纹
        if (critBoost > 0.02) {
            const r = astrolabeRadius * (0.62 + (1 - critBoost * 0.35) * 0.48);
            ctx.strokeStyle = rgba(gold, critBoost * 0.48 * frame.intensity);
            ctx.lineWidth = 1.6;
            ctx.beginPath(); ctx.arc(0, 0, r, 0, TAU); ctx.stroke();
            ctx.lineWidth = 0.85;
            ctx.beginPath(); ctx.arc(0, 0, r * 0.86, 0, TAU); ctx.stroke();
        }
        ctx.restore();

        // 四隅泥金卷草页框
        if (frameCanvas !== null) {
            ctx.save();
            ctx.globalAlpha = clamp((night ? 0.86 : 0.84) * frame.intensity, 0, 0.94);
            ctx.drawImage(
                frameCanvas,
                -frame.pointer.nx * 2.5,
                -frame.pointer.ny * 1.8,
                frame.viewport.width,
                frame.viewport.height,
            );
            ctx.restore();
        }

        // 漂浮炼金与天文手稿符号
        if (floatingGlyphs.length > 0 && inkGlyphAtlas !== null && goldGlyphAtlas !== null) {
            ctx.save();
            if (night) ctx.globalCompositeOperation = "lighter";
            for (const g of floatingGlyphs) {
                g.y -= g.speed * frame.delta;
                g.x += Math.sin(t * 0.34 + g.phase) * g.sway * frame.delta * 0.16;
                g.angle += g.spin * frame.delta;
                if (g.y < stage.top - 24) {
                    g.y = stage.bottom + 20;
                    g.x = stage.left + Math.random() * stage.width;
                }
                const glint = 0.52 + 0.48 * Math.sin(t * 1.05 + g.phase * 1.8);
                ctx.save();
                ctx.translate(g.x - frame.pointer.nx * 4, g.y - frame.pointer.ny * 2.5);
                ctx.rotate(g.angle);
                ctx.globalAlpha = clamp(g.alpha * glint * frame.intensity * (1 + critBoost * 0.85), 0, 0.72);
                (g.gold ? goldGlyphAtlas : inkGlyphAtlas).draw(ctx, g.glyph, 0, 0, g.scale);
                ctx.restore();
            }
            ctx.restore();
        }

        // SAN 损失 / 疯狂：四角淡墨丝蔓短暂渗入纸面
        if (dreadBoost > 0.02) {
            ctx.save();
            const corners: Array<[number, number, number, number]> = [
                [stage.left, stage.top, 1, 1],
                [stage.right, stage.top, -1, 1],
                [stage.left, stage.bottom, 1, -1],
                [stage.right, stage.bottom, -1, -1],
            ];
            ctx.strokeStyle = rgba(INK_WASH, dreadBoost * (night ? 0.55 : 0.38));
            ctx.lineCap = "round";
            for (const [cx0, cy0, sx, sy] of corners) {
                ctx.save();
                ctx.translate(cx0, cy0);
                ctx.scale(sx, sy);
                for (let b = 0; b < 4; b += 1) {
                    const ang = 0.2 + b * 0.36;
                    const reach = (58 + b * 24) * dreadBoost;
                    ctx.lineWidth = 1.6 - b * 0.25;
                    ctx.beginPath();
                    ctx.moveTo(0, 0);
                    ctx.quadraticCurveTo(
                        Math.cos(ang + 0.18) * reach * 0.55,
                        Math.sin(ang - 0.16) * reach * 0.55,
                        Math.cos(ang) * reach,
                        Math.sin(ang) * reach,
                    );
                    ctx.stroke();
                }
                ctx.restore();
            }
            ctx.restore();
        }
    }

    function getInkBlotSprite(): HTMLCanvasElement | null {
        return ensureInkBlotSprite();
    }

    function getStageBounds(): StageBounds {
        return stage;
    }

    export const Illuminations = {
        rebuild,
        drawBackdrop,
        getInkBlotSprite,
        getStageBounds,
        dispose,
    };
}
