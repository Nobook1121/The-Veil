/* D&D 5e 类 FVTT 战斗自动化 HUD、反应中断横幅、AI DM 联动与画布沉浸层。
 *
 * 与核心与 dnd5e 插件完全解耦：只通过公开 REST 端点
 * ``/api/plugins/dnd5e/rooms/<id>/combat/{options,action,policy}`` 与
 * Socket.IO 事件（``combat_updated`` / ``workflow_updated``）交互。
 * 音效/VFX、AoE 范围瞄准与面板渲染已拆至同目录 dnd5e-combat-{fx,aoe,render}.js。
 */
(function () {
    "use strict";

    var Fx = window.TrpgDnd5eCombatFx || {};
    var Aoe = window.TrpgDnd5eCombatAoe || {};
    var Render = window.TrpgDnd5eCombatRender || {};

    var SFX_STORAGE_KEY = Fx.SFX_STORAGE_KEY;
    var AI_AUTO_STORAGE_KEY = Fx.AI_AUTO_STORAGE_KEY;
    var readBoolPref = Fx.readBoolPref;
    var writeBoolPref = Fx.writeBoolPref;
    var apiCall = Fx.apiCall;
    var newRequestId = Fx.newRequestId;
    var playSfx = Fx.playSfx;
    var sendPromptToAiDm = Fx.sendPromptToAiDm;
    var normalizeAoeShape = Aoe.normalizeAoeShape;

    function mount(opts) {
        var roomId = String(opts.roomId || "");
        var root = opts.root;
        var stageHost = opts.stageHost || root;
        var isDm = Boolean(opts.isDm);
        var notify = typeof opts.notify === "function" ? opts.notify : function () {};
        var anchorForName = typeof opts.anchorForName === "function" ? opts.anchorForName : function () { return null; };
        var cellFromScreen = typeof opts.cellFromScreen === "function" ? opts.cellFromScreen : null;
        var cellCenterToScreen = typeof opts.cellCenterToScreen === "function" ? opts.cellCenterToScreen : null;
        var pixelsPerCell = typeof opts.pixelsPerCell === "function" ? opts.pixelsPerCell : function () { return 48; };
        var onOptionsChanged = typeof opts.onOptionsChanged === "function" ? opts.onOptionsChanged : function () {};

        var destroyed = false;
        var busy = false;
        var refreshSeq = 0;
        var actionSeq = 0;
        var vfxTimers = [];
        var lastAoeBarKey = "";
        var state = null;
        var activeTab = "weapons";
        var selectedTarget = "";
        var rollMode = "normal"; // normal | adv | dis
        var modFlanking = false;
        var modCover = "none";
        var modSneak = false;
        var modReckless = false;
        var modSmite = 0;
        var modUseInsp = false;
        var collapsed = false;
        var sfxEnabled = readBoolPref(SFX_STORAGE_KEY, true);
        var aiAutoEnabled = readBoolPref(AI_AUTO_STORAGE_KEY, true);
        var lastTurnKey = "";
        var lastEventKey = "";
        var lastHandoffPrompt = "";
        var seenFlowIds = Object.create(null);
        var dismissedOaKeys = Object.create(null);
        var spellSlotChoice = Object.create(null);
        // 客户端 AoE 范围法术预览/瞄准状态（玩家与 DM 均可用，不写入 DM 专属持久模板接口）
        var aoeAim = null; // { spellId, spellName, slotLevel, shape, sizeFt, angleDeg, originCell, screenPt, locked, isSecondary, excluded, included }

        function scheduleVfx(fn, ms) {
            if (destroyed) return 0;
            var id = window.setTimeout(function () {
                var idx = vfxTimers.indexOf(id);
                if (idx >= 0) vfxTimers.splice(idx, 1);
                if (!destroyed) fn();
            }, ms);
            vfxTimers.push(id);
            return id;
        }

        // DOM 容器
        var stripEl = document.createElement("div");
        stripEl.className = "vtt-chud-strip";
        stripEl.hidden = true;

        var interruptsEl = document.createElement("div");
        interruptsEl.className = "vtt-chud-interrupts";

        var dockEl = document.createElement("div");
        dockEl.className = "vtt-chud-dock";
        dockEl.hidden = true;

        var reticleEl = document.createElement("div");
        reticleEl.className = "vtt-chud-reticle";
        reticleEl.hidden = true;

        var aoeCaptureEl = document.createElement("div");
        aoeCaptureEl.className = "vtt-chud-aoe-capture";
        aoeCaptureEl.hidden = true;

        var aoeBarEl = document.createElement("div");
        aoeBarEl.className = "vtt-chud-aoe-bar";
        aoeBarEl.hidden = true;

        var svgEl = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        svgEl.setAttribute("class", "vtt-chud-vfx-svg");

        var aoeSvgGroup = document.createElementNS("http://www.w3.org/2000/svg", "g");
        aoeSvgGroup.setAttribute("class", "vtt-chud-aoe-group");
        svgEl.appendChild(aoeSvgGroup);

        root.appendChild(aoeCaptureEl);
        root.appendChild(svgEl);
        root.appendChild(reticleEl);
        root.appendChild(stripEl);
        root.appendChild(interruptsEl);
        root.appendChild(aoeBarEl);
        root.appendChild(dockEl);

        function baseUrl(suffix) {
            return Fx.DND_API_PREFIX + encodeURIComponent(roomId) + suffix;
        }

        function updateReticle() {
            if (destroyed || !state || !state.active || !selectedTarget) {
                reticleEl.hidden = true;
                return;
            }
            var pt = anchorForName(selectedTarget);
            if (!pt || pt.x == null || pt.y == null) {
                reticleEl.hidden = true;
                return;
            }
            reticleEl.hidden = false;
            reticleEl.style.left = Math.round(pt.x) + "px";
            reticleEl.style.top = Math.round(pt.y) + "px";
        }


        var vfx = Fx.createVfxLayer({
            root: root,
            stageHost: stageHost,
            svgEl: svgEl,
            anchorForName: anchorForName,
            scheduleVfx: scheduleVfx,
            isSfxEnabled: function () { return sfxEnabled; },
            getLastEventKey: function () { return lastEventKey; },
            setLastEventKey: function (v) { lastEventKey = v; }
        });
        var centerFallback = vfx.centerFallback;
        var showTurnToast = vfx.showTurnToast;
        var playCombatEventVfx = vfx.playCombatEventVfx;

        var aoe = Aoe.createAoeController({
            aoeSvgGroup: aoeSvgGroup,
            aoeCaptureEl: aoeCaptureEl,
            aoeBarEl: aoeBarEl,
            anchorForName: anchorForName,
            cellFromScreen: cellFromScreen,
            cellCenterToScreen: cellCenterToScreen,
            pixelsPerCell: pixelsPerCell,
            centerFallback: centerFallback,
            isDestroyed: function () { return destroyed; },
            isBusy: function () { return busy; },
            getState: function () { return state; },
            getSelectedTarget: function () { return selectedTarget; },
            getAoeAim: function () { return aoeAim; },
            setAoeAim: function (v) { aoeAim = v; },
            getLastAoeBarKey: function () { return lastAoeBarKey; },
            setLastAoeBarKey: function (v) { lastAoeBarKey = v; }
        });
        var computeAoeHits = aoe.computeAoeHits;
        var renderAoeOverlay = aoe.renderAoeOverlay;
        var startAoeAim = aoe.startAoeAim;
        var cancelAoeAim = aoe.cancelAoeAim;

        function renderCtx() {
            return {
                state: state,
                busy: busy,
                selectedTarget: selectedTarget,
                dismissedOaKeys: dismissedOaKeys,
                activeTab: activeTab,
                spellSlotChoice: spellSlotChoice,
                collapsed: collapsed,
                sfxEnabled: sfxEnabled,
                aiAutoEnabled: aiAutoEnabled,
                lastHandoffPrompt: lastHandoffPrompt,
                rollMode: rollMode,
                modFlanking: modFlanking,
                modCover: modCover,
                modSneak: modSneak,
                modReckless: modReckless,
                modSmite: modSmite,
                modUseInsp: modUseInsp,
                stripEl: stripEl,
                interruptsEl: interruptsEl,
                dockEl: dockEl
            };
        }

        function renderStrip() { Render.renderStrip(renderCtx()); }
        function renderInterrupts() { Render.renderInterrupts(renderCtx()); }
        function renderDock() { Render.renderDock(renderCtx()); }

        function ensureDefaultTarget(data) {
            var targets = (data && data.targets) || [];
            if (!targets.length) {
                selectedTarget = "";
                return;
            }
            var exists = targets.some(function (t) {
                return t.name === selectedTarget && !t.dead;
            });
            if (exists) return;
            var actorName = data.actor && data.actor.name;
            var actorRow = targets.find(function (t) { return t.name === actorName; });
            var actorSide = actorRow ? actorRow.side : "player";
            var enemy = targets.find(function (t) {
                return !t.dead && !t.is_self && t.side !== actorSide;
            });
            var fallback = targets.find(function (t) { return !t.dead && !t.is_self; });
            selectedTarget = (enemy && enemy.name) || (fallback && fallback.name) || "";
        }


        function renderAll() {
            if (destroyed) return;
            renderStrip();
            renderInterrupts();
            renderDock();
            updateReticle();
            renderAoeOverlay();
        }

        function applyOptions(data, optsArg) {
            if (destroyed || !data) return;
            var silent = Boolean(optsArg && optsArg.silent);
            state = data;
            ensureDefaultTarget(data);
            if (data.active && data.current) {
                var tKey = String(data.round || 1) + ":" + String(data.turn || 0) + ":" + String(data.current);
                if (lastTurnKey && tKey !== lastTurnKey && !silent) {
                    var curRow = (data.order || []).find(function (r) { return r.is_current; });
                    showTurnToast(data.round || 1, data.current, Boolean(curRow && !curRow.is_player), Boolean(curRow && curRow.is_self));
                }
                lastTurnKey = tKey;
            } else {
                lastTurnKey = "";
            }
            // 检测新打开的反应/豁免中断窗口并播放提醒音
            (data.pending_workflows || []).forEach(function (f) {
                var fid = String(f.id || "");
                if (fid && !seenFlowIds[fid]) {
                    seenFlowIds[fid] = true;
                    if (!silent && (f.steps || []).length) {
                        playSfx("reaction_alert", sfxEnabled);
                    }
                }
            });
            if (data.last_event && !silent) {
                playCombatEventVfx(data.last_event);
            }
            renderAll();
            onOptionsChanged(data);
        }

        function refresh(silent) {
            if (destroyed || !roomId) return Promise.resolve(null);
            var seq = ++refreshSeq;
            return apiCall("GET", baseUrl("/combat/options")).then(function (resp) {
                if (destroyed || seq !== refreshSeq || !resp || !resp.success || !resp.data) return null;
                applyOptions(resp.data, { silent: silent });
                return resp.data;
            }).catch(function () { return null; });
        }

        function execAction(payload) {
            if (destroyed || busy) return Promise.resolve(null);
            var seq = ++actionSeq;
            busy = true;
            renderAll();
            var body = Object.assign({ request_id: newRequestId(payload.kind || "act") }, payload);
            return apiCall("POST", baseUrl("/combat/action"), body).then(function (resp) {
                if (seq === actionSeq) busy = false;
                if (destroyed) return null;
                if (!resp || !resp.success) {
                    notify((resp && resp.message) || "战斗动作执行失败。", "error");
                    renderAll();
                    return null;
                }
                var data = resp.data || {};
                if (data.options) {
                    applyOptions(data.options, { silent: false });
                } else {
                    void refresh(false);
                }
                // 一次性修饰符复位
                rollMode = "normal";
                modSneak = false;
                modReckless = false;
                modSmite = 0;
                modUseInsp = false;
                renderDock();
                var handoff = data.ai_dm_handoff;
                if (handoff && handoff.prompt) {
                    lastHandoffPrompt = String(handoff.prompt);
                    renderDock();
                    if (aiAutoEnabled && handoff.auto_narrate) {
                        sendPromptToAiDm(lastHandoffPrompt, notify, roomId);
                    }
                }
                return data;
            }).catch(function (err) {
                if (seq === actionSeq) busy = false;
                if (destroyed) return null;
                notify("网络异常：" + String((err && err.message) || err), "error");
                renderAll();
                return null;
            });
        }

        /* ---------------- DOM 事件委托 ---------------- */
        stripEl.addEventListener("click", function (ev) {
            var targetBtn = ev.target.closest("[data-chud-select-target]");
            if (targetBtn) {
                selectedTarget = targetBtn.getAttribute("data-chud-select-target") || "";
                renderAll();
                return;
            }
            var cmdBtn = ev.target.closest("[data-chud-cmd]");
            if (!cmdBtn) return;
            var cmd = cmdBtn.getAttribute("data-chud-cmd");
            if (cmd === "end_turn" || cmd === "next_turn") {
                void execAction({ kind: cmd });
            } else if (cmd === "end_combat") {
                if (window.confirm("确定要结束当前战斗吗？")) {
                    void execAction({ kind: "end_combat" });
                }
            } else if (cmd === "ai_npc_turn" && state && state.current) {
                var p = "[战桌已结算] 现在是第 " + (state.round || 1) + " 轮，轮到 NPC/怪物【" + state.current +
                    "】行动。请结合【5e 战况简报】与怪物特性，调用战斗/战术工具执行它的战术回合并做电影化描写，完成后推进回合。";
                sendPromptToAiDm(p, notify, roomId);
            }
        });

        stripEl.addEventListener("change", function (ev) {
            var sel = ev.target.closest("[data-chud-policy]");
            if (!sel) return;
            var preset = sel.value;
            apiCall("POST", baseUrl("/combat/policy"), { preset: preset }).then(function (resp) {
                if (resp && resp.success) {
                    notify("已切换自动化策略：" + sel.options[sel.selectedIndex].text, "success");
                    void refresh(true);
                } else {
                    notify((resp && resp.message) || "切换策略失败", "error");
                }
            });
        });

        interruptsEl.addEventListener("click", function (ev) {
            var rBtn = ev.target.closest("[data-chud-react]");
            if (rBtn) {
                var mode = rBtn.getAttribute("data-chud-react");
                var decision = mode === "use"
                    ? {
                        decision: "use",
                        reaction: rBtn.getAttribute("data-react-id") || "shield",
                        slot_level: Number(rBtn.getAttribute("data-slot-level") || 0) || undefined
                    }
                    : { decision: "none" };
                void execAction({
                    kind: "reaction",
                    flow_id: rBtn.getAttribute("data-flow-id"),
                    step_id: rBtn.getAttribute("data-step-id"),
                    decision: decision
                });
                return;
            }
            var sBtn = ev.target.closest("[data-chud-save]");
            if (sBtn) {
                var smode = sBtn.getAttribute("data-chud-save");
                void execAction({
                    kind: "save",
                    flow_id: sBtn.getAttribute("data-flow-id"),
                    step_id: sBtn.getAttribute("data-step-id"),
                    decision: { decision: smode }
                });
                return;
            }
            var oaBtn = ev.target.closest("[data-chud-oa-attack]");
            if (oaBtn) {
                dismissedOaKeys[oaBtn.getAttribute("data-oa-key") || ""] = true;
                void execAction({
                    kind: "attack",
                    actor: oaBtn.getAttribute("data-chud-oa-attack"),
                    target: oaBtn.getAttribute("data-oa-target"),
                    weapon: oaBtn.getAttribute("data-oa-weapon"),
                    slot: "reaction"
                });
                return;
            }
            var disBtn = ev.target.closest("[data-chud-oa-dismiss]");
            if (disBtn) {
                dismissedOaKeys[disBtn.getAttribute("data-chud-oa-dismiss") || ""] = true;
                renderInterrupts();
            }
        });

        dockEl.addEventListener("change", function (ev) {
            var el = ev.target;
            if (el.matches("[data-chud-target]")) {
                selectedTarget = el.value;
                renderAll();
            } else if (el.matches("[data-chud-cover]")) {
                modCover = el.value;
            } else if (el.matches("[data-chud-smite]")) {
                modSmite = Number(el.value || 0);
            } else if (el.matches("[data-chud-spell-slot]")) {
                spellSlotChoice[el.getAttribute("data-chud-spell-slot")] = Number(el.value || 1);
            }
        });

        dockEl.addEventListener("click", function (ev) {
            var tabBtn = ev.target.closest("[data-chud-tab]");
            if (tabBtn) {
                activeTab = tabBtn.getAttribute("data-chud-tab") || "weapons";
                renderDock();
                return;
            }
            var modeBtn = ev.target.closest("[data-chud-mode]");
            if (modeBtn) {
                rollMode = modeBtn.getAttribute("data-chud-mode") || "normal";
                renderDock();
                return;
            }
            var togBtn = ev.target.closest("[data-chud-toggle]");
            if (togBtn) {
                var key = togBtn.getAttribute("data-chud-toggle");
                if (key === "flanking") modFlanking = !modFlanking;
                else if (key === "sneak") modSneak = !modSneak;
                else if (key === "reckless") modReckless = !modReckless;
                else if (key === "insp") modUseInsp = !modUseInsp;
                else if (key === "collapse") collapsed = !collapsed;
                else if (key === "sfx") { sfxEnabled = !sfxEnabled; writeBoolPref(SFX_STORAGE_KEY, sfxEnabled); }
                else if (key === "ai_auto") { aiAutoEnabled = !aiAutoEnabled; writeBoolPref(AI_AUTO_STORAGE_KEY, aiAutoEnabled); }
                renderDock();
                return;
            }
            var cmdBtn = ev.target.closest("[data-chud-cmd='narrate_last']");
            if (cmdBtn && lastHandoffPrompt) {
                sendPromptToAiDm(lastHandoffPrompt, notify, roomId);
                return;
            }
            // 武器迷你按钮（双手/副手）
            var miniAtk = ev.target.closest("[data-chud-attack]");
            if (miniAtk) {
                ev.stopPropagation();
                if (!selectedTarget) { notify("请先在上方先攻条或下拉框选择一个目标。", "info"); return; }
                void execAction({
                    kind: "attack",
                    actor: state.actor && state.actor.name,
                    target: selectedTarget,
                    weapon: miniAtk.getAttribute("data-chud-attack"),
                    slot: miniAtk.getAttribute("data-slot") || "action",
                    two_handed: miniAtk.getAttribute("data-two-handed") === "1",
                    offhand: miniAtk.getAttribute("data-offhand") === "1",
                    advantage: rollMode === "adv",
                    disadvantage: rollMode === "dis",
                    flanking: modFlanking,
                    cover: modCover,
                    sneak_attack: modSneak,
                    reckless: modReckless,
                    smite_slot: modSmite || undefined,
                    bonus_dice_formula: (modUseInsp && state.actor && state.actor.inspiration_dice) || undefined,
                    consume_inspiration: Boolean(modUseInsp)
                });
                return;
            }
            var atkCard = ev.target.closest("[data-chud-attack-card]");
            if (atkCard && atkCard.getAttribute("data-disabled") !== "1") {
                if (!selectedTarget) { notify("请先选择一个攻击目标。", "info"); return; }
                void execAction({
                    kind: "attack",
                    actor: state.actor && state.actor.name,
                    target: selectedTarget,
                    weapon: atkCard.getAttribute("data-chud-attack-card"),
                    slot: "action",
                    advantage: rollMode === "adv",
                    disadvantage: rollMode === "dis",
                    flanking: modFlanking,
                    cover: modCover,
                    sneak_attack: modSneak,
                    reckless: modReckless,
                    smite_slot: modSmite || undefined,
                    bonus_dice_formula: (modUseInsp && state.actor && state.actor.inspiration_dice) || undefined,
                    consume_inspiration: Boolean(modUseInsp)
                });
                return;
            }
            var aimBtn = ev.target.closest("[data-chud-spell-aim]");
            if (aimBtn) {
                ev.stopPropagation();
                var aimId = aimBtn.getAttribute("data-chud-spell-aim");
                var aimBaseLv = Number(aimBtn.getAttribute("data-spell-level") || 0);
                var aimLv = aimBaseLv > 0 ? (spellSlotChoice[aimId] || aimBaseLv) : 0;
                var spObj = ((state && state.spells) || []).find(function (item) { return item.id === aimId; });
                if (spObj) {
                    startAoeAim(spObj, aimLv, aimBtn.getAttribute("data-aim-secondary") === "1");
                }
                return;
            }
            var spCard = ev.target.closest("[data-chud-spell-card]");
            if (spCard && spCard.getAttribute("data-disabled") !== "1" && !ev.target.closest("select")) {
                var spId = spCard.getAttribute("data-chud-spell-card");
                var baseLv = Number(spCard.getAttribute("data-spell-level") || 0);
                var chosenLv = baseLv > 0 ? (spellSlotChoice[spId] || baseLv) : 0;
                if (spCard.getAttribute("data-has-area") === "1" && cellFromScreen) {
                    var aoeSpell = ((state && state.spells) || []).find(function (item) { return item.id === spId; });
                    if (aoeSpell) {
                        startAoeAim(aoeSpell, chosenLv, false);
                        return;
                    }
                }
                void execAction({
                    kind: "spell",
                    actor: state.actor && state.actor.name,
                    spell: spId,
                    slot_level: chosenLv,
                    targets: selectedTarget ? [selectedTarget] : [],
                    advantage: rollMode === "adv",
                    disadvantage: rollMode === "dis"
                });
                return;
            }
            var miniTac = ev.target.closest("[data-chud-tactical]");
            if (miniTac) {
                ev.stopPropagation();
                var tid = miniTac.getAttribute("data-chud-tactical");
                void execAction({
                    kind: "tactical",
                    actor: state.actor && state.actor.name,
                    action: tid,
                    target: selectedTarget || undefined,
                    mode: miniTac.getAttribute("data-mode") || undefined,
                    slot: miniTac.getAttribute("data-slot") || undefined
                });
                return;
            }
            var tacCard = ev.target.closest("[data-chud-tactical-card]");
            if (tacCard && tacCard.getAttribute("data-disabled") !== "1") {
                var aid = tacCard.getAttribute("data-chud-tactical-card");
                if (tacCard.getAttribute("data-requires-target") === "1" && !selectedTarget) {
                    notify("该战术动作需要先选择一个目标。", "info");
                    return;
                }
                var payload = {
                    kind: "tactical",
                    actor: state.actor && state.actor.name,
                    action: aid,
                    target: tacCard.getAttribute("data-requires-target") === "1" ? selectedTarget : undefined,
                    slot: tacCard.getAttribute("data-slot") === "bonus_action" ? "bonus_action" : undefined
                };
                if (aid === "ready") {
                    var trig = window.prompt("设定【预备】触发条件（例：地精冲到我 5 尺内）：", "敌人进入攻击范围");
                    if (trig == null) return;
                    var actTxt = window.prompt("设定触发后执行的动作：", "立即挥剑攻击");
                    if (actTxt == null) return;
                    payload.trigger = trig;
                    payload.readied_action = actTxt;
                }
                void execAction(payload);
                return;
            }
            var featCard = ev.target.closest("[data-chud-feature-card]");
            if (featCard && featCard.getAttribute("data-disabled") !== "1") {
                var fid = featCard.getAttribute("data-chud-feature-card");
                var fPayload = {
                    kind: "feature",
                    actor: state.actor && state.actor.name,
                    feature: fid,
                    target: featCard.getAttribute("data-requires-target") === "1" ? (selectedTarget || (state.actor && state.actor.name)) : undefined
                };
                if (featCard.getAttribute("data-pool") === "1") {
                    var rawAmt = window.prompt("输入消耗的治疗点数（留空默认 5）：", "5");
                    if (rawAmt == null) return;
                    var parsed = parseInt(rawAmt, 10);
                    if (Number.isFinite(parsed) && parsed > 0) fPayload.amount = parsed;
                }
                void execAction(fPayload);
                return;
            }
            var itemCard = ev.target.closest("[data-chud-item-card]");
            if (itemCard && itemCard.getAttribute("data-disabled") !== "1") {
                void execAction({
                    kind: "tactical",
                    actor: state.actor && state.actor.name,
                    action: "use_item",
                    item: itemCard.getAttribute("data-chud-item-card"),
                    target: (state.actor && state.actor.name) || undefined
                });
            }
        });

        // AoE 范围瞄准画布交互（客户端预览，不触碰 DM 持久模板接口）
        aoeCaptureEl.addEventListener("pointermove", function (ev) {
            if (!aoeAim || aoeAim.locked) return;
            var rect = root.getBoundingClientRect();
            var sx = ev.clientX - rect.left;
            var sy = ev.clientY - rect.top;
            aoeAim.screenPt = { x: sx, y: sy };
            if (cellFromScreen) {
                aoeAim.originCell = cellFromScreen(sx, sy);
            }
            renderAoeOverlay();
        });
        aoeCaptureEl.addEventListener("pointerdown", function (ev) {
            if (!aoeAim) return;
            if (ev.button === 2) {
                ev.preventDefault();
                cancelAoeAim();
                return;
            }
            ev.preventDefault();
            var rect = root.getBoundingClientRect();
            var sx = ev.clientX - rect.left;
            var sy = ev.clientY - rect.top;
            aoeAim.screenPt = { x: sx, y: sy };
            if (cellFromScreen) {
                aoeAim.originCell = cellFromScreen(sx, sy);
            }
            aoeAim.locked = true;
            renderAoeOverlay();
        });
        aoeCaptureEl.addEventListener("wheel", function (ev) {
            if (!aoeAim) return;
            var sh = normalizeAoeShape(aoeAim.shape);
            if (sh !== "cone" && sh !== "line") return;
            ev.preventDefault();
            aoeAim.angleDeg = (aoeAim.angleDeg || 0) + (ev.deltaY > 0 ? 15 : -15);
            renderAoeOverlay();
        }, { passive: false });
        aoeCaptureEl.addEventListener("contextmenu", function (ev) {
            if (!aoeAim) return;
            ev.preventDefault();
            cancelAoeAim();
        });

        aoeBarEl.addEventListener("change", function (ev) {
            if (!aoeAim) return;
            if (ev.target.matches("[data-aoe-shape]")) {
                aoeAim.shape = normalizeAoeShape(ev.target.value);
                renderAoeOverlay();
            } else if (ev.target.matches("[data-aoe-size]")) {
                aoeAim.sizeFt = Math.max(5, Math.min(150, Number(ev.target.value) || 15));
                renderAoeOverlay();
            }
        });
        aoeBarEl.addEventListener("click", function (ev) {
            if (!aoeAim) return;
            var rotBtn = ev.target.closest("[data-aoe-rot]");
            if (rotBtn) {
                aoeAim.angleDeg = (aoeAim.angleDeg || 0) + Number(rotBtn.getAttribute("data-aoe-rot") || 0);
                renderAoeOverlay();
                return;
            }
            var tBtn = ev.target.closest("[data-aoe-toggle-target]");
            if (tBtn) {
                var nm = tBtn.getAttribute("data-aoe-toggle-target") || "";
                var hits = computeAoeHits(aoeAim);
                var inAuto = hits.auto.indexOf(nm) >= 0;
                var isActive = hits.active.indexOf(nm) >= 0;
                if (isActive) {
                    if (inAuto) aoeAim.excluded[nm] = true;
                    delete aoeAim.included[nm];
                } else {
                    delete aoeAim.excluded[nm];
                    if (!inAuto) aoeAim.included[nm] = true;
                }
                renderAoeOverlay();
                return;
            }
            var cmdBtn = ev.target.closest("[data-aoe-cmd]");
            if (!cmdBtn) return;
            var cmd = cmdBtn.getAttribute("data-aoe-cmd");
            if (cmd === "cancel") {
                cancelAoeAim();
            } else if (cmd === "lock") {
                aoeAim.locked = true;
                renderAoeOverlay();
            } else if (cmd === "relocate") {
                aoeAim.locked = false;
                renderAoeOverlay();
            } else if (cmd === "confirm") {
                var picked = computeAoeHits(aoeAim).active;
                var castPayload = {
                    kind: "spell",
                    actor: state && state.actor && state.actor.name,
                    spell: aoeAim.spellId,
                    slot_level: aoeAim.slotLevel,
                    targets: aoeAim.isSecondary ? (selectedTarget ? [selectedTarget] : picked.slice(0, 1)) : picked,
                    advantage: rollMode === "adv",
                    disadvantage: rollMode === "dis"
                };
                if (aoeAim.isSecondary) {
                    castPayload.secondary_targets = picked;
                }
                cancelAoeAim();
                void execAction(castPayload);
            }
        });

        function onAoeKeyDown(ev) {
            if (destroyed || !aoeAim) return;
            if (ev.key === "Escape") {
                cancelAoeAim();
                return;
            }
            var tag = ev.target && ev.target.tagName ? String(ev.target.tagName).toUpperCase() : "";
            var typing = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || Boolean(ev.target && ev.target.isContentEditable);
            if (typing) return;
            if (ev.key === "q" || ev.key === "Q") {
                aoeAim.angleDeg = (aoeAim.angleDeg || 0) - 15;
                renderAoeOverlay();
            } else if (ev.key === "e" || ev.key === "E") {
                aoeAim.angleDeg = (aoeAim.angleDeg || 0) + 15;
                renderAoeOverlay();
            }
        }
        document.addEventListener("keydown", onAoeKeyDown);

        // 倒计时条每秒原位刷新文本与进度条宽度（避免重建 DOM 导致按钮失焦）
        var ttlTimer = window.setInterval(function () {
            if (destroyed || !state || !(state.pending_workflows || []).length) return;
            var nodes = interruptsEl.querySelectorAll("[data-chud-ttl-sec]");
            if (!nodes.length) {
                renderInterrupts();
                return;
            }
            var nowMs = Date.now();
            nodes.forEach(function (secEl) {
                var expMs = Number(secEl.getAttribute("data-expires-at") || 0);
                var left = Math.max(0, Math.round((expMs - nowMs) / 1000));
                secEl.textContent = "剩余 " + left + "s";
                var card = secEl.closest(".vtt-chud-interrupt");
                var fill = card ? card.querySelector("[data-chud-ttl-fill]") : null;
                if (fill) {
                    var pct = Math.max(0, Math.min(100, Math.round((left / 60) * 100)));
                    fill.style.width = pct + "%";
                }
            });
        }, 1000);

        // 首次静默加载
        void refresh(true);

        return {
            refresh: refresh,
            updateReticle: updateReticle,
            renderAoeOverlay: renderAoeOverlay,
            cancelAoeAim: cancelAoeAim,
            getState: function () { return state; },
            execAction: execAction,
            expandDock: function () { collapsed = false; renderDock(); },
            onCombatSocket: function (payload) {
                if (payload && payload.room_id && String(payload.room_id) !== roomId) return;
                if (payload && payload.last_event) playCombatEventVfx(payload.last_event);
                void refresh(false);
            },
            onWorkflowSocket: function (payload) {
                if (payload && payload.room_id && String(payload.room_id) !== roomId) return;
                void refresh(false);
            },
            destroy: function () {
                destroyed = true;
                actionSeq += 1;
                refreshSeq += 1;
                window.clearInterval(ttlTimer);
                for (var i = 0; i < vfxTimers.length; i += 1) {
                    window.clearTimeout(vfxTimers[i]);
                }
                vfxTimers = [];
                stageHost.classList.remove("vtt-chud-shake");
                Fx.closeAudioCtx();
                document.removeEventListener("keydown", onAoeKeyDown);
                aoeCaptureEl.remove();
                aoeBarEl.remove();
                stripEl.remove();
                interruptsEl.remove();
                dockEl.remove();
                reticleEl.remove();
                svgEl.remove();
            }
        };
    }

    window.TrpgDnd5eCombatHud = {
        mount: mount,
        renderRailCombatPanel: function (el, view, hudState, opts) {
            return Render.renderRailCombatPanel(el, view, hudState, opts);
        }
    };
})();
