interface ChatRoleConfig {
    id: string;
    name: string;
    wake_words?: string[];
    avatar?: string;
}

interface PendingAIMessage {
    sender: string;
    content: string;
    role: ChatRoleConfig;
    time: string;
    /** 该条消息是否为「世界意志」直执行，请求时携带 world_override 标记。 */
    worldOverride?: boolean;
    /** §6.6「问问 KP」：随请求携带的道具 id，队列里的消息也要保留。 */
    propId?: string;
}

interface KnowledgeUsage {
    used: boolean;
    total_chunks: number;
    cached?: boolean;
    ruleset: {
        called: boolean;
        calls: number;
        chunks: number;
        sources: number;
        ruleset_ids?: string[];
        knowledge_versions?: string[];
        topics?: string[];
        citations?: string[];
    };
    scenario: { chunks: number };
}

interface SendAIOptions {
    scenarioStart?: boolean;
    worldOverride?: boolean;
    /** §6.6：把该道具作为本次请求的上下文（服务端按可见性再次校验）。 */
    propId?: string;
}

interface CommandDefinition {
    name: string;
    usage: string;
    description: string;
}

interface ChatApiResponse {
    content?: string;
    voice?: VoicePayload;
    error?: string;
    message?: string;
    token_count?: number;
    direct_message?: ChatMessage;
    direct_messages?: ChatMessage[];
    tool_messages?: ChatMessage[];
    prompt_tokens?: number;
    completion_tokens?: number;
    cached_tokens?: number;
    cache_hit_rate?: number;
    elapsed_ms?: number;
    cache_key?: string;
    knowledge_usage?: KnowledgeUsage;
    scenario_started_at?: string;
    ending_reached?: boolean;
    archived?: boolean;
    suggestions?: string[];
    suggestions_owner?: string | number;
}

interface IncomingSocketMessage {
    room_id?: string;
    message?: ChatMessage;
    type?: "ai_thinking_start" | "ai_thinking_end" | string;
    content?: string;
    aiRequestId?: string;
    roleName?: string;
    startedAt?: number;
    stage?: string;
    label?: string;
    suggestions?: string[];
    ownerId?: string | number | null;
}

let isAIThinking = false;
let chatReadOnly = false;
type ChatSendTarget = "kp" | "players";
const CHAT_TARGET_STORAGE_PREFIX = "trpg.chatTarget.";
let chatSendTarget: ChatSendTarget = "kp";
let chatTargetRoomId: string | null = null;
let messageTimestamps: number[] = [];
let pendingMessages: PendingAIMessage[] = [];
let aiName = "KP";
let aiRoles: ChatRoleConfig[] = [{ id: "kp", name: "KP", wake_words: ["@KP"] }];
let socket: SocketLike | null = null;
let activeSuggestions: string[] | null = null;
// 恢复持久化的思考状态时，记录该请求是否为「开启剧本」。只有它才允许在
// 断线重连后带上 scenarioStart 重发，避免普通消息误触发开场。
let restoredScenarioStart = false;
const thinkingTimers = new Map<string, number>();
const THINKING_STORAGE_KEY = "trpg_ai_thinking";
// 其他玩家「正在输入」状态：key 为发送者标识，value 为显示名与超时定时器。
const typingUsers = new Map<string, { name: string; timer: number }>();
const TYPING_EMIT_INTERVAL_MS = 1800;
const TYPING_IDLE_TIMEOUT_MS = 4000;
let lastTypingEmitAt = 0;

const COMMAND_DEFINITIONS: CommandDefinition[] = [
    { name: "/help", usage: "/help", description: "列出聊天斜杠命令与用法" },
    { name: "/dice", usage: "/dice {骰式} [table]", description: "掷骰；加 table 本地召唤骰桌" },
    { name: "/check", usage: "/check {*玩家名} {*技能/属性名} {困难/极难} {调整值}", description: "属性或技能鉴定" },
    { name: "/sc", usage: "/sc {玩家名} {成功变化/失败变化} [no-madness] [reason {原因}]", description: "理智检定并结算 SAN（损失 ≥5 自动疯狂判定）" },
    { name: "/skill", usage: "/skill [玩家名] {技能名} [值|±N] [persist] [reason {原因}]", description: "查看或修改技能值；默认改自己，persist 写回持久卡" },
    { name: "/attr", usage: "/attr [玩家名] {属性} [值|±N] [persist] [reason {原因}]", description: "查看或修改基础属性（STR/DEX/CON/APP/POW/SIZ/EDU/INT/LUC）" },
    { name: "/item", usage: "/item [list|rm] [玩家名] {物品名} [qty N] [weapon] [persist]", description: "查看、添加或移除物品/武器" },
    { name: "/interlude", usage: "/interlude [status|request|start|settle|review|end] [--yes] [--credit=玩家:事件]", description: "幕间：提议 / 开始 / 结算 / 复盘 / 结束并归档（结束需 --yes）" },
    { name: "/record", usage: "/record {damage/san} {username} {int} {reason?}", description: "管理员记录房间角色伤害或状态损失" },
    { name: "/trigger", usage: "/trigger {触发器编号}", description: "触发场景触发器" },
    { name: "/roll", usage: "/roll", description: "完成当前等待中的玩家投掷" },
    { name: "/roll confirm", usage: "/roll confirm", description: "确认重投后的最终结果" },
    { name: "/roll force", usage: "/roll force", description: "管理员强制结算当前等待中的投掷" },
];

function getCurrentUsername(): string {
    const username = document.getElementById("userName")?.textContent?.trim();
    if (username && username !== "未登录") {
        return username;
    }
    return window.currentUser?.username || "用户";
}

function getCurrentUserId(): string | number | null {
    return window.currentUser?.user_id || null;
}

function getCurrentRoom(): Room | null {
    return window.currentRoom || null;
}

/** 点击聊天消息的头像时，在该头像旁弹出对应成员的资料卡（KP / 系统消息不弹） */
function bindChatAvatarCards(): void {
    document.addEventListener("click", (event) => {
        const target = event.target as HTMLElement | null;
        const avatar = target?.closest<HTMLElement>(".message-avatar");
        if (!avatar || !avatar.closest("#chatHistory")) return;
        const senderId = avatar.closest<HTMLElement>(".message")?.dataset.senderId;
        const room = getCurrentRoom();
        if (!senderId || !room) return;
        const member = (room.members || []).find((entry) => String(entry.user_id) === String(senderId));
        if (!member) return;
        AuthModule.openMemberProfileCard(room, member, avatar);
    });
}

function initChat(): void {
    const chatInput = document.getElementById("chatInput") as HTMLInputElement | null;
    const sendButton = document.getElementById("sendButton") as HTMLButtonElement | null;
    if (!chatInput || !sendButton) return;
    const activeChatInput = chatInput;
    const activeSendButton = sendButton;

    updateAIHint();
    initChatTargetSwitcher(activeChatInput);
    updateInputState(activeChatInput, activeSendButton);
    void loadAIRoles();
    initWebSocket();
    initCommandPalette(activeChatInput);
    initTypingIndicator(activeChatInput);
    window.TrpgDiceTable?.init();
    restoreThinkingState();
    bindChatAvatarCards();

    async function sendMessage(): Promise<void> {
        const forcedTargetRaw = activeChatInput.dataset.forceTarget;
        delete activeChatInput.dataset.forceTarget;
        const forcedTarget: ChatSendTarget | null = forcedTargetRaw === "kp" || forcedTargetRaw === "players"
            ? forcedTargetRaw
            : null;
        const rawMessage = activeChatInput.value.trim();
        if (!rawMessage) return;
        if (chatReadOnly) {
            showNotification("隐身查看时不能发送消息", "error");
            return;
        }
        if (!window.currentUser) {
            showNotification("请先登录后再发送消息", "error");
            showAuthModal?.();
            return;
        }
        if (!getCurrentRoom()) {
            showNotification("请先加入房间后再发送消息", "error");
            return;
        }
        const selfMember = getCurrentRoom()?.members?.find(
            (member) => String(member.user_id) === String(getCurrentUserId()),
        );
        if (selfMember?.control_mode === "ai") {
            showNotification("你的角色当前由 AI 托管，请先在成员列表收回控制权", "error");
            return;
        }

        const lockInput = document.getElementById("enableAIResponseLock") as HTMLInputElement | null;
        if (isAIThinking && lockInput?.checked) {
            showNotification("请等待 AI 回复完成后再发送消息", "error");
            return;
        }

        const rateLimitInput = document.getElementById("messageRateLimit") as HTMLInputElement | null;
        const rateLimit = Number.parseInt(rateLimitInput?.value || "0", 10) || 0;
        if (rateLimit > 0 && isRateLimited(rateLimit)) {
            showNotification(`消息发送过于频繁，请稍后再试（限制 ${rateLimit} 条/分钟）`, "error");
            return;
        }

        // 房间模式降级：无 AI 房间关闭剧本记录/触发器；无卡玩家只保留基础掷骰。
        const commandRoom = getCurrentRoom();
        const commandAiEnabled = isRoomAiTargetAvailable(commandRoom);
        const selfCardless = isCurrentUserCardless(commandRoom);
        const explicitRole = forcedTarget === "players" ? undefined : findRoleForMessage(rawMessage);
        const effectiveTarget: ChatSendTarget = forcedTarget
            ?? (explicitRole ? "kp" : (commandAiEnabled ? chatSendTarget : "players"));
        const matchedRole = effectiveTarget === "kp"
            ? (explicitRole || resolveDefaultKpRole())
            : undefined;
        const isAIMessage = Boolean(matchedRole) && !rawMessage.startsWith("/");
        // 发送给 KP 时顺手剥离习惯性手打的前导 @KP，保持气泡正文干净；若只打了 @KP 没写内容则保留原样。
        const message = explicitRole && !rawMessage.startsWith("/")
            ? stripLeadingWakeWord(rawMessage, explicitRole)
            : rawMessage;
        if (!message) {
            showNotification("请输入消息内容", "error");
            return;
        }
        const normalizedCommand = message.trim().toLowerCase();
        if (!commandAiEnabled && (normalizedCommand.startsWith("/trigger") || normalizedCommand.startsWith("/record"))) {
            activeChatInput.value = "";
            await sendVisibleMessage("player", message);
            showNotification("该房间未启用 AI KP，剧本记录与触发器不可用", "info");
            return;
        }
        if (selfCardless && (
            normalizedCommand.startsWith("/check")
            || normalizedCommand.startsWith("/sc")
            || normalizedCommand.startsWith("/item")
            || normalizedCommand.startsWith("/skill")
            || normalizedCommand.startsWith("/attr")
        )) {
            activeChatInput.value = "";
            await sendVisibleMessage("player", message);
            showNotification("当前账号未绑定角色卡，仅可使用基础掷骰（/dice）", "info");
            return;
        }

        if (normalizedCommand === "/help") {
            activeChatInput.value = "";
            await sendVisibleMessage("player", message);
            await sendVisibleMessage(
                "system",
                COMMAND_DEFINITIONS.map((command) => `${command.usage}\n　${command.description}`).join("\n")
            );
            return;
        }

        if (message.toLowerCase().startsWith("/record")) {
            activeChatInput.value = "";
            await sendVisibleMessage("player", message);
            const recordResult = await handleRecordCommand(message);
            await sendVisibleMessage("system", recordResult);
            return;
        }

        if (message.toLowerCase().startsWith("/trigger")) {
            activeChatInput.value = "";
            await sendVisibleMessage("player", message);
            const triggerResult = await handleTriggerCommand(message);
            if (triggerResult) {
                renderRoomMessage(triggerResult);
                broadcastMessage(triggerResult);
            }
            return;
        }

        // /dice ... table：前端本地投掷并在屏幕中央召唤骰桌，不经过 AI。
        const diceTableCommand = message.trim().match(/^\/dice(?:\s+([\s\S]*?))?\s+(?:--table|-t|table)\s*$/i);
        if (diceTableCommand) {
            // 省略表达式时由骰桌按房间规则集声明的骰型决定（5e 为 d20，CoC 为 d100）。
            const expression = (diceTableCommand[1] || "").trim();
            activeChatInput.value = "";
            await sendVisibleMessage("player", message);
            await window.TrpgDiceTable?.handleDiceTableCommand(expression);
            return;
        }

        // /roll、/roll force 与 /roll confirm：直接推进玩家投掷，不额外发送聊天消息。
        const lowerCommand = message.trim().toLowerCase();
        if (lowerCommand === "/roll" || lowerCommand === "/roll force" || lowerCommand === "/roll confirm") {
            activeChatInput.value = "";
            const mode = lowerCommand === "/roll force" ? "force" : lowerCommand === "/roll confirm" ? "confirm" : "roll";
            await window.TrpgDiceTable?.handleRollCommand(mode);
            return;
        }

        // /sc 与 /item 需要等待后端结算（含 SAN 落盘与留痕），因此统一按异步处理。
        const commandResult = (await window.toolManager?.handleCommand(message)) || null;
        activeChatInput.value = "";

        if (commandResult) {
            await sendVisibleMessage("player", message);
            const lowerMessage = message.toLowerCase();
            const commandType = lowerMessage.startsWith("/dice") || lowerMessage.startsWith("/check") || lowerMessage.startsWith("/sc") ? "dice" : "system";
            const interludePrompt = window.toolManager?.consumeInterludePrompt?.();
            window.setTimeout(() => {
                void sendVisibleMessage(commandType, commandResult);
            }, 300);
            if (interludePrompt) {
                // 与控制台入口复用同一实现，统一 AI KP / 只读 / 忙碌守卫。
                window.setTimeout(() => {
                    window.triggerInterludeKpOpening?.(interludePrompt);
                }, 300);
            }
            return;
        }

        const currentRoomForSend = getCurrentRoom();
        const aiReachable = isAIMessage
            && Boolean(matchedRole)
            && !currentRoomForSend?.archived
            && currentRoomForSend?.ai_kp_enabled !== false;
        const messageMetadata: Record<string, unknown> = currentRoomForSend?.ai_kp_enabled === false
            ? {}
            : {
                chat_target: aiReachable ? "kp" : "players",
                ...(aiReachable && matchedRole && matchedRole.id !== "kp" && matchedRole.name
                    ? { target_role: matchedRole.name }
                    : {}),
            };
        await sendVisibleMessage("player", message, messageMetadata);
        if (!isAIMessage || !matchedRole) return;

        if (currentRoomForSend?.archived) {
            showNotification("该房间已归档，AI 已关闭；仍可使用骰娘等房间工具", "info");
            return;
        }
        if (currentRoomForSend?.ai_kp_enabled === false) {
            showNotification("该房间未启用 AI KP，消息已发送给房间玩家；可使用 /check、/sc、/item 完成规则操作", "info");
            return;
        }

        pendingMessages.push({
            sender: getCurrentUsername(),
            content: message,
            role: matchedRole,
            time: new Date().toLocaleTimeString(),
        });

        if (isAIThinking) {
            showNotification("消息已加入队列，请等待 AI 回复完成后发送", "info");
            return;
        }

        await sendToAI(activeChatInput, activeSendButton);
    }

    activeSendButton.addEventListener("click", () => {
        void sendMessage();
    });
    activeChatInput.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.shiftKey) {
            event.preventDefault();
            void sendMessage();
            return;
        }
        // 输入框为空且命令提示板未展开时，按 Tab 一键在「发给 KP / 玩家群聊」之间切换。
        if (
            event.key === "Tab"
            && !event.shiftKey
            && !event.altKey
            && !event.ctrlKey
            && !event.metaKey
            && !activeChatInput.value.trim()
            && isRoomAiTargetAvailable(getCurrentRoom())
            && !chatReadOnly
        ) {
            const palette = document.getElementById("commandPalette");
            if (!palette || palette.style.display === "none") {
                event.preventDefault();
                toggleChatSendTarget(activeChatInput);
            }
        }
    });
}

function isRoomAiTargetAvailable(room: Room | null | undefined): boolean {
    return Boolean(room && room.ai_kp_enabled !== false && !room.archived);
}

function resolveDefaultKpRole(): ChatRoleConfig {
    return aiRoles.find((role) => role.id === "kp") || aiRoles[0] || { id: "kp", name: "KP", wake_words: ["@KP"] };
}

function stripLeadingWakeWord(message: string, role: ChatRoleConfig): string {
    const trimmed = message.trim();
    const wakeWords = [...(role.wake_words || [])].sort((a, b) => b.length - a.length);
    for (const wakeWord of wakeWords) {
        if (!wakeWord || !trimmed.startsWith(wakeWord)) continue;
        const remainder = trimmed.slice(wakeWord.length).trim();
        return remainder || trimmed;
    }
    return trimmed;
}

function readPersistedChatTarget(roomId: string | null | undefined): ChatSendTarget {
    if (!roomId) return "kp";
    try {
        const stored = window.localStorage.getItem(`${CHAT_TARGET_STORAGE_PREFIX}${roomId}`);
        if (stored === "players" || stored === "kp") return stored;
    } catch {
        // 隐私模式下存储不可用：回落默认发给 KP。
    }
    return "kp";
}

function writePersistedChatTarget(roomId: string | null | undefined, target: ChatSendTarget): void {
    if (!roomId) return;
    try {
        window.localStorage.setItem(`${CHAT_TARGET_STORAGE_PREFIX}${roomId}`, target);
    } catch {
        // 忽略存储限制
    }
}

function setChatSendTarget(target: ChatSendTarget, focusInput = false): void {
    const room = getCurrentRoom();
    if (!isRoomAiTargetAvailable(room)) {
        chatSendTarget = "players";
    } else {
        chatSendTarget = target;
        writePersistedChatTarget(room?.id, target);
    }
    syncChatTargetUi();
    if (focusInput) {
        const chatInput = document.getElementById("chatInput") as HTMLInputElement | null;
        chatInput?.focus();
    }
}

function toggleChatSendTarget(chatInput?: HTMLInputElement | null): void {
    if (!isRoomAiTargetAvailable(getCurrentRoom()) || chatReadOnly) return;
    const next: ChatSendTarget = chatSendTarget === "kp" ? "players" : "kp";
    setChatSendTarget(next, Boolean(chatInput));
}

function syncChatTargetUi(): void {
    const room = getCurrentRoom();
    const roomId = room?.id ? String(room.id) : null;
    const aiAvailable = isRoomAiTargetAvailable(room);

    if (roomId !== chatTargetRoomId) {
        chatTargetRoomId = roomId;
        chatSendTarget = aiAvailable ? readPersistedChatTarget(roomId) : "players";
    } else if (!aiAvailable) {
        chatSendTarget = "players";
    }

    const effectiveTarget: ChatSendTarget = aiAvailable ? chatSendTarget : "players";
    const composer = document.getElementById("chatComposer");
    const switcher = document.getElementById("chatTargetSwitch") as HTMLButtonElement | null;
    const switcherIcon = document.getElementById("chatTargetSwitchIcon");
    const switcherLabel = document.getElementById("chatTargetSwitchLabel");
    const chatInput = document.getElementById("chatInput") as HTMLInputElement | null;
    const sendButton = document.getElementById("sendButton") as HTMLButtonElement | null;
    const sendLabel = document.getElementById("sendButtonLabel");

    if (composer) composer.dataset.chatTarget = effectiveTarget;
    if (switcher) {
        const isKp = effectiveTarget === "kp";
        switcher.hidden = !aiAvailable;
        switcher.disabled = chatReadOnly || !aiAvailable;
        switcher.dataset.chatTarget = effectiveTarget;
        switcher.classList.toggle("is-kp", isKp);
        switcher.classList.toggle("is-players", !isKp);
        switcher.setAttribute("aria-pressed", isKp ? "true" : "false");
        switcher.setAttribute(
            "aria-label",
            isKp
                ? chatT("chat.target.kp_aria", `当前发给 ${aiName}，点击切换为发给玩家`, { name: aiName })
                : chatT("chat.target.players_aria", `当前发给玩家，点击切换为发给 ${aiName}`, { name: aiName }),
        );
        switcher.title = isKp
            ? chatT("chat.target.kp_title", `当前：发给 ${aiName}（点击切换为发给玩家，快捷键 Alt+K，输入框为空时也可按 Tab）`, { name: aiName })
            : chatT("chat.target.players_title", `当前：发给玩家（点击切换为发给 ${aiName}，快捷键 Alt+K，输入框为空时也可按 Tab）`, { name: aiName });
    }
    if (switcherIcon) {
        switcherIcon.className = effectiveTarget === "kp"
            ? "fa fa-magic chat-target-toggle-icon"
            : "fa fa-users chat-target-toggle-icon";
    }
    if (switcherLabel) {
        switcherLabel.textContent = effectiveTarget === "kp"
            ? chatT("chat.target.kp_label", `发给 ${aiName}`, { name: aiName })
            : chatT("chat.target.players_label", "发给玩家");
    }
    if (chatInput) {
        if (!room) {
            chatInput.placeholder = chatT("chat.placeholder.room_required", "加入房间后可发送消息");
            chatInput.dataset.i18nPlaceholder = "chat.placeholder.room_required";
        } else if (room.archived) {
            chatInput.placeholder = chatT("chat.placeholder.archived", "该房间已归档，AI 已关闭；仍可在玩家群聊或掷骰");
            chatInput.dataset.i18nPlaceholder = "chat.placeholder.archived";
        } else if (room.ai_kp_enabled === false) {
            chatInput.placeholder = chatT("chat.placeholder.no_ai", "无 AI KP 房间：消息仅发送给房间玩家，掷骰仍可用");
            chatInput.dataset.i18nPlaceholder = "chat.placeholder.no_ai";
        } else if (effectiveTarget === "kp") {
            chatInput.placeholder = chatT("chat.placeholder.to_kp", `向 ${aiName} 声明行动或提问…（Alt+K 切至玩家群聊）`, { name: aiName });
            delete chatInput.dataset.i18nPlaceholder;
        } else {
            chatInput.placeholder = chatT("chat.placeholder.to_players", `仅发给房间内其他玩家，不呼叫 AI（临时呼叫可打 @${aiName}，Alt+K 切回）`, { name: aiName });
            delete chatInput.dataset.i18nPlaceholder;
        }
    }
    if (sendButton) {
        sendButton.dataset.chatTarget = effectiveTarget;
        sendButton.title = aiAvailable
            ? (effectiveTarget === "kp"
                ? chatT("chat.send.to_kp_title", `发送给 ${aiName} 并推进剧情`, { name: aiName })
                : chatT("chat.send.to_players_title", "仅发送给房间内玩家（不触发 AI）"))
            : chatT("chat.send.default_title", "发送消息");
    }
    if (sendLabel) {
        if (!aiAvailable) {
            sendLabel.textContent = chatT("chat.action.send", "发送");
        } else {
            sendLabel.textContent = effectiveTarget === "kp"
                ? chatT("chat.target.kp_label", `发给 ${aiName}`, { name: aiName })
                : chatT("chat.target.players_label", "发给玩家");
        }
    }
}

let chatTargetSwitcherBound = false;

function initChatTargetSwitcher(chatInput: HTMLInputElement): void {
    const switcher = document.getElementById("chatTargetSwitch") as HTMLButtonElement | null;
    if (switcher && switcher.dataset.chatTargetBound !== "1") {
        switcher.dataset.chatTargetBound = "1";
        switcher.addEventListener("click", () => {
            if (switcher.disabled) return;
            toggleChatSendTarget(chatInput);
        });
    }
    if (!chatTargetSwitcherBound) {
        chatTargetSwitcherBound = true;
        window.addEventListener("keydown", (event) => {
            if (!event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
            if (event.key.toLowerCase() !== "k") return;
            if (!isRoomAiTargetAvailable(getCurrentRoom()) || chatReadOnly) return;
            // 仅在首页聊天页或聊天输入框可见时生效，避免干扰其它页签。
            if (chatInput.offsetParent === null) return;
            event.preventDefault();
            toggleChatSendTarget(chatInput);
        });
    }
    window.syncChatTargetUi = syncChatTargetUi;
    syncChatTargetUi();
}

function isRateLimited(rateLimit: number): boolean {
    const now = Date.now();
    messageTimestamps = messageTimestamps.filter((timestamp) => now - timestamp < 60000);
    if (messageTimestamps.length >= rateLimit) return true;
    messageTimestamps.push(now);
    return false;
}

/** 当前账号在本房间是否没有绑定角色卡（无卡玩家只保留基础掷骰）。 */
function isCurrentUserCardless(room: Room | null | undefined): boolean {
    if (!room || !window.currentUser) return false;
    const members = Array.isArray(room.members) ? room.members : [];
    const member = members.find((item) => String(item.user_id) === String(window.currentUser?.user_id));
    return member ? !member.character_card : false;
}

/** 战斗消息的结构化数值链：攻击式 → vs AC/DC → 命中/豁免 → 伤害 → HP。 */
interface CombatChain {
    version?: number;
    kind?: string;
    attacker?: string;
    target?: string;
    weapon?: string;
    spell?: string;
    expression?: string;
    roll?: number | null;
    rolls?: number[];
    modifier?: number | null;
    total?: number | null;
    compare?: { label?: string; value?: number | null };
    hit?: boolean;
    critical?: boolean;
    outcome?: string;
    damage_roll?: string | null;
    damage?: number | null;
    damage_raw?: number | null;
    damage_type?: string | null;
    hp_before?: number | null;
    hp_after?: number | null;
    hp_delta?: number | null;
    notes?: string[];
    save_ability?: string;
    dc?: number | null;
    save_total?: number | null;
    success?: boolean;
    auto_fail?: boolean;
}

/** 取消息里的数值链；旧消息没有该字段（或字段残缺）时返回 null，绝不抛错。 */
function combatChainOf(metadata: Record<string, unknown> | undefined): CombatChain | null {
    const raw = metadata?.combat_log;
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
    const chain = raw as CombatChain;
    if (chain.roll === undefined && chain.total === undefined) return null;
    return chain;
}

/** 战斗轮工具消息：带数值链的作为单卡进聊天，其余（旧消息/纯状态）仍只走战斗面板。 */
function isCombatPanelMessage(message: ChatMessage): boolean {
    const metadata = message.metadata as Record<string, unknown> | undefined;
    const checkType = typeof metadata?.check_type === "string" ? metadata.check_type : "";
    if (!checkType.startsWith("combat")) return false;
    return combatChainOf(metadata) === null;
}

function combatChainVerdict(chain: CombatChain): { text: string; tone: string } {
    if (chain.kind === "save") {
        if (chain.auto_fail) return { text: "豁免自动失败", tone: "miss" };
        return chain.success
            ? { text: "豁免成功", tone: "save-ok" }
            : { text: "豁免失败", tone: "save-fail" };
    }
    if (chain.critical) return { text: "暴击", tone: "crit" };
    return chain.hit ? { text: "命中", tone: "hit" } : { text: "未命中", tone: "miss" };
}

/** 数值链 → 卡片 HTML；命中/豁免失败才继续画伤害与 HP 段（否则链就止于此）。 */
function renderCombatChainCard(chain: CombatChain): string {
    const escape = (value: unknown): string => chatEscapeHtml(String(value ?? ""));
    const compareLabel = String(chain.compare?.label || (chain.kind === "save" ? "DC" : "AC"));
    const compareValue = chain.compare?.value;
    const expression = String(chain.expression || "d20");
    const faces = Array.isArray(chain.rolls) && chain.rolls.length ? chain.rolls : chain.roll !== undefined && chain.roll !== null ? [chain.roll] : [];
    const rollPart = faces.length ? `[${faces.join(", ")}]` : "";
    const modifier = typeof chain.modifier === "number" ? chain.modifier : null;
    let totalText = "";
    if (typeof chain.roll === "number" || faces.length) {
        totalText = `${rollPart}`;
        if (modifier !== null) totalText += ` ${modifier >= 0 ? "+" : "-"} ${Math.abs(modifier)}`;
        if (typeof chain.total === "number") totalText += ` = ${chain.total}`;
    } else if (typeof chain.total === "number") {
        totalText = String(chain.total);
    }
    const verdict = combatChainVerdict(chain);
    const steps: string[] = [];
    steps.push(
        `<li class="combat-chain-step" data-step="roll">`
        + `<span class="combat-chain-label">${escape(expression)}</span>`
        + `<span class="combat-chain-value">${escape(totalText)}`
        + (typeof compareValue === "number" ? `<em>vs ${escape(compareLabel)} ${compareValue}</em>` : "")
        + `</span></li>`,
    );
    steps.push(
        `<li class="combat-chain-step" data-step="verdict">`
        + `<span class="combat-chain-label">判定</span>`
        + `<span class="combat-chain-value">${escape(verdict.text)}</span></li>`,
    );
    // 链式收束：没命中 / 豁免成功且无伤害时，伤害与 HP 段不出现。
    const landed = chain.hit === true || (typeof chain.damage === "number" && chain.damage > 0);
    if (landed && (typeof chain.damage === "number" || chain.damage_roll)) {
        const amount = typeof chain.damage === "number" ? chain.damage : "";
        const detail = chain.damage_roll ? `（${chain.damage_roll}）` : "";
        const typeText = chain.damage_type ? ` ${chain.damage_type}` : "";
        steps.push(
            `<li class="combat-chain-step" data-step="damage">`
            + `<span class="combat-chain-label">伤害</span>`
            + `<span class="combat-chain-value">${escape(`${amount}${typeText}`)}${escape(detail)}</span></li>`,
        );
    }
    if (typeof chain.hp_before === "number" && typeof chain.hp_after === "number") {
        const delta = typeof chain.hp_delta === "number" ? chain.hp_delta : chain.hp_after - chain.hp_before;
        steps.push(
            `<li class="combat-chain-step" data-step="hp">`
            + `<span class="combat-chain-label">HP</span>`
            + `<span class="combat-chain-value">${chain.hp_before} → ${chain.hp_after}`
            + `<em>${delta > 0 ? "+" : ""}${delta}</em></span></li>`,
        );
    }
    const actor = String(chain.attacker || "");
    const target = String(chain.target || "");
    const action = String(chain.spell || chain.weapon || "");
    const route = [actor, action, target].filter((part) => part).join(actor && target ? " → " : " ");
    const notes = Array.isArray(chain.notes) ? chain.notes.filter((note) => String(note || "").trim()) : [];
    return `<div class="combat-chain-card" data-kind="${escape(chain.kind || "attack")}" data-outcome="${escape(chain.outcome || "")}">`
        + `<div class="combat-chain-head">`
        + `<span class="combat-chain-route">${escape(route)}</span>`
        + `<span class="combat-chain-badge is-${escape(verdict.tone)}">${escape(verdict.text)}</span>`
        + `</div>`
        + `<ol class="combat-chain-steps">${steps.join("")}</ol>`
        + (notes.length ? `<div class="combat-chain-notes">${notes.map(escape).join(" · ")}</div>` : "")
        + `</div>`;
}

/**
 * 把数值链挂到消息下方（作为兄弟节点）。
 *
 * 骰桌动画会把原消息 `.dice-message-consumed` 隐藏并接管数字，所以卡片不能
 * 塞进消息体内，否则会被一起藏掉。插在消息之后即可：先看骰桌过程，再看
 * 数值链结论；纯文本档位下则是「叙事 + 卡」。
 */
function attachCombatChain(messageElement: HTMLElement, message: ChatMessage): void {
    const metadata = (message.metadata || {}) as Record<string, unknown>;
    const chain = combatChainOf(metadata);
    if (!chain) return;
    const host = document.getElementById("chatHistory");
    if (!host) return;
    const key = message.id === undefined || message.id === null ? "" : String(message.id);
    if (key) {
        const existing = Array.from(host.querySelectorAll<HTMLElement>(".combat-chain-card[data-message-id]"))
            .some((card) => card.dataset.messageId === key);
        if (existing) return;
    }
    const card = document.createElement("div");
    card.innerHTML = renderCombatChainCard(chain);
    const root = card.firstElementChild as HTMLElement | null;
    if (!root) return;
    if (key) root.dataset.messageId = key;
    messageElement.insertAdjacentElement("afterend", root);
}

/** §6.6「问问 KP」：把玩家的问题与道具 id 一起送进既有 KP 对话链路。 */
async function askAboutProp(propId: string, question: string): Promise<void> {
    const content = String(question || "").trim();
    const id = String(propId || "").trim();
    const chatInput = document.getElementById("chatInput") as HTMLInputElement | null;
    const sendButton = document.getElementById("sendButton") as HTMLButtonElement | null;
    if (!content || !id || !chatInput || !sendButton) return;
    if (chatReadOnly) {
        showNotification("隐身查看时不能发送消息", "error");
        return;
    }
    if (!window.currentUser) {
        showNotification("请先登录后再发送消息", "error");
        return;
    }
    if (!getCurrentRoom()) {
        showNotification("请先加入房间后再发送消息", "error");
        return;
    }
    const role = aiRoles.find((entry) => entry.id === "kp") || { id: "kp", name: "KP" };
    pendingMessages.push({
        sender: getCurrentUsername(),
        content,
        role,
        time: new Date().toLocaleTimeString(),
        propId: id,
    });
    if (isAIThinking) {
        showNotification("消息已加入队列，请等待 AI 回复完成后发送", "info");
        return;
    }
    await sendToAI(chatInput, sendButton, { propId: id });
}

async function sendToAI(chatInput: HTMLInputElement, sendButton: HTMLButtonElement, options: SendAIOptions = {}): Promise<void> {
    if (pendingMessages.length === 0) return;
    const requestMessages = pendingMessages.slice();
    const propId = options.propId || requestMessages.find((message) => message.propId)?.propId || "";
    // 带 prop_id 的答复只包含提问者可见（可能被脱敏）的道具内容，
    // 不能落库/广播给全房，否则等于把定向内容公开（B2）。
    const isPropQuestion = Boolean(propId);

    isAIThinking = true;
    // 用户刚发起与 KP 的交互，顺手解锁语音自动播放，确保首条 KP 回复直接出声。
    window.TrpgVoice?.unlock?.();
    updateInputState(chatInput, sendButton);

    const aiRequestId = `ai-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    const thinkingMessageId = aiRequestId;
    const startTime = Date.now();
    const role = pendingMessages[0]?.role || aiRoles[0] || { id: "kp", name: "KP" };
    addThinkingMessage(thinkingMessageId, role.name || "KP", startTime);
    updateThinkingStage(aiRequestId, "正在准备上下文", "preparing");
    persistThinkingState({ id: thinkingMessageId, roomId: getCurrentRoom()?.id || null, roleName: role.name || "KP", roleId: role.id || "kp", content: pendingMessages.map((message) => message.content).join("\n"), startedAt: startTime, scenarioStart: options.scenarioStart === true });
    broadcastAIThinkingStart(aiRequestId, role.name || "KP", startTime);

    try {
        const shouldSendRoleId = (role.id && role.id !== "kp") || canManageCurrentRoom();
        const { response, data } = await TrpgApi.requestWithResponse<ChatApiResponse>("/api/chat", {
            method: "POST",
            body: {
                content: requestMessages.map((message) => message.content).join("\n"),
                messages: requestMessages,
                ...(shouldSendRoleId ? { role_id: role.id || "kp" } : {}),
                user_id: getCurrentUserId(),
                room_id: getCurrentRoom()?.id || null,
                ai_request_id: aiRequestId,
                scenario_start: options.scenarioStart === true,
                // 世界意志：跳过剧本保护与战斗判定的直执行请求（后端会再次校验权限）。
                world_override: options.worldOverride === true || requestMessages.some((message) => message.worldOverride === true),
                // 个人沉浸偏好：后端在站点允许范围内再次 clamp，房间仍可收紧。
                immersive_personal: window.TrpgImmersive?.getPersonalPreferences?.() || undefined,
                prop_id: propId || undefined,
            },
        });
        if (!response.ok) {
            throw new Error(data.message || chatT("chat.error.api", "API 请求失败: {status}", { status: response.status }));
        }

        const processingTime = Math.round((Date.now() - startTime) / 1000);
        const tokenCount = data.token_count ?? null;
        const messageContent = data.content || data.error || chatT("chat.error.unknown", "AI 回复失败: 未知错误");

        pendingMessages = pendingMessages.slice(requestMessages.length);
        const toolMessages = data.tool_messages || [];
        const directMessages = data.direct_messages
            || (data.direct_message ? [data.direct_message] : []);
        // 系统发布的盒装开场读白必须在 KP 承接回复之前展示并落库，
        // 其余直接消息（触发器线索/附件等）保持在 KP 叙事之后展示。
        const preDirectMessages = directMessages.filter(
            (msg) => (msg?.metadata as Record<string, unknown> | undefined)?.message_kind === "opening",
        );
        const postDirectMessages = directMessages.filter(
            (msg) => (msg?.metadata as Record<string, unknown> | undefined)?.message_kind !== "opening",
        );
        for (const openingMsg of preDirectMessages) {
            const persistedOpening = await persistDirectRoomMessage(openingMsg);
            if (persistedOpening) {
                renderRoomMessage(persistedOpening);
                broadcastMessage(persistedOpening);
            }
        }
        // 战斗轮的检定与伤害明细只进战斗面板与战斗日志，不再作为聊天消息刷屏。
        for (const toolMessage of toolMessages) {
            if (isCombatPanelMessage(toolMessage)) continue;
            const visibleMessage = await persistToolMessageWithTimeout(toolMessage);
            if (visibleMessage) {
                renderRoomMessage(visibleMessage);
                broadcastMessage(visibleMessage);
            }
        }
        if (preDirectMessages.length > 0 || toolMessages.length > 0) {
            moveThinkingMessageToEnd(thinkingMessageId);
        }
        replaceThinkingMessage(thinkingMessageId, messageContent, processingTime, tokenCount, data.cache_hit_rate ?? null, data.knowledge_usage);
        broadcastAIThinkingEnd(aiRequestId);
        clearPersistedThinkingState(aiRequestId);

        const persisted = isPropQuestion
            ? null
            : await persistRoomMessage("kp", messageContent, {
                processingTime,
                tokenCount,
                roleId: role.id,
                aiRequestId,
                senderName: role.name || "KP",
                promptTokens: data.prompt_tokens,
                completionTokens: data.completion_tokens,
                cachedTokens: data.cached_tokens,
                cacheHitRate: data.cache_hit_rate,
                cacheKey: data.cache_key,
                knowledgeUsage: data.knowledge_usage,
                // 配音片段随消息 metadata 持久化，历史回看也能单条重播。
                ...(data.voice ? { voice: data.voice, voice_segments: data.voice.segments } : {}),
            });
        let voiceHandled = false;
        if (persisted) {
            persisted.sender_name = role.name || "KP";
            broadcastMessage(persisted);
            // 发起端不渲染自己的广播消息，这里把语音按钮挂到已替换的思考消息并触发自动播放。
            const voiceElement = document.querySelector<HTMLElement>(
                `#chatHistory .message[data-ai-request-id="${String(aiRequestId)}"]`
            ) || document.querySelector<HTMLElement>(
                `#chatHistory .message[data-id="${String(persisted.id)}"]`
            );
            if (voiceElement && data.voice) {
                window.TrpgVoice?.attachMessageButton(
                    voiceElement,
                    { id: persisted.id, metadata: { voice: data.voice } },
                    true,
                );
                voiceHandled = true;
            }
            // 发起端不渲染自己的广播消息，评价按钮要按落库后的消息 id 补挂到这条气泡上。
            const feedbackElement = voiceElement
                || document.querySelector<HTMLElement>(`#chatHistory .message[data-id="${String(persisted.id)}"]`);
            attachMessageFeedbackBar(feedbackElement, { ...persisted, type: "kp" });
        }
        if (!voiceHandled && data.voice) {
            // 道具问答等不落库消息或 DOM 兜底路径：仍自动朗读 KP 回复。
            const fallbackElement = document.querySelector<HTMLElement>(
                `#chatHistory .message[data-ai-request-id="${String(aiRequestId)}"]`
            );
            if (fallbackElement) {
                window.TrpgVoice?.attachMessageButton(
                    fallbackElement,
                    { id: persisted?.id || aiRequestId, metadata: { voice: data.voice } },
                    true,
                );
            } else {
                window.TrpgVoice?.playPayload(data.voice, { messageId: persisted?.id || aiRequestId });
            }
        }

        // Action suggestions returned by the KP tool are transient UI state: the
        // requesting player may click one to auto-send it, everyone else in the
        // room sees the same buttons read-only. Never persisted as a message.
        if (data.suggestions && data.suggestions.length > 0) {
            showActionSuggestions(data.suggestions, data.suggestions_owner ?? null);
            broadcastActionSuggestions(data.suggestions, data.suggestions_owner ?? null);
        } else {
            clearActionSuggestions(true);
        }

        if (options.scenarioStart && data.scenario_started_at) {
            const room = getCurrentRoom();
            if (room) room.scenario_started_at = data.scenario_started_at;
            const startButton = document.getElementById("startScenario") as HTMLButtonElement | null;
            if (startButton) startButton.hidden = true;
        }

        if (data.ending_reached) {
            const room = getCurrentRoom();
            if (room) {
                room.completed_at = room.completed_at || new Date().toISOString();
                room.archived = room.archived === true;
                window.refreshRoomArchiveUi?.();
            }
            if (!room?.archived) {
                showNotification("剧本已到达结局，房主/管理员可点击“归档房间”进行归档", "success");
            }
        }

        for (const directMessage of postDirectMessages) {
            const persistedDirectMessage = await persistDirectRoomMessage(directMessage);
            if (persistedDirectMessage) {
                renderRoomMessage(persistedDirectMessage);
                broadcastMessage(persistedDirectMessage);
            }
        }

        // KP 回合结束后，让所有 AI 托管角色按顺序补一次行动；AI 行动不会反过来触发 KP，
        // 因此不会形成自动循环。单个角色失败只影响该角色。
        void triggerAiControlledTeammates();

    } catch (error) {
        const processingTime = Math.round((Date.now() - startTime) / 1000);
        replaceThinkingMessage(thinkingMessageId, chatT("chat.error.reply", "AI 回复失败: {detail}", { detail: chatErrorMessage(error) }), processingTime, null);
        broadcastAIThinkingEnd(aiRequestId);
        clearPersistedThinkingState(aiRequestId);
        pendingMessages = [];
    } finally {
        isAIThinking = false;
        updateInputState(chatInput, sendButton);
        if (pendingMessages.length > 0) {
            void sendToAI(chatInput, sendButton);
        }
    }
}

let aiTeammateTurnsRunning = false;

/**
 * 在真人推进 KP 回合后，让房间内 AI 托管/AI 玩家依次行动。
 * 后端按成员加锁并去重，多个客户端同时触发时只有一次会真正执行。
 */
async function triggerAiControlledTeammates(): Promise<void> {
    const room = getCurrentRoom();
    if (!room || room.invisible_view || room.archived || aiTeammateTurnsRunning) return;
    const controlled = (room.members || []).filter(
        (member) => member.status !== "removed" && member.is_active !== false && member.control_mode === "ai",
    );
    if (controlled.length === 0) return;
    aiTeammateTurnsRunning = true;
    try {
        for (const member of controlled) {
            const latest = getCurrentRoom();
            if (!latest || latest.archived) return;
            const current = (latest.members || []).find(
                (item) => String(item.user_id) === String(member.user_id),
            );
            if (!current || current.control_mode !== "ai" || current.status === "removed") continue;
            try {
                await TrpgApi.post(
                    `/api/rooms/${latest.id}/members/${encodeURIComponent(String(member.user_id))}/ai-act`,
                    {},
                );
            } catch (error) {
                console.warn("AI 托管行动失败", member.user_id, error);
            }
        }
    } finally {
        aiTeammateTurnsRunning = false;
    }
}

/**
 * 世界意志直执行：把一句话作为玩家消息发出，并让本次 AI 请求携带 world_override 标记。
 * 后端会再次校验权限，然后跳过剧本开场门控与输出护栏，并要求 KP 用世界观叙事圆场。
 */
async function sendWorldOverrideMessage(text: string): Promise<void> {
    const chatInput = document.getElementById("chatInput") as HTMLInputElement | null;
    const sendButton = document.getElementById("sendButton") as HTMLButtonElement | null;
    if (!chatInput || !sendButton) return;
    const message = text.trim();
    if (!message) {
        showNotification("请先用一句话描述要直接达成的结果", "error");
        return;
    }
    if (chatReadOnly) {
        showNotification("隐身查看时不能发送消息", "error");
        return;
    }
    if (!window.currentUser) {
        showNotification("请先登录后再使用世界意志", "error");
        showAuthModal?.();
        return;
    }
    const room = getCurrentRoom();
    if (!room) {
        showNotification("请先加入房间后再使用世界意志", "error");
        return;
    }
    if (room.archived) {
        showNotification("该房间已归档，无法使用世界意志", "info");
        return;
    }
    const lockInput = document.getElementById("enableAIResponseLock") as HTMLInputElement | null;
    if (isAIThinking && lockInput?.checked) {
        showNotification("请等待 AI 回复完成后再使用世界意志", "error");
        return;
    }
    const role = aiRoles.find((item) => item.id === "kp") || aiRoles[0] || { id: "kp", name: "KP" };
    await sendVisibleMessage("player", message);
    pendingMessages.push({
        sender: getCurrentUsername(),
        content: message,
        role,
        time: new Date().toLocaleTimeString(),
        worldOverride: true,
    });
    if (isAIThinking) {
        showNotification("世界意志指令已加入队列，请等待 AI 回复完成后发送", "info");
        return;
    }
    await sendToAI(chatInput, sendButton, { worldOverride: true });
}

/**
 * 幕间开场：控制台命令与聊天命令共用同一个触发入口。
 *
 * 只把提示词塞进现有聊天主链路，不复制 AI 调用逻辑。AI 不可用或房间未启用
 * AI KP 时仅提示，幕间状态已经落盘，不会因为没有开场白而卡住。
 */
async function runInterludeOpening(prompt: string): Promise<void> {
    const text = (prompt || "").trim();
    if (!text) return;
    const room = getCurrentRoom();
    if (!room || room.archived) return;
    if (room.ai_kp_enabled === false) {
        showNotification("房间未启用 AI KP，幕间已进入；可直接在聊天中继续复盘", "info");
        return;
    }
    if (chatReadOnly) {
        showNotification("隐身查看时不会触发 AI 点评", "info");
        return;
    }
    const chatInput = document.getElementById("chatInput") as HTMLInputElement | null;
    const sendButton = document.getElementById("sendButton") as HTMLButtonElement | null;
    if (!chatInput || !sendButton) return;
    const kpRole = aiRoles.find((role) => role.id === "kp") || aiRoles[0] || { id: "kp", name: "KP" };
    pendingMessages.push({
        sender: getCurrentUsername(),
        content: text,
        role: kpRole,
        time: new Date().toLocaleTimeString(),
    });
    if (isAIThinking) {
        showNotification("幕间点评已加入队列，将在当前回复完成后发送", "info");
        return;
    }
    try {
        await sendToAI(chatInput, sendButton);
    } catch {
        showNotification("幕间点评生成失败，房间仍处于幕间，可直接在聊天中继续复盘", "error");
    }
}
window.triggerInterludeKpOpening = (prompt: string): void => {
    void runInterludeOpening(prompt);
};

async function startScenario(): Promise<void> {
    const room = getCurrentRoom();
    if (!room || room.invisible_view) {
        showNotification("请先进入可操作的房间", "error");
        return;
    }
    if (!canManageCurrentRoom()) {
        showNotification("只有房主或房间管理员可以开启剧本", "error");
        return;
    }
    if (room.scenario_started_at) return;
    if (isAIThinking || pendingMessages.length > 0) {
        showNotification("请等待当前 AI 回复完成后再开启剧本", "info");
        return;
    }

    const chatInput = document.getElementById("chatInput") as HTMLInputElement | null;
    const sendButton = document.getElementById("sendButton") as HTMLButtonElement | null;
    const startButton = document.getElementById("startScenario") as HTMLButtonElement | null;
    if (!chatInput || !sendButton) return;

    const role = aiRoles.find((item) => item.id === "kp") || aiRoles[0] || { id: "kp", name: "KP" };
    pendingMessages.push({
        sender: "系统",
        content: "@KP 开启当前房间剧本",
        role,
        time: new Date().toLocaleTimeString(),
    });
    if (startButton) startButton.disabled = true;
    window.TrpgThemeFx?.emit("scene_transition");
    await sendToAI(chatInput, sendButton, { scenarioStart: true });
    if (startButton && !room.scenario_started_at) startButton.disabled = false;
}

function updateInputState(chatInput: HTMLInputElement, sendButton: HTMLButtonElement): void {
    const lockInput = document.getElementById("enableAIResponseLock") as HTMLInputElement | null;
    const locked = isAIThinking && Boolean(lockInput?.checked);
    chatInput.disabled = chatReadOnly || locked;
    sendButton.disabled = chatReadOnly || locked;
    syncChatTargetUi();
}

function setChatReadOnly(readOnly: boolean): void {
    chatReadOnly = readOnly;
    const chatInput = document.getElementById("chatInput") as HTMLInputElement | null;
    const sendButton = document.getElementById("sendButton") as HTMLButtonElement | null;
    if (chatInput && sendButton) updateInputState(chatInput, sendButton);
}

function isCurrentUserAdmin(): boolean {
    return ["ADMIN", "OWNER"].includes(window.currentUser?.role || "");
}

function canManageCurrentRoom(): boolean {
    if (isCurrentUserAdmin()) return true;
    const room = getCurrentRoom();
    if (!room) return false;
    if (String(room.creator_id ?? room.owner_id ?? "") === String(getCurrentUserId() ?? "")) return true;
    const member = room.members?.find((item) => String(item.user_id) === String(getCurrentUserId() ?? ""));
    return member?.room_role === "owner" || member?.room_role === "admin";
}

async function handleTriggerCommand(command: string): Promise<ChatMessage | null> {
    if (!canManageCurrentRoom()) {
        showNotification("只有房主或房间管理员可以触发场景内容", "error");
        return null;
    }

    const room = getCurrentRoom();
    if (!room?.id) {
        showNotification("请先进入房间", "error");
        return null;
    }

    const parts = command.trim().split(/\s+/);
    const triggerId = Number.parseInt(parts[1] || "", 10);
    if (!Number.isInteger(triggerId) || triggerId < 1 || parts[1] !== String(triggerId)) {
        showNotification("用法：/trigger {正整数触发器编号}", "error");
        return null;
    }

    try {
        const response = await TrpgApi.post<ApiResponse<ChatMessage>>(`/api/rooms/${encodeURIComponent(room.id)}/triggers`, {
            trigger_id: triggerId,
        });
        if (!response.success || !response.data) {
            showNotification(response.error || response.message || "触发器执行失败", "error");
            return null;
        }
        return response.data;
    } catch (error) {
        showNotification(`触发器执行失败：${chatErrorMessage(error)}`, "error");
        return null;
    }
}

async function handleRecordCommand(command: string): Promise<string> {
    if (!isCurrentUserAdmin()) {
        return "只有管理员可以使用 /record 命令";
    }
    const currentRoom = getCurrentRoom();
    if (!currentRoom?.name) {
        return "请先进入房间后再使用 /record 命令";
    }
    const parts = command.trim().split(/\s+/);
    const type = (parts[1] || "").toLowerCase();
    const username = parts[2] || "";
    const valueText = parts[3] || "";
    const validationError = validateRecordCommandParts(type, username, valueText);
    if (validationError) return validationError;
    const value = Number.parseInt(valueText, 10);
    const reason = parts.slice(4).join(" ") || "未知";

    const result = await window.recordCharacterChange?.({
        roomName: currentRoom.name,
        username,
        type,
        value,
        reason,
    });
    if (!result) return "记录失败";
    return `已记录 ${username} ${type} ${value}，原因：${reason}`;
}

function validateRecordCommandParts(type: string, username: string, valueText: string): string | null {
    if (type !== "damage" && type !== "san") {
        return "第 1 个参数必须是 {damage/san}";
    }
    if (!username) {
        return "第 2 个参数必须是 {username}";
    }
    if (!/^[1-9]\d*$/.test(valueText)) {
        return "第 3 个参数必须是正整数 {int}";
    }
    return null;
}

const COMMAND_KIND_LABELS: Record<string, string> = {
    command: "命令",
    subcommand: "子命令",
    member: "玩家",
    skill: "技能",
    attribute: "属性",
    item: "物品",
    weapon: "武器",
    flag: "开关",
    value: "数值",
    difficulty: "难度",
    dice: "骰式",
};

const MAX_COMMAND_SUGGESTIONS = 12;

function initCommandPalette(chatInput: HTMLInputElement): void {
    if (document.getElementById("commandPalette")) return;
    const palette = document.createElement("div");
    palette.id = "commandPalette";
    palette.className = "command-palette";
    palette.style.display = "none";
    document.body.appendChild(palette);

    let items: CommandSuggestion[] = [];
    let activeIndex = 0;

    // 固定在输入框正上方：用 fixed 定位避免被聊天气泡容器裁剪，也不挡住输入框。
    const positionPalette = (): void => {
        const rect = chatInput.getBoundingClientRect();
        const available = Math.max(window.innerWidth - rect.left - 8, 160);
        palette.style.left = `${rect.left}px`;
        palette.style.width = `${Math.min(Math.max(rect.width, 220), available)}px`;
        palette.style.bottom = `${Math.max(window.innerHeight - rect.top + 8, 8)}px`;
    };

    const hide = (): void => {
        palette.style.display = "none";
        items = [];
        activeIndex = 0;
    };

    const commit = (index: number): void => {
        const selected = items[index];
        if (!selected) return;
        chatInput.value = applyCommandSuggestion(chatInput.value, selected);
        chatInput.focus();
        refresh();
    };

    const render = (): void => {
        palette.textContent = "";
        items.forEach((item, index) => {
            const button = document.createElement("button");
            button.type = "button";
            button.className = `command-palette-item${index === activeIndex ? " is-active" : ""}`;
            button.dataset.index = String(index);

            const value = document.createElement("strong");
            value.className = "command-palette-item-value";
            value.textContent = item.value;
            button.appendChild(value);

            if (item.description) {
                const description = document.createElement("span");
                description.className = "command-palette-item-desc";
                description.textContent = item.description;
                button.appendChild(description);
            }
            if (item.kind) {
                const kind = document.createElement("span");
                kind.className = "command-palette-item-kind";
                kind.textContent = COMMAND_KIND_LABELS[item.kind] || item.kind;
                button.appendChild(kind);
            }

            button.addEventListener("mousedown", (event) => {
                event.preventDefault();
                commit(index);
            });
            button.addEventListener("mouseenter", () => {
                if (activeIndex === index) return;
                activeIndex = index;
                render();
            });
            palette.appendChild(button);
        });
        palette.style.display = items.length ? "block" : "none";
    };

    const refresh = (): void => {
        const next = buildCommandSuggestions(chatInput.value);
        items = next.slice(0, MAX_COMMAND_SUGGESTIONS);
        activeIndex = 0;
        if (!items.length) {
            hide();
            return;
        }
        positionPalette();
        render();
    };

    chatInput.addEventListener("input", refresh);
    chatInput.addEventListener("focus", refresh);
    window.addEventListener("resize", () => {
        if (palette.style.display !== "none") positionPalette();
    });
    chatInput.addEventListener("blur", () => {
        window.setTimeout(hide, 120);
    });
    chatInput.addEventListener("keydown", (event) => {
        if (palette.style.display === "none" || !items.length) return;
        if (event.key === "ArrowDown") {
            event.preventDefault();
            event.stopPropagation();
            activeIndex = (activeIndex + 1) % items.length;
            render();
            palette.scrollTop = activeIndex * 38;
        } else if (event.key === "ArrowUp") {
            event.preventDefault();
            event.stopPropagation();
            activeIndex = (activeIndex - 1 + items.length) % items.length;
            render();
            palette.scrollTop = activeIndex * 38;
        } else if (event.key === "Tab") {
            event.preventDefault();
            event.stopPropagation();
            commit(activeIndex);
        } else if (event.key === "Escape") {
            event.preventDefault();
            hide();
        } else if (event.key === "Enter") {
            // 回车照常发送消息，只收起提示层，不改变发送行为。
            hide();
        }
    });
}

/** 第一格列命令；后面的格子按当前命令与已填参数给出该位置可填的值。 */
function buildCommandSuggestions(input: string): CommandSuggestion[] {
    const value = input.trimStart();
    if (!value.startsWith("/")) return [];
    if (!/\s/.test(value)) {
        const typed = value.toLowerCase();
        return COMMAND_DEFINITIONS
            .filter((command) => command.name.startsWith(typed))
            .map((command) => ({
                value: command.name,
                description: command.description,
                kind: "command" as const,
            }));
    }
    return window.TrpgCommandSuggestions?.getSuggestions(value) || [];
}

/** 用候选替换当前格的已输入内容，并留一个空格方便继续输入。 */
function applyCommandSuggestion(input: string, suggestion: CommandSuggestion): string {
    if (/\s$/.test(input)) return `${input}${suggestion.value} `;
    if (!input.trim()) return `${suggestion.value} `;
    return `${input.replace(/\S+$/, suggestion.value)} `;
}

async function sendVisibleMessage(
    type: string,
    content: string,
    metadata: Record<string, unknown> = {},
): Promise<ChatMessage | null> {
    const room = getCurrentRoom();
    if (room) {
        if (room.invisible_view) return null;
        const message = await persistRoomMessage(type, content, metadata);
        if (message) {
            renderRoomMessage(message);
            broadcastMessage(message);
        }
        return message;
    }

    const sender = type === "player" ? getCurrentUsername() : defaultSenderName(type);
    addMessage(type, sender, content);
    broadcastMessage({
        type,
        sender_name: sender,
        content,
        // 头像留空：由各客户端按发送者名称统一渲染文字头像，避免把生成的 data URI 写进消息记录。
        avatar: "",
    });
    return null;
}

/** /dice ... table 本地投掷后写入房间历史，刷新或重连时按 metadata 静态还原骰桌。 */
async function persistLocalDiceMessage(content: string, metadata: Record<string, unknown>): Promise<ChatMessage | null> {
    const room = getCurrentRoom();
    if (!room || room.invisible_view) return null;
    try {
        const message = await persistRoomMessage("dice", content, metadata);
        if (message) {
            renderRoomMessage(message, false);
            broadcastMessage(message);
        }
        return message;
    } catch (error) {
        console.warn("保存本地骰子记录失败", error);
        return null;
    }
}

async function persistDirectRoomMessage(message: ChatMessage): Promise<ChatMessage | null> {
    const attachments = (message.metadata as Record<string, unknown> | undefined)?.attachments;
    if (!message.content && !(Array.isArray(attachments) && attachments.length > 0)) return null;
    const room = getCurrentRoom();
    if (!room) return message;
    if (room.invisible_view) return null;
    const response = await TrpgApi.post<ApiResponse<ChatMessage>>(`/api/rooms/${room.id}/messages`, {
        type: message.type || "trigger",
        content: message.content,
        sender_name: message.sender_name || message.sender || "触发器",
        avatar: message.avatar,
        metadata: message.metadata || {},
    });
    if (!response.success) throw new Error(response.message || "保存直接消息失败");
    return response.data || null;
}

/** 工具消息落库是旁路：接口卡住时不能让 KP 气泡一直停在「正在整理回复」。 */
const TOOL_MESSAGE_PERSIST_TIMEOUT_MS = 15000;

function persistToolMessageWithTimeout(message: ChatMessage): Promise<ChatMessage | null> {
    return Promise.race([
        persistDirectRoomMessage(message).catch((error) => {
            console.warn("保存工具消息失败", error);
            return null;
        }),
        new Promise<null>((resolve) => window.setTimeout(() => {
            console.warn("保存工具消息超时，跳过落地", message.type);
            resolve(null);
        }, TOOL_MESSAGE_PERSIST_TIMEOUT_MS)),
    ]);
}

async function persistRoomMessage(type: string, content: string, metadata: Record<string, unknown> = {}): Promise<ChatMessage | null> {
    const room = getCurrentRoom();
    if (!room || room.invisible_view) return null;

    const payload: ChatMessage = {
        type,
        content,
        metadata,
    };
    const senderName = typeof metadata.senderName === "string" ? metadata.senderName : null;
    if (senderName) payload.sender_name = senderName;

    const data = await TrpgApi.post<ApiResponse<ChatMessage>>(`/api/rooms/${room.id}/messages`, payload);
    if (!data.success) throw new Error(data.message || "保存房间消息失败");
    return data.data || null;
}

function updateAIHint(): void {
    const aiHint = document.getElementById("aiHint");
    if (aiHint) aiHint.textContent = `@${aiName}`;
    syncChatTargetUi();
}

async function loadAIRoles(): Promise<void> {
    try {
        const response = await TrpgApi.get<ApiResponse<{ roles: ChatRoleConfig[] }>>("/api/config/roles");
        if (response.success && response.data?.roles?.length) {
            aiRoles = response.data.roles;
            aiName = aiRoles[0]?.name || "KP";
            updateAIHint();
        }
    } catch (error) {
        console.warn("加载 AI 角色配置失败，使用默认 KP 角色:", error);
    }
}

function findRoleForMessage(message: string): ChatRoleConfig | undefined {
    const trimmedMessage = message.trim();
    return aiRoles.find((role) => (role.wake_words || []).some((wakeWord) => trimmedMessage.startsWith(wakeWord)));
}

// 消息正文的净化策略：保留 Markdown 排版、图片与视频预览需要的标签，
// 其余可承载脚本的标签一律剔除，所有 on* 事件属性由净化库默认拦截。
// 说明：净化只作用于「显示」，消息原文仍原样入库并原样送入 AI，
// 因此不会改变提示词注入的判定，也不会影响 KP 的正常输出。
const CHAT_SANITIZE_CONFIG: Record<string, unknown> = {
    FORBID_TAGS: ["script", "style", "iframe", "object", "embed", "base", "meta", "link"],
    ADD_ATTR: ["controls", "preload", "poster", "playsinline", "target", "rel", "loading", "download", ...LATEX_SANITIZE_ATTRS],
};

// 历史消息批量铺入时，逐条滚动/查重会把渲染退化成 O(n²) 并触发 n 次强制重排。
// 批量期间只做 DOM 插入，收尾统一滚动一次。
let chatBatchRendering = 0;
let markdownFallbackWarned = false;

function renderMarkdown(content: string, allowLatex = false): string {
    const parser = window.marked;
    const purifier = window.DOMPurify;
    if (!parser || !purifier) {
        // 渲染或净化组件不可用时降级为纯文本：宁可丢掉排版，也不放行未经净化的 HTML。
        if (!markdownFallbackWarned) {
            markdownFallbackWarned = true;
            console.warn("Markdown 渲染或净化组件未就绪，消息以纯文本显示");
        }
        return chatEscapeHtml(content);
    }
    try {
        parser.setOptions({ breaks: true, gfm: true, headerIds: false, mangle: false });
        // 先占位再解析：Markdown 不会改写 formulas 里的 *、_、反斜杠与换行。
        const prepared = allowLatex ? protectLatex(content) : content;
        return purifier.sanitize(parser.parse(prepared), CHAT_SANITIZE_CONFIG);
    } catch (error) {
        console.error("Markdown 渲染失败:", error);
        return chatEscapeHtml(content);
    }
}

/**
 * 触发器附件渲染：metadata.attachments 来自引擎的 TriggerSpec。
 * richtext 直接并入正文；图片/视频/音频/文件按类型生成媒体卡片。
 * 所有文本与属性都先转义，再由 renderMarkdown 的 DOMPurify 统一净化。
 */
function renderTriggerAttachments(attachments: unknown): string {
    if (!Array.isArray(attachments) || attachments.length === 0) return "";
    const parts: string[] = [];
    attachments.forEach((raw) => {
        if (!raw || typeof raw !== "object") return;
        const attachment = raw as Record<string, unknown>;
        const kind = String(attachment.kind || "file").toLowerCase();
        const body = typeof attachment.body === "string" ? attachment.body.trim() : "";
        if (kind === "richtext") {
            if (body) parts.push(body);
            return;
        }
        const url = typeof attachment.url === "string" ? attachment.url.trim() : "";
        if (!url) return;
        const alt = String(attachment.alt || attachment.caption || "附件");
        if (kind === "image") {
            parts.push(`<img class="chat-media-thumb trigger-attachment-image" src="${chatEscapeHtml(url)}" alt="${chatEscapeHtml(alt)}" loading="lazy" decoding="async">`);
            return;
        }
        if (kind === "video") {
            const poster = typeof attachment.poster_url === "string" && attachment.poster_url
                ? ` poster="${chatEscapeHtml(attachment.poster_url)}"`
                : "";
            parts.push(`<video class="trigger-attachment-video" src="${chatEscapeHtml(url)}" controls preload="metadata" playsinline${poster}></video>`);
            return;
        }
        if (kind === "audio") {
            parts.push(`<audio class="trigger-attachment-audio" src="${chatEscapeHtml(url)}" controls preload="metadata"></audio>`);
            return;
        }
        parts.push(`<a class="trigger-attachment-file" href="${chatEscapeHtml(url)}" target="_blank" rel="noopener" download>${chatEscapeHtml(alt)}</a>`);
    });
    return parts.length > 0 ? `\n\n${parts.join("\n\n")}` : "";
}

// 头像解析：优先用消息自带头像；玩家消息若属于当前登录用户，沿用导航栏头像，
// 其余情况一律回退为「发送者名称首字」文字头像，项目已不再有内置默认头像图。
function getAvatarSrc(type: string, message: ChatMessage | null, sender: string): string {
    if (message?.avatar) return message.avatar;
    if (type === "player" && sender === getCurrentUsername()) {
        const currentSrc = document.querySelector<HTMLImageElement>(".user-avatar img")?.src;
        if (currentSrc) return currentSrc;
    }
    return TrpgAvatar.avatarTextDataUri(sender);
}

function defaultSenderName(type: string): string {
    switch (type) {
        case "kp": return "KP";
        case "gm": return "GM";
        case "dice": return "骰娘";
        case "system": return "系统";
        default: return getCurrentUsername();
    }
}

function getMessageClass(type: string): string {
    switch (type) {
        case "player": return "player-message";
        case "kp": return "kp-message";
        // GM 手动叙事块沿用 KP 的叙事视觉，但不参与配音/逐字揭示。
        case "gm": return "kp-message";
        case "dice": return "dice-message";
        case "system": return "other-message";
        case "other": return "other-message";
        default: return "other-message";
    }
}

const CHAT_VIDEO_EXTENSIONS = new Set(["mp4", "webm", "ogg", "ogv", "mov", "m4v", "mkv"]);
const CHAT_IMAGE_EXTENSIONS = new Set(["png", "jpg", "jpeg", "gif", "webp", "bmp", "svg", "avif"]);

/** 根据 URL 后缀判断媒体类型，用于把聊天里的图片/视频渲染成缩略图或内嵌播放器。 */
function chatMediaKind(url: string): "video" | "image" | null {
    const clean = (url || "").split(/[?#]/)[0]?.toLowerCase() ?? "";
    const extension = clean.includes(".") ? clean.slice(clean.lastIndexOf(".") + 1) : "";
    if (CHAT_VIDEO_EXTENSIONS.has(extension)) return "video";
    if (CHAT_IMAGE_EXTENSIONS.has(extension)) return "image";
    return null;
}

interface ChatMediaItem {
    url: string;
    kind: "image" | "video";
    alt: string;
}

let chatMediaLightbox: HTMLElement | null = null;
let chatMediaLightboxItems: ChatMediaItem[] = [];
let chatMediaLightboxIndex = 0;
let chatMediaLightboxScale = 1;

/** 媒体加载失败时的占位，避免聊天区出现空白或浏览器破图标（§8.1.7）。 */
function showMediaFallback(element: HTMLElement, label: string): void {
    const fallback = document.createElement("div");
    fallback.className = "chat-media-fallback";
    const icon = document.createElement("i");
    icon.className = "fa fa-image";
    icon.setAttribute("aria-hidden", "true");
    const text = document.createElement("span");
    text.textContent = `媒体加载失败：${label}`;
    fallback.append(icon, text);
    if (element.parentElement) element.replaceWith(fallback);
}

/** 网页内媒体预览浮层：图片/视频都在当前页面内放大显示，支持同消息切换与缩放。 */
function ensureChatMediaLightbox(): HTMLElement {
    if (chatMediaLightbox && document.body.contains(chatMediaLightbox)) return chatMediaLightbox;
    const overlay = document.createElement("div");
    overlay.className = "chat-media-lightbox";
    overlay.hidden = true;
    overlay.innerHTML = `<button type="button" class="chat-media-lightbox-close" aria-label="关闭预览">&times;</button>`
        + `<button type="button" class="chat-media-lightbox-nav prev" aria-label="上一个">&#8249;</button>`
        + `<button type="button" class="chat-media-lightbox-nav next" aria-label="下一个">&#8250;</button>`
        + `<div class="chat-media-lightbox-tools" hidden>`
        + `<button type="button" data-action="zoom-out" aria-label="缩小">&minus;</button>`
        + `<button type="button" data-action="zoom-in" aria-label="放大">+</button>`
        + `</div>`
        + `<div class="chat-media-lightbox-body"></div>`
        + `<div class="chat-media-lightbox-caption"></div>`;
    overlay.addEventListener("click", (event) => {
        const target = event.target as HTMLElement | null;
        if (!target) return;
        if (event.target === overlay || target.classList.contains("chat-media-lightbox-close")) {
            closeChatMediaLightbox();
            return;
        }
        if (target.closest(".chat-media-lightbox-nav.prev")) {
            stepChatMediaLightbox(-1);
            return;
        }
        if (target.closest(".chat-media-lightbox-nav.next")) {
            stepChatMediaLightbox(1);
            return;
        }
        const action = target.closest<HTMLElement>("[data-action]")?.dataset.action;
        if (action === "zoom-in") zoomChatMediaLightbox(0.25);
        if (action === "zoom-out") zoomChatMediaLightbox(-0.25);
    });
    document.addEventListener("keydown", (event) => {
        if (overlay.hidden) return;
        if (event.key === "Escape") {
            closeChatMediaLightbox();
            return;
        }
        if (event.key === "ArrowLeft") {
            stepChatMediaLightbox(-1);
            return;
        }
        if (event.key === "ArrowRight") {
            stepChatMediaLightbox(1);
            return;
        }
        if (event.key === "+" || event.key === "=") zoomChatMediaLightbox(0.25);
        if (event.key === "-") zoomChatMediaLightbox(-0.25);
    });
    document.body.appendChild(overlay);
    chatMediaLightbox = overlay;
    return overlay;
}

function renderChatMediaLightbox(index: number): void {
    const overlay = chatMediaLightbox;
    const item = chatMediaLightboxItems[index];
    if (!overlay || !item) return;
    chatMediaLightboxIndex = index;
    chatMediaLightboxScale = 1;
    const body = overlay.querySelector<HTMLElement>(".chat-media-lightbox-body");
    if (!body) return;
    body.innerHTML = "";
    if (item.kind === "video") {
        const video = document.createElement("video");
        video.src = item.url;
        video.controls = true;
        video.autoplay = true;
        video.playsInline = true;
        video.className = "chat-media-lightbox-video";
        video.addEventListener("error", () => showMediaFallback(video, item.alt || "视频"), { once: true });
        body.appendChild(video);
    } else {
        const image = document.createElement("img");
        image.src = item.url;
        image.alt = item.alt || "图片预览";
        image.className = "chat-media-lightbox-image";
        image.style.transform = "scale(1)";
        image.addEventListener("error", () => showMediaFallback(image, item.alt || "图片"), { once: true });
        body.appendChild(image);
    }
    const multiple = chatMediaLightboxItems.length > 1;
    overlay.querySelectorAll<HTMLElement>(".chat-media-lightbox-nav").forEach((nav) => {
        nav.hidden = !multiple;
    });
    const tools = overlay.querySelector<HTMLElement>(".chat-media-lightbox-tools");
    if (tools) tools.hidden = item.kind !== "image";
    const caption = overlay.querySelector<HTMLElement>(".chat-media-lightbox-caption");
    if (caption) {
        caption.textContent = multiple
            ? `${index + 1} / ${chatMediaLightboxItems.length}${item.alt ? ` · ${item.alt}` : ""}`
            : item.alt || "";
    }
}

function openChatMediaLightbox(url: string, kind: "video" | "image", items?: ChatMediaItem[], index?: number): void {
    if (!url) return;
    const list = items && items.length > 0 ? items : [{ url, kind, alt: "" }];
    const found = typeof index === "number" ? index : list.findIndex((entry) => entry.url === url);
    const start = Math.max(0, Math.min(found < 0 ? 0 : found, list.length - 1));
    chatMediaLightboxItems = list;
    const overlay = ensureChatMediaLightbox();
    renderChatMediaLightbox(start);
    overlay.hidden = false;
    document.body.classList.add("chat-media-lightbox-open");
}

function stepChatMediaLightbox(delta: number): void {
    if (chatMediaLightboxItems.length < 2) return;
    const total = chatMediaLightboxItems.length;
    renderChatMediaLightbox((chatMediaLightboxIndex + delta + total) % total);
}

function zoomChatMediaLightbox(delta: number): void {
    const image = chatMediaLightbox?.querySelector<HTMLImageElement>(".chat-media-lightbox-image");
    if (!image) return;
    chatMediaLightboxScale = Math.min(4, Math.max(0.5, chatMediaLightboxScale + delta));
    image.style.transform = `scale(${chatMediaLightboxScale})`;
}

function closeChatMediaLightbox(): void {
    const overlay = chatMediaLightbox;
    if (!overlay) return;
    const body = overlay.querySelector<HTMLElement>(".chat-media-lightbox-body");
    if (body) body.innerHTML = "";
    overlay.hidden = true;
    chatMediaLightboxItems = [];
    chatMediaLightboxIndex = 0;
    document.body.classList.remove("chat-media-lightbox-open");
}

/** 收集同一条消息内的媒体，供灯箱左右切换。 */
function collectChatMedia(container: HTMLElement): ChatMediaItem[] {
    const items: ChatMediaItem[] = [];
    container.querySelectorAll<HTMLImageElement>("img.chat-media-thumb").forEach((image) => {
        const url = image.currentSrc || image.src;
        if (url) items.push({ url, kind: "image", alt: image.alt || "" });
    });
    container.querySelectorAll<HTMLVideoElement>("video").forEach((video) => {
        const url = video.currentSrc || video.src || video.querySelector("source")?.src || "";
        if (url) items.push({ url, kind: "video", alt: "" });
    });
    return items;
}

function openMediaFromContainer(container: HTMLElement, url: string, kind: "image" | "video"): void {
    const items = collectChatMedia(container);
    const index = items.findIndex((entry) => entry.url === url);
    openChatMediaLightbox(url, kind, items, index >= 0 ? index : 0);
}

/** 后处理消息 HTML：图片显示为缩略图、视频链接替换为内嵌播放器，并统一绑定放大预览。 */
function enhanceMessageMedia(container: HTMLElement): void {
    container.querySelectorAll<HTMLImageElement>("img").forEach((image) => {
        image.classList.add("chat-media-thumb");
        image.loading = "lazy";
        image.decoding = "async";
        if (image.dataset.mediaBound === "1") return;
        image.dataset.mediaBound = "1";
        image.addEventListener("error", () => showMediaFallback(image, image.alt || "图片"), { once: true });
        image.addEventListener("click", () => {
            const url = image.currentSrc || image.src;
            if (url) openMediaFromContainer(container, url, "image");
        });
    });

    container.querySelectorAll<HTMLVideoElement>("video").forEach((video) => {
        if (video.dataset.mediaBound === "1") return;
        video.dataset.mediaBound = "1";
        video.addEventListener("error", () => showMediaFallback(video, "视频"), { once: true });
        video.addEventListener("dblclick", () => {
            const url = video.currentSrc || video.src;
            if (url) openMediaFromContainer(container, url, "video");
        });
    });

    container.querySelectorAll<HTMLAnchorElement>("a[href]").forEach((anchor) => {
        const href = anchor.getAttribute("href") || "";
        if (chatMediaKind(href) !== "video" || anchor.dataset.mediaBound === "1") return;
        anchor.dataset.mediaBound = "1";
        const wrapper = document.createElement("div");
        wrapper.className = "chat-media-video";
        const video = document.createElement("video");
        video.src = href;
        video.controls = true;
        video.preload = "metadata";
        video.playsInline = true;
        video.className = "chat-media-video-player";
        video.dataset.mediaBound = "1";
        video.addEventListener("error", () => showMediaFallback(video, "视频"), { once: true });
        video.addEventListener("dblclick", () => openMediaFromContainer(container, href, "video"));
        const expand = document.createElement("button");
        expand.type = "button";
        expand.className = "chat-media-video-expand";
        expand.title = "放大播放";
        expand.setAttribute("aria-label", "放大播放");
        expand.textContent = "放大";
        expand.addEventListener("click", (event) => {
            event.preventDefault();
            event.stopPropagation();
            openMediaFromContainer(container, href, "video");
        });
        wrapper.appendChild(video);
        wrapper.appendChild(expand);
        anchor.replaceWith(wrapper);
    });
}

function addMessage(
    type: string,
    sender: string,
    content: string,
    messageId: string | number | null = null,
    isThinking = false,
    processingTime: number | null = null,
    tokenCount: number | null = null,
    cacheHitRate: number | null = null,
    message: ChatMessage | null = null,
    senderBadgeHtml = "",
): string | number {
    const resolvedMessageId = messageId || Date.now();
    const chatHistory = document.getElementById("chatHistory");
    if (!chatHistory) return resolvedMessageId;

    hideWelcomeText();
    let messageClass = getMessageClass(type);
    if (isThinking) messageClass += " thinking";

    const messageDiv = document.createElement("div");
    messageDiv.className = `message ${messageClass}`;
    messageDiv.setAttribute("data-id", String(resolvedMessageId));
    messageDiv.setAttribute("data-message-type", type);
    if (message?.sender_id !== undefined && message.sender_id !== null) {
        messageDiv.setAttribute("data-sender-id", String(message.sender_id));
    }
    if (message?.avatar) messageDiv.setAttribute("data-avatar", message.avatar);

    const displayTime = message?.time || message?.timestamp || new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    // 老数据的 content 可能缺失或不是字符串，未知消息类型一律按纯文本兜底。
    const safeContent = typeof content === "string" ? content : String(content ?? "");
    const renderedContent = isThinking ? renderThinkingContent(safeContent) : renderMarkdown(safeContent, isLatexEnabledFor(type));
    const avatarSrc = getAvatarSrc(type, message, sender);

    messageDiv.innerHTML = window.TrpgTemplates.render("chat-message", {
        avatarSrc,
        sender,
        senderBadgeHtml,
        displayTime,
        contentHtml: renderedContent,
        processingHtml: renderProcessingTime(type, processingTime, tokenCount, cacheHitRate),
        knowledgeHtml: type === "kp" ? renderKnowledgeUsage(message?.metadata?.knowledgeUsage as KnowledgeUsage | undefined) : "",
    });
    const renderedContentElement = messageDiv.querySelector<HTMLElement>(".message-content");
    if (renderedContentElement) {
        decorateLatex(renderedContentElement);
        enhanceMessageMedia(renderedContentElement);
    }
    chatHistory.appendChild(messageDiv);
    if (chatBatchRendering === 0) chatHistory.scrollTop = chatHistory.scrollHeight;
    return resolvedMessageId;
}

function renderProcessingTime(type: string, processingTime: number | null, tokenCount: number | null, cacheHitRate: number | null = null): string {
    if (processingTime === null || type !== "kp") return "";
    return window.TrpgTemplates.render("chat-processing-time", { text: processingTimeText(processingTime, tokenCount, cacheHitRate) });
}

function addThinkingMessage(messageId: string | number, roleName = "KP", startedAt = Date.now()): void {
    addMessage("kp", roleName, "AI 正在思考中...", messageId, true, 0);
    const messageElement = document.querySelector<HTMLElement>(`.message[data-id="${String(messageId)}"]`);
    if (messageElement) {
        messageElement.setAttribute("data-ai-request-id", String(messageId));
        messageElement.setAttribute("data-started-at", String(startedAt));
    }
    startThinkingElapsedTimer(String(messageId), startedAt);
}

function renderKnowledgeUsage(usage?: KnowledgeUsage): string {
    if (!usage) return "";
    const parts: string[] = [];
    if (usage.ruleset.called) parts.push(`规则书 ${usage.ruleset.chunks} 段`);
    else parts.push("规则书未调用");
    if (usage.scenario.chunks > 0) parts.push(`剧本 ${usage.scenario.chunks} 段`);
    if (!usage.used && !usage.ruleset.called) parts.splice(0, parts.length, "本次未调用知识库");
    if (usage.cached) parts.push("缓存结果");
    const citations = usage.ruleset.citations || [];
    return window.TrpgTemplates.render("chat-knowledge-usage", {
        text: `知识库：${parts.join(" · ")}`,
        title: citations.length > 0 ? `规则书来源：${citations.join("；")}` : "显示本次回复实际检索的知识库用量",
    });
}

// ---- 单条 KP 回复的评价（太长 / 太短 / 跑题 / 正好）----------------------------
// 这是「给这条回复」打分的纠偏信号：不参与骰子、规则或角色卡结算，也不评价任何
// 具体的人。只有 KP 的叙事回复会挂这排按钮，检定结果（骰点消息）、系统消息、
// 玩家消息都不出现。服务端单独存 feedback.json，同一玩家对同一条回复只有一个评价。
const MESSAGE_FEEDBACK_LABELS = ["too_long", "too_short", "off_script", "just_right"] as const;
type MessageFeedbackLabel = (typeof MESSAGE_FEEDBACK_LABELS)[number];

interface MessageFeedbackView {
    message_id: string;
    label: string;
    counts: Record<string, number>;
}

// 历史回看时一屏可能有几十上百条 KP 回复：并发拉取评价会瞬间打满连接，
// 这里用一个小队列把请求限到 3 条并发，且不影响渲染。
const FEEDBACK_FETCH_CONCURRENCY = 3;
let feedbackFetchActive = 0;
const feedbackFetchPending: Array<() => void> = [];

function scheduleFeedbackFetch(task: () => Promise<void>): void {
    const start = (): void => {
        feedbackFetchActive += 1;
        void task().finally(() => {
            feedbackFetchActive = Math.max(0, feedbackFetchActive - 1);
            feedbackFetchPending.shift()?.();
        });
    };
    if (feedbackFetchActive < FEEDBACK_FETCH_CONCURRENCY) start();
    else feedbackFetchPending.push(start);
}

function feedbackLabelText(label: MessageFeedbackLabel): string {
    const fallback: Record<MessageFeedbackLabel, string> = {
        too_long: "太长",
        too_short: "太短",
        off_script: "跑题",
        just_right: "正好",
    };
    return chatT(`chat.feedback.${label}`, fallback[label]);
}

function normalizeFeedbackCounts(view: MessageFeedbackView | null | undefined): Record<string, number> {
    const counts: Record<string, number> = {};
    for (const label of MESSAGE_FEEDBACK_LABELS) {
        const value = Number(view?.counts?.[label] ?? 0);
        counts[label] = Number.isFinite(value) && value > 0 ? Math.trunc(value) : 0;
    }
    return counts;
}

/** 服务端/历史数据里的 label 收敛成已知标签，其它一律当作「我没评过」。 */
function normalizeFeedbackLabel(value: unknown): MessageFeedbackLabel | "" {
    const label = String(value ?? "").trim().toLowerCase();
    return (MESSAGE_FEEDBACK_LABELS as readonly string[]).includes(label)
        ? (label as MessageFeedbackLabel)
        : "";
}

/** 收起状态下最热门的标签（并列时按 FEEDBACK_LABELS 顺序取第一个），没人评过返回 null。 */
function leadingFeedbackLabel(counts: Record<string, number>): { label: MessageFeedbackLabel; count: number } | null {
    let picked: MessageFeedbackLabel | null = null;
    let pickedCount = 0;
    for (const label of MESSAGE_FEEDBACK_LABELS) {
        const count = counts[label] ?? 0;
        if (count > pickedCount) {
            picked = label;
            pickedCount = count;
        }
    }
    return picked ? { label: picked, count: pickedCount } : null;
}

/** 展开后的 4 个标签按钮：只同步高亮与计数，不重建 DOM（避免打断点击）。 */
function renderFeedbackButtons(options: HTMLElement, view: MessageFeedbackView): void {
    const counts = normalizeFeedbackCounts(view);
    options.querySelectorAll<HTMLButtonElement>("button[data-feedback-label]").forEach((button) => {
        const label = button.dataset.feedbackLabel as MessageFeedbackLabel;
        const active = view.label === label;
        const text = feedbackLabelText(label);
        const count = counts[label] ?? 0;
        button.textContent = text;
        button.classList.toggle("is-active", active);
        button.setAttribute("aria-pressed", active ? "true" : "false");
        button.title = count > 0
            ? chatT("chat.feedback.count", "{label}：{count} 人", { label: text, count })
            : text;
    });
}

/** 只在 KP 的叙事回复上挂评价按钮；返回是否真的挂上了。 */
function attachMessageFeedbackBar(messageElement: HTMLElement | null, message: ChatMessage | null): void {
    if (!messageElement || messageElement.dataset.feedbackBound === "1") return;
    const messageId = String(message?.id ?? "");
    if (!messageId || String(message?.type ?? "") !== "kp") return;
    const room = getCurrentRoom();
    if (!room || !room.id || room.invisible_view || chatReadOnly) return;
    const roomId = room.id;
    const container = messageElement.querySelector<HTMLElement>(".message-content-container");
    if (!container) return;
    messageElement.dataset.feedbackBound = "1";

    let view: MessageFeedbackView = { message_id: messageId, label: "", counts: {} };
    // 用户已经点过按钮就不要再让在途的 GET 覆盖本地判断（避免高亮闪回）。
    let touched = false;

    const bar = document.createElement("div");
    bar.className = "message-feedback";
    bar.setAttribute("role", "group");
    bar.setAttribute("aria-label", chatT("chat.feedback.title", "这条回复怎么样？"));

    // 默认只露一个「评价」触发按钮：4 个标签收在下面，点触发器或悬停才展开，
    // 避免每条 KP 回复都铺一排按钮把对话挤散。
    const trigger = document.createElement("button");
    trigger.type = "button";
    trigger.className = "message-feedback-trigger";
    trigger.setAttribute("aria-expanded", "false");
    const triggerText = document.createElement("span");
    triggerText.className = "message-feedback-trigger-text";
    triggerText.textContent = chatT("chat.feedback.trigger", "评价");
    const badge = document.createElement("span");
    badge.className = "message-feedback-badge";
    badge.hidden = true;
    trigger.append(triggerText, badge);

    const options = document.createElement("div");
    options.className = "message-feedback-options";
    options.id = `message-feedback-options-${messageId}`;
    options.hidden = true;
    trigger.setAttribute("aria-controls", options.id);
    for (const label of MESSAGE_FEEDBACK_LABELS) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "message-feedback-button";
        button.dataset.feedbackLabel = label;
        button.setAttribute("aria-pressed", "false");
        button.textContent = feedbackLabelText(label);
        button.addEventListener("click", () => void submitFeedback(label));
        options.appendChild(button);
    }
    bar.append(trigger, options);
    (container.querySelector(".message-meta") || container).appendChild(bar);

    // pinned = 由点击触发按钮显式打开：此时鼠标移开不自动收起；
    // 悬停展开属于临时状态，鼠标离开即收回。
    let expanded = false;
    let pinned = false;
    // 指针是否还在评价条上：Safari 点击按钮不给焦点，focusout 早早收起会把点击吞掉。
    let pointerInside = false;

    function setExpanded(next: boolean): void {
        expanded = next;
        bar.classList.toggle("is-expanded", next);
        options.hidden = !next;
        trigger.setAttribute("aria-expanded", next ? "true" : "false");
    }

    function syncTriggerChrome(mine: MessageFeedbackLabel | ""): void {
        const expandHint = chatT("chat.feedback.expand_hint", "展开评价选项");
        const collapseHint = chatT("chat.feedback.collapse_hint", "收起评价选项");
        trigger.setAttribute("aria-label", expanded ? collapseHint : expandHint);
        trigger.title = !expanded && mine
            ? chatT("chat.feedback.mine", "我的评价：{label}", { label: feedbackLabelText(mine) })
            : (expanded ? collapseHint : expandHint);
    }

    trigger.addEventListener("click", () => {
        // 已经「点开钉住」时再点才收起；否则这一下只是钉住刚被悬停/触摸展开的状态。
        // （移动端 tap 会先补一个 mouseenter，照搬 !expanded 取反会让第一次点击白点。）
        pinned = !pinned;
        setExpanded(pinned);
        syncTriggerChrome(normalizeFeedbackLabel(view.label));
    });
    bar.addEventListener("mouseenter", () => {
        pointerInside = true;
        if (expanded) return;
        setExpanded(true);
        syncTriggerChrome(normalizeFeedbackLabel(view.label));
    });
    bar.addEventListener("mouseleave", () => {
        pointerInside = false;
        if (pinned || !expanded) return;
        setExpanded(false);
        syncTriggerChrome(normalizeFeedbackLabel(view.label));
    });
    // 键盘：Tab 进标签按钮时保持展开（点触发器自身不算，否则会和 click 互相打架）。
    bar.addEventListener("focusin", (event) => {
        const target = event.target as Node | null;
        if (target && trigger.contains(target)) return;
        if (expanded) return;
        setExpanded(true);
        syncTriggerChrome(normalizeFeedbackLabel(view.label));
    });
    bar.addEventListener("focusout", (event) => {
        const next = (event as FocusEvent).relatedTarget as Node | null;
        if (next && bar.contains(next)) return;
        if (pointerInside || pinned || !expanded) return;
        setExpanded(false);
        syncTriggerChrome(normalizeFeedbackLabel(view.label));
    });

    const render = (): void => {
        renderFeedbackButtons(options, view);
        const mine = normalizeFeedbackLabel(view.label);
        // 收起时的摘要：自己的选择优先，否则显示最热门的聚合数字（「太长 2」）。
        if (mine) {
            badge.textContent = chatT("chat.feedback.badge_mine", "· {label}", { label: feedbackLabelText(mine) });
            badge.hidden = false;
        } else {
            const leading = leadingFeedbackLabel(normalizeFeedbackCounts(view));
            badge.textContent = leading
                ? chatT("chat.feedback.badge_others", "{label} {count}", {
                    label: feedbackLabelText(leading.label),
                    count: leading.count,
                })
                : "";
            badge.hidden = !leading;
        }
        badge.title = badge.hidden ? "" : badge.textContent || "";
        syncTriggerChrome(mine);
    };

    // 点一下即提交：先乐观改高亮，失败回滚并提示；再点同一个 = 取消这次评价。
    async function submitFeedback(label: MessageFeedbackLabel): Promise<void> {
        touched = true;
        const previous = view;
        const nextLabel = previous.label === label ? "" : label;
        const counts = normalizeFeedbackCounts(previous);
        if (previous.label) counts[previous.label] = Math.max(0, (counts[previous.label] ?? 0) - 1);
        if (nextLabel) counts[nextLabel] = (counts[nextLabel] ?? 0) + 1;
        view = { message_id: messageId, label: nextLabel, counts };
        // 选完立即收起，只留「· 太长」这样的小徽标；想改再悬停 / 点触发器展开。
        pinned = false;
        setExpanded(false);
        if (options.contains(document.activeElement)) trigger.focus();
        render();
        bar.classList.add("is-pending");
        try {
            const response = await TrpgApi.post<ApiResponse<MessageFeedbackView>>(
                `/api/rooms/${roomId}/messages/${messageId}/feedback`,
                { label: nextLabel },
            );
            if (!response.success || !response.data) throw new Error(response.message || "feedback failed");
            view = {
                message_id: messageId,
                label: String(response.data.label ?? ""),
                counts: normalizeFeedbackCounts(response.data),
            };
            render();
        } catch (error) {
            view = previous;
            render();
            showNotification(chatT("chat.feedback.failed", "评价提交失败，请稍后重试"), "error");
            console.warn("提交回复评价失败", error);
        } finally {
            bar.classList.remove("is-pending");
        }
    }

    render();
    scheduleFeedbackFetch(async () => {
        try {
            const response = await TrpgApi.get<ApiResponse<MessageFeedbackView>>(
                `/api/rooms/${room.id}/messages/${messageId}/feedback`,
            );
            if (!response.success || !response.data || touched) return;
            view = {
                message_id: messageId,
                label: String(response.data.label ?? ""),
                counts: normalizeFeedbackCounts(response.data),
            };
            render();
        } catch (error) {
            console.warn("读取回复评价失败", error);
        }
    });
}

function renderThinkingContent(label: string): string {
    return `<div class="thinking-content" aria-live="polite" data-thinking-content>`
        + `<span class="thinking-animation" aria-hidden="true"><span class="thinking-dot"></span><span class="thinking-dot"></span><span class="thinking-dot"></span></span>`
        + `<span class="thinking-text" data-thinking-label>${chatEscapeHtml(label)}</span>`
        + `</div>`;
}

// KP 回复的渐进显现：内容已一次性生成，这里把渲染好的 HTML 逐字显示，
// 避免整段回复「一下子蹦出来」。受管理员「启用 AI 流式输出」开关控制，
// 并尊重系统的「减少动态效果」偏好。
const kpRevealFrames = new WeakMap<HTMLElement, number>();

function kpStreamRevealEnabled(): boolean {
    if (typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
        return false;
    }
    return window.configManager?.get<boolean>("general", "ai", "stream_output", true) !== false;
}

function revealKpContent(container: HTMLElement): void {
    if (!kpStreamRevealEnabled()) return;
    const pendingFrame = kpRevealFrames.get(container);
    if (pendingFrame !== undefined) window.cancelAnimationFrame(pendingFrame);

    // 跳过代码区与已渲染的 KaTeX 子树（对元素 FILTER_REJECT 即跳过整棵子树），
    // 避免逐字显现破坏公式排版；未渲染的 .md-latex 仍是普通文本，继续参与显现。
    const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT, {
        acceptNode(node: Node): number {
            if (node.nodeType === Node.ELEMENT_NODE) {
                const element = node as Element;
                if (element.matches("code, pre, .katex")) return NodeFilter.FILTER_REJECT;
                return NodeFilter.FILTER_SKIP;
            }
            return NodeFilter.FILTER_ACCEPT;
        },
    });
    const textNodes: Text[] = [];
    let totalLength = 0;
    while (walker.nextNode()) {
        const node = walker.currentNode as Text;
        textNodes.push(node);
        totalLength += (node.nodeValue || "").length;
    }
    if (textNodes.length === 0 || totalLength === 0) return;

    const fullTexts = textNodes.map((node) => node.nodeValue || "");
    textNodes.forEach((node) => { node.nodeValue = ""; });

    // 短文本快速显现，长文本限速，整体时长控制在 0.3s ~ 2.6s。
    const duration = Math.min(2600, Math.max(300, totalLength * 12));
    const chatHistory = document.getElementById("chatHistory");
    const startedAt = performance.now();
    let revealed = 0;

    const paint = (count: number): void => {
        let remaining = count;
        for (let index = 0; index < textNodes.length; index += 1) {
            const node = textNodes[index];
            if (!node) continue;
            const text = fullTexts[index] || "";
            node.nodeValue = text.slice(0, Math.max(0, Math.min(text.length, remaining)));
            remaining -= text.length;
        }
    };

    const tick = (): void => {
        const elapsed = performance.now() - startedAt;
        const target = Math.min(totalLength, Math.round((elapsed / duration) * totalLength));
        if (target > revealed) {
            revealed = target;
            paint(revealed);
            if (chatHistory) chatHistory.scrollTop = chatHistory.scrollHeight;
        }
        if (revealed >= totalLength) {
            kpRevealFrames.delete(container);
            return;
        }
        kpRevealFrames.set(container, window.requestAnimationFrame(tick));
    };
    kpRevealFrames.set(container, window.requestAnimationFrame(tick));
}

function updateThinkingStage(aiRequestId: string, label: string, stage = ""): void {
    const messageElement = document.querySelector<HTMLElement>(`.message.thinking.kp-message[data-ai-request-id="${aiRequestId}"]`);
    if (!messageElement) return;
    const labelElement = messageElement.querySelector<HTMLElement>("[data-thinking-label]");
    if (labelElement && label) labelElement.textContent = label;
    if (stage) messageElement.setAttribute("data-thinking-stage", stage);
}

function replaceThinkingMessage(messageId: string | number, newContent: string, processingTime: number, tokenCount: number | null, cacheHitRate: number | null = null, knowledgeUsage?: KnowledgeUsage): void {
    stopThinkingElapsedTimer(String(messageId));
    const targetMessage = document.querySelector<HTMLElement>(`.message.thinking.kp-message[data-ai-request-id="${String(messageId)}"]`)
        || document.querySelector<HTMLElement>(`.message[data-id="${messageId}"]`);

    if (!targetMessage) {
        addMessage("kp", "KP", newContent, null, false, processingTime, tokenCount, cacheHitRate, { content: newContent, metadata: { knowledgeUsage } });
        return;
    }

    const contentDiv = targetMessage.querySelector<HTMLElement>(".message-content");
    if (contentDiv) {
        contentDiv.innerHTML = renderMarkdown(newContent, isLatexEnabledFor("kp"));
        contentDiv.className = "message-content markdown-body";
        decorateLatex(contentDiv);
        enhanceMessageMedia(contentDiv);
        revealKpContent(contentDiv);
        window.TrpgThemeFx?.emit("kp_arrival", { sourceElement: contentDiv });
    }
    targetMessage.classList.remove("thinking");

    const metaContainer = targetMessage.querySelector<HTMLElement>(".message-meta")
        || targetMessage.querySelector<HTMLElement>(".message-content-container");
    let processingTimeDiv = targetMessage.querySelector<HTMLElement>(".processing-time");
    if (!processingTimeDiv) {
        processingTimeDiv = document.createElement("div");
        processingTimeDiv.className = "processing-time";
        metaContainer?.appendChild(processingTimeDiv);
    }

    processingTimeDiv.textContent = processingTimeText(processingTime, tokenCount, cacheHitRate);
    targetMessage.querySelector(".knowledge-usage")?.remove();
    const knowledgeHtml = renderKnowledgeUsage(knowledgeUsage);
    if (knowledgeHtml) {
        const wrapper = document.createElement("div");
        wrapper.innerHTML = knowledgeHtml;
        const knowledgeElement = wrapper.firstElementChild;
        if (knowledgeElement) metaContainer?.appendChild(knowledgeElement);
    }

    const chatHistory = document.getElementById("chatHistory");
    if (chatHistory) chatHistory.scrollTop = chatHistory.scrollHeight;
}

function processingTimeText(processingTime: number, tokenCount: number | null = null, cacheHitRate: number | null = null): string {
    let displayText = `已耗时: ${processingTime}秒`;
    if (tokenCount !== null) displayText += ` 消耗Token：${tokenCount}`;
    if (cacheHitRate !== null) displayText += ` 缓存命中率：${cacheHitRate}%`;
    return displayText;
}

function startThinkingElapsedTimer(aiRequestId: string, startedAt: number): void {
    stopThinkingElapsedTimer(aiRequestId);
    updateThinkingElapsed(aiRequestId, startedAt);
    const timerId = window.setInterval(() => updateThinkingElapsed(aiRequestId, startedAt), 1000);
    thinkingTimers.set(aiRequestId, timerId);
}

function stopThinkingElapsedTimer(aiRequestId: string): void {
    const timerId = thinkingTimers.get(aiRequestId);
    if (timerId !== undefined) window.clearInterval(timerId);
    thinkingTimers.delete(aiRequestId);
}

function updateThinkingElapsed(aiRequestId: string, startedAt: number): void {
    const messageElement = document.querySelector<HTMLElement>(`.message.thinking.kp-message[data-ai-request-id="${aiRequestId}"]`);
    if (!messageElement) {
        stopThinkingElapsedTimer(aiRequestId);
        return;
    }
    const elapsedSeconds = Math.max(0, Math.floor((Date.now() - startedAt) / 1000));
    let processingTimeDiv = messageElement.querySelector<HTMLElement>(".processing-time");
    if (!processingTimeDiv) {
        const wrapper = document.createElement("div");
        wrapper.innerHTML = renderProcessingTime("kp", elapsedSeconds, null);
        processingTimeDiv = wrapper.firstElementChild as HTMLElement | null;
        if (processingTimeDiv) messageElement.querySelector(".message-content-container")?.appendChild(processingTimeDiv);
    } else {
        processingTimeDiv.textContent = processingTimeText(elapsedSeconds);
    }
}

function clearThinkingMessage(aiRequestId: string): void {
    stopThinkingElapsedTimer(aiRequestId);
    document.querySelector<HTMLElement>(`.message.thinking.kp-message[data-ai-request-id="${aiRequestId}"]`)?.remove();
    clearPersistedThinkingState(aiRequestId);
}

function persistThinkingState(state: { id: string; roomId: string | null; roleName: string; roleId?: string; content?: string; startedAt: number; scenarioStart?: boolean }): void {
    try { localStorage.setItem(THINKING_STORAGE_KEY, JSON.stringify(state)); } catch { /* storage may be unavailable */ }
}

function clearPersistedThinkingState(id?: string): void {
    try {
        const raw = localStorage.getItem(THINKING_STORAGE_KEY);
        if (!id || !raw || JSON.parse(raw)?.id === id) localStorage.removeItem(THINKING_STORAGE_KEY);
    } catch { localStorage.removeItem(THINKING_STORAGE_KEY); }
}

function restoreThinkingState(): void {
    try {
        const state = JSON.parse(localStorage.getItem(THINKING_STORAGE_KEY) || "null");
        const roomId = getCurrentRoom()?.id || null;
        if (!state?.id || state.roomId !== roomId) return;
        // 一并恢复 scenarioStart 标志，供断线重连时决定是否按「开启剧本」重发。
        restoredScenarioStart = state.scenarioStart === true;
        if (state.content && pendingMessages.length === 0) {
            const role = aiRoles.find((item) => item.id === state.roleId) || aiRoles[0] || { id: state.roleId || "kp", name: state.roleName || "KP" };
            pendingMessages.push({ sender: getCurrentUsername(), content: String(state.content), role, time: new Date().toLocaleTimeString() });
        }
        addThinkingMessage(state.id, state.roleName || "KP", Number(state.startedAt) || Date.now());
    } catch { /* ignore malformed persisted state */ }
}

function resumePendingAIRequest(): void {
    if (isAIThinking || pendingMessages.length === 0) return;
    // 仅当被持久化的确实是剧本开始请求时，才允许带 scenarioStart 重发；
    // 普通消息恢复后保持原样，避免误触发开场。
    const scenarioStart = restoredScenarioStart;
    if (scenarioStart && !canManageCurrentRoom()) {
        // 同一浏览器共享 localStorage：非房主/管理员（如新加入的玩家）不能凭
        // 残留状态开启剧本，直接清除并提示。
        clearPersistedThinkingState();
        restoredScenarioStart = false;
        pendingMessages = [];
        showNotification("只有房主或管理员可以开启剧本", "error");
        return;
    }
    try {
        const state = JSON.parse(localStorage.getItem(THINKING_STORAGE_KEY) || "null");
        if (state?.id) clearThinkingMessage(String(state.id));
    } catch { /* ignore */ }
    const chatInput = document.getElementById("chatInput") as HTMLInputElement | null;
    const sendButton = document.getElementById("sendButton") as HTMLButtonElement | null;
    if (chatInput && sendButton && getCurrentRoom()) void sendToAI(chatInput, sendButton, scenarioStart ? { scenarioStart: true } : {});
}

function moveThinkingMessageToEnd(messageId: string | number): void {
    const chatHistory = document.getElementById("chatHistory");
    const targetMessage = document.querySelector<HTMLElement>(`.message.thinking.kp-message[data-ai-request-id="${String(messageId)}"]`);
    if (!chatHistory || !targetMessage || targetMessage.parentElement !== chatHistory) return;
    chatHistory.appendChild(targetMessage);
    chatHistory.scrollTop = chatHistory.scrollHeight;
}

function getCurrentChatMessages(): ChatMessage[] {
    const chatHistory = document.getElementById("chatHistory");
    if (!chatHistory) return [];

    return Array.from(chatHistory.querySelectorAll<HTMLElement>(".message")).map((messageElement) => {
        const sender = messageElement.querySelector(".message-sender")?.textContent || "未知";
        const content = messageElement.querySelector(".message-content")?.innerHTML || "";
        const time = messageElement.querySelector(".message-time")?.textContent || "";
        const avatar = messageElement.getAttribute("data-avatar");
        let role = "user";
        if (messageElement.classList.contains("kp-message")) role = "assistant";
        if (messageElement.classList.contains("dice-message")) role = "system";
        const message: ChatMessage = {
            role,
            sender,
            sender_id: messageElement.getAttribute("data-sender-id"),
            content,
            time,
        };
        if (avatar) message.avatar = avatar;
        return message;
    });
}

function renderChatMessages(messages: ChatMessage[]): void {
    const chatHistory = document.getElementById("chatHistory");
    if (!chatHistory) return;

    chatHistory.innerHTML = "";
    hideWelcomeText();
    clearActionSuggestions(false);
    // 批量铺入时用 Set 去重（O(n)），替代逐条扫描 DOM 的 O(n²)；
    // 收尾滚动放在 finally，异常中断时也能回到最新消息且不泄漏批量标记。
    const renderedIds = new Set<string>();
    chatBatchRendering += 1;
    try {
        messages.forEach((message) => {
            if (message?.id) {
                const key = String(message.id);
                if (renderedIds.has(key)) return;
                renderedIds.add(key);
            }
            renderRoomMessage(message);
        });
    } finally {
        chatBatchRendering -= 1;
        chatHistory.scrollTop = chatHistory.scrollHeight;
    }
}

function renderRoomMessage(message: ChatMessage | null, animate = false): void {
    if (!message) return;
    if (message.id && chatBatchRendering === 0) {
        const duplicate = Array.from(document.querySelectorAll<HTMLElement>("#chatHistory .message[data-id]"))
            .some((element) => element.dataset.id === String(message.id));
        if (duplicate) return;
    }
    const aiRequestId = typeof message.metadata?.aiRequestId === "string" ? message.metadata.aiRequestId : null;
    if (aiRequestId) clearThinkingMessage(aiRequestId);
    // 道具消息交给专用卡片渲染；非收件人由 prop-card 直接返回 null（不泄露存在性）。
    if (message.type === "prop" && window.TrpgPropCard) {
        const card = window.TrpgPropCard.render(message);
        if (card) {
            const chatHistory = document.getElementById("chatHistory");
            if (chatHistory) {
                chatHistory.appendChild(card);
                if (chatBatchRendering === 0) chatHistory.scrollTop = chatHistory.scrollHeight;
            }
        }
        return;
    }
    const isOwnPlayerMessage = message.type === "player" && message.sender_id === getCurrentUserId();
    const type = message.type === "player" && !isOwnPlayerMessage ? "other" : message.type || "other";
    const metadata = message.metadata || {};
    if (metadata.check_type === "sanity" && metadata.player_name && window.currentRoom?.members) {
        const member = window.currentRoom.members.find((item) => String(item.username || "").toLocaleLowerCase() === String(metadata.player_name).toLocaleLowerCase());
        if (member) applyResourceStateToMember(member, metadata);
    }
    let displayMessage = message.type === "trigger" && metadata.asset_url && message.content && !message.content.includes(String(metadata.asset_url))
        ? { ...message, content: `${message.content}\n\n[${metadata.asset_name || "附件"}](${metadata.asset_url})` }
        : message;
    const hasAttachments = Array.isArray(metadata.attachments) && metadata.attachments.length > 0;
    const attachmentMarkdown = message.type === "trigger" || hasAttachments
        ? renderTriggerAttachments(metadata.attachments)
        : "";
    if (attachmentMarkdown) {
        displayMessage = { ...displayMessage, content: `${displayMessage.content}${attachmentMarkdown}` };
    }
    const badgeParts: string[] = [];
    if (metadata.ai_controlled === true) {
        badgeParts.push(
            `<span class="message-ai-badge${metadata.ai_player === true ? " is-player" : ""}">${metadata.ai_player === true ? "AI 玩家" : "AI 代打"}</span>`,
        );
    }
    if (message.type === "player") {
        const chatTarget = typeof metadata.chat_target === "string" ? metadata.chat_target : "";
        if (chatTarget === "kp") {
            const targetRole = typeof metadata.target_role === "string" && metadata.target_role.trim()
                ? metadata.target_role.trim()
                : aiName;
            badgeParts.push(
                `<span class="message-target-badge is-kp" title="已发送给 ${chatEscapeHtml(targetRole)}">→ ${chatEscapeHtml(targetRole)}</span>`,
            );
        } else if (chatTarget === "players" && getCurrentRoom()?.ai_kp_enabled !== false) {
            badgeParts.push(
                `<span class="message-target-badge is-players" title="仅玩家群聊，未触发 AI">玩家群聊</span>`,
            );
        }
    }
    const renderedId = addMessage(
        type,
        displayMessage.sender_name || displayMessage.sender || defaultSenderName(type),
        displayMessage.content,
        displayMessage.id || null,
        false,
        numericMetadata(metadata, "processingTime") ?? numericMetadata(metadata, "processing_time"),
        numericMetadata(metadata, "tokenCount") ?? numericMetadata(metadata, "token_count"),
        numericMetadata(metadata, "cacheHitRate") ?? numericMetadata(metadata, "cache_hit_rate"),
        displayMessage,
        badgeParts.join(""),
    );
    const messageElement = document.querySelector<HTMLElement>(`#chatHistory .message[data-id="${String(renderedId)}"]`);
    // 骰子结果按房间生效档位渲染虚拟投掷桌；历史消息静态展示，避免回看时重播动画。
    if (messageElement) {
        window.TrpgDiceTable?.renderForMessage(messageElement, displayMessage, animate);
        // 战斗数值链卡：挂在消息之后（骰桌动画会隐藏原消息体，卡片不能被一起藏掉）。
        attachCombatChain(messageElement, displayMessage);
        // KP 消息带语音片段时挂上小喇叭按钮；实时到达的消息按站点/个人设置自动播放。
        if (type === "kp") {
            window.TrpgVoice?.attachMessageButton(messageElement, displayMessage, animate);
            // 只给 KP 叙事回复挂「太长/太短/跑题/正好」，其它消息一律没有这排按钮。
            attachMessageFeedbackBar(messageElement, displayMessage);
        }
    }
    // 仅对实时到达的 KP 消息做渐进显现；历史记录一次性铺满，避免回看时跳动。
    if (animate && type === "kp") {
        const contentElement = messageElement?.querySelector<HTMLElement>(".message-content")
            || document.querySelector<HTMLElement>(`#chatHistory .message[data-id="${String(renderedId)}"] .message-content`);
        if (contentElement) {
            revealKpContent(contentElement);
            window.TrpgThemeFx?.emit("kp_arrival", { sourceElement: contentElement });
        }
    }
    if (animate) {
        emitMessageNarrativeFx(type, displayMessage, messageElement);
    }
}

/** 实时消息到达时向主题特效总线派发语义事件（大成功/大失败/掉 SAN/疯狂），历史回放不触发。 */
function emitMessageNarrativeFx(
    type: string,
    message: ChatMessage,
    messageElement: HTMLElement | null,
): void {
    const fx = window.TrpgThemeFx;
    if (!fx) return;
    const metadata = (message.metadata || {}) as Record<string, unknown>;
    const sourceElement = messageElement?.querySelector<HTMLElement>(".message-content") ?? messageElement;
    const contentText = String(message.content || "");

    const isSanityCheck = metadata.check_type === "sanity" || metadata.event_type === "sanity";
    const isMadness = metadata.madness === true
        || metadata.insanity === true
        || metadata.bout === true
        || metadata.event_type === "madness"
        || (isSanityCheck && /临时疯狂|不定性疯狂|永久疯狂|触发疯狂|madness/i.test(contentText));
    if (isMadness) {
        fx.emit("madness", { sourceElement });
        return;
    }
    if (isSanityCheck) {
        const lossRaw = Number(metadata.san_loss ?? metadata.loss ?? metadata.delta ?? 0);
        if ((Number.isFinite(lossRaw) && lossRaw !== 0) || metadata.success === false) {
            fx.emit("san_loss", { sourceElement });
            return;
        }
    }

    const diceMeta = (metadata.dice_roll && typeof metadata.dice_roll === "object"
        ? metadata.dice_roll
        : metadata) as Record<string, unknown>;
    const level = String(diceMeta.success_level || "");
    if (level === "critical" || (type === "dice" && /大成功|critical/i.test(contentText))) {
        fx.emit("critical_success", { sourceElement });
    } else if (level === "fumble" || (type === "dice" && /大失败|fumble/i.test(contentText))) {
        fx.emit("fumble", { sourceElement });
    }
}

// 按消息 metadata.resource_state 的槽位声明把资源快照写回成员的房间状态与卡面镜像。
// 键名全部来自声明（规则集 schema 的 san 槽：state / cap_state / mirror + 别名），
// 核心不再硬编码 CoC 键——coc7 声明（state=current_san / cap_state=max_san /
// mirror=currentSan / aliases=[current_san]）下写回键与旧实现逐位一致。
// 拍板（E1）：声明缺失的旧消息**安全跳过**而非沿用旧分支。写回的语义只是
// 实时消息的即时面板反馈，房间状态的真相源是后端快照（refreshCurrentRoomMembers
// 全量拉取）；历史 sanity 消息重渲染时跳过可避免陈旧值 / NaN 值落卡面。
// 数值先经 finite 校验：madness 消息曾不带 san 值，旧实现 Number(undefined)
// 写 NaN 进卡是既有瑕疵，本次后端已补齐快照，此处是前端半边的防线。
function applyResourceStateToMember(member: RoomMember, metadata: Record<string, unknown>): void {
    const slot = metadata.resource_state;
    if (!slot || typeof slot !== "object") return;
    const declared = slot as Record<string, unknown>;
    const stateKey = typeof declared.state === "string" ? declared.state : "";
    const stateValue = stateKey ? numericMetadata(metadata, stateKey) : null;
    if (!stateKey || stateValue === null || !Number.isFinite(stateValue)) return;
    const state = { ...(member.character_state || {}), [stateKey]: stateValue } as CharacterRuntimeState;
    const capKey = typeof declared.cap_state === "string" ? declared.cap_state : "";
    const capValue = capKey ? numericMetadata(metadata, capKey) : null;
    if (capKey && capValue !== null && Number.isFinite(capValue)) (state as Record<string, number>)[capKey] = capValue;
    member.character_state = state;
    if (!member.character_card) return;
    const card = member.character_card as Partial<COC7CharacterCard> & Record<string, unknown>;
    const mirrorKeys = [declared.mirror, ...(Array.isArray(declared.mirror_aliases) ? declared.mirror_aliases : [])]
        .filter((key): key is string => typeof key === "string" && key.trim().length > 0);
    for (const key of mirrorKeys) card[key] = stateValue;
}

function clearChatMessages(): void {
    // 离开 / 房间被删除时，输入中提示与思考计时器属于房内临时态，先清掉它们。
    thinkingTimers.forEach((timerId) => window.clearInterval(timerId));
    thinkingTimers.clear();
    clearTypingIndicator();
    const chatHistory = document.getElementById("chatHistory");
    if (!chatHistory) return;
    chatHistory.innerHTML = window.TrpgTemplates.render("chat-welcome");
    clearActionSuggestions(false);
}

function hideWelcomeText(): void {
    const welcomeText = document.querySelector<HTMLElement>(".welcome-text");
    if (welcomeText) welcomeText.style.display = "none";
}

function initWebSocket(): void {
    if (!window.currentUser) return;
    if (socket?.connected) return;
    try {
        socket = io();
        // 通用事件通道：插件（如地图）需要监听房间广播，核心只暴露连接本身。
        window.TrpgSocket = socket;
        socket.on("connect", () => {
            const room = getCurrentRoom();
            if (room && !room.invisible_view) socket?.emit("join_room", { room_id: room.id });
            // 不在房间内时（房间列表）重连后补拉一次，修复掉线期间错过的人数变化。
            else void window.loadRoomsList?.();
        });
        socket.on("session_expired", () => {
            showNotification("当前账号已在其他会话登录，请重新登录。", "error");
            disconnectSocket();
            window.clearCurrentRoom?.();
            window.clearChatMessages?.();
            window.currentUser = null;
            showAuthModal();
        });
        socket.on("new_message", (data) => {
            handleIncomingMessage(data);
            void window.refreshRoomUsage?.();
        });
        socket.on("room_messages_changed", () => { void window.reloadRoomMessages?.(); });
        socket.on("user_typing", (data) => handleUserTyping(data));
        socket.on("room_members_changed", () => {
            void window.refreshCurrentRoomMembers?.();
            window.refreshRoomAiChanges?.();
        });
        // 房间被删除 / 被移出：其他在线成员也要立即退出并清理舞台，避免继续显示已删房间的地图。
        socket.on("room_deleted", (data) => {
            const payload = data as { room_id?: string };
            window.handleRoomGone?.(String(payload?.room_id || ""), "房间已被删除，已返回房间列表。");
        });
        socket.on("room_evicted", (data) => {
            const payload = data as { room_id?: string };
            window.handleRoomGone?.(String(payload?.room_id || ""), "你已被移出该房间，房间内容已关闭。");
        });
        // 房间在线人数：后端按真实连接状态推送，房间列表卡片即时更新。
        socket.on("room_presence_changed", (data) => {
            window.updateRoomCardPresence?.(data as RoomPresencePayload);
        });
        socket.on("room_interlude_updated", (data) => {
            const payload = data as { room_id?: string; interlude?: RoomInterludeState };
            if (window.currentRoom && payload?.room_id === window.currentRoom.id && payload.interlude) {
                window.currentRoom.interlude = payload.interlude;
                // 幕间开始/结束时立即刷新房间操作区，归档按钮的可见性随之更新。
                window.refreshRoomArchiveUi?.();
            }
        });
        socket.on("room_autosave_created", () => { void window.refreshRoomNodes?.(); });
        socket.on("room_console_log", (data) => { window.appendRoomConsoleEntry?.(data as RoomConsoleSocketPayload); });
        socket.on("role_changed", (data) => handleRoleChanged(data));
        // 玩家投掷：待投掷请求、结果、取消与强制结算。
        socket.on("player_dice_request", (data) => { window.TrpgDiceTable?.handleRequest(data as DiceRequestPayload); });
        // 物理结果：所有客户端按同一 seed 同步播放投掷动画。
        socket.on("player_dice_rolling", (data) => { window.TrpgDiceTable?.handleRolling(data as DiceRequestPayload); });
        socket.on("player_dice_rolled", (data) => {
            void window.TrpgDiceTable?.handleRolled(data as DiceRolledPayload);
            window.TrpgCombat?.onDiceResolved?.();
        });
        socket.on("player_dice_rerolled", (data) => { void window.TrpgDiceTable?.handleRerolled(data as DiceRolledPayload); });
        socket.on("player_dice_confirmed", (data) => {
            window.TrpgDiceTable?.handleConfirmed(data as DiceRolledPayload);
            window.TrpgCombat?.onDiceResolved?.();
        });
        socket.on("player_dice_cancelled", (data) => {
            window.TrpgDiceTable?.handleCancelled(data as DiceRolledPayload);
            window.TrpgCombat?.onDiceResolved?.();
        });
        socket.on("player_dice_forced", (data) => {
            void window.TrpgDiceTable?.handleForced(data as DiceRolledPayload);
            window.TrpgCombat?.onDiceResolved?.();
        });
        // 服务端（NPC/KP）掷骰：与玩家骰子一样按房间设置播放动画。
        socket.on("combat_dice", (data) => {
            const meta = (data as { meta?: DiceRollMeta } | null)?.meta;
            if (meta) void window.TrpgDiceTable?.showExternalRoll(meta);
        });
        // 战斗轮：任何一次战斗状态写入都会广播，战斗面板据此实时刷新。
        socket.on("combat_updated", (data) => { window.TrpgCombat?.onUpdated(data as CombatStatePayload); });
        // 平台自动切换等仅面向管理员的提示：服务端只推给在线管理员，前端以通知条展示（不用 alert）。
        socket.on("admin_notification", (payload: unknown) => {
            const data = (payload || {}) as { message?: unknown; level?: unknown };
            const message = typeof data.message === "string" ? data.message : "";
            if (message) showNotification(message, data.level === "error" ? "error" : "warning");
        });
        // 沉浸系统：配乐导演指令与配图结果都按房间广播，前端做房间作用域过滤后应用。
        socket.on("immersive_music", (data) => {
            window.TrpgImmersive?.onMusicEvent(data as ImmersiveMusicPlan);
        });
        socket.on("immersive_illustration", (data) => {
            window.TrpgImmersive?.onIllustrationEvent(data as ImmersiveIllustrationEvent);
        });
        // 引擎开关（P4）：off/procedural/external 都平滑过渡；房间不匹配直接忽略。
        socket.on("immersive_music_engine", (data) => {
            const event = data as ImmersiveMusicEngineEvent;
            const room = getCurrentRoom();
            if (event.room_id && room?.id !== event.room_id) return;
            window.TrpgImmersiveExternal?.applyEngine(event);
        });
        // 外链曲目（P3）：服务端检索完成/降级都会下发；失败时前端继续留在底床。
        socket.on("immersive_music_external", (data) => {
            const event = data as ImmersiveExternalEvent;
            const room = getCurrentRoom();
            if (event.room_id && room?.id !== event.room_id) return;
            window.TrpgImmersiveExternal?.applyEvent(event);
        });
        // 播放反馈：交叉淡化完成 / 加载失败回传服务端，写入房间控制台（同一条失败只记一次）。
        window.TrpgImmersiveExternal?.setReporter?.((event) => {
            const room = getCurrentRoom();
            if (!room?.id || !socket?.connected) return;
            socket.emit("immersive_music_report", { room_id: room.id, ...event });
        });
    } catch (error) {
        console.warn("WebSocket 连接失败，消息同步不可用:", error);
    }
}

function reconnectSocket(): void {
    disconnectSocket();
    initWebSocket();
}

function disconnectSocket(): void {
    if (socket) {
        socket.disconnect();
        socket = null;
    }
    window.TrpgSocket = null;
}

function joinSocketRoom(roomId: string): void {
    // 换房时清空上一房间的投掷桌与降级记忆，并恢复当前房间的待投掷请求。
    window.TrpgDiceTable?.onRoomChanged();
    if (socket?.connected && roomId && !getCurrentRoom()?.invisible_view) socket.emit("join_room", { room_id: roomId });
}

function leaveSocketRoom(roomId: string): void {
    clearTypingIndicator();
    if (socket?.connected && roomId) socket.emit("leave_room", { room_id: roomId });
}

function broadcastMessage(message: ChatMessage | null): void {
    if (!socket?.connected || !message) return;
    socket.emit("send_message", {
        room_id: getCurrentRoom()?.id || null,
        message,
    });
}

function broadcastAIThinkingStart(aiRequestId: string, roleName: string, startedAt: number): void {
    if (!socket?.connected) return;
    socket.emit("send_message", {
        room_id: getCurrentRoom()?.id || null,
        type: "ai_thinking_start",
        aiRequestId,
        roleName,
        startedAt,
    });
}

function broadcastAIThinkingEnd(aiRequestId: string): void {
    if (!socket?.connected) return;
    socket.emit("send_message", {
        room_id: getCurrentRoom()?.id || null,
        type: "ai_thinking_end",
        aiRequestId,
    });
}

function showActionSuggestions(actions: string[], ownerId: string | number | null): void {
    const container = document.getElementById("aiSuggestions");
    if (!container) return;
    const cleaned = (Array.isArray(actions) ? actions : [])
        .map((item) => String(item ?? "").trim())
        .filter((item) => item.length > 0);
    if (cleaned.length === 0) {
        clearActionSuggestions(false);
        return;
    }
    const isOwner = ownerId === null || ownerId === undefined
        || String(ownerId) === String(getCurrentUserId() ?? "");
    container.innerHTML = "";
    cleaned.forEach((action) => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "btn btn-sm chat-suggestion-btn";
        button.textContent = action;
        if (isOwner) {
            button.addEventListener("click", () => applyActionSuggestion(action));
        } else {
            button.disabled = true;
            button.classList.add("chat-suggestion-btn-readonly");
            button.title = "仅发起本次 AI 请求的玩家可以选择";
        }
        container.appendChild(button);
    });
    container.hidden = false;
    activeSuggestions = cleaned;
}

function clearActionSuggestions(broadcast: boolean): void {
    const container = document.getElementById("aiSuggestions");
    if (container) {
        container.innerHTML = "";
        container.hidden = true;
    }
    const hadSuggestions = activeSuggestions !== null;
    activeSuggestions = null;
    if (broadcast && hadSuggestions) broadcastActionSuggestionsClear();
}

function applyActionSuggestion(action: string): void {
    const chatInput = document.getElementById("chatInput") as HTMLInputElement | null;
    const sendButton = document.getElementById("sendButton") as HTMLButtonElement | null;
    if (!chatInput || !sendButton) return;
    chatInput.dataset.forceTarget = "kp";
    chatInput.value = action;
    clearActionSuggestions(true);
    sendButton.click();
}

function broadcastActionSuggestions(actions: string[], ownerId: string | number | null): void {
    if (!socket?.connected) return;
    socket.emit("send_message", {
        room_id: getCurrentRoom()?.id || null,
        type: "ai_suggestions",
        suggestions: actions,
        ownerId,
    });
}

function broadcastActionSuggestionsClear(): void {
    if (!socket?.connected) return;
    socket.emit("send_message", {
        room_id: getCurrentRoom()?.id || null,
        type: "ai_suggestions_clear",
    });
}

function handleIncomingMessage(data: unknown): void {
    const incoming = normalizeIncomingMessage(data);
    if (!incoming) return;
    const room = getCurrentRoom();
    if (incoming.room_id && room?.id !== incoming.room_id) return;
    if (incoming.type === "ai_thinking_start" || incoming.type === "ai_thinking_stage" || incoming.type === "ai_thinking_end") {
        handleAIThinkingEvent(incoming);
        return;
    }
    if (incoming.type === "ai_suggestions") {
        showActionSuggestions(incoming.suggestions || [], incoming.ownerId ?? null);
        return;
    }
    if (incoming.type === "ai_suggestions_clear") {
        clearActionSuggestions(false);
        return;
    }
    if (incoming.message) {
        const aiRequestId = typeof incoming.message.metadata?.aiRequestId === "string" ? incoming.message.metadata.aiRequestId : null;
        if (aiRequestId) clearThinkingMessage(aiRequestId);
        renderRoomMessage(incoming.message, true);
        return;
    }
    if (incoming.type && incoming.content) renderRoomMessage(incoming as ChatMessage, true);
}

function handleAIThinkingEvent(incoming: IncomingSocketMessage): void {
    const aiRequestId = incoming.aiRequestId;
    if (!aiRequestId) return;
    if (incoming.type === "ai_thinking_end") {
        clearThinkingMessage(aiRequestId);
        return;
    }
    if (incoming.type === "ai_thinking_stage") {
        updateThinkingStage(aiRequestId, incoming.label || "AI 正在思考中...", incoming.stage || "");
        return;
    }
    const selector = `.message.thinking.kp-message[data-ai-request-id="${aiRequestId}"]`;
    if (document.querySelector(selector)) {
        updateThinkingStage(aiRequestId, incoming.label || "AI 正在思考中...", incoming.stage || "");
        return;
    }
    // Use the receiving browser's clock. Sender clocks can differ and produce
    // negative or wildly inflated elapsed times for other players.
    addThinkingMessage(aiRequestId, incoming.roleName || "KP", Date.now());
}

function normalizeIncomingMessage(data: unknown): IncomingSocketMessage | null {
    if (typeof data !== "object" || data === null) return null;
    return data as IncomingSocketMessage;
}

/** 监听输入框，节流广播本机用户的「正在输入」事件。 */
function initTypingIndicator(chatInput: HTMLInputElement): void {
    chatInput.addEventListener("input", () => emitTyping(chatInput.value));
    chatInput.addEventListener("blur", () => { lastTypingEmitAt = 0; });
}

function emitTyping(value: string): void {
    if (!socket?.connected || !value.trim()) return;
    const room = getCurrentRoom();
    if (!room?.id || room.invisible_view) return;
    const now = Date.now();
    if (now - lastTypingEmitAt < TYPING_EMIT_INTERVAL_MS) return;
    lastTypingEmitAt = now;
    socket.emit("typing", {
        room_id: room.id,
        user_id: getCurrentUserId(),
        username: getCurrentUsername(),
    });
}

function handleUserTyping(data: unknown): void {
    const payload = (data || {}) as { room_id?: string; user_id?: string | number; username?: string };
    const room = getCurrentRoom();
    if (payload.room_id && room?.id !== payload.room_id) return;
    const senderKey = String(payload.user_id ?? payload.username ?? "");
    if (!senderKey || senderKey === String(getCurrentUserId() ?? "")) return;
    const name = payload.username || "某人";
    const existing = typingUsers.get(senderKey);
    if (existing) window.clearTimeout(existing.timer);
    const timer = window.setTimeout(() => {
        typingUsers.delete(senderKey);
        renderTypingIndicator();
    }, TYPING_IDLE_TIMEOUT_MS);
    typingUsers.set(senderKey, { name, timer });
    renderTypingIndicator();
}

function renderTypingIndicator(): void {
    const indicator = document.getElementById("typingIndicator");
    if (!indicator) return;
    const names = Array.from(typingUsers.values()).map((entry) => entry.name);
    if (names.length === 0) {
        indicator.hidden = true;
        indicator.textContent = "";
        return;
    }
    indicator.hidden = false;
    indicator.textContent = names.length === 1
        ? `${names[0]} 正在输入…`
        : `${names.slice(0, 2).join("、")}${names.length > 2 ? " 等" : ""}正在输入…`;
}

function clearTypingIndicator(): void {
    typingUsers.forEach((entry) => window.clearTimeout(entry.timer));
    typingUsers.clear();
    renderTypingIndicator();
}

/** 当前账号角色被管理员调整后，重新拉取资料并刷新权限相关 UI。 */
function handleRoleChanged(data: unknown): void {
    const payload = (data || {}) as { user_id?: string | number; role?: string };
    if (String(payload.user_id ?? "") !== String(getCurrentUserId() ?? "")) return;
    void refreshCurrentUserProfile();
}

async function refreshCurrentUserProfile(): Promise<void> {
    try {
        const response = await TrpgApi.get<ApiResponse<AuthModule.CurrentUser>>("/api/user/profile");
        if (!response.success || !response.data) return;
        AuthModule.setCurrentUser(response.data);
        showNotification(`你的账号权限已更新为 ${response.data.role || "USER"}`, "info");
    } catch {
        /* 资料刷新失败时静默忽略，下次请求会再次刷新 session 角色 */
    }
}

function numericMetadata(metadata: Record<string, unknown>, key: string): number | null {
    const value = metadata[key];
    return typeof value === "number" ? value : null;
}

function chatEscapeHtml(value: unknown): string {
    return String(value ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#039;");
}

function chatErrorMessage(error: unknown): string {
    return error instanceof Error ? error.message : String(error);
}

/** 聊天框内的用户可见文案走 i18n；缺失时回退到中文原文。 */
function chatT(key: string, fallback: string, values: Record<string, string | number> = {}): string {
    return window.TrpgI18n?.t(key, fallback, values) || fallback;
}

window.renderChatMessages = renderChatMessages;
window.getCurrentChatMessages = getCurrentChatMessages;
window.persistLocalDiceMessage = persistLocalDiceMessage;
window.clearChatMessages = clearChatMessages;
window.setChatReadOnly = setChatReadOnly;
window.joinSocketRoom = joinSocketRoom;
window.leaveSocketRoom = leaveSocketRoom;
window.reconnectSocket = reconnectSocket;
window.disconnectSocket = disconnectSocket;
window.loadAIRoles = loadAIRoles;
window.restoreThinkingState = restoreThinkingState;
window.startScenario = startScenario;
window.resumePendingAIRequest = resumePendingAIRequest;
window.sendWorldOverride = sendWorldOverrideMessage;
window.TrpgChat = { askAboutProp };
