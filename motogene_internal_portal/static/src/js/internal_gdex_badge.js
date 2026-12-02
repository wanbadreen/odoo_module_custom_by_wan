/** @odoo-module **/

import { registry } from "@web/core/registry";

const BADGE_CLASS = "o_motogene_internal_gdex_badge";

registry.category("services").add("motogene_internal_gdex_badge", {
    dependencies: ["orm", "action"],
    start(env, { orm, action }) {
        let count = 0;
        let busy = false;
        let scheduled = false;
        const render = () => {
            if (scheduled) {
                return;
            }
            scheduled = true;
            requestAnimationFrame(() => {
                scheduled = false;
                for (const app of document.querySelectorAll(".o_home_menu .o_app")) {
                    const label = app.querySelector(".o_caption, .o_app_name, .o_app_caption");
                    const menu = app.getAttribute("data-menu-xmlid");
                    if (menu ? menu !== "motogene_internal_portal.menu_internal_portal_root"
                             : !label || label.textContent.trim() !== "Internal Portal") {
                        continue;
                    }
                    let badge = app.querySelector("." + BADGE_CLASS);
                    if (!count) {
                        badge?.remove();
                        continue;
                    }
                    if (!badge) {
                        badge = document.createElement("span");
                        badge.className = BADGE_CLASS;
                        badge.setAttribute("role", "button");
                        badge.tabIndex = 0;
                        const open = async (event) => {
                            event.preventDefault();
                            event.stopPropagation();
                            try {
                                const result = await orm.call("motogene.internal.gdex.job",
                                    "internal_open_gdex_attention", []);
                                await action.doAction(result);
                            } catch (error) {
                                console.warn("Internal GDEX queue unavailable", error);
                            }
                        };
                        badge.addEventListener("click", open);
                        badge.addEventListener("keydown", (event) => {
                            if (event.key === "Enter" || event.key === " ") {
                                open(event);
                            }
                        });
                        app.appendChild(badge);
                    }
                    const value = count > 99 ? "99+" : String(count);
                    if (badge.textContent !== value) {
                        badge.textContent = value;
                    }
                    badge.title = count + " GDEX shipments require attention";
                    badge.setAttribute("aria-label", badge.title);
                }
            });
        };
        const refresh = async () => {
            if (busy || document.hidden) {
                return;
            }
            busy = true;
            try {
                count = await orm.call("motogene.internal.gdex.job", "internal_gdex_attention_count", []);
            } catch (error) {
                count = 0;
            } finally {
                busy = false;
                render();
            }
        };
        let observer;
        let timer;
        try {
            observer = new MutationObserver(render);
            observer.observe(document.body, { childList: true, subtree: true });
            timer = setInterval(refresh, 60000);
            document.addEventListener("visibilitychange", refresh);
            refresh();
        } catch (error) {
            observer?.disconnect();
            clearInterval(timer);
            document.removeEventListener("visibilitychange", refresh);
            console.warn("Internal GDEX badge startup unavailable", error);
        }
        return {
            destroy() {
                clearInterval(timer);
                observer?.disconnect();
                document.removeEventListener("visibilitychange", refresh);
            },
        };
    },
});
