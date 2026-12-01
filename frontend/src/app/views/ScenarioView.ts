/**
 * 导入类型 → 隐藏文件选择框的 id 与 accept。
 *
 * 弹窗里的「可选文件类型」提示和真正点开文件框时设置的 accept 共用这一份定义，
 * 避免两处写法漂移。剧本包的 accept 也接受 `.json`：剧本创作 Skill 产出的
 * `.veil-scenario.json` 就是一个 JSON 文件。
 */
const SCENARIO_IMPORT_FILE_INPUTS: Record<ScenarioImportKind, { inputId: string; accept: string }> = {
    document: { inputId: "importScenarioDocumentFile", accept: ".doc,.docx,.pdf,.txt,.md,.markdown,.text" },
    bundle: { inputId: "importScenarioFile", accept: ".zip,.json" },
    archive: { inputId: "importScenarioArchiveFile", accept: ".zip,.7z" },
};

class ScenarioView {
    scenarioList: HTMLElement;
    saveScenarioHandler: () => Promise<void>;
    private handlers: ScenarioViewHandlers | null = null;
    private draftTimer: number | null = null;
    private isCreating = false;
    private conversionProgressModal: HTMLElement | null = null;
    private conversionProgressTimer: number | null = null;
    /** 导入弹窗打开的时刻：用于显示「已等待 00:00」的本地计时。 */
    private conversionStartedAt = 0;
    private conversionElapsedTimer: number | null = null;
    private batchMode = false;
    private readonly selectedScenarioIds = new Set<number>();
    private currentScenarios: Scenario[] = [];
    /** 正在编辑的是文档直接导入的剧本：没有场景卡，因此不要求场景/结局模块。 */
    private directImportEditing = false;
    /** 触发器资源库缓存（§8.6）：用于搜索 / 类型筛选 / 替换。 */
    private scenarioResources: ResourceRef[] = [];
    /** 允许直接关闭编辑器（保存/发布成功、或用户已在草稿确认框中选择）。 */
    private closeAllowed = false;
    /** 打开编辑器时的表单快照；与当前值比较即可判断「是否有未保存改动」。 */
    private formBaseline: string | null = null;
    /** 进度弹窗底栏按钮：转入后台 / 取消导入。 */
    private importProgressHandlers: ScenarioImportProgressHandlers | null = null;
    /** 规则集选项（含「开发中」占位），来自 /api/rulesets。 */
    private rulesetOptions: RulesetOption[] = [];
    private rulesetOptionsPromise: Promise<void> | null = null;
    /** 当前选择的规则集 id；剧本未设置时默认 coc7。 */
    private rulesetSelection = "coc7";
    /** 剧本地图编辑器：底图、格子标定与 DM/玩家标记。 */
    private mapEditor: ScenarioMapEditor;

    constructor() {
        const scenarioList = document.getElementById("scenarioList");
        if (!scenarioList) throw new Error("missing scenarioList container");
        this.scenarioList = scenarioList;
        this.mapEditor = new ScenarioMapEditor();
        this.saveScenarioHandler = async () => {
            await runSaveButtonCooldown(document.getElementById("saveScenario"), async () => {
                await this.handlers?.onSaveScenario();
            });
        };
        this.initEventListeners();
        this.bindScenarioActions();
        this.bindBatchActions();
        this.bindImportJobActions();
    }

    setEventHandlers(handlers: ScenarioViewHandlers): void {
        this.handlers = handlers;
    }

    /** 未登录时后端会拒绝创建/导入剧本，这里提前拦截并引导登录。 */
    private requireLogin(action: string): boolean {
        if (window.currentUser) return true;
        showNotification(`请先登录后再${action}`, "warning");
        AuthModule.showAuthModal();
        return false;
    }

    renderScenarioList(scenarios: Scenario[]): void {
        this.currentScenarios = scenarios;
        this.scenarioList.innerHTML = "";
        // 数据刷新后同步已选集合，避免删掉的剧本仍留在选中态里
        const selectableIds = new Set(scenarios.filter((scenario) => this.canDeleteScenario(scenario)).map((scenario) => scenario.id));
        [...this.selectedScenarioIds].forEach((id) => {
            if (!selectableIds.has(id)) this.selectedScenarioIds.delete(id);
        });

        scenarios.forEach((scenario) => {
            const card = document.createElement("div");
            const selectable = this.batchMode && this.canDeleteScenario(scenario);
            const selected = selectable && this.selectedScenarioIds.has(scenario.id);
            card.className = `scenario-card${this.batchMode ? " batch-mode" : ""}${selected ? " batch-selected" : ""}`;
            card.dataset.scenarioId = String(scenario.id);
            if (selectable) card.dataset.batchSelectable = "true";
            card.innerHTML = window.TrpgTemplates.render("scenario-card", {
                coverHtml: scenarioCoverHtml(scenario.title, scenario.cover),
                title: scenario.title,
                // 剧本列表跨规则集统一展示，卡片右上角标出规则集便于区分。
                rulesetTag: window.TrpgRulesetMeta?.tag(scenario.ruleset_id) || "",
                rulesetId: String(scenario.ruleset_id || "").trim().toLowerCase(),
                author: scenario.author,
                createdBy: scenario.creator_username || scenario.author || "Unknown",
                playerCount: scenario.playerCount,
                id: scenario.id,
                publicId: scenario.public_id || String(scenario.id),
                scenarioVersion: scenario.scenario_version || "1.0.0",
                actionButtons: this.batchMode ? "" : this.renderScenarioActionButtons(scenario),
                favoriteButton: this.renderScenarioFavoriteButton(scenario),
            });
            if (selectable) {
                const check = document.createElement("span");
                check.className = "batch-card-check";
                check.setAttribute("aria-hidden", "true");
                check.innerHTML = `<i class="fa ${selected ? "fa-check-square-o" : "fa-square-o"}"></i>`;
                card.prepend(check);
            }
            window.TrpgI18n?.apply(card);
            this.scenarioList.appendChild(card);
        });
        this.updateBatchToolbar();
    }

    private canDeleteScenario(scenario: Scenario): boolean {
        return canUseScenarioPermission("scenarios.delete") && canModifyScenario(scenario);
    }

    private bindBatchActions(): void {
        document.getElementById("scenarioBatchToggle")?.addEventListener("click", () => {
            this.setBatchMode(!this.batchMode);
        });
        document.getElementById("scenarioBatchExit")?.addEventListener("click", () => {
            this.setBatchMode(false);
        });
        document.getElementById("scenarioBatchDelete")?.addEventListener("click", () => {
            void this.deleteSelectedScenarios();
        });
        document.getElementById("scenarioBatchSelectAll")?.addEventListener("change", (event) => {
            this.setAllScenariosSelected((event.target as HTMLInputElement).checked);
        });
    }

    private setBatchMode(enabled: boolean): void {
        if (this.batchMode === enabled) return;
        this.batchMode = enabled;
        if (!enabled) this.selectedScenarioIds.clear();
        this.renderScenarioList(this.currentScenarios);
    }

    private setAllScenariosSelected(select: boolean): void {
        this.scenarioList.querySelectorAll<HTMLElement>(".scenario-card[data-batch-selectable='true']").forEach((card) => {
            const id = Number.parseInt(card.dataset.scenarioId || "", 10);
            if (!Number.isFinite(id)) return;
            if (select) this.selectedScenarioIds.add(id); else this.selectedScenarioIds.delete(id);
            card.classList.toggle("batch-selected", select);
            const icon = card.querySelector<HTMLElement>(".batch-card-check i");
            if (icon) icon.className = `fa ${select ? "fa-check-square-o" : "fa-square-o"}`;
        });
        this.updateBatchToolbar();
    }

    private updateBatchToolbar(): void {
        const toolbar = document.getElementById("scenarioBatchToolbar");
        const toggle = document.getElementById("scenarioBatchToggle");
        toggle?.classList.toggle("active", this.batchMode);
        if (!toolbar) return;
        toolbar.hidden = !this.batchMode;
        const count = this.selectedScenarioIds.size;
        const countEl = document.getElementById("scenarioBatchCount");
        if (countEl) {
            countEl.textContent = count > 0 ? scenarioT("common.batch.selected", "已选 {count} 项", { count }) : "";
        }
        const selectAll = document.getElementById("scenarioBatchSelectAll") as HTMLInputElement | null;
        if (selectAll) {
            const selectable = this.scenarioList.querySelectorAll(".scenario-card[data-batch-selectable='true']").length;
            selectAll.checked = selectable > 0 && count === selectable;
            selectAll.indeterminate = count > 0 && count < selectable;
            selectAll.disabled = selectable === 0;
        }
        const deleteButton = document.getElementById("scenarioBatchDelete") as HTMLButtonElement | null;
        if (deleteButton) deleteButton.disabled = count === 0;
    }

    private async deleteSelectedScenarios(): Promise<void> {
        const ids = [...this.selectedScenarioIds];
        if (!ids.length) {
            this.showMessage(scenarioT("common.batch.none_selected", "请先选择要删除的项目"));
            return;
        }
        const confirmed = await window.TrpgDialog?.confirm({
            title: "批量删除剧本",
            message: scenarioT("common.batch.delete_confirm", "确定要删除选中的 {count} 项吗？此操作不可恢复。", { count: ids.length }),
            confirmText: "删除",
            danger: true,
        });
        if (!confirmed) return;
        // 先退出批量模式，控制器完成删除后会以普通视图重新渲染列表
        this.selectedScenarioIds.clear();
        this.batchMode = false;
        await this.handlers?.onBatchDeleteScenarios(ids);
    }

    async openCreateModal(): Promise<void> {
        this.isCreating = true;
        this.resetScenarioForm();
        this.setImportReviewReadOnly(false);
        // 允许 ESC / 点击遮罩关闭（默认行为）；关闭时若有未保存改动会弹草稿确认。
        const modal = new bootstrap.Modal(requiredElement("scenarioModal"));
        modal.show();
    }

    openEditModal(scenario: Scenario): void {
        this.isCreating = false;
        this.fillScenarioForm(scenario);
        this.setImportReviewReadOnly(false);
        new bootstrap.Modal(requiredElement("scenarioModal")).show();
    }

    fillDraftData(draft: ScenarioInput): void {
        this.fillScenarioForm({ id: 0, title: draft.title || "", author: draft.author || "", playerCount: draft.playerCount || 0, notes: draft.notes || "", ...(draft.ruleset_id ? { ruleset_id: draft.ruleset_id } : {}), ...(draft.allow_open_ending === undefined ? {} : { allow_open_ending: draft.allow_open_ending }), ...(draft.accept_room_images === undefined ? {} : { accept_room_images: draft.accept_room_images }), modules: draft.modules || [], ...(draft.map_config ? { map_config: draft.map_config } : {}), cover: draft.cover || "" });
        updateScenarioModalTitle("scenario.modal.create", "创建剧本");
    }

    setImportReviewReadOnly(readonly: boolean): void {
        const modal = document.getElementById("scenarioModal");
        if (!modal) return;
        modal.dataset.importReviewReadonly = readonly ? "true" : "false";
        modal.querySelectorAll<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>("input, textarea, select").forEach((field) => {
            if (field.id !== "scenarioPublicId") field.disabled = readonly;
        });
        document.getElementById("addModule")?.classList.toggle("d-none", readonly);
        document.getElementById("saveScenarioDraft")?.classList.toggle("d-none", readonly);
        this.mapEditor.setReadOnly(readonly);
    }

    showDraftPrompt(): Promise<"continue" | "discard" | "cancel"> {
        return new Promise((resolve) => {
            const modal = document.createElement("div");
            modal.className = "modal fade";
            modal.tabIndex = -1;
            modal.setAttribute("data-bs-backdrop", "static");
            modal.setAttribute("data-bs-keyboard", "false");
            modal.setAttribute("aria-labelledby", "scenarioDraftPromptLabel");
            modal.setAttribute("aria-hidden", "true");
            modal.innerHTML = `
                <div class="modal-dialog modal-dialog-centered">
                    <div class="modal-content">
                        <div class="modal-header">
                            <h5 class="modal-title" id="scenarioDraftPromptLabel">发现剧本草稿</h5>
                        </div>
                        <div class="modal-body">检测到尚未发布的剧本草稿，请选择下一步。</div>
                        <div class="modal-footer">
                            <button type="button" class="btn btn-primary" data-draft-action="continue">继续编辑</button>
                            <button type="button" class="btn btn-danger" data-draft-action="discard">舍弃</button>
                            <button type="button" class="btn btn-secondary" data-draft-action="cancel">取消</button>
                        </div>
                    </div>
                </div>`;
            document.body.appendChild(modal);
            window.TrpgI18n?.apply(modal);
            const instance = new bootstrap.Modal(modal, { backdrop: "static" });
            let settled = false;
            const finish = (action: "continue" | "discard" | "cancel") => {
                if (settled) return;
                settled = true;
                instance.hide();
                resolve(action);
            };
            modal.querySelectorAll<HTMLElement>("[data-draft-action]").forEach((button) => {
                button.addEventListener("click", () => finish((button.dataset.draftAction || "cancel") as "continue" | "discard" | "cancel"));
            });
            modal.addEventListener("hidden.bs.modal", () => {
                modal.remove();
                if (!settled) resolve("cancel");
            });
            instance.show();
        });
    }

    closeModal(): void {
        // 显式关闭（保存成功、重新上传文档等）不触发草稿确认。
        this.closeAllowed = true;
        bootstrap.Modal.getInstance(document.getElementById("scenarioModal"))?.hide();
    }

    /** 表单当前内容的稳定快照，用于判断是否相对打开时有改动。 */
    private snapshotForm(): string {
        try {
            return JSON.stringify(this.getDraftData());
        } catch {
            return "";
        }
    }

    /**
     * 关闭编辑器时的草稿确认。
     *
     * ESC、点击遮罩、右上角关闭、底部「取消」都会走到这里：只有在「新建」且表单
     * 相对打开时确实发生改动时才询问，避免每次关闭都打扰用户。
     */
    private async confirmDraftOnClose(): Promise<void> {
        const action = await this.showCloseDraftPrompt();
        if (action === "cancel") return;
        if (action === "save") {
            await this.handlers?.onSaveDraft();
        } else if (action === "discard") {
            await this.handlers?.onDiscardDraft?.();
        }
        this.closeAllowed = true;
        this.closeModal();
    }

    /** 询问是否保留草稿；与打开时检测到草稿的提示保持一致的措辞。 */
    private showCloseDraftPrompt(): Promise<"save" | "discard" | "cancel"> {
        return new Promise((resolve) => {
            const modal = document.createElement("div");
            modal.className = "modal fade";
            modal.tabIndex = -1;
            modal.setAttribute("data-bs-backdrop", "static");
            modal.setAttribute("data-bs-keyboard", "false");
            modal.setAttribute("aria-hidden", "true");
            modal.innerHTML = `
                <div class="modal-dialog modal-dialog-centered">
                    <div class="modal-content">
                        <div class="modal-header">
                            <h5 class="modal-title">${scenarioT("scenario.draft.close.title", "保留剧本草稿？")}</h5>
                        </div>
                        <div class="modal-body">${scenarioT("scenario.draft.close.body", "检测到剧本有未保存的改动，是否保留草稿？")}</div>
                        <div class="modal-footer">
                            <button type="button" class="btn btn-primary" data-draft-close-action="save">${scenarioT("scenario.draft.close.save", "保留草稿")}</button>
                            <button type="button" class="btn btn-danger" data-draft-close-action="discard">${scenarioT("scenario.draft.close.discard", "不保留")}</button>
                            <button type="button" class="btn btn-secondary" data-draft-close-action="cancel">${scenarioT("scenario.draft.close.cancel", "取消")}</button>
                        </div>
                    </div>
                </div>`;
            document.body.appendChild(modal);
            const instance = new bootstrap.Modal(modal, { backdrop: "static" });
            let settled = false;
            const finish = (action: "save" | "discard" | "cancel") => {
                if (settled) return;
                settled = true;
                instance.hide();
                resolve(action);
            };
            modal.querySelectorAll<HTMLElement>("[data-draft-close-action]").forEach((button) => {
                button.addEventListener("click", () => finish((button.dataset.draftCloseAction || "cancel") as "save" | "discard" | "cancel"));
            });
            modal.addEventListener("hidden.bs.modal", () => {
                modal.remove();
                if (!settled) resolve("cancel");
            });
            instance.show();
        });
    }

    previewScenario(scenario: Scenario, knowledge?: { vector_count?: number; path?: string; backend?: string }): void {
        const modules = normalizeScenarioModules(scenario);
        const previewContent = window.TrpgTemplates.render("scenario-preview-content", {
            title: scenario.title,
            publicId: scenario.public_id || String(scenario.id),
            scenarioVersion: scenario.scenario_version || "1.0.0",
            author: scenario.author,
            playerCount: scenario.playerCount,
            vectorCount: knowledge?.vector_count ?? 0,
            vectorBackend: knowledge?.backend || "unknown",
            notes: scenario.notes || scenarioT("scenario.preview.none", "无"),
            modulesHtml: renderPreviewModules(modules),
        });

        const modal = document.createElement("div");
        modal.className = "modal fade";
        modal.id = "previewModal";
        modal.tabIndex = -1;
        modal.innerHTML = window.TrpgTemplates.render("scenario-preview-modal", { previewContent });

        document.body.appendChild(modal);
        window.TrpgI18n?.apply(modal);
        new bootstrap.Modal(modal).show();
        modal.addEventListener("hidden.bs.modal", () => modal.remove());
    }

    private async openKnowledgeEditor(scenarioId: number): Promise<void> {
        let sections: KnowledgeSectionInfo[];
        try {
            const response = await TrpgApi.requestWithResponse<ApiResponse<KnowledgeSectionInfo[]>>(`/api/scripts/${scenarioId}/knowledge`);
            if (!response.response.ok || !response.data.success || !Array.isArray(response.data.data)) {
                throw new Error(response.data.message || "加载知识块失败");
            }
            sections = response.data.data;
        } catch (error) {
            this.showMessage(scenarioViewErrorMessage(error), true);
            return;
        }

        const modal = document.createElement("div");
        modal.className = "modal fade";
        modal.id = "scenarioKnowledgeModal";
        modal.tabIndex = -1;
        modal.innerHTML = `
            <div class="modal-dialog modal-xl modal-dialog-scrollable">
                <div class="modal-content">
                    <div class="modal-header">
                        <h5 class="modal-title">知识块（世界书）</h5>
                        <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="关闭"></button>
                    </div>
                    <div class="modal-body">
                        <p class="text-muted small">触发词命中即直接激活该章节（不再依赖语义相似度）；常驻条目每轮注入；archived 章节不参与检索。</p>
                        <div class="scenario-knowledge-list">
                            ${sections.length ? sections.map(renderKnowledgeSection).join("") : '<p class="text-muted">该剧本暂无知识块，请先发布或导入剧本。</p>'}
                        </div>
                    </div>
                    <div class="modal-footer">
                        <button type="button" class="btn btn-secondary" data-bs-dismiss="modal">关闭</button>
                    </div>
                </div>
            </div>`;

        document.body.appendChild(modal);
        window.TrpgI18n?.apply(modal);
        const instance = new bootstrap.Modal(modal);
        modal.addEventListener("click", (event) => {
            const button = (event.target as HTMLElement).closest<HTMLButtonElement>("[data-save-knowledge]");
            if (button) void this.saveKnowledgeSection(scenarioId, button);
        });
        modal.addEventListener("hidden.bs.modal", () => modal.remove());
        instance.show();
    }

    private async saveKnowledgeSection(scenarioId: number, button: HTMLButtonElement): Promise<void> {
        const item = button.closest<HTMLElement>("[data-section-key]");
        if (!item) return;
        const sectionKey = item.dataset.sectionKey || "";
        const fields: Record<string, unknown> = {};
        item.querySelectorAll<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>("[data-field]").forEach((field) => {
            const name = field.dataset.field;
            if (!name) return;
            if (field instanceof HTMLInputElement && field.type === "checkbox") fields[name] = field.checked;
            else fields[name] = field.value;
        });
        button.disabled = true;
        try {
            const response = await TrpgApi.requestWithResponse<ApiResponse<KnowledgeSectionInfo[]>>(`/api/scripts/${scenarioId}/knowledge`, {
                method: "PUT",
                body: { sectionKey, fields },
            });
            if (!response.response.ok || !response.data.success) throw new Error(response.data.message || "保存失败");
            this.showMessage("世界书字段已保存");
        } catch (error) {
            this.showMessage(scenarioViewErrorMessage(error), true);
        } finally {
            button.disabled = false;
        }
    }

    /**
     * 剧本导入弹窗：规则集与导入类型在**同一个**对话框里选，选完再弹文件选择框。
     *
     * 形态对齐角色卡导入弹窗（标题 + 说明 + 两列下拉 + 「选择文件」+ 可选类型提示）：
     * 以前是「先选导入方式 → 再弹规则集」两个弹窗，选素材包 / 剧本包时要连点两次，
     * 而文档导入干脆没有规则集可填。现在一次问清，返回 `{kind, ruleset}` 交给控制器
     * 分发——弹窗只负责「问清楚」，三条底层流程（文档 / 剧本包 / 素材包）一字未改。
     *
     * 规则集清单由调用方注入（`loadRulesets`），视图不直接认识该端点。不可用的规则集
     * **照样列出**并在标签上标注「暂不支持」，选中后禁用「选择文件」，与角色卡导入
     * 同一口径：不给用户能用的错觉。
     *
     * 取消返回 `null`（调用方因此不弹文件框、什么都不发生）；FVTT 世界包仍由插件弹层
     * 自己处理，所以给它一个次级按钮而不是下拉项。
     */
    openScenarioImportDialog(loadRulesets: () => Promise<ScenarioImportRuleset[]>): Promise<ScenarioImportDialogSelection | null> {
        return new Promise((resolve) => {
            const modal = document.createElement("div");
            modal.className = "modal fade";
            modal.innerHTML = `<div class="modal-dialog modal-dialog-centered modal-lg"><div class="modal-content">
                <div class="modal-header">
                    <h5 class="modal-title">${scenarioEscapeHtml(scenarioT("scenario.import.title", "导入剧本"))}</h5>
                    <button type="button" class="btn-close" data-import-dialog-action="cancel"></button>
                </div>
                <div class="modal-body">
                    <p class="text-muted small">${scenarioEscapeHtml(scenarioT("scenario.import.hint", "选择要导入的内容，共三种：剧本文档 / 剧本包 / 素材包。"))}</p>
                    <div class="alert alert-warning" data-import-error hidden></div>
                    <div class="alert alert-secondary" data-import-unavailable hidden></div>
                    <div class="row g-3 mb-3">
                        <div class="col-md-6">
                            <label class="form-label" for="scenarioImportRulesetSelect">${scenarioEscapeHtml(scenarioT("scenario.import.ruleset", "规则集"))}</label>
                            <select class="form-select" id="scenarioImportRulesetSelect" data-import-ruleset disabled></select>
                        </div>
                        <div class="col-md-6">
                            <label class="form-label" for="scenarioImportKindSelect">${scenarioEscapeHtml(scenarioT("scenario.import.kind", "导入类型"))}</label>
                            <select class="form-select" id="scenarioImportKindSelect" data-import-kind>
                                <option value="document">${scenarioEscapeHtml(scenarioT("scenario.import.kind.document", "剧本文档"))}</option>
                                <option value="bundle">${scenarioEscapeHtml(scenarioT("scenario.import.kind.bundle", "剧本包（.veil-scenario.zip / .json）"))}</option>
                                <option value="archive">${scenarioEscapeHtml(scenarioT("scenario.import.kind.archive", "素材包（.zip / .7z）"))}</option>
                            </select>
                        </div>
                    </div>
                    <div class="mb-3">
                        <button type="button" class="btn btn-primary" data-import-dialog-action="file" disabled>
                            <i class="fa fa-file-import" aria-hidden="true"></i> <span>${scenarioEscapeHtml(scenarioT("scenario.import.pick_file", "选择文件"))}</span>
                        </button>
                        <div class="form-text" data-import-accept-hint></div>
                    </div>
                </div>
                <div class="modal-footer">
                    <button class="btn btn-secondary" data-import-dialog-action="cancel">${scenarioEscapeHtml(scenarioT("scenario.import.meta.cancel", "取消"))}</button>
                    <button class="btn btn-outline-primary" data-import-dialog-action="world">导入世界包</button>
                </div>
            </div></div>`;
            document.body.appendChild(modal);
            const instance = new bootstrap.Modal(modal, { backdrop: "static" });
            const rulesetSelect = modal.querySelector<HTMLSelectElement>("[data-import-ruleset]");
            const kindSelect = modal.querySelector<HTMLSelectElement>("[data-import-kind]");
            const fileButton = modal.querySelector<HTMLButtonElement>('[data-import-dialog-action="file"]');
            const hintEl = modal.querySelector<HTMLElement>("[data-import-accept-hint]");
            const errorBox = modal.querySelector<HTMLElement>("[data-import-error]");
            const unavailableBox = modal.querySelector<HTMLElement>("[data-import-unavailable]");
            let entries: ScenarioImportRuleset[] = [];
            let settled = false;
            const finish = (selection: ScenarioImportDialogSelection | null) => {
                if (settled) return;
                settled = true;
                instance.hide();
                resolve(selection);
            };
            const currentKind = (): ScenarioImportKind => ((kindSelect?.value || "document") as ScenarioImportKind);
            const selectedRuleset = (): ScenarioImportRuleset | undefined =>
                entries.find((entry) => entry.id === (rulesetSelect?.value || ""));
            /** 规则集不可用时的原因；可用（或还没加载出来）返回空串。 */
            const unavailableReason = (): string => selectedRuleset()?.available === false
                ? scenarioT("scenario.import.unavailable", "该规则集的剧本导入暂不支持，换一个规则集再试。")
                : "";
            /** 类型 / 规则集任一变化都重算提示与按钮可用性，避免出现「能点但导不进来」。 */
            const syncUi = (): void => {
                const accept = SCENARIO_IMPORT_FILE_INPUTS[currentKind()].accept;
                const reason = unavailableReason();
                if (unavailableBox) {
                    unavailableBox.hidden = !reason;
                    unavailableBox.textContent = reason;
                }
                if (hintEl) {
                    hintEl.textContent = scenarioT("scenario.import.accept_hint", "可选文件类型：{types}", {
                        types: accept.split(",").join(" / "),
                    });
                }
                if (fileButton) fileButton.disabled = !entries.length || !rulesetSelect?.value || Boolean(reason);
            };
            fileButton?.addEventListener("click", () => {
                const reason = unavailableReason();
                if (reason) {
                    this.showMessage(reason, true);
                    return;
                }
                if (!rulesetSelect?.value) {
                    this.showMessage("服务端没有可用的规则集，无法导入剧本", true);
                    return;
                }
                // 交给控制器按 kind 分发；文件框由控制器在前置检查（草稿冲突等）之后再弹。
                finish({ kind: currentKind(), ruleset: rulesetSelect.value });
            });
            kindSelect?.addEventListener("change", syncUi);
            modal.querySelectorAll<HTMLElement>("[data-import-dialog-action]").forEach((button) => {
                const action = button.dataset.importDialogAction;
                button.addEventListener("click", () => {
                    if (action === "world") finish({ kind: "world", ruleset: "" });
                    else if (action === "cancel") finish(null);
                });
            });
            modal.addEventListener("hidden.bs.modal", () => {
                modal.remove();
                if (!settled) resolve(null);
            });
            void loadRulesets()
                .then((loaded) => {
                    entries = loaded;
                    if (errorBox) errorBox.hidden = true;
                    if (!entries.length) {
                        if (errorBox) {
                            errorBox.hidden = false;
                            errorBox.textContent = "服务端没有可用的规则集，无法导入剧本。请先在管理端的规则书设置里启用一套规则集。";
                        }
                        syncUi();
                        return;
                    }
                    if (rulesetSelect) {
                        // 不可用的规则集仍然列出，只在标签上标注「暂不支持」（与角色卡导入一致）。
                        const unavailableTag = scenarioT("scenario.import.unavailable_tag", "暂不支持");
                        rulesetSelect.innerHTML = entries
                            .map((entry) => {
                                const label = entry.available ? entry.label : `${entry.label}（${unavailableTag}）`;
                                return `<option value="${scenarioEscapeHtml(entry.id)}">${scenarioEscapeHtml(label)}</option>`;
                            })
                            .join("");
                        // 默认停在第一套可用的规则集：不预选也不该让用户先手选一次才能点按钮。
                        const preferred = entries.find((entry) => entry.available) || entries[0];
                        if (preferred) rulesetSelect.value = preferred.id;
                        rulesetSelect.disabled = false;
                        rulesetSelect.addEventListener("change", syncUi);
                    }
                    syncUi();
                })
                .catch((error: unknown) => {
                    if (!errorBox) return;
                    errorBox.hidden = false;
                    errorBox.textContent = `无法读取可用的规则集：${scenarioViewErrorMessage(error)}`;
                });
            instance.show();
        });
    }

    /**
     * 按导入类型打开对应的隐藏文件选择框。
     *
     * accept 跟着类型走，避免文件框里出现导不进来的文件；隐藏 input 本身仍留在
     * 页面片段里（`importScenarioDocumentFile` / `importScenarioFile` /
     * `importScenarioArchiveFile`），三个 change 监听各走各的既有流程。
     */
    openScenarioImportFilePicker(kind: ScenarioImportKind): boolean {
        const target = SCENARIO_IMPORT_FILE_INPUTS[kind];
        const element = document.getElementById(target.inputId);
        if (!(element instanceof HTMLInputElement)) {
            this.showMessage("找不到文件选择控件", true);
            return false;
        }
        element.accept = target.accept;
        element.value = "";
        element.click();
        return true;
    }

    /**
     * 素材包主剧本文档选择。
     *
     * 后端只要回了 `needsMain`，就一定走这里——哪怕包里只有一份候选：解压只是猜，
     * 「这份 PDF 就是要导入的剧本」必须由用户点头，否则单候选的包会绕过确认直接开跑，
     * 用户看到任务行写着「请选择主剧本文档」却根本没有弹窗。多候选（正文 + 附录、或
     * 作者另附的「简化版」）默认停在体积最大的那份只是「通常如此」的排序，随时可改。
     * 返回所选相对路径，取消返回 `null`。
     */
    showArchiveMainPicker(candidates: Array<{ path: string; name: string; size: number }>): Promise<string | null> {
        return new Promise((resolve) => {
            const sizeText = (value: number) => (value >= 1024 * 1024
                ? `${(value / 1024 / 1024).toFixed(1)} MB`
                : `${Math.max(1, Math.round(value / 1024))} KB`);
            const intro = candidates.length > 1
                ? `素材包里有 ${candidates.length} 份文档。<b>主剧本</b>会被解析成知识库与图谱，其余文档按类型归到补充材料，稍后还能调整。`
                : "素材包里只找到这一份文档。<b>主剧本</b>会被解析成知识库与图谱，确认后继续导入。";
            const modal = document.createElement("div");
            modal.className = "modal fade";
            modal.innerHTML = `<div class="modal-dialog modal-dialog-centered modal-dialog-scrollable"><div class="modal-content"><div class="modal-header"><h5 class="modal-title">${candidates.length > 1 ? "选择主剧本文档" : "确认主剧本文档"}</h5></div><div class="modal-body">
                <p class="mb-2">${intro}</p>
                <div class="list-group">${candidates.map((item, index) => `<label class="list-group-item d-flex align-items-center gap-2">
                    <input class="form-check-input mt-0" type="radio" name="scenarioArchiveMain" value="${scenarioEscapeHtml(item.path)}"${index === 0 ? " checked" : ""}>
                    <span class="text-truncate flex-grow-1" title="${scenarioEscapeHtml(item.path)}">${scenarioEscapeHtml(item.path)}</span>
                    <span class="text-muted small text-nowrap">${sizeText(item.size)}</span>
                </label>`).join("")}</div>
            </div><div class="modal-footer">
                <button class="btn btn-secondary" data-archive-main-action="cancel">取消</button>
                <button class="btn btn-primary" data-archive-main-action="confirm">用这份做剧本</button>
            </div></div></div>`;
            document.body.appendChild(modal);
            const instance = new bootstrap.Modal(modal, { backdrop: "static" });
            let settled = false;
            const finish = (value: string | null) => { if (settled) return; settled = true; instance.hide(); resolve(value); };
            const picked = () => modal.querySelector<HTMLInputElement>('input[name="scenarioArchiveMain"]:checked')?.value || "";
            modal.querySelector<HTMLElement>('[data-archive-main-action="confirm"]')?.addEventListener("click", () => finish(picked() || null));
            modal.querySelector<HTMLElement>('[data-archive-main-action="cancel"]')?.addEventListener("click", () => finish(null));
            modal.addEventListener("hidden.bs.modal", () => { modal.remove(); if (!settled) resolve(null); });
            instance.show();
        });
    }

    /**
     * 素材包补充材料清单：**默认全选**，逐份可取消勾选或改成「给 KP」。
     *
     * 归类与默认角色由后端按扩展名推断（图片 → 图片材料、xlsx → 预设人物卡、md/txt/csv/json
     * → 文本、其它 → 记一条 warning），这里只让用户覆盖。识图开关与单文档导入共用同一个
     * 复选框语义：不勾 = 启用识图。
     */
    showArchiveSupplementPicker(files: ScenarioArchiveFile[]): Promise<ScenarioArchiveSupplementSelection> {
        return new Promise((resolve) => {
            const kindLabel: Record<ScenarioArchiveFile["kind"], string> = {
                image: "图片",
                character_card: "预设人物卡",
                text: "文本",
                document: "文档",
                other: "其它（会记为警告）",
            };
            const sizeText = (value: number) => (value >= 1024 * 1024
                ? `${(value / 1024 / 1024).toFixed(1)} MB`
                : `${Math.max(1, Math.round(value / 1024))} KB`);
            const entries = files.map((file) => ({ ...file, include: true, role: file.role }));
            const modal = document.createElement("div");
            modal.className = "modal fade";
            modal.innerHTML = `<div class="modal-dialog modal-dialog-centered modal-dialog-scrollable modal-lg"><div class="modal-content"><div class="modal-header"><h5 class="modal-title">素材包里的其它文件</h5></div><div class="modal-body">
                <p class="mb-2">主剧本之外的 ${entries.length} 份文件默认都会作为<b>补充材料</b>导入。取消勾选即忽略该文件；「给 KP」的材料只 KP 可见，「给玩家」的会变成 handout 与线索触发器。</p>
                <div data-archive-file-list></div>
                <div class="form-check mt-3"><input class="form-check-input" type="checkbox" id="scenarioArchiveVisionOff" data-archive-vision-off><label class="form-check-label" for="scenarioArchiveVisionOff">本次导入不启用识图（更快、更省 token）</label></div>
                <p class="scenario-import-meta-hint">默认会把线索图 / 地图交给视觉模型写一段内容概述；勾选后图片只做 OCR。</p>
                <p class="scenario-import-meta-hint" data-archive-empty hidden>这个包里没有其它文件，直接继续即可。</p>
            </div><div class="modal-footer">
                <button class="btn btn-secondary" data-archive-file-action="cancel">取消</button>
                <button class="btn btn-primary" data-archive-file-action="confirm">开始导入</button>
            </div></div></div>`;
            document.body.appendChild(modal);
            const instance = new bootstrap.Modal(modal, { backdrop: "static" });
            const listEl = modal.querySelector<HTMLElement>("[data-archive-file-list]");
            if (!listEl) throw new Error("missing archive file list container");
            const emptyEl = modal.querySelector<HTMLElement>("[data-archive-empty]");
            const visionOffEl = modal.querySelector<HTMLInputElement>("[data-archive-vision-off]");
            let settled = false;
            const renderRows = () => {
                listEl.innerHTML = entries.map((entry, index) => `<div class="d-flex align-items-center gap-2 mb-2" data-archive-index="${index}">
                    <input class="form-check-input mt-0" type="checkbox" data-archive-include${entry.include ? " checked" : ""}>
                    <span class="text-truncate flex-grow-1" title="${scenarioEscapeHtml(entry.path)}">${scenarioEscapeHtml(entry.path)}</span>
                    <span class="badge text-bg-light text-nowrap">${scenarioEscapeHtml(kindLabel[entry.kind] || "其它")}</span>
                    <span class="text-muted small text-nowrap">${sizeText(entry.size)}</span>
                    <div class="btn-group btn-group-sm" role="group">
                        <button type="button" class="btn ${entry.role === "kp" ? "btn-primary" : "btn-outline-secondary"}" data-archive-role="kp"${entry.include ? "" : " disabled"}>给 KP</button>
                        <button type="button" class="btn ${entry.role === "player" ? "btn-primary" : "btn-outline-secondary"}" data-archive-role="player"${entry.include ? "" : " disabled"}>给玩家</button>
                    </div>
                </div>`).join("");
                if (emptyEl) emptyEl.hidden = entries.length > 0;
            };
            const finish = (value: ScenarioArchiveSupplementSelection) => { if (settled) return; settled = true; instance.hide(); resolve(value); };
            listEl.addEventListener("click", (event) => {
                const target = event.target as HTMLElement;
                const row = target.closest<HTMLElement>("[data-archive-index]");
                if (!row) return;
                const entry = entries[Number.parseInt(row.dataset.archiveIndex || "", 10)];
                if (!entry) return;
                const roleButton = target.closest<HTMLButtonElement>("[data-archive-role]");
                if (roleButton) {
                    entry.role = roleButton.dataset.archiveRole === "kp" ? "kp" : "player";
                    renderRows();
                    return;
                }
                if (target instanceof HTMLInputElement && target.hasAttribute("data-archive-include")) {
                    entry.include = target.checked;
                    renderRows();
                }
            });
            modal.querySelector<HTMLElement>('[data-archive-file-action="confirm"]')?.addEventListener("click", () => {
                const chosen = entries.filter((entry) => entry.include);
                finish({
                    supplements: chosen.map((entry) => entry.path),
                    roles: chosen.map((entry) => entry.role),
                    vision: !visionOffEl?.checked,
                });
            });
            modal.querySelector<HTMLElement>('[data-archive-file-action="cancel"]')?.addEventListener("click", () => finish("cancel"));
            modal.addEventListener("hidden.bs.modal", () => { modal.remove(); if (!settled) resolve("cancel"); });
            renderRows();
            instance.show();
        });
    }

    /**
     * 补问一次规则集：只服务「导入类型选了文档、实际挑的是 .zip / .json」的兜底路径。
     *
     * 正常入口（{@link ScenarioView.openScenarioImportDialog}）已经把规则集与类型一起
     * 问过了；只有从编辑器里的「替换文档」按钮直接挑到剧本包时，规则集才是空的，
     * 才需要这一步——不补问的话这个包会悄悄落到站点默认规则集，导完才发现房间跑
     * 不起来。
     *
     * 规则集清单由调用方注入（`loadRulesets`），弹窗只负责渲染与选择——接口访问留在
     * model 里，视图不直接认识这个端点。返回 `null` 表示用户取消（调用方不要再弹
     * 文件选择框）。
     */
    showBundleImportRulesetChoice(loadRulesets: () => Promise<ScenarioImportRuleset[]>): Promise<ScenarioBundleImportSelection | null> {
        const title = "导入剧本包";
        const intro = "先选这个剧本包使用的<b>规则集</b>，再选剧本包文件。导入后开房时，房间按它挑规则书插件，角色卡、检定与战斗都跟着它走。";
        const pickLabel = "选择剧本包文件";
        const readyHint = "剧本包里已经声明了规则集：与这里选择不一致时会被拒绝导入，并告诉你包里是什么。";
        const emptyError = "服务端没有可用的规则集，无法导入剧本包。";
        return new Promise((resolve) => {
            const modal = document.createElement("div");
            modal.className = "modal fade";
            modal.innerHTML = `<div class="modal-dialog modal-dialog-centered"><div class="modal-content"><div class="modal-header">
                <h5 class="modal-title">${scenarioEscapeHtml(title)}</h5>
                <button type="button" class="btn-close" data-bs-dismiss="modal"></button>
            </div><div class="modal-body">
                <p class="mb-2">${intro}</p>
                <div class="alert alert-warning" data-bundle-ruleset-error hidden></div>
                <label class="form-label" for="scenarioBundleImportRuleset">规则集</label>
                <select class="form-select" id="scenarioBundleImportRuleset" data-bundle-ruleset disabled></select>
                <p class="scenario-import-meta-hint mt-2 mb-0" data-bundle-ruleset-hint>正在读取可用的规则集…</p>
            </div><div class="modal-footer">
                <button class="btn btn-secondary" data-bundle-action="cancel">取消</button>
                <button class="btn btn-primary" data-bundle-action="pick" disabled>${scenarioEscapeHtml(pickLabel)}</button>
            </div></div></div>`;
            document.body.appendChild(modal);
            const instance = new bootstrap.Modal(modal, { backdrop: "static" });
            let settled = false;
            const select = modal.querySelector<HTMLSelectElement>("[data-bundle-ruleset]");
            const hint = modal.querySelector<HTMLElement>("[data-bundle-ruleset-hint]");
            const errorBox = modal.querySelector<HTMLElement>("[data-bundle-ruleset-error]");
            const pickButton = modal.querySelector<HTMLButtonElement>('[data-bundle-action="pick"]');
            const finish = (selection: ScenarioBundleImportSelection | null) => {
                if (settled) return;
                settled = true;
                instance.hide();
                resolve(selection);
            };
            const showError = (message: string) => {
                if (!errorBox) return;
                errorBox.hidden = false;
                errorBox.textContent = message;
            };
            modal.querySelectorAll<HTMLElement>("[data-bundle-action]").forEach((button) => {
                button.addEventListener("click", () => finish(button.dataset.bundleAction === "pick" ? { ruleset: select?.value || "" } : null));
            });
            modal.addEventListener("hidden.bs.modal", () => { modal.remove(); if (!settled) resolve(null); });
            void loadRulesets()
                .then((loaded) => {
                    const items = loaded.filter((entry) => entry && entry.id && entry.available !== false);
                    if (!items.length) {
                        showError(emptyError);
                        if (hint) hint.textContent = "请先在管理端的规则书设置里启用一套规则集。";
                        return;
                    }
                    if (errorBox) errorBox.hidden = true;
                    if (select) {
                        select.innerHTML = items
                            .map((entry) => `<option value="${scenarioEscapeHtml(entry.id)}">${scenarioEscapeHtml(entry.label || entry.id)}</option>`)
                            .join("");
                        select.disabled = false;
                    }
                    if (pickButton) pickButton.disabled = false;
                    if (hint) hint.textContent = readyHint;
                })
                .catch((error: unknown) => {
                    showError(`无法读取可用的规则集：${scenarioViewErrorMessage(error)}`);
                    if (hint) hint.textContent = "网络或服务异常时可稍后重试。";
                });
            instance.show();
        });
    }

    /**
     * 补充材料弹窗：主剧本之外再挂几份笔记 / 时间线 / 标注地图 / 玩家 handout。
     *
     * 返回 `"skip"` 表示不传补充材料（与旧流程完全一致），`"cancel"` 表示中止整条导入；
     * 点「开始导入」时返回文件列表与逐份角色。角色默认值按与后端
     * `infer_supplement_role` 相同的规则在前端先推断一遍，用户可逐行改。
     *
     * `vision` 是本次导入是否启用识图（图片交给视觉模型写概述）：默认 true，
     * 勾了「本次导入不启用识图」时为 false，后端据此连一次视觉请求都不发。
     */
    showSupplementPicker(mainFile: File): Promise<ScenarioSupplementSelection> {
        return new Promise((resolve) => {
            const entries: Array<{ file: File; role: ScenarioSupplementRole }> = [];
            const modal = document.createElement("div");
            modal.className = "modal fade";
            modal.innerHTML = `<div class="modal-dialog modal-dialog-centered modal-dialog-scrollable"><div class="modal-content"><div class="modal-header"><h5 class="modal-title">补充材料（可选）</h5></div><div class="modal-body">
                <p class="mb-2"><b>主剧本文档</b>：<span class="text-muted" data-supplement-main>${scenarioEscapeHtml(mainFile.name)}</span></p>
                <p class="scenario-import-meta-hint">剧本之外的笔记、时间线、标注地图、玩家 handout 都可以一起传。标注错了会导致剧透，请确认每一份是给谁看的。</p>
                <p class="scenario-import-meta-hint">支持 txt / md / csv / json / doc / docx / pdf 与图片（png / jpg / webp / bmp / gif），最多 ${SCENARIO_SUPPLEMENT_MAX_FILES} 份、单份 ${SCENARIO_SUPPLEMENT_MAX_BYTES / 1024 / 1024} MB、合计 ${SCENARIO_SUPPLEMENT_TOTAL_BYTES / 1024 / 1024} MB。</p>
                <input type="file" class="form-control" multiple data-supplement-input>
                <div class="text-danger mt-2" data-supplement-error hidden></div>
                <div class="mt-3" data-supplement-list></div>
                <p class="scenario-import-meta-hint" data-supplement-empty>还没有选择补充材料，直接点「开始导入」即等同跳过。</p>
                <div class="form-check mt-3">
                    <input class="form-check-input" type="checkbox" id="scenarioImportVisionOff" data-supplement-vision-off>
                    <label class="form-check-label" for="scenarioImportVisionOff">本次导入不启用识图（更快、更省 token）</label>
                </div>
                <p class="scenario-import-meta-hint">默认会把线索图 / 地图交给视觉模型写一段内容概述，让 KP 知道这张图画的是什么；勾选后本次导入只做 OCR。</p>
            </div><div class="modal-footer">
                <button class="btn btn-secondary" data-supplement-action="cancel">取消</button>
                <button class="btn btn-outline-secondary" data-supplement-action="skip">跳过</button>
                <button class="btn btn-primary" data-supplement-action="start">开始导入</button>
            </div></div></div>`;
            document.body.appendChild(modal);
            const instance = new bootstrap.Modal(modal, { backdrop: "static" });
            let settled = false;
            const errorEl = modal.querySelector<HTMLElement>("[data-supplement-error]");
            const listEl = modal.querySelector<HTMLElement>("[data-supplement-list]");
            if (!listEl) throw new Error("missing supplement list container");
            const emptyEl = modal.querySelector<HTMLElement>("[data-supplement-empty]");
            const inputEl = modal.querySelector<HTMLInputElement>("[data-supplement-input]");
            const showError = (message: string) => {
                if (!errorEl) return;
                errorEl.hidden = !message;
                errorEl.textContent = message;
            };
            const totalBytes = () => entries.reduce((sum, entry) => sum + entry.file.size, 0);
            const renderRows = () => {
                listEl.innerHTML = entries.map((entry, index) => `<div class="d-flex align-items-center gap-2 mb-2" data-supplement-index="${index}">
                    <span class="text-truncate flex-grow-1" title="${scenarioEscapeHtml(entry.file.name)}">${scenarioEscapeHtml(entry.file.name)}</span>
                    <div class="btn-group btn-group-sm" role="group">
                        <button type="button" class="btn ${entry.role === "kp" ? "btn-primary" : "btn-outline-secondary"}" data-supplement-role="kp">给 KP</button>
                        <button type="button" class="btn ${entry.role === "player" ? "btn-primary" : "btn-outline-secondary"}" data-supplement-role="player">给玩家</button>
                    </div>
                    <button type="button" class="btn btn-sm btn-outline-danger" data-supplement-remove>移除</button>
                </div>`).join("");
                if (emptyEl) emptyEl.hidden = entries.length > 0;
            };
            // 识图开关：复选框默认不勾 = 启用识图；勾了就是「本次导入不启用」。
            const visionOffEl = modal.querySelector<HTMLInputElement>("[data-supplement-vision-off]");
            const visionEnabled = () => !visionOffEl?.checked;
            const finish = (value: ScenarioSupplementSelection) => {
                if (settled) return;
                settled = true;
                instance.hide();
                resolve(value);
            };
            // 选文件：逐份追加并按文件名推断角色，同时按后端同一套上限提前拦一次，
            // 免得用户传完几百 MB 才收到 400。
            inputEl?.addEventListener("change", () => {
                const picked = Array.from(inputEl.files || []);
                inputEl.value = "";
                showError("");
                const rejected: string[] = [];
                for (const file of picked) {
                    if (!file.name) continue;
                    if (entries.some((entry) => entry.file.name === file.name && entry.file.size === file.size)) continue;
                    if (entries.length >= SCENARIO_SUPPLEMENT_MAX_FILES) {
                        rejected.push(`补充材料最多 ${SCENARIO_SUPPLEMENT_MAX_FILES} 份，「${file.name}」未加入`);
                        continue;
                    }
                    if (file.size > SCENARIO_SUPPLEMENT_MAX_BYTES) {
                        rejected.push(`「${file.name}」超过 ${SCENARIO_SUPPLEMENT_MAX_BYTES / 1024 / 1024} MB，未加入`);
                        continue;
                    }
                    if (totalBytes() + file.size > SCENARIO_SUPPLEMENT_TOTAL_BYTES) {
                        rejected.push(`补充材料总大小不能超过 ${SCENARIO_SUPPLEMENT_TOTAL_BYTES / 1024 / 1024} MB，「${file.name}」未加入`);
                        continue;
                    }
                    entries.push({ file, role: scenarioSupplementRoleFromName(file.name) });
                }
                renderRows();
                if (rejected.length) showError(rejected.join("；"));
            });
            // 行内操作：切换可见对象 / 移除该份材料（用事件委托，重渲染后仍然有效）。
            listEl.addEventListener("click", (event) => {
                const target = event.target as HTMLElement;
                const row = target.closest<HTMLElement>("[data-supplement-index]");
                if (!row) return;
                const index = Number.parseInt(row.dataset.supplementIndex || "", 10);
                const entry = entries[index];
                if (!entry) return;
                const roleButton = target.closest<HTMLButtonElement>("[data-supplement-role]");
                if (roleButton) {
                    entry.role = roleButton.dataset.supplementRole === "kp" ? "kp" : "player";
                    renderRows();
                    return;
                }
                if (target.closest<HTMLElement>("[data-supplement-remove]")) {
                    entries.splice(index, 1);
                    renderRows();
                }
            });
            modal.querySelectorAll<HTMLElement>("[data-supplement-action]").forEach((button) => button.addEventListener("click", () => {
                const action = button.dataset.supplementAction;
                // 没选文件时「开始导入」与「跳过」完全等价：不往请求里加任何补充材料字段。
                if (action === "cancel") finish("cancel");
                else if (action === "skip" || entries.length === 0) finish("skip");
                else finish({ files: entries.map((entry) => entry.file), roles: entries.map((entry) => entry.role), vision: visionEnabled() });
            }));
            modal.addEventListener("hidden.bs.modal", () => { modal.remove(); if (!settled) resolve("cancel"); });
            renderRows();
            instance.show();
        });
    }

    showImportChoice(): Promise<"edit" | "direct" | "ai" | "cancel"> {
        return new Promise((resolve) => {
            const modal = document.createElement("div");
            modal.className = "modal fade";
            modal.innerHTML = `<div class="modal-dialog modal-dialog-centered"><div class="modal-content"><div class="modal-header"><h5 class="modal-title">选择导入模式</h5></div><div class="modal-body">请选择处理方式：<br><b>AI 全链路</b> 会通读全文、剔除作者吐槽等无关内容、按语义划分模块，并同时生成世界书与完整图谱；<br><b>直接导入</b> 只按标题分块并向量化，同时生成地点骨架图谱（不含 NPC/物品关系）；<br><b>审核草稿</b> 生成可编辑的场景卡草稿供检查。</div><div class="modal-footer"><button class="btn btn-secondary" data-import-choice="cancel">取消</button><button class="btn btn-outline-primary" data-import-choice="edit">生成审核草稿</button><button class="btn btn-outline-secondary" data-import-choice="direct">直接导入</button><button class="btn btn-primary" data-import-choice="ai">AI 全链路导入</button></div></div></div>`;
            document.body.appendChild(modal);
            const instance = new bootstrap.Modal(modal, { backdrop: "static" });
            let settled = false;
            const finish = (choice: "edit" | "direct" | "ai" | "cancel") => { if (settled) return; settled = true; instance.hide(); resolve(choice); };
            modal.querySelectorAll<HTMLElement>("[data-import-choice]").forEach((button) => button.addEventListener("click", () => finish((button.dataset.importChoice || "cancel") as "edit" | "direct" | "ai" | "cancel")));
            modal.addEventListener("hidden.bs.modal", () => { modal.remove(); if (!settled) resolve("cancel"); });
            instance.show();
        });
    }

    /** 直接导入前收集剧本基础信息；取消时返回 null。 */
    showDirectImportMetadata(defaults: { title: string; creator: string }): Promise<{ title: string; author: string; creator: string; playerCount: number; description: string; autoPublish: boolean } | null> {
        return new Promise((resolve) => {
            const modal = document.createElement("div");
            modal.className = "modal fade";
            modal.innerHTML = `<div class="modal-dialog modal-dialog-centered"><div class="modal-content"><div class="modal-header"><h5 class="modal-title">${scenarioT("scenario.import.meta.title", "填写剧本信息")}</h5></div><div class="modal-body">
                <div class="mb-3"><label class="form-label">${scenarioT("scenario.import.meta.name", "剧本名")}</label><input class="form-control" data-import-field="title" value="${scenarioEscapeHtml(defaults.title)}"></div>
                <div class="mb-3"><label class="form-label">${scenarioT("scenario.import.meta.author", "作者")}</label><input class="form-control" data-import-field="author" value=""></div>
                <div class="mb-3"><label class="form-label">${scenarioT("scenario.import.meta.creator", "创建者")}</label><input class="form-control" data-import-field="creator" value="${scenarioEscapeHtml(defaults.creator)}"></div>
                <div class="mb-3"><label class="form-label">${scenarioT("scenario.import.meta.players", "推荐人数")}</label><input type="number" min="1" class="form-control" data-import-field="playerCount" value="1"></div>
                <div class="mb-3"><label class="form-label">${scenarioT("scenario.import.meta.description", "简介")}</label><textarea class="form-control" rows="3" data-import-field="description"></textarea></div>
                <div class="form-check"><input class="form-check-input" type="checkbox" data-import-field="autoPublish" id="scenarioImportAutoPublish"><label class="form-check-label" for="scenarioImportAutoPublish">导入完成后自动发布（不勾选则先进入人工审核）</label></div>
                <p class="scenario-import-meta-hint">大型剧本可在导入过程中「转入后台」，你可以继续使用其它页面；完成后会在剧本页提示你。</p>
                <div class="text-danger" data-import-error hidden></div></div>
                <div class="modal-footer"><button class="btn btn-secondary" data-import-meta-action="cancel">${scenarioT("scenario.import.meta.cancel", "取消")}</button><button class="btn btn-primary" data-import-meta-action="confirm">${scenarioT("scenario.import.meta.confirm", "开始导入")}</button></div></div></div>`;
            document.body.appendChild(modal);
            const instance = new bootstrap.Modal(modal, { backdrop: "static" });
            let settled = false;
            const errorEl = modal.querySelector<HTMLElement>("[data-import-error]");
            const fieldValue = (name: string) => (modal.querySelector<HTMLInputElement | HTMLTextAreaElement>(`[data-import-field="${name}"]`)?.value || "").trim();
            const checked = (name: string) => Boolean(modal.querySelector<HTMLInputElement>(`[data-import-field="${name}"]`)?.checked);
            const finish = (value: { title: string; author: string; creator: string; playerCount: number; description: string; autoPublish: boolean } | null) => { if (settled) return; settled = true; instance.hide(); resolve(value); };
            modal.querySelector<HTMLElement>('[data-import-meta-action="confirm"]')?.addEventListener("click", () => {
                const title = fieldValue("title");
                const playerCount = Number.parseInt(fieldValue("playerCount") || "1", 10);
                if (!title || !Number.isFinite(playerCount) || playerCount < 1) {
                    if (errorEl) { errorEl.hidden = false; errorEl.textContent = scenarioT("scenario.import.meta.required", "请填写剧本名与有效的推荐人数"); }
                    return;
                }
                finish({ title, author: fieldValue("author"), creator: fieldValue("creator"), playerCount, description: fieldValue("description"), autoPublish: checked("autoPublish") });
            });
            modal.querySelector<HTMLElement>('[data-import-meta-action="cancel"]')?.addEventListener("click", () => finish(null));
            modal.addEventListener("hidden.bs.modal", () => { modal.remove(); if (!settled) resolve(null); });
            instance.show();
        });
    }

    /** 后台导入完成后的审核弹窗：确认基础信息后发布，取消则先留在后台任务列表。 */
    showImportReview(preview: ScenarioInput, job: ScenarioImportJob): Promise<{ title: string; author: string; playerCount: number; notes: string } | null> {
        return new Promise((resolve) => {
            const modules = Array.isArray(preview.modules) ? preview.modules : [];
            const summary = (preview as ScenarioInput & { narrative_summary?: Record<string, number> }).narrative_summary || {};
            const nodes = Number(summary.nodes || 0);
            const edges = Number(summary.edges || 0);
            // AI 阶段的降级提示（例如「N 批模块的资产节点未能补全」）要在这里让用户看到，
            // 而不是只留在导入日志里。
            const rawWarnings = (preview as ScenarioInput & { conversion?: { warnings?: unknown } }).conversion?.warnings;
            const warnings = (Array.isArray(rawWarnings) ? rawWarnings : [])
                .map((item) => String(item || "").trim())
                .filter(Boolean);
            const warningsHtml = warnings.length
                ? `<p class="scenario-import-meta-hint text-warning" data-review-warnings>${warnings.map((item) => scenarioEscapeHtml(item)).join("<br>")}</p>`
                : "";
            const modal = document.createElement("div");
            modal.className = "modal fade";
            modal.innerHTML = `<div class="modal-dialog modal-dialog-centered"><div class="modal-content"><div class="modal-header"><div><p class="scenario-import-kicker">IMPORT REVIEW</p><h5 class="modal-title">审核导入结果</h5></div></div><div class="modal-body">
                <p class="scenario-import-meta-hint">${scenarioEscapeHtml(job.source_filename || preview.title || "剧本文档")} 已完成分析：${modules.length} 个模块、${nodes} 个图谱节点、${edges} 条关系。确认基础信息后即可发布。</p>
                ${warningsHtml}
                <div class="mb-3"><label class="form-label">剧本名</label><input class="form-control" data-review-field="title" value="${scenarioEscapeHtml(preview.title || "")}"></div>
                <div class="mb-3"><label class="form-label">作者</label><input class="form-control" data-review-field="author" value="${scenarioEscapeHtml(preview.author || "")}"></div>
                <div class="mb-3"><label class="form-label">推荐人数</label><input type="number" min="1" class="form-control" data-review-field="playerCount" value="${Number(preview.playerCount || 1)}"></div>
                <div class="mb-3"><label class="form-label">简介</label><textarea class="form-control" rows="3" data-review-field="notes">${scenarioEscapeHtml(preview.notes || "")}</textarea></div>
                <div class="text-danger" data-review-error hidden></div></div>
                <div class="modal-footer"><button class="btn btn-secondary" data-review-action="cancel">稍后处理</button><button class="btn btn-primary" data-review-action="publish">发布剧本</button></div></div></div>`;
            document.body.appendChild(modal);
            const instance = new bootstrap.Modal(modal, { backdrop: "static" });
            let settled = false;
            const errorEl = modal.querySelector<HTMLElement>("[data-review-error]");
            const value = (name: string) => (modal.querySelector<HTMLInputElement | HTMLTextAreaElement>(`[data-review-field="${name}"]`)?.value || "").trim();
            const finish = (result: { title: string; author: string; playerCount: number; notes: string } | null) => { if (settled) return; settled = true; instance.hide(); resolve(result); };
            modal.querySelector<HTMLElement>('[data-review-action="publish"]')?.addEventListener("click", () => {
                const title = value("title");
                const playerCount = Number.parseInt(value("playerCount") || "1", 10);
                if (!title || !Number.isFinite(playerCount) || playerCount < 1) {
                    if (errorEl) { errorEl.hidden = false; errorEl.textContent = "请填写剧本名与有效的推荐人数"; }
                    return;
                }
                finish({ title, author: value("author"), playerCount, notes: value("notes") });
            });
            modal.querySelector<HTMLElement>('[data-review-action="cancel"]')?.addEventListener("click", () => finish(null));
            modal.addEventListener("hidden.bs.modal", () => { modal.remove(); if (!settled) resolve(null); });
            instance.show();
        });
    }

    private currentImportJobs: ScenarioImportJob[] = [];

    /** 剧本页顶部的后台导入任务徽标；没有任务时整块隐藏。 */
    renderImportJobs(jobs: ScenarioImportJob[]): void {
        this.currentImportJobs = jobs;
        const container = document.getElementById("scenarioImportJobs");
        if (!container) return;
        const visible = jobs.filter((job) => job.status !== "published").slice(0, 5);
        if (visible.length === 0) {
            container.hidden = true;
            container.innerHTML = "";
            return;
        }
        container.hidden = false;
        container.innerHTML = visible.map((job) => {
            const name = scenarioEscapeHtml(job.source_filename || job.metadata?.title || "剧本文档");
            // `needs_main` 的任务没在跑也不会自己推进：既不能按「进行中」渲染成 0% 进度条，
            // 也不能只给一个「查看进度」——点开必须能重新选主文档，放弃必须能删掉它。
            const awaitingMain = job.status === "needs_main";
            const running = !["done", "failed", "cancelled", "needs_main"].includes(job.status);
            const percent = Math.max(0, Math.min(100, Math.round(Number(job.progress || 0))));
            const message = String((job.stage_meta?.message as string) || this.describeImportStage(job.current_stage) || "");
            const stateText = job.status === "done"
                ? "导入完成，待审核发布"
                : awaitingMain
                    ? "待选择主文档（点「选择主文档」继续）"
                    : job.status === "failed"
                        ? `导入失败：${job.error || message}`
                        : job.status === "cancelled"
                            ? "已取消（可重试，已完成的阶段会复用）"
                            : `${message}（${percent}%）`;
            const actions = job.status === "done"
                ? `<button type="button" class="btn btn-sm btn-primary" data-import-job-action="open">审核并发布</button>`
                : awaitingMain
                    ? `<button type="button" class="btn btn-sm btn-primary" data-import-job-action="open">选择主文档</button>
                       <button type="button" class="btn btn-sm btn-outline-danger" data-import-job-action="abandon">放弃</button>`
                    : running
                        ? `<button type="button" class="btn btn-sm btn-outline-secondary" data-import-job-action="open">查看进度</button>`
                        : `<button type="button" class="btn btn-sm btn-outline-secondary" data-import-job-action="retry">重试</button>
                       <button type="button" class="btn btn-sm btn-outline-danger" data-import-job-action="abandon">放弃</button>`;
            return `<div class="scenario-import-job" data-import-job-id="${scenarioEscapeHtml(job.id)}" data-status="${scenarioEscapeHtml(job.status)}">
                <div class="scenario-import-job-main">
                    <strong class="scenario-import-job-title">${name}</strong>
                    <span class="scenario-import-job-state">${scenarioEscapeHtml(stateText)}</span>
                    ${running ? `<div class="scenario-import-job-bar"><span style="width:${percent}%"></span></div>` : ""}
                </div>
                <div class="scenario-import-job-actions">${actions}</div>
            </div>`;
        }).join("");
    }

    private bindImportJobActions(): void {
        document.getElementById("scenarioImportJobs")?.addEventListener("click", (event) => {
            const button = (event.target as HTMLElement).closest<HTMLButtonElement>("button[data-import-job-action]");
            if (!button) return;
            const id = button.closest<HTMLElement>("[data-import-job-id]")?.dataset.importJobId;
            const job = this.currentImportJobs.find((item) => item.id === id);
            if (!job) return;
            if (button.dataset.importJobAction === "retry") {
                void this.handlers?.onImportJobRetry?.(job);
            } else if (button.dataset.importJobAction === "abandon") {
                void this.handlers?.onImportJobAbandon?.(job);
            } else {
                void this.handlers?.onImportJobOpen?.(job);
            }
        });
    }

    setImportProgressHandlers(handlers: ScenarioImportProgressHandlers | null): void {
        this.importProgressHandlers = handlers;
    }

    getFormData(): ScenarioInput {
        const title = input("scenarioTitle").value.trim();
        const author = input("scenarioAuthor").value.trim();
        const playerCount = Number.parseInt(input("scenarioPlayerCount").value, 10);
        if (!title || !author || !Number.isFinite(playerCount)) {
            throw new Error(scenarioT("scenario.form.required", "请填写所有必填项"));
        }
        const scenarioVersion = input("scenarioVersion").value.trim();
        if (scenarioVersion && !/^\d+\.\d+\.\d+$/.test(scenarioVersion)) throw new Error("剧本版本必须使用 n.n.n 格式，例如 1.0.0");

        const modules = collectScenarioModules();
        // 文档直接导入的剧本本身没有场景卡，允许只修改基础信息；
        // 但只要新增了模块，就仍然要求场景与结局模块齐全。
        if (!this.directImportEditing || modules.length > 0) {
            const hasScene = modules.some((module) => module.module_type === "scene");
            const hasEnding = modules.some((module) => module.module_type === "ending");
            if (!hasScene) throw new Error(scenarioT("scenario.form.need_scene", "剧本至少需要一个场景模块"));
            if (!hasEnding) throw new Error(scenarioT("scenario.form.need_ending", "剧本至少需要一个结局模块"));
        }

        return {
            title,
            author,
            playerCount,
            scenario_version: scenarioVersion,
            ruleset_id: this.currentRulesetId(),
            notes: textarea("scenarioNotes").value.trim(),
            allow_open_ending: checkbox("scenarioAllowOpenEnding").checked,
            accept_room_images: checkbox("scenarioAcceptRoomImages").checked,
            modules,
            map_config: this.mapEditor.collect(),
            cover: input("scenarioCoverUrl").value,
        };
    }

    getDraftData(): ScenarioInput {
        return { title: input("scenarioTitle").value.trim(), author: input("scenarioAuthor").value.trim(), playerCount: Number.parseInt(input("scenarioPlayerCount").value, 10) || 0, notes: textarea("scenarioNotes").value.trim(), ruleset_id: this.currentRulesetId(), allow_open_ending: checkbox("scenarioAllowOpenEnding").checked, accept_room_images: checkbox("scenarioAcceptRoomImages").checked, modules: collectScenarioModules(), map_config: this.mapEditor.collect(), cover: input("scenarioCoverUrl").value, scenario_version: input("scenarioVersion").value.trim() };
    }

    showMessage(message: string, isError = false): void {
        const wrapper = document.createElement("div");
        wrapper.innerHTML = window.TrpgTemplates.render("notification-message", {
            variant: isError ? "notification-error" : "notification-success",
            message,
        });
        const notification = wrapper.firstElementChild;
        if (!(notification instanceof HTMLElement)) return;

        const container = document.querySelector(".notification-container");
        if (!container) return;
        container.appendChild(notification);
        setTimeout(() => notification.remove(), 3000);
    }

    private initEventListeners(): void {
        document.getElementById("createScenario")?.addEventListener("click", () => {
            if (!this.requireLogin("创建剧本")) return;
            this.handlers?.onCreateScenarioClick();
        });

        document.getElementById("importScenarioEntry")?.addEventListener("click", () => {
            if (!this.requireLogin("导入剧本")) return;
            void this.handlers?.onImportScenarioEntryClick();
        });

        input("importScenarioDocumentFile").addEventListener("change", async (event) => {
            const target = event.target as HTMLInputElement;
            const file = target.files?.[0];
            target.value = "";
            if (file) await this.handlers?.onImportScenarioDocument?.(file);
        });

        input("importScenarioFile").addEventListener("change", async (event) => {
            const target = event.target as HTMLInputElement;
            const file = target.files?.[0];
            target.value = "";
            if (file) await this.handlers?.onImportScenarioBundle?.(file);
        });

        // 素材包（zip/7z）：解压、选主剧本、归类其余文件都在 onImportScenarioArchive 里，
        // 视图只负责把选中的文件交出去。
        input("importScenarioArchiveFile").addEventListener("change", async (event) => {
            const target = event.target as HTMLInputElement;
            const file = target.files?.[0];
            target.value = "";
            if (file) await this.handlers?.onImportScenarioArchive?.(file);
        });

        document.getElementById("saveScenario")?.addEventListener("click", this.saveScenarioHandler);
        document.getElementById("replaceScenarioDocument")?.addEventListener("click", () => {
            this.closeModal();
            window.setTimeout(() => input("importScenarioDocumentFile").click(), 150);
        });
        document.getElementById("saveScenarioDraft")?.addEventListener("click", async () => { await this.handlers?.onSaveDraft(); });
        document.getElementById("scenarioModal")?.addEventListener("keydown", (event) => { if ((event as KeyboardEvent).ctrlKey && (event as KeyboardEvent).key.toLowerCase() === "s") { event.preventDefault(); void this.handlers?.onSaveDraft(); } });
        document.getElementById("addModule")?.addEventListener("click", () => this.addModule());
        document.getElementById("scenarioTabMapBtn")?.addEventListener("shown.bs.tab", () => this.mapEditor.onTabShown());
        document.getElementById("scenarioModal")?.addEventListener("click", (event) => this.handleScenarioEditorClick(event));
        document.getElementById("scenarioModal")?.addEventListener("change", (event) => this.handleScenarioEditorChange(event));
        const resourceDropzone = document.getElementById("scenarioResourceDropzone");
        const resourceFiles = document.getElementById("scenarioResourceFiles") as HTMLInputElement | null;
        resourceDropzone?.addEventListener("click", () => resourceFiles?.click());
        resourceDropzone?.addEventListener("dragover", (event) => { event.preventDefault(); resourceDropzone.classList.add("is-dragging"); });
        resourceDropzone?.addEventListener("dragleave", () => resourceDropzone.classList.remove("is-dragging"));
        resourceDropzone?.addEventListener("drop", (event) => { event.preventDefault(); resourceDropzone.classList.remove("is-dragging"); const files = (event as DragEvent).dataTransfer?.files; if (files) void this.uploadResourceFiles(files); });
        resourceFiles?.addEventListener("change", () => { if (resourceFiles.files) void this.uploadResourceFiles(resourceFiles.files); resourceFiles.value = ""; });
        const resourceSearch = document.getElementById("scenarioResourceSearch") as HTMLInputElement | null;
        resourceSearch?.addEventListener("input", () => this.renderResourceList());
        document.getElementById("scenarioResourceTypeFilter")?.addEventListener("change", () => this.renderResourceList());
        document.getElementById("scenarioResourceList")?.addEventListener("click", (event) => this.handleResourceLibraryClick(event));
        const replaceFile = document.getElementById("scenarioResourceReplaceFile") as HTMLInputElement | null;
        replaceFile?.addEventListener("change", () => { if (replaceFile.files?.[0]) void this.replaceResourceFile(replaceFile.files[0]); replaceFile.value = ""; });
        const modal = document.getElementById("scenarioModal");
        modal?.addEventListener("shown.bs.modal", () => {
            // 动画结束后再记录基线：此时填充草稿 / 导入审核数据都已写入表单，
            // 这些内容不算「用户改动」。
            this.closeAllowed = false;
            this.formBaseline = this.snapshotForm();
            if (!this.isCreating) return;
            if (this.draftTimer !== null) window.clearInterval(this.draftTimer);
            const seconds = Math.max(15, Number(window.configManager?.get<number>("general", "scenario", "draft_autosave_interval", window.configManager?.get<number>("general", "autosave", "interval", 300)) || 300));
            this.draftTimer = window.setInterval(() => { void this.handlers?.onSaveDraft(); }, seconds * 1000);
        });
        // ESC / 点击遮罩 / 关闭按钮都会触发 hide 事件。若有未保存改动则拦下，
        // 先询问是否保留草稿，避免误触直接丢失编辑内容。
        modal?.addEventListener("hide.bs.modal", (event) => {
            if (this.closeAllowed || !this.isCreating) return;
            if (this.formBaseline === null || this.snapshotForm() === this.formBaseline) return;
            event.preventDefault();
            void this.confirmDraftOnClose();
        });
        modal?.addEventListener("hidden.bs.modal", () => {
            if (this.draftTimer !== null) window.clearInterval(this.draftTimer);
            this.draftTimer = null;
            this.formBaseline = null;
        });
    }

    showConversionProgress(fileName: string, allowBackground = true): void {
        this.closeConversionProgress();
        const modal = document.createElement("div");
        modal.className = "modal fade scenario-import-wizard";
        modal.id = "scenarioConversionProgressModal";
        modal.tabIndex = -1;
        modal.setAttribute("data-bs-backdrop", "static");
        modal.setAttribute("data-bs-keyboard", "false");
        const stages: Array<[string, string]> = [
            ["读取文档并提取文本", "解析文件编码、段落与标题"],
            ["AI 通读与语义分析", "识别干扰内容、划分模块与关键词"],
            ["生成图谱并补全关系", "地点骨架、NPC、物品与线索归属"],
            ["生成知识库并校验", "写入向量、校验图谱后进入审核"],
        ];
        modal.innerHTML = `
            <div class="modal-dialog modal-dialog-centered">
                <div class="modal-content">
                    <div class="modal-header align-items-start">
                        <div>
                            <p class="scenario-import-kicker">SCENARIO IMPORT</p>
                            <h5 class="modal-title">正在导入剧本</h5>
                            <p class="scenario-import-file" data-conversion-file></p>
                        </div>
                        <div class="scenario-import-status">
                            <span class="scenario-import-percent" data-conversion-percent role="status" aria-live="polite">0%</span>
                            <span class="scenario-import-elapsed" data-conversion-elapsed>已等待 00:00</span>
                        </div>
                    </div>
                    <div class="modal-body">
                        <div class="scenario-import-track" role="progressbar" aria-label="剧本导入进度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0" data-conversion-track>
                            <div class="scenario-import-track-fill" data-conversion-progress></div>
                        </div>
                        <p class="scenario-import-activity" data-conversion-activity>
                            <i class="fa fa-spinner fa-spin" aria-hidden="true"></i>
                            <span data-conversion-activity-text>正在准备导入…</span>
                        </p>
                        <ol class="scenario-import-steps" data-conversion-stages>
                            ${stages.map(([label, hint], index) => `
                            <li class="scenario-import-step" data-conversion-stage="${index}" data-state="pending">
                                <span class="scenario-import-step-mark" aria-hidden="true"><i class="fa fa-circle-o"></i></span>
                                <div class="scenario-import-step-text">
                                    <strong>${label}</strong>
                                    <small data-conversion-stage-detail>${hint}</small>
                                </div>
                            </li>`).join("")}
                        </ol>
                        <p class="scenario-import-hint"><i class="fa fa-info-circle" aria-hidden="true"></i> AI 分析可能需要数分钟到几十分钟；可随时转入后台继续使用其它页面，完成后会在剧本页提示你。</p>
                    </div>
                    ${allowBackground ? `<div class="modal-footer">
                        <button type="button" class="btn btn-outline-secondary" data-import-progress-action="background">转入后台</button>
                        <button type="button" class="btn btn-outline-danger" data-import-progress-action="cancel">取消导入</button>
                    </div>` : ""}
                </div>
            </div>`;
        modal.querySelector<HTMLElement>("[data-conversion-file]")!.textContent = fileName;
        modal.querySelector<HTMLElement>('[data-import-progress-action="background"]')?.addEventListener("click", () => this.importProgressHandlers?.onBackground?.());
        modal.querySelector<HTMLElement>('[data-import-progress-action="cancel"]')?.addEventListener("click", () => { void this.importProgressHandlers?.onCancel?.(); });
        document.body.appendChild(modal);
        this.conversionProgressModal = modal;
        this.conversionStartedAt = Date.now();
        this.startConversionElapsedTimer();
        new bootstrap.Modal(modal, { backdrop: "static" }).show();
    }

    updateConversionProgress(stage: number, state: "pending" | "active" | "complete" | "error", detail = ""): void {
        const modal = this.conversionProgressModal;
        if (!modal) return;
        const item = modal.querySelector<HTMLElement>(`[data-conversion-stage="${stage}"]`);
        if (item) {
            item.dataset.state = state;
            const mark = item.querySelector<HTMLElement>(".scenario-import-step-mark i");
            if (mark) {
                const icon = state === "complete" ? "fa-check-circle" : state === "error" ? "fa-times-circle" : state === "active" ? "fa-dot-circle-o" : "fa-circle-o";
                mark.className = `fa ${icon}`;
            }
            const detailNode = item.querySelector<HTMLElement>("[data-conversion-stage-detail]");
            if (detailNode && detail) detailNode.textContent = detail;
        }
        if (detail && (state === "active" || state === "error")) this.setConversionActivity(detail);
        modal.classList.toggle("is-error", state === "error");
        // 活跃阶段用稳定的中间值推进，长请求期间不会看起来卡在 37% 不动。
        const value = state === "complete" ? Math.min(100, (stage + 1) * 25) : state === "active" ? Math.min(96, stage * 25 + 20) : stage * 25;
        this.setConversionProgressValue(value);
        if (this.conversionProgressTimer !== null) {
            window.clearInterval(this.conversionProgressTimer);
            this.conversionProgressTimer = null;
        }
        if (state === "active") {
            let animatedValue = this.conversionProgressValue();
            this.conversionProgressTimer = window.setInterval(() => {
                if (!this.conversionProgressModal) return;
                animatedValue = Math.min(92, animatedValue + 1);
                this.setConversionProgressValue(animatedValue);
                if (animatedValue >= 92 && this.conversionProgressTimer !== null) {
                    window.clearInterval(this.conversionProgressTimer);
                    this.conversionProgressTimer = null;
                }
            }, 900);
        }
    }

    private conversionProgressValue(): number {
        const fill = this.conversionProgressModal?.querySelector<HTMLElement>("[data-conversion-progress]");
        return Math.max(0, Math.min(100, Number.parseFloat(fill?.style.width || "0") || 0));
    }

    private setConversionProgressValue(value: number): void {
        const modal = this.conversionProgressModal;
        if (!modal) return;
        const clamped = Math.max(0, Math.min(100, value));
        const fill = modal.querySelector<HTMLElement>("[data-conversion-progress]");
        if (fill) fill.style.width = `${clamped}%`;
        const percent = modal.querySelector<HTMLElement>("[data-conversion-percent]");
        if (percent) percent.textContent = `${Math.round(clamped)}%`;
        modal.querySelector<HTMLElement>("[data-conversion-track]")?.setAttribute("aria-valuenow", String(Math.round(clamped)));
    }

    private describeImportStage(stage: string): string {
        const labels: Record<string, string> = {
            pending: "正在准备导入",
            needs_main: "待选择主剧本文档",
            parsing: "正在读取文档并提取文本",
            reviewing: "正在通读剧本",
            clean: "正在剔除作者吐槽等干扰内容",
            scan: "正在通读剧本并识别干扰内容",
            segment: "正在按语义划分模块",
            worldbook: "正在生成世界书关键词",
            chunking: "正在按标题切分知识块",
            embedding: "正在生成知识库向量",
            normalizing: "正在校验剧本结构",
            graph: "正在生成地点骨架图谱",
            graph_detail: "正在补全 NPC、物品与线索",
            graphing: "正在校验并修复图谱关系",
            extracting: "正在整理剧本内容",
            carding: "正在生成场景卡",
            summarizing: "正在整理剧本摘要",
            done: "导入完成，请审核后发布",
        };
        return labels[stage] || "正在处理";
    }

    updateImportJobProgress(job: ScenarioImportJob): void {
        // AI 阶段（scan/segment/worldbook/graph/graph_detail）都归到第 2 步，
        // 具体正在做什么由 stage_meta.message 显示，避免用户只看到「8%」干等。
        const stageIndex: Record<string, number> = {
            pending: 0, parsing: 0, needs_main: 0,
            reviewing: 1, clean: 1, scan: 1, segment: 1, worldbook: 1,
            chunking: 1, extracting: 1, carding: 1,
            normalizing: 2, summarizing: 2, graph: 2, graph_detail: 2, graphing: 2,
            embedding: 3, done: 3,
        };
        const index = stageIndex[job.current_stage] ?? 0;
        const failed = job.status === "failed";
        const finished = job.status === "done";
        for (let step = 0; step < 4; step += 1) {
            const state = failed
                ? step === index ? "error" : step < index ? "complete" : "pending"
                : finished ? "complete" : step < index ? "complete" : step === index ? "active" : "pending";
            this.updateConversionProgress(step, state);
        }
        const meta = job.stage_meta || {};
        const total = Number(meta.totalChunks || 0);
        const processed = Number(meta.processedChunks || 0);
        const chunks = total ? `（${processed}/${total} 个分块）` : "";
        const message = String(meta.message || "").trim();
        const detail = message || chunks || this.describeImportStage(String(job.current_stage || ""));
        this.updateConversionProgress(index, failed ? "error" : finished ? "complete" : "active", detail);
        this.setConversionActivity(failed ? `导入失败：${job.error || detail}` : detail);
        // 导入任务能拿到真实进度：停掉阶段内的缓慢爬升计时器，否则每次轮询都会
        // 先跳回阶段中点再被真实值覆盖，进度条会明显来回抖动。
        if (this.conversionProgressTimer !== null) {
            window.clearInterval(this.conversionProgressTimer);
            this.conversionProgressTimer = null;
        }
        this.setConversionProgressValue(Number(job.progress || 0));
    }

    private startConversionElapsedTimer(): void {
        if (this.conversionElapsedTimer !== null) window.clearInterval(this.conversionElapsedTimer);
        this.updateConversionElapsed();
        this.conversionElapsedTimer = window.setInterval(() => this.updateConversionElapsed(), 1000);
    }

    private updateConversionElapsed(): void {
        const node = this.conversionProgressModal?.querySelector<HTMLElement>("[data-conversion-elapsed]");
        if (!node) return;
        const seconds = Math.floor(Math.max(0, Date.now() - this.conversionStartedAt) / 1000);
        const pad = (value: number) => String(value).padStart(2, "0");
        const hours = Math.floor(seconds / 3600);
        const minutes = Math.floor((seconds % 3600) / 60);
        node.textContent = hours > 0
            ? `已等待 ${hours}:${pad(minutes)}:${pad(seconds % 60)}`
            : `已等待 ${pad(minutes)}:${pad(seconds % 60)}`;
    }

    private setConversionActivity(text: string): void {
        const node = this.conversionProgressModal?.querySelector<HTMLElement>("[data-conversion-activity-text]");
        if (node && text) node.textContent = text;
    }

    closeConversionProgress(): void {
        if (this.conversionProgressTimer !== null) window.clearInterval(this.conversionProgressTimer);
        this.conversionProgressTimer = null;
        if (this.conversionElapsedTimer !== null) window.clearInterval(this.conversionElapsedTimer);
        this.conversionElapsedTimer = null;
        this.conversionStartedAt = 0;
        if (!this.conversionProgressModal) return;
        bootstrap.Modal.getInstance(this.conversionProgressModal)?.hide();
        this.conversionProgressModal.remove();
        this.conversionProgressModal = null;
    }

    private bindScenarioActions(): void {
        this.scenarioList.addEventListener("click", async (event) => {
            if (this.batchMode) {
                this.toggleScenarioSelection(event.target as HTMLElement);
                return;
            }
            const button = (event.target as HTMLElement).closest<HTMLButtonElement>("button");
            if (!button) return;

            const id = Number.parseInt(button.getAttribute("data-id") || "", 10);
            if (!Number.isFinite(id)) return;

            if (button.classList.contains("preview-scenario")) {
                if (await confirmScenarioSpoilerAccess(id)) this.handlers?.onPreviewScenario(id);
            } else if (button.classList.contains("export-scenario")) {
                await this.handlers?.onExportScenario?.(id);
            } else if (button.classList.contains("edit-scenario")) {
                if (await confirmScenarioSpoilerAccess(id)) this.handlers?.onEditScenario(id);
            } else if (button.classList.contains("knowledge-scenario")) {
                await this.openKnowledgeEditor(id);
            } else if (button.classList.contains("play-scenario")) {
                this.handlers?.onPlayScenario(id);
            } else if (button.classList.contains("favorite-scenario")) {
                if (!this.requireLogin("收藏剧本")) return;
                const favorited = ScenarioFavorites.toggle(id);
                this.renderScenarioList(this.currentScenarios);
                this.showMessage(favorited ? "已收藏剧本，可在个人主页「我收藏的剧本」查看" : "已取消收藏");
            } else if (button.classList.contains("delete-scenario")) {
                await this.handlers?.onDeleteScenario(id);
            }
        });
    }

    private toggleScenarioSelection(target: HTMLElement): void {
        const card = target.closest<HTMLElement>(".scenario-card");
        if (!card || card.dataset.batchSelectable !== "true") return;
        const id = Number.parseInt(card.dataset.scenarioId || "", 10);
        if (!Number.isFinite(id)) return;
        const nowSelected = !this.selectedScenarioIds.has(id);
        if (nowSelected) this.selectedScenarioIds.add(id); else this.selectedScenarioIds.delete(id);
        card.classList.toggle("batch-selected", nowSelected);
        const icon = card.querySelector<HTMLElement>(".batch-card-check i");
        if (icon) icon.className = `fa ${nowSelected ? "fa-check-square-o" : "fa-square-o"}`;
        this.updateBatchToolbar();
    }

    private renderScenarioActionButtons(scenario: Scenario): string {
        const id = scenarioEscapeHtml(scenario.id);
        const canPreview = canUseScenarioPermission("scenarios.preview");
        const canEdit = canUseScenarioPermission("scenarios.edit") && canModifyScenario(scenario);
        const canDelete = canUseScenarioPermission("scenarios.delete") && canModifyScenario(scenario);
        return [
            canPreview ? `<button class="btn btn-sm btn-outline-primary preview-scenario" data-id="${id}"><i class="fa fa-eye" aria-hidden="true"></i> ${scenarioT("scenario.list.preview", "预览")}</button>` : "",
            canPreview ? `<button class="btn btn-sm btn-outline-secondary export-scenario" data-id="${id}"><i class="fa fa-download" aria-hidden="true"></i> ${scenarioT("scenario.list.export", "导出剧本包")}</button>` : "",
            canEdit ? `<button class="btn btn-sm btn-outline-secondary edit-scenario" data-id="${id}"><i class="fa fa-pencil" aria-hidden="true"></i> ${scenarioT("scenario.list.edit", "编辑")}</button>` : "",
            canEdit ? `<button class="btn btn-sm btn-outline-secondary knowledge-scenario" data-id="${id}"><i class="fa fa-book" aria-hidden="true"></i> ${scenarioT("scenario.list.knowledge", "世界书")}</button>` : "",
            canDelete ? `<button class="btn btn-sm btn-outline-danger delete-scenario" data-id="${id}"><i class="fa fa-trash" aria-hidden="true"></i> ${scenarioT("scenario.list.delete", "删除")}</button>` : "",
        ].join("");
    }

    /** 卡片左下角只保留一颗五角星：空心=未收藏，实心=已收藏。 */
    private renderScenarioFavoriteButton(scenario: Scenario): string {
        const id = scenarioEscapeHtml(scenario.id);
        const favorited = ScenarioFavorites.has(scenario.id);
        const label = favorited ? "取消收藏" : "收藏剧本";
        return `<button type="button" class="scenario-favorite-btn${favorited ? " favorited" : ""} favorite-scenario" data-id="${id}" title="${label}" aria-label="${label}" aria-pressed="${favorited}"><i class="fa ${favorited ? "fa-star" : "fa-star-o"}" aria-hidden="true"></i></button>`;
    }

    /** 规则集卡片：拉取一次 /api/rulesets，按注册表状态渲染可选/灰色。 */
    private applyRulesetSelection(selectedId: string): void {
        this.rulesetSelection = selectedId || "coc7";
        // 页签能力随剧本的规则集走：每次打开编辑器（含切换到另一个剧本）都重算，
        // 绝不沿用上一次的显隐。
        this.applyMapTabVisibility(this.rulesetSelection);
        void this.ensureRulesetOptions().then(() => this.renderRulesetOptions());
    }

    /**
     * 「地图」页签只属于画法为战斗地图的规则集（见 ``scenarioMapGraphStyleOf``）。
     *
     * 当前停在地图页却要把页签藏起来时，先切回「基本」——否则隐藏后这一页的内容
     * 仍留在屏幕上，用户会看到一个没有对应页签的面板。
     */
    private applyMapTabVisibility(rulesetId: string): void {
        const tabButton = document.getElementById("scenarioTabMapBtn");
        const tabItem = tabButton?.closest<HTMLElement>("li.nav-item") || tabButton;
        const visible = scenarioMapGraphStyleOf(rulesetId) === "map";
        // 用 d-none（!important）而不是 hidden 属性：Bootstrap 的 .nav-link{display:block}
        // 是作者样式，会盖掉 UA 的 [hidden]{display:none}。
        tabItem?.classList.toggle("d-none", !visible);
        if (tabButton) tabButton.hidden = !visible;
        if (visible) return;
        const pane = document.getElementById("scenarioTabMap");
        const active = tabButton?.classList.contains("active") || pane?.classList.contains("show");
        if (!active) return;
        const basicButton = document.getElementById("scenarioTabBasicBtn");
        const bootstrapApi = (window as unknown as {
            bootstrap?: { Tab?: { getOrCreateInstance: (element: Element) => { show: () => void } } };
        }).bootstrap;
        if (basicButton && bootstrapApi?.Tab) bootstrapApi.Tab.getOrCreateInstance(basicButton).show();
    }

    private ensureRulesetOptions(): Promise<void> {
        if (this.rulesetOptionsPromise) return this.rulesetOptionsPromise;
        this.rulesetOptionsPromise = (async () => {
            try {
                const { response, data } = await TrpgApi.requestWithResponse<ApiResponse<RulesetOption[]>>("/api/rulesets");
                if (response.ok && data?.success && Array.isArray(data.data)) {
                    this.rulesetOptions = data.data;
                }
            } catch {
                this.rulesetOptions = [];
            }
        })();
        return this.rulesetOptionsPromise;
    }

    private renderRulesetOptions(): void {
        const container = document.getElementById("scenarioRulesetOptions");
        if (!container) return;
        container.textContent = "";
        if (!this.rulesetOptions.length) return;
        for (const option of this.rulesetOptions) {
            const label = document.createElement("label");
            label.className = "ruleset-option";
            if (!option.selectable) label.classList.add("is-disabled");
            const radio = document.createElement("input");
            radio.type = "radio";
            radio.name = "scenarioRuleset";
            radio.value = option.id;
            radio.disabled = !option.selectable;
            radio.checked = option.selectable && option.id === this.rulesetSelection;
            if (radio.checked) label.classList.add("is-selected");
            radio.addEventListener("change", () => {
                container.querySelectorAll(".ruleset-option").forEach((item) => item.classList.remove("is-selected"));
                label.classList.add("is-selected");
                this.rulesetSelection = option.id;
                // 编辑器里改规则集同样要立刻重算页签能力（地图编辑器也已按新规则集重载画法）。
                this.applyMapTabVisibility(option.id);
                this.mapEditor.load(this.mapEditor.collect(), option.id);
            });
            const name = document.createElement("span");
            name.className = "ruleset-name";
            name.textContent = option.display_name || option.id;
            label.appendChild(radio);
            label.appendChild(name);
            if (!option.selectable) {
                const badge = document.createElement("span");
                badge.className = "ruleset-badge";
                badge.textContent = option.state === "development"
                    ? scenarioT("scenario.ruleset.developing", "开发中")
                    : scenarioT("scenario.ruleset.unavailable", "不可用");
                if (option.reason) badge.title = option.reason;
                label.appendChild(badge);
            }
            container.appendChild(label);
        }
        if (requiredElement("scenarioModal").dataset.importReviewReadonly === "true") {
            container.querySelectorAll("input").forEach((field) => {
                field.disabled = true;
            });
        }
    }

    private currentRulesetId(): string {
        const checked = document.querySelector<HTMLInputElement>("#scenarioRulesetOptions input[name='scenarioRuleset']:checked");
        return checked?.value || this.rulesetSelection;
    }

    private resetScenarioForm(): void {
        this.directImportEditing = false;
        this.scenarioResources = [];
        const resourceList = document.getElementById("scenarioResourceList");
        if (resourceList) resourceList.innerHTML = "";
        requiredElement("scenarioModal").dataset.scenarioId = "";
        this.applyRulesetSelection("coc7");
        input("scenarioTitle").value = "";
        input("scenarioPublicId").value = scenarioT("scenario.cover.auto", "保存后自动生成");
        input("scenarioVersion").value = "1.0.0";
        input("scenarioAuthor").value = "";
        input("scenarioPlayerCount").value = "0";
        textarea("scenarioNotes").value = "";
        checkbox("scenarioAllowOpenEnding").checked = false;
        input("scenarioCoverUrl").value = "";
        image("coverPreview").src = TrpgAvatar.scenarioCoverTextDataUri(input("scenarioTitle").value);
        renderModuleList(requiredElement("scenarioModules"), [
            createModule("scene", 1),
            createModule("ending", 1),
        ]);
        this.mapEditor.reset();
        (requiredElement("scenarioModuleType") as HTMLSelectElement).value = "scene";
        updateScenarioModalTitle("scenario.modal.create", "创建剧本");
        window.ScenarioNarrative?.clear();
        window.ScenarioTriggers?.clear();
    }

    private fillScenarioForm(scenario: Scenario): void {
        this.directImportEditing = scenario.import_mode === "direct";
        requiredElement("scenarioModal").dataset.scenarioId = String(scenario.id);
        this.applyRulesetSelection(scenario.ruleset_id || "coc7");
        document.getElementById("scenarioResourcePanel")?.removeAttribute("hidden");
        input("scenarioTitle").value = scenario.title;
        input("scenarioPublicId").value = scenario.public_id || String(scenario.id);
        input("scenarioVersion").value = scenario.scenario_version || "1.0.0";
        input("scenarioAuthor").value = scenario.author;
        input("scenarioPlayerCount").value = String(scenario.playerCount);
        textarea("scenarioNotes").value = scenario.notes || "";
        checkbox("scenarioAllowOpenEnding").checked = Boolean(scenario.allow_open_ending);
        checkbox("scenarioAcceptRoomImages").checked = Boolean(scenario.accept_room_images);
        input("scenarioCoverUrl").value = scenario.cover || "";
        image("coverPreview").src = safeScenarioCover(scenario.title, scenario.cover);

        renderModuleList(requiredElement("scenarioModules"), normalizeScenarioModules(scenario));
        this.mapEditor.load(scenario.map_config, scenario.ruleset_id || "coc7");
        void this.loadResourceList(scenario.id);
        (requiredElement("scenarioModuleType") as HTMLSelectElement).value = "scene";
        updateScenarioModalTitle("scenario.modal.edit", "编辑剧本");
        void window.ScenarioNarrative?.load(scenario.id, { readonly: this.directImportEditing });
        void window.ScenarioTriggers?.load(scenario.id, { readonly: this.directImportEditing });
    }

    private async uploadResourceFiles(files: FileList): Promise<void> {
        const scenarioId = Number.parseInt(document.getElementById("scenarioModal")?.dataset.scenarioId || "", 10);
        if (!Number.isFinite(scenarioId) || scenarioId <= 0) {
            this.showMessage("请先保存剧本，再上传资源", true);
            return;
        }
        const selected = Array.from(files);
        const alt: string[] = [];
        for (const file of selected) {
            const description = await window.TrpgDialog?.prompt({
                title: "资源描述",
                message: `请为 ${file.name} 填写资源描述（必填）`,
                defaultValue: file.name,
                confirmText: "上传",
            });
            if (description == null) return;
            if (!description.trim()) {
                this.showMessage("每个资源都必须填写描述", true);
                return;
            }
            alt.push(description);
        }
        try {
            const form = new FormData();
            selected.forEach((file) => form.append("files", file, file.name));
            alt.forEach((value) => form.append("alt", value));
            const response = await TrpgApi.requestWithResponse<ApiResponse<ResourceRef[]>>(`/api/scripts/${scenarioId}/assets`, { method: "POST", body: form });
            if (!response.response.ok || !response.data.success) throw new Error(response.data.message || "资源上传失败");
            this.showMessage(`已上传 ${response.data.data?.length || selected.length} 个资源`);
            await this.loadResourceList(scenarioId);
        } catch (error) {
            this.showMessage(error instanceof Error ? error.message : "资源上传失败", true);
        }
    }

    private async loadResourceList(scenarioId: number): Promise<void> {
        const list = document.getElementById("scenarioResourceList");
        if (!list) return;
        const response = await TrpgApi.requestWithResponse<ApiResponse<ResourceRef[]>>(`/api/scripts/${scenarioId}/assets`);
        if (!response.response.ok || !response.data.success || !Array.isArray(response.data.data)) return;
        this.scenarioResources = response.data.data;
        this.renderResourceList();
    }

    private resourceKey(resource: ResourceRef): string {
        return resource.asset_id || resource.hash || resource.path || resource.url || "";
    }

    private renderResourceList(): void {
        const list = document.getElementById("scenarioResourceList");
        if (!list) return;
        const search = (document.getElementById("scenarioResourceSearch") as HTMLInputElement | null)?.value.trim().toLowerCase() || "";
        const type = (document.getElementById("scenarioResourceTypeFilter") as HTMLSelectElement | null)?.value || "";
        const visible = this.scenarioResources.filter((resource) => {
            if (type && resource.type !== type) return false;
            if (!search) return true;
            return [resource.alt, resource.path, resource.type, resource.mime, resource.asset_id]
                .join(" ").toLowerCase().includes(search);
        });
        if (visible.length === 0) {
            const scenarioId = document.getElementById("scenarioModal")?.dataset.scenarioId;
            const empty = this.scenarioResources.length === 0 && scenarioId
                ? "还没有素材，上传图片/视频/音频/富文本或文件"
                : "没有匹配的素材";
            list.innerHTML = `<div class="scenario-resource-empty">${scenarioEscapeHtml(empty)}</div>`;
            return;
        }
        const scenarioId = document.getElementById("scenarioModal")?.dataset.scenarioId || "";
        const tk = (key: string, fallback: string) => scenarioT(key, fallback);
        const editable = !this.directImportEditing && Boolean(scenarioId);
        list.innerHTML = visible.map((resource) => {
            const key = this.resourceKey(resource);
            const thumb = scenarioId && key
                ? `<img class="scenario-resource-thumb" src="/api/scripts/${scenarioId}/assets/${encodeURIComponent(key)}/thumb" alt="${scenarioEscapeHtml(resource.alt)}" loading="lazy">`
                : `<div class="scenario-resource-thumb is-file"><i class="fa fa-file" aria-hidden="true"></i></div>`;
            const sizeKb = resource.size ? `${(resource.size / 1024).toFixed(1)} KB` : "0 KB";
            return `<div class="scenario-resource-row" data-resource-id="${scenarioEscapeHtml(key)}">
                ${thumb}
                <strong>${scenarioEscapeHtml(resource.alt)}</strong>
                <div class="scenario-resource-chips">
                    <span class="scenario-resource-chip">${scenarioEscapeHtml(tk(`scenario.trigger.media_${resource.type}`, resource.type))}</span>
                    <span class="scenario-resource-chip">${sizeKb}</span>
                    <span class="scenario-resource-chip">${scenarioEscapeHtml(tk("scenario.trigger.used_by", "被引用"))} ${resource.used_by ?? 0}</span>
                </div>
                <div class="scenario-resource-actions">
                    <small>${scenarioEscapeHtml(resource.mime)}</small>
                    ${editable ? `<button type="button" class="btn btn-sm btn-outline-secondary" data-replace-resource="${scenarioEscapeHtml(key)}">${scenarioEscapeHtml(tk("scenario.trigger.replace", "替换"))}</button>` : ""}
                </div>
            </div>`;
        }).join("");
    }

    private handleResourceLibraryClick(event: Event): void {
        const target = event.target as HTMLElement;
        const replaceButton = target.closest<HTMLElement>("[data-replace-resource]");
        if (!replaceButton) return;
        const input = document.getElementById("scenarioResourceReplaceFile") as HTMLInputElement | null;
        if (!input) return;
        input.dataset.resourceId = replaceButton.dataset.replaceResource || "";
        input.click();
    }

    private async replaceResourceFile(file: File): Promise<void> {
        const scenarioId = Number.parseInt(document.getElementById("scenarioModal")?.dataset.scenarioId || "", 10);
        const assetId = (document.getElementById("scenarioResourceReplaceFile") as HTMLInputElement | null)?.dataset.resourceId || "";
        if (!Number.isFinite(scenarioId) || scenarioId <= 0 || !assetId) return;
        const description = await window.TrpgDialog?.prompt({
            title: "替换素材",
            message: `将用 ${file.name} 替换当前素材，原有引用会保留。资源描述（留空则沿用原描述）`,
            defaultValue: "",
            confirmText: "替换",
        });
        if (description == null) return;
        try {
            const form = new FormData();
            form.append("file", file, file.name);
            if (description.trim()) form.append("alt", description.trim());
            const response = await TrpgApi.requestWithResponse<ApiResponse<ResourceRef>>(`/api/scripts/${scenarioId}/assets/${encodeURIComponent(assetId)}/replace`, { method: "POST", body: form });
            if (!response.response.ok || !response.data.success) throw new Error(response.data.message || "素材替换失败");
            this.showMessage("素材已替换，引用保持不变");
            await this.loadResourceList(scenarioId);
        } catch (error) {
            this.showMessage(error instanceof Error ? error.message : "素材替换失败", true);
        }
    }

    private addModule(): void {
        const type = (requiredElement("scenarioModuleType") as HTMLSelectElement).value as ScenarioModuleType;
        const modules = collectScenarioModules();
        const module = createModule(type, countModulesOfType(modules, type) + 1, modules);
        const list = requiredElement("scenarioModules");
        list.insertAdjacentHTML("beforeend", renderModuleEditor(module, modules.length + 1, countModulesOfType(modules, type) + 1));
        const card = list.lastElementChild;
        if (card instanceof HTMLElement) {
            refreshModuleCard(card);
            window.TrpgI18n?.apply(card);
            this.updateModuleNumbers();
        }
    }

    private handleScenarioEditorClick(event: Event): void {
        const target = event.target as HTMLElement;

        const triggerAdd = target.closest<HTMLElement>("[data-add-trigger]");
        if (triggerAdd) {
            const list = triggerAdd.closest<HTMLElement>(".scenario-module-item")?.querySelector<HTMLElement>("[data-trigger-list]");
            if (list) list.insertAdjacentHTML("beforeend", renderTriggerRow(list.querySelectorAll("[data-trigger-item]").length + 1));
            return;
        }

        const timelineAdd = target.closest<HTMLElement>("[data-add-timeline-entry]");
        if (timelineAdd) {
            const list = timelineAdd.closest<HTMLElement>(".scenario-module-item")?.querySelector<HTMLElement>("[data-timeline-entry-list]");
            if (list) list.insertAdjacentHTML("beforeend", renderTimelineEntryRow(list.querySelectorAll("[data-timeline-entry-item]").length + 1));
            return;
        }

        const customAdd = target.closest<HTMLElement>("[data-add-custom-input]");
        if (customAdd) {
            const list = customAdd.closest<HTMLElement>(".scenario-module-item")?.querySelector<HTMLElement>("[data-custom-input-list]");
            if (list) list.insertAdjacentHTML("beforeend", renderCustomInputRow(list.querySelectorAll("[data-custom-input-item]").length + 1));
            return;
        }

        const summaryButton = target.closest<HTMLElement>("[data-generate-module-summary]");
        if (summaryButton) {
            const card = summaryButton.closest<HTMLElement>(".scenario-module-item");
            if (card) void this.generateModuleSummary(card);
            return;
        }

        const skillAdd = target.closest<HTMLElement>("[data-add-skill]");
        if (skillAdd) {
            const list = skillAdd.closest<HTMLElement>(".scenario-module-item")?.querySelector<HTMLElement>("[data-skill-list]");
            if (list) list.insertAdjacentHTML("beforeend", renderSkillRow(list.querySelectorAll("[data-skill-item]").length + 1));
            return;
        }

        const weaponAdd = target.closest<HTMLElement>("[data-add-weapon]");
        if (weaponAdd) {
            const list = weaponAdd.closest<HTMLElement>(".scenario-module-item")?.querySelector<HTMLElement>("[data-weapon-list]");
            if (list) list.insertAdjacentHTML("beforeend", renderWeaponRow(list.querySelectorAll("[data-weapon-item]").length + 1));
            return;
        }

        const removeButton = target.closest<HTMLElement>("[data-remove-module],[data-remove-trigger],[data-remove-custom-input],[data-remove-skill],[data-remove-weapon],[data-remove-timeline-entry]");
        if (removeButton) {
            if (removeButton.hasAttribute("data-remove-module")) {
                removeButton.closest<HTMLElement>(".scenario-module-item")?.remove();
                this.updateModuleNumbers();
                return;
            }
            removeButton.closest<HTMLElement>("[data-trigger-item],[data-custom-input-item],[data-skill-item],[data-weapon-item],[data-timeline-entry-item]")?.remove();
            return;
        }

        const moveButton = target.closest<HTMLElement>("[data-move-module]");
        if (moveButton) {
            const card = moveButton.closest<HTMLElement>(".scenario-module-item");
            if (!card) return;
            const direction = moveButton.dataset.moveModule;
            if (direction === "up" && card.previousElementSibling) {
                card.parentElement?.insertBefore(card, card.previousElementSibling);
            } else if (direction === "down" && card.nextElementSibling) {
                card.parentElement?.insertBefore(card.nextElementSibling, card);
            }
            this.updateModuleNumbers();
        }
    }

    private handleScenarioEditorChange(event: Event): void {
        const target = event.target as HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement | null;
        if (!target) return;

        if (target.matches("[data-trigger-file]")) {
            void readTriggerFile(target as HTMLInputElement).catch((error) => this.showMessage(scenarioViewErrorMessage(error), true));
            return;
        }

        if (target.matches("[data-module-type]")) {
            const card = target.closest<HTMLElement>(".scenario-module-item");
            if (card) {
                syncModuleDefaultsForTypeChange(card);
                refreshModuleCard(card);
            }
        }
    }

    private updateModuleNumbers(): void {
        const counts = new Map<ScenarioModuleType, number>();
        document.querySelectorAll<HTMLElement>(".scenario-module-item").forEach((card) => {
            const node = card.querySelector<HTMLElement>("[data-module-number]");
            const type = (card.querySelector<HTMLSelectElement>("[data-module-type]")?.value || "scene") as ScenarioModuleType;
            const ordinal = (counts.get(type) || 0) + 1; counts.set(type, ordinal);
            if (node) node.textContent = defaultModuleTitle(type, ordinal);
        });
    }

    private async generateModuleSummary(card: HTMLElement): Promise<void> {
        const moduleId = card.dataset.moduleId || "";
        const module = collectScenarioModules().find((item) => item.id === moduleId);
        if (!module) {
            this.showMessage(scenarioT("scenario.module.summary_failed", "无法读取模块内容"), true);
            return;
        }

        const scenarioTitle = input("scenarioTitle").value.trim();

        try {
            const response = await TrpgApi.post<ApiResponse<{ summary: string; token_count?: number }>>("/api/scenarios/module-summary", {
                scenario_title: scenarioTitle,
                module,
            });

            if (!response.success || !response.data?.summary) {
                throw new Error(response.error || response.message || scenarioT("scenario.module.summary_failed", "模块摘要生成失败"));
            }

            const summary = response.data.summary.trim();
            const summaryField = card.querySelector<HTMLInputElement>("[data-module-summary]");
            const contentField = card.querySelector<HTMLTextAreaElement>("[data-module-content]");
            const entitySummaryField = card.querySelector<HTMLTextAreaElement>("[data-entity-summary]");
            if (summaryField) summaryField.value = summary;
            if (entitySummaryField) entitySummaryField.value = summary;
            if (module.module_type === "monster" || module.module_type === "npc") {
                const current = contentField?.value.trim() || "";
                if (!current && contentField) contentField.value = summary;
            }
            refreshModuleCard(card);
            this.showMessage(
                response.data.token_count
                    ? `${scenarioT("scenario.module.summary_generated", "模块摘要已生成")} (${response.data.token_count} tokens)`
                    : scenarioT("scenario.module.summary_generated", "模块摘要已生成"),
            );
        } catch (error) {
            this.showMessage(scenarioViewErrorMessage(error), true);
        }
    }
}

window.ScenarioView = ScenarioView;
