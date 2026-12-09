/**
 * 「深渊帷幕」主题 · ThemeFxEngine 运行时注册入口（原版完整 + 精简模式双态）
 *
 * - 默认（simplified = false）：完整保留改之前的沉没教堂建筑、三层符文法阵、常驻注视深渊之眼、
 *   体积光柱与 68 枚孢子、13 根活体雕塑触手与法阵点燃扩散环，并接入 ThemeFxEngine 的真按需挂载、
 *   硬销毁、三档性能与叙事事件联动；
 * - 精简模式（simplified = true）：切换为克制三层电影景深（低噪水层 + 4–6 根水墨触手 + 氧化古铜星图残环
 *   + 仅事件触发睁开的深渊之眼）。
 */
namespace AbyssTheme {
    let managedCanvas: ThemeFxEngine.ManagedCanvas | null = null;
    let pointerSmoothX = 0;
    let pointerSmoothY = 0;
    let sceneTransitionAge = -1;

    function drawIgnition(scene: Scene): void {
        const progress = clamp(scene.time / 2.6, 0, 1);
        if (progress >= 1) {
            return;
        }
        const eased = easeOutCubic(progress);
        const fade = (1 - progress) * (1 - progress * 0.35);
        const radius = Math.min(scene.viewport.width, scene.viewport.height)
            * (0.1 + 0.96 * eased);
        const cx = scene.viewport.width * 0.5;
        const cy = scene.viewport.height * 0.455;
        const ctx = scene.ctx;
        ctx.save();
        ctx.globalCompositeOperation = "lighter";
        ctx.beginPath();
        ctx.arc(cx, cy, radius, 0, TAU);
        ctx.lineWidth = 1.8 + (1 - progress) * 7;
        ctx.strokeStyle = rgba(BRASS, 0.34 * fade * scene.intensity);
        ctx.stroke();

        // 内层反向细骨白仪式扩散环
        ctx.beginPath();
        ctx.arc(cx, cy, radius * 0.84, 0, TAU);
        ctx.lineWidth = 1.1;
        ctx.strokeStyle = rgba(BONE, 0.2 * fade * scene.intensity);
        ctx.stroke();
        ctx.restore();
    }

    const runtime: ThemeFxEngine.ThemeRuntime = {
        id: THEME_ID,
        bodyClass: THEME_CLASS,
        getPerformanceMode(): ThemeFxEngine.PerformanceMode {
            const values = ThemeRegistry.getValues(THEME_ID);
            return ThemeFxEngine.normalizePerformanceMode(values.performanceMode, "balanced");
        },
        isSimplified(): boolean {
            return ThemeRegistry.getValues(THEME_ID).simplified === true;
        },
        applySettings(values: ThemeRegistry.ThemeValues): void {
            AbyssFx.syncFromValues(values);
        },
        mount(host: ThemeFxEngine.HostContext): void {
            managedCanvas = host.createCanvas2D(CANVAS_CLASS);
            Atmosphere.mount(host);
            pointerSmoothX = 0;
            pointerSmoothY = 0;
            sceneTransitionAge = -1;
        },
        unmount(): void {
            Atmosphere.dispose();
            Environment.dispose?.();
            Tentacles.dispose?.();
            Sigils.dispose?.();
            Spores.dispose?.();
            Eye.dispose();
            AbyssFx.dispose();
            managedCanvas = null;
            sceneTransitionAge = -1;
        },
        onResize(viewport: Viewport, mode: ThemeFxEngine.PerformanceMode): void {
            const simplified = AbyssFx.settings().simplified;
            Environment.rebuild(viewport, mode, simplified);
            Tentacles.rebuild(viewport, mode, simplified);
            Sigils.rebuild(viewport, mode, simplified);
            Spores.rebuild(viewport, mode, simplified);
            AbyssFx.rebuild(viewport, mode, simplified);
            Atmosphere.resize(viewport, mode);
        },
        onFontsReady(viewport: Viewport): void {
            const s = AbyssFx.settings();
            AbyssFx.invalidateGlyphs();
            Sigils.rebuild(viewport, s.performanceMode, s.simplified);
        },
        onPointerMove(clientX: number, clientY: number, pressed: boolean): void {
            AbyssFx.onTrailMove(clientX, clientY, pressed);
        },
        onPointerDown(clientX: number, clientY: number): void {
            AbyssFx.onPointerDown(clientX, clientY);
            if (!AbyssFx.settings().simplified) {
                Tentacles.onPointerDown(clientX, clientY);
            }
        },
        onEvent(detail: ThemeFxEngine.FxEventDetail): void {
            Eye.triggerEvent(detail);
            Sigils.triggerEvent(detail);
            if (!AbyssFx.settings().simplified) {
                Tentacles.triggerEvent(detail);
            }
            if (detail.type === "scene_transition") {
                sceneTransitionAge = 0;
            }
        },
        onFrame(frame: ThemeFxEngine.FrameState): void {
            if (managedCanvas === null) {
                return;
            }
            const follow = Math.min(1, frame.delta * 4.5);
            pointerSmoothX = lerp(pointerSmoothX, frame.pointer.nx, follow);
            pointerSmoothY = lerp(pointerSmoothY, frame.pointer.ny, follow);

            let causticBoost = 0;
            if (sceneTransitionAge >= 0) {
                sceneTransitionAge += frame.delta;
                if (sceneTransitionAge >= 1.1) {
                    sceneTransitionAge = -1;
                } else {
                    causticBoost = Math.sin((sceneTransitionAge / 1.1) * Math.PI);
                }
            }

            const pointer: Pointer = {
                x: pointerSmoothX,
                y: pointerSmoothY,
                clientX: frame.pointer.clientX,
                clientY: frame.pointer.clientY,
                inside: frame.pointer.inside,
            };

            Atmosphere.draw(frame.time, pointer, frame.intensity, causticBoost);

            const ctx = managedCanvas.ctx;
            ctx.clearRect(0, 0, frame.viewport.width, frame.viewport.height);

            const scene: Scene = {
                ctx,
                viewport: frame.viewport,
                time: frame.time,
                delta: frame.delta,
                pointer,
                intensity: frame.intensity,
                quality: frame.quality,
                mode: frame.mode,
                simplified: frame.simplified,
                idle: frame.idle,
            };

            if (frame.simplified) {
                AbyssFx.drawAmbient(scene);
                Sigils.draw(scene);
                Tentacles.draw(scene);
                Environment.drawDepthFog(scene);
                Spores.draw(scene);
                AbyssFx.drawPointer(scene);
                Eye.draw(scene);
                return;
            }

            // 高级版完整绘制层次：沉没建筑 → 远景巨物暗影触手 → 漂移符文 → 三层法阵 → 注视之眼 → 光柱孢子 → 中/前景盘卷触手 → 景深暗雾 → 点燃环 → 指针符文
            Environment.draw(scene);
            Tentacles.drawBack(scene);
            AbyssFx.drawAmbient(scene);
            Sigils.draw(scene);
            Eye.draw(scene);
            Spores.draw(scene);
            Tentacles.draw(scene);
            Environment.drawDepthFog(scene);
            drawIgnition(scene);
            AbyssFx.drawPointer(scene);
        },
    };

    ThemeFxEngine.register(runtime);
}
