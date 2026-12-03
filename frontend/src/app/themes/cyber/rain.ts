/**
 * 「赛博档案」主题 · 分层数据雨（双模式 + 单纹理 Sprite Atlas）
 *
 * - 默认（simplified = false）：沿用原版全屏三层景深数据雨（含全部字符池与琥珀数据包）；
 * - 精简模式（simplified = true）：仅在屏幕左右边缘渲染稀疏档案流，中央阅读区留白。
 * 两种模式均复用 ThemeFxEngine.createGlyphAtlas 预烘焙图集，rAF 零 fillText。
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
    }

    const GLYPH_POOLS = [
        { pool: "01", weight: 0.30 },
        { pool: "ABCDEF0123456789", weight: 0.22 },
        { pool: "abcdefghijklmnopqrstuvwxyz", weight: 0.14 },
        { pool: "#@%&*!?:;<>[]{}", weight: 0.12 },
        { pool: "檔案數據終端協議監控權限存取解密歸檔索引節點", weight: 0.22 },
    ];

    const CHARSET_POOLS: Record<string, Array<{ pool: string; weight: number }>> = {
        katakana: [{ pool: "ｱｲｳｴｵｶｷｸｹｺｻｼｽｾｿﾀﾁﾂﾃﾄﾅﾆﾇﾈﾉﾊﾋﾌﾍﾎﾏﾐﾑﾒﾓﾔﾕﾖﾗﾘﾙﾚﾛﾜﾝ", weight: 1 }],
        symbols: [{ pool: "#@%&*!?:;<>[]{}/\\|+=-_~^", weight: 1 }],
        hex: [{ pool: "0123456789ABCDEF", weight: 1 }],
        binary: [{ pool: "01", weight: 1 }],
        mixed: GLYPH_POOLS,
    };

    const CLASSIC_LAYERS = [
        { spacing: 62, size: 10, alpha: 0.30, speed: 0.62, trailMin: 10, trailMax: 20 },
        { spacing: 92, size: 13, alpha: 0.44, speed: 0.95, trailMin: 9, trailMax: 18 },
        { spacing: 148, size: 16, alpha: 0.60, speed: 1.30, trailMin: 7, trailMax: 14 },
    ];

    const SIMPLIFIED_LAYERS = [
        { spacing: 46, size: 10, alpha: 0.24, speed: 0.56, trailMin: 8, trailMax: 14 },
        { spacing: 68, size: 12, alpha: 0.38, speed: 0.88, trailMin: 7, trailMax: 13 },
        { spacing: 104, size: 15, alpha: 0.54, speed: 1.22, trailMin: 6, trailMax: 11 },
    ];

    let activeCharset = "mixed";
    let activeSimplified = false;
    let drops: Drop[] = [];
    let viewWidth = 0;
    let viewHeight = 0;
    let phosphorAtlases: Array<ThemeFxEngine.GlyphAtlas | null> = [];
    let amberAtlases: Array<ThemeFxEngine.GlyphAtlas | null> = [];
    let iceAtlases: Array<ThemeFxEngine.GlyphAtlas | null> = [];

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
        phosphorAtlases = [];
        amberAtlases = [];
        iceAtlases = [];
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
            ? -Math.random() * viewHeight * 0.6
            : -trail * layer.size - Math.random() * viewHeight * 0.35;
        return {
            x,
            y,
            speed: layer.speed * randomBetween(34, 78) * clamp(Fx.settings().rainSpeed, 0.5, 2),
            trail,
            glyphs,
            lastGlyphY: y,
            layer: layerIndex,
            warm: Math.random() < (activeSimplified ? 0.14 : 0.07),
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
            // 原版完整：全屏三层景深稀疏数据雨
            for (let layerIndex = 0; layerIndex < layers.length; layerIndex += 1) {
                const layer = layers[layerIndex];
                if (layer === undefined) continue;
                const spacing = layer.spacing / density;
                for (let x = spacing * 0.5; x < viewWidth; x += spacing) {
                    const column = x + (seeded() - 0.5) * spacing * 0.42;
                    if (column < 4 || column > viewWidth - 4) continue;
                    if (seeded() < 0.12) continue;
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
        ctx.save();

        for (let layerIndex = 0; layerIndex < layers.length; layerIndex += 1) {
            const layer = layers[layerIndex];
            if (layer === undefined) continue;
            const mainAtlas = scene.simplified && layerIndex === 0
                ? iceAtlases[layerIndex]
                : phosphorAtlases[layerIndex];
            const warmAtlas = amberAtlases[layerIndex];
            if (!mainAtlas || !warmAtlas) continue;

            for (const drop of drops) {
                if (drop.layer !== layerIndex) continue;

                drop.y += drop.speed * scene.delta;
                if (drop.y - drop.lastGlyphY >= glyphStep) {
                    drop.lastGlyphY = drop.y;
                    drop.glyphs.unshift(pickGlyph());
                    drop.glyphs.length = drop.trail;
                }

                const edgeFade = scene.simplified
                    ? clamp(1 - (Math.min(drop.x, viewWidth - drop.x) / marginWidth) * 0.65, 0.25, 1)
                    : 1;
                const layerAlpha = layer.alpha * scene.intensity * edgeFade;
                const atlas = drop.warm ? warmAtlas : mainAtlas;

                const head = drop.glyphs[0] ?? "0";
                ctx.globalAlpha = clamp(layerAlpha + 0.24, 0, 1);
                atlas.draw(ctx, head, drop.x, drop.y, 1.12);

                if (layerIndex === layers.length - 1) {
                    drawGlow(ctx, drop.warm ? AMBER : PHOSPHOR, drop.x, drop.y + layer.size * 0.35, layer.size * 1.65, layerAlpha * 0.4);
                }

                for (let index = 1; index < drop.glyphs.length; index += 1) {
                    const glyph = drop.glyphs[index];
                    if (glyph === undefined) continue;
                    const y = drop.y - index * layer.size;
                    if (y < -layer.size || y > viewHeight + layer.size) continue;
                    const fade = 1 - index / drop.glyphs.length;
                    ctx.globalAlpha = layerAlpha * fade * fade * 0.9;
                    atlas.draw(ctx, glyph, drop.x, y, 1);
                }

                if (drop.y - drop.trail * layer.size > viewHeight + 20) {
                    Object.assign(drop, createDrop(drop.x, drop.layer, false));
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
