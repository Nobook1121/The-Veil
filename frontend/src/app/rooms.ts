interface RoomNode {
    filename: string;
    created_at?: string;
    message_count?: number;
    automatic?: boolean;
}

interface RoomNodeList {
    nodes: RoomNode[];
}

interface RoomRecordResponse {
    room?: Room;
    record?: CharacterRuntimeRecord;
}

interface RoomEntrySelection {
    /**
     * bind：房间已创建并进入，这里只补绑角色卡；不选卡即保持旁观玩家身份。
     */
    action: "join" | "create" | "bind" | "invisible";
    createCharacter?: boolean;
    characterCard?: Partial<COC7CharacterCard>;
    /** 选中剧本预设角色卡时给出它的 id；与 characterCard 二选一（预设卡没有本地卡面）。 */
    presetCardId?: string;
}

interface RoomInviteTokenResponse {
    invite_token: string;
    can_rotate?: boolean;
}

let currentRoom: Room | null = null;
/** 正在由本端发起删除的房间：服务端广播先于 HTTP 响应到达时，避免重复收尾。 */
const roomDeletionInFlight = new Set<string>();
let previewNodeFilename: string | null = null;
let roomEntryCharacterModal: BootstrapModalInstance | null = null;
let roomEntrySelectionResolver: ((result: RoomEntrySelection | null) => void) | null = null;
let roomEntrySelectionSettled = false;
let roomEntrySelectionAction: RoomEntrySelection["action"] = "join";
let roomEntrySelectionRoomId: string | null = null;
// 无 AI 房间允许不绑定角色卡进入；其余模式仍强制选择。
let roomEntryAllowCardless = false;
// 目标房间的房规技能基础值上限（进入房间选择角色卡时用于校验）。
let roomEntrySkillBases: Record<string, number> = {};
// 目标房间的规则集：加入 5e 房间时角色卡列表必须来自 5e 模块。
let roomEntryRulesetId = "";
// 进房选卡弹窗里的「剧本预设角色卡」：选中的 preset id 与最近一次拉取结果。
let roomEntryPresetCards: RoomPresetCard[] = [];
let roomEntrySelectedPresetId = "";
const roomActionLocks = new Set<string>();
// 创建房间弹窗的剧本选择器状态（点击后展开下拉搜索，避免结果撑高弹窗）。
let roomScenarioPickerScenarios: Scenario[] = [];
// 剧本 id 既可能是数字（常规剧本），也可能是字符串（如仓库里的 5e 演示剧本），
// 不能只按数字解析，否则这类剧本会渲染出来却无法选中。
let roomScenarioPickerSelected: { id: string | number; title: string; rulesetId?: string } | null = null;
// 键盘导航当前高亮项；默认落在已选项或第一项。
let roomScenarioActiveIndex = 0;
// 下拉浮层已挪到 body 下，避免任何祖先的 transform/filter/contain 成为 fixed 包含块。
let roomScenarioDropdownHosted = false;
let roomScenarioDropdownFrame = 0;
let roomScenarioDropdownObserver: ResizeObserver | null = null;

function initRoomManagement(): void {
    window.currentRoom = currentRoom;
    const roomEntryModalElement = document.getElementById("roomEntryCharacterModal");
    roomEntryCharacterModal = roomEntryModalElement && typeof bootstrap !== "undefined" ? new bootstrap.Modal(roomEntryModalElement) : null;
    roomEntryModalElement?.addEventListener("hidden.bs.modal", () => {
        settleRoomEntrySelection(null);
    });

    document.getElementById("createSave")?.addEventListener("click", () => {
        void openCreateRoomModal();
    });
    const roomScenarioSearch = document.getElementById("roomScenarioSearch") as HTMLInputElement | null;
    roomScenarioSearch?.addEventListener("focus", openRoomScenarioPicker);
    roomScenarioSearch?.addEventListener("click", openRoomScenarioPicker);
    roomScenarioSearch?.addEventListener("input", () => {
        openRoomScenarioPicker();
    });
    roomScenarioSearch?.addEventListener("keydown", (event) => {
        if (event.key === "Escape") {
            closeRoomScenarioPicker();
            return;
        }
        if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            const dropdown = document.getElementById("roomScenarioDropdown");
            const wasOpen = Boolean(dropdown && !dropdown.hidden);
            openRoomScenarioPicker();
            if (wasOpen) moveRoomScenarioActive(event.key === "ArrowDown" ? 1 : -1);
            return;
        }
        if (event.key !== "Enter") return;
        const options = roomScenarioOptionElements();
        const active = options[roomScenarioActiveIndex] ?? options[0];
        if (!active) return;
        event.preventDefault();
        selectRoomScenarioOption(active);
    });
    document.getElementById("roomScenarioList")?.addEventListener("click", (event) => {
        const option = (event.target as HTMLElement).closest<HTMLElement>(".room-scenario-option");
        if (option) selectRoomScenarioOption(option);
    });
    document.addEventListener("click", (event) => {
        const target = event.target as HTMLElement | null;
        // 浮层已 portal 到 body，不再是 combobox 的子节点，需要单独排除。
        if (!target?.closest(".room-scenario-combobox, .room-scenario-dropdown")) closeRoomScenarioPicker();
    });
    window.addEventListener("resize", scheduleRoomScenarioDropdownPosition);
    document.addEventListener("scroll", scheduleRoomScenarioDropdownPosition, true);
    // 浏览器缩放、移动端软键盘等只触发 visualViewport，不触发 window resize。
    window.visualViewport?.addEventListener("resize", scheduleRoomScenarioDropdownPosition);
    window.visualViewport?.addEventListener("scroll", scheduleRoomScenarioDropdownPosition);
    const createSaveModalElement = document.getElementById("createSaveModal");
    const createSaveModalContent = createSaveModalElement?.querySelector<HTMLElement>(".modal-content");
    createSaveModalElement?.addEventListener("shown.bs.modal", scheduleRoomScenarioDropdownPosition);
    // 弹窗入场动画（translate/scale）期间 getBoundingClientRect 是动画中的值，结束后要重算一次。
    createSaveModalContent?.addEventListener("animationend", scheduleRoomScenarioDropdownPosition);
    createSaveModalContent?.addEventListener("transitionend", scheduleRoomScenarioDropdownPosition);
    createSaveModalElement?.addEventListener("hidden.bs.modal", closeRoomScenarioPicker);
    document.getElementById("confirmCreateSave")?.addEventListener("click", () => {
        void createRoom();
    });
    document.getElementById("joinRoom")?.addEventListener("click", () => {
        void joinRoomByCode();
    });
    document.getElementById("backToSaveList")?.addEventListener("click", showRoomListView);
    document.getElementById("deleteSave")?.addEventListener("click", () => {
        void deleteCurrentRoom();
    });
    document.getElementById("archiveRoom")?.addEventListener("click", () => {
        void archiveCurrentRoom();
    });
    document.getElementById("leaveRoom")?.addEventListener("click", () => {
        void leaveCurrentRoom();
    });
    document.getElementById("transferRoomOwner")?.addEventListener("click", () => {
        openRoomOwnerTransferModal();
    });
    document.getElementById("confirmTransferRoomOwner")?.addEventListener("click", () => {
        void transferCurrentRoomOwner();
    });
    document.getElementById("editHouseRules")?.addEventListener("click", () => {
        void openHouseRulesModal();
    });
    document.getElementById("importWorldPackage")?.addEventListener("click", () => {
        // DM 视图的房间维度世界导入：弹层走 inspect → 三个房间端点按需勾选。
        if (!currentRoom?.id) return;
        window.TrpgWorldImport?.importWorldPackageToRoom(String(currentRoom.id), currentRoom.name || "");
    });
    document.getElementById("switchScenario")?.addEventListener("click", () => {
        void openSwitchScenarioModal();
    });
    document.getElementById("saveHouseRules")?.addEventListener("click", () => {
        void saveHouseRules();
    });
    document.getElementById("openRoomSkillBaseSettings")?.addEventListener("click", () => {
        const sheet = defaultRoomCharacterSheet();
        if (!sheet?.openSkillBaseSettings) {
            blockMissingCharacterSheet(null);
            return;
        }
        sheet.openSkillBaseSettings("room");
    });
    document.getElementById("startScenario")?.addEventListener("click", () => {
        void window.startScenario?.();
    });
    document.getElementById("createSaveNode")?.addEventListener("click", () => {
        void createRoomNode();
    });
    document.getElementById("loadNodeFromPreviewBtn")?.addEventListener("click", () => {
        if (!previewNodeFilename) return;
        bootstrap.Modal.getInstance(document.getElementById("saveNodePreviewModal"))?.hide();
        void restoreRoomNode(previewNodeFilename);
    });
    document.getElementById("confirmRoomCharacterBind")?.addEventListener("click", () => {
        void confirmRoomCharacterBinding();
    });
    document.getElementById("confirmRoomEntryCharacter")?.addEventListener("click", () => {
        void confirmRoomEntryCharacterSelection();
    });
    // 「我的角色卡」与「剧本预设角色卡」二选一：改了自己的卡就取消预设卡的选择。
    document.getElementById("roomEntryCharacterSelect")?.addEventListener("change", () => {
        clearRoomEntryPresetSelection();
    });
    // 房内「绑定角色卡」弹窗同样是二选一。
    document.getElementById("roomBindCharacterSelect")?.addEventListener("change", () => {
        clearRoomBindPresetSelection();
    });
    document.getElementById("roomEntryInvisible")?.addEventListener("click", () => {
        settleRoomEntrySelection({ action: "invisible" });
        roomEntryCharacterModal?.hide();
    });
    document.getElementById("roomEntryCardless")?.addEventListener("click", () => {
        settleRoomEntrySelection({ action: roomEntrySelectionAction });
        roomEntryCharacterModal?.hide();
    });
    document.getElementById("roomModeSelect")?.addEventListener("change", updateRoomModeFields);
    document.getElementById("roomEntryCreateCharacter")?.addEventListener("click", () => {
        createCharacterFromRoomEntry();
    });

    // 点击右侧成员栏中的成员，在该成员旁弹出资料卡（参考 Discord）
    document.addEventListener("click", (event) => {
        const target = event.target as HTMLElement | null;
        const item = target?.closest<HTMLElement>("#roomMemberList .home-room-member");
        if (!item || !currentRoom) return;
        const userId = item.dataset.userId;
        if (!userId) return;
        const member = (currentRoom.members || []).find((entry) => String(entry.user_id) === String(userId));
        if (!member) return;
        AuthModule.openMemberProfileCard(currentRoom, member, item);
    });

    // 点击房间码即可复制（房间列表卡片与房间详情都使用同一套委托处理）
    document.addEventListener("click", (event) => {
        const target = event.target as HTMLElement | null;
        const trigger = target?.closest<HTMLElement>("[data-copy-room-code], #copyRoomDetailCode");
        if (!trigger) return;
        const code = trigger.dataset.copyRoomCode
            || document.getElementById("roomDetailCode")?.textContent
            || "";
        void copyRoomCodeToClipboard(code);
    });

    // 房间分享：统一的「邀请玩家」入口（弹窗内展示链接 + 二维码，并可复制/刷新）。
    document.getElementById("roomInvitePlayersBtn")?.addEventListener("click", () => {
        void openRoomInviteModal();
    });
    document.getElementById("roomInviteCopyBtn")?.addEventListener("click", () => {
        void copyRoomInviteLink();
    });
    document.getElementById("roomInviteRotateBtn")?.addEventListener("click", () => {
        void rotateRoomInviteToken();
    });

    populateCharacterSelectors();
    window.loadRoomsList = loadRoomsList;
    window.addEventListener("trpg:locale-changed", () => renderRoomMemberList(currentRoom));
    void loadRoomsList();
}

function getLastRoomStorageKey(): string {
    return `trpg_last_room_${window.currentUser?.user_id}`;
}

function getLastRoomCharacterStorageKey(roomId?: string): string {
    const scopedRoomId = roomId || TrpgCookies.get(getLastRoomStorageKey()) || "";
    return `trpg_last_room_character_${window.currentUser?.user_id}_${scopedRoomId}`;
}

function isElevatedUser(): boolean {
    return ["ADMIN", "OWNER"].includes(window.currentUser?.role || "");
}

/** 房规中的技能基础值覆盖表（未配置时为空对象）。 */
function roomSkillBaseOverrides(room: Room | null | undefined): Record<string, number> {
    const bases = room?.house_rules?.skill_bases;
    return bases && typeof bases === "object" ? bases : {};
}

type RoomCharacterSheet = NonNullable<Window["COC7CharacterSheet"]>;

/** 按角色卡的 rulesetId 从注册表取模块；缺省 / 空值走默认模块（历史卡兼容）。 */
function characterSheetForCard(
    card?: { rulesetId?: string | null } | null
): RoomCharacterSheet | undefined {
    return window.TrpgCharacterSheetRegistry?.forRuleset?.(card?.rulesetId) as unknown as RoomCharacterSheet | undefined;
}

function defaultRoomCharacterSheet(): RoomCharacterSheet | undefined {
    return window.TrpgCharacterSheetRegistry?.defaultModule?.() as unknown as RoomCharacterSheet | undefined;
}

/** 明确阻断：规则集模块缺失时不静默返回空列表或空卡面。 */
function blockMissingCharacterSheet(rulesetId?: string | null): void {
    const label = String(rulesetId || "").trim() || "默认规则集";
    showNotification(`规则集「${label}」没有已注册的角色卡模块，已阻断操作。`, "error");
}

/**
 * 校验角色卡技能基础值是否超过房规上限：超上限时提示，用户确认后返回按上限裁剪后的卡片。
 * 返回 null 表示用户放弃使用该角色卡；无上限或无超限时原样返回。
 */
async function enforceSkillBaseLimits(
    characterCard: Partial<COC7CharacterCard> | null | undefined,
    overrides: Record<string, number>,
    actionLabel: string
): Promise<Partial<COC7CharacterCard> | null> {
    if (!characterCard) return null;
    if (!Object.keys(overrides).length) return characterCard;
    const card = characterCard as COC7CharacterCard;
    const sheet = characterSheetForCard(card);
    if (!sheet) {
        blockMissingCharacterSheet(card.rulesetId);
        return null;
    }
    const overflows = sheet.collectCardSkillBaseOverflows?.(card, overrides) || [];
    if (!overflows.length) return characterCard;
    const confirmed = await window.TrpgDialog?.confirm({
        title: actionLabel,
        message: `以下技能基础值超过房间规则上限：${overflows.join("、")}\n继续将自动把超出部分降低为房间规则上限。`,
        confirmText: "继续",
    });
    if (!confirmed) return null;
    return sheet.clampCardSkillBases?.(card, overrides) || characterCard;
}

function getCharacterCards(rulesetIdOverride?: string | null): COC7CharacterCard[] {
    const override = String(rulesetIdOverride || "").trim().toLowerCase();
    const resolved = override
        ? window.TrpgCharacterSheetRegistry?.forRuleset?.(override) || defaultRoomCharacterSheet()
        : defaultRoomCharacterSheet();
    if (!resolved) {
        blockMissingCharacterSheet(null);
        throw new Error("没有已注册的角色卡模块，无法列出角色卡。");
    }
    const lister = (resolved as unknown as { listCharacterCards?: () => unknown }).listCharacterCards;
    if (typeof lister !== "function") {
        showNotification("当前规则集未实现角色卡列表，无法展示角色卡。", "error");
        throw new Error("当前规则集未实现角色卡列表。");
    }
    return lister.call(resolved) as COC7CharacterCard[];
}

function getRoomEntryCards(rulesetId?: string | null): COC7CharacterCard[] {
    const cards = getCharacterCards(rulesetId);
    if (isElevatedUser()) return cards;
    const user = window.currentUser;
    if (!user) return [];
    return cards.filter((card) => {
        const playerId = String(card.playerId || "");
        return playerId === String(user.user_id) || playerId === user.username;
    });
}

function isActiveRoomMember(member: RoomMember): boolean {
    return member.is_active !== false && member.status !== "removed";
}

function activeRoomMembers(room: Room): RoomMember[] {
    return (room.members || []).filter(isActiveRoomMember);
}

function populateCharacterSelect(selectId: string, rulesetId?: string | null): void {
    const select = document.getElementById(selectId) as HTMLSelectElement | null;
    if (!select) return;
    const currentValue = select.value;
    // 房内绑卡以房间规则集为准；进入流程中则沿用当前目标房间的规则集。
    const targetRuleset = String(rulesetId || "").trim().toLowerCase() || roomEntryRulesetId;
    const cards = getCharacterCards(targetRuleset);
    select.innerHTML = window.TrpgTemplates.render("select-placeholder-option", { label: "请选择角色卡" });
    cards.forEach((card) => {
        const option = document.createElement("option");
        option.value = card.id;
        option.textContent = card.name;
        select.appendChild(option);
    });
    if (cards.some((card) => card.id === currentValue)) select.value = currentValue;
}

function populateCharacterSelectors(): void {
    populateCharacterSelect("roomBindCharacterSelect");
}

function populateRoomEntryCharacterSelect(): void {
    const select = document.getElementById("roomEntryCharacterSelect") as HTMLSelectElement | null;
    const emptyMessage = document.getElementById("roomEntryCharacterEmpty") as HTMLElement | null;
    if (!select) return;

    const currentValue = select.value;
    const cards = getRoomEntryCards(roomEntryRulesetId);
    select.innerHTML = window.TrpgTemplates.render("select-placeholder-option", { label: "请选择角色卡" });
    cards.forEach((card) => {
        const option = document.createElement("option");
        option.value = card.id;
        option.textContent = card.name;
        select.appendChild(option);
    });
    const rememberedCardId = roomEntrySelectionRoomId ? TrpgCookies.get(getLastRoomCharacterStorageKey(roomEntrySelectionRoomId)) : "";
    const nextValue = cards.some((card) => card.id === rememberedCardId)
        ? rememberedCardId
        : (cards.some((card) => card.id === currentValue) ? currentValue : "");
    if (nextValue) select.value = nextValue;
    // 选了预设卡就不再预选自己的卡：两者二选一。
    if (roomEntrySelectedPresetId) select.value = "";
    if (emptyMessage) {
        // 有剧本预设卡时不能再说「没有角色卡」——玩家仍然有卡可用。
        emptyMessage.hidden = cards.length > 0 || roomEntryPresetCards.length > 0;
        emptyMessage.textContent = roomEntrySelectionAction === "bind"
            ? "当前账户还没有角色卡：可直接进入房间（旁观玩家），之后可在房间内绑定角色卡。"
            : roomEntryAllowCardless
                ? "当前账户还没有角色卡：无 AI 房间仍可直接进入，但只能使用基础掷骰。"
                : "当前账户还没有角色卡，请先创建角色卡再进入房间。";
    }
    updateRoomEntryConfirmState();
    const cardlessButton = document.getElementById("roomEntryCardless") as HTMLButtonElement | null;
    if (cardlessButton) {
        cardlessButton.hidden = !roomEntryAllowCardless;
        // 建房后的补绑弹窗里，这个按钮就是「直接进入房间」（旁观）。
        cardlessButton.textContent = roomEntrySelectionAction === "bind" ? "直接进入房间" : "不绑定角色卡进入";
    }
    const invisibleButton = document.getElementById("roomEntryInvisible") as HTMLButtonElement | null;
    if (invisibleButton) {
        invisibleButton.hidden = !isElevatedUser()
            || roomEntrySelectionAction === "create"
            || roomEntrySelectionAction === "bind";
    }
    const cancelButton = document.getElementById("roomEntryCancel") as HTMLButtonElement | null;
    if (cancelButton) cancelButton.textContent = roomEntrySelectionAction === "bind" ? "稍后绑定" : "取消";
}

/** 预设卡的占用文案：可用 / 已被某某使用 / 你正在使用。 */
function roomPresetCardStateText(card: RoomPresetCard): string {
    const selfId = String(window.currentUser?.user_id || "");
    if (card.occupied && String(card.bound_user_id || "") === selfId) {
        return roomText("room.preset.state.mine", "你正在使用");
    }
    if (card.occupied) {
        const who = card.bound_username || roomText("room.preset.state.someone", "其他玩家");
        return roomText("room.preset.state.in_use", "已被 {name} 使用", { name: who });
    }
    return roomText("room.preset.state.available", "可用");
}

/** 已占用且不是自己占用的预设卡不可选（要先在房管面板解绑）。 */
function isRoomPresetCardSelectable(card: RoomPresetCard): boolean {
    if (!card.occupied) return true;
    return String(card.bound_user_id || "") === String(window.currentUser?.user_id || "");
}

/** 拉房间预设卡（玩家视角，只有 id / 名字 / 占用状态）；失败按「没有预设卡」处理。 */
async function loadRoomPresetCards(roomId: string | null | undefined): Promise<RoomPresetCard[]> {
    const target = String(roomId || "").trim();
    if (!target) return [];
    try {
        const response = await TrpgApi.get<ApiResponse<RoomPresetCardListResponse>>(
            `/api/rooms/${encodeURIComponent(target)}/preset-cards/available`
        );
        // 还没进房（非成员）时后端按权限拒绝：静默隐藏分组，不打断进房流程。
        if (!response.success || !response.data) return [];
        const cards = response.data.preset_cards;
        return Array.isArray(cards) ? cards : [];
    } catch (error) {
        console.warn("加载剧本预设角色卡失败:", error);
        return [];
    }
}

/** 把预设卡渲染进进房选卡弹窗；没有预设卡时整组不出现。 */
function renderRoomEntryPresetCards(): void {
    const group = document.getElementById("roomEntryPresetGroup") as HTMLElement | null;
    const list = document.getElementById("roomEntryPresetList") as HTMLElement | null;
    if (!group || !list) return;
    if (!roomEntryPresetCards.length) {
        group.hidden = true;
        list.innerHTML = "";
        roomEntrySelectedPresetId = "";
        return;
    }
    group.hidden = false;
    list.innerHTML = roomEntryPresetCards
        .map((card) => {
            const selectable = isRoomPresetCardSelectable(card);
            const selected = card.id === roomEntrySelectedPresetId;
            return window.TrpgTemplates.render("room-preset-card-item", {
                presetId: card.id || "",
                name: card.name || roomText("room.preset.unnamed", "未命名预设角色卡"),
                stateText: roomPresetCardStateText(card),
                stateClass: `${selected ? "is-selected" : ""}${selectable ? "" : " is-disabled"}`,
                disabledAttr: selectable ? "" : "disabled",
            });
        })
        .join("");
    list.querySelectorAll<HTMLButtonElement>("[data-preset-card-id]").forEach((button) => {
        button.addEventListener("click", () => selectRoomEntryPresetCard(button.dataset.presetCardId || ""));
    });
}

function selectRoomEntryPresetCard(presetId: string): void {
    const card = roomEntryPresetCards.find((item) => item.id === presetId);
    if (!card || !isRoomPresetCardSelectable(card)) return;
    roomEntrySelectedPresetId = card.id;
    // 与自己的角色卡二选一：选预设卡就把自己的选卡清空。
    const select = document.getElementById("roomEntryCharacterSelect") as HTMLSelectElement | null;
    if (select) select.value = "";
    renderRoomEntryPresetCards();
    updateRoomEntryConfirmState();
}

/** 选了「我的角色卡」就取消预设卡的选择（反之亦然）。 */
function clearRoomEntryPresetSelection(): void {
    if (!roomEntrySelectedPresetId) return;
    roomEntrySelectedPresetId = "";
    renderRoomEntryPresetCards();
    updateRoomEntryConfirmState();
}

// 「绑定角色卡」弹窗（成员在房间内换卡）里的剧本预设角色卡：与下拉里自己的卡二选一。
// 只对「给自己换卡」生效——房管替别人换卡走房间管理的预设卡面板（preset-cards/<id>/bind），
// AI 玩家没有账号，都不该出现这一组。
let roomBindPresetCards: RoomPresetCard[] = [];
let roomBindSelectedPresetId = "";

function renderRoomBindPresetCards(): void {
    const group = document.getElementById("roomBindPresetGroup") as HTMLElement | null;
    const list = document.getElementById("roomBindPresetList") as HTMLElement | null;
    if (!group || !list) return;
    if (!roomBindPresetCards.length) {
        group.hidden = true;
        list.innerHTML = "";
        roomBindSelectedPresetId = "";
        return;
    }
    group.hidden = false;
    list.innerHTML = roomBindPresetCards
        .map((card) => {
            const selectable = isRoomPresetCardSelectable(card);
            const selected = card.id === roomBindSelectedPresetId;
            return window.TrpgTemplates.render("room-preset-card-item", {
                presetId: card.id || "",
                name: card.name || roomText("room.preset.unnamed", "未命名预设角色卡"),
                stateText: roomPresetCardStateText(card),
                stateClass: `${selected ? "is-selected" : ""}${selectable ? "" : " is-disabled"}`,
                disabledAttr: selectable ? "" : "disabled",
            });
        })
        .join("");
    list.querySelectorAll<HTMLButtonElement>("[data-preset-card-id]").forEach((button) => {
        button.addEventListener("click", () => selectRoomBindPresetCard(button.dataset.presetCardId || ""));
    });
}

function selectRoomBindPresetCard(presetId: string): void {
    const card = roomBindPresetCards.find((item) => item.id === presetId);
    if (!card || !isRoomPresetCardSelectable(card)) return;
    roomBindSelectedPresetId = card.id;
    // 与自己的角色卡二选一：选预设卡就把下拉里的选卡清空。
    const select = document.getElementById("roomBindCharacterSelect") as HTMLSelectElement | null;
    if (select) select.value = "";
    renderRoomBindPresetCards();
}

/** 在下拉里选了自己的角色卡就取消预设卡的选择（反之亦然）。 */
function clearRoomBindPresetSelection(): void {
    if (!roomBindSelectedPresetId) return;
    roomBindSelectedPresetId = "";
    renderRoomBindPresetCards();
}

/**
 * 打开「绑定角色卡」弹窗时重置预设卡分组。
 *
 * 先同步清空，避免上一次选择残留；只有「自己给自己换卡」时才去拉取列表
 * （预设卡列表接口按房间成员权限开放，房管替别人换卡用不到这一组）。
 */
function resetRoomBindPresetCards(allowPresets: boolean): void {
    roomBindPresetCards = [];
    roomBindSelectedPresetId = "";
    renderRoomBindPresetCards();
    if (!allowPresets || !currentRoom?.id) return;
    const roomId = currentRoom.id;
    void loadRoomPresetCards(roomId).then((cards) => {
        // 期间换了房间：丢弃过期结果。
        if (currentRoom?.id !== roomId) return;
        roomBindPresetCards = cards;
        renderRoomBindPresetCards();
    });
}

function updateRoomEntryConfirmState(): void {
    const select = document.getElementById("roomEntryCharacterSelect") as HTMLSelectElement | null;
    const confirmButton = document.getElementById("confirmRoomEntryCharacter") as HTMLButtonElement | null;
    if (!confirmButton) return;
    const hasPreset = Boolean(roomEntrySelectedPresetId);
    const hasOwnCard = Boolean(select?.value);
    confirmButton.disabled = !hasPreset && !hasOwnCard;
    const bindFlow = roomEntrySelectionAction === "bind";
    confirmButton.textContent = hasPreset
        ? (bindFlow ? "使用该预设卡" : "使用预设卡进入")
        : (bindFlow ? "绑定角色卡" : "进入房间");
}

async function promptRoomEntryCharacterSelection(
    action: RoomEntrySelection["action"],
    roomId: string | null = null,
    skillBases: Record<string, number> = {},
    options: { allowCardless?: boolean; rulesetId?: string; message?: string } = {}
): Promise<RoomEntrySelection | null> {
    roomEntrySelectionAction = action;
    roomEntrySelectionRoomId = roomId;
    roomEntrySkillBases = skillBases;
    roomEntryAllowCardless = options.allowCardless === true;
    roomEntryRulesetId = String(options.rulesetId || "").trim().toLowerCase();
    // Character management loads cards asynchronously during application
    // startup. Refreshing the room list can happen before that request ends.
    // 目标房间声明了规则集时，先让对应模块加载自己的卡，再打开选择器。
    const entryModule = roomEntryRulesetId
        ? window.TrpgCharacterSheetRegistry?.forRuleset?.(roomEntryRulesetId)
        : undefined;
    await (entryModule?.reloadCharacterManagement?.() || window.reloadCharacterManagement?.());
    // 剧本预设角色卡与自己的卡并列展示：非成员（还没进房）时后端拒绝，按空列表处理。
    roomEntrySelectedPresetId = "";
    roomEntryPresetCards = await loadRoomPresetCards(roomId);
    populateRoomEntryCharacterSelect();
    renderRoomEntryPresetCards();
    roomEntrySelectionSettled = false;
    setText("roomEntryCharacterModalLabel", action === "bind" ? "选择角色卡进入房间" : "进入房间前选择角色卡");
    let message: string;
    if (options.message) {
        message = options.message;
    } else if (action === "bind") {
        // 建房后：房间已创建并进入，这里只决定要不要立刻绑卡。
        message = "房间已创建。选择一张角色卡绑定，或直接进入房间（旁观玩家，不绑定角色卡，之后可在房间内绑定）。";
    } else {
        message = action === "create" ? "创建房间前请选择要使用的角色卡。" : "进入房间前请选择要使用的角色卡。";
        if (roomEntryAllowCardless) message += "本房间未启用 AI KP，也可以不绑定角色卡直接进入。";
    }
    setText("roomEntryCharacterMessage", message);
    if (!roomEntryCharacterModal) return Promise.resolve(null);

    return new Promise((resolve) => {
        roomEntrySelectionResolver = resolve;
        roomEntryCharacterModal?.show();
    });
}

/**
 * 进房后才问要不要用剧本预设卡。
 *
 * 预设卡列表接口只对房间成员开放，所以「加入房间 → 成为成员 → 再问一次」
 * 是玩家加入别人房间时唯一可行的顺序；没有预设卡时这里什么都不做。
 */
async function offerPresetCardAfterEntry(roomId: string): Promise<void> {
    const presets = await loadRoomPresetCards(roomId);
    if (!presets.length) return;
    const selection = await promptRoomEntryCharacterSelection("bind", roomId, roomSkillBaseOverrides(currentRoom), {
        allowCardless: true,
        rulesetId: String(currentRoom?.ruleset_id || roomEntryRulesetId || ""),
        message: "本房间提供剧本预设角色卡。选一张直接使用（与自己角色卡二选一），或先以旁观身份进入、之后在房间内再选。",
    });
    if (!selection || selection.createCharacter) return;
    if (selection.presetCardId) {
        const bound = await bindSelfPresetCard(roomId, selection.presetCardId);
        if (bound) showNotification("已使用剧本预设角色卡", "success");
        return;
    }
    if (selection.characterCard) await bindSelfCharacterCard(roomId, selection.characterCard);
}

function settleRoomEntrySelection(result: RoomEntrySelection | null): void {
    if (roomEntrySelectionSettled || !roomEntrySelectionResolver) return;
    roomEntrySelectionSettled = true;
    const resolve = roomEntrySelectionResolver;
    roomEntrySelectionResolver = null;
    resolve(result);
}

async function confirmRoomEntryCharacterSelection(): Promise<void> {
    // 预设卡没有本地卡面，房规上限由后端在绑定时把关；这里只提交 preset_card_id。
    if (roomEntrySelectedPresetId) {
        settleRoomEntrySelection({ action: roomEntrySelectionAction, presetCardId: roomEntrySelectedPresetId });
        roomEntryCharacterModal?.hide();
        return;
    }
    const selectedCard = getSelectedCharacterCardSnapshot("roomEntryCharacterSelect");
    if (!selectedCard) {
        showNotification("请选择要使用的角色卡", "error");
        return;
    }
    // 超出房规上限时提示；用户取消则停留在选择弹窗，可改选其他角色卡。
    const characterCard = await enforceSkillBaseLimits(selectedCard, roomEntrySkillBases, "该角色卡的基础值超过本房间规则上限。");
    if (!characterCard) return;
    settleRoomEntrySelection({ action: roomEntrySelectionAction, characterCard });
    if (roomEntrySelectionRoomId) {
        syncRoomCharacterSelection(roomEntrySelectionRoomId, characterCard);
    }
    roomEntryCharacterModal?.hide();
}

function createCharacterFromRoomEntry(): void {
    const rulesetId = String(roomEntryRulesetId || "").trim();
    settleRoomEntrySelection({ action: roomEntrySelectionAction, createCharacter: true });
    roomEntryCharacterModal?.hide();
    window.switchMainTab?.("character");
    // 指定目标规则集，避免同时加载 CoC / 5e 时误建另一种卡导致房间仍提示没有角色卡。
    if (window.TrpgCharacterSheetHost?.createCharacterForRuleset) {
        window.TrpgCharacterSheetHost.createCharacterForRuleset(rulesetId || undefined);
        return;
    }
    document.getElementById("createCharacter")?.click();
}

function getSelectedCharacterCardSnapshot(selectId: string, rulesetId?: string | null): Partial<COC7CharacterCard> | null {
    const cardId = (document.getElementById(selectId) as HTMLSelectElement | null)?.value;
    if (!cardId) return null;
    const registry = window.TrpgCharacterSheetRegistry;
    if (!registry) {
        blockMissingCharacterSheet(null);
        throw new Error("没有已注册的角色卡模块，无法读取角色卡。");
    }
    // 目标房间声明了规则集时只问对应模块；否则遍历时按快照的 rulesetId 归位，
    // 避免 CoC 模块把 5e 卡先转成 CoC 骨架。
    const targetRuleset = String(rulesetId || "").trim().toLowerCase() || roomEntryRulesetId;
    const preferred = targetRuleset ? registry.forRuleset(targetRuleset) : undefined;
    const modules: Array<{ id: string; sheet: RoomCharacterSheet }> = preferred
        ? [{ id: targetRuleset, sheet: preferred as unknown as RoomCharacterSheet }]
        : registry.ids()
            .map((id) => ({ id: String(id).toLowerCase(), sheet: registry.get(id) as unknown as RoomCharacterSheet }))
            .filter((item) => Boolean(item.sheet));
    let fallback: Partial<COC7CharacterCard> | null = null;
    let supported = false;
    for (const { id, sheet } of modules) {
        if (!sheet?.getCharacterCardSnapshot) continue;
        supported = true;
        const snapshot = sheet.getCharacterCardSnapshot(cardId);
        if (!snapshot) continue;
        const snapshotRuleset = String((snapshot as { rulesetId?: string }).rulesetId || id).toLowerCase();
        if (snapshotRuleset === id) return snapshot;
        if (!fallback) fallback = snapshot;
    }
    if (!supported) {
        blockMissingCharacterSheet(null);
        throw new Error("已注册的角色卡模块无法读取角色卡快照。");
    }
    return fallback;
}

function syncRoomCharacterSelection(roomId: string, characterCard: Partial<COC7CharacterCard> | null): void {
    if (!window.currentUser?.user_id || !roomId) return;
    const storageKey = getLastRoomCharacterStorageKey(roomId);
    const characterId = String(characterCard?.id || "").trim();
    if (!characterId) {
        TrpgCookies.remove(storageKey);
        return;
    }
    TrpgCookies.set(storageKey, characterId);
}

function scenarioSearchText(scenario: Scenario): string {
    return [
        scenario.title,
        scenario.author,
        scenario.creator_username,
        scenario.notes,
        scenario.public_id,
        String(scenario.id),
    ]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
}

interface RoomLookupResult {
    id?: string;
    name?: string;
    room_mode?: Room["room_mode"];
    ai_kp_enabled?: boolean;
    scenario_binding?: Room["scenario_binding"];
    archived?: boolean;
}

interface RoomScenarioFilter {
    favoritesOnly: boolean;
    matches: (scenario: Scenario) => boolean;
}

/** 解析搜索框的筛选语法：star: 只看收藏，title:/author:/desc:/id: 限定字段。 */
function buildRoomScenarioFilter(raw: string): RoomScenarioFilter {
    const terms = raw.trim().toLowerCase().split(/\s+/).filter(Boolean);
    let favoritesOnly = false;
    const tests: Array<(scenario: Scenario) => boolean> = [];
    const includes = (value: string | undefined, needle: string): boolean =>
        (value || "").toLowerCase().includes(needle);

    for (const term of terms) {
        const separator = term.indexOf(":");
        const prefix = separator > 0 ? term.slice(0, separator) : "";
        const value = separator > 0 ? term.slice(separator + 1) : term;
        switch (prefix) {
            case "star":
                favoritesOnly = true;
                if (value) tests.push((scenario) => scenarioSearchText(scenario).includes(value));
                break;
            case "title":
                tests.push((scenario) => includes(scenario.title, value));
                break;
            case "author":
                tests.push((scenario) => includes(scenario.author || scenario.creator_username, value));
                break;
            case "desc":
            case "notes":
                tests.push((scenario) => includes(scenario.notes, value));
                break;
            case "id":
                tests.push((scenario) => includes(scenario.public_id || String(scenario.id), value));
                break;
            default:
                tests.push((scenario) => scenarioSearchText(scenario).includes(term));
        }
    }
    return {
        favoritesOnly,
        matches: (scenario) => tests.every((test) => test(scenario)),
    };
}

function roomScenarioOptionElements(): HTMLElement[] {
    const list = document.getElementById("roomScenarioList");
    if (!list) return [];
    return Array.from(list.querySelectorAll<HTMLElement>(".room-scenario-option"));
}

function setRoomScenarioActive(index: number): void {
    const options = roomScenarioOptionElements();
    if (!options.length) {
        roomScenarioActiveIndex = 0;
        return;
    }
    roomScenarioActiveIndex = Math.min(Math.max(index, 0), options.length - 1);
    options.forEach((option, optionIndex) => {
        option.classList.toggle("is-active", optionIndex === roomScenarioActiveIndex);
    });
    options[roomScenarioActiveIndex]?.scrollIntoView({ block: "nearest" });
}

function moveRoomScenarioActive(delta: number): void {
    const options = roomScenarioOptionElements();
    if (!options.length) return;
    setRoomScenarioActive((roomScenarioActiveIndex + delta + options.length) % options.length);
}

/**
 * 下拉浮层用 fixed 定位并跟随输入框；创建房间的 modal-body 有 60vh 滚动容器，
 * 绝对定位会被裁掉，fixed 可以稳定地浮在弹窗内容之上。
 *
 * 注意：fixed 的包含块不一定是视口 —— 祖先只要带 transform / filter /
 * backdrop-filter / contain，fixed 就会改为相对该祖先定位，而我们写入的是
 * getBoundingClientRect() 的视口坐标，两者叠加就表现为“下拉整体飘走”。
 * 创建房间弹窗的入场动画（abyssModalIn）正好给 .modal-content 加了
 * transform + filter，因此这里把浮层挂到 body 下，隔离所有祖先的包含块。
 */
function ensureRoomScenarioDropdownHost(dropdown: HTMLElement): void {
    if (roomScenarioDropdownHosted && dropdown.parentElement === document.body) return;
    document.body.appendChild(dropdown);
    roomScenarioDropdownHosted = true;
}

function positionRoomScenarioDropdown(): void {
    const dropdown = document.getElementById("roomScenarioDropdown");
    const input = document.getElementById("roomScenarioSearch") as HTMLInputElement | null;
    if (!dropdown || dropdown.hidden || !input) return;
    const rect = input.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const margin = 8;
    const viewportWidth = window.innerWidth;
    const viewportHeight = window.visualViewport?.height ?? window.innerHeight;
    const below = viewportHeight - rect.bottom - margin;
    const above = rect.top - margin;
    const openUp = below < 200 && above > below;
    const available = Math.max(0, (openUp ? above : below) - 6);
    // 视口坐标直接写死；同时显式清掉 CSS 里的 right/bottom，避免出现 over-constrained 的拉伸。
    const left = Math.max(margin, Math.min(rect.left, viewportWidth - rect.width - margin));
    dropdown.style.position = "fixed";
    dropdown.style.left = `${Math.round(left)}px`;
    dropdown.style.right = "auto";
    dropdown.style.width = `${Math.round(rect.width)}px`;
    dropdown.style.maxHeight = `${Math.round(Math.min(340, Math.max(140, available)))}px`;
    if (openUp) {
        dropdown.style.top = "auto";
        dropdown.style.bottom = `${Math.round(viewportHeight - rect.top + 6)}px`;
    } else {
        dropdown.style.bottom = "auto";
        dropdown.style.top = `${Math.round(rect.bottom + 6)}px`;
    }
}

/** 合并同一帧内的重复请求（滚动/缩放/动画结束可能连续触发）。 */
function scheduleRoomScenarioDropdownPosition(): void {
    if (roomScenarioDropdownFrame) return;
    roomScenarioDropdownFrame = window.requestAnimationFrame(() => {
        roomScenarioDropdownFrame = 0;
        positionRoomScenarioDropdown();
    });
}

function openRoomScenarioPicker(): void {
    const dropdown = document.getElementById("roomScenarioDropdown");
    const input = document.getElementById("roomScenarioSearch") as HTMLInputElement | null;
    if (!dropdown) return;
    ensureRoomScenarioDropdownHost(dropdown);
    // 输入框宽度会随弹窗尺寸变化，监听它比自己推窗口尺寸更可靠。
    if (!roomScenarioDropdownObserver && input && typeof ResizeObserver !== "undefined") {
        roomScenarioDropdownObserver = new ResizeObserver(scheduleRoomScenarioDropdownPosition);
        roomScenarioDropdownObserver.observe(input);
    }
    dropdown.hidden = false;
    input?.setAttribute("aria-expanded", "true");
    renderRoomScenarioPicker();
    scheduleRoomScenarioDropdownPosition();
}

function closeRoomScenarioPicker(): void {
    const dropdown = document.getElementById("roomScenarioDropdown");
    const input = document.getElementById("roomScenarioSearch") as HTMLInputElement | null;
    if (dropdown) dropdown.hidden = true;
    input?.setAttribute("aria-expanded", "false");
}

function selectRoomScenarioOption(option: HTMLElement): void {
    const rawId = (option.dataset.scenarioId || "").trim();
    if (!rawId) return;
    const numericId = Number(rawId);
    const id = Number.isFinite(numericId) && String(numericId) === rawId ? numericId : rawId;
    roomScenarioPickerSelected = {
        id,
        title: option.dataset.title || "",
        ...(option.dataset.rulesetId ? { rulesetId: option.dataset.rulesetId } : {}),
    };
    renderRoomScenarioPicker();
    closeRoomScenarioPicker();
}

function renderRoomScenarioPicker(): void {
    const list = document.getElementById("roomScenarioList");
    const empty = document.getElementById("roomScenarioEmpty");
    const selectedLabel = document.getElementById("roomScenarioSelected");
    if (!list) return;

    const input = document.getElementById("roomScenarioSearch") as HTMLInputElement | null;
    const filter = buildRoomScenarioFilter(input?.value || "");
    const favoriteIds = new Set(ScenarioFavorites.list());
    const scenarios = roomScenarioPickerScenarios
        .filter((scenario) => !filter.favoritesOnly || favoriteIds.has(scenario.id))
        .filter(filter.matches)
        .sort((left, right) => {
            const leftFavorite = favoriteIds.has(left.id) ? 0 : 1;
            const rightFavorite = favoriteIds.has(right.id) ? 0 : 1;
            return leftFavorite - rightFavorite || left.title.localeCompare(right.title, "zh-Hans-CN");
        });

    list.innerHTML = "";
    let selectedIndex = 0;
    scenarios.forEach((scenario, index) => {
        const selected = String(roomScenarioPickerSelected?.id ?? "") === String(scenario.id);
        if (selected) selectedIndex = index;
        const option = document.createElement("button");
        option.type = "button";
        option.className = `room-scenario-option${selected ? " selected" : ""}`;
        option.dataset.scenarioId = String(scenario.id);
        option.dataset.title = scenario.title;
        option.dataset.rulesetId = String(scenario.ruleset_id || "");
        option.setAttribute("role", "option");
        option.setAttribute("aria-selected", String(selected));

        const body = document.createElement("span");
        body.className = "room-scenario-option-body";
        const title = document.createElement("span");
        title.className = "room-scenario-option-title";
        title.textContent = scenario.title;
        const meta = document.createElement("span");
        meta.className = "room-scenario-option-meta";
        if (favoriteIds.has(scenario.id)) {
            const favorite = document.createElement("span");
            favorite.className = "room-scenario-option-favorite";
            const star = document.createElement("i");
            star.className = "fa fa-star";
            star.setAttribute("aria-hidden", "true");
            const label = document.createElement("span");
            label.textContent = "收藏";
            favorite.append(star, label);
            meta.append(favorite);
        }
        const author = document.createElement("span");
        author.className = "room-scenario-option-author";
        author.textContent = scenario.author || scenario.creator_username || "未知作者";
        const players = document.createElement("span");
        players.className = "room-scenario-option-players";
        players.textContent = `${scenario.playerCount} 人`;
        meta.append(author, players);
        body.append(title, meta);
        option.append(body);
        list.appendChild(option);
    });
    setRoomScenarioActive(selectedIndex);

    if (empty) empty.hidden = scenarios.length > 0;
    if (selectedLabel) {
        selectedLabel.hidden = !roomScenarioPickerSelected;
        selectedLabel.textContent = roomScenarioPickerSelected ? `已选择：${roomScenarioPickerSelected.title}` : "";
    }
    positionRoomScenarioDropdown();
}

async function loadRoomScenarioPicker(scenarioId?: number | string): Promise<void> {
    const list = document.getElementById("roomScenarioList");
    if (list) list.innerHTML = `<p class="room-scenario-loading">正在加载剧本…</p>`;
    try {
        const data = await TrpgApi.get<ApiResponse<Scenario[]>>("/api/scenarios");
        roomScenarioPickerScenarios = data.success && data.data ? data.data : [];
        if (scenarioId !== undefined && scenarioId !== null && scenarioId !== "") {
            const match = roomScenarioPickerScenarios.find(
                (scenario) => String(scenario.id) === String(scenarioId)
            );
            if (match) {
                roomScenarioPickerSelected = {
                    id: match.id,
                    title: match.title,
                    ...(match.ruleset_id ? { rulesetId: String(match.ruleset_id) } : {}),
                };
            }
        }
    } catch (error) {
        console.error("加载剧本列表失败:", error);
        roomScenarioPickerScenarios = [];
    }
    renderRoomScenarioPicker();
}

function updateRoomModeFields(): void {
    const mode = (document.getElementById("roomModeSelect") as HTMLSelectElement | null)?.value || "scripted";
    const scenarioField = document.getElementById("roomScenarioField") as HTMLElement | null;
    const requiredMark = document.getElementById("roomScenarioRequiredMark") as HTMLElement | null;
    const hint = document.getElementById("roomModeHint");
    const searchInput = document.getElementById("roomScenarioSearch") as HTMLInputElement | null;
    if (mode === "freeform") {
        if (scenarioField) scenarioField.hidden = true;
        if (requiredMark) requiredMark.hidden = true;
        if (searchInput) searchInput.value = "";
        roomScenarioPickerSelected = null;
        closeRoomScenarioPicker();
        if (hint) hint.textContent = "无需选择剧本，AI KP 将自由发挥；剧本相关工具与世界意志不可用。";
    } else if (mode === "manual") {
        if (scenarioField) scenarioField.hidden = false;
        if (requiredMark) requiredMark.hidden = true;
        if (hint) hint.textContent = "AI 不参与叙事，玩家自行推进；剧本仅作自查资料，可不选。";
    } else {
        if (scenarioField) scenarioField.hidden = false;
        if (requiredMark) requiredMark.hidden = false;
        if (hint) hint.textContent = "需要选择剧本，由 AI KP 主持叙事。";
    }
}

async function openCreateRoomModal(scenarioId?: number): Promise<void> {
    populateCharacterSelectors();
    roomScenarioPickerSelected = null;
    closeRoomScenarioPicker();
    const searchInput = document.getElementById("roomScenarioSearch") as HTMLInputElement | null;
    if (searchInput) searchInput.value = "";
    const modeSelect = document.getElementById("roomModeSelect") as HTMLSelectElement | null;
    if (modeSelect) modeSelect.value = "scripted";
    updateRoomModeFields();

    const roomNameInput = document.getElementById("saveName") as HTMLInputElement | null;
    if (roomNameInput) roomNameInput.value = "";
    // 每次打开创建窗口都重置为默认的私人房间
    const visibilitySelect = document.getElementById("roomVisibilitySelect") as HTMLSelectElement | null;
    if (visibilitySelect) visibilitySelect.value = "private";
    const modalElement = document.getElementById("createSaveModal");
    if (modalElement) bootstrap.Modal.getOrCreateInstance(modalElement).show();

    await loadRoomScenarioPicker(scenarioId);
}

async function createRoom(): Promise<void> {
    return runRoomAction("create-room", "confirmCreateSave", async () => {
        await createRoomUnlocked();
    });
}

async function createRoomUnlocked(): Promise<void> {
    const roomName = (document.getElementById("saveName") as HTMLInputElement | null)?.value.trim() || "";
    const roomMode = (document.getElementById("roomModeSelect") as HTMLSelectElement | null)?.value || "scripted";
    const scenarioId = roomMode === "freeform" ? undefined : roomScenarioPickerSelected?.id;
    const scenarioTitle = roomMode === "freeform" ? "" : (roomScenarioPickerSelected?.title || "");

    if (!roomName) {
        showNotification("请输入房间名称", "error");
        return;
    }
    if (roomMode === "scripted" && !scenarioId) {
        showNotification("AI 主持剧本的房间必须选择剧本", "error");
        return;
    }

    // 剧本决定房间规则集：建房后用房间实际规则集筛选可绑定角色卡。
    const scenarioRulesetId = roomMode === "freeform" ? "" : String(roomScenarioPickerSelected?.rulesetId || "").trim();

    let createdRoom: Room;
    try {
        // 先建房（不绑卡）：创建者以无卡成员身份成为房主，随后再决定要不要绑卡。
        const data = await TrpgApi.post<ApiResponse<Room>>("/api/rooms", {
            name: roomName,
            room_mode: roomMode,
            ...(scenarioId ? { scenario_id: scenarioId, scenario_title: scenarioTitle } : {}),
            visibility: (document.getElementById("roomVisibilitySelect") as HTMLSelectElement | null)?.value || "private",
        });
        if (!data.success || !data.data) {
            showNotification(`创建房间失败：${data.message || data.error || "未知错误"}`, "error");
            return;
        }
        createdRoom = data.data;
    } catch (error) {
        showNotification(`创建房间失败：${roomErrorMessage(error)}`, "error");
        return;
    }

    const roomLabel = createdRoom.room_code || createdRoom.code || createdRoom.id;
    try {
        // 先关闭建房弹窗并等动画结束，再弹出选卡弹窗，避免两个弹窗叠在一起。
        await hideModalAndWait("createSaveModal");
        await enterRoom(createdRoom);
        await loadRoomsList();

        const roomEntrySelection = await promptRoomEntryCharacterSelection(
            "bind",
            createdRoom.id,
            roomSkillBaseOverrides(createdRoom),
            { allowCardless: true, rulesetId: String(createdRoom.ruleset_id || scenarioRulesetId || "") },
        );
        // 去建角色卡：房间已创建并进入，建完卡后可在房间内自行绑定。
        if (roomEntrySelection?.createCharacter) {
            showNotification(`房间已创建：${roomLabel}，已以旁观玩家身份进入`, "success");
            return;
        }
        if (roomEntrySelection?.presetCardId) {
            const bound = await bindSelfPresetCard(createdRoom.id, roomEntrySelection.presetCardId);
            if (bound) {
                showNotification(`房间已创建：${roomLabel}，已使用剧本预设角色卡`, "success");
                return;
            }
        }
        if (roomEntrySelection?.characterCard) {
            const bound = await bindSelfCharacterCard(createdRoom.id, roomEntrySelection.characterCard);
            if (bound) {
                showNotification(`房间已创建：${roomLabel}，角色卡已绑定`, "success");
                return;
            }
        }
        // 直接进入 / 取消：保持旁观玩家身份，之后仍可在房间成员栏绑定角色卡。
        showNotification(`房间已创建：${roomLabel}，已以旁观玩家身份进入，可在房间内绑定角色卡`, "success");
    } catch (error) {
        // 房间已经创建成功，这里失败只影响进入 / 选卡，不要把提示说成创建失败。
        console.error("房间已创建，但进入或选卡流程出错:", error);
        showNotification(`房间已创建：${roomLabel}，可在房间列表中找到它`, "warning");
    }
}

/** 关闭弹窗并等待动画结束；两个弹窗连续切换时避免遮罩层叠加。 */
function hideModalAndWait(modalId: string): Promise<void> {
    const element = document.getElementById(modalId);
    if (!element || typeof bootstrap === "undefined") return Promise.resolve();
    const instance = bootstrap.Modal.getInstance(element);
    if (!instance || !element.classList.contains("show")) return Promise.resolve();
    return new Promise((resolve) => {
        let settled = false;
        const retryHideOnShown = (): void => {
            if (!settled) instance.hide();
        };
        const finish = (): void => {
            if (settled) return;
            settled = true;
            element.removeEventListener("hidden.bs.modal", finish);
            element.removeEventListener("shown.bs.modal", retryHideOnShown);
            resolve();
        };
        element.addEventListener("hidden.bs.modal", finish);
        // 若弹窗仍在入场过渡中，Bootstrap 5 的 hide() 会直接忽略；待 shown 后立即补关一次。
        element.addEventListener("shown.bs.modal", retryHideOnShown, { once: true });
        instance.hide();
        // 兜底：动画被外部环境打断时也要继续流程。
        window.setTimeout(finish, 600);
    });
}

/**
 * 选中剧本预设卡后把自己绑上去。
 *
 * 走的是成员卡接口的 ``preset_card_id`` 分支：预设卡不属于任何账号，玩家可以
 * 自己绑自己，不需要房管权限（``preset-cards/<id>/bind`` 是房管改绑用的）。
 */
async function bindSelfPresetCard(roomId: string, presetCardId: string): Promise<Room | null> {
    const userId = String(window.currentUser?.user_id || "");
    if (!userId || !roomId || !presetCardId) return null;
    const response = await TrpgApi.put<ApiResponse<Room>>(
        `/api/rooms/${encodeURIComponent(roomId)}/members/${encodeURIComponent(userId)}/character`,
        { preset_card_id: presetCardId },
    );
    if (!response.success || !response.data) {
        showNotification(
            response.message || response.error || "使用剧本预设角色卡失败",
            "error"
        );
        return null;
    }
    // 预设卡不是自己的资产，不进「上次使用的角色卡」这类按 id 记住的本地状态。
    TrpgCookies.remove(getLastRoomCharacterStorageKey(roomId));
    await enterRoom(response.data);
    return response.data;
}

/** 建房后补绑自己的角色卡；失败时提示并保持旁观状态。 */
async function bindSelfCharacterCard(roomId: string, characterCard: Partial<COC7CharacterCard>): Promise<Room | null> {
    const userId = String(window.currentUser?.user_id || "");
    if (!userId) return null;
    const response = await TrpgApi.put<ApiResponse<Room>>(
        `/api/rooms/${encodeURIComponent(roomId)}/members/${encodeURIComponent(userId)}/character`,
        { character_card: characterCard },
    );
    if (!response.success || !response.data) {
        showNotification(
            characterCardConflictMessage(response) || response.message || response.error || "绑定角色卡失败",
            "error"
        );
        return null;
    }
    syncRoomCharacterSelection(roomId, characterCard);
    await enterRoom(response.data);
    return response.data;
}

/**
 * 角色卡已被其它活跃房间占用时，返回一条能指导下一步的提示。
 *
 * 后端在 409 里带了占用房间与角色卡名，这里拼成「哪张卡、在哪个房间、
 * 该换卡还是该退出」，避免用户只看到一句无法处理的通用错误。
 */
function characterCardConflictMessage(response: ApiResponse<unknown>): string {
    const conflict = (response as { conflict?: { room_id?: string; room_name?: string; card_name?: string } }).conflict;
    if (response.error !== "character_card_in_use" || !conflict) return "";
    const roomName = conflict.room_name || conflict.room_id || "另一个房间";
    const cardName = conflict.card_name ? `角色卡「${conflict.card_name}」` : "这张角色卡";
    return `${cardName}正在《${roomName}》中使用：换一张角色卡再进入，或先让房主把你移出那个房间。`;
}

async function joinRoomByCode(): Promise<void> {
    return runRoomAction("join-room", "joinRoom", async () => {
        await joinRoomByCodeUnlocked();
    });
}

async function joinRoomByCodeUnlocked(): Promise<void> {
    const roomCode = (document.getElementById("roomCodeInput") as HTMLInputElement | null)?.value.trim() || "";
    if (!roomCode) {
        showNotification("请输入房间码", "error");
        return;
    }

    // 先用房间码查询模式：无 AI 房间允许不绑定角色卡进入。
    let allowCardless = false;
    let lookedUpRoomId: string | null = null;
    try {
        const lookup = await TrpgApi.get<ApiResponse<RoomLookupResult>>(`/api/rooms/lookup?code=${encodeURIComponent(roomCode)}`);
        if (!lookup.success || !lookup.data) {
            showNotification(`加入房间失败：${lookup.message || lookup.error || "房间码无效"}`, "error");
            return;
        }
        allowCardless = lookup.data.ai_kp_enabled === false;
        // 已知房间 id 才能拉「剧本预设角色卡」（仅对已是成员的账号可见）。
        lookedUpRoomId = lookup.data.id ? String(lookup.data.id) : null;
    } catch (error) {
        showNotification(`加入房间失败：${roomErrorMessage(error)}`, "error");
        return;
    }

    let roomEntrySelection = await promptRoomEntryCharacterSelection("join", lookedUpRoomId, {}, { allowCardless });
    if (!roomEntrySelection) return;
    if (roomEntrySelection.createCharacter || roomEntrySelection.action === "create") return;

    try {
        // 角色卡冲突时重新打开选卡弹窗，让用户当场换卡；每次重试都由用户确认，不会空转。
        while (true) {
            const endpoint = roomEntrySelection.action === "invisible" ? "/api/rooms/spectate" : "/api/rooms/join";
            const data = await TrpgApi.post<ApiResponse<Room>>(endpoint, {
                room_code: roomCode,
                ...(roomEntrySelection.action === "invisible" || !roomEntrySelection.characterCard
                    ? {}
                    : { character_card: roomEntrySelection.characterCard }),
            });
            if (data.success && data.data) {
                const wasInvisible = roomEntrySelection.action === "invisible";
                await enterRoom(data.data);
                await loadRoomsList();
                if (wasInvisible) {
                    showNotification("已隐身进入房间", "success");
                    return;
                }
                showNotification("已加入房间", "success");
                // 无卡进入时，房间若提供剧本预设角色卡，进房后再问一次（预设卡接口只对成员开放）。
                if (!roomEntrySelection.characterCard) {
                    await offerPresetCardAfterEntry(String(data.data.id));
                }
                return;
            }
            const conflictMessage = characterCardConflictMessage(data);
            if (!conflictMessage) {
                showNotification(`加入房间失败：${data.message || data.error || "未知错误"}`, "error");
                return;
            }
            showNotification(conflictMessage, "error");
            const retry = await promptRoomEntryCharacterSelection("join", lookedUpRoomId, {}, { allowCardless });
            if (!retry || retry.createCharacter || retry.action === "create" || retry.action === "invisible") return;
            roomEntrySelection = retry;
        }
    } catch (error) {
        showNotification(`加入房间失败：${roomErrorMessage(error)}`, "error");
    }
}

async function loadRoomsList(): Promise<void> {
    try {
        const data = await TrpgApi.get<ApiResponse<Room[]>>("/api/rooms");
        if (data.success && data.data) {
            // Archived rooms are kept in place (still returned by /api/rooms with
            // archived=true), so only add legacy archive-only entries that are not
            // already present to avoid duplicates.
            const roomIds = new Set(data.data.map((room) => room.id));
            const archives = await TrpgApi.get<ApiResponse<Room[]>>("/api/room-archives");
            const archived = (archives.success ? archives.data || [] : [])
                .filter((item) => !roomIds.has(item.id))
                .map((item) => ({ ...item, archived: true, invisible_view: true, members: [] } as Room));
            renderRoomsList([...data.data, ...archived]);
        }
    } catch (error) {
        console.error("加载房间列表失败:", error);
    }
}

function renderRoomsList(rooms: Room[]): void {
    const roomListContainer = document.getElementById("saveList");
    if (!roomListContainer) return;

    if (rooms.length === 0) {
        roomListContainer.innerHTML = window.TrpgTemplates.render("room-empty-list");
        return;
    }

    roomListContainer.innerHTML = window.TrpgTemplates.render("room-card-grid", {
        cardsHtml: rooms.map((room) => renderRoomCard(room)).join(""),
    });

    roomListContainer.querySelectorAll<HTMLButtonElement>(".view-room-btn").forEach((button) => {
        button.addEventListener("click", async () => {
            const card = button.closest<HTMLElement>(".save-card");
            const roomId = card?.dataset.roomId;
            if (roomId) await openRoomDetail(roomId);
        });
    });
}

/** 房间卡右上角的规则集标签；与角色卡共用 `.character-card-tag` 样式。 */
function roomRulesetTagHtml(room: Room): string {
    const rulesetId = String(room.ruleset_id || room.scenario?.ruleset_id || "").trim().toLowerCase();
    if (!rulesetId) return "";
    const tag = window.TrpgRulesetMeta?.tag(rulesetId) || "";
    if (!tag) return "";
    const escape = window.TrpgTemplates.escapeHtml;
    return `<span class="character-card-tag" data-ruleset="${escape(rulesetId)}">${escape(tag)}</span>`;
}

function roomCoverHtml(room: Room): string {
    // 没有封面时整块不渲染：空 src 会让浏览器显示破图图标。
    if (!room.cover || !String(room.cover).trim()) {
        return "";
    }
    const src = String(room.cover).replace(/[&<>"']/g, (ch) => {
        switch (ch) {
            case "&": return "&amp;";
            case "<": return "&lt;";
            case ">": return "&gt;";
            case '"': return "&quot;";
            default: return "&#39;";
        }
    });
    return `<img class="room-card-cover" src="${src}" alt="" loading="lazy" decoding="async" style="width:100%;height:120px;object-fit:cover;border-radius:0.25rem 0.25rem 0 0">`;
}

function renderRoomCard(room: Room): string {
    const isActive = currentRoom?.id === room.id;
    const members = activeRoomMembers(room).map((member) => member.username).join(", ") || "-";
    return window.TrpgTemplates.render("room-card", {
        roomId: room.id,
        activeClass: isActive ? "border-primary border-2 shadow-lg" : "",
        activeHeaderHtml: isActive ? window.TrpgTemplates.render("room-active-header") : "",
        coverHtml: roomCoverHtml(room),
        archivedBadgeHtml: room.archived || room.archived_at ? window.TrpgTemplates.render("room-archived-badge", { archivedAt: room.archived_at || "" }) : "",
        name: room.name,
        rulesetTagHtml: roomRulesetTagHtml(room),
        visibilityBadgeHtml: roomVisibilityBadge(room),
        modeBadgeHtml: roomModeBadge(room),
        roomCode: room.room_code || room.code || "-",
        scenarioTitle:
            room.scenario_title ||
            (room.scenario_binding === "none" || room.room_mode === "freeform"
                ? "自由叙事（无剧本）"
                : room.ai_kp_enabled === false || room.room_mode === "manual"
                  ? "无 AI 主持（无剧本）"
                  : "未知"),
        members,
        onlineCount: formatRoomOnlineCount(room),
        usageHtml:
            room.usage && room.ai_kp_enabled !== false
                ? `<br><small class="text-muted room-card-usage">AI 用量：${roomUsageText(room.usage)}</small>`
                : "",
        actionLabel: isActive ? "管理房间" : "进入房间",
    });
}

async function openRoomDetail(roomId: string): Promise<void> {
    try {
        // Prefer the live room so that archived rooms (kept in place) retain all
        // non-AI features (dice, history, tools). Fall back to the archive
        // snapshot only for legacy rooms that were moved/removed.
        const data = await TrpgApi.get<ApiResponse<Room>>(`/api/rooms/${roomId}`);
        if (!data.success || !data.data) {
            const archiveResponse = await TrpgApi.get<ApiResponse<Room>>(`/api/room-archives/${encodeURIComponent(roomId)}`);
            if (archiveResponse.success && archiveResponse.data) {
                const legacyArchive = { ...archiveResponse.data, archived: true, invisible_view: true } as Room;
                if (archiveResponse.data.archived_at) legacyArchive.archived_at = archiveResponse.data.archived_at;
                await enterRoom(legacyArchive);
                return;
            }
            showNotification(`加载房间失败: ${data.message || data.error || "未知错误"}`, "error");
            return;
        }

        // A refresh restores the room from its cookie. If the server already
        // has an active member record with a bound card, re-enter directly.
        // Prompting here races character-card loading and can incorrectly
        // present an empty selector, while also rebinding the card.
        const currentUserId = String(window.currentUser?.user_id || "");
        const existingMember = currentUserId
            ? activeRoomMembers(data.data).find((member) => String(member.user_id) === currentUserId)
            : undefined;
        // 已有成员记录（即使没有角色卡）直接恢复房间：旁观进入的玩家可以在房内再绑定。
        if (existingMember || isElevatedUser()) {
            await enterRoom(data.data);
            return;
        }

        // 无 AI 房间允许不绑定角色卡进入；其余模式在进入前仍引导选择。
        const cardlessAllowed = data.data.ai_kp_enabled === false;
        const roomEntrySelection = await promptRoomEntryCharacterSelection("join", roomId, roomSkillBaseOverrides(data.data), {
            allowCardless: cardlessAllowed,
            rulesetId: String(data.data.ruleset_id || ""),
        });
        if (!roomEntrySelection || roomEntrySelection.createCharacter || roomEntrySelection.action === "create") return;

        if (roomEntrySelection.action === "invisible") {
            const spectateResponse = await TrpgApi.get<ApiResponse<Room>>(`/api/rooms/${encodeURIComponent(roomId)}/spectate`);
            if (!spectateResponse.success || !spectateResponse.data) {
                showNotification(spectateResponse.message || spectateResponse.error || "隐身进入房间失败", "error");
                return;
            }
            await enterRoom(spectateResponse.data);
            showNotification("已隐身进入房间", "success");
            return;
        }

        const userId = currentUserId;
        if (!userId) return;

        if (!roomEntrySelection.characterCard) {
            if (!existingMember) {
                const joinResponse = await TrpgApi.post<ApiResponse<Room>>("/api/rooms/join", {
                    room_code: data.data.room_code || data.data.code,
                });
                if (!joinResponse.success || !joinResponse.data) {
                    showNotification(
                        characterCardConflictMessage(joinResponse) || joinResponse.message || joinResponse.error || "加入房间失败",
                        "error"
                    );
                    return;
                }
                await enterRoom(joinResponse.data);
            } else {
                await enterRoom(data.data);
            }
            // 预设卡列表接口只对房间成员开放（进房前调用会 403），所以顺序固定为
            // 「先成为成员 → 再拉预设卡 → 再让玩家选」，与建房的预设卡流程一致。
            if (roomEntrySelection.presetCardId) {
                const bound = await bindSelfPresetCard(roomId, roomEntrySelection.presetCardId);
                if (bound) {
                    showNotification("已加入房间，已使用剧本预设角色卡", "success");
                    return;
                }
            }
            showNotification("已进入房间（未绑定角色卡，仅可使用基础掷骰）", "success");
            await offerPresetCardAfterEntry(roomId);
            return;
        }

        if (!existingMember) {
            const joinResponse = await TrpgApi.post<ApiResponse<Room>>("/api/rooms/join", {
                room_code: data.data.room_code || data.data.code,
                character_card: roomEntrySelection.characterCard,
            });
            if (!joinResponse.success || !joinResponse.data) {
                showNotification(
                    characterCardConflictMessage(joinResponse) || joinResponse.message || joinResponse.error || "加入房间失败",
                    "error"
                );
                return;
            }
            await enterRoom(joinResponse.data);
            showNotification("已加入房间", "success");
            return;
        }

        const bindResponse = await TrpgApi.put<ApiResponse<Room>>(
            `/api/rooms/${encodeURIComponent(roomId)}/members/${encodeURIComponent(userId)}/character`,
            { character_card: roomEntrySelection.characterCard },
        );
        if (!bindResponse.success || !bindResponse.data) {
            showNotification(
                characterCardConflictMessage(bindResponse) || bindResponse.message || bindResponse.error || "绑定角色卡失败",
                "error"
            );
            return;
        }
        await enterRoom(bindResponse.data);
    } catch (error) {
        showNotification(`加载房间失败: ${roomErrorMessage(error)}`, "error");
    }
}

async function enterRoom(room: Room): Promise<void> {
    const previousRoomId = currentRoom?.id ? String(currentRoom.id) : "";
    if (currentRoom?.id) window.leaveSocketRoom?.(currentRoom.id);

    currentRoom = room;
    window.currentRoom = currentRoom;
    if (previousRoomId !== "" && previousRoomId !== String(room.id || "")) {
        window.TrpgThemeFx?.emit("scene_transition");
    }
    // 角色卡面按房间规则集切换模块；进入房间后立即同步一次。
    window.dispatchEvent(new CustomEvent("trpg:room-changed", { detail: { room } }));
    // 只有进入房间后才会启用该房间的背景音乐（离开房间时清空）。
    window.TrpgBgm?.setRoom(room);
    // 实时配乐/配图同样按房间作用域恢复：读取上次段落与最近场景图。
    window.TrpgImmersive?.setRoom(room);
    // 房间规则优先级最高：切换房间后重建技能基础值，使新房规即时生效。
    void defaultRoomCharacterSheet()?.reloadSkillBases?.();
    window.restoreThinkingState?.();
    window.resumePendingAIRequest?.();
    const invisibleView = room.invisible_view === true;
    if (invisibleView) TrpgCookies.remove(getLastRoomStorageKey());
    else TrpgCookies.set(getLastRoomStorageKey(), room.id);

    showRoomDetailView();
    updateRoomDetail(room);
    updateHomeRoomMeta();
    const messages = Array.isArray(room.messages)
        ? room.messages
        : window.getCurrentChatMessages?.() || [];
    window.renderChatMessages?.(messages);
    setText("homeRoomTitle", room.name);
    setText("homeRoomOnlineCount", formatRoomOnlineCount(room));
    // workspace 顶栏/场景名与在线人数由统一事件同步，避免重复查询 DOM。
    window.dispatchEvent(new CustomEvent("trpg:room-meta", { detail: { room } }));
    const selfMember = activeRoomMembers(room).find((member) => String(member.user_id) === String(window.currentUser?.user_id));
    if (selfMember?.character_card) {
        syncRoomCharacterSelection(room.id, selfMember.character_card);
    }
    window.setChatReadOnly?.(invisibleView);
    applyInvisibleRoomView(invisibleView);
    if (invisibleView) {
        window.RoomNarrative?.clear();
        renderRoomNodeList([]);
        return;
    }
    void window.RoomNarrative?.load(room.id);
    window.TrpgWorldOverride?.refresh(room);
    void window.TrpgCombat?.refresh();
    await enforceSelfCardSkillBaseLimit(room);
    window.joinSocketRoom?.(room.id);
    await loadRoomNodes();
}

/**
 * 进入房间后兜底校验当前用户角色卡：超过房规上限时提示，用户确认后按上限裁剪并回写服务器。
 * 覆盖「按房间码加入」这类进入前拿不到房规的场景。
 */
async function enforceSelfCardSkillBaseLimit(room: Room): Promise<void> {
    const overrides = roomSkillBaseOverrides(room);
    if (!Object.keys(overrides).length) return;
    const userId = String(window.currentUser?.user_id || "");
    if (!userId) return;
    const card = (room.members || []).find((member) => String(member.user_id) === userId)?.character_card;
    if (!card) return;
    const clamped = await enforceSkillBaseLimits(card, overrides, "该角色卡的基础值超过本房间规则上限。");
    if (!clamped || clamped === card) return;
    const response = await TrpgApi.put<ApiResponse<Room>>(
        `/api/rooms/${encodeURIComponent(room.id)}/members/${encodeURIComponent(userId)}/character`,
        { character_card: clamped }
    );
    if (!response.success || !response.data) return;
    currentRoom = response.data;
    window.currentRoom = currentRoom;
    updateRoomDetail(currentRoom);
}

function applyInvisibleRoomView(invisible: boolean): void {
    document.querySelectorAll<HTMLElement>("[data-room-sensitive]").forEach((element) => {
        // data-room-sensitive-self：显隐由面板自己的渲染函数决定（例如「剧本预设角色卡」
        // 没预设卡时整块收起、对普通成员也收起）。上帝视角回到普通视图时不能在这轮
        // 「整体显示」里把它硬拉出来，否则无内容的房间会露出一个空壳卡片。
        if (!invisible && element.dataset.roomSensitiveSelf === "true") return;
        element.hidden = invisible;
    });
    const onlineCount = document.getElementById("homeRoomOnlineCount") as HTMLElement | null;
    if (onlineCount) onlineCount.hidden = invisible;
    const memberPanel = document.getElementById("homeRoomMembers") as HTMLElement | null;
    if (memberPanel) memberPanel.hidden = invisible;
    updateHomeRoomMeta();
    const deleteButton = document.getElementById("deleteSave") as HTMLButtonElement | null;
    const createNodeButton = document.getElementById("createSaveNode") as HTMLButtonElement | null;
    if (deleteButton) deleteButton.hidden = invisible;
    if (createNodeButton) createNodeButton.hidden = invisible;
    // 上帝视角不是房间成员，退出/移交入口随之隐藏。
    const leaveButton = document.getElementById("leaveRoom") as HTMLButtonElement | null;
    if (leaveButton && invisible) leaveButton.hidden = true;
    const transferOwnerButton = document.getElementById("transferRoomOwner") as HTMLButtonElement | null;
    if (transferOwnerButton && invisible) transferOwnerButton.hidden = true;
}

function showRoomListView(): void {
    window.RoomNarrative?.clear();
    setDisplay("save-list-view", "block");
    setDisplay("save-detail-view", "none");
    void loadRoomsList();
}

function showRoomDetailView(): void {
    setDisplay("save-list-view", "none");
    setDisplay("save-detail-view", "block");
}

function updateRoomDetail(room: Room): void {
    const aiEnabled = room.ai_kp_enabled !== false;
    const freeformRoom = room.scenario_binding === "none" || room.room_mode === "freeform";
    const manualRoom = !aiEnabled || room.room_mode === "manual";
    setText("saveDetailTitle", room.name);
    const modeBadge = document.getElementById("roomDetailModeBadge") as HTMLElement | null;
    if (modeBadge) {
        modeBadge.textContent = roomModeLabel(room);
        modeBadge.className = `badge mt-1 ${roomModeBadgeClass(room)}`;
        modeBadge.style.display = "inline-block";
    }
    setText("roomDetailModeHint", roomModeDescription(room));
    setText("saveCreatedAt", room.created_at || "-");
    setText(
        "saveScenarioTitle",
        room.scenario_title || (freeformRoom ? "自由叙事（无剧本）" : manualRoom ? "无 AI 主持（无剧本）" : "-")
    );
    setText("saveParticipants", activeRoomMembers(room).map((member) => member.username).join(", ") || "-");
    setText("roomDetailCode", room.room_code || room.code || "-");
    const visibilityBadge = document.getElementById("roomDetailVisibility") as HTMLElement | null;
    if (visibilityBadge) {
        const isPublic = roomVisibility(room) === "public";
        visibilityBadge.textContent = roomVisibilityLabel(room);
        visibilityBadge.className = `badge ms-1 ${isPublic ? "bg-info text-dark" : "bg-secondary"}`;
        visibilityBadge.style.display = "inline-block";
    }
    setText("homeRoomOnlineCount", formatRoomOnlineCount(room));
    renderRoomCharacterBindings(room);
    // 剧本预设角色卡面板（房主 / 房管可见，异步拉取，非房管时内部直接收起）。
    void renderRoomPresetCards(room);
    renderRoomMemberList(room);
    updateStartScenarioButton(room);
    const archiveButton = document.getElementById("archiveRoom") as HTMLButtonElement | null;
    if (archiveButton) {
        // 仅 scripted 房间需要先到达结局；无剧本 / 无 AI 房间可显式归档。
        // 幕间中即使 completed_at 缺失也允许归档（走「结束幕间 + 归档」链路）。
        const requiresEnding = room.scenario_binding === "required";
        const interludeActive = room.interlude?.active === true;
        archiveButton.hidden = Boolean(
            room.archived
                || !canManageRoom(room)
                || (requiresEnding && !room.completed_at && !interludeActive)
        );
        archiveButton.textContent = roomText("room.action.archive", "归档房间");
    }
    const houseRulesButton = document.getElementById("editHouseRules") as HTMLButtonElement | null;
    if (houseRulesButton) houseRulesButton.hidden = Boolean(room.archived) || !canManageRoom(room);
    // 「导入世界包」仅 dnd5e 房间对房主/房管开放（插件端点按 ruleset 拒绝非 5e 房间）。
    const worldImportButton = document.getElementById("importWorldPackage") as HTMLButtonElement | null;
    if (worldImportButton) {
        worldImportButton.hidden = Boolean(room.archived)
            || !canManageRoom(room)
            || String(room.ruleset_id || "").trim().toLowerCase() !== "dnd5e";
    }
    // 「切换剧本」仅管理员/房主可见，且已归档或自由叙事房间不再允许换绑。
    const switchScenarioButton = document.getElementById("switchScenario") as HTMLButtonElement | null;
    if (switchScenarioButton) {
        switchScenarioButton.hidden = Boolean(room.archived) || !canManageRoom(room) || freeformRoom;
    }
    const deleteButton = document.getElementById("deleteSave") as HTMLButtonElement | null;
    if (deleteButton) deleteButton.hidden = Boolean(room.archived);
    // 「退出房间」只对房间里仍在场的自己显示；上帝视角（invisible_view）不是成员，不提供。
    const selfId = String(window.currentUser?.user_id);
    const activeMembers = activeRoomMembers(room);
    const selfMember = activeMembers.find((member) => String(member.user_id) === selfId);
    const leaveButton = document.getElementById("leaveRoom") as HTMLButtonElement | null;
    if (leaveButton) {
        leaveButton.hidden = room.invisible_view === true || !selfMember;
    }
    // 「移交房主」仅当前用户是房主、且房间里还有其它活跃成员时显示。
    const transferOwnerButton = document.getElementById("transferRoomOwner") as HTMLButtonElement | null;
    if (transferOwnerButton) {
        const otherActiveCount = activeMembers.filter((member) => String(member.user_id) !== selfId).length;
        transferOwnerButton.hidden = Boolean(room.archived)
            || room.invisible_view === true
            || !selfMember
            || String(room.creator_id) !== selfId
            || otherActiveCount === 0;
    }
    const archivedBadge = document.getElementById("roomDetailArchivedBadge") as HTMLElement | null;
    if (archivedBadge) archivedBadge.style.display = room.archived ? "inline-block" : "none";
    // 房间内嵌控制台：仅显示本房间日志，房主/管理员可执行房间域命令。
    window.openRoomConsole?.(room.id, {
        canExecute: canManageRoom(room),
        archived: Boolean(room.archived),
        invisibleView: room.invisible_view === true,
    });
    // 房间背景音乐面板：房主/房间管理员可编辑，其他成员只读。
    void window.TrpgBgm?.renderRoomPlaylist(room, { editable: canManageRoom(room) && !room.archived });
    renderRoomUsage(aiEnabled ? room.usage : undefined);
    const chatInput = document.getElementById("chatInput") as HTMLInputElement | null;
    if (chatInput && !window.syncChatTargetUi) {
        chatInput.placeholder = manualRoom
            ? "无 AI KP 房间：消息仅发送给房间玩家，掷骰仍可用"
            : "向 KP 声明行动或提问…";
        if (manualRoom) delete chatInput.dataset.i18nPlaceholder;
        else chatInput.dataset.i18nPlaceholder = "chat.placeholder.room_required";
    }
    window.syncChatTargetUi?.();
}

window.refreshRoomArchiveUi = (): void => {
    if (currentRoom) updateRoomDetail(currentRoom);
};

/**
 * 收到「房间成员变化」事件时重新拉取当前房间，刷新在线状态、角色配色与成员列表。
 * 只更新成员相关 UI，不重绘聊天记录，避免打断正在阅读的消息。
 */
async function refreshCurrentRoomMembers(): Promise<void> {
    const room = currentRoom;
    if (!room?.id || room.invisible_view) return;
    try {
        const response = await TrpgApi.get<ApiResponse<Room>>(`/api/rooms/${encodeURIComponent(room.id)}`);
        if (!response.success || !response.data) return;
        const nextRoom: Room = { ...response.data, messages: room.messages ?? [] };
        currentRoom = nextRoom;
        window.currentRoom = nextRoom;
        updateRoomDetail(nextRoom);
        setText("homeRoomOnlineCount", formatRoomOnlineCount(nextRoom));
        renderRoomMemberList(nextRoom);
    } catch {
        /* 网络异常时静默忽略，等待下一次事件刷新 */
    }
}

window.refreshCurrentRoomMembers = refreshCurrentRoomMembers;
window.updateRoomCardPresence = updateRoomCardPresence;
window.refreshRoomNodes = loadRoomNodes;

function canManageRoom(room: Room): boolean {
    if (isElevatedUser()) return true;
    const selfId = String(window.currentUser?.user_id || "");
    // 房主身份以 creator_id 为准：成员记录里的 room_role 可能缺失或滞后（老房间、
    // 转让房主后的旧快照、手工改过的 info.json），只看 room_role 会把房主自己挡在外面。
    if (selfId && String(room.creator_id || "") === selfId) return true;
    const self = activeRoomMembers(room).find((member) => String(member.user_id) === selfId);
    return Boolean(self && (self.room_role === "owner" || self.room_role === "admin"));
}

const ROOM_CURRENCY_SYMBOLS: Record<string, string> = { CNY: "¥", USD: "$", EUR: "€", JPY: "¥" };

function formatRoomTokenCount(value: number): string {
    const count = Math.max(0, Number(value) || 0);
    if (count >= 100000000) return `${(count / 100000000).toFixed(2)} 亿`;
    if (count >= 10000) return `${(count / 10000).toFixed(2)} 万`;
    return count.toLocaleString("zh-CN");
}

function formatRoomCosts(costs: Record<string, number> | undefined): string {
    const entries = Object.entries(costs || {}).filter(([, amount]) => Number(amount) > 0);
    if (!entries.length) return "未配置单价";
    return entries
        .map(([currency, amount]) => `${ROOM_CURRENCY_SYMBOLS[currency] || `${currency} `}${Number(amount).toFixed(4)}`)
        .join(" + ");
}

function roomUsageText(usage: RoomUsage | undefined): string {
    if (!usage) return "";
    return `${formatRoomTokenCount(usage.total_tokens)} tokens · ${formatRoomCosts(usage.costs)}`;
}

function roomUsageTooltip(usage: RoomUsage | undefined): string {
    if (!usage) return "";
    const lines = [
        `请求次数：${usage.requests || 0}`,
        `输入 tokens：${formatRoomTokenCount(usage.prompt_tokens)}`,
        `输出 tokens：${formatRoomTokenCount(usage.completion_tokens)}`,
        `总 tokens：${formatRoomTokenCount(usage.total_tokens)}`,
        `累计花费：${formatRoomCosts(usage.costs)}`,
    ];
    if (usage.updated_at) lines.push(`最后更新：${usage.updated_at}`);
    return lines.join("\n");
}

/**
 * 房间用量只对房主/房间管理员返回；role 不满足时后端不会下发 usage 字段。
 */
function renderRoomUsage(usage: RoomUsage | undefined): void {
    const text = roomUsageText(usage);
    const meter = document.getElementById("roomUsageMeter") as HTMLElement | null;
    if (meter) {
        meter.hidden = !text;
        meter.title = roomUsageTooltip(usage);
        setText("roomUsageTokens", usage ? `${formatRoomTokenCount(usage.total_tokens)} tokens` : "");
        setText("roomUsageCost", usage ? formatRoomCosts(usage.costs) : "");
    }
    const detail = document.getElementById("roomDetailUsage") as HTMLElement | null;
    if (detail) {
        detail.hidden = !text;
        detail.textContent = text ? `AI 用量：${text}` : "";
        detail.title = roomUsageTooltip(usage);
    }
}

async function refreshRoomUsage(): Promise<void> {
    const room = currentRoom;
    if (!room?.id || room.invisible_view || !canManageRoom(room)) {
        renderRoomUsage(room?.usage);
        return;
    }
    try {
        const response = await TrpgApi.get<ApiResponse<RoomUsage>>(`/api/rooms/${encodeURIComponent(room.id)}/usage`);
        if (response.success && response.data) {
            renderRoomUsage(response.data);
            if (currentRoom) currentRoom.usage = response.data;
            return;
        }
    } catch {
        /* 网络异常时保留上一次展示 */
    }
    renderRoomUsage(room.usage);
}

/**
 * 房规弹窗里的「AI 用量与缓存」（只读）：今天调了多少次、输入 token、缓存命中率、
 * 估算花费。命中率来自 `/ai-usage`（AI 请求原文日志），花费来自 `/usage`（累计单价折算）。
 * 两处口径不同，因此花费取不到时就写「未配置单价」，不要拿 token 硬估。
 */
function renderRoomAiUsage(summary: AiUsageSummary | undefined, usage: RoomUsage | undefined, error?: string): void {
    const setValue = (id: string, value: string): void => {
        const element = document.getElementById(id);
        if (element) element.textContent = value;
    };
    const requests = Number(summary?.requests) || 0;
    const rate = Math.max(0, Math.min(1, Number(summary?.cache_hit_rate) || 0));
    const percent = Math.round(rate * 100);
    setValue("roomAiUsageRequests", summary ? `${requests} 次` : "—");
    setValue("roomAiUsagePrompt", summary ? formatRoomTokenCount(Number(summary.prompt_tokens) || 0) : "—");
    setValue("roomAiUsageRate", requests ? `${percent}%` : "暂无调用");
    setValue("roomAiUsageCost", summary ? formatRoomCosts(usage?.costs) : "—");
    const bar = document.getElementById("roomAiUsageRateBar") as HTMLElement | null;
    if (bar) {
        const width = requests ? Math.max(2, percent) : 0;
        bar.style.width = `${width}%`;
        bar.setAttribute("aria-valuenow", String(width));
        bar.className = rate >= 0.5 ? "progress-bar bg-success" : "progress-bar bg-warning";
    }
    const detail = document.getElementById("roomAiUsageDetail");
    if (detail) {
        if (error) {
            detail.textContent = error;
        } else if (!requests) {
            detail.textContent = "最近一天没有模型调用记录（新房间或日志尚未写入）。";
        } else {
            const cached = formatRoomTokenCount(Number(summary?.cached_tokens) || 0);
            const completion = formatRoomTokenCount(Number(summary?.completion_tokens) || 0);
            const latency = Math.round(Number(summary?.avg_latency_ms) || 0);
            const failed = Number(summary?.failed) || 0;
            detail.textContent = `命中缓存 ${cached} token · 输出 ${completion} token · 平均 ${latency} ms`
                + (failed ? ` · 失败 ${failed} 次` : "");
        }
    }
    // 命中率低说明每轮都在重新付全额输入：给一行可执行的省钱提示。
    const hint = document.getElementById("roomAiUsageHint");
    if (hint) hint.hidden = error !== undefined || !requests || rate >= 0.5;
}

/** 拉房间级用量与缓存汇总；失败时保留面板并写一行错误说明，不弹通知打断房规编辑。 */
async function refreshRoomAiUsagePanel(): Promise<void> {
    const panel = document.getElementById("roomAiUsagePanel");
    if (!panel) return;
    const room = currentRoom;
    if (!room?.id || room.invisible_view || !canManageRoom(room)) {
        panel.hidden = true;
        return;
    }
    panel.hidden = false;
    renderRoomAiUsage(undefined, room.usage);
    try {
        const [summaryResponse, usageResponse] = await Promise.all([
            TrpgApi.get<ApiResponse<AiUsageSummary>>(`/api/rooms/${encodeURIComponent(room.id)}/ai-usage?days=1`),
            TrpgApi.get<ApiResponse<RoomUsage>>(`/api/rooms/${encodeURIComponent(room.id)}/usage`).catch(() => null),
        ]);
        // 弹窗关闭或切房后节点已不在文档里：丢弃过期结果，避免写进别的房间的面板。
        if (!panel.isConnected || currentRoom?.id !== room.id) return;
        const usage = usageResponse?.success ? usageResponse.data : room.usage;
        if (!summaryResponse.success || !summaryResponse.data) {
            renderRoomAiUsage(undefined, usage, summaryResponse.message || "无法加载 AI 用量");
            return;
        }
        renderRoomAiUsage(summaryResponse.data, usage);
    } catch (error) {
        if (!panel.isConnected || currentRoom?.id !== room.id) return;
        renderRoomAiUsage(undefined, room.usage, `无法加载 AI 用量：${roomErrorMessage(error)}`);
    }
}

async function reloadRoomMessages(): Promise<void> {
    const room = currentRoom;
    if (!room?.id || room.invisible_view) return;
    try {
        const response = await TrpgApi.get<ApiResponse<Room>>(`/api/rooms/${encodeURIComponent(room.id)}`);
        if (!response.success || !response.data) return;
        const nextRoom: Room = { ...response.data, messages: response.data.messages ?? [] };
        currentRoom = nextRoom;
        window.currentRoom = nextRoom;
        window.renderChatMessages?.(nextRoom.messages ?? []);
        updateRoomDetail(nextRoom);
    } catch {
        /* 网络异常时等待下一次房间事件 */
    }
}

window.refreshRoomUsage = refreshRoomUsage;
window.reloadRoomMessages = reloadRoomMessages;

async function archiveCurrentRoom(): Promise<void> {
    if (!currentRoom?.id || currentRoom.archived) return;
    // 幕间中必须走「结束幕间 + 归档」接口：它内部复用 room_admin.archive_room，
    // 只调用 /archive 会归档房间但把幕间状态留在进行中。
    const interludeActive = currentRoom.interlude?.active === true;
    const confirmed = await window.TrpgDialog?.confirm(
        interludeActive
            ? {
                  title: roomText("room.archive.interlude_title", "结束幕间并归档房间"),
                  message: roomText(
                      "room.archive.interlude_confirm",
                      "房间仍在幕间。归档会先结束幕间并保留幕间结算结果，再关闭房间并写入结局记录与不可变归档快照；房间仍保留在房间管理列表中，可查看历史并使用骰娘。确定结束幕间并归档吗？"
                  ),
                  confirmText: roomText("room.archive.interlude_submit", "结束幕间并归档"),
                  danger: true,
              }
            : {
                  title: roomText("room.archive.title", "归档房间"),
                  message: roomText(
                      "room.archive.confirm",
                      "归档后房间将关闭 AI，但仍保留在房间管理列表中，可继续使用骰娘等工具并查看历史记录。"
                  ),
                  confirmText: roomText("room.archive.submit", "归档"),
                  danger: true,
              }
    );
    if (!confirmed) return;
    try {
        const endpoint = interludeActive ? "interlude/end" : "archive";
        const response = await TrpgApi.post<ApiResponse<{ archived_at?: string; archive?: { archived_at?: string } }>>(
            `/api/rooms/${encodeURIComponent(currentRoom.id)}/${endpoint}`,
            interludeActive ? { confirm: true } : {}
        );
        if (!response.success) throw new Error(response.message || response.error || roomText("room.archive.failed", "归档失败"));
        currentRoom.archived = true;
        const archivedAt = response.data?.archived_at || response.data?.archive?.archived_at;
        if (archivedAt) currentRoom.archived_at = archivedAt;
        if (currentRoom.interlude) currentRoom.interlude.active = false;
        currentRoom.completed_at = currentRoom.completed_at || currentRoom.archived_at || new Date().toISOString();
        updateRoomDetail(currentRoom);
        applyInvisibleRoomView(false);
        await loadRoomsList();
        showNotification(
            interludeActive
                ? roomText("room.archive.interlude_done", "幕间已结束，房间已归档；仍停留在房间内，可查看历史并使用骰娘")
                : roomText("room.archive.done", "房间已归档，仍停留在房间内；AI 已关闭，骰娘等工具可继续使用"),
            "success"
        );
    } catch (error) {
        showNotification(`${roomText("room.archive.failed", "归档失败")}：${roomErrorMessage(error)}`, "error");
    }
}

/**
 * 管理员/房主强制把房间切换到另一个剧本（或同一剧本的最新版本）。
 * 高风险：默认会重置剧情进度，因此弹窗内先给出明确的文字风险提示并要求勾选确认。
 * 若选择的是同一剧本（例如升级到最新版本），可勾选「继承剧情进度」保留线索/物品/任务等。
 */
async function openSwitchScenarioModal(): Promise<void> {
    const room = currentRoom;
    if (!room?.id) return;
    let scenarios: Scenario[];
    try {
        const response = await TrpgApi.get<ApiResponse<Scenario[]>>("/api/scenarios");
        if (!response.success || !Array.isArray(response.data)) throw new Error(response.message || response.error || "加载剧本列表失败");
        // 保留当前剧本：便于切换到同一剧本的最新版本并继承剧情进度。
        scenarios = response.data;
    } catch (error) {
        showNotification(`加载剧本列表失败：${roomErrorMessage(error)}`, "error");
        return;
    }
    if (!scenarios.length) {
        showNotification("没有可切换的剧本", "error");
        return;
    }

    const modal = document.createElement("div");
    modal.className = "modal fade";
    modal.id = "roomSwitchScenarioModal";
    modal.tabIndex = -1;
    modal.innerHTML = `
        <div class="modal-dialog modal-dialog-centered">
            <div class="modal-content">
                <div class="modal-header">
                    <h5 class="modal-title">切换房间剧本</h5>
                    <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="关闭"></button>
                </div>
                <div class="modal-body">
                    <div class="alert alert-danger" role="alert">
                        <strong><i class="fa fa-exclamation-triangle" aria-hidden="true"></i> 高风险操作，请谨慎确认</strong>
                        <ul class="mb-0 mt-2 ps-3">
                            <li>聊天记录会<b>保留</b>，但其中涉及旧剧本的内容可能与新剧本冲突，导致<b>剧本错乱</b>。</li>
                            <li><b>不勾选</b>「继承剧情进度」时，线索、物品、任务、已触发事件、场景指针、滚动摘要会被<b>全部重置</b>，且无法撤回，切换后需重新点击「开启剧本」。</li>
                            <li><b>勾选</b>「继承剧情进度」时（建议用于切换到同一剧本的最新版本），将<b>保留</b>现有剧情进度；若旧场景在新剧本中已不存在，场景指针会回退到新剧本的开场。</li>
                        </ul>
                    </div>
                    <label class="form-label" for="roomSwitchScenarioSelect">切换到</label>
                    <select class="form-select" id="roomSwitchScenarioSelect"></select>
                    <div class="form-check mt-3">
                        <input class="form-check-input" type="checkbox" id="roomSwitchScenarioInheritProgress">
                        <label class="form-check-label" for="roomSwitchScenarioInheritProgress">继承剧情进度（切换到同一剧本的最新版本时建议勾选）</label>
                    </div>
                    <div class="form-check mt-2">
                        <input class="form-check-input" type="checkbox" id="roomSwitchScenarioConfirmRisk">
                        <label class="form-check-label" for="roomSwitchScenarioConfirmRisk">我已了解上述风险，确认强制切换</label>
                    </div>
                </div>
                <div class="modal-footer">
                    <button type="button" class="btn btn-secondary" data-bs-dismiss="modal">取消</button>
                    <button type="button" class="btn btn-danger" id="roomSwitchScenarioConfirm" disabled>强制切换</button>
                </div>
            </div>
        </div>`;
    document.body.appendChild(modal);

    const select = modal.querySelector<HTMLSelectElement>("#roomSwitchScenarioSelect");
    // 用 DOM API 填充剧本选项，避免标题中的特殊字符被当成 HTML。
    scenarios.forEach((scenario) => {
        const isCurrent = String(scenario.id) === String(room.scenario_id);
        const option = document.createElement("option");
        option.value = String(scenario.id);
        // 当前剧本标注为「最新版本」，避免与其它剧本混淆。
        option.textContent = isCurrent ? `${scenario.title}（当前剧本·最新版本）` : scenario.title;
        option.dataset.title = scenario.title;
        option.dataset.current = isCurrent ? "1" : "0";
        select?.appendChild(option);
    });

    const confirmButton = modal.querySelector<HTMLButtonElement>("#roomSwitchScenarioConfirm");
    const riskCheckbox = modal.querySelector<HTMLInputElement>("#roomSwitchScenarioConfirmRisk");
    const inheritCheckbox = modal.querySelector<HTMLInputElement>("#roomSwitchScenarioInheritProgress");
    // 选到同一剧本时默认勾选「继承剧情进度」，切到其它剧本时默认取消。
    const syncDefaultInherit = (): void => {
        const option = select?.options[select.selectedIndex];
        if (inheritCheckbox) inheritCheckbox.checked = option?.dataset.current === "1";
    };
    const syncConfirmState = (): void => {
        if (confirmButton) confirmButton.disabled = !(riskCheckbox?.checked && select?.value);
    };
    riskCheckbox?.addEventListener("change", syncConfirmState);
    select?.addEventListener("change", () => {
        syncDefaultInherit();
        syncConfirmState();
    });
    confirmButton?.addEventListener("click", () => {
        if (!select?.value || !riskCheckbox?.checked) return;
        const option = select.options[select.selectedIndex];
        void switchRoomScenario(
            modal,
            Number.parseInt(select.value, 10),
            option?.dataset.title || "",
            inheritCheckbox?.checked === true,
        );
    });

    const instance = new bootstrap.Modal(modal);
    modal.addEventListener("hidden.bs.modal", () => modal.remove());
    syncDefaultInherit();
    syncConfirmState();
    instance.show();
}

async function switchRoomScenario(
    modal: HTMLElement,
    scenarioId: number,
    scenarioTitle: string,
    preserveProgress: boolean,
): Promise<void> {
    const room = currentRoom;
    if (!room?.id || !Number.isFinite(scenarioId)) return;
    const confirmButton = modal.querySelector<HTMLButtonElement>("#roomSwitchScenarioConfirm");
    if (confirmButton) confirmButton.disabled = true;
    try {
        const response = await TrpgApi.post<ApiResponse<Room>>(`/api/rooms/${encodeURIComponent(room.id)}/scenario-switch`, {
            scenario_id: scenarioId,
            scenario_title: scenarioTitle,
            preserve_progress: preserveProgress,
        });
        if (!response.success || !response.data) throw new Error(response.message || response.error || "切换剧本失败");
        currentRoom = { ...room, ...response.data, messages: room.messages ?? [] };
        window.currentRoom = currentRoom;
        bootstrap.Modal.getInstance(modal)?.hide();
        updateRoomDetail(currentRoom);
        await loadRoomsList();
        const suffix = preserveProgress ? "，剧情进度已继承" : "，请重新开启剧本";
        showNotification(`已切换到剧本：${currentRoom.scenario_title || scenarioTitle}${suffix}`, "success");
    } catch (error) {
        if (confirmButton) confirmButton.disabled = false;
        showNotification(`切换剧本失败：${roomErrorMessage(error)}`, "error");
    }
}

interface HouseRuleDefinitionSpec {
    type: string;
    default?: unknown;
    values?: string[];
    min?: number;
    max?: number;
    scope?: string;
    group?: string;
    group_label?: string;
    group_label_i18n?: Record<string, string>;
    label?: string;
    label_i18n?: Record<string, string>;
    description?: string;
    description_i18n?: Record<string, string>;
    option_labels?: Record<string, Record<string, string>>;
}

interface RoomHouseRulesPayload {
    house_rules: RoomHouseRules;
    definitions?: Record<string, HouseRuleDefinitionSpec>;
    ruleset_id?: string;
    global_hints_enabled: boolean;
    visibility?: "public" | "private";
    dice_thresholds?: { critical: number; fumble: number };
    dice_threshold_defaults?: { critical: number; fumble: number };
    dice_animation_defaults?: { level: "text" | "simple" | "3d"; player_roll: boolean; reroll_mode: "off" | "limited" | "unlimited"; reroll_limit: number };
    dice_animation?: {
        level: "text" | "simple" | "3d";
        player_roll: boolean;
        timeout: number;
        reroll_mode: "off" | "limited" | "unlimited";
        reroll_limit: number;
        rerolls: number;
        level_source: "room" | "admin";
        player_roll_source: "room" | "admin";
        reroll_source: "room" | "admin";
        physics_results: boolean;
        result_source: "physics" | "server";
    };
}

/** 读取房规弹窗中的重投次数输入；留空返回 null 表示继承管理员默认值。 */
function readHouseRuleDiceRerollLimit(): number | null {
    const input = document.getElementById("houseRuleDiceRerollLimit") as HTMLInputElement | null;
    const raw = input?.value.trim() || "";
    if (!raw) return null;
    const value = Number.parseInt(raw, 10);
    if (!Number.isFinite(value)) return null;
    return Math.max(1, Math.min(20, value));
}

/** 房规里只有「指定次数」时才允许编辑重投次数，跟随默认/关闭/无限均置灰。 */
function syncHouseRuleDiceRerollLimit(): void {
    const mode = document.getElementById("houseRuleDiceRerollMode") as HTMLSelectElement | null;
    const limit = document.getElementById("houseRuleDiceRerollLimit") as HTMLInputElement | null;
    if (!mode || !limit) return;
    if (mode.dataset.rerollBound !== "1") {
        mode.dataset.rerollBound = "1";
        mode.addEventListener("change", syncHouseRuleDiceRerollLimit);
    }
    const editable = mode.value === "limited";
    limit.disabled = !editable;
    limit.closest<HTMLElement>(".form-group")?.classList.toggle("setting-disabled", !editable);
}

/** 读取房规弹窗中的大成功/大失败阈值输入；留空返回 null 表示沿用管理员默认值。 */
function readHouseRuleDiceThreshold(elementId: string): number | null {
    const input = document.getElementById(elementId) as HTMLInputElement | null;
    const raw = input?.value.trim() || "";
    if (!raw) return null;
    const value = Number.parseInt(raw, 10);
    if (!Number.isFinite(value)) return null;
    return Math.max(0, Math.min(100, value));
}

/** 战斗房规：DEX 额外行动阈值，留空表示关闭（核心规则没有额外行动）。 */
function readCombatDexExtraAction(): number | null {
    const raw = (document.getElementById("houseRuleCombatDexExtraAction") as HTMLInputElement | null)?.value.trim() || "";
    if (!raw) return null;
    const value = Number.parseInt(raw, 10);
    if (!Number.isFinite(value)) return null;
    return Math.max(1, Math.min(100, value));
}

/** 即时症状安全阀分钟数：留空表示用默认 60，0 表示关闭兜底。 */
function readHouseRuleBoutSafety(): number | null {
    const raw = (document.getElementById("houseRuleCoc7SanityBoutSafety") as HTMLInputElement | null)?.value.trim() || "";
    if (!raw) return null;
    const value = Number.parseInt(raw, 10);
    if (!Number.isFinite(value)) return null;
    return Math.max(0, Math.min(1440, value));
}

/** 沉浸房规三态布尔：留空（""）表示跟随管理员设置，on/off 为房间显式覆盖。 */
function readHouseRuleNullableBoolean(elementId: string): boolean | null {
    const select = document.getElementById(elementId) as HTMLSelectElement | null;
    const value = select?.value || "";
    if (value === "on") return true;
    if (value === "off") return false;
    return null;
}

function setHouseRuleNullableBoolean(elementId: string, value: boolean | null | undefined): void {
    const select = document.getElementById(elementId) as HTMLSelectElement | null;
    if (!select) return;
    select.value = value === null || value === undefined ? "" : value ? "on" : "off";
}

/** 房间音频块：环境音可叠加，配乐四选一；服务端再做一次「管理员子集」校验。 */
function readHouseRuleAudioBlocks(): string[] | null {
    const picker = document.getElementById("roomAudioBlocksPicker");
    // 选择器没渲染成功时返回 null（沿用默认组合），避免把「未初始化」误存成空清单。
    if (!picker || !picker.querySelector("[data-audio-tags-control]")) return null;
    return window.TrpgAudioBlocks?.getSelection("roomAudioBlocksPicker") || [];
}

function legacyAudioBlocks(legacyEngine: string | null | undefined): string[] | null {
    const engine = String(legacyEngine || "").trim().toLowerCase();
    if (engine !== "external" && engine !== "procedural" && engine !== "off") return null;
    return ["ambient", engine];
}

function setHouseRuleAudioBlocks(
    value: string[] | null | undefined,
    legacyEngine: string | null | undefined,
    fallback: string[],
    options: ImmersiveAudioBlockOption[] | undefined,
    allowed: string[] | undefined,
): void {
    const selected = Array.isArray(value) && value.length
        ? value.map((item) => String(item))
        : (legacyAudioBlocks(legacyEngine) || fallback || []);
    window.TrpgAudioBlocks?.render("roomAudioBlocksPicker", options || [], selected, {
        mode: "select",
        allowed: Array.isArray(allowed) ? allowed : [],
    });
}

/** 房规弹窗里的世界意志白名单：复用音频块标签控件，按 user_id 预选。 */
function renderHouseRuleWorldOverrideMembers(selectedIds: string[]): void {
    if (!currentRoom) return;
    const seen = new Set<string>();
    const options: TrpgAudioBlockOptionInput[] = [];
    for (const member of activeRoomMembers(currentRoom)) {
        const userId = String(member.user_id || "").trim();
        if (!userId || seen.has(userId)) continue;
        seen.add(userId);
        const character = member.character_card?.name;
        const label = character ? `${member.username || userId}（${character}）` : (member.username || userId);
        options.push({ value: userId, label, description: "", stackable: true, available: true });
    }
    window.TrpgAudioBlocks?.render("houseRuleWorldOverrideUsers", options, selectedIds, {
        mode: "allow",
        placeholder: "输入成员姓名筛选…",
        hint: "",
        noun: "成员",
        allowEmptyNotice: "成员白名单已清空：保存后只有房主、房管与站点管理员可用。",
    });
}

const COC7_HOUSE_RULE_FIELDS: Array<[string, keyof RoomHouseRules]> = [
    ["houseRuleCoc7SocialDifficulty", "coc7_social_difficulty"],
    ["houseRuleCoc7CombinedChecks", "coc7_combined_checks"],
    ["houseRuleCoc7GroupLuck", "coc7_group_luck"],
    ["houseRuleCoc7Contacts", "coc7_contacts"],
    ["houseRuleCoc7Economy", "coc7_economy"],
    ["houseRuleCoc7AgeAdjustments", "coc7_age_adjustments"],
];

// 战斗房规：布尔项与枚举项分开映射；枚举为空时由后端回落到默认值。
const COMBAT_BOOL_FIELDS: Array<[string, keyof RoomHouseRules]> = [
    ["houseRuleCombatCastDefenseAllowed", "combat_cast_defense_allowed"],
    ["houseRuleCombatDyingCheck", "combat_dying_check"],
    ["houseRuleCoc7CombatAimTracking", "coc7_combat_aim_tracking"],
    ["houseRuleCoc7CombatCoverDodge", "coc7_combat_cover_dodge"],
    ["houseRuleCoc7CombatFriendlyFire", "coc7_combat_friendly_fire"],
    ["houseRuleCoc7CombatKnockout", "coc7_combat_knockout"],
    ["houseRuleCoc7CombatHitLocations", "coc7_combat_hit_locations"],
    ["houseRuleCoc7CombatPoison", "coc7_combat_poison"],
    ["houseRuleCoc7HealingNatural", "coc7_healing_natural"],
    ["houseRuleCoc7HealingRequireRest", "coc7_healing_require_rest"],
    ["houseRuleCoc7GameClock", "coc7_game_clock"],
    ["houseRuleCoc7ChaseEnabled", "coc7_chase_enabled"],
    ["houseRuleCoc7MagicEnabled", "coc7_magic_enabled"],
    ["houseRuleCoc7MagicCatalogEnabled", "coc7_magic_catalog_enabled"],
    ["houseRuleCoc7SanityState", "coc7_sanity_state"],
    ["houseRuleCoc7SanityMythos", "coc7_sanity_mythos"],
    ["houseRuleCoc7SanityHabituation", "coc7_sanity_habituation"],
    ["houseRuleCoc7SanityReality", "coc7_sanity_reality"],
    ["houseRuleCoc7SanityBout", "coc7_sanity_bout"],
    ["houseRuleCoc7SanityTraits", "coc7_sanity_traits"],
];
const COMBAT_SELECT_FIELDS: Array<[string, keyof RoomHouseRules]> = [
    ["houseRuleCombatSurpriseModel", "combat_surprise_model"],
    ["houseRuleCombatReadyWeaponCost", "combat_ready_weapon_cost"],
    ["houseRuleCombatCastInterrupt", "combat_cast_interrupt"],
    ["houseRuleCombatMajorWoundPenalty", "combat_major_wound_penalty"],
    ["houseRuleCombatShieldAction", "combat_shield_action"],
];

let activeRulesetHouseRules: Record<string, HouseRuleDefinitionSpec> = {};

function houseRuleLocale(): string {
    return document.documentElement.lang || "zh-CN";
}

function houseRuleText(value: string | undefined, translations?: Record<string, string>): string {
    if (translations && typeof translations === "object") {
        const locale = houseRuleLocale();
        return translations[locale] || translations["zh-CN"] || translations["en-US"] || "";
    }
    return value || "";
}

/** 只渲染插件声明为 scope=ruleset 的房规；核心不认识任何具体字段名。 */
function renderRulesetHouseRules(payload: RoomHouseRulesPayload): void {
    const container = document.getElementById("roomRulesetHouseRules");
    if (!container) return;
    const entries = Object.entries(payload.definitions || {}).filter(
        ([, spec]) => spec && spec.scope === "ruleset",
    );
    activeRulesetHouseRules = Object.fromEntries(entries);
    container.replaceChildren();
    if (!entries.length) {
        container.hidden = true;
        return;
    }
    container.hidden = false;
    const title = document.createElement("h6");
    title.textContent = houseRuleLocale().startsWith("en") ? "Ruleset House Rules" : "规则集房规";
    container.appendChild(title);
    const groups = new Map<string, { label: string; items: Array<[string, HouseRuleDefinitionSpec]> }>();
    entries.forEach(([key, spec]) => {
        const keyName = spec.group || "general";
        if (!groups.has(keyName)) {
            groups.set(keyName, {
                label: houseRuleText(spec.group_label, spec.group_label_i18n) || keyName,
                items: [],
            });
        }
        groups.get(keyName)!.items.push([key, spec]);
    });
    const values = (payload.house_rules || {}) as Record<string, unknown>;
    groups.forEach((group) => {
        const heading = document.createElement("div");
        heading.className = "text-muted small text-uppercase mt-3 mb-2";
        heading.textContent = group.label;
        container.appendChild(heading);
        group.items.forEach(([key, spec]) => {
            const value = values[key];
            const labelText = houseRuleText(spec.label, spec.label_i18n) || key;
            const descriptionText = houseRuleText(spec.description, spec.description_i18n);
            if (spec.type === "boolean") {
                const wrapper = document.createElement("div");
                wrapper.className = "form-check";
                const input = document.createElement("input");
                input.className = "form-check-input";
                input.type = "checkbox";
                input.dataset.houseRuleKey = key;
                input.checked = value === undefined || value === null ? Boolean(spec.default) : Boolean(value);
                const label = document.createElement("label");
                label.className = "form-check-label";
                label.textContent = labelText;
                wrapper.append(input, label);
                container.appendChild(wrapper);
            } else {
                const wrapper = document.createElement("div");
                wrapper.className = "mb-3";
                const label = document.createElement("label");
                label.className = "form-label";
                label.textContent = labelText;
                wrapper.appendChild(label);
                if (spec.type === "nullable_boolean") {
                    const select = document.createElement("select");
                    select.className = "form-select form-select-sm";
                    select.dataset.houseRuleKey = key;
                    const nullableOptions: Array<[string, string]> = [
                        ["", "跟随默认"],
                        ["on", "开启"],
                        ["off", "关闭"],
                    ];
                    nullableOptions.forEach(([optionValue, optionLabel]) => {
                        const option = document.createElement("option");
                        option.value = optionValue;
                        option.textContent = optionLabel;
                        select.appendChild(option);
                    });
                    select.value = value === null ? "" : value === undefined ? "" : value ? "on" : "off";
                    wrapper.appendChild(select);
                } else if (spec.type === "nullable_integer") {
                    const input = document.createElement("input");
                    input.className = "form-control form-control-sm";
                    input.type = "number";
                    input.dataset.houseRuleKey = key;
                    if (typeof spec.min === "number") input.min = String(spec.min);
                    if (typeof spec.max === "number") input.max = String(spec.max);
                    input.value = value === null || value === undefined ? "" : String(value);
                    wrapper.appendChild(input);
                } else {
                    const select = document.createElement("select");
                    select.className = "form-select form-select-sm";
                    select.dataset.houseRuleKey = key;
                    (spec.values || []).forEach((optionValue) => {
                        const option = document.createElement("option");
                        option.value = optionValue;
                        option.textContent =
                            houseRuleText(undefined, spec.option_labels?.[optionValue]) || optionValue;
                        select.appendChild(option);
                    });
                    const current = typeof value === "string" ? value : String(spec.default ?? "");
                    if (current && Array.from(select.options).some((option) => option.value === current)) {
                        select.value = current;
                    }
                    wrapper.appendChild(select);
                }
                if (descriptionText) {
                    const description = document.createElement("p");
                    description.className = "form-text small mb-0";
                    description.textContent = descriptionText;
                    wrapper.appendChild(description);
                }
                container.appendChild(wrapper);
            }
            if (spec.type === "boolean" && descriptionText) {
                const description = document.createElement("p");
                description.className = "form-text small mt-1 ps-4";
                description.textContent = descriptionText;
                container.appendChild(description);
            }
        });
    });
}

/** 房规弹窗里带 data-house-rule-key 控件的容器：AI 主持（核心）与规则集两组。 */
const HOUSE_RULE_CONTROL_CONTAINERS = ["roomAiKeeperHouseRules", "roomRulesetHouseRules"];

/** 「AI 主持」区块的核心房规 group 名（与后端 room_ops/constants.py 保持一致）。 */
const AI_KEEPER_HOUSE_RULE_GROUP = "ai_kp";

let activeAiKeeperHouseRules: Record<string, HouseRuleDefinitionSpec> = {};

/** 最近一次取到的房间用量，只用于「上下文注入」的 token 提示。 */
let aiKeeperUsage: RoomUsage | undefined;

/** 上下文注入的取舍说明：数字取整；取不到房间用量时退回静态口径，不报错。 */
function kpContextUsageText(mode: string, usage?: RoomUsage): string {
    const english = houseRuleLocale().startsWith("en");
    const requests = Number(usage?.requests) || 0;
    const promptTokens = Number(usage?.prompt_tokens) || 0;
    // 只做平均值取整，不推算缓存命中后省下的部分。
    const average = requests > 0 && promptTokens > 0 ? Math.round(promptTokens / requests) : 0;
    const lean = mode === "lean" || mode === "off";
    const prefix = average > 0
        ? (english
            ? `This room averages about ${formatRoomTokenCount(average)} input tokens per turn. `
            : `本房间最近平均每轮输入约 ${formatRoomTokenCount(average)} token。`)
        : "";
    if (lean) {
        return prefix + (english
            ? "Lean saves roughly 1.5–2k tokens per turn; the trade-off is that weaker models are likelier to invent content the scenario never wrote."
            : "精简档每轮约省 1.5–2k token，代价是弱模型更容易自行补写剧本外内容。");
    }
    if (average > 0) {
        return prefix + (english
            ? "Full costs roughly 1.5–3k more input tokens per turn than lean (cheaper once the prompt cache hits)."
            : "完整档相对精简档每轮约多 1.5–3k（缓存命中后计费更低）。");
    }
    return english
        ? "Full costs roughly 1.5–3k extra input tokens per turn — about 8–12% of the prompt — and is cheaper once the prompt cache hits."
        : "完整档每轮约多 1.5–3k 输入 token，约为提示词的 8–12%，缓存命中后计费更低。";
}

function syncKpContextUsageNote(select: HTMLSelectElement, note: HTMLElement): void {
    note.textContent = kpContextUsageText(select.value, aiKeeperUsage);
}

/** 拉一次房间用量把 token 提示换成真实均值；失败则保留静态口径。 */
async function refreshKpContextUsageNote(): Promise<void> {
    const room = currentRoom;
    const select = document.querySelector<HTMLSelectElement>(
        "#roomAiKeeperHouseRules [data-house-rule-key='kp_context_injection']",
    );
    const note = document.querySelector<HTMLElement>("#roomAiKeeperHouseRules [data-kp-context-usage-note]");
    if (!select || !note) return;
    if (room?.id && canManageRoom(room)) {
        try {
            const response = await TrpgApi.get<ApiResponse<RoomUsage>>(`/api/rooms/${encodeURIComponent(room.id)}/usage`);
            if (response.success && response.data) aiKeeperUsage = response.data;
        } catch {
            // 用量接口失败不影响房规面板：提示继续使用静态口径。
        }
    }
    // 弹窗可能已经关闭或重新渲染，旧节点不再插入文档时直接丢弃结果。
    if (!note.isConnected || !select.isConnected) return;
    syncKpContextUsageNote(select, note);
}

/**
 * 核心房规里的「AI 主持」区块（group=ai_kp）：跨规则集存在，因此不能依赖
 * 规则集插件的 scope 标记。每次打开弹窗都整体重建，避免重复插入。
 */
function renderAiKeeperHouseRules(payload: RoomHouseRulesPayload): void {
    const container = document.getElementById("roomAiKeeperHouseRules");
    if (!container) return;
    const entries = Object.entries(payload.definitions || {}).filter(
        ([, spec]) => spec && spec.group === AI_KEEPER_HOUSE_RULE_GROUP,
    );
    activeAiKeeperHouseRules = Object.fromEntries(entries);
    container.replaceChildren();
    // 没有 AI KP 的房间不展示这组开关（与沉浸规则 / 世界意志的降级矩阵一致）。
    if (!entries.length || currentRoom?.ai_kp_enabled === false) {
        container.hidden = true;
        return;
    }
    container.hidden = false;
    aiKeeperUsage = currentRoom?.usage;
    const english = houseRuleLocale().startsWith("en");
    const editable = Boolean(currentRoom && canManageRoom(currentRoom));
    const title = document.createElement("h6");
    const groupSpec = entries[0]?.[1];
    title.textContent = houseRuleText(groupSpec?.group_label, groupSpec?.group_label_i18n) || "AI 主持";
    container.appendChild(title);
    const values = (payload.house_rules || {}) as Record<string, unknown>;
    entries.forEach(([key, spec]) => {
        const wrapper = document.createElement("div");
        wrapper.className = "mb-3";
        const label = document.createElement("label");
        label.className = "form-label";
        label.textContent = houseRuleText(spec.label, spec.label_i18n) || key;
        wrapper.appendChild(label);
        const select = document.createElement("select");
        select.className = "form-select form-select-sm";
        select.dataset.houseRuleKey = key;
        // 非房管只读：与同页其它只读控件一致，禁用控件而不是隐藏。
        select.disabled = !editable;
        (spec.values || []).forEach((optionValue) => {
            const option = document.createElement("option");
            option.value = optionValue;
            option.textContent =
                houseRuleText(undefined, spec.option_labels?.[optionValue]) || optionValue;
            select.appendChild(option);
        });
        const current = typeof values[key] === "string" ? String(values[key]) : String(spec.default ?? "");
        if (current && Array.from(select.options).some((option) => option.value === current)) {
            select.value = current;
        }
        wrapper.appendChild(select);
        const descriptionText = houseRuleText(spec.description, spec.description_i18n);
        if (descriptionText) {
            const description = document.createElement("p");
            description.className = "form-text small mb-0";
            description.textContent = descriptionText;
            wrapper.appendChild(description);
        }
        if (key === "kp_context_injection") {
            // token 取舍说明：先按已有用量渲染，再异步换成 /usage 的真实均值。
            const usageNote = document.createElement("p");
            usageNote.className = "form-text small mt-1 mb-0";
            usageNote.dataset.kpContextUsageNote = "1";
            syncKpContextUsageNote(select, usageNote);
            select.addEventListener("change", () => syncKpContextUsageNote(select, usageNote));
            wrapper.appendChild(usageNote);
        }
        container.appendChild(wrapper);
    });
    if (!editable) {
        const hint = document.createElement("p");
        hint.className = "form-text small text-muted mb-0";
        hint.textContent = english
            ? "Only the room owner and room admins can change these."
            : "仅房主与房间管理员可修改。";
        container.appendChild(hint);
    }
    void refreshKpContextUsageNote();
}

/** 把一个房规控件读成扁平值：布尔 / 可空整数 / 可空三态布尔 / 枚举；不认识返回 undefined。 */
function readHouseRuleControlValue(element: HTMLElement, spec: HouseRuleDefinitionSpec): unknown {
    if (element instanceof HTMLInputElement) {
        if (spec.type === "boolean") return element.checked;
        if (spec.type === "nullable_integer") {
            const raw = element.value.trim();
            return raw === "" ? null : Number(raw);
        }
        return element.value;
    }
    if (element instanceof HTMLSelectElement) {
        const raw = element.value;
        if (spec.type === "nullable_boolean") return raw === "" ? null : raw === "on";
        return raw === "" ? null : raw;
    }
    return undefined;
}

function readHouseRuleControlValues(): Record<string, unknown> {
    const values: Record<string, unknown> = {};
    const known: Record<string, HouseRuleDefinitionSpec> = {
        ...activeAiKeeperHouseRules,
        ...activeRulesetHouseRules,
    };
    HOUSE_RULE_CONTROL_CONTAINERS.forEach((containerId) => {
        const container = document.getElementById(containerId);
        if (!container) return;
        container.querySelectorAll<HTMLElement>("[data-house-rule-key]").forEach((element) => {
            const key = element.dataset.houseRuleKey;
            const spec = key ? known[key] : undefined;
            if (!key || !spec) return;
            const value = readHouseRuleControlValue(element, spec);
            if (value !== undefined) values[key] = value;
        });
    });
    return values;
}

/** dnd5e 房规档案推荐端点载荷（data/plugins/dnd5e/dnd5e_plugin/http.py rules/recommendation）。 */
interface Dnd5eRulesRecommendation {
    status?: "ok" | "manual" | "disabled";
    site_enabled?: boolean;
    /** 房间剧本形态：mapped（挂地图）/ text。 */
    scenario_form?: "mapped" | "text";
    reasons?: string[];
    current_profile?: string;
    current_source?: "default" | "auto" | "manual";
    recommended_profile?: string;
    recommendation_active?: boolean;
    auto_applied?: boolean;
    can_apply?: boolean;
    profiles?: Record<string, { label?: string; label_i18n?: Record<string, string> }>;
}

/**
 * 房规弹窗顶部的 dnd5e 档案推荐横幅：仅房主/房管的 dnd5e 房间拉取；
 * manual（房主手动设置过）与 disabled（站点开关关闭）不渲染；玩家端不拉接口。
 */
async function refreshDnd5eProfileBanner(): Promise<void> {
    const banner = document.getElementById("dnd5eProfileBanner");
    if (!banner) return;
    banner.hidden = true;
    banner.replaceChildren();
    const room = currentRoom;
    if (!room?.id || !canManageRoom(room)) return;
    if (String(room.ruleset_id || "").trim().toLowerCase() !== "dnd5e") return;
    try {
        const response = await TrpgApi.get<ApiResponse<Dnd5eRulesRecommendation>>(
            `/api/plugins/dnd5e/rooms/${encodeURIComponent(room.id)}/rules/recommendation`,
        );
        const payload = response.success ? response.data : undefined;
        if (!payload || payload.status !== "ok" || payload.recommendation_active !== true) return;
        // 端点首次命中会自动应用并返回 auto_applied；此后档案记忆 source=auto 仍需继续展示。
        const autoApplied = payload.auto_applied === true || String(payload.current_source || "") === "auto";
        if (!autoApplied) return;
        const profileId = String(payload.recommended_profile || payload.current_profile || "");
        const declared = payload.profiles?.[profileId];
        const profileLabel = houseRuleText(declared?.label, declared?.label_i18n)
            || (profileId === "grid-combat" ? "方格战斗" : "剧场式");
        const reasons = (payload.reasons || []).map((item) => String(item)).filter(Boolean).join("，");
        const isGrid = profileId === "grid-combat";
        const target = isGrid ? "theater_of_mind" : "grid";
        const actionLabel = isGrid ? "撤销，改为剧场式" : "改为方格战斗";
        banner.innerHTML = `已按剧本形态自动应用「${escapeRoomHtml(profileLabel)}」房规`
            + (reasons ? `（${escapeRoomHtml(reasons)}）` : "")
            + `。${isGrid ? "距离以格计（1 格 = 5 尺），可随时在下方手动调整。" : "与默认房规一致。"}`
            + ` <a href="#" data-dnd5e-profile-switch="${target}">${actionLabel}</a>`;
        banner.hidden = false;
        banner.querySelectorAll<HTMLAnchorElement>("[data-dnd5e-profile-switch]").forEach((link) => {
            link.addEventListener("click", (event) => {
                event.preventDefault();
                void switchDnd5ePositioning(String(link.dataset.dnd5eProfileSwitch || ""));
            });
        });
    } catch {
        // 推荐接口失败不影响房规面板的其它功能。
    }
}

/** 横幅上的「撤销 / 改为另一档」：走现有房规 PUT，只改 dnd5e_positioning。 */
async function switchDnd5ePositioning(target: string): Promise<void> {
    const room = currentRoom;
    if (!room?.id) return;
    if (target !== "grid" && target !== "theater_of_mind") return;
    try {
        const response = await TrpgApi.put<ApiResponse<RoomHouseRulesPayload>>(
            `/api/rooms/${encodeURIComponent(room.id)}/house-rules`,
            { house_rules: { dnd5e_positioning: target } },
        );
        if (!response.success || !response.data) throw new Error(response.message || response.error || "保存失败");
        // room 与 currentRoom 是同一引用，改属性即可同步全局房间状态。
        room.house_rules = response.data.house_rules;
        // 弹窗内的 5e 房规控件（含「距离与位置口径」下拉）同步新值。
        renderRulesetHouseRules(response.data);
        // AI 主持区块每次都整体重建，避免换口径后与旧控件状态不同步。
        renderAiKeeperHouseRules(response.data);
        // 房主一旦手动改过，推荐判定翻为 manual：横幅自动消失。
        await refreshDnd5eProfileBanner();
        showNotification(
            target === "grid"
                ? "已改为方格战斗口径；自动推荐已停止，可继续在下方手动调整"
                : "已改为剧场式口径；自动推荐已停止，可继续在下方手动调整",
            "success",
        );
    } catch (error) {
        showNotification(`房规口径修改失败：${roomErrorMessage(error)}`, "error");
    }
}

// ---- 房规弹窗里的「回复反馈（最近 20 条）」汇总 ---------------------------------
// 服务端 GET /api/rooms/<id>/feedback/summary?limit=20 只统计最近 limit 条评价，
// 权限与房间管理接口一致（房主 / 房管）。
const ROOM_FEEDBACK_LABELS = ["too_long", "too_short", "off_script", "just_right"] as const;
type RoomFeedbackLabel = (typeof ROOM_FEEDBACK_LABELS)[number];

interface RoomFeedbackSummaryPayload {
    total?: number;
    counts?: Record<string, number>;
    recent?: Array<{ label?: string; at?: string }>;
    suggestion?: string;
    /** 后端给的建议文案 key：EN 等 locale 用它覆盖中文原文。 */
    suggestion_key?: string;
}

const ROOM_FEEDBACK_LABEL_FALLBACKS: Record<RoomFeedbackLabel, string> = {
    too_long: "太长",
    too_short: "太短",
    off_script: "跑题",
    just_right: "正好",
};

function roomFeedbackLabelText(label: RoomFeedbackLabel): string {
    return roomText(`chat.feedback.${label}`, ROOM_FEEDBACK_LABEL_FALLBACKS[label]);
}

/** 一条比例条：标签名 / 占比条 / 计数 + 百分比。 */
function buildRoomFeedbackRow(label: RoomFeedbackLabel, count: number, total: number): HTMLElement {
    const percent = total > 0 ? Math.round((count / total) * 100) : 0;
    const row = document.createElement("div");
    row.className = "room-feedback-row";
    const name = document.createElement("span");
    name.className = "room-feedback-row-label";
    name.textContent = roomFeedbackLabelText(label);
    const track = document.createElement("span");
    track.className = "room-feedback-row-track";
    const fill = document.createElement("span");
    fill.className = "room-feedback-row-fill";
    fill.style.width = `${Math.max(0, Math.min(100, percent))}%`;
    track.appendChild(fill);
    const value = document.createElement("span");
    value.className = "room-feedback-row-value";
    value.textContent = roomText("room.feedback.ratio", "{count} 条 · {percent}%", { count, percent });
    row.append(name, track, value);
    return row;
}

function renderRoomFeedbackSummary(payload: RoomFeedbackSummaryPayload, total: number): void {
    const block = document.getElementById("roomFeedbackSummary");
    const bars = document.getElementById("roomFeedbackSummaryBars");
    const totalLabel = document.getElementById("roomFeedbackSummaryTotal");
    const suggestion = document.getElementById("roomFeedbackSummarySuggestion");
    if (!block || !bars) return;
    bars.replaceChildren();
    const counts = payload.counts || {};
    for (const label of ROOM_FEEDBACK_LABELS) {
        const raw = Number(counts[label] ?? 0);
        const count = Number.isFinite(raw) && raw > 0 ? Math.trunc(raw) : 0;
        bars.appendChild(buildRoomFeedbackRow(label, count, total));
    }
    if (totalLabel) {
        totalLabel.textContent = roomText("room.feedback.total", "共 {count} 条评价", { count: total });
    }
    if (suggestion) {
        // 后端给中文原文 + suggestion_key：非中文 locale 用 key 取本地化文案。
        const key = String(payload.suggestion_key || "");
        const text = key
            ? roomText(key, String(payload.suggestion || ""))
            : String(payload.suggestion || "");
        suggestion.textContent = text;
        suggestion.hidden = !text;
    }
    block.hidden = false;
}

/** 拉取并渲染反馈汇总；没有任何反馈（或接口失败）时整块保持隐藏。 */
async function refreshRoomFeedbackSummary(): Promise<void> {
    const block = document.getElementById("roomFeedbackSummary");
    if (!block) return;
    block.hidden = true;
    document.getElementById("roomFeedbackSummaryBars")?.replaceChildren();
    const room = currentRoom;
    if (!room?.id || room.invisible_view || !canManageRoom(room)) return;
    try {
        const response = await TrpgApi.get<ApiResponse<RoomFeedbackSummaryPayload>>(
            `/api/rooms/${encodeURIComponent(room.id)}/feedback/summary?limit=20`,
        );
        // 弹窗关闭或切房后节点已不在文档里：丢弃过期结果，避免写进别的房间的面板。
        if (!block.isConnected || currentRoom?.id !== room.id) return;
        const payload = response.success ? response.data : undefined;
        const raw = Number(payload?.total ?? 0);
        const total = Number.isFinite(raw) && raw > 0 ? Math.trunc(raw) : 0;
        if (!payload || total <= 0) return;
        renderRoomFeedbackSummary(payload, total);
    } catch {
        // 汇总只是诊断信息：接口失败不影响房规面板的其它功能。
    }
}

async function openHouseRulesModal(): Promise<void> {
    if (!currentRoom?.id) return;
    const modalElement = document.getElementById("roomHouseRulesModal");
    const checkbox = document.getElementById("houseRuleActionSuggestions") as HTMLInputElement | null;
    const globalHint = document.getElementById("houseRuleGlobalHint") as HTMLElement | null;
    const visibilitySelect = document.getElementById("houseRuleVisibility") as HTMLSelectElement | null;
    const criticalInput = document.getElementById("houseRuleDiceCritical") as HTMLInputElement | null;
    const fumbleInput = document.getElementById("houseRuleDiceFumble") as HTMLInputElement | null;
    const diceHint = document.getElementById("houseRuleDiceDefaultHint") as HTMLElement | null;
    if (!modalElement) return;
    // 降级矩阵：无 AI 房间不展示沉浸规则；世界意志只依赖 AI KP，freeform 同样可配置。
    const aiEnabled = currentRoom.ai_kp_enabled !== false;
    const immersiveSection = document.getElementById("roomImmersiveHouseRules") as HTMLElement | null;
    if (immersiveSection) immersiveSection.hidden = !aiEnabled;
    const worldOverrideSection = document.getElementById("roomWorldOverrideHouseRules") as HTMLElement | null;
    if (worldOverrideSection) worldOverrideSection.hidden = !aiEnabled;
    try {
        const [response, immersiveConfig] = await Promise.all([
            TrpgApi.get<ApiResponse<RoomHouseRulesPayload>>(`/api/rooms/${encodeURIComponent(currentRoom.id)}/house-rules`),
            TrpgApi.get<ApiResponse<{
                audio_blocks?: ImmersiveAudioBlocksMeta;
                audio_blocks_state?: ImmersiveAudioBlocksState;
            }>>(`/api/immersive/config?room_id=${encodeURIComponent(currentRoom.id)}`).catch(() => null),
        ]);
        if (!response.success || !response.data) {
            showNotification(response.message || response.error || "加载房规失败", "error");
            return;
        }
        const globalEnabled = response.data.global_hints_enabled !== false;
        if (checkbox) {
            checkbox.checked = Boolean(response.data.house_rules?.action_suggestions_enabled);
            checkbox.disabled = !globalEnabled;
        }
        if (globalHint) globalHint.hidden = globalEnabled;
        if (visibilitySelect) visibilitySelect.value = response.data.visibility === "public" ? "public" : "private";
        // 留空代表沿用管理员设置页配置的默认阈值，占位符展示当前默认值。
        const defaults = response.data.dice_threshold_defaults;
        const critical = response.data.house_rules?.dice_critical_threshold;
        const fumble = response.data.house_rules?.dice_fumble_threshold;
        if (criticalInput) {
            criticalInput.value = critical === null || critical === undefined ? "" : String(critical);
            criticalInput.placeholder = defaults ? `留空使用默认值（${defaults.critical}）` : "留空使用默认值";
        }
        if (fumbleInput) {
            fumbleInput.value = fumble === null || fumble === undefined ? "" : String(fumble);
            fumbleInput.placeholder = defaults ? `留空使用默认值（${defaults.fumble}）` : "留空使用默认值";
        }
        if (diceHint && defaults) {
            diceHint.textContent = `留空表示使用管理员设置的默认阈值（大成功 ≤ ${defaults.critical}，大失败 ≥ ${defaults.fumble}）。`;
        }
        const animationSelect = document.getElementById("houseRuleDiceAnimationLevel") as HTMLSelectElement | null;
        const playerRollSelect = document.getElementById("houseRulePlayerDiceRoll") as HTMLSelectElement | null;
        const rerollModeSelect = document.getElementById("houseRuleDiceRerollMode") as HTMLSelectElement | null;
        const rerollLimitInput = document.getElementById("houseRuleDiceRerollLimit") as HTMLInputElement | null;
        const animationHint = document.getElementById("houseRuleDiceAnimationHint") as HTMLElement | null;
        if (animationSelect) animationSelect.value = response.data.house_rules?.dice_animation_level || "";
        const playerRule = response.data.house_rules?.player_dice_roll;
        if (playerRollSelect) playerRollSelect.value = playerRule === null || playerRule === undefined ? "" : playerRule ? "on" : "off";
        const rerollMode = response.data.house_rules?.dice_reroll_mode;
        const rerollLimit = response.data.house_rules?.dice_reroll_limit;
        if (rerollModeSelect) rerollModeSelect.value = rerollMode || "";
        if (rerollLimitInput) {
            rerollLimitInput.value = rerollLimit === null || rerollLimit === undefined ? "" : String(rerollLimit);
            const defaultsReroll = response.data.dice_animation_defaults;
            rerollLimitInput.placeholder = defaultsReroll ? `留空继承默认值（${defaultsReroll.reroll_limit}）` : "留空继承默认值";
        }
        syncHouseRuleDiceRerollLimit();
        const worldOverrideEnabled = document.getElementById("houseRuleWorldOverrideEnabled") as HTMLInputElement | null;
        if (worldOverrideEnabled) {
            worldOverrideEnabled.checked = response.data.house_rules?.world_override_enabled !== false;
        }
        renderHouseRuleWorldOverrideMembers(
            Array.isArray(response.data.house_rules?.world_override_user_ids)
                ? response.data.house_rules.world_override_user_ids.map((item) => String(item))
                : [],
        );
        // CoC7 扩展房规：关闭时对应运行时入口不存在。
        COC7_HOUSE_RULE_FIELDS.forEach(([elementId, field]) => {
            const input = document.getElementById(elementId) as HTMLInputElement | null;
            if (input) input.checked = Boolean(response.data?.house_rules?.[field]);
        });
        // 战斗房规：布尔 / 枚举 / 可空整数三类控件分别回填。
        COMBAT_BOOL_FIELDS.forEach(([elementId, field]) => {
            const input = document.getElementById(elementId) as HTMLInputElement | null;
            if (input) input.checked = Boolean(response.data?.house_rules?.[field]);
        });
        COMBAT_SELECT_FIELDS.forEach(([elementId, field]) => {
            const select = document.getElementById(elementId) as HTMLSelectElement | null;
            const value = response.data?.house_rules?.[field];
            if (select && typeof value === "string" && value) select.value = value;
        });
        const dexExtraInput = document.getElementById("houseRuleCombatDexExtraAction") as HTMLInputElement | null;
        if (dexExtraInput) {
            const value = response.data?.house_rules?.combat_dex_extra_action_threshold;
            dexExtraInput.value = value === null || value === undefined ? "" : String(value);
        }
        const boutSafetyInput = document.getElementById("houseRuleCoc7SanityBoutSafety") as HTMLInputElement | null;
        if (boutSafetyInput) {
            const value = response.data?.house_rules?.coc7_sanity_bout_safety_minutes;
            boutSafetyInput.value = value === null || value === undefined ? "" : String(value);
        }
        // 沉浸房规：三态选择，留空跟随管理员设置；房间只能收紧开关，不能越过站点总开关。
        setHouseRuleNullableBoolean("houseRuleImmersiveMusic", response.data.house_rules?.immersive_music_enabled);
        setHouseRuleNullableBoolean("houseRuleImmersiveMusicAuto", response.data.house_rules?.immersive_music_auto_switch);
        const blockMeta = immersiveConfig?.success ? immersiveConfig.data?.audio_blocks : undefined;
        const blockState = immersiveConfig?.success ? immersiveConfig.data?.audio_blocks_state : undefined;
        const houseRules = response.data.house_rules;
        setHouseRuleAudioBlocks(
            houseRules?.immersive_audio_blocks,
            houseRules?.immersive_music_engine,
            Array.isArray(blockState?.blocks) ? blockState.blocks : [],
            blockMeta?.options,
            blockMeta?.allowed,
        );
        const audioBlocksHint = document.getElementById("roomAudioBlocksHint") as HTMLElement | null;
        if (audioBlocksHint) {
            const labels = new Map((blockMeta?.options || []).map((item) => [item.value, item.label]));
            const effective = (blockState?.blocks || []).map((block) => labels.get(block as ImmersiveAudioBlock) || String(block));
            const parts: string[] = [];
            if (blockState?.degrade_message) parts.push(blockState.degrade_message);
            if (effective.length) parts.push(`当前生效：${effective.join(" + ")}`);
            audioBlocksHint.textContent = parts.join(" ");
            audioBlocksHint.className = blockState?.degrade_message
                ? "form-text text-warning mt-1 mb-0"
                : "form-text text-muted mt-1 mb-0";
        }
        setHouseRuleNullableBoolean("houseRuleImmersiveIllustration", response.data.house_rules?.immersive_illustration_enabled);
        setHouseRuleNullableBoolean("houseRuleImmersiveIllustrationAuto", response.data.house_rules?.immersive_illustration_auto);
        setHouseRuleNullableBoolean("houseRuleImmersiveScenarioRecord", response.data.house_rules?.immersive_scenario_record);
        setHouseRuleNullableBoolean("houseRuleImmersiveScenarioPrefer", response.data.house_rules?.immersive_scenario_prefer);
        if (animationHint) {
            const defaultsAnim = response.data.dice_animation_defaults;
            const effective = response.data.dice_animation;
            const levelLabel = { text: "纯文本", simple: "简易动画", "3d": "3D 骰子" } as const;
            const rerollLabel = { off: "关闭", limited: "指定次数", unlimited: "无限" } as const;
            const rerollText = (mode: "off" | "limited" | "unlimited", limit: number): string =>
                mode === "limited" ? `${rerollLabel[mode]}（${limit} 次）` : rerollLabel[mode];
            const parts: string[] = [];
            if (defaultsAnim) parts.push(`管理员默认：${levelLabel[defaultsAnim.level]} / 玩家投掷${defaultsAnim.player_roll ? "开启" : "关闭"} / 重投${rerollText(defaultsAnim.reroll_mode, defaultsAnim.reroll_limit)}`);
            if (effective) parts.push(`当前生效：${levelLabel[effective.level]} / 玩家投掷${effective.player_roll ? "开启" : "关闭"} / 重投${rerollText(effective.reroll_mode, effective.reroll_limit)}（等待超时 ${effective.timeout} 秒）`);
            animationHint.textContent = parts.join("；");
        }
        renderRulesetHouseRules(response.data);
        renderAiKeeperHouseRules(response.data);
        // 「AI 用量与缓存」：与房规同一弹窗，先按已知用量占位，再异步补上命中率。
        void refreshRoomAiUsagePanel();
        // dnd5e 房规档案推荐横幅：auto/manual/disabled 三态由端点判定，非 dnd5e 或玩家端不拉接口。
        void refreshDnd5eProfileBanner();
        // 回复反馈汇总：只统计最近 20 条评价，没有任何反馈时整块隐藏。
        void refreshRoomFeedbackSummary();
        bootstrap.Modal.getOrCreateInstance(modalElement).show();
    } catch (error) {
        showNotification(`加载房规失败：${roomErrorMessage(error)}`, "error");
    }
}

async function saveHouseRules(): Promise<void> {
    if (!currentRoom?.id) return;
    const checkbox = document.getElementById("houseRuleActionSuggestions") as HTMLInputElement | null;
    const visibilitySelect = document.getElementById("houseRuleVisibility") as HTMLSelectElement | null;
    if (!checkbox) return;
    const animationSelect = document.getElementById("houseRuleDiceAnimationLevel") as HTMLSelectElement | null;
    const playerRollSelect = document.getElementById("houseRulePlayerDiceRoll") as HTMLSelectElement | null;
    const rerollModeSelect = document.getElementById("houseRuleDiceRerollMode") as HTMLSelectElement | null;
    const worldOverrideEnabled = document.getElementById("houseRuleWorldOverrideEnabled") as HTMLInputElement | null;
    const playerRuleValue = playerRollSelect?.value || "";
    const rerollModeValue = rerollModeSelect?.value || "";
    const worldOverrideUserIds = window.TrpgAudioBlocks?.getSelection("houseRuleWorldOverrideUsers") || [];
    try {
        const response = await TrpgApi.put<ApiResponse<RoomHouseRulesPayload>>(`/api/rooms/${encodeURIComponent(currentRoom.id)}/house-rules`, {
            house_rules: {
                action_suggestions_enabled: checkbox.checked,
                dice_critical_threshold: readHouseRuleDiceThreshold("houseRuleDiceCritical"),
                dice_fumble_threshold: readHouseRuleDiceThreshold("houseRuleDiceFumble"),
                dice_animation_level: animationSelect?.value || null,
                player_dice_roll: playerRuleValue === "" ? null : playerRuleValue === "on",
                dice_reroll_mode: rerollModeValue || null,
                // 非「指定次数」时不写入次数，避免留下与模式无关的覆盖值。
                dice_reroll_limit: rerollModeValue === "limited" ? readHouseRuleDiceRerollLimit() : null,
                // 世界意志直执行：房间开关 + 额外允许使用的成员白名单。
                world_override_enabled: worldOverrideEnabled ? worldOverrideEnabled.checked : true,
                world_override_user_ids: worldOverrideUserIds,
                // 沉浸房规：null 表示跟随管理员设置；房间级关闭始终优先。
                immersive_music_enabled: readHouseRuleNullableBoolean("houseRuleImmersiveMusic"),
                immersive_music_auto_switch: readHouseRuleNullableBoolean("houseRuleImmersiveMusicAuto"),
                // 新块模型；旧 music_engine 仅由后端读取迁移，这里显式清空避免两套真相。
                immersive_music_engine: null,
                immersive_audio_blocks: readHouseRuleAudioBlocks(),
                immersive_illustration_enabled: readHouseRuleNullableBoolean("houseRuleImmersiveIllustration"),
                immersive_illustration_auto: readHouseRuleNullableBoolean("houseRuleImmersiveIllustrationAuto"),
                immersive_scenario_record: readHouseRuleNullableBoolean("houseRuleImmersiveScenarioRecord"),
                immersive_scenario_prefer: readHouseRuleNullableBoolean("houseRuleImmersiveScenarioPrefer"),
                ...Object.fromEntries(
                    COC7_HOUSE_RULE_FIELDS.map(([elementId, field]) => [
                        field,
                        Boolean((document.getElementById(elementId) as HTMLInputElement | null)?.checked),
                    ]),
                ),
                ...Object.fromEntries(
                    COMBAT_BOOL_FIELDS.map(([elementId, field]) => [
                        field,
                        Boolean((document.getElementById(elementId) as HTMLInputElement | null)?.checked),
                    ]),
                ),
                ...Object.fromEntries(
                    COMBAT_SELECT_FIELDS.map(([elementId, field]) => [
                        field,
                        (document.getElementById(elementId) as HTMLSelectElement | null)?.value || undefined,
                    ]).filter(([, value]) => value !== undefined),
                ),
                combat_dex_extra_action_threshold: readCombatDexExtraAction(),
                // 即时症状收尾安全阀：留空沿用默认 60 分钟，0 表示关闭兜底。
                coc7_sanity_bout_safety_minutes: readHouseRuleBoutSafety(),
                ...readHouseRuleControlValues(),
            },
            visibility: visibilitySelect?.value || "private",
        });
        if (!response.success || !response.data) {
            showNotification(response.message || response.error || "保存房规失败", "error");
            return;
        }
        currentRoom.house_rules = response.data.house_rules;
        if (response.data.visibility) currentRoom.visibility = response.data.visibility;
        if (response.data.dice_thresholds) currentRoom.dice_thresholds = response.data.dice_thresholds;
        if (response.data.dice_animation) currentRoom.dice_animation = response.data.dice_animation;
        window.TrpgBgm?.setRoom(currentRoom);
        // 房规变化会改变房间级沉浸开关，重新拉取生效状态（不重置当前画面）。
        window.TrpgImmersive?.refreshState?.();
        updateRoomDetail(currentRoom);
        void defaultRoomCharacterSheet()?.reloadSkillBases?.();
        bootstrap.Modal.getInstance(document.getElementById("roomHouseRulesModal"))?.hide();
        showNotification("房规已保存", "success");
    } catch (error) {
        showNotification(`保存房规失败：${roomErrorMessage(error)}`, "error");
    }
}

function canStartRoomScenario(room: Room): boolean {
    if (isElevatedUser()) return true;
    const userId = String(window.currentUser?.user_id || "");
    if (String(room.creator_id ?? room.owner_id ?? "") === userId) return true;
    const member = activeRoomMembers(room).find((item) => String(item.user_id) === userId);
    return member?.room_role === "owner" || member?.room_role === "admin";
}

function updateStartScenarioButton(room: Room): void {
    const button = document.getElementById("startScenario") as HTMLButtonElement | null;
    if (!button) return;
    const aiEnabled = room.ai_kp_enabled !== false;
    const freeformRoom = room.scenario_binding === "none" || room.room_mode === "freeform";
    button.hidden =
        room.invisible_view === true ||
        Boolean(room.scenario_started_at) ||
        !aiEnabled ||
        freeformRoom ||
        !canStartRoomScenario(room);
    button.disabled = false;
}

function renderRoomCharacterBindings(room: Room): void {
    const container = document.getElementById("roomCharacterBindings");
    if (!container) return;
    const members = room.members || [];
    if (members.length === 0) {
        container.innerHTML = window.TrpgTemplates.render("room-character-empty");
        return;
    }

    const canManage = canManageRoomMembers(room);
    const toolbarHtml = canManage
        ? window.TrpgTemplates.render("room-ai-player-toolbar", {})
        : "";
    container.innerHTML = window.TrpgTemplates.render("room-character-binding-table", {
        toolbarHtml,
        rowsHtml: members.map((member) => renderRoomMemberBindingRow(room, member)).join(""),
    });

    container.querySelectorAll<HTMLButtonElement>("[data-bind-user-id]").forEach((button) => {
        button.addEventListener("click", () => openRoomCharacterBindModal(button.dataset.bindUserId || ""));
    });
    container.querySelectorAll<HTMLButtonElement>("[data-add-ai-player]").forEach((button) => {
        button.addEventListener("click", () => openRoomCharacterBindModal("__new_ai_player__", "选择一张角色卡作为 AI 玩家。"));
    });
    container.querySelectorAll<HTMLButtonElement>("[data-ai-control-user-id]").forEach((button) => {
        button.addEventListener("click", () => void setRoomMemberAiControl(
            button.dataset.aiControlUserId || "",
            button.dataset.aiControlEnabled === "true",
        ));
    });
    container.querySelectorAll<HTMLButtonElement>("[data-ai-act-user-id]").forEach((button) => {
        button.addEventListener("click", () => void runRoomMemberAiTurn(
            button.dataset.aiActUserId || "",
            button,
        ));
    });
    container.querySelectorAll<HTMLButtonElement>("[data-takeover-ai-user-id]").forEach((button) => {
        button.addEventListener("click", () => void takeoverRoomAiPlayer(button.dataset.takeoverAiUserId || ""));
    });
    container.querySelectorAll<HTMLButtonElement>("[data-remove-user-id]").forEach((button) => {
        button.addEventListener("click", () => void removeRoomMember(button.dataset.removeUserId || ""));
    });
    container.querySelectorAll<HTMLButtonElement>("[data-promote-user-id]").forEach((button) => {
        button.addEventListener("click", () => void promoteRoomMember(button.dataset.promoteUserId || ""));
    });
    container.querySelectorAll<HTMLButtonElement>("[data-room-character-preview]").forEach((button) => {
        button.addEventListener("click", () => previewRoomCharacter(
            button.dataset.roomCharacterPreview || "",
            button.dataset.roomUserId || "",
        ));
    });
}

// 预设卡面板的渲染序号：切房 / 连续刷新时只认最后一次请求，避免过期结果覆盖面板。
let roomPresetAdminRenderSeq = 0;

/**
 * 房管「剧本预设角色卡」面板：把剧本自带的预设角色卡指派给房间内的玩家。
 *
 * 只有房主 / 房管且房间未归档时才出现；接口是房管专属的
 * （`GET /api/rooms/<id>/preset-cards`，玩家视角只走 `/preset-cards/available`）。
 * 没有预设卡（或不是房管）时整块隐藏。
 */
async function renderRoomPresetCards(room: Room | null): Promise<void> {
    const card = document.getElementById("roomPresetCardsCard") as HTMLElement | null;
    const container = document.getElementById("roomPresetCardsTable") as HTMLElement | null;
    if (!card || !container) return;
    const seq = ++roomPresetAdminRenderSeq;
    const hide = (): void => {
        card.hidden = true;
        container.innerHTML = "";
    };
    // 先按权限收起，换房 / 降权时不会残留上一间房的面板。
    if (!room?.id || room.invisible_view || room.archived || !canManageRoom(room)) {
        hide();
        return;
    }
    const roomId = room.id;
    try {
        const response = await TrpgApi.get<ApiResponse<RoomPresetCardListResponse>>(
            `/api/rooms/${encodeURIComponent(roomId)}/preset-cards`
        );
        // 期间换房或又发起了一次刷新：丢弃过期结果。
        if (seq !== roomPresetAdminRenderSeq || currentRoom?.id !== roomId) return;
        const payload = response.success ? response.data : undefined;
        const presets: RoomPresetCard[] = payload && Array.isArray(payload.preset_cards) ? payload.preset_cards : [];
        if (presets.length === 0) {
            hide();
            return;
        }
        const visibleRoom = currentRoom || room;
        container.innerHTML = window.TrpgTemplates.render("room-preset-admin-table", {
            rowsHtml: presets.map((preset) => renderRoomPresetAdminRow(visibleRoom, preset)).join(""),
        });
        card.hidden = false;
        container.querySelectorAll<HTMLTableRowElement>("[data-preset-admin-id]").forEach((row) => {
            const presetId = row.dataset.presetAdminId || "";
            const select = row.querySelector<HTMLSelectElement>("[data-preset-admin-select]");
            row.querySelectorAll<HTMLButtonElement>("[data-preset-admin-action]").forEach((button) => {
                button.addEventListener("click", () => {
                    // 「解绑」传空 user_id；「绑定」用下拉里选中的玩家。
                    const targetUserId = button.dataset.presetAdminAction === "unbind" ? "" : (select?.value || "");
                    if (button.dataset.presetAdminAction !== "unbind" && !targetUserId) {
                        showNotification("请先选择要绑定该预设卡的玩家", "error");
                        return;
                    }
                    void bindRoomPresetCard(roomId, presetId, targetUserId);
                });
            });
        });
    } catch (error) {
        if (seq !== roomPresetAdminRenderSeq) return;
        // 面板只是房管工具：接口失败不打断房间详情，其余区块照常显示。
        console.warn("加载剧本预设角色卡失败:", error);
        hide();
    }
}

function renderRoomPresetAdminRow(room: Room, preset: RoomPresetCard): string {
    const boundUserId = String(preset.bound_user_id || "");
    const boundName = String(preset.bound_username || "");
    return window.TrpgTemplates.render("room-preset-admin-row", {
        presetId: preset.id || "",
        name: preset.name || roomText("room.preset.unnamed", "未命名预设角色卡"),
        boundText: boundUserId
            ? (boundName || roomText("room.preset.state.someone", "其他玩家"))
            : roomText("room.preset.unbound", "未绑定"),
        optionsHtml: roomPresetBindOptionsHtml(room, boundUserId, boundName),
        unbindDisabledAttr: boundUserId ? "" : "disabled",
    });
}

/** 指派下拉：活跃真人成员；已绑定但已离房的玩家也留一项，避免面板显示成「未指派」。 */
function roomPresetBindOptionsHtml(room: Room, boundUserId: string, boundName: string): string {
    const option = (value: string, text: string): string =>
        `<option value="${escapeRoomHtml(value)}"${value === boundUserId ? " selected" : ""}>${escapeRoomHtml(text)}</option>`;
    const options = [option("", roomText("room.preset.unassigned", "未指派"))];
    const selfId = String(window.currentUser?.user_id || "");
    const listedIds = new Set<string>();
    activeRoomMembers(room)
        .filter((member) => member.is_ai_player !== true && String(member.user_id || ""))
        .forEach((member) => {
            const userId = String(member.user_id || "");
            listedIds.add(userId);
            const username = String(member.username || "-");
            options.push(option(
                userId,
                userId === selfId ? `${username}（${roomText("home.members.you", "你")}）` : username,
            ));
        });
    if (boundUserId && !listedIds.has(boundUserId)) {
        options.push(option(boundUserId, `${boundName || boundUserId}（${roomText("room.preset.left_room", "已离开房间")}）`));
    }
    return options.join("");
}

/** 改绑 / 解绑预设卡（`user_id` 为空串即解绑）；成功后重绘本块并刷新成员列表。 */
async function bindRoomPresetCard(roomId: string, presetId: string, userId: string): Promise<void> {
    try {
        const response = await TrpgApi.put<ApiResponse<RoomPresetCardListResponse>>(
            `/api/rooms/${encodeURIComponent(roomId)}/preset-cards/${encodeURIComponent(presetId)}/bind`,
            { user_id: userId },
        );
        if (!response.success) {
            showNotification(response.message || response.error || "更新剧本预设角色卡失败", "error");
            return;
        }
        showNotification(userId ? "已指派剧本预设角色卡" : "已解绑剧本预设角色卡", "success");
        await renderRoomPresetCards(currentRoom);
        await refreshCurrentRoomMembers();
    } catch (error) {
        showNotification(`更新剧本预设角色卡失败：${roomErrorMessage(error)}`, "error");
    }
}

function renderRoomMemberBindingRow(room: Room, member: RoomMember): string {
    const card = member.character_card;
    const canManage = canManageRoomMembers(room);
    const isSelf = String(member.user_id) === String(window.currentUser?.user_id);
    const isActive = isActiveRoomMember(member);
    const isAiPlayer = member.is_ai_player === true;
    const isAiControlled = member.control_mode === "ai";
    const isOnline = member.is_online === true;
    const canChangeCard = isActive && (isElevatedUser() || (isAiPlayer ? canManage : (isSelf || canManage)));
    const canRemove = isActive && canManage && String(member.user_id) !== String(room.creator_id);
    const canPromote = isActive && !isAiPlayer && canManage && String(member.user_id) !== String(room.creator_id) && member.room_role !== "admin";
    const canToggleAi = isActive && !isAiPlayer && Boolean(card) && (isSelf || canManage);
    const canAct = isActive && isAiControlled;
    // AI 玩家可由任意活跃真人成员接管；接管即把角色卡与运行状态转给本人。
    const canTakeover = isActive && isAiPlayer;
    const cardPreviewHtml = card
        ? `<button type="button" class="btn btn-link p-0 room-character-preview" data-room-character-preview="${encodeURIComponent(JSON.stringify(card))}" data-room-user-id="${escapeRoomHtml(member.user_id)}">${escapeRoomHtml(card.name || "未命名角色卡")}</button>`
        : "未绑定";
    const presenceText = isAiPlayer
        ? roomText("home.members.ai_player", "AI 玩家")
        : isOnline ? "在线" : "离线";
    const controlBadge = isAiPlayer
        ? `<span class="home-room-member-ai">${escapeRoomHtml(roomText("home.members.ai_player", "AI 玩家"))}</span>`
        : isAiControlled
            ? `<span class="home-room-member-ai is-hosted">${escapeRoomHtml(roomText("home.members.ai_hosted", "AI 托管"))}</span>`
            : "";
    return window.TrpgTemplates.render("room-character-binding-row", {
        userId: member.user_id || "",
        username: `${member.username || "-"}（${presenceText}）`,
        controlBadgeHtml: controlBadge,
        rowClass: isActive ? "" : "room-member-removed",
        cardName: card ? card.name || "未命名角色卡" : "未绑定",
        cardPreviewHtml,
        permission: member.permission_label || roomPermissionLabel(room, member),
        changeButtonHtml: canChangeCard ? window.TrpgTemplates.render("room-bind-character-button", { userId: member.user_id || "" }) : "",
        aiControlButtonHtml: canToggleAi
            ? window.TrpgTemplates.render("room-ai-control-button", {
                userId: member.user_id || "",
                enabled: isAiControlled ? "true" : "false",
                label: roomText(isAiControlled ? "room.ai_control.reclaim" : "room.ai_control.enable", isAiControlled ? "收回控制" : "AI 托管"),
            })
            : "",
        aiActButtonHtml: canAct
            ? window.TrpgTemplates.render("room-ai-act-button", { userId: member.user_id || "" })
            : "",
        takeoverButtonHtml: canTakeover
            ? window.TrpgTemplates.render("room-takeover-ai-button", { userId: member.user_id || "" })
            : "",
        removeButtonHtml: canRemove ? window.TrpgTemplates.render("room-remove-member-button", { userId: member.user_id || "" }) : "",
        promoteButtonHtml: canPromote ? window.TrpgTemplates.render("room-promote-member-button", { userId: member.user_id || "" }) : "",
    });
}

function roomText(key: string, fallback: string, values?: Record<string, string | number>): string {
    return window.TrpgI18n?.t(key, fallback, values) || fallback;
}

function renderRoomMemberList(room: Room | null): void {
    const container = document.getElementById("roomMemberList") as HTMLElement | null;
    if (!container) return;
    const emptyHtml = `<p class="home-room-members-empty">${escapeRoomHtml(roomText("home.members.empty", "加入房间后这里会显示房间成员。"))}</p>`;
    const visibleRoom = room && room.invisible_view !== true ? room : null;
    const members = visibleRoom ? activeRoomMembers(visibleRoom) : [];
    if (!visibleRoom || members.length === 0) {
        container.innerHTML = emptyHtml;
        window.dispatchEvent(new CustomEvent("trpg:room-members-rendered", { detail: { room } }));
        return;
    }
    // 无卡玩家单独归入「观战」，与有卡调查员分组显示，避免混在在线/离线列表里。
    const cardedMembers = members.filter((member) => Boolean(member.character_card?.name));
    const spectatorMembers = members.filter((member) => !member.character_card?.name);
    const groups: Array<{ key: string; fallback: string; members: RoomMember[] }> = [
        {
            key: "home.members.group.online",
            fallback: "在线 {count}",
            members: cardedMembers.filter((member) => member.is_online === true),
        },
        {
            key: "home.members.group.offline",
            fallback: "离线 {count}",
            members: cardedMembers.filter((member) => member.is_online !== true),
        },
        {
            key: "home.members.group.spectator",
            fallback: "观战 {count}",
            members: spectatorMembers,
        },
    ];
    container.innerHTML = groups
        .filter((group) => group.members.length > 0)
        .map((group) => window.TrpgTemplates.render("room-member-group", {
            title: roomText(group.key, group.fallback, { count: group.members.length }),
            itemsHtml: group.members.map((member) => renderRoomMemberListItem(visibleRoom, member)).join(""),
        }))
        .join("");
    window.dispatchEvent(new CustomEvent("trpg:room-members-rendered", { detail: { room } }));
}

function renderRoomMemberListItem(room: Room, member: RoomMember): string {
    const isAiPlayer = member.is_ai_player === true;
    const isAiHosted = member.control_mode === "ai" && !isAiPlayer;
    const isOnline = member.is_online === true;
    const isSelf = String(member.user_id) === String(window.currentUser?.user_id);
    const hasCard = Boolean(member.character_card?.name);
    const selfBadgeHtml = isSelf
        ? `<span class="home-room-member-self">${escapeRoomHtml(roomText("home.members.you", "你"))}</span>`
        : "";
    const roleKind = AuthModule.memberRoleKind(room, member);
    const roleLabel = member.permission_label || roomPermissionLabel(room, member);
    const roleBadgeHtml = `<span class="home-room-member-role is-${roleKind}">${escapeRoomHtml(roleLabel)}</span>`;
    const controlBadgeHtml = isAiPlayer
        ? `<span class="home-room-member-ai">${escapeRoomHtml(roomText("home.members.ai_player", "AI 玩家"))}</span>`
        : isAiHosted
            ? `<span class="home-room-member-ai is-hosted">${escapeRoomHtml(roomText("home.members.ai_hosted", "AI 托管"))}</span>`
            : "";
    const presenceClass = isAiPlayer ? "is-ai" : isOnline ? "is-online" : "is-offline";
    const presenceTitle = isAiPlayer
        ? roomText("home.members.ai_player", "AI 玩家")
        : roomText(isOnline ? "home.members.online" : "home.members.offline", isOnline ? "在线" : "离线");
    return window.TrpgTemplates.render("room-member-item", {
        userId: String(member.user_id || ""),
        selfClass: isSelf ? " is-self" : "",
        roleClass: roleKind === "member" ? "" : ` is-${roleKind}`,
        avatar: TrpgAvatar.resolveAvatarSrc(member.username || "", member.avatar),
        presenceClass,
        presenceTitle,
        username: member.username || "-",
        roleBadgeHtml,
        controlBadgeHtml,
        selfBadgeHtml,
        cardClass: hasCard ? "" : " is-spectator",
        cardName: hasCard
            ? member.character_card?.name
            : roomText("home.members.spectator", "观战"),
    });
}

function canManageRoomMembers(room: Room): boolean {
    if (isElevatedUser()) return true;
    const currentMember = activeRoomMembers(room).find((member) => String(member.user_id) === String(window.currentUser?.user_id));
    return currentMember?.room_role === "owner" || currentMember?.room_role === "admin" || String(room.creator_id) === String(window.currentUser?.user_id);
}

function roomPermissionLabel(room: Room, member: RoomMember): string {
    let label = "\u6210\u5458";
    if (["ADMIN", "OWNER"].includes(member.role || "")) label = "\u7ba1\u7406\u5458";
    else if (String(member.user_id) === String(room.creator_id) || member.room_role === "owner") label = "\u623f\u4e3b";
    else if (member.room_role === "admin") label = "\u7ba1\u7406\u5458";
    return isActiveRoomMember(member) ? label : `${label}\uff08\u5df2\u79fb\u9664\uff09`;
}

function openRoomCharacterBindModal(userId: string, message = "\u8bf7\u9009\u62e9\u8981\u7ed1\u5b9a\u5230\u8be5\u73a9\u5bb6\u7684\u89d2\u8272\u5361\u3002"): void {
    // 房内补绑 / 换卡都按当前房间规则集列卡，旁观进入的玩家也能选到正确规则集的卡。
    populateCharacterSelect("roomBindCharacterSelect", currentRoom?.ruleset_id || roomEntryRulesetId);
    const targetInput = document.getElementById("roomBindTargetUserId") as HTMLInputElement | null;
    if (targetInput) targetInput.value = userId;
    setText("roomCharacterBindMessage", message);
    // 剧本预设角色卡只在自己给自己换卡时出现：房管替别人换卡走房间管理的预设卡面板，
    // AI 玩家（__new_ai_player__）没有账号，也不吃预设卡。
    const selfId = String(window.currentUser?.user_id || "");
    resetRoomBindPresetCards(Boolean(selfId) && userId === selfId);
    const modalElement = document.getElementById("roomCharacterBindModal");
    if (modalElement) bootstrap.Modal.getOrCreateInstance(modalElement).show();
}

async function confirmRoomCharacterBinding(): Promise<void> {
    if (!currentRoom?.id) return;
    const userId = roomInputValue("roomBindTargetUserId") || String(window.currentUser?.user_id || "");
    return runRoomAction(`bind-character:${currentRoom.id}:${userId}`, "confirmRoomCharacterBind", async () => {
        await confirmRoomCharacterBindingUnlocked(userId);
    });
}

async function confirmRoomCharacterBindingUnlocked(userId: string): Promise<void> {
    if (!currentRoom?.id) return;
    // 预设卡与自己的角色卡二选一：选了预设卡就只提交 preset_card_id。
    // 预设卡没有本地卡面，数值只写房间副本，房规上限由后端在绑定时把关。
    if (roomBindSelectedPresetId) {
        const presetCardId = roomBindSelectedPresetId;
        roomBindSelectedPresetId = "";
        const bound = await bindSelfPresetCard(currentRoom.id, presetCardId);
        if (!bound) return;
        showNotification("已使用剧本预设角色卡", "success");
        bootstrap.Modal.getInstance(document.getElementById("roomCharacterBindModal"))?.hide();
        return;
    }
    const selectedCard = getSelectedCharacterCardSnapshot("roomBindCharacterSelect", currentRoom?.ruleset_id || roomEntryRulesetId);
    if (!selectedCard) {
        showNotification("请选择要绑定的角色卡", "error");
        return;
    }
    // 超出房规上限时提示；用户取消则中止本次绑定，可先调整角色卡。
    const characterCard = await enforceSkillBaseLimits(selectedCard, roomSkillBaseOverrides(currentRoom), "该角色卡的基础值超过本房间规则上限。");
    if (!characterCard) {
        showNotification("已取消绑定：角色卡基础值超过房间规则上限", "info");
        return;
    }
    if (userId === "__new_ai_player__") {
        const created = await TrpgApi.post<ApiResponse<Room>>(`/api/rooms/${currentRoom.id}/ai-players`, {
            character_card: characterCard,
        });
        if (!created.success || !created.data) {
            showNotification(created.message || created.error || "添加 AI 玩家失败", "error");
            return;
        }
        bootstrap.Modal.getInstance(document.getElementById("roomCharacterBindModal"))?.hide();
        await enterRoom(created.data);
        return;
    }
    const response = await TrpgApi.put<ApiResponse<Room>>(`/api/rooms/${currentRoom.id}/members/${encodeURIComponent(userId)}/character`, {
        character_card: characterCard,
    });
    if (!response.success || !response.data) {
        showNotification(response.message || response.error || "绑定角色卡失败", "error");
        return;
    }
    if (String(userId) === String(window.currentUser?.user_id)) {
        syncRoomCharacterSelection(currentRoom.id, characterCard);
    }
    bootstrap.Modal.getInstance(document.getElementById("roomCharacterBindModal"))?.hide();
    await enterRoom(response.data);
}

async function setRoomMemberAiControl(userId: string, enabled: boolean): Promise<void> {
    if (!currentRoom?.id || !userId) return;
    const response = await TrpgApi.put<ApiResponse<Room>>(
        `/api/rooms/${currentRoom.id}/members/${encodeURIComponent(userId)}/ai-control`,
        { enabled },
    );
    if (!response.success || !response.data) {
        showNotification(response.message || response.error || "切换 AI 托管失败", "error");
        return;
    }
    await enterRoom(response.data);
}

async function runRoomMemberAiTurn(userId: string, button?: HTMLButtonElement): Promise<void> {
    if (!currentRoom?.id || !userId) return;
    const originalHtml = button?.innerHTML;
    if (button) {
        button.disabled = true;
        button.textContent = "AI 行动中…";
    }
    try {
        const response = await TrpgApi.post<ApiResponse<{ messages?: ChatMessage[] }>>(
            `/api/rooms/${currentRoom.id}/members/${encodeURIComponent(userId)}/ai-act`,
            {},
        );
        if (!response.success) {
            showNotification(response.message || response.error || "AI 行动失败", "error");
        }
    } finally {
        if (button) {
            button.disabled = false;
            if (originalHtml !== undefined) button.innerHTML = originalHtml;
        }
    }
}

async function takeoverRoomAiPlayer(userId: string): Promise<void> {
    const roomId = currentRoom?.id;
    if (!roomId || !userId) return;
    const send = (replace: boolean) => TrpgApi.post<ApiResponse<Room>>(
        `/api/rooms/${roomId}/ai-players/${encodeURIComponent(userId)}/takeover`,
        { replace },
    );
    let response = await send(false);
    if (!response.success && response.error === "character_already_bound") {
        const confirmed = await window.TrpgDialog?.confirm?.({
            title: "接管 AI 玩家",
            message: "你已绑定角色卡，接管后会替换当前角色。确认继续？",
            confirmText: "接管",
        });
        if (!confirmed) return;
        response = await send(true);
    }
    if (!response.success || !response.data) {
        showNotification(response.message || response.error || "接管 AI 玩家失败", "error");
        return;
    }
    await enterRoom(response.data);
}

async function removeRoomMember(userId: string): Promise<void> {
    if (!currentRoom?.id || !userId) return;
    const response = await TrpgApi.del<ApiResponse<Room>>(`/api/rooms/${currentRoom.id}/members/${encodeURIComponent(userId)}`);
    if (!response.success || !response.data) {
        showNotification(response.message || response.error || "删除玩家失败", "error");
        return;
    }
    await enterRoom(response.data);
}

async function promoteRoomMember(userId: string): Promise<void> {
    if (!currentRoom?.id || !userId) return;
    const response = await TrpgApi.put<ApiResponse<Room>>(`/api/rooms/${currentRoom.id}/members/${encodeURIComponent(userId)}/role`, { room_role: "admin" });
    if (!response.success || !response.data) {
        showNotification(response.message || response.error || "提权失败", "error");
        return;
    }
    await enterRoom(response.data);
}

async function recordCharacterChange(payload: CharacterRecordPayload): Promise<unknown> {
    const roomName = String(payload.roomName || payload.roomId || "");
    const username = String(payload.username || "");
    const type = payload.type === "san" ? "san" : "damage";
    const value = typeof payload.value === "number" ? payload.value : Number(payload.value || 1);
    const reason = String(payload.reason || "未知");

    if (!roomName) {
        showNotification("请指定房间名", "error");
        return null;
    }
    if (!username) {
        showNotification("请填写用户名", "error");
        return null;
    }

    const data = await TrpgApi.post<ApiResponse<RoomRecordResponse>>(`/api/rooms/by-name/${encodeURIComponent(roomName)}/character-records`, {
        username,
        type,
        value,
        reason,
    });
    if (!data.success) {
        showNotification(data.message || data.error || "记录失败", "error");
        return null;
    }
    setText("recordToolResult", "记录已保存");
    if (currentRoom?.name === roomName && currentRoom.id) await openRoomDetail(currentRoom.id);
    return data.data || null;
}

function updateHomeRoomMeta(): void {
    const scenario = document.getElementById("homeRoomScenario") as HTMLElement | null;
    if (!scenario) return;
    const inRoom = Boolean(currentRoom) && currentRoom?.invisible_view !== true;
    scenario.hidden = !inRoom;
    setText("saveStatusScenario", currentRoom?.scenario_title || "-");
}

async function deleteCurrentRoom(): Promise<void> {
    if (!currentRoom) return;
    const confirmed = await window.TrpgDialog?.confirm({
        title: "删除房间",
        message: "确定要删除这个房间吗？此操作不可恢复。",
        confirmText: "删除",
        danger: true,
    });
    if (!confirmed) return;

    const deletingRoomId = currentRoom.id;
    roomDeletionInFlight.add(String(deletingRoomId));
    try {
        const data = await TrpgApi.del<ApiResponse>(`/api/rooms/${deletingRoomId}`);
        if (!data.success) {
            showNotification(`删除房间失败: ${data.message || data.error || "未知错误"}`, "error");
            return;
        }

        // 删除房间要按「离开房间」的完整路径收尾：清空房间态、派发 room-changed、
        // 销毁地图舞台与插件、关闭房内面板，再丢弃该房间的舞台/滚动缓存。
        TrpgCookies.remove(getLastRoomStorageKey());
        window.clearChatMessages?.();
        if (currentRoom && String(currentRoom.id) === String(deletingRoomId)) {
            clearCurrentRoom();
        }
        window.TrpgWorkspace?.forgetRoom?.(String(deletingRoomId));
        showNotification("房间已删除", "success");
    } catch (error) {
        showNotification(`删除房间失败: ${roomErrorMessage(error)}`, "error");
    } finally {
        roomDeletionInFlight.delete(String(deletingRoomId));
    }
}

async function leaveCurrentRoom(): Promise<void> {
    if (!currentRoom?.id || currentRoom.invisible_view === true) return;
    const roomId = currentRoom.id;
    const confirmed = await window.TrpgDialog?.confirm({
        title: roomText("room.leave.title", "退出房间"),
        message: roomText("room.leave.confirm", "确定要退出当前房间吗？退出后角色卡会立即释放，可在其它房间使用。"),
        confirmText: roomText("room.action.leave", "退出房间"),
        danger: true,
    });
    if (!confirmed) return;

    const leavePath = `/api/rooms/${encodeURIComponent(roomId)}/leave`;
    const response = await TrpgApi.post<ApiResponse<{ room_id?: string }>>(leavePath, {});
    if (!response.success) {
        // 未归档改动：先说明「退出后不会生效」，玩家确认后再带 confirm_pending 重试。
        if (response.error === "pending_changes_unarchived") {
            const stillLeave = await window.TrpgDialog?.confirm({
                title: roomText("room.leave.title", "退出房间"),
                message: roomText("room.leave.pending_confirm", "本房间内的改动尚未归档，退出后不会生效。仍要退出吗？"),
                confirmText: roomText("room.action.leave", "退出房间"),
                danger: true,
            });
            if (!stillLeave) return;
            const retry = await TrpgApi.post<ApiResponse<{ room_id?: string }>>(leavePath, { confirm_pending: true });
            if (!retry.success) {
                showNotification(retry.message || retry.error || roomText("room.leave.failed", "退出房间失败"), "error");
                return;
            }
            finishLeaveRoom();
            return;
        }
        showNotification(response.message || response.error || roomText("room.leave.failed", "退出房间失败"), "error");
        return;
    }
    finishLeaveRoom();
}

function openRoomOwnerTransferModal(): void {
    if (!currentRoom?.id || currentRoom.invisible_view === true) return;
    const selfId = String(window.currentUser?.user_id);
    const select = document.getElementById("roomTransferOwnerSelect") as HTMLSelectElement | null;
    if (!select) return;
    const candidates = activeRoomMembers(currentRoom).filter((member) => String(member.user_id) !== selfId);
    if (candidates.length === 0) {
        showNotification(roomText("room.transfer.no_candidates", "房间里没有其他活跃成员可接任房主。"), "error");
        return;
    }
    select.innerHTML = "";
    candidates.forEach((member) => {
        const option = document.createElement("option");
        option.value = String(member.user_id);
        option.textContent = member.username || String(member.user_id);
        select.appendChild(option);
    });
    const modalElement = document.getElementById("roomTransferOwnerModal");
    if (modalElement) {
        bootstrap.Modal.getOrCreateInstance(modalElement).show();
    }
}

async function transferCurrentRoomOwner(): Promise<void> {
    if (!currentRoom?.id || currentRoom.invisible_view === true) return;
    const select = document.getElementById("roomTransferOwnerSelect") as HTMLSelectElement | null;
    const targetUserId = select?.value || "";
    if (!targetUserId) return;
    const targetName = select?.selectedOptions[0]?.textContent?.trim() || targetUserId;
    const confirmed = await window.TrpgDialog?.confirm({
        title: roomText("room.transfer.title", "移交房主"),
        message: roomText(
            "room.transfer.confirm",
            "确定把房主移交给 {name} 吗？移交后你会降为普通成员，但仍留在房间。"
        ).replace("{name}", targetName),
        confirmText: roomText("room.transfer.submit", "移交"),
        danger: true,
    });
    if (!confirmed) return;

    const response = await TrpgApi.put<ApiResponse<Room>>(
        `/api/rooms/${encodeURIComponent(currentRoom.id)}/owner`,
        { user_id: targetUserId }
    );
    if (!response.success || !response.data) {
        showNotification(response.message || response.error || roomText("room.transfer.failed", "移交房主失败"), "error");
        return;
    }
    bootstrap.Modal.getInstance(document.getElementById("roomTransferOwnerModal"))?.hide();
    currentRoom = response.data;
    window.currentRoom = currentRoom;
    updateRoomDetail(currentRoom);
    showNotification(roomText("room.transfer.done", "房主已移交"), "success");
}

function finishLeaveRoom(): void {
    TrpgCookies.remove(getLastRoomStorageKey());
    window.clearChatMessages?.();
    clearCurrentRoom();
    showNotification(roomText("room.leave.done", "已退出房间"), "success");
}

async function loadRoomNodes(): Promise<void> {
    if (!currentRoom) return;
    try {
        const data = await TrpgApi.get<ApiResponse<RoomNodeList>>(`/api/rooms/${currentRoom.id}/nodes`);
        if (data.success) renderRoomNodeList(data.data?.nodes || []);
    } catch (error) {
        console.error("加载回档节点失败:", error);
    }
}

function renderRoomNodeList(nodes: RoomNode[]): void {
    const nodeListContainer = document.getElementById("saveNodeList");
    if (!nodeListContainer) return;

    if (nodes.length === 0) {
        nodeListContainer.innerHTML = window.TrpgTemplates.render("room-node-empty");
        return;
    }

    nodeListContainer.innerHTML = window.TrpgTemplates.render("room-node-list", {
        nodesHtml: nodes.map(renderRoomNodeItem).join(""),
    });
    nodeListContainer.querySelectorAll<HTMLButtonElement>(".preview-node-btn").forEach((button) => {
        button.addEventListener("click", () => void previewRoomNode(button.dataset.nodeFilename || ""));
    });
    nodeListContainer.querySelectorAll<HTMLButtonElement>(".load-node-btn").forEach((button) => {
        button.addEventListener("click", () => void restoreRoomNode(button.dataset.nodeFilename || ""));
    });
    nodeListContainer.querySelectorAll<HTMLButtonElement>(".delete-node-btn").forEach((button) => {
        button.addEventListener("click", () => void deleteRoomNode(button.dataset.nodeFilename || ""));
    });
}

function renderRoomNodeItem(node: RoomNode): string {
    return window.TrpgTemplates.render("room-node-item", {
        filename: node.filename,
        createdAt: node.created_at || "-",
        messageCount: node.message_count || 0,
        nodeLabel: node.automatic ? "自动存档" : "回档节点",
    });
}

async function previewRoomNode(nodeFilename: string): Promise<void> {
    if (!currentRoom || !nodeFilename) return;
    try {
        const data = await TrpgApi.get<ApiResponse<{ messages: ChatMessage[] }>>(`/api/rooms/${currentRoom.id}/nodes/${nodeFilename}`);
        if (!data.success || !data.data) {
            showNotification(`预览回档节点失败: ${data.message || data.error || "未知错误"}`, "error");
            return;
        }
        previewNodeFilename = nodeFilename;
        renderPreviewContent(data.data.messages || []);
        const modalElement = document.getElementById("saveNodePreviewModal");
        if (modalElement) bootstrap.Modal.getOrCreateInstance(modalElement).show();
    } catch (error) {
        showNotification(`预览回档节点失败: ${roomErrorMessage(error)}`, "error");
    }
}

function renderPreviewContent(messages: ChatMessage[]): void {
    const previewContent = document.getElementById("saveNodePreviewContent");
    if (!previewContent) return;

    previewContent.innerHTML = window.TrpgTemplates.render("room-preview-list", {
        messagesHtml: messages.map((message) => window.TrpgTemplates.render("room-preview-message", {
            sender: message.sender_name || message.sender || "未知",
            content: message.content,
        })).join(""),
    });
}

async function createRoomNode(): Promise<void> {
    if (!currentRoom) {
        showNotification("请先进入一个房间", "error");
        return;
    }

    try {
        const data = await TrpgApi.post<ApiResponse>(`/api/rooms/${currentRoom.id}/nodes`);
        if (!data.success) {
            showNotification(`创建回档节点失败: ${data.message || data.error || "未知错误"}`, "error");
            return;
        }
        await loadRoomNodes();
        showNotification("回档节点已创建", "success");
    } catch (error) {
        showNotification(`创建回档节点失败: ${roomErrorMessage(error)}`, "error");
    }
}

async function restoreRoomNode(nodeFilename: string): Promise<void> {
    if (!currentRoom || !nodeFilename) return;
    try {
        const data = await TrpgApi.post<ApiResponse<{ messages: ChatMessage[] }>>(`/api/rooms/${currentRoom.id}/nodes/${nodeFilename}/restore`);
        if (!data.success || !data.data) {
            showNotification(`回档失败: ${data.message || data.error || "未知错误"}`, "error");
            return;
        }
        window.renderChatMessages?.(data.data.messages || []);
        await loadRoomNodes();
        showNotification("已回档到选定节点", "success");
    } catch (error) {
        showNotification(`回档失败: ${roomErrorMessage(error)}`, "error");
    }
}

async function deleteRoomNode(nodeFilename: string): Promise<void> {
    if (!currentRoom || !nodeFilename) return;
    const confirmed = await window.TrpgDialog?.confirm({
        title: "删除回档节点",
        message: "确定要删除这个回档节点吗？",
        confirmText: "删除",
        danger: true,
    });
    if (!confirmed) return;

    try {
        const data = await TrpgApi.del<ApiResponse>(`/api/rooms/${currentRoom.id}/nodes/${nodeFilename}`);
        if (!data.success) {
            showNotification(`删除回档节点失败: ${data.message || data.error || "未知错误"}`, "error");
            return;
        }
        await loadRoomNodes();
        showNotification("回档节点已删除", "success");
    } catch (error) {
        showNotification(`删除回档节点失败: ${roomErrorMessage(error)}`, "error");
    }
}

async function autoLoadLastRoom(): Promise<void> {
    if (!window.currentUser?.user_id) return;
    // 通过邀请链接（?join=房间码）进入时优先处理邀请，避免被上次房间覆盖。
    if (await tryJoinRoomFromInvite()) return;
    const lastRoomId = TrpgCookies.get(getLastRoomStorageKey());
    if (!lastRoomId) return;
    await openRoomDetail(lastRoomId);
}

function clearCurrentRoom(): void {
    if (currentRoom?.id) window.leaveSocketRoom?.(currentRoom.id);
    currentRoom = null;
    window.currentRoom = null;
    window.dispatchEvent(new CustomEvent("trpg:room-changed", { detail: { room: null } }));
    window.TrpgBgm?.setRoom(null);
    window.TrpgImmersive?.setRoom(null);
    window.TrpgDiceTable?.onRoomChanged();
    window.TrpgCombat?.onRoomChanged();
    window.TrpgWorldOverride?.refresh(null);
    window.setChatReadOnly?.(false);
    window.syncChatTargetUi?.();
    applyInvisibleRoomView(false);
    window.closeRoomConsole?.();
    setText("homeRoomTitle", "未加入房间");
    setText("homeRoomOnlineCount", "在线玩家 0/0");
    renderRoomMemberList(null);
    showRoomListView();
}

/**
 * 服务端广播「房间已删除 / 当前成员被移出」时的统一收尾。
 * 只有事件指向当前房间才处理，避免误清用户正在浏览的其他房间。
 */
function handleRoomGone(roomId: string, message = "房间已不可用，已返回房间列表。"): void {
    const targetId = String(roomId || "").trim();
    if (!targetId || roomDeletionInFlight.has(targetId)) return;
    // 房间已经不存在：即使当前不在房间内，也要丢掉指向它的「上次房间」记录。
    if (String(TrpgCookies.get(getLastRoomStorageKey()) || "") === targetId) {
        TrpgCookies.remove(getLastRoomStorageKey());
    }
    if (!currentRoom || String(currentRoom.id) !== targetId) return;
    window.clearChatMessages?.();
    clearCurrentRoom();
    window.TrpgWorkspace?.forgetRoom?.(targetId);
    showNotification(message, "info");
}

function previewRoomCharacter(encodedCard: string, userId = ""): void {
    try {
        const rawCard = JSON.parse(decodeURIComponent(encodedCard)) as Partial<COC7CharacterCard>;
        const sheet = characterSheetForCard(rawCard);
        if (!sheet) {
            blockMissingCharacterSheet(rawCard.rulesetId);
            return;
        }
        const card = sheet.createCharacterCard?.(rawCard as COC7CharacterCardInput) || (rawCard as COC7CharacterCard);
        const previewHtml = sheet.renderCharacterDetail?.(card) || `<h4>${escapeRoomHtml(card.name || "未命名角色卡")}</h4>`;
        const modalElement = document.createElement("div");
        modalElement.className = "modal fade";
        modalElement.innerHTML = `<div class="modal-dialog modal-xl"><div class="modal-content"><div class="modal-header"><h5 class="modal-title">角色卡预览</h5><button type="button" class="btn-close" data-bs-dismiss="modal"></button></div><div class="modal-body">${previewHtml}</div></div></div>`;
        document.body.appendChild(modalElement);
        const instance = new bootstrap.Modal(modalElement);
        instance.show();
        modalElement.addEventListener("hidden.bs.modal", () => modalElement.remove());

        // 房间内临时值标记：拉取快照与持久卡的差异后再渲染一次。
        const roomId = String(currentRoom?.id || "");
        if (!roomId || !userId) return;
        void loadRoomCardDiff(roomId, userId).then((diff) => {
            if (!diff || !Object.keys(diff).length) return;
            const body = modalElement.querySelector<HTMLElement>(".modal-body");
            if (!body) return;
            body.innerHTML = sheet.renderCharacterDetail?.(card, diff) || body.innerHTML;
        }).catch(() => { /* 差异只是增强展示，失败不影响预览 */ });
    } catch {
        showNotification("角色卡预览失败", "error");
    }
}

async function loadRoomCardDiff(roomId: string, userId: string): Promise<RoomCardDiff | null> {
    const response = await TrpgApi.get<ApiResponse<{ diff?: RoomCardDiff }>>(
        `/api/rooms/${encodeURIComponent(roomId)}/members/${encodeURIComponent(userId)}/character-diff`,
    );
    return response.success ? response.data?.diff || null : null;
}

function formatOnlineCount(online: number, total: number, aiPlayers = 0): string {
    const base = window.TrpgI18n?.t("room.status.online_players.count", `在线玩家 ${online}/${total}`, { online, total })
        || `在线玩家 ${online}/${total}`;
    if (aiPlayers <= 0) return base;
    const aiText = window.TrpgI18n?.t("room.status.online_players.ai", ` · AI ${aiPlayers}`, { count: aiPlayers })
        || ` · AI ${aiPlayers}`;
    return `${base}${aiText}`;
}

function formatRoomOnlineCount(room: Room): string {
    const members = room.members || [];
    const online = typeof room.online_count === "number"
        ? room.online_count
        : members.filter((member) => member.is_online === true && member.is_ai_player !== true).length;
    const total = members.filter(
        (member) => member.status !== "removed" && member.is_ai_player !== true,
    ).length;
    const aiPlayers = typeof room.ai_player_count === "number"
        ? room.ai_player_count
        : members.filter((member) => member.is_ai_player === true && member.status !== "removed").length;
    return formatOnlineCount(online, total, aiPlayers);
}

/** 房间列表在线人数实时更新：后端按真实 socket 连接状态推送，不重绘整张卡片。 */
function updateRoomCardPresence(payload: RoomPresencePayload): void {
    const roomId = String(payload?.room_id || "");
    if (!roomId) return;
    const online = Math.max(0, Number(payload.online_count) || 0);
    const total = Math.max(0, Number(payload.member_count) || 0);
    const aiPlayers = Math.max(0, Number(payload.ai_player_count) || 0);
    const text = formatOnlineCount(online, total, aiPlayers);
    document.querySelectorAll<HTMLElement>("[data-room-online-count]").forEach((element) => {
        if (element.dataset.roomOnlineCount === roomId) element.textContent = text;
    });
    // 当前房间的桌面条在线人数同步刷新（成员列表由 room_members_changed 另发）。
    if (currentRoom?.id === roomId) {
        window.dispatchEvent(new CustomEvent("trpg:room-presence", { detail: payload }));
    }
}

function escapeRoomHtml(value: unknown): string {
    return String(value ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/\"/g, "&quot;")
        .replace(/'/g, "&#039;");
}

function roomInputValue(id: string): string {
    return (document.getElementById(id) as HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement | null)?.value.trim() || "";
}

function setInput(id: string, value: string): void {
    const input = document.getElementById(id) as HTMLInputElement | null;
    if (input) input.value = value;
}

function setText(id: string, value: string): void {
    const element = document.getElementById(id);
    if (!element) return;
    const fallbackKeys: Record<string, [string, string]> = {
        homeRoomTitle: ["home.not_joined", "未加入房间"],
        homeRoomOnlineCount: ["room.status.online_players", "在线玩家 0/0"],
    };
    const fallback = fallbackKeys[id];
    const nextValue = fallback && value === fallback[1]
        ? window.TrpgI18n?.t(fallback[0], value) || value
        : value;
    if (fallback) element.removeAttribute("data-i18n");
    element.textContent = nextValue;
}

async function runRoomAction(actionKey: string, buttonId: string, action: () => Promise<void>): Promise<void> {
    if (roomActionLocks.has(actionKey)) return;
    roomActionLocks.add(actionKey);
    setRoomButtonBusy(buttonId, true);
    try {
        await action();
    } finally {
        roomActionLocks.delete(actionKey);
        setRoomButtonBusy(buttonId, false);
    }
}

function setRoomButtonBusy(buttonId: string, busy: boolean): void {
    const button = document.getElementById(buttonId) as HTMLButtonElement | null;
    if (!button) return;
    button.disabled = busy;
    button.dataset.busy = busy ? "true" : "false";
}

function setDisplay(id: string, value: string): void {
    const element = document.getElementById(id) as HTMLElement | null;
    if (element) element.style.display = value;
}

function roomErrorMessage(error: unknown): string {
    return error instanceof Error ? error.message : String(error);
}

/** 房间可见性：默认私人（仅房间码可加入），公开房间展示给所有玩家。 */
function roomVisibility(room: Room): "public" | "private" {
    return room.visibility === "public" ? "public" : "private";
}

function roomVisibilityLabel(room: Room): string {
    return roomVisibility(room) === "public" ? "公开" : "私人";
}

function roomVisibilityBadge(room: Room): string {
    if (roomVisibility(room) !== "public") return "";
    return `<span class="badge bg-info text-dark">公开房间</span>`;
}

function roomModeLabel(room: Room): string {
    if (room.room_mode === "freeform") return "AI 自由叙事";
    if (room.room_mode === "manual" || room.ai_kp_enabled === false) return "无 AI 主持";
    return "AI 主持剧本";
}

function roomModeBadgeClass(room: Room): string {
    if (room.room_mode === "freeform") return "bg-success";
    if (room.room_mode === "manual" || room.ai_kp_enabled === false) return "bg-secondary";
    return "bg-primary";
}

function roomModeDescription(room: Room): string {
    const freeform = room.scenario_binding === "none" || room.room_mode === "freeform";
    const manual = room.ai_kp_enabled === false || room.room_mode === "manual";
    if (manual) {
        return "无 AI 主持：AI 叙事、配乐、配图、语音与导演全部关闭；玩家自行叙事、掷骰与使用房间工具";
    }
    if (freeform) {
        return "AI 自由叙事（无剧本）：AI 以沙盒方式自由叙事，剧本工具与叙事图谱关闭；世界意志可直接拍定既定事实";
    }
    return "AI 主持剧本：AI 主持剧本叙事，剧本开场、世界意志与剧本级配图缓存可用";
}

function roomModeBadge(room: Room): string {
    // 旧房间没有 room_mode 时后端已按 scripted 推断，这里统一按推断结果展示，避免信息缺失。
    const cls =
        room.room_mode === "freeform"
            ? "bg-success-subtle text-success-emphasis border border-success-subtle"
            : room.room_mode === "manual" || room.ai_kp_enabled === false
              ? "bg-secondary-subtle text-secondary-emphasis border border-secondary-subtle"
              : "bg-primary-subtle text-primary-emphasis border border-primary-subtle";
    return `<span class="badge ${cls}">${escapeRoomHtml(roomModeLabel(room))}</span>`;
}

async function writeClipboardText(text: string): Promise<void> {
    if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
        return;
    }
    // 兼容不支持异步剪贴板 API 的环境
    const helper = document.createElement("textarea");
    helper.value = text;
    helper.style.position = "fixed";
    helper.style.opacity = "0";
    document.body.appendChild(helper);
    helper.select();
    document.execCommand("copy");
    helper.remove();
}

async function copyRoomCodeToClipboard(code: string): Promise<void> {
    const value = String(code || "").trim();
    if (!value || value === "-") {
        showNotification("暂无可复制的房间码", "error");
        return;
    }
    try {
        await writeClipboardText(value);
        showNotification(`房间码已复制：${value}`, "success");
    } catch {
        showNotification("复制房间码失败，请手动复制", "error");
    }
}

/** 解析生成邀请链接/二维码时使用的对外基础地址：优先管理员配置，否则回退到访问者当前 origin。 */
function resolveShareBaseUrl(): string {
    const configured = typeof getShareBaseUrl === "function" ? getShareBaseUrl().trim() : "";
    const base = configured || window.location.origin;
    return base.replace(/\/+$/, "");
}

/** 用可轮换的邀请令牌拼出邀请链接（?invite=<token>）。 */
function buildRoomInviteUrl(token: string): string {
    const normalized = String(token || "").trim();
    return `${resolveShareBaseUrl()}/?invite=${encodeURIComponent(normalized)}`;
}

/** 获取当前房间的邀请令牌（无则后端惰性生成），并返回是否允许刷新。 */
async function fetchRoomInviteToken(): Promise<{ token: string; canRotate: boolean }> {
    if (!currentRoom) {
        throw new Error("请先进入一个房间");
    }
    const response = await TrpgApi.get<ApiResponse<RoomInviteTokenResponse>>(
        `/api/rooms/${encodeURIComponent(currentRoom.id)}/invite-token`,
    );
    const token = String(response?.data?.invite_token || "").trim();
    if (!response?.success || !token) {
        throw new Error(response?.message || response?.error || "未能获取邀请链接");
    }
    return { token, canRotate: response.data?.can_rotate !== false };
}

/** 刷新弹窗内的邀请链接与二维码；不具备刷新权限时隐藏刷新按钮。 */
function renderRoomInviteModal(link: string, canRotate: boolean): void {
    const input = document.getElementById("roomInviteLinkInput") as HTMLInputElement | null;
    if (input) input.value = link;
    const container = document.getElementById("roomQrCodeContainer");
    if (container) {
        try {
            const svg = window.TrpgQr?.renderSvg(link, { cellSize: 5, margin: 20, alt: "房间邀请二维码" });
            container.innerHTML = svg || `<div class="text-danger small p-4">${escapeRoomHtml("二维码生成失败")}</div>`;
        } catch (error) {
            container.innerHTML = `<div class="text-danger small p-4">${escapeRoomHtml(roomErrorMessage(error))}</div>`;
        }
    }
    setDisplay("roomInviteRotateBtn", canRotate ? "" : "none");
}

/** 打开「邀请玩家」弹窗：展示邀请链接与二维码（链接即为可轮换的邀请令牌）。 */
async function openRoomInviteModal(): Promise<void> {
    const modalElement = document.getElementById("roomQrModal");
    if (modalElement && typeof bootstrap !== "undefined") {
        bootstrap.Modal.getOrCreateInstance(modalElement).show();
    }
    try {
        const { token, canRotate } = await fetchRoomInviteToken();
        renderRoomInviteModal(buildRoomInviteUrl(token), canRotate);
    } catch (error) {
        showNotification(roomErrorMessage(error), "error");
    }
}

function currentRoomInviteLink(): string {
    const input = document.getElementById("roomInviteLinkInput") as HTMLInputElement | null;
    return input ? input.value.trim() : "";
}

async function copyRoomInviteLink(): Promise<void> {
    const link = currentRoomInviteLink();
    if (!link) {
        showNotification("邀请链接尚未就绪", "error");
        return;
    }
    try {
        await writeClipboardText(link);
        showNotification("邀请链接已复制，发给队友即可直接进入房间", "success");
    } catch {
        showNotification("复制邀请链接失败，请手动复制", "error");
    }
}

/** 刷新邀请令牌：生成新链接并让此前分享出去的旧链接立即失效。 */
async function rotateRoomInviteToken(): Promise<void> {
    if (!currentRoom) return;
    const confirmed = await window.TrpgDialog?.confirm({
        title: "刷新邀请链接",
        message: "刷新后将生成新的邀请链接，之前分享出去的旧链接会立即失效。",
        confirmText: "刷新",
        danger: true,
    });
    if (!confirmed) return;
    try {
        const response = await TrpgApi.post<ApiResponse<RoomInviteTokenResponse>>(
            `/api/rooms/${encodeURIComponent(currentRoom.id)}/invite-token`,
            {},
        );
        const token = String(response?.data?.invite_token || "").trim();
        if (!response?.success || !token) {
            throw new Error(response?.message || response?.error || "刷新失败，请稍后重试");
        }
        renderRoomInviteModal(buildRoomInviteUrl(token), true);
        showNotification("邀请链接已刷新，旧链接已失效", "success");
    } catch (error) {
        showNotification(`刷新邀请链接失败：${roomErrorMessage(error)}`, "error");
    }
}

/** 读取 URL 中的邀请参数：优先可轮换令牌 ?invite=，其次兼容固定房间码 ?join=。 */
function readRoomInviteFromUrl(): { token: string; code: string } {
    try {
        const params = new URLSearchParams(window.location.search);
        return {
            token: (params.get("invite") || "").trim(),
            code: (params.get("join") || "").trim().toUpperCase(),
        };
    } catch {
        return { token: "", code: "" };
    }
}

/** 消费邀请链接中的 ?invite= / ?join= 参数，避免刷新或登录后重复触发。 */
function stripRoomInviteFromUrl(): void {
    try {
        const url = new URL(window.location.href);
        url.searchParams.delete("join");
        url.searchParams.delete("invite");
        window.history.replaceState({}, "", `${url.pathname}${url.search}${url.hash}`);
    } catch {
        // 忽略 URL 解析异常
    }
}

/** 通过邀请令牌加入房间（链接失效时后端返回 404）。 */
async function joinRoomByInviteToken(token: string): Promise<void> {
    const roomEntrySelection = await promptRoomEntryCharacterSelection("join");
    if (!roomEntrySelection) return;
    if (roomEntrySelection.createCharacter || roomEntrySelection.action === "create") return;
    if (roomEntrySelection.action === "invisible") {
        showNotification("邀请链接不支持隐身进入，请改用房间码", "error");
        return;
    }
    try {
        const data = await TrpgApi.post<ApiResponse<Room>>("/api/rooms/join", {
            invite_token: token,
            character_card: roomEntrySelection.characterCard,
        });
        if (!data.success || !data.data) {
            showNotification(`加入房间失败：${data.message || data.error || "未知错误"}`, "error");
            return;
        }
        await enterRoom(data.data);
        await loadRoomsList();
        showNotification("已通过邀请链接加入房间", "success");
    } catch (error) {
        showNotification(`加入房间失败：${roomErrorMessage(error)}`, "error");
    }
}

/**
 * 处理通过邀请链接进入的场景（优先 ?invite=令牌，兼容 ?join=房间码）。
 * 未登录时不消费参数，等登录后由 autoLoadLastRoom 再次处理。返回是否命中邀请。
 */
async function tryJoinRoomFromInvite(): Promise<boolean> {
    const { token, code } = readRoomInviteFromUrl();
    if (!token && !code) return false;
    if (!window.currentUser?.user_id) return false;
    stripRoomInviteFromUrl();
    window.switchMainTab?.("save");
    if (token) {
        await runRoomAction("join-room", "joinRoom", async () => {
            await joinRoomByInviteToken(token);
        });
    } else {
        setInput("roomCodeInput", code);
        await runRoomAction("join-room", "joinRoom", async () => {
            await joinRoomByCodeUnlocked();
        });
    }
    return true;
}

window.initRoomManagement = initRoomManagement;
window.openCreateRoomWithScenario = async (scenarioId: number): Promise<void> => {
    window.switchMainTab?.("save");
    await openCreateRoomModal(scenarioId);
};
window.autoLoadLastRoom = autoLoadLastRoom;
window.clearCurrentRoom = clearCurrentRoom;
window.handleRoomGone = handleRoomGone;
window.recordCharacterChange = recordCharacterChange;
