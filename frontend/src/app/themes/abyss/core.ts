/**
 * 「深渊帷幕」主题 · 引擎核心与色板（原版完整 + 精简模式双态）
 */
namespace AbyssTheme {
    export const THEME_ID = "pattern_coc";
    export const THEME_CLASS = "theme-coc";
    export const CANVAS_CLASS = "theme-abyss-canvas";
    export const ATMOSPHERE_CLASS = "theme-abyss-atmosphere";
    export const SEED_KEY = "trpg_abyss_session_seed";

    export type Viewport = ThemeFxEngine.Viewport;
    export type Rgb = ThemeFxEngine.Rgb;

    export interface Pointer {
        x: number;
        y: number;
        clientX: number;
        clientY: number;
        inside: boolean;
    }

    export interface Point {
        x: number;
        y: number;
    }

    export interface Scene {
        ctx: CanvasRenderingContext2D;
        viewport: Viewport;
        time: number;
        delta: number;
        pointer: Pointer;
        intensity: number;
        quality: number;
        mode: ThemeFxEngine.PerformanceMode;
        simplified: boolean;
        idle: boolean;
    }

    export interface CanvasLayerApi {
        rebuild(viewport: Viewport, mode: ThemeFxEngine.PerformanceMode, simplified: boolean): void;
        draw(scene: Scene): void;
        dispose?(): void;
    }

    export const BONE: Rgb = { r: 232, g: 224, b: 205 };
    export const BRASS: Rgb = { r: 199, g: 162, b: 92 };
    export const OXBLOOD: Rgb = { r: 176, g: 74, b: 66 };
    export const PLUM: Rgb = { r: 124, g: 96, b: 158 };
    export const ABYSS_TEAL: Rgb = { r: 78, g: 118, b: 122 };
    export const ABYSS: Rgb = { r: 8, g: 7, b: 13 };

    export const TAU = ThemeFxEngine.TAU;
    export const clamp = ThemeFxEngine.clamp;
    export const lerp = ThemeFxEngine.lerp;
    export const easeOutCubic = ThemeFxEngine.easeOutCubic;
    export const randomBetween = ThemeFxEngine.randomBetween;
    export const randomInt = ThemeFxEngine.randomInt;
    export const rgba = ThemeFxEngine.rgba;

    export function isThemeActive(): boolean {
        return document.body !== null
            && document.body.classList.contains(THEME_CLASS)
            && !ThemeFxEngine.prefersReducedMotion();
    }

    export function createSessionRandom(offset = 0): () => number {
        return ThemeFxEngine.createSessionRandom(SEED_KEY, offset);
    }

    export function tide(time: number): number {
        return 1 + Math.sin(time * 0.62) * 0.022;
    }

    export function tideLight(time: number): number {
        return 0.5 + 0.5 * Math.sin(time * 0.62);
    }

    export function glowSprite(rgb: Rgb, size = 64): HTMLCanvasElement {
        return ThemeFxEngine.getGlowSprite(rgb, size, false);
    }

    export function drawGlow(
        ctx: CanvasRenderingContext2D,
        rgb: Rgb,
        x: number,
        y: number,
        radius: number,
        alpha: number,
    ): void {
        if (alpha <= 0.002 || radius <= 0.4) {
            return;
        }
        const sprite = glowSprite(rgb, 64);
        ctx.save();
        ctx.globalCompositeOperation = "lighter";
        ctx.globalAlpha = clamp(alpha, 0, 1);
        ctx.drawImage(sprite, x - radius, y - radius, radius * 2, radius * 2);
        ctx.restore();
    }
}
