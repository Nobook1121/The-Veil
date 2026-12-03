/**
 * 「赛博档案」主题 · 背景 HUD 层（原版完整浮卡雷达 + 精简模式精工 HUD）
 *
 * - 默认（simplified = false）：保留原版右上角三段弧雷达 + 散落漂移的 CASE/FILE 档案索引卡 + 扫描带；
 * - 精简模式（simplified = true）：仅保留右上角精工示波刻度与扫描带，隐藏背景散落索引卡。
 * 静态文字、索引卡角标与扫描带均预烘焙至离屏贴图，零逐帧渐变、零逐帧 fillText，同时响应 trpg:fx-event。
 */
namespace CyberTheme {
    interface IndexCard {
        x: number;
        y: number;
        width: number;
        height: number;
        alpha: number;
        phase: number;
        driftX: number;
        driftY: number;
        rotation: number;
        sprite: HTMLCanvasElement;
    }

    interface HudPulse {
        type: ThemeFxEngine.FxEventType;
        age: number;
        duration: number;
        intensity: number;
    }

    let cards: IndexCard[] = [];
    let viewWidth = 0;
    let viewHeight = 0;
    let scanBandSprite: HTMLCanvasElement | null = null;
    let radarStaticSprite: HTMLCanvasElement | null = null;
    let warnBannerSprite: HTMLCanvasElement | null = null;
    let radarRadius = 42;
    let activePulse: HudPulse | null = null;

    function disposeSprites(): void {
        for (const card of cards) {
            ThemeFxEngine.disposeCanvas2D(card.sprite);
        }
        cards = [];
        ThemeFxEngine.disposeCanvas2D(scanBandSprite);
        ThemeFxEngine.disposeCanvas2D(radarStaticSprite);
        ThemeFxEngine.disposeCanvas2D(warnBannerSprite);
        scanBandSprite = null;
        radarStaticSprite = null;
        warnBannerSprite = null;
    }

    function bakeScanBand(): void {
        const w = 8;
        const h = 34;
        const canvas = document.createElement("canvas");
        canvas.width = w;
        canvas.height = h;
        const ctx = canvas.getContext("2d");
        if (ctx !== null) {
            const grad = ctx.createLinearGradient(0, 0, 0, h);
            grad.addColorStop(0, rgba(PHOSPHOR, 0));
            grad.addColorStop(0.8, rgba(PHOSPHOR, 0.45));
            grad.addColorStop(0.95, rgba(PHOSPHOR, 0.95));
            grad.addColorStop(1, rgba(PHOSPHOR, 0));
            ctx.fillStyle = grad;
            ctx.fillRect(0, 0, w, h);
        }
        scanBandSprite = canvas;
    }

    function bakeIndexCard(width: number, height: number, label: string): HTMLCanvasElement {
        const canvas = document.createElement("canvas");
        canvas.width = Math.ceil((width + 4) * 2);
        canvas.height = Math.ceil((height + 4) * 2);
        const ctx = canvas.getContext("2d");
        if (ctx !== null) {
            ctx.scale(2, 2);
            ctx.translate(2, 2);
            const corner = 7;
            ctx.strokeStyle = rgba(PHOSPHOR, 1);
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(0, corner); ctx.lineTo(0, 0); ctx.lineTo(corner, 0);
            ctx.moveTo(width - corner, 0); ctx.lineTo(width, 0); ctx.lineTo(width, corner);
            ctx.moveTo(0, height - corner); ctx.lineTo(0, height); ctx.lineTo(corner, height);
            ctx.moveTo(width - corner, height); ctx.lineTo(width, height); ctx.lineTo(width, height - corner);
            ctx.stroke();

            ctx.beginPath();
            ctx.moveTo(corner + 3, 3);
            ctx.lineTo(width * 0.46, 3);
            ctx.strokeStyle = rgba(ICE, 0.55);
            ctx.stroke();

            ctx.font = '9px "Share Tech Mono", "Cascadia Mono", monospace';
            ctx.fillStyle = rgba(AMBER, 1);
            ctx.fillText(label, 5, height - 6);
        }
        return canvas;
    }

    function bakeRadarAndBadge(simplified: boolean): void {
        const unit = clamp(Math.min(viewWidth, viewHeight) / 900, 0.78, 1.2);
        radarRadius = (simplified ? 36 : 44) * unit;
        const size = Math.ceil((radarRadius + 24) * 2);
        const canvas = document.createElement("canvas");
        canvas.width = size * 2;
        canvas.height = (size + 42) * 2;
        const ctx = canvas.getContext("2d");
        if (ctx !== null) {
            ctx.scale(2, 2);
            const cx = size * 0.5;
            const cy = size * 0.5;
            if (simplified) {
                ctx.strokeStyle = rgba(ICE, 0.42);
                ctx.lineWidth = 1;
                ctx.beginPath();
                ctx.arc(cx, cy, radarRadius, 0, ThemeFxEngine.TAU);
                ctx.stroke();
                for (let i = 0; i < 12; i += 1) {
                    const a = (i / 12) * ThemeFxEngine.TAU;
                    const major = i % 3 === 0;
                    const r0 = radarRadius * (major ? 0.84 : 0.92);
                    const r1 = radarRadius * 1.04;
                    ctx.beginPath();
                    ctx.moveTo(cx + Math.cos(a) * r0, cy + Math.sin(a) * r0);
                    ctx.lineTo(cx + Math.cos(a) * r1, cy + Math.sin(a) * r1);
                    ctx.strokeStyle = major ? rgba(AMBER, 0.65) : rgba(PHOSPHOR, 0.35);
                    ctx.lineWidth = major ? 1.2 : 0.8;
                    ctx.stroke();
                }
            }
            ctx.font = `500 ${Math.round(9 * unit)}px "Share Tech Mono", "Cascadia Mono", monospace`;
            ctx.textAlign = "right";
            ctx.fillStyle = rgba(PHOSPHOR, 0.9);
            ctx.fillText("ARCHIVE // NODE 07", cx + radarRadius, size + 10);
            ctx.fillStyle = rgba(ICE, 0.7);
            ctx.fillText(simplified ? "OPTICAL LINK OK" : "LINK STABLE", cx + radarRadius, size + 23);
        }
        radarStaticSprite = canvas;

        const warn = document.createElement("canvas");
        warn.width = 420;
        warn.height = 56;
        const wCtx = warn.getContext("2d");
        if (wCtx !== null) {
            wCtx.scale(2, 2);
            wCtx.fillStyle = "rgba(28, 7, 13, 0.86)";
            wCtx.fillRect(1, 1, 208, 26);
            wCtx.strokeStyle = rgba(ALERT, 0.85);
            wCtx.lineWidth = 1;
            wCtx.strokeRect(1.5, 1.5, 207, 25);
            wCtx.fillStyle = rgba(ALERT, 0.96);
            wCtx.fillRect(1.5, 1.5, 3, 25);
            wCtx.font = '600 10px "Share Tech Mono", "Cascadia Mono", monospace';
            wCtx.textAlign = "left";
            wCtx.textBaseline = "middle";
            wCtx.fillText("[SAN_DRIFT // WARN]", 12, 14.5);
        }
        warnBannerSprite = warn;
    }

    function rebuild(viewport: Viewport, _mode: ThemeFxEngine.PerformanceMode, simplified: boolean): void {
        viewWidth = viewport.width;
        viewHeight = viewport.height;
        disposeSprites();
        bakeScanBand();
        bakeRadarAndBadge(simplified);

        if (!simplified) {
            const seeded = createSessionRandom(0x51d3);
            const narrow = viewport.width < 900;
            const count = narrow ? 3 : 7;
            const labelHex = "0123456789ABCDEF";
            for (let index = 0; index < count; index += 1) {
                const width = 66 + seeded() * 86;
                const height = 24 + seeded() * 22;
                let code = "";
                for (let digit = 0; digit < 4; digit += 1) {
                    code += labelHex.charAt(Math.floor(seeded() * labelHex.length));
                }
                const label = `${seeded() < 0.5 ? "CASE" : "FILE"} // ${code}`;
                cards.push({
                    x: 40 + seeded() * Math.max(1, viewWidth - 220),
                    y: 90 + seeded() * Math.max(1, viewHeight - 260),
                    width,
                    height,
                    alpha: 0.05 + seeded() * 0.07,
                    phase: seeded() * ThemeFxEngine.TAU,
                    driftX: 3 + seeded() * 6,
                    driftY: 4 + seeded() * 8,
                    rotation: (seeded() - 0.5) * 0.05,
                    sprite: bakeIndexCard(width, height, label),
                });
            }
        }
    }

    function triggerEvent(detail: ThemeFxEngine.FxEventDetail): void {
        if (detail.type === "critical_success") {
            activePulse = { type: "critical_success", age: 0, duration: 0.36, intensity: detail.intensity ?? 1 };
        } else if (detail.type === "fumble") {
            activePulse = { type: "fumble", age: 0, duration: 0.2, intensity: detail.intensity ?? 1 };
        } else if (detail.type === "san_loss" || detail.type === "madness") {
            activePulse = {
                type: detail.type,
                age: 0,
                duration: detail.type === "madness" ? 1.7 : 1.25,
                intensity: detail.intensity ?? 1,
            };
        } else if (detail.type === "scene_transition") {
            activePulse = { type: "scene_transition", age: 0, duration: 0.48, intensity: detail.intensity ?? 1 };
        }
    }

    function currentEventDrift(): number {
        if (activePulse === null) {
            return 0;
        }
        const p = clamp(activePulse.age / activePulse.duration, 0, 1);
        if (activePulse.type === "fumble" || activePulse.type === "san_loss" || activePulse.type === "madness") {
            return Math.sin(p * Math.PI) * activePulse.intensity;
        }
        return 0;
    }

    function drawScanBand(scene: Scene): void {
        if (scanBandSprite === null) {
            return;
        }
        const ctx = scene.ctx;
        const speed = scene.simplified ? 0.045 : 0.055;
        const cycle = (scene.time * speed) % 1.3;
        if (cycle <= 1) {
            const y = cycle * viewHeight - 28;
            ctx.save();
            ctx.globalAlpha = (scene.simplified ? 0.08 : 0.095) * scene.intensity;
            ctx.drawImage(scanBandSprite, 0, y, viewWidth, 34);
            ctx.restore();
        }
    }

    function drawCards(scene: Scene): void {
        if (cards.length === 0) {
            return;
        }
        const ctx = scene.ctx;
        const time = scene.time;
        ctx.save();
        for (const card of cards) {
            const breathe = Math.sin(time * 0.42 + card.phase);
            const x = card.x + Math.sin(time * 0.18 + card.phase) * card.driftX;
            const y = card.y + Math.cos(time * 0.14 + card.phase) * card.driftY;
            const alpha = card.alpha * (0.72 + 0.28 * (0.5 + 0.5 * breathe)) * scene.intensity;
            ctx.save();
            ctx.translate(x, y);
            ctx.rotate(card.rotation + breathe * 0.004);
            ctx.globalAlpha = clamp(alpha * 1.15, 0, 0.36);
            ctx.drawImage(card.sprite, -2, -2, card.width + 4, card.height + 4);
            ctx.restore();
        }
        ctx.restore();
    }

    function drawRadar(scene: Scene): void {
        if (radarStaticSprite === null || (scene.simplified && viewWidth < 960)) {
            return;
        }
        const ctx = scene.ctx;
        const cssW = radarStaticSprite.width / 2;
        const cssH = radarStaticSprite.height / 2;
        const px = viewWidth - cssW - 18 - (scene.simplified ? scene.pointer.x * 3 : 0);
        const py = 56 - (scene.simplified ? scene.pointer.y * 2 : 0);
        const cx = px + cssW * 0.5;
        const cy = py + cssW * 0.5;
        const alpha = (scene.simplified ? 0.22 : 0.16) * scene.intensity;

        ctx.save();
        ctx.globalAlpha = alpha;
        ctx.drawImage(radarStaticSprite, px, py, cssW, cssH);

        ctx.globalAlpha = 1;
        ctx.lineCap = "round";
        const ringCount = scene.simplified ? 1 : 2;
        for (let ring = 0; ring < ringCount; ring += 1) {
            const r = scene.simplified ? radarRadius * 1.12 : radarRadius * (0.62 + ring * 0.38);
            ctx.strokeStyle = rgba(ICE, alpha * (ring === 0 ? 1.1 : 0.72));
            ctx.lineWidth = 1;
            for (let seg = 0; seg < 3; seg += 1) {
                const offset = scene.time * (ring === 0 ? 0.26 : -0.18) + (seg * ThemeFxEngine.TAU) / 3;
                ctx.beginPath();
                ctx.arc(cx, cy, r, offset, offset + 0.62);
                ctx.stroke();
            }
        }
        const sweep = scene.time * 0.36;
        ctx.strokeStyle = rgba(PHOSPHOR, alpha * 1.8);
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.moveTo(cx, cy);
        ctx.lineTo(cx + Math.cos(sweep) * radarRadius * 0.96, cy + Math.sin(sweep) * radarRadius * 0.96);
        ctx.stroke();
        ctx.restore();
    }

    function drawEventOverlay(scene: Scene): void {
        if (activePulse === null) {
            return;
        }
        activePulse.age += scene.delta;
        if (activePulse.age >= activePulse.duration) {
            activePulse = null;
            return;
        }
        const ctx = scene.ctx;
        const p = clamp(activePulse.age / activePulse.duration, 0, 1);
        const eased = easeOutCubic(p);
        const fade = 1 - p;

        ctx.save();
        if (activePulse.type === "critical_success") {
            const cx = viewWidth * 0.5;
            const cy = viewHeight * 0.48;
            const r = 36 + eased * Math.min(viewWidth, viewHeight) * 0.42;
            ctx.strokeStyle = rgba(AMBER, fade * 0.52);
            ctx.lineWidth = 1.6 * fade + 0.6;
            ctx.beginPath();
            ctx.arc(cx, cy, r, 0, ThemeFxEngine.TAU);
            ctx.stroke();
            ctx.strokeStyle = rgba(AMBER, fade * 0.45);
            ctx.lineWidth = 1.5;
            ctx.strokeRect(12, 12, viewWidth - 24, viewHeight - 24);
        } else if (activePulse.type === "fumble") {
            for (let i = 0; i < 4; i += 1) {
                const y = ((i * 0.23 + 0.14 + Math.sin(activePulse.age * 70 + i) * 0.04) % 1) * viewHeight;
                ctx.fillStyle = rgba(ALERT, fade * 0.26);
                ctx.fillRect(0, y, viewWidth, 2 + (i % 2) * 2);
                ctx.fillStyle = rgba(PHOSPHOR, fade * 0.18);
                ctx.fillRect(4, y + 1, viewWidth - 8, 1);
            }
            ctx.strokeStyle = rgba(ALERT, fade * 0.65);
            ctx.lineWidth = 2;
            ctx.strokeRect(10, 10, viewWidth - 20, viewHeight - 20);
        } else if (activePulse.type === "san_loss" || activePulse.type === "madness") {
            const flicker = 0.55 + 0.45 * Math.sin(activePulse.age * 24);
            const waveY = ((activePulse.age * 1.4) % 1) * viewHeight;
            ctx.fillStyle = rgba(ALERT, fade * 0.16 * flicker);
            ctx.fillRect(0, waveY, viewWidth, 3);
            if (warnBannerSprite !== null) {
                ctx.globalAlpha = clamp(fade * 1.15 * flicker, 0, 0.92);
                ctx.drawImage(warnBannerSprite, viewWidth - 232, 22, 210, 28);
            }
        } else if (activePulse.type === "scene_transition" && scanBandSprite !== null) {
            const y = eased * viewHeight - 18;
            ctx.globalAlpha = Math.sin(p * Math.PI) * 0.36;
            ctx.drawImage(scanBandSprite, 0, y, viewWidth, 42);
        }
        ctx.restore();
    }

    function draw(scene: Scene): void {
        drawScanBand(scene);
        drawCards(scene);
        drawRadar(scene);
        drawEventOverlay(scene);
    }

    export const Hud: CanvasLayerApi & {
        triggerEvent(detail: ThemeFxEngine.FxEventDetail): void;
        currentEventDrift(): number;
    } = {
        rebuild,
        draw,
        dispose: disposeSprites,
        triggerEvent,
        currentEventDrift,
    };
}
