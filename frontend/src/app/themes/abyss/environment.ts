/**
 * 「深渊帷幕」主题 · 沉没教堂建筑层、动态悬链香炉、暗处眨眼与景深暗雾
 *
 * - 高级版（simplified = false）：离屏烘焙沉没哥特教堂肋拱、玫瑰花窗镂空、两侧飞扶壁尖拱、
 *   尖拱石门与门楣符文、沉睡巨物、蚀刻符文断柱、海床断崖与远景触手；
 *   并叠加低开销逐帧动态层：缓慢水下摆动的黄铜悬链香炉（含微光炭核与轻烟丝）、
 *   独立眨眼并微幅追随指针的暗处小眼、断柱符文呼吸微光。
 * - 精简模式（simplified = true）：保持仅绘制柔和深海景深暗雾层不变。
 */
namespace AbyssTheme {
    interface BakedEnvLayer {
        canvas: HTMLCanvasElement;
        pad: number;
        cssWidth: number;
        cssHeight: number;
    }

    interface SmallEyeNode {
        x: number;
        y: number;
        size: number;
        wide: number;
        tilt: number;
        alpha: number;
        warm: boolean;
        phase: number;
        blinkPeriod: number;
    }

    interface CenserNode {
        anchorX: number;
        length: number;
        links: number;
        phase: number;
        amp: number;
        scale: number;
    }

    interface PillarGlyphSpot {
        x: number;
        y: number;
        phase: number;
        radius: number;
    }

    const PAD = 38;
    const EYE_VOID: Rgb = { r: 3, g: 2, b: 5 };

    let envLayer: BakedEnvLayer | null = null;
    let depthFogCanvas: HTMLCanvasElement | null = null;
    let smallEyes: SmallEyeNode[] = [];
    let censers: CenserNode[] = [];
    let pillarSpots: PillarGlyphSpot[] = [];

    function dispose(): void {
        ThemeFxEngine.disposeCanvas2D(envLayer?.canvas ?? null);
        ThemeFxEngine.disposeCanvas2D(depthFogCanvas);
        envLayer = null;
        depthFogCanvas = null;
        smallEyes = [];
        censers = [];
        pillarSpots = [];
    }

    function paintDeepWater(ctx: CanvasRenderingContext2D, width: number, height: number): void {
        const glow = ctx.createLinearGradient(0, height * 0.34, 0, height * 0.94);
        glow.addColorStop(0, "rgba(72, 52, 86, 0)");
        glow.addColorStop(0.5, "rgba(62, 44, 74, 0.08)");
        glow.addColorStop(0.84, "rgba(72, 34, 38, 0.06)");
        glow.addColorStop(1, "rgba(24, 16, 28, 0.02)");
        ctx.fillStyle = glow;
        ctx.fillRect(0, height * 0.34, width, height * 0.6);
    }

    function paintFarTentacles(ctx: CanvasRenderingContext2D, width: number, height: number): void {
        const min = Math.min(width, height);
        const arms: number[][] = [
            [0.05, 0.64, 0.56, -0.58, 0.72, 0.048, 0.28],
            [0.95, 0.60, 0.58, -2.52, -0.78, 0.052, 0.3],
            [0.24, -0.08, 0.46, 1.36, 0.56, 0.036, 0.22],
            [0.78, -0.06, 0.42, 1.88, -0.52, 0.034, 0.21],
            [0.14, 1.06, 0.48, -1.28, -0.45, 0.042, 0.24],
            [0.86, 1.06, 0.50, -1.86, 0.48, 0.044, 0.24],
        ];
        ctx.save();
        ctx.filter = "blur(10px)";
        for (const arm of arms) {
            const sx = arm[0] ?? 0;
            const sy = arm[1] ?? 0;
            const len = arm[2] ?? 0;
            const angle = arm[3] ?? 0;
            const bend = arm[4] ?? 0;
            const radius = arm[5] ?? 0.04;
            const alpha = arm[6] ?? 0.25;
            const steps = 26;
            ctx.beginPath();
            for (let i = 0; i <= steps; i += 1) {
                const p = i / steps;
                const t = angle + bend * p * 1.65;
                const x = width * sx + Math.cos(t) * len * min * p * 0.92;
                const y = height * sy + Math.sin(t) * len * min * p * 0.92;
                const r = Math.max(1, min * radius * Math.pow(1 - p, 0.85));
                ctx.moveTo(x + r, y);
                ctx.arc(x, y, r, 0, TAU);
            }
            ctx.fillStyle = `rgba(38, 28, 44, ${alpha})`;
            ctx.fill();
        }
        ctx.restore();
    }

    function paintRoseWindow(ctx: CanvasRenderingContext2D, width: number, height: number): void {
        const cx = width * 0.5;
        const cy = height * 0.245;
        const r = Math.min(width * 0.16, height * 0.21);

        ctx.save();
        ctx.translate(cx, cy);

        // 背后彩绘玻璃冷紫/古铜余辉
        const glass = ctx.createRadialGradient(0, 0, r * 0.1, 0, 0, r * 1.18);
        glass.addColorStop(0, rgba(BRASS, 0.13));
        glass.addColorStop(0.5, rgba(PLUM, 0.12));
        glass.addColorStop(0.82, rgba(OXBLOOD, 0.06));
        glass.addColorStop(1, "rgba(0, 0, 0, 0)");
        ctx.fillStyle = glass;
        ctx.beginPath();
        ctx.arc(0, 0, r * 1.18, 0, TAU);
        ctx.fill();

        // 同心石雕窗框
        for (const [ratio, lw, alpha] of [
            [1.0, 2.2, 0.26],
            [0.92, 1.15, 0.18],
            [0.64, 1.25, 0.16],
            [0.32, 1.0, 0.14],
        ] as Array<[number, number, number]>) {
            ctx.beginPath();
            ctx.arc(0, 0, r * ratio, 0, TAU);
            ctx.lineWidth = lw;
            ctx.strokeStyle = rgba(BRASS, alpha);
            ctx.stroke();
        }

        // 12 道放射石棂与哥特三叶瓣花饰
        const petals = 12;
        for (let i = 0; i < petals; i += 1) {
            const a = (i / petals) * TAU;
            const nextA = ((i + 1) / petals) * TAU;
            const midA = (a + nextA) * 0.5;

            ctx.beginPath();
            ctx.moveTo(Math.cos(a) * r * 0.32, Math.sin(a) * r * 0.32);
            ctx.lineTo(Math.cos(a) * r * 0.92, Math.sin(a) * r * 0.92);
            ctx.lineWidth = 1.05;
            ctx.strokeStyle = rgba(BRASS, 0.16);
            ctx.stroke();

            // 外瓣尖拱
            const px = Math.cos(midA) * r * 0.78;
            const py = Math.sin(midA) * r * 0.78;
            ctx.beginPath();
            ctx.arc(px, py, r * 0.115, 0, TAU);
            ctx.lineWidth = 0.95;
            ctx.strokeStyle = i % 2 === 0 ? rgba(BRASS, 0.15) : rgba(PLUM, 0.15);
            ctx.stroke();

            // 内瓣四叶微环
            const ix = Math.cos(midA) * r * 0.48;
            const iy = Math.sin(midA) * r * 0.48;
            ctx.beginPath();
            ctx.arc(ix, iy, r * 0.06, 0, TAU);
            ctx.strokeStyle = rgba(BONE, 0.12);
            ctx.stroke();
        }

        ctx.restore();
    }

    function paintVault(ctx: CanvasRenderingContext2D, width: number, height: number): void {
        const vx = width * 0.5;
        const vy = -height * 0.58;
        const start = Math.PI * 0.05;
        const end = Math.PI * 0.95;
        for (let i = 0; i < 7; i += 1) {
            const radius = height * (0.68 + i * 0.1);
            const alpha = 0.15 - i * 0.014;
            ctx.beginPath();
            ctx.arc(vx, vy, radius, start, end);
            ctx.lineWidth = i === 0 || i === 3 ? 1.8 : 0.95;
            ctx.strokeStyle = i % 3 === 2 ? rgba(PLUM, Math.max(0.025, alpha * 0.65)) : rgba(BRASS, Math.max(0.025, alpha));
            ctx.stroke();
        }
        ctx.lineWidth = 1;
        for (let i = 0; i <= 10; i += 1) {
            const angle = Math.PI * (0.1 + i * 0.08);
            const isMajor = i % 2 === 0;
            ctx.strokeStyle = isMajor ? rgba(BRASS, 0.06) : rgba(BONE, 0.03);
            ctx.beginPath();
            ctx.moveTo(vx + Math.cos(angle) * height * 0.52, vy + Math.sin(angle) * height * 0.52);
            ctx.lineTo(vx + Math.cos(angle) * height * 1.56, vy + Math.sin(angle) * height * 1.56);
            ctx.stroke();
        }
    }

    function paintButtresses(ctx: CanvasRenderingContext2D, width: number, height: number): void {
        if (width < 760) {
            return;
        }
        for (const side of [-1, 1]) {
            const archCx = width * (0.5 + side * 0.36);
            const half = Math.min(width * 0.11, height * 0.16);
            const topY = height * 0.16;
            const shoulderY = height * 0.38;
            const bottomY = height * 1.04;

            // 侧廊尖拱暗影
            ctx.beginPath();
            ctx.moveTo(archCx - half, bottomY);
            ctx.lineTo(archCx - half, shoulderY);
            ctx.quadraticCurveTo(archCx - half * 0.84, topY + height * 0.05, archCx, topY);
            ctx.quadraticCurveTo(archCx + half * 0.84, topY + height * 0.05, archCx + half, shoulderY);
            ctx.lineTo(archCx + half, bottomY);
            ctx.closePath();
            ctx.fillStyle = "rgba(3, 2, 7, 0.18)";
            ctx.fill();
            ctx.lineWidth = 1.25;
            ctx.strokeStyle = rgba(BRASS, 0.16);
            ctx.stroke();

            // 内部嵌套细尖拱
            const innerHalf = half * 0.78;
            ctx.beginPath();
            ctx.moveTo(archCx - innerHalf, bottomY);
            ctx.lineTo(archCx - innerHalf, shoulderY + height * 0.03);
            ctx.quadraticCurveTo(archCx - innerHalf * 0.8, topY + height * 0.1, archCx, topY + height * 0.055);
            ctx.quadraticCurveTo(archCx + innerHalf * 0.8, topY + height * 0.1, archCx + innerHalf, shoulderY + height * 0.03);
            ctx.lineTo(archCx + innerHalf, bottomY);
            ctx.lineWidth = 0.85;
            ctx.strokeStyle = rgba(PLUM, 0.12);
            ctx.stroke();

            // 飞扶壁斜肋
            const outerX = side < 0 ? -PAD : width + PAD;
            for (const ratio of [0.24, 0.42]) {
                ctx.beginPath();
                ctx.moveTo(outerX, height * (ratio + 0.14));
                ctx.quadraticCurveTo(
                    width * (0.5 + side * 0.43),
                    height * (ratio + 0.01),
                    archCx - side * half * 0.82,
                    height * ratio,
                );
                ctx.lineWidth = 1.35;
                ctx.strokeStyle = rgba(BRASS, 0.115);
                ctx.stroke();
            }
        }
    }

    function paintColossus(ctx: CanvasRenderingContext2D, width: number, height: number): void {
        const cx = width * 0.5;
        const baseY = height * 1.02;
        const headR = Math.min(width * 0.16, height * 0.27);
        const shoulderR = Math.min(width * 0.42, height * 0.54);

        ctx.beginPath();
        ctx.ellipse(cx, baseY + height * 0.12, shoulderR, height * 0.32, 0, 0, TAU);
        const shoulder = ctx.createRadialGradient(cx, baseY, 0, cx, baseY, shoulderR);
        shoulder.addColorStop(0, "rgba(3, 2, 7, 0.5)");
        shoulder.addColorStop(0.68, "rgba(4, 3, 9, 0.28)");
        shoulder.addColorStop(1, "rgba(3, 2, 7, 0)");
        ctx.fillStyle = shoulder;
        ctx.fill();

        // 巨物头冠与沉没脊鳍剪影
        ctx.beginPath();
        ctx.ellipse(cx, baseY - height * 0.075, headR, headR * 1.24, 0, 0, TAU);
        ctx.fillStyle = "rgba(3, 2, 7, 0.42)";
        ctx.fill();
        ctx.beginPath();
        ctx.ellipse(cx, baseY - height * 0.075, headR, headR * 1.24, 0, Math.PI * 1.04, Math.PI * 1.96);
        ctx.lineWidth = 1.5;
        ctx.strokeStyle = rgba(BONE, 0.065);
        ctx.stroke();

        // 冠冕状骨脊微光
        for (let i = -3; i <= 3; i += 1) {
            const offset = i * headR * 0.27;
            ctx.beginPath();
            ctx.moveTo(cx + offset, baseY - height * 0.08 - headR * (0.8 - Math.abs(i) * 0.09));
            ctx.quadraticCurveTo(
                cx + offset * 1.28,
                baseY - height * 0.04,
                cx + offset * 1.12,
                baseY + height * 0.03,
            );
            ctx.lineWidth = i === 0 ? 1.3 : 0.95;
            ctx.strokeStyle = i % 2 === 0 ? rgba(BRASS, 0.04) : rgba(PLUM, 0.035);
            ctx.stroke();
        }
    }

    function paintGate(ctx: CanvasRenderingContext2D, width: number, height: number): void {
        const ax = width * 0.5;
        const half = Math.min(width * 0.275, height * 0.41);
        const bottom = height * 1.06;
        const shoulder = height * 0.35;

        const hollow = ctx.createLinearGradient(0, height * 0.1, 0, height);
        hollow.addColorStop(0, "rgba(2, 2, 6, 0.20)");
        hollow.addColorStop(0.6, "rgba(2, 2, 6, 0.10)");
        hollow.addColorStop(1, "rgba(2, 2, 6, 0)");
        ctx.beginPath();
        ctx.moveTo(ax - half * 0.94, bottom);
        ctx.lineTo(ax - half * 0.94, shoulder);
        ctx.quadraticCurveTo(ax - half * 0.86, height * 0.17, ax, height * 0.1);
        ctx.quadraticCurveTo(ax + half * 0.86, height * 0.17, ax + half * 0.94, shoulder);
        ctx.lineTo(ax + half * 0.94, bottom);
        ctx.closePath();
        ctx.fillStyle = hollow;
        ctx.fill();

        // 三层渐进石刻尖拱门套
        for (const [scale, drop, lw, col] of [
            [1.04, 0.085, 1.1, rgba(BONE, 0.11)],
            [1.0, 0.10, 2.0, rgba(BRASS, 0.27)],
            [0.91, 0.145, 1.2, rgba(PLUM, 0.16)],
            [0.85, 0.175, 0.9, rgba(BRASS, 0.13)],
        ] as Array<[number, number, number, string]>) {
            ctx.beginPath();
            ctx.moveTo(ax - half * scale, bottom);
            ctx.lineTo(ax - half * scale, shoulder + (drop - 0.1) * height * 0.5);
            ctx.quadraticCurveTo(ax - half * scale * 0.9, height * (drop + 0.065), ax, height * drop);
            ctx.quadraticCurveTo(ax + half * scale * 0.9, height * (drop + 0.065), ax + half * scale, shoulder + (drop - 0.1) * height * 0.5);
            ctx.lineTo(ax + half * scale, bottom);
            ctx.lineWidth = lw;
            ctx.strokeStyle = col;
            ctx.stroke();
        }

        // 拱顶菱形拱心石（Keystone）
        const ksY = height * 0.1;
        const ks = Math.max(8, height * 0.015);
        ctx.save();
        ctx.translate(ax, ksY);
        ctx.beginPath();
        ctx.moveTo(0, -ks * 1.4);
        ctx.lineTo(ks * 0.72, 0);
        ctx.lineTo(0, ks * 1.4);
        ctx.lineTo(-ks * 0.72, 0);
        ctx.closePath();
        ctx.fillStyle = "rgba(12, 9, 18, 0.75)";
        ctx.fill();
        ctx.lineWidth = 1.2;
        ctx.strokeStyle = rgba(BRASS, 0.28);
        ctx.stroke();
        ctx.restore();

        const runes = "ᚠᚢᚦᚨᚱᚲᚷᚹᚺᚾ";
        ctx.font = `600 ${Math.max(10, Math.round(height * 0.016))}px "Cinzel", "Noto Serif SC", serif`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillStyle = rgba(BRASS, 0.11);
        for (let i = 0; i < runes.length; i += 1) {
            const p = i / (runes.length - 1);
            const spanAngle = Math.PI * (1.06 + p * 0.88);
            const x = ax + Math.cos(spanAngle) * half * 0.955;
            const y = height * 0.225 + Math.sin(spanAngle) * height * 0.095;
            ctx.fillText(runes.charAt(i), x, y);
        }
    }

    function paintPillars(ctx: CanvasRenderingContext2D, width: number, height: number): void {
        pillarSpots = [];
        const runes = "ᛟᚦᚱᛇᛉᛝ";
        const drawColumn = (cx: number, top: number, w: number, h: number, tilt: number, seed: number): void => {
            ctx.save();
            ctx.translate(cx, top);
            ctx.rotate(tilt);

            // 断柱顶部不规则风化裂面
            ctx.beginPath();
            ctx.moveTo(-w * 0.52, h * 0.04);
            ctx.lineTo(-w * 0.18, -h * 0.02);
            ctx.lineTo(w * 0.16, h * 0.025);
            ctx.lineTo(w * 0.52, -h * 0.01);
            ctx.lineTo(w * 0.44, h);
            ctx.lineTo(-w * 0.44, h);
            ctx.closePath();
            const body = ctx.createLinearGradient(-w * 0.52, 0, w * 0.52, 0);
            body.addColorStop(0, "rgba(24, 18, 30, 0.84)");
            body.addColorStop(0.32, "rgba(14, 11, 20, 0.92)");
            body.addColorStop(0.75, "rgba(7, 6, 12, 0.96)");
            body.addColorStop(1, "rgba(3, 2, 6, 0.98)");
            ctx.fillStyle = body;
            ctx.fill();

            // 迎光断面细骨白边
            ctx.beginPath();
            ctx.moveTo(-w * 0.52, h * 0.04);
            ctx.lineTo(-w * 0.18, -h * 0.02);
            ctx.lineTo(w * 0.16, h * 0.025);
            ctx.lineTo(w * 0.52, -h * 0.01);
            ctx.lineWidth = 1.2;
            ctx.strokeStyle = rgba(BONE, 0.11);
            ctx.stroke();

            // 左侧黄铜受光棱线
            ctx.beginPath();
            ctx.moveTo(-w * 0.52, h * 0.04);
            ctx.lineTo(-w * 0.44, h);
            ctx.lineWidth = 0.9;
            ctx.strokeStyle = rgba(BRASS, 0.12);
            ctx.stroke();

            // 纵向凹槽与横向石块接缝
            for (let i = -1; i <= 1; i += 1) {
                ctx.beginPath();
                ctx.moveTo(i * w * 0.28, h * 0.1);
                ctx.lineTo(i * w * 0.24, h * 0.94);
                ctx.lineWidth = 1;
                ctx.strokeStyle = "rgba(0, 0, 0, 0.42)";
                ctx.stroke();
            }
            for (const row of [0.32, 0.62]) {
                ctx.beginPath();
                ctx.moveTo(-w * 0.47, h * row);
                ctx.lineTo(w * 0.47, h * row);
                ctx.lineWidth = 0.8;
                ctx.strokeStyle = rgba(BRASS, 0.075);
                ctx.stroke();
            }

            // 柱身蚀刻古老符文
            const fSize = clamp(Math.round(w * 0.36), 8, 15);
            ctx.font = `600 ${fSize}px "Cinzel", "Noto Serif SC", serif`;
            ctx.textAlign = "center";
            ctx.textBaseline = "middle";
            ctx.fillStyle = rgba(BRASS, 0.42);
            for (let k = 0; k < 3; k += 1) {
                const ry = h * (0.2 + k * 0.25);
                ctx.fillText(runes.charAt((seed + k) % runes.length), 0, ry);
                pillarSpots.push({
                    x: cx - Math.sin(tilt) * ry,
                    y: top + Math.cos(tilt) * ry,
                    phase: seed * 1.7 + k * 1.4,
                    radius: Math.max(12, w * 0.55),
                });
            }
            ctx.restore();
        };

        drawColumn(width * 0.145, height * 0.64, Math.max(22, width * 0.028), height * 0.31, -0.055, 0);
        drawColumn(width * 0.855, height * 0.67, Math.max(20, width * 0.026), height * 0.28, 0.05, 3);
        if (width >= 1100) {
            drawColumn(width * 0.235, height * 0.77, Math.max(15, width * 0.017), height * 0.18, 0.03, 1);
            drawColumn(width * 0.765, height * 0.79, Math.max(14, width * 0.016), height * 0.16, -0.04, 4);
        }
    }

    function paintBoulder(ctx: CanvasRenderingContext2D, cx: number, cy: number, rx: number, ry: number): void {
        ctx.beginPath();
        ctx.ellipse(cx, cy, rx, ry, 0.1, 0, TAU);
        ctx.fillStyle = "rgba(2, 2, 5, 0.94)";
        ctx.fill();
        ctx.beginPath();
        ctx.ellipse(cx - rx * 0.12, cy - ry * 0.4, rx * 0.72, ry * 0.22, -0.16, Math.PI * 0.92, Math.PI * 1.95);
        ctx.lineWidth = 1;
        ctx.strokeStyle = rgba(BRASS, 0.07);
        ctx.stroke();
    }

    function paintLedge(ctx: CanvasRenderingContext2D, width: number, height: number): void {
        const top = height * 0.875;
        ctx.beginPath();
        ctx.moveTo(-PAD, height + PAD);
        ctx.lineTo(-PAD, top + height * 0.02);
        const steps = 11;
        for (let i = 0; i <= steps; i += 1) {
            const x = (width * i) / steps;
            const y = top + Math.sin(i * 1.65 + 0.6) * height * 0.017 + Math.sin(i * 3.1) * height * 0.007;
            ctx.lineTo(x, y);
        }
        ctx.lineTo(width + PAD, height + PAD);
        ctx.closePath();
        const fill = ctx.createLinearGradient(0, top - height * 0.04, 0, height + PAD);
        fill.addColorStop(0, "rgba(6, 5, 11, 0)");
        fill.addColorStop(0.4, "rgba(4, 3, 8, 0.58)");
        fill.addColorStop(1, "rgba(2, 1, 4, 0.92)");
        ctx.fillStyle = fill;
        ctx.fill();

        ctx.beginPath();
        ctx.moveTo(-PAD, top + height * 0.02);
        for (let i = 0; i <= steps; i += 1) {
            const x = (width * i) / steps;
            const y = top + Math.sin(i * 1.65 + 0.6) * height * 0.017 + Math.sin(i * 3.1) * height * 0.007;
            ctx.lineTo(x, y);
        }
        ctx.lineWidth = 1;
        ctx.strokeStyle = rgba(BONE, 0.05);
        ctx.stroke();

        paintBoulder(ctx, width * 0.035, height * 0.965, width * 0.11, height * 0.08);
        paintBoulder(ctx, width * 0.955, height * 0.975, width * 0.095, height * 0.07);
    }

    function initDynamicNodes(width: number, height: number): void {
        const min = Math.min(width, height);
        const rand = createSessionRandom(0xe11e);
        const rBetween = (a: number, b: number) => a + rand() * (b - a);

        smallEyes = [];
        const count = width < 820 ? 8 : 14;
        for (let i = 0; i < count; i += 1) {
            const sideBias = i % 2 === 0 ? 1 : -1;
            const x = width * clamp(0.5 + sideBias * rBetween(0.18, 0.45), 0.04, 0.96);
            const y = height * rBetween(0.56, 0.92);
            smallEyes.push({
                x,
                y,
                size: min * rBetween(0.0085, 0.023),
                wide: rBetween(0.95, 1.3),
                tilt: rBetween(-0.48, 0.48),
                alpha: rBetween(0.06, 0.145),
                warm: i % 3 === 0,
                phase: rBetween(0, 40),
                blinkPeriod: rBetween(9, 26),
            });
        }

        censers = width < 760
            ? [
                { anchorX: width * 0.22, length: height * 0.19, links: 13, phase: 0.4, amp: 0.055, scale: 0.85 },
                { anchorX: width * 0.78, length: height * 0.16, links: 11, phase: 2.3, amp: 0.05, scale: 0.8 },
            ]
            : [
                { anchorX: width * 0.285, length: height * 0.23, links: 16, phase: 0.4, amp: 0.048, scale: 1.0 },
                { anchorX: width * 0.715, length: height * 0.20, links: 14, phase: 2.5, amp: 0.044, scale: 0.94 },
            ];
    }

    function drawCensers(scene: Scene, offsetX: number, offsetY: number): void {
        if (censers.length === 0) return;
        const ctx = scene.ctx;
        const t = scene.time;
        ctx.save();
        for (const c of censers) {
            const swing = Math.sin(t * 0.44 + c.phase) * c.amp + scene.pointer.x * 0.022;
            const ax = c.anchorX + offsetX * 1.15;
            const ay = -8 + offsetY * 0.5;
            const endX = ax + Math.sin(swing) * c.length;
            const endY = ay + Math.cos(swing) * c.length;

            // 柔和曲线铁链
            for (let i = 0; i < c.links; i += 1) {
                const p = (i + 0.5) / c.links;
                const lag = Math.sin(t * 0.44 + c.phase - p * 0.8) * 3.2 * p;
                const lx = lerp(ax, endX, p) + lag;
                const ly = lerp(ay, endY, p);
                ctx.save();
                ctx.translate(lx, ly);
                ctx.rotate(-swing * 0.8 + (i % 2 === 0 ? 0 : Math.PI * 0.5));
                ctx.beginPath();
                ctx.ellipse(0, 0, 2.5 * c.scale, 4.4 * c.scale, 0, 0, TAU);
                ctx.lineWidth = 1;
                ctx.strokeStyle = rgba(BRASS, 0.18 * scene.intensity);
                ctx.stroke();
                ctx.restore();
            }

            // 镂空仪式黄铜香炉
            const r = 8.5 * c.scale;
            const ember = 0.65 + 0.35 * Math.sin(t * 1.9 + c.phase * 2.1);
            ctx.save();
            ctx.translate(endX + Math.sin(t * 0.44 + c.phase - 0.8) * 3.2, endY);
            ctx.rotate(-swing * 1.15);

            // 炉顶尖盖与底垂
            ctx.beginPath();
            ctx.moveTo(0, -r * 1.35);
            ctx.lineTo(r * 0.72, -r * 0.2);
            ctx.lineTo(r * 0.56, r * 0.58);
            ctx.lineTo(0, r * 1.32);
            ctx.lineTo(-r * 0.56, r * 0.58);
            ctx.lineTo(-r * 0.72, -r * 0.2);
            ctx.closePath();
            ctx.fillStyle = `rgba(10, 8, 16, ${(0.82 * scene.intensity).toFixed(3)})`;
            ctx.fill();
            ctx.lineWidth = 1.25;
            ctx.strokeStyle = rgba(BRASS, 0.56 * scene.intensity);
            ctx.stroke();

            // 炉腹腰带
            ctx.beginPath();
            ctx.moveTo(-r * 0.78, -r * 0.18);
            ctx.lineTo(r * 0.78, -r * 0.18);
            ctx.lineWidth = 1.3;
            ctx.strokeStyle = rgba(BONE, 0.38 * scene.intensity);
            ctx.stroke();

            // 炉芯炭火微孔
            ctx.fillStyle = rgba(OXBLOOD, 0.82 * ember * scene.intensity);
            ctx.beginPath();
            ctx.arc(0, r * 0.16, r * 0.25, 0, TAU);
            ctx.fill();
            ctx.restore();

            // 香炉暖光晕 + 向上袅袅水烟微丝
            const bx = endX + Math.sin(t * 0.44 + c.phase - 0.8) * 3.2;
            drawGlow(ctx, BRASS, bx, endY + 2, 34 * c.scale, 0.19 * ember * scene.intensity);
            drawGlow(ctx, OXBLOOD, bx, endY + 2, 20 * c.scale, 0.14 * ember * scene.intensity);

            ctx.beginPath();
            for (let s = 0; s <= 12; s += 1) {
                const k = s / 12;
                const sx = bx + Math.sin(t * 0.75 - k * 3.6 + c.phase) * (5 + k * 14);
                const sy = endY - r * 0.6 - k * 66 * c.scale;
                if (s === 0) ctx.moveTo(sx, sy);
                else ctx.lineTo(sx, sy);
            }
            ctx.strokeStyle = rgba(BONE, 0.105 * ember * scene.intensity);
            ctx.lineWidth = 2.6 * c.scale;
            ctx.lineCap = "round";
            ctx.stroke();
        }
        ctx.restore();
    }

    function drawSmallEyes(scene: Scene, offsetX: number, offsetY: number): void {
        if (smallEyes.length === 0) return;
        const ctx = scene.ctx;
        const t = scene.time;
        for (const e of smallEyes) {
            const cycle = (t + e.phase) % e.blinkPeriod;
            let open = 1;
            if (cycle < 0.46) {
                const p = cycle / 0.46;
                open = clamp(1 - Math.sin(p * Math.PI) * 0.96, 0.04, 1);
            }
            const alpha = e.alpha * (0.72 + 0.28 * Math.sin(t * 0.55 + e.phase)) * scene.intensity;
            if (alpha <= 0.005) continue;

            const rx = e.size * e.wide;
            const ry = e.size * 0.56 * open;
            ctx.save();
            ctx.translate(e.x + offsetX * 0.9, e.y + offsetY * 0.9);
            ctx.rotate(e.tilt);

            // 杏仁眼睑裁切
            ctx.beginPath();
            ctx.moveTo(-rx, 0);
            ctx.quadraticCurveTo(0, -ry * 1.45, rx, 0);
            ctx.quadraticCurveTo(0, ry * 1.45, -rx, 0);
            ctx.closePath();
            ctx.fillStyle = rgba(BONE, alpha * 0.78);
            ctx.fill();

            if (open > 0.22) {
                ctx.save();
                ctx.clip();
                const irisR = e.size * 0.42;
                const px = scene.pointer.x * irisR * 0.32;
                const py = scene.pointer.y * irisR * 0.24;
                ctx.beginPath();
                ctx.arc(px, py, irisR, 0, TAU);
                ctx.fillStyle = rgba(e.warm ? OXBLOOD : BRASS, alpha * 4.4);
                ctx.fill();

                ctx.beginPath();
                ctx.ellipse(px, py, irisR * 0.2, irisR * 0.86, 0, 0, TAU);
                ctx.fillStyle = rgba(EYE_VOID, alpha * 8.5);
                ctx.fill();

                ctx.beginPath();
                ctx.arc(px - irisR * 0.28, py - irisR * 0.28, Math.max(0.7, irisR * 0.16), 0, TAU);
                ctx.fillStyle = rgba(BONE, alpha * 4.5);
                ctx.fill();
                ctx.restore();
            }

            ctx.lineWidth = Math.max(0.8, e.size * 0.09);
            ctx.strokeStyle = rgba(e.warm ? OXBLOOD : BRASS, alpha * 1.1);
            ctx.stroke();
            ctx.restore();
        }
    }

    function drawPillarPulse(scene: Scene, offsetX: number, offsetY: number): void {
        if (pillarSpots.length === 0) return;
        const base = (0.048 + tideLight(scene.time) * 0.045) * scene.intensity;
        for (const spot of pillarSpots) {
            const flicker = 0.55 + 0.45 * Math.sin(scene.time * 0.95 + spot.phase);
            drawGlow(scene.ctx, BRASS, spot.x + offsetX, spot.y + offsetY, spot.radius, base * flicker);
        }
    }

    function bakeDepthFog(viewport: Viewport, simplified: boolean): void {
        const canvas = document.createElement("canvas");
        canvas.width = Math.max(1, Math.round(viewport.width * viewport.dpr));
        canvas.height = Math.max(1, Math.round(viewport.height * viewport.dpr));
        const ctx = canvas.getContext("2d");
        if (ctx === null) {
            return;
        }
        ctx.setTransform(viewport.dpr, 0, 0, viewport.dpr, 0, 0);
        const w = viewport.width;
        const h = viewport.height;

        const bottom = ctx.createLinearGradient(0, h * (simplified ? 0.64 : 0.65), 0, h);
        bottom.addColorStop(0, "rgba(3, 3, 7, 0)");
        bottom.addColorStop(0.55, simplified ? "rgba(4, 5, 10, 0.24)" : "rgba(4, 3, 8, 0.22)");
        bottom.addColorStop(1, simplified ? "rgba(3, 4, 8, 0.62)" : "rgba(2, 1, 5, 0.52)");
        ctx.fillStyle = bottom;
        ctx.fillRect(0, h * 0.64, w, h * 0.36);

        const top = ctx.createLinearGradient(0, 0, 0, h * 0.24);
        top.addColorStop(0, simplified ? "rgba(4, 5, 10, 0.32)" : "rgba(3, 2, 7, 0.30)");
        top.addColorStop(1, "rgba(3, 2, 7, 0)");
        ctx.fillStyle = top;
        ctx.fillRect(0, 0, w, h * 0.24);

        const vig = ctx.createRadialGradient(
            w * 0.5,
            h * 0.45,
            Math.min(w, h) * 0.28,
            w * 0.5,
            h * 0.45,
            Math.max(w, h) * 0.78,
        );
        vig.addColorStop(0, "rgba(2, 2, 5, 0)");
        vig.addColorStop(0.6, "rgba(2, 2, 6, 0.15)");
        vig.addColorStop(1, simplified ? "rgba(2, 3, 7, 0.68)" : "rgba(1, 1, 4, 0.68)");
        ctx.fillStyle = vig;
        ctx.fillRect(0, 0, w, h);

        depthFogCanvas = canvas;
    }

    function rebuild(viewport: Viewport, _mode: ThemeFxEngine.PerformanceMode, simplified: boolean): void {
        dispose();
        if (viewport.width <= 0 || viewport.height <= 0) {
            return;
        }
        bakeDepthFog(viewport, simplified);
        if (simplified) {
            return;
        }
        const cssWidth = viewport.width + PAD * 2;
        const cssHeight = viewport.height + PAD * 2;
        const dpr = Math.min(viewport.dpr, 2);
        const canvas = document.createElement("canvas");
        canvas.width = Math.max(1, Math.round(cssWidth * dpr));
        canvas.height = Math.max(1, Math.round(cssHeight * dpr));
        const ctx = canvas.getContext("2d");
        if (ctx === null) {
            return;
        }
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.translate(PAD, PAD);
        paintDeepWater(ctx, viewport.width, viewport.height);
        paintFarTentacles(ctx, viewport.width, viewport.height);
        paintVault(ctx, viewport.width, viewport.height);
        paintRoseWindow(ctx, viewport.width, viewport.height);
        paintButtresses(ctx, viewport.width, viewport.height);
        paintColossus(ctx, viewport.width, viewport.height);
        paintGate(ctx, viewport.width, viewport.height);
        paintPillars(ctx, viewport.width, viewport.height);
        paintLedge(ctx, viewport.width, viewport.height);
        envLayer = { canvas, pad: PAD, cssWidth, cssHeight };
        initDynamicNodes(viewport.width, viewport.height);
    }

    function draw(scene: Scene): void {
        if (envLayer === null || scene.intensity <= 0.004) {
            return;
        }
        const ctx = scene.ctx;
        const offsetX = -scene.pointer.x * 8;
        const offsetY = -scene.pointer.y * 5;
        ctx.save();
        ctx.globalAlpha = clamp(scene.intensity * 0.96, 0, 1);
        ctx.drawImage(
            envLayer.canvas,
            -envLayer.pad + offsetX,
            -envLayer.pad + offsetY,
            envLayer.cssWidth,
            envLayer.cssHeight,
        );
        ctx.restore();

        drawPillarPulse(scene, offsetX, offsetY);
        drawSmallEyes(scene, offsetX, offsetY);
        drawCensers(scene, offsetX, offsetY);
    }

    function drawDepthFog(scene: Scene): void {
        if (depthFogCanvas === null || scene.intensity <= 0.004) {
            return;
        }
        scene.ctx.save();
        scene.ctx.globalAlpha = clamp(scene.intensity, 0, 1);
        scene.ctx.drawImage(depthFogCanvas, 0, 0, scene.viewport.width, scene.viewport.height);
        scene.ctx.restore();
    }

    export const Environment: CanvasLayerApi & {
        drawDepthFog(scene: Scene): void;
    } = {
        rebuild,
        draw,
        drawDepthFog,
        dispose,
    };
}
