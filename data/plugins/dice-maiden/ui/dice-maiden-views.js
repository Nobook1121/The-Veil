/**
 * 骰娘模式视图与抽屉渲染模块：全屏骰桌 HTML、检定结果卡、玩家卡/外观/历史记录抽屉。
 */
(function () {
    "use strict";

    var Core = window.TrpgDiceMaidenCore || {};
    var Rules = window.TrpgDiceMaidenRules || {};

    var API_BASE = Core.API_BASE;
    var DIE_TYPES = Core.DIE_TYPES;
    var TABLE_THEMES = Core.TABLE_THEMES;
    var DICE_PRESETS = Core.DICE_PRESETS;
    var GESTURE_LABELS = Core.GESTURE_LABELS;
    var escapeHtml = Core.escapeHtml;
    var isSafeBgUrl = Core.isSafeBgUrl;
    var sanitizeHex = Core.sanitizeHex;
    var apiGet = Core.apiGet;
    var apiDelete = Core.apiDelete;
    var readCssVar = Core.readCssVar;
    var readableOn = Core.readableOn;
    var normalizeRuleset = Core.normalizeRuleset;
    var toInt = Core.toInt;

    var normalizeCard = Rules.normalizeCard;
    var parseManualEntries = Rules.parseManualEntries;

    function buildShellMarkup() {
        return [
            '<div class="dm-bg" id="dmBg"></div>',
            '<div class="dm-bg-dim" id="dmBgDim"></div>',
            '<div class="dm-stage" id="dmStage"></div>',
            '<div class="dm-idle-hint" id="dmIdleHint">',
            '  <i class="fa fa-cube" aria-hidden="true"></i>',
            '  <div>点击下方「投掷」按钮或摇动手机掷骰<br><small>骰子会一直停留在桌面直到下一次投出</small></div>',
            '</div>',
            '<header class="dm-topbar">',
            '  <div class="dm-topbar-group">',
            '    <button type="button" class="dm-pill-btn dm-keep-label" id="dmExitBtn" title="退出骰娘模式">',
            '      <i class="fa fa-arrow-left" aria-hidden="true"></i><span class="dm-btn-label">退出</span>',
            '    </button>',
            '    <span class="dm-brand-pill"><i class="fa fa-cube" aria-hidden="true"></i>骰娘模式</span>',
            '  </div>',
            '  <div class="dm-topbar-group">',
            '    <div class="dm-motion-slot" id="diceMaidenMotionSlot"></div>',
            '    <button type="button" class="dm-pill-btn dm-keep-label" id="dmCardsBtn" title="玩家卡与检定">',
            '      <i class="fa fa-id-card-o" aria-hidden="true"></i><span class="dm-btn-label">玩家卡</span>',
            '      <span class="dm-pill-badge" id="dmCardsCount" hidden>0</span>',
            '    </button>',
            '    <button type="button" class="dm-pill-btn" id="dmAppearBtn" title="背景与音效">',
            '      <i class="fa fa-paint-brush" aria-hidden="true"></i><span class="dm-btn-label">外观</span>',
            '    </button>',
            '    <button type="button" class="dm-pill-btn" id="dmHistoryBtn" title="投掷记录">',
            '      <i class="fa fa-history" aria-hidden="true"></i><span class="dm-btn-label">记录</span>',
            '    </button>',
            '    <button type="button" class="dm-pill-btn is-icon-only" id="dmSoundBtn" title="开关投骰音效" aria-label="开关投骰音效">',
            '      <i class="fa fa-volume-up" aria-hidden="true"></i>',
            '    </button>',
            '    <button type="button" class="dm-pill-btn is-icon-only" id="dmZenBtn" title="纯净视图（隐藏控制栏）" aria-label="纯净视图">',
            '      <i class="fa fa-eye-slash" aria-hidden="true"></i>',
            '    </button>',
            '  </div>',
            '</header>',
            '<button type="button" class="dm-pill-btn dm-zen-restore" id="dmZenRestore" title="显示控制栏">',
            '  <i class="fa fa-eye" aria-hidden="true"></i><span>显示控制</span>',
            '</button>',
            '<div class="dm-result-wrap">',
            '  <div class="dm-result-card" id="dmResultCard" hidden aria-live="polite"></div>',
            '</div>',
            '<footer class="dm-dock">',
            '  <div class="dm-dock-inner">',
            '    <div class="dm-dock-context" id="dmDockContext"></div>',
            '    <div class="dm-dice-row" id="dmDiceRow"></div>',
            '    <div class="dm-action-row">',
            '      <input type="text" class="dm-expr-input" id="dmExprInput" value="1d100" autocomplete="off" spellcheck="false" aria-label="骰子表达式" placeholder="如 1d100 / 2d6+3">',
            '      <button type="button" class="dm-sub-btn" id="dmClearBtn" title="清空桌面骰子" aria-label="清空桌面骰子">',
            '        <i class="fa fa-eraser" aria-hidden="true"></i>',
            '      </button>',
            '      <button type="button" class="dm-throw-btn" id="dmThrowBtn">',
            '        <i class="fa fa-cube" aria-hidden="true"></i><span id="dmThrowLabel">投掷 1d100</span>',
            '      </button>',
            '    </div>',
            '  </div>',
            '</footer>',
            '<div class="dm-drawer-backdrop" id="dmDrawerBackdrop" hidden></div>',
            '<aside class="dm-drawer" id="dmDrawer" hidden aria-label="骰娘面板">',
            '  <header class="dm-drawer-head">',
            '    <h3 id="dmDrawerTitle"></h3>',
            '    <button type="button" class="dm-drawer-close" id="dmDrawerClose" aria-label="关闭面板"><i class="fa fa-times" aria-hidden="true"></i></button>',
            '  </header>',
            '  <div class="dm-drawer-body" id="dmDrawerBody"></div>',
            '</aside>',
            '<input type="file" id="dmImportCardInput" accept=".json,application/json" style="display:none">',
            '<input type="file" id="dmBgUploadInput" accept="image/png,image/jpeg,image/webp,image/gif" style="display:none">',
            '<input type="file" id="dmSfxUploadInput" accept="audio/wav,audio/mpeg,audio/ogg,audio/mp4,.wav,.mp3,.ogg,.m4a" style="display:none">'
        ].join("\n");
    }

    function renderResultCard(vm) {
        var st = vm.getState();
        var lastRoll = st.lastRoll;
        var lastCheck = st.lastCheck;
        var lastSource = st.lastSource;
        var resultCardEl = vm.els.resultCardEl;
        if (!lastRoll) {
            resultCardEl.hidden = true;
            resultCardEl.innerHTML = "";
            return;
        }
        resultCardEl.hidden = false;
        resultCardEl.className = "dm-result-card";
        var sourceText = GESTURE_LABELS[lastSource] || "投掷";

        if (lastCheck) {
            var level = String(lastCheck.success_level || "");
            var isCrit = level === "critical";
            var isFumble = level === "fumble";
            var ok = lastCheck.success;
            if (isCrit) resultCardEl.classList.add("is-critical");
            else if (ok === true) resultCardEl.classList.add("is-success");
            else if (ok === false || isFumble) resultCardEl.classList.add("is-failure");

            var verdictCls = isCrit ? "is-critical" : (ok === true ? "is-success" : ((ok === false || isFumble) ? "is-failure" : ""));
            var metaParts = [];
            if (lastCheck.player_name) metaParts.push("<strong>" + escapeHtml(lastCheck.player_name) + "</strong>");
            metaParts.push(escapeHtml(lastCheck.check_name));
            if (lastCheck.ruleset_id === "coc7") {
                metaParts.push(escapeHtml((lastCheck.difficulty_label || "普通") + "目标 " + lastCheck.target));
                if (lastRoll.rawRolls && lastRoll.rawRolls.length > 1) {
                    var tag = lastRoll.bonus ? ("奖×" + lastRoll.bonus) : ("罚×" + lastRoll.penalty);
                    metaParts.push(escapeHtml(tag + " [" + lastRoll.rawRolls.join(" / ") + "]"));
                }
            } else {
                var mod = Number(lastCheck.modifier || 0);
                var modStr = mod >= 0 ? ("+" + mod) : String(mod);
                var rollInfo = lastCheck.rolls && lastCheck.rolls.length > 1
                    ? ("[" + lastCheck.rolls.join(" / ") + "] 取 " + lastCheck.natural)
                    : ("d20=" + lastCheck.natural);
                metaParts.push(escapeHtml(rollInfo + " " + modStr));
            }
            metaParts.push('<span class="dm-result-source">' + escapeHtml(sourceText) + '</span>');

            resultCardEl.innerHTML = [
                '<div class="dm-result-main">',
                '  <span class="dm-result-value">' + escapeHtml(lastCheck.total) + '</span>',
                '  <span class="dm-result-verdict ' + escapeHtml(verdictCls) + '">' + escapeHtml(lastCheck.verdict) + '</span>',
                '</div>',
                '<div class="dm-result-meta">' + metaParts.join(" · ") + '</div>',
                '<div class="dm-result-actions">',
                '  <button type="button" class="dm-result-action-btn" data-dm-open-cards="1"><i class="fa fa-exchange" aria-hidden="true"></i> 换技能比对当前骰面</button>',
                '</div>'
            ].join("");
            return;
        }

        var meta = [];
        meta.push(escapeHtml(String(lastRoll.expression || "").toUpperCase()));
        if (lastRoll.kind === "d100" && lastRoll.rawRolls && lastRoll.rawRolls.length > 1) {
            var bpTag = lastRoll.bonus ? ("奖励骰×" + lastRoll.bonus) : ("惩罚骰×" + lastRoll.penalty);
            meta.push(escapeHtml(bpTag + " 候选 " + lastRoll.rawRolls.join(" / ")));
        } else if (lastRoll.labels && lastRoll.labels.length > 1) {
            meta.push(escapeHtml(lastRoll.labels.join(" · ")));
        }
        if (lastRoll.flatBonus) {
            meta.push(escapeHtml((lastRoll.flatBonus > 0 ? "+" : "") + lastRoll.flatBonus));
        }
        meta.push('<span class="dm-result-source">' + escapeHtml(sourceText) + '</span>');

        var canApplyCard = lastRoll.kind === "d100" || lastRoll.kind === "d20";
        var actionHtml = canApplyCard
            ? '<div class="dm-result-actions"><button type="button" class="dm-result-action-btn" data-dm-open-cards="1"><i class="fa fa-id-card-o" aria-hidden="true"></i> 用玩家卡检定此点数</button></div>'
            : "";

        resultCardEl.innerHTML = [
            '<div class="dm-result-main">',
            '  <span class="dm-result-value">' + escapeHtml(lastRoll.value) + '</span>',
            '</div>',
            '<div class="dm-result-meta">' + meta.join(" · ") + '</div>',
            actionHtml
        ].join("");
    }

    function renderCardsDrawer(vm) {
        var st = vm.getState();
        var drawerTitleEl = vm.els.drawerTitleEl;
        var drawerBodyEl = vm.els.drawerBodyEl;
        var importCardInput = vm.els.importCardInput;

        drawerTitleEl.innerHTML = '<i class="fa fa-id-card-o" aria-hidden="true"></i>玩家卡与检定';
        var parts = [];
        var card = vm.activeCard();

        parts.push('<div class="dm-section">');
        parts.push('<div class="dm-btn-row">'
            + '<button type="button" class="dm-btn is-primary" id="dmAddFromLibBtn"><i class="fa fa-book" aria-hidden="true"></i> 从角色卡库添加</button>'
            + '<button type="button" class="dm-btn" id="dmNewManualBtn"><i class="fa fa-pencil" aria-hidden="true"></i> 新建临时卡</button>'
            + '<button type="button" class="dm-btn" id="dmImportJsonBtn"><i class="fa fa-upload" aria-hidden="true"></i> 导入 JSON</button>'
            + '</div>');

        if (st.lastRoll && (st.lastRoll.kind === "d100" || st.lastRoll.kind === "d20")) {
            parts.push('<p class="dm-hint"><i class="fa fa-info-circle" aria-hidden="true"></i> 当前桌面停有 <strong>'
                + escapeHtml(st.lastRoll.kind.toUpperCase() + " = " + st.lastRoll.value)
                + '</strong>：点任意技能名称可直接用当前骰面给出检定结果，点「掷」会重新物理投骰。</p>');
        } else {
            parts.push('<p class="dm-hint">可同时添加多张玩家卡（适合单人或线下跑团共屏）。支持 CoC 7e 与 D&amp;D 5e。</p>');
        }
        parts.push('</div>');

        if (st.showLibraryPicker) {
            parts.push('<div class="dm-section">');
            parts.push('<h4 class="dm-section-title">账号角色卡库</h4>');
            if (st.libraryCards === null) {
                parts.push('<p class="dm-hint">正在读取角色卡列表…</p>');
            } else if (!st.libraryCards.length) {
                parts.push('<p class="dm-hint">角色卡库为空，可先在主界面创建或使用「新建临时卡」。</p>');
            } else {
                st.libraryCards.forEach(function (item, idx) {
                    var rs = normalizeRuleset(item.rulesetId || item.ruleset_id || item.sheet_ui);
                    var added = st.cards.some(function (c) { return c.characterId && c.characterId === String(item.id || ""); });
                    parts.push('<div class="dm-library-item">'
                        + '<div style="min-width:0"><strong style="font-size:0.86rem">' + escapeHtml(item.name || "未命名") + '</strong>'
                        + ' <span class="dm-card-tag">' + escapeHtml(rs === "dnd5e" ? "5e" : "CoC7") + '</span></div>'
                        + '<button type="button" class="dm-btn' + (added ? "" : " is-primary") + '" data-dm-lib-add="' + idx + '">'
                        + (added ? "更新" : "添加") + '</button></div>');
                });
            }
            parts.push('</div>');
        }

        if (st.showManualForm) {
            parts.push('<div class="dm-section">');
            parts.push('<h4 class="dm-section-title">新建临时玩家卡</h4>');
            parts.push('<input type="text" class="dm-input" id="dmManualName" placeholder="角色名称（如：阿卡姆侦探）">');
            parts.push('<select class="dm-select" id="dmManualRuleset">'
                + '<option value="coc7">CoC 7e（百分骰 d100）</option>'
                + '<option value="dnd5e">D&amp;D 5e（d20 + 调整值）</option>'
                + '</select>');
            parts.push('<textarea class="dm-textarea" id="dmManualStats" placeholder="每行一项：名称 数值">理智 60\n幸运 55\n侦查 65\n聆听 50\n图书馆使用 70\n心理学 55\n潜行 45\n闪避 40\n格斗 50\n急救 45</textarea>');
            parts.push('<div class="dm-btn-row">'
                + '<button type="button" class="dm-btn is-primary" id="dmManualSaveBtn">保存到骰桌</button>'
                + '<button type="button" class="dm-btn" id="dmManualCancelBtn">取消</button>'
                + '</div>');
            parts.push('</div>');
        }

        if (st.cards.length) {
            parts.push('<div class="dm-card-tabs">' + st.cards.map(function (c) {
                var isAct = card && c.id === card.id;
                return '<div class="dm-card-tab' + (isAct ? " is-active" : "") + '" data-dm-card-tab="' + escapeHtml(c.id) + '">'
                    + '<span>' + escapeHtml(c.name) + '</span>'
                    + '<span class="dm-card-tag">' + (c.ruleset === "dnd5e" ? "5e" : "CoC") + '</span>'
                    + '<button type="button" class="dm-card-del" data-dm-card-del="' + escapeHtml(c.id) + '" title="移除玩家卡" aria-label="移除玩家卡">×</button>'
                    + '</div>';
            }).join("") + '</div>');

            if (card) {
                parts.push('<div class="dm-section">');
                if (card.ruleset === "coc7") {
                    parts.push('<div class="dm-btn-row">'
                        + ["regular:普通", "hard:困难", "extreme:极难"].map(function (spec) {
                            var p = spec.split(":");
                            return '<button type="button" class="dm-btn' + (st.cocDiff === p[0] ? " is-active" : "") + '" data-dm-diff="' + p[0] + '">' + p[1] + '</button>';
                        }).join("")
                        + '</div>');
                } else {
                    parts.push('<div class="dm-field-row">'
                        + '<span>检定 DC（可空）</span>'
                        + '<input type="number" class="dm-input" style="width:92px" id="dmDrawerDc" min="1" max="60" placeholder="如 15" value="' + escapeHtml(st.dndDc) + '">'
                        + '</div>');
                }
                parts.push('<input type="search" class="dm-input" id="dmStatSearch" placeholder="搜索属性 / 技能 / 豁免…" value="' + escapeHtml(st.cardSearch) + '">');
                var buildStatListHtml = function () {
                    var cur = vm.getState();
                    var q = cur.cardSearch.trim().toLowerCase();
                    var grouped = Object.create(null);
                    var order = [];
                    card.dmEntries.forEach(function (entry, idx) {
                        if (q && entry.name.toLowerCase().indexOf(q) === -1 && String(entry.key || "").toLowerCase().indexOf(q) === -1) {
                            return;
                        }
                        if (!grouped[entry.group]) {
                            grouped[entry.group] = [];
                            order.push(entry.group);
                        }
                        grouped[entry.group].push({ entry: entry, idx: idx });
                    });
                    if (!order.length) {
                        return '<p class="dm-hint">没有匹配的检定项。</p>';
                    }
                    var out = [];
                    order.forEach(function (gName) {
                        out.push('<div class="dm-stat-group-title">' + escapeHtml(gName) + '</div>');
                        grouped[gName].forEach(function (item) {
                            var e = item.entry;
                            var isSel = cur.selectedEntry && cur.selectedEntry.cardId === card.id && cur.selectedEntry.name === e.name;
                            var valHtml = card.ruleset === "dnd5e"
                                ? escapeHtml((e.value >= 0 ? "+" : "") + e.value)
                                : (escapeHtml(e.value) + '<span class="dm-stat-sub">' + Math.floor(e.value / 2) + '/' + Math.floor(e.value / 5) + '</span>');
                            out.push('<div class="dm-stat-row' + (isSel ? " is-selected" : "") + '">'
                                + '<div class="dm-stat-info" data-dm-stat-pick="' + item.idx + '" title="选中并用当前骰面结算">'
                                + '  <span class="dm-stat-name">' + escapeHtml(e.name) + '</span>'
                                + '  <span class="dm-stat-val">' + valHtml + '</span>'
                                + '</div>'
                                + '<button type="button" class="dm-stat-roll" data-dm-stat-roll="' + item.idx + '">掷</button>'
                                + '</div>');
                        });
                    });
                    return out.join("");
                };

                parts.push('<div class="dm-stat-list">' + buildStatListHtml() + '</div></div>');
            }
        } else if (!st.showLibraryPicker && !st.showManualForm) {
            parts.push('<div class="dm-section"><p class="dm-hint">尚未添加玩家卡。点击上方按钮从账号库引入、导入 JSON 或快速手填一张临时卡。</p></div>');
        }

        drawerBodyEl.innerHTML = parts.join("");

        var libBtn = drawerBodyEl.querySelector("#dmAddFromLibBtn");
        if (libBtn) {
            libBtn.addEventListener("click", function () {
                var cur = vm.getState();
                var nextShow = !cur.showLibraryPicker;
                vm.setState({ showLibraryPicker: nextShow, showManualForm: false });
                if (nextShow && cur.libraryCards === null) {
                    apiGet("/api/characters").then(function (resp) {
                        if (vm.isUnmounted()) return;
                        vm.setState({ libraryCards: (resp && resp.success && Array.isArray(resp.data)) ? resp.data : [] });
                        if (vm.getState().drawerTab === "cards") vm.renderDrawer();
                    }).catch(function () {
                        if (vm.isUnmounted()) return;
                        vm.setState({ libraryCards: [] });
                        if (vm.getState().drawerTab === "cards") vm.renderDrawer();
                    });
                }
                vm.renderDrawer();
            });
        }
        var manualBtn = drawerBodyEl.querySelector("#dmNewManualBtn");
        if (manualBtn) {
            manualBtn.addEventListener("click", function () {
                var cur = vm.getState();
                vm.setState({ showManualForm: !cur.showManualForm, showLibraryPicker: false });
                vm.renderDrawer();
            });
        }
        var importBtn = drawerBodyEl.querySelector("#dmImportJsonBtn");
        if (importBtn) {
            importBtn.addEventListener("click", function () { importCardInput.click(); });
        }
        var manualRuleset = drawerBodyEl.querySelector("#dmManualRuleset");
        var manualStats = drawerBodyEl.querySelector("#dmManualStats");
        if (manualRuleset && manualStats) {
            manualRuleset.addEventListener("change", function () {
                if (manualRuleset.value === "dnd5e") {
                    manualStats.value = "力量检定 +3\n敏捷检定 +2\n体质豁免 +2\n察觉 +4\n隐匿 +4\n调查 +1\n游说 +3\n先攻 +2";
                } else {
                    manualStats.value = "理智 60\n幸运 55\n侦查 65\n聆听 50\n图书馆使用 70\n心理学 55\n潜行 45\n闪避 40\n格斗 50\n急救 45";
                }
            });
        }
        var saveManual = drawerBodyEl.querySelector("#dmManualSaveBtn");
        if (saveManual) {
            saveManual.addEventListener("click", function () {
                var cur = vm.getState();
                var nameEl = drawerBodyEl.querySelector("#dmManualName");
                var rs = manualRuleset ? manualRuleset.value : "coc7";
                var entries = parseManualEntries(manualStats ? manualStats.value : "", rs);
                if (!entries.length) {
                    vm.ctx.notify("请至少填写一行有效条目（如：侦查 65）", "warning");
                    return;
                }
                var next = normalizeCard({
                    name: (nameEl && nameEl.value.trim()) || ("玩家 " + (cur.cards.length + 1)),
                    rulesetId: rs,
                    dmEntries: entries
                }, "manual");
                cur.cards.push(next);
                vm.setState({ selectedCardId: next.id, showManualForm: false });
                vm.saveCards();
                vm.syncCardsBadge();
                vm.renderDockContext();
                vm.renderDrawer();
                vm.ctx.notify("已添加玩家卡：" + next.name, "success");
            });
        }
        var cancelManual = drawerBodyEl.querySelector("#dmManualCancelBtn");
        if (cancelManual) {
            cancelManual.addEventListener("click", function () {
                vm.setState({ showManualForm: false });
                vm.renderDrawer();
            });
        }
        var searchEl = drawerBodyEl.querySelector("#dmStatSearch");
        if (searchEl) {
            var composing = false;
            var updateStatFilter = function () {
                vm.setState({ cardSearch: searchEl.value });
                var listEl = drawerBodyEl.querySelector(".dm-stat-list");
                if (listEl && typeof buildStatListHtml === "function") {
                    listEl.innerHTML = buildStatListHtml();
                }
            };
            searchEl.addEventListener("compositionstart", function () { composing = true; });
            searchEl.addEventListener("compositionend", function () { composing = false; updateStatFilter(); });
            searchEl.addEventListener("input", function () {
                if (!composing) updateStatFilter();
            });
        }
        var dcEl = drawerBodyEl.querySelector("#dmDrawerDc");
        if (dcEl) {
            dcEl.addEventListener("input", function () {
                vm.setState({ dndDc: dcEl.value });
                vm.renderDockContext();
                var cur = vm.getState();
                if (cur.lastRoll && cur.selectedEntry && card && cur.selectedEntry.ruleset === "dnd5e") {
                    vm.evaluateCurrentRollWithEntry(cur.selectedEntry, card, false);
                }
            });
        }
    }

    function renderAppearanceDrawer(vm) {
        var st = vm.getState();
        var settings = st.settings;
        var tableSkins = st.tableSkins;
        var audio = st.audio;
        var drawerTitleEl = vm.els.drawerTitleEl;
        var drawerBodyEl = vm.els.drawerBodyEl;
        var bgUploadInput = vm.els.bgUploadInput;
        var sfxUploadInput = vm.els.sfxUploadInput;

        drawerTitleEl.innerHTML = '<i class="fa fa-paint-brush" aria-hidden="true"></i>骰桌外观与音效';
        var parts = [];

        parts.push('<div class="dm-section"><h4 class="dm-section-title">骰桌背景 · 现有主题</h4>');
        parts.push('<div class="dm-swatch-grid">' + TABLE_THEMES.map(function (t) {
            var act = settings.bgMode === "preset" && settings.bgPreset === t.id;
            return '<button type="button" class="dm-swatch' + (act ? " is-active" : "") + '" data-dm-bg-preset="' + t.id + '">'
                + '<span class="dm-swatch-dot" style="background:' + t.preview + '"></span>'
                + '<span>' + escapeHtml(t.name) + '</span></button>';
        }).join("") + '</div>');

        if (window.configManager && typeof window.configManager.applyTheme === "function") {
            parts.push('<div class="dm-field-row" style="margin-top:4px"><span>切换站点主题</span>'
                + '<select class="dm-select" style="width:auto;min-width:140px" id="dmSiteThemeSelect">'
                + '<option value="">— 选择 —</option>'
                + '<option value="default">默认主题</option>'
                + '<option value="coc">深渊帷幕</option>'
                + '<option value="pattern_cyber_2">赛博档案</option>'
                + '<option value="tome">羊皮纸·秘典</option>'
                + '</select></div>');
        }
        parts.push('</div>');

        if (tableSkins.length) {
            parts.push('<div class="dm-section"><h4 class="dm-section-title">站点桌面贴图库</h4><div class="dm-swatch-grid">'
                + tableSkins.map(function (skin) {
                    var url = "/api/dice-textures/assets/" + encodeURIComponent(skin.asset_id);
                    if (!isSafeBgUrl(url, ["/api/dice-textures/assets/"])) return "";
                    var act = settings.bgMode === "skin" && settings.bgSkinUrl === url;
                    return '<button type="button" class="dm-swatch' + (act ? " is-active" : "") + '" data-dm-bg-skin="' + escapeHtml(url) + '">'
                        + '<span class="dm-swatch-dot" style="background-image:url(\'' + escapeHtml(url) + '\')"></span>'
                        + '<span>' + escapeHtml(skin.name || skin.id) + '</span></button>';
                }).join("") + '</div></div>');
        }

        parts.push('<div class="dm-section"><h4 class="dm-section-title">自定义背景</h4>');
        parts.push('<div class="dm-btn-row">'
            + '<button type="button" class="dm-btn is-primary" id="dmUploadBgBtn"><i class="fa fa-image" aria-hidden="true"></i> 上传背景图片</button>'
            + (settings.bgImageUrl ? '<button type="button" class="dm-btn is-danger" id="dmRemoveBgBtn">清除背景图</button>' : '')
            + '</div>');
        parts.push('<label class="dm-field-row"><span>纯色桌面</span><input type="color" id="dmBgColorInput" value="' + escapeHtml(settings.bgColor || "#16332c") + '"></label>');
        parts.push('<label class="dm-field-row"><span>暗角压暗</span><input type="range" id="dmBgDimInput" min="0" max="75" value="' + toInt(settings.bgDim, 22) + '"><span>' + toInt(settings.bgDim, 22) + '%</span></label>');
        parts.push('<label class="dm-field-row"><span>背景模糊</span><input type="range" id="dmBgBlurInput" min="0" max="10" value="' + toInt(settings.bgBlur, 0) + '"><span>' + toInt(settings.bgBlur, 0) + 'px</span></label>');
        parts.push('</div>');

        parts.push('<div class="dm-section"><h4 class="dm-section-title">骰子配色</h4>');
        parts.push('<div class="dm-btn-row">' + DICE_PRESETS.map(function (p) {
            var act = settings.dicePreset === p.id && !settings.diceBody;
            return '<button type="button" class="dm-btn' + (act ? " is-active" : "") + '" data-dm-dice-preset="' + p.id + '">' + escapeHtml(p.name) + '</button>';
        }).join("") + '</div>');
        var colors = vm.resolvedDiceColors();
        parts.push('<div class="dm-btn-row">'
            + '<label class="dm-field-row" style="flex:1"><span>骰体</span><input type="color" id="dmDiceBodyInput" value="' + escapeHtml(colors.body.startsWith("#") ? colors.body : "#f6f1e7") + '"></label>'
            + '<label class="dm-field-row" style="flex:1"><span>数字</span><input type="color" id="dmDiceTextInput" value="' + escapeHtml(colors.text.startsWith("#") ? colors.text : "#26232d") + '"></label>'
            + '<label class="dm-field-row" style="flex:1"><span>高光</span><input type="color" id="dmDiceEdgeInput" value="' + escapeHtml(colors.edge.startsWith("#") ? colors.edge : "#d8b56d") + '"></label>'
            + '</div></div>');

        parts.push('<div class="dm-section"><h4 class="dm-section-title">投骰音效与手感</h4>');
        parts.push('<label class="dm-field-row"><span>启用投骰音效</span><input type="checkbox" id="dmSoundEnableInput"' + (settings.soundEnabled ? " checked" : "") + '></label>');
        parts.push('<label class="dm-field-row"><span>音效音色</span><select class="dm-select" style="width:auto;min-width:140px" id="dmSoundProfileInput">'
            + '<option value="wood"' + (settings.soundProfile === "wood" ? " selected" : "") + '>木桌清脆（物理碰撞）</option>'
            + '<option value="felt"' + (settings.soundProfile === "felt" ? " selected" : "") + '>绒布柔和（物理碰撞）</option>'
            + '<option value="metal"' + (settings.soundProfile === "metal" ? " selected" : "") + '>金属骰音（物理碰撞）</option>'
            + (settings.soundCustomUrl ? '<option value="custom"' + (settings.soundProfile === "custom" ? " selected" : "") + '>自定义上传音效</option>' : '')
            + '</select></label>');
        parts.push('<label class="dm-field-row"><span>音量</span><input type="range" id="dmSoundVolInput" min="0" max="100" value="' + toInt(settings.soundVolume, 78) + '"><span>' + toInt(settings.soundVolume, 78) + '%</span></label>');
        parts.push('<div class="dm-btn-row">'
            + '<button type="button" class="dm-btn" id="dmSoundPreviewBtn"><i class="fa fa-play" aria-hidden="true"></i> 试听音效</button>'
            + '<button type="button" class="dm-btn" id="dmUploadSfxBtn"><i class="fa fa-music" aria-hidden="true"></i> 上传自定义音效</button>'
            + (settings.soundCustomUrl ? '<button type="button" class="dm-btn is-danger" id="dmRemoveSfxBtn">移除</button>' : '')
            + '</div>');
        parts.push('<p class="dm-hint">内置 44.1kHz PCM WAV 物理模态音效，离线且兼容 iOS/Android。也可自行下载 CC0 录音（如 kenney.nl/assets/casino-audio）上传替换。</p>');
        parts.push('<label class="dm-field-row"><span>手机碰撞微震动</span><input type="checkbox" id="dmHapticsInput"' + (settings.haptics ? " checked" : "") + '></label>');
        parts.push('<label class="dm-field-row"><span>点击空白桌面也可投掷</span><input type="checkbox" id="dmTapRollInput"' + (settings.tapTableToRoll ? " checked" : "") + '></label>');
        parts.push('</div>');

        parts.push('<div class="dm-section"><h4 class="dm-section-title">桌面物理障碍物（规划中）</h4>'
            + '<p class="dm-hint">骰塔、木块与隔板等物理碰撞障碍物已记入 <code>docs/todolist.md</code>，当前版本已预留物理引擎接口。</p></div>');

        drawerBodyEl.innerHTML = parts.join("");

        var siteThemeSel = drawerBodyEl.querySelector("#dmSiteThemeSelect");
        if (siteThemeSel) {
            siteThemeSel.addEventListener("change", function () {
                if (!siteThemeSel.value) return;
                try {
                    window.configManager.applyTheme(siteThemeSel.value);
                } catch (_err) {}
                settings.bgMode = "preset";
                settings.bgPreset = "site-theme";
                vm.saveSettings();
                window.requestAnimationFrame(vm.applyVisualTheme);
            });
        }
        var upBg = drawerBodyEl.querySelector("#dmUploadBgBtn");
        if (upBg) upBg.addEventListener("click", function () { bgUploadInput.click(); });
        var rmBg = drawerBodyEl.querySelector("#dmRemoveBgBtn");
        if (rmBg) {
            rmBg.addEventListener("click", function () {
                apiDelete(API_BASE + "/background").catch(function () {});
                settings.bgImageUrl = "";
                settings.bgMode = "preset";
                vm.saveSettings();
                vm.applyVisualTheme();
                vm.renderDrawer();
            });
        }
        var bgColor = drawerBodyEl.querySelector("#dmBgColorInput");
        if (bgColor) {
            bgColor.addEventListener("input", function () {
                settings.bgMode = "color";
                settings.bgColor = bgColor.value;
                vm.saveSettings();
                vm.applyVisualTheme();
            });
        }
        var bgDim = drawerBodyEl.querySelector("#dmBgDimInput");
        if (bgDim) {
            bgDim.addEventListener("input", function () {
                settings.bgDim = Number(bgDim.value);
                if (bgDim.nextElementSibling) bgDim.nextElementSibling.textContent = settings.bgDim + "%";
                vm.saveSettings();
                vm.applyVisualTheme();
            });
        }
        var bgBlur = drawerBodyEl.querySelector("#dmBgBlurInput");
        if (bgBlur) {
            bgBlur.addEventListener("input", function () {
                settings.bgBlur = Number(bgBlur.value);
                if (bgBlur.nextElementSibling) bgBlur.nextElementSibling.textContent = settings.bgBlur + "px";
                vm.saveSettings();
                vm.applyVisualTheme();
            });
        }
        ["dmDiceBodyInput:diceBody", "dmDiceTextInput:diceText", "dmDiceEdgeInput:diceEdge"].forEach(function (spec) {
            var p = spec.split(":");
            var el = drawerBodyEl.querySelector("#" + p[0]);
            if (!el) return;
            el.addEventListener("input", function () {
                settings[p[1]] = el.value;
                vm.saveSettings();
                vm.applyVisualTheme();
            });
        });
        var sndEn = drawerBodyEl.querySelector("#dmSoundEnableInput");
        if (sndEn) {
            sndEn.addEventListener("change", function () {
                settings.soundEnabled = sndEn.checked;
                vm.saveSettings();
                vm.syncSoundButton();
            });
        }
        var sndProf = drawerBodyEl.querySelector("#dmSoundProfileInput");
        if (sndProf) {
            sndProf.addEventListener("change", function () {
                settings.soundProfile = sndProf.value;
                vm.saveSettings();
                if (audio) audio.preview();
            });
        }
        var sndVol = drawerBodyEl.querySelector("#dmSoundVolInput");
        if (sndVol) {
            sndVol.addEventListener("input", function () {
                settings.soundVolume = Number(sndVol.value);
                if (sndVol.nextElementSibling) sndVol.nextElementSibling.textContent = settings.soundVolume + "%";
                vm.saveSettings();
            });
        }
        var sndPrev = drawerBodyEl.querySelector("#dmSoundPreviewBtn");
        if (sndPrev) sndPrev.addEventListener("click", function () { if (audio) audio.preview(); });
        var upSfx = drawerBodyEl.querySelector("#dmUploadSfxBtn");
        if (upSfx) upSfx.addEventListener("click", function () { sfxUploadInput.click(); });
        var rmSfx = drawerBodyEl.querySelector("#dmRemoveSfxBtn");
        if (rmSfx) {
            rmSfx.addEventListener("click", function () {
                apiDelete(API_BASE + "/sfx").catch(function () {});
                settings.soundCustomUrl = "";
                if (settings.soundProfile === "custom") settings.soundProfile = "wood";
                vm.saveSettings();
                vm.renderDrawer();
            });
        }
        var hapEl = drawerBodyEl.querySelector("#dmHapticsInput");
        if (hapEl) hapEl.addEventListener("change", function () { settings.haptics = hapEl.checked; vm.saveSettings(); });
        var tapEl = drawerBodyEl.querySelector("#dmTapRollInput");
        if (tapEl) tapEl.addEventListener("change", function () { settings.tapTableToRoll = tapEl.checked; vm.saveSettings(); });
    }

    function renderHistoryDrawer(vm) {
        var history = vm.getState().history;
        var drawerTitleEl = vm.els.drawerTitleEl;
        var drawerBodyEl = vm.els.drawerBodyEl;
        drawerTitleEl.innerHTML = '<i class="fa fa-history" aria-hidden="true"></i>投掷记录';
        if (!history.length) {
            drawerBodyEl.innerHTML = '<div class="dm-section"><p class="dm-hint">暂无投掷记录。</p></div>';
            return;
        }
        var rows = history.map(function (item) {
            var vCls = item.level === "critical" ? "is-critical" : (item.success === true ? "is-success" : ((item.success === false || item.level === "fumble") ? "is-failure" : ""));
            var badge = item.verdict ? '<span class="dm-result-verdict ' + vCls + '" style="font-size:0.72rem;padding:1px 8px">' + escapeHtml(item.verdict) + '</span>' : "";
            return '<div class="dm-history-item">'
                + '<div class="dm-history-top"><strong>' + escapeHtml(item.label) + '</strong><span class="dm-history-val">' + escapeHtml(item.value) + '</span></div>'
                + '<div class="dm-history-top" style="color:var(--dm-muted);font-size:0.72rem"><span>' + escapeHtml(item.at + " · " + item.source) + '</span>' + badge + '</div>'
                + '</div>';
        }).join("");
        drawerBodyEl.innerHTML = '<div class="dm-btn-row"><button type="button" class="dm-btn is-danger" id="dmClearHistoryBtn"><i class="fa fa-trash-o" aria-hidden="true"></i> 清空记录</button></div>' + rows;
        var clr = drawerBodyEl.querySelector("#dmClearHistoryBtn");
        if (clr) {
            clr.addEventListener("click", function () {
                vm.setState({ history: [] });
                vm.saveHistory();
                vm.renderDrawer();
            });
        }
    }

    function resolvedDiceColors(vm) {
        var settings = vm.getState().settings;
        var preset = DICE_PRESETS.find(function (p) { return p.id === settings.dicePreset; });
        var body = settings.diceBody || (preset && preset.body) || readCssVar("--theme-dice-body", "#f6f1e7");
        var edge = settings.diceEdge || (preset && preset.edge) || readCssVar("--theme-dice-accent", readCssVar("--theme-accent-primary", "#d8b56d"));
        var text = settings.diceText || (preset && preset.text) || readableOn(body, "#24222c");
        var table = readCssVar("--theme-dice-table", readCssVar("--theme-bg-panel-muted", "#1d3a34"));
        return { body: body, text: text, edge: edge, table: table };
    }

    function applyVisualTheme(vm) {
        var st = vm.getState();
        var settings = st.settings;
        var dice3d = st.dice3d;
        var root = vm.els.root;
        var bgEl = vm.els.bgEl;
        var bgDimEl = vm.els.bgDimEl;
        var colors = resolvedDiceColors(vm);
        root.style.setProperty("--dm-accent", colors.edge);
        var blurPx = Math.max(0, Math.min(12, Number(settings.bgBlur) || 0));
        var dimPct = Math.max(0, Math.min(78, Number(settings.bgDim) || 0));

        bgEl.classList.remove("is-theme-transparent");
        bgEl.style.backgroundImage = "";
        bgEl.style.backgroundSize = "cover";
        bgEl.style.filter = blurPx > 0 ? ("blur(" + blurPx + "px)") : "none";

        if (settings.bgMode === "image" && isSafeBgUrl(settings.bgImageUrl, ["/api/plugins/dice-maiden/background/", "/api/plugins/dice-maiden/bg/"])) {
            bgEl.style.background = 'url("' + settings.bgImageUrl.trim() + '") center / cover no-repeat';
        } else if (settings.bgMode === "skin" && isSafeBgUrl(settings.bgSkinUrl, ["/api/dice-textures/assets/"])) {
            bgEl.style.background = 'url("' + settings.bgSkinUrl.trim() + '") center / cover no-repeat';
        } else if (settings.bgMode === "color") {
            bgEl.style.background = sanitizeHex(settings.bgColor, "#16332c");
        } else {
            var theme = TABLE_THEMES.find(function (t) { return t.id === settings.bgPreset; }) || TABLE_THEMES[0];
            if (theme.id === "site-theme") {
                var hasThemeBg = document.body.classList.contains("theme-coc")
                    || document.body.classList.contains("theme-cyber-2")
                    || document.body.classList.contains("theme-tome");
                if (hasThemeBg) {
                    bgEl.classList.add("is-theme-transparent");
                } else {
                    var pageBg = readCssVar("--theme-dice-table", readCssVar("--theme-bg-page", "#152a25"));
                    bgEl.style.background = "radial-gradient(ellipse at 50% 40%, color-mix(in srgb, " + pageBg + " 82%, #ffffff 18%), " + pageBg + ")";
                }
            } else {
                bgEl.style.background = theme.css;
                if (theme.bgSize) bgEl.style.backgroundSize = theme.bgSize;
            }
        }

        var alpha = (dimPct / 100).toFixed(2);
        bgDimEl.style.background = "radial-gradient(circle at 50% 44%, rgba(0,0,0," + (dimPct * 0.45 / 100).toFixed(2) + ") 0%, rgba(0,0,0," + alpha + ") 100%)";

        if (dice3d && typeof dice3d.setAppearance === "function") {
            dice3d.setAppearance({
                body: colors.body,
                text: colors.text,
                edge: colors.edge,
                table: colors.table,
                backgroundTransparent: true
            });
        }
    }

    function renderDiceRow(vm) {
        var dicePool = vm.getState().dicePool;
        var diceRowEl = vm.els.diceRowEl;
        diceRowEl.innerHTML = DIE_TYPES.map(function (t) {
            var n = Number(dicePool[t] || 0);
            var badge = n > 0
                ? '<span class="dm-die-count">' + n + '</span>'
                  + '<span class="dm-die-dec" data-dm-die-dec="' + t + '" role="button" tabindex="-1" aria-label="减少一枚 ' + t.toUpperCase() + '" title="减少一枚">−</span>'
                : "";
            return '<button type="button" class="dm-die-btn' + (n > 0 ? " is-selected" : "") + '" data-dm-die="' + t + '" title="点击切换/增加 ' + t.toUpperCase() + '（右键减少）">'
                + '<span>' + t.toUpperCase() + '</span>' + badge + '</button>';
        }).join("");
    }

    function renderDockContext(vm) {
        var st = vm.getState();
        var card = vm.activeCard();
        var mode = vm.currentRollMode();
        var dockContextEl = vm.els.dockContextEl;
        var exprInputEl = vm.els.exprInputEl;
        var throwLabelEl = vm.els.throwLabelEl;
        var leftHtml = "";
        if (st.selectedEntry && card && st.selectedEntry.cardId === card.id) {
            var valText = st.selectedEntry.ruleset === "dnd5e"
                ? ((st.selectedEntry.value >= 0 ? "+" : "") + st.selectedEntry.value)
                : String(st.selectedEntry.value);
            leftHtml = '<button type="button" class="dm-context-chip has-check" id="dmPickCheckBtn">'
                + '<i class="fa fa-check-circle" aria-hidden="true"></i>'
                + '<span>' + escapeHtml(card.name) + ' · ' + escapeHtml(st.selectedEntry.name) + ' ' + escapeHtml(valText) + '</span>'
                + '</button>'
                + '<button type="button" class="dm-context-clear" id="dmClearCheckBtn" title="切回自由掷骰">✕ 自由掷骰</button>';
        } else if (card) {
            leftHtml = '<button type="button" class="dm-context-chip" id="dmPickCheckBtn">'
                + '<i class="fa fa-id-card-o" aria-hidden="true"></i>'
                + '<span>' + escapeHtml(card.name) + ' · 选择检定项</span>'
                + '</button>';
        } else {
            leftHtml = '<button type="button" class="dm-context-chip" id="dmPickCheckBtn">'
                + '<i class="fa fa-plus" aria-hidden="true"></i>'
                + '<span>自由掷骰 · 添加玩家卡可自动检定</span>'
                + '</button>';
        }

        var rightHtml = "";
        if (mode === "percentile") {
            var diffBtns = st.selectedEntry ? [
                ["regular", "普通"],
                ["hard", "困难"],
                ["extreme", "极难"]
            ].map(function (pair) {
                return '<button type="button" class="dm-mod-btn' + (st.cocDiff === pair[0] ? " is-active" : "") + '" data-dm-diff="' + pair[0] + '">' + pair[1] + '</button>';
            }).join("") : "";
            var modBtns = [
                [-2, "罚2"], [-1, "罚1"], [0, "平"], [1, "奖1"], [2, "奖2"]
            ].map(function (pair) {
                return '<button type="button" class="dm-mod-btn' + (st.cocMod === pair[0] ? " is-active" : "") + '" data-dm-cocmod="' + pair[0] + '">' + pair[1] + '</button>';
            }).join("");
            rightHtml = '<div class="dm-modifiers">' + diffBtns + modBtns + '</div>';
        } else if (mode === "d20") {
            var advBtns = [
                ["dis", "劣势"], ["normal", "平"], ["adv", "优势"]
            ].map(function (pair) {
                return '<button type="button" class="dm-mod-btn' + (st.dndAdv === pair[0] ? " is-active" : "") + '" data-dm-adv="' + pair[0] + '">' + pair[1] + '</button>';
            }).join("");
            var dcHtml = st.selectedEntry
                ? '<input type="number" class="dm-dc-input" id="dmDockDc" min="1" max="60" placeholder="DC" value="' + escapeHtml(st.dndDc) + '" title="检定难度 DC（可选）">'
                : "";
            rightHtml = '<div class="dm-modifiers">' + advBtns + dcHtml + '</div>';
        }

        dockContextEl.innerHTML = '<div style="display:flex;align-items:center;gap:4px;min-width:0;max-width:100%">' + leftHtml + '</div>' + rightHtml;

        var label = "投掷 " + (exprInputEl.value.trim() || st.customExpr).toUpperCase();
        if (st.selectedEntry) {
            label = "检定 · " + st.selectedEntry.name;
        }
        throwLabelEl.textContent = st.rolling ? "翻滚中…" : label;
    }

    window.TrpgDiceMaidenViews = {
        buildShellMarkup: buildShellMarkup,
        resolvedDiceColors: resolvedDiceColors,
        applyVisualTheme: applyVisualTheme,
        renderDiceRow: renderDiceRow,
        renderDockContext: renderDockContext,
        renderResultCard: renderResultCard,
        renderCardsDrawer: renderCardsDrawer,
        renderAppearanceDrawer: renderAppearanceDrawer,
        renderHistoryDrawer: renderHistoryDrawer
    };
})();
