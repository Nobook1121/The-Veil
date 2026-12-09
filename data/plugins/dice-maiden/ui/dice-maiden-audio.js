/**
 * 骰娘模式物理碰撞音效引擎。
 *
 * 优先播放随插件打包的 44.1kHz PCM WAV 物理模态采样（木桌 / 绒布 / 骰子互碰 / 金属 / 摇盅），
 * 按 cannon-es 实时法向撞击速度缩放音量、音高与声像；支持用户上传自定义投骰音效，
 * 任何解码失败均自动回落到 Web Audio 实时合成，不阻塞投掷动画。
 */
(function () {
    "use strict";

    var SAMPLE_PATHS = {
        wood1: "audio/wood-hit-1.wav",
        wood2: "audio/wood-hit-2.wav",
        felt1: "audio/felt-hit-1.wav",
        felt2: "audio/felt-hit-2.wav",
        clack1: "audio/die-clack-1.wav",
        clack2: "audio/die-clack-2.wav",
        metal1: "audio/metal-hit-1.wav",
        shake: "audio/cup-shake.wav"
    };

    function createDiceAudio(assetUrlFn) {
        var audioCtx = null;
        var masterGain = null;
        var buffers = {};
        var loading = false;
        var loaded = false;
        var disposed = false;
        var customUrl = "";
        var customBuffer = null;
        var customSeq = 0;
        var preloadSeq = 0;
        var previewTimers = [];
        var previewSavedEnabled = null;

        function isSafeAudioUrl(url) {
            if (window.TrpgPluginKit && typeof window.TrpgPluginKit.isSafeSameOriginUrl === "function") {
                return window.TrpgPluginKit.isSafeSameOriginUrl(url, [
                    "/api/plugins/dice-maiden/assets/",
                    "/api/plugins/dice-maiden/sfx/"
                ]);
            }
            if (typeof url !== "string") return false;
            var s = url.trim();
            if (!s || s.indexOf("//") === 0 || s.indexOf("\\") >= 0 || /[\u0000-\u001f]/.test(s)) return false;
            if (s.indexOf("/api/plugins/dice-maiden/assets/") !== 0 && s.indexOf("/api/plugins/dice-maiden/sfx/") !== 0) {
                return false;
            }
            return s.split(/[?#]/, 1)[0].split("/").indexOf("..") < 0;
        }

        function clearPreviewTimers() {
            for (var i = 0; i < previewTimers.length; i += 1) {
                window.clearTimeout(previewTimers[i]);
            }
            previewTimers = [];
        }

        var enabled = true;
        var volume = 0.78;
        var profile = "wood"; // wood | felt | metal | custom
        var haptics = true;

        var lastPlayAt = { table: 0, wall: 0, die: 0, obstacle: 0, custom: 0 };
        var lastVibrateAt = 0;
        var activeVoices = 0;
        var MAX_VOICES = 10;

        function ensureContext() {
            if (audioCtx) {
                if (audioCtx.state === "suspended") {
                    audioCtx.resume().catch(function () {});
                }
                return audioCtx;
            }
            var Ctor = window.AudioContext || window.webkitAudioContext;
            if (!Ctor) return null;
            try {
                audioCtx = new Ctor();
                masterGain = audioCtx.createGain();
                masterGain.gain.value = enabled ? volume : 0;
                masterGain.connect(audioCtx.destination);
                if (audioCtx.state === "suspended") {
                    audioCtx.resume().catch(function () {});
                }
                preloadSamples();
                return audioCtx;
            } catch (_err) {
                return null;
            }
        }

        function decodeUrl(url) {
            var ctx = audioCtx;
            if (disposed || !ctx || !isSafeAudioUrl(url)) return Promise.resolve(null);
            return fetch(url, { credentials: "same-origin" })
                .then(function (resp) {
                    if (!resp.ok) throw new Error("http_" + resp.status);
                    return resp.arrayBuffer();
                })
                .then(function (arr) {
                    if (disposed || audioCtx !== ctx) return null;
                    return ctx.decodeAudioData(arr);
                })
                .catch(function () {
                    return null;
                });
        }

        function preloadSamples() {
            if (disposed || loading || loaded || !audioCtx) return;
            var ctx = audioCtx;
            var seq = ++preloadSeq;
            loading = true;
            var keys = Object.keys(SAMPLE_PATHS);
            Promise.all(
                keys.map(function (key) {
                    var url = typeof assetUrlFn === "function" ? assetUrlFn(SAMPLE_PATHS[key]) : "";
                    return decodeUrl(url).then(function (buf) {
                        if (!disposed && seq === preloadSeq && audioCtx === ctx && buf) {
                            buffers[key] = buf;
                        }
                    });
                })
            ).then(function () {
                if (disposed || seq !== preloadSeq) return;
                loading = false;
                loaded = true;
            });
            if (customUrl && !customBuffer) {
                var cSeq = ++customSeq;
                decodeUrl(customUrl).then(function (buf) {
                    if (disposed || cSeq !== customSeq || audioCtx !== ctx) return;
                    customBuffer = buf;
                });
            }
        }

        function playBuffer(buffer, gainValue, rate, pan) {
            if (!audioCtx || !masterGain || !buffer || activeVoices >= MAX_VOICES) return false;
            try {
                var src = audioCtx.createBufferSource();
                src.buffer = buffer;
                src.playbackRate.value = Math.max(0.65, Math.min(1.5, rate || 1));

                var gain = audioCtx.createGain();
                gain.gain.value = Math.max(0.01, Math.min(1.2, gainValue));

                src.connect(gain);
                if (typeof audioCtx.createStereoPanner === "function") {
                    var panner = audioCtx.createStereoPanner();
                    panner.pan.value = Math.max(-0.55, Math.min(0.55, pan || 0));
                    gain.connect(panner);
                    panner.connect(masterGain);
                } else {
                    gain.connect(masterGain);
                }

                activeVoices += 1;
                src.onended = function () {
                    activeVoices = Math.max(0, activeVoices - 1);
                };
                src.start();
                return true;
            } catch (_err) {
                return false;
            }
        }

        function playSynthFallback(kind, intensity) {
            if (!audioCtx || !masterGain || activeVoices >= MAX_VOICES) return;
            try {
                var now = audioCtx.currentTime;
                var osc = audioCtx.createOscillator();
                var gain = audioCtx.createGain();
                var baseFreq = kind === "die" ? 2400 : (profile === "felt" ? 130 : (profile === "metal" ? 1180 : 320));
                osc.type = profile === "metal" ? "triangle" : "sine";
                osc.frequency.setValueAtTime(baseFreq * (0.9 + Math.random() * 0.25), now);
                osc.frequency.exponentialRampToValueAtTime(Math.max(55, baseFreq * 0.42), now + 0.045);

                gain.gain.setValueAtTime(Math.max(0.02, intensity * 0.42), now);
                gain.gain.exponentialRampToValueAtTime(0.001, now + 0.055);

                osc.connect(gain);
                gain.connect(masterGain);
                activeVoices += 1;
                osc.onended = function () {
                    activeVoices = Math.max(0, activeVoices - 1);
                };
                osc.start(now);
                osc.stop(now + 0.06);
            } catch (_err) {
                // 静默忽略音频回落失败
            }
        }

        function vibrateLight(ms) {
            if (!haptics || !navigator.vibrate) return;
            var now = performance.now();
            if (now - lastVibrateAt < 55) return;
            lastVibrateAt = now;
            try {
                navigator.vibrate(ms);
            } catch (_err) {}
        }

        function pickRandom(list) {
            var available = list.filter(function (k) { return Boolean(buffers[k]); });
            if (!available.length) return null;
            return buffers[available[Math.floor(Math.random() * available.length)]];
        }

        function unlock() {
            ensureContext();
        }

        function playThrowStart(kind) {
            if (!enabled) return;
            ensureContext();
            if (!audioCtx) return;
            if (profile === "custom" && customBuffer) {
                var now = performance.now();
                lastPlayAt.custom = now;
                playBuffer(customBuffer, 0.92, 0.96 + Math.random() * 0.08, 0);
                vibrateLight(kind === "slap" ? 28 : 16);
                return;
            }
            if (kind === "slap") {
                var thud = pickRandom(["felt1", "felt2", "wood1"]);
                if (thud) playBuffer(thud, 0.85, 0.78 + Math.random() * 0.08, 0);
                vibrateLight(30);
                return;
            }
            if (buffers.shake) {
                var gain = kind === "shake" ? 0.62 : 0.42;
                var rate = kind === "throw" ? 1.08 : (0.94 + Math.random() * 0.14);
                playBuffer(buffers.shake, gain, rate, (Math.random() - 0.5) * 0.25);
            }
            vibrateLight(14);
        }

        function onCollide(event) {
            if (!event) return;
            var speed = Number(event.speed) || 0;
            if (speed < 0.48) return;
            var kind = event.kind || "table";
            var intensity = Math.min(1, Math.pow((speed - 0.35) / 8.5, 0.72));

            if (intensity > 0.42 && kind !== "die") {
                vibrateLight(Math.min(18, Math.round(6 + intensity * 12)));
            }
            if (!enabled) return;
            ensureContext();
            if (!audioCtx) return;

            var now = performance.now();
            // 自定义音频通常是完整投掷录音，已在起手播放，避免每次碰撞重叠
            if (profile === "custom" && customBuffer) {
                if (now - lastPlayAt.custom < 420 && intensity < 0.7) return;
                return;
            }

            var minGap = kind === "die" ? 24 : 30;
            if (now - (lastPlayAt[kind] || 0) < minGap) return;
            lastPlayAt[kind] = now;

            var buffer = null;
            var rate = 0.88 + Math.random() * 0.26;
            if (kind === "die") {
                buffer = profile === "metal"
                    ? (buffers.metal1 || pickRandom(["clack1", "clack2"]))
                    : pickRandom(["clack1", "clack2"]);
                rate = profile === "metal" ? (1.02 + Math.random() * 0.24) : (0.92 + Math.random() * 0.24);
            } else if (profile === "felt") {
                buffer = pickRandom(["felt1", "felt2"]);
                rate = 0.88 + Math.random() * 0.22;
            } else if (profile === "metal") {
                buffer = buffers.metal1 || pickRandom(["wood1", "wood2"]);
                rate = 0.82 + Math.random() * 0.22;
            } else {
                buffer = kind === "wall"
                    ? pickRandom(["wood2", "wood1"])
                    : pickRandom(["wood1", "wood2"]);
                if (kind === "wall") rate *= 1.08;
            }

            var pan = (Math.random() - 0.5) * 0.7;
            if (!buffer || !playBuffer(buffer, intensity * (kind === "die" ? 0.72 : 0.92), rate, pan)) {
                playSynthFallback(kind, intensity);
            }
        }

        function preview() {
            if (disposed) return;
            ensureContext();
            clearPreviewTimers();
            if (previewSavedEnabled === null) {
                previewSavedEnabled = enabled;
            }
            enabled = true;
            if (masterGain && audioCtx) {
                masterGain.gain.setValueAtTime(volume, audioCtx.currentTime);
            }
            playThrowStart("button");
            if (!(profile === "custom" && customBuffer)) {
                previewTimers.push(window.setTimeout(function () { if (!disposed) onCollide({ kind: "table", speed: 7.2 }); }, 140));
                previewTimers.push(window.setTimeout(function () { if (!disposed) onCollide({ kind: "die", speed: 5.5 }); }, 215));
                previewTimers.push(window.setTimeout(function () { if (!disposed) onCollide({ kind: "table", speed: 3.4 }); }, 310));
                previewTimers.push(window.setTimeout(function () { if (!disposed) onCollide({ kind: "table", speed: 1.6 }); }, 410));
            }
            previewTimers.push(window.setTimeout(function () {
                if (disposed) return;
                if (previewSavedEnabled !== null) {
                    enabled = previewSavedEnabled;
                    previewSavedEnabled = null;
                }
                previewTimers = [];
                if (masterGain && audioCtx) {
                    masterGain.gain.setValueAtTime(enabled ? volume : 0, audioCtx.currentTime);
                }
            }, 520));
        }

        function configure(opts) {
            if (disposed || !opts) return;
            if (typeof opts.enabled === "boolean") {
                enabled = opts.enabled;
                if (previewSavedEnabled !== null) previewSavedEnabled = opts.enabled;
            }
            if (typeof opts.volume === "number" && Number.isFinite(opts.volume)) {
                volume = Math.max(0, Math.min(1, opts.volume));
            }
            if (typeof opts.profile === "string" && opts.profile) {
                profile = opts.profile;
            }
            if (typeof opts.haptics === "boolean") haptics = opts.haptics;
            if (typeof opts.customUrl === "string") {
                var nextUrl = opts.customUrl && isSafeAudioUrl(opts.customUrl) ? opts.customUrl : "";
                if (nextUrl !== customUrl) {
                    customUrl = nextUrl;
                    customBuffer = null;
                    var cSeq = ++customSeq;
                    if (customUrl && audioCtx) {
                        var ctx = audioCtx;
                        decodeUrl(customUrl).then(function (buf) {
                            if (disposed || cSeq !== customSeq || audioCtx !== ctx) return;
                            customBuffer = buf;
                        });
                    }
                }
            }
            if (masterGain && audioCtx) {
                masterGain.gain.setValueAtTime(enabled ? volume : 0, audioCtx.currentTime);
            }
        }

        function dispose() {
            disposed = true;
            clearPreviewTimers();
            previewSavedEnabled = null;
            customSeq += 1;
            preloadSeq += 1;
            if (audioCtx && typeof audioCtx.close === "function") {
                audioCtx.close().catch(function () {});
            }
            audioCtx = null;
            masterGain = null;
            buffers = {};
            customBuffer = null;
            loaded = false;
            loading = false;
        }

        return {
            unlock: unlock,
            configure: configure,
            playThrowStart: playThrowStart,
            onCollide: onCollide,
            preview: preview,
            dispose: dispose
        };
    }

    window.TrpgDiceMaidenAudio = { create: createDiceAudio };
})();
