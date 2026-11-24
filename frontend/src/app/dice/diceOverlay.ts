/**
 * 聊天内嵌骰桌：作为一条聊天内容插入聊天记录，所有玩家可见，
 * 但只有目标玩家会看到「投掷」按钮。结算后保留骰桌与骰子，结果文字显示在骰桌下方。
 */
class DiceOverlayView {
    readonly root: HTMLElement;
    readonly stage: HTMLElement;
    readonly result: HTMLElement;
    readonly requestId: string;
    private labelElement: HTMLElement;
    private statusElement: HTMLElement;
    private actionElement: HTMLElement;
    /** 可选加值那一行：只有真给了可选项才创建（老流程的 DOM 不变）。 */
    private bonusElement: HTMLElement | null = null;
    private plan: DicePlan;

    constructor(host: HTMLElement, plan: DicePlan, requestId: string, attach = true) {
        this.plan = plan;
        this.requestId = requestId;
        this.root = document.createElement("div");
        this.root.className = "dice-inline";
        this.root.dataset.requestId = requestId;
        this.root.innerHTML = `
            <div class="dice-inline-head">
                <span class="dice-inline-label"></span>
            </div>
            <div class="dice-inline-surface">
                <div class="dice-inline-stage"></div>
            </div>
            <div class="dice-inline-result" aria-live="polite"></div>
            <div class="dice-inline-status"></div>
            <div class="dice-inline-actions"></div>
        `;
        this.labelElement = this.root.querySelector(".dice-inline-label") as HTMLElement;
        this.stage = this.root.querySelector(".dice-inline-stage") as HTMLElement;
        this.result = this.root.querySelector(".dice-inline-result") as HTMLElement;
        this.statusElement = this.root.querySelector(".dice-inline-status") as HTMLElement;
        this.actionElement = this.root.querySelector(".dice-inline-actions") as HTMLElement;
        diceApplyAppearance(this.root, diceLoadAppearance());
        this.updateLabel();
        if (attach) host.appendChild(this.root);
    }

    private updateLabel(): void {
        this.labelElement.textContent = dicePlanLabel(this.plan);
    }

    setWaiting(name: string, canThrow: boolean, onThrow: () => void | Promise<unknown>): void {
        this.root.dataset.state = "pending";
        this.statusElement.textContent = canThrow
            ? `轮到你投掷：点击「投掷」或输入 /roll`
            : `等待 ${name || "玩家"} 投掷骰子…`;
        this.statusElement.className = "dice-inline-status waiting";
        this.actionElement.innerHTML = "";
        this.stage.innerHTML = "";
        this.result.innerHTML = "";
        if (canThrow) {
            const button = document.createElement("button");
            button.type = "button";
            button.className = "btn btn-sm btn-primary dice-inline-throw";
            button.textContent = "投掷";
            button.addEventListener("click", () => {
                button.disabled = true;
                // 投掷没能开始（可选加值提交失败等）时把按钮恢复可点，别让玩家卡死；
                // 正常投掷期间按钮已被 setRolling/freeze 移除，恢复它没有任何副作用。
                void Promise.resolve(onThrow()).catch(() => {}).finally(() => {
                    if (button.isConnected) button.disabled = false;
                });
            });
            this.actionElement.appendChild(button);
        }
    }

    /**
     * 掷骰前的可选加值（祝福 +1d4 / 神导术 +1d4）：多选按钮 + 「不加」。
     *
     * 只有服务端真的给了可选项才渲染——清单为空（或没这个字段）时连容器都不
     * 创建，等待态与没有可选加值的老流程逐字节一致。默认一个都不选，
     * 也就是「不加」；选中即回调，投掷前由调用方提交给服务端。
     */
    setBonusOptions(options: DiceBonusOption[] | null | undefined, onChange: (ids: string[]) => void): void {
        const rows = (options || []).filter((item) => item && item.id && item.formula);
        if (!rows.length) return;
        if (!this.bonusElement) {
            // 懒创建：没有可选项时 DOM 里不会多出这个节点。
            this.bonusElement = document.createElement("div");
            this.bonusElement.className = "dice-inline-bonus";
            this.actionElement.parentElement?.insertBefore(this.bonusElement, this.actionElement);
        }
        const box = this.bonusElement;
        box.innerHTML = "";
        const hint = document.createElement("span");
        hint.className = "dice-inline-bonus-hint";
        hint.textContent = "可选加值（选中才掷）：";
        box.appendChild(hint);
        const selected = new Set<string>();
        const chips: HTMLButtonElement[] = [];
        const sync = (): void => {
            chips.forEach((chip) => {
                const on = selected.has(chip.dataset.optionId || "");
                chip.classList.toggle("is-selected", on);
                chip.setAttribute("aria-pressed", on ? "true" : "false");
            });
            onChange([...selected]);
        };
        const addChip = (label: string, title: string, optionId: string, onClick: () => void): HTMLButtonElement => {
            const chip = document.createElement("button");
            chip.type = "button";
            chip.className = "btn btn-sm btn-outline-light dice-inline-option";
            chip.textContent = label;
            chip.title = title;
            chip.dataset.optionId = optionId;
            chip.setAttribute("aria-pressed", "false");
            chip.addEventListener("click", () => {
                onClick();
                sync();
            });
            box.appendChild(chip);
            return chip;
        };
        rows.forEach((option) => {
            const id = String(option.id);
            const formula = String(option.formula);
            const count = Number(option.count || 0);
            const label = `${option.label || id}（+${formula.replace(/^\+/, "")}）`;
            const title = count > 0 ? `${label}，可用 ${count} 次` : label;
            chips.push(
                addChip(label, title, id, () => {
                    if (selected.has(id)) selected.delete(id);
                    else selected.add(id);
                }),
            );
        });
        addChip("不加", "不追加任何可选加值（默认）", "", () => selected.clear());
    }

    setRolling(): void {
        this.root.dataset.state = "rolling";
        this.statusElement.textContent = "";
        this.statusElement.className = "dice-inline-status";
        this.actionElement.innerHTML = "";
        // 动画期间不展示结果数字：结果必须等于动画结束时朝上的骰面。
        this.result.innerHTML = "";
        this.clearBonusOptions();
    }

    /** 清掉可选加值那一行（选中结果已经在提交前送到服务端）。 */
    clearBonusOptions(): void {
        this.bonusElement?.remove();
        this.bonusElement = null;
    }

    setResult(snapshot: DiceResultSnapshot): void {
        this.result.innerHTML = diceResultHtml(snapshot);
    }

    /** 骰桌区域提示：骰型不支持或数量过多时，用文字替代骰子画面，结果仍在下方展示。 */
    showStageNotice(text: string): void {
        this.stage.innerHTML = "";
        const notice = document.createElement("div");
        notice.className = "dice-stage-notice";
        notice.textContent = text;
        this.stage.appendChild(notice);
    }

    setStatus(text: string, className = ""): void {
        this.statusElement.textContent = text;
        this.statusElement.className = `dice-inline-status ${className}`.trim();
    }

    showRerollControls(reroll: DiceRerollState | null | undefined, onReroll: () => void, onConfirm: () => void): void {
        this.actionElement.innerHTML = "";
        if (!reroll || !reroll.enabled) {
            // 重投关闭时不显示重投/确定按钮，动画结束后保留骰桌并自动完成。
            return;
        }
        const rerollButton = document.createElement("button");
        rerollButton.type = "button";
        rerollButton.className = "btn btn-sm btn-outline-light dice-inline-reroll";
        const remaining = Number(reroll.remaining);
        rerollButton.textContent = remaining < 0 ? "重投（无限）" : `重投（剩余 ${Math.max(0, remaining)}）`;
        rerollButton.disabled = remaining === 0;
        rerollButton.addEventListener("click", () => {
            rerollButton.disabled = true;
            onReroll();
        });
        const confirmButton = document.createElement("button");
        confirmButton.type = "button";
        confirmButton.className = "btn btn-sm btn-primary dice-inline-confirm";
        confirmButton.textContent = "确定";
        confirmButton.addEventListener("click", () => {
            confirmButton.disabled = true;
            onConfirm();
        });
        this.actionElement.appendChild(rerollButton);
        this.actionElement.appendChild(confirmButton);
    }

    /** 结算完成：清空操作区并保留当前骰桌画面与结果文字，不重播动画。 */
    freeze(): void {
        this.root.dataset.state = "finished";
        this.root.classList.add("is-finished");
        this.actionElement.innerHTML = "";
        this.clearBonusOptions();
    }

    close(): void {
        this.root.remove();
    }
}

function dicePlanLabel(plan: DicePlan | null | undefined): string {
    if (!plan) return "投掷";
    const check = plan.check || {};
    const parts: string[] = [];
    if (check.name) parts.push(String(check.name));
    if (check.difficulty === "hard") parts.push("困难");
    if (check.difficulty === "extreme") parts.push("极难");
    if (check.target !== null && check.target !== undefined) parts.push(`目标 ${check.target}`);
    if (plan.mode === "standard") parts.push(String(plan.expression || ""));
    return parts.join(" · ") || "投掷";
}

function diceVerdictText(snapshot: DiceResultSnapshot): string {
    const labels: Record<string, string> = {
        critical: "大成功",
        extreme: "极难成功",
        hard: "困难成功",
        regular: "成功",
        failure: "失败",
        fumble: "大失败",
    };
    const level = String(snapshot.success_level || "");
    return labels[level] || (snapshot.success ? "成功" : "失败");
}

function diceRollerName(roller: DiceResultSnapshot["roller"]): string {
    if (!roller) return "";
    if (typeof roller === "string") return roller;
    const name = (roller as { username?: unknown }).username;
    return name === undefined || name === null ? "" : String(name);
}

function diceEscape(value: unknown): string {
    return String(value ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
}

function diceResultHtml(snapshot: DiceResultSnapshot): string {
    const value = snapshot.mode === "percentile" ? snapshot.roll : snapshot.total;
    const parts: string[] = [`<span class="dice-total">${String(value ?? "")}</span>`];
    if (snapshot.success !== null && snapshot.success !== undefined) {
        const level = String(snapshot.success_level || "");
        const ok = Boolean(snapshot.success);
        const critical = level === "critical" || level === "fumble";
        parts.push(`<span class="dice-verdict ${ok ? "success" : "failure"} ${critical ? "critical" : ""}">${diceVerdictText(snapshot)}</span>`);
    }
    if (snapshot.target !== null && snapshot.target !== undefined) {
        parts.push(`<span class="dice-target">目标 ${snapshot.target}</span>`);
    }
    const rollerName = diceRollerName(snapshot.roller);
    if (rollerName) {
        parts.push(`<span class="dice-roller">${diceEscape(rollerName)}</span>`);
    }
    if (snapshot.auto) {
        parts.push(`<span class="dice-auto">等待超时，系统自动投掷</span>`);
    }
    const groups = Array.isArray(snapshot.groups) ? snapshot.groups : [];
    const faces = snapshot.mode === "percentile"
        ? []
        : groups.flatMap((group) => (group.faces || []).map((_face, index) => ({
            label: group.labels?.[index] ?? group.faces?.[index] ?? "",
            highlight: group.highlights?.[index] || "",
        })));
    if (faces.length) {
        parts.push(
            `<span class="dice-faces">${faces.map((face) => (
                `<span class="dice-face${face.highlight ? ` ${face.highlight}` : ""}">${diceEscape(face.label)}</span>`
            )).join(" / ")}</span>`
        );
    } else {
        const labels = (snapshot.labels || []).filter(Boolean).map(String);
        if (labels.length > 1 && snapshot.mode !== "percentile") {
            parts.push(`<span class="dice-faces">${labels.map(diceEscape).join(" / ")}</span>`);
        }
    }
    const natural = snapshot.natural ?? null;
    if (snapshot.mode !== "percentile" && (natural === 20 || natural === 1)) {
        const kind = natural === 20 ? "critical" : "fumble";
        parts.push(`<span class="dice-natural ${kind}">自然 ${natural}</span>`);
    }
    return parts.join("");
}
