/**
 * D&D 5e 战桌客户端 AoE 法术范围几何与瞄准覆盖层。
 */
(function () {
    "use strict";

    var Fx = window.TrpgDnd5eCombatFx || {};
    var escapeHtml = Fx.escapeHtml;

    var AOE_SHAPE_LABEL = {
        sphere: "球形",
        circle: "圆形",
        cylinder: "柱形",
        cone: "锥形",
        line: "线形",
        cube: "立方",
        square: "方形"
    };

    function normalizeAoeShape(raw) {
        var s = String(raw || "circle").toLowerCase();
        if (s === "sphere" || s === "radius" || s === "cylinder") return "sphere";
        if (s === "cube" || s === "square" || s === "rect") return "cube";
        if (s === "cone") return "cone";
        if (s === "line" || s === "ray" || s === "wall") return "line";
        return "circle";
    }

    function aoeCellInside(aim, tx, ty) {
        if (!aim || !aim.originCell) return false;
        var vx = Number(tx) - Number(aim.originCell.cell_x);
        var vy = Number(ty) - Number(aim.originCell.cell_y);
        var sizeFt = Math.max(5, Number(aim.sizeFt) || 15);
        var shape = normalizeAoeShape(aim.shape);
        if (shape === "circle" || shape === "sphere") {
            var r = Math.max(1, Math.ceil(sizeFt / 5));
            return vx * vx + vy * vy <= r * r + 0.01;
        }
        if (shape === "cube") {
            var half = Math.max(1, Math.ceil(sizeFt / 5 / 2));
            return Math.abs(vx) <= half && Math.abs(vy) <= half;
        }
        var rad = (Number(aim.angleDeg || 0) * Math.PI) / 180;
        var dx = Math.cos(rad);
        var dy = Math.sin(rad);
        var length = Math.max(1, sizeFt / 5);
        var forward = vx * dx + vy * dy;
        var lateral = Math.abs(vx * dy - vy * dx);
        if (shape === "cone") {
            if (forward < -0.5 || forward > length + 0.5) return false;
            return lateral <= Math.max(0.5, forward * 0.5);
        }
        if (shape === "line") {
            if (forward < -0.5 || forward > length + 0.5) return false;
            return lateral <= 0.65;
        }
        return false;
    }

    function combatantCellOf(targetRow, deps) {
        if (!targetRow) return null;
        if (targetRow.cell && targetRow.cell.x != null && targetRow.cell.y != null) {
            return { cell_x: Number(targetRow.cell.x), cell_y: Number(targetRow.cell.y) };
        }
        if (deps && deps.cellFromScreen && deps.anchorForName) {
            var pt = deps.anchorForName(targetRow.name);
            if (pt && pt.x != null && pt.y != null) {
                return deps.cellFromScreen(pt.x, pt.y);
            }
        }
        return null;
    }

    function createAoeController(deps) {
        function computeAoeHits(aim) {
                var st = deps.getState();
                var inside = [];
                var allLiving = ((st && st.targets) || []).filter(function (t) { return !t.dead; });
                if (!aim) return { auto: [], active: [] };
                allLiving.forEach(function (t) {
                    var c = combatantCellOf(t, deps);
                    if (c && aoeCellInside(aim, c.cell_x, c.cell_y)) {
                        inside.push(t.name);
                    }
                });
                var active = [];
                allLiving.forEach(function (t) {
                    var nm = t.name;
                    var inAuto = inside.indexOf(nm) >= 0;
                    if ((inAuto && !aim.excluded[nm]) || Boolean(aim.included[nm])) {
                        active.push(nm);
                    }
                });
                return { auto: inside, active: active };
            }

        function renderAoeOverlay() {
                var aoeSvgGroup = deps.aoeSvgGroup;
                var aoeCaptureEl = deps.aoeCaptureEl;
                var aoeBarEl = deps.aoeBarEl;
                var aoeAim = deps.getAoeAim();
                var state = deps.getState();
                var selectedTarget = deps.getSelectedTarget();
                var busy = deps.isBusy();
                var destroyed = deps.isDestroyed();
            while (aoeSvgGroup.firstChild) {
                aoeSvgGroup.removeChild(aoeSvgGroup.firstChild);
            }
            if (destroyed || !aoeAim || !state || !state.active) {
                aoeCaptureEl.hidden = true;
                aoeBarEl.hidden = true;
                deps.setLastAoeBarKey("");
                return;
            }
            aoeCaptureEl.hidden = Boolean(aoeAim.locked);
            aoeBarEl.hidden = false;

            var center = null;
            if (aoeAim.originCell && deps.cellCenterToScreen) {
                center = deps.cellCenterToScreen(aoeAim.originCell.cell_x, aoeAim.originCell.cell_y);
            } else if (aoeAim.screenPt) {
                center = aoeAim.screenPt;
            } else if (selectedTarget) {
                center = deps.anchorForName(selectedTarget);
            }
            if (!center) center = deps.centerFallback();

            var pxCell = deps.pixelsPerCell();
            var sizeCells = Math.max(1, (Number(aoeAim.sizeFt) || 15) / 5);
            var shape = normalizeAoeShape(aoeAim.shape);
            var ns = "http://www.w3.org/2000/svg";
            var shapeEl = null;

            if (shape === "circle" || shape === "sphere") {
                shapeEl = document.createElementNS(ns, "circle");
                shapeEl.setAttribute("cx", String(center.x));
                shapeEl.setAttribute("cy", String(center.y));
                shapeEl.setAttribute("r", String(Math.max(pxCell * 0.6, sizeCells * pxCell)));
            } else if (shape === "cube") {
                var side = Math.max(pxCell, sizeCells * pxCell);
                shapeEl = document.createElementNS(ns, "rect");
                shapeEl.setAttribute("x", String(center.x - side / 2));
                shapeEl.setAttribute("y", String(center.y - side / 2));
                shapeEl.setAttribute("width", String(side));
                shapeEl.setAttribute("height", String(side));
            } else if (shape === "cone") {
                var lenPx = Math.max(pxCell, sizeCells * pxCell);
                var halfAngle = Math.atan(0.5); // 5e RAW 锥形半角 ~26.57°
                var rad = (Number(aoeAim.angleDeg || 0) * Math.PI) / 180;
                var x1 = center.x + Math.cos(rad - halfAngle) * lenPx;
                var y1 = center.y + Math.sin(rad - halfAngle) * lenPx;
                var x2 = center.x + Math.cos(rad + halfAngle) * lenPx;
                var y2 = center.y + Math.sin(rad + halfAngle) * lenPx;
                shapeEl = document.createElementNS(ns, "polygon");
                shapeEl.setAttribute("points", center.x + "," + center.y + " " + x1 + "," + y1 + " " + x2 + "," + y2);
            } else if (shape === "line") {
                var lineLen = Math.max(pxCell, sizeCells * pxCell);
                var halfW = pxCell * 0.5;
                var lrad = (Number(aoeAim.angleDeg || 0) * Math.PI) / 180;
                var lx = Math.cos(lrad);
                var ly = Math.sin(lrad);
                var nx = -ly * halfW;
                var ny = lx * halfW;
                var ex = center.x + lx * lineLen;
                var ey = center.y + ly * lineLen;
                shapeEl = document.createElementNS(ns, "polygon");
                shapeEl.setAttribute(
                    "points",
                    (center.x + nx) + "," + (center.y + ny) + " " +
                    (ex + nx) + "," + (ey + ny) + " " +
                    (ex - nx) + "," + (ey - ny) + " " +
                    (center.x - nx) + "," + (center.y - ny)
                );
            }
            if (shapeEl) {
                shapeEl.setAttribute("class", "vtt-chud-aoe-shape" + (aoeAim.locked ? " is-locked" : ""));
                aoeSvgGroup.appendChild(shapeEl);
            }
            var originDot = document.createElementNS(ns, "circle");
            originDot.setAttribute("cx", String(center.x));
            originDot.setAttribute("cy", String(center.y));
            originDot.setAttribute("r", "5");
            originDot.setAttribute("class", "vtt-chud-aoe-origin");
            aoeSvgGroup.appendChild(originDot);

            var hits = computeAoeHits(aoeAim);
            hits.active.forEach(function (nm) {
                var pt = deps.anchorForName(nm);
                if (!pt) return;
                var ring = document.createElementNS(ns, "circle");
                ring.setAttribute("cx", String(pt.x));
                ring.setAttribute("cy", String(pt.y));
                ring.setAttribute("r", String(Math.max(16, pxCell * 0.44)));
                ring.setAttribute("class", "vtt-chud-aoe-hit-ring");
                aoeSvgGroup.appendChild(ring);
            });

            var degRounded = Math.round(((aoeAim.angleDeg % 360) + 360) % 360);
            var barKey = [
                aoeAim.spellId,
                aoeAim.slotLevel,
                shape,
                aoeAim.sizeFt,
                (shape === "cone" || shape === "line") ? degRounded : 0,
                aoeAim.locked ? 1 : 0,
                busy ? 1 : 0,
                hits.auto.join(","),
                hits.active.join(",")
            ].join("|");
            if (barKey === deps.getLastAoeBarKey()) {
                return;
            }
            deps.setLastAoeBarKey(barKey);

            var shapeOpts = ["sphere", "cone", "line", "cube"].map(function (sh) {
                return '<option value="' + sh + '"' + (shape === sh || (shape === "circle" && sh === "sphere") ? " selected" : "") + ">" + AOE_SHAPE_LABEL[sh] + "</option>";
            }).join("");
            var rotHtml = (shape === "cone" || shape === "line")
                ? '<button type="button" class="vtt-chud-btn" data-aoe-rot="-15" title="逆时针旋转 15° (Q)">↺</button>' +
                  '<span class="vtt-chud-aoe-deg">' + Math.round(((aoeAim.angleDeg % 360) + 360) % 360) + '°</span>' +
                  '<button type="button" class="vtt-chud-btn" data-aoe-rot="15" title="顺时针旋转 15° (E)">↻</button>'
                : "";
            var living = ((state && state.targets) || []).filter(function (t) { return !t.dead; });
            var pills = living.map(function (t) {
                var isHit = hits.active.indexOf(t.name) >= 0;
                var inAuto = hits.auto.indexOf(t.name) >= 0;
                return '<button type="button" class="vtt-chud-aoe-pill' + (isHit ? " is-hit" : "") + (inAuto ? " is-in-area" : "") + '" data-aoe-toggle-target="' + escapeHtml(t.name) + '" title="点击勾选/排除（如塑能师法术塑形）">' +
                    (isHit ? "✓ " : "") + escapeHtml(t.name) + (t.is_player ? " (友)" : "") + "</button>";
            }).join("");
            var hint = aoeAim.locked
                ? "模板已锁定 · 可勾选/排除目标后施放"
                : ("在地图上移动光标预览，点击锁定" + ((shape === "cone" || shape === "line") ? " · 滚轮/Q/E 旋转" : "") + " · Esc 取消");
            var titlePrefix = aoeAim.isSecondary ? "◎ 爆裂溅射瞄准：" : "◎ 范围法术瞄准：";
            aoeBarEl.innerHTML =
                '<div class="vtt-chud-aoe-head">' +
                '<strong>' + titlePrefix + escapeHtml(aoeAim.spellName) + (aoeAim.slotLevel > 0 ? "（" + escapeHtml(aoeAim.slotLevel) + " 环）" : "") + "</strong>" +
                '<span class="vtt-chud-aoe-hint">' + escapeHtml(hint) + "</span>" +
                "</div>" +
                '<div class="vtt-chud-aoe-controls">' +
                '<select class="vtt-chud-select" data-aoe-shape>' + shapeOpts + "</select>" +
                '<label class="vtt-chud-aoe-size">尺寸 <input type="number" min="5" max="150" step="5" value="' + escapeHtml(aoeAim.sizeFt) + '" data-aoe-size /> ft</label>' +
                rotHtml +
                (aoeAim.locked ? '<button type="button" class="vtt-chud-btn" data-aoe-cmd="relocate">重新定位</button>' : '<button type="button" class="vtt-chud-btn" data-aoe-cmd="lock">锁定此处</button>') +
                '<button type="button" class="vtt-chud-btn is-primary" data-aoe-cmd="confirm"' + (busy ? " disabled" : "") + '>✦ 确认施放 (' + hits.active.length + " 目标)</button>" +
                '<button type="button" class="vtt-chud-btn" data-aoe-cmd="cancel">取消</button>' +
                "</div>" +
                '<div class="vtt-chud-aoe-pills">' + (pills || '<span class="vtt-chud-aoe-hint">当前无可选目标</span>') + "</div>";
        }

        function startAoeAim(sp, chosenLv, isSecondary) {
                var st = deps.getState();
                var selTarget = deps.getSelectedTarget();
                var area = (isSecondary && sp.secondary_area) ? sp.secondary_area : (sp.area || { shape: "sphere", size_ft: 20 });
                var shape = normalizeAoeShape(area.shape);
                var startCell = null;
                var startTargetName = (shape === "cone" || shape === "line") ? (st && st.actor && st.actor.name) : selTarget;
                var startRow = ((st && st.targets) || []).find(function (t) { return t.name === startTargetName; });
                if (startRow) startCell = combatantCellOf(startRow, deps);
                if (!startCell && st && st.actor) {
                    var selfRow = (st.targets || []).find(function (t) { return t.name === st.actor.name; });
                    if (selfRow) startCell = combatantCellOf(selfRow, deps);
                }
                if (!startCell) startCell = { cell_x: 0, cell_y: 0 };
                var nextAim = {
                    spellId: sp.id,
                    spellName: sp.name || sp.id,
                    slotLevel: chosenLv,
                    shape: shape,
                    sizeFt: Math.max(5, Number(area.size_ft || area.radius_ft || 20)),
                    angleDeg: 0,
                    originCell: startCell,
                    screenPt: deps.cellCenterToScreen ? deps.cellCenterToScreen(startCell.cell_x, startCell.cell_y) : deps.centerFallback(),
                    locked: !deps.cellFromScreen,
                    isSecondary: Boolean(isSecondary),
                    excluded: Object.create(null),
                    included: Object.create(null)
                };
                deps.setAoeAim(nextAim);
                deps.setLastAoeBarKey("");
                renderAoeOverlay();
            }

            function cancelAoeAim() {
                if (!deps.getAoeAim()) return;
                deps.setAoeAim(null);
                deps.setLastAoeBarKey("");
                renderAoeOverlay();
            }
        return {
            computeAoeHits: computeAoeHits,
            renderAoeOverlay: renderAoeOverlay,
            startAoeAim: startAoeAim,
            cancelAoeAim: cancelAoeAim
        };
    }

    window.TrpgDnd5eCombatAoe = {
        AOE_SHAPE_LABEL: AOE_SHAPE_LABEL,
        normalizeAoeShape: normalizeAoeShape,
        aoeCellInside: aoeCellInside,
        combatantCellOf: combatantCellOf,
        createAoeController: createAoeController
    };
})();
