class ScenarioController {
    private readonly model: ScenarioModel;
    private readonly view: ScenarioView;
    /** 后台导入任务徽标的轮询计时器。 */
    private importRefreshTimer: number | null = null;
    /** 已提示过的任务状态，避免每次轮询重复弹 Toast。 */
    private readonly importJobStates = new Map<string, string>();
    /** 正在打开审核弹窗的任务，防止前台轮询与后台轮询重复弹窗。 */
    private readonly reviewingJobs = new Set<string>();
    /** 导入剧本包前选定的规则集；null 表示还没选过（下次上传前要补弹选择框）。 */
    private pendingBundleRuleset: string | null = null;
    /** 素材包导入前选定的规则集，只对紧接着的那一次上传生效。 */
    private pendingArchiveRuleset: string | null = null;
    /** 文档导入前选定的规则集，同样只对紧接着的那一次上传生效。 */
    private pendingDocumentRuleset: string | null = null;

    constructor() {
        this.model = new ScenarioModel();
        this.view = new ScenarioView();
        this.bindEventHandlers();
        void this.init();
    }

    private async init(): Promise<void> {
        try {
            await this.model.init();
            this.renderScenarioList();
            await this.restoreImportJob();
            this.startImportJobsPolling();
        } catch (error) {
            console.error("初始化剧本控制器时出错:", error);
            this.view.showMessage(`初始化失败: ${scenarioErrorMessage(error)}`, true);
        }
    }

    private async restoreImportJob(): Promise<void> {
        sessionStorage.removeItem("ai-trpg:scenario-import-job");
        await this.refreshImportJobs();
    }

    private startImportJobsPolling(): void {
        if (this.importRefreshTimer !== null) window.clearInterval(this.importRefreshTimer);
        this.importRefreshTimer = window.setInterval(() => { void this.refreshImportJobs(); }, 4000);
    }

    /** 轮询服务端任务列表，渲染剧本页顶部的后台导入徽标并提示状态变化。 */
    private async refreshImportJobs(): Promise<void> {
        if (!this.model.isAuthenticated) return;
        try {
            const jobs = await this.model.listImportJobs();
            this.view.renderImportJobs(jobs);
            this.notifyImportJobChanges(jobs);
        } catch {
            // 轮询失败多半是网络抖动或未登录，不应打断当前操作。
        }
    }

    private notifyImportJobChanges(jobs: ScenarioImportJob[]): void {
        for (const job of jobs) {
            const previous = this.importJobStates.get(job.id);
            this.importJobStates.set(job.id, job.status);
            if (previous === undefined || previous === job.status) continue;
            const name = job.source_filename || job.metadata?.title || "剧本文档";
            if (job.status === "done") {
                this.view.showMessage(`后台导入完成：${name}，可在剧本页顶部审核并发布`);
            } else if (job.status === "published") {
                this.view.showMessage(`后台导入已自动发布：${name}`);
                void this.model.loadScenarios().then(() => this.renderScenarioList()).catch(() => undefined);
            } else if (job.status === "failed") {
                this.view.showMessage(`后台导入失败：${job.error || name}`, true);
            } else if (job.status === "cancelled") {
                this.view.showMessage(`后台导入已取消：${name}`);
            }
        }
    }

    private bindEventHandlers(): void {
        this.view.setEventHandlers({
            onCreateScenarioClick: () => this.onCreateScenarioClick(),
            onImportScenarioEntryClick: () => this.onImportScenarioEntryClick(),
            onImportScenarioDocument: (file) => this.onImportScenarioDocumentV2(file),
            onImportScenarioBundle: (file) => this.onImportScenarioBundle(file),
            onImportScenarioArchive: (file) => this.onImportScenarioArchive(file),
            onSaveScenario: () => this.onSaveScenario(),
            onSaveDraft: () => this.onSaveDraft(),
            onDiscardDraft: () => this.onDiscardDraft(),
            onPreviewScenario: (id) => this.onPreviewScenario(id),
            onExportScenario: (id) => this.onExportScenario(id),
            onEditScenario: (id) => this.onEditScenario(id),
            onPlayScenario: (id) => this.onPlayScenario(id),
            onDeleteScenario: (id) => this.onDeleteScenario(id),
            onBatchDeleteScenarios: (ids) => this.onBatchDeleteScenarios(ids),
            onImportJobOpen: (job) => this.onImportJobOpen(job),
            onImportJobRetry: (job) => this.onImportJobRetry(job),
            onImportJobAbandon: (job) => this.onImportJobAbandon(job),
        });
    }

    private renderScenarioList(): void {
        this.view.renderScenarioList(this.model.getScenarios());
    }

    /** 外部写入（登录、世界包导入等）后的刷新：从 API 重载列表，失败回落本地缓存。 */
    refresh(): void {
        void this.model.loadScenarios().then(() => this.renderScenarioList());
    }

    private async onCreateScenarioClick(): Promise<void> {
        window.setCurrentEditingScenarioId?.(null);
        try {
            const draft = await this.model.loadDraft();
            if (draft) {
                const draftAction = await this.view.showDraftPrompt();
                if (draftAction === "cancel") return;
                this.view.openCreateModal();
                if (draftAction === "continue") {
                    this.view.fillDraftData?.(draft);
                } else if (draftAction === "discard") {
                    await this.model.discardDraft();
                }
                return;
            }
        } catch (error) {
            console.warn("加载剧本草稿失败", error);
        }
        this.view.openCreateModal();
    }

    /**
     * 统一导入入口：规则集与导入类型在同一个弹窗里选，选完就按类型走既有流程。
     *
     * 取消弹窗即什么都不发生（不弹文件框、不碰草稿）。三条流程的行为一字未改：
     * 文档仍有草稿前置检查与补充材料 / 识图开关，素材包仍是「解压选主文档 → 补充
     * 材料」两阶段，剧本包仍是校验后直接发布——这里只是把规则集**带过去**。
     */
    private async onImportScenarioEntryClick(): Promise<void> {
        // 上一次弹了文件框却没选文件时，这里的残留值不该影响这一次导入。
        this.pendingDocumentRuleset = null;
        this.pendingBundleRuleset = null;
        this.pendingArchiveRuleset = null;
        const selection = await this.view.openScenarioImportDialog(() => this.model.listScenarioImportRulesets());
        if (!selection) return;
        if (selection.kind === "world") {
            // FVTT 世界包走插件弹层：inspect 预览 → scenario/import 自动建剧本
            // → 「用此剧本开团」跳现有建房表单；弹层内部自行刷新剧本列表。
            window.TrpgWorldImport?.importWorldPackageAsScenario();
            return;
        }
        // 文档 / 素材包沿用原有前置检查：有会冲突的编辑器草稿就先处理掉，取消即中止。
        if (selection.kind === "document") {
            if (!(await this.prepareDocumentImport("请先完成或舍弃当前草稿，再导入新的剧本文档"))) return;
            this.pendingDocumentRuleset = selection.ruleset;
            this.view.openScenarioImportFilePicker("document");
            return;
        }
        if (selection.kind === "archive") {
            if (!(await this.prepareDocumentImport("请先完成或舍弃当前草稿，再导入新的素材包"))) return;
            this.pendingArchiveRuleset = selection.ruleset;
            this.view.openScenarioImportFilePicker("archive");
            return;
        }
        // 剧本包：规则集已经在弹窗里选好，直接弹文件框（房间靠它挑规则书插件）。
        this.pendingBundleRuleset = selection.ruleset;
        this.view.openScenarioImportFilePicker("bundle");
    }

    /**
     * 弹「导入剧本包」的规则集选择框；null 表示用户取消。
     *
     * 统一导入弹窗已经问过规则集，这里只服务兜底路径：编辑器里的「替换文档」直接
     * 挑到 .zip / .json 时没走过弹窗，规则集还是空的，得补问一次（取消即中止，
     * 不让它悄悄落到默认规则集）。
     */
    private pickBundleRuleset(): Promise<ScenarioBundleImportSelection | null> {
        return this.view.showBundleImportRulesetChoice(() => this.model.listScenarioImportRulesets());
    }

    /**
     * 文档 / 素材包导入共用的前置检查：确认没有会冲突的编辑器草稿，并退出编辑态。
     *
     * 返回 `false` 表示不要继续（用户取消，或得先去处理草稿）。
     */
    private async prepareDocumentImport(conflictMessage: string): Promise<boolean> {
        window.setCurrentEditingScenarioId?.(null);
        try {
            const draft = await this.model.loadDraft();
            if (draft) {
                const draftAction = await this.view.showDraftPrompt();
                if (draftAction === "cancel") return false;
                if (draftAction === "continue") {
                    this.view.openCreateModal();
                    this.view.fillDraftData?.(draft);
                    this.view.showMessage(conflictMessage);
                    return false;
                }
                await this.model.discardDraft();
            }
        } catch (error) {
            console.warn("加载剧本草稿失败", error);
        }
        return true;
    }

    /**
     * 导入素材包（zip/7z）：站内解压 → 认主剧本 → 其余文件按类型归位 → 走既有导入链路。
     *
     * 分两次请求，但压缩包只上传一次：第一次带 `select=1`，只解压并拿回主文档候选与
     * 文件清单；第二次带同一个 `job` 提交 `main` + 补充材料清单 + 模式与剧本信息。
     * 几百 MB 的原始模组包因此不会被「先选后传」传两遍，解压结果也留在任务目录里。
     *
     * 这里只负责「上传 + 解压」；后面的选择与提交在 {@link continueArchiveImport}，
     * 与「在任务卡片上点『选择主文档』继续」共用同一段流程。
     */
    private async onImportScenarioArchive(file: File): Promise<void> {
        // 规则集只对紧接着的这一次上传生效（与剧本包口径一致）：入口弹窗选过就用它，
        // 用完即清，避免下一次导入悄悄沿用上一次的选择。
        const ruleset = this.pendingArchiveRuleset || "";
        this.pendingArchiveRuleset = null;
        const lower = file.name.toLowerCase();
        if (!lower.endsWith(".zip") && !lower.endsWith(".7z")) {
            this.view.showMessage("素材包仅支持 .zip 与 .7z；单份文档请用「导入剧本文档」", true);
            return;
        }
        const fallbackTitle = file.name.replace(/\.[^.]+$/, "") || "Imported scenario";
        this.view.showConversionProgress(file.name, true);
        this.view.setImportProgressHandlers(null);
        this.view.updateConversionProgress(0, "active", "正在解压素材包");

        let selection: ScenarioArchiveSelection;
        try {
            const selecting = new FormData();
            selecting.append("file", file, file.name);
            selecting.append("select", "1");
            selection = await this.model.selectArchivePackage(
                selecting,
                (value) => this.view.updateConversionProgress(0, "active", `已上传 ${Math.round(value)}%`),
                ruleset
            );
        } catch (error) {
            this.view.updateConversionProgress(1, "error", scenarioErrorMessage(error));
            await new Promise((resolve) => window.setTimeout(resolve, 500));
            this.view.closeConversionProgress();
            this.view.showMessage(`素材包解压失败：${scenarioErrorMessage(error)}`, true);
            return;
        }
        this.view.updateConversionProgress(0, "complete", "解压完成");
        await this.continueArchiveImport(selection, { ruleset, title: fallbackTitle });
    }

    /**
     * 从任务卡片重新进入一个停在 `needs_main` 的素材包任务。
     *
     * 只带 `job` 再问一次后端：解压结果还在任务目录里，候选与文件清单都能重新拿到，
     * 不需要（也不该）让用户重新上传几百 MB 的包。拿到后与首次导入共用同一段
     * {@link continueArchiveImport}。
     */
    private async resumeArchiveImport(job: ScenarioImportJob): Promise<void> {
        this.view.showConversionProgress(job.source_filename || "素材包", true);
        this.view.setImportProgressHandlers(null);
        this.view.updateConversionProgress(0, "active", "正在读取已解压的素材");
        let selection: ScenarioArchiveSelection;
        try {
            selection = await this.model.resumeArchiveSelection(job.id);
        } catch (error) {
            this.view.closeConversionProgress();
            this.view.showMessage(`继续导入失败：${scenarioErrorMessage(error)}；可在任务卡片上点「放弃」清理这条任务`, true);
            void this.refreshImportJobs();
            return;
        }
        this.view.updateConversionProgress(0, "complete", "素材已就绪");
        await this.continueArchiveImport(selection, { title: job.source_filename || "" });
    }

    /**
     * 素材包第二段：选主文档 → 补充材料 → 导入模式 → 剧本信息 → 正式提交。
     *
     * 三条规矩：
     *
     * - `needsMain` 为真就**一定**要用户确认主文档（哪怕包里只有一份），否则任务行写着
     *   「请选择主剧本文档」却根本不弹窗；
     * - 选择阶段任何一步取消，都要把这条还没开始的 `needs_main` 任务删掉，别留 0% 僵尸行；
     * - 选择阶段任何一步抛异常，关掉进度条 + 删任务 + 说清原因（提交阶段的失败不删：
     *   任务已经在跑，用户可以重试或取消）。
     */
    private async continueArchiveImport(
        selection: ScenarioArchiveSelection,
        options: { ruleset?: string; title?: string } = {},
    ): Promise<void> {
        const ruleset = options.ruleset || "";
        const fallbackTitle = options.title || "Imported scenario";
        const jobId = selection.jobId;
        const foreground = { active: true };
        try {
            const candidates = selection.candidates || [];
            const first = candidates[0];
            if (!first) throw new Error("素材包里没有找到主剧本文档");
            let main = first.path;
            if (selection.needsMain || candidates.length > 1) {
                const picked = await this.view.showArchiveMainPicker(candidates);
                if (!picked) {
                    await this.cancelArchiveSelection(jobId);
                    return;
                }
                main = picked;
            }

            const remaining = (selection.files || []).filter((entry) => entry.path !== main);
            const supplementChoice = await this.view.showArchiveSupplementPicker(remaining);
            if (supplementChoice === "cancel") {
                await this.cancelArchiveSelection(jobId);
                return;
            }

            const choice = await this.view.showImportChoice();
            if (choice === "cancel") {
                await this.cancelArchiveSelection(jobId);
                return;
            }
            if (choice === "edit") {
                // 素材包会产出补充材料与预设人物卡，而审核草稿流程只转换单份文档，挂不了它们。
                this.view.closeConversionProgress();
                this.view.setImportProgressHandlers(null);
                this.view.showMessage("「生成审核草稿」只处理单份文档；素材包请选择直接导入或 AI 全链路导入。解压结果已保留，可在任务卡片上点「选择主文档」继续");
                void this.refreshImportJobs();
                return;
            }
            const suggestedTitle = main.split("/").pop()?.replace(/\.[^.]+$/, "") || fallbackTitle;
            const metadata = await this.view.showDirectImportMetadata({
                title: suggestedTitle,
                creator: window.currentUser?.username || "",
            });
            if (!metadata) {
                await this.cancelArchiveSelection(jobId);
                return;
            }

            // 选择阶段结束，进度条的「取消导入」从「删掉待选任务」换成「请求取消正在跑的任务」。
            this.view.setImportProgressHandlers({
                onBackground: () => {
                    foreground.active = false;
                    this.view.closeConversionProgress();
                    this.view.setImportProgressHandlers(null);
                    this.view.showMessage("导入已转入后台，可继续使用其它页面；完成后会在剧本页提示你");
                    void this.refreshImportJobs();
                },
                onCancel: async () => {
                    foreground.active = false;
                    try {
                        await this.model.cancelImportJob(jobId);
                    } catch (error) {
                        this.view.showMessage(`取消导入失败：${scenarioErrorMessage(error)}`, true);
                    }
                    this.view.closeConversionProgress();
                    this.view.setImportProgressHandlers(null);
                    this.view.showMessage("已请求取消导入；已完成的阶段会保留，重试时可复用");
                    void this.refreshImportJobs();
                },
            });
            try {
                this.view.updateConversionProgress(1, "active", choice === "ai" ? "正在通读剧本" : "正在整理素材");
                const submitting = new FormData();
                submitting.append("job", jobId);
                submitting.append("main", main);
                submitting.append("mode", choice);
                submitting.append("vision", supplementChoice.vision ? "on" : "off");
                submitting.append("supplements", JSON.stringify(supplementChoice.supplements));
                submitting.append("supplement_roles", JSON.stringify(supplementChoice.roles));
                submitting.append("title", metadata.title);
                submitting.append("author", metadata.author);
                submitting.append("creator", metadata.creator);
                submitting.append("playerCount", String(metadata.playerCount));
                submitting.append("description", metadata.description);
                submitting.append("autoPublish", metadata.autoPublish ? "1" : "");
                const started = await this.model.startArchiveImport(submitting, undefined, ruleset);
                const finished = await this.model.waitForImportJob(started.jobId, (progress) => {
                    this.importJobStates.set(progress.id, progress.status);
                    if (foreground.active) this.view.updateImportJobProgress(progress);
                });
                this.view.setImportProgressHandlers(null);
                if (foreground.active) {
                    this.view.updateConversionProgress(3, "complete", "知识库与图谱已就绪");
                    this.view.closeConversionProgress();
                }
                await this.refreshImportJobs();
                if (finished.status === "published") {
                    await this.model.loadScenarios();
                    this.renderScenarioList();
                    this.view.showMessage(`素材包已导入并自动发布：${finished.metadata?.title || metadata.title}`);
                } else if (foreground.active) {
                    await this.reviewImportJob(finished);
                } else {
                    this.view.showMessage(`后台导入完成：${finished.metadata?.title || metadata.title}，可在剧本页顶部审核并发布`);
                }
            } catch (error) {
                // 提交流水线已经开始：任务留着（可重试 / 取消），只把进度条收掉并说清原因。
                this.view.setImportProgressHandlers(null);
                foreground.active = false;
                this.view.updateConversionProgress(1, "error", scenarioErrorMessage(error));
                await new Promise((resolve) => window.setTimeout(resolve, 500));
                this.view.closeConversionProgress();
                this.view.showMessage(`素材包导入失败：${scenarioErrorMessage(error)}`, true);
                void this.refreshImportJobs();
            }
        } catch (error) {
            // 选择阶段（弹窗构造、清单格式…）任何一步抛异常都不能把用户晾在进度条上。
            await this.failArchiveSelection(jobId, error);
        }
    }

    /**
     * 取消一条还没开始的素材包任务：关进度条 → 删任务 → 刷新列表。
     *
     * 删除走 `DELETE /api/scripts/import/jobs/<id>`（只收 `needs_main` / `failed`）：
     * 只关弹窗会把一条 0% 的「请选择主剧本文档」永远留在任务列表里。
     */
    private async cancelArchiveSelection(jobId: string): Promise<void> {
        this.view.closeConversionProgress();
        this.view.setImportProgressHandlers(null);
        try {
            await this.model.deleteImportJob(jobId);
            this.importJobStates.delete(jobId);
            this.view.showMessage("已取消导入，解压出来的临时文件已清理");
        } catch (error) {
            this.view.showMessage(`已取消导入，但临时任务没删掉（${scenarioErrorMessage(error)}）；可在任务卡片上点「放弃」再试一次`, true);
        }
        await this.refreshImportJobs();
    }

    /** 选择阶段出异常：关进度条、删掉这条僵尸任务，并把可读原因告诉用户。 */
    private async failArchiveSelection(jobId: string, error: unknown): Promise<void> {
        this.view.closeConversionProgress();
        this.view.setImportProgressHandlers(null);
        try {
            await this.model.deleteImportJob(jobId);
            this.importJobStates.delete(jobId);
        } catch (cleanupError) {
            console.warn("清理未开始的素材包导入任务失败", cleanupError);
        }
        this.view.showMessage(`素材包导入中断：${scenarioErrorMessage(error)}`, true);
        await this.refreshImportJobs();
    }

    /** 导入剧本包（zip 或 JSON）：不调用 AI，校验、还原后直接发布。 */
    private async onImportScenarioBundle(file: File): Promise<void> {
        // 规则集只对紧接着的这一次上传生效；从「导入剧本文档」入口拖进来的 .zip/.json
        // 没走过入口弹窗，这里补一次选择——取消即中止，不让它悄悄落到默认规则集。
        let ruleset = this.pendingBundleRuleset;
        this.pendingBundleRuleset = null;
        if (ruleset === null) {
            const selection = await this.pickBundleRuleset();
            if (!selection) return;
            ruleset = selection.ruleset;
        }
        if (file.name.toLowerCase().endsWith(".zip")) {
            this.view.showMessage("已识别为剧本包，直接导入（不经过 AI 分析）");
        }
        this.view.showConversionProgress(file.name, false);
        this.view.setImportProgressHandlers(null);
        this.view.updateConversionProgress(0, "active", "正在校验剧本包");
        try {
            const started = await this.model.importBundle(file, ruleset);
            const finished = await this.model.waitForImportJob(started.jobId, (progress) => this.view.updateImportJobProgress(progress));
            const scenario = await this.model.publishImport(started.scriptId || finished.script_id, started.jobId);
            this.view.updateConversionProgress(3, "complete", "剧本包已导入并发布");
            this.view.closeConversionProgress();
            this.renderScenarioList();
            this.view.showMessage(`剧本包已导入并发布：${scenario.title}`);
        } catch (error) {
            this.view.updateConversionProgress(0, "error", scenarioErrorMessage(error));
            await new Promise((resolve) => window.setTimeout(resolve, 500));
            this.view.closeConversionProgress();
            this.view.showMessage(`剧本包导入失败：${scenarioErrorMessage(error)}`, true);
        }
    }

    private async onImportScenarioDocumentV2(file: File): Promise<void> {
        // 规则集只对紧接着的这一次上传生效（与剧本包 / 素材包同一口径）：入口弹窗选过
        // 就用它，用完即清，避免下一次导入悄悄沿用上一次的选择。
        const ruleset = this.pendingDocumentRuleset || "";
        this.pendingDocumentRuleset = null;
        const title = file.name.replace(/\.[^.]+$/, "") || "Imported scenario";
        const lowerName = file.name.toLowerCase();
        // 剧本包（zip / JSON）自带剧本与图谱，直接走包导入，不要进入文档解析或 AI 分析。
        if (lowerName.endsWith(".json") || lowerName.endsWith(".zip")) {
            // 类型选的是文档、实际给的是包：别让弹窗里选的规则集白选，带进剧本包流程，
            // 也就不会多弹一次规则集选择。
            if (ruleset) this.pendingBundleRuleset = ruleset;
            await this.onImportScenarioBundle(file);
            return;
        }
        // 补充材料（可选）：主剧本文档已经在手，先问要不要一起传 KP 笔记 / 时间线 /
        // 标注地图 / 玩家 handout，再决定 direct 还是 ai。取消即中止整条导入。
        const supplementChoice = await this.view.showSupplementPicker(file);
        if (supplementChoice === "cancel") return;
        const supplements = supplementChoice === "skip" ? [] : supplementChoice.files;
        const supplementRoles: ScenarioSupplementRole[] = supplementChoice === "skip" ? [] : supplementChoice.roles;
        // 识图开关只影响本次导入：跳过补充材料时无所谓（没有图片），仍按默认「启用」传。
        const visionEnabled = supplementChoice === "skip" ? true : supplementChoice.vision;
        const choice = await this.view.showImportChoice();
        if (choice === "cancel") return;
        // 直接导入 / AI 全链路导入前先让用户确认剧本基础信息，取消则中止本次导入。
        const needsJobImport = choice === "direct" || choice === "ai";
        // 「生成审核草稿」只转换主文档（不创建导入任务），补充材料无处可挂：明确提示而不是静默丢弃。
        if (!needsJobImport && supplements.length > 0) {
            this.view.showMessage(`「生成审核草稿」不会处理补充材料，已忽略所选 ${supplements.length} 份文件`);
        }
        const metadata = needsJobImport
            ? await this.view.showDirectImportMetadata({ title, creator: window.currentUser?.username || "" })
            : null;
        if (needsJobImport && !metadata) return;
        this.view.showConversionProgress(file.name, needsJobImport);
        this.view.updateConversionProgress(0, "active", choice === "ai" ? "正在通读剧本" : "正在上传文档");
        const foreground = { active: true };
        let jobId = "";
        this.view.setImportProgressHandlers({
            onBackground: () => {
                foreground.active = false;
                this.view.closeConversionProgress();
                this.view.showMessage("导入已转入后台，可继续使用其它页面；完成后会在剧本页提示你");
                void this.refreshImportJobs();
            },
            onCancel: async () => {
                foreground.active = false;
                try {
                    if (jobId) await this.model.cancelImportJob(jobId);
                } catch (error) {
                    this.view.showMessage(`取消导入失败：${scenarioErrorMessage(error)}`, true);
                }
                this.view.closeConversionProgress();
                this.view.showMessage("已请求取消导入；已完成的阶段会保留，重试时可复用");
                void this.refreshImportJobs();
            },
        });
        try {
            if (needsJobImport && metadata) {
                const form = new FormData();
                form.append("file", file, file.name);
                form.append("mode", choice);
                form.append("title", metadata.title);
                form.append("author", metadata.author);
                form.append("creator", metadata.creator);
                form.append("playerCount", String(metadata.playerCount));
                form.append("description", metadata.description);
                form.append("autoPublish", metadata.autoPublish ? "1" : "");
                // 导入弹窗里选的规则集照样发给导入任务。注意：`/api/scripts/import` 目前
                // 只读 metadata 的固定字段（title/author/description/...），**不解析**
                // `ruleset`，所以「直接导入 / AI 全链路导入」这条分支的规则集暂时只在
                // 后端补上读取后才生效（在此之前仍按站点默认规则集落盘）；真正生效的是
                // 下面的「生成审核草稿」分支——`/api/scenarios/import` 认 `ruleset_id`。
                if (ruleset) form.append("ruleset", ruleset);
                const started = await this.model.createImportJob(form, (value) => {
                    if (foreground.active) this.view.updateConversionProgress(0, "active", `已上传 ${Math.round(value)}%`);
                }, supplements, supplementRoles, visionEnabled);
                jobId = started.jobId;
                const finished = await this.model.waitForImportJob(started.jobId, (progress) => {
                    this.importJobStates.set(progress.id, progress.status);
                    if (foreground.active) this.view.updateImportJobProgress(progress);
                });
                this.view.setImportProgressHandlers(null);
                if (foreground.active) {
                    this.view.updateConversionProgress(3, "complete", "知识库与图谱已就绪");
                    this.view.closeConversionProgress();
                }
                await this.refreshImportJobs();
                if (finished.status === "published") {
                    // 勾选了「完成后自动发布」：后台已经落盘，这里只需刷新列表。
                    await this.model.loadScenarios();
                    this.renderScenarioList();
                    this.view.showMessage(`剧本已导入并自动发布：${finished.metadata?.title || metadata.title}`);
                } else if (foreground.active) {
                    await this.reviewImportJob(finished);
                } else {
                    this.view.showMessage(`后台导入完成：${finished.metadata?.title || metadata.title}，可在剧本页顶部审核并发布`);
                }
                return;
            }

            // Review mode keeps the existing editor flow, but the choice is
            // made before parsing starts and the source can be replaced by
            // selecting another document if the generated draft is unsuitable.
            this.view.updateConversionProgress(0, "complete");
            this.view.updateConversionProgress(1, "active", "正在提取章节");
            const converted = await this.model.convertScriptFile(file, title, ruleset);
            this.view.updateConversionProgress(1, "complete");
            this.view.updateConversionProgress(2, "complete", "草稿已生成，等待审核");
            this.view.updateConversionProgress(3, "complete");
            this.view.closeConversionProgress();
            await this.view.openCreateModal();
            this.view.fillDraftData(converted);
            this.view.setImportReviewReadOnly(true);
            this.view.showMessage("已进入审核模式：可重新上传文档替换草稿，或检查后发布。");
        } catch (error) {
            this.view.setImportProgressHandlers(null);
            foreground.active = false;
            this.view.updateConversionProgress(1, "error", scenarioErrorMessage(error));
            await new Promise((resolve) => window.setTimeout(resolve, 500));
            this.view.closeConversionProgress();
            this.view.showMessage(`剧本导入失败：${scenarioErrorMessage(error)}`, true);
            void this.refreshImportJobs();
        }
    }

    /** 后台任务卡片「查看进度 / 审核并发布 / 选择主文档」。 */
    private async onImportJobOpen(job: ScenarioImportJob): Promise<void> {
        if (job.status === "done") {
            await this.reviewImportJob(job);
            return;
        }
        if (job.status === "needs_main") {
            // 素材包停在「等选主文档」：重新打开选择器继续原来的流程，而不是盯着 0% 轮询。
            await this.resumeArchiveImport(job);
            return;
        }
        if (job.status === "failed" || job.status === "cancelled") {
            this.view.showMessage(job.error || "该导入任务已结束，可点击「重试」继续（已完成的阶段会复用）", true);
            return;
        }
        // 仍在后台跑：重新贴回进度弹窗，并继续轮询直到结束。
        this.view.showConversionProgress(job.source_filename || "剧本文档");
        this.view.updateImportJobProgress(job);
        this.view.setImportProgressHandlers({
            onBackground: () => { this.view.closeConversionProgress(); this.view.setImportProgressHandlers(null); },
            onCancel: async () => {
                try { await this.model.cancelImportJob(job.id); } catch (error) { this.view.showMessage(scenarioErrorMessage(error), true); }
                this.view.closeConversionProgress();
                this.view.setImportProgressHandlers(null);
                void this.refreshImportJobs();
            },
        });
        try {
            const finished = await this.model.waitForImportJob(job.id, (progress) => this.view.updateImportJobProgress(progress));
            this.view.closeConversionProgress();
            this.view.setImportProgressHandlers(null);
            await this.refreshImportJobs();
            if (finished.status === "done") await this.reviewImportJob(finished);
        } catch (error) {
            this.view.closeConversionProgress();
            this.view.setImportProgressHandlers(null);
            this.view.showMessage(`后台导入任务结束：${scenarioErrorMessage(error)}`, true);
            void this.refreshImportJobs();
        }
    }

    private async onImportJobRetry(job: ScenarioImportJob): Promise<void> {
        try {
            await this.model.retryImportJob(job.id, job.current_stage !== "pending" ? job.current_stage : undefined);
            this.view.showMessage("已重新开始导入，已完成的阶段会直接复用");
            await this.refreshImportJobs();
        } catch (error) {
            this.view.showMessage(`重试失败：${scenarioErrorMessage(error)}`, true);
        }
    }

    /**
     * 放弃一条导入任务：删任务目录，以及已经写入的向量、知识索引和半成品剧本。
     *
     * 两种任务走两个端点（后端的状态守卫不同）：`needs_main` 停在解压完成、什么都还没
     * 写，走 `DELETE /import/jobs/<id>`；failed / cancelled 可能已经写过向量，走既有的
     * `DELETE /import/<id>` 顺带清理知识库。
     */
    private async onImportJobAbandon(job: ScenarioImportJob): Promise<void> {
        const awaitingMain = job.status === "needs_main";
        const confirmed = await window.TrpgDialog?.confirm({
            title: awaitingMain ? "放弃这次素材包导入" : "放弃这次导入",
            message: awaitingMain
                ? "将删除这个素材包已经解压出来的临时文件（还没开始导入，不会有任何剧本内容落盘）。确定放弃吗？"
                : "将删除这次导入的临时文件、已生成的向量与知识索引，之后无法恢复。确定放弃吗？",
            confirmText: "放弃",
            danger: true,
        });
        if (!confirmed) return;
        try {
            if (awaitingMain) await this.model.deleteImportJob(job.id);
            else await this.model.abandonImportJob(job.id);
            this.importJobStates.delete(job.id);
            await this.refreshImportJobs();
            this.view.showMessage(awaitingMain ? "已放弃这次素材包导入，解压出的临时文件已清理" : "已放弃本次导入，已导入的临时内容与向量已清理");
        } catch (error) {
            this.view.showMessage(`放弃导入失败：${scenarioErrorMessage(error)}`, true);
        }
    }

    /** 后台导入完成后的审核与发布：用户可修改基础信息，确认后落盘。 */
    private async reviewImportJob(job: ScenarioImportJob): Promise<void> {
        if (this.reviewingJobs.has(job.id)) return;
        let current = job;
        if (!current.preview) {
            try { current = await this.model.getImportJob(job.id); } catch { /* 下面统一提示 */ }
        }
        if (!current.preview) {
            this.view.showMessage("导入已完成，但预览数据缺失；请在任务卡片上点击「重试」重新生成", true);
            return;
        }
        const preview = current.preview;
        this.reviewingJobs.add(job.id);
        try {
            const edited = await this.view.showImportReview(preview, current);
            if (!edited) return;
            await this.model.saveImportPreview(current.id, { ...preview, ...edited });
            const scenario = await this.model.publishImport(current.script_id, current.id);
            await this.model.loadScenarios();
            this.renderScenarioList();
            await this.refreshImportJobs();
            this.view.showMessage(`剧本已发布：${scenario.title}`);
        } catch (error) {
            this.view.showMessage(`发布失败：${scenarioErrorMessage(error)}`, true);
        } finally {
            this.reviewingJobs.delete(job.id);
        }
    }

    private async onImportScenarioDocument(file: File): Promise<void> {
        const extension = file.name.toLowerCase().split(".").pop() || "";
        if (!["doc", "docx", "pdf", "txt", "md", "markdown", "text"].includes(extension)) {
            this.view.showMessage("仅支持 doc、docx、txt、md 文档", true);
            return;
        }
        this.view.showConversionProgress(file.name);
        this.view.updateConversionProgress(0, "active");
        try {
            await new Promise((resolve) => window.setTimeout(resolve, 120));
            this.view.updateConversionProgress(0, "complete");
            this.view.updateConversionProgress(1, "active");
            const title = file.name.replace(/\.[^.]+$/, "") || "Imported scenario";
            const converted = await this.model.convertScriptFile(file, title);
            this.view.updateConversionProgress(1, "complete");
            this.view.updateConversionProgress(2, "active");
            await new Promise((resolve) => window.setTimeout(resolve, 120));
            this.view.updateConversionProgress(2, "complete");
            this.view.updateConversionProgress(3, "active");
            await new Promise((resolve) => window.setTimeout(resolve, 120));
            this.view.updateConversionProgress(3, "complete");
            await new Promise((resolve) => window.setTimeout(resolve, 180));
            this.view.closeConversionProgress();
            const choice = await this.view.showImportChoice();
            if (choice === "cancel") return;
            if (choice === "direct") {
                const created = await this.model.createScenario(converted);
                await this.model.updateScenario(created.id, { ...converted, id: created.id });
                this.renderScenarioList();
                this.view.showMessage("文档已直接导入并完成知识库向量化");
                return;
            }
            await this.view.openCreateModal();
            this.view.fillDraftData(converted);
            const conversionStatus = (converted as ScenarioInput & { conversion?: { ai?: { status?: string } } }).conversion?.ai?.status;
            this.view.showMessage(conversionStatus === "fallback"
                ? "AI 转换暂时超时，已使用本地结构化结果填入创建剧本窗口，请检查后发布"
                : "文档转换完成，已填入创建剧本窗口，请检查后发布");
        } catch (error) {
            this.view.updateConversionProgress(1, "error", scenarioErrorMessage(error));
            await new Promise((resolve) => window.setTimeout(resolve, 500));
            this.view.closeConversionProgress();
            this.view.showMessage(`剧本文档转换失败：${scenarioErrorMessage(error)}`, true);
        }
    }

    private async onSaveDraft(): Promise<void> {
        try { await this.model.saveDraft(this.view.getDraftData()); this.view.showMessage("剧本草稿已保存"); }
        catch (error) { this.view.showMessage(scenarioErrorMessage(error), true); }
    }

    /** 用户在关闭编辑器的草稿确认框中选择「不保留」时删除已有草稿。 */
    private async onDiscardDraft(): Promise<void> {
        try { await this.model.discardDraft(); } catch { /* 草稿可能本就不存在，忽略即可 */ }
    }

    private async onSaveScenario(): Promise<void> {
        try {
            const scenarioData = this.view.getFormData();
            const scenario = await this.model.createScenario(scenarioData);
            await this.model.discardDraft().catch(() => undefined);

            const coverUrl = inputValue("scenarioCoverUrl");
            await this.renameScenarioCover(scenario, coverUrl);
            scenarioData.cover = scenario.cover || "";
            const savedScenario = await this.model.updateScenario(scenario.id, {
                ...scenarioData,
                id: scenario.id,
            });

            const scenarioIndex = this.model.scenarios.findIndex((item) => item.id === scenario.id);
            if (scenarioIndex !== -1) {
                this.model.scenarios[scenarioIndex] = savedScenario;
                this.model.saveScenarios();
            }

            this.renderScenarioList();
            this.view.closeModal();
            this.view.showMessage("剧本保存成功");

            setTimeout(() => {
                location.reload();
            }, 1000);
        } catch (error) {
            console.error("保存剧本时出错:", error);
            this.view.showMessage(scenarioErrorMessage(error), true);
        }
    }

    /**
     * 导出剧本包：后端把剧本、图谱与资产打成一个 zip，这里只负责触发下载。
     * 导出不经过后台导入任务，属同步请求；大剧本的下载耗时由浏览器进度条体现。
     */
    private async onExportScenario(id: number): Promise<void> {
        const scenario = this.model.getScenario(id);
        if (!scenario) {
            this.view.showMessage("剧本不存在", true);
            return;
        }
        this.view.showMessage(`正在打包「${scenario.title}」…`);
        try {
            const { blob, filename } = await this.model.downloadScenarioPackage(id);
            const name = filename || `${scenario.title || "scenario"}.zip`;
            const url = URL.createObjectURL(blob);
            const link = document.createElement("a");
            link.href = url;
            link.download = name;
            document.body.appendChild(link);
            link.click();
            link.remove();
            window.setTimeout(() => URL.revokeObjectURL(url), 1000);
            this.view.showMessage(`剧本包已开始下载：${name}`);
        } catch (error) {
            this.view.showMessage(`导出剧本包失败：${scenarioErrorMessage(error)}`, true);
        }
    }

    private async onPreviewScenario(id: number): Promise<void> {
        const scenario = this.model.getScenario(id);
        if (scenario) {
            try {
                this.view.previewScenario(scenario, await this.model.getKnowledgeStats(id));
            } catch {
                this.view.previewScenario(scenario, { vector_count: 0, backend: "unknown" });
            }
        } else {
            this.view.showMessage("剧本不存在", true);
        }
    }

    private async onEditScenario(id: number): Promise<void> {
        const scenario = this.model.getScenario(id);
        if (!scenario) {
            this.view.showMessage("剧本不存在", true);
            return;
        }

        // 直接导入的剧本与其他剧本共用同一个编辑界面（含场景卡、触发器资源库等）；
        // 区别只在后端：仅修改基础信息时不会升版本、也不会重新嵌入。
        window.setCurrentEditingScenarioId?.(id);
        this.view.openEditModal(scenario);

        const saveButton = document.getElementById("saveScenario");
        if (!saveButton) return;

        saveButton.removeEventListener("click", this.view.saveScenarioHandler);
        const restoreCreateHandler = () => {
            // 编辑流程结束后恢复“保存并发布”按钮的默认创建行为，避免残留的编辑
            // 回调与新建监听器同时触发，导致一次点击被重复提交。
            saveButton.onclick = null;
            saveButton.addEventListener("click", this.view.saveScenarioHandler);
        };
        saveButton.onclick = () => {
            void runSaveButtonCooldown(saveButton, async () => {
                const complete = () => {
                    restoreCreateHandler();
                    this.renderScenarioList();
                    this.view.closeModal();
                    this.view.showMessage("剧本更新成功");
                };
                let scenarioData: ScenarioInput | null = null;
                try {
                    scenarioData = this.view.getFormData();
                    const tempScenario: Pick<Scenario, "id" | "cover" | "title"> = {
                        id,
                        title: scenarioData.title,
                        cover: scenarioData.cover || "",
                    };
                    await this.renameScenarioCover(tempScenario, scenarioData.cover || "");
                    scenarioData.cover = tempScenario.cover || "";

                    const updatedScenario = await this.model.updateScenario(id, scenarioData);
                    void updatedScenario;
                    complete();
                } catch (error) {
                    const blockers = publishBlockerDetail(error);
                    if (blockers && scenarioData) {
                        const confirmed = await window.TrpgDialog?.confirm({
                            title: "世界树校验未通过",
                            message: publishBlockerMessage(blockers),
                            confirmText: "强制发布",
                            danger: true,
                        });
                        if (confirmed) {
                            try {
                                await this.model.updateScenario(id, { ...scenarioData, force_narrative: true });
                                complete();
                                return;
                            } catch (retryError) {
                                console.error("强制发布剧本时出错:", retryError);
                                this.view.showMessage(scenarioErrorMessage(retryError), true);
                                restoreCreateHandler();
                                return;
                            }
                        }
                        restoreCreateHandler();
                        return;
                    }
                    console.error("更新剧本时出错:", error);
                    this.view.showMessage(scenarioErrorMessage(error), true);
                    restoreCreateHandler();
                }
            });
        };
    }

    private onPlayScenario(id: number): void {
        window.switchMainTab?.("save");
        void window.openCreateRoomWithScenario?.(id);
    }

    private async onDeleteScenario(id: number): Promise<void> {
        const confirmed = await window.TrpgDialog?.confirm({
            title: "删除剧本",
            message: "确定要删除这个剧本吗？",
            confirmText: "删除",
            danger: true,
        });
        if (!confirmed) return;

        try {
            const result = await this.model.deleteScenario(id);
            this.renderScenarioList();
            if (result.archived) {
                this.view.showMessage(`该剧本仍被 ${result.activeRooms} 个进行中的房间使用，已归档并从列表隐藏；归档/删除这些房间后再删除，才会彻底清理知识库`);
            } else {
                this.view.showMessage("剧本删除成功，知识库向量与索引已一并清理");
            }
        } catch (error) {
            console.error("删除剧本时出错:", error);
            this.view.showMessage(`删除剧本失败: ${scenarioErrorMessage(error)}`, true);
        }
    }

    private async onBatchDeleteScenarios(ids: number[]): Promise<void> {
        let deleted = 0;
        let archived = 0;
        const failures: string[] = [];
        for (const id of ids) {
            try {
                const result = await this.model.deleteScenario(id);
                if (result.archived) archived += 1;
                else deleted += 1;
            } catch (error) {
                failures.push(scenarioErrorMessage(error));
                console.error(`批量删除剧本 ${id} 失败:`, error);
            }
        }
        this.renderScenarioList();
        if (failures.length === 0) {
            const archivedHint = archived > 0 ? `，${archived} 个仍被房间使用已归档（知识库保留）` : "";
            this.view.showMessage(`已删除 ${deleted} 个剧本${archivedHint}`);
        } else {
            this.view.showMessage(`已删除 ${deleted} 个剧本，${failures.length} 个失败。\n\n失败详情:\n${failures.join("\n")}`, true);
        }
    }

    async renameScenarioCover<T extends Pick<Scenario, "id" | "cover"> & Partial<Pick<Scenario, "title">>>(
        scenario: T,
        coverUrl: string,
    ): Promise<T> {
        // 无封面（或封面地址不在受支持的目录下）时统一按「无封面」处理，
        // 由前端渲染剧本名文字封面；项目已不再有内置默认封面图。
        if (!coverUrl || (!coverUrl.startsWith("/assets/scenarios/") && !coverUrl.startsWith("/assets/scenario_covers/"))) {
            scenario.cover = "";
            return scenario;
        }

        try {
            const oldCoverPath = coverUrl.startsWith("/assets/scenarios/")
                ? coverUrl.replace("/assets/scenarios/", "")
                : coverUrl.replace("/assets/scenario_covers/", "scenario-covers/");
            if (!oldCoverPath) {
                scenario.cover = "";
                return scenario;
            }

            const newCoverPath = `scenario-${scenario.id}/cover.png`;

            if (oldCoverPath === newCoverPath) {
                scenario.cover = `/assets/scenarios/${newCoverPath}`;
                return scenario;
            }

            const data = await TrpgApi.post<ApiResponse>("/api/scenarios/cover/rename", {
                old_path: oldCoverPath,
                new_path: newCoverPath,
            });

            scenario.cover = data.success
                ? `/assets/scenarios/${newCoverPath}`
                : "";
        } catch (error) {
            console.error("重命名封面文件时出错:", error);
            scenario.cover = "";
        }

        return scenario;
    }
}

function inputValue(id: string): string {
    return (document.getElementById(id) as HTMLInputElement | HTMLTextAreaElement | null)?.value || "";
}

function scenarioErrorMessage(error: unknown): string {
    return error instanceof Error ? error.message : String(error);
}

interface PublishBlockerDetail {
    errors?: number;
    needs_review?: number;
    issues?: { message?: string }[];
}

/** 后端以 `code=narrative_publish_blocked` 标记世界树校验拦截（§14.2 硬闸门）。 */
function publishBlockerDetail(error: unknown): PublishBlockerDetail | null {
    const candidate = error as { code?: string; detail?: unknown } | null;
    if (!candidate || candidate.code !== "narrative_publish_blocked") return null;
    return candidate.detail && typeof candidate.detail === "object"
        ? (candidate.detail as PublishBlockerDetail)
        : {};
}

function publishBlockerMessage(detail: PublishBlockerDetail): string {
    const errors = Number(detail.errors ?? 0);
    const review = Number(detail.needs_review ?? 0);
    const parts: string[] = [];
    if (errors > 0) parts.push(`${errors} 条校验错误`);
    if (review > 0) parts.push(`${review} 项可见性待复核`);
    const first = detail.issues?.find((issue) => issue.message)?.message;
    const head = `世界树尚有${parts.join("、") || "未解决的问题"}。`;
    const tail = first ? `\n首个问题：${first}` : "";
    return `${head}${tail}\n\n强制发布会写入日志，玩家侧可能出现剧本断裂或未复核的隐藏内容。`;
}

window.ScenarioController = ScenarioController;
