/**
 * 合成声部库：每个函数对应一种「电影配乐声部」，而不是通用的和弦垫。
 *
 * 声部写作上的硬规则：
 * - 弦乐用微失谐双振荡器 + 低通渐开 + 缓慢起音 + 延迟进入的轻颤音，长音之间允许重叠；
 * - 铜管用温暖低通绽放 + 中频共鸣峰，只在高潮段落进入；
 * - 管风琴/持续音用整数谐波叠加 + 柔和低通，稳定无颤音，负责 pedal point；
 * - 合唱用双元音共振峰并行塑形，呈现空气感与和声厚度；
 * - 定音鼓 = 低频正弦的下滑音高 + 低通噪声，承担「心跳」节奏；
 * - 钟声用柔和泛音比例 + 轻高切，衰减长，用于 cue 的钩子与留白后的第一声；
 * - 所有声部都严格经由自身包络与滤波器输出到总线，混响与延迟由总线统一发送。
 *
 * 低性能设备（quality=2）只保留最必要的正弦/三角波骨架，不创建颤音 LFO、钟声与噪声。
 */
namespace TrpgImmersiveMusicVoices {
    export interface VoiceHost {
        ctx: AudioContext;
        noise: AudioBuffer;
        out: AudioNode;
        /** 0 = 完整，1 = 精简，2 = 最小。 */
        quality: number;
        random: () => number;
    }

    const NOTE_A4 = 69;
    const FREQ_A4 = 440;

    export function midiToFreq(note: number): number {
        const safe = Number.isFinite(note) ? note : 60;
        return FREQ_A4 * Math.pow(2, (safe - NOTE_A4) / 12);
    }

    /** 互补的等功率淡入/淡出曲线：rising 用 sin 从 from 升到 to，falling 用 cos 从 from 降到 to。 */
    export function equalPowerCurve(from: number, to: number, rising: boolean, samples = 32): Float32Array<ArrayBuffer> {
        const curve = new Float32Array(new ArrayBuffer(samples * 4));
        for (let index = 0; index < samples; index += 1) {
            const progress = samples <= 1 ? 1 : index / (samples - 1);
            const value = rising
                ? from + (to - from) * Math.sin((progress * Math.PI) / 2)
                : to + (from - to) * Math.cos((progress * Math.PI) / 2);
            curve[index] = Math.max(0.0001, value);
        }
        return curve;
    }

    function clampValue(value: number, min: number, max: number): number {
        if (!Number.isFinite(value)) return min;
        return Math.max(min, Math.min(max, value));
    }

    /**
     * 预渲染纹理：impact / riser / 颗粒层只需要在初始化时算一次，
     * 之后按需播放。比每次实时叠十几个节点便宜，也比把它们塞进主循环更可控。
     * 用 WeakMap 挂在 AudioContext 上，shutdown 后随上下文一起释放。
     */
    interface TextureBuffers {
        impact: AudioBuffer;
        riser: AudioBuffer;
        grains: AudioBuffer;
    }

    const textureCache = new WeakMap<AudioContext, TextureBuffers>();

    function buildImpact(ctx: AudioContext): AudioBuffer {
        const length = Math.floor(ctx.sampleRate * 1.6);
        const buffer = ctx.createBuffer(1, length, ctx.sampleRate);
        const data = buffer.getChannelData(0);
        let noise = 0;
        for (let index = 0; index < length; index += 1) {
            const t = index / ctx.sampleRate;
            const decay = Math.exp(-t * 4.2);
            const freq = 38 + 62 * Math.exp(-t * 9);
            const body = Math.sin(2 * Math.PI * freq * t) * decay;
            noise = noise * 0.78 + (Math.random() * 2 - 1) * 0.22;
            const crack = noise * Math.exp(-t * 14) * 0.42;
            const tail = noise * Math.exp(-t * 2.4) * 0.1;
            data[index] = Math.tanh((body * 0.85 + crack + tail) * 1.3) * 0.88;
        }
        return buffer;
    }

    function buildRiser(ctx: AudioContext): AudioBuffer {
        const seconds = 4;
        const length = Math.floor(ctx.sampleRate * seconds);
        const buffer = ctx.createBuffer(1, length, ctx.sampleRate);
        const data = buffer.getChannelData(0);
        // 一阶状态变量滤波：中心频率从 180Hz 指数升到 3.6kHz，幅度同步抬升，避免高频刺耳。
        let low = 0;
        let band = 0;
        for (let index = 0; index < length; index += 1) {
            const t = index / length;
            const center = 180 * Math.pow(3600 / 180, Math.pow(t, 0.85));
            const f = 2 * Math.sin(Math.PI * Math.min(0.22, center / ctx.sampleRate));
            const q = 0.95;
            const input = Math.random() * 2 - 1;
            low += f * band;
            const high = input - low - q * band;
            band += f * high;
            const swell = Math.pow(t, 1.8);
            const noise = band * swell;
            const gliss = Math.sin(2 * Math.PI * (120 + 620 * t * t) * t) * 0.04 * swell;
            data[index] = Math.tanh((noise * 0.75 + gliss) * 1.1);
        }
        // 末尾 30ms 淡出，避免一次性播放结束时出现爆音。
        const fade = Math.floor(ctx.sampleRate * 0.03);
        for (let index = 0; index < fade; index += 1) {
            const at = length - 1 - index;
            data[at] = (data[at] ?? 0) * (index / fade);
        }
        return buffer;
    }

    function buildGrains(ctx: AudioContext): AudioBuffer {
        const seconds = 3;
        const length = Math.floor(ctx.sampleRate * seconds);
        const buffer = ctx.createBuffer(1, length, ctx.sampleRate);
        const data = buffer.getChannelData(0);
        const pitches = [0, 7, 12, 19, 24];
        const grainCount = 110;
        for (let grain = 0; grain < grainCount; grain += 1) {
            const duration = 0.08 + Math.random() * 0.18;
            const size = Math.max(8, Math.floor(duration * ctx.sampleRate));
            const start = Math.floor(Math.random() * length);
            const freq = 110 * Math.pow(2, (pitches[Math.floor(Math.random() * pitches.length)] ?? 0) / 12);
            for (let index = 0; index < size; index += 1) {
                const t = index / size;
                const window = Math.sin(Math.PI * t);
                // 环绕写入，保证 3 秒 buffer 首尾相接时没有空洞。
                const at = (start + index) % length;
                data[at] = (data[at] ?? 0)
                    + Math.sin(2 * Math.PI * freq * (index / ctx.sampleRate)) * window * 0.012;
            }
        }
        return buffer;
    }

    function ensureTextures(ctx: AudioContext): TextureBuffers {
        const cached = textureCache.get(ctx);
        if (cached) return cached;
        const textures: TextureBuffers = {
            impact: buildImpact(ctx),
            riser: buildRiser(ctx),
            grains: buildGrains(ctx),
        };
        textureCache.set(ctx, textures);
        return textures;
    }

    export class Rack {
        private readonly host: VoiceHost;

        constructor(host: VoiceHost) {
            this.host = host;
        }

        private get ctx(): AudioContext {
            return this.host.ctx;
        }

        private get quality(): number {
            return this.host.quality;
        }

        /**
         * 增益包络：只连接到指定的下游节点（默认为 host.out），杜绝任何声部绕过包络或重复直连。
         *
         * 持续声部（pad/strings/organ/choir/bass）在段落交接处使用等功率曲线：
         * 旧声部按 cos 收尾、新声部按 sin 起音，两条曲线在同一段时间内互补，
         * 叠加后的功率保持恒定；普通瞬态声部仍沿用线性起音 + 指数收尾。
         */
        private envelope(
            start: number,
            duration: number,
            gain: number,
            attack: number,
            release: number,
            shapes: { attack?: "natural" | "equalPower"; release?: "exponential" | "equalPower" } = {},
            target: AudioNode = this.host.out,
        ): GainNode {
            const node = this.ctx.createGain();
            const safeDuration = Math.max(0.08, duration);
            const safeAttack = Math.min(Math.max(0.02, attack), safeDuration * 0.5);
            const safeRelease = Math.min(
                Math.max(0.05, release),
                safeDuration * 0.55,
                Math.max(0.05, safeDuration - safeAttack),
            );
            const peakTime = start + safeAttack;
            const releaseTime = Math.max(peakTime, start + safeDuration - safeRelease);
            const peak = Math.max(0.0002, gain);
            node.gain.setValueAtTime(0.0001, start);
            if (shapes.attack === "equalPower") {
                node.gain.setValueCurveAtTime(equalPowerCurve(0.0001, peak, true), start, safeAttack);
            } else {
                node.gain.linearRampToValueAtTime(peak, peakTime);
            }
            node.gain.setValueAtTime(peak, releaseTime);
            if (shapes.release === "equalPower") {
                node.gain.setValueCurveAtTime(equalPowerCurve(peak, 0.0001, false), releaseTime, safeRelease);
            } else {
                node.gain.exponentialRampToValueAtTime(0.0001, start + safeDuration);
            }
            node.connect(target);
            return node;
        }

        private osc(type: OscillatorType, note: number, start: number, duration: number, detune = 0): OscillatorNode {
            const node = this.ctx.createOscillator();
            node.type = type;
            node.frequency.setValueAtTime(midiToFreq(note), start);
            node.detune.setValueAtTime(detune, start);
            node.start(start);
            node.stop(start + Math.max(0.08, duration));
            return node;
        }

        /** 人化：起音与音分微差，避免所有声部相位锁死成「合成器味」。 */
        private jitter(amount: number): number {
            return (this.host.random() - 0.5) * amount * 2;
        }

        private detune(base: number, spread = 6): number {
            return base + this.jitter(spread);
        }

        private startAt(start: number, amount = 0.01): number {
            return Math.max(0, start + this.jitter(amount));
        }

        /**
         * 瞬态/气息层：用滤波噪声给合成音色加克制的起音与空气感。
         * 只用于完整/精简档；最小档（quality=2）不创建，保持移动端开销可控。
         */
        private air(
            target: AudioNode,
            start: number,
            duration: number,
            gain: number,
            type: BiquadFilterType,
            frequency: number,
            q = 0.9,
        ): void {
            if (this.quality >= 2 || !this.host.noise) return;
            const source = this.ctx.createBufferSource();
            source.buffer = this.host.noise;
            source.loop = true;
            const offset = this.host.random() * Math.max(0.01, this.host.noise.duration - 1);
            const filter = this.ctx.createBiquadFilter();
            filter.type = type;
            filter.frequency.setValueAtTime(clampValue(frequency, 80, 9000), start);
            filter.Q.setValueAtTime(q, start);
            const level = this.ctx.createGain();
            const safe = Math.max(0.03, duration);
            level.gain.setValueAtTime(0.0001, start);
            level.gain.linearRampToValueAtTime(Math.max(0.0003, gain), start + Math.min(0.08, safe * 0.4));
            level.gain.exponentialRampToValueAtTime(0.0001, start + safe);
            source.connect(filter);
            filter.connect(level);
            level.connect(target);
            source.start(start, offset);
            source.stop(start + safe + 0.05);
        }

        /** 长音和声垫：每个音 1~2 个微失谐振荡器汇入统一包络，再经慢呼吸低通与立体声声像输出。 */
        pad(
            notes: number[],
            start: number,
            duration: number,
            gain: number,
            cutoff: number,
            pan = 0,
            release = 0.55,
            shape: { legato?: boolean; continuous?: boolean } = {},
        ): void {
            const list = notes.filter((note) => Number.isFinite(note));
            if (!list.length) return;
            const at = this.startAt(start, 0.008);
            const safeCutoff = clampValue(cutoff * 1.15, 180, 4800);
            const filter = this.ctx.createBiquadFilter();
            filter.type = "lowpass";
            filter.frequency.setValueAtTime(safeCutoff, at);
            filter.Q.setValueAtTime(0.55, at);
            // 缓慢的滤波呼吸：让 pad 不是一块死掉的和弦，而是持续在变形的织体。
            if (this.quality <= 1) {
                const lfo = this.ctx.createOscillator();
                lfo.type = "sine";
                lfo.frequency.value = 0.045 + this.host.random() * 0.06;
                const depth = this.ctx.createGain();
                depth.gain.value = safeCutoff * 0.18;
                lfo.connect(depth);
                depth.connect(filter.frequency);
                lfo.start(at);
                lfo.stop(at + Math.max(0.2, duration + release));
            }

            const panner = this.ctx.createStereoPanner();
            panner.pan.setValueAtTime(clampValue(pan, -0.8, 0.8), at);
            filter.connect(panner);
            panner.connect(this.host.out);

            const envelope = this.envelope(
                at,
                duration,
                gain,
                shape.legato ? release : 0.55,
                release,
                { attack: shape.legato ? "equalPower" : "natural", release: shape.continuous ? "equalPower" : "exponential" },
                filter,
            );

            // 归一化单音权重（总增益由 envelope 控制），避免二次相乘或绕过包络。
            const perNote = 1 / Math.max(1, Math.sqrt(list.length) * 1.15);
            const oscCount = this.quality >= 2 ? 1 : 2;
            list.forEach((note) => {
                for (let index = 0; index < oscCount; index += 1) {
                    const osc = this.osc(
                        index === 0 ? "triangle" : "sawtooth",
                        note,
                        at,
                        duration + 0.04,
                        this.detune((index === 0 ? -1 : 1) * (this.quality >= 2 ? 2 : 6), 3),
                    );
                    const mix = this.ctx.createGain();
                    mix.gain.value = perNote * (oscCount === 1 ? 0.85 : index === 0 ? 0.65 : 0.35);
                    osc.connect(mix);
                    mix.connect(envelope);
                }
            });
        }

        /** 弦乐：双微失谐锯齿/三角融合 + 缓慢弓起滤波展开 + 延迟进入的轻颤音。 */
        strings(
            notes: number[],
            start: number,
            duration: number,
            gain: number,
            cutoff: number,
            pan = 0,
            release = 0.5,
            shape: { legato?: boolean; continuous?: boolean } = {},
        ): void {
            const list = notes.filter((note) => Number.isFinite(note));
            if (!list.length) return;
            const at = this.startAt(start, 0.012);
            const baseCut = clampValue(cutoff * 1.45, 240, 4200);
            const filter = this.ctx.createBiquadFilter();
            filter.type = "lowpass";
            // 弓弦自然展开：起音略暖，随后打开共鸣。
            filter.frequency.setValueAtTime(Math.max(180, baseCut * 0.62), at);
            filter.frequency.linearRampToValueAtTime(baseCut, at + Math.min(0.65, Math.max(0.12, duration * 0.35)));
            filter.Q.setValueAtTime(0.65, at);
            const panner = this.ctx.createStereoPanner();
            panner.pan.setValueAtTime(clampValue(pan, -0.85, 0.85), at);
            filter.connect(panner);
            panner.connect(this.host.out);
            // 极轻的弓弦空气感，不喧宾夺主。
            this.air(panner, at, Math.min(0.55, duration * 0.45), gain * 0.055, "bandpass", 2400, 1.4);

            const envelope = this.envelope(
                at,
                duration,
                gain,
                shape.legato ? release : 0.62,
                release,
                { attack: shape.legato ? "equalPower" : "natural", release: shape.continuous ? "equalPower" : "exponential" },
                filter,
            );

            const perNote = 1 / Math.max(1, Math.sqrt(list.length) * 1.2);
            const pairCount = this.quality >= 1 ? 1 : 2;
            list.forEach((note, noteIndex) => {
                for (let layer = 0; layer < pairCount; layer += 1) {
                    const osc = this.osc(
                        layer === 0 ? "sawtooth" : "triangle",
                        note,
                        at,
                        duration + 0.04,
                        this.detune((layer === 0 ? -5.5 : 5.5) + (noteIndex % 2 === 0 ? -2 : 2), 3.5),
                    );
                    const tone = this.ctx.createGain();
                    tone.gain.value = perNote * (pairCount === 1 ? 0.82 : layer === 0 ? 0.46 : 0.42);
                    osc.connect(tone);
                    tone.connect(envelope);
                    if (this.quality <= 0 && layer === 0) {
                        const vibrato = this.ctx.createOscillator();
                        vibrato.type = "sine";
                        vibrato.frequency.value = 4.8 + (noteIndex % 3) * 0.25;
                        const depth = this.ctx.createGain();
                        // 颤音在起音后渐入，避免一开始就发抖。
                        depth.gain.setValueAtTime(0.0001, at);
                        depth.gain.linearRampToValueAtTime(5.5, at + Math.min(0.6, duration * 0.4));
                        vibrato.connect(depth);
                        depth.connect(osc.detune);
                        vibrato.start(at);
                        vibrato.stop(at + Math.max(0.1, duration + 0.04));
                    }
                }
            });
        }

        /** 铜管：圆号/长号质感——温暖低通随起音绽放 + 中频共鸣峰，只在高潮段落进入。 */
        brass(notes: number[], start: number, duration: number, gain: number, cutoff: number): void {
            const list = notes.filter((note) => Number.isFinite(note));
            if (!list.length) return;
            const at = this.startAt(start, 0.014);
            const warmth = this.ctx.createBiquadFilter();
            warmth.type = "peaking";
            warmth.frequency.setValueAtTime(640, at);
            warmth.Q.setValueAtTime(1.1, at);
            warmth.gain.setValueAtTime(3.2, at);

            const bloom = this.ctx.createBiquadFilter();
            bloom.type = "lowpass";
            const peakCut = clampValue(cutoff * 2.1, 950, 3600);
            bloom.frequency.setValueAtTime(260, at);
            bloom.frequency.exponentialRampToValueAtTime(peakCut, at + Math.min(0.42, Math.max(0.1, duration * 0.36)));
            bloom.frequency.exponentialRampToValueAtTime(Math.max(320, peakCut * 0.55), at + Math.max(0.15, duration));
            bloom.Q.setValueAtTime(1.1, at);

            warmth.connect(bloom);
            bloom.connect(this.host.out);
            this.air(bloom, at, Math.min(0.32, duration * 0.32), gain * 0.07, "bandpass", 820, 1.0);

            const envelope = this.envelope(at, duration, gain, 0.24, 0.42, {}, warmth);

            const perNote = 1 / Math.max(1, Math.sqrt(list.length) * 1.25);
            list.forEach((note, index) => {
                const targetDetune = this.detune(index % 2 === 0 ? -4 : 4, 3);
                const osc = this.osc(
                    "sawtooth",
                    note,
                    at,
                    duration + 0.04,
                    targetDetune,
                );
                // 极轻微的嘴唇起音微抬（约 12 音分），不做整音滑音走调。
                osc.detune.setValueAtTime(index % 2 === 0 ? -14 : -10, at);
                osc.detune.linearRampToValueAtTime(targetDetune, at + 0.055);
                const tone = this.ctx.createGain();
                tone.gain.value = perNote * 0.72;
                osc.connect(tone);
                tone.connect(envelope);
            });
        }

        /** 管风琴式持续音：整数谐波音栓叠加 + 柔和低通，稳定无颤音，承担 pedal point。 */
        organ(
            notes: number[],
            start: number,
            duration: number,
            gain: number,
            release = 0.45,
            shape: { legato?: boolean; continuous?: boolean } = {},
        ): void {
            const list = notes.filter((note) => Number.isFinite(note));
            if (!list.length) return;
            const filter = this.ctx.createBiquadFilter();
            filter.type = "lowpass";
            filter.frequency.setValueAtTime(2200, start);
            filter.Q.setValueAtTime(0.5, start);
            filter.connect(this.host.out);

            const envelope = this.envelope(
                start,
                duration,
                gain,
                shape.legato ? release : 0.26,
                release,
                { attack: shape.legato ? "equalPower" : "natural", release: shape.continuous ? "equalPower" : "exponential" },
                filter,
            );

            const perNote = 1 / Math.max(1, list.length);
            const harmonics = this.quality >= 2 ? [1, 2] : [1, 2, 3, 4];
            const weights = [0.54, 0.26, 0.13, 0.07];
            list.forEach((note) => {
                harmonics.forEach((harmonic, index) => {
                    const osc = this.osc("sine", note + 12 * Math.log2(harmonic), start, duration + 0.04, 0);
                    const level = this.ctx.createGain();
                    level.gain.value = perNote * (weights[index] ?? 0.1);
                    osc.connect(level);
                    level.connect(envelope);
                });
            });
        }

        /** 人声般的合唱垫：双元音共振峰（Ah/Oo）+ 柔和泛音 + 慢速自然颤音。 */
        choir(
            notes: number[],
            start: number,
            duration: number,
            gain: number,
            release = 0.7,
            shape: { legato?: boolean; continuous?: boolean } = {},
        ): void {
            if (this.quality >= 2) return;
            const list = notes.filter((note) => Number.isFinite(note));
            if (!list.length) return;
            const at = this.startAt(start, 0.018);

            const mixOut = this.ctx.createGain();
            mixOut.gain.value = 1;
            const warmth = this.ctx.createBiquadFilter();
            warmth.type = "lowpass";
            warmth.frequency.setValueAtTime(2600, at);
            mixOut.connect(warmth);
            warmth.connect(this.host.out);

            // 双共振峰并行：F1（460Hz 胸腔厚度）+ F2（1020Hz 元音明晰度）。
            const formantA = this.ctx.createBiquadFilter();
            formantA.type = "bandpass";
            formantA.frequency.setValueAtTime(460, at);
            formantA.Q.setValueAtTime(2.2, at);
            const gainA = this.ctx.createGain();
            gainA.gain.value = 0.82;
            formantA.connect(gainA);
            gainA.connect(mixOut);

            const formantB = this.ctx.createBiquadFilter();
            formantB.type = "bandpass";
            formantB.frequency.setValueAtTime(1020, at);
            formantB.Q.setValueAtTime(2.8, at);
            const gainB = this.ctx.createGain();
            gainB.gain.value = 0.42;
            formantB.connect(gainB);
            gainB.connect(mixOut);

            const split = this.ctx.createGain();
            split.gain.value = 1;
            split.connect(formantA);
            split.connect(formantB);

            this.air(mixOut, at, Math.min(1.0, duration * 0.6), gain * 0.045, "bandpass", 680, 1.0);
            const envelope = this.envelope(
                at,
                duration,
                gain,
                shape.legato ? release : 0.75,
                release,
                { attack: shape.legato ? "equalPower" : "natural", release: shape.continuous ? "equalPower" : "exponential" },
                split,
            );

            const perNote = 1 / Math.max(1, Math.sqrt(list.length) * 1.15);
            list.forEach((note, index) => {
                // 使用锯齿/三角提供足够谐波供共振峰塑形，不再拿无泛音纯正弦硬切带通。
                const osc = this.osc(
                    index % 2 === 0 ? "sawtooth" : "triangle",
                    note,
                    at,
                    duration + 0.04,
                    this.detune(index % 2 === 0 ? -7 : 7, 5),
                );
                const tone = this.ctx.createGain();
                tone.gain.value = perNote * (index % 2 === 0 ? 0.52 : 0.65);
                osc.connect(tone);
                tone.connect(envelope);
                if (this.quality <= 0) {
                    const vibrato = this.ctx.createOscillator();
                    vibrato.frequency.value = 3.8 + (index % 3) * 0.22;
                    const depth = this.ctx.createGain();
                    depth.gain.setValueAtTime(0.0001, at);
                    depth.gain.linearRampToValueAtTime(7.5, at + Math.min(0.7, duration * 0.45));
                    vibrato.connect(depth);
                    depth.connect(osc.detune);
                    vibrato.start(at);
                    vibrato.stop(at + Math.max(0.1, duration + 0.04));
                }
            });
        }

        /** 低音：正弦根基 + 温暖三角泛音，严格经由低通输出，不漏干声。 */
        bass(
            note: number,
            start: number,
            duration: number,
            gain: number,
            release = 0.25,
            shape: { legato?: boolean; continuous?: boolean } = {},
        ): void {
            if (!Number.isFinite(note)) return;
            const safeNote = Math.max(28, note);
            const filter = this.ctx.createBiquadFilter();
            filter.type = "lowpass";
            filter.frequency.setValueAtTime(280, start);
            filter.Q.setValueAtTime(0.55, start);
            filter.connect(this.host.out);
            const envelope = this.envelope(
                start,
                duration,
                gain,
                shape.legato ? release : 0.055,
                release,
                { attack: shape.legato ? "equalPower" : "natural", release: shape.continuous ? "equalPower" : "exponential" },
                filter,
            );
            const sine = this.osc("sine", safeNote, start, duration + 0.04);
            const sub = this.ctx.createGain();
            sub.gain.value = 0.72;
            sine.connect(sub);
            sub.connect(envelope);
            if (this.quality <= 1) {
                const tri = this.osc("triangle", safeNote, start, duration + 0.04, 0);
                const triGain = this.ctx.createGain();
                triGain.gain.value = 0.28;
                tri.connect(triGain);
                triGain.connect(envelope);
            }
        }

        /** 拨弦/竖琴：快速滤波衰减模拟弦乐拨奏泛音收束，温暖且清晰。 */
        pluck(note: number, start: number, gain: number): void {
            if (!Number.isFinite(note)) return;
            const at = this.startAt(start, 0.006);
            const freq = midiToFreq(note);
            const filter = this.ctx.createBiquadFilter();
            filter.type = "lowpass";
            const bright = clampValue(freq * 6.5, 900, 5200);
            const warm = clampValue(freq * 1.7, 360, 1400);
            filter.frequency.setValueAtTime(bright, at);
            filter.frequency.exponentialRampToValueAtTime(warm, at + 0.26);
            filter.Q.setValueAtTime(0.7, at);

            const envelope = this.ctx.createGain();
            envelope.gain.setValueAtTime(0.0001, at);
            envelope.gain.linearRampToValueAtTime(Math.max(0.0003, gain), at + 0.008);
            envelope.gain.exponentialRampToValueAtTime(Math.max(0.0002, gain * 0.28), at + 0.16);
            envelope.gain.exponentialRampToValueAtTime(0.0001, at + 0.68);
            filter.connect(envelope);
            envelope.connect(this.host.out);

            const body = this.osc("triangle", note, at, 0.72, this.detune(0, 3));
            const bodyGain = this.ctx.createGain();
            bodyGain.gain.value = 0.72;
            body.connect(bodyGain);
            bodyGain.connect(filter);

            if (this.quality <= 1) {
                const string = this.osc("sawtooth", note, at, 0.45, this.detune(4, 3));
                const stringGain = this.ctx.createGain();
                stringGain.gain.value = 0.28;
                string.connect(stringGain);
                stringGain.connect(filter);
            }
            // 极轻的拨片触弦瞬态，不再用刺耳白噪爆点。
            this.air(filter, at, 0.032, 0.08, "bandpass", 2800, 1.1);
        }

        /** 钟声/钢片琴：柔和泛音比例 + 轻高切，营造空灵余韵而非尖锐警报。 */
        bell(note: number, start: number, gain: number): void {
            if (this.quality >= 2 || !Number.isFinite(note)) return;
            const filter = this.ctx.createBiquadFilter();
            filter.type = "lowpass";
            filter.frequency.setValueAtTime(4600, start);
            filter.Q.setValueAtTime(0.5, start);
            const base = this.ctx.createGain();
            base.gain.value = gain;
            base.connect(filter);
            filter.connect(this.host.out);
            const partials: Array<{ ratio: number; level: number; decay: number }> = [
                { ratio: 1, level: 0.9, decay: 2.8 },
                { ratio: 2.0, level: 0.24, decay: 1.9 },
                { ratio: 2.756, level: 0.16, decay: 1.3 },
                { ratio: 4.07, level: 0.06, decay: 0.75 },
            ];
            partials.forEach((partial) => {
                const osc = this.osc("sine", note + 12 * Math.log2(partial.ratio), start, partial.decay + 0.04, 0);
                const envelope = this.ctx.createGain();
                envelope.gain.setValueAtTime(0.0001, start);
                envelope.gain.linearRampToValueAtTime(Math.max(0.0003, partial.level), start + 0.012);
                envelope.gain.exponentialRampToValueAtTime(0.0001, start + partial.decay);
                osc.connect(envelope);
                envelope.connect(base);
            });
        }

        /** 定音鼓：下滑音高的低频正弦 + 低通噪声，撑起「心跳」。 */
        timpani(note: number, start: number, gain: number): void {
            if (!Number.isFinite(note)) return;
            const low = clampValue(note, 31, 55);
            const thump = this.osc("sine", low + 2, start, 1.4, 0);
            thump.frequency.setValueAtTime(midiToFreq(low + 2), start);
            thump.frequency.exponentialRampToValueAtTime(midiToFreq(low), start + 0.18);
            const env = this.ctx.createGain();
            env.gain.setValueAtTime(0.0001, start);
            env.gain.linearRampToValueAtTime(Math.max(0.0003, gain), start + 0.01);
            env.gain.exponentialRampToValueAtTime(0.0001, start + 1.15);
            thump.connect(env);
            env.connect(this.host.out);

            if (this.quality <= 1 && this.host.noise) {
                const source = this.ctx.createBufferSource();
                source.buffer = this.host.noise;
                const filter = this.ctx.createBiquadFilter();
                filter.type = "lowpass";
                filter.frequency.value = 210;
                const noiseEnv = this.ctx.createGain();
                noiseEnv.gain.setValueAtTime(0.0001, start);
                noiseEnv.gain.linearRampToValueAtTime(Math.max(0.0003, gain * 0.36), start + 0.014);
                noiseEnv.gain.exponentialRampToValueAtTime(0.0001, start + 0.28);
                source.connect(filter);
                filter.connect(noiseEnv);
                noiseEnv.connect(this.host.out);
                source.start(start);
                source.stop(start + 0.36);
            }
        }

        /** 次低频轰鸣：只负责压迫感，严格经由 90Hz 低通输出。 */
        sub(note: number, start: number, duration: number, gain: number): void {
            if (this.quality >= 2 || !Number.isFinite(note)) return;
            const safeNote = clampValue(note - 12, 28, 52);
            const freq = this.ctx.createBiquadFilter();
            freq.type = "lowpass";
            freq.frequency.value = 90;
            freq.connect(this.host.out);
            const envelope = this.envelope(start, duration, gain, 0.8, 0.8, {}, freq);
            const osc = this.osc("sine", safeNote, start, duration + 0.04, 0);
            osc.connect(envelope);
        }

        /** 噪声重音：高潮的「打击」与段落切换的吸气。 */
        noiseHit(start: number, duration: number, gain: number, frequency: number, type: BiquadFilterType): void {
            if (this.quality >= 2 || !this.host.noise) return;
            const source = this.ctx.createBufferSource();
            source.buffer = this.host.noise;
            source.loop = true;
            const offset = this.host.random() * Math.max(0.01, this.host.noise.duration - 1);
            const filter = this.ctx.createBiquadFilter();
            filter.type = type;
            filter.frequency.setValueAtTime(clampValue(frequency, 80, 8000), start);
            filter.Q.setValueAtTime(0.9, start);
            const env = this.ctx.createGain();
            env.gain.setValueAtTime(0.0001, start);
            env.gain.linearRampToValueAtTime(Math.max(0.0003, gain), start + Math.min(0.12, duration * 0.35));
            env.gain.exponentialRampToValueAtTime(0.0001, start + duration);
            source.connect(filter);
            filter.connect(env);
            env.connect(this.host.out);
            source.start(start, offset);
            source.stop(start + duration + 0.05);
        }

        /** 反向镲片式的长渐强，用于进入高潮前的最后一口「吸气」。 */
        swell(start: number, duration: number, gain: number): void {
            if (this.quality >= 1 || !this.host.noise) return;
            const source = this.ctx.createBufferSource();
            source.buffer = this.host.noise;
            source.loop = true;
            const filter = this.ctx.createBiquadFilter();
            filter.type = "highpass";
            filter.frequency.setValueAtTime(900, start);
            filter.frequency.linearRampToValueAtTime(280, start + duration);
            const env = this.ctx.createGain();
            env.gain.setValueAtTime(0.0001, start);
            env.gain.linearRampToValueAtTime(Math.max(0.0003, gain), start + duration);
            env.gain.exponentialRampToValueAtTime(0.0001, start + duration + 0.18);
            source.connect(filter);
            filter.connect(env);
            env.connect(this.host.out);
            source.start(start);
            source.stop(start + duration + 0.25);
        }

        /**
         * 心跳：Lub-Dub 两下，音高从 62Hz 滑到 44Hz，身体感来自低通与短促的噪声。
         * 与定音鼓的区别是它不占拍点重音，只负责「房间在呼吸」。
         */
        heartbeat(start: number, gain: number): void {
            if (this.quality >= 2) return;
            const thump = (at: number, level: number): void => {
                const osc = this.ctx.createOscillator();
                osc.type = "sine";
                osc.frequency.setValueAtTime(64, at);
                osc.frequency.exponentialRampToValueAtTime(44, at + 0.14);
                const filter = this.ctx.createBiquadFilter();
                filter.type = "lowpass";
                filter.frequency.value = 140;
                const env = this.ctx.createGain();
                env.gain.setValueAtTime(0.0001, at);
                env.gain.linearRampToValueAtTime(Math.max(0.0003, level), at + 0.014);
                env.gain.exponentialRampToValueAtTime(0.0001, at + 0.26);
                osc.connect(filter);
                filter.connect(env);
                env.connect(this.host.out);
                osc.start(at);
                osc.stop(at + 0.32);
            };
            thump(start, gain);
            thump(start + 0.3, gain * 0.62);
        }

        /** 时钟：极短的高频噪声点 + 一点金属泛音，只做时间感，不做旋律。 */
        clock(start: number, gain: number, pan = 0): void {
            if (this.quality >= 2 || !this.host.noise) return;
            const panner = this.ctx.createStereoPanner();
            panner.pan.value = clampValue(pan, -0.8, 0.8);
            panner.connect(this.host.out);
            const source = this.ctx.createBufferSource();
            source.buffer = this.host.noise;
            const filter = this.ctx.createBiquadFilter();
            filter.type = "bandpass";
            filter.frequency.value = 2800;
            filter.Q.value = 9;
            const env = this.ctx.createGain();
            env.gain.setValueAtTime(0.0001, start);
            env.gain.linearRampToValueAtTime(Math.max(0.0002, gain), start + 0.004);
            env.gain.exponentialRampToValueAtTime(0.0001, start + 0.07);
            source.connect(filter);
            filter.connect(env);
            env.connect(panner);
            source.start(start, this.host.random() * 1.5);
            source.stop(start + 0.09);
            const ping = this.osc("sine", 96, start, 0.06, 0);
            const pingEnv = this.ctx.createGain();
            pingEnv.gain.setValueAtTime(0.0001, start);
            pingEnv.gain.linearRampToValueAtTime(Math.max(0.0002, gain * 0.35), start + 0.004);
            pingEnv.gain.exponentialRampToValueAtTime(0.0001, start + 0.06);
            ping.connect(pingEnv);
            pingEnv.connect(panner);
        }

        /** 颗粒织体：预渲染的 grain cloud，循环播放，只做空气层，不参与和声。 */
        texture(start: number, duration: number, gain: number, cutoff: number): void {
            if (this.quality >= 2) return;
            const textures = ensureTextures(this.ctx);
            const source = this.ctx.createBufferSource();
            source.buffer = textures.grains;
            source.loop = true;
            source.playbackRate.value = 0.85 + this.host.random() * 0.3;
            const filter = this.ctx.createBiquadFilter();
            filter.type = "lowpass";
            filter.frequency.value = clampValue(cutoff * 0.9, 200, 4200);
            const env = this.ctx.createGain();
            const safe = Math.max(0.4, duration);
            env.gain.setValueAtTime(0.0001, start);
            env.gain.linearRampToValueAtTime(Math.max(0.0002, gain), start + Math.min(1.4, safe * 0.45));
            env.gain.setValueAtTime(Math.max(0.0002, gain), start + Math.max(0.2, safe - 0.8));
            env.gain.linearRampToValueAtTime(0.0001, start + safe + 0.6);
            source.connect(filter);
            filter.connect(env);
            env.connect(this.host.out);
            source.start(start, this.host.random() * 1.2);
            source.stop(start + safe + 0.7);
        }

        /** 打击落点：预渲染的低频冲击 + 噪声裂口，负责「进入高潮」的第一下。 */
        impact(start: number, gain: number): void {
            if (this.quality >= 2) return;
            const textures = ensureTextures(this.ctx);
            const source = this.ctx.createBufferSource();
            source.buffer = textures.impact;
            const env = this.ctx.createGain();
            env.gain.setValueAtTime(Math.max(0.0003, gain), start);
            env.gain.exponentialRampToValueAtTime(0.0001, start + 1.5);
            source.connect(env);
            env.connect(this.host.out);
            source.start(start);
            source.stop(start + 1.6);
        }

        /** 渐强：预渲染的上升噪声，按目标时长变速播放，省掉每次现搭滤波扫频。 */
        riser(start: number, duration: number, gain: number): void {
            if (this.quality >= 2) return;
            const textures = ensureTextures(this.ctx);
            const source = this.ctx.createBufferSource();
            source.buffer = textures.riser;
            const safe = Math.max(0.5, duration);
            source.playbackRate.value = textures.riser.duration / safe;
            const env = this.ctx.createGain();
            env.gain.setValueAtTime(0.0001, start);
            env.gain.linearRampToValueAtTime(Math.max(0.0002, gain), start + safe * 0.92);
            env.gain.linearRampToValueAtTime(0.0001, start + safe + 0.08);
            source.connect(env);
            env.connect(this.host.out);
            source.start(start);
            source.stop(start + safe + 0.1);
        }

        /** FM 钟：克制的非整数比率调制器给铃音一层玻璃泛音，用于点缀与留白后的第一声。 */
        fmBell(note: number, start: number, gain: number): void {
            if (this.quality >= 1 || !Number.isFinite(note)) return;
            const freq = midiToFreq(note);
            const carrier = this.ctx.createOscillator();
            carrier.type = "sine";
            carrier.frequency.value = freq;
            const modulator = this.ctx.createOscillator();
            modulator.type = "sine";
            modulator.frequency.value = freq * 2.756;
            const index = this.ctx.createGain();
            index.gain.setValueAtTime(Math.max(0.0003, freq * 1.05), start);
            index.gain.exponentialRampToValueAtTime(Math.max(0.0003, freq * 0.08), start + 1.1);
            modulator.connect(index);
            index.connect(carrier.frequency);
            const env = this.ctx.createGain();
            env.gain.setValueAtTime(0.0001, start);
            env.gain.linearRampToValueAtTime(Math.max(0.0003, gain), start + 0.012);
            env.gain.exponentialRampToValueAtTime(0.0001, start + 2.3);
            carrier.connect(env);
            env.connect(this.host.out);
            carrier.start(start);
            carrier.stop(start + 2.4);
            modulator.start(start);
            modulator.stop(start + 2.4);
        }
    }
}
