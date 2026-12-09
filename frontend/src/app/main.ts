let toolManager: ToolManager | null = null;

document.addEventListener("DOMContentLoaded", () => {
    void initializeApplication();
});

async function initializeApplication(): Promise<void> {
    const dom = window.TrpgDom;
    initModalOpeningSync();
    await window.TrpgI18n?.ready;
    window.TrpgI18n?.apply();

    if (await SetupWizard.init()) {
        // 向导处于激活状态：用户点击“跳过全部引导”后继续初始化主应用。
        await SetupWizard.whenSkipped();
    }

    toolManager = new ToolManager();
    window.toolManager = toolManager;

    initTabs();
    initSettingsTabs();

    await loadAndApplyConfigs();
    await initAIPlatforms();
    await initAuth();
    window.TrpgAppPluginHost?.init();
    initScenarioManagement();
    initCharacterManagement();
    initChat();
    await initNetworkConfig();
    initRoomManagement();
    initSidebarToggle();
    await autoLoadLastRoom();
    // 鉴权完成后才能判断管理员面板是否可见，深链接恢复放到最后，避免打开空白面板。
    initSettingsDeepLinks();

    dom.on(document, "hidden.bs.modal", () => {
        setTimeout(() => {
            dom.removeModalBackdropsWhenIdle();
        }, 100);
    });
}

/**
 * 统一 Bootstrap 弹窗的打开时序。
 *
 * Bootstrap 的 Modal.show() 会等遮罩的 CSS transition 结束才调用 _showElement，
 * 弹窗内容因此比遮罩（以及世界意志法阵）晚整整一个过渡时长。打开阶段给 body
 * 打上 modal-opening，配合样式把遮罩的 transition 关掉、改用关键帧淡入，
 * _showElement 便会立即执行；关闭阶段仍保留原来的过渡动画。
 */
function initModalOpeningSync(): void {
    document.addEventListener("show.bs.modal", (event) => {
        if (document.body.classList.contains("mobile-nav-open")) {
            document.body.classList.remove("mobile-nav-open");
            document.getElementById("mobileMenuToggle")?.setAttribute("aria-expanded", "false");
        }
        if (document.body.classList.contains("mobile-members-open")) {
            document.body.classList.remove("mobile-members-open");
            document.getElementById("mobileMembersToggle")?.setAttribute("aria-expanded", "false");
        }
        // 浮层宿主契约（ThemeRegistry.OVERLAY_POLICY.host === "body"）：
        // 若仍有动态/插件弹窗挂在内容容器内，打开前先移到 body 下，
        // 避免任何祖先层叠上下文把弹窗困在 body 级 .modal-backdrop(1049) 下面。
        const target = event.target instanceof HTMLElement ? event.target : null;
        if (target?.classList.contains("modal") && target.parentElement !== document.body) {
            document.body.appendChild(target);
        }
        document.body.classList.add("modal-opening");
        // 遮罩是在 show 事件之后、当前任务结束前插入 body 的，微任务刚好能看到它。
        queueMicrotask(() => {
            const backdrops = document.querySelectorAll<HTMLElement>(".modal-backdrop.show:not(.is-opening)");
            const backdrop = backdrops[backdrops.length - 1];
            if (!backdrop) return;
            backdrop.classList.add("is-opening");
            backdrop.addEventListener("animationend", () => backdrop.classList.remove("is-opening"), { once: true });
        });
    }, true);

    const finishOpening = (): void => {
        document.body.classList.remove("modal-opening");
        document.querySelectorAll<HTMLElement>(".modal-backdrop.is-opening").forEach((element) => {
            element.classList.remove("is-opening");
        });
    };
    document.addEventListener("shown.bs.modal", finishOpening, true);
    document.addEventListener("hidden.bs.modal", finishOpening, true);
}

async function loadAndApplyConfigs(): Promise<void> {
    try {
        await configManager.loadConfig("general");
        configManager.applyGeneralSettings();
        configManager.initThemeSystem();
    } catch (error) {
        console.error("failed to load config", error);
    }
}

function initCharacterManagement(): void {
    // 角色卡由规则集模块登记，外壳负责选择模块或明确阻断（不再直连 CoC 全局）。
    window.TrpgCharacterSheetHost?.init();
}

function initSidebarToggle(): void {
    const dom = window.TrpgDom;
    const toggleBtn = dom.byId("sidebarToggle");
    const sidebar = dom.byId("sidebar");
    const mainContent = dom.byId("mainContent");

    if (!toggleBtn || !sidebar || !mainContent) return;

    function setSidebarExpanded(isExpanded: boolean): void {
        sidebar?.classList.toggle("sidebar-expanded", isExpanded);
        sidebar?.classList.toggle("sidebar-collapsed", !isExpanded);
        mainContent?.classList.toggle("sidebar-collapsed-content", !isExpanded);
        dom.setButtonDisclosure(toggleBtn, {
            expanded: isExpanded,
            expandedLabel: "Collapse sidebar",
            collapsedLabel: "Expand sidebar",
            expandedIconClass: "fa fa-angle-double-left",
            collapsedIconClass: "fa fa-angle-double-right",
        });
    }

    function setMobileNavOpen(open: boolean): void {
        document.body.classList.toggle("mobile-nav-open", open);
        if (open) {
            document.body.classList.remove("mobile-members-open");
            dom.byId("mobileMembersToggle")?.setAttribute("aria-expanded", "false");
        }
        dom.byId("mobileMenuToggle")?.setAttribute("aria-expanded", String(open));
    }

    function setMobileMembersOpen(open: boolean): void {
        document.body.classList.toggle("mobile-members-open", open);
        if (open) {
            document.body.classList.remove("mobile-nav-open");
            dom.byId("mobileMenuToggle")?.setAttribute("aria-expanded", "false");
        }
        dom.byId("mobileMembersToggle")?.setAttribute("aria-expanded", String(open));
    }

    function isMobileViewport(): boolean {
        return window.matchMedia("(max-width: 768px)").matches;
    }

    dom.on(toggleBtn, "click", () => {
        if (isMobileViewport()) {
            setMobileNavOpen(false);
            return;
        }
        const isCollapsed = sidebar.classList.contains("sidebar-collapsed");
        setSidebarExpanded(isCollapsed);
    });

    const mobileMenuBtn = dom.byId("mobileMenuToggle");
    const mobileBackdrop = dom.byId("mobileSidebarBackdrop");
    const mobileMembersBtn = dom.byId("mobileMembersToggle");
    const mobileMembersBackdrop = dom.byId("mobileMembersBackdrop");
    const mobileBarTitle = dom.byId("mobileBarTitle");

    if (mobileMenuBtn) {
        dom.on(mobileMenuBtn, "click", () => {
            setMobileNavOpen(!document.body.classList.contains("mobile-nav-open"));
        });
    }
    if (mobileBackdrop) {
        dom.on(mobileBackdrop, "click", () => setMobileNavOpen(false));
    }
    if (mobileMembersBtn) {
        dom.on(mobileMembersBtn, "click", () => {
            setMobileMembersOpen(!document.body.classList.contains("mobile-members-open"));
        });
    }
    if (mobileMembersBackdrop) {
        dom.on(mobileMembersBackdrop, "click", () => setMobileMembersOpen(false));
    }

    // 移动端点击导航链接或用户卡片后自动收起抽屉。
    sidebar.addEventListener("click", (event) => {
        if (!isMobileViewport()) return;
        const target = event.target as HTMLElement | null;
        if (target?.closest(".nav-link, #userInfo, .sidebar-plugin-action-btn")) {
            setMobileNavOpen(false);
        }
    });

    window.addEventListener("keydown", (event) => {
        if (event.key !== "Escape") return;
        if (document.body.classList.contains("mobile-nav-open")) setMobileNavOpen(false);
        if (document.body.classList.contains("mobile-members-open")) setMobileMembersOpen(false);
    });

    const syncMobileBar = (): void => {
        const activeTab = document.querySelector<HTMLElement>("#mainContent > .tab-content.active");
        const tabId = activeTab?.id || "home";
        if (mobileMembersBtn) {
            const isHomeConversation = tabId === "home" && !window.TrpgWorkspace?.isCanvas?.();
            mobileMembersBtn.hidden = !isHomeConversation;
            if (!isHomeConversation && document.body.classList.contains("mobile-members-open")) {
                setMobileMembersOpen(false);
            }
        }
        if (!mobileBarTitle) return;
        if (tabId === "home") {
            const roomTitle = document.getElementById("homeRoomTitle")?.textContent?.trim();
            mobileBarTitle.textContent = roomTitle || window.TrpgI18n?.t("app.title", "帷幕") || "帷幕";
            return;
        }
        const navLabel = document.querySelector<HTMLElement>(`#sidebar .nav-link[data-tab="${tabId}"]`)?.textContent?.trim();
        const heading = activeTab?.querySelector<HTMLElement>("h2")?.textContent?.trim();
        mobileBarTitle.textContent = navLabel || heading || window.TrpgI18n?.t("app.title", "帷幕") || "帷幕";
    };

    window.addEventListener("trpg:tab-changed", syncMobileBar);
    window.addEventListener("trpg:room-changed", syncMobileBar);
    window.addEventListener("trpg:room-meta", syncMobileBar);
    window.addEventListener("trpg:workspace-layout", syncMobileBar);
    window.addEventListener("trpg:locale-changed", syncMobileBar);

    const homeRoomTitleEl = document.getElementById("homeRoomTitle");
    if (homeRoomTitleEl && typeof MutationObserver !== "undefined") {
        new MutationObserver(syncMobileBar).observe(homeRoomTitleEl, {
            childList: true,
            characterData: true,
            subtree: true,
        });
    }

    const syncViewportHeight = (): void => {
        if (!isMobileViewport()) {
            document.documentElement.style.removeProperty("--mobile-vv-height");
            if (document.body.classList.contains("mobile-nav-open")) setMobileNavOpen(false);
            if (document.body.classList.contains("mobile-members-open")) setMobileMembersOpen(false);
            return;
        }
        const vv = window.visualViewport;
        if (vv && vv.height > 100) {
            document.documentElement.style.setProperty("--mobile-vv-height", `${Math.round(vv.height)}px`);
        }
    };

    window.addEventListener("resize", syncViewportHeight, { passive: true });
    window.visualViewport?.addEventListener("resize", syncViewportHeight, { passive: true });
    syncViewportHeight();
    syncMobileBar();
}
