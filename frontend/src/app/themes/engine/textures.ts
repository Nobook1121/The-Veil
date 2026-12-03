/**
 * 统一特效主题底座 · 离屏纹理烘焙与 Sprite Atlas 缓存
 *
 * 性能红线：
 * 1. 彻底消灭全屏实时 SVG <feTurbulence> 平铺，改为一次性离屏 Canvas 烘焙静态噪声 PNG；
 * 2. 禁止在 rAF 热路径内每帧调用 fillText / createRadialGradient，所有字形与柔光粒子均走
 *    预烘焙 Sprite Atlas / 贴图缓存，单帧只做 drawImage。
 */
namespace ThemeFxEngine {
    export interface NoiseTextureOptions {
        key: string;
        size?: number;
        /** 颗粒底色 RGB（默认中性灰）。 */
        tint?: Rgb;
        /** 最大颗粒透明度（0 → 1）。 */
        alpha?: number;
        /** 纤维横纵条纹权重（0 表示纯噪点，0.35 适合羊皮纸细纤维）。 */
        fiber?: number;
        seed?: number;
    }

    export interface GlyphAtlasEntry {
        sx: number;
        sy: number;
        sw: number;
        sh: number;
        cssWidth: number;
        cssHeight: number;
    }

    export interface GlyphAtlas {
        readonly canvas: HTMLCanvasElement;
        readonly ratio: number;
        get(glyph: string): GlyphAtlasEntry | undefined;
        draw(
            ctx: CanvasRenderingContext2D,
            glyph: string,
            cx: number,
            cy: number,
            scale?: number,
        ): boolean;
        dispose(): void;
    }

    export interface GlyphAtlasConfig {
        glyphs: string;
        fontSize: number;
        fontFamily: string;
        fontWeight?: string;
        color: string;
        ratio?: number;
        padding?: number;
    }

    const noiseUrlCache = new Map<string, string>();
    const glowSpriteCache = new Map<string, HTMLCanvasElement>();

    function mulberry(seed: number): () => number {
        let state = seed >>> 0;
        return () => {
            state = (state + 0x6d2b79f5) >>> 0;
            let value = state;
            value = Math.imul(value ^ (value >>> 15), value | 1);
            value ^= value + Math.imul(value ^ (value >>> 7), value | 61);
            return ((value ^ (value >>> 14)) >>> 0) / 4294967296;
        };
    }

    /**
     * 一次性在离屏 Canvas 烘焙可无缝平铺的静态颗粒/纸纤维纹理，返回 CSS `url(...)` 字符串。
     * 生成一次后全局复用，不再触发浏览器每帧重算 SVG filter。
     */
    export function bakedNoiseCssUrl(options: NoiseTextureOptions): string {
        const cached = noiseUrlCache.get(options.key);
        if (cached !== undefined) {
            return cached;
        }
        const size = options.size ?? 160;
        const tint = options.tint ?? { r: 128, g: 128, b: 128 };
        const maxAlpha = clamp(options.alpha ?? 0.14, 0.01, 0.6);
        const fiber = clamp(options.fiber ?? 0, 0, 1);
        const rand = mulberry(options.seed ?? 0x4f1bbcdc);

        const canvas = document.createElement("canvas");
        canvas.width = size;
        canvas.height = size;
        const ctx = canvas.getContext("2d");
        if (ctx === null) {
            return "none";
        }

        const image = ctx.createImageData(size, size);
        const data = image.data;
        for (let i = 0; i < data.length; i += 4) {
            const v = rand();
            // 轻微偏向两端的纸感噪点，细腻而不发灰。
            const grain = v * v * 0.6 + v * 0.4;
            const delta = (grain - 0.5) * 44;
            data[i] = clamp(Math.round(tint.r + delta), 0, 255);
            data[i + 1] = clamp(Math.round(tint.g + delta), 0, 255);
            data[i + 2] = clamp(Math.round(tint.b + delta), 0, 255);
            data[i + 3] = Math.round(grain * maxAlpha * 255);
        }
        ctx.putImageData(image, 0, 0);

        // 可选细纤维丝：给羊皮纸 / 蚀刻版画提供真实手造材质方向感。
        if (fiber > 0.01) {
            const count = Math.round(44 * fiber);
            ctx.save();
            ctx.lineCap = "round";
            for (let i = 0; i < count; i += 1) {
                const x = rand() * size;
                const y = rand() * size;
                const len = 8 + rand() * 22;
                const angle = (rand() - 0.5) * 0.55 + (i % 5 === 0 ? Math.PI * 0.5 : 0);
                const warm = i % 2 === 0;
                ctx.strokeStyle = warm
                    ? `rgba(${clamp(tint.r + 36, 0, 255)}, ${clamp(tint.g + 28, 0, 255)}, ${clamp(tint.b + 14, 0, 255)}, ${(0.08 * fiber).toFixed(3)})`
                    : `rgba(${clamp(tint.r - 42, 0, 255)}, ${clamp(tint.g - 38, 0, 255)}, ${clamp(tint.b - 30, 0, 255)}, ${(0.07 * fiber).toFixed(3)})`;
                ctx.lineWidth = 0.6 + rand() * 0.7;
                ctx.beginPath();
                ctx.moveTo(x, y);
                ctx.lineTo(x + Math.cos(angle) * len, y + Math.sin(angle) * len);
                ctx.stroke();
            }
            ctx.restore();
        }

        let url = "none";
        try {
            url = `url("${canvas.toDataURL("image/png")}")`;
        } catch {
            url = "none";
        }
        canvas.width = 1;
        canvas.height = 1;
        noiseUrlCache.set(options.key, url);
        return url;
    }

    /** 预烘焙径向柔光粒子贴图（带上限保护，避免键膨胀）。 */
    export function getGlowSprite(rgb: Rgb, size = 64, softCore = false): HTMLCanvasElement {
        const key = `${rgb.r}-${rgb.g}-${rgb.b}-${size}-${softCore ? 1 : 0}`;
        const cached = glowSpriteCache.get(key);
        if (cached !== undefined) {
            return cached;
        }
        if (glowSpriteCache.size > 48) {
            const oldest = glowSpriteCache.keys().next().value;
            if (typeof oldest === "string") {
                glowSpriteCache.delete(oldest);
            }
        }
        const sprite = document.createElement("canvas");
        sprite.width = size;
        sprite.height = size;
        const ctx = sprite.getContext("2d");
        if (ctx !== null) {
            const half = size / 2;
            const gradient = ctx.createRadialGradient(half, half, 0, half, half, half);
            gradient.addColorStop(0, rgba(rgb, softCore ? 0.85 : 1));
            gradient.addColorStop(softCore ? 0.34 : 0.22, rgba(rgb, softCore ? 0.42 : 0.56));
            gradient.addColorStop(0.62, rgba(rgb, 0.14));
            gradient.addColorStop(1, rgba(rgb, 0));
            ctx.fillStyle = gradient;
            ctx.fillRect(0, 0, size, size);
        }
        glowSpriteCache.set(key, sprite);
        return sprite;
    }

    /**
     * 把一整套字符预烘焙进单张离屏 Sprite Atlas（单一纹理）。
     * rAF 中只需要 `atlas.draw(ctx, ch, x, y)`，避免创建上百张独立小画布或逐帧 fillText。
     */
    export function createGlyphAtlas(config: GlyphAtlasConfig): GlyphAtlas {
        const unique = Array.from(new Set(Array.from(config.glyphs)));
        const ratio = clamp(config.ratio ?? 2, 1, 2);
        const pad = config.padding ?? Math.ceil(config.fontSize * 0.34);
        const cellCss = Math.ceil(config.fontSize + pad * 2);
        const cellPx = Math.ceil(cellCss * ratio);
        const cols = Math.max(1, Math.ceil(Math.sqrt(unique.length)));
        const rows = Math.max(1, Math.ceil(unique.length / cols));

        const canvas = document.createElement("canvas");
        canvas.width = Math.max(1, cols * cellPx);
        canvas.height = Math.max(1, rows * cellPx);
        const ctx = canvas.getContext("2d");
        const entries = new Map<string, GlyphAtlasEntry>();

        if (ctx !== null) {
            ctx.scale(ratio, ratio);
            ctx.font = `${config.fontWeight || "500"} ${config.fontSize}px ${config.fontFamily}`;
            ctx.textAlign = "center";
            ctx.textBaseline = "middle";
            ctx.fillStyle = config.color;
            for (let i = 0; i < unique.length; i += 1) {
                const ch = unique[i];
                if (ch === undefined) continue;
                const col = i % cols;
                const row = Math.floor(i / cols);
                const cx = col * cellCss + cellCss * 0.5;
                const cy = row * cellCss + cellCss * 0.5;
                ctx.fillText(ch, cx, cy);
                entries.set(ch, {
                    sx: col * cellPx,
                    sy: row * cellPx,
                    sw: cellPx,
                    sh: cellPx,
                    cssWidth: cellCss,
                    cssHeight: cellCss,
                });
            }
        }

        return {
            canvas,
            ratio,
            get(glyph: string): GlyphAtlasEntry | undefined {
                return entries.get(glyph);
            },
            draw(
                targetCtx: CanvasRenderingContext2D,
                glyph: string,
                cx: number,
                cy: number,
                scale = 1,
            ): boolean {
                const entry = entries.get(glyph);
                if (entry === undefined) {
                    return false;
                }
                const w = entry.cssWidth * scale;
                const h = entry.cssHeight * scale;
                targetCtx.drawImage(
                    canvas,
                    entry.sx,
                    entry.sy,
                    entry.sw,
                    entry.sh,
                    cx - w * 0.5,
                    cy - h * 0.5,
                    w,
                    h,
                );
                return true;
            },
            dispose(): void {
                entries.clear();
                canvas.width = 1;
                canvas.height = 1;
            },
        };
    }
}
