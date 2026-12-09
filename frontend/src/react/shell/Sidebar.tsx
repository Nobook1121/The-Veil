interface NavLinkItem {
    href: string;
    tab: string;
    label: string;
    labelKey?: string;
    active?: boolean;
    adminOnly?: boolean;
}

interface NavGroup {
    label: string;
    labelKey?: string;
    links: NavLinkItem[];
    adminOnly?: boolean;
}

const primaryLinks: NavLinkItem[] = [
    { href: "#home", tab: "home", label: "主页", labelKey: "nav.home", active: true },
    { href: "#character", tab: "character", label: "角色卡", labelKey: "nav.character" },
    { href: "#save", tab: "save", label: "房间", labelKey: "nav.rooms" },
    { href: "#agent", tab: "agent", label: "网站 Agent", labelKey: "nav.agent" },
];

const groupedLinks: NavGroup[] = [
    {
        label: "探索发现",
        labelKey: "nav.explore",
        links: [
            { href: "#scenario", tab: "scenario", label: "剧本", labelKey: "nav.scenarios" },
            { href: "#character-gallery", tab: "character-gallery", label: "角色卡广场", labelKey: "nav.character_gallery" },
        ],
    },
];

const settingsLink: NavLinkItem = {
    href: "#settings",
    tab: "settings",
    label: "设置",
    labelKey: "nav.settings",
    adminOnly: true,
};

function NavLink({ href, tab, label, labelKey, active = false, adminOnly = false }: NavLinkItem) {
    return (
        <a className={`nav-link${active ? " active" : ""}`} href={href} data-tab={tab} data-admin-only={adminOnly ? "true" : undefined}>
            <span data-i18n={labelKey}>{label}</span>
        </a>
    );
}

function NavGroupSection({ group }: { group: NavGroup }) {
    return (
        <li className="nav-item" data-admin-only={group.adminOnly ? "true" : undefined}>
            <button className="dropdown-btn" type="button">
                <span data-i18n={group.labelKey}>{group.label}</span>
                <i className="fa fa-caret-down" aria-hidden="true" />
            </button>
            <div className="dropdown-container">
                {group.links.map((link) => (
                    <NavLink key={link.href} {...link} />
                ))}
            </div>
        </li>
    );
}

export function Sidebar() {
    return (
        <>
            <header className="mobile-app-bar" id="mobileAppBar" aria-label="移动端导航栏" data-i18n-aria-label="nav.mobile_bar">
                <button
                    type="button"
                    className="mobile-app-bar-btn"
                    id="mobileMenuToggle"
                    aria-controls="sidebar"
                    aria-expanded="false"
                    aria-label="打开导航菜单"
                    title="打开导航菜单"
                    data-i18n-aria-label="nav.open_menu"
                    data-i18n-title="nav.open_menu"
                >
                    <i className="fa fa-bars" aria-hidden="true" />
                </button>
                <div className="mobile-app-bar-title" id="mobileBarTitle" data-i18n="app.title">
                    帷幕
                </div>
                <div className="mobile-app-bar-actions" id="mobileBarActions">
                    <button
                        type="button"
                        className="mobile-app-bar-btn"
                        id="mobileMembersToggle"
                        aria-controls="homeRoomMembers"
                        aria-expanded="false"
                        aria-label="房间成员"
                        title="房间成员"
                        data-i18n-aria-label="nav.room_members"
                        data-i18n-title="nav.room_members"
                    >
                        <i className="fa fa-users" aria-hidden="true" />
                    </button>
                </div>
            </header>
            <div className="mobile-sidebar-backdrop" id="mobileSidebarBackdrop" aria-hidden="true" />
            <div className="col-2 sidebar-expanded" id="sidebar">
                <div className="d-flex flex-column h-100 p-3">
                    <div className="sidebar-header">
                        <h2 className="sidebar-title" data-i18n="app.title">
                            帷幕
                        </h2>
                        <button
                            type="button"
                            className="sidebar-toggle"
                            id="sidebarToggle"
                            title="收起侧边栏"
                            aria-label="收起侧边栏"
                            data-i18n-title="nav.collapse_sidebar"
                            data-i18n-aria-label="nav.collapse_sidebar"
                            aria-expanded="true"
                        >
                            <i className="fa fa-angle-double-left" aria-hidden="true" />
                        </button>
                    </div>
                    <ul className="nav flex-column mt-4">
                        {primaryLinks.map((link) => (
                            <li className="nav-item" key={link.href}>
                                <NavLink {...link} />
                            </li>
                        ))}
                        {groupedLinks.map((group) => (
                            <NavGroupSection key={group.label} group={group} />
                        ))}
                        <li className="nav-item" data-admin-only="true">
                            <NavLink {...settingsLink} />
                        </li>
                    </ul>
                    <div className="sidebar-plugin-actions" id="sidebarPluginActions" aria-label="插件快捷入口" data-i18n-aria-label="nav.plugin_actions" />
                    <div className="user-info mt-auto" id="userInfo" role="button" tabIndex={0} aria-label="打开用户设置" data-i18n-aria-label="nav.open_user_settings">
                        <div className="user-avatar" id="userAvatar">
                            <img
                                src="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 40 40'%3E%3Crect width='40' height='40' rx='20' fill='%23334155'/%3E%3Ccircle cx='20' cy='15' r='7' fill='%23cbd5e1'/%3E%3Cpath d='M8 35c2.2-6.6 7-10 12-10s9.8 3.4 12 10' fill='%23cbd5e1'/%3E%3C/svg%3E"
                                alt="用户头像"
                                data-i18n-alt="nav.user_avatar"
                                width="40"
                                height="40"
                            />
                        </div>
                        <div className="user-details">
                            <div className="user-name" id="userName" data-i18n="auth.status.guest">
                                未登录
                            </div>
                        </div>
                    </div>
                </div>
            </div>
        </>
    );
}
