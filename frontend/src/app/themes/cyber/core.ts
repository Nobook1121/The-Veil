/**
 * 「赛博档案」主题 · 引擎核心与共享色板
 *
 * 支持双模式并存：
 * - 默认（simplified = false）：沿用改之前的完整华丽视觉，统一接入 ThemeFxEngine 生命周期与事件总线；
 * - 精简模式（simplified = true）：切换为克制轻量的光学全息终端视觉。
 */
namespace CyberTheme {
    export const THEME_ID = "pattern_cyber_2";
    export const THEME_CLASS = "theme-cyber-2";
    export const CANVAS_CLASS = "theme-cyber-canvas";
    export const ATMOSPHERE_CLASS = "theme-cyber-atmosphere";
    export const SEED_KEY = "trpg_cyber_session_seed";

    export type Viewport = ThemeFxEngine.Viewport;
    export type Rgb = ThemeFxEngine.Rgb;

    export interface Pointer {
        x: number;
        y: number;
        inside: boolean;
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

    /** 磷光青：主强调色。 */
    export const PHOSPHOR: Rgb = { r: 94, g: 240, b: 200 };
    /** 冷光冰蓝：次级强调。 */
    export const ICE: Rgb = { r: 110, g: 168, b: 255 };
    /** 档案琥珀：归档标记与加密包。 */
    export const AMBER: Rgb = { r: 242, g: 180, b: 71 };
    /** 警戒红：错误与告警。 */
    export const ALERT: Rgb = { r: 255, g: 107, b: 127 };
    /** 数据深渊底色。 */
    export const INK: Rgb = { r: 4, g: 10, b: 13 };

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

    export function drawGlow(
        ctx: CanvasRenderingContext2D,
        rgb: Rgb,
        x: number,
        y: number,
        radius: number,
        alpha: number,
    ): void {
        if (alpha <= 0.003 || radius <= 0.4) {
            return;
        }
        const sprite = ThemeFxEngine.getGlowSprite(rgb, 64, false);
        ctx.save();
        ctx.globalCompositeOperation = "lighter";
        ctx.globalAlpha = clamp(alpha, 0, 1);
        ctx.drawImage(sprite, x - radius, y - radius, radius * 2, radius * 2);
        ctx.restore();
    }

    export function hexLabel(length: number): string {
        const alphabet = "0123456789ABCDEF";
        let text = "";
        for (let i = 0; i < length; i += 1) {
            text += alphabet.charAt(Math.floor(Math.random() * alphabet.length));
        }
        return text;
    }
}
