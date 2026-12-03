/**
 * 统一特效主题底座 · 生命周期托管与渲染调度器（ThemeFxHost）
 *
 * 解决旧架构两大顽疾：
 * 1. 启动即常驻闲置 Canvas / WebGL：改为真按需初始化，只有当前激活对应特效主题且非 static 时
 *    才创建 Canvas / WebGL 与指针监听；基础主题下 0 Canvas、0 WebGL、0 rAF、0 指针监听。
 * 2. 切换不释放显存：切换主题或进入 static 档位时硬销毁——取消 rAF、移除 DOM、调用
 *    WEBGL_lose_context、解绑监听器。
 *
 * 性能档位约束：
 * - high：DPR ≤ 1.5，完整氛围 + 交互 + 事件联动，闲置 8 秒后降入低频呼吸态；
 * - balanced（默认）：DPR ≤ 1.25，轻量画布 + 完整事件联动，闲置 8 秒后降入低频呼吸态；
 * - static：0 Canvas、0 WebGL、0 rAF，纯静态质感与低开销 CSS 瞬态事件反馈。
 */
namespace ThemeFxEngine {
    const IDLE_THRESHOLD_MS = 8000;
    const RAMP_SECONDS = 1.2;

    interface TierProfile {
        maxDpr: number;
        activeIntervalMs: number;
        idleIntervalMs: number;
        maxIntervalMs: number;
    }

    const TIER_PROFILES: Record<Exclude<PerformanceMode, "static">, TierProfile> = {
        high: {
            maxDpr: 1.5,
            activeIntervalMs: 32,
            idleIntervalMs: 84,
            maxIntervalMs: 60,
        },
        balanced: {
            maxDpr: 1.25,
            activeIntervalMs: 36,
            idleIntervalMs: 96,
            maxIntervalMs: 66,
        },
    };

    const runtimes = new Map<string, ThemeRuntime>();

    let activeRuntime: ThemeRuntime | null = null;
    let activeMode: PerformanceMode = "balanced";
    let activeSimplified = false;
    let mountedCanvasMode = false;
    let managedCanvases: HTMLCanvasElement[] = [];
    let managedWebGL: WebGLBackdropHandle[] = [];
    let managedElements: HTMLElement[] = [];

    let viewport: Viewport = { width: 0, height: 0, dpr: 1 };
    let quality = 1;
    let backingScale = 1;
    let backingDegraded = false;

    let frameHandle: number | null = null;
    let lastFrameAt = 0;
    let lastTimeAt = 0;
    let elapsed = 0;
    let renderCost = 0;
    let frameInterval = 36;
    let lastActivityAt = performance.now();
    let resizeTimer = 0;
    let settingsTimer = 0;
    let pausedReason: string | null = null;

    let pointerListenersBound = false;
    let hostObserversBound = false;
    let syncing = false;
    let lastObservedThemeClass = "";

    const pointer: PointerState = {
        nx: 0,
        ny: 0,
        clientX: 0,
        clientY: 0,
        inside: false,
        pressed: false,
    };

    function detectActiveRuntime(): ThemeRuntime | null {
        const body = document.body;
        if (body === null) {
            return null;
        }
        for (const runtime of runtimes.values()) {
            if (body.classList.contains(runtime.bodyClass)) {
                return runtime;
            }
        }
        return null;
    }

    function isFullscreenOverlayOpen(): boolean {
        const body = document.body;
        if (body === null) {
            return false;
        }
        if (body.classList.contains("modal-open")) {
            return true;
        }
        return document.querySelector(".modal-backdrop.show") !== null;
    }

    function computePauseReason(): string | null {
        if (activeRuntime === null) return "inactive";
        if (prefersReducedMotion()) return "reduced-motion";
        if (activeMode === "static") return "static-mode";
        if (document.hidden) return "hidden";
        return null;
    }

    function measureViewport(mode: Exclude<PerformanceMode, "static">): Viewport {
        const profile = TIER_PROFILES[mode];
        const rawDpr = Math.min(window.devicePixelRatio || 1, profile.maxDpr);
        const dpr = Math.max(0.75, rawDpr * backingScale);
        return {
            width: Math.max(1, window.innerWidth),
            height: Math.max(1, window.innerHeight),
            dpr,
        };
    }

    function createHostContext(
        runtime: ThemeRuntime,
        mode: Exclude<PerformanceMode, "static">,
        simplified: boolean,
    ): HostContext {
        viewport = measureViewport(mode);
        return {
            themeId: runtime.id,
            bodyClass: runtime.bodyClass,
            mode,
            simplified,
            get viewport(): Viewport {
                return viewport;
            },
            createCanvas2D(className: string): ManagedCanvas | null {
                const element = document.createElement("canvas");
                element.className = className;
                element.setAttribute("aria-hidden", "true");
                const ctx = element.getContext("2d");
                if (ctx === null) {
                    return null;
                }
                document.body.appendChild(element);
                managedCanvases.push(element);
                return { canvas: element, ctx };
            },
            createWebGLBackdrop(config: WebGLBackdropConfig): WebGLBackdropHandle | null {
                const handle = ThemeFxEngine.createWebGLBackdrop(config);
                if (handle !== null) {
                    managedWebGL.push(handle);
                }
                return handle;
            },
            trackElement<T extends HTMLElement>(element: T): T {
                managedElements.push(element);
                return element;
            },
            requestRedraw(): void {
                if (activeRuntime === runtime && mountedCanvasMode && !document.hidden) {
                    renderSingleFrame(0);
                }
            },
        };
    }

    function bindPointerListeners(): void {
        if (pointerListenersBound) {
            return;
        }
        pointerListenersBound = true;
        window.addEventListener("pointermove", handlePointerMove, { passive: true });
        window.addEventListener("pointerdown", handlePointerDown, { passive: true });
        window.addEventListener("pointerup", handlePointerUp, { passive: true });
        window.addEventListener("pointerleave", handlePointerLeave, { passive: true });
        window.addEventListener("scroll", handleActivity, { passive: true, capture: true });
        window.addEventListener("keydown", handleActivity, { passive: true });
        window.addEventListener("resize", handleResize);
    }

    function unbindPointerListeners(): void {
        if (!pointerListenersBound) {
            return;
        }
        pointerListenersBound = false;
        window.removeEventListener("pointermove", handlePointerMove);
        window.removeEventListener("pointerdown", handlePointerDown);
        window.removeEventListener("pointerup", handlePointerUp);
        window.removeEventListener("pointerleave", handlePointerLeave);
        window.removeEventListener("scroll", handleActivity, true);
        window.removeEventListener("keydown", handleActivity);
        window.removeEventListener("resize", handleResize);
    }

    function stopLoop(): void {
        if (frameHandle !== null) {
            window.cancelAnimationFrame(frameHandle);
            frameHandle = null;
        }
    }

    /** 彻底释放当前挂载的所有 Canvas、WebGL 上下文、辅助 DOM 与监听器。 */
    function hardDisposeRuntime(): void {
        stopLoop();
        unbindPointerListeners();
        if (resizeTimer !== 0) {
            window.clearTimeout(resizeTimer);
            resizeTimer = 0;
        }
        if (activeRuntime !== null && mountedCanvasMode) {
            try {
                activeRuntime.unmount();
            } catch {
                // 卸载保护：继续清理托管资源，不留下僵尸画布。
            }
        }
        for (const glHandle of managedWebGL) {
            glHandle.dispose();
        }
        managedWebGL = [];
        for (const canvas of managedCanvases) {
            disposeCanvas2D(canvas);
        }
        managedCanvases = [];
        for (const element of managedElements) {
            element.remove();
        }
        managedElements = [];
        mountedCanvasMode = false;
        backingScale = 1;
        backingDegraded = false;
        elapsed = 0;
        renderCost = 0;
        pointer.inside = false;
        pointer.pressed = false;
        pointer.nx = 0;
        pointer.ny = 0;
    }

    function renderSingleFrame(delta: number): void {
        if (activeRuntime === null || !mountedCanvasMode) {
            return;
        }
        elapsed += delta;
        const idle = performance.now() - lastActivityAt > IDLE_THRESHOLD_MS;
        const intensity = easeOutCubic(elapsed / RAMP_SECONDS);
        activeRuntime.onFrame({
            time: elapsed,
            delta,
            viewport,
            pointer,
            intensity,
            quality,
            mode: activeMode,
            simplified: activeSimplified,
            idle,
        });
    }

    function loop(timestamp: number): void {
        frameHandle = window.requestAnimationFrame(loop);
        if (activeRuntime === null || !mountedCanvasMode) {
            stopLoop();
            return;
        }
        if (isFullscreenOverlayOpen()) {
            pausedReason = "modal-open";
            lastTimeAt = timestamp;
            return;
        }
        pausedReason = null;

        const tier = activeMode === "high" ? TIER_PROFILES.high : TIER_PROFILES.balanced;
        const idle = timestamp - lastActivityAt > IDLE_THRESHOLD_MS;
        const targetInterval = idle ? Math.max(frameInterval, tier.idleIntervalMs) : frameInterval;
        if (timestamp - lastFrameAt < targetInterval) {
            return;
        }
        lastFrameAt = timestamp;

        const delta = lastTimeAt === 0 ? targetInterval / 1000 : Math.min((timestamp - lastTimeAt) / 1000, 0.12);
        lastTimeAt = timestamp;

        const startedAt = performance.now();
        renderSingleFrame(delta);
        const cost = performance.now() - startedAt;

        if (!idle) {
            renderCost = renderCost === 0 ? cost : renderCost * 0.82 + cost * 0.18;
            if (renderCost > frameInterval * 0.58 && frameInterval < tier.maxIntervalMs) {
                frameInterval = Math.min(tier.maxIntervalMs, frameInterval + 3);
            } else if (renderCost < frameInterval * 0.35 && frameInterval > tier.activeIntervalMs) {
                frameInterval = Math.max(tier.activeIntervalMs, frameInterval - 2);
            }
            if (!backingDegraded && frameInterval >= tier.maxIntervalMs && renderCost > 22 && viewport.dpr > 1.05) {
                backingDegraded = true;
                backingScale = 0.78;
                resizeMounted();
            }
        }
    }

    function startLoop(): void {
        if (frameHandle !== null || !mountedCanvasMode) {
            return;
        }
        lastFrameAt = 0;
        lastTimeAt = 0;
        renderCost = 0;
        pausedReason = null;
        frameHandle = window.requestAnimationFrame(loop);
    }

    function resizeMounted(): void {
        if (activeRuntime === null || !mountedCanvasMode || activeMode === "static") {
            return;
        }
        viewport = measureViewport(activeMode);
        for (const canvas of managedCanvases) {
            canvas.width = Math.max(1, Math.round(viewport.width * viewport.dpr));
            canvas.height = Math.max(1, Math.round(viewport.height * viewport.dpr));
            const ctx = canvas.getContext("2d");
            if (ctx !== null) {
                ctx.setTransform(viewport.dpr, 0, 0, viewport.dpr, 0, 0);
            }
        }
        activeRuntime.onResize(viewport, activeMode);
        renderSingleFrame(0);
    }

    function syncBodyModeAttributes(
        runtime: ThemeRuntime | null,
        mode: PerformanceMode,
        simplified: boolean,
    ): void {
        const body = document.body;
        if (body === null) {
            return;
        }
        if (runtime === null) {
            if (body.getAttribute("data-theme-fx-mode") !== null) {
                body.removeAttribute("data-theme-fx-mode");
            }
            if (body.classList.contains("theme-fx-static")) {
                body.classList.remove("theme-fx-static");
            }
            if (body.classList.contains("theme-fx-simplified")) {
                body.classList.remove("theme-fx-simplified");
            }
            return;
        }
        if (body.getAttribute("data-theme-fx-mode") !== mode) {
            body.setAttribute("data-theme-fx-mode", mode);
        }
        const wantStatic = mode === "static" || prefersReducedMotion();
        if (body.classList.contains("theme-fx-static") !== wantStatic) {
            body.classList.toggle("theme-fx-static", wantStatic);
        }
        if (body.classList.contains("theme-fx-simplified") !== simplified) {
            body.classList.toggle("theme-fx-simplified", simplified);
        }
    }

    /** 同步当前激活主题与性能档位：负责懒挂载、硬销毁与启停。 */
    export function sync(): void {
        if (syncing) {
            return;
        }
        syncing = true;
        try {
            syncInternal();
        } finally {
            syncing = false;
        }
    }

    function syncInternal(): void {
        const nextRuntime = detectActiveRuntime();
        lastObservedThemeClass = nextRuntime?.bodyClass ?? "";
        if (nextRuntime === null) {
            if (activeRuntime !== null || mountedCanvasMode) {
                hardDisposeRuntime();
                activeRuntime = null;
            }
            activeSimplified = false;
            pausedReason = "inactive";
            syncBodyModeAttributes(null, "static", false);
            return;
        }

        const values = ThemeRegistry.getValues(nextRuntime.id);
        const nextMode = nextRuntime.getPerformanceMode();
        const nextSimplified = nextRuntime.isSimplified ? nextRuntime.isSimplified() : false;
        const themeChanged = activeRuntime !== nextRuntime;
        const modeChanged = activeMode !== nextMode;
        const simplifiedChanged = activeSimplified !== nextSimplified;

        if (themeChanged || (simplifiedChanged && mountedCanvasMode)) {
            hardDisposeRuntime();
            activeRuntime = nextRuntime;
        }

        activeMode = nextMode;
        activeSimplified = nextSimplified;
        syncBodyModeAttributes(nextRuntime, nextMode, nextSimplified);
        nextRuntime.applySettings(values);

        const nextPause = computePauseReason();
        if (nextPause === "reduced-motion" || nextPause === "static-mode") {
            if (mountedCanvasMode) {
                hardDisposeRuntime();
            }
            pausedReason = nextPause;
            return;
        }

        if (nextPause === "hidden") {
            pausedReason = "hidden";
            stopLoop();
            return;
        }

        const activeTierMode: Exclude<PerformanceMode, "static"> = nextMode === "high" ? "high" : "balanced";
        const tier = TIER_PROFILES[activeTierMode];
        frameInterval = tier.activeIntervalMs;

        if (!mountedCanvasMode) {
            const hostContext = createHostContext(nextRuntime, activeTierMode, nextSimplified);
            mountedCanvasMode = true;
            lastActivityAt = performance.now();
            nextRuntime.mount(hostContext);
            bindPointerListeners();
            resizeMounted();
        } else if (modeChanged) {
            backingScale = 1;
            backingDegraded = false;
            resizeMounted();
        }

        startLoop();
    }

    function handleActivity(): void {
        lastActivityAt = performance.now();
    }

    function handlePointerMove(event: PointerEvent): void {
        lastActivityAt = performance.now();
        pointer.clientX = event.clientX;
        pointer.clientY = event.clientY;
        pointer.nx = (event.clientX / Math.max(1, window.innerWidth)) * 2 - 1;
        pointer.ny = (event.clientY / Math.max(1, window.innerHeight)) * 2 - 1;
        pointer.inside = true;
        pointer.pressed = event.buttons > 0;
        activeRuntime?.onPointerMove?.(event.clientX, event.clientY, pointer.pressed);
    }

    function handlePointerDown(event: PointerEvent): void {
        lastActivityAt = performance.now();
        pointer.clientX = event.clientX;
        pointer.clientY = event.clientY;
        pointer.pressed = true;
        activeRuntime?.onPointerDown?.(event.clientX, event.clientY);
    }

    function handlePointerUp(): void {
        pointer.pressed = false;
    }

    function handlePointerLeave(): void {
        pointer.inside = false;
        pointer.pressed = false;
        pointer.nx = 0;
        pointer.ny = 0;
        activeRuntime?.onPointerLeave?.();
    }

    function handleResize(): void {
        if (resizeTimer !== 0) {
            window.clearTimeout(resizeTimer);
        }
        resizeTimer = window.setTimeout(() => {
            resizeTimer = 0;
            if (mountedCanvasMode && !document.hidden) {
                resizeMounted();
            }
        }, 160);
    }

    function handleSettingsChange(): void {
        if (activeRuntime === null) {
            sync();
            return;
        }
        const values = ThemeRegistry.getValues(activeRuntime.id);
        activeRuntime.applySettings(values);
        const nextMode = activeRuntime.getPerformanceMode();
        const nextSimplified = activeRuntime.isSimplified ? activeRuntime.isSimplified() : false;
        if (nextMode !== activeMode || nextSimplified !== activeSimplified) {
            sync();
            return;
        }
        if (mountedCanvasMode) {
            if (settingsTimer !== 0) {
                window.clearTimeout(settingsTimer);
            }
            settingsTimer = window.setTimeout(() => {
                settingsTimer = 0;
                if (mountedCanvasMode && !document.hidden) {
                    resizeMounted();
                }
            }, 150);
        }
    }

    function bindHostObservers(): void {
        if (hostObserversBound || document.body === null) {
            return;
        }
        hostObserversBound = true;

        const cores = navigator.hardwareConcurrency;
        quality = typeof cores === "number" && cores > 0 && cores <= 4 ? 0.72 : 1;

        const observer = new MutationObserver(() => {
            const currentThemeClass = detectActiveRuntime()?.bodyClass ?? "";
            if (currentThemeClass !== lastObservedThemeClass) {
                sync();
            }
        });
        observer.observe(document.body, { attributes: true, attributeFilter: ["class"] });

        const motionQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
        if (typeof motionQuery.addEventListener === "function") {
            motionQuery.addEventListener("change", sync);
        }

        document.addEventListener("visibilitychange", () => {
            if (document.hidden) {
                pausedReason = "hidden";
                stopLoop();
            } else {
                sync();
            }
        });

        window.addEventListener("theme-settings-change", handleSettingsChange);
        window.addEventListener("storage", (event: StorageEvent) => {
            if (event.key === "trpg_theme_settings_v1") {
                handleSettingsChange();
            }
        });

        if (typeof document.fonts !== "undefined") {
            void document.fonts.ready.then(() => {
                if (activeRuntime !== null && mountedCanvasMode) {
                    activeRuntime.onFontsReady?.(viewport);
                    renderSingleFrame(0);
                }
            });
        }

        initEventBus((detail) => {
            lastActivityAt = performance.now();
            activeRuntime?.onEvent?.(detail);
        });
    }

    export function register(runtime: ThemeRuntime): void {
        runtimes.set(runtime.id, runtime);
        if (document.body !== null) {
            bindHostObservers();
            sync();
        } else {
            document.addEventListener(
                "DOMContentLoaded",
                () => {
                    bindHostObservers();
                    sync();
                },
                { once: true },
            );
        }
    }

    export function diagnostics(): DiagnosticsSnapshot {
        return {
            activeThemeId: activeRuntime?.id ?? null,
            mode: activeMode,
            simplified: activeSimplified,
            running: frameHandle !== null,
            idle: performance.now() - lastActivityAt > IDLE_THRESHOLD_MS,
            pausedReason,
            canvasCount: managedCanvases.length + managedWebGL.length,
            webglCount: managedWebGL.filter((item) => item.active).length,
            avgFrameMs: Number(renderCost.toFixed(2)),
            frameIntervalMs: frameInterval,
        };
    }

    export const publicApi = {
        emit: emitEvent,
        sync,
        diagnostics,
        getActiveThemeId: (): string | null => activeRuntime?.id ?? null,
        getPerformanceMode: (): PerformanceMode => activeMode,
        isRunning: (): boolean => frameHandle !== null,
    };

    (window as unknown as { TrpgThemeFx?: typeof publicApi }).TrpgThemeFx = publicApi;
}
