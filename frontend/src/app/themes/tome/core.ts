/**
 * 「秘典·羊皮纸」主题 · 共享色板、配置类型与舞台几何工具
 *
 * 严守零 WebGL、零实时 SVG <feTurbulence>、零 backdrop-filter 契约；
 * 支持日间书房（day）与夜间烛光（night）双色温，以及高级版（simplified = false）与精简模式（simplified = true）。
 */
namespace TomeTheme {
    export const CANVAS_CLASS = "theme-tome-canvas";
    export const THEME_CLASS = "theme-tome";
    export const THEME_ID = "pattern_tome";
    export const SEED_KEY = "trpg_tome_session_seed";

    export type Rgb = ThemeFxEngine.Rgb;
    export type Viewport = ThemeFxEngine.Viewport;

    export interface TomeSettings {
        simplified: boolean;
        performanceMode: ThemeFxEngine.PerformanceMode;
        tomeTone: "day" | "night";
        candlelight: number;
        dustDensity: number;
        lanternFollow: boolean;
    }

    export interface StageBounds {
        left: number;
        right: number;
        top: number;
        bottom: number;
        width: number;
        height: number;
        cx: number;
        cy: number;
    }

    export const DEFAULT_SETTINGS: TomeSettings = {
        simplified: false,
        performanceMode: "balanced",
        tomeTone: "day",
        candlelight: 0.65,
        dustDensity: 0.7,
        lanternFollow: true,
    };

    // 日间书房色板（深铁胆棕墨 + 古铜烫金 + 封蜡绛红 + 古典青金石微调）
    export const DAY_CANDLE: Rgb = { r: 255, g: 230, b: 168 };
    export const DAY_GOLD: Rgb = { r: 172, g: 114, b: 30 };
    export const DAY_GOLD_BRIGHT: Rgb = { r: 242, g: 196, b: 92 };
    export const DAY_DUST: Rgb = { r: 255, g: 248, b: 226 };
    export const DAY_INK: Rgb = { r: 54, g: 33, b: 16 };
    export const DAY_WAX: Rgb = { r: 146, g: 44, b: 30 };
    export const DAY_LAPIS: Rgb = { r: 44, g: 66, b: 98 };

    // 夜间烛光色板（蜂蜡暖琥珀 + 古铜金 + 熔蜡绯红 + 柔暖骨白）
    export const NIGHT_CANDLE: Rgb = { r: 255, g: 184, b: 92 };
    export const NIGHT_EMBER: Rgb = { r: 238, g: 122, b: 48 };
    export const NIGHT_GOLD: Rgb = { r: 232, g: 184, b: 98 };
    export const NIGHT_GOLD_BRIGHT: Rgb = { r: 255, g: 226, b: 156 };
    export const NIGHT_DUST: Rgb = { r: 244, g: 216, b: 168 };
    export const NIGHT_INK: Rgb = { r: 214, g: 170, b: 98 };
    export const NIGHT_WAX: Rgb = { r: 198, g: 84, b: 62 };

    export const INK_WASH: Rgb = { r: 32, g: 20, b: 14 };
    export const COLD_MIST: Rgb = { r: 112, g: 128, b: 138 };

    export const TAU = ThemeFxEngine.TAU;
    export const clamp = ThemeFxEngine.clamp;
    export const lerp = ThemeFxEngine.lerp;
    export const easeOutCubic = ThemeFxEngine.easeOutCubic;
    export const rgba = ThemeFxEngine.rgba;

    /** 估算中间可见羊皮纸舞台范围（自然避开左右固定侧栏），让星盘与手稿花边居中呈现。 */
    export function measureStageBounds(width: number, height: number): StageBounds {
        let left = 18;
        let right = width - 18;
        const sidebar = document.getElementById("sidebar");
        if (sidebar !== null) {
            const rect = sidebar.getBoundingClientRect();
            if (rect.width > 40 && rect.left <= 24) {
                left = Math.min(width * 0.34, rect.right + 12);
            }
        } else if (width >= 1024) {
            left = Math.min(252, width * 0.165);
        }

        const rail = document.querySelector<HTMLElement>(".home-room-members");
        if (rail !== null) {
            const rect = rail.getBoundingClientRect();
            if (rect.width > 40 && rect.right >= width - 24) {
                right = Math.max(left + 260, rect.left - 12);
            }
        } else if (width >= 1200) {
            right = Math.max(left + 260, width - 266);
        }

        const top = 14;
        const bottom = height - 14;
        const stageW = Math.max(200, right - left);
        const stageH = Math.max(200, bottom - top);
        return {
            left,
            right,
            top,
            bottom,
            width: stageW,
            height: stageH,
            cx: left + stageW * 0.5,
            cy: top + stageH * 0.47,
        };
    }
}
