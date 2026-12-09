/**
 * 骰娘模式插件前端（app.shell 槽位，入口装配与交互控制）。
 * Core / Rules / Views 已拆至同目录 dice-maiden-{core,rules,views}.js。
 */
(function () {
    "use strict";

    var Core = window.TrpgDiceMaidenCore || {};
    var Rules = window.TrpgDiceMaidenRules || {};
    var Views = window.TrpgDiceMaidenViews || {};

    var API_BASE = Core.API_BASE;
    var STORAGE_ACTIVE = Core.STORAGE_ACTIVE;
    var STORAGE_SETTINGS = Core.STORAGE_SETTINGS;
    var STORAGE_CARDS = Core.STORAGE_CARDS;
    var STORAGE_HISTORY = Core.STORAGE_HISTORY;
    var DIE_TYPES = Core.DIE_TYPES;
    var TABLE_THEMES = Core.TABLE_THEMES;
    var DICE_PRESETS = Core.DICE_PRESETS;
    var GESTURE_LABELS = Core.GESTURE_LABELS;

    var resolveUserId = Core.resolveUserId;
    var escapeHtml = Core.escapeHtml;
    var isSafeBgUrl = Core.isSafeBgUrl;
    var readJsonStorage = Core.readJsonStorage;
    var writeJsonStorage = Core.writeJsonStorage;
    var randomSeed = Core.randomSeed;
    var loadDice3DBundle = Core.loadDice3DBundle;
    var apiPost = Core.apiPost;
    var apiGet = Core.apiGet;
    var uploadFile = Core.uploadFile;
    var readCssVar = Core.readCssVar;
    var readableOn = Core.readableOn;
    var toInt = Core.toInt;

    var normalizeCard = Rules.normalizeCard;
    var defaultSettings = Rules.defaultSettings;
    var parseExpressionToPlan = Rules.parseExpressionToPlan;
    var summarizeFaces = Rules.summarizeFaces;
    var localEvaluateCheck = Rules.localEvaluateCheck;

    function mountDiceMaiden(ctx) {
        var userId = resolveUserId(ctx);
        var unmounted = false;
        var checkSeq = 0;
        var rollSeq = 0;
        var settings = Object.assign(defaultSettings(), readJsonStorage(STORAGE_SETTINGS, {}, userId));
        var cards = readJsonStorage(STORAGE_CARDS, [], userId);
        if (!Array.isArray(cards)) cards = [];
        cards = cards.map(function (c) { return normalizeCard(c, c && c.source); }).filter(Boolean);
        var history = readJsonStorage(STORAGE_HISTORY, [], userId);
        if (!Array.isArray(history)) history = [];

        var active = false;
        var zen = false;
        var rolling = false;
        var drawerTab = ""; // "" | "cards" | "appearance" | "history"
        var dicePool = { d100: 1 };
        var customExpr = "1d100";
        var cocDiff = "regular";
        var cocMod = 0; // -2..+2（负为惩罚骰，正为奖励骰）
        var dndAdv = "normal"; // normal | adv | dis
        var dndDc = "";
        var selectedCardId = cards.length ? cards[0].id : "";
        var selectedEntry = null; // { cardId, name, key, value, ruleset }
        var cardSearch = "";
        var showLibraryPicker = false;
        var showManualForm = false;
        var libraryCards = null;
        var tableSkins = [];
        var lastRoll = null; // 最近一次停在桌面的物理骰子结果
        var lastCheck = null;
        var lastSource = "button";
        var dice3d = null;
        var themeObserver = null;

        var audio = window.TrpgDiceMaidenAudio
            ? window.TrpgDiceMaidenAudio.create(function (rel) { return ctx.assetUrl(rel); })
            : null;

        function syncAudioConfig() {
            if (!audio) return;
            var rawVol = Number(settings.soundVolume);
            var volPct = Number.isFinite(rawVol) ? rawVol : 78;
            audio.configure({
                enabled: Boolean(settings.soundEnabled),
                profile: settings.soundProfile || "wood",
                volume: Math.max(0, Math.min(1, volPct / 100)),
                customUrl: settings.soundCustomUrl || "",
                haptics: Boolean(settings.haptics)
            });
        }
        syncAudioConfig();

        function saveSettings() {
            writeJsonStorage(STORAGE_SETTINGS, settings, userId);
            syncAudioConfig();
        }

        function saveCards() {
            writeJsonStorage(STORAGE_CARDS, cards, userId);
        }

        function saveHistory() {
            writeJsonStorage(STORAGE_HISTORY, history.slice(0, 60), userId);
        }

        function activeCard() {
            if (!cards.length) return null;
            return cards.find(function (c) { return c.id === selectedCardId; }) || cards[0];
        }

        // 挂载侧栏与移动端顶栏入口
        var sidebarAction = ctx.addSidebarAction({
            id: "diceMaidenSidebarBtn",
            label: "骰娘模式",
            icon: "fa fa-cube",
            title: "开启纯净物理骰桌（骰娘模式）",
            onClick: function () { toggle(); }
        });
        var mobileAction = ctx.addMobileBarAction({
            id: "diceMaidenMobileBtn",
            label: "骰娘",
            icon: "fa fa-cube",
            title: "骰娘模式",
            onClick: function () { toggle(); }
        });

        // 构建全屏骰桌根容器（直接挂在 body 下）
        var root = document.createElement("div");
        root.id = "diceMaidenRoot";
        root.className = "dm-root";
        root.hidden = true;
        root.setAttribute("role", "region");
        root.setAttribute("aria-label", "骰娘模式物理骰桌");
        root.innerHTML = Views.buildShellMarkup();
        document.body.appendChild(root);

        var bgEl = root.querySelector("#dmBg");
        var bgDimEl = root.querySelector("#dmBgDim");
        var stageEl = root.querySelector("#dmStage");
        var idleHintEl = root.querySelector("#dmIdleHint");
        var resultCardEl = root.querySelector("#dmResultCard");
        var dockContextEl = root.querySelector("#dmDockContext");
        var diceRowEl = root.querySelector("#dmDiceRow");
        var exprInputEl = root.querySelector("#dmExprInput");
        var throwBtnEl = root.querySelector("#dmThrowBtn");
        var throwLabelEl = root.querySelector("#dmThrowLabel");
        var cardsCountEl = root.querySelector("#dmCardsCount");
        var soundBtnEl = root.querySelector("#dmSoundBtn");
        var drawerEl = root.querySelector("#dmDrawer");
        var drawerBackdropEl = root.querySelector("#dmDrawerBackdrop");
        var drawerTitleEl = root.querySelector("#dmDrawerTitle");
        var drawerBodyEl = root.querySelector("#dmDrawerBody");
        var importCardInput = root.querySelector("#dmImportCardInput");
        var bgUploadInput = root.querySelector("#dmBgUploadInput");
        var sfxUploadInput = root.querySelector("#dmSfxUploadInput");


        var viewBridge = {
            els: {
                root: root,
                bgEl: bgEl,
                bgDimEl: bgDimEl,
                diceRowEl: diceRowEl,
                dockContextEl: dockContextEl,
                exprInputEl: exprInputEl,
                throwLabelEl: throwLabelEl,
                resultCardEl: resultCardEl,
                drawerTitleEl: drawerTitleEl,
                drawerBodyEl: drawerBodyEl,
                importCardInput: importCardInput,
                bgUploadInput: bgUploadInput,
                sfxUploadInput: sfxUploadInput
            },
            ctx: ctx,
            isUnmounted: function () { return unmounted; },
            getState: function () {
                return {
                    lastRoll: lastRoll,
                    lastCheck: lastCheck,
                    lastSource: lastSource,
                    showLibraryPicker: showLibraryPicker,
                    showManualForm: showManualForm,
                    libraryCards: libraryCards,
                    drawerTab: drawerTab,
                    cards: cards,
                    selectedCardId: selectedCardId,
                    cocDiff: cocDiff,
                    cocMod: cocMod,
                    dndAdv: dndAdv,
                    dndDc: dndDc,
                    cardSearch: cardSearch,
                    selectedEntry: selectedEntry,
                    settings: settings,
                    tableSkins: tableSkins,
                    history: history,
                    audio: audio,
                    dice3d: dice3d,
                    dicePool: dicePool,
                    rolling: rolling,
                    customExpr: customExpr
                };
            },
            setState: function (patch) {
                if (!patch) return;
                if ("lastRoll" in patch) lastRoll = patch.lastRoll;
                if ("lastCheck" in patch) lastCheck = patch.lastCheck;
                if ("lastSource" in patch) lastSource = patch.lastSource;
                if ("showLibraryPicker" in patch) showLibraryPicker = patch.showLibraryPicker;
                if ("showManualForm" in patch) showManualForm = patch.showManualForm;
                if ("libraryCards" in patch) libraryCards = patch.libraryCards;
                if ("drawerTab" in patch) drawerTab = patch.drawerTab;
                if ("cards" in patch) cards = patch.cards;
                if ("selectedCardId" in patch) selectedCardId = patch.selectedCardId;
                if ("cocDiff" in patch) cocDiff = patch.cocDiff;
                if ("cocMod" in patch) cocMod = patch.cocMod;
                if ("dndAdv" in patch) dndAdv = patch.dndAdv;
                if ("dndDc" in patch) dndDc = patch.dndDc;
                if ("cardSearch" in patch) cardSearch = patch.cardSearch;
                if ("selectedEntry" in patch) selectedEntry = patch.selectedEntry;
                if ("history" in patch) history = patch.history;
            },
            activeCard: activeCard,
            currentRollMode: currentRollMode,
            resolvedDiceColors: resolvedDiceColors,
            saveCards: saveCards,
            saveSettings: saveSettings,
            saveHistory: saveHistory,
            syncCardsBadge: syncCardsBadge,
            syncSoundButton: syncSoundButton,
            applyVisualTheme: applyVisualTheme,
            renderDockContext: renderDockContext,
            renderDrawer: renderDrawer,
            evaluateCurrentRollWithEntry: evaluateCurrentRollWithEntry
        };

        function resolvedDiceColors() {
            return Views.resolvedDiceColors(viewBridge);
        }

        function applyVisualTheme() {
            Views.applyVisualTheme(viewBridge);
        }

        function syncSoundButton() {
            var on = Boolean(settings.soundEnabled);
            soundBtnEl.innerHTML = on
                ? '<i class="fa fa-volume-up" aria-hidden="true"></i>'
                : '<i class="fa fa-volume-off" aria-hidden="true"></i>';
            soundBtnEl.classList.toggle("is-active", on);
            soundBtnEl.title = on ? "投骰音效：已开启（点击静音）" : "投骰音效：已静音（点击开启）";
        }

        function syncCardsBadge() {
            if (cards.length > 0) {
                cardsCountEl.textContent = String(cards.length);
                cardsCountEl.hidden = false;
            } else {
                cardsCountEl.hidden = true;
            }
        }

        function exprFromPool() {
            var parts = [];
            DIE_TYPES.forEach(function (t) {
                var n = Number(dicePool[t] || 0);
                if (n > 0) parts.push(n + t);
            });
            return parts.join("+") || "1d100";
        }

        function renderDiceRow() {
            Views.renderDiceRow(viewBridge);
        }

        function currentRollMode() {
            if (selectedEntry) {
                return selectedEntry.ruleset === "dnd5e" ? "d20" : "percentile";
            }
            var expr = String(exprInputEl.value || customExpr).trim().toLowerCase();
            if (expr === "1d100" || expr === "d100") return "percentile";
            if (expr === "1d20" || expr === "d20") return "d20";
            return "generic";
        }

        function renderDockContext() {
            Views.renderDockContext(viewBridge);
        }

        function renderResultCard() {
            Views.renderResultCard(viewBridge);
        }
        function evaluateCurrentRollWithEntry(entry, card, recordHistory) {
            if (unmounted || !lastRoll || !entry || !card) return Promise.resolve(null);
            var compatible = (entry.ruleset === "coc7" && lastRoll.kind === "d100")
                || (entry.ruleset === "dnd5e" && lastRoll.kind === "d20");
            if (!compatible) return Promise.resolve(null);

            var seq = ++checkSeq;
            var rollRef = lastRoll;
            var payload = {
                ruleset_id: entry.ruleset,
                character_id: card.characterId || "",
                player_name: card.name,
                check_name: entry.name,
                roll: lastRoll.value,
                faces: lastRoll.faces,
                target: entry.ruleset === "coc7" ? entry.value : undefined,
                difficulty: cocDiff,
                bonus_dice: lastRoll.bonus || 0,
                penalty_dice: lastRoll.penalty || 0,
                modifier: entry.ruleset === "dnd5e" ? entry.value : undefined,
                dc: entry.ruleset === "dnd5e" ? dndDc : undefined,
                advantage: Boolean(lastRoll.advantage),
                disadvantage: Boolean(lastRoll.disadvantage)
            };

            return apiPost(API_BASE + "/check", payload)
                .then(function (resp) {
                    return (resp && resp.success && resp.data) ? resp.data : localEvaluateCheck(payload);
                })
                .catch(function () {
                    return localEvaluateCheck(payload);
                })
                .then(function (result) {
                    if (unmounted || seq !== checkSeq || lastRoll !== rollRef) return null;
                    lastCheck = result;
                    renderResultCard();
                    if (recordHistory) {
                        pushHistory(lastRoll, result, lastSource);
                    }
                    if (window.TrpgThemeFx && result) {
                        if (result.success_level === "critical") {
                            window.TrpgThemeFx.emit("critical_success", { label: result.check_name });
                        } else if (result.success_level === "fumble") {
                            window.TrpgThemeFx.emit("fumble", { label: result.check_name });
                        }
                    }
                    return result;
                });
        }

        function pushHistory(rollInfo, checkInfo, source) {
            history.unshift({
                at: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }),
                expression: rollInfo.expression,
                value: checkInfo ? checkInfo.total : rollInfo.value,
                verdict: checkInfo ? checkInfo.verdict : "",
                level: checkInfo ? (checkInfo.success_level || "") : "",
                success: checkInfo ? checkInfo.success : null,
                label: checkInfo
                    ? ((checkInfo.player_name ? checkInfo.player_name + " · " : "") + checkInfo.check_name)
                    : String(rollInfo.expression || "").toUpperCase(),
                source: GESTURE_LABELS[source] || "投掷"
            });
            if (history.length > 60) history.length = 60;
            saveHistory();
            if (drawerTab === "history") renderDrawer();
        }

        function ensure3D() {
            if (dice3d) return Promise.resolve(dice3d);
            return loadDice3DBundle().then(function (ok) {
                if (!ok || !window.TrpgDice3D) {
                    throw new Error("dice3d_bundle_missing");
                }
                if (dice3d) return dice3d;
                stageEl.innerHTML = "";
                var colors = resolvedDiceColors();
                var basePlan = parseExpressionToPlan("1d100", { mode: "percentile" });
                dice3d = window.TrpgDice3D.create(stageEl, {
                    plan: basePlan,
                    colors: colors,
                    fitViewport: true,
                    backgroundTransparent: true,
                    maxDice: window.innerWidth < 720 ? 12 : 20,
                    onCollide: function (ev) {
                        if (audio) audio.onCollide(ev);
                    },
                    // 预留给后续骰塔 / 木块障碍物（见 docs/todolist.md）
                    obstacles: []
                });
                return dice3d;
            });
        }

        function roll(impulse) {
            if (!active) return Promise.resolve(null);
            if (rolling) return Promise.resolve(null);

            if (audio) audio.unlock();
            var mode = currentRollMode();
            var plan;
            try {
                if (mode === "percentile") {
                    plan = parseExpressionToPlan("1d100", {
                        mode: "percentile",
                        bonus: cocMod > 0 ? cocMod : 0,
                        penalty: cocMod < 0 ? -cocMod : 0,
                        check: selectedEntry ? { name: selectedEntry.name, difficulty: cocDiff, target: selectedEntry.value } : null
                    });
                } else if (mode === "d20" && (dndAdv === "adv" || dndAdv === "dis")) {
                    plan = parseExpressionToPlan("2d20", {
                        mode: "d20",
                        advantage: dndAdv === "adv",
                        disadvantage: dndAdv === "dis",
                        check: selectedEntry ? { name: selectedEntry.name, target: dndDc ? toInt(dndDc, 10) : null } : null
                    });
                } else {
                    var expr = String(exprInputEl.value || customExpr || "1d100").trim();
                    plan = parseExpressionToPlan(expr, {});
                    customExpr = expr;
                }
            } catch (err) {
                ctx.notify(err && err.message ? err.message : "骰子表达式无效", "error");
                return Promise.resolve(null);
            }

            var rSeq = ++rollSeq;
            rolling = true;
            throwBtnEl.disabled = true;
            idleHintEl.hidden = true;
            lastSource = (impulse && impulse.kind) ? impulse.kind : "button";
            lastCheck = null;
            renderDockContext();

            if (audio) audio.playThrowStart(lastSource);

            return ensure3D().then(function (instance) {
                if (unmounted || rSeq !== rollSeq) return null;
                var rollImpulse = impulse && typeof impulse === "object"
                    ? impulse
                    : { kind: "button", power: 1.08 };
                var seed = randomSeed();
                return instance.roll(
                    { faces: [], labels: [], groups: [], mode: plan.mode, expression: plan.expression },
                    seed,
                    { plan: plan, impulse: rollImpulse }
                ).then(function (faces) {
                    if (unmounted || rSeq !== rollSeq || !faces || !faces.length) return null;
                    lastRoll = summarizeFaces(plan, faces, {
                        advantage: dndAdv === "adv",
                        disadvantage: dndAdv === "dis"
                    });
                    var card = activeCard();
                    if (selectedEntry && card && selectedEntry.cardId === card.id) {
                        return evaluateCurrentRollWithEntry(selectedEntry, card, true).then(function () {
                            return lastRoll;
                        });
                    }
                    renderResultCard();
                    pushHistory(lastRoll, null, lastSource);
                    return lastRoll;
                });
            }).catch(function (err) {
                if (unmounted || rSeq !== rollSeq) return null;
                console.warn("dice-maiden 3d roll failed", err);
                stageEl.innerHTML = '<div class="dm-stage-fallback">'
                    + '<i class="fa fa-exclamation-triangle fa-2x" aria-hidden="true"></i>'
                    + '<div>3D 物理骰桌初始化失败（需要浏览器支持 WebGL）</div>'
                    + '<small>' + escapeHtml(err && err.message ? err.message : String(err)) + '</small>'
                    + '</div>';
                ctx.notify("无法启动 3D 物理骰桌，请确认浏览器已开启 WebGL。", "error");
                return null;
            }).finally(function () {
                if (unmounted || rSeq !== rollSeq) return;
                rolling = false;
                throwBtnEl.disabled = false;
                renderDockContext();
            });
        }

        function clearTable() {
            if (rolling) return;
            if (dice3d && typeof dice3d.clearDice === "function") {
                dice3d.clearDice();
            } else if (dice3d && typeof dice3d.showTable === "function") {
                dice3d.showTable();
            }
            lastRoll = null;
            lastCheck = null;
            idleHintEl.hidden = false;
            renderResultCard();
        }

        function openDrawer(tab) {
            if (drawerTab === tab && !drawerEl.hidden) {
                closeDrawer();
                return;
            }
            drawerTab = tab;
            drawerEl.hidden = false;
            drawerBackdropEl.hidden = false;
            root.querySelector("#dmCardsBtn").classList.toggle("is-active", tab === "cards");
            root.querySelector("#dmAppearBtn").classList.toggle("is-active", tab === "appearance");
            root.querySelector("#dmHistoryBtn").classList.toggle("is-active", tab === "history");
            if (tab === "appearance" && !tableSkins.length) {
                apiGet("/api/dice-textures").then(function (resp) {
                    if (resp && resp.success && resp.data && Array.isArray(resp.data.table_skins)) {
                        tableSkins = resp.data.table_skins.filter(function (s) { return s && s.enabled !== false; });
                        if (drawerTab === "appearance") renderDrawer();
                    }
                }).catch(function () {});
            }
            renderDrawer();
        }

        function closeDrawer() {
            drawerTab = "";
            drawerEl.hidden = true;
            drawerBackdropEl.hidden = true;
            root.querySelector("#dmCardsBtn").classList.remove("is-active");
            root.querySelector("#dmAppearBtn").classList.remove("is-active");
            root.querySelector("#dmHistoryBtn").classList.remove("is-active");
        }

        function selectCardEntry(card, entry, rollImmediately) {
            selectedCardId = card.id;
            selectedEntry = {
                cardId: card.id,
                name: entry.name,
                key: entry.key,
                value: entry.value,
                ruleset: card.ruleset
            };
            if (card.ruleset === "dnd5e") {
                dicePool = { d20: 1 };
                customExpr = "1d20";
                exprInputEl.value = "1d20";
            } else {
                dicePool = { d100: 1 };
                customExpr = "1d100";
                exprInputEl.value = "1d100";
            }
            renderDiceRow();
            renderDockContext();

            if (rollImmediately) {
                if (window.innerWidth <= 768) closeDrawer();
                roll({ kind: "button", power: 1.12 });
                return;
            }
            // 若桌面上已有匹配的物理骰子结果，直接用该玩家卡技能给出检定结果（不重投）
            if (lastRoll) {
                var ok = (card.ruleset === "coc7" && lastRoll.kind === "d100")
                    || (card.ruleset === "dnd5e" && lastRoll.kind === "d20");
                if (ok) {
                    evaluateCurrentRollWithEntry(selectedEntry, card, true).then(function (res) {
                        if (res && window.innerWidth <= 768) {
                            ctx.notify(card.name + " · " + entry.name + "：" + res.verdict + "（" + res.total + "）", res.success === false ? "warning" : "success");
                        }
                    });
                }
            }
            if (drawerTab === "cards") renderDrawer();
        }

        function renderDrawer() {
            if (drawerTab === "cards") Views.renderCardsDrawer(viewBridge);
            else if (drawerTab === "appearance") Views.renderAppearanceDrawer(viewBridge);
            else if (drawerTab === "history") Views.renderHistoryDrawer(viewBridge);
        }
        // 事件绑定
        root.querySelector("#dmExitBtn").addEventListener("click", function () { close(); });
        root.querySelector("#dmCardsBtn").addEventListener("click", function () { openDrawer("cards"); });
        root.querySelector("#dmAppearBtn").addEventListener("click", function () { openDrawer("appearance"); });
        root.querySelector("#dmHistoryBtn").addEventListener("click", function () { openDrawer("history"); });
        root.querySelector("#dmSoundBtn").addEventListener("click", function () {
            settings.soundEnabled = !settings.soundEnabled;
            saveSettings();
            syncSoundButton();
        });
        root.querySelector("#dmZenBtn").addEventListener("click", function () {
            zen = true;
            root.classList.add("is-zen");
            closeDrawer();
        });
        root.querySelector("#dmZenRestore").addEventListener("click", function () {
            zen = false;
            root.classList.remove("is-zen");
        });
        drawerBackdropEl.addEventListener("click", closeDrawer);
        root.querySelector("#dmDrawerClose").addEventListener("click", closeDrawer);
        root.querySelector("#dmClearBtn").addEventListener("click", clearTable);
        throwBtnEl.addEventListener("click", function () { roll({ kind: "button", power: 1.1 }); });

        stageEl.addEventListener("click", function () {
            if (settings.tapTableToRoll || zen) {
                roll({ kind: "tap", power: 1.08 });
            }
        });

        resultCardEl.addEventListener("click", function (ev) {
            if (ev.target && ev.target.closest("[data-dm-open-cards]")) {
                openDrawer("cards");
            }
        });

        diceRowEl.addEventListener("click", function (ev) {
            var decEl = ev.target && ev.target.closest("[data-dm-die-dec]");
            if (decEl) {
                ev.stopPropagation();
                var dt = decEl.getAttribute("data-dm-die-dec");
                if ((dicePool[dt] || 0) > 1) dicePool[dt] -= 1;
                else delete dicePool[dt];
                if (!Object.keys(dicePool).length) dicePool[dt] = 1;
                customExpr = exprFromPool();
                exprInputEl.value = customExpr;
                renderDiceRow();
                renderDockContext();
                return;
            }
            var btn = ev.target && ev.target.closest("[data-dm-die]");
            if (!btn) return;
            var t = btn.getAttribute("data-dm-die");
            selectedEntry = null;
            var keys = Object.keys(dicePool).filter(function (k) { return dicePool[k] > 0; });
            if (keys.length === 1 && keys[0] === t) {
                dicePool[t] = Math.min(t === "d100" ? 4 : 12, (dicePool[t] || 0) + 1);
            } else if (ev.shiftKey) {
                dicePool[t] = (dicePool[t] || 0) + 1;
            } else {
                dicePool = {};
                dicePool[t] = 1;
            }
            customExpr = exprFromPool();
            exprInputEl.value = customExpr;
            renderDiceRow();
            renderDockContext();
        });

        diceRowEl.addEventListener("contextmenu", function (ev) {
            var btn = ev.target && ev.target.closest("[data-dm-die]");
            if (!btn) return;
            ev.preventDefault();
            var t = btn.getAttribute("data-dm-die");
            if ((dicePool[t] || 0) > 1) dicePool[t] -= 1;
            else delete dicePool[t];
            if (!Object.keys(dicePool).length) dicePool[t] = 1;
            customExpr = exprFromPool();
            exprInputEl.value = customExpr;
            renderDiceRow();
            renderDockContext();
        });

        exprInputEl.addEventListener("input", function () {
            customExpr = exprInputEl.value.trim();
            selectedEntry = null;
            renderDockContext();
        });
        exprInputEl.addEventListener("keydown", function (ev) {
            if (ev.key === "Enter") {
                ev.preventDefault();
                roll({ kind: "button", power: 1.1 });
            }
        });

        dockContextEl.addEventListener("click", function (ev) {
            var target = ev.target;
            if (!target) return;
            if (target.closest("#dmPickCheckBtn")) {
                openDrawer("cards");
                return;
            }
            if (target.closest("#dmClearCheckBtn")) {
                selectedEntry = null;
                renderDockContext();
                return;
            }
            var diffBtn = target.closest("[data-dm-diff]");
            if (diffBtn) {
                cocDiff = diffBtn.getAttribute("data-dm-diff") || "regular";
                renderDockContext();
                var card = activeCard();
                if (lastRoll && selectedEntry && card && selectedEntry.ruleset === "coc7") {
                    evaluateCurrentRollWithEntry(selectedEntry, card, false);
                }
                return;
            }
            var modBtn = target.closest("[data-dm-cocmod]");
            if (modBtn) {
                cocMod = toInt(modBtn.getAttribute("data-dm-cocmod"), 0);
                renderDockContext();
                return;
            }
            var advBtn = target.closest("[data-dm-adv]");
            if (advBtn) {
                dndAdv = advBtn.getAttribute("data-dm-adv") || "normal";
                renderDockContext();
            }
        });

        dockContextEl.addEventListener("input", function (ev) {
            if (ev.target && ev.target.id === "dmDockDc") {
                dndDc = ev.target.value;
                var card = activeCard();
                if (lastRoll && selectedEntry && card && selectedEntry.ruleset === "dnd5e") {
                    evaluateCurrentRollWithEntry(selectedEntry, card, false);
                }
            }
        });

        drawerBodyEl.addEventListener("click", function (ev) {
            var target = ev.target;
            if (!target) return;

            var delBtn = target.closest("[data-dm-card-del]");
            if (delBtn) {
                ev.stopPropagation();
                var delId = delBtn.getAttribute("data-dm-card-del");
                cards = cards.filter(function (c) { return c.id !== delId; });
                if (selectedCardId === delId) selectedCardId = cards.length ? cards[0].id : "";
                if (selectedEntry && selectedEntry.cardId === delId) selectedEntry = null;
                saveCards();
                syncCardsBadge();
                renderDockContext();
                renderDrawer();
                return;
            }
            var tabBtn = target.closest("[data-dm-card-tab]");
            if (tabBtn) {
                selectedCardId = tabBtn.getAttribute("data-dm-card-tab") || "";
                if (selectedEntry && selectedEntry.cardId !== selectedCardId) selectedEntry = null;
                renderDockContext();
                renderDrawer();
                return;
            }
            var libAdd = target.closest("[data-dm-lib-add]");
            if (libAdd && Array.isArray(libraryCards)) {
                var raw = libraryCards[Number(libAdd.getAttribute("data-dm-lib-add"))];
                var norm = normalizeCard(raw, "library");
                if (norm) {
                    var existingIdx = cards.findIndex(function (c) { return c.characterId && c.characterId === norm.characterId; });
                    if (existingIdx >= 0) cards[existingIdx] = norm;
                    else cards.push(norm);
                    selectedCardId = norm.id;
                    showLibraryPicker = false;
                    saveCards();
                    syncCardsBadge();
                    renderDockContext();
                    renderDrawer();
                    ctx.notify("已加入玩家卡：" + norm.name, "success");
                }
                return;
            }
            var diffBtn = target.closest("[data-dm-diff]");
            if (diffBtn) {
                cocDiff = diffBtn.getAttribute("data-dm-diff") || "regular";
                renderDockContext();
                renderDrawer();
                var c1 = activeCard();
                if (lastRoll && selectedEntry && c1 && selectedEntry.ruleset === "coc7") {
                    evaluateCurrentRollWithEntry(selectedEntry, c1, false);
                }
                return;
            }
            var statPick = target.closest("[data-dm-stat-pick]");
            if (statPick) {
                var cardPick = activeCard();
                var idxPick = Number(statPick.getAttribute("data-dm-stat-pick"));
                if (cardPick && cardPick.dmEntries[idxPick]) {
                    selectCardEntry(cardPick, cardPick.dmEntries[idxPick], false);
                }
                return;
            }
            var statRoll = target.closest("[data-dm-stat-roll]");
            if (statRoll) {
                var cardRoll = activeCard();
                var idxRoll = Number(statRoll.getAttribute("data-dm-stat-roll"));
                if (cardRoll && cardRoll.dmEntries[idxRoll]) {
                    selectCardEntry(cardRoll, cardRoll.dmEntries[idxRoll], true);
                }
                return;
            }
            var bgPreset = target.closest("[data-dm-bg-preset]");
            if (bgPreset) {
                settings.bgMode = "preset";
                settings.bgPreset = bgPreset.getAttribute("data-dm-bg-preset") || "site-theme";
                saveSettings();
                applyVisualTheme();
                renderDrawer();
                return;
            }
            var bgSkin = target.closest("[data-dm-bg-skin]");
            if (bgSkin) {
                settings.bgMode = "skin";
                settings.bgSkinUrl = bgSkin.getAttribute("data-dm-bg-skin") || "";
                saveSettings();
                applyVisualTheme();
                renderDrawer();
                return;
            }
            var dicePreset = target.closest("[data-dm-dice-preset]");
            if (dicePreset) {
                settings.dicePreset = dicePreset.getAttribute("data-dm-dice-preset") || "theme";
                settings.diceBody = "";
                settings.diceText = "";
                settings.diceEdge = "";
                saveSettings();
                applyVisualTheme();
                renderDrawer();
            }
        });

        importCardInput.addEventListener("change", function () {
            var file = importCardInput.files && importCardInput.files[0];
            importCardInput.value = "";
            if (!file) return;
            var reader = new FileReader();
            reader.onload = function () {
                try {
                    var parsed = JSON.parse(String(reader.result || ""));
                    var list = Array.isArray(parsed) ? parsed : [parsed];
                    var added = 0;
                    list.forEach(function (raw) {
                        var norm = normalizeCard(raw, "import");
                        if (norm) {
                            cards.push(norm);
                            selectedCardId = norm.id;
                            added += 1;
                        }
                    });
                    if (!added) throw new Error("未识别到有效角色卡");
                    saveCards();
                    syncCardsBadge();
                    renderDockContext();
                    renderDrawer();
                    ctx.notify("已导入 " + added + " 张玩家卡", "success");
                } catch (err) {
                    ctx.notify("导入失败：" + (err && err.message ? err.message : "JSON 格式错误"), "error");
                }
            };
            reader.readAsText(file, "utf-8");
        });

        bgUploadInput.addEventListener("change", function () {
            var file = bgUploadInput.files && bgUploadInput.files[0];
            bgUploadInput.value = "";
            if (!file) return;
            uploadFile(API_BASE + "/background", file).then(function (resp) {
                if (!resp || !resp.success || !resp.data || !resp.data.url) {
                    ctx.notify("背景上传失败：" + ((resp && (resp.message || resp.error)) || "未知错误"), "error");
                    return;
                }
                settings.bgImageUrl = resp.data.url;
                settings.bgMode = "image";
                saveSettings();
                applyVisualTheme();
                if (drawerTab === "appearance") renderDrawer();
                ctx.notify("自定义骰桌背景已生效", "success");
            }).catch(function () {
                ctx.notify("背景上传失败，请检查网络连接", "error");
            });
        });

        sfxUploadInput.addEventListener("change", function () {
            var file = sfxUploadInput.files && sfxUploadInput.files[0];
            sfxUploadInput.value = "";
            if (!file) return;
            uploadFile(API_BASE + "/sfx", file).then(function (resp) {
                if (!resp || !resp.success || !resp.data || !resp.data.url) {
                    ctx.notify("音效上传失败：" + ((resp && (resp.message || resp.error)) || "未知错误"), "error");
                    return;
                }
                settings.soundCustomUrl = resp.data.url;
                settings.soundProfile = "custom";
                settings.soundEnabled = true;
                saveSettings();
                syncSoundButton();
                if (drawerTab === "appearance") renderDrawer();
                ctx.notify("自定义投骰音效已上传", "success");
            }).catch(function () {
                ctx.notify("音效上传失败，请检查网络连接", "error");
            });
        });

        function onKeyDown(ev) {
            if (!active) return;
            if (ev.key === "Escape") {
                if (!drawerEl.hidden) closeDrawer();
                else if (zen) {
                    zen = false;
                    root.classList.remove("is-zen");
                }
            }
        }
        window.addEventListener("keydown", onKeyDown);

        if (typeof MutationObserver !== "undefined" && document.body) {
            themeObserver = new MutationObserver(function () {
                if (active) applyVisualTheme();
            });
            themeObserver.observe(document.body, { attributes: true, attributeFilter: ["class"] });
        }

        function emitState() {
            window.dispatchEvent(new CustomEvent("trpg:dice-maiden-state", { detail: { active: active } }));
        }

        function open() {
            if (active) return;
            active = true;
            document.body.classList.remove("mobile-nav-open", "mobile-members-open");
            document.body.classList.add("dice-maiden-active");
            root.hidden = false;
            if (sidebarAction) sidebarAction.setActive(true);
            if (mobileAction) mobileAction.setActive(true);
            writeJsonStorage(STORAGE_ACTIVE, true, userId);
            syncCardsBadge();
            syncSoundButton();
            renderDiceRow();
            renderDockContext();
            renderResultCard();
            applyVisualTheme();
            ensure3D().catch(function () {});
            emitState();
        }

        function close() {
            if (!active) return;
            active = false;
            zen = false;
            root.classList.remove("is-zen");
            closeDrawer();
            root.hidden = true;
            document.body.classList.remove("dice-maiden-active");
            if (sidebarAction) sidebarAction.setActive(false);
            if (mobileAction) mobileAction.setActive(false);
            writeJsonStorage(STORAGE_ACTIVE, false, userId);
            if (window.location.hash === "#dice-maiden") {
                window.history.replaceState(null, "", "#home");
            }
            emitState();
        }

        function toggle() {
            if (active) close();
            else open();
        }

        function onHashChange() {
            if (window.location.hash === "#dice-maiden" && !active) open();
        }
        window.addEventListener("hashchange", onHashChange);

        window.TrpgDiceMaiden = {
            isActive: function () { return active; },
            isRolling: function () { return rolling; },
            open: open,
            close: close,
            toggle: toggle,
            roll: roll,
            clear: clearTable,
            getMotionSlot: function () { return root.querySelector("#diceMaidenMotionSlot"); }
        };

        // 恢复上次状态或深链接
        if (window.location.hash === "#dice-maiden" || readJsonStorage(STORAGE_ACTIVE, false, userId) === true) {
            open();
        } else {
            emitState();
        }

        return {
            unmount: function () {
                unmounted = true;
                checkSeq += 1;
                rollSeq += 1;
                libraryCards = null;
                tableSkins = [];
                lastRoll = null;
                lastCheck = null;
                close();
                window.removeEventListener("keydown", onKeyDown);
                window.removeEventListener("hashchange", onHashChange);
                if (themeObserver) themeObserver.disconnect();
                if (dice3d && typeof dice3d.dispose === "function") dice3d.dispose();
                dice3d = null;
                if (audio && typeof audio.dispose === "function") audio.dispose();
                if (root.isConnected) root.remove();
                delete window.TrpgDiceMaiden;
                window.dispatchEvent(new CustomEvent("trpg:dice-maiden-state", { detail: { active: false } }));
            }
        };
    }

    window.TrpgAppPlugins = window.TrpgAppPlugins || {};
    window.TrpgAppPlugins["dice-maiden"] = { mountDiceMaiden: mountDiceMaiden };
})();
