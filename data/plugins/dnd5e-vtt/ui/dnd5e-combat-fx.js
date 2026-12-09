/* D&D 5e 类 FVTT 战斗自动化 HUD、反应中断横幅、AI DM 联动与画布沉浸层。
 *
 * 与核心与 dnd5e 插件完全解耦：只通过公开 REST 端点
 * ``/api/plugins/dnd5e/rooms/<id>/combat/{options,action,policy}`` 与
 * Socket.IO 事件（``combat_updated`` / ``workflow_updated``）交互。
 */
(function () {
    "use strict";

    var DND_API_PREFIX = "/api/plugins/dnd5e/rooms/";
    var SFX_STORAGE_KEY = "sfx";
    var AI_AUTO_STORAGE_KEY = "aiAuto";
    var VALID_HP_TIERS = { unharmed: 1, injured: 1, bloodied: 1, critical: 1, dead: 1 };

    function escapeHtml(value) {
        if (window.TrpgPluginKit && typeof window.TrpgPluginKit.escapeHtml === "function") {
            return window.TrpgPluginKit.escapeHtml(value);
        }
        return String(value == null ? "" : value)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#39;");
    }

    function readBoolPref(key, fallback) {
        try {
            var raw = (window.TrpgPluginKit && typeof window.TrpgPluginKit.readUserStorage === "function")
                ? window.TrpgPluginKit.readUserStorage("dnd5e-combat-hud", key, null)
                : window.localStorage.getItem("veil.dnd5e.combat." + key);
            if (raw === "1" || raw === "true") return true;
            if (raw === "0" || raw === "false") return false;
        } catch (error) {
            /* 忽略隐私模式存储限制 */
        }
        return fallback;
    }

    function writeBoolPref(key, value) {
        try {
            var text = value ? "1" : "0";
            if (window.TrpgPluginKit && typeof window.TrpgPluginKit.writeUserStorage === "function") {
                window.TrpgPluginKit.writeUserStorage("dnd5e-combat-hud", key, text);
            } else {
                window.localStorage.setItem("veil.dnd5e.combat." + key, text);
            }
        } catch (error) {
            /* 忽略隐私模式存储限制 */
        }
    }

    function apiCall(method, url, body) {
        var api = window.TrpgApi;
        if (api) {
            if (method === "GET") return api.get(url);
            if (method === "POST") return api.post(url, body);
        }
        var opts = { method: method, headers: { Accept: "application/json" } };
        var csrf = window.currentUser && window.currentUser.csrf_token;
        if (csrf && method !== "GET") opts.headers["X-CSRF-Token"] = csrf;
        if (body !== undefined) {
            opts.headers["Content-Type"] = "application/json";
            opts.body = JSON.stringify(body);
        }
        return fetch(url, opts).then(function (r) {
            return r.json().catch(function () {
                return { success: false, message: "无效响应" };
            });
        });
    }

    function newRequestId(prefix) {
        return (prefix || "vtt") + "-" + Date.now() + "-" + Math.random().toString(36).slice(2, 8);
    }

    /* ---------------- 轻量 WebAudio 合成战斗音效（零外链素材） ---------------- */
    var audioCtx = null;
    function getAudioCtx() {
        var Ctor = window.AudioContext || window.webkitAudioContext;
        if (!Ctor) return null;
        if (!audioCtx) {
            try {
                audioCtx = new Ctor();
            } catch (error) {
                return null;
            }
        }
        if (audioCtx.state === "suspended") {
            audioCtx.resume().catch(function () {});
        }
        return audioCtx;
    }

    function tone(ctx, freq, endFreq, duration, type, gainVal, delay) {
        var now = ctx.currentTime + (delay || 0);
        var osc = ctx.createOscillator();
        var gain = ctx.createGain();
        osc.type = type || "triangle";
        osc.frequency.setValueAtTime(freq, now);
        if (endFreq && endFreq !== freq) {
            osc.frequency.exponentialRampToValueAtTime(Math.max(20, endFreq), now + duration);
        }
        gain.gain.setValueAtTime(0.0001, now);
        gain.gain.linearRampToValueAtTime(gainVal || 0.12, now + 0.015);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + duration);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(now);
        osc.stop(now + duration + 0.02);
    }

    function playSfx(kind, enabled) {
        if (!enabled) return;
        var ctx = getAudioCtx();
        if (!ctx) return;
        try {
            if (kind === "turn") {
                tone(ctx, 523.25, 523.25, 0.16, "sine", 0.09, 0);
                tone(ctx, 659.25, 659.25, 0.22, "sine", 0.1, 0.09);
            } else if (kind === "hit") {
                tone(ctx, 190, 62, 0.14, "sawtooth", 0.14, 0);
                tone(ctx, 420, 140, 0.08, "triangle", 0.08, 0.01);
            } else if (kind === "hit_heavy" || kind === "crit") {
                tone(ctx, 130, 38, 0.28, "sawtooth", 0.18, 0);
                tone(ctx, 580, 220, 0.18, "triangle", 0.12, 0.02);
                if (kind === "crit") tone(ctx, 880, 1320, 0.22, "sine", 0.09, 0.06);
            } else if (kind === "miss" || kind === "fumble") {
                tone(ctx, 320, 140, 0.14, "sine", 0.06, 0);
            } else if (kind === "shield_block" || kind === "counterspell") {
                tone(ctx, 740, 1046, 0.16, "triangle", 0.12, 0);
                tone(ctx, 392, 587, 0.24, "sine", 0.09, 0.05);
            } else if (kind === "spell_hit") {
                tone(ctx, 640, 260, 0.24, "sine", 0.12, 0);
                tone(ctx, 960, 480, 0.2, "triangle", 0.07, 0.04);
            } else if (kind === "heal") {
                tone(ctx, 440, 440, 0.18, "sine", 0.08, 0);
                tone(ctx, 554.37, 554.37, 0.2, "sine", 0.08, 0.07);
                tone(ctx, 659.25, 659.25, 0.28, "sine", 0.09, 0.14);
            } else if (kind === "downed") {
                tone(ctx, 220, 82, 0.42, "triangle", 0.16, 0);
                tone(ctx, 165, 65, 0.45, "sine", 0.12, 0.08);
            } else if (kind === "reaction_alert") {
                tone(ctx, 660, 880, 0.12, "square", 0.06, 0);
                tone(ctx, 880, 1100, 0.14, "square", 0.06, 0.11);
            } else {
                tone(ctx, 480, 620, 0.12, "triangle", 0.07, 0);
            }
        } catch (error) {
            /* 音效失败静默降级 */
        }
    }

    /* ---------------- AI DM 聊天交接 ---------------- */
    function sendPromptToAiDm(promptText, notify, expectedRoomId) {
        var text = String(promptText || "").trim();
        if (!text) return false;
        var activeRoomId = window.currentRoom && window.currentRoom.id ? String(window.currentRoom.id) : "";
        if (expectedRoomId && activeRoomId && activeRoomId !== String(expectedRoomId)) {
            return false;
        }
        var ev = new CustomEvent("trpg:combat-dm-handoff", {
            detail: { roomId: expectedRoomId || activeRoomId, prompt: text },
            cancelable: true
        });
        if (!window.dispatchEvent(ev)) {
            return true;
        }
        var input = document.getElementById("chatInput");
        var sendBtn = document.getElementById("sendButton");
        if (input && sendBtn && !sendBtn.disabled) {
            input.value = text;
            input.dispatchEvent(new Event("input", { bubbles: true }));
            sendBtn.click();
            return true;
        }
        if (typeof notify === "function") {
            notify("AI DM 正在回复中或聊天输入框暂不可用，请稍后点击「请 AI DM 描写」。", "info");
        }
        return false;
    }


    function closeAudioCtx() {
        if (audioCtx && typeof audioCtx.close === "function") {
            audioCtx.close().catch(function () {});
            audioCtx = null;
        }
    }

    function createVfxLayer(deps) {
        function centerFallback() {
            var rect = deps.root.getBoundingClientRect();
            return { x: (rect.width || 640) * 0.5, y: (rect.height || 400) * 0.45 };
        }

        function spawnFloat(name, text, cls) {
            var pt = (name && deps.anchorForName(name)) || centerFallback();
            var el = document.createElement("div");
            el.className = "vtt-chud-float " + (cls || "is-tactical");
            el.textContent = text;
            el.style.left = Math.round(pt.x + (Math.random() * 24 - 12)) + "px";
            el.style.top = Math.round(Math.max(70, pt.y - 24)) + "px";
            deps.root.appendChild(el);
            deps.scheduleVfx(function () { el.remove(); }, 1650);
        }

        function spawnRing(name, cls) {
            var pt = (name && deps.anchorForName(name)) || centerFallback();
            var el = document.createElement("div");
            el.className = "vtt-chud-ring " + (cls || "");
            el.style.left = Math.round(pt.x) + "px";
            el.style.top = Math.round(pt.y) + "px";
            deps.root.appendChild(el);
            deps.scheduleVfx(function () { el.remove(); }, 650);
        }

        function spawnBeam(fromName, toName, color) {
            if (!fromName || !toName || fromName === toName) return;
            var a = deps.anchorForName(fromName);
            var b = deps.anchorForName(toName);
            if (!a || !b) return;
            var line = document.createElementNS("http://www.w3.org/2000/svg", "line");
            line.setAttribute("x1", String(Math.round(a.x)));
            line.setAttribute("y1", String(Math.round(a.y)));
            line.setAttribute("x2", String(Math.round(b.x)));
            line.setAttribute("y2", String(Math.round(b.y)));
            line.setAttribute("stroke", color || "#ff8787");
            line.setAttribute("class", "vtt-chud-beam");
            deps.svgEl.appendChild(line);
            deps.scheduleVfx(function () { line.remove(); }, 500);
        }

        function triggerShake() {
            deps.stageHost.classList.remove("vtt-chud-shake");
            void deps.stageHost.offsetWidth;
            deps.stageHost.classList.add("vtt-chud-shake");
            deps.scheduleVfx(function () {
                deps.stageHost.classList.remove("vtt-chud-shake");
            }, 380);
        }

        function showTurnToast(roundNo, actorName, isEnemy, isSelf) {
            var el = document.createElement("div");
            el.className = "vtt-chud-turn-toast" + (isEnemy ? " is-enemy" : "");
            el.textContent = isSelf
                ? "⚔ 第 " + roundNo + " 轮 · 轮到你行动（" + actorName + "）！"
                : "⚔ 第 " + roundNo + " 轮 · 当前行动：" + actorName;
            deps.root.appendChild(el);
            playSfx("turn", deps.isSfxEnabled());
            deps.scheduleVfx(function () { el.remove(); }, 2200);
        }

        function playCombatEventVfx(ev) {
            if (!ev || typeof ev !== "object") return;
            var key = String(ev.id || (ev.time || "") + "|" + (ev.summary || ""));
            if (!key || key === deps.getLastEventKey()) return;
            deps.setLastEventKey(key);
            var cues = (ev.cues && typeof ev.cues === "object") ? ev.cues : {};
            var impact = String(cues.impact_tier || "");
            var target = String(ev.target || ev.attacker || "");
            var attacker = String(ev.attacker || "");
            var dtypeZh = String(cues.damage_type_zh || "");
            var dmg = Number(ev.damage || 0);
            var heal = Number(ev.healing || 0);

            if (ev.countered || impact === "countered") {
                spawnRing(target || attacker, "is-shield");
                spawnFloat(target || attacker, "✦ 法术反制!", "is-shield");
                playSfx("counterspell", deps.isSfxEnabled());
                return;
            }
            if (impact === "blocked_by_shield") {
                spawnBeam(attacker, target, "#74c0fc");
                spawnRing(target, "is-shield");
                spawnFloat(target, "🛡 护盾弹开!", "is-shield");
                playSfx("shield_block", deps.isSfxEnabled());
                return;
            }
            if (heal > 0) {
                spawnRing(target, "is-heal");
                spawnFloat(target, "+" + heal + " 治疗", "is-heal");
                playSfx("heal", deps.isSfxEnabled());
                return;
            }
            if (ev.kind === "attack" || ev.kind === "spell") {
                var beamColor = ev.kind === "spell" ? "#a5d8ff" : (ev.critical ? "#ffd43b" : "#ff8787");
                spawnBeam(attacker, target, beamColor);
                if (ev.hit === false) {
                    spawnFloat(target, impact === "fumble" ? "大失败!" : "MISS 未命中", "is-miss");
                    playSfx(impact === "fumble" ? "fumble" : "miss", deps.isSfxEnabled());
                } else if (dmg > 0) {
                    var prefix = ev.critical ? "暴击 -" : "-";
                    var suffix = dtypeZh ? " " + dtypeZh : "";
                    spawnFloat(target, prefix + dmg + suffix, ev.critical ? "is-crit" : "is-dmg");
                    spawnRing(target, ev.critical ? "is-crit" : "");
                    if (ev.critical || impact === "devastating" || ev.dead || ev.dying) {
                        triggerShake();
                    }
                    if (ev.dead) {
                        deps.scheduleVfx(function () { spawnFloat(target, "☠ 阵亡!", "is-crit"); }, 220);
                    } else if (ev.dying) {
                        deps.scheduleVfx(function () { spawnFloat(target, "⚠ 倒地濒死!", "is-dmg"); }, 220);
                    } else if (cues.became_bloodied) {
                        deps.scheduleVfx(function () { spawnFloat(target, "血染重创", "is-dmg"); }, 240);
                    }
                    if (ev.resistance) {
                        deps.scheduleVfx(function () { spawnFloat(target, "抗性减半", "is-shield"); }, 340);
                    } else if (ev.vulnerability) {
                        deps.scheduleVfx(function () { spawnFloat(target, "易伤翻倍!", "is-crit"); }, 340);
                    }
                    playSfx(cues.sfx || (ev.critical ? "crit" : "hit"), deps.isSfxEnabled());
                }
                return;
            }
            if (ev.kind === "tactical" || ev.kind === "feature") {
                var labelMap = {
                    dodge: "🛡 回避姿态",
                    dash: "» 疾走加速",
                    disengage: "↶ 安全撤离",
                    help: "✦ 战术协助",
                    hide: ev.hit === false ? "躲藏暴露" : "👁 隐匿暗处",
                    grapple: ev.hit ? "擒抱成功!" : "擒抱挣脱",
                    shove: ev.hit ? "推撞成功!" : "推撞未果",
                    ready: "⏱ 预备待命",
                    stand_up: "↑ 起身",
                    stabilize: ev.hit ? "✚ 伤势稳定" : "急救失败",
                    rage: "🔥 狂暴怒吼!",
                    action_surge: "⚡ 动作如潮!",
                    reckless_attack: "⚔ 鲁莽攻击!",
                    bardic_inspiration: "♪ 诗人激励!"
                };
                var badge = labelMap[String(ev.action || "")] || "战术动作";
                spawnFloat(target || attacker, badge, "is-tactical");
                playSfx("tactical", deps.isSfxEnabled());
            }
        }
        return {
            centerFallback: centerFallback,
            spawnFloat: spawnFloat,
            spawnRing: spawnRing,
            spawnBeam: spawnBeam,
            triggerShake: triggerShake,
            showTurnToast: showTurnToast,
            playCombatEventVfx: playCombatEventVfx
        };
    }

    window.TrpgDnd5eCombatFx = {
        DND_API_PREFIX: DND_API_PREFIX,
        SFX_STORAGE_KEY: SFX_STORAGE_KEY,
        AI_AUTO_STORAGE_KEY: AI_AUTO_STORAGE_KEY,
        VALID_HP_TIERS: VALID_HP_TIERS,
        escapeHtml: escapeHtml,
        readBoolPref: readBoolPref,
        writeBoolPref: writeBoolPref,
        apiCall: apiCall,
        newRequestId: newRequestId,
        playSfx: playSfx,
        closeAudioCtx: closeAudioCtx,
        sendPromptToAiDm: sendPromptToAiDm,
        createVfxLayer: createVfxLayer
    };
})();
