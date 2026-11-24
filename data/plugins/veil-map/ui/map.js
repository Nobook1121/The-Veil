/**
 * veil-map 插件前端：棋子绘制、拖拽、网格吸附、多格占位、先攻回合条与
 * 房主地图编辑。核心只提供 canvas 宿主与相机/事件通道，本文件自行请求
 * 插件自己的 HTTP 接口，并通过房间广播同步。
 */
(function () {
    "use strict";

    var API_BASE = "/api/plugins/veil-map";
    var FEET_PER_CELL = 5;
    var MIN_GRID = 16;
    // 与服务端 MAX_GRID 同步：世界包里有 282px/格的高清地图，输入框上限与
    // 归一化钳制都必须放行。
    var MAX_GRID = 512;
    var MIN_BOUNDS = 5;
    var MAX_BOUNDS = 200;
    var DEFAULT_BOUNDS = 50;
    var POLL_INTERVAL = 12000;

    // ------------------------------------------------------------------
    // 战争迷雾观感常量（对齐奥法地图 / FVTT 的三档迷雾）：
    //   未探索 → 近黑实雾，底图只留 ~5% 隐约轮廓；
    //   已探索、当前不在视野 → 深灰半透（探索记忆）；
    //   当前视野 → 不罩，昏暗光区叠一层极轻冷调与明亮区区分。
    // 边缘柔化：雾层按 1px/格 解码，离屏放大后高斯模糊，过渡带约 1.5 格宽。
    // ------------------------------------------------------------------
    var FOG_MAX_DIM = 1536;      // 雾层离屏渲染边长上限（px）：200×200 格也只有这一档
    var FOG_EDGE_PAD = 2;       // 源图四周外扩格数：给模糊补实色采样，地图边缘不虚
    var FOG_BLUR_CELLS = 0.8;   // 高斯柔化半径（格），过渡带 ≈ 1.6 格
    var FOG_REVEAL_MS = 300;    // 新揭示格子的过渡时长（只作用于档位变过的格子）
    var FOG_REVEAL_MAX_RATIO = 0.35; // 变化格超过这个比例就整层直接换，不做增量淡入
    var FOG_REVEAL_MAX_LAYERS = 3;   // 同时在淡的增量层上限（连续移动时滚动复用）
    var FOG_UNSEEN = { r: 4, g: 6, b: 10, a: 243 };     // 未探索：alpha 0.95 近黑
    var FOG_EXPLORED = { r: 14, g: 18, b: 26, a: 160 }; // 探索记忆：alpha 0.63 深灰
    var FOG_UNLIT = { r: 10, g: 14, b: 22, a: 132 };    // 视野内无光：冷暗 alpha 0.52
    var FOG_DIM = { r: 26, g: 36, b: 56, a: 40 };       // 昏暗光区：极轻冷调 alpha 0.16
    var FOG_BRIGHT = { r: 0, g: 0, b: 0, a: 0 };       // 明亮光区：不罩
    // 底图溢出地图边界的部分与「未探索」同色同透明度（此前写死 0.95，
    // 与 FOG_UNSEEN.a=243/255 差 2/255，边界处能看出色带）。
    var FOG_OVERFLOW_FILL =
        "rgba(4, 6, 10, " + (243 / 255).toFixed(4) + ")";

    function clamp(value, minimum, maximum) {
        return Math.max(minimum, Math.min(maximum, value));
    }

    function asInt(value, fallback) {
        var number = parseInt(value, 10);
        return Number.isFinite(number) ? number : fallback;
    }

    function hexToRgba(value, alpha) {
        var text = String(value || "").replace("#", "");
        if (!/^[0-9a-fA-F]{6}$/.test(text)) text = "ffaa00";
        var red = parseInt(text.slice(0, 2), 16);
        var green = parseInt(text.slice(2, 4), 16);
        var blue = parseInt(text.slice(4, 6), 16);
        return "rgba(" + red + ", " + green + ", " + blue + ", " + clamp(alpha, 0, 1) + ")";
    }

    function apiRequest(method, path, body) {
        var api = window.TrpgApi;
        if (api) {
            if (method === "GET") return api.get(API_BASE + path);
            if (method === "PUT") return api.put(API_BASE + path, body);
            if (method === "POST") return api.post(API_BASE + path, body);
            if (method === "DELETE") return api.del(API_BASE + path);
        }
        var isForm = typeof FormData !== "undefined" && body instanceof FormData;
        var options = { method: method, headers: { Accept: "application/json" } };
        var csrf = window.currentUser && window.currentUser.csrf_token;
        if (csrf && method !== "GET") options.headers["X-CSRF-Token"] = csrf;
        if (isForm) {
            options.body = body;
        } else if (body !== undefined) {
            options.headers["Content-Type"] = "application/json";
            options.body = JSON.stringify(body);
        }
        return fetch(API_BASE + path, options).then(function (response) {
            return response.json().catch(function () {
                return { success: false, message: "服务器返回了无效响应。" };
            });
        });
    }

    function roundRect(context, x, y, width, height, radius) {
        var r = Math.max(0, Math.min(radius, width / 2, height / 2));
        context.beginPath();
        context.moveTo(x + r, y);
        context.lineTo(x + width - r, y);
        context.quadraticCurveTo(x + width, y, x + width, y + r);
        context.lineTo(x + width, y + height - r);
        context.quadraticCurveTo(x + width, y + height, x + width - r, y + height);
        context.lineTo(x + r, y + height);
        context.quadraticCurveTo(x, y + height, x, y + height - r);
        context.lineTo(x, y + r);
        context.quadraticCurveTo(x, y, x + r, y);
        context.closePath();
    }

    function mountMap(host, ctx) {
        if (!host || !ctx || !ctx.room || !ctx.room.id) return { destroy: function () {} };

        var permissions = Array.isArray(ctx.permissions) ? ctx.permissions : [];
        var canManage = permissions.indexOf("token.move.dm") >= 0 || permissions.indexOf("map.edit") >= 0;
        var destroyed = false;
        var mapState = null;
        var combat = { active: false };
        var serverCanManage = false;
        // 房间级开关：默认允许玩家移动自己的棋子；KP 关闭后只有房主/房管能动。
        var playerMoveAllowed = true;
        var selectedId = "";
        var dragging = null;
        var panning = null;
        var drawScheduled = false;
        var loadSeq = 0;
        var memberKey = "";
        var memberTimer = 0;
        var pollTimer = 0;
        var hintTimer = 0;
        var unsubscribers = [];
        var socket = null;
        var socketHandler = null;
        var fogState = { enabled: false };
        var fogMask = null;
        // 掩码版本号：内容或网格几何变化才 +1；雾层离屏重建与揭示动画只看它。
        var fogMaskVersion = 0;
        var fogRenderVersion = -1;
        var fogRenderGeo = "";
        var fogBase = null;          // 当前掩码对应的整层雾（无动画，直接贴）
        var fogBaseCanvas = null;    // 整层雾画布（复用，避免每次重建分配大画布）
        var fogSourceCanvas = null;  // 1px/格 源画布（复用）
        var fogPrevMask = null;      // 上一版掩码：只用于算增量格子
        var fogReveals = [];         // 增量层：旧档位像素，按区域淡出
        var fogHidden = false;
        var fogFilterSupport = null;
        // 底图摆放：核心舞台可能用显式尺寸/偏移绘制（stage 事件带回），缺省=自然像素居中。
        var stageBackground = { width: 0, height: 0, offsetX: 0, offsetY: 0 };
        var fogBackgroundSize = { width: 0, height: 0 };
        var fogBackgroundUrl = "";
        var fogBackgroundProbe = null;
        // 剧本场景地图的标定与标记（服务端已按观察者过滤 DM 版内容）。
        var sceneBinding = null;
        // 光照引擎（ui/lighting.js）：离屏合成 + 墙体可见多边形 + 暗视。
        // 资源加载失败时退回旧式逐光源渐变，避免直接黑屏。
        var lightingEngine = window.VeilLighting && typeof window.VeilLighting.createEngine === "function"
            ? window.VeilLighting.createEngine()
            : null;

        host.classList.add("ws-plugin-map");

        var canvas = document.createElement("canvas");
        canvas.className = "vmap-canvas";
        canvas.setAttribute("aria-label", "地图棋子层");
        host.appendChild(canvas);

        var turnbar = document.createElement("div");
        turnbar.className = "vmap-turnbar";
        turnbar.hidden = true;
        host.appendChild(turnbar);

        var hint = document.createElement("div");
        hint.className = "vmap-hint";
        hint.hidden = true;
        host.appendChild(hint);

        var fogToggle = document.createElement("button");
        fogToggle.type = "button";
        fogToggle.className = "vmap-fog-toggle";
        fogToggle.hidden = true;
        host.appendChild(fogToggle);

        var menu = document.createElement("div");
        menu.className = "vmap-menu";
        menu.hidden = true;
        menu.setAttribute("role", "menu");
        document.body.appendChild(menu);

        var panel = document.createElement("div");
        panel.className = "vmap-panel";
        panel.hidden = true;
        panel.innerHTML = [
            '<div class="vmap-panel-title"><span data-vmap-panel-title>地图设置</span>',
            '<button type="button" data-vmap-close aria-label="关闭">×</button></div>',
            '<div data-vmap-section="scene">',
            '<div class="vmap-section-label">场景</div>',
            '<label class="vmap-field">当前场景',
            '<select data-vmap-scene-select></select></label>',
            '<label class="vmap-field">新场景名称',
            '<input type="text" maxlength="80" placeholder="例如：地下室" data-vmap-scene-title></label>',
            '<div class="vmap-actions">',
            '<button type="button" data-vmap-switch-scene>切换场景</button>',
            '<button type="button" class="secondary" data-vmap-create-scene>新建空场景</button>',
            '<button type="button" class="secondary" data-vmap-copy-scene>复制当前场景</button>',
            '</div>',
            '<div class="vmap-divider"></div>',
            '<div class="vmap-section-label">地图</div>',
            '<label class="vmap-field">网格尺寸（px）',
            '<input type="number" min="' + MIN_GRID + '" max="' + MAX_GRID + '" step="8" data-vmap-grid></label>',
            '<label class="vmap-field">地图边界（格）',
            '<input type="number" min="' + MIN_BOUNDS + '" max="' + MAX_BOUNDS + '" step="1" data-vmap-bounds></label>',
            '<label class="vmap-field">背景图地址',
            '<input type="url" maxlength="2048" placeholder="https://… 或 /assets/…" data-vmap-bg></label>',
            '<label class="vmap-check"><input type="checkbox" data-vmap-fog-enabled> 启用战争迷雾</label>',
            '<label class="vmap-field">默认视野半径（格）',
            '<input type="number" min="1" max="400" step="1" data-vmap-fog-vision></label>',
            '<label class="vmap-field">探索记录范围',
            '<select data-vmap-fog-scope>',
            '<option value="observer">按观察者（默认，各自记录）</option>',
            '<option value="party">队伍共享</option>',
            '</select></label>',
            '<div class="vmap-note" data-vmap-fog-info hidden></div>',
            '<div class="vmap-divider"></div>',
            '<div class="vmap-section-label">棋子权限</div>',
            '<label class="vmap-check"><input type="checkbox" data-vmap-player-move> 玩家可移动自己的棋子</label>',
            '<div class="vmap-note">关闭后只有房主或房管可以移动棋子；服务端会拒绝玩家的移动请求。</div>',
            '<div class="vmap-divider"></div>',
            '<div class="vmap-section-label">场景光源</div>',
            '<div class="vmap-light-list" data-vmap-light-list></div>',
            '<div class="vmap-actions"><button type="button" data-vmap-save-lights>保存光源开关</button></div>',
            '<div class="vmap-actions">',
            '<button type="button" data-vmap-save-map>保存地图</button>',
            '<button type="button" class="secondary" data-vmap-close>关闭</button>',
            "</div>",
            '<div class="vmap-divider"></div>',
            '<div class="vmap-section-label">导入地图</div>',
            '<label class="vmap-field">地图文件（PNG / JPG / WEBP / BMP、UVTT / dd2vtt、Foundry 场景 JSON，最大 64MB）',
            '<input type="file" accept=".png,.jpg,.jpeg,.webp,.bmp,.uvtt,.dd2vtt,.json,image/png,image/jpeg,image/webp,image/bmp,application/json" data-vmap-import></label>',
            '<div class="vmap-note" data-vmap-import-help>UVTT / Foundry 会一并带出墙体、门与光源；Foundry 仅支持内嵌背景图的场景。</div>',
            '<div class="vmap-actions"><button type="button" data-vmap-import-map>导入地图</button></div>',
            '<div class="vmap-note" data-vmap-import-info hidden></div>',
            '<div class="vmap-calibration" data-vmap-calibration hidden>',
            '<div class="vmap-note" data-vmap-calibration-info></div>',
            '<label class="vmap-field">横向格数',
            '<input type="number" min="1" max="400" step="1" data-vmap-cells-across></label>',
            '<div class="vmap-row">',
            '<label class="vmap-field">格线横向偏移（px）<input type="number" min="0" step="1" data-vmap-offset-x></label>',
            '<label class="vmap-field">格线纵向偏移（px）<input type="number" min="0" step="1" data-vmap-offset-y></label>',
            "</div>",
            '<div class="vmap-actions"><button type="button" data-vmap-save-calibration>保存标定</button></div>',
            "</div>",
            '<div class="vmap-divider"></div>',
            '<div class="vmap-section-label">地图图例（DM）</div>',
            '<div class="vmap-note">标记含义来自剧本；DM 版标记与说明只对房主/房管显示。</div>',
            '<div class="vmap-legend" data-vmap-marker-legend></div>',
            "</div>",
            '<div data-vmap-section="token">',
            '<div class="vmap-divider"></div>',
            '<div class="vmap-section-label">添加棋子</div>',
            '<label class="vmap-field">名称',
            '<input type="text" maxlength="40" placeholder="NPC / 怪物名称" data-vmap-token-name></label>',
            '<div class="vmap-row">',
            '<label class="vmap-field">宽（格）<input type="number" min="1" max="4" value="1" data-vmap-token-w></label>',
            '<label class="vmap-field">高（格）<input type="number" min="1" max="4" value="1" data-vmap-token-h></label>',
            "</div>",
            '<div class="vmap-actions"><button type="button" data-vmap-add-token>添加棋子</button></div>',
            "</div>",
        ].join("");
        host.appendChild(panel);

        var context = canvas.getContext("2d");
        var panelGrid = panel.querySelector("[data-vmap-grid]");
        var panelBounds = panel.querySelector("[data-vmap-bounds]");
        var panelBackground = panel.querySelector("[data-vmap-bg]");
        var panelName = panel.querySelector("[data-vmap-token-name]");
        var panelWidth = panel.querySelector("[data-vmap-token-w]");
        var panelHeight = panel.querySelector("[data-vmap-token-h]");
        var panelTitle = panel.querySelector("[data-vmap-panel-title]");
        var panelSections = panel.querySelectorAll("[data-vmap-section]");
        var panelImport = panel.querySelector("[data-vmap-import]");
        var panelImportInfo = panel.querySelector("[data-vmap-import-info]");
        var panelFogEnabled = panel.querySelector("[data-vmap-fog-enabled]");
        var panelFogVision = panel.querySelector("[data-vmap-fog-vision]");
        var panelFogScope = panel.querySelector("[data-vmap-fog-scope]");
        var panelPlayerMove = panel.querySelector("[data-vmap-player-move]");
        var panelFogInfo = panel.querySelector("[data-vmap-fog-info]");
        var panelLightList = panel.querySelector("[data-vmap-light-list]");
        var panelCalibration = panel.querySelector("[data-vmap-calibration]");
        var panelCalibrationInfo = panel.querySelector("[data-vmap-calibration-info]");
        var panelCellsAcross = panel.querySelector("[data-vmap-cells-across]");
        var panelOffsetX = panel.querySelector("[data-vmap-offset-x]");
        var panelOffsetY = panel.querySelector("[data-vmap-offset-y]");
        var panelSceneSelect = panel.querySelector("[data-vmap-scene-select]");
        var panelSceneTitle = panel.querySelector("[data-vmap-scene-title]");

        function notify(message, type) {
            ctx.notify(String(message || ""), type || "info");
        }

        function gridSize() {
            return clamp(asInt(mapState && mapState.grid_size, ctx.getGridSize()), MIN_GRID, MAX_GRID);
        }

        function gridOffset() {
            var grid = gridSize();
            var offset = mapState && mapState.grid_offset;
            return {
                x: clamp(asInt(offset && offset.x, 0), -grid, grid),
                y: clamp(asInt(offset && offset.y, 0), -grid, grid),
            };
        }

        // 迷雾掩码是 base64 位图，按 (row * bounds + col) 排列；服务端是唯一
        // 计算方，这里只负责解码和绘制，不做任何视线裁剪。
        function decodeMask(text, size) {
            var mask = new Uint8Array(size);
            var raw;
            try {
                raw = window.atob(String(text || ""));
            } catch (error) {
                return mask;
            }
            for (var index = 0; index < raw.length; index += 1) {
                var byte = raw.charCodeAt(index);
                if (!byte) continue;
                for (var bit = 0; bit < 8; bit += 1) {
                    var slot = index * 8 + bit;
                    if (slot >= size) break;
                    if (byte & (1 << bit)) mask[slot] = 1;
                }
            }
            return mask;
        }

        function applyFog(fog) {
            if (!fog || fog.enabled !== true) {
                fogState = { enabled: false };
                fogMask = null;
                resetFogRender();
                updateFogToggle();
                return;
            }
            var bounds = asInt(fog.bounds_cells, DEFAULT_BOUNDS);
            var size = Math.max(1, bounds) * Math.max(1, bounds);
            var previous = fogMask;
            var previousGrid = asInt(fogState.grid_size, 0);
            fogState = fog;
            fogMask = {
                bounds: bounds,
                explored: decodeMask(fog.explored, size),
                visible: decodeMask(fog.visible, size),
                bright: decodeMask(fog.bright, size),
                dim: decodeMask(fog.dim, size),
            };
            if (!previous || previous.bounds !== bounds ||
                asInt(fog.grid_size, 0) !== previousGrid ||
                !sameMask(previous.explored, fogMask.explored) ||
                !sameMask(previous.visible, fogMask.visible) ||
                !sameMask(previous.bright, fogMask.bright) ||
                !sameMask(previous.dim, fogMask.dim)) {
                fogMaskVersion += 1;
            }
            updateFogToggle();
        }

        function updateFogToggle() {
            var show = (canManage || serverCanManage) && fogState.enabled === true;
            fogToggle.hidden = !show;
            fogToggle.textContent = fogHidden ? "显示迷雾" : "隐藏迷雾";
        }

        // ------------------------------------------------------------------
        // 迷雾渲染管线：解码（1px/格）→ 离屏柔化 → 版本化缓存 → 贴回主画布。
        // 雾层只在掩码版本变化时重建；相机平移/缩放只平移已渲染的雾层。
        // ------------------------------------------------------------------

        function sameMask(left, right) {
            if (!left || !right || left.length !== right.length) return false;
            for (var index = 0; index < left.length; index += 1) {
                if (left[index] !== right[index]) return false;
            }
            return true;
        }

        function supportsFogBlur() {
            if (fogFilterSupport === null) {
                var probe = document.createElement("canvas").getContext("2d");
                fogFilterSupport = false;
                if (probe && typeof probe.filter === "string") {
                    probe.filter = "blur(2px)";
                    fogFilterSupport = probe.filter === "blur(2px)";
                }
            }
            return fogFilterSupport;
        }

        function applyStageGeometry(raw) {
            // 核心舞台的底图摆放（显式尺寸/偏移）；缺省 = 自然像素居中于世界原点。
            var geometry = raw && typeof raw === "object" ? raw : {};
            stageBackground = {
                width: Number(geometry.width) > 0 ? Number(geometry.width) : 0,
                height: Number(geometry.height) > 0 ? Number(geometry.height) : 0,
                offsetX: Number(geometry.offsetX) || 0,
                offsetY: Number(geometry.offsetY) || 0,
            };
        }

        function probeFogBackground() {
            // 底图真实像素尺寸：宿主按图片自然尺寸绘制，meta 与之不符时以图片为准。
            var url = String((mapState && mapState.background) || "");
            if (!url) {
                fogBackgroundSize = { width: 0, height: 0 };
                fogBackgroundUrl = "";
                return;
            }
            if (url === fogBackgroundUrl && fogBackgroundSize.width > 0) return;
            var probe = new Image();
            fogBackgroundProbe = probe;
            fogBackgroundUrl = url;
            probe.onload = function () {
                if (destroyed || fogBackgroundProbe !== probe) return;
                fogBackgroundSize = {
                    width: Math.max(0, Math.round(probe.naturalWidth || probe.width || 0)),
                    height: Math.max(0, Math.round(probe.naturalHeight || probe.height || 0)),
                };
                scheduleDraw();
            };
            probe.onerror = function () {
                // 图片加载失败：退回 background_meta 的尺寸，不阻塞迷雾。
            };
            probe.src = url;
        }

        function fogTierFor(mask, index) {
            // 视野内按明/暗光区分层；已探索不在视野 → 记忆半暗；其余近黑实雾。
            if (!mask) return FOG_UNSEEN;
            if (mask.visible[index]) {
                if (mask.bright[index]) return FOG_BRIGHT;
                if (mask.dim[index]) return FOG_DIM;
                return FOG_UNLIT;
            }
            return mask.explored[index] ? FOG_EXPLORED : FOG_UNSEEN;
        }

        function blurFogAxis(source, target, width, height, horizontal) {
            for (var y = 0; y < height; y += 1) {
                for (var x = 0; x < width; x += 1) {
                    var red = 0, green = 0, blue = 0, alpha = 0;
                    for (var step = -1; step <= 1; step += 1) {
                        var sampleX = horizontal ? Math.min(width - 1, Math.max(0, x + step)) : x;
                        var sampleY = horizontal ? y : Math.min(height - 1, Math.max(0, y + step));
                        var index = (sampleY * width + sampleX) * 4;
                        red += source[index];
                        green += source[index + 1];
                        blue += source[index + 2];
                        alpha += source[index + 3];
                    }
                    var slot = (y * width + x) * 4;
                    target[slot] = red / 3;
                    target[slot + 1] = green / 3;
                    target[slot + 2] = blue / 3;
                    target[slot + 3] = alpha / 3;
                }
            }
        }

        function blurFogSource(image, width, height) {
            // 没有 ctx.filter 的浏览器退化路径：在 1px/格 源图上做两轮三点盒式模糊。
            var data = image.data;
            var buffer = new Uint8ClampedArray(data.length);
            for (var pass = 0; pass < 2; pass += 1) {
                blurFogAxis(data, buffer, width, height, true);
                blurFogAxis(buffer, data, width, height, false);
            }
        }

        function fogGrid() {
            return Math.max(1, asInt(fogState.grid_size, gridSize()));
        }

        function fogCellPx() {
            // 整层与增量层共用同一「格 → 像素」密度：两处柔化半径一致，叠起来无缝。
            var bounds = Math.max(1, fogMask ? fogMask.bounds : 1);
            var world = bounds * fogGrid();
            var side = Math.max(1, Math.round(world * Math.min(1, FOG_MAX_DIM / world)));
            return side / bounds;
        }

        /**
         * 渲染一块雾区（掩码格坐标）。``paint(cellX, cellY)`` 返回档位或 null（透明）。
         * 区域四周按 FOG_EDGE_PAD 外扩补采样：外扩格画在画布之外，只喂模糊，
         * 不会盖到相邻格子，地图边缘也保持实雾。
         */
        function renderFogRegion(paint, cellX, cellY, cols, rows, soften, reuse) {
            var bounds = Math.max(1, fogMask.bounds);
            var pad = FOG_EDGE_PAD;
            var wide = Math.max(1, cols) + pad * 2;
            var high = Math.max(1, rows) + pad * 2;
            // 1px/格 源画布复用：整层重建不再每帧分配新画布（9MB 级）。
            var source = fogSourceCanvas || document.createElement("canvas");
            fogSourceCanvas = source;
            if (source.width !== wide || source.height !== high) {
                source.width = wide;
                source.height = high;
            }
            var sourceContext = source.getContext("2d");
            if (!sourceContext) return null;
            var image = sourceContext.createImageData(wide, high);
            var data = image.data;
            var painted = false;
            for (var row = 0; row < high; row += 1) {
                var sampleY = clamp(cellY + row - pad, 0, bounds - 1);
                for (var col = 0; col < wide; col += 1) {
                    var sampleX = clamp(cellX + col - pad, 0, bounds - 1);
                    var tier = paint(sampleX, sampleY);
                    if (!tier) continue;
                    painted = true;
                    var offset = (row * wide + col) * 4;
                    data[offset] = tier.r;
                    data[offset + 1] = tier.g;
                    data[offset + 2] = tier.b;
                    data[offset + 3] = tier.a;
                }
            }
            if (!painted) return null;
            var blurred = supportsFogBlur() && soften !== "smooth";
            if (!blurred) blurFogSource(image, wide, high);
            sourceContext.putImageData(image, 0, 0);

            var cellPx = fogCellPx();
            var layerWidth = Math.max(1, Math.round(Math.max(1, cols) * cellPx));
            var layerHeight = Math.max(1, Math.round(Math.max(1, rows) * cellPx));
            var layer = reuse && reuse.width === layerWidth && reuse.height === layerHeight
                ? reuse
                : document.createElement("canvas");
            if (layer.width !== layerWidth || layer.height !== layerHeight) {
                layer.width = layerWidth;
                layer.height = layerHeight;
            }
            var layerContext = layer.getContext("2d");
            if (!layerContext) return null;
            layerContext.clearRect(0, 0, layer.width, layer.height);
            // 有 GPU 高斯模糊时按整格块放大（模糊负责柔化）；退化路径靠双线性补软。
            layerContext.imageSmoothingEnabled = !blurred;
            if (blurred) {
                layerContext.filter = "blur(" + (Math.max(1.5, cellPx * FOG_BLUR_CELLS)).toFixed(2) + "px)";
            }
            layerContext.drawImage(source, -pad * cellPx, -pad * cellPx, wide * cellPx, high * cellPx);
            layerContext.filter = "none";
            return { canvas: layer, cellX: cellX, cellY: cellY, cols: Math.max(1, cols), rows: Math.max(1, rows) };
        }

        function buildFogBase() {
            var bounds = Math.max(1, fogMask.bounds);
            var built = renderFogRegion(function (cellX, cellY) {
                return fogTierFor(fogMask, cellY * bounds + cellX);
            }, 0, 0, bounds, bounds, null, fogBaseCanvas);
            if (built) fogBaseCanvas = built.canvas;
            return built;
        }

        /** 增量层：只画「档位变过」的格子，内容是旧档位，叠在新雾层上淡出。 */
        function buildFogDelta(previous, next) {
            var bounds = Math.max(1, next.bounds);
            var minX = bounds, minY = bounds, maxX = -1, maxY = -1, changed = 0;
            for (var cellY = 0; cellY < bounds; cellY += 1) {
                for (var cellX = 0; cellX < bounds; cellX += 1) {
                    var index = cellY * bounds + cellX;
                    if (fogTierFor(previous, index) === fogTierFor(next, index)) continue;
                    changed += 1;
                    if (cellX < minX) minX = cellX;
                    if (cellX > maxX) maxX = cellX;
                    if (cellY < minY) minY = cellY;
                    if (cellY > maxY) maxY = cellY;
                }
            }
            // 没有新增/回退的格子 → 直接换层，不淡入（不闪）。
            if (!changed) return null;
            // 变化面太大（开关迷雾、换场景）：整层直接换，避免大块淡入反而晃眼。
            if (changed > bounds * bounds * FOG_REVEAL_MAX_RATIO) return null;
            return renderFogRegion(function (cellX, cellY) {
                var index = cellY * bounds + cellX;
                var was = fogTierFor(previous, index);
                if (was === fogTierFor(next, index)) return null;
                return was;
            }, minX, minY, maxX - minX + 1, maxY - minY + 1, "smooth");
        }

        function cloneFogMask(mask) {
            if (!mask) return null;
            return {
                bounds: mask.bounds,
                explored: new Uint8Array(mask.explored),
                visible: new Uint8Array(mask.visible),
                bright: new Uint8Array(mask.bright),
                dim: new Uint8Array(mask.dim),
            };
        }

        function fogRevealProgress(reveal) {
            if (!reveal.start) return 1;
            return clamp((performance.now() - reveal.start) / FOG_REVEAL_MS, 0, 1);
        }

        function easeFogReveal(progress) {
            return progress * progress * (3 - 2 * progress);
        }

        function resetFogRender() {
            fogBase = null;
            fogPrevMask = null;
            fogReveals = [];
            fogRenderVersion = -1;
            fogRenderGeo = "";
        }

        function fogGeometryKey() {
            return String(fogMask ? fogMask.bounds : 0) + "|" + fogGrid();
        }

        function ensureFogRender() {
            if (!fogMask) return null;
            if (fogRenderVersion === fogMaskVersion && fogBase) return fogBase;
            var geometryKey = fogGeometryKey();
            var previous = fogPrevMask;
            var next = buildFogBase();
            if (next) {
                if (previous && previous.bounds === fogMask.bounds && fogRenderGeo === geometryKey) {
                    // 连续快速更新：增量层滚动复用，动画始终只覆盖变化的格子。
                    var reveal = buildFogDelta(previous, fogMask);
                    if (reveal) {
                        reveal.start = performance.now();
                        fogReveals.push(reveal);
                        while (fogReveals.length > FOG_REVEAL_MAX_LAYERS) fogReveals.shift();
                    }
                } else {
                    // 网格/边界变了：层几何对不上，直接换层，不做增量动画。
                    fogReveals = [];
                }
                fogBase = next;
                fogPrevMask = cloneFogMask(fogMask);
                fogRenderGeo = geometryKey;
            }
            fogRenderVersion = fogMaskVersion;
            return fogBase;
        }

        function backgroundRect() {
            // 与核心舞台的底图绘制同源：显式尺寸优先，其次真实图片自然尺寸，
            // 最后退回 background_meta；缺省摆放是「居中于世界原点」。
            var geometry = stageBackground || {};
            var meta = mapState && mapState.background_meta;
            var width = Number(geometry.width) > 0 ? Number(geometry.width) : 0;
            var height = Number(geometry.height) > 0 ? Number(geometry.height) : 0;
            var offsetX = Number(geometry.offsetX) || 0;
            var offsetY = Number(geometry.offsetY) || 0;
            if (width <= 0 || height <= 0) {
                width = asInt(fogBackgroundSize.width, 0);
                height = asInt(fogBackgroundSize.height, 0);
                offsetX = 0;
                offsetY = 0;
            }
            if (width <= 0 || height <= 0) {
                width = asInt(meta && meta.width, 0);
                height = asInt(meta && meta.height, 0);
            }
            if (width <= 0 || height <= 0) return null;
            return {
                x0: offsetX - width / 2,
                y0: offsetY - height / 2,
                x1: offsetX + width / 2,
                y1: offsetY + height / 2,
            };
        }

        function playableRect(boundsX, boundsY, side) {
            // 可玩区 = 底图矩形 ∪ 地图边界网格：任何一侧更大都要被雾罩住，
            // 这样雾层四边在任何缩放/平移下都贴住「地图可玩区域」。
            var rect = { x0: boundsX, y0: boundsY, x1: boundsX + side, y1: boundsY + side };
            var map = backgroundRect();
            if (map) {
                rect.x0 = Math.min(rect.x0, map.x0);
                rect.y0 = Math.min(rect.y0, map.y0);
                rect.x1 = Math.max(rect.x1, map.x1);
                rect.y1 = Math.max(rect.y1, map.y1);
            }
            return rect;
        }

        function fillFogRect(x0, y0, x1, y1) {
            if (x1 <= x0 || y1 <= y0) return;
            var topLeft = ctx.worldToScreen(x0, y0);
            var bottomRight = ctx.worldToScreen(x1, y1);
            context.fillRect(topLeft.x, topLeft.y, bottomRight.x - topLeft.x, bottomRight.y - topLeft.y);
        }

        function fillFogOutsideBounds(playable, boundsX, boundsY, side) {
            // 网格边界之外的图像（底图比边界大）整体罩未探索实雾；
            // 反过来「边界比底图大」时由雾层自己覆盖，这里不做事。
            var boundsX1 = boundsX + side;
            var boundsY1 = boundsY + side;
            if (playable.x0 >= boundsX && playable.x1 <= boundsX1 &&
                playable.y0 >= boundsY && playable.y1 <= boundsY1) return;
            context.fillStyle = FOG_OVERFLOW_FILL;
            if (playable.x0 < boundsX) fillFogRect(playable.x0, playable.y0, boundsX, playable.y1);
            if (playable.x1 > boundsX1) fillFogRect(boundsX1, playable.y0, playable.x1, playable.y1);
            var innerX0 = Math.max(playable.x0, boundsX);
            var innerX1 = Math.min(playable.x1, boundsX1);
            if (playable.y0 < boundsY) fillFogRect(innerX0, playable.y0, innerX1, boundsY);
            if (playable.y1 > boundsY1) fillFogRect(innerX0, boundsY1, innerX1, playable.y1);
        }

        function drawFog(camera) {
            if (fogState.enabled !== true || fogHidden || !fogMask) return;
            var base = ensureFogRender();
            if (!base) return;
            var bounds = fogMask.bounds;
            var grid = fogGrid();
            var half = asInt(fogState.half, Math.floor(bounds / 2));
            var offset = fogState.grid_offset || { x: 0, y: 0 };
            var boundsX = (Number(offset.x) || 0) - half * grid;
            var boundsY = (Number(offset.y) || 0) - half * grid;
            var sideWorld = bounds * grid;
            var playable = playableRect(boundsX, boundsY, sideWorld);
            var playableTopLeft = ctx.worldToScreen(playable.x0, playable.y0);
            var playableBottomRight = ctx.worldToScreen(playable.x1, playable.y1);
            var boundsTopLeft = ctx.worldToScreen(boundsX, boundsY);
            var boundsPx = sideWorld * camera.zoom;

            context.save();
            context.imageSmoothingEnabled = true;
            // 雾层只在「可玩区」内出现：底图 ∪ 网格边界，四边精确贴住地图。
            context.beginPath();
            context.rect(
                playableTopLeft.x,
                playableTopLeft.y,
                playableBottomRight.x - playableTopLeft.x,
                playableBottomRight.y - playableTopLeft.y
            );
            context.clip();
            fillFogOutsideBounds(playable, boundsX, boundsY, sideWorld);
            context.drawImage(base.canvas, boundsTopLeft.x, boundsTopLeft.y, boundsPx, boundsPx);

            // 增量揭示：只把「档位变过」的小区域叠回旧档位再淡出，
            // 未变化的格子一帧都不重绘，所以整层不会再闪。
            var kept = [];
            for (var index = 0; index < fogReveals.length; index += 1) {
                var reveal = fogReveals[index];
                var progress = fogRevealProgress(reveal);
                if (progress >= 1) continue;
                kept.push(reveal);
                var revealTopLeft = ctx.worldToScreen(
                    boundsX + reveal.cellX * grid,
                    boundsY + reveal.cellY * grid
                );
                context.globalAlpha = 1 - easeFogReveal(progress);
                context.drawImage(
                    reveal.canvas,
                    revealTopLeft.x,
                    revealTopLeft.y,
                    reveal.cols * grid * camera.zoom,
                    reveal.rows * grid * camera.zoom
                );
                context.globalAlpha = 1;
            }
            fogReveals = kept;
            context.restore();
            if (fogReveals.length) scheduleDraw();
        }

        function newRequestId() {
            if (window.crypto && typeof window.crypto.randomUUID === "function") {
                return window.crypto.randomUUID();
            }
            return "req-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 10);
        }

        function writeBody(extra) {
            var body = extra || {};
            body.request_id = newRequestId();
            body.revision = asInt(mapState && mapState.revision, 0);
            return body;
        }

        function applyWriteFailure(response, fallback) {
            if (response && response.data && response.data.map) {
                applyPayload(response.data);
            }
            var message = (response && response.message) || fallback;
            notify(String(message), "error");
        }

        function tokens() {
            return mapState && Array.isArray(mapState.tokens) ? mapState.tokens : [];
        }

        function activeTokens() {
            return tokens();
        }

        function resizeCanvas() {
            var viewport = ctx.getViewport();
            var dpr = Math.min(window.devicePixelRatio || 1, 2);
            var width = Math.max(1, Math.round(viewport.width));
            var height = Math.max(1, Math.round(viewport.height));
            if (canvas.width !== Math.round(width * dpr) || canvas.height !== Math.round(height * dpr)) {
                canvas.width = Math.round(width * dpr);
                canvas.height = Math.round(height * dpr);
            }
            if (context) context.setTransform(dpr, 0, 0, dpr, 0, 0);
            return { width: width, height: height };
        }

        function combatantForToken(token) {
            if (!combat || combat.active !== true) return null;
            var order = Array.isArray(combat.order) ? combat.order : [];
            var rawBinding = String(token.combatant || "").toLowerCase();
            var candidates = [
                rawBinding,
                String(token.combatant_name || "").toLowerCase(),
                String(token.name || "").toLowerCase()
            ];
            if (rawBinding.indexOf("npc:") === 0) candidates.push(rawBinding.slice(4));
            var boundId = String((token.combat && token.combat.combatant_id) || "").toLowerCase();
            var owner = String(token.owner_user_id || "");
            for (var i = 0; i < order.length; i += 1) {
                var item = order[i] || {};
                var name = String(item.name || "").toLowerCase();
                if (candidates.indexOf(name) >= 0) return item;
                if (boundId && String(item.combatant_id || "").toLowerCase() === boundId) return item;
                if (owner && String(item.user_id || "") === owner) return item;
            }
            return null;
        }

        function isCurrentActor(token) {
            var item = combatantForToken(token);
            return Boolean(item && String(item.name || "") === String(combat.current || ""));
        }

        function canMove(token) {
            if (canManage || serverCanManage) return true;
            if (playerMoveAllowed === false) return false;
            return String(token.owner_user_id || "") === String(ctx.user.id || "");
        }

        function moveBlockedMessage() {
            return playerMoveAllowed === false
                ? "KP 已关闭「玩家可移动自己的棋子」，请联系房主或房管移动。"
                : "你只能移动自己绑定的棋子。";
        }

        function tokenWorld(token) {
            var grid = gridSize();
            var origin = gridOffset();
            var cellX = Number(token.cell_x);
            var cellY = Number(token.cell_y);
            if (!Number.isFinite(cellX) || !Number.isFinite(cellY)) {
                cellX = Math.floor(((Number(token.x) || 0) - origin.x) / grid + 1e-9);
                cellY = Math.floor(((Number(token.y) || 0) - origin.y) / grid + 1e-9);
            }
            var fractionX = Number(token.offset_x);
            var fractionY = Number(token.offset_y);
            if (!Number.isFinite(fractionX)) fractionX = 0;
            if (!Number.isFinite(fractionY)) fractionY = 0;
            return {
                x: origin.x + (cellX + fractionX) * grid,
                y: origin.y + (cellY + fractionY) * grid,
            };
        }

        function setTokenCell(token, cellX, cellY) {
            token.cell_x = cellX;
            token.cell_y = cellY;
            token.offset_x = 0;
            token.offset_y = 0;
            var world = tokenWorld(token);
            token.x = Math.round(world.x);
            token.y = Math.round(world.y);
        }

        function tokenRect(token) {
            var grid = gridSize();
            var camera = ctx.getCamera();
            var world = tokenWorld(token);
            var point = ctx.worldToScreen(world.x, world.y);
            var width = Math.max(1, asInt(token.w, 1)) * grid * camera.zoom;
            var height = Math.max(1, asInt(token.h, 1)) * grid * camera.zoom;
            var inset = Math.max(1.5, 2 * camera.zoom);
            return {
                x: point.x + inset,
                y: point.y + inset,
                width: Math.max(4, width - inset * 2),
                height: Math.max(4, height - inset * 2),
            };
        }

        function hitToken(localX, localY) {
            var list = activeTokens();
            for (var i = list.length - 1; i >= 0; i -= 1) {
                var token = list[i];
                var rect = tokenRect(token);
                if (localX >= rect.x && localX <= rect.x + rect.width && localY >= rect.y && localY <= rect.y + rect.height) {
                    return token;
                }
            }
            return null;
        }

        function scheduleDraw() {
            if (drawScheduled || destroyed) return;
            drawScheduled = true;
            window.requestAnimationFrame(function () {
                drawScheduled = false;
                draw();
            });
        }

        /** 光源强度：缺失时按 1 处理（服务端总会下发，旧数据可能没有）。 */
        function lightIntensity(value) {
            var number = Number(value);
            return Number.isFinite(number) ? number : 1;
        }

        /**
         * 光照层数据：场景光源固定位置，棋子自带光源挂在 footprint 中心并随
         * 棋子移动（拖拽时每吸附一格就会重画，光跟着走）。锥形光用
         * ``angle``/``rotation``（0° = 正东，顺时针增大）。
         */
        function lightSources() {
            var grid = gridSize();
            var list = [];
            var lights = Array.isArray(mapState.lights) ? mapState.lights : [];
            lights.forEach(function (light) {
                if (light.enabled === false) return;
                list.push({
                    id: "scene:" + String(light.id || ""),
                    x: Number(light.x) || 0,
                    y: Number(light.y) || 0,
                    bright_cells: asInt(light.bright_cells, 0),
                    dim_cells: asInt(light.range_cells, asInt(light.dim_cells, 0)),
                    color: String(light.color || "#ffaa00"),
                    intensity: lightIntensity(light.intensity),
                    angle: asInt(light.angle, 360),
                    rotation: Number(light.rotation) || 0,
                    shadows: light.shadows !== false,
                });
            });
            activeTokens().forEach(function (token) {
                var light = token.light;
                if (!light || typeof light !== "object" || light.enabled === false) return;
                var anchor = tokenWorld(token);
                var width = Math.max(1, asInt(token.w, 1));
                var height = Math.max(1, asInt(token.h, 1));
                list.push({
                    id: "token:" + String(token.id || ""),
                    x: anchor.x + width * grid / 2,
                    y: anchor.y + height * grid / 2,
                    bright_cells: asInt(light.bright_cells, 0),
                    dim_cells: asInt(light.dim_cells, asInt(light.bright_cells, 0)),
                    color: String(light.color || "#ffaa00"),
                    intensity: lightIntensity(light.intensity),
                    angle: asInt(light.angle, 360),
                    rotation: Number(light.rotation) || Number(token.rotation) || 0,
                    shadows: light.shadows !== false,
                });
            });
            return list;
        }

        /**
         * 暗视（夜视）：只认 token 数据里明确写了的来源 —— ``sight.visionMode``
         * 为 darkvision，或 ``flags.darkvision``。没有数据就不画，不猜。
         */
        function darkvisionCells(token) {
            var sight = token && token.sight && typeof token.sight === "object" ? token.sight : null;
            var flags = token && token.flags && typeof token.flags === "object" ? token.flags : null;
            var mode = sight ? String(sight.visionMode || sight.vision_mode || "").toLowerCase() : "";
            var flagged = Boolean(flags && flags.darkvision === true);
            if (mode !== "darkvision" && !flagged) return 0;
            var radius = asInt(sight && sight.range_cells, 0);
            if (radius <= 0) radius = asInt(token.vision_cells, 0);
            return radius > 0 ? radius : 0;
        }

        function darkvisionSources() {
            var grid = gridSize();
            var list = [];
            activeTokens().forEach(function (token) {
                var radius = darkvisionCells(token);
                if (radius <= 0) return;
                var anchor = tokenWorld(token);
                list.push({
                    id: String(token.id || ""),
                    x: anchor.x + Math.max(1, asInt(token.w, 1)) * grid / 2,
                    y: anchor.y + Math.max(1, asInt(token.h, 1)) * grid / 2,
                    radius_cells: radius,
                });
            });
            return list;
        }

        /** 光照引擎缺失时的退化路径：逐光源径向渐变（旧观感，聊胜于无）。 */
        function paintLightFallback(camera, grid) {
            var lights = lightSources();
            context.save();
            lights.forEach(function (light) {
                var point = ctx.worldToScreen(light.x, light.y);
                var radius = Math.max(1, light.dim_cells) * grid * camera.zoom;
                if (radius <= 2) return;
                var strength = clamp(light.intensity, 0, 1.5);
                var brightStop = light.bright_cells > 0
                    ? clamp(light.bright_cells / Math.max(1, light.dim_cells), 0.05, 1)
                    : 1;
                var gradient = context.createRadialGradient(point.x, point.y, 0, point.x, point.y, radius);
                gradient.addColorStop(0, hexToRgba(light.color, 0.24 * strength));
                gradient.addColorStop(brightStop * 0.92, hexToRgba(light.color, 0.13 * strength));
                gradient.addColorStop(1, hexToRgba(light.color, 0));
                context.fillStyle = gradient;
                context.beginPath();
                context.arc(point.x, point.y, radius, 0, Math.PI * 2);
                context.fill();
            });
            context.restore();
        }

        function drawSceneLayers(camera) {
            if (!mapState) return;
            var grid = gridSize();

            // 光照层：多光源在半分辨率离屏画布上 lighter 合成（墙体遮挡 +
            // 锥形光 + 棋子光源 + 暗视），最后整层贴回一次。
            if (lightingEngine) {
                var viewport = ctx.getViewport();
                var origin = ctx.worldToScreen(0, 0);
                var lightStats = lightingEngine.render(context, {
                    width: viewport.width,
                    height: viewport.height,
                    scale: Number(camera.zoom) || 1,
                    tx: origin.x,
                    ty: origin.y,
                    grid: grid,
                    lights: lightSources(),
                    walls: Array.isArray(mapState.walls) ? mapState.walls : [],
                    darkvision: darkvisionSources(),
                });
                // 性能打点：需要时（window.__veilLightDebug = true）留一份最近一帧
                // 的光照统计，供控制台/截图脚本核对，正常游玩不付额外开销。
                if (window.__veilLightDebug) window.__veilMapLightStats = lightStats;
            } else {
                paintLightFallback(camera, grid);
            }

            var walls = Array.isArray(mapState.walls) ? mapState.walls : [];
            context.save();
            walls.forEach(function (wall) {
                var points = Array.isArray(wall.points) ? wall.points : [];
                if (points.length < 2) return;
                context.beginPath();
                points.forEach(function (item, index) {
                    var point = ctx.worldToScreen(Number(item.x) || 0, Number(item.y) || 0);
                    if (index === 0) context.moveTo(point.x, point.y);
                    else context.lineTo(point.x, point.y);
                });
                var kind = String(wall.kind || "wall");
                var openDoor = kind === "door" && String(wall.state || "closed") === "open";
                if (kind === "door") {
                    context.strokeStyle = openDoor ? "rgba(147, 196, 125, 0.9)" : "rgba(224, 102, 102, 0.92)";
                } else if (kind === "window") {
                    context.strokeStyle = "rgba(111, 168, 220, 0.92)";
                } else if (kind === "terrain") {
                    context.strokeStyle = "rgba(246, 178, 107, 0.68)";
                } else {
                    context.strokeStyle = "rgba(200, 163, 90, 0.78)";
                }
                context.lineWidth = Math.max(1.5, (kind === "door" ? 3 : 2) * camera.zoom);
                context.setLineDash(openDoor ? [6 * camera.zoom, 4 * camera.zoom] : []);
                context.stroke();
            });
            context.restore();
        }

        /** 横纵坐标统一用数字：左上角为 1；原点左侧 / 上方为 0、-1…，保持连续。 */
        function axisLabel(index) {
            return String(index >= 0 ? index + 1 : index);
        }

        /** 地图边界以世界原点为中心，左上角格索引是 -half，把它平移成 0 起算。 */
        function coordinateHalf() {
            var bounds = asInt(mapState && mapState.bounds_cells, 0);
            return bounds > 0 ? Math.floor(bounds / 2) : 0;
        }

        /**
         * 视口坐标尺：上沿列号、左沿行号，均为数字，与网格标定（grid_size/grid_offset）同源。
         * 画在棋子之前，棋子会盖住标签边缘，不会出现浮层挡住棋子。
         * 格子太小时按固定列间隔抽样，避免标签糊成一片。
         */
        function drawCoordinates(camera) {
            var viewport = ctx.getViewport();
            if (!viewport || viewport.gridVisible === false) return;
            var grid = gridSize();
            var offset = gridOffset();
            var cellPx = grid * (Number(camera && camera.zoom) || 0);
            if (!(cellPx >= 10)) return;
            var topLeft = ctx.screenToWorld(0, 0);
            var bottomRight = ctx.screenToWorld(viewport.width, viewport.height);
            if (!topLeft || !bottomRight) return;
            var half = coordinateHalf();
            var firstCol = Math.floor((topLeft.x - offset.x) / grid);
            var lastCol = Math.floor((bottomRight.x - offset.x) / grid);
            var firstRow = Math.floor((topLeft.y - offset.y) / grid);
            var lastRow = Math.floor((bottomRight.y - offset.y) / grid);
            var step = 1;
            while (cellPx * step < 26) step += 1;

            context.font = '700 10px "Segoe UI", sans-serif';
            context.textAlign = "center";
            context.textBaseline = "middle";

            function paintChip(text, centerX, centerY) {
                var chipWidth = Math.ceil(context.measureText(text).width) + 8;
                if (centerX - chipWidth / 2 < 1 || centerX + chipWidth / 2 > viewport.width - 1) return;
                if (centerY - 7 < 1 || centerY + 7 > viewport.height - 1) return;
                roundRect(context, centerX - chipWidth / 2, centerY - 7, chipWidth, 14, 3);
                context.fillStyle = "rgba(8, 11, 14, 0.68)";
                context.fill();
                context.fillStyle = "rgba(242, 234, 216, 0.92)";
                context.fillText(text, centerX, centerY + 0.5);
            }

            for (var col = firstCol; col <= lastCol; col += 1) {
                if (((col % step) + step) % step !== 0) continue;
                var screenX = ctx.worldToScreen(offset.x + col * grid, 0).x + cellPx / 2;
                paintChip(axisLabel(col + half), screenX, 10);
            }
            for (var row = firstRow; row <= lastRow; row += 1) {
                if (((row % step) + step) % step !== 0) continue;
                var screenY = ctx.worldToScreen(0, offset.y + row * grid).y + cellPx / 2;
                var text = axisLabel(row + half);
                var chipWidth = Math.ceil(context.measureText(text).width) + 8;
                paintChip(text, 4 + chipWidth / 2, screenY);
            }
        }

        /** 剧本场景标记：底图坐标已由服务端换算到世界坐标；DM 版标记只随 DM 视图下发。 */
        function drawSceneMarkers(camera) {
            var markers = sceneBinding && Array.isArray(sceneBinding.markers) ? sceneBinding.markers : [];
            if (!markers.length) return;
            markers.forEach(function (marker) {
                var color = String(marker.color || "#f6b26b");
                var topLeft = ctx.worldToScreen(Number(marker.x) || 0, Number(marker.y) || 0);
                var width = Math.max(2, (Number(marker.w) || 0) * camera.zoom);
                var height = Math.max(2, (Number(marker.h) || 0) * camera.zoom);
                context.save();
                roundRect(context, topLeft.x, topLeft.y, width, height, 4);
                context.fillStyle = hexToRgba(color, 0.18);
                context.fill();
                context.strokeStyle = color;
                context.lineWidth = Math.max(1.5, 2 * camera.zoom);
                context.setLineDash(String(marker.visibility || "") === "kp" ? [6, 4] : []);
                context.stroke();
                context.restore();
                var label = String(marker.label || marker.type_label || "");
                if (!label) return;
                context.save();
                context.font = '600 11px "Segoe UI", sans-serif';
                var labelWidth = context.measureText(label).width + 8;
                var labelX = topLeft.x;
                var labelY = Math.max(0, topLeft.y - 18);
                roundRect(context, labelX, labelY, labelWidth, 16, 4);
                context.fillStyle = "rgba(10, 13, 16, 0.78)";
                context.fill();
                context.fillStyle = color;
                context.textAlign = "left";
                context.textBaseline = "middle";
                context.fillText(label, labelX + 4, labelY + 8);
                context.restore();
            });
        }

        function draw() {
            if (!context || destroyed) return;
            var size = resizeCanvas();
            var camera = ctx.getCamera();
            var list = activeTokens();
            context.clearRect(0, 0, size.width, size.height);
            drawSceneLayers(camera);
            drawFog(camera);
            drawSceneMarkers(camera);
            list.forEach(function (token) {
                var rect = tokenRect(token);
                var current = isCurrentActor(token);
                var radius = Math.min(10, rect.width * 0.16);
                context.save();
                if (current) {
                    context.shadowColor = "rgba(200, 163, 90, 0.9)";
                    context.shadowBlur = 12 + 6 * camera.zoom;
                }
                roundRect(context, rect.x, rect.y, rect.width, rect.height, radius);
                context.fillStyle = String(token.color || "#c8a35a");
                context.globalAlpha = 0.92;
                context.fill();
                context.globalAlpha = 1;
                context.restore();

                // 有纹理（导入的 token.img）或角色卡头像时铺满棋子（等比裁剪，缩放与多格棋子都按外接矩形铺满）。
                var texture = tokenImage(token);
                if (texture) {
                    context.save();
                    roundRect(context, rect.x, rect.y, rect.width, rect.height, radius);
                    context.clip();
                    var scale = Math.max(rect.width / texture.naturalWidth, rect.height / texture.naturalHeight);
                    var drawWidth = texture.naturalWidth * scale;
                    var drawHeight = texture.naturalHeight * scale;
                    context.drawImage(
                        texture,
                        rect.x + (rect.width - drawWidth) / 2,
                        rect.y + (rect.height - drawHeight) / 2,
                        drawWidth,
                        drawHeight
                    );
                    context.restore();
                }

                context.lineWidth = String(token.id) === selectedId ? Math.max(2, 2.4 * camera.zoom) : Math.max(1, 1.4 * camera.zoom);
                context.strokeStyle = String(token.id) === selectedId ? "#f5f0e2" : "rgba(0, 0, 0, 0.5)";
                roundRect(context, rect.x, rect.y, rect.width, rect.height, radius);
                context.stroke();

                // 战斗棋子的 HP 条：数据来自服务端 combat 快照，地图只负责展示。
                var block = token.combat && typeof token.combat === "object" ? token.combat : null;
                var maxHp = block ? asInt(block.max_hp, 0) : 0;
                if (maxHp > 0) {
                    var hpRatio = clamp(asInt(block.hp, 0) / maxHp, 0, 1);
                    var barHeight = clamp(rect.height * 0.11, 3, 7);
                    var barY = rect.y + rect.height - barHeight - 2;
                    context.fillStyle = "rgba(0, 0, 0, 0.6)";
                    context.fillRect(rect.x + 2, barY, rect.width - 4, barHeight);
                    context.fillStyle = hpRatio > 0.5 ? "#6fbf73" : hpRatio > 0.25 ? "#d9a74a" : "#c85a5a";
                    context.fillRect(rect.x + 2, barY, (rect.width - 4) * hpRatio, barHeight);
                }

                var name = String(token.name || "?");
                if (!texture) {
                    var initial = name.slice(0, 1) || "?";
                    var fontSize = clamp(rect.width * 0.42, 10, 30);
                    context.fillStyle = "rgba(16, 16, 16, 0.88)";
                    context.font = "700 " + Math.round(fontSize) + "px \"Segoe UI\", sans-serif";
                    context.textAlign = "center";
                    context.textBaseline = "middle";
                    context.fillText(initial, rect.x + rect.width / 2, rect.y + rect.height / 2);
                }
                if (camera.zoom >= 0.8) {
                    var labelSize = Math.round(clamp(11 * camera.zoom, 9, 13));
                    context.font = "600 " + labelSize + "px \"Segoe UI\", sans-serif";
                    var labelX = rect.x + rect.width / 2;
                    var labelY = rect.y + rect.height + labelSize + 3;
                    var labelWidth = context.measureText(name).width + 8;
                    context.fillStyle = "rgba(10, 13, 16, 0.72)";
                    roundRect(context, labelX - labelWidth / 2, labelY - labelSize / 2 - 2, labelWidth, labelSize + 4, 4);
                    context.fill();
                    context.fillStyle = "rgba(245, 240, 226, 0.92)";
                    context.fillText(name, labelX, labelY);
                }
            });
            // 坐标尺最后画：头像/棋子不会盖住坐标，标签只在视口边缘的窄条内。
            drawCoordinates(camera);
        }

        // 棋子贴图：优先世界包导入的纹理（token.img），其次角色卡头像（token.avatar）。
        // 按 URL 缓存，加载完成后重绘；非法来源（外链）或加载失败时回退到色块+首字。
        var tokenImageCache = {};
        function tokenImage(token) {
            var url = String(token.img || token.avatar || "");
            if (!url || (url.charAt(0) !== "/" && url.indexOf("data:image/") !== 0)) return null;
            var entry = tokenImageCache[url];
            if (!entry) {
                entry = { image: new Image(), ready: false };
                entry.image.onload = function () {
                    entry.ready = entry.image.naturalWidth > 0;
                    if (entry.ready) scheduleDraw();
                };
                entry.image.src = url;
                tokenImageCache[url] = entry;
            }
            return entry.ready ? entry.image : null;
        }

        function renderTurnBar() {
            turnbar.replaceChildren();
            if (!combat || combat.active !== true) {
                turnbar.hidden = true;
                return;
            }
            var order = Array.isArray(combat.order) ? combat.order : [];
            var round = document.createElement("span");
            round.className = "vmap-turn-round";
            round.textContent = "第 " + asInt(combat.round, 1) + " 轮";
            turnbar.appendChild(round);
            order.forEach(function (item) {
                var name = String((item && item.name) || "");
                if (!name) return;
                var chip = document.createElement("span");
                chip.className = "vmap-turn-item" + (name === String(combat.current || "") ? " is-current" : "");
                chip.textContent = name;
                if (name === String(combat.current || "")) {
                    var initiative = item && typeof item.initiative === "number" ? item.initiative : null;
                    if (initiative !== null) {
                        var orderTag = document.createElement("span");
                        orderTag.className = "vmap-turn-budget";
                        orderTag.textContent = "· 先攻 " + initiative;
                        chip.appendChild(orderTag);
                    }
                    var budget = item && item.budget && typeof item.budget.movement === "number" ? item.budget.movement : null;
                    if (budget !== null) {
                        var tag = document.createElement("span");
                        tag.className = "vmap-turn-budget";
                        tag.textContent = "· 移动 " + budget + " ft";
                        chip.appendChild(tag);
                    }
                }
                turnbar.appendChild(chip);
            });
            turnbar.hidden = order.length === 0;
        }

        function showHint(message, timeout) {
            hint.textContent = message;
            hint.hidden = false;
            window.clearTimeout(hintTimer);
            if (timeout) {
                hintTimer = window.setTimeout(function () {
                    hint.hidden = true;
                }, timeout);
            }
        }

        function hideMenu() {
            menu.hidden = true;
            menu.replaceChildren();
        }

        function hidePanel() {
            panel.hidden = true;
        }

        function menuButton(label, danger, action) {
            var button = document.createElement("button");
            button.type = "button";
            button.textContent = label;
            if (danger) button.className = "is-danger";
            button.addEventListener("click", function () {
                hideMenu();
                action();
            });
            return button;
        }

        /** 只读菜单项：说明性文字，不可点（例如法术给的光源）。 */
        function menuNote(text) {
            var note = document.createElement("div");
            note.className = "vmap-menu-note";
            note.textContent = text;
            return note;
        }

        function showMenu(token, clientX, clientY) {
            menu.replaceChildren();
            menu.appendChild(menuButton("取消选中", false, function () {
                selectedId = "";
                scheduleDraw();
            }));
            if (canMove(token)) {
                var tokenLight = token.light;
                // 效果给的光源（法术/特性）只读：它跟着效果走，玩家不能手动熄灭
                // 或移除，否则效果还在、地图上却不亮了。效果移除后服务端会自己
                // 清掉它（dnd5e map_link → veil-map set_token_light_for_user）。
                if (tokenLight && tokenLight.source === "effect") {
                    menu.appendChild(menuNote("法术光源（由效果提供）"));
                } else if (tokenLight) {
                    var nextEnabled = tokenLight.enabled === false;
                    menu.appendChild(menuButton(nextEnabled ? "点亮自带光源" : "熄灭火把", false, function () {
                        updateTokenLight(token, tokenLightCopy(tokenLight, nextEnabled));
                    }));
                    menu.appendChild(menuButton("移除自带光源", true, function () {
                        updateTokenLight(token, null, true);
                    }));
                } else {
                    menu.appendChild(menuButton("添加火把（明亮4/昏暗8格）", false, function () {
                        updateTokenLight(token, {
                            bright_cells: 4,
                            dim_cells: 8,
                            color: "#ffaa00",
                            enabled: true,
                        });
                    }));
                }
            }
            if (canManage || serverCanManage) {
                menu.appendChild(menuButton("删除棋子", true, function () {
                    deleteToken(token);
                }));
            }
            menu.hidden = false;
            menu.style.left = clientX + "px";
            menu.style.top = clientY + "px";
            var rect = menu.getBoundingClientRect();
            menu.style.left = clamp(clientX, 8, Math.max(8, window.innerWidth - rect.width - 8)) + "px";
            menu.style.top = clamp(clientY, 8, Math.max(8, window.innerHeight - rect.height - 8)) + "px";
        }

        function renderScenes(data) {
            if (!panelSceneSelect) return;
            var list = data && Array.isArray(data.scenes) ? data.scenes : [];
            var current = String((data && data.scene_id) || (mapState && mapState.scene_id) || "");
            panelSceneSelect.textContent = "";
            list.forEach(function (scene) {
                if (!scene || !scene.scene_id) return;
                var option = document.createElement("option");
                option.value = String(scene.scene_id);
                option.textContent = String(scene.title || scene.scene_id) +
                    (scene.active ? "（当前）" : "");
                panelSceneSelect.appendChild(option);
            });
            if (current) panelSceneSelect.value = current;
        }

        /** 地图图例：只渲染服务端下发的标记类型（DM 版类型玩家收不到）。 */
        function renderMarkerLegend() {
            var box = panel.querySelector("[data-vmap-marker-legend]");
            if (!box) return;
            box.textContent = "";
            var types = sceneBinding && Array.isArray(sceneBinding.marker_types) ? sceneBinding.marker_types : [];
            if (!types.length) {
                var empty = document.createElement("div");
                empty.className = "vmap-note";
                empty.textContent = "当前场景没有标记图例。";
                box.appendChild(empty);
                return;
            }
            types.forEach(function (type) {
                var row = document.createElement("div");
                row.className = "vmap-legend-row";
                var swatch = document.createElement("span");
                swatch.className = "vmap-legend-swatch";
                swatch.style.background = String(type.color || "#f6b26b");
                var main = document.createElement("div");
                main.className = "vmap-legend-main";
                var title = document.createElement("strong");
                title.textContent = String(type.label || "");
                var description = document.createElement("small");
                description.textContent = String(type.description || "") ||
                    (String(type.visibility || "") === "kp" ? "仅 DM 可见" : "玩家可见");
                main.appendChild(title);
                main.appendChild(description);
                row.appendChild(swatch);
                row.appendChild(main);
                box.appendChild(row);
            });
        }

        function applyPayload(data) {
            if (!data || !data.map) return;
            // 拖拽期间不替换地图状态：松手后用写回执（成功或冲突）统一对齐，
            // 避免正在拖的棋子从列表里消失。
            if (dragging) return;
            mapState = data.map;
            renderScenes(data);
            if (data.combat && typeof data.combat === "object") {
                combat = data.combat.active ? data.combat : { active: false };
            }
            if (typeof data.can_manage === "boolean") serverCanManage = data.can_manage;
            if (typeof data.player_move_enabled === "boolean") playerMoveAllowed = data.player_move_enabled;
            if (data.scene_binding && typeof data.scene_binding === "object") {
                sceneBinding = data.scene_binding;
                renderMarkerLegend();
            }
            if (data.fog && typeof data.fog === "object") applyFog(data.fog);
            if (!tokens().some(function (token) { return String(token.id) === selectedId; })) selectedId = "";
            probeFogBackground();
            // 我们只传底图地址字符串：宿主按「自然像素居中于世界原点」绘制，
            // 雾矩形用同一口径，两边尺寸不会各说各话。
            applyStageGeometry(null);
            ctx.setBaseStage({
                background: mapState.background || "",
                gridSize: gridSize(),
                gridOffset: gridOffset(),
            });
            renderTurnBar();
            scheduleDraw();
            maybeSyncSceneBinding(data.scene_binding);
        }

        // 场景由模组管理：服务端声明了「当前场景有地图但还没绑定」时自动同步一次。
        // 先触发一次，避免弹窗/poll 等待；服务端幂等，重复调用不会覆盖已绑定场景。
        var sceneBindingKey = "";
        function maybeSyncSceneBinding(binding) {
            if (!binding || typeof binding !== "object" || binding.managed !== true) return;
            if (binding.applied === true) return;
            var key = String(binding.location_id || "") + "|" + String(binding.url || "") + "|" + String(binding.fingerprint || "");
            if (!binding.url || key === sceneBindingKey) return;
            sceneBindingKey = key;
            window.setTimeout(syncSceneMap, 0);
        }

        function syncSceneMap() {
            if (destroyed) return;
            apiRequest(
                "POST",
                "/rooms/" + encodeURIComponent(ctx.room.id) + "/map/sync-scene"
            ).then(function (response) {
                if (destroyed || !response || response.success !== true || !response.data) return;
                applyPayload(response.data);
            }).catch(function (error) {
                console.error("veil-map scene sync failed", error);
            });
        }

        function loadMap(silent) {
            var seq = ++loadSeq;
            return apiRequest("GET", "/rooms/" + encodeURIComponent(ctx.room.id) + "/map").then(function (response) {
                if (destroyed || seq !== loadSeq) return;
                if (!response || response.success !== true) {
                    if (!silent) notify((response && response.message) || "地图加载失败。", "error");
                    return;
                }
                applyPayload(response.data);
            }).catch(function (error) {
                console.error("veil-map load failed", error);
                if (!silent && !destroyed) notify("地图加载失败，请稍后重试。", "error");
            });
        }

        function persistMove(token, previous) {
            apiRequest("POST", "/rooms/" + encodeURIComponent(ctx.room.id) + "/tokens/" + encodeURIComponent(token.id) + "/move", writeBody({
                cell_x: token.cell_x,
                cell_y: token.cell_y,
                offset_x: Number(token.offset_x) || 0,
                offset_y: Number(token.offset_y) || 0,
            })).then(function (response) {
                if (destroyed) return;
                if (!response || response.success !== true) {
                    if (!response || !response.data || !response.data.map) {
                        token.cell_x = previous.cell_x;
                        token.cell_y = previous.cell_y;
                        token.offset_x = previous.offset_x;
                        token.offset_y = previous.offset_y;
                        scheduleDraw();
                    }
                    applyWriteFailure(response, "棋子移动失败。");
                    return;
                }
                applyPayload(response.data);
            }).catch(function (error) {
                console.error("veil-map move failed", error);
                token.cell_x = previous.cell_x;
                token.cell_y = previous.cell_y;
                token.offset_x = previous.offset_x;
                token.offset_y = previous.offset_y;
                scheduleDraw();
                notify("棋子移动失败，请稍后重试。", "error");
            });
        }

        function deleteToken(token) {
            var body = writeBody({});
            var path = "/rooms/" + encodeURIComponent(ctx.room.id) + "/tokens/" + encodeURIComponent(token.id) +
                "?request_id=" + encodeURIComponent(body.request_id) +
                "&revision=" + encodeURIComponent(String(body.revision));
            apiRequest("DELETE", path).then(function (response) {
                if (destroyed) return;
                if (!response || response.success !== true) {
                    applyWriteFailure(response, "删除棋子失败。");
                    return;
                }
                if (String(token.id) === selectedId) selectedId = "";
                applyPayload(response.data);
                notify("棋子已删除。", "success");
            }).catch(function (error) {
                console.error("veil-map delete failed", error);
                notify("删除棋子失败，请稍后重试。", "error");
            });
        }

        function updateTokenLight(token, lightPayload, remove) {
            var body = writeBody(remove ? { remove: true } : { light: lightPayload });
            apiRequest(
                "PUT",
                "/rooms/" + encodeURIComponent(ctx.room.id) + "/tokens/" +
                    encodeURIComponent(token.id) + "/light",
                body
            ).then(function (response) {
                if (destroyed) return;
                if (!response || response.success !== true) {
                    applyWriteFailure(response, "更新棋子光源失败。");
                    return;
                }
                applyPayload(response.data);
                notify(remove ? "已移除棋子自带光源。" : "棋子光源已更新。", "success");
            }).catch(function (error) {
                console.error("veil-map token light failed", error);
                notify("更新棋子光源失败，请稍后重试。", "error");
            });
        }

        function tokenLightCopy(light, enabled) {
            var copy = {
                bright_cells: asInt(light.bright_cells, 4),
                dim_cells: asInt(light.dim_cells, 8),
                color: String(light.color || "#ffaa00"),
                intensity: lightIntensity(light.intensity),
                shadows: light.shadows !== false,
                enabled: Boolean(enabled),
                // 锥形光与动画描述原样带回去：开关火把不该把这些参数抹掉。
                angle: asInt(light.angle, 360),
                rotation: Number(light.rotation) || 0,
            };
            if (light.animation && typeof light.animation === "object") copy.animation = light.animation;
            return copy;
        }

        function renderSceneLights() {
            if (!panelLightList) return;
            panelLightList.replaceChildren();
            var lights = mapState && Array.isArray(mapState.lights) ? mapState.lights : [];
            if (!lights.length) {
                var empty = document.createElement("div");
                empty.className = "vmap-note";
                empty.textContent = "暂无场景光源；导入 UVTT 地图会自动带出。";
                panelLightList.appendChild(empty);
                return;
            }
            lights.forEach(function (light, index) {
                var row = document.createElement("label");
                row.className = "vmap-light-row";
                var box = document.createElement("input");
                box.type = "checkbox";
                box.checked = light.enabled !== false;
                box.setAttribute("data-vmap-light-toggle", String(index));
                var dot = document.createElement("span");
                dot.className = "vmap-light-dot";
                dot.style.background = String(light.color || "#ffaa00");
                var text = document.createElement("span");
                text.textContent = "光源 " + (index + 1) + " · 明亮 " +
                    asInt(light.bright_cells, 0) + " / 昏暗 " +
                    asInt(light.range_cells, 0) + " 格" +
                    (asInt(light.angle, 360) < 360 ? " · 锥形 " + asInt(light.angle, 360) + "°" : "");
                row.appendChild(box);
                row.appendChild(dot);
                row.appendChild(text);
                panelLightList.appendChild(row);
            });
        }

        function saveSceneLights() {
            var lights = (mapState && Array.isArray(mapState.lights) ? mapState.lights : []).map(function (light, index) {
                var box = panelLightList
                    ? panelLightList.querySelector('[data-vmap-light-toggle="' + index + '"]')
                    : null;
                var copy = {};
                Object.keys(light).forEach(function (key) {
                    copy[key] = light[key];
                });
                copy.enabled = Boolean(box && box.checked);
                return copy;
            });
            apiRequest(
                "PUT",
                "/rooms/" + encodeURIComponent(ctx.room.id) + "/lights",
                writeBody({ lights: lights })
            ).then(function (response) {
                if (destroyed) return;
                if (!response || response.success !== true) {
                    applyWriteFailure(response, "光源开关保存失败。");
                    return;
                }
                applyPayload(response.data);
                renderSceneLights();
                notify("光源开关已保存。", "success");
            }).catch(function (error) {
                console.error("veil-map lights failed", error);
                notify("光源开关保存失败，请稍后重试。", "error");
            });
        }

        function openPanel(mode) {
            if (!canManage && !serverCanManage) {
                notify("只有房主或房管可以编辑地图。", "info");
                return;
            }
            panel.hidden = false;
            panelTitle.textContent = mode === "token" ? "添加棋子" : "地图设置";
            panelSections.forEach(function (section) {
                section.hidden = section.getAttribute("data-vmap-section") !== mode;
            });
            if (mapState) {
                panelGrid.value = String(gridSize());
                panelBounds.value = String(clamp(asInt(mapState.bounds_cells, DEFAULT_BOUNDS), MIN_BOUNDS, MAX_BOUNDS));
                panelBackground.value = String(mapState.background || "");
            }
            if (mode === "scene") {
                renderCalibration();
                if (panelPlayerMove) panelPlayerMove.checked = playerMoveAllowed !== false;
                var meta = mapState && mapState.background_meta;
                renderImportInfo(meta && meta.import ? meta : null);
                renderSceneLights();
                if (panelFogEnabled) panelFogEnabled.checked = fogState.enabled === true;
                if (panelFogVision) {
                    panelFogVision.value = String(asInt(fogState.vision_cells, 12));
                }
                if (panelFogScope) {
                    panelFogScope.value = fogState.scope === "party" ? "party" : "observer";
                }
                if (panelFogInfo) {
                    var explored = asInt(fogState.explored_count, 0);
                    var shared = fogState.scope === "party";
                    panelFogInfo.hidden = fogState.enabled !== true;
                    panelFogInfo.textContent = (shared
                        ? "当前按队伍共享记录：已记录 " + explored + " 格，所有玩家看到同一片区域。"
                        : "当前按观察者记录：已记录 " + explored + " 格；每名玩家只看到自己探索过的区域，无绑定棋子的玩家退回队伍视野。");
                }
            }
            if (mode === "token" && panelName) panelName.focus();
        }

        function requestScene(path, body, successMessage) {
            apiRequest("POST", "/rooms/" + encodeURIComponent(ctx.room.id) + path, body).then(function (response) {
                if (destroyed) return;
                if (!response || response.success !== true) {
                    applyWriteFailure(response, "场景操作失败。");
                    return;
                }
                applyPayload(response.data);
                notify(successMessage, "success");
            }).catch(function (error) {
                console.error("veil-map scene failed", error);
                notify("场景操作失败，请稍后重试。", "error");
            });
        }

        function switchScene() {
            var sceneId = panelSceneSelect && panelSceneSelect.value;
            if (!sceneId) return;
            requestScene(
                "/map/scenes/" + encodeURIComponent(sceneId) + "/activate",
                writeBody({}),
                "已切换场景。"
            );
        }

        function createScene(copy) {
            var title = panelSceneTitle ? String(panelSceneTitle.value || "").trim() : "";
            requestScene(
                "/map/scenes",
                writeBody({ title: title, copy: Boolean(copy) }),
                copy ? "已复制并切换到新场景。" : "已新建并切换到新场景。"
            );
        }

        function saveMapSettings() {
            var grid = clamp(asInt(panelGrid.value, gridSize()), MIN_GRID, MAX_GRID);
            var bounds = clamp(asInt(panelBounds.value, DEFAULT_BOUNDS), MIN_BOUNDS, MAX_BOUNDS);
            apiRequest("PUT", "/rooms/" + encodeURIComponent(ctx.room.id) + "/map", writeBody({
                grid_size: grid,
                bounds_cells: bounds,
                background: String(panelBackground.value || "").trim(),
                fog_enabled: Boolean(panelFogEnabled && panelFogEnabled.checked),
                fog_vision_cells: clamp(asInt(panelFogVision && panelFogVision.value, 12), 1, 400),
                fog_scope: panelFogScope && panelFogScope.value === "party" ? "party" : "observer",
            })).then(function (response) {
                if (destroyed) return;
                if (!response || response.success !== true) {
                    applyWriteFailure(response, "地图设置保存失败。");
                    return;
                }
                applyPayload(response.data);
                hidePanel();
                notify("地图设置已保存。", "success");
            }).catch(function (error) {
                console.error("veil-map map settings failed", error);
                notify("地图设置保存失败，请稍后重试。", "error");
            });
        }

        function savePlayerMovePermission(enabled) {
            apiRequest(
                "PUT",
                "/rooms/" + encodeURIComponent(ctx.room.id) + "/map/permissions",
                { player_move_enabled: Boolean(enabled) }
            ).then(function (response) {
                if (destroyed) return;
                if (!response || response.success !== true) {
                    if (panelPlayerMove) panelPlayerMove.checked = playerMoveAllowed !== false;
                    applyWriteFailure(response, "棋子移动权限保存失败。");
                    return;
                }
                if (response.data && typeof response.data.player_move_enabled === "boolean") {
                    playerMoveAllowed = response.data.player_move_enabled;
                }
                if (panelPlayerMove) panelPlayerMove.checked = playerMoveAllowed !== false;
                scheduleDraw();
                notify(
                    playerMoveAllowed === false
                        ? "已关闭玩家自行移动棋子，只有房主/房管可以移动。"
                        : "已允许玩家移动自己的棋子。",
                    "success"
                );
            }).catch(function (error) {
                console.error("veil-map permission failed", error);
                if (panelPlayerMove) panelPlayerMove.checked = playerMoveAllowed !== false;
                notify("棋子移动权限保存失败，请稍后重试。", "error");
            });
        }

        function calibrationGrid(cellsAcross) {
            var meta = mapState && mapState.background_meta;
            if (!meta || !meta.width) return gridSize();
            return clamp(Math.round(meta.width / Math.max(1, cellsAcross)), MIN_GRID, MAX_GRID);
        }

        function renderCalibration() {
            var meta = mapState && mapState.background_meta;
            var calibration = mapState && mapState.calibration;
            var hasImage = Boolean(meta && meta.width > 0 && meta.height > 0);
            panelCalibration.hidden = !hasImage;
            if (!hasImage) return;
            var across = calibration && calibration.cells_across
                ? calibration.cells_across
                : Math.max(1, Math.round(meta.width / gridSize()));
            panelCellsAcross.value = String(across);
            panelOffsetX.value = String(calibration && calibration.offset_x ? calibration.offset_x : 0);
            panelOffsetY.value = String(calibration && calibration.offset_y ? calibration.offset_y : 0);
            var derived = calibrationGrid(across);
            panelOffsetX.max = String(derived - 1);
            panelOffsetY.max = String(derived - 1);
            panelCalibrationInfo.textContent = "已导入：" + String(meta.name || "地图图片") +
                "（" + meta.width + "×" + meta.height + "px，每格 " + derived + "px）";
        }

        function renderImportInfo(details) {
            if (!panelImportInfo) return;
            var info = details && details.import ? details.import : details;
            if (!info || !info.format) {
                panelImportInfo.hidden = true;
                panelImportInfo.textContent = "";
                return;
            }
            var parts = [String(info.label || info.format)];
            if (typeof info.walls === "number") parts.push("墙体 " + info.walls + " 段");
            if (typeof info.doors === "number") parts.push("门/窗 " + info.doors + " 个");
            if (typeof info.lights === "number") parts.push("光源 " + info.lights + " 个");
            if (info.needs_review) parts.push("需要复核网格");
            var warnings = Array.isArray(info.warnings) ? info.warnings : [];
            var text = parts.join(" · ");
            if (warnings.length) text += "。" + warnings.join(" ");
            panelImportInfo.textContent = text;
            panelImportInfo.hidden = false;
        }

        function importMap() {
            var file = panelImport && panelImport.files ? panelImport.files[0] : null;
            if (!file) {
                notify("请先选择要导入的地图文件。", "error");
                return;
            }
            var envelope = writeBody({});
            var form = new FormData();
            form.append("file", file);
            form.append("request_id", envelope.request_id);
            form.append("revision", String(envelope.revision));
            apiRequest(
                "POST",
                "/rooms/" + encodeURIComponent(ctx.room.id) + "/map/import",
                form
            ).then(function (response) {
                if (destroyed) return;
                if (!response || response.success !== true) {
                    applyWriteFailure(response, "地图导入失败。");
                    return;
                }
                applyPayload(response.data);
                var hint = response.data && response.data.calibration_hint;
                if (hint) {
                    panelCellsAcross.value = String(hint.cells_across);
                    panelOffsetX.value = String(hint.offset_x || 0);
                    panelOffsetY.value = String(hint.offset_y || 0);
                }
                if (panelImport) panelImport.value = "";
                if (panelBackground) panelBackground.value = String(response.data.map.background || "");
                renderImportInfo(response.data);
                renderCalibration();
                notify(response.message || "地图已导入，请调整网格标定。", hint && hint.needs_review ? "info" : "success");
            }).catch(function (error) {
                console.error("veil-map import failed", error);
                notify("地图导入失败，请稍后重试。", "error");
            });
        }

        function saveCalibration() {
            var across = clamp(asInt(panelCellsAcross.value, 0), 1, 400);
            var grid = calibrationGrid(across);
            var offsetX = clamp(asInt(panelOffsetX.value, 0), 0, Math.max(0, grid - 1));
            var offsetY = clamp(asInt(panelOffsetY.value, 0), 0, Math.max(0, grid - 1));
            apiRequest(
                "PUT",
                "/rooms/" + encodeURIComponent(ctx.room.id) + "/map/calibration",
                writeBody({
                    cells_across: across,
                    offset_x: offsetX,
                    offset_y: offsetY,
                })
            ).then(function (response) {
                if (destroyed) return;
                if (!response || response.success !== true) {
                    applyWriteFailure(response, "网格标定保存失败。");
                    return;
                }
                applyPayload(response.data);
                renderCalibration();
                notify(response.message || "网格标定已保存。", "success");
            }).catch(function (error) {
                console.error("veil-map calibration failed", error);
                notify("网格标定保存失败，请稍后重试。", "error");
            });
        }

        function addToken() {
            var name = String(panelName.value || "").trim();
            if (!name) {
                notify("请先填写棋子名称。", "error");
                panelName.focus();
                return;
            }
            var viewport = ctx.getViewport();
            var world = ctx.screenToWorld(viewport.width / 2, viewport.height / 2);
            var grid = gridSize();
            var offset = gridOffset();
            apiRequest("POST", "/rooms/" + encodeURIComponent(ctx.room.id) + "/tokens", writeBody({
                name: name,
                cell_x: Math.round((world.x - offset.x) / grid),
                cell_y: Math.round((world.y - offset.y) / grid),
                offset_x: 0,
                offset_y: 0,
                w: clamp(asInt(panelWidth.value, 1), 1, 4),
                h: clamp(asInt(panelHeight.value, 1), 1, 4),
            })).then(function (response) {
                if (destroyed) return;
                if (!response || response.success !== true) {
                    applyWriteFailure(response, "添加棋子失败。");
                    return;
                }
                applyPayload(response.data);
                panelName.value = "";
                notify("棋子已添加。", "success");
            }).catch(function (error) {
                console.error("veil-map add token failed", error);
                notify("添加棋子失败，请稍后重试。", "error");
            });
        }

        function localPoint(event) {
            var rect = canvas.getBoundingClientRect();
            return { x: event.clientX - rect.left, y: event.clientY - rect.top };
        }

        function onPointerDown(event) {
            if (event.button !== 0) return;
            hideMenu();
            var point = localPoint(event);
            var token = hitToken(point.x, point.y);
            if (token) {
                selectedId = String(token.id);
                scheduleDraw();
                if (!canMove(token)) {
                    notify(moveBlockedMessage(), "error");
                    return;
                }
                if (combat && combat.active === true && combatantForToken(token) && !isCurrentActor(token)) {
                    notify("现在轮到「" + String(combat.current || "其他角色") + "」行动，不能移动「" + String(token.name || "该棋子") + "」。", "error");
                    return;
                }
                var world = ctx.screenToWorld(point.x, point.y);
                var tokenWorldPoint = tokenWorld(token);
                dragging = {
                    token: token,
                    pointerId: event.pointerId,
                    offsetX: world.x - tokenWorldPoint.x,
                    offsetY: world.y - tokenWorldPoint.y,
                    previous: {
                        cell_x: token.cell_x,
                        cell_y: token.cell_y,
                        offset_x: token.offset_x,
                        offset_y: token.offset_y,
                    },
                    moved: false,
                };
                canvas.classList.remove("is-panning");
                canvas.setPointerCapture(event.pointerId);
                return;
            }
            selectedId = "";
            scheduleDraw();
            panning = { pointerId: event.pointerId, x: event.clientX, y: event.clientY };
            canvas.classList.add("is-panning");
            canvas.setPointerCapture(event.pointerId);
        }

        function onPointerMove(event) {
            if (dragging && dragging.pointerId === event.pointerId) {
                var point = localPoint(event);
                var world = ctx.screenToWorld(point.x, point.y);
                var grid = gridSize();
                var offset = gridOffset();
                var nextCellX = Math.round((world.x - dragging.offsetX - offset.x) / grid);
                var nextCellY = Math.round((world.y - dragging.offsetY - offset.y) / grid);
                if (nextCellX !== Number(dragging.token.cell_x) || nextCellY !== Number(dragging.token.cell_y)) {
                    setTokenCell(dragging.token, nextCellX, nextCellY);
                    dragging.moved = nextCellX !== dragging.previous.cell_x || nextCellY !== dragging.previous.cell_y;
                    scheduleDraw();
                }
                return;
            }
            if (panning && panning.pointerId === event.pointerId) {
                var dx = event.clientX - panning.x;
                var dy = event.clientY - panning.y;
                panning.x = event.clientX;
                panning.y = event.clientY;
                if (dx || dy) ctx.panBy(dx, dy);
                return;
            }
            var hover = localPoint(event);
            var token = hitToken(hover.x, hover.y);
            canvas.style.cursor = token ? (canMove(token) ? "grab" : "not-allowed") : "default";
        }

        function releasePointer(pointerId) {
            try {
                canvas.releasePointerCapture(pointerId);
            } catch (error) {
                // 浏览器可能已经隐式释放；忽略即可。
            }
        }

        function endPointer(event) {
            if (dragging && dragging.pointerId === event.pointerId) {
                var token = dragging.token;
                var moved = dragging.moved;
                var previous = dragging.previous;
                dragging = null;
                releasePointer(event.pointerId);
                if (moved) persistMove(token, previous);
                else scheduleDraw();
                return;
            }
            if (panning && panning.pointerId === event.pointerId) {
                panning = null;
                releasePointer(event.pointerId);
                canvas.classList.remove("is-panning");
            }
        }

        function onWheel(event) {
            event.preventDefault();
            var factor = event.deltaY < 0 ? 1.12 : 0.89;
            ctx.zoomAt(factor, event.clientX, event.clientY);
        }

        function onContextMenu(event) {
            event.preventDefault();
            var point = localPoint(event);
            var token = hitToken(point.x, point.y);
            if (!token) {
                hideMenu();
                return;
            }
            selectedId = String(token.id);
            scheduleDraw();
            showMenu(token, event.clientX, event.clientY);
        }

        function onDocumentPointerDown(event) {
            if (!menu.hidden && !menu.contains(event.target)) hideMenu();
        }

        function onKeyDown(event) {
            if (event.key !== "Escape") return;
            hideMenu();
            hidePanel();
            selectedId = "";
            scheduleDraw();
        }

        function onSocketMapChanged(payload) {
            if (destroyed || !payload || !payload.map) return;
            if (String(payload.room_id || "") !== String(ctx.room.id)) return;
            applyPayload({
                map: payload.map,
                fog: payload.fog,
                combat: combat,
                can_manage: typeof payload.can_manage === "boolean" ? payload.can_manage : serverCanManage,
                player_move_enabled: payload.player_move_enabled,
            });
            var move = payload.move;
            if (move && move.source === "ai") {
                var target = move.to || {};
                var text = String(move.actor || "KP") + " 将「" + String(move.token_name || "棋子") +
                    "」移动到 (" + asInt(target.cell_x, 0) + ", " + asInt(target.cell_y, 0) + ")";
                if (move.reason) text += "：" + String(move.reason);
                notify(text, "info");
            }
        }

        function onSocketReconnect() {
            // 断线期间地图/迷雾/场景可能已经变化：重连后必须重新拉取，
            // 不能沿用断线前的内存副本。
            if (destroyed) return;
            loadMap(true);
        }

        function attachSocket() {
            socket = window.TrpgSocket || null;
            if (!socket) return;
            socketHandler = onSocketMapChanged;
            socket.on("room_map_changed", socketHandler);
            if (typeof socket.on === "function") {
                socket.on("connect", onSocketReconnect);
                socket.on("reconnect", onSocketReconnect);
            }
        }

        function detachSocket() {
            if (socket && socketHandler && typeof socket.off === "function") {
                socket.off("room_map_changed", socketHandler);
            }
            if (socket && typeof socket.off === "function") {
                socket.off("connect", onSocketReconnect);
                socket.off("reconnect", onSocketReconnect);
            }
            socket = null;
            socketHandler = null;
        }

        function memberSignature(room) {
            var members = room && Array.isArray(room.members) ? room.members : [];
            return members.map(function (member) {
                return String((member && member.user_id) || "");
            }).sort().join(",");
        }

        function onMembers(room) {
            var next = memberSignature(room);
            if (next === memberKey) return;
            memberKey = next;
            window.clearTimeout(memberTimer);
            memberTimer = window.setTimeout(function () {
                loadMap(true);
            }, 500);
        }

        canvas.addEventListener("pointerdown", onPointerDown);
        canvas.addEventListener("pointermove", onPointerMove);
        canvas.addEventListener("pointerup", endPointer);
        canvas.addEventListener("pointercancel", endPointer);
        canvas.addEventListener("wheel", onWheel, { passive: false });
        canvas.addEventListener("contextmenu", onContextMenu);
        document.addEventListener("pointerdown", onDocumentPointerDown);
        document.addEventListener("keydown", onKeyDown);
        fogToggle.addEventListener("click", function () {
            fogHidden = !fogHidden;
            updateFogToggle();
            scheduleDraw();
        });

        panel.addEventListener("click", function (event) {
            var target = event.target;
            if (!(target instanceof HTMLElement)) return;
            if (target.closest("[data-vmap-close]")) {
                hidePanel();
                return;
            }
            if (target.closest("[data-vmap-save-map]")) {
                saveMapSettings();
                return;
            }
            if (target.closest("[data-vmap-switch-scene]")) {
                switchScene();
                return;
            }
            if (target.closest("[data-vmap-create-scene]")) {
                createScene(false);
                return;
            }
            if (target.closest("[data-vmap-copy-scene]")) {
                createScene(true);
                return;
            }
            if (target.closest("[data-vmap-add-token]")) {
                addToken();
                return;
            }
            if (target.closest("[data-vmap-save-lights]")) {
                saveSceneLights();
                return;
            }
            if (target.closest("[data-vmap-import-map]")) {
                importMap();
                return;
            }
            if (target.closest("[data-vmap-save-calibration]")) {
                saveCalibration();
            }
        });
        panel.addEventListener("change", function (event) {
            var target = event.target;
            if (target instanceof HTMLElement && target.closest("[data-vmap-player-move]")) {
                savePlayerMovePermission(Boolean(target.checked));
            }
        });

        // 宿主底图摆放变化（显式尺寸/偏移）时，雾矩形必须跟着换口径。
        unsubscribers.push(ctx.events.on("stage", function (payload) {
            if (!payload || typeof payload !== "object") return;
            applyStageGeometry(payload.backgroundGeometry);
            scheduleDraw();
        }));
        unsubscribers.push(ctx.events.on("camera", function () {
            scheduleDraw();
        }));
        unsubscribers.push(ctx.events.on("resize", function () {
            scheduleDraw();
        }));
        unsubscribers.push(ctx.events.on("grid", function () {
            scheduleDraw();
        }));
        unsubscribers.push(ctx.events.on("combat", function (state) {
            combat = state && state.active ? state : { active: false };
            renderTurnBar();
            scheduleDraw();
        }));
        unsubscribers.push(ctx.events.on("members", function (room) {
            onMembers(room);
        }));
        unsubscribers.push(ctx.events.on("tool", function (detail) {
            var tool = detail && detail.tool;
            if (tool === "scene" || tool === "token") openPanel(tool === "token" ? "token" : "scene");
        }));

        if (typeof ResizeObserver !== "undefined") {
            var observer = new ResizeObserver(function () {
                scheduleDraw();
            });
            observer.observe(host);
            unsubscribers.push(function () {
                observer.disconnect();
            });
        }

        resizeCanvas();
        attachSocket();
        memberKey = memberSignature(ctx.room);
        loadMap(false).then(function () {
            showHint("拖动棋子移动；房主可用顶部场景按钮编辑地图。", 6000);
        });
        renderTurnBar();
        scheduleDraw();
        pollTimer = window.setInterval(function () {
            if (destroyed || document.visibilityState === "hidden") return;
            if (!socket && window.TrpgSocket) {
                attachSocket();
                loadMap(true);
                return;
            }
            // socket 存在但已断开时，轮询同样要重新拉取服务端状态。
            if (!window.TrpgSocket || (socket && socket.connected === false)) loadMap(true);
        }, POLL_INTERVAL);

        return {
            destroy: function () {
                destroyed = true;
                window.clearInterval(pollTimer);
                window.clearTimeout(memberTimer);
                window.clearTimeout(hintTimer);
                detachSocket();
                unsubscribers.forEach(function (unsubscribe) {
                    try {
                        if (typeof unsubscribe === "function") unsubscribe();
                    } catch (error) {
                        // 插件卸载失败不能影响核心布局切换。
                    }
                });
                unsubscribers = [];
                canvas.removeEventListener("pointerdown", onPointerDown);
                canvas.removeEventListener("pointermove", onPointerMove);
                canvas.removeEventListener("pointerup", endPointer);
                canvas.removeEventListener("pointercancel", endPointer);
                canvas.removeEventListener("wheel", onWheel);
                canvas.removeEventListener("contextmenu", onContextMenu);
                document.removeEventListener("pointerdown", onDocumentPointerDown);
                document.removeEventListener("keydown", onKeyDown);
                menu.remove();
                panel.remove();
                turnbar.remove();
                hint.remove();
                fogToggle.remove();
                canvas.remove();
                host.classList.remove("ws-plugin-map");
            },
        };
    }

    window.TrpgStagePlugins = window.TrpgStagePlugins || {};
    window.TrpgStagePlugins["veil-map"] = window.TrpgStagePlugins["veil-map"] || {};
    window.TrpgStagePlugins["veil-map"].mountMap = mountMap;
})();
