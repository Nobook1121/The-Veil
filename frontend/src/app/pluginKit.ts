/**
 * 插件通用工具集（window.TrpgPluginKit）：
 * 收敛 HTML 转义、CSRF 同源请求、dice3d 单例加载、十六进制颜色解析与按 user_id 隔离的 localStorage。
 */
(function () {
    "use strict";

    const HEX_COLOR_RE = /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$/;
    let fallbackDicePromise: Promise<boolean> | null = null;

    function escapeHtml(value: unknown): string {
        return String(value ?? "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#39;");
    }

    function csrfToken(): string {
        return String(window.currentUser?.csrf_token || "");
    }

    function isSafeSameOriginUrl(rawUrl: unknown, allowedPrefixes?: string[]): boolean {
        if (typeof rawUrl !== "string") return false;
        const url = rawUrl.trim();
        if (!url || !url.startsWith("/") || url.startsWith("//")) return false;
        if (url.includes("\\") || /[\u0000-\u001f]/.test(url)) return false;
        const pathOnly = url.split(/[?#]/, 1)[0] ?? "";
        let decoded = pathOnly;
        try {
            decoded = decodeURIComponent(pathOnly);
        } catch {
            return false;
        }
        const segments = decoded.split("/");
        if (segments.some((seg) => seg === ".." || seg === ".")) return false;
        if (Array.isArray(allowedPrefixes) && allowedPrefixes.length > 0) {
            return allowedPrefixes.some((prefix) => url.startsWith(prefix));
        }
        return true;
    }

    async function fetchJson(url: string, options: RequestInit = {}): Promise<unknown> {
        if (!isSafeSameOriginUrl(url)) {
            throw new Error(`blocked non-same-origin url: ${String(url)}`);
        }
        const method = String(options.method || "GET").toUpperCase();
        const headers = new Headers(options.headers || {});
        if (!headers.has("Accept")) headers.set("Accept", "application/json");
        const token = csrfToken();
        if (token && method !== "GET" && method !== "HEAD" && !headers.has("X-CSRF-Token")) {
            headers.set("X-CSRF-Token", token);
        }
        const resp = await fetch(url, {
            ...options,
            method,
            headers,
            credentials: "same-origin",
        });
        const text = await resp.text();
        let data: unknown = null;
        if (text.trim()) {
            try {
                data = JSON.parse(text);
            } catch {
                data = { success: false, message: text.slice(0, 200), status: resp.status };
            }
        }
        if (!resp.ok) {
            const msg = (data && typeof data === "object" && "message" in data)
                ? String((data as { message?: unknown }).message || `HTTP ${resp.status}`)
                : `HTTP ${resp.status}`;
            const err = new Error(msg) as Error & { status?: number; payload?: unknown };
            err.status = resp.status;
            err.payload = data;
            throw err;
        }
        return data;
    }

    function loadDice3DBundle(): Promise<boolean> {
        const w = window as unknown as {
            TrpgDice3D?: unknown;
            Dice3DAdapter?: { loadBundle?: () => Promise<boolean> };
        };
        if (w.TrpgDice3D) return Promise.resolve(true);
        if (typeof w.Dice3DAdapter?.loadBundle === "function") {
            return w.Dice3DAdapter.loadBundle();
        }
        if (fallbackDicePromise) return fallbackDicePromise;
        fallbackDicePromise = new Promise((resolve) => {
            const script = document.createElement("script");
            script.src = "/js/dice/dice3d.js";
            script.async = true;
            let settled = false;
            const timer = window.setTimeout(() => {
                if (settled) return;
                settled = true;
                script.remove();
                fallbackDicePromise = null;
                resolve(false);
            }, 15000);
            script.onload = () => {
                if (settled) return;
                settled = true;
                window.clearTimeout(timer);
                const loaded = Boolean((window as unknown as { TrpgDice3D?: unknown }).TrpgDice3D);
                if (!loaded) {
                    script.remove();
                    fallbackDicePromise = null;
                }
                resolve(loaded);
            };
            script.onerror = () => {
                if (settled) return;
                settled = true;
                window.clearTimeout(timer);
                script.remove();
                fallbackDicePromise = null;
                resolve(false);
            };
            document.head.appendChild(script);
        });
        return fallbackDicePromise;
    }

    function isSafeHexColor(raw: unknown): boolean {
        return typeof raw === "string" && HEX_COLOR_RE.test(raw.trim());
    }

    function parseHexColor(
        raw: unknown,
        fallback: { r: number; g: number; b: number } = { r: 28, g: 32, b: 40 },
    ): { r: number; g: number; b: number } {
        if (!isSafeHexColor(raw)) return { ...fallback };
        let hex = String(raw).trim().slice(1);
        if (hex.length === 3 || hex.length === 4) {
            hex = hex.slice(0, 3).split("").map((c) => c + c).join("");
        } else if (hex.length === 8) {
            hex = hex.slice(0, 6);
        }
        const n = Number.parseInt(hex, 16);
        if (!Number.isFinite(n)) return { ...fallback };
        return { r: (n >> 16) & 255, g: (n >> 8) & 255, b: n & 255 };
    }

    function colorLuminance(raw: unknown): number {
        const { r, g, b } = parseHexColor(raw);
        return (0.299 * r + 0.587 * g + 0.114 * b) / 255;
    }

    function currentUserId(): string {
        const id = window.currentUser?.user_id;
        if (id !== undefined && id !== null && String(id).trim()) {
            return String(id).trim().replace(/[^A-Za-z0-9_.-]/g, "_");
        }
        return "anon";
    }

    function scopedStorageKey(pluginId: string, key: string, userId?: string): string {
        const safePlugin = String(pluginId || "plugin").replace(/[^A-Za-z0-9_.-]/g, "_");
        const safeUser = (userId !== undefined && userId !== null && String(userId).trim())
            ? String(userId).trim().replace(/[^A-Za-z0-9_.-]/g, "_")
            : currentUserId();
        return `trpg:plugin:${safePlugin}:u:${safeUser}:${key}`;
    }

    function readUserStorage(pluginId: string, key: string, fallback: string | null = null, userId?: string): string | null {
        try {
            const val = localStorage.getItem(scopedStorageKey(pluginId, key, userId));
            return val === null ? fallback : val;
        } catch {
            return fallback;
        }
    }

    function writeUserStorage(pluginId: string, key: string, value: string, userId?: string): boolean {
        try {
            localStorage.setItem(scopedStorageKey(pluginId, key, userId), value);
            return true;
        } catch {
            return false;
        }
    }

    function removeUserStorage(pluginId: string, key: string, userId?: string): void {
        try {
            localStorage.removeItem(scopedStorageKey(pluginId, key, userId));
        } catch {
            // 忽略隐私模式或配额异常
        }
    }

    window.TrpgPluginKit = {
        escapeHtml,
        csrfToken,
        fetchJson,
        loadDice3DBundle,
        isSafeSameOriginUrl,
        isSafeHexColor,
        parseHexColor,
        colorLuminance,
        currentUserId,
        scopedStorageKey,
        readUserStorage,
        writeUserStorage,
        removeUserStorage,
    };
})();
