/**
 * 统一特效主题底座 · 类型定义、数学工具与 WebGL 托管辅助
 *
 * 所有三大特效主题（赛博档案、深渊帷幕、羊皮纸·秘典）共享本层：
 * - 真按需挂载与硬销毁（Lazy Mount & Hard Dispose）
 * - 三档性能模式（high / balanced / static）与 8 秒闲置降频
 * - 统一叙事事件总线（trpg:fx-event）
 *
 * 注意：tsconfig.frontend.json 使用 module:none，各模块通过 namespace + 顺序 <script> 协同。
 */
namespace ThemeFxEngine {
    export type PerformanceMode = "high" | "balanced" | "static";

    export type FxEventType =
        | "critical_success"
        | "fumble"
        | "san_loss"
        | "madness"
        | "kp_arrival"
        | "scene_transition";

    export interface FxEventDetail {
        type: FxEventType;
        /** 事件强度（0.2 → 1.5），默认 1。 */
        intensity?: number;
        /** 触发来源的 DOM 节点（如检定卡 / KP 气泡），用于局部光晕反馈。 */
        sourceElement?: HTMLElement | null;
        /** 可选简短标语（如赛博终端的遥测提示）。 */
        label?: string;
        /** 附加元数据。 */
        meta?: Record<string, unknown>;
    }

    export interface Viewport {
        width: number;
        height: number;
        dpr: number;
    }

    export interface PointerState {
        /** 归一化坐标 [-1, 1]。 */
        nx: number;
        ny: number;
        /** 视口像素坐标。 */
        clientX: number;
        clientY: number;
        inside: boolean;
        pressed: boolean;
    }

    export interface FrameState {
        time: number;
        delta: number;
        viewport: Viewport;
        pointer: PointerState;
        /** 激活后的渐入系数 0 → 1。 */
        intensity: number;
        /** 设备综合画质系数（0.65 → 1）。 */
        quality: number;
        /** 当前性能档位（high / balanced）。 */
        mode: PerformanceMode;
        /** 是否开启精简模式（false 为原版完整华丽视觉，true 为精简轻量视觉）。 */
        simplified: boolean;
        /** 是否处于 8 秒无交互的静息呼吸态。 */
        idle: boolean;
    }

    export interface Rgb {
        r: number;
        g: number;
        b: number;
    }

    export interface ManagedCanvas {
        canvas: HTMLCanvasElement;
        ctx: CanvasRenderingContext2D;
    }

    export interface WebGLBackdropHandle {
        readonly canvas: HTMLCanvasElement;
        readonly active: boolean;
        resize(viewport: Viewport, scale: number, minWidth: number, maxWidth: number): void;
        draw(time: number, pointerX: number, pointerY: number, intensity: number, extra?: number): void;
        dispose(): void;
    }

    export interface HostContext {
        readonly themeId: string;
        readonly bodyClass: string;
        readonly mode: PerformanceMode;
        readonly simplified: boolean;
        readonly viewport: Viewport;
        createCanvas2D(className: string): ManagedCanvas | null;
        createWebGLBackdrop(config: WebGLBackdropConfig): WebGLBackdropHandle | null;
        trackElement<T extends HTMLElement>(element: T): T;
        requestRedraw(): void;
    }

    export interface WebGLBackdropConfig {
        className: string;
        fragmentSource: string;
        vertexSource?: string;
    }

    export interface ThemeRuntime {
        readonly id: string;
        readonly bodyClass: string;
        /** 读取性能档位（由主题设置决定）。 */
        getPerformanceMode(): PerformanceMode;
        /** 是否开启精简模式（默认 false：沿用改之前的完整视觉）。 */
        isSimplified?(): boolean;
        /** 仅在主题激活且处于非 static / 非 reduced-motion 时被调用；static 下仍会调用 applySettings。 */
        mount(host: HostContext): void;
        /** 主题切换走或切到 static 时调用；之后 host 会自动移除所有托管节点与 WebGL 上下文。 */
        unmount(): void;
        /** 设置变化或静态挂载时把配置同步到 CSS 变量与运行时参数。 */
        applySettings(values: ThemeRegistry.ThemeValues): void;
        /** 视口尺寸变化或需重建离屏层时调用。 */
        onResize(viewport: Viewport, mode: PerformanceMode): void;
        /** 每帧渲染回调。 */
        onFrame(frame: FrameState): void;
        /** 字体异步就绪回调（可选）。 */
        onFontsReady?(viewport: Viewport): void;
        onPointerMove?(clientX: number, clientY: number, pressed: boolean): void;
        onPointerDown?(clientX: number, clientY: number): void;
        onPointerLeave?(): void;
        /** 接收跑团叙事事件；即使在 static 模式下也可以做极轻的瞬态反馈。 */
        onEvent?(detail: FxEventDetail): void;
    }

    export interface DiagnosticsSnapshot {
        activeThemeId: string | null;
        mode: PerformanceMode;
        simplified: boolean;
        running: boolean;
        idle: boolean;
        pausedReason: string | null;
        canvasCount: number;
        webglCount: number;
        avgFrameMs: number;
        frameIntervalMs: number;
    }

    export const TAU = Math.PI * 2;

    export function clamp(value: number, min: number, max: number): number {
        if (!Number.isFinite(value)) return min;
        if (value < min) return min;
        if (value > max) return max;
        return value;
    }

    export function lerp(from: number, to: number, ratio: number): number {
        return from + (to - from) * ratio;
    }

    export function easeOutCubic(progress: number): number {
        const p = clamp(progress, 0, 1) - 1;
        return 1 + p * p * p;
    }

    export function randomBetween(min: number, max: number): number {
        return min + Math.random() * (max - min);
    }

    export function randomInt(min: number, max: number): number {
        return Math.floor(min + Math.random() * (max - min + 1));
    }

    export function rgba(rgb: Rgb, alpha: number): string {
        return `rgba(${rgb.r}, ${rgb.g}, ${rgb.b}, ${clamp(alpha, 0, 1)})`;
    }

    export function normalizePerformanceMode(value: unknown, fallback: PerformanceMode = "balanced"): PerformanceMode {
        if (value === "high" || value === "balanced" || value === "static") {
            return value;
        }
        return fallback;
    }

    export function prefersReducedMotion(): boolean {
        try {
            return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        } catch {
            return false;
        }
    }

    /** 按存储键派生确定性会话种子，避免 resize 时整屏重排。 */
    const seedCache = new Map<string, number>();

    export function getSessionSeed(storageKey: string): number {
        const existing = seedCache.get(storageKey);
        if (existing !== undefined) {
            return existing;
        }
        let stored: string | null = null;
        try {
            stored = window.sessionStorage.getItem(storageKey);
        } catch {
            stored = null;
        }
        const parsed = stored === null ? Number.NaN : Number(stored);
        let seed: number;
        if (Number.isFinite(parsed) && parsed > 0) {
            seed = Math.floor(parsed);
        } else {
            seed = Math.floor(Math.random() * 0xfffffff0) + 16;
            try {
                window.sessionStorage.setItem(storageKey, String(seed));
            } catch {
                // 隐私模式下忽略持久化失败。
            }
        }
        seedCache.set(storageKey, seed);
        return seed;
    }

    export function createSessionRandom(storageKey: string, offset = 0): () => number {
        let state = (getSessionSeed(storageKey) ^ (offset * 0x9e3779b9)) >>> 0;
        return function next(): number {
            state = (state + 0x6d2b79f5) >>> 0;
            let value = state;
            value = Math.imul(value ^ (value >>> 15), value | 1);
            value ^= value + Math.imul(value ^ (value >>> 7), value | 61);
            return ((value ^ (value >>> 14)) >>> 0) / 4294967296;
        };
    }

    /** 硬释放一个 WebGL 上下文并缩减画布尺寸以立即归还显存。 */
    export function disposeWebGLContext(
        canvas: HTMLCanvasElement | null,
        gl: WebGLRenderingContext | null,
        program: WebGLProgram | null,
        buffer: WebGLBuffer | null,
    ): void {
        if (gl !== null) {
            try {
                if (buffer !== null) {
                    gl.deleteBuffer(buffer);
                }
                if (program !== null) {
                    gl.deleteProgram(program);
                }
                const ext = gl.getExtension("WEBGL_lose_context");
                ext?.loseContext();
            } catch {
                // 上下文已失效时忽略释放异常。
            }
        }
        if (canvas !== null) {
            canvas.width = 1;
            canvas.height = 1;
            canvas.remove();
        }
    }

    /** 释放 2D Canvas 显存并从 DOM 移除。 */
    export function disposeCanvas2D(canvas: HTMLCanvasElement | null): void {
        if (canvas === null) {
            return;
        }
        canvas.width = 1;
        canvas.height = 1;
        canvas.remove();
    }

    const DEFAULT_VERTEX_SOURCE = [
        "attribute vec2 aPos;",
        "varying vec2 vUv;",
        "void main() {",
        "    vUv = aPos * 0.5 + 0.5;",
        "    gl_Position = vec4(aPos, 0.0, 1.0);",
        "}",
    ].join("\n");

    function compileShader(
        gl: WebGLRenderingContext,
        type: number,
        source: string,
    ): WebGLShader | null {
        const shader = gl.createShader(type);
        if (shader === null) {
            return null;
        }
        gl.shaderSource(shader, source);
        gl.compileShader(shader);
        if (gl.getShaderParameter(shader, gl.COMPILE_STATUS) !== true) {
            gl.deleteShader(shader);
            return null;
        }
        return shader;
    }

    /**
     * 共享 WebGL 全屏背景层工厂：统一处理编译、低分辨率缩放、上下文丢失与硬销毁。
     * 所有 WebGL 着色器共享 uniform：uTime / uRes / uPointer / uIntensity / uExtra。
     */
    export function createWebGLBackdrop(config: WebGLBackdropConfig): WebGLBackdropHandle | null {
        const element = document.createElement("canvas");
        element.className = config.className;
        element.setAttribute("aria-hidden", "true");

        let gl: WebGLRenderingContext | null = null;
        try {
            gl = element.getContext("webgl", {
                alpha: true,
                premultipliedAlpha: true,
                antialias: false,
                depth: false,
                stencil: false,
                powerPreference: "low-power",
            });
        } catch {
            gl = null;
        }
        if (gl === null) {
            return null;
        }

        const vertex = compileShader(gl, gl.VERTEX_SHADER, config.vertexSource || DEFAULT_VERTEX_SOURCE);
        const fragment = compileShader(gl, gl.FRAGMENT_SHADER, config.fragmentSource);
        if (vertex === null || fragment === null) {
            disposeWebGLContext(element, gl, null, null);
            return null;
        }

        const program = gl.createProgram();
        if (program === null) {
            gl.deleteShader(vertex);
            gl.deleteShader(fragment);
            disposeWebGLContext(element, gl, null, null);
            return null;
        }
        gl.attachShader(program, vertex);
        gl.attachShader(program, fragment);
        gl.linkProgram(program);
        gl.deleteShader(vertex);
        gl.deleteShader(fragment);
        if (gl.getProgramParameter(program, gl.LINK_STATUS) !== true) {
            disposeWebGLContext(element, gl, program, null);
            return null;
        }

        const buffer = gl.createBuffer();
        if (buffer === null) {
            disposeWebGLContext(element, gl, program, null);
            return null;
        }
        gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
        gl.bufferData(
            gl.ARRAY_BUFFER,
            new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]),
            gl.STATIC_DRAW,
        );
        const position = gl.getAttribLocation(program, "aPos");
        gl.enableVertexAttribArray(position);
        gl.vertexAttribPointer(position, 2, gl.FLOAT, false, 0, 0);
        gl.useProgram(program);
        gl.clearColor(0, 0, 0, 0);

        const uniformTime = gl.getUniformLocation(program, "uTime");
        const uniformRes = gl.getUniformLocation(program, "uRes");
        const uniformPointer = gl.getUniformLocation(program, "uPointer");
        const uniformIntensity = gl.getUniformLocation(program, "uIntensity");
        const uniformExtra = gl.getUniformLocation(program, "uExtra");

        let disposed = false;
        let lost = false;

        const handleContextLost = (event: Event): void => {
            event.preventDefault();
            lost = true;
        };
        element.addEventListener("webglcontextlost", handleContextLost);
        document.body.appendChild(element);

        return {
            get canvas(): HTMLCanvasElement {
                return element;
            },
            get active(): boolean {
                return !disposed && !lost;
            },
            resize(viewport: Viewport, scale: number, minWidth: number, maxWidth: number): void {
                if (disposed || lost || gl === null) {
                    return;
                }
                const width = clamp(Math.round(viewport.width * scale), minWidth, maxWidth);
                const ratio = viewport.height / Math.max(1, viewport.width);
                const height = Math.max(160, Math.round(width * ratio));
                element.width = width;
                element.height = height;
                gl.viewport(0, 0, width, height);
            },
            draw(time: number, pointerX: number, pointerY: number, intensity: number, extra = 0): void {
                if (disposed || lost || gl === null || gl.isContextLost()) {
                    return;
                }
                gl.clear(gl.COLOR_BUFFER_BIT);
                gl.useProgram(program);
                if (uniformTime !== null) gl.uniform1f(uniformTime, time);
                if (uniformRes !== null) gl.uniform2f(uniformRes, element.width, element.height);
                if (uniformPointer !== null) gl.uniform2f(uniformPointer, pointerX, pointerY);
                if (uniformIntensity !== null) gl.uniform1f(uniformIntensity, clamp(intensity, 0, 1));
                if (uniformExtra !== null) gl.uniform1f(uniformExtra, extra);
                gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
                gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
            },
            dispose(): void {
                if (disposed) {
                    return;
                }
                disposed = true;
                element.removeEventListener("webglcontextlost", handleContextLost);
                disposeWebGLContext(element, gl, program, buffer);
                gl = null;
            },
        };
    }
}
