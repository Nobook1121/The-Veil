/**
 * D&D 5e 战桌先攻条、中断横幅、战术行动栏与右侧栏面板渲染模块。
 */
(function () {
    "use strict";

    var Fx = window.TrpgDnd5eCombatFx || {};
    var Aoe = window.TrpgDnd5eCombatAoe || {};

    var VALID_HP_TIERS = Fx.VALID_HP_TIERS;
    var escapeHtml = Fx.escapeHtml;
    var AOE_SHAPE_LABEL = Aoe.AOE_SHAPE_LABEL;
    var normalizeAoeShape = Aoe.normalizeAoeShape;

    function renderStrip(ctx) {
        var state = ctx.state;
        var selectedTarget = ctx.selectedTarget;
        var busy = ctx.busy;
        var stripEl = ctx.stripEl;
        if (!state || !state.active) {
            stripEl.hidden = true;
            return;
        }
        stripEl.hidden = false;
        var cardsHtml = (state.order || []).map(function (item) {
            var cls = ["vtt-chud-card"];
            if (item.is_current) cls.push("is-current");
            if (!item.is_player) cls.push("is-enemy");
            if (item.name === selectedTarget) cls.push("is-targeted");
            if (item.dead) cls.push("is-dead");
            if (item.dying) cls.push("is-dying");
            var safeTier = Object.prototype.hasOwnProperty.call(VALID_HP_TIERS, item.hp_tier)
                ? item.hp_tier
                : "unharmed";
            cls.push("tier-" + safeTier);
            var exact = item.hp != null && item.max_hp != null;
            var pct = exact
                ? Math.max(0, Math.min(100, Math.round((item.hp / Math.max(1, item.max_hp)) * 100)))
                : (safeTier === "unharmed" ? 100 : safeTier === "injured" ? 72 : safeTier === "bloodied" ? 40 : safeTier === "critical" ? 16 : 0);
            var hpText = exact
                ? (item.hp + "/" + item.max_hp + (item.temp_hp > 0 ? "+" + item.temp_hp : ""))
                : (item.hp_tier_label || "—");
            var badges = (item.badges || []).slice(0, 2).map(function (b) {
                return '<span class="vtt-chud-badge-dot">' + escapeHtml(b.label) + "</span>";
            });
            if (item.concentration) {
                badges.unshift('<span class="vtt-chud-badge-dot is-conc">专:' + escapeHtml(item.concentration) + "</span>");
            }
            return (
                '<button type="button" class="' + cls.join(" ") + '" data-chud-select-target="' + escapeHtml(item.name) + '" title="点击设为当前目标">' +
                '<div class="vtt-chud-card-top">' +
                '<span class="vtt-chud-card-name">' + escapeHtml(item.name) + "</span>" +
                '<span class="vtt-chud-init">' + escapeHtml(item.initiative) + "</span>" +
                "</div>" +
                '<div class="vtt-chud-hp-track"><div class="vtt-chud-hp-fill" style="width:' + pct + '%"></div></div>' +
                '<div class="vtt-chud-card-meta">' +
                '<span class="vtt-chud-tier-tag tier-' + safeTier + '">' + escapeHtml(hpText) + "</span>" +
                (item.ac != null ? "<span>AC " + escapeHtml(item.ac) + "</span>" : "") +
                "</div>" +
                (badges.length ? '<div class="vtt-chud-badges-mini">' + badges.join("") + "</div>" : "") +
                "</button>"
            );
        }).join("");

        var ctrlHtml = "";
        if (state.can_end_turn) {
            ctrlHtml += '<button type="button" class="vtt-chud-btn is-primary" data-chud-cmd="end_turn"' + (busy ? " disabled" : "") + '>结束回合 ⏭</button>';
        } else if (state.is_manager) {
            ctrlHtml += '<button type="button" class="vtt-chud-btn is-primary" data-chud-cmd="next_turn"' + (busy ? " disabled" : "") + '>下一回合 ⏭</button>';
        }
        var curRow = (state.order || []).find(function (r) { return r.is_current; });
        if (state.ai_kp_enabled && curRow && !curRow.is_player) {
            ctrlHtml += '<button type="button" class="vtt-chud-btn is-ai" data-chud-cmd="ai_npc_turn" title="让 AI DM 执行当前怪物/NPC 的战术回合">AI 敌方回合</button>';
        }
        if (state.is_manager) {
            var presetOpts = (state.presets || []).map(function (p) {
                var sel = p.id === state.policy_preset ? " selected" : "";
                return '<option value="' + escapeHtml(p.id) + '"' + sel + ">" + escapeHtml(p.label) + "</option>";
            }).join("");
            if (presetOpts) {
                ctrlHtml += '<select class="vtt-chud-select" data-chud-policy title="FVTT 自动化策略预设">' + presetOpts + "</select>";
            }
            ctrlHtml += '<button type="button" class="vtt-chud-btn is-danger" data-chud-cmd="end_combat"' + (busy ? " disabled" : "") + '>结束</button>';
        }
        stripEl.innerHTML =
            '<div class="vtt-chud-round"><small>ROUND</small><span>第 ' + escapeHtml(state.round || 1) + ' 轮</span></div>' +
            '<div class="vtt-chud-cards">' + cardsHtml + "</div>" +
            '<div class="vtt-chud-strip-actions">' + ctrlHtml + "</div>";
    }

    function renderInterrupts(ctx) {
        var state = ctx.state;
        var dismissedOaKeys = ctx.dismissedOaKeys;
        var interruptsEl = ctx.interruptsEl;
        if (!state || !state.active) {
            interruptsEl.innerHTML = "";
            return;
        }
        var html = [];
        var nowSec = Date.now() / 1000;
        (state.pending_workflows || []).forEach(function (flow) {
            var fid = String(flow.id || "");
            var meta = flow.metadata || {};
            var leftSec = Math.max(0, Math.round(Number(flow.expires_at || 0) - nowSec));
            var ttlPct = Math.max(0, Math.min(100, Math.round((leftSec / 60) * 100)));
            (flow.steps || []).forEach(function (step) {
                var sid = String(step.id || "");
                if (step.kind === "reaction") {
                    var isCast = flow.kind === "cast";
                    var desc = isCast
                        ? (escapeHtml(flow.initiator) + " 正在施放 <strong>" + escapeHtml(meta.spell || "法术") + "</strong>（" + escapeHtml(meta.slot_level || 1) + " 环）！<strong>" + escapeHtml(step.candidate) + "</strong> 是否消耗反应介入？")
                        : (escapeHtml(meta.attacker || flow.initiator) + " 的 <strong>" + escapeHtml(meta.weapon || "攻击") + "</strong> 命中了 <strong>" + escapeHtml(step.candidate) + "</strong>" +
                            (meta.attack_total != null ? "（" + escapeHtml(meta.attack_total) + " vs AC " + escapeHtml(meta.target_ac) + "）" : "") +
                            "！是否立即使用反应？");
                    var btns = "";
                    if (isCast) {
                        var matchOpt = (meta.reaction_options || []).find(function (o) { return o.candidate === step.candidate; });
                        var levels = (matchOpt && matchOpt.available_slot_levels) || [3];
                        btns += levels.map(function (lv) {
                            return '<button type="button" class="vtt-chud-btn is-primary" data-chud-react="use" data-flow-id="' + escapeHtml(fid) + '" data-step-id="' + escapeHtml(sid) + '" data-react-id="counterspell" data-slot-level="' + escapeHtml(lv) + '">' + escapeHtml(lv) + ' 环反制法术</button>';
                        }).join("");
                    } else {
                        var opts = (meta.reaction_options && meta.reaction_options.length)
                            ? meta.reaction_options
                            : [{ id: "shield", label: "护盾术 (+5 AC)", slot_level: 1 }];
                        btns += opts.map(function (o) {
                            return '<button type="button" class="vtt-chud-btn is-primary" data-chud-react="use" data-flow-id="' + escapeHtml(fid) + '" data-step-id="' + escapeHtml(sid) + '" data-react-id="' + escapeHtml(o.id) + '" data-slot-level="' + escapeHtml(o.slot_level || 0) + '" title="' + escapeHtml(o.description || "") + '">' + escapeHtml(o.label || o.id) + "</button>";
                        }).join("");
                    }
                    btns += '<button type="button" class="vtt-chud-btn" data-chud-react="none" data-flow-id="' + escapeHtml(fid) + '" data-step-id="' + escapeHtml(sid) + '">放弃反应</button>';
                    var expMs = Math.round(Number(flow.expires_at || 0) * 1000);
                    html.push(
                        '<div class="vtt-chud-interrupt">' +
                        '<div class="vtt-chud-interrupt-head"><span>⚡ 反应中断窗口 · ' + escapeHtml(step.candidate) + '</span><span data-chud-ttl-sec data-expires-at="' + escapeHtml(expMs) + '">剩余 ' + leftSec + 's</span></div>' +
                        '<div class="vtt-chud-interrupt-desc">' + desc + "</div>" +
                        '<div class="vtt-chud-interrupt-actions">' + btns + "</div>" +
                        '<div class="vtt-chud-ttl-bar"><div class="vtt-chud-ttl-fill" data-chud-ttl-fill style="width:' + ttlPct + '%"></div></div>' +
                        "</div>"
                    );
                } else if (step.kind === "save") {
                    var expMsSave = Math.round(Number(flow.expires_at || 0) * 1000);
                    var ab = String(meta.save_ability || "DEX").toUpperCase();
                    var dcTxt = meta.save_dc ? " DC " + escapeHtml(meta.save_dc) : "";
                    var saveActionsHtml = '<button type="button" class="vtt-chud-btn is-primary" data-chud-save="roll" data-flow-id="' + escapeHtml(fid) + '" data-step-id="' + escapeHtml(sid) + '">🎲 自动掷豁免骰</button>';
                    if (state.is_manager) {
                        saveActionsHtml += '<button type="button" class="vtt-chud-btn" data-chud-save="success" data-flow-id="' + escapeHtml(fid) + '" data-step-id="' + escapeHtml(sid) + '">手动：通过</button>' +
                            '<button type="button" class="vtt-chud-btn" data-chud-save="fail" data-flow-id="' + escapeHtml(fid) + '" data-step-id="' + escapeHtml(sid) + '">手动：失败</button>';
                    }
                    html.push(
                        '<div class="vtt-chud-interrupt is-save">' +
                        '<div class="vtt-chud-interrupt-head"><span>🎲 豁免检定 · ' + escapeHtml(step.candidate) + '</span><span data-chud-ttl-sec data-expires-at="' + escapeHtml(expMsSave) + '">剩余 ' + leftSec + 's</span></div>' +
                        '<div class="vtt-chud-interrupt-desc">' + escapeHtml(flow.initiator) + " 施放了 <strong>" + escapeHtml(meta.spell || "法术") + "</strong>，请 <strong>" + escapeHtml(step.candidate) + "</strong> 进行 <strong>" + escapeHtml(ab) + dcTxt + "</strong> 豁免！</div>" +
                        '<div class="vtt-chud-interrupt-actions">' +
                        saveActionsHtml +
                        "</div>" +
                        '<div class="vtt-chud-ttl-bar"><div class="vtt-chud-ttl-fill" data-chud-ttl-fill style="width:' + ttlPct + '%"></div></div>' +
                        "</div>"
                    );
                }
            });
        });

        // 借机攻击触发提示
        var myName = state.actor && state.actor.name;
        (state.pending_opportunity_attacks || []).forEach(function (oa) {
            var okey = (state.round || 1) + ":" + (oa.attacker || "") + "->" + (oa.target || "");
            if (dismissedOaKeys[okey]) return;
            if (!state.is_manager && oa.attacker !== myName) return;
            html.push(
                '<div class="vtt-chud-interrupt is-oa">' +
                '<div class="vtt-chud-interrupt-head"><span>⚔ 借机攻击机会！</span><span>消耗反应</span></div>' +
                '<div class="vtt-chud-interrupt-desc"><strong>' + escapeHtml(oa.target) + "</strong> 未撤离便离开了 <strong>" + escapeHtml(oa.attacker) + "</strong> 的 " + escapeHtml(oa.reach_ft || 5) + " 尺近战范围！</div>" +
                '<div class="vtt-chud-interrupt-actions">' +
                '<button type="button" class="vtt-chud-btn is-danger" data-chud-oa-attack="' + escapeHtml(oa.attacker) + '" data-oa-target="' + escapeHtml(oa.target) + '" data-oa-weapon="' + escapeHtml(oa.weapon || "") + '" data-oa-key="' + escapeHtml(okey) + '">⚔ 立即挥击（' + escapeHtml(oa.weapon || "近战") + '）</button>' +
                '<button type="button" class="vtt-chud-btn" data-chud-oa-dismiss="' + escapeHtml(okey) + '">放过</button>' +
                "</div>" +
                "</div>"
            );
        });

        interruptsEl.innerHTML = html.join("");
    }

    function renderGrid(ctx) {
        var state = ctx.state;
        var selectedTarget = ctx.selectedTarget;
        var activeTab = ctx.activeTab;
        var busy = ctx.busy;
        var spellSlotChoice = ctx.spellSlotChoice;
        if (!state || !state.actor) return "";
        var actor = state.actor;
        var tgt = (state.targets || []).find(function (t) { return t.name === selectedTarget; });
        var dist = tgt && tgt.distance_ft != null ? tgt.distance_ft : null;

        if (activeTab === "weapons") {
            var weapons = state.weapons || [];
            if (!weapons.length) return '<div class="vtt-chud-ac-sub">暂无可用武器。</div>';
            return weapons.map(function (w) {
                var disabled = !w.can_attack || busy;
                var rangeTag = "";
                if (w.kind === "ranged" && w.range) {
                    var nf = Number(w.range.normal_ft || w.range.value || 0);
                    var lf = Number(w.range.long_ft || w.range.long || 0);
                    rangeTag = nf ? nf + (lf ? "/" + lf : "") + "ft" : "";
                    if (dist != null && lf > 0 && dist > lf) rangeTag += " · 超距!";
                    else if (dist != null && nf > 0 && dist > nf) rangeTag += " · 远距劣势";
                } else if (dist != null && w.kind === "melee") {
                    rangeTag = dist <= (w.reach_ft || 5) ? "近战可达" : ("距 " + dist + "ft");
                }
                var extraBtns = "";
                if (w.versatile_dice && !disabled) {
                    extraBtns += '<button type="button" class="vtt-chud-mini-btn" data-chud-attack="' + escapeHtml(w.name) + '" data-two-handed="1" title="双手握持 ' + escapeHtml(w.versatile_dice) + '">双手 ' + escapeHtml(w.versatile_dice) + "</button>";
                }
                if (w.can_offhand && !busy) {
                    extraBtns += '<button type="button" class="vtt-chud-mini-btn" data-chud-attack="' + escapeHtml(w.name) + '" data-offhand="1" data-slot="bonus_action" title="消耗附赠动作双持副手攻击">副手(附赠)</button>';
                }
                var usesTxt = (w.uses && w.uses.max > 0) ? (" · 次数 " + w.uses.value + "/" + w.uses.max) : "";
                return (
                    '<div class="vtt-chud-action-card' + (disabled ? " is-disabled" : "") + '" data-chud-attack-card="' + escapeHtml(w.name) + '" data-disabled="' + (disabled ? "1" : "0") + '">' +
                    '<div class="vtt-chud-ac-title"><span>⚔ ' + escapeHtml(w.name) + '</span><span class="vtt-chud-tag">' + escapeHtml(w.hit_label) + "</span></div>" +
                    '<div class="vtt-chud-ac-sub">' + escapeHtml(w.kind === "ranged" ? "远程" : "近战") + (rangeTag ? " · " + escapeHtml(rangeTag) : "") + escapeHtml(usesTxt) + "</div>" +
                    '<div class="vtt-chud-ac-foot">' +
                    '<span class="vtt-chud-tag is-dmg">' + escapeHtml(w.damage_label) + " " + escapeHtml(w.damage_type_zh) + "</span>" +
                    (w.sneak_attack_eligible ? '<span class="vtt-chud-tag">可偷袭</span>' : "") +
                    extraBtns +
                    "</div>" +
                    "</div>"
                );
            }).join("");
        }

        if (activeTab === "spells") {
            var spells = state.spells || [];
            if (!spells.length) return '<div class="vtt-chud-ac-sub">该角色当前没有已准备/已知法术。</div>';
            return spells.map(function (sp) {
                var disabled = !sp.can_cast || busy;
                var lvLabel = sp.level === 0 ? "戏法" : (sp.level + " 环");
                var slotLabel = sp.slot === "bonus_action" ? "附赠" : (sp.slot === "reaction" ? "反应" : "动作");
                var upcastHtml = "";
                var avail = sp.available_slot_levels || [];
                if (sp.level > 0 && avail.length > 1) {
                    var curLv = spellSlotChoice[sp.id] || avail[0];
                    upcastHtml = '<select class="vtt-chud-select" data-chud-spell-slot="' + escapeHtml(sp.id) + '">' +
                        avail.map(function (lv) {
                            return '<option value="' + escapeHtml(lv) + '"' + (Number(curLv) === Number(lv) ? " selected" : "") + ">" + escapeHtml(lv) + " 环位</option>";
                        }).join("") + "</select>";
                }
                var areaMeta = sp.area && Number(sp.area.size_ft) > 0 ? sp.area : null;
                var secAreaMeta = sp.secondary_area && Number(sp.secondary_area.size_ft) > 0 ? sp.secondary_area : null;
                var areaBadge = "";
                if (areaMeta) {
                    var sLabel = AOE_SHAPE_LABEL[normalizeAoeShape(areaMeta.shape)] || "范围";
                    areaBadge = '<span class="vtt-chud-tag is-aoe">◎ ' + escapeHtml(sLabel) + " " + escapeHtml(areaMeta.size_ft) + "ft</span>";
                } else if (sp.secondary_activity_count > 0) {
                    areaBadge = '<span class="vtt-chud-tag is-aoe">×' + escapeHtml(sp.secondary_activity_count + 1) + " 联动</span>";
                }
                var aimBtnHtml = "";
                if (!disabled) {
                    if (areaMeta) {
                        aimBtnHtml = '<button type="button" class="vtt-chud-mini-btn is-aoe" data-chud-spell-aim="' + escapeHtml(sp.id) + '" data-spell-level="' + escapeHtml(sp.level) + '" title="在地图上预览范围模板并自动框选目标">◎ 范围瞄准</button>';
                    } else if (secAreaMeta) {
                        aimBtnHtml = '<button type="button" class="vtt-chud-mini-btn is-aoe" data-chud-spell-aim="' + escapeHtml(sp.id) + '" data-spell-level="' + escapeHtml(sp.level) + '" data-aim-secondary="1" title="锁定主目标后预览次级爆裂范围并收集溅射目标">◎ 爆裂瞄准</button>';
                    } else {
                        aimBtnHtml = '<button type="button" class="vtt-chud-mini-btn" data-chud-spell-aim="' + escapeHtml(sp.id) + '" data-spell-level="' + escapeHtml(sp.level) + '" title="打开客户端范围模板辅助选目标">◎ 瞄准</button>';
                    }
                }
                return (
                    '<div class="vtt-chud-action-card' + (disabled ? " is-disabled" : "") + '" data-chud-spell-card="' + escapeHtml(sp.id) + '" data-spell-level="' + escapeHtml(sp.level) + '" data-has-area="' + (areaMeta ? "1" : "0") + '" data-disabled="' + (disabled ? "1" : "0") + '">' +
                    '<div class="vtt-chud-ac-title"><span>✦ ' + escapeHtml(sp.name) + '</span><span class="vtt-chud-tag is-slot">' + escapeHtml(lvLabel) + "</span></div>" +
                    '<div class="vtt-chud-ac-sub">' + escapeHtml(slotLabel) + (sp.concentration ? " · 专注" : "") + (sp.save_ability ? " · " + escapeHtml(sp.save_ability.toUpperCase()) + "豁免" : "") + (sp.range ? " · " + escapeHtml(sp.range) : "") + "</div>" +
                    '<div class="vtt-chud-ac-foot">' + areaBadge + upcastHtml + aimBtnHtml + "</div>" +
                    "</div>"
                );
            }).join("");
        }

        if (activeTab === "tactical") {
            return (state.tactical || []).map(function (t) {
                var disabled = !t.available || busy;
                var slotTxt = t.effective_slot === "bonus_action" ? "附赠" : (t.effective_slot === "movement" ? "移动" : (t.effective_slot === "extra_attack" ? "额外攻击" : "动作"));
                var extra = "";
                if (t.id === "shove" && !disabled) {
                    extra = '<button type="button" class="vtt-chud-mini-btn" data-chud-tactical="shove" data-mode="prone">推倒</button>' +
                        '<button type="button" class="vtt-chud-mini-btn" data-chud-tactical="shove" data-mode="push">推开5ft</button>';
                } else if (t.can_use_as_bonus && !busy && state.can_act) {
                    extra = '<button type="button" class="vtt-chud-mini-btn" data-chud-tactical="' + escapeHtml(t.id) + '" data-slot="bonus_action">灵巧(附赠)</button>';
                }
                return (
                    '<div class="vtt-chud-action-card' + (disabled ? " is-disabled" : "") + '" data-chud-tactical-card="' + escapeHtml(t.id) + '" data-requires-target="' + (t.requires_target ? "1" : "0") + '" data-slot="' + escapeHtml(t.effective_slot || t.slot) + '" data-disabled="' + (disabled ? "1" : "0") + '" title="' + escapeHtml(t.reason || t.description) + '">' +
                    '<div class="vtt-chud-ac-title"><span>' + escapeHtml(t.name) + '</span><span class="vtt-chud-tag is-slot">' + escapeHtml(slotTxt) + "</span></div>" +
                    '<div class="vtt-chud-ac-sub">' + escapeHtml(disabled && t.reason ? t.reason : t.description) + "</div>" +
                    (extra ? '<div class="vtt-chud-ac-foot">' + extra + "</div>" : "") +
                    "</div>"
                );
            }).join("");
        }

        // 特性与物品
        var cards = [];
        (state.features || []).forEach(function (f) {
            var disabled = !f.available || busy;
            var slotTxt = f.slot === "free" ? "自由" : (f.slot === "bonus_action" ? "附赠" : "动作");
            var usesTxt = f.max != null ? (f.remaining + "/" + f.max) : "无限";
            cards.push(
                '<div class="vtt-chud-action-card' + (disabled ? " is-disabled" : "") + '" data-chud-feature-card="' + escapeHtml(f.id) + '" data-requires-target="' + (f.requires_target ? "1" : "0") + '" data-pool="' + (f.pool ? "1" : "0") + '" data-disabled="' + (disabled ? "1" : "0") + '">' +
                '<div class="vtt-chud-ac-title"><span>★ ' + escapeHtml(f.name) + '</span><span class="vtt-chud-tag">' + escapeHtml(usesTxt) + "</span></div>" +
                '<div class="vtt-chud-ac-sub">' + escapeHtml(slotTxt) + " · " + escapeHtml(f.description) + "</div>" +
                "</div>"
            );
        });
        (state.items || []).forEach(function (it) {
            var disabled = !state.can_act || busy || (Number((actor.budget || {}).action || 0) <= 0);
            cards.push(
                '<div class="vtt-chud-action-card' + (disabled ? " is-disabled" : "") + '" data-chud-item-card="' + escapeHtml(it.name) + '" data-disabled="' + (disabled ? "1" : "0") + '">' +
                '<div class="vtt-chud-ac-title"><span>🧪 ' + escapeHtml(it.name) + '</span><span class="vtt-chud-tag">×' + escapeHtml(it.quantity) + "</span></div>" +
                '<div class="vtt-chud-ac-sub">' + (it.heal_dice ? "恢复 " + escapeHtml(it.heal_dice) + " HP" : "消耗品 / 道具") + "</div>" +
                "</div>"
            );
        });
        return cards.length ? cards.join("") : '<div class="vtt-chud-ac-sub">暂无可用职业特性或消耗品。</div>';
    }

    function renderDock(ctx) {
        var state = ctx.state;
        var dockEl = ctx.dockEl;
        var collapsed = ctx.collapsed;
        var selectedTarget = ctx.selectedTarget;
        var modFlanking = ctx.modFlanking;
        var modCover = ctx.modCover;
        var modSneak = ctx.modSneak;
        var modReckless = ctx.modReckless;
        var modSmite = ctx.modSmite;
        var modUseInsp = ctx.modUseInsp;
        var sfxEnabled = ctx.sfxEnabled;
        var rollMode = ctx.rollMode;
        var aiAutoEnabled = ctx.aiAutoEnabled;
        var lastHandoffPrompt = ctx.lastHandoffPrompt;
        var activeTab = ctx.activeTab;
        if (!state || !state.active || !state.actor) {
            dockEl.hidden = true;
            return;
        }
        dockEl.hidden = false;
        dockEl.classList.toggle("is-collapsed", collapsed);
        var a = state.actor;
        var b = a.budget || {};
        var actLeft = Number(b.action || 0);
        var bonLeft = Number(b.bonus_action || 0);
        var reaLeft = Number(b.reaction || 0);
        var movLeft = Number(b.movement || 0);
        var eaRem = Number(a.attacks_remaining_in_action || 0);

        var econHtml =
            '<span class="vtt-chud-pip' + (actLeft <= 0 && eaRem <= 0 ? " is-spent" : "") + '">● 动作 ' + actLeft + (eaRem > 0 ? " (余击" + eaRem + ")" : "") + "</span>" +
            '<span class="vtt-chud-pip is-bonus' + (bonLeft <= 0 ? " is-spent" : "") + '">▲ 附赠 ' + bonLeft + "</span>" +
            '<span class="vtt-chud-pip is-react' + (reaLeft <= 0 ? " is-spent" : "") + '">⚡ 反应 ' + reaLeft + "</span>" +
            '<span class="vtt-chud-pip is-move' + (movLeft <= 0 ? " is-spent" : "") + '">» ' + escapeHtml(movLeft) + "/" + escapeHtml(a.speed_ft || 30) + "ft" + (state.diagonal_rule === "5-10-5" ? " (5-10-5)" : "") + "</span>";
        if (a.concentration && (a.concentration.name || a.concentration.spell)) {
            econHtml += '<span class="vtt-chud-pip">专注: ' + escapeHtml(a.concentration.name || a.concentration.spell) + "</span>";
        }
        if (a.death_saves && (a.hp <= 0)) {
            econHtml += '<span class="vtt-chud-pip">死豁 ✓' + Number(a.death_saves.successes || 0) + " ✗" + Number(a.death_saves.failures || 0) + "</span>";
        }

        var targetOpts = (state.targets || []).filter(function (t) { return !t.dead; }).map(function (t) {
            var sel = t.name === selectedTarget ? " selected" : "";
            var distTxt = t.distance_ft != null ? (" · " + t.distance_ft + "ft") : "";
            var hpHint = t.hp != null ? (t.hp + "/" + t.max_hp) : t.hp_tier_label;
            return '<option value="' + escapeHtml(t.name) + '"' + sel + ">" + escapeHtml(t.name) + " (" + escapeHtml(hpHint) + escapeHtml(distTxt) + ")</option>";
        }).join("");

        var extraMods = "";
        if (state.flanking_enabled) {
            extraMods += '<button type="button" class="vtt-chud-chip-toggle' + (modFlanking ? " is-on" : "") + '" data-chud-toggle="flanking">夹击</button>';
        }
        if (state.cover_enabled) {
            extraMods += '<select class="vtt-chud-select" data-chud-cover title="目标掩体">' +
                '<option value="none"' + (modCover === "none" ? " selected" : "") + '>无掩体</option>' +
                '<option value="half"' + (modCover === "half" ? " selected" : "") + '>半掩体 +2</option>' +
                '<option value="three_quarters"' + (modCover === "three_quarters" ? " selected" : "") + '>3/4掩体 +5</option>' +
                "</select>";
        }
        if (a.sneak_attack_dice) {
            extraMods += '<button type="button" class="vtt-chud-chip-toggle' + (modSneak ? " is-on" : "") + '" data-chud-toggle="sneak">偷袭 +' + escapeHtml(a.sneak_attack_dice) + "</button>";
        }
        if (a.class_id === "barbarian" && a.level >= 2) {
            extraMods += '<button type="button" class="vtt-chud-chip-toggle' + (modReckless ? " is-on" : "") + '" data-chud-toggle="reckless">鲁莽攻击</button>';
        }
        if (a.can_smite) {
            extraMods += '<select class="vtt-chud-select" data-chud-smite title="圣武士至圣斩">' +
                '<option value="0"' + (modSmite === 0 ? " selected" : "") + '>不至圣斩</option>' +
                (a.smite_slot_levels || []).map(function (lv) {
                    return '<option value="' + escapeHtml(lv) + '"' + (modSmite === lv ? " selected" : "") + ">至圣斩 " + escapeHtml(lv) + "环</option>";
                }).join("") + "</select>";
        }
        if (a.inspiration_dice) {
            extraMods += '<button type="button" class="vtt-chud-chip-toggle' + (modUseInsp ? " is-on" : "") + '" data-chud-toggle="insp">激励 +' + escapeHtml(a.inspiration_dice) + "</button>";
        }

        var slotPills = (a.spell_slots || []).map(function (s) {
            return s.level + "环:" + s.remaining + "/" + s.max;
        }).join(" ");

        dockEl.innerHTML =
            '<div class="vtt-chud-dock-head">' +
            '<div class="vtt-chud-actor-info">' +
            '<span>' + escapeHtml(a.name) + ' <small style="opacity:.75">HP ' + escapeHtml(a.hp) + "/" + escapeHtml(a.max_hp) + " · AC " + escapeHtml(a.ac) + "</small></span>" +
            '<span class="vtt-chud-turn-pill' + (state.can_act ? " is-yours" : "") + '">' + (state.can_act ? "你的回合" : "等待回合：" + escapeHtml(state.current || "—")) + "</span>" +
            "</div>" +
            '<div class="vtt-chud-economy">' + econHtml +
            '<button type="button" class="vtt-chud-btn" data-chud-toggle="sfx" title="切换战斗音效">' + (sfxEnabled ? "🔊" : "🔇") + "</button>" +
            '<button type="button" class="vtt-chud-btn" data-chud-toggle="collapse">' + (collapsed ? "展开 ▲" : "收起 ▼") + "</button>" +
            "</div>" +
            "</div>" +
            '<div class="vtt-chud-mods">' +
            '<div class="vtt-chud-mod-group">' +
            '<span>目标:</span><select class="vtt-chud-select" data-chud-target>' + (targetOpts || '<option value="">无可选目标</option>') + "</select>" +
            '<span class="vtt-chud-seg">' +
            '<button type="button" class="' + (rollMode === "dis" ? "is-active" : "") + '" data-chud-mode="dis">劣势</button>' +
            '<button type="button" class="' + (rollMode === "normal" ? "is-active" : "") + '" data-chud-mode="normal">普通</button>' +
            '<button type="button" class="' + (rollMode === "adv" ? "is-active" : "") + '" data-chud-mode="adv">优势</button>' +
            "</span>" +
            extraMods +
            "</div>" +
            '<div class="vtt-chud-mod-group">' +
            (state.ai_kp_enabled
                ? '<button type="button" class="vtt-chud-chip-toggle' + (aiAutoEnabled ? " is-ai-on" : "") + '" data-chud-toggle="ai_auto" title="开启后每次战桌结算自动请 AI DM 做电影化描写">✦ AI叙事:' + (aiAutoEnabled ? "开" : "关") + "</button>" +
                  (lastHandoffPrompt ? '<button type="button" class="vtt-chud-btn is-ai" data-chud-cmd="narrate_last">请 AI 描写</button>' : "")
                : '<span style="opacity:.65">手动房（无 AI DM）</span>') +
            "</div>" +
            "</div>" +
            '<div class="vtt-chud-dock-body">' +
            '<div class="vtt-chud-tabs">' +
            '<div class="vtt-chud-tab-list">' +
            '<button type="button" class="vtt-chud-tab' + (activeTab === "weapons" ? " is-active" : "") + '" data-chud-tab="weapons">⚔ 武器 (' + (state.weapons || []).length + ")</button>" +
            '<button type="button" class="vtt-chud-tab' + (activeTab === "spells" ? " is-active" : "") + '" data-chud-tab="spells">✦ 法术 (' + (state.spells || []).length + ")</button>" +
            '<button type="button" class="vtt-chud-tab' + (activeTab === "tactical" ? " is-active" : "") + '" data-chud-tab="tactical">🛡 战术动作</button>' +
            '<button type="button" class="vtt-chud-tab' + (activeTab === "features" ? " is-active" : "") + '" data-chud-tab="features">★ 特性/物品 (' + ((state.features || []).length + (state.items || []).length) + ")</button>" +
            "</div>" +
            (slotPills ? '<small style="opacity:.75;padding-bottom:4px">法术位 ' + escapeHtml(slotPills) + "</small>" : "") +
            "</div>" +
            '<div class="vtt-chud-grid">' + renderGrid(ctx) + "</div>" +
            "</div>";
    }

    function renderRailCombatPanel(el, view, hudState, opts) {
        var isDm = Boolean(opts && opts.isDm);
        var active = (hudState && hudState.active) || (view && view.active);
        if (!active) {
            el.innerHTML =
                '<header class="vtt-panel-head"><h3>战斗</h3></header>' +
                '<div class="vtt-empty">' +
                '<i class="fa fa-shield" aria-hidden="true"></i>' +
                "<strong>尚未开始战斗</strong>" +
                "<p>由 AI DM 触发遭遇（dnd5e.start_encounter）或房主开战后，画布上方会展开类 FVTT 先攻条，下方展开武器/法术/战术动作/职业特性行动栏与实时反应窗口。</p>" +
                "</div>";
            return;
        }
        var data = (hudState && hudState.active) ? hudState : view;
        var roundNo = data.round || 1;
        var current = data.current || "";
        var rows = (data.order || []).map(function (item) {
            var cls = ["vtt-init-item"];
            if (current && item.name === current) cls.push("is-current");
            if (item.is_player) cls.push("is-player");
            var exact = item.hp != null && item.max_hp != null;
            var hpText = exact ? (item.hp + "/" + item.max_hp) : (item.hp_tier_label || "—");
            var bHtml = ((item.badges || []).slice(0, 3).map(function (b) {
                return '<span class="vtt-chud-badge-dot">' + escapeHtml(b.label) + "</span>";
            })).join("");
            if (item.concentration) {
                bHtml = '<span class="vtt-chud-badge-dot is-conc">专:' + escapeHtml(item.concentration) + "</span>" + bHtml;
            }
            return (
                '<li class="' + cls.join(" ") + '">' +
                '<span class="vtt-init-roll">' + escapeHtml(item.initiative != null ? item.initiative : "–") + "</span>" +
                '<span class="vtt-init-name">' + escapeHtml(item.name || "？") + (bHtml ? '<div class="vtt-init-badges">' + bHtml + "</div>" : "") + "</span>" +
                '<span class="vtt-init-hp">' + escapeHtml(hpText) + "</span>" +
                "</li>"
            );
        }).join("");
        var bar = '<div class="vtt-rail-combat-bar">';
        if (hudState && hudState.can_end_turn) {
            bar += '<button type="button" class="vtt-chud-btn is-primary" data-rail-cmd="end_turn">结束回合 ⏭</button>';
        } else if (isDm) {
            bar += '<button type="button" class="vtt-chud-btn is-primary" data-rail-cmd="next_turn">下一回合 ⏭</button>';
        }
        bar += '<button type="button" class="vtt-chud-btn" data-rail-cmd="expand_dock">打开行动栏</button>';
        if (isDm) {
            bar += '<button type="button" class="vtt-chud-btn is-danger" data-rail-cmd="end_combat">结束战斗</button>';
        }
        bar += "</div>";
        var logs = ((hudState && hudState.log) || (view && view.log) || []).slice(-8).reverse();
        var logHtml = logs.length
            ? '<ul class="vtt-rail-combat-log">' + logs.map(function (entry) {
                var txt = typeof entry === "string" ? entry : (entry.text || "");
                return "<li>" + escapeHtml(txt) + "</li>";
            }).join("") + "</ul>"
            : "";
        el.innerHTML =
            '<header class="vtt-panel-head"><h3>战斗 · 第 ' + escapeHtml(roundNo) + " 轮</h3></header>" +
            bar +
            '<ol class="vtt-initiative">' + rows + "</ol>" +
            '<p class="vtt-note">当前行动：' + escapeHtml(current || "—") + "</p>" +
            logHtml;
    }

    window.TrpgDnd5eCombatRender = {
        renderStrip: renderStrip,
        renderInterrupts: renderInterrupts,
        renderGrid: renderGrid,
        renderDock: renderDock,
        renderRailCombatPanel: renderRailCombatPanel
    };
})();
