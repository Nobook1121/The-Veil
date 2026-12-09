interface Window {
    restoreThinkingState?: () => void;
    resumePendingAIRequest?: () => void;
    startScenario?: () => Promise<void>;
    TRPG?: TrpgNamespace;
    TrpgApi: TrpgApiClient;
    TrpgDom: TrpgDomClient;
    TrpgTemplates: TrpgTemplateRenderer;
    ScenarioModel: ScenarioModelConstructor;
    ScenarioView: ScenarioViewConstructor;
    ScenarioController: { new(): unknown };
    ScenarioNarrative?: {
        load: (scenarioId: number | string, options?: { readonly?: boolean }) => Promise<void>;
        clear: () => void;
        init: () => void;
        syncRevision: (revision: number) => void;
        revision: () => number;
        canEdit: () => boolean;
    };
    ScenarioTriggers?: {
        load: (scenarioId: number | string, options?: { readonly?: boolean }) => Promise<void>;
        clear: () => void;
        init: () => void;
        syncRevision: (revision: number) => void;
    };
    RoomNarrative?: {
        load: (roomId: string) => Promise<void>;
        clear: () => void;
        init: () => void;
    };
    DiceTool: DiceToolConstructor;
    CheckTool: CheckToolConstructor;
    ToolManager: ToolManagerConstructor;
    toolManager?: ToolManager;
    TrpgCommandSuggestions?: {
        getSuggestions(input: string): CommandSuggestion[];
    };
    currentRoom?: Room | null;
    uploadedCoverFile?: File;
    currentPlatform?: string;
    currentTestingPlatform?: string;
    loadAIRoles?: () => void;
    reloadRoleConfigs?: () => Promise<void>;
    showNotification?: (message: string, type?: string) => void;
    recordCharacterChange?: (payload: Record<string, unknown>) => Promise<unknown>;
    TrpgCookies?: TrpgCookieClient;
    configManager: ConfigManager;
    aiPlatformManager: AIPlatformManager;
    testRequestConfigs: Record<string, TestRequestConfig>;
    getTestRequestConfig(modelId: string): TestRequestConfig;
    marked?: MarkedParser;
    DOMPurify?: DomPurifySanitizer;
    katex?: KatexRenderer;
    renderChatMessages?: (messages: ChatMessage[]) => void;
    getCurrentChatMessages?: () => ChatMessage[];
    persistLocalDiceMessage?: (content: string, metadata: Record<string, unknown>) => Promise<ChatMessage | null>;
    clearChatMessages?: () => void;
    setChatReadOnly?: (readOnly: boolean) => void;
    syncChatTargetUi?: () => void;
    refreshRoomArchiveUi?: () => void;
    openRoomConsole?: (roomId: string, options?: RoomConsoleOpenOptions) => void;
    appendRoomConsoleEntry?: (payload?: RoomConsoleSocketPayload) => void;
    closeRoomConsole?: () => void;
    refreshCurrentRoomMembers?: () => Promise<void>;
    updateRoomCardPresence?: (payload: RoomPresencePayload) => void;
    refreshRoomAiChanges?: () => void;
    triggerInterludeKpOpening?: (prompt: string) => void;
    refreshRoomNodes?: () => Promise<void>;
    refreshRoomUsage?: () => Promise<void>;
    reloadRoomMessages?: () => Promise<void>;
    joinSocketRoom?: (roomId: string) => void;
    leaveSocketRoom?: (roomId: string) => void;
    reconnectSocket?: () => void;
    disconnectSocket?: () => void;
    initRoomManagement?: () => void;
    loadRoomsList?: () => Promise<void>;
    autoLoadLastRoom?: () => Promise<void>;
    clearCurrentRoom?: () => void;
    handleRoomGone?: (roomId: string, message?: string) => void;
    clearCharacterManagement?: () => void;
    reloadCharacterManagement?: () => Promise<void>;
    switchMainTab?: (tabId: string, options?: { clearNav?: boolean }) => void;
    refreshAdminNavigation?: () => void;
    refreshGeneralSettingsBaseline?: () => void;
    refreshScenarioManagement?: () => void;
    openCreateRoomWithScenario?: (scenarioId: number) => Promise<void>;
    TrpgWorldImport?: {
        /** 剧本管理页入口：世界包 → 登记台自动建剧本（幂等升版）。 */
        importWorldPackageAsScenario: () => void;
        /** 房间详情页（DM 视图）入口：世界包 → 场景 / 角色 / journal 落库到房间。 */
        importWorldPackageToRoom: (roomId: string, roomTitle: string) => void;
    };
    TrpgQr?: { renderSvg: (text: string, options?: { cellSize?: number; margin?: number; alt?: string }) => string };
    TrpgDialog?: {
        confirm: (options: TrpgDialogOptions) => Promise<boolean>;
        prompt: (options: TrpgDialogOptions & { defaultValue?: string }) => Promise<string | null>;
    };
    TrpgSettingsAssistant?: {
        init: () => void;
        runSearch: () => void;
    };
    TrpgAdminDiceTextures?: {
        init: () => void;
        refresh: () => Promise<void>;
    };
    TrpgAbout?: TrpgAboutApi;
    TrpgPlugins?: {
        init: () => void;
    };
    TrpgChat?: {
        askAboutProp: (propId: string, question: string) => Promise<void>;
    };
    TrpgPluginKit?: TrpgPluginKitApi;
    TrpgThemeFx?: {
        emit: (
            type: "critical_success" | "fumble" | "san_loss" | "madness" | "kp_arrival" | "scene_transition",
            options?: {
                intensity?: number;
                sourceElement?: HTMLElement | null;
                label?: string;
                meta?: Record<string, unknown>;
            },
        ) => void;
        sync: () => void;
        diagnostics: () => {
            activeThemeId: string | null;
            mode: "high" | "balanced" | "static";
            simplified: boolean;
            running: boolean;
            idle: boolean;
            pausedReason: string | null;
            canvasCount: number;
            webglCount: number;
            avgFrameMs: number;
            frameIntervalMs: number;
        };
        getActiveThemeId: () => string | null;
        getPerformanceMode: () => "high" | "balanced" | "static";
        isRunning: () => boolean;
    };
    TrpgAppPlugins?: Record<string, Record<string, (ctx: TrpgAppPluginContext) => TrpgAppPluginInstance | void>>;
    TrpgAppPluginHost?: {
        init: () => void;
        refresh: () => Promise<void>;
        isMounted: (pluginId: string) => boolean;
    };
}

interface TrpgAppPluginAsset {
    path?: string;
    url: string;
    type: string;
}

interface TrpgAppPluginSlot {
    plugin_id: string;
    plugin_name?: string;
    plugin_version?: string;
    id: string;
    slot: string;
    title_i18n?: string;
    mount: string;
    layout?: Record<string, unknown>;
    priority?: number;
    assets?: TrpgAppPluginAsset[];
}

interface TrpgAppPluginActionOptions {
    id?: string;
    label: string;
    icon?: string;
    title?: string;
    active?: boolean;
    onClick: () => void;
}

interface TrpgAppPluginActionHandle {
    element: HTMLButtonElement;
    setActive: (active: boolean) => void;
    setLabel: (text: string) => void;
    setHidden: (hidden: boolean) => void;
    remove: () => void;
}

interface TrpgAppPluginContext {
    pluginId: string;
    slotId: string;
    version: string;
    assets: TrpgAppPluginAsset[];
    assetUrl: (relPath: string) => string;
    addSidebarAction: (options: TrpgAppPluginActionOptions) => TrpgAppPluginActionHandle | null;
    addMobileBarAction: (options: TrpgAppPluginActionOptions) => TrpgAppPluginActionHandle | null;
    onDispose: (fn: () => void) => void;
    notify: (message: string, type?: string) => void;
    getUser: () => AuthUser | null;
    getRoom: () => Room | null;
    isMobile: () => boolean;
}

interface TrpgAppPluginInstance {
    unmount?: () => void;
}

interface TrpgPluginKitApi {
    escapeHtml: (value: unknown) => string;
    csrfToken: () => string;
    fetchJson: (url: string, options?: RequestInit) => Promise<unknown>;
    loadDice3DBundle: () => Promise<boolean>;
    isSafeSameOriginUrl: (rawUrl: unknown, allowedPrefixes?: string[]) => boolean;
    isSafeHexColor: (raw: unknown) => boolean;
    parseHexColor: (raw: unknown, fallback?: { r: number; g: number; b: number }) => { r: number; g: number; b: number };
    colorLuminance: (raw: unknown) => number;
    currentUserId: () => string;
    scopedStorageKey: (pluginId: string, key: string, userId?: string) => string;
    readUserStorage: (pluginId: string, key: string, fallback?: string | null, userId?: string) => string | null;
    writeUserStorage: (pluginId: string, key: string, value: string, userId?: string) => boolean;
    removeUserStorage: (pluginId: string, key: string, userId?: string) => void;
}

interface TrpgDialogOptions {
    title?: string;
    message: string;
    confirmText?: string;
    cancelText?: string;
    danger?: boolean;
}

declare function showNotification(message: string, type?: string): void;
declare function showAuthModal(): void;
declare const TrpgCookies: TrpgCookieClient;
declare function initAuth(): Promise<boolean>;
declare const TrpgApi: TrpgApiClient;
declare const TrpgDom: TrpgDomClient;
