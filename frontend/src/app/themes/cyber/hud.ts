/**
 * 「赛博档案」主题 · 背景 FUI / 遥测 HUD 层（高级版 3D 全息多面体 + 实时示波器 + 电路脉冲 + 精简模式精工 HUD）
 *
 * - 高级版（simplified = false）：
 *   1. 自适应避开右侧成员栏的 3D 旋转线框全息二十面体 + 同心万向雷达环 + 节点标签；
 *   2. 边缘 45° 倒角印刷电路数据总线 + 高速行进的光子脉冲包与节点点亮反馈；
 *   3. 实时双通道神经/信号示波器波形（磷青主波 + 冰蓝余辉，遇事件剧烈过载跳动）；
 *   4. 升级版加密档案索引浮卡（含微型柱状图、状态 LED、遮盖条与邻近节点调查连线）；
 *   5. 左右边缘微动光学高度标尺；
 *   6. 强化叙事事件特效（大成功六边形琥珀锁定环 / 大失败 RGB 水平撕裂 / 掉 SAN 遥测警告）。
 * - 精简模式（simplified = true）：保持右上角精工示波刻度与扫描带不变。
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
        warm: boolean;
        sprite: HTMLCanvasElement;
    }

    interface CircuitTrace {
        points: Array<{ x: number; y: number }>;
        totalLen: number;
        segLens: number[];
        speed: number;
        phase: number;
        warm: boolean;
        alpha: number;
    }

    interface HudPulse {
        type: ThemeFxEngine.FxEventType;
        age: number;
        duration: number;
        intensity: number;
    }

    // 预计算单位二十面体顶点与边（用于 3D 线框全息投影）
    const PHI = (1 + Math.sqrt(5)) / 2;
    const RAW_VERTS: Array<[number, number, number]> = [
        [-1, PHI, 0], [1, PHI, 0], [-1, -PHI, 0], [1, -PHI, 0],
        [0, -1, PHI], [0, 1, PHI], [0, -1, -PHI], [0, 1, -PHI],
        [PHI, 0, -1], [PHI, 0, 1], [-PHI, 0, -1], [-PHI, 0, 1],
    ];
    const ICO_VERTS: Array<[number, number, number]> = RAW_VERTS.map(([x, y, z]) => {
        const len = Math.hypot(x, y, z) || 1;
        return [x / len, y / len, z / len];
    });
    const ICO_EDGES: Array<[number, number]> = [
        [0, 11], [0, 5], [0, 1], [0, 7], [0, 10],
        [1, 5], [5, 11], [11, 10], [10, 7], [7, 1],
        [3, 9], [3, 4], [3, 2], [3, 6], [3, 8],
        [4, 9], [2, 4], [6, 2], [8, 6], [9, 8],
        [4, 5], [2, 11], [6, 10], [8, 7], [9, 1],
        [1, 9], [5, 4], [11, 2], [10, 6], [7, 8],
    ];
    const projectedX = new Array<number>(ICO_VERTS.length).fill(0);
    const projectedY = new Array<number>(ICO_VERTS.length).fill(0);
    const projectedZ = new Array<number>(ICO_VERTS.length).fill(0);

    let cards: IndexCard[] = [];
    let traces: CircuitTrace[] = [];
    let viewWidth = 0;
    let viewHeight = 0;
    let rightInset = 18;
    let leftInset = 18;
    let scanBandSprite: HTMLCanvasElement | null = null;
    let radarStaticSprite: HTMLCanvasElement | null = null;
    let warnBannerSprite: HTMLCanvasElement | null = null;
    let critBannerSprite: HTMLCanvasElement | null = null;
    let radarRadius = 46;
    let activePulse: HudPulse | null = null;

    function disposeSprites(): void {
        for (const card of cards) {
            ThemeFxEngine.disposeCanvas2D(card.sprite);
        }
        cards = [];
        traces = [];
        ThemeFxEngine.disposeCanvas2D(scanBandSprite);
        ThemeFxEngine.disposeCanvas2D(radarStaticSprite);
        ThemeFxEngine.disposeCanvas2D(warnBannerSprite);
        ThemeFxEngine.disposeCanvas2D(critBannerSprite);
        scanBandSprite = null;
        radarStaticSprite = null;
        warnBannerSprite = null;
        critBannerSprite = null;
    }

    function measureStageInsets(): void {
        // 尽量把全息雷达放在主内容可见区右上角，不被右侧成员栏遮住
        leftInset = viewWidth >= 1100 ? Math.min(250, viewWidth * 0.165) : 18;
        const rail = document.querySelector<HTMLElement>(".home-room-members");
        if (rail !== null) {
            const rect = rail.getBoundingClientRect();
            if (rect.width > 40 && rect.right >= viewWidth - 24) {
                rightInset = Math.min(viewWidth * 0.34, viewWidth - rect.left + 20);
                return;
            }
        }
        rightInset = viewWidth >= 1200 ? 276 : 22;
    }

    function bakeScanBand(): void {
        const w = 8;
        const h = 38;
        const canvas = document.createElement("canvas");
        canvas.width = w;
        canvas.height = h;
        const ctx = canvas.getContext("2d");
        if (ctx !== null) {
            const grad = ctx.createLinearGradient(0, 0, 0, h);
            grad.addColorStop(0, rgba(PHOSPHOR, 0));
            grad.addColorStop(0.76, rgba(PHOSPHOR, 0.38));
            grad.addColorStop(0.94, rgba(PHOSPHOR, 0.98));
            grad.addColorStop(1, rgba(PHOSPHOR, 0));
            ctx.fillStyle = grad;
            ctx.fillRect(0, 0, w, h);
        }
        scanBandSprite = canvas;
    }

    function bakeIndexCard(width: number, height: number, label: string, tag: string, seed: number): HTMLCanvasElement {
        const canvas = document.createElement("canvas");
        canvas.width = Math.ceil((width + 6) * 2);
        canvas.height = Math.ceil((height + 6) * 2);
        const ctx = canvas.getContext("2d");
        if (ctx !== null) {
            ctx.scale(2, 2);
            ctx.translate(3, 3);
            const cut = 6;
            const corner = 8;

            // 极淡切角半透明底板
            ctx.beginPath();
            ctx.moveTo(0, 0);
            ctx.lineTo(width - cut, 0);
            ctx.lineTo(width, cut);
            ctx.lineTo(width, height);
            ctx.lineTo(cut, height);
            ctx.lineTo(0, height - cut);
            ctx.closePath();
            ctx.fillStyle = "rgba(6, 22, 28, 0.42)";
            ctx.fill();
            ctx.strokeStyle = rgba(PHOSPHOR, 0.34);
            ctx.lineWidth = 0.7;
            ctx.stroke();

            // 四角强化 L 标尺
            ctx.strokeStyle = rgba(PHOSPHOR, 0.95);
            ctx.lineWidth = 1.1;
            ctx.beginPath();
            ctx.moveTo(0, corner); ctx.lineTo(0, 0); ctx.lineTo(corner, 0);
            ctx.moveTo(width - corner - 2, 0); ctx.lineTo(width - cut, 0); ctx.lineTo(width, cut);
            ctx.moveTo(width, height - corner); ctx.lineTo(width, height); ctx.lineTo(width - corner, height);
            ctx.stroke();

            // 顶部微型数据条 + 机密遮盖块
            ctx.fillStyle = rgba(ICE, 0.55);
            ctx.fillRect(10, 4.5, width * 0.36, 1.5);
            ctx.fillStyle = rgba(PHOSPHOR, 0.25);
            ctx.fillRect(10, 9.5, width * 0.52, 2.2);

            // 右侧微型频谱柱状图
            const bars = 5;
            const bx0 = width - bars * 3.8 - 6;
            for (let b = 0; b < bars; b += 1) {
                const bh = 3 + ((Math.sin(seed * 7.3 + b * 2.1) * 0.5 + 0.5) * Math.min(11, height * 0.34));
                ctx.fillStyle = b === bars - 1 ? rgba(AMBER, 0.8) : rgba(PHOSPHOR, 0.55);
                ctx.fillRect(bx0 + b * 3.6, height - 6 - bh, 2.2, bh);
            }

            // 档案编号
            ctx.font = '600 8.5px "Share Tech Mono", "Cascadia Mono", monospace';
            ctx.fillStyle = rgba(AMBER, 0.96);
            ctx.fillText(label, 6, height - 6);

            if (height >= 34) {
                ctx.font = '500 7px "Share Tech Mono", "Cascadia Mono", monospace';
                ctx.fillStyle = rgba(ICE, 0.72);
                ctx.fillText(tag, 6, 19);
            }
        }
        return canvas;
    }

    function bakeBanner(text: string, borderRgb: Rgb, bg: string): HTMLCanvasElement {
        const canvas = document.createElement("canvas");
        canvas.width = 456;
        canvas.height = 56;
        const ctx = canvas.getContext("2d");
        if (ctx !== null) {
            ctx.scale(2, 2);
            ctx.fillStyle = bg;
            ctx.fillRect(1, 1, 226, 26);
            ctx.strokeStyle = rgba(borderRgb, 0.88);
            ctx.lineWidth = 1;
            ctx.strokeRect(1.5, 1.5, 225, 25);
            ctx.fillStyle = rgba(borderRgb, 0.98);
            ctx.fillRect(1.5, 1.5, 3.5, 25);
            ctx.font = '600 9.5px "Share Tech Mono", "Cascadia Mono", monospace';
            ctx.textAlign = "left";
            ctx.textBaseline = "middle";
            ctx.fillText(text, 12, 14.5);
        }
        return canvas;
    }

    function bakeRadarAndBadge(simplified: boolean): void {
        const unit = clamp(Math.min(viewWidth, viewHeight) / 900, 0.78, 1.24);
        radarRadius = (simplified ? 36 : 56) * unit;
        const size = Math.ceil((radarRadius + 28) * 2);
        const canvas = document.createElement("canvas");
        canvas.width = size * 2;
        canvas.height = (size + 46) * 2;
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
            } else {
                // 高级版精密光学星仪刻度圈
                ctx.strokeStyle = rgba(PHOSPHOR, 0.32);
                ctx.lineWidth = 0.9;
                ctx.beginPath();
                ctx.arc(cx, cy, radarRadius, 0, ThemeFxEngine.TAU);
                ctx.stroke();

                ctx.strokeStyle = rgba(ICE, 0.24);
                ctx.lineWidth = 0.75;
                ctx.beginPath();
                ctx.arc(cx, cy, radarRadius * 0.68, 0, ThemeFxEngine.TAU);
                ctx.stroke();

                // 36 道周向刻度（四象限琥珀主标）
                for (let i = 0; i < 36; i += 1) {
                    const a = (i / 36) * ThemeFxEngine.TAU;
                    const cardinal = i % 9 === 0;
                    const major = i % 3 === 0;
                    const r0 = radarRadius * (cardinal ? 0.84 : major ? 0.91 : 0.95);
                    const r1 = radarRadius * (cardinal ? 1.12 : major ? 1.05 : 1.01);
                    ctx.beginPath();
                    ctx.moveTo(cx + Math.cos(a) * r0, cy + Math.sin(a) * r0);
                    ctx.lineTo(cx + Math.cos(a) * r1, cy + Math.sin(a) * r1);
                    ctx.strokeStyle = cardinal ? rgba(AMBER, 0.85) : rgba(PHOSPHOR, major ? 0.55 : 0.26);
                    ctx.lineWidth = cardinal ? 1.4 : 0.75;
                    ctx.stroke();
                }

                // 十字准星细线
                ctx.strokeStyle = rgba(ICE, 0.18);
                ctx.lineWidth = 0.65;
                ctx.beginPath();
                ctx.moveTo(cx - radarRadius * 1.18, cy);
                ctx.lineTo(cx - radarRadius * 0.45, cy);
                ctx.moveTo(cx + radarRadius * 0.45, cy);
                ctx.lineTo(cx + radarRadius * 1.18, cy);
                ctx.moveTo(cx, cy - radarRadius * 1.18);
                ctx.lineTo(cx, cy - radarRadius * 0.45);
                ctx.moveTo(cx, cy + radarRadius * 0.45);
                ctx.lineTo(cx, cy + radarRadius * 1.18);
                ctx.stroke();
            }

            ctx.font = `600 ${Math.round(8.5 * unit)}px "Share Tech Mono", "Cascadia Mono", monospace`;
            ctx.textAlign = "right";
            ctx.fillStyle = rgba(PHOSPHOR, 0.92);
            ctx.fillText("ARCHIVE // NODE 07", cx + radarRadius + 8, size + 10);
            ctx.fillStyle = rgba(simplified ? ICE : AMBER, 0.8);
            ctx.fillText(simplified ? "OPTICAL LINK OK" : "HOLO-CORE // SYNCED", cx + radarRadius + 8, size + 23);
        }
        radarStaticSprite = canvas;

        warnBannerSprite = bakeBanner("[SAN_DRIFT // WARN]", ALERT, "rgba(28, 7, 13, 0.88)");
        critBannerSprite = bakeBanner("[CHECKSUM // VERIFIED]", AMBER, "rgba(26, 18, 6, 0.88)");
    }

    function buildCircuitTraces(seeded: () => number): void {
        traces = [];
        if (viewWidth < 760) return;

        const addPath = (pts: Array<{ x: number; y: number }>, warm: boolean, alpha: number) => {
            const segLens: number[] = [];
            let totalLen = 0;
            for (let i = 1; i < pts.length; i += 1) {
                const a = pts[i - 1]!;
                const b = pts[i]!;
                const l = Math.hypot(b.x - a.x, b.y - a.y);
                segLens.push(l);
                totalLen += l;
            }
            if (totalLen < 20) return;
            traces.push({
                points: pts,
                totalLen,
                segLens,
                speed: 75 + seeded() * 90,
                phase: seeded() * (totalLen + 260),
                warm,
                alpha,
            });
        };

        const stageL = Math.max(12, leftInset - 12);
        const stageR = Math.min(viewWidth - 12, viewWidth - rightInset + 12);
        const stageW = Math.max(220, stageR - stageL);

        // 左翼 45° 倒角印刷电路总线
        addPath([
            { x: stageL, y: viewHeight * 0.20 },
            { x: stageL + stageW * 0.09, y: viewHeight * 0.20 },
            { x: stageL + stageW * 0.13, y: viewHeight * 0.20 + 34 },
            { x: stageL + stageW * 0.13, y: viewHeight * 0.44 },
            { x: stageL + stageW * 0.17, y: viewHeight * 0.44 + 28 },
        ], false, 0.32);
        addPath([
            { x: stageL, y: viewHeight * 0.74 },
            { x: stageL + stageW * 0.08, y: viewHeight * 0.74 },
            { x: stageL + stageW * 0.12, y: viewHeight * 0.74 - 38 },
            { x: stageL + stageW * 0.21, y: viewHeight * 0.74 - 38 },
        ], true, 0.28);

        // 右翼 45° 倒角印刷电路总线
        addPath([
            { x: stageR, y: viewHeight * 0.34 },
            { x: stageR - stageW * 0.08, y: viewHeight * 0.34 },
            { x: stageR - stageW * 0.12, y: viewHeight * 0.34 + 36 },
            { x: stageR - stageW * 0.12, y: viewHeight * 0.58 },
            { x: stageR - stageW * 0.18, y: viewHeight * 0.58 + 34 },
        ], false, 0.32);
        addPath([
            { x: stageR, y: viewHeight * 0.78 },
            { x: stageR - stageW * 0.10, y: viewHeight * 0.78 },
            { x: stageR - stageW * 0.14, y: viewHeight * 0.78 - 32 },
            { x: stageR - stageW * 0.22, y: viewHeight * 0.78 - 32 },
        ], true, 0.28);

        // 顶部与底部微总线
        addPath([
            { x: stageL + stageW * 0.22, y: 12 },
            { x: stageL + stageW * 0.34, y: 12 },
            { x: stageL + stageW * 0.37, y: 38 },
            { x: stageL + stageW * 0.54, y: 38 },
        ], false, 0.26);
        addPath([
            { x: stageR - stageW * 0.18, y: viewHeight - 16 },
            { x: stageR - stageW * 0.32, y: viewHeight - 16 },
            { x: stageR - stageW * 0.35, y: viewHeight - 44 },
            { x: stageR - stageW * 0.48, y: viewHeight - 44 },
        ], false, 0.26);
    }

    function rebuild(viewport: Viewport, _mode: ThemeFxEngine.PerformanceMode, simplified: boolean): void {
        viewWidth = viewport.width;
        viewHeight = viewport.height;
        disposeSprites();
        measureStageInsets();
        bakeScanBand();
        bakeRadarAndBadge(simplified);

        if (!simplified) {
            const seeded = createSessionRandom(0x51d3);
            const narrow = viewport.width < 900;
            const count = narrow ? 4 : 8;
            const labelHex = "0123456789ABCDEF";
            const prefixes = ["CASE", "FILE", "NODE", "DOSS"];
            const tags = ["CLEARANCE-04", "ENC // AES256", "SIG // ACTIVE", "MEM_TRACE"];
            const minX = Math.max(24, leftInset + 10);
            const maxX = Math.max(minX + 80, viewWidth - rightInset - 150);

            for (let index = 0; index < count; index += 1) {
                const width = 92 + seeded() * 68;
                const height = 30 + seeded() * 20;
                let code = "";
                for (let digit = 0; digit < 4; digit += 1) {
                    code += labelHex.charAt(Math.floor(seeded() * labelHex.length));
                }
                const prefix = prefixes[index % prefixes.length] ?? "CASE";
                const tag = tags[index % tags.length] ?? "SIG // ACTIVE";
                const label = `${prefix} // ${code}`;
                // 优先分布在画面偏左/偏右或上下角落，形成包围式情报墙
                const tX = index % 2 === 0 ? seeded() * 0.36 : 0.62 + seeded() * 0.38;
                const x = lerp(minX, maxX, tX);
                const y = 78 + ((index + 0.35 + seeded() * 0.4) / count) * Math.max(120, viewHeight - 210);
                cards.push({
                    x,
                    y,
                    width,
                    height,
                    alpha: 0.24 + seeded() * 0.16,
                    phase: seeded() * ThemeFxEngine.TAU,
                    driftX: 4 + seeded() * 7,
                    driftY: 4 + seeded() * 8,
                    rotation: (seeded() - 0.5) * 0.032,
                    warm: index % 3 === 0,
                    sprite: bakeIndexCard(width, height, label, tag, index + 1),
                });
            }
            buildCircuitTraces(seeded);
        }
    }

    function triggerEvent(detail: ThemeFxEngine.FxEventDetail): void {
        if (detail.type === "critical_success") {
            activePulse = { type: "critical_success", age: 0, duration: 0.65, intensity: detail.intensity ?? 1 };
        } else if (detail.type === "fumble") {
            activePulse = { type: "fumble", age: 0, duration: 0.32, intensity: detail.intensity ?? 1 };
        } else if (detail.type === "san_loss" || detail.type === "madness") {
            activePulse = {
                type: detail.type,
                age: 0,
                duration: detail.type === "madness" ? 1.85 : 1.35,
                intensity: detail.intensity ?? 1,
            };
        } else if (detail.type === "scene_transition") {
            activePulse = { type: "scene_transition", age: 0, duration: 0.52, intensity: detail.intensity ?? 1 };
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
        const speed = scene.simplified ? 0.045 : 0.056;
        const cycle = (scene.time * speed) % 1.28;
        if (cycle <= 1) {
            const y = cycle * viewHeight - 30;
            ctx.save();
            ctx.globalAlpha = (scene.simplified ? 0.08 : 0.11) * scene.intensity;
            ctx.drawImage(scanBandSprite, 0, y, viewWidth, 38);
            ctx.restore();
        }
    }

    function drawCircuitTraces(scene: Scene): void {
        if (traces.length === 0) return;
        const ctx = scene.ctx;
        const t = scene.time;
        const fxScale = clamp(Fx.settings().intensity, 0.25, 1);
        ctx.save();
        for (const tr of traces) {
            const pts = tr.points;
            if (pts.length < 2) continue;
            const tone = tr.warm ? AMBER : PHOSPHOR;
            ctx.beginPath();
            ctx.moveTo(pts[0]!.x, pts[0]!.y);
            for (let i = 1; i < pts.length; i += 1) {
                ctx.lineTo(pts[i]!.x, pts[i]!.y);
            }
            ctx.strokeStyle = rgba(tone, tr.alpha * fxScale * scene.intensity);
            ctx.lineWidth = 0.9;
            ctx.stroke();

            // 焊盘节点
            const last = pts[pts.length - 1]!;
            ctx.beginPath();
            ctx.arc(last.x, last.y, 2.4, 0, ThemeFxEngine.TAU);
            ctx.fillStyle = rgba(tone, tr.alpha * 1.9 * fxScale * scene.intensity);
            ctx.fill();
            ctx.beginPath();
            ctx.arc(last.x, last.y, 5.2, 0, ThemeFxEngine.TAU);
            ctx.strokeStyle = rgba(tone, tr.alpha * 0.95 * fxScale * scene.intensity);
            ctx.lineWidth = 0.7;
            ctx.stroke();

            // 高速行进光子信号包
            const cycleLen = tr.totalLen + 260;
            const headDist = (t * tr.speed + tr.phase) % cycleLen;
            if (headDist <= tr.totalLen + 36) {
                let acc = 0;
                for (let i = 0; i < tr.segLens.length; i += 1) {
                    const segL = tr.segLens[i] ?? 1;
                    if (headDist >= acc && headDist <= acc + segL) {
                        const k = (headDist - acc) / Math.max(1, segL);
                        const a = pts[i]!;
                        const b = pts[i + 1]!;
                        const px = lerp(a.x, b.x, k);
                        const py = lerp(a.y, b.y, k);
                        const tailK = Math.max(0, k - 28 / Math.max(1, segL));
                        ctx.beginPath();
                        ctx.moveTo(lerp(a.x, b.x, tailK), lerp(a.y, b.y, tailK));
                        ctx.lineTo(px, py);
                        ctx.strokeStyle = rgba(tone, 0.72 * fxScale * scene.intensity);
                        ctx.lineWidth = 1.7;
                        ctx.stroke();
                        drawGlow(ctx, tone, px, py, 9, 0.34 * fxScale * scene.intensity);
                        break;
                    }
                    acc += segL;
                }
                if (headDist > tr.totalLen - 10 && headDist < tr.totalLen + 36) {
                    const ping = 1 - Math.abs(headDist - tr.totalLen) / 36;
                    drawGlow(ctx, tone, last.x, last.y, 14, 0.3 * ping * fxScale * scene.intensity);
                }
            }
        }
        ctx.restore();
    }

    function drawCards(scene: Scene): void {
        if (cards.length === 0) {
            return;
        }
        const ctx = scene.ctx;
        const time = scene.time;
        const centers: Array<{ x: number; y: number }> = [];
        ctx.save();
        for (const card of cards) {
            const breathe = Math.sin(time * 0.45 + card.phase);
            const x = card.x + Math.sin(time * 0.19 + card.phase) * card.driftX - scene.pointer.x * 6;
            const y = card.y + Math.cos(time * 0.15 + card.phase) * card.driftY - scene.pointer.y * 4;
            centers.push({ x: x + card.width * 0.5, y: y + card.height * 0.5 });

            const alpha = card.alpha * (0.76 + 0.24 * (0.5 + 0.5 * breathe)) * scene.intensity;
            ctx.save();
            ctx.translate(x, y);
            ctx.rotate(card.rotation + breathe * 0.004);
            ctx.globalAlpha = clamp(alpha * 1.45, 0, 0.66);
            ctx.drawImage(card.sprite, -3, -3, card.width + 6, card.height + 6);

            // 左上角呼吸状态 LED
            const blink = 0.35 + 0.65 * Math.pow(0.5 + 0.5 * Math.sin(time * 2.2 + card.phase * 2), 2);
            ctx.fillStyle = rgba(card.warm ? AMBER : PHOSPHOR, blink);
            ctx.fillRect(4.5, 4.2, 2.6, 2.6);
            ctx.restore();
        }

        // 邻近档案卡之间的极淡虚线情报关联丝
        ctx.setLineDash([3, 6]);
        ctx.lineWidth = 0.65;
        for (let i = 0; i < centers.length; i += 1) {
            const a = centers[i]!;
            for (let j = i + 1; j < centers.length; j += 1) {
                const b = centers[j]!;
                const d = Math.hypot(b.x - a.x, b.y - a.y);
                if (d > 90 && d < 320) {
                    const fade = (1 - d / 320) * 0.21 * scene.intensity;
                    ctx.strokeStyle = rgba(ICE, fade);
                    ctx.beginPath();
                    ctx.moveTo(a.x, a.y);
                    ctx.lineTo(b.x, b.y);
                    ctx.stroke();
                }
            }
        }
        ctx.restore();
    }

    function drawWireframeHologram(ctx: CanvasRenderingContext2D, cx: number, cy: number, radius: number, scene: Scene, alpha: number): void {
        const t = scene.time;
        const drift = currentEventDrift();
        const yaw = t * 0.38 + scene.pointer.x * 0.55 + drift * 0.6;
        const pitch = t * 0.24 + scene.pointer.y * 0.42;
        const cyaw = Math.cos(yaw);
        const syaw = Math.sin(yaw);
        const cpitch = Math.cos(pitch);
        const spitch = Math.sin(pitch);

        for (let i = 0; i < ICO_VERTS.length; i += 1) {
            const v = ICO_VERTS[i]!;
            // 绕 Y 轴旋转
            const x1 = v[0] * cyaw + v[2] * syaw;
            const z1 = -v[0] * syaw + v[2] * cyaw;
            // 绕 X 轴旋转
            const y2 = v[1] * cpitch - z1 * spitch;
            const z2 = v[1] * spitch + z1 * cpitch;
            const persp = 2.6 / (2.6 - z2 * 0.72);
            projectedX[i] = cx + x1 * radius * persp;
            projectedY[i] = cy + y2 * radius * persp;
            projectedZ[i] = z2;
        }

        ctx.save();
        ctx.lineCap = "round";
        const edgeColor = drift > 0.15 ? ALERT : PHOSPHOR;
        for (const [a, b] of ICO_EDGES) {
            const zAvg = ((projectedZ[a] ?? 0) + (projectedZ[b] ?? 0)) * 0.5;
            const depthAlpha = clamp((0.42 + (zAvg + 1) * 0.5) * alpha * 1.65, 0.08, 0.9);
            ctx.strokeStyle = rgba(zAvg > 0.15 ? edgeColor : ICE, depthAlpha);
            ctx.lineWidth = zAvg > 0.2 ? 1.3 : 0.85;
            ctx.beginPath();
            ctx.moveTo(projectedX[a] ?? cx, projectedY[a] ?? cy);
            ctx.lineTo(projectedX[b] ?? cx, projectedY[b] ?? cy);
            ctx.stroke();
        }
        // 前景顶点琥珀/磷青微点
        for (let i = 0; i < ICO_VERTS.length; i += 1) {
            const z = projectedZ[i] ?? 0;
            if (z < -0.1) continue;
            ctx.fillStyle = rgba(i % 4 === 0 ? AMBER : edgeColor, clamp((0.45 + z * 0.5) * alpha * 1.9, 0, 0.85));
            ctx.beginPath();
            ctx.arc(projectedX[i] ?? cx, projectedY[i] ?? cy, i % 4 === 0 ? 1.9 : 1.3, 0, ThemeFxEngine.TAU);
            ctx.fill();
        }
        // 核心脉动能量点
        const corePulse = 0.65 + 0.35 * Math.sin(t * 2.8);
        drawGlow(ctx, drift > 0.15 ? ALERT : AMBER, cx, cy, radius * 0.48, alpha * 0.55 * corePulse);
        ctx.restore();
    }

    function drawOscilloscope(scene: Scene, anchorRightX: number, anchorTopY: number): void {
        if (viewWidth < 920) return;
        const ctx = scene.ctx;
        const t = scene.time;
        const drift = currentEventDrift();
        const w = 138;
        const h = 28;
        const x0 = anchorRightX - w;
        const y0 = anchorTopY;
        const midY = y0 + h * 0.5;
        const baseAlpha = 0.62 * scene.intensity * clamp(Fx.settings().intensity + 0.32, 0.5, 1.15);

        ctx.save();
        // 极淡示波基线与标尺框
        ctx.strokeStyle = rgba(ICE, baseAlpha * 0.36);
        ctx.lineWidth = 0.65;
        ctx.strokeRect(x0, y0, w, h);
        ctx.beginPath();
        ctx.moveTo(x0, midY);
        ctx.lineTo(x0 + w, midY);
        ctx.stroke();

        // CH2 冰蓝余辉副波
        const steps = 42;
        ctx.beginPath();
        for (let i = 0; i <= steps; i += 1) {
            const p = i / steps;
            const env = Math.sin(p * Math.PI);
            const sig = Math.sin(p * 14 - t * 3.1) * 0.42 + Math.cos(p * 27 + t * 2.2) * 0.24;
            const py = midY + sig * (h * 0.36) * env;
            const px = x0 + p * w;
            if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
        }
        ctx.strokeStyle = rgba(ICE, baseAlpha * 0.58);
        ctx.lineWidth = 0.85;
        ctx.stroke();

        // CH1 磷青主神经波形（带周期性心跳尖峰与事件过载）
        const spikePos = (t * 0.55) % 1;
        ctx.beginPath();
        for (let i = 0; i <= steps; i += 1) {
            const p = i / steps;
            const env = Math.sin(p * Math.PI);
            const dSpike = (p - spikePos) * 16;
            const heartbeat = Math.exp(-dSpike * dSpike) * Math.sin(dSpike * 3.4) * 1.15;
            const noiseWave = Math.sin(p * 18 - t * 4.4) * 0.26 + Math.sin(p * 41 + t * 9.5) * (0.08 + drift * 0.55);
            const py = midY + (heartbeat + noiseWave) * (h * 0.42) * env;
            const px = x0 + p * w;
            if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
        }
        ctx.strokeStyle = rgba(drift > 0.12 ? ALERT : PHOSPHOR, baseAlpha * 1.45);
        ctx.lineWidth = 1.25;
        ctx.stroke();

        // 活跃扫描头光点
        const sx = x0 + spikePos * w;
        drawGlow(ctx, drift > 0.12 ? ALERT : PHOSPHOR, sx, midY, 8, baseAlpha * 0.9);
        ctx.restore();
    }

    function drawMarginAltimeter(scene: Scene): void {
        if (viewWidth < 1024) return;
        const ctx = scene.ctx;
        const stageL = leftInset + 6;
        const stageR = viewWidth - rightInset - 6;
        const scroll = (scene.time * 12) % 16;
        const alpha = 0.34 * scene.intensity;
        ctx.save();
        ctx.strokeStyle = rgba(PHOSPHOR, alpha);
        ctx.lineWidth = 0.8;
        const startY = viewHeight * 0.24;
        const endY = viewHeight * 0.76;
        let idx = 0;
        for (let y = startY + scroll; y < endY; y += 16) {
            const major = idx % 4 === 0;
            const len = major ? 7 : 3.5;
            ctx.beginPath();
            ctx.moveTo(stageL, y);
            ctx.lineTo(stageL + len, y);
            ctx.moveTo(stageR, y);
            ctx.lineTo(stageR - len, y);
            ctx.stroke();
            idx += 1;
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

        const px = scene.simplified
            ? viewWidth - cssW - 18 - scene.pointer.x * 3
            : Math.max(leftInset + 20, viewWidth - rightInset - cssW - 18) - scene.pointer.x * 5;
        const py = (scene.simplified ? 56 : 104) - (scene.simplified ? scene.pointer.y * 2 : scene.pointer.y * 3.5);
        const cx = px + cssW * 0.5;
        const cy = py + cssW * 0.5;
        const alpha = (scene.simplified ? 0.22 : 0.56) * scene.intensity;

        ctx.save();
        ctx.globalAlpha = alpha;
        ctx.drawImage(radarStaticSprite, px, py, cssW, cssH);

        ctx.globalAlpha = 1;
        ctx.lineCap = "round";
        const ringCount = scene.simplified ? 1 : 3;
        for (let ring = 0; ring < ringCount; ring += 1) {
            const r = scene.simplified
                ? radarRadius * 1.12
                : radarRadius * (0.58 + ring * 0.27);
            const tone = ring === 2 ? AMBER : ring === 0 ? PHOSPHOR : ICE;
            ctx.strokeStyle = rgba(tone, alpha * (ring === 0 ? 1.15 : 0.78));
            ctx.lineWidth = ring === 1 ? 1.15 : 0.85;
            const segs = ring === 2 ? 4 : 3;
            for (let seg = 0; seg < segs; seg += 1) {
                const offset = scene.time * (ring % 2 === 0 ? 0.28 : -0.2) + (seg * ThemeFxEngine.TAU) / segs;
                ctx.beginPath();
                ctx.arc(cx, cy, r, offset, offset + (ring === 2 ? 0.36 : 0.66));
                ctx.stroke();
            }
        }

        // 雷达扇形余辉扫描线
        const sweep = scene.time * 0.42;
        if (!scene.simplified) {
            for (let s = 0; s < 10; s += 1) {
                const f = 1 - s / 10;
                const a0 = sweep - ((s + 1) / 10) * 0.48;
                const a1 = sweep - (s / 10) * 0.48;
                ctx.beginPath();
                ctx.moveTo(cx, cy);
                ctx.arc(cx, cy, radarRadius * 0.96, a0, a1);
                ctx.closePath();
                ctx.fillStyle = rgba(PHOSPHOR, alpha * 0.22 * f * f);
                ctx.fill();
            }
        }
        ctx.strokeStyle = rgba(PHOSPHOR, alpha * 1.8);
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.moveTo(cx, cy);
        ctx.lineTo(cx + Math.cos(sweep) * radarRadius * 0.98, cy + Math.sin(sweep) * radarRadius * 0.98);
        ctx.stroke();

        // 高级版：雷达中央嵌入 3D 旋转线框二十面体 + 下方实时示波器
        if (!scene.simplified) {
            drawWireframeHologram(ctx, cx, cy, radarRadius * 0.56, scene, alpha * 0.95);
            drawOscilloscope(scene, px + cssW - 4, py + cssH - 8);
        }
        ctx.restore();
    }

    function tracePolygon(ctx: CanvasRenderingContext2D, cx: number, cy: number, r: number, sides: number, rot: number): void {
        ctx.beginPath();
        for (let i = 0; i <= sides; i += 1) {
            const a = rot + (i / sides) * ThemeFxEngine.TAU;
            const x = cx + Math.cos(a) * r;
            const y = cy + Math.sin(a) * r;
            if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.closePath();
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
        const bannerX = Math.max(24, viewWidth - rightInset - 236);

        ctx.save();
        if (activePulse.type === "critical_success") {
            const cx = viewWidth * 0.5;
            const cy = viewHeight * 0.48;
            const r = 36 + eased * Math.min(viewWidth, viewHeight) * 0.44;
            ctx.strokeStyle = rgba(AMBER, fade * 0.58);
            ctx.lineWidth = 1.8 * fade + 0.6;
            if (scene.simplified) {
                ctx.beginPath();
                ctx.arc(cx, cy, r, 0, ThemeFxEngine.TAU);
                ctx.stroke();
            } else {
                tracePolygon(ctx, cx, cy, r, 6, eased * 0.5);
                ctx.stroke();
                ctx.strokeStyle = rgba(PHOSPHOR, fade * 0.42);
                ctx.lineWidth = 1;
                tracePolygon(ctx, cx, cy, r * 0.78, 8, -eased * 0.7);
                ctx.stroke();
                if (critBannerSprite !== null) {
                    ctx.globalAlpha = clamp(fade * 1.4, 0, 0.92);
                    ctx.drawImage(critBannerSprite, bannerX, 24, 228, 28);
                    ctx.globalAlpha = 1;
                }
            }
            ctx.strokeStyle = rgba(AMBER, fade * 0.46);
            ctx.lineWidth = 1.5;
            ctx.strokeRect(12, 12, viewWidth - 24, viewHeight - 24);
        } else if (activePulse.type === "fumble") {
            const slices = scene.simplified ? 4 : 7;
            for (let i = 0; i < slices; i += 1) {
                const y = ((i * (1 / slices) + 0.08 + Math.sin(activePulse.age * 74 + i * 2.1) * 0.05) % 1) * viewHeight;
                const shift = Math.sin(activePulse.age * 90 + i) * 14;
                ctx.fillStyle = rgba(ALERT, fade * 0.3);
                ctx.fillRect(Math.max(0, shift), y, viewWidth, 2 + (i % 3) * 1.5);
                ctx.fillStyle = rgba(PHOSPHOR, fade * 0.22);
                ctx.fillRect(Math.max(0, -shift), y + 1.5, viewWidth - 8, 1);
            }
            ctx.strokeStyle = rgba(ALERT, fade * 0.72);
            ctx.lineWidth = 2;
            ctx.strokeRect(10, 10, viewWidth - 20, viewHeight - 20);
        } else if (activePulse.type === "san_loss" || activePulse.type === "madness") {
            const flicker = 0.55 + 0.45 * Math.sin(activePulse.age * 24);
            const waveY = ((activePulse.age * 1.4) % 1) * viewHeight;
            ctx.fillStyle = rgba(ALERT, fade * 0.18 * flicker);
            ctx.fillRect(0, waveY, viewWidth, 3);
            if (!scene.simplified) {
                const waveY2 = ((1 - activePulse.age * 0.9) % 1 + 1) % 1 * viewHeight;
                ctx.fillStyle = rgba(ICE, fade * 0.12 * flicker);
                ctx.fillRect(0, waveY2, viewWidth, 1.5);
            }
            if (warnBannerSprite !== null) {
                ctx.globalAlpha = clamp(fade * 1.18 * flicker, 0, 0.94);
                ctx.drawImage(warnBannerSprite, scene.simplified ? viewWidth - 232 : bannerX, 24, 228, 28);
            }
        } else if (activePulse.type === "scene_transition" && scanBandSprite !== null) {
            const y = eased * viewHeight - 18;
            ctx.globalAlpha = Math.sin(p * Math.PI) * 0.4;
            ctx.drawImage(scanBandSprite, 0, y, viewWidth, 44);
            if (!scene.simplified) {
                ctx.fillStyle = rgba(AMBER, Math.sin(p * Math.PI) * 0.5);
                ctx.fillRect(0, y + 36, viewWidth, 1.5);
            }
        }
        ctx.restore();
    }

    function draw(scene: Scene): void {
        drawScanBand(scene);
        if (!scene.simplified) {
            drawCircuitTraces(scene);
            drawMarginAltimeter(scene);
        }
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
