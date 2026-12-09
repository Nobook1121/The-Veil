/**
 * 骰娘模式插件前端（app.shell 槽位）。
 *
 * - 开启后主界面仅显示全屏 3D 物理骰桌（复用 /js/dice/dice3d.js + cannon-es）；
 * - 骰子一直在桌面保留直到下一次投出或手动清空，不做超时/2D 降级；
 * - 支持跟随当前站点主题、切换预设桌面主题、复用站点贴图库、纯色与上传自定义背景图；
 * - 支持添加多张玩家卡（账号角色卡库 / JSON 导入 / 临时手填，兼容 CoC 7e 与 D&D 5e），
 *   既可先选技能再投掷，也可先自由投掷后直接套用玩家卡给出检定结果；
 * - 内置物理碰撞音效与自定义音效上传；暴露 window.TrpgDiceMaiden 供陀螺仪插件联动。
 */
(function () {
    "use strict";

    var API_BASE = "/api/plugins/dice-maiden";
    var STORAGE_ACTIVE = "trpg.diceMaiden.active";
    var STORAGE_SETTINGS = "trpg.diceMaiden.settings.v1";
    var STORAGE_CARDS = "trpg.diceMaiden.cards.v1";
    var STORAGE_HISTORY = "trpg.diceMaiden.history.v1";

    var DIE_TYPES = ["d4", "d6", "d8", "d10", "d12", "d20", "d100"];

    var TABLE_THEMES = [
        {
            id: "site-theme",
            name: "跟随当前主题",
            transparent: true,
            preview: "linear-gradient(135deg, #273447, #6d5b3e)",
            css: ""
        },
        {
            id: "felt-green",
            name: "经典绿毡",
            transparent: true,
            preview: "linear-gradient(135deg, #1b4d3e, #0e2c23)",
            css: "radial-gradient(ellipse at 50% 38%, #266450 0%, #153c30 58%, #0a1f18 100%)"
        },
        {
            id: "walnut-wood",
            name: "胡桃木桌",
            transparent: true,
            preview: "linear-gradient(135deg, #5e3a22, #2b180c)",
            css: "repeating-linear-gradient(92deg, rgba(255,215,175,0.03) 0px, rgba(255,215,175,0.03) 2px, transparent 2px, transparent 14px), radial-gradient(ellipse at 50% 42%, #684128 0%, #3d2313 62%, #1d0f07 100%)"
        },
        {
            id: "midnight-velvet",
            name: "午夜丝绒",
            transparent: true,
            preview: "linear-gradient(135deg, #242f5c, #0f1329)",
            css: "radial-gradient(ellipse at 50% 36%, #2c386e 0%, #161d3d 60%, #090c1b 100%)"
        },
        {
            id: "crimson-tavern",
            name: "绯红酒馆",
            transparent: true,
            preview: "linear-gradient(135deg, #5c1c26, #24090f)",
            css: "radial-gradient(ellipse at 50% 38%, #6d222e 0%, #3a1017 60%, #190609 100%)"
        },
        {
            id: "parchment-desk",
            name: "羊皮古卷",
            transparent: true,
            preview: "linear-gradient(135deg, #d7c49e, #a58d63)",
            css: "radial-gradient(ellipse at 50% 40%, #e4d4b2 0%, #c8b288 64%, #957e56 100%)"
        },
        {
            id: "cyber-grid",
            name: "赛博暗格",
            transparent: true,
            preview: "linear-gradient(135deg, #0d2b38, #071117)",
            css: "linear-gradient(rgba(14,190,255,0.07) 1px, transparent 1px), linear-gradient(90deg, rgba(14,190,255,0.07) 1px, transparent 1px), radial-gradient(circle at 50% 45%, #0f2533 0%, #060d14 75%)",
            bgSize: "40px 40px, 40px 40px, cover"
        },
        {
            id: "obsidian",
            name: "黑曜石",
            transparent: true,
            preview: "linear-gradient(135deg, #2b2d38, #0d0e13)",
            css: "radial-gradient(ellipse at 50% 40%, #2b2e3a 0%, #161820 62%, #0a0b0f 100%)"
        }
    ];

    var DICE_PRESETS = [
        { id: "theme", name: "跟随主题", body: "", text: "", edge: "" },
        { id: "ivory", name: "象牙白", body: "#f6f1e7", text: "#26232d", edge: "#d8b56d" },
        { id: "obsidian", name: "黑曜石", body: "#23252f", text: "#f4f1e8", edge: "#8b5cf6" },
        { id: "blood", name: "血月", body: "#42151b", text: "#ffeae2", edge: "#e05a4f" },
        { id: "jade", name: "青玉", body: "#dfeee4", text: "#14382c", edge: "#5ad48a" },
        { id: "amber", name: "琥珀金", body: "#e8be6b", text: "#241707", edge: "#fff0b8" }
    ];

    var COC_ATTR_LABELS = {
        STR: "力量", CON: "体质", SIZ: "体型", DEX: "敏捷",
        APP: "外貌", INT: "智力", POW: "意志", EDU: "教育", LUC: "幸运"
    };

    var DND_ABILITY_LABELS = {
        str: "力量", dex: "敏捷", con: "体质", int: "智力", wis: "感知", cha: "魅力"
    };

    var DND_SKILLS = [
        ["acrobatics", "杂技", "dex"],
        ["animal_handling", "驯兽", "wis"],
        ["arcana", "奥秘", "int"],
        ["athletics", "运动", "str"],
        ["deception", "欺瞒", "cha"],
        ["history", "历史", "int"],
        ["insight", "洞察", "wis"],
        ["intimidation", "威吓", "cha"],
        ["investigation", "调查", "int"],
        ["medicine", "医药", "wis"],
        ["nature", "自然", "int"],
        ["perception", "察觉", "wis"],
        ["performance", "表演", "cha"],
        ["persuasion", "游说", "cha"],
        ["religion", "宗教", "int"],
        ["sleight_of_hand", "巧手", "dex"],
        ["stealth", "隐匿", "dex"],
        ["survival", "生存", "wis"]
    ];

    var GESTURE_LABELS = {
        button: "按钮投掷",
        tap: "点击桌面",
        shake: "摇动手机",
        slap: "拍动桌面",
        throw: "挥动投掷"
    };

    function resolveUserId(ctx) {
        var u = ctx && typeof ctx.getUser === "function" ? ctx.getUser() : null;
        if (u && u.user_id) return String(u.user_id);
        if (window.TrpgPluginKit && typeof window.TrpgPluginKit.currentUserId === "function") {
            return window.TrpgPluginKit.currentUserId();
        }
        return "anon";
    }

    function escapeHtml(value) {
        if (window.TrpgPluginKit && typeof window.TrpgPluginKit.escapeHtml === "function") {
            return window.TrpgPluginKit.escapeHtml(value);
        }
        return String(value == null ? "" : value)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#039;");
    }

    function isSafeBgUrl(raw, prefixes) {
        if (typeof raw !== "string") return false;
        var s = raw.trim();
        if (!s || /[\s"'()]/.test(s)) return false;
        if (window.TrpgPluginKit && typeof window.TrpgPluginKit.isSafeSameOriginUrl === "function") {
            return window.TrpgPluginKit.isSafeSameOriginUrl(s, prefixes);
        }
        if (s.indexOf("/") !== 0 || s.indexOf("//") === 0 || s.indexOf("\\") >= 0 || /[\u0000-\u001f]/.test(s)) {
            return false;
        }
        if (Array.isArray(prefixes) && prefixes.length) {
            var matched = prefixes.some(function (p) { return s.indexOf(p) === 0; });
            if (!matched) return false;
        }
        return s.split(/[?#]/, 1)[0].split("/").indexOf("..") < 0;
    }

    function sanitizeHex(raw, fallback) {
        if (window.TrpgPluginKit && typeof window.TrpgPluginKit.isSafeHexColor === "function") {
            return window.TrpgPluginKit.isSafeHexColor(raw) ? String(raw).trim() : fallback;
        }
        return (typeof raw === "string" && /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$/.test(raw.trim()))
            ? raw.trim()
            : fallback;
    }

    function readJsonStorage(key, fallback, userId) {
        try {
            var raw = (window.TrpgPluginKit && typeof window.TrpgPluginKit.readUserStorage === "function")
                ? window.TrpgPluginKit.readUserStorage("dice-maiden", key, null, userId)
                : window.localStorage.getItem("trpg:plugin:dice-maiden:u:" + (userId || "anon") + ":" + key);
            if (!raw) return fallback;
            var parsed = JSON.parse(raw);
            return parsed != null ? parsed : fallback;
        } catch (_err) {
            return fallback;
        }
    }

    function writeJsonStorage(key, value, userId) {
        var serialized = JSON.stringify(value);
        try {
            if (window.TrpgPluginKit && typeof window.TrpgPluginKit.writeUserStorage === "function") {
                window.TrpgPluginKit.writeUserStorage("dice-maiden", key, serialized, userId);
            } else {
                window.localStorage.setItem("trpg:plugin:dice-maiden:u:" + (userId || "anon") + ":" + key, serialized);
            }
        } catch (_err) {}
    }

    function randomSeed() {
        try {
            var arr = new Uint32Array(1);
            window.crypto.getRandomValues(arr);
            if (arr[0]) return arr[0];
        } catch (_err) {}
        return ((Math.random() * 0xffffffff) >>> 0) || 1;
    }

    var diceBundlePromise = null;
    function loadDice3DBundle() {
        if (window.TrpgDice3D && typeof window.TrpgDice3D.create === "function") {
            return Promise.resolve(true);
        }
        if (window.TrpgPluginKit && typeof window.TrpgPluginKit.loadDice3DBundle === "function") {
            return window.TrpgPluginKit.loadDice3DBundle();
        }
        if (diceBundlePromise) return diceBundlePromise;
        diceBundlePromise = new Promise(function (resolve) {
            var script = document.createElement("script");
            script.src = "/js/dice/dice3d.js";
            script.async = true;
            var settled = false;
            var timer = window.setTimeout(function () {
                if (settled) return;
                settled = true;
                if (script.parentNode) script.parentNode.removeChild(script);
                diceBundlePromise = null;
                resolve(false);
            }, 15000);
            script.onload = function () {
                if (settled) return;
                settled = true;
                window.clearTimeout(timer);
                var ok = Boolean(window.TrpgDice3D);
                if (!ok) {
                    if (script.parentNode) script.parentNode.removeChild(script);
                    diceBundlePromise = null;
                }
                resolve(ok);
            };
            script.onerror = function () {
                if (settled) return;
                settled = true;
                window.clearTimeout(timer);
                if (script.parentNode) script.parentNode.removeChild(script);
                diceBundlePromise = null;
                resolve(false);
            };
            document.head.appendChild(script);
        });
        return diceBundlePromise;
    }

    function apiPost(url, body) {
        if (window.TrpgApi && typeof window.TrpgApi.post === "function") {
            return window.TrpgApi.post(url, body);
        }
        var headers = { "Content-Type": "application/json", Accept: "application/json" };
        var csrf = window.currentUser && window.currentUser.csrf_token;
        if (csrf) headers["X-CSRF-Token"] = csrf;
        return fetch(url, { method: "POST", headers: headers, body: JSON.stringify(body) })
            .then(function (r) { return r.json(); });
    }

    function apiGet(url) {
        if (window.TrpgApi && typeof window.TrpgApi.get === "function") {
            return window.TrpgApi.get(url);
        }
        return fetch(url, { headers: { Accept: "application/json" } }).then(function (r) { return r.json(); });
    }

    function apiDelete(url) {
        if (window.TrpgApi && typeof window.TrpgApi.del === "function") {
            return window.TrpgApi.del(url);
        }
        var headers = { Accept: "application/json" };
        var csrf = window.currentUser && window.currentUser.csrf_token;
        if (csrf) headers["X-CSRF-Token"] = csrf;
        return fetch(url, { method: "DELETE", headers: headers }).then(function (r) { return r.json(); });
    }

    function uploadFile(url, file) {
        var formData = new FormData();
        formData.append("file", file);
        var headers = { Accept: "application/json" };
        var csrf = window.currentUser && window.currentUser.csrf_token;
        if (csrf) headers["X-CSRF-Token"] = csrf;
        return fetch(url, { method: "POST", body: formData, headers: headers })
            .then(function (r) {
                return r.json().catch(function () { return { success: false, message: "上传响应无效" }; });
            });
    }

    function readCssVar(name, fallback) {
        var nodes = [document.body, document.documentElement];
        for (var i = 0; i < nodes.length; i += 1) {
            if (!nodes[i]) continue;
            var val = window.getComputedStyle(nodes[i]).getPropertyValue(name).trim();
            if (val) return val;
        }
        return fallback;
    }

    function parseColorRgb(color) {
        var text = String(color || "").trim();
        var hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(text);
        if (hex) {
            var h = hex[1];
            if (h.length === 3) {
                return [parseInt(h[0] + h[0], 16), parseInt(h[1] + h[1], 16), parseInt(h[2] + h[2], 16)];
            }
            return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
        }
        var rgb = /^rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)/i.exec(text);
        if (rgb) return [Number(rgb[1]), Number(rgb[2]), Number(rgb[3])];
        return null;
    }

    function readableOn(bgColor, fallback) {
        var rgb = parseColorRgb(bgColor);
        if (!rgb) return fallback;
        var lum = (0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]) / 255;
        return lum > 0.54 ? "#1f1d24" : "#f5f1e6";
    }

    function normalizeRuleset(raw) {
        var text = String(raw || "").trim().toLowerCase();
        if (text === "dnd" || text === "5e" || text === "dnd5e") return "dnd5e";
        return "coc7";
    }

    function toInt(value, fallback) {
        var num = Number(value);
        return Number.isFinite(num) ? Math.round(num) : fallback;
    }

    function abilityMod(score) {
        return Math.floor((toInt(score, 10) - 10) / 2);
    }


    window.TrpgDiceMaidenCore = {
        API_BASE: API_BASE,
        STORAGE_ACTIVE: STORAGE_ACTIVE,
        STORAGE_SETTINGS: STORAGE_SETTINGS,
        STORAGE_CARDS: STORAGE_CARDS,
        STORAGE_HISTORY: STORAGE_HISTORY,
        DIE_TYPES: DIE_TYPES,
        TABLE_THEMES: TABLE_THEMES,
        DICE_PRESETS: DICE_PRESETS,
        COC_ATTR_LABELS: COC_ATTR_LABELS,
        DND_ABILITY_LABELS: DND_ABILITY_LABELS,
        DND_SKILLS: DND_SKILLS,
        GESTURE_LABELS: GESTURE_LABELS,
        resolveUserId: resolveUserId,
        escapeHtml: escapeHtml,
        isSafeBgUrl: isSafeBgUrl,
        sanitizeHex: sanitizeHex,
        readJsonStorage: readJsonStorage,
        writeJsonStorage: writeJsonStorage,
        randomSeed: randomSeed,
        loadDice3DBundle: loadDice3DBundle,
        apiPost: apiPost,
        apiGet: apiGet,
        apiDelete: apiDelete,
        uploadFile: uploadFile,
        readCssVar: readCssVar,
        parseColorRgb: parseColorRgb,
        readableOn: readableOn,
        normalizeRuleset: normalizeRuleset,
        toInt: toInt,
        abilityMod: abilityMod
    };
})();
