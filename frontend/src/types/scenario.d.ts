type ScenarioTriggerContentMode = "text" | "richtext" | "image" | "file";
type TriggerResourceType = "image" | "video" | "audio" | "richtext" | "file";
type TriggerVisibility = "kp_only" | "player_visible";
/** 补充材料的可见对象：给 KP（含剧透）还是给玩家（handout）。 */
type ScenarioSupplementRole = "kp" | "player";
/**
 * 补充材料的选择结果：跳过、取消，或逐份文件与实际角色。
 * `vision` 是「本次导入启用识图」：默认 true，用户勾了「不启用识图」时为 false
 * （后端只把它写进本次任务的 metadata，不改任何全局设置）。
 */
type ScenarioSupplementSelection =
    | { files: File[]; roles: ScenarioSupplementRole[]; vision: boolean }
    | "skip"
    | "cancel";

/** 素材包（zip/7z）里的一个文件；`kind` 与默认角色由后端按扩展名推断。 */
interface ScenarioArchiveFile {
    path: string;
    name: string;
    size: number;
    kind: "image" | "character_card" | "text" | "document" | "other";
    role: ScenarioSupplementRole;
}

/**
 * 素材包解压结果（POST /api/scripts/import/archive）。
 *
 * 多候选（包里有多份 PDF/DOCX）时后端不替用户猜：`needsMain` 为真、`candidates`
 * 是全部候选，前端让用户选完再带 `main` + `job` 提交同一个任务。
 */
interface ScenarioArchiveSelection {
    jobId: string;
    scriptId: number;
    needsMain: boolean;
    candidates: Array<{ path: string; name: string; size: number }>;
    files: ScenarioArchiveFile[];
}

/** 素材包补充材料清单：勾选的相对路径 + 逐份角色 + 本次是否启用识图。 */
type ScenarioArchiveSupplementSelection =
    | { supplements: string[]; roles: ScenarioSupplementRole[]; vision: boolean }
    | "cancel";

interface ResourceRef {
    type: TriggerResourceType;
    path: string;
    url: string;
    alt: string;
    mime: string;
    size: number;
    hash: string;
    /** 稳定素材 ID（§8.6）：替换文件后保持不变，触发器引用不失效。 */
    asset_id?: string;
    /** 被剧本触发器 / 世界树引用的次数（列表接口返回）。 */
    used_by?: number;
    content?: string;
    /** 服务端派生：缩略图（长边 640），图片上传时生成。 */
    thumb_path?: string;
    thumb_url?: string;
    /** 服务端派生：视频 poster 与时长，依赖 ffmpeg/ffprobe。 */
    poster_path?: string;
    poster_url?: string;
    width?: number;
    height?: number;
    duration_ms?: number;
}

interface TriggerCondition {
    type: "scene_enter" | "event_triggered" | "clue_found" | "npc_dialogue" | "player_action" | "custom";
    sceneId?: string;
    eventId?: string;
    clueId?: string;
    npcId?: string;
    keyword?: string;
    naturalLanguage?: string;
}

interface Attachment {
    triggerId: string;
    resourceRef: ResourceRef;
    condition: TriggerCondition;
    relatedCards?: string[];
    spoilerLevel: number;
    visibility: TriggerVisibility;
    repeatable: boolean;
    priority: number;
    enabled: boolean;
    note?: string;
}

interface TriggerCard {
    id: string;
    scriptId: string;
    scriptVersion: string;
    cardType: "trigger";
    sceneId?: string;
    spoilerLevel: number;
    visibility: TriggerVisibility;
    unlockCondition?: string;
    text: string;
    attachments: Attachment[];
    metadata: Record<string, unknown>;
}
type ScenarioModuleType = "opening" | "background" | "public_info" | "preparation" | "timeline" | "scene" | "ending" | "monster" | "npc" | "custom";

interface ScenarioModuleTimelineEntry {
    id: string;
    time_point: string;
    event: string;
}

interface ScenarioModuleInputItem {
    id: string;
    label: string;
    value: string;
    send_to_ai: boolean;
}

interface ScenarioModuleWeaponRow {
    name: string;
    skill: string;
    damage: string;
    range: string;
    attacks: string;
    ammo: string;
    malfunction: string;
    note: string;
}

interface ScenarioModuleSkillRow {
    name: string;
    base: string;
}

interface ScenarioTrigger {
    id: number;
    display_name: string;
    keyword: string;
    condition: string;
    content_mode: ScenarioTriggerContentMode;
    content?: string | undefined;
    asset_name?: string | undefined;
    asset_mime?: string | undefined;
    asset_size?: number | undefined;
    asset_path?: string | undefined;
    asset_url?: string | undefined;
    asset_data_url?: string | undefined;
    spoiler_level?: number | undefined;
    visibility?: TriggerVisibility | undefined;
    repeatable?: boolean | undefined;
    priority?: number | undefined;
    enabled?: boolean | undefined;
}

interface ScenarioModule {
    id: string;
    module_type: ScenarioModuleType;
    title: string;
    summary: string;
    content?: string | undefined;
    notes?: string | undefined;
    visibility?: "public" | "kp" | undefined;
    send_to_ai?: boolean | undefined;
    code?: string | undefined;
    scene_id?: number | undefined;
    ending_id?: number | undefined;
    triggers?: ScenarioTrigger[] | undefined;
    attachments?: Attachment[] | undefined;
    timeline_entries?: ScenarioModuleTimelineEntry[] | undefined;
    open_ending?: boolean | undefined;
    fixed_opening?: boolean | undefined;
    inputs?: ScenarioModuleInputItem[] | undefined;
    attributes?: Record<string, string> | undefined;
    battle?: Record<string, string> | undefined;
    skills?: ScenarioModuleSkillRow[] | undefined;
    weapons?: ScenarioModuleWeaponRow[] | undefined;
}

type ScenarioMapMarkerVisibility = "public" | "kp";

interface ScenarioMapMarkerType {
    id: string;
    label: string;
    color: string;
    description: string;
    visibility: ScenarioMapMarkerVisibility;
}

interface ScenarioMapMarker {
    id: string;
    /** 标记类型 id；为空时使用标记自身的可见性与颜色。 */
    type: string;
    label: string;
    /** 底图原始像素坐标（左上角）。 */
    x: number;
    y: number;
    w: number;
    h: number;
    visibility: ScenarioMapMarkerVisibility;
    /** 关联的兴趣点节点 id；批量回写时写入 poi.geometry.marker_id。 */
    poi_id?: string;
}

interface ScenarioSceneMapConfig {
    background_url: string;
    background_asset_id?: string;
    width: number;
    height: number;
    /** 人工标定：底图上一格的像素大小。0 表示未标定。 */
    cell_px: number;
    /** 人工标定：锚点格的左上角在底图原始像素中的位置。 */
    offset_x: number;
    offset_y: number;
    marker_types: ScenarioMapMarkerType[];
    markers: ScenarioMapMarker[];
}

/** 场景模块 id → 该场景的地图底图、标定与标记。 */
type ScenarioMapConfig = Record<string, ScenarioSceneMapConfig>;

interface Scenario {
    id: number;
    scenario_version?: string;
    /** 规则与剧本绑定；历史/导入剧本缺省为 coc7。 */
    ruleset_id?: string;
    title: string;
    author: string;
    playerCount: number;
    notes?: string;
    allow_open_ending?: boolean;
    accept_room_images?: boolean;
    modules?: ScenarioModule[];
    /** 剧本地图编辑器：场景底图、人工标定与 DM/玩家标记。 */
    map_config?: ScenarioMapConfig;
    cover?: string;
    owner_id?: string | number;
    public_id?: string;
    creator_username?: string;
    createdAt?: string;
    updatedAt?: string;
    user_id?: string | number;
    trigger_cards?: TriggerCard[];
    /** 文档「直接导入」的剧本不含可编辑场景卡，此标记用于前端禁用编辑。 */
    import_mode?: "direct" | "review" | string;
}

type ScenarioInput = Omit<Scenario, "id" | "createdAt" | "updatedAt" | "owner_id"> & {
    id?: number;
    /** 世界树校验未通过时，作者确认后强制发布。 */
    force_narrative?: boolean;
};

interface ScenarioModelConstructor {
    new(): ScenarioModel;
}

interface ScenarioModel {
    scenarios: Scenario[];
    apiBaseUrl: string;
    userId: string | number | null;
    isAuthenticated: boolean;
    getCurrentUserId(): string | number | null;
    checkAuthStatus(): Promise<boolean>;
    init(): Promise<Scenario[]>;
    loadScenarios(): Promise<Scenario[]>;
    createScenario(scenarioData: ScenarioInput): Promise<Scenario>;
    updateScenario(id: number, scenarioData: ScenarioInput): Promise<Scenario>;
    deleteScenario(id: number): Promise<{ deleted: boolean; archived: boolean; activeRooms: number }>;
    getScenario(id: number): Scenario | undefined;
    getScenarios(): Scenario[];
    saveScenarios(): void;
    convertScript(text: string, title?: string): Promise<ScenarioInput>;
    /** 把文档转成可审核的剧本草稿；`ruleset` 随表单发给 `/api/scenarios/import`（`ruleset_id`）。 */
    convertScriptFile(file: File, title?: string, ruleset?: string): Promise<ScenarioInput>;
    getKnowledgeStats(id: number): Promise<{ scenario_id: number; version: string; vector_count: number; path: string; backend: string }>;
    createImportJob(formData: FormData, onProgress?: (value: number) => void, supplements?: File[], supplementRoles?: ScenarioSupplementRole[], vision?: boolean): Promise<ScenarioImportStart>;
    /** 素材包第一步：只解压并拿候选（不开始导入），大包因此只上传一次；`ruleset` 随包上传。 */
    selectArchivePackage(formData: FormData, onProgress?: (value: number) => void, ruleset?: string): Promise<ScenarioArchiveSelection>;
    /** 素材包第二步：带 job + main + 补充材料清单正式提交，返回已创建的导入任务。 */
    startArchiveImport(formData: FormData, onProgress?: (value: number) => void, ruleset?: string): Promise<ScenarioArchiveSelection>;
    /**
     * 重新拿到一个 `needs_main` 任务已解压的候选与文件清单（不重传压缩包）。
     * 用于「关掉弹窗 / 刷新页面后，从任务卡片上继续选主文档」。
     */
    resumeArchiveSelection(jobId: string): Promise<ScenarioArchiveSelection>;
    /** 删除一条还没开始的任务（needs_main / failed）；进行中的任务后端会拒绝。 */
    deleteImportJob(id: string): Promise<void>;
    importBundle(file: File, ruleset?: string): Promise<ScenarioImportStart & { preview: ScenarioInput }>;
    /** 剧本包导入可选的规则集（GET /api/scenario-import/rulesets）。 */
    listScenarioImportRulesets(): Promise<ScenarioImportRuleset[]>;
    /** 下载剧本包 zip（剧本 + 图谱 + 资产）；返回 blob 与建议文件名。 */
    downloadScenarioPackage(id: number | string): Promise<{ blob: Blob; filename: string }>;
    getImportJob(id: string): Promise<ScenarioImportJob>;
    abandonImportJob(id: string): Promise<void>;
    publishImport(scriptId: number, jobId: string): Promise<Scenario>;
    waitForImportJob(id: string, onProgress?: (job: ScenarioImportJob) => void): Promise<ScenarioImportJob>;
    loadDraft(): Promise<ScenarioInput | null>;
    saveDraft(scenarioData: ScenarioInput): Promise<ScenarioInput>;
    discardDraft(): Promise<void>;
    listTriggerAssets(id: number): Promise<ResourceRef[]>;
    uploadTriggerAssets(id: number, files: File[], alt: string[]): Promise<ResourceRef[]>;
    updateTriggerAsset(id: number, assetId: string, patch: Partial<ResourceRef>): Promise<ResourceRef>;
    deleteTriggerAsset(id: number, assetId: string): Promise<void>;
    createTriggerCard(id: number, card: Omit<TriggerCard, "scriptId" | "scriptVersion">): Promise<TriggerCard>;
}

interface ScenarioViewHandlers {
    onCreateScenarioClick(): void;
    onImportScenarioEntryClick(): Promise<void>;
    onImportScenarioDocument(file: File): Promise<void>;
    onImportScenarioBundle(file: File): Promise<void>;
    /** 导入素材包（zip/7z）：解压 → 选主剧本 → 其余文件按类型归位后走普通导入。 */
    onImportScenarioArchive?(file: File): Promise<void>;
    onSaveScenario(): Promise<void>;
    onSaveDraft(): Promise<void>;
    onDiscardDraft(): Promise<void>;
    onPreviewScenario(id: number): void;
    /** 导出剧本包：下载包含剧本、图谱与资产的 zip。 */
    onExportScenario?(id: number): Promise<void>;
    onEditScenario(id: number): void;
    onPlayScenario(id: number): void;
    onDeleteScenario(id: number): Promise<void>;
    onBatchDeleteScenarios(ids: number[]): Promise<void>;
    /** 后台导入任务卡片：查看进度 / 审核发布 / 重试。 */
    onImportJobOpen?(job: ScenarioImportJob): Promise<void>;
    onImportJobRetry?(job: ScenarioImportJob): Promise<void>;
    /** 放弃失败/已取消的任务：清理任务目录、已写入的向量与知识索引。 */
    onImportJobAbandon?(job: ScenarioImportJob): Promise<void>;
}

interface RulesetOption {
    id: string;
    display_name: string;
    state: string;
    selectable: boolean;
    reason?: string;
    reason_code?: string;
}

interface ScenarioImportProgressHandlers {
    /** 把当前前台导入转入后台（关闭进度弹窗，任务继续在服务端跑）。 */
    onBackground?(): void;
    /** 取消当前导入；服务端会在下一个阶段/窗口边界退出。 */
    onCancel?(): Promise<void> | void;
}

interface ScenarioViewConstructor {
    new(): ScenarioView;
}

interface ScenarioView {
    scenarioList: HTMLElement;
    saveScenarioHandler: () => Promise<void>;
    setEventHandlers(handlers: ScenarioViewHandlers): void;
    renderScenarioList(scenarios: Scenario[]): void;
    renderImportJobs(jobs: ScenarioImportJob[]): void;
    openCreateModal(): Promise<void>;
    openEditModal(scenario: Scenario): void;
    fillDraftData(draft: ScenarioInput): void;
    setImportReviewReadOnly(readonly: boolean): void;
    showDraftPrompt(): Promise<"continue" | "discard" | "cancel">;
    closeModal(): void;
    previewScenario(scenario: Scenario, knowledge?: { vector_count?: number; path?: string; backend?: string }): void;
    /**
     * 剧本导入弹窗：规则集与导入类型在同一个对话框里选，返回 `{kind, ruleset}`；
     * `null` 表示取消（调用方不要再弹文件选择框）。`world` 是 FVTT 世界包，
     * 仍交给插件弹层处理。
     */
    openScenarioImportDialog(loadRulesets: () => Promise<ScenarioImportRuleset[]>): Promise<ScenarioImportDialogSelection | null>;
    /** 按导入类型打开对应的隐藏文件选择框；accept 跟着类型走。 */
    openScenarioImportFilePicker(kind: ScenarioImportKind): boolean;
    /**
     * 素材包主剧本文档选择：候选多于一份时由用户挑，返回所选相对路径；
     * `null` 表示取消（调用方不要再提交这个任务）。
     */
    showArchiveMainPicker(candidates: Array<{ path: string; name: string; size: number }>): Promise<string | null>;
    /** 素材包补充材料清单：默认全选，逐份可改「给 KP / 给玩家」，并沿用识图开关。 */
    showArchiveSupplementPicker(files: ScenarioArchiveFile[]): Promise<ScenarioArchiveSupplementSelection>;
    /**
     * 兜底补问一次规则集（文档入口挑到 .zip / .json 时用）；null 表示取消（不再弹文件选择框）。
     */
    showBundleImportRulesetChoice(loadRulesets: () => Promise<ScenarioImportRuleset[]>): Promise<ScenarioBundleImportSelection | null>;
    showImportChoice(): Promise<"edit" | "direct" | "ai" | "cancel">;
    /** 补充材料弹窗：主剧本 + 若干补充文件，逐份选择「给 KP / 给玩家」。 */
    showSupplementPicker(mainFile: File): Promise<ScenarioSupplementSelection>;
    showDirectImportMetadata(defaults: { title: string; creator: string }): Promise<{ title: string; author: string; creator: string; playerCount: number; description: string; autoPublish: boolean } | null>;
    showImportReview(preview: ScenarioInput, job: ScenarioImportJob): Promise<{ title: string; author: string; playerCount: number; notes: string } | null>;
    getFormData(): ScenarioInput;
    showMessage(message: string, isError?: boolean): void;
    showConversionProgress(fileName: string, allowBackground?: boolean): void;
    setImportProgressHandlers(handlers: ScenarioImportProgressHandlers | null): void;
    updateConversionProgress(stage: number, state: "pending" | "active" | "complete" | "error", detail?: string): void;
    updateImportJobProgress(job: ScenarioImportJob): void;
    closeConversionProgress(): void;
}

/**
 * 导入任务状态。`needs_main` 是素材包专用：包已解开、等用户确认哪份是主剧本，
 * 此时任务既不在跑也不会推进——点开要重新打开主文档选择器，放弃要能把它删掉。
 */
type ScenarioImportStatus = "pending" | "needs_main" | "parsing" | "reviewing" | "normalizing" | "graphing" | "chunking" | "extracting" | "merging" | "carding" | "summarizing" | "embedding" | "done" | "failed" | "cancelled" | "published";
interface ScenarioImportJob {
    id: string;
    script_id: number;
    status: ScenarioImportStatus;
    progress: number;
    current_stage: string;
    stage_progress: number;
    stage_meta?: Record<string, unknown>;
    error?: string;
    preview?: ScenarioInput;
    source_filename?: string;
    metadata?: Record<string, string>;
    retry_count?: number;
    created_at?: number;
    updated_at?: number;
}
// POST /api/scripts/import 的返回：创建任务后用于轮询与发布。
interface ScenarioImportStart { jobId: string; scriptId: number; }

/**
 * 剧本导入时可选的规则集（GET /api/scenario-import/rulesets）。
 * 只用于「导入前选规则集」这一处：剧本包不含格式维度，选规则集是为了让导入后的
 * 房间能挑对规则书插件；三种导入类型（文档 / 剧本包 / 素材包）共用这一份清单。
 * `available === false` 的项照样列出，只是选中后禁用「选择文件」。
 */
interface ScenarioImportRuleset {
    id: string;
    label: string;
    available: boolean;
}

/** 导入剧本包 / 素材包前选定的规则集；null 表示用户取消（不选文件）。 */
interface ScenarioBundleImportSelection {
    ruleset: string;
}

/** 剧本导入的三种内容；`world` 是 FVTT 世界包，由插件弹层自行处理。 */
type ScenarioImportKind = "document" | "bundle" | "archive";

/** 导入弹窗的返回值：`kind` 决定走哪条既有流程，`ruleset` 原样带给它。 */
interface ScenarioImportDialogSelection {
    kind: ScenarioImportKind | "world";
    ruleset: string;
}

// 剧本各章节的世界书字段（触发词/常驻/分层等），由 /api/scripts/<id>/knowledge 返回。
interface KnowledgeSectionInfo {
    section_key: string;
    title: string;
    chunk_ids: string[];
    preview: string;
    keywords: string[];
    secondary_keywords: string[];
    visibility: string;
    keywords_visibility: string;
    keyword_spoiler: boolean;
    secondary_logic: string;
    is_constant: boolean;
    tier: string;
    probability: number;
    group: string;
    group_weight: number;
    priority: number;
    order: number;
    trigger_chunks: boolean;
    sticky_rounds: number;
    cooldown_rounds: number;
    delay_rounds: number;
}
