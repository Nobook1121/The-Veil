/**
 * 「赛博档案」主题 · 分层光学数据雨（高级版精修 + 精简模式 + 单纹理 Sprite Atlas）
 *
 * - 高级版（simplified = false）：全屏三层景深数据雨（远景冰蓝 + 中景磷青 + 前景磷青 + 琥珀加密包），
 *   新增白炽磷光激励首字图集、微弱水平数据握手连线与中央阅读区柔化衰减，兼顾丰盈纵深与高可读性；
 * - 精简模式（simplified = true）：保持仅在屏幕左右边缘渲染稀疏档案流不变。
 * 全部字符复用 ThemeFxEngine.createGlyphAtlas 预烘焙图集，rAF 零 fillText。
 */
namespace CyberTheme {
    interface Drop {
        x: number;
        y: number;
        speed: number;
        trail: number;
        glyphs: string[];
        lastGlyphY: number;
        layer: number;
        warm: boolean;
        cool: boolean;
    }

    const GLYPH_POOLS = [
        { pool: "01", weight: 0.28 },
        { pool: "ABCDEF0123456789", weight: 0.24 },
        { pool: "abcdefghijklmnopqrstuvwxyz", weight: 0.12 },
        { pool: "#@%&*!?:;<>[]{}", weight: 0.12 },
        { pool: "檔案數據終端協議監控權限存取解密歸檔索引節點密鑰異常", weight: 0.24 },
    ];

    const CHARSET_POOLS: Record<string, Array<{ pool: string; weight: number }>> = {
        katakana: [{ pool: "ｱｲｳｴｵｶｷｸｹｺｻｼｽｾｿﾀﾁﾂﾃﾄﾅﾆﾇﾈﾉﾊﾋﾌﾍﾎﾏﾐﾑﾒﾓﾔﾕﾖﾗﾘﾙﾚﾛﾜﾝ", weight: 1 }],
        symbols: [{ pool: "#@%&*!?:;<>[]{}/\\|+=-_~^", weight: 1 }],
        hex: [{ pool: "0123456789ABCDEF", weight: 1 }],
        binary: [{ pool: "01", weight: 1 }],
        mixed: GLYPH_POOLS,
    };

    const CLASSIC_LAYERS = [
        { spacing: 46, size: 10, alpha: 0.38, speed: 0.62, trailMin: 12, trailMax: 22 },
        { spacing: 72, size: 13, alpha: 0.58, speed: 0.96, trailMin: 10, trailMax: 19 },
        { spacing: 118, size: 16, alpha: 0.78, speed: 1.32, trailMin: 9, trailMax: 16 },
    ];

    const SIMPLIFIED_LAYERS = [
        { spacing: 46, size: 10, alpha: 0.24, speed: 0.56, trailMin: 8, trailMax: 14 },
        { spacing: 68, size: 12, alpha: 0.38, speed: 0.88, trailMin: 7, trailMax: 13 },
        { spacing: 104, size: 15, alpha: 0.54, speed: 1.22, trailMin: 6, trailMax: 11 },
    ];

    const HEAD_WHITE: Rgb = { r: 224, g: 255, b: 246 };
    const HEAD_AMBER: Rgb = { r: 255, g: 236, b: 186 };

    let activeCharset = "mixed";
    let activeSimplified = false;
    let drops: Drop[] = [];
    let viewWidth = 0;
    let viewHeight = 0;
    let phosphorAtlases: Array<ThemeFxEngine.GlyphAtlas | null> = [];
    let amberAtlases: Array<ThemeFxEngine.GlyphAtlas | null> = [];
    let iceAtlases: Array<ThemeFxEngine.GlyphAtlas | null> = [];
    let headWhiteAtlases: Array<ThemeFxEngine.GlyphAtlas | null> = [];
    let headAmberAtlases: Array<ThemeFxEngine.GlyphAtlas | null> = [];

    function layersConfig() {
        return activeSimplified ? SIMPLIFIED_LAYERS : CLASSIC_LAYERS;
    }

    function allGlyphsForCharset(charset: string): string {
        const pools = CHARSET_POOLS[charset] || GLYPH_POOLS;
        return pools.map((entry) => entry.pool).join("");
    }

    function pickGlyph(): string {
        const pools = CHARSET_POOLS[activeCharset] || GLYPH_POOLS;
        let roll = Math.random();
        for (const entry of pools) {
            if (roll < entry.weight) {
                return entry.pool.charAt(Math.floor(Math.random() * entry.pool.length));
            }
            roll -= entry.weight;
        }
        return "0";
    }

    function disposeAtlases(): void {
        for (const atlas of phosphorAtlases) atlas?.dispose();
        for (const atlas of amberAtlases) atlas?.dispose();
        for (const atlas of iceAtlases) atlas?.dispose();
        for (const atlas of headWhiteAtlases) atlas?.dispose();
        for (const atlas of headAmberAtlases) atlas?.dispose();
        phosphorAtlases = [];
        amberAtlases = [];
        iceAtlases = [];
        headWhiteAtlases = [];
        headAmberAtlases = [];
    }

    function ensureAtlases(): void {
        const layers = layersConfig();
        if (phosphorAtlases.length === layers.length) {
            return;
        }
        disposeAtlases();
        const glyphs = allGlyphsForCharset(activeCharset);
        const fontFamily = '"Share Tech Mono", "Cascadia Mono", Consolas, monospace';
        for (const layer of layers) {
            phosphorAtlases.push(
                ThemeFxEngine.createGlyphAtlas({
                    glyphs,
                    fontSize: layer.size,
                    fontFamily,
                    color: rgba(PHOSPHOR, 1),
                    ratio: 2,
                }),
            );
            amberAtlases.push(
                ThemeFxEngine.createGlyphAtlas({
                    glyphs,
                    fontSize: layer.size,
                    fontFamily,
                    color: rgba(AMBER, 1),
                    ratio: 2,
                }),
            );
            iceAtlases.push(
                ThemeFxEngine.createGlyphAtlas({
                    glyphs,
                    fontSize: layer.size,
                    fontFamily,
                    color: rgba(ICE, 1),
                    ratio: 2,
                }),
            );
            if (!activeSimplified) {
                headWhiteAtlases.push(
                    ThemeFxEngine.createGlyphAtlas({
                        glyphs,
                        fontSize: layer.size,
                        fontFamily,
                        fontWeight: "600",
                        color: rgba(HEAD_WHITE, 1),
                        ratio: 2,
                    }),
                );
                headAmberAtlases.push(
                    ThemeFxEngine.createGlyphAtlas({
                        glyphs,
                        fontSize: layer.size,
                        fontFamily,
                        fontWeight: "600",
                        color: rgba(HEAD_AMBER, 1),
                        ratio: 2,
                    }),
                );
            }
        }
    }

    function createDrop(x: number, layerIndex: number, initial: boolean): Drop {
        const layer = layersConfig()[layerIndex];
        if (layer === undefined) {
            throw new Error("invalid cyber stream layer");
        }
        const trail = randomInt(layer.trailMin, layer.trailMax);
        const glyphs: string[] = [];
        for (let i = 0; i < trail; i += 1) {
            glyphs.push(pickGlyph());
        }
        const y = initial
            ? Math.random() * viewHeight * 1.15 - viewHeight * 0.25
            : -trail * layer.size - Math.random() * viewHeight * 0.35;
        const warmChance = activeSimplified ? 0.14 : (layerIndex === 2 ? 0.14 : 0.08);
        const warm = Math.random() < warmChance;
        const cool = !warm && !activeSimplified && (layerIndex === 0 ? Math.random() < 0.65 : Math.random() < 0.14);
        return {
            x,
            y,
            speed: layer.speed * randomBetween(34, 78) * clamp(Fx.settings().rainSpeed, 0.5, 2),
            trail,
            glyphs,
            lastGlyphY: y,
            layer: layerIndex,
            warm,
            cool,
        };
    }

    function rebuild(viewport: Viewport, mode: ThemeFxEngine.PerformanceMode, simplified: boolean): void {
        viewWidth = viewport.width;
        viewHeight = viewport.height;
        const density = clamp(Fx.settings().rainDensity, 0.3, 1);
        const nextCharset = Fx.settings().charset || "mixed";
        if (activeCharset !== nextCharset || activeSimplified !== simplified) {
            activeCharset = nextCharset;
            activeSimplified = simplified;
            disposeAtlases();
        }
        ensureAtlases();

        const seeded = createSessionRandom(0xc1be);
        drops = [];
        const layers = layersConfig();

        if (!simplified) {
            for (let layerIndex = 0; layerIndex < layers.length; layerIndex += 1) {
                const layer = layers[layerIndex];
                if (layer === undefined) continue;
                const spacing = layer.spacing / density;
                for (let x = spacing * 0.45; x < viewWidth; x += spacing) {
                    const column = x + (seeded() - 0.5) * spacing * 0.42;
                    if (column < 4 || column > viewWidth - 4) continue;
                    if (seeded() < 0.1) continue;
                    drops.push(createDrop(column, layerIndex, true));
                }
            }
            return;
        }

        // 精简模式：仅在屏幕左右边缘渲染稀疏流
        const narrow = viewWidth < 960;
        const bandWidth = narrow ? Math.min(72, viewWidth * 0.1) : Math.min(240, viewWidth * 0.175);
        const tierDensity = mode === "high" ? density : density * 0.76;
        const activeLayers = mode === "high" ? layers.length : 2;
        const bands: Array<[number, number]> = [
            [12, Math.max(24, bandWidth)],
            [Math.min(viewWidth - 24, viewWidth - bandWidth), viewWidth - 12],
        ];
        for (let layerIndex = 0; layerIndex < activeLayers; layerIndex += 1) {
            const layer = layers[layerIndex];
            if (layer === undefined) continue;
            const spacing = layer.spacing / Math.max(0.3, tierDensity);
            for (const [startX, endX] of bands) {
                for (let x = startX + spacing * 0.35; x < endX; x += spacing) {
                    const column = clamp(x + (seeded() - 0.5) * spacing * 0.36, startX, endX);
                    if (seeded() < 0.16) continue;
                    drops.push(createDrop(column, layerIndex, true));
                }
            }
        }
    }

    function draw(scene: Scene): void {
        if (drops.length === 0) {
            return;
        }
        ensureAtlases();
        const ctx = scene.ctx;
        const layers = layersConfig();
        const glyphStep = scene.simplified ? 6.5 : 5.5;
        const marginWidth = Math.max(80, Math.min(240, viewWidth * 0.175));
        const fxIntensity = clamp(Fx.settings().intensity, 0.2, 1);
        const foregroundHeads: Array<{ x: number; y: number; warm: boolean }> = [];
        ctx.save();

        for (let layerIndex = 0; layerIndex < layers.length; layerIndex += 1) {
            const layer = layers[layerIndex];
            if (layer === undefined) continue;
            const pAtlas = phosphorAtlases[layerIndex];
            const iAtlas = iceAtlases[layerIndex];
            const aAtlas = amberAtlases[layerIndex];
            const hwAtlas = headWhiteAtlases[layerIndex] ?? null;
            const haAtlas = headAmberAtlases[layerIndex] ?? null;
            if (!pAtlas || !iAtlas || !aAtlas) continue;

            for (const drop of drops) {
                if (drop.layer !== layerIndex) continue;

                drop.y += drop.speed * scene.delta;
                if (drop.y - drop.lastGlyphY >= glyphStep) {
                    drop.lastGlyphY = drop.y;
                    drop.glyphs.unshift(pickGlyph());
                    drop.glyphs.length = drop.trail;
                    // 高级版：尾迹偶发随机比特翻转，更有实时解密终端感
                    if (!scene.simplified && drop.trail > 5 && Math.random() < 0.28) {
                        const flipIdx = randomInt(2, drop.trail - 2);
                        drop.glyphs[flipIdx] = pickGlyph();
                    }
                }

                let spatialFade = 1;
                if (scene.simplified) {
                    spatialFade = clamp(1 - (Math.min(drop.x, viewWidth - drop.x) / marginWidth) * 0.65, 0.25, 1);
                } else {
                    // 中央阅读区轻微柔和衰减（0.64），双侧饱满（1.16），兼顾层次与正文清晰度
                    const centerNorm = Math.abs(drop.x / Math.max(1, viewWidth) - 0.5) * 2;
                    spatialFade = lerp(0.64, 1.16, clamp(centerNorm * 1.15, 0, 1));
                }

                const layerAlpha = layer.alpha * scene.intensity * spatialFade * (scene.simplified ? 1 : (0.76 + fxIntensity * 0.42));
                const mainAtlas = (scene.simplified && layerIndex === 0) || drop.cool ? iAtlas : pAtlas;
                const bodyAtlas = drop.warm ? aAtlas : mainAtlas;

                const head = drop.glyphs[0] ?? "0";
                const headAtlas = !scene.simplified && layerIndex >= 1
                    ? (drop.warm ? (haAtlas ?? aAtlas) : (hwAtlas ?? bodyAtlas))
                    : bodyAtlas;

                ctx.globalAlpha = clamp(layerAlpha + (layerIndex === 2 ? 0.3 : 0.22), 0, 1);
                headAtlas.draw(ctx, head, drop.x, drop.y, layerIndex === 2 && !scene.simplified ? 1.18 : 1.1);

                if (layerIndex === layers.length - 1) {
                    drawGlow(
                        ctx,
                        drop.warm ? AMBER : drop.cool ? ICE : PHOSPHOR,
                        drop.x,
                        drop.y + layer.size * 0.25,
                        layer.size * (scene.simplified ? 1.65 : 2.35),
                        layerAlpha * (scene.simplified ? 0.4 : 0.68),
                    );
                    if (!scene.simplified && drop.y > 40 && drop.y < viewHeight - 40) {
                        foregroundHeads.push({ x: drop.x, y: drop.y, warm: drop.warm });
                    }
                } else if (!scene.simplified && layerIndex === 1 && drop.warm) {
                    drawGlow(ctx, AMBER, drop.x, drop.y, layer.size * 1.45, layerAlpha * 0.34);
                }

                for (let index = 1; index < drop.glyphs.length; index += 1) {
                    const glyph = drop.glyphs[index];
                    if (glyph === undefined) continue;
                    const y = drop.y - index * layer.size;
                    if (y < -layer.size || y > viewHeight + layer.size) continue;
                    const fade = 1 - index / drop.glyphs.length;
                    ctx.globalAlpha = clamp(layerAlpha * fade * fade * 0.92, 0, 0.95);
                    bodyAtlas.draw(ctx, glyph, drop.x, y, 1);
                }

                if (drop.y - drop.trail * layer.size > viewHeight + 20) {
                    Object.assign(drop, createDrop(drop.x, drop.layer, false));
                }
            }
        }

        // 高级版：相邻前景数据流头部经过同高度时闪现极细水平同步连线
        if (!scene.simplified && foregroundHeads.length > 1) {
            ctx.globalCompositeOperation = "lighter";
            ctx.lineWidth = 0.75;
            let links = 0;
            for (let i = 0; i < foregroundHeads.length && links < 4; i += 1) {
                const a = foregroundHeads[i];
                if (!a) continue;
                for (let j = i + 1; j < foregroundHeads.length && links < 4; j += 1) {
                    const b = foregroundHeads[j];
                    if (!b) continue;
                    const dy = Math.abs(a.y - b.y);
                    const dx = Math.abs(a.x - b.x);
                    if (dy < 26 && dx > 48 && dx < 220) {
                        const prox = (1 - dy / 26) * (1 - dx / 220);
                        ctx.globalAlpha = prox * 0.44 * scene.intensity;
                        ctx.strokeStyle = rgba(a.warm || b.warm ? AMBER : PHOSPHOR, 1);
                        ctx.beginPath();
                        ctx.moveTo(a.x, a.y);
                        ctx.lineTo(b.x, b.y);
                        ctx.stroke();
                        links += 1;
                    }
                }
            }
        }
        ctx.restore();
    }

    function invalidateGlyphs(): void {
        disposeAtlases();
    }

    export const Rain: CanvasLayerApi & {
        invalidateGlyphs(): void;
    } = {
        rebuild,
        draw,
        dispose: disposeAtlases,
        invalidateGlyphs,
    };
}
