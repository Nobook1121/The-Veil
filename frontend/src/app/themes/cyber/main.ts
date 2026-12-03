/**
 * 「赛博档案」主题 · ThemeFxEngine 运行时注册入口（原版完整 + 精简模式）
 */
namespace CyberTheme {
    let managedCanvas: ThemeFxEngine.ManagedCanvas | null = null;
    const pointerState: Pointer = { x: 0, y: 0, inside: false };

    const runtime: ThemeFxEngine.ThemeRuntime = {
        id: THEME_ID,
        bodyClass: THEME_CLASS,
        getPerformanceMode(): ThemeFxEngine.PerformanceMode {
            const values = ThemeRegistry.getValues(THEME_ID);
            if (values.enabled === false) {
                return "static";
            }
            return ThemeFxEngine.normalizePerformanceMode(values.performanceMode, "balanced");
        },
        isSimplified(): boolean {
            return ThemeRegistry.getValues(THEME_ID).simplified === true;
        },
        applySettings(values: ThemeRegistry.ThemeValues): void {
            Fx.syncFromValues(values);
        },
        mount(host: ThemeFxEngine.HostContext): void {
            managedCanvas = host.createCanvas2D(CANVAS_CLASS);
            Atmosphere.mount(host);
            Fx.mountDom(host);
        },
        unmount(): void {
            Atmosphere.dispose();
            Rain.dispose?.();
            Hud.dispose?.();
            Fx.unmountDom();
            managedCanvas = null;
        },
        onResize(viewport: Viewport, mode: ThemeFxEngine.PerformanceMode): void {
            const simplified = Fx.settings().simplified;
            Rain.rebuild(viewport, mode, simplified);
            Hud.rebuild(viewport, mode, simplified);
            Atmosphere.resize(viewport, mode);
        },
        onFontsReady(viewport: Viewport): void {
            const s = Fx.settings();
            Rain.invalidateGlyphs();
            Rain.rebuild(viewport, s.performanceMode, s.simplified);
            Hud.rebuild(viewport, s.performanceMode, s.simplified);
        },
        onPointerMove(clientX: number, clientY: number): void {
            Fx.onPointerMove(clientX, clientY);
        },
        onPointerDown(clientX: number, clientY: number): void {
            Fx.onPointerDown(clientX, clientY);
        },
        onPointerLeave(): void {
            Fx.onPointerLeave();
        },
        onEvent(detail: ThemeFxEngine.FxEventDetail): void {
            Hud.triggerEvent(detail);
            Fx.pulseFrame(detail.type);
        },
        onFrame(frame: ThemeFxEngine.FrameState): void {
            if (managedCanvas === null) {
                return;
            }
            pointerState.x = frame.pointer.nx;
            pointerState.y = frame.pointer.ny;
            pointerState.inside = frame.pointer.inside;

            const scene: Scene = {
                ctx: managedCanvas.ctx,
                viewport: frame.viewport,
                time: frame.time,
                delta: frame.delta,
                pointer: pointerState,
                intensity: frame.intensity,
                quality: frame.quality,
                mode: frame.mode,
                simplified: frame.simplified,
                idle: frame.idle,
            };

            const ctx = managedCanvas.ctx;
            ctx.clearRect(0, 0, frame.viewport.width, frame.viewport.height);
            Rain.draw(scene);
            Hud.draw(scene);
            Fx.drawParticles(scene);
            Fx.updateReticle(frame.delta, pointerState);
            Atmosphere.draw(
                frame.time,
                pointerState,
                Fx.settings().intensity * frame.intensity,
                Hud.currentEventDrift(),
            );
        },
    };

    ThemeFxEngine.register(runtime);
}
