/**
 * 统一跑团叙事事件总线（trpg:fx-event）
 *
 * 把特效重心从“背景一直乱动”转向“平时沉静高级、关键剧情爆发张力”。
 * - 支持事件：critical_success / fumble / san_loss / madness / kp_arrival / scene_transition
 * - 带分类型冷却节流，避免连续多次检定叠加闪烁；
 * - 全部纯视觉层（pointer-events: none）、非阻塞；
 * - 在 static 档位与 prefers-reduced-motion 下优雅降级为极轻的瞬态色边/微光反馈。
 */
namespace ThemeFxEngine {
    export const FX_EVENT_NAME = "trpg:fx-event";

    const COOLDOWN_MS: Record<FxEventType, number> = {
        critical_success: 850,
        fumble: 900,
        san_loss: 1400,
        madness: 2000,
        kp_arrival: 500,
        scene_transition: 1100,
    };

    const CSS_CUE_DURATION_MS: Record<FxEventType, number> = {
        critical_success: 720,
        fumble: 820,
        san_loss: 1650,
        madness: 2300,
        kp_arrival: 620,
        scene_transition: 520,
    };

    const lastFiredAt = new Map<FxEventType, number>();
    let cueTimer: number | null = null;
    let sourceCueTimers = new WeakMap<HTMLElement, number>();
    let eventListener: ((detail: FxEventDetail) => void) | null = null;
    let busInitialized = false;

    function triggerCssCue(detail: FxEventDetail): void {
        const body = document.body;
        if (body === null) {
            return;
        }
        const reduced = prefersReducedMotion();
        const duration = reduced ? Math.min(360, CSS_CUE_DURATION_MS[detail.type]) : CSS_CUE_DURATION_MS[detail.type];

        // 1. 若事件带来源 DOM（如刚落地的检定卡或 KP 气泡），给该元素挂瞬态样式钩子。
        const source = detail.sourceElement;
        if (source instanceof HTMLElement && source.isConnected) {
            const prev = sourceCueTimers.get(source);
            if (prev !== undefined) {
                window.clearTimeout(prev);
            }
            source.removeAttribute("data-trpg-fx");
            // 强制重排以重新触发同类型动画（仅在事件瞬间触发一次，零常驻开销）。
            void source.offsetWidth;
            source.setAttribute("data-trpg-fx", detail.type);
            const handle = window.setTimeout(() => {
                source.removeAttribute("data-trpg-fx");
                sourceCueTimers.delete(source);
            }, duration);
            sourceCueTimers.set(source, handle);
        }

        // 2. 全局场景级瞬态提示（边缘微光 / 信号失锁 / 书页翻拂等，纯 CSS，static 档位同样生效）。
        if (detail.type === "kp_arrival") {
            return;
        }
        if (cueTimer !== null) {
            window.clearTimeout(cueTimer);
            cueTimer = null;
        }
        body.removeAttribute("data-fx-pulse");
        void body.offsetWidth;
        body.setAttribute("data-fx-pulse", detail.type);
        if (detail.label) {
            body.style.setProperty("--theme-fx-event-label", `"${detail.label.replace(/"/g, "")}"`);
        }
        cueTimer = window.setTimeout(() => {
            body.removeAttribute("data-fx-pulse");
            body.style.removeProperty("--theme-fx-event-label");
            cueTimer = null;
        }, duration);
    }

    function handleWindowEvent(event: Event): void {
        const custom = event as CustomEvent<FxEventDetail>;
        const detail = custom.detail;
        if (!detail || typeof detail.type !== "string") {
            return;
        }
        const now = performance.now();
        const cooldown = COOLDOWN_MS[detail.type] ?? 800;
        const last = lastFiredAt.get(detail.type) ?? 0;
        if (now - last < cooldown) {
            return;
        }
        lastFiredAt.set(detail.type, now);

        triggerCssCue(detail);
        if (eventListener !== null) {
            eventListener(detail);
        }
    }

    export function initEventBus(onDispatch: (detail: FxEventDetail) => void): void {
        eventListener = onDispatch;
        if (busInitialized) {
            return;
        }
        busInitialized = true;
        window.addEventListener(FX_EVENT_NAME, handleWindowEvent);
    }

    /** 派发一条跑团叙事特效事件（非阻塞、自动冷却节流）。 */
    export function emitEvent(
        type: FxEventType,
        options: Omit<FxEventDetail, "type"> = {},
    ): void {
        const detail: FxEventDetail = {
            type,
            intensity: clamp(options.intensity ?? 1, 0.2, 1.5),
            sourceElement: options.sourceElement ?? null,
        };
        if (options.label !== undefined) {
            detail.label = options.label;
        }
        if (options.meta !== undefined) {
            detail.meta = options.meta;
        }
        window.dispatchEvent(new CustomEvent<FxEventDetail>(FX_EVENT_NAME, { detail }));
    }
}
