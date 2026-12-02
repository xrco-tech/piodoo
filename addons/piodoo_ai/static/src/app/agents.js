/** @odoo-module **/

import { Component, markup, onMounted, onPatched, onWillStart, useEffect, useRef, useState } from "@odoo/owl";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { Dialog } from "@web/core/dialog/dialog";
import { Dropdown } from "@web/core/dropdown/dropdown";
import { DropdownItem } from "@web/core/dropdown/dropdown_item";
import { deserializeDate, deserializeDateTime } from "@web/core/l10n/dates";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";
import { markdownToHtml } from "./markdown";

const MODEL = "piodoo.ai.agent";

const TABS = [
    ["instructions", _t("Instructions")],
    ["skills", _t("Skills")],
    ["knowledge", _t("Knowledge")],
    ["triggers", _t("Triggers")],
    ["limits", _t("Limits")],
];

const STATUS = {
    draft: _t("Draft"),
    test: _t("Test only"),
    live: _t("Live"),
};

function when(value) {
    if (!value) {
        return "";
    }
    const at = deserializeDateTime(value);
    const days = Math.floor(-at.diffNow("days").days);
    if (days < 1 && at.hasSame(luxon.DateTime.local(), "day")) {
        return at.toFormat("HH:mm");
    }
    return days < 300 ? at.toFormat("d LLL") : at.toFormat("d LLL yyyy");
}

/** Every saved wording of one agent, newest first, each with "Use this one". */
class HistoryDialog extends Component {
    static template = "piodoo_ai.History";
    static components = { Dialog };
    static props = { versions: Array, restore: Function, close: Function };

    setup() {
        this.state = useState({ open: this.props.versions.length ? this.props.versions[0].id : false });
    }

    when(value) {
        return deserializeDateTime(value).toFormat("d LLL yyyy, HH:mm");
    }

    toggle(version) {
        this.state.open = this.state.open === version.id ? false : version.id;
    }

    async use(version) {
        await this.props.restore(version);
        this.props.close();
    }
}

/** What the Library lets this agent read and is not on its list yet. */
class LibraryDialog extends Component {
    static template = "piodoo_ai.Library";
    static components = { Dialog };
    static props = { options: Array, add: Function, close: Function };

    setup() {
        this.state = useState({ search: "", added: [] });
    }

    get shown() {
        const term = this.state.search.trim().toLowerCase();
        return this.props.options.filter((row) => !term || row.title.toLowerCase().includes(term));
    }

    isAdded(row) {
        return this.state.added.includes(`${row.kind}-${row.id}`);
    }

    async add(row) {
        await this.props.add(row);
        this.state.added.push(`${row.kind}-${row.id}`);
    }
}

/** Name a new agent: built on one of the chat agents, or a copy of `source`. */
class NewAgentDialog extends Component {
    static template = "piodoo_ai.NewAgent";
    static components = { Dialog };
    static props = { bases: Array, source: { type: Object, optional: true }, create: Function, close: Function };

    setup() {
        const source = this.props.source;
        this.state = useState({
            name: source ? _t("%s (copy)", source.name) : "",
            description: source ? source.description : "",
            base: this.props.bases.length ? this.props.bases[0].id : false,
            busy: false,
        });
    }

    get title() {
        return this.props.source ? _t("Duplicate %s", this.props.source.name) : _t("New agent");
    }

    /** The agent being made is one a flow step picks, not one people chat with here. */
    get forFlows() {
        if (this.props.source) {
            return Boolean(this.props.source.pick);
        }
        const base = this.props.bases.find((row) => row.id === Number(this.state.base));
        return Boolean(base && base.pick);
    }

    get ready() {
        return Boolean(this.state.name.trim()) && (this.props.source || this.state.base) && !this.state.busy;
    }

    async create() {
        if (!this.ready) {
            return;
        }
        this.state.busy = true;
        try {
            const source = this.props.source;
            await this.props.create(
                source ? source.id : Number(this.state.base),
                this.state.name,
                this.state.description,
                Boolean(source)
            );
            this.props.close();
        } finally {
            this.state.busy = false;
        }
    }
}

export class AiAgents extends Component {
    static template = "piodoo_ai.App";
    static components = { Dropdown, DropdownItem };
    static props = { ...standardActionServiceProps };

    setup() {
        this.orm = useService("orm");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.threadRef = useRef("thread");
        this.boxRef = useRef("box");
        this.state = useState({
            view: "home",
            agents: [],
            works: [],
            bases: [],
            search: "",
            work: "",
            // One agent
            agent: null,
            tab: "instructions",
            limits: { model: "", monthly: "", answer: "" },
            text: "",
            saving: false,
            chats: [],
            chatSearch: "",
            chat: null,
            draft: "",
            asking: false,
            pending: "",
            error: "",
        });
        this.tabs = TABS;
        this.scrollDown = false;
        onWillStart(() => this.loadHome());
        const toEnd = () => {
            if (this.scrollDown && this.threadRef.el) {
                this.threadRef.el.scrollTop = this.threadRef.el.scrollHeight;
                this.scrollDown = false;
            }
        };
        onMounted(toEnd);
        onPatched(toEnd);
        // The message box starts at one line and grows with its text, up to its CSS max-height.
        useEffect(
            () => {
                const el = this.boxRef.el;
                if (el) {
                    el.style.height = "auto";
                    el.style.height = el.scrollHeight + "px";
                }
            },
            () => [this.state.draft, this.boxRef.el]
        );
    }

    // ── Home ────────────────────────────────────────────────────────────────

    async loadHome() {
        const home = await this.orm.call(MODEL, "ui_home", []);
        this.state.agents = home.agents;
        this.state.works = home.works;
        this.state.bases = home.bases;
    }

    get shown() {
        const term = this.state.search.trim().toLowerCase();
        return this.state.agents.filter(
            (agent) =>
                (!this.state.work || agent.works.includes(this.state.work)) &&
                (!term || `${agent.name} ${agent.description}`.toLowerCase().includes(term))
        );
    }

    get filtered() {
        return Boolean(this.state.work || this.state.search.trim());
    }

    clearFilters() {
        this.state.search = "";
        this.state.work = "";
    }

    pickWork(work) {
        this.state.work = work;
    }

    workCount(work) {
        return this.state.agents.filter((agent) => agent.works.includes(work)).length;
    }

    statusLabel(agent) {
        return STATUS[agent.status] || agent.status;
    }

    meta(agent) {
        const parts = agent.own ? [_t("Built on %s", agent.base_name)] : [];
        parts.push(agent.model || _t("Model not set"));
        parts.push(agent.changed ? _t("wording changed %s", when(agent.changed_at)) : _t("as built"));
        return parts.join(" · ");
    }

    runs(agent) {
        const count = agent.usage.runs;
        return count === 1 ? _t("1 run") : _t("%s runs", count);
    }

    async goHome() {
        if (!(await this.leaveText())) {
            return;
        }
        if (this.limitsDirty && !(await this.leaveLimits())) {
            return;
        }
        this.state.view = "home";
        this.state.agent = null;
        await this.loadHome();
    }

    // ── New agent, Duplicate, Delete ────────────────────────────────────────

    /** Ask for a name, make the agent, then open it. `source` is the agent to copy, if any. */
    newAgent(source) {
        this.dialog.add(NewAgentDialog, {
            bases: this.state.bases,
            source: source || undefined,
            create: async (sourceId, name, description, copy) => {
                const full = await this.orm.call(MODEL, "ui_new", [sourceId, name, description, copy]);
                await this.show(full);
            },
        });
    }

    async duplicate(agent) {
        if (this.state.view === "agent") {
            if (!(await this.leaveText()) || (this.limitsDirty && !(await this.leaveLimits()))) {
                return;
            }
        }
        this.newAgent(agent);
    }

    remove() {
        const agent = this.state.agent;
        this.dialog.add(ConfirmationDialog, {
            title: _t("Delete %s?", agent.name),
            body: agent.pick
                ? _t(
                      "The agent, its wording and its settings are removed and cannot be brought back. Flow steps that use it (%s now) go back to their own instructions, which may be empty. What it cost is counted with %s from then on.",
                      agent.uses,
                      agent.base_name
                  )
                : _t(
                      "The agent, its wording and its settings are removed and cannot be brought back. Its chats stay, in the list of %s, and what it cost is counted with %s from then on.",
                      agent.base_name,
                      agent.base_name
                  ),
            confirmLabel: _t("Delete"),
            cancelLabel: _t("Cancel"),
            confirm: async () => {
                await this.orm.call(MODEL, "ui_delete", [agent.id]);
                this.state.view = "home";
                this.state.agent = null;
                await this.loadHome();
            },
            cancel: () => {},
        });
    }

    // ── Pause ───────────────────────────────────────────────────────────────

    pause() {
        const agent = this.state.agent;
        this.dialog.add(ConfirmationDialog, {
            title: _t("Pause %s?", agent.name),
            body: _t("%s It stays paused until someone resumes it here.", agent.pause_note),
            confirmLabel: _t("Pause"),
            cancelLabel: _t("Cancel"),
            confirm: () => this.call("ui_pause", [true]),
            cancel: () => {},
        });
    }

    resume() {
        return this.call("ui_pause", [false]);
    }

    pausedLine(agent) {
        return _t("Paused by %(who)s, %(when)s.", {
            who: agent.paused_by || _t("someone"),
            when: agent.paused_at ? deserializeDateTime(agent.paused_at).toFormat("d LLL, HH:mm") : "",
        });
    }

    // ── One agent ───────────────────────────────────────────────────────────

    async open(agent) {
        await this.show(await this.orm.call(MODEL, "ui_agent", [agent.id]));
    }

    async show(full) {
        Object.assign(this.state, {
            agent: full,
            tab: "instructions",
            limits: this.limitsOf(full),
            text: full.instructions,
            chats: [],
            chatSearch: "",
            chat: null,
            draft: "",
            pending: "",
            error: "",
            asking: false,
            view: "agent",
        });
        if (full.chat && !full.chat_blocked) {
            await this.loadChats();
            if (this.state.chats.length) {
                await this.openChat(this.state.chats[0]);
            }
        }
    }

    get dirty() {
        return this.state.agent && this.state.text.trim() !== this.state.agent.instructions;
    }

    /** True when it is fine to leave the wording as it is on screen. */
    leaveText() {
        if (!this.dirty) {
            return Promise.resolve(true);
        }
        return new Promise((resolve) => {
            this.dialog.add(
                ConfirmationDialog,
                {
                    title: _t("Leave without saving?"),
                    body: _t("Your changes to what this agent is told have not been saved."),
                    confirmLabel: _t("Leave"),
                    cancelLabel: _t("Stay"),
                    confirm: () => resolve(true),
                    cancel: () => resolve(false),
                },
                { onClose: () => resolve(false) }
            );
        });
    }

    leaveLimits() {
        return new Promise((resolve) => {
            this.dialog.add(
                ConfirmationDialog,
                {
                    title: _t("Leave without saving?"),
                    body: _t("Your changes to this agent's limits have not been saved."),
                    confirmLabel: _t("Leave"),
                    cancelLabel: _t("Stay"),
                    confirm: () => resolve(true),
                    cancel: () => resolve(false),
                },
                { onClose: () => resolve(false) }
            );
        });
    }

    setAgent(full) {
        this.state.agent = full;
        this.state.text = full.instructions;
    }

    async save() {
        if (!this.dirty || this.state.saving) {
            return;
        }
        this.state.saving = true;
        try {
            this.setAgent(await this.orm.call(MODEL, "ui_save", [this.state.agent.id, this.state.text]));
            this.notification.add(_t("Saved. The agent uses this from its next answer."), { type: "success" });
        } finally {
            this.state.saving = false;
        }
    }

    discard() {
        this.state.text = this.state.agent.instructions;
    }

    reset() {
        this.dialog.add(ConfirmationDialog, {
            title: _t("Back to as built?"),
            body: _t("The agent goes back to the wording it came with. Your wording stays in History."),
            confirmLabel: _t("Back to as built"),
            cancelLabel: _t("Cancel"),
            confirm: async () => {
                this.setAgent(await this.orm.call(MODEL, "ui_reset", [this.state.agent.id]));
            },
            cancel: () => {},
        });
    }

    async history() {
        const versions = await this.orm.call(MODEL, "ui_history", [this.state.agent.id]);
        this.dialog.add(HistoryDialog, {
            versions,
            restore: async (version) => {
                this.setAgent(await this.orm.call(MODEL, "ui_restore", [version.id]));
            },
        });
    }

    changedLine(agent) {
        if (!agent.changed) {
            return agent.versions ? _t("As built. Earlier wording is kept in History.") : _t("As built.");
        }
        return _t("Changed by %(who)s, %(when)s. Older versions are kept.", {
            who: agent.changed_by || _t("someone"),
            when: when(agent.changed_at),
        });
    }

    day(value) {
        return deserializeDate(value).toFormat("ccc d LLL");
    }

    // ── Skills, Knowledge, Triggers, Limits ─────────────────────────────────
    // Each switch saves at once. The wording on the Instructions tab is left
    // as it is on screen, saved or not.

    async setTab(key) {
        if (key !== "instructions" && !(await this.leaveText())) {
            return;
        }
        if (key !== "instructions") {
            this.state.text = this.state.agent.instructions;
        }
        this.state.tab = key;
    }

    async call(method, args) {
        const full = await this.orm.call(MODEL, method, [this.state.agent.id, ...args]);
        this.state.agent = full;
        return full;
    }

    setSkill(skill, ev) {
        return this.call("ui_set_skill", [skill.key, ev.target.checked]);
    }

    setLibraryOnly(ev) {
        return this.call("ui_set_library_only", [ev.target.checked]);
    }

    removeKnowledge(item) {
        return this.call("ui_knowledge_set", [item.kind, item.id, false]);
    }

    async addKnowledge() {
        const options = await this.orm.call(MODEL, "ui_knowledge_options", [this.state.agent.id]);
        this.dialog.add(LibraryDialog, {
            options,
            add: (row) => this.call("ui_knowledge_set", [row.kind, row.id, true]),
        });
    }

    setCron(cron, ev) {
        return this.call("ui_set_cron", [cron.id, ev.target.checked]);
    }

    limitsOf(agent) {
        const limits = agent.tabs.limits;
        return {
            model: limits.model,
            monthly: limits.monthly_cap ? String(limits.monthly_cap) : "",
            answer: limits.answer_cap ? String(limits.answer_cap) : "",
        };
    }

    get limitsDirty() {
        const saved = this.limitsOf(this.state.agent);
        const now = this.state.limits;
        return saved.model !== now.model || saved.monthly !== now.monthly.trim() || saved.answer !== now.answer.trim();
    }

    amount(text) {
        const value = Number((text || "").trim().replace(",", "."));
        return Number.isFinite(value) ? value : NaN;
    }

    async saveLimits() {
        const monthly = this.amount(this.state.limits.monthly);
        const answer = this.amount(this.state.limits.answer);
        if (Number.isNaN(monthly) || Number.isNaN(answer) || monthly < 0 || answer < 0) {
            this.notification.add(_t("A limit is an amount, for example 250. Leave it empty for no limit."), {
                type: "danger",
            });
            return;
        }
        const full = await this.call("ui_set_limits", [this.state.limits.model, monthly, answer]);
        this.state.limits = this.limitsOf(full);
        this.notification.add(_t("Saved. The agent uses this from its next run."), { type: "success" });
    }

    discardLimits() {
        this.state.limits = this.limitsOf(this.state.agent);
    }

    /** How full the monthly limit is, 0 to 100. */
    get meter() {
        const limits = this.state.agent.tabs.limits;
        return limits.monthly_cap ? Math.min(100, Math.round((limits.spent / limits.monthly_cap) * 100)) : 0;
    }

    stamp(value) {
        return value ? deserializeDateTime(value).toFormat("d LLL, HH:mm") : "";
    }

    // ── Chat ────────────────────────────────────────────────────────────────

    when(value) {
        return when(value);
    }

    /** The open chat's messages, with a line wherever the day changes. */
    get thread() {
        const items = [];
        let last = "";
        for (const message of this.state.chat ? this.state.chat.messages : []) {
            const at = message.at ? deserializeDateTime(message.at) : null;
            const label = !at ? "" : at.hasSame(luxon.DateTime.local(), "day") ? _t("Today") : at.toFormat("d LLL yyyy");
            if (label && label !== last) {
                items.push({ key: "d" + message.id, day: label });
                last = label;
            }
            items.push({ key: "m" + message.id, message });
        }
        return items;
    }

    time(value) {
        return value ? deserializeDateTime(value).toFormat("HH:mm") : "";
    }

    /** An answer's text, with its headings, bold, lists and tables drawn. */
    html(text) {
        return markup(markdownToHtml(text || ""));
    }

    async loadChats() {
        this.state.chats = await this.orm.call(MODEL, "ui_chats", [this.state.agent.id, this.state.chatSearch]);
    }

    async openChat(row) {
        const chat = await this.orm.call(MODEL, "ui_chat", [this.state.agent.id, row.id]);
        this.state.chat = chat || null;
        this.state.error = "";
        this.scrollDown = true;
    }

    newChat() {
        this.state.chat = null;
        this.state.error = "";
        this.state.draft = "";
    }

    onDraftKey(ev) {
        if (ev.key === "Enter" && !ev.shiftKey) {
            ev.preventDefault();
            this.ask(this.state.draft);
        }
    }

    async ask(text) {
        text = (text || "").trim();
        if (!text || this.state.asking) {
            return;
        }
        Object.assign(this.state, { asking: true, pending: text, error: "", draft: "" });
        this.scrollDown = true;
        try {
            const chatId = this.state.chat ? this.state.chat.id : false;
            const chat = await this.orm.call(MODEL, "ui_ask", [this.state.agent.id, chatId, text]);
            if (chat.error) {
                this.state.error = chat.error;
                this.state.draft = text;
            } else {
                this.state.chat = chat;
                await this.loadChats();
            }
        } catch (error) {
            this.state.draft = text;
            throw error;
        } finally {
            this.state.asking = false;
            this.state.pending = "";
            this.scrollDown = true;
        }
    }

    /** The last message asks for a yes or no before anything is made. */
    isAsk(message) {
        const chat = this.state.chat;
        return chat.waiting && message.buttons.length && message.id === chat.messages[chat.messages.length - 1].id;
    }
}

registry.category("actions").add("piodoo_ai", AiAgents);
