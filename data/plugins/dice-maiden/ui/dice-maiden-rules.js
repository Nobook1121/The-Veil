/**
 * 骰娘模式纯规则与数据归一化模块：角色卡归一化、骰子表达式解析、骰面汇总与本地检定数学。
 */
(function () {
    "use strict";

    var Core = window.TrpgDiceMaidenCore || {};
    var COC_ATTR_LABELS = Core.COC_ATTR_LABELS;
    var DND_ABILITY_LABELS = Core.DND_ABILITY_LABELS;
    var DND_SKILLS = Core.DND_SKILLS;
    var isSafeBgUrl = Core.isSafeBgUrl;
    var sanitizeHex = Core.sanitizeHex;
    var normalizeRuleset = Core.normalizeRuleset;
    var toInt = Core.toInt;
    var abilityMod = Core.abilityMod;

    /** 把账号角色卡 / 导入 JSON 归一为骰娘模式可直接检定的玩家卡条目。 */
    function normalizeCard(raw, sourceLabel) {
        if (!raw || typeof raw !== "object") return null;
        var sheet = (raw.sheet && typeof raw.sheet === "object") ? raw.sheet : raw;
        var ruleset = normalizeRuleset(raw.rulesetId || raw.ruleset_id || raw.sheet_ui || sheet.rulesetId || sheet.ruleset_id);
        var name = String(raw.name || sheet.name || raw.characterName || "未命名角色").trim() || "未命名角色";
        var id = String(raw.id || raw.characterId || raw._id || ("card-" + Date.now() + "-" + Math.random().toString(36).slice(2, 7)));
        var entries = [];
        var seen = Object.create(null);

        function pushEntry(group, label, value, key) {
            var cleanLabel = String(label || "").trim();
            if (!cleanLabel) return;
            var num = Number(value);
            if (!Number.isFinite(num)) return;
            var dedupeKey = group + ":" + cleanLabel.toLowerCase();
            if (seen[dedupeKey]) return;
            seen[dedupeKey] = true;
            entries.push({
                group: group,
                key: String(key || cleanLabel),
                name: cleanLabel,
                value: Math.round(num)
            });
        }

        if (Array.isArray(raw.dmEntries) && raw.dmEntries.length) {
            raw.dmEntries.forEach(function (item) {
                if (item && typeof item === "object") {
                    pushEntry(String(item.group || "技能"), item.name, item.value, item.key);
                }
            });
        } else if (ruleset === "dnd5e") {
            var abilities = sheet.abilities || raw.abilities || {};
            var prof = toInt(sheet.proficiencyBonus != null ? sheet.proficiencyBonus : (raw.proficiencyBonus != null ? raw.proficiencyBonus : Math.ceil((toInt(sheet.level || raw.level, 1) / 4)) + 1), 2);
            var saves = sheet.savingThrows || sheet.saves || raw.savingThrows || {};
            var skillMap = sheet.skills || raw.skills || {};
            var mods = {};

            Object.keys(DND_ABILITY_LABELS).forEach(function (abKey) {
                var label = DND_ABILITY_LABELS[abKey];
                var abRaw = abilities[abKey] != null ? abilities[abKey] : abilities[abKey.toUpperCase()];
                var score = 10;
                if (abRaw && typeof abRaw === "object") {
                    score = toInt(abRaw.value != null ? abRaw.value : (abRaw.score != null ? abRaw.score : abRaw.total), 10);
                } else if (abRaw != null) {
                    score = toInt(abRaw, 10);
                }
                var mod = abilityMod(score);
                mods[abKey] = mod;
                pushEntry("属性", label + "检定", mod, abKey);
            });

            var initVal = sheet.initiative != null ? toInt(sheet.initiative, mods.dex || 0) : (mods.dex || 0);
            pushEntry("属性", "先攻", initVal, "initiative");

            Object.keys(DND_ABILITY_LABELS).forEach(function (abKey) {
                var label = DND_ABILITY_LABELS[abKey];
                var saveRaw = saves[abKey] != null ? saves[abKey] : saves[abKey.toUpperCase()];
                var val = mods[abKey] || 0;
                if (saveRaw && typeof saveRaw === "object") {
                    if (saveRaw.bonus != null || saveRaw.total != null || saveRaw.mod != null) {
                        val = toInt(saveRaw.total != null ? saveRaw.total : (saveRaw.bonus != null ? saveRaw.bonus : saveRaw.mod), val);
                    } else if (saveRaw.proficient) {
                        val += prof;
                    }
                } else if (typeof saveRaw === "boolean") {
                    if (saveRaw) val += prof;
                } else if (typeof saveRaw === "number") {
                    val = Math.round(saveRaw);
                }
                pushEntry("豁免", label + "豁免", val, abKey + "_save");
            });

            DND_SKILLS.forEach(function (spec) {
                var skKey = spec[0];
                var skLabel = spec[1];
                var abKey = spec[2];
                var base = mods[abKey] || 0;
                var camel = skKey.replace(/_([a-z])/g, function (_, c) { return c.toUpperCase(); });
                var skRaw = null;
                if (Array.isArray(skillMap)) {
                    skRaw = skillMap.find(function (item) {
                        var k = String(item && (item.key || item.id || item.name) || "").toLowerCase();
                        return k === skKey || k === camel.toLowerCase() || k === skLabel;
                    });
                } else if (skillMap && typeof skillMap === "object") {
                    skRaw = skillMap[skKey] != null ? skillMap[skKey] : (skillMap[camel] != null ? skillMap[camel] : skillMap[skLabel]);
                }
                var val = base;
                if (skRaw && typeof skRaw === "object") {
                    if (skRaw.total != null || skRaw.bonus != null || skRaw.mod != null) {
                        val = toInt(skRaw.total != null ? skRaw.total : (skRaw.bonus != null ? skRaw.bonus : skRaw.mod), base);
                    } else {
                        var mult = skRaw.expertise ? 2 : (skRaw.proficient ? 1 : (skRaw.half ? 0.5 : (Number(skRaw.value) || 0)));
                        if (mult === 0.5 || mult === 1 || mult === 2) {
                            val = base + Math.floor(prof * mult);
                        } else if (skRaw.value != null && Math.abs(Number(skRaw.value)) > 2) {
                            val = toInt(skRaw.value, base);
                        }
                    }
                } else if (typeof skRaw === "number") {
                    val = Math.round(skRaw);
                } else if (typeof skRaw === "boolean" && skRaw) {
                    val = base + prof;
                }
                pushEntry("技能", skLabel, val, skKey);
            });
        } else {
            // CoC 7e（兼容旧平铺结构与 sheet 封装结构）
            var attrs = sheet.attributes || raw.attributes || sheet.characteristics || raw.characteristics || {};
            var status = sheet.status || raw.status || {};
            var sanVal = status.san != null ? status.san : (status.SAN != null ? status.SAN : (sheet.san != null ? sheet.san : raw.san));
            var luckVal = status.luck != null ? status.luck : (attrs.LUC != null ? attrs.LUC : (attrs.luck != null ? attrs.luck : raw.luck));
            if (sanVal != null) {
                var sanNum = typeof sanVal === "object" ? (sanVal.current != null ? sanVal.current : sanVal.value) : sanVal;
                pushEntry("状态", "理智 (SAN)", sanNum, "SAN");
            }
            if (luckVal != null) {
                var luckNum = typeof luckVal === "object" ? (luckVal.current != null ? luckVal.current : luckVal.value) : luckVal;
                pushEntry("状态", "幸运 (LUC)", luckNum, "LUC");
            }

            Object.keys(COC_ATTR_LABELS).forEach(function (attrKey) {
                if (attrKey === "LUC" && seen["状态:幸运 (luc)"]) return;
                var rawVal = attrs[attrKey] != null ? attrs[attrKey] : attrs[attrKey.toLowerCase()];
                if (rawVal == null) return;
                var num = typeof rawVal === "object" ? (rawVal.value != null ? rawVal.value : rawVal.total) : rawVal;
                pushEntry("属性", COC_ATTR_LABELS[attrKey] + " (" + attrKey + ")", num, attrKey);
            });

            var skillsRaw = sheet.skills || raw.skills || [];
            var skillList = [];
            if (Array.isArray(skillsRaw)) {
                skillsRaw.forEach(function (item) {
                    if (!item || typeof item !== "object") return;
                    var total = item.total != null ? item.total : (item.value != null ? item.value : (
                        toInt(item.base, 0) + toInt(item.occupation, 0) + toInt(item.interest, 0) + toInt(item.growth, 0) + toInt(item.other, 0)
                    ));
                    var label = item.label || item.name || item.displayName || item.skillName || item.key || item.skillKey || "";
                    if (item.specialty || item.specialtyLabel) {
                        var sp = String(item.specialtyLabel || item.specialty).trim();
                        if (sp && String(label).indexOf(sp) === -1) label = label + "（" + sp + "）";
                    }
                    skillList.push({ name: label, value: toInt(total, 0), key: item.skillKey || item.key || label });
                });
            } else if (skillsRaw && typeof skillsRaw === "object") {
                Object.keys(skillsRaw).forEach(function (k) {
                    var item = skillsRaw[k];
                    if (item && typeof item === "object") {
                        var total = item.total != null ? item.total : (item.value != null ? item.value : (
                            toInt(item.base, 0) + toInt(item.occupation, 0) + toInt(item.interest, 0) + toInt(item.growth, 0)
                        ));
                        var label = item.label || item.name || k;
                        skillList.push({ name: label, value: toInt(total, 0), key: k });
                    } else if (Number.isFinite(Number(item))) {
                        skillList.push({ name: k, value: Math.round(Number(item)), key: k });
                    }
                });
            }
            // 按数值降序，方便快速找到角色擅长技能
            skillList.sort(function (a, b) { return b.value - a.value; });
            skillList.forEach(function (sk) {
                pushEntry("技能", sk.name, sk.value, sk.key);
            });
        }

        if (!entries.length) {
            if (ruleset === "dnd5e") {
                pushEntry("属性", "力量检定", 0, "str");
                pushEntry("属性", "敏捷检定", 0, "dex");
                pushEntry("技能", "察觉", 2, "perception");
            } else {
                pushEntry("状态", "理智 (SAN)", 50, "SAN");
                pushEntry("状态", "幸运 (LUC)", 50, "LUC");
                pushEntry("技能", "侦查", 50, "侦查");
            }
        }

        return {
            id: id,
            characterId: raw.characterId || (sourceLabel === "library" ? id : ""),
            name: name,
            ruleset: ruleset,
            source: sourceLabel || raw.source || "local",
            dmEntries: entries
        };
    }

    /** 解析快捷手填文本（每行「名称 数值」或「名称: +5」）。 */
    function parseManualEntries(text, ruleset) {
        var entries = [];
        String(text || "").split(/\r?\n/).forEach(function (line) {
            var trimmed = line.trim();
            if (!trimmed) return;
            var match = /^(.+?)[\s:：=]+([+-]?\d+)\s*%?$/.exec(trimmed);
            if (!match) return;
            var label = match[1].trim();
            var value = parseInt(match[2], 10);
            if (!label || !Number.isFinite(value)) return;
            var group = "技能";
            if (ruleset === "coc7" && /^(SAN|理智|LUC|幸运)$/i.test(label)) group = "状态";
            if (ruleset === "dnd5e" && /豁免/.test(label)) group = "豁免";
            entries.push({ group: group, key: label, name: label, value: value });
        });
        return entries;
    }

    function defaultSettings() {
        return {
            bgMode: "preset", // preset | skin | color | image
            bgPreset: "site-theme",
            bgSkinUrl: "",
            bgColor: "#16332c",
            bgImageUrl: "",
            bgDim: 22,
            bgBlur: 0,
            dicePreset: "theme",
            diceBody: "",
            diceText: "",
            diceEdge: "",
            soundEnabled: true,
            soundProfile: "wood",
            soundVolume: 78,
            soundCustomUrl: "",
            haptics: true,
            tapTableToRoll: false
        };
    }

    function parseExpressionToPlan(rawExpr, options) {
        var opts = options || {};
        if (opts.mode === "percentile") {
            var bonus = Math.max(0, Math.min(2, toInt(opts.bonus, 0)));
            var penalty = Math.max(0, Math.min(2, toInt(opts.penalty, 0)));
            var groups = [
                { role: "tens", type: "d10", count: 1, faces: [], labels: [] },
                { role: "ones", type: "d10", count: 1, faces: [], labels: [] }
            ];
            if (bonus > 0) groups.push({ role: "candidate", type: "d10", count: bonus, faces: [], labels: [] });
            else if (penalty > 0) groups.push({ role: "candidate", type: "d10", count: penalty, faces: [], labels: [] });
            return {
                mode: "percentile",
                expression: "1d100",
                count: 1,
                sides: 100,
                bonus_dice: bonus,
                penalty_dice: penalty,
                candidates: [],
                groups: groups,
                selected: null,
                check: opts.check || null
            };
        }

        if (opts.mode === "d20" && (opts.advantage || opts.disadvantage)) {
            return {
                mode: "standard",
                expression: "2d20",
                count: 2,
                sides: 20,
                bonus_dice: 0,
                penalty_dice: 0,
                candidates: [],
                groups: [{ role: "normal", type: "d20", count: 2, faces: [], labels: [] }],
                selected: null,
                check: opts.check || null
            };
        }

        var compact = String(rawExpr || "1d100").replace(/\s+/g, "").toLowerCase();
        var parts = compact.split("+").filter(Boolean);
        var groupsOut = [];
        var flatBonus = 0;
        var totalDice = 0;
        var singleSides = 0;
        var termCount = 0;

        for (var i = 0; i < parts.length; i += 1) {
            var token = parts[i];
            var subSplit = token.split("-");
            for (var j = 0; j < subSplit.length; j += 1) {
                var piece = subSplit[j];
                if (!piece) continue;
                var sign = j === 0 ? 1 : -1;
                var dm = /^(\d*)d(\d+)$/.exec(piece);
                if (dm && sign === 1) {
                    var rawCount = dm[1] === "" ? 1 : parseInt(dm[1], 10);
                    if (!Number.isFinite(rawCount) || rawCount < 1 || rawCount > 20) {
                        throw new Error("单组骰子数量需在 1–20 之间");
                    }
                    var count = rawCount;
                    var sides = parseInt(dm[2], 10);
                    if ([4, 6, 8, 10, 12, 20, 100].indexOf(sides) === -1) {
                        throw new Error("3D 物理骰桌仅支持 d4 / d6 / d8 / d10 / d12 / d20 / d100");
                    }
                    if (sides === 100) {
                        for (var k = 0; k < count; k += 1) {
                            groupsOut.push({ role: "tens", type: "d10", count: 1, faces: [], labels: [] });
                            groupsOut.push({ role: "ones", type: "d10", count: 1, faces: [], labels: [] });
                        }
                    } else {
                        groupsOut.push({ role: "normal", type: "d" + sides, count: count, faces: [], labels: [] });
                    }
                    totalDice += count;
                    singleSides = sides;
                    termCount += 1;
                } else if (/^\d+$/.test(piece)) {
                    flatBonus += sign * parseInt(piece, 10);
                } else {
                    throw new Error("无效表达式，请输入如 1d100、2d6+3 或 1d20");
                }
            }
        }

        if (!groupsOut.length) {
            throw new Error("请至少选择一枚骰子");
        }
        var physicalCount = groupsOut.reduce(function (acc, g) { return acc + g.count; }, 0);
        var limit = window.innerWidth < 720 ? 12 : 20;
        if (physicalCount > limit) {
            throw new Error("单次最多投掷 " + limit + " 枚物理骰子（d100 占 2 枚 d10）");
        }

        return {
            mode: (termCount === 1 && singleSides === 100 && totalDice === 1 && flatBonus === 0) ? "percentile" : "standard",
            expression: compact,
            count: totalDice,
            sides: termCount === 1 ? singleSides : 0,
            bonus_dice: 0,
            penalty_dice: 0,
            flat_bonus: flatBonus,
            candidates: [],
            groups: groupsOut,
            selected: null,
            check: opts.check || null
        };
    }

    function summarizeFaces(plan, faces, opts) {
        var o = opts || {};
        var groups = plan.groups || [];
        if (plan.mode === "percentile" && faces.length >= 2) {
            var tensMain = Number(faces[0]) % 10;
            var ones = Number(faces[1]) % 10;
            var extraCount = Math.max(plan.bonus_dice || 0, plan.penalty_dice || 0);
            var tensList = [tensMain];
            for (var i = 0; i < extraCount && 2 + i < faces.length; i += 1) {
                tensList.push(Number(faces[2 + i]) % 10);
            }
            var candidates = tensList.map(function (t) {
                return (t === 0 && ones === 0) ? 100 : (t * 10 + ones);
            });
            var chosen = candidates[0];
            if ((plan.bonus_dice || 0) > 0) chosen = Math.min.apply(null, candidates);
            else if ((plan.penalty_dice || 0) > 0) chosen = Math.max.apply(null, candidates);
            var labels = [String(tensMain * 10).padStart(2, "0"), String(ones)].concat(
                tensList.slice(1).map(function (t) { return String(t * 10).padStart(2, "0"); })
            );
            return {
                kind: "d100",
                value: chosen,
                rawRolls: candidates,
                faces: faces.slice(),
                labels: labels,
                bonus: plan.bonus_dice || 0,
                penalty: plan.penalty_dice || 0,
                expression: plan.expression || "1d100"
            };
        }

        var cursor = 0;
        var sum = 0;
        var parts = [];
        var d20List = [];
        for (var gIdx = 0; gIdx < groups.length; gIdx += 1) {
            var g = groups[gIdx];
            if (g.role === "tens" && groups[gIdx + 1] && groups[gIdx + 1].role === "ones") {
                var t = Number(faces[cursor] || 0) % 10;
                var u = Number(faces[cursor + 1] || 0) % 10;
                var val100 = (t === 0 && u === 0) ? 100 : t * 10 + u;
                sum += val100;
                parts.push("d100:" + val100);
                cursor += 2;
                gIdx += 1;
                continue;
            }
            for (var c = 0; c < g.count; c += 1) {
                var fv = Number(faces[cursor++] || 1);
                sum += fv;
                parts.push(g.type + ":" + fv);
                if (g.type === "d20") d20List.push(fv);
            }
        }
        var flatBonus = Number(plan.flat_bonus || 0);
        var total = sum + flatBonus;
        var isSingleD20 = groups.length === 1 && groups[0].type === "d20" && (groups[0].count === 1 || (groups[0].count === 2 && (o.advantage || o.disadvantage)));
        if (isSingleD20 && d20List.length === 2 && (o.advantage || o.disadvantage)) {
            total = (o.advantage ? Math.max(d20List[0], d20List[1]) : Math.min(d20List[0], d20List[1])) + flatBonus;
        }
        return {
            kind: isSingleD20 ? "d20" : "generic",
            value: total,
            rawRolls: d20List.length ? d20List : faces.slice(),
            faces: faces.slice(),
            labels: parts,
            flatBonus: flatBonus,
            advantage: Boolean(o.advantage),
            disadvantage: Boolean(o.disadvantage),
            expression: plan.expression || ""
        };
    }

    /** 本地兜底检定（与 entry.py 保持一致，网络异常时仍可立即给出结论）。 */
    function localEvaluateCheck(req) {
        if (req.ruleset_id === "dnd5e") {
            var mod = toInt(req.modifier, 0);
            var rolls = (req.faces && req.faces.length ? req.faces : [req.roll || 10]).slice(0, 2).map(function (v) { return toInt(v, 10); });
            var nat = rolls[0];
            if (req.advantage && rolls.length >= 2) nat = Math.max(rolls[0], rolls[1]);
            else if (req.disadvantage && rolls.length >= 2) nat = Math.min(rolls[0], rolls[1]);
            var total = nat + mod;
            var dc = (req.dc !== "" && req.dc != null) ? toInt(req.dc, 10) : null;
            var success = dc != null ? total >= dc : null;
            var level = nat === 20 ? "critical" : (nat === 1 ? "fumble" : (success === true ? "regular" : (success === false ? "failure" : null)));
            var verdict = dc != null
                ? ((nat === 20 ? "自然 20 · " : (nat === 1 ? "自然 1 · " : "")) + (success ? "通过 DC " + dc : "未通过 DC " + dc))
                : (nat === 20 ? "自然 20" : (nat === 1 ? "自然 1" : "总计 " + total));
            var modStr = mod >= 0 ? ("+" + mod) : String(mod);
            return {
                ruleset_id: "dnd5e",
                check_name: req.check_name,
                player_name: req.player_name,
                roll: nat,
                natural: nat,
                rolls: rolls,
                modifier: mod,
                total: total,
                target: dc,
                success: success,
                success_level: level,
                verdict: verdict,
                summary: req.check_name + "：" + nat + " " + modStr + " = " + total
            };
        }
        var target = Math.max(0, Math.min(100, toInt(req.target, 50)));
        var diff = req.difficulty || "regular";
        var hard = Math.floor(target / 2);
        var extreme = Math.floor(target / 5);
        var threshold = diff === "hard" ? hard : (diff === "extreme" ? extreme : target);
        var rollVal = Math.max(1, Math.min(100, toInt(req.roll, 50)));
        var fumble = target >= 50 ? 100 : 96;
        var achieved = rollVal <= 1 ? "critical"
            : (rollVal >= fumble && rollVal > threshold ? "fumble"
                : (extreme > 0 && rollVal <= extreme ? "extreme"
                    : (hard > 0 && rollVal <= hard ? "hard"
                        : (rollVal <= target ? "regular" : "failure"))));
        var rank = { fumble: -1, failure: 0, regular: 1, hard: 2, extreme: 3, critical: 4 };
        var reqRank = { regular: 1, hard: 2, extreme: 3 }[diff] || 1;
        var ok = rank[achieved] >= reqRank;
        var eff = ok ? achieved : (achieved === "fumble" ? "fumble" : "failure");
        var labels = { critical: "大成功", extreme: "极难成功", hard: "困难成功", regular: "成功", failure: "失败", fumble: "大失败" };
        var diffLabel = { regular: "普通", hard: "困难", extreme: "极难" }[diff] || "普通";
        return {
            ruleset_id: "coc7",
            check_name: req.check_name,
            player_name: req.player_name,
            roll: rollVal,
            total: rollVal,
            target: threshold,
            base_target: target,
            difficulty: diff,
            difficulty_label: diffLabel,
            success: ok,
            success_level: eff,
            verdict: labels[eff] || (ok ? "成功" : "失败"),
            summary: req.check_name + "（" + diffLabel + " " + threshold + "）→ " + rollVal
        };
    }

    window.TrpgDiceMaidenRules = {
        normalizeCard: normalizeCard,
        parseManualEntries: parseManualEntries,
        defaultSettings: defaultSettings,
        parseExpressionToPlan: parseExpressionToPlan,
        summarizeFaces: summarizeFaces,
        localEvaluateCheck: localEvaluateCheck
    };
})();
