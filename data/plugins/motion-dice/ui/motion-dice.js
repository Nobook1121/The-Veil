/**
 * 陀螺仪体感投骰子插件（app.shell 槽位）。
 *
 * 读取手机端 DeviceMotionEvent（加速度计 + 陀螺仪 rotationRate），识别三种手势：
 * 1. 摇动手机（shake）：短时间内多次反向加速度峰值；
 * 2. 拍动桌面（slap）：手机平放桌面时的 Z 轴尖锐垂直冲击（低角速度防拿起误触）；
 * 3. 挥动投掷（throw）：单向角速度甩腕峰值 + 线性加速度冲量（带方向向量）。
 *
 * 同时支持：
 * - 骰娘模式（window.TrpgDiceMaiden）：直接传入带方向与力度的物理冲量 roll(impulse)；
 * - 跑团房间（window.TrpgDiceTable）：有待投掷请求时自动触发；无待投请求时默认防误触忽略，
 *   亦可在面板中开启「空闲快速掷默认骰」。
 */
(function () {
    "use strict";

    var STORAGE_KEY = "config.v1";

    var GESTURE_META = {
        shake: { label: "摇动手机", icon: "fa fa-mobile", verb: "摇骰成功" },
        slap: { label: "拍动桌面", icon: "fa fa-hand-paper-o", verb: "拍桌弹骰" },
        throw: { label: "挥动投掷", icon: "fa fa-paper-plane-o", verb: "甩手掷出" }
    };

    function resolveUserId(ctx) {
        var u = ctx && typeof ctx.getUser === "function" ? ctx.getUser() : null;
        if (u && u.user_id) return String(u.user_id);
        if (window.TrpgPluginKit && typeof window.TrpgPluginKit.currentUserId === "function") {
            return window.TrpgPluginKit.currentUserId();
        }
        return "anon";
    }

    function defaultConfig() {
        return {
            enabled: false,
            shake: true,
            slap: true,
            throwGesture: true,
            sensitivity: 3, // 1（保守防误触）~ 5（高灵敏）
            cooldownMs: 1800,
            roomIdleQuickRoll: false,
            haptics: true
        };
    }

    function sanitizeConfig(raw) {
        var cfg = defaultConfig();
        if (raw && typeof raw === "object") {
            cfg.enabled = Boolean(raw.enabled);
            if (typeof raw.shake === "boolean") cfg.shake = raw.shake;
            if (typeof raw.slap === "boolean") cfg.slap = raw.slap;
            if (typeof raw.throwGesture === "boolean") cfg.throwGesture = raw.throwGesture;
            cfg.sensitivity = clamp(Number(raw.sensitivity) || 3, 1, 5);
            cfg.cooldownMs = clamp(Number(raw.cooldownMs) || 1800, 600, 10000);
            cfg.roomIdleQuickRoll = Boolean(raw.roomIdleQuickRoll);
            if (typeof raw.haptics === "boolean") cfg.haptics = raw.haptics;
        }
        return cfg;
    }

    function readConfig(userId) {
        try {
            var raw = (window.TrpgPluginKit && typeof window.TrpgPluginKit.readUserStorage === "function")
                ? window.TrpgPluginKit.readUserStorage("motion-dice", STORAGE_KEY, null, userId)
                : window.localStorage.getItem("trpg:plugin:motion-dice:u:" + (userId || "anon") + ":" + STORAGE_KEY);
            if (!raw) return defaultConfig();
            return sanitizeConfig(JSON.parse(raw));
        } catch (_err) {
            return defaultConfig();
        }
    }

    function writeConfig(cfg, userId) {
        var safe = sanitizeConfig(cfg);
        var serialized = JSON.stringify(safe);
        try {
            if (window.TrpgPluginKit && typeof window.TrpgPluginKit.writeUserStorage === "function") {
                window.TrpgPluginKit.writeUserStorage("motion-dice", STORAGE_KEY, serialized, userId);
            } else {
                window.localStorage.setItem("trpg:plugin:motion-dice:u:" + (userId || "anon") + ":" + STORAGE_KEY, serialized);
            }
        } catch (_err) {}
    }

    function clamp(v, lo, hi) {
        return Math.max(lo, Math.min(hi, v));
    }

    /** 根据 1..5 灵敏度档位计算三类手势阈值。 */
    function thresholdsFor(sensitivity) {
        var s = clamp(Number(sensitivity) || 3, 1, 5);
        // s=1 -> scale=1.35（更难触发）；s=3 -> 1.0；s=5 -> 0.68（更灵敏）
        var scale = 1.35 - (s - 1) * 0.1675;
        return {
            shakeAcc: 12.8 * scale,
            shakeCount: s >= 4 ? 2 : 3,
            shakeWindowMs: 680,
            slapZ: 5.0 * scale,
            slapMaxRot: 88,
            throwRot: 225 * scale,
            throwAcc: 9.8 * scale
        };
    }

    function mountMotionDice(ctx) {
        var userId = resolveUserId(ctx);
        var config = readConfig(userId);
        var unmounted = false;
        var composerObserver = null;
        var listening = false;
        var lastTriggerAt = 0;
        var lastIdleHintAt = 0;
        var sensorSeen = false;
        var modalOpen = false;
        var toastTimer = 0;

        // 重力低通滤波状态（兼容不输出纯线性 acceleration 的机型）
        var grav = { x: 0, y: 0, z: 9.81, init: false };
        // 摇动峰值队列
        var shakeSpikes = [];
        // 拍桌延迟确认窗口（避免刚拿起手机的瞬时 Z 轴加速度误判成拍桌）
        var pendingSlap = null;
        // 挥动防抖
        var throwCooldownUntil = 0;

        // 实时仪表数据
        var telemetry = { acc: 0, rot: 0, flat: false, lastGesture: "" };
        var meterTimer = 0;

        var diceMaidenBtn = null;
        var composerBtn = null;

        var hasMotionApi = typeof window.DeviceMotionEvent !== "undefined";
        var needsIosPermission = hasMotionApi && typeof window.DeviceMotionEvent.requestPermission === "function";

        function isSecureOk() {
            return window.isSecureContext !== false;
        }

        // 侧栏与移动端顶栏快捷按钮
        var sidebarAction = ctx.addSidebarAction({
            id: "motionDiceSidebarBtn",
            label: "体感投骰",
            icon: "fa fa-mobile",
            title: "陀螺仪体感投骰设置（摇动 / 拍桌 / 挥动）",
            onClick: function () { openModal(); }
        });

        var mobileAction = ctx.addMobileBarAction({
            id: "motionDiceMobileBtn",
            label: "体感",
            icon: "fa fa-mobile",
            title: "陀螺仪体感投骰",
            onClick: function () { openModal(); }
        });

        // 轻提示胶囊
        var toastEl = document.createElement("div");
        toastEl.className = "md-toast";
        toastEl.setAttribute("role", "status");
        toastEl.setAttribute("aria-live", "polite");
        document.body.appendChild(toastEl);

        function showToast(text) {
            toastEl.textContent = text;
            toastEl.classList.add("is-show");
            window.clearTimeout(toastTimer);
            toastTimer = window.setTimeout(function () {
                toastEl.classList.remove("is-show");
            }, 1450);
        }

        // 设置弹窗
        var backdropEl = document.createElement("div");
        backdropEl.className = "md-backdrop";
        backdropEl.id = "motionDiceModal";
        backdropEl.hidden = true;
        backdropEl.innerHTML = [
            '<div class="md-dialog" role="dialog" aria-modal="true" aria-labelledby="mdModalTitle">',
            '  <header class="md-header">',
            '    <h3 id="mdModalTitle"><i class="fa fa-mobile" aria-hidden="true"></i>陀螺仪体感投骰子</h3>',
            '    <button type="button" class="md-close" id="mdCloseBtn" aria-label="关闭"><i class="fa fa-times" aria-hidden="true"></i></button>',
            '  </header>',
            '  <div class="md-body">',
            '    <div class="md-card">',
            '      <div class="md-status-row">',
            '        <span class="md-status-badge" id="mdStatusBadge">未开启</span>',
            '        <button type="button" class="md-btn-primary" id="mdToggleBtn">开启体感监听</button>',
            '      </div>',
            '      <div class="md-warning" id="mdSecureWarn" hidden>',
            '        <strong>提示：当前为非 HTTPS 连接。</strong>现代手机浏览器（Safari / Chrome）要求通过 <code>HTTPS</code>（或 <code>localhost</code>）才能读取陀螺仪与加速度计数据。请通过 HTTPS 域名/反向代理访问以启用真机体感。',
            '      </div>',
            '      <div class="md-meter-grid" id="mdMeterGrid">',
            '        <div><div>线性加速度：<strong id="mdAccVal">0.0</strong> m/s²</div><div class="md-meter-bar"><div class="md-meter-fill" id="mdAccBar"></div></div></div>',
            '        <div><div>陀螺角速度：<strong id="mdRotVal">0</strong> °/s</div><div class="md-meter-bar"><div class="md-meter-fill" id="mdRotBar"></div></div></div>',
            '      </div>',
            '      <div style="font-size:0.72rem;opacity:0.72" id="mdPostureText">状态：等待传感器数据…</div>',
            '    </div>',
            '    <div class="md-card">',
            '      <h4 class="md-card-title">触发手势</h4>',
            '      <label class="md-row"><span><strong>摇动手机</strong><small>握持手机快速来回摇晃 2–3 次</small></span><input type="checkbox" id="mdShakeChk"></label>',
            '      <label class="md-row"><span><strong>拍动桌面</strong><small>手机平放桌面，轻拍桌面让骰子弹起</small></span><input type="checkbox" id="mdSlapChk"></label>',
            '      <label class="md-row"><span><strong>挥动投掷</strong><small>模拟掷骰手势向前甩动手腕（带方向与力度）</small></span><input type="checkbox" id="mdThrowChk"></label>',
            '    </div>',
            '    <div class="md-card">',
            '      <h4 class="md-card-title">灵敏度与防误触</h4>',
            '      <label class="md-row"><span>灵敏度</span><input type="range" id="mdSensInput" min="1" max="5" step="1"><strong id="mdSensVal" style="min-width:2.6em;text-align:right">3/5</strong></label>',
            '      <label class="md-row"><span>冷却时间</span><input type="range" id="mdCoolInput" min="800" max="4000" step="200"><strong id="mdCoolVal" style="min-width:2.6em;text-align:right">1.8s</strong></label>',
            '      <label class="md-row"><span><strong>房间空闲快速掷骰</strong><small>在房间内无待投掷请求时，手势直接掷默认骰（关闭可防误触）</small></span><input type="checkbox" id="mdIdleChk"></label>',
            '      <label class="md-row"><span>触发震动反馈</span><input type="checkbox" id="mdHapticChk"></label>',
            '    </div>',
            '    <div class="md-card">',
            '      <h4 class="md-card-title">动作测试（电脑/手机均可试掷）</h4>',
            '      <div class="md-sim-row">',
            '        <button type="button" class="md-btn-secondary" data-md-sim="shake"><i class="fa fa-mobile" aria-hidden="true"></i> 模拟摇动</button>',
            '        <button type="button" class="md-btn-secondary" data-md-sim="slap"><i class="fa fa-hand-paper-o" aria-hidden="true"></i> 模拟拍桌</button>',
            '        <button type="button" class="md-btn-secondary" data-md-sim="throw"><i class="fa fa-paper-plane-o" aria-hidden="true"></i> 模拟投掷</button>',
            '      </div>',
            '    </div>',
            '  </div>',
            '</div>'
        ].join("\n");
        document.body.appendChild(backdropEl);

        var statusBadge = backdropEl.querySelector("#mdStatusBadge");
        var toggleBtn = backdropEl.querySelector("#mdToggleBtn");
        var secureWarn = backdropEl.querySelector("#mdSecureWarn");
        var accValEl = backdropEl.querySelector("#mdAccVal");
        var rotValEl = backdropEl.querySelector("#mdRotVal");
        var accBarEl = backdropEl.querySelector("#mdAccBar");
        var rotBarEl = backdropEl.querySelector("#mdRotBar");
        var postureEl = backdropEl.querySelector("#mdPostureText");
        var shakeChk = backdropEl.querySelector("#mdShakeChk");
        var slapChk = backdropEl.querySelector("#mdSlapChk");
        var throwChk = backdropEl.querySelector("#mdThrowChk");
        var sensInput = backdropEl.querySelector("#mdSensInput");
        var sensValEl = backdropEl.querySelector("#mdSensVal");
        var coolInput = backdropEl.querySelector("#mdCoolInput");
        var coolValEl = backdropEl.querySelector("#mdCoolVal");
        var idleChk = backdropEl.querySelector("#mdIdleChk");
        var hapticChk = backdropEl.querySelector("#mdHapticChk");

        function syncButtons() {
            if (sidebarAction) {
                sidebarAction.setActive(listening);
                sidebarAction.setLabel(listening ? "体感投骰 · 开" : "体感投骰");
            }
            if (mobileAction) {
                mobileAction.setActive(listening);
            }
            if (composerBtn) {
                composerBtn.classList.toggle("is-armed", listening);
                composerBtn.setAttribute("aria-pressed", listening ? "true" : "false");
                composerBtn.title = listening
                    ? "陀螺仪体感投骰：监听中（点击设置/关闭）"
                    : "陀螺仪体感投骰：未开启（点击开启）";
            }
            if (diceMaidenBtn) {
                diceMaidenBtn.classList.toggle("is-active", listening);
                diceMaidenBtn.setAttribute("aria-pressed", listening ? "true" : "false");
                diceMaidenBtn.innerHTML = listening
                    ? '<span class="md-dot-live" aria-hidden="true"></span><i class="fa fa-mobile" aria-hidden="true"></i><span class="dm-btn-label">体感开</span>'
                    : '<i class="fa fa-mobile" aria-hidden="true"></i><span class="dm-btn-label">体感</span>';
            }
        }

        function syncModalUi() {
            shakeChk.checked = Boolean(config.shake);
            slapChk.checked = Boolean(config.slap);
            throwChk.checked = Boolean(config.throwGesture);
            sensInput.value = String(config.sensitivity);
            sensValEl.textContent = config.sensitivity + "/5";
            coolInput.value = String(config.cooldownMs);
            coolValEl.textContent = (config.cooldownMs / 1000).toFixed(1) + "s";
            idleChk.checked = Boolean(config.roomIdleQuickRoll);
            hapticChk.checked = Boolean(config.haptics);

            secureWarn.hidden = isSecureOk();

            statusBadge.className = "md-status-badge";
            if (!hasMotionApi) {
                statusBadge.classList.add("is-warn");
                statusBadge.textContent = "当前浏览器不支持运动传感器";
                toggleBtn.textContent = "不可用";
                toggleBtn.disabled = true;
            } else if (!isSecureOk()) {
                statusBadge.classList.add("is-warn");
                statusBadge.textContent = listening ? "已监听（非 HTTPS 可能无数据）" : "需要 HTTPS 安全连接";
                toggleBtn.textContent = listening ? "关闭体感监听" : "尝试开启";
                toggleBtn.disabled = false;
            } else if (listening) {
                statusBadge.classList.add("is-active");
                statusBadge.innerHTML = '<span class="md-dot-live" aria-hidden="true"></span>监听中（房间 &amp; 骰娘通用）';
                toggleBtn.textContent = "关闭体感监听";
                toggleBtn.disabled = false;
            } else {
                statusBadge.textContent = needsIosPermission ? "未开启（开启时需授权）" : "未开启";
                toggleBtn.textContent = needsIosPermission ? "授权并开启" : "开启体感监听";
                toggleBtn.disabled = false;
            }
            syncButtons();
        }

        function updateMeterDom() {
            if (!modalOpen) return;
            accValEl.textContent = telemetry.acc.toFixed(1);
            rotValEl.textContent = String(Math.round(telemetry.rot));
            accBarEl.style.width = clamp((telemetry.acc / 22) * 100, 0, 100).toFixed(0) + "%";
            rotBarEl.style.width = clamp((telemetry.rot / 360) * 100, 0, 100).toFixed(0) + "%";
            if (!listening) {
                postureEl.textContent = "状态：未开启监听（可用下方按钮在桌面端模拟测试）";
            } else if (!sensorSeen) {
                postureEl.textContent = isSecureOk()
                    ? "状态：已监听，等待手机传感器回报（电脑通常无陀螺仪）…"
                    : "状态：非 HTTPS 页面，浏览器可能已屏蔽传感器回报。";
            } else {
                var pos = telemetry.flat ? "平放桌面（可拍桌弹骰）" : "手持状态（可摇动 / 挥动投掷）";
                postureEl.textContent = "姿态：" + pos + (telemetry.lastGesture ? (" · 上次：" + telemetry.lastGesture) : "");
            }
        }

        function attachComposerButton() {
            if (composerBtn && composerBtn.isConnected) return;
            var group = document.querySelector("#chatComposer .input-group");
            if (!group) return;
            var btn = document.createElement("button");
            btn.type = "button";
            btn.className = "btn btn-outline-secondary motion-dice-composer-btn";
            btn.id = "motionDiceComposerBtn";
            btn.setAttribute("aria-label", "陀螺仪体感投骰");
            btn.innerHTML = '<i class="fa fa-mobile" aria-hidden="true"></i>';
            btn.addEventListener("click", function () { openModal(); });
            var anchor = document.getElementById("homeRoomVoiceToggle") || document.getElementById("sendButton");
            if (anchor && anchor.parentElement === group) {
                group.insertBefore(btn, anchor);
            } else {
                group.appendChild(btn);
            }
            composerBtn = btn;
            syncButtons();
        }

        function attachDiceMaidenButton() {
            var slot = (window.TrpgDiceMaiden && typeof window.TrpgDiceMaiden.getMotionSlot === "function")
                ? window.TrpgDiceMaiden.getMotionSlot()
                : document.getElementById("diceMaidenMotionSlot");
            if (!slot) return;
            if (diceMaidenBtn && diceMaidenBtn.parentElement === slot) {
                syncButtons();
                return;
            }
            if (diceMaidenBtn && diceMaidenBtn.isConnected) diceMaidenBtn.remove();
            var btn = document.createElement("button");
            btn.type = "button";
            btn.className = "dm-pill-btn dm-keep-label";
            btn.id = "motionDiceTableBtn";
            btn.title = "陀螺仪体感投骰（摇动 / 拍桌 / 挥动）";
            btn.addEventListener("click", function () { openModal(); });
            slot.appendChild(btn);
            diceMaidenBtn = btn;
            syncButtons();
        }

        function dispatchGestureRoll(kind, impulse) {
            var now = performance.now();
            var cooldown = clamp(Number(config.cooldownMs) || 1800, 600, 10000);
            if (impulse && impulse.simulated) {
                if (now - lastTriggerAt < 400) return false;
            } else if (now - lastTriggerAt < cooldown) {
                return false;
            }
            var meta = GESTURE_META[kind] || GESTURE_META.shake;
            var dm = window.TrpgDiceMaiden;

            // 1. 优先响应骰娘模式（开启时主界面仅显示骰桌）
            if (dm && typeof dm.isActive === "function" && dm.isActive()) {
                if (typeof dm.isRolling === "function" && dm.isRolling()) return false;
                lastTriggerAt = now;
                telemetry.lastGesture = meta.label;
                if (config.haptics && navigator.vibrate) {
                    try { navigator.vibrate(kind === "slap" ? [25, 30, 15] : 22); } catch (_err) {}
                }
                showToast(meta.label + " · " + meta.verb);
                dm.roll({
                    kind: kind,
                    power: clamp(Number(impulse && impulse.power) || 1.25, 0.75, 2.2),
                    x: clamp(Number(impulse && impulse.x) || 0, -1.2, 1.2),
                    z: clamp(Number(impulse && impulse.z) || 0, -1.2, 1.2),
                    torque: clamp(Number(impulse && impulse.torque) || (kind === "shake" ? 36 : 28), 16, 46)
                });
                return true;
            }

            // 2. 跑团房间模式（复用 TrpgDiceTable）
            var room = ctx.getRoom();
            var table = window.TrpgDiceTable;
            if (!room || !room.id || !table) {
                if (impulse && impulse.simulated) {
                    ctx.notify("请先进入一个房间或开启「骰娘模式」后再测试投骰。", "info");
                }
                return false;
            }
            if (typeof table.isRolling === "function" && table.isRolling()) return false;

            var hasPending = typeof table.hasPendingTargetRoll === "function"
                ? table.hasPendingTargetRoll()
                : Boolean(document.getElementById("diceRollButton") && !document.getElementById("diceRollButton").hidden);

            if (hasPending) {
                lastTriggerAt = now;
                telemetry.lastGesture = meta.label;
                if (config.haptics && navigator.vibrate) {
                    try { navigator.vibrate(24); } catch (_err) {}
                }
                showToast(meta.label + " · 触发房间投掷");
                table.handleRollCommand("roll");
                return true;
            }

            if (config.roomIdleQuickRoll || (impulse && impulse.simulated)) {
                lastTriggerAt = now;
                telemetry.lastGesture = meta.label;
                if (config.haptics && navigator.vibrate) {
                    try { navigator.vibrate(18); } catch (_err) {}
                }
                var exprPromise = typeof table.defaultExpression === "function"
                    ? table.defaultExpression()
                    : Promise.resolve("1d100");
                exprPromise.then(function (expr) {
                    showToast(meta.label + " · 快速投掷 " + String(expr || "1d100").toUpperCase());
                    table.handleDiceTableCommand(expr || "1d100");
                });
                return true;
            }

            if (now - lastIdleHintAt > 6000) {
                lastIdleHintAt = now;
                showToast("检测到" + meta.label + "（当前无待投掷请求）");
            }
            return false;
        }

        function handleDeviceMotion(event) {
            if (!listening || document.visibilityState === "hidden") return;
            var now = performance.now();
            var accG = event.accelerationIncludingGravity;
            var accLin = event.acceleration;
            var rot = event.rotationRate;

            var gx = accG && typeof accG.x === "number" ? accG.x : null;
            var gy = accG && typeof accG.y === "number" ? accG.y : null;
            var gz = accG && typeof accG.z === "number" ? accG.z : null;

            if (gx !== null && gy !== null && gz !== null) {
                sensorSeen = true;
                if (!grav.init) {
                    grav.x = gx;
                    grav.y = gy;
                    grav.z = gz;
                    grav.init = true;
                } else {
                    var alpha = 0.84;
                    grav.x = alpha * grav.x + (1 - alpha) * gx;
                    grav.y = alpha * grav.y + (1 - alpha) * gy;
                    grav.z = alpha * grav.z + (1 - alpha) * gz;
                }
            }

            var ax = 0, ay = 0, az = 0;
            if (accLin && typeof accLin.x === "number" && (accLin.x !== 0 || accLin.y !== 0 || accLin.z !== 0)) {
                sensorSeen = true;
                ax = accLin.x || 0;
                ay = accLin.y || 0;
                az = accLin.z || 0;
            } else if (gx !== null && gy !== null && gz !== null) {
                ax = gx - grav.x;
                ay = gy - grav.y;
                az = gz - grav.z;
            } else {
                return;
            }

            var rA = rot && typeof rot.alpha === "number" ? rot.alpha : 0;
            var rB = rot && typeof rot.beta === "number" ? rot.beta : 0;
            var rG = rot && typeof rot.gamma === "number" ? rot.gamma : 0;
            if (rot && (rA !== 0 || rB !== 0 || rG !== 0)) sensorSeen = true;

            var linMag = Math.sqrt(ax * ax + ay * ay + az * az);
            var rotMag = Math.sqrt(rA * rA + rB * rB + rG * rG);
            var horizG = Math.hypot(grav.x, grav.y);
            var isFlat = grav.init && Math.abs(grav.z) >= 7.4 && horizG <= 4.8;

            telemetry.acc = linMag;
            telemetry.rot = rotMag;
            telemetry.flat = isFlat;

            if (now - lastTriggerAt < config.cooldownMs) {
                pendingSlap = null;
                return;
            }

            var th = thresholdsFor(config.sensitivity);

            // ② 拍动桌面确认：延迟 75ms 确认期间没有被拿起/大幅翻转；超时 450ms 丢弃过期采样
            if (pendingSlap) {
                if (now - pendingSlap.at > 450) {
                    pendingSlap = null;
                } else {
                    pendingSlap.maxRot = Math.max(pendingSlap.maxRot, rotMag);
                    pendingSlap.peakZ = Math.max(pendingSlap.peakZ, Math.abs(az));
                    if (now - pendingSlap.at >= 75) {
                        var okSlap = pendingSlap.maxRot < th.slapMaxRot * 1.15 && isFlat;
                        var peakZ = pendingSlap.peakZ;
                        var sx = pendingSlap.x;
                        var sz = pendingSlap.z;
                        pendingSlap = null;
                        if (okSlap) {
                            shakeSpikes.length = 0;
                            dispatchGestureRoll("slap", {
                                power: clamp(peakZ / 6.0, 0.85, 1.9),
                                x: clamp(sx / 8, -0.6, 0.6),
                                z: clamp(-sz / 8, -0.6, 0.6),
                                torque: 26
                            });
                            return;
                        }
                    }
                }
            }

            // ② 拍动桌面起测（手机平放 + 垂直 Z 轴尖锐冲击 + 低旋转）
            if (config.slap && !pendingSlap && isFlat && Math.abs(az) >= th.slapZ && rotMag < th.slapMaxRot) {
                var horizLin = Math.hypot(ax, ay);
                if (Math.abs(az) >= horizLin * 1.25) {
                    pendingSlap = { at: now, peakZ: Math.abs(az), maxRot: rotMag, x: ax, z: ay };
                }
            }

            // ① 摇动手机（短时间多次反向或间隔加速度尖峰）
            if (config.shake && linMag >= th.shakeAcc) {
                while (shakeSpikes.length && now - shakeSpikes[0].at > th.shakeWindowMs) {
                    shakeSpikes.shift();
                }
                var prev = shakeSpikes[shakeSpikes.length - 1];
                var reversed = !prev || (ax * prev.x + ay * prev.y + az * prev.z) < 0;
                if (!prev || (now - prev.at >= 90 && (reversed || now - prev.at >= 170))) {
                    shakeSpikes.push({ at: now, x: ax, y: ay, z: az, mag: linMag });
                }
                if (shakeSpikes.length >= th.shakeCount) {
                    var maxMag = shakeSpikes.reduce(function (m, s) { return Math.max(m, s.mag); }, linMag);
                    shakeSpikes.length = 0;
                    pendingSlap = null;
                    dispatchGestureRoll("shake", {
                        power: clamp(maxMag / 14.5, 0.95, 2.1),
                        x: clamp(ax / 14, -1, 1),
                        z: clamp(-ay / 14, -1, 1),
                        torque: clamp(24 + maxMag * 1.1, 26, 46)
                    });
                    return;
                }
            } else if (shakeSpikes.length && now - shakeSpikes[shakeSpikes.length - 1].at > th.shakeWindowMs) {
                shakeSpikes.length = 0;
            }

            // ③ 挥动投掷（单次明显甩腕角速度 + 线性冲量，非平放态）
            if (config.throwGesture && !isFlat && now >= throwCooldownUntil && rotMag >= th.throwRot && linMag >= th.throwAcc) {
                if (shakeSpikes.length <= 1) {
                    throwCooldownUntil = now + 500;
                    shakeSpikes.length = 0;
                    pendingSlap = null;
                    dispatchGestureRoll("throw", {
                        power: clamp((rotMag / 260 + linMag / 14) * 0.65, 0.95, 2.2),
                        x: clamp((ax + rG * 0.025) / 10, -1.2, 1.2),
                        z: clamp((-ay - rB * 0.025) / 10, -1.2, 1.2) || -1,
                        torque: clamp(24 + rotMag * 0.06, 24, 44)
                    });
                }
            }
        }

        function startListening() {
            if (unmounted || listening || !hasMotionApi) return;
            listening = true;
            sensorSeen = false;
            grav.init = false;
            shakeSpikes.length = 0;
            pendingSlap = null;
            window.addEventListener("devicemotion", handleDeviceMotion, true);
            config.enabled = true;
            writeConfig(config, userId);
            syncModalUi();
        }

        function stopListening(save) {
            if (listening) {
                window.removeEventListener("devicemotion", handleDeviceMotion, true);
                listening = false;
            }
            pendingSlap = null;
            shakeSpikes.length = 0;
            if (save !== false) {
                config.enabled = false;
                writeConfig(config, userId);
            }
            syncModalUi();
        }

        function enableWithPermission() {
            if (unmounted) return Promise.resolve(false);
            if (!hasMotionApi) {
                ctx.notify("当前浏览器不支持陀螺仪 / 运动传感器 API。", "warning");
                return Promise.resolve(false);
            }
            if (needsIosPermission) {
                return window.DeviceMotionEvent.requestPermission()
                    .then(function (state) {
                        if (unmounted) return false;
                        if (state === "granted") {
                            startListening();
                            ctx.notify("已开启陀螺仪体感投骰！", "success");
                            return true;
                        }
                        ctx.notify("未授予运动与方向权限，无法使用体感投骰。", "warning");
                        return false;
                    })
                    .catch(function (err) {
                        if (unmounted) return false;
                        var msg = err && err.message ? err.message : "请确保使用 HTTPS 并在点击按钮时授权";
                        ctx.notify("传感器权限请求失败：" + msg, "error");
                        return false;
                    });
            }
            startListening();
            if (!isSecureOk()) {
                ctx.notify("已尝试开启监听，但非 HTTPS 下手机浏览器通常会屏蔽传感器。", "warning");
            } else {
                ctx.notify("已开启陀螺仪体感投骰（摇动 / 拍桌 / 挥动）", "success");
            }
            return Promise.resolve(true);
        }

        function openModal() {
            modalOpen = true;
            backdropEl.hidden = false;
            syncModalUi();
            updateMeterDom();
            window.clearInterval(meterTimer);
            meterTimer = window.setInterval(updateMeterDom, 120);
        }

        function closeModal() {
            modalOpen = false;
            backdropEl.hidden = true;
            window.clearInterval(meterTimer);
            meterTimer = 0;
        }

        // 弹窗事件
        backdropEl.addEventListener("click", function (ev) {
            if (ev.target === backdropEl) closeModal();
        });
        backdropEl.querySelector("#mdCloseBtn").addEventListener("click", closeModal);
        toggleBtn.addEventListener("click", function () {
            if (listening) {
                stopListening(true);
                ctx.notify("已关闭陀螺仪体感投骰", "info");
            } else {
                enableWithPermission();
            }
        });

        shakeChk.addEventListener("change", function () { config.shake = shakeChk.checked; writeConfig(config, userId); });
        slapChk.addEventListener("change", function () { config.slap = slapChk.checked; writeConfig(config, userId); });
        throwChk.addEventListener("change", function () { config.throwGesture = throwChk.checked; writeConfig(config, userId); });
        idleChk.addEventListener("change", function () { config.roomIdleQuickRoll = idleChk.checked; writeConfig(config, userId); });
        hapticChk.addEventListener("change", function () { config.haptics = hapticChk.checked; writeConfig(config, userId); });
        sensInput.addEventListener("input", function () {
            config.sensitivity = clamp(parseInt(sensInput.value, 10) || 3, 1, 5);
            sensValEl.textContent = config.sensitivity + "/5";
            writeConfig(config, userId);
        });
        coolInput.addEventListener("input", function () {
            config.cooldownMs = clamp(parseInt(coolInput.value, 10) || 1800, 600, 4000);
            coolValEl.textContent = (config.cooldownMs / 1000).toFixed(1) + "s";
            writeConfig(config, userId);
        });

        backdropEl.querySelectorAll("[data-md-sim]").forEach(function (btn) {
            btn.addEventListener("click", function () {
                var kind = btn.getAttribute("data-md-sim") || "shake";
                closeModal();
                var sample = kind === "throw"
                    ? { power: 1.45, x: (Math.random() - 0.5) * 0.9, z: -1.0, torque: 34, simulated: true }
                    : (kind === "slap"
                        ? { power: 1.3, x: (Math.random() - 0.5) * 0.4, z: (Math.random() - 0.5) * 0.4, torque: 28, simulated: true }
                        : { power: 1.4, x: 0.2, z: -0.2, torque: 40, simulated: true });
                dispatchGestureRoll(kind, sample);
            });
        });

        function onKeyDown(ev) {
            if (modalOpen && ev.key === "Escape") closeModal();
        }
        window.addEventListener("keydown", onKeyDown);

        function onDiceMaidenState() {
            attachDiceMaidenButton();
        }
        window.addEventListener("trpg:dice-maiden-state", onDiceMaidenState);

        attachComposerButton();
        if (!(composerBtn && composerBtn.isConnected) && typeof MutationObserver === "function" && document.body) {
            composerObserver = new MutationObserver(function () {
                if (unmounted) return;
                attachComposerButton();
                if (composerBtn && composerBtn.isConnected && composerObserver) {
                    composerObserver.disconnect();
                    composerObserver = null;
                }
            });
            composerObserver.observe(document.body, { childList: true, subtree: true });
        }
        attachDiceMaidenButton();

        // 若上次已开启且不需要 iOS 手势弹窗授权，则静默恢复监听
        if (config.enabled && hasMotionApi && !needsIosPermission && isSecureOk()) {
            startListening();
        } else {
            syncButtons();
        }

        window.TrpgMotionDice = {
            isEnabled: function () { return listening; },
            enable: enableWithPermission,
            disable: function () { stopListening(true); },
            openSettings: openModal,
            closeSettings: closeModal,
            simulate: function (kind) {
                return dispatchGestureRoll(kind || "shake", { power: 1.35, x: 0.2, z: -0.9, simulated: true });
            }
        };

        return {
            unmount: function () {
                unmounted = true;
                if (composerObserver) {
                    composerObserver.disconnect();
                    composerObserver = null;
                }
                stopListening(false);
                closeModal();
                window.clearTimeout(toastTimer);
                window.removeEventListener("keydown", onKeyDown);
                window.removeEventListener("trpg:dice-maiden-state", onDiceMaidenState);
                if (composerBtn && composerBtn.isConnected) composerBtn.remove();
                if (diceMaidenBtn && diceMaidenBtn.isConnected) diceMaidenBtn.remove();
                if (backdropEl.isConnected) backdropEl.remove();
                if (toastEl.isConnected) toastEl.remove();
                delete window.TrpgMotionDice;
            }
        };
    }

    window.TrpgAppPlugins = window.TrpgAppPlugins || {};
    window.TrpgAppPlugins["motion-dice"] = { mountMotionDice: mountMotionDice };
})();
